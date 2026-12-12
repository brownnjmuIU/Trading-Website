"""
v2 trading platform: ONE codebase for both study conditions.

    create_app('traditional')  -> plain brokerage screen
    create_app('gamified')     -> the same screen + points, badges, leaderboard (gamification.py)

Why one codebase: the hypothesis compares Traditional vs Gamified, so everything except the
gamification layer must be identical (layout, wording, order flow, market). In v1 the two
conditions were separate apps and templates with different layouts, which is a confound.

What v2 adds over v1:
  - Live quotes: /api/quotes returns the participant's current tick plus when the next tick is
    due; the page updates in place (no reloads). Same seeded market path as v1.
  - Chart from the real path: "Today" plots exactly the prices the participant has seen.
  - Order preview step before every order (both conditions; optional 1-tap in gamified).
  - Richer logging (tick index, % of portfolio per trade, UI events) for the analysis.

Database changes are add-only (new columns, IF NOT EXISTS), so v1 keeps working on the same
tables. v2 rows are marked users.app_version = 'v2'.
"""
import csv
import hashlib
import hmac
import io
import json
import os
import random
import threading
from datetime import date, timedelta

import psycopg
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from psycopg.rows import dict_row

import gamification as gm
import qualtrics_support as qs

load_dotenv()

APP_VERSION = 'v2'
INITIAL_CASH = 100000.00
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Gamified only, off by default: skip the order preview ("1-tap trading"). Ask Nick before enabling.
GAMIFIED_ONE_TAP = os.environ.get('GAMIFIED_ONE_TAP', '0') == '1'

EVENT_TYPES = {
    'tab_view', 'symbol_select', 'chart_range', 'order_preview', 'order_cancel', 'order_side',
    'search', 'leaderboard_view', 'badges_view', 'reward_shown', 'visibility_hidden',
    'visibility_visible', 'quote_tick_seen',
}


# ---- Stock list ------------------------------------------------------------------------------
def _stock_json_path():
    for name in ('popular_stocks_data.json', 'popular_stocks.json'):
        p = os.path.join(_BASE_DIR, name)
        if os.path.isfile(p):
            return p
    return os.path.join(_BASE_DIR, 'popular_stocks.json')


def stock_rows_for_db():
    with open(_stock_json_path(), encoding='utf-8') as f:
        data = json.load(f)
    return [(s['symbol'], (s.get('name') or s['symbol'])[:100], float(s['base']), s.get('vol', 'medium'))
            for s in data]


def _seed_for(*parts):
    return int(hashlib.sha256(':'.join(str(p) for p in parts).encode()).hexdigest()[:16], 16)


def _avg_volume(symbol):
    """A fixed 'average daily volume' per symbol (v1 re-randomized this on every page load)."""
    return random.Random(_seed_for(qs.PRICE_SEED, 'vol', symbol)).uniform(8e6, 90e6)


def _fmt_volume(v):
    if v >= 1e9:
        return f'{v / 1e9:.2f}B'
    if v >= 1e6:
        return f'{v / 1e6:.2f}M'
    if v >= 1e3:
        return f'{v / 1e3:.1f}K'
    return str(int(v))


def _sma(values, period):
    out = []
    for i in range(len(values)):
        out.append(None if i + 1 < period else round(sum(values[i + 1 - period:i + 1]) / period, 2))
    return out


