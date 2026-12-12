"""
Qualtrics integration helpers shared by gamified_app_db.py and traditional_app_db.py.

What this adds (see QUALTRICS_SETUP.md):
  1. Participant ID: Qualtrics opens the app with ?pid=${e://Field/ResponseID}. The ID is
     stored on the users row so trades can be joined to survey responses, and it is used to
     find the participant again even if the browser drops the session cookie (common when
     the app is embedded in a Qualtrics iframe, especially in Safari).
  2. Cookies that work inside an iframe (SameSite=None; Secure) in production.
  3. A fixed, per-participant price path: every participant sees the same seeded random walk,
     measured from the moment they started. Refreshing cannot re-roll prices, and one
     participant cannot move prices for another.
  4. Optional time limit and a /finish page that ends trading and tells Qualtrics the task is done.
"""
import os
import random
import re
from functools import lru_cache
from urllib.parse import urlencode

from flask import current_app, request, session

# ---- Settings (environment variables) -------------------------------------------------------
# Seconds between price ticks. Prices only change when the page is reloaded or a trade is made.
PRICE_STEP_SECONDS = int(os.environ.get('PRICE_STEP_SECONDS', '30'))
# Seed for the market path. Keep it the same for the whole study so every participant,
# in both conditions, faces the identical market.
PRICE_SEED = os.environ.get('PRICE_SEED', 'qualtrics-study-1')
# Trading session length in minutes. 0 = no limit (participant clicks "Finish").
SESSION_MINUTES = float(os.environ.get('SESSION_MINUTES', '0'))
# Max price ticks simulated (caps work per request; 2880 ticks = 24h at 30s).
MAX_STEPS = 2880
# Per-tick move range by volatility bucket (uniform, +/-).
STEP_VOLATILITY = {'high': 0.02, 'medium': 0.01, 'low': 0.005}


def configure_app(app):
    """Cookie settings so the session survives inside a Qualtrics iframe (HTTPS only)."""
    if os.environ.get('RENDER') or os.environ.get('FLASK_ENV') == 'production':
        app.config['SESSION_COOKIE_SECURE'] = True
        app.config['SESSION_COOKIE_HTTPONLY'] = True
        app.config['SESSION_COOKIE_SAMESITE'] = 'None'

    # Security fix 6: only Qualtrics (and the app itself) may put these pages in a frame.
    # If your survey uses a custom domain, add it via FRAME_ANCESTORS (space-separated).
    frame_ancestors = os.environ.get('FRAME_ANCESTORS', "'self' https://*.qualtrics.com")

    @app.after_request
    def _frame_policy(resp):
        resp.headers['Content-Security-Policy'] = f'frame-ancestors {frame_ancestors}'
        return resp

    @app.context_processor
    def _inject_pid():
        # Templates use PID_PARAM to keep ?pid=... on every request they make.
        return {'pid_param': pid_param()}


_PID_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$')


def get_pid():
    """Participant ID from the URL (?pid=...), JSON body, or the session."""
    pid = request.args.get('pid')
    if not pid and request.is_json:
        body = request.get_json(silent=True) or {}
        pid = body.get('pid')
    pid = (pid or '').strip()
    # Security fix 2: only accept ID-shaped values (Qualtrics ResponseIDs look like R_xxxxxxxxxxxxxxx).
    # This also rejects an un-piped "${e://...}" placeholder and spreadsheet formulas (=, +, -, @).
    if not _PID_RE.match(pid):
        pid = ''
    if pid:
        session['pid'] = pid
        return pid
    return session.get('pid', '')


def pid_param():
    """
    Query string the templates and redirects keep on every request (name kept for the existing
    call sites). Carries the participant ID and, when the app runs behind app.py, the study mode,
    so a request still reaches the right platform even if the browser drops cookies in the iframe.
    """
    params = {}
    mode = current_app.config.get('STUDY_MODE')
    if mode:
        params['mode'] = mode
    pid = get_pid()
    if pid:
        params['pid'] = pid
    return urlencode(params)


def attach_participant(cur, platform_type):
    """
    Call at the top of init_user(). If a pid is present, point the session at that
    participant's existing users row (or start a fresh session for a new pid).
    Returns the pid ('' if none).
    """
    pid = get_pid()
    if not pid:
        return ''
    cur.execute(
        'SELECT session_id FROM users WHERE participant_id = %s AND platform_type = %s ORDER BY user_id LIMIT 1',
        (pid, platform_type),
    )
    row = cur.fetchone()
    if row:
        session['session_id'] = row['session_id']
    elif session.get('pid_owner') != pid:
        # New participant: never reuse a cookie session that belonged to someone else.
        session['session_id'] = os.urandom(16).hex()
    session['pid_owner'] = pid
    return pid


