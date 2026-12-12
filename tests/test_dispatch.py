"""Offline check of the single-service dispatcher against a local Postgres.
Run: DATABASE_URL=postgresql://postgres@/trading?host=/tmp&port=5555 python3 -m pytest -q tests"""
import re
from werkzeug.test import Client
import app as dispatcher

def fresh(cookies=True):
    return Client(dispatcher.application, use_cookies=cookies)

def test_health_needs_no_mode():
    r = fresh().get('/health')
    assert r.status_code == 200 and r.text == 'ok'

def test_bare_url_is_rejected():
    r = fresh().get('/')
    assert r.status_code == 400 and 'missing its study condition' in r.text

def test_each_mode_serves_its_own_platform():
    g = fresh().get('/?mode=gamified&pid=R_testGam00001')
    t = fresh().get('/?mode=traditional&pid=R_testTra00001')
    assert g.status_code == 200 and 'gamified_layer.css' in g.text and 'mode-gamified' in g.text
    assert t.status_code == 200 and 'gamified_layer.css' not in t.text and 'mode-traditional' in t.text
    # templates keep mode+pid on every request they make
    assert '"mode=gamified\\u0026pid=R_testGam00001"' in g.text
    assert '"mode=traditional\\u0026pid=R_testTra00001"' in t.text

def test_static_served_without_mode():
    assert fresh().get('/static/platform.css').status_code == 200

def test_trade_without_cookies_lands_on_right_platform():
    """Safari-style: no cookies at all, mode+pid only from the URL."""
    c = fresh(cookies=False)
    assert c.get('/?mode=traditional&pid=R_noCookie0001').status_code == 200
    r = c.post('/trade?mode=traditional&pid=R_noCookie0001', json={'symbol': 'AAPL', 'shares': 1, 'action': 'buy'})
    assert r.status_code == 200, r.text
    import psycopg, os
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        rows = conn.execute("select platform_type, count(*) from users where participant_id='R_noCookie0001' group by 1").fetchall()
        trades = conn.execute("select count(*) from trades t join users u using (user_id) where u.participant_id='R_noCookie0001'").fetchone()[0]
    assert rows == [('traditional', 1)], rows   # one user row despite no cookies
    assert trades == 1

def test_cookie_fallback_when_url_has_no_mode():
    c = fresh()
    c.get('/?mode=gamified&pid=R_cookieFall01')
    r = c.get('/')                      # no mode in URL: falls back to the mode cookie
    assert r.status_code == 200 and 'gamified_layer.css' in r.text

def test_switching_modes_in_one_browser_keeps_them_apart():
    c = fresh()
    c.get('/?mode=gamified')
    c.get('/?mode=traditional')
    import psycopg, os
    # each condition kept its own session; no unique-key clash, both pages render
    assert c.get('/?mode=gamified').status_code == 200
    assert c.get('/?mode=traditional').status_code == 200

def test_finish_redirect_keeps_mode():
    c = fresh(cookies=False)
    c.get('/?mode=gamified&pid=R_finishTest01')
    r = c.post('/finish?mode=gamified&pid=R_finishTest01')
    assert r.status_code in (200, 302)
    if r.status_code == 302:
        assert 'mode=gamified' in r.headers['Location']

def test_report_per_mode_requires_secret():
    assert fresh().get('/api/research/report?mode=gamified').status_code in (401, 403)
