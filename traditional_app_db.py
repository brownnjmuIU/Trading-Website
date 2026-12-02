from flask import Flask, render_template, request, jsonify, session, Response, redirect
from datetime import datetime, date, timedelta
import psycopg
from psycopg.rows import dict_row
import os
import json
import csv
import io
import hashlib
import hmac
from dotenv import load_dotenv
import random
import qualtrics_support as qs

load_dotenv()

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _popular_json_path():
    primary = os.path.join(_BASE_DIR, "popular_stocks_data.json")
    if os.path.isfile(primary):
        return primary
    alt = os.path.join(_BASE_DIR, "popular_stocks.json")
    if os.path.isfile(alt):
        return alt
    return primary


def _load_popular_stocks_json():
    with open(_popular_json_path(), encoding="utf-8") as f:
        return json.load(f)


def stock_rows_for_db():
    rows = []
    for s in _load_popular_stocks_json():
        name = (s.get("name") or s["symbol"])[:100]
        rows.append((s["symbol"], name, float(s["base"]), s.get("vol", "medium")))
    return rows


def _sma_series(closes, period):
    n = len(closes)
    out = [None] * n
    for i in range(period - 1, n):
        out[i] = round(sum(closes[i - period + 1 : i + 1]) / period, 4)
    return out


def _ema_series(closes, period):
    alpha = 2.0 / (period + 1)
    out = [None] * len(closes)
    ema = None
    for i, c in enumerate(closes):
        if ema is None:
            ema = c
        else:
            ema = alpha * c + (1 - alpha) * ema
        out[i] = round(ema, 4)
    return out


def _wma_series(closes, period):
    n = len(closes)
    out = [None] * n
    denom = period * (period + 1) / 2.0
    for i in range(period - 1, n):
        num = sum(closes[i - j] * (period - j) for j in range(period))
        out[i] = round(num / denom, 4)
    return out


def _fmt_volume(v):
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f}M"
    if v >= 1_000:
        return f"{v / 1_000:.2f}K"
    return str(int(v))


