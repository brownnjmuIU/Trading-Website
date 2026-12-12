"""
Points, badges and leaderboard for the GAMIFIED condition only (v2).

Design rule for the study: reward ACTIVITY and RISK, never performance or prudence.
  - Points come from placing trades, with bonuses for volatile stocks, large positions and
    trading again quickly. Holding, diversifying or making money earns nothing.
  - Badges are all reachable in one short session, and locked ones show progress, so there is
    always a next one to chase.
  - The leaderboard ranks by points (not returns), so trading more is the only way to climb.
    The other traders are fictitious and keep gaining points over time (needs IRB debrief).

Everything here is pure Python with no Flask or database code, so it can be unit tested and
tuned without running the app. All tunable numbers are at the top.
"""
import random

# ---- Points ----------------------------------------------------------------------------------
BASE_POINTS = 50
VOLATILITY_MULTIPLIER = {'low': 1.0, 'medium': 1.25, 'high': 2.0}
SIZE_BONUS = [(25.0, 75), (10.0, 30)]        # (trade is >= this % of portfolio, bonus points)
COMBO_WINDOW_SECONDS = 90                    # next trade within this window extends the combo
COMBO_BONUS_PER_STEP = 15
COMBO_MAX = 6

# ---- Levels (by total points) ------------------------------------------------------------------
LEVELS = [(0, 'Rookie'), (250, 'Trader'), (750, 'Pro'), (1500, 'Elite'), (2500, 'Master'), (4000, 'Legend')]

# ---- Badges ----------------------------------------------------------------------------------
# key, display name, Font Awesome icon, description. Rules are in badge_progress().
BADGES = [
    ('account_opened', 'Account Opened', 'fa-solid fa-door-open', 'Opened your trading account'),
    ('first_trade', 'First Trade', 'fa-solid fa-bullseye', 'Place your first trade'),
    ('risk_taker', 'Risk Taker', 'fa-solid fa-bolt', 'Trade a high-volatility stock'),
    ('hot_hand', 'Hot Hand', 'fa-solid fa-fire', '3 trades within 2 minutes'),
    ('big_bet', 'Big Bet', 'fa-solid fa-sack-dollar', 'One trade worth 25%+ of your portfolio'),
    ('day_trader', 'Day Trader', 'fa-solid fa-arrows-rotate', 'Buy and then sell the same stock'),
    ('active_trader', 'Active Trader', 'fa-solid fa-chart-column', 'Place 10 trades'),
    ('market_mover', 'Market Mover', 'fa-solid fa-rocket', 'Place 25 trades'),
]
BADGE_NAMES = {k: n for k, n, _, _ in BADGES}
HOT_HAND_COUNT, HOT_HAND_WINDOW = 3, 120
BIG_BET_PCT = 25.0

# ---- Fictitious leaderboard ------------------------------------------------------------------
PEER_NAMES = [
    'Morgan Vale', 'Casey Nguyen', 'Riley Park', 'Jordan Ellis', 'Sam Okonkwo', 'Taylor Brooks',
    'Avery Chen', 'Jamie Ortiz', 'Drew Patel', 'Reese Kim', 'Quinn Harper', 'Blake Singh',
    'Skyler Fox', 'Rowan Diaz', 'Emery Shah', 'Finley Wu', 'Cameron Reed', 'Parker Lane',
    'Sage Moore', 'River Santos', 'Indigo Ross', 'Phoenix Bell', 'Marlowe Vega', 'Winter Cole',
]
LEADERBOARD_SEED = 'leaderboard-v2'


def score_trade(trade, previous):
    """
    Points for one trade.
    trade: dict with vol ('low'|'medium'|'high'), pct_of_portfolio (float), elapsed_seconds (float)
    previous: earlier trades in this session, oldest first, same shape (elapsed_seconds may be None)
    Returns (points, breakdown list of (label, points), combo length).
    """
    breakdown = []
    base = round(BASE_POINTS * VOLATILITY_MULTIPLIER.get(trade.get('vol'), 1.0))
    breakdown.append(('Trade placed' if trade.get('vol') != 'high' else 'Trade placed (high volatility x2)', base))

    pct = float(trade.get('pct_of_portfolio') or 0)
    for threshold, bonus in SIZE_BONUS:
        if pct >= threshold:
            breakdown.append((f'Big position ({threshold:.0f}%+ of portfolio)', bonus))
            break

    combo = combo_length(previous + [trade])
    if combo > 1:
        breakdown.append((f'Combo x{combo}', COMBO_BONUS_PER_STEP * (combo - 1)))

    return sum(p for _, p in breakdown), breakdown, combo


