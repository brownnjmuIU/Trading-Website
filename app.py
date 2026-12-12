"""
One Render service, two study conditions, chosen by a URL parameter (same pattern as the
voice vs text chatbot):

    /?mode=gamified&pid=<ResponseID>      -> gamified_app_db.py   (v2: platform_core + gamification)
    /?mode=traditional&pid=<ResponseID>   -> traditional_app_db.py (v2: platform_core)

In v2 both condition apps come from platform_core.create_app(); this file only routes each request to one of them.

How the mode survives after the first page:
  1. Every link, redirect and fetch the apps make carries ?mode=...&pid=... (pid_param() in
     qualtrics_support.py). This works even when the browser blocks cookies in the iframe.
  2. Backup: a small "trading_mode" cookie set on the first request.
A request with neither (someone opening the bare URL) gets a short "invalid link" page.

Each condition gets its own session cookie name, so a tester who opens both conditions in
one browser never mixes the two (each app keeps its own session_id / user_id).

Start command on Render:  gunicorn ... app:application
"""
import os
from http.cookies import SimpleCookie
from urllib.parse import parse_qs

import gamified_app_db
import traditional_app_db

MODES = {
    'gamified': gamified_app_db.app,
    'traditional': traditional_app_db.app,
}

for _name, _app in MODES.items():
    _app.config['STUDY_MODE'] = _name                     # read by qs.pid_param()
    _app.config['SESSION_COOKIE_NAME'] = f'{_name}_session'

MODE_COOKIE = 'trading_mode'
_SECURE = bool(os.environ.get('RENDER') or os.environ.get('FLASK_ENV') == 'production')

_INVALID_LINK = b'''<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Invalid link</title>
<style>body{font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;
min-height:100vh;margin:0;background:#f8fafc;color:#0f172a}.box{max-width:460px;padding:28px;
border:1px solid #e2e8f0;border-radius:12px;background:#fff;text-align:center}p{color:#475569}</style>
</head><body><div class="box"><h1 style="font-size:20px">This link is missing its study condition</h1>
<p>Please open the trading platform from the survey link you were given.</p></div></body></html>'''


def _mode_from(environ):
    """(mode, came_from_url). URL parameter wins; the cookie is only a fallback."""
    query = parse_qs(environ.get('QUERY_STRING', ''))
    mode = (query.get('mode') or [''])[0]
    if mode in MODES:
        return mode, True
    cookie = SimpleCookie()
    try:
        cookie.load(environ.get('HTTP_COOKIE', ''))
    except Exception:
        pass
    if MODE_COOKIE in cookie and cookie[MODE_COOKIE].value in MODES:
        return cookie[MODE_COOKIE].value, False
    return None, False


def application(environ, start_response):
    path = environ.get('PATH_INFO', '')

    # Render health check: no database work, so a slow database never fails the deploy.
    if path == '/health':
        start_response('200 OK', [('Content-Type', 'text/plain')])
        return [b'ok']

    # Both apps serve the same static/ folder; either can answer.
    if path.startswith('/static/'):
        return gamified_app_db.app(environ, start_response)

    mode, from_url = _mode_from(environ)
    if not mode:
        start_response('400 Bad Request', [('Content-Type', 'text/html; charset=utf-8'),
                                           ('Content-Length', str(len(_INVALID_LINK)))])
        return [_INVALID_LINK]

    target = MODES[mode]
    if not from_url:
        return target(environ, start_response)

    cookie = f'{MODE_COOKIE}={mode}; Path=/; HttpOnly'
    cookie += '; Secure; SameSite=None' if _SECURE else '; SameSite=Lax'

    def _start(status, headers, exc_info=None):
        return start_response(status, list(headers) + [('Set-Cookie', cookie)], exc_info)

    return target(environ, _start)


# Some hosts look for "app" by default.
app = application
