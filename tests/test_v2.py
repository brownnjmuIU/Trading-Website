"""v2 checks: live quotes, chart path, order flow, gamification, identical base screen.
Run: DATABASE_URL=postgresql://postgres@/trading?host=/tmp&port=5555 python3 -m pytest -q tests"""
import os
import re

import psycopg
from werkzeug.test import Client

import app as dispatcher
import gamification as gm
import qualtrics_support as qs


def client(mode, pid):
    c = Client(dispatcher.application, use_cookies=False)
    base = f'mode={mode}&pid={pid}'
    assert c.get('/?' + base).status_code == 200
    return c, base


def q(sql, *args):
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


# ---- market ----------------------------------------------------------------------------------
def test_path_matches_v1_price_function():
    for sym, base, vol in (('AAPL', 325.12, 'low'), ('GOOGL', 123.26, 'high'), ('X', 50, 'medium')):
        for secs in (0, 29, 30, 95, 600, 3600):
            assert qs.price_path(sym, base, vol, secs)[-1] == qs.price_at(sym, base, vol, secs)
            assert len(qs.price_path(sym, base, vol, secs)) == qs.tick_index(secs) + 1


def test_quotes_endpoint_live_fields():
    c, base = client('traditional', 'R_v2Quotes0001')
    d = c.get('/api/quotes?' + base).get_json()
    assert d['closed'] is False and d['timing']['tick'] == 0
    assert 0 < d['timing']['next_tick_in'] <= qs.PRICE_STEP_SECONDS
    qt = d['quotes'][0]
    for k in ('symbol', 'last', 'prev_close', 'open', 'high', 'low', 'bid', 'ask', 'volume', 'spark', 'vol'):
        assert k in qt
    assert qt['bid'] <= qt['last'] <= qt['ask']


def test_chart_today_is_the_real_path_and_3m_joins_it():
    c, base = client('traditional', 'R_v2Chart00001')
    q("update users set created_at = created_at - interval '5 minutes' where participant_id = 'R_v2Chart00001'")
    d = c.get('/api/chart-data?symbol=TSLA&range=1D&' + base).get_json()
    quotes = {x['symbol']: x for x in c.get('/api/quotes?' + base).get_json()['quotes']}
    assert len(d['prices']) == 11 and d['prices'][-1] == quotes['TSLA']['last']
    h = c.get('/api/chart-data?symbol=TSLA&range=3M&' + base).get_json()
    assert h['candles'][-1][1] == d['prev_close'] == d['prices'][0]


# ---- orders ----------------------------------------------------------------------------------
def test_buy_sell_and_logging_columns():
    c, base = client('traditional', 'R_v2Order00001')
    r = c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 10, 'action': 'buy', 'previewed': True}).get_json()
    assert r['success'] and r['reward'] is None
    r = c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 11, 'action': 'sell'}).get_json()
    assert not r['success'] and 'at most 10' in r['message']
    r = c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 10, 'action': 'sell'}).get_json()
    assert r['success']
    rows = q("""select t.action, t.tick_index, t.pct_of_portfolio, t.points_awarded, t.previewed, u.app_version
                from trades t join users u using (user_id) where u.participant_id = 'R_v2Order00001' order by trade_id""")
    assert [r[0] for r in rows] == ['BUY', 'SELL']
    assert rows[0][1] == 0 and float(rows[0][2]) > 0 and rows[0][3] is None and rows[0][4] is True
    assert rows[0][5] == 'v2'
    st = c.get('/api/state?' + base).get_json()
    assert st['trade_count'] == 2 and st['account']['positions'] == [] and 'game' not in st


def test_insufficient_cash_and_bad_input():
    c, base = client('traditional', 'R_v2Order00002')
    assert not c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 100000, 'action': 'buy'}).get_json()['success']
    assert not c.post('/trade?' + base, json={'symbol': 'NOPE', 'shares': 1, 'action': 'buy'}).get_json()['success']
    assert not c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 'abc', 'action': 'buy'}).get_json()['success']


def test_events_whitelisted():
    c, base = client('gamified', 'R_v2Event00001')
    assert c.post('/api/event?' + base, json={'type': 'leaderboard_view', 'data': {'tab': 'x'}}).status_code == 200
    assert c.post('/api/event?' + base, json={'type': 'drop_table'}).status_code == 400
    assert q("select count(*) from clickstream c join users u using (session_id) where u.participant_id='R_v2Event00001' and event_type='leaderboard_view'")[0][0] == 1


def test_finish_blocks_trading():
    c, base = client('gamified', 'R_v2Finish0001')
    c.post('/finish?' + base)
    r = c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 1, 'action': 'buy'}).get_json()
    assert not r['success'] and r.get('closed')


