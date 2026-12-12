# Qualtrics Trading Platform

Two simulated trading platforms for a between-subjects study, embedded in a Qualtrics survey. Both run from **one** Render service (`trading-study`); the URL parameter `mode` picks the condition, the same way the voice vs text chatbot works:

| Condition | URL | App file |
|---|---|---|
| Gamified | `https://<service>.onrender.com/?mode=gamified&pid=<ResponseID>` | `gamified_app_db.py` |
| Traditional | `https://<service>.onrender.com/?mode=traditional&pid=<ResponseID>` | `traditional_app_db.py` |

`app.py` routes each request to the right app. A link with no `mode` shows an "invalid link" page.

> **v2 (Week 13, Dec 2026):** the trading screens were rebuilt from one shared codebase (`platform_core.py`, `templates/platform.html`). See `V2_CHANGES.md`. Everything in this guide (URLs, `?mode=`, `?pid=`, the iframe, the Finish button JavaScript, the research report) works the same in v2. The table below describes the v1 Qualtrics changes, which v2 keeps.

This started as a copy of the `Trading-Website` repo (April 2026 version) with the minimum changes needed for Qualtrics.

## What changed from Trading-Website

| Change | Why | Where |
|---|---|---|
| Apps accept `?pid=` and save it as `users.participant_id` | Lets you join each person's trades to their Qualtrics response | `qualtrics_support.py`, `init_user()` in both apps |
| A participant is found again by `pid` even if the browser drops the cookie | Safari and some other browsers block cookies inside iframes. Without this, one person's trades would be split across several "users" | `attach_participant()` |
| Session cookie set to `SameSite=None; Secure` in production | Needed for the cookie to work inside the Qualtrics iframe | `configure_app()` |
| Fixed, seeded price path for each participant | Prices used to be re-rolled around the base price on every page load and shared by everyone, so refreshing gave a new price and one person could move prices for all. Now everyone, in both conditions, sees the same market over time, counted from when they started | `price_at()` |
| **Finish trading** button and `/finish` page | Ends trading, records `finished_at`, and signals Qualtrics to show the Next button | both templates, `/finish` route |
| Optional time limit (`SESSION_MINUTES`) | Stops trading after N minutes | `is_closed()` |
| Removed **Reset portfolio (Demo)** from the traditional app | It deleted trade history, and only one condition had it | `traditional.html`, `traditional_app_db.py` |
| Research export adds `participant_id`, `started_at`, `finished_at`, `active_minutes` | Used for the analysis merge. Ending equity is now valued at the participant's own prices when they finished | `/api/research/report` |
| One service for both conditions (`app.py`); `?mode=` picks the platform and stays on every request with `?pid=` | Half the hosting cost and one URL to manage; works even when the iframe blocks cookies | `app.py`, `pid_param()` |
| Added `.gitignore` (includes `.env`) | Keeps database credentials out of GitHub | `.gitignore` |
| Supabase support: prepared statements off; row-level security on for all tables | Works with Supabase's transaction pooler; blocks the public Data API from reaching participant data | `get_db_connection()` in both apps, `migrate_db()` |

Every change in the code is marked with a `# Qualtrics:` comment.

## 0. Set up the Supabase database

Both conditions share one Supabase project (`trading-study`), told apart by the `platform_type` column. They create their own tables on first start, so there's no SQL to run.

1. Create a Supabase project. Note the database password you choose.
2. Click **Connect** (top of the dashboard). Under **Transaction pooler**, copy the connection string. It looks like:
   `postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres`
   - Use the **pooler** string, not the "Direct connection" one. The direct address is IPv6-only on most plans, and Render can't reach it.
   - The apps are already set up for the transaction pooler (prepared statements are turned off).
3. Use that string as `DATABASE_URL` on the Render service (step 1 below).
4. Recommended: in **Project Settings → Database**, turn on **Enforce SSL**.
5. After the first deploy, open **Advisors → Security Advisor**. It should show no "RLS disabled" warnings. The apps turn on row-level security for every table, which blocks Supabase's public Data API from reaching participant data. The apps themselves aren't affected.

**Viewing data:** the **Table Editor** shows the `users`, `trades` and `clickstream` tables, and the **SQL Editor** can export any query to CSV. The `/api/research/report` download (step 3) still works too.

**Free-plan note:** free Supabase projects pause after about a week with no activity. Upgrade or open the dashboard before data collection so the database is awake when participants arrive.

## 1. Deploy the app