def migrate_db(cur):
    """Extra columns used by the Qualtrics version. Safe to run repeatedly."""
    cur.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS participant_id VARCHAR(255)')
    cur.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS finished_at TIMESTAMP')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_users_participant ON users(participant_id, platform_type)')
    # Supabase: tables in "public" are exposed through the Supabase Data API (REST). Turning on
    # row-level security with no policies blocks that API completely. The app is unaffected, because
    # it connects as the table owner (postgres), which bypasses RLS.
    for t in ('users', 'trades', 'portfolio', 'clickstream', 'stock_prices', 'achievements'):
        cur.execute(f'ALTER TABLE IF EXISTS {t} ENABLE ROW LEVEL SECURITY')


def elapsed_seconds(cur, session_id):
    """Seconds since this participant started, measured by the database clock."""
    cur.execute(
        '''SELECT EXTRACT(EPOCH FROM (COALESCE(finished_at, CURRENT_TIMESTAMP) - created_at)) AS s
           FROM users WHERE session_id = %s''',
        (session_id,),
    )
    row = cur.fetchone()
    return float(row['s']) if row and row['s'] is not None else 0.0


def is_closed(cur, session_id):
    """True when the participant has finished or the time limit has passed."""
    cur.execute(
        '''SELECT finished_at IS NOT NULL AS done,
                  EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - created_at)) AS s
           FROM users WHERE session_id = %s''',
        (session_id,),
    )
    row = cur.fetchone()
    if not row:
        return False
    if row['done']:
        return True
    return SESSION_MINUTES > 0 and float(row['s']) >= SESSION_MINUTES * 60


@lru_cache(maxsize=4096)
def _walk(symbol, base, vol, steps):
    rng = random.Random(f'{PRICE_SEED}:{symbol}')
    v = STEP_VOLATILITY.get(vol, STEP_VOLATILITY['medium'])
    p = float(base)
    for _ in range(steps):
        p *= 1 + rng.uniform(-v, v)
    return round(max(p, 0.01), 2)


def price_at(symbol, base, vol, seconds):
    steps = min(MAX_STEPS, int(max(0.0, seconds) // PRICE_STEP_SECONDS))
    return _walk(symbol, float(base), vol, steps)


# ---- v2: the whole price path, so the chart shows exactly what the participant saw ----------
def tick_index(seconds):
    """Which price tick a participant is on after `seconds` (0 = the opening price)."""
    return min(MAX_STEPS, int(max(0.0, seconds) // PRICE_STEP_SECONDS))


def seconds_to_next_tick(seconds):
    if tick_index(seconds) >= MAX_STEPS:
        return None
    return PRICE_STEP_SECONDS - (max(0.0, seconds) % PRICE_STEP_SECONDS)


@lru_cache(maxsize=1024)
def _full_path(symbol, base, vol):
    """Every tick of the seeded walk. Same random draws as _walk(), so path[k] == price_at at tick k."""
    rng = random.Random(f'{PRICE_SEED}:{symbol}')
    v = STEP_VOLATILITY.get(vol, STEP_VOLATILITY['medium'])
    p = float(base)
    out = [round(max(p, 0.01), 2)]
    for _ in range(MAX_STEPS):
        p *= 1 + rng.uniform(-v, v)
        out.append(round(max(p, 0.01), 2))
    return tuple(out)


def price_path(symbol, base, vol, seconds):
    """Prices from tick 0 through the participant's current tick (inclusive)."""
    return _full_path(symbol, float(base), vol)[:tick_index(seconds) + 1]


def current_session_elapsed(get_db_connection):
    """Elapsed seconds for the participant in the current Flask session (0 if unknown)."""
    sid = session.get('session_id')
    if not sid:
        return 0.0
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        return elapsed_seconds(cur, sid)
    finally:
        cur.close()
        conn.close()


def finish_participant(cur, session_id):
    cur.execute(
        'UPDATE users SET finished_at = CURRENT_TIMESTAMP WHERE session_id = %s AND finished_at IS NULL',
        (session_id,),
    )


FINISHED_PAGE = '''<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Trading complete</title>
<style>
 body{font-family:Inter,system-ui,sans-serif;display:flex;align-items:center;justify-content:center;
      min-height:100vh;margin:0;background:#f8fafc;color:#0f172a}
 .box{max-width:480px;padding:32px;border:1px solid #e2e8f0;border-radius:12px;background:#fff;text-align:center}
 h1{font-size:22px;margin:0 0 12px} p{line-height:1.5;color:#475569}
</style></head>
<body><div class="box">
 <h1>Trading session complete</h1>
 <p>Thank you. Your trades have been saved.</p>
 <p><strong>Please return to the survey and click the Next button to continue.</strong></p>
</div>
<script>
 try { window.parent.postMessage({type: 'trading_finished'}, '*'); } catch (e) {}
</script>
</body></html>'''