# ---- gamification ----------------------------------------------------------------------------
def test_gamified_trade_awards_points_badges_rank():
    c, base = client('gamified', 'R_v2Game000001')
    st = c.get('/api/state?' + base).get_json()
    assert st['game']['points'] == 0 and st['game']['badges_unlocked'] == 1      # Account Opened
    r = c.post('/trade?' + base, json={'symbol': 'GOOGL', 'shares': 300, 'action': 'buy'}).get_json()  # high vol, ~37%
    rw = r['reward']
    assert rw['points'] == 100 + 75 and {b['name'] for b in rw['badges']} >= {'First Trade', 'Risk Taker', 'Big Bet'}
    r2 = c.post('/trade?' + base, json={'symbol': 'GOOGL', 'shares': 10, 'action': 'sell'}).get_json()['reward']
    assert any(lbl.startswith('Combo') for lbl, _ in r2['breakdown'])
    assert 'Day Trader' in {b['name'] for b in r2['badges']}
    st = c.get('/api/state?' + base).get_json()['game']
    assert st['points'] == rw['points'] + r2['points']
    names = {r[0] for r in q("select achievement_name from achievements a join users u using (session_id) where u.participant_id='R_v2Game000001'")}
    assert {'Account Opened', 'First Trade', 'Risk Taker', 'Big Bet', 'Day Trader'} <= names


def test_score_rules_reward_activity_not_profit():
    p, _, _ = gm.score_trade({'vol': 'low', 'pct_of_portfolio': 1, 'elapsed_seconds': 0}, [])
    assert p == gm.BASE_POINTS
    hist = [{'elapsed_seconds': 0}, {'elapsed_seconds': 50}]
    p2, _, combo = gm.score_trade({'vol': 'low', 'pct_of_portfolio': 1, 'elapsed_seconds': 100}, hist)
    assert combo == 3 and p2 == gm.BASE_POINTS + 2 * gm.COMBO_BONUS_PER_STEP


def test_leaderboard_moves_and_has_someone_to_chase():
    lb0 = gm.leaderboard(0, 0)
    assert lb0['rank'] > 15 and lb0['gap'] > 0
    assert gm.leaderboard(0, 10)['rows'][0]['points'] > lb0['rows'][0]['points']
    assert gm.leaderboard(10 ** 6, 5)['rank'] == 1


def _strip_game(html):
    html = re.sub(r'\{%.*?%\}', '', html)
    return html


def test_base_screen_identical_except_gamification():
    """The rendered traditional page must equal the gamified page with the gamified-only blocks removed."""
    t = Client(dispatcher.application).get('/?mode=traditional').text
    g = Client(dispatcher.application).get('/?mode=gamified').text
    norm = lambda s: re.sub(r"gamified: (true|false)", "G", re.sub(r'mode[-=:"\s]*(traditional|gamified)', "MODE", s))
    # remove gamified-only markup (everything the template wraps in {% if gamified %})
    src = open(os.path.join(os.path.dirname(__file__), '..', 'templates', 'platform.html')).read()
    blocks = re.findall(r'\{% if gamified %\}(.*?)\{% endif %\}', src, flags=re.S)
    assert len(blocks) >= 4
    for b in blocks:
        b = b.strip()
        if '{{' in b or '{%' in b:
            continue
        assert b in g and b not in t
    g_stripped = g
    for b in blocks:
        g_stripped = g_stripped.replace(b.strip(), '')
    squash = lambda s: re.sub(r'\s+', ' ', norm(s))
    # the CSS link line has a template expression, strip it from both
    g_stripped = re.sub(r'<link rel="stylesheet" href="/static/gamified_layer.css[^>]*>', '', g_stripped)
    assert squash(t) == squash(g_stripped)


# ---- final review additions (12/12) ----------------------------------------------------------
def test_frame_policy_allows_qualtrics():
    r = Client(dispatcher.application).get('/?mode=traditional&pid=R_v2Frame00001')
    assert 'frame-ancestors' in r.headers.get('Content-Security-Policy', '')
    assert 'qualtrics.com' in r.headers['Content-Security-Policy']


def test_time_limit_closes_session(monkeypatch):
    monkeypatch.setattr(qs, 'SESSION_MINUTES', 1)
    c, base = client('gamified', 'R_v2Timer00001')
    q("update users set created_at = created_at - interval '2 minutes' where participant_id = 'R_v2Timer00001'")
    assert c.get('/api/quotes?' + base).get_json()['closed'] is True
    r = c.post('/trade?' + base, json={'symbol': 'AAPL', 'shares': 1, 'action': 'buy'}).get_json()
    assert r.get('closed') and not r['success']
    assert c.get('/?' + base).status_code == 302


def test_report_has_v2_columns(monkeypatch):
    monkeypatch.setenv('REPORT_SECRET', 's3cret')
    c, base = client('gamified', 'R_v2Report0001')
    c.post('/trade?' + base, json={'symbol': 'TSLA', 'shares': 5, 'action': 'buy'})
    rows = Client(dispatcher.application).get('/api/research/report?mode=gamified&format=json&secret=s3cret').get_json()
    me = next(r for r in rows if r['participant_id'] == 'R_v2Report0001')
    assert me['app_version'] == 'v2' and me['trade_count'] == 1 and me['points_total'] > 0 and me['badges_unlocked'] >= 2