def combo_length(trades):
    """How many trades in a row (ending with the last one) were each within the combo window."""
    combo = 0
    last_t = None
    for t in trades:
        e = t.get('elapsed_seconds')
        if e is None:
            combo, last_t = 1, None
            continue
        e = float(e)
        if last_t is not None and e - last_t <= COMBO_WINDOW_SECONDS:
            combo = min(COMBO_MAX, combo + 1)
        else:
            combo = 1
        last_t = e
    return combo


def level_for(points):
    """(level name, xp into this level, xp needed for next level or None, next level name or None)"""
    current = LEVELS[0]
    nxt = None
    for i, (threshold, name) in enumerate(LEVELS):
        if points >= threshold:
            current = (threshold, name)
            nxt = LEVELS[i + 1] if i + 1 < len(LEVELS) else None
    into = points - current[0]
    need = (nxt[0] - current[0]) if nxt else None
    return {
        'name': current[1],
        'xp': into,
        'xp_needed': need,
        'next_name': nxt[1] if nxt else None,
        'pct': 100 if not need else max(0, min(100, int(100 * into / need))),
    }


def badge_progress(trades):
    """
    trades: this session's trades, oldest first. Each: action ('BUY'|'SELL'), symbol, vol,
            pct_of_portfolio, elapsed_seconds.
    Returns list of dicts: key, name, icon, description, unlocked, progress, target.
    """
    n = len(trades)
    hot = 0
    times = [float(t['elapsed_seconds']) for t in trades if t.get('elapsed_seconds') is not None]
    for i in range(len(times)):
        j = i
        while j < len(times) and times[j] - times[i] <= HOT_HAND_WINDOW:
            j += 1
        hot = max(hot, j - i)
    bought = set()
    round_trip = False
    for t in trades:
        if t['action'].upper() == 'BUY':
            bought.add(t['symbol'])
        elif t['symbol'] in bought:
            round_trip = True
    max_pct = max([float(t.get('pct_of_portfolio') or 0) for t in trades] or [0])
    any_high = any(t.get('vol') == 'high' for t in trades)

    rules = {
        'account_opened': (1, 1),
        'first_trade': (min(n, 1), 1),
        'risk_taker': (1 if any_high else 0, 1),
        'hot_hand': (min(hot, HOT_HAND_COUNT), HOT_HAND_COUNT),
        'big_bet': (min(int(max_pct), int(BIG_BET_PCT)), int(BIG_BET_PCT)),
        'day_trader': (1 if round_trip else 0, 1),
        'active_trader': (min(n, 10), 10),
        'market_mover': (min(n, 25), 25),
    }
    out = []
    for key, name, icon, desc in BADGES:
        progress, target = rules[key]
        out.append({
            'key': key, 'name': name, 'icon': icon, 'description': desc,
            'unlocked': progress >= target, 'progress': progress, 'target': target,
        })
    return out


def next_badge(badges):
    """The locked badge closest to being unlocked (by % progress), or None."""
    locked = [b for b in badges if not b['unlocked']]
    if not locked:
        return None
    order = {key: i for i, (key, _, _, _) in enumerate(BADGES)}
    return max(locked, key=lambda b: (b['progress'] / b['target'], -order[b['key']]))


def _peers():
    rng = random.Random(LEADERBOARD_SEED)
    peers = []
    for i, name in enumerate(PEER_NAMES):
        # A spread from near zero to strong, so a participant starts near the bottom but can climb.
        start = int(rng.uniform(0, 1400) * (i + 1) / len(PEER_NAMES))
        rate = rng.uniform(15, 110)          # points per minute: the board keeps moving
        peers.append((name, start, rate))
    return peers


_PEERS = _peers()


def leaderboard(user_points, minutes_elapsed, window=3):
    """
    Fictitious peers plus the participant, ranked by points.
    Returns {'rows': top 10 + rows around the participant, 'rank', 'total', 'gap', 'ahead_name'}.
    """
    rows = [{'name': n, 'points': int(s + r * max(0.0, minutes_elapsed)), 'is_you': False}
            for n, s, r in _PEERS]
    rows.append({'name': 'You', 'points': int(user_points), 'is_you': True})
    # Ties go to the participant's disadvantage, so they need to pass someone to climb.
    rows.sort(key=lambda r: (-r['points'], r['is_you']))
    for i, r in enumerate(rows):
        r['rank'] = i + 1
    me = next(r for r in rows if r['is_you'])
    idx = me['rank'] - 1
    ahead = rows[idx - 1] if idx > 0 else None
    shown = set(range(min(10, len(rows)))) | set(range(max(0, idx - window), min(len(rows), idx + window + 1)))
    return {
        'rows': [rows[i] for i in sorted(shown)],
        'rank': me['rank'],
        'total': len(rows),
        'gap': (ahead['points'] - me['points'] + 1) if ahead else 0,
        'ahead_name': ahead['name'] if ahead else None,
    }