1. Push this folder to a new GitHub repo. Check first that `.env` is **not** included.
2. On Render, create a Blueprint from `render.yaml`. This creates one web service, `trading-study`, on the $7/month plan.
3. Set environment variables on the service:
   - `DATABASE_URL`: the Supabase **transaction pooler** string from step 0
   - `REPORT_SECRET`: a long random password (32+ characters) for downloading the data
   - `FRAME_ANCESTORS` (optional): only needed if your survey runs on a custom domain instead of `*.qualtrics.com`. Example: `'self' https://*.qualtrics.com https://survey.youruni.edu`
   - `PRICE_SEED`: one value for the whole study (default `qualtrics-study-1`), so both conditions see the same market
   - `SESSION_MINUTES`: for example `15`, or `0` for no limit (participant clicks Finish)
   - `PRICE_STEP_SECONDS`: how often prices change (default `30`)
4. Open `/?mode=gamified` and `/?mode=traditional` in a browser and check that each loads the right platform.

> Prices change only when the page reloads, and the page reloads after every trade. Each tick moves a stock by up to ±2% (high volatility), ±1% (medium) or ±0.5% (low). You can change these values in `STEP_VOLATILITY` in `qualtrics_support.py`.

## 2. Build the Qualtrics survey

### Survey Flow
```
Embedded Data:  (none needed; ResponseID is built in)
[Your pre-task blocks]
Randomizer: randomly present 1 of the following elements, Evenly Present ✔
    Embedded Data: condition = gamified
    Embedded Data: condition = traditional
Block: Trading Task
[Your post-task blocks]
```

### Trading Task block
Add one **Text / Graphic** question. Click **Rich Content Editor → HTML View** and paste:

```html
<p>Use the trading platform below. When you are done, click <strong>Finish trading</strong>, then click Next.</p>
<iframe src="https://<service>.onrender.com/?mode=${e://Field/condition}&pid=${e://Field/ResponseID}"
        style="width:100%; height:900px; border:1px solid #ddd; border-radius:8px;"></iframe>
<p style="font-size:13px;color:#666">If the platform does not load,
<a href="https://<service>.onrender.com/?mode=${e://Field/condition}&pid=${e://Field/ResponseID}" target="_blank">open it in a new tab</a>,
then return here when finished.</p>
```

Then on the same question, open **Add JavaScript**. Replace the contents with the code below. It hides Next until the participant clicks Finish trading:

```javascript
Qualtrics.SurveyEngine.addOnload(function () {
    var q = this;
    q.hideNextButton();
    window.addEventListener('message', function (e) {
        if (e.data && e.data.type === 'trading_finished') {
            q.showNextButton();
        }
    });
    // Safety valve: show Next after 30 minutes regardless (e.g. new-tab fallback users)
    setTimeout(function () { q.showNextButton(); }, 30 * 60 * 1000);
});
```

Optional: add a **Timing** question to this block to record time on the page.

### Layout tips
- Use a wide survey layout (Look & Feel → Layout "Simple" or "Flat", with a large max width). The trading screens are designed for a desktop browser.
- Consider adding a desktop-only check or notice at the start of the survey.

## 3. Get the data and merge

1. **Qualtrics:** Data & Analysis → Export → CSV. It includes `ResponseID` and `condition`.
2. **Trading data:** download one CSV per condition from the same service. Send the password as a header, not in the URL, so it doesn't end up in server logs or browser history:
   ```
   curl -H "X-Report-Secret: <REPORT_SECRET>" "https://<service>.onrender.com/api/research/report?mode=gamified" -o gamified.csv
   curl -H "X-Report-Secret: <REPORT_SECRET>" "https://<service>.onrender.com/api/research/report?mode=traditional" -o traditional.csv
   ```
3. Merge on `ResponseID` (Qualtrics) = `participant_id` (trading CSV).

Columns in the trading CSV: `participant_id, user_id, session_id, platform_type, beginning_cash, ending_cash, ending_equity, pct_change, trade_count, started_at, finished_at, active_minutes, trades_json`. `trades_json` lists every trade (symbol, buy/sell, shares, price, time). The `clickstream` table in the database also has every page view and trade attempt, if you need finer detail.

Rows with an empty `participant_id` are visits that didn't come through Qualtrics (testing, or someone opening the link directly). Exclude them from the analysis.

## Testing before launch
- Preview the survey once in each condition. Make a trade, click Finish trading, and check that Next appears.
- Download the report and check that your preview's ResponseID is in it. Qualtrics preview responses do get a ResponseID.
- Before real data collection, clear the test rows, or note their IDs so you can exclude them.

## Tests
`tests/test_dispatch.py` checks the routing against a local Postgres: each mode serves its own platform, a trade with cookies blocked still lands on the right participant, the finish flow keeps the mode, and a bare URL is rejected.
```
pip install pytest
DATABASE_URL="postgresql://<local test database>" python -m pytest -q tests
```
Never point the tests at the real study database.