def daily_history(symbol, prev_close, bars=65):
    """
    Simulated daily candles for the 3-month view. Ends at the previous close (the price the
    participant's session opens at), so the history and the live path join up.
    """
    rng = random.Random(_seed_for(qs.PRICE_SEED, 'daily', symbol))
    start = prev_close * (1 + rng.uniform(-0.18, 0.18))
    closes = []
    for i in range(bars):
        t = (i + 1) / bars
        target = start + (prev_close - start) * t
        closes.append(round(target * (1 + rng.uniform(-0.015, 0.015)), 2))
    closes[-1] = round(prev_close, 2)
    candles, vols = [], []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else round(start, 2)
        hi = round(max(o, c) * (1 + rng.uniform(0.002, 0.015)), 2)
        lo = round(min(o, c) * (1 - rng.uniform(0.002, 0.015)), 2)
        candles.append([o, c, lo, hi])
        vols.append(int(_avg_volume(symbol) * rng.uniform(0.6, 1.5)))
    today = date.today()
    labels = []
    d = today
    while len(labels) < bars:          # trading days only, ending yesterday
        d -= timedelta(days=1)
        if d.weekday() < 5:
            labels.append(d.isoformat())
    labels.reverse()
    return {'labels': labels, 'candles': candles, 'volume': vols,
            'sma20': _sma(closes, 20), 'sma50': _sma(closes, 50)}


_SCHEMA = {'ready': False, 'lock': threading.Lock()}