def build_financial_chart_payload(symbol, base_price, current_price, full_bars=260, display_bars=70):
    sym = (symbol or "").upper()
    seed = int(hashlib.sha256(sym.encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    base = float(base_price)
    end = float(current_price)
    n = max(full_bars, display_bars + 210)
    closes = [0.0] * n
    closes[0] = round(base, 2)
    for i in range(1, n):
        t = i / (n - 1)
        target = base + (end - base) * t
        noise = rng.uniform(-0.012, 0.012) * max(closes[i - 1], 0.01)
        closes[i] = round(target + noise, 2)
    closes[-1] = round(end, 2)

    opens = [0.0] * n
    opens[0] = round(base, 2)
    for i in range(1, n):
        opens[i] = closes[i - 1]

    highs = []
    lows = []
    vols = []
    for i in range(n):
        o, c = opens[i], closes[i]
        body_hi, body_lo = max(o, c), min(o, c)
        w_up = rng.uniform(0.003, 0.022) * max(body_hi, 0.01)
        w_dn = rng.uniform(0.003, 0.022) * max(body_hi, 0.01)
        h = round(body_hi + w_up, 2)
        ell = round(max(0.01, body_lo - w_dn), 2)
        if ell > body_lo:
            ell = round(body_lo - 0.01, 2)
        highs.append(h)
        lows.append(ell)
        vols.append(round(rng.uniform(0.85e6, 4.8e6), 0))

    sma21 = _sma_series(closes, 21)
    sma50 = _sma_series(closes, 50)
    sma100 = _sma_series(closes, 100)
    sma150 = _sma_series(closes, 150)
    sma200 = _sma_series(closes, 200)
    ema10 = _ema_series(closes, 10)
    wma50 = _wma_series(closes, 50)

    start = n - display_bars
    today = date.today()
    labels = [(today - timedelta(days=display_bars - 1 - j)).isoformat() for j in range(display_bars)]

    def slc(arr):
        return [arr[i] for i in range(start, n)]

    candlestick = []
    for i in range(start, n):
        o, c, l, h = opens[i], closes[i], lows[i], highs[i]
        candlestick.append([o, c, l, h])

    volumes = [vols[i] for i in range(start, n)]
    last_i = n - 1
    header = {
        "o": round(opens[last_i], 2),
        "h": round(highs[last_i], 2),
        "l": round(lows[last_i], 2),
        "c": round(closes[last_i], 2),
        "v": _fmt_volume(vols[last_i]),
    }

    return {
        "labels": labels,
        "candlestick": candlestick,
        "volume": volumes,
        "sma21": slc(sma21),
        "sma50": slc(sma50),
        "sma100": slc(sma100),
        "sma150": slc(sma150),
        "sma200": slc(sma200),
        "ema10": slc(ema10),
        "wma50": slc(wma50),
        "header": header,
    }

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'change-this-traditional-production')
qs.configure_app(app)  # Qualtrics: iframe-safe cookies + pid in templates

db_initialized = False

@app.before_request
def initialize_once():
    global db_initialized
    if not db_initialized:
        init_db()
        init_stock_data()
        db_initialized = True

@app.route("/health")
def health():
    return "ok", 200

# Database connection
def get_db_connection():
    conn = psycopg.connect(
        os.environ.get('DATABASE_URL_TRADITIONAL', os.environ.get('DATABASE_URL')),
        row_factory=dict_row,
        prepare_threshold=None,  # Supabase: the transaction pooler (port 6543) can't use prepared statements
    )
    return conn

# Initialize database tables (same as gamified)
def init_db():
    conn = get_db_connection()
    cur = conn.cursor()
    
    # Users table
    cur.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id SERIAL PRIMARY KEY,
            session_id VARCHAR(255) UNIQUE NOT NULL,
            platform_type VARCHAR(50) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            initial_cash DECIMAL(12, 2) DEFAULT 100000.00,
            current_cash DECIMAL(12, 2) DEFAULT 100000.00
        )
    ''')
    
    # Trades table
    cur.execute('''
        CREATE TABLE IF NOT EXISTS trades (
            trade_id SERIAL PRIMARY KEY,
            user_id INTEGER REFERENCES users(user_id),
            session_id VARCHAR(255) NOT NULL,
            symbol VARCHAR(10) NOT NULL,
            action VARCHAR(10) NOT NULL,
            shares INTEGER NOT NULL,
            price DECIMAL(10, 2) NOT NULL,
            total_cost DECIMAL(12, 2) NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Portfolio table
    cur.execute('''
        CREATE TABLE IF NOT EXISTS portfolio (
            portfolio_id SERIAL PRIMARY KEY,
            user_id INTEGER REFERENCES users(user_id),
            session_id VARCHAR(255) NOT NULL,
            symbol VARCHAR(10) NOT NULL,
            shares INTEGER NOT NULL,
            avg_price DECIMAL(10, 2) NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(session_id, symbol)
        )
    ''')
    
    # Clickstream table for behavioral tracking
    cur.execute('''
        CREATE TABLE IF NOT EXISTS clickstream (
            click_id SERIAL PRIMARY KEY,
            user_id INTEGER REFERENCES users(user_id),
            session_id VARCHAR(255) NOT NULL,
            event_type VARCHAR(50) NOT NULL,
            event_data JSONB,
            page_url VARCHAR(255),
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Stock prices table (shared with gamified)
    cur.execute('''
        CREATE TABLE IF NOT EXISTS stock_prices (
            symbol VARCHAR(10) PRIMARY KEY,
            company_name VARCHAR(100) NOT NULL,
            base_price DECIMAL(10, 2) NOT NULL,
            current_price DECIMAL(10, 2) NOT NULL,
            volatility VARCHAR(10) NOT NULL,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    cur.execute('CREATE INDEX IF NOT EXISTS idx_clickstream_session ON clickstream(session_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_clickstream_user ON clickstream(user_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_trades_session ON trades(session_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_portfolio_session ON portfolio(session_id)')
    qs.migrate_db(cur)  # Qualtrics: participant_id, finished_at
    
    conn.commit()
    cur.close()
    conn.close()

def init_user():
    conn = get_db_connection()
    cur = conn.cursor()
    pid = qs.attach_participant(cur, 'traditional')  # Qualtrics: link to ResponseID
    if 'session_id' not in session:
        session['session_id'] = os.urandom(16).hex()
    cur.execute('SELECT user_id FROM users WHERE session_id = %s', (session['session_id'],))
    existing = cur.fetchone()
    if existing:
        session['user_id'] = existing['user_id']
    else:
        cur.execute('''
            INSERT INTO users (session_id, platform_type, initial_cash, current_cash, participant_id)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING user_id
        ''', (session['session_id'], 'traditional', 100000.00, 100000.00, pid or None))
        session['user_id'] = cur.fetchone()['user_id']
        conn.commit()
    cur.close()
    conn.close()

def log_event(event_type, event_data=None):
    if 'session_id' not in session:
        return
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('''
            INSERT INTO clickstream (user_id, session_id, event_type, event_data, page_url)
            VALUES (%s, %s, %s, %s, %s)
        ''', (
            session.get('user_id'),
            session['session_id'],
            event_type,
            json.dumps(event_data) if event_data else None,
            request.url
        ))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"Clickstream log error: {e}")

# Update stock prices with algorithmic volatility
# Qualtrics: no longer called. Prices now come from qs.price_at() (fixed per-participant path).
def update_stock_prices():
    conn = get_db_connection()
    cur = conn.cursor()
    
    # Get all stocks
    cur.execute('SELECT symbol, base_price, volatility FROM stock_prices')
    stocks = cur.fetchall()
    
    for stock in stocks:
        symbol = stock['symbol']
        base_price = float(stock['base_price'])
        volatility = stock['volatility']
        
        # Determine volatility range
        if volatility == 'high':
            change_percent = random.uniform(-0.05, 0.05)  # ±5%
        elif volatility == 'medium':
            change_percent = random.uniform(-0.02, 0.02)  # ±2%
        else:  # low
            change_percent = random.uniform(-0.01, 0.01)  # ±1%
        
        # Calculate new price
        new_price = base_price * (1 + change_percent)
        new_price = round(new_price, 2)
        
        # Update in database
        cur.execute('''
            UPDATE stock_prices 
            SET current_price = %s, last_updated = CURRENT_TIMESTAMP
            WHERE symbol = %s
        ''', (new_price, symbol))
    
    conn.commit()
    cur.close()
    conn.close()

# Initialize stock data if not exists (100+ popular names)
def init_stock_data():
    conn = get_db_connection()
    cur = conn.cursor()
    
    stocks = stock_rows_for_db()
    
    for symbol, name, price, volatility in stocks:
        cur.execute('''
            INSERT INTO stock_prices (symbol, company_name, base_price, current_price, volatility)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (symbol) DO NOTHING
        ''', (symbol, name, price, price, volatility))
    
    conn.commit()
    cur.close()
    conn.close()

# Get current stock prices
def get_market_data():
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute('''
        SELECT symbol, company_name, current_price, base_price, volatility
        FROM stock_prices
        ORDER BY symbol
    ''')
    stocks = cur.fetchall()
    
    cur.close()
    conn.close()
    
    # Qualtrics: fixed per-participant price path instead of the shared, re-rolled current_price
    elapsed = qs.current_session_elapsed(get_db_connection)
    market_data = []
    for stock in stocks:
        base = float(stock['base_price'])
        current = qs.price_at(stock['symbol'], base, stock['volatility'], elapsed)
        change = current - base
        change_percent = (change / base * 100) if base > 0 else 0
        
        # Calculate bid/ask spread (0.01-0.02% spread)
        spread = current * 0.0001
        bid = round(current - spread, 2)
        ask = round(current + spread, 2)
        
        market_data.append({
            'symbol': stock['symbol'],
            'name': stock['company_name'],
            'bid': bid,
            'ask': ask,
            'last': current,
            'change': change,
            'change_percent': change_percent,
            'volume': f"{random.randint(10, 250)}M"
        })
    
    return market_data

@app.route('/')
def index():
    init_user()  # Security fix 3: stock setup runs once at startup (initialize_once)
    log_event('page_view', {'page': 'home'})
    
    session_id = session['session_id']
    user_id = session['user_id']
    
    conn = get_db_connection()
    cur = conn.cursor()
    
    # Qualtrics: finished or out of time -> show the completion page
    if qs.is_closed(cur, session_id):
        cur.close()
        conn.close()
        return redirect('/finish' + ('?' + qs.pid_param() if qs.pid_param() else ''))
    
    # Get user's current cash
    cur.execute('SELECT current_cash FROM users WHERE session_id = %s', (session_id,))
    user = cur.fetchone()
    current_cash = float(user['current_cash']) if user else 100000.00
    
    # Get portfolio
    cur.execute('''
        SELECT symbol, shares, avg_price 
        FROM portfolio 
        WHERE session_id = %s
    ''', (session_id,))
    portfolio_data = cur.fetchall()
    
    # Calculate portfolio value
    portfolio_value = current_cash
    positions = []
    market_data = get_market_data()
    
    for item in portfolio_data:
        stock = next((s for s in market_data if s['symbol'] == item['symbol']), None)
        if stock:
            market_value = item['shares'] * stock['last']
            cost_basis = item['shares'] * float(item['avg_price'])
            gain_loss = market_value - cost_basis
            gain_loss_percent = (gain_loss / cost_basis * 100) if cost_basis > 0 else 0
            
            portfolio_value += market_value
            
            positions.append({
                'symbol': item['symbol'],
                'name': stock['name'],
                'shares': item['shares'],
                'avg_cost': float(item['avg_price']),
                'current_price': stock['last'],
                'market_value': market_value,
                'gain_loss': gain_loss,
                'gain_loss_percent': gain_loss_percent
            })
    
    cur.execute('SELECT COUNT(*) AS c FROM trades WHERE session_id = %s', (session_id,))
    trade_count = int(cur.fetchone()['c'])
    
    tchg_pct = ((portfolio_value - 100000.00) / 100000.00) * 100
    account_summary = {
        'total_value': portfolio_value,
        'cash_balance': current_cash,
        'buying_power': current_cash * 2,
        'today_change': portfolio_value - 100000.00,
        'today_change_percent': tchg_pct,
        'trade_count': trade_count,
        'perf_bar_width': min(100, max(6, int(50 + max(-50, min(50, tchg_pct)))))
    }
    
    market_indices = [
        {'name': 'S&P 500', 'value': '5,234.18', 'chg_pct': '+0.42', 'up': True},
        {'name': 'NASDAQ', 'value': '16,479.32', 'chg_pct': '+0.58', 'up': True},
        {'name': 'DOW', 'value': '38,589.16', 'chg_pct': '-0.12', 'up': False},
        {'name': 'VIX', 'value': '14.82', 'chg_pct': '-2.31', 'up': False},
    ]
    
    # Get trade history
    cur.execute('''
        SELECT symbol, action as side, shares, price, total_cost as total, timestamp
        FROM trades
        WHERE session_id = %s
        ORDER BY timestamp DESC
        LIMIT 20
    ''', (session_id,))
    history = cur.fetchall()
    
    cur.close()
    conn.close()
    
    # Format history
    formatted_history = []
    for trade in history:
        formatted_history.append({
            'symbol': trade['symbol'],
            'side': trade['side'],
            'shares': trade['shares'],
            'price': float(trade['price']),
            'total': float(trade['total']),
            'timestamp': trade['timestamp'].strftime('%Y-%m-%d %H:%M:%S')
        })
    
    session_suffix = session_id[-4:].upper() if len(session_id) >= 4 else session_id.upper()
    return render_template('traditional.html',
                         account_summary=account_summary,
                         positions=positions,
                         market_data=market_data,
                         orders=[],
                         history=formatted_history,
                         market_indices=market_indices,
                         session_suffix=session_suffix)

@app.route('/trade', methods=['POST'])
def trade():
    init_user()
    
    data = request.json
    symbol = data.get('symbol', '').upper()
    shares = int(data.get('shares', 0))
    action = data.get('action')
    
    log_event('trade_attempt', {
        'symbol': symbol,
        'shares': shares,
        'action': action
    })
    
    if not symbol or shares <= 0:
        return jsonify({'success': False, 'message': 'Invalid order parameters'})
    
    # Qualtrics: no trading after Finish or after the time limit
    _c = get_db_connection(); _cur = _c.cursor()
    _closed = qs.is_closed(_cur, session['session_id'])
    _cur.close(); _c.close()
    if _closed:
        return jsonify({'success': False, 'closed': True, 'message': 'Your trading session has ended. Please return to the survey.'})
    
    market_data = get_market_data()
    stock = next((s for s in market_data if s['symbol'] == symbol), None)
    if not stock:
        return jsonify({'success': False, 'message': 'Please select a symbol from the Market Data list'})
    
    session_id = session['session_id']
    price = stock['last']
    total_cost = shares * price
    
    conn = get_db_connection()
    cur = conn.cursor()
    
    # Security fix 1: lock this participant's row so simultaneous trades can't overwrite each other
    cur.execute('SELECT current_cash FROM users WHERE session_id = %s FOR UPDATE', (session_id,))
    user = cur.fetchone()
    current_cash = float(user['current_cash'])
    
    if action == 'buy':
        if total_cost > current_cash:
            cur.close()
            conn.close()
            return jsonify({'success': False, 'message': 'Insufficient funds'})
        
        # Update cash
        new_cash = current_cash - total_cost
        cur.execute('UPDATE users SET current_cash = %s WHERE session_id = %s', (new_cash, session_id))
        
        # Update portfolio
        cur.execute('SELECT shares, avg_price FROM portfolio WHERE session_id = %s AND symbol = %s', (session_id, symbol))
        existing = cur.fetchone()
        
        if existing:
            old_shares = existing['shares']
            old_avg = float(existing['avg_price'])
            new_shares = old_shares + shares
            new_avg = ((old_shares * old_avg) + (shares * price)) / new_shares
            
            cur.execute('''
                UPDATE portfolio 
                SET shares = %s, avg_price = %s, updated_at = CURRENT_TIMESTAMP
                WHERE session_id = %s AND symbol = %s
            ''', (new_shares, new_avg, session_id, symbol))
        else:
            cur.execute('''
                INSERT INTO portfolio (user_id, session_id, symbol, shares, avg_price)
                VALUES (%s, %s, %s, %s, %s)
            ''', (session['user_id'], session_id, symbol, shares, price))
        
        # Record trade
        cur.execute('''
            INSERT INTO trades (user_id, session_id, symbol, action, shares, price, total_cost)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        ''', (session['user_id'], session_id, symbol, 'BUY', shares, price, total_cost))
        
        conn.commit()
        cur.close()
        conn.close()
        
        log_event('trade_completed', {
            'symbol': symbol,
            'shares': shares,
            'action': 'buy',
            'price': price,
            'total': total_cost
        })
        
        return jsonify({
            'success': True,
            'message': f'Order filled: Bought {shares} shares of {symbol} at ${price:.2f}',
            'cash': new_cash
        })
    
    elif action == 'sell':
        cur.execute('SELECT shares FROM portfolio WHERE session_id = %s AND symbol = %s', (session_id, symbol))
        portfolio_item = cur.fetchone()
        
        if not portfolio_item or portfolio_item['shares'] < shares:
            cur.close()
            conn.close()
            return jsonify({'success': False, 'message': 'Insufficient shares'})
        
        # Update cash
        new_cash = current_cash + total_cost
        cur.execute('UPDATE users SET current_cash = %s WHERE session_id = %s', (new_cash, session_id))
        
        # Update portfolio
        new_shares = portfolio_item['shares'] - shares
        if new_shares == 0:
            cur.execute('DELETE FROM portfolio WHERE session_id = %s AND symbol = %s', (session_id, symbol))
        else:
            cur.execute('''
                UPDATE portfolio 
                SET shares = %s, updated_at = CURRENT_TIMESTAMP
                WHERE session_id = %s AND symbol = %s
            ''', (new_shares, session_id, symbol))
        
        # Record trade
        cur.execute('''
            INSERT INTO trades (user_id, session_id, symbol, action, shares, price, total_cost)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        ''', (session['user_id'], session_id, symbol, 'SELL', shares, price, total_cost))
        
        conn.commit()
        cur.close()
        conn.close()
        
        log_event('trade_completed', {
            'symbol': symbol,
            'shares': shares,
            'action': 'sell',
            'price': price,
            'total': total_cost
        })
        
        return jsonify({
            'success': True,
            'message': f'Order filled: Sold {shares} shares of {symbol} at ${price:.2f}',
            'cash': new_cash
        })
    
    cur.close()
    conn.close()
    return jsonify({'success': False, 'message': 'Invalid action'})


@app.route('/api/chart-data')
def api_chart_data():
    sym = (request.args.get('symbol') or '').upper().strip()
    if not sym:
        return jsonify({'error': 'symbol required'}), 400
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        'SELECT symbol, company_name, base_price, volatility FROM stock_prices WHERE symbol = %s',
        (sym,),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return jsonify({'error': 'unknown symbol'}), 404
    current = qs.price_at(row['symbol'], float(row['base_price']), row['volatility'],
                          qs.current_session_elapsed(get_db_connection))
    payload = build_financial_chart_payload(row['symbol'], float(row['base_price']), current)
    return jsonify({
        'symbol': row['symbol'],
        'company_name': row['company_name'],
        **payload,
    })

# Qualtrics: the demo "Reset portfolio" route was removed because it deleted trade history.

@app.route('/finish', methods=['GET', 'POST'])
def finish():
    """Qualtrics: end the trading session and tell the survey the task is done."""
    init_user()
    conn = get_db_connection()
    cur = conn.cursor()
    if request.method == 'GET':
        # Security fix 6: a plain link/GET can't end someone's session; it only shows the page once closed
        closed = qs.is_closed(cur, session['session_id'])
        cur.close()
        conn.close()
        if not closed:
            return redirect('/' + ('?' + qs.pid_param() if qs.pid_param() else ''))
        return qs.FINISHED_PAGE
    qs.finish_participant(cur, session['session_id'])
    conn.commit()
    cur.close()
    conn.close()
    log_event('finished', {'pid': qs.get_pid()})
    return qs.FINISHED_PAGE

@app.route('/api/research/report')
def api_research_report():
    secret = request.args.get('secret') or request.headers.get('X-Report-Secret')
    expected = os.environ.get('REPORT_SECRET')
    if not expected or not hmac.compare_digest(secret or '', expected):  # Security fix 5
        return jsonify({'error': 'Unauthorized'}), 401
    fmt = (request.args.get('format') or 'csv').lower()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        '''
        SELECT user_id, session_id, platform_type, initial_cash, current_cash,
               participant_id, created_at, finished_at,
               EXTRACT(EPOCH FROM (
                   COALESCE(finished_at,
                            (SELECT MAX(c.timestamp) FROM clickstream c WHERE c.session_id = users.session_id),
                            created_at) - created_at)) AS active_seconds
        FROM users
        WHERE platform_type = %s
        ORDER BY user_id
        ''',
        ('traditional',),
    )
    users = cur.fetchall()
    rows_out = []
    for u in users:
        sid = u['session_id']
        cur.execute(
            '''
            SELECT symbol, action, shares, price, total_cost, timestamp
            FROM trades WHERE session_id = %s ORDER BY timestamp
            ''',
            (sid,),
        )
        trades = [dict(t) for t in cur.fetchall()]
        cash = float(u['current_cash'])
        cur.execute(
            '''
            SELECT p.symbol, p.shares, sp.base_price, sp.volatility
            FROM portfolio p JOIN stock_prices sp ON p.symbol = sp.symbol
            WHERE p.session_id = %s
            ''',
            (sid,),
        )
        # Qualtrics: value holdings at this participant's price path at the moment they finished
        # (or their last recorded activity if they never clicked Finish).
        end_s = float(u['active_seconds'] or 0)
        pos_val = sum(float(r['shares']) * qs.price_at(r['symbol'], float(r['base_price']), r['volatility'], end_s)
                      for r in cur.fetchall())
        equity = cash + pos_val
        ini = float(u['initial_cash'])
        pct = ((equity - ini) / ini * 100.0) if ini else 0.0
        rows_out.append({
            'participant_id': u['participant_id'] or '',
            'user_id': u['user_id'],
            'session_id': sid,
            'platform_type': u['platform_type'],
            'beginning_cash': ini,
            'ending_cash': cash,
            'ending_equity': round(equity, 2),
            'pct_change': round(pct, 4),
            'trade_count': len(trades),
            'started_at': str(u['created_at']),
            'finished_at': str(u['finished_at'] or ''),
            'active_minutes': round(end_s / 60.0, 2),
            'trades_json': json.dumps(trades, default=str),
        })
    cur.close()
    conn.close()
    if fmt == 'json':
        return jsonify(rows_out)
    if not rows_out:
        return Response('participant_id,user_id,session_id,platform_type,beginning_cash,ending_cash,ending_equity,pct_change,trade_count,started_at,finished_at,active_minutes,trades_json\n', mimetype='text/csv')
    buf = io.StringIO()
    fieldnames = list(rows_out[0].keys())
    w = csv.DictWriter(buf, fieldnames=fieldnames)
    w.writeheader()
    w.writerows(rows_out)
    return Response(buf.getvalue(), mimetype='text/csv', headers={
        'Content-Disposition': 'attachment; filename="traditional_research_report.csv"'
    })


if __name__ == '__main__':
    init_db()
    app.run(debug=True, host='0.0.0.0', port=int(os.environ.get('PORT', 5001)))
