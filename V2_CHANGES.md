# Trading platform v2 (Week 13)

v2 rebuilds the participant-facing screen for both conditions. The Qualtrics setup (iframe URL,
`?mode=`, `?pid=`, Finish button, research report) works exactly as in v1.

## What changed and why

| Change | Why |
|---|---|
| One codebase for both conditions (`platform_core.py`, one template `templates/platform.html`, one stylesheet `static/platform.css`) | v1 had two different apps and layouts, a confound. Now the gamified page is the traditional page plus the blocks wrapped in `{% if gamified %}` and `static/gamified_layer.css`. A test (`test_base_screen_identical_except_gamification`) fails if anything else differs. |
| Same name in both conditions: "Paper Trading Desk" | v1 used "TradeStation Pro" (a real brokerage's name) vs "TradeFlex". |
| Live quotes without reloading (`/api/quotes`), polled once per price tick, with green/red flashes | v1 prices only changed on page reload, so participants could not time trades. |
| "Today" chart = the exact prices the participant has seen; "3 months" daily candles end at the previous close | v1's chart was generated separately and did not match the live price path. Volume was re-randomized each load. |
| Quote panel: bid/ask, open, previous close, day high/low, volume, volatility level | Enough information to make an informed decision, like a real brokerage quote page. |
| Order ticket with estimated total, cash after order, % of portfolio, then a Preview step | Standard brokerage flow. Both conditions get it (unless `GAMIFIED_ONE_TAP=1`). |
| Positions, Order history, Balances tabs; session timer if `SESSION_MINUTES` > 0 | |
| Removed: fake static market indices strip, "buying power = 2x cash", light/dark toggle | Static numbers that never move look broken; margin is not supported. |

## Gamified layer (`gamification.py`, all numbers tunable at the top)

Rewards activity and risk, never performance:
- **Points** per trade: 50 base, x2 for high-volatility stocks (x1.25 medium), +30 / +75 when the trade is 10% / 25%+ of the portfolio, +15 per step for a combo (next trade within 90 s, up to x6).
- **Levels**: Rookie, Trader (250), Pro (750), Elite (1500), Master (2500), Legend (4000), with an XP bar in the header.
- **Badges (8)**: Account Opened (free, endowed progress), First Trade, Risk Taker, Hot Hand (3 trades in 2 min), Big Bet (25%+ in one trade), Day Trader (buy then sell same stock), Active Trader (10 trades), Market Mover (25). Locked badges show progress bars; a "Next badge" card shows the closest one.
- **Leaderboard** ranked by points, 24 fictitious traders whose points keep rising over time, "X pts to pass NAME", mini board always visible.
- **Feedback**: points popup with breakdown, level-up and rank-up messages, confetti on every fill (more on badge/level).
- Optional `GAMIFIED_ONE_TAP=1`: gamified skips the order preview. Off by default; Nick's call.

## Data (add-only, v1 keeps working on the same tables)

- `users.app_version` = 'v2'
- `trades`: `tick_index`, `elapsed_seconds`, `pct_of_portfolio`, `points_awarded`, `previewed`
- `achievements`: badge unlocks (gamified)
- `clickstream` new events: `trade_attempt`, `trade_completed`, `points_awarded`, `badge_unlocked`, `reward_shown`, `order_preview`, `order_cancel`, `order_side`, `symbol_select`, `chart_range`, `tab_view`, `leaderboard_view`, `badges_view`, `search`, `visibility_hidden/visible`
- Research report adds: `app_version`, `turnover`, `high_vol_trade_share`, `max_trade_pct_of_portfolio`, `points_total`, `badges_unlocked`

## Run locally

```
pip install -r requirements.txt
DATABASE_URL=... python -m gunicorn app:application   # or: python gamified_app_db.py
open http://localhost:8000/?mode=traditional&pid=R_test1
```
Tip for testing: `PRICE_STEP_SECONDS=5` makes prices move faster.

Tests (need a local Postgres): `DATABASE_URL=postgresql://... python -m pytest -q tests` (23 tests).

## Deploy (switch the existing service to v2)

Code is on branch `trading-platform-v2` of `brownnjmuIU/Trading-Website`. The v1 branch `qualtrics-trading-platform` is unchanged, so rolling back is switching the branch back.

1. Render dashboard > service `trading-study` > Settings > Build & Deploy > **Branch** > `trading-platform-v2` > Save. Render redeploys.
   - The service was created from a Blueprint. If the Branch field is locked, change it under **Blueprints > (this Blueprint) > Settings > Branch** instead.
   - No env var changes needed. Optional new one: `GAMIFIED_ONE_TAP` (default `0`).
2. Wait for the deploy to finish. Then open `https://trading-study-9seg.onrender.com/?mode=traditional&pid=R_test_v2a` and `...?mode=gamified&pid=R_test_v2b`, and place a trade in each.
3. Preview the Qualtrics survey (SV_0Ofb60bA8VwEIPc) once per condition. Nothing changes in Qualtrics: same URL, same `?mode=`/`?pid=`, same Finish/Next JavaScript. Optionally raise the iframe height to 900px.
4. Check Supabase: new `users` rows have `app_version = 'v2'`, and `trades` rows have `tick_index` and `pct_of_portfolio` filled in.
5. Delete test rows before real data collection.

Rollback: set the branch back to `qualtrics-trading-platform`. v1 runs fine on the v2 database columns, because they are add-only.