# ---- App factory -----------------------------------------------------------------------------
def create_app(mode):
    assert mode in ('traditional', 'gamified')
    gamified = mode == 'gamified'

    app = Flask(__name__, template_folder=os.path.join(_BASE_DIR, 'templates'),
                static_folder=os.path.join(_BASE_DIR, 'static'))
    app.secret_key = os.environ.get('SECRET_KEY', f'change-this-{mode}-production')
    qs.configure_app(app)
    app.config['STUDY_MODE'] = mode

    state = {'stocks': None}

    def db():
        url = os.environ.get(f'DATABASE_URL_{mode.upper()}', os.environ.get('DATABASE_URL'))
        return psycopg.connect(url, row_factory=dict_row, prepare_threshold=None)

    # -- schema (same tables as v1, plus add-only columns) --
    def init_db():
        with db() as conn, conn.cursor() as cur:
            # Several gunicorn workers start at once after a deploy. Without this lock their
            # CREATE/ALTER TABLE statements can deadlock each other and fail the first page loads.
            cur.execute('SELECT pg_advisory_xact_lock(724501)')
            # Once the schema is current, skip all DDL: even "ADD COLUMN IF NOT EXISTS" takes a
            # table-wide lock and can deadlock with live traffic from another worker.
            cur.execute('''SELECT COUNT(*) AS n FROM information_schema.columns
                           WHERE table_schema = current_schema() AND (
                                 (table_name = 'trades' AND column_name = 'previewed')
                              OR (table_name = 'users' AND column_name IN ('app_version', 'participant_id', 'finished_at')))''')
            schema_current = cur.fetchone()['n'] == 4
            cur.execute("SELECT to_regclass('achievements') IS NOT NULL AS ok")
            schema_current = schema_current and cur.fetchone()['ok']
            if schema_current:
                for sym, name, price, vol in stock_rows_for_db():
                    cur.execute('''INSERT INTO stock_prices (symbol, company_name, base_price, current_price, volatility)
                                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (symbol) DO NOTHING''',
                                (sym, name, price, price, vol))
                conn.commit()
                return
            cur.execute('''CREATE TABLE IF NOT EXISTS users (
                user_id SERIAL PRIMARY KEY, session_id VARCHAR(255) UNIQUE NOT NULL,
                platform_type VARCHAR(50) NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                initial_cash DECIMAL(12, 2) DEFAULT 100000.00, current_cash DECIMAL(12, 2) DEFAULT 100000.00)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS trades (
                trade_id SERIAL PRIMARY KEY, user_id INTEGER REFERENCES users(user_id),
                session_id VARCHAR(255) NOT NULL, symbol VARCHAR(10) NOT NULL, action VARCHAR(10) NOT NULL,
                shares INTEGER NOT NULL, price DECIMAL(10, 2) NOT NULL, total_cost DECIMAL(12, 2) NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS portfolio (
                portfolio_id SERIAL PRIMARY KEY, user_id INTEGER REFERENCES users(user_id),
                session_id VARCHAR(255) NOT NULL, symbol VARCHAR(10) NOT NULL, shares INTEGER NOT NULL,
                avg_price DECIMAL(10, 2) NOT NULL, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(session_id, symbol))''')
            cur.execute('''CREATE TABLE IF NOT EXISTS clickstream (
                click_id SERIAL PRIMARY KEY, user_id INTEGER REFERENCES users(user_id),
                session_id VARCHAR(255) NOT NULL, event_type VARCHAR(50) NOT NULL, event_data JSONB,
                page_url VARCHAR(255), timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS stock_prices (
                symbol VARCHAR(10) PRIMARY KEY, company_name VARCHAR(100) NOT NULL,
                base_price DECIMAL(10, 2) NOT NULL, current_price DECIMAL(10, 2) NOT NULL,
                volatility VARCHAR(10) NOT NULL, last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS achievements (
                achievement_id SERIAL PRIMARY KEY, user_id INTEGER REFERENCES users(user_id),
                session_id VARCHAR(255) NOT NULL, achievement_name VARCHAR(100) NOT NULL,
                unlocked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(session_id, achievement_name))''')
            for stmt in (
                'CREATE INDEX IF NOT EXISTS idx_clickstream_session ON clickstream(session_id)',
                'CREATE INDEX IF NOT EXISTS idx_trades_session ON trades(session_id)',
                'CREATE INDEX IF NOT EXISTS idx_portfolio_session ON portfolio(session_id)',
                # v2, add-only
                'ALTER TABLE users ADD COLUMN IF NOT EXISTS app_version VARCHAR(20)',
                'ALTER TABLE trades ADD COLUMN IF NOT EXISTS tick_index INTEGER',
                'ALTER TABLE trades ADD COLUMN IF NOT EXISTS elapsed_seconds NUMERIC(10, 2)',
                'ALTER TABLE trades ADD COLUMN IF NOT EXISTS pct_of_portfolio NUMERIC(8, 3)',
                'ALTER TABLE trades ADD COLUMN IF NOT EXISTS points_awarded INTEGER',
                'ALTER TABLE trades ADD COLUMN IF NOT EXISTS previewed BOOLEAN',
            ):
                cur.execute(stmt)
            qs.migrate_db(cur)
            for sym, name, price, vol in stock_rows_for_db():
                cur.execute('''INSERT INTO stock_prices (symbol, company_name, base_price, current_price, volatility)
                               VALUES (%s, %s, %s, %s, %s) ON CONFLICT (symbol) DO NOTHING''',
                            (sym, name, price, price, vol))
            conn.commit()

    @app.before_request
    def _once():
        # Shared by both conditions in this process, so one app's traffic never runs
        # alongside the other app's schema setup.
        if _SCHEMA['ready'] or request.path.startswith('/static/') or request.path == '/health':
            return
        with _SCHEMA['lock']:
            if not _SCHEMA['ready']:
                init_db()
                _SCHEMA['ready'] = True

    def stocks():
        """symbol -> {name, base, vol}. Read once; the list never changes during a study."""
        if state['stocks'] is None:
            with db() as conn, conn.cursor() as cur:
                cur.execute('SELECT symbol, company_name, base_price, volatility FROM stock_prices ORDER BY symbol')
                state['stocks'] = {r['symbol']: {'name': r['company_name'], 'base': float(r['base_price']),
                                                 'vol': r['volatility']} for r in cur.fetchall()}
        return state['stocks']

    # -- participant --
    def init_user(cur):
        pid = qs.attach_participant(cur, mode)
        if 'session_id' not in session:
            session['session_id'] = os.urandom(16).hex()
        cur.execute('SELECT user_id FROM users WHERE session_id = %s', (session['session_id'],))
        row = cur.fetchone()
        if row:
            session['user_id'] = row['user_id']
            return
        cur.execute('''INSERT INTO users (session_id, platform_type, initial_cash, current_cash, participant_id, app_version)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING user_id''',
                    (session['session_id'], mode, INITIAL_CASH, INITIAL_CASH, pid or None, APP_VERSION))
        session['user_id'] = cur.fetchone()['user_id']
        if gamified:
            cur.execute('''INSERT INTO achievements (user_id, session_id, achievement_name) VALUES (%s, %s, %s)
                           ON CONFLICT (session_id, achievement_name) DO NOTHING''',
                        (session['user_id'], session['session_id'], gm.BADGE_NAMES['account_opened']))

    def clock(cur):
        """(elapsed seconds, closed?) for this participant, by the database clock."""
        cur.execute('''SELECT EXTRACT(EPOCH FROM (COALESCE(finished_at, CURRENT_TIMESTAMP) - created_at)) AS s,
                              finished_at IS NOT NULL AS done
                       FROM users WHERE session_id = %s''', (session['session_id'],))
        row = cur.fetchone()
        elapsed = float(row['s'] or 0) if row else 0.0
        done = bool(row and row['done'])
        timed_out = qs.SESSION_MINUTES > 0 and elapsed >= qs.SESSION_MINUTES * 60
        if timed_out:
            elapsed = min(elapsed, qs.SESSION_MINUTES * 60)
        return elapsed, done or timed_out

    def log_event(cur, event_type, data=None):
        cur.execute('''INSERT INTO clickstream (user_id, session_id, event_type, event_data, page_url)
                       VALUES (%s, %s, %s, %s, %s)''',
                    (session.get('user_id'), session['session_id'], event_type,
                     json.dumps(data) if data else None, request.path[:255]))

    def with_pid(path):
        p = qs.pid_param()
        return path + ('?' + p if p else '')

    # -- market --
    def quote(sym, info, elapsed):
        path = qs.price_path(sym, info['base'], info['vol'], elapsed)
        last = path[-1]
        prev = info['base']
        spread = max(0.01, round(last * 0.0002, 2))
        tick = len(path) - 1
        return {
            'symbol': sym, 'name': info['name'], 'vol': info['vol'],
            'last': last, 'prev_close': prev, 'open': path[0],
            'high': max(path), 'low': min(path),
            'change': round(last - prev, 2), 'change_pct': round((last - prev) / prev * 100, 2) if prev else 0,
            'bid': round(last - spread / 2, 2), 'ask': round(last + spread / 2, 2),
            'volume': _fmt_volume(_avg_volume(sym) * (0.05 + 0.004 * tick)),
            'avg_volume': _fmt_volume(_avg_volume(sym)),
            'spark': list(path[-40:]),
        }

    def prices_now(elapsed):
        return {s: qs.price_at(s, i['base'], i['vol'], elapsed) for s, i in stocks().items()}

    def session_trades(cur):
        cur.execute('''SELECT trade_id, symbol, action, shares, price, total_cost, timestamp,
                              tick_index, elapsed_seconds, pct_of_portfolio, points_awarded
                       FROM trades WHERE session_id = %s ORDER BY trade_id''', (session['session_id'],))
        rows = cur.fetchall()
        info = stocks()
        for r in rows:
            r['vol'] = info.get(r['symbol'], {}).get('vol', 'medium')
        return rows

    def account(cur, elapsed):
        cur.execute('SELECT current_cash FROM users WHERE session_id = %s', (session['session_id'],))
        cash = float(cur.fetchone()['current_cash'])
        cur.execute('SELECT symbol, shares, avg_price FROM portfolio WHERE session_id = %s ORDER BY symbol',
                    (session['session_id'],))
        info = stocks()
        positions, mv = [], 0.0
        for p in cur.fetchall():
            s = info.get(p['symbol'])
            if not s:
                continue
            path = qs.price_path(p['symbol'], s['base'], s['vol'], elapsed)
            last, prev = path[-1], s['base']
            value = p['shares'] * last
            cost = p['shares'] * float(p['avg_price'])
            mv += value
            positions.append({
                'symbol': p['symbol'], 'name': s['name'], 'shares': p['shares'],
                'avg_cost': float(p['avg_price']), 'last': last, 'market_value': round(value, 2),
                'day_change': round(p['shares'] * (last - prev), 2),
                'gain': round(value - cost, 2), 'gain_pct': round((value - cost) / cost * 100, 2) if cost else 0,
            })
        total = cash + mv
        for pos in positions:
            pos['weight_pct'] = round(pos['market_value'] / total * 100, 1) if total else 0
        return {
            'cash': round(cash, 2), 'buying_power': round(cash, 2), 'positions_value': round(mv, 2),
            'total_value': round(total, 2), 'change': round(total - INITIAL_CASH, 2),
            'change_pct': round((total - INITIAL_CASH) / INITIAL_CASH * 100, 2),
            'positions': positions,
        }

    def game_state(cur, trades, elapsed):
        points = sum(int(t['points_awarded'] or 0) for t in trades)
        badges = gm.badge_progress(trades)
        return {
            'points': points,
            'level': gm.level_for(points),
            'badges': badges,
            'badges_unlocked': sum(1 for b in badges if b['unlocked']),
            'next_badge': gm.next_badge(badges),
            'leaderboard': gm.leaderboard(points, elapsed / 60.0),
            'combo': gm.combo_length(trades) if trades else 0,
        }

    def history(trades):
        out = []
        for t in reversed(trades[-50:]):
            out.append({
                'symbol': t['symbol'], 'side': t['action'].upper(), 'shares': t['shares'],
                'price': float(t['price']), 'total': float(t['total_cost']),
                'elapsed': float(t['elapsed_seconds']) if t['elapsed_seconds'] is not None else None,
                'points': t['points_awarded'] if gamified else None,
            })
        return out

    def timing(elapsed):
        left = None
        if qs.SESSION_MINUTES > 0:
            left = max(0, int(qs.SESSION_MINUTES * 60 - elapsed))
        nxt = qs.seconds_to_next_tick(elapsed)
        return {'elapsed': round(elapsed, 1), 'tick': qs.tick_index(elapsed),
                'step_seconds': qs.PRICE_STEP_SECONDS,
                'next_tick_in': round(nxt, 2) if nxt is not None else None, 'seconds_left': left}

    # ---- routes ----
    @app.route('/health')
    def health():
        return 'ok', 200

    @app.route('/')
    def index():
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            _, closed = clock(cur)
            if closed:
                conn.commit()
                return redirect(with_pid('/finish'))
            log_event(cur, 'page_view', {'page': 'home', 'version': APP_VERSION})
            conn.commit()
        return render_template('platform.html', mode=mode, gamified=gamified,
                               one_tap=gamified and GAMIFIED_ONE_TAP, app_version=APP_VERSION,
                               step_seconds=qs.PRICE_STEP_SECONDS)

    @app.route('/api/quotes')
    def api_quotes():
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            elapsed, closed = clock(cur)
            conn.commit()
        quotes = [quote(s, i, elapsed) for s, i in stocks().items()]
        return jsonify({'closed': closed, 'timing': timing(elapsed), 'quotes': quotes})

    @app.route('/api/state')
    def api_state():
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            elapsed, closed = clock(cur)
            trades = session_trades(cur)
            out = {'closed': closed, 'timing': timing(elapsed), 'account': account(cur, elapsed),
                   'history': history(trades), 'trade_count': len(trades)}
            if gamified:
                out['game'] = game_state(cur, trades, elapsed)
            conn.commit()
        return jsonify(out)

    @app.route('/api/chart-data')
    def api_chart_data():
        sym = (request.args.get('symbol') or '').upper().strip()
        rng = (request.args.get('range') or '1D').upper()
        info = stocks().get(sym)
        if not info:
            return jsonify({'error': 'unknown symbol'}), 404
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            elapsed, _ = clock(cur)
            conn.commit()
        if rng == '3M':
            return jsonify({'symbol': sym, 'name': info['name'], 'range': '3M',
                            **daily_history(sym, info['base'])})
        path = qs.price_path(sym, info['base'], info['vol'], elapsed)
        return jsonify({'symbol': sym, 'name': info['name'], 'range': '1D',
                        'prev_close': info['base'], 'step_seconds': qs.PRICE_STEP_SECONDS,
                        'elapsed': elapsed, 'prices': list(path)})

    @app.route('/api/event', methods=['POST'])
    def api_event():
        body = request.get_json(silent=True) or {}
        etype = str(body.get('type') or '')
        if etype not in EVENT_TYPES:
            return jsonify({'ok': False}), 400
        data = body.get('data') if isinstance(body.get('data'), dict) else {}
        if len(json.dumps(data)) > 1000:
            data = {'truncated': True}
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            log_event(cur, etype, data)
            conn.commit()
        return jsonify({'ok': True})

    @app.route('/trade', methods=['POST'])
    def trade():
        data = request.get_json(silent=True) or {}
        symbol = str(data.get('symbol') or '').upper().strip()
        action = str(data.get('action') or '').lower()
        previewed = bool(data.get('previewed'))
        try:
            shares = int(data.get('shares') or 0)
        except (TypeError, ValueError):
            shares = 0

        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            sid, uid = session['session_id'], session['user_id']
            log_event(cur, 'trade_attempt', {'symbol': symbol, 'shares': shares, 'action': action})
            conn.commit()

            def fail(msg, **extra):
                conn.commit()
                return jsonify({'success': False, 'message': msg, **extra})

            if action not in ('buy', 'sell') or not symbol or shares <= 0 or shares > 1_000_000:
                return fail('Enter a symbol and a whole number of shares.')
            info = stocks().get(symbol)
            if not info:
                return fail('Choose a symbol from the watchlist.')
            elapsed, closed = clock(cur)
            if closed:
                return fail('Your trading session has ended. Please return to the survey.', closed=True)

            # Lock this participant's row so two quick orders can't overwrite each other.
            cur.execute('SELECT current_cash FROM users WHERE session_id = %s FOR UPDATE', (sid,))
            cash = float(cur.fetchone()['current_cash'])
            acct = account(cur, elapsed)
            price = qs.price_at(symbol, info['base'], info['vol'], elapsed)
            total = round(shares * price, 2)
            pct = round(total / acct['total_value'] * 100, 3) if acct['total_value'] else 0
            tick = qs.tick_index(elapsed)

            cur.execute('SELECT shares, avg_price FROM portfolio WHERE session_id = %s AND symbol = %s',
                        (sid, symbol))
            held = cur.fetchone()
            if action == 'buy':
                if total > cash:
                    return fail(f'Not enough cash: this order costs ${total:,.2f} and you have ${cash:,.2f}.')
                cash -= total
                if held:
                    n = held['shares'] + shares
                    avg = (held['shares'] * float(held['avg_price']) + total) / n
                    cur.execute('''UPDATE portfolio SET shares = %s, avg_price = %s, updated_at = CURRENT_TIMESTAMP
                                   WHERE session_id = %s AND symbol = %s''', (n, avg, sid, symbol))
                else:
                    cur.execute('''INSERT INTO portfolio (user_id, session_id, symbol, shares, avg_price)
                                   VALUES (%s, %s, %s, %s, %s)''', (uid, sid, symbol, shares, price))
            else:
                if not held or held['shares'] < shares:
                    have = held['shares'] if held else 0
                    return fail(f'You can sell at most {have} share{"s" if have != 1 else ""} of {symbol}.')
                cash += total
                left = held['shares'] - shares
                if left == 0:
                    cur.execute('DELETE FROM portfolio WHERE session_id = %s AND symbol = %s', (sid, symbol))
                else:
                    cur.execute('''UPDATE portfolio SET shares = %s, updated_at = CURRENT_TIMESTAMP
                                   WHERE session_id = %s AND symbol = %s''', (left, sid, symbol))
            cur.execute('UPDATE users SET current_cash = %s WHERE session_id = %s', (cash, sid))

            previous = session_trades(cur)
            points, breakdown, combo = None, [], 0
            new_trade = {'action': action.upper(), 'symbol': symbol, 'vol': info['vol'],
                         'pct_of_portfolio': pct, 'elapsed_seconds': elapsed}
            if gamified:
                points, breakdown, combo = gm.score_trade(new_trade, previous)
            cur.execute('''INSERT INTO trades (user_id, session_id, symbol, action, shares, price, total_cost,
                                               tick_index, elapsed_seconds, pct_of_portfolio, points_awarded, previewed)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING trade_id''',
                        (uid, sid, symbol, action.upper(), shares, price, total, tick, round(elapsed, 2), pct,
                         points, previewed))
            trade_id = cur.fetchone()['trade_id']
            log_event(cur, 'trade_completed', {'trade_id': trade_id, 'symbol': symbol, 'shares': shares,
                                               'action': action, 'price': price, 'total': total,
                                               'tick': tick, 'pct_of_portfolio': pct})

            reward = None
            if gamified:
                before = {b['key'] for b in gm.badge_progress(previous) if b['unlocked']}
                after = gm.badge_progress(previous + [{**new_trade, 'points_awarded': points}])
                new_badges = []
                for b in after:
                    if b['unlocked'] and b['key'] not in before:
                        cur.execute('''INSERT INTO achievements (user_id, session_id, achievement_name)
                                       VALUES (%s, %s, %s) ON CONFLICT (session_id, achievement_name) DO NOTHING
                                       RETURNING achievement_id''', (uid, sid, b['name']))
                        if cur.fetchone():
                            new_badges.append({'name': b['name'], 'icon': b['icon'], 'description': b['description']})
                            log_event(cur, 'badge_unlocked', {'badge': b['name'], 'trade_id': trade_id})
                old_points = sum(int(t['points_awarded'] or 0) for t in previous)
                old_level = gm.level_for(old_points)['name']
                new_level = gm.level_for(old_points + points)['name']
                old_rank = gm.leaderboard(old_points, elapsed / 60.0)['rank']
                new_rank = gm.leaderboard(old_points + points, elapsed / 60.0)['rank']
                reward = {'points': points, 'breakdown': breakdown, 'combo': combo, 'badges': new_badges,
                          'level_up': new_level if new_level != old_level else None,
                          'rank_from': old_rank, 'rank_to': new_rank}
                log_event(cur, 'points_awarded', {'trade_id': trade_id, 'points': points, 'combo': combo,
                                                  'rank_from': old_rank, 'rank_to': new_rank})
            conn.commit()

        verb = 'Bought' if action == 'buy' else 'Sold'
        return jsonify({'success': True, 'price': price, 'total': total,
                        'message': f'Order filled: {verb} {shares} {symbol} @ ${price:,.2f} (${total:,.2f})',
                        'reward': reward})

    @app.route('/finish', methods=['GET', 'POST'])
    def finish():
        with db() as conn, conn.cursor() as cur:
            init_user(cur)
            if request.method == 'GET':
                _, closed = clock(cur)
                conn.commit()
                if not closed:
                    return redirect(with_pid('/'))
                return qs.FINISHED_PAGE
            qs.finish_participant(cur, session['session_id'])
            log_event(cur, 'finished', {'pid': qs.get_pid()})
            conn.commit()
        return qs.FINISHED_PAGE

    @app.route('/api/research/report')
    def api_research_report():
        secret = request.args.get('secret') or request.headers.get('X-Report-Secret')
        expected = os.environ.get('REPORT_SECRET')
        if not expected or not hmac.compare_digest(secret or '', expected):
            return jsonify({'error': 'Unauthorized'}), 401
        fmt = (request.args.get('format') or 'csv').lower()
        info = stocks()
        rows_out = []
        with db() as conn, conn.cursor() as cur:
            cur.execute('''
                SELECT user_id, session_id, platform_type, initial_cash, current_cash, participant_id,
                       created_at, finished_at, app_version,
                       EXTRACT(EPOCH FROM (COALESCE(finished_at,
                           (SELECT MAX(c.timestamp) FROM clickstream c WHERE c.session_id = users.session_id),
                           created_at) - created_at)) AS active_seconds
                FROM users WHERE platform_type = %s ORDER BY user_id''', (mode,))
            users = cur.fetchall()
            for u in users:
                sid = u['session_id']
                cur.execute('''SELECT symbol, action, shares, price, total_cost, timestamp, tick_index,
                                      elapsed_seconds, pct_of_portfolio, points_awarded, previewed
                               FROM trades WHERE session_id = %s ORDER BY trade_id''', (sid,))
                trades = [dict(t) for t in cur.fetchall()]
                end_s = float(u['active_seconds'] or 0)
                if qs.SESSION_MINUTES > 0:
                    end_s = min(end_s, qs.SESSION_MINUTES * 60)
                cur.execute('SELECT symbol, shares FROM portfolio WHERE session_id = %s', (sid,))
                holdings = cur.fetchall()
                pos_val = sum(float(h['shares']) * qs.price_at(h['symbol'], info[h['symbol']]['base'],
                                                                info[h['symbol']]['vol'], end_s)
                              for h in holdings if h['symbol'] in info)
                cash = float(u['current_cash'])
                equity = cash + pos_val
                ini = float(u['initial_cash'])
                n = len(trades)
                high = sum(1 for t in trades if info.get(t['symbol'], {}).get('vol') == 'high')
                turnover = sum(float(t['total_cost']) for t in trades)
                cur.execute('SELECT COUNT(*) AS c FROM achievements WHERE session_id = %s', (sid,))
                badges = cur.fetchone()['c']
                rows_out.append({
                    'participant_id': u['participant_id'] or '', 'user_id': u['user_id'], 'session_id': sid,
                    'platform_type': u['platform_type'], 'app_version': u['app_version'] or 'v1',
                    'beginning_cash': ini, 'ending_cash': cash, 'ending_equity': round(equity, 2),
                    'pct_change': round((equity - ini) / ini * 100.0, 4) if ini else 0.0,
                    'trade_count': n,
                    'turnover': round(turnover, 2),
                    'high_vol_trade_share': round(high / n, 4) if n else 0,
                    'max_trade_pct_of_portfolio': max([float(t['pct_of_portfolio'] or 0) for t in trades] or [0]),
                    'points_total': sum(int(t['points_awarded'] or 0) for t in trades) if mode == 'gamified' else '',
                    'badges_unlocked': badges if mode == 'gamified' else '',
                    'started_at': str(u['created_at']), 'finished_at': str(u['finished_at'] or ''),
                    'active_minutes': round(end_s / 60.0, 2),
                    'trades_json': json.dumps(trades, default=str),
                })
        if fmt == 'json':
            return jsonify(rows_out)
        buf = io.StringIO()
        fields = list(rows_out[0].keys()) if rows_out else [
            'participant_id', 'user_id', 'session_id', 'platform_type', 'app_version', 'beginning_cash',
            'ending_cash', 'ending_equity', 'pct_change', 'trade_count', 'turnover', 'high_vol_trade_share',
            'max_trade_pct_of_portfolio', 'points_total', 'badges_unlocked', 'started_at', 'finished_at',
            'active_minutes', 'trades_json']
        w = csv.DictWriter(buf, fieldnames=fields)
        w.writeheader()
        w.writerows(rows_out)
        return Response(buf.getvalue(), mimetype='text/csv', headers={
            'Content-Disposition': f'attachment; filename="{mode}_research_report.csv"'})

    return app
