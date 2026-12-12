/* v2 trading platform client. Shared by both conditions; gamified-only code runs when APP.gamified. */
(function () {
    'use strict';
    const APP = window.APP || {};
    const $ = (id) => document.getElementById(id);

    // ---- helpers ------------------------------------------------------------------------------
    function withQs(url) {
        if (!APP.qs) return url;
        return url + (url.indexOf('?') === -1 ? '?' : '&') + APP.qs;
    }
    const money = (v) => (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const signedMoney = (v) => (v > 0 ? '+' : '') + money(v);
    const pct = (v) => (v > 0 ? '+' : '') + v.toFixed(2) + '%';
    const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
    const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const clockTime = (ms) => new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

    async function api(url, opts) {
        const res = await fetch(withQs(url), Object.assign({ credentials: 'same-origin' }, opts || {}));
        if (!res.ok && res.status !== 400) throw new Error('HTTP ' + res.status);
        return res.json();
    }
    function track(type, data) {
        try {
            fetch(withQs('/api/event'), {
                method: 'POST', credentials: 'same-origin', keepalive: true,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ type: type, data: data || {} }),
            }).catch(function () {});
        } catch (e) { /* logging must never break the page */ }
    }

    // ---- state --------------------------------------------------------------------------------
    let quotes = {};          // symbol -> quote
    let order = [];           // symbols in display order
    let selected = null;
    let side = 'buy';
    let state = null;         // /api/state
    let lastTick = -1;
    let startMs = Date.now(); // session start on this device's clock
    let secondsLeft = null;
    let secondsLeftAt = Date.now();
    let chart = null;
    let chartRange = '1D';
    let finishing = false;

    // ---- quotes polling (one request per price tick) ------------------------------------------
    async function pollQuotes() {
        let delay = 5000;
        try {
            const d = await api('/api/quotes');
            if (d.closed) return goFinish();
            const t = d.timing;
            startMs = Date.now() - t.elapsed * 1000;
            secondsLeft = t.seconds_left;
            secondsLeftAt = Date.now();
            const prev = quotes;
            quotes = {};
            d.quotes.forEach((q) => { quotes[q.symbol] = q; });
            if (!order.length) {
                order = d.quotes.map((q) => q.symbol);
                buildWatchlist();
                select(order[0], false);
            }
            updateWatchlist(prev);
            renderQuote();
            updateTicket();
            $('lastUpdate').textContent = clockTime(Date.now());
            if (t.tick !== lastTick) {
                const first = lastTick === -1;
                lastTick = t.tick;
                if (!first) {
                    loadState();
                    if (chartRange === '1D') loadChart();
                }
            }
            if (t.next_tick_in != null) delay = Math.min(60000, Math.max(1000, (t.next_tick_in + 0.4) * 1000));
            else delay = 30000;
        } catch (e) {
            delay = 5000;
        }
        setTimeout(pollQuotes, delay);
    }

    // ---- watchlist ----------------------------------------------------------------------------
    function sparkSvg(points) {
        if (!points || points.length < 2) return '<svg class="spark"></svg>';
        const lo = Math.min.apply(null, points), hi = Math.max.apply(null, points);
        const span = hi - lo || 1;
        const step = 50 / (points.length - 1);
        const d = points.map((p, i) => (i ? 'L' : 'M') + (i * step).toFixed(1) + ',' + (20 - ((p - lo) / span) * 18).toFixed(1)).join('');
        const color = points[points.length - 1] >= points[0] ? 'var(--up)' : 'var(--down)';
        return '<svg class="spark" viewBox="0 0 50 22" preserveAspectRatio="none"><path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="1.4"/></svg>';
    }
    function buildWatchlist() {
        $('watchBody').innerHTML = order.map((s) => {
            const q = quotes[s];
            return '<div class="watch-row" role="option" data-sym="' + esc(s) + '">' +
                '<div><div class="sym">' + esc(s) + '</div><div class="nm">' + esc(q.name) + '</div></div>' +
                '<div class="last num"></div><div class="chg num"></div><div class="sp"></div></div>';
        }).join('');
        $('symbolCount').textContent = order.length + ' symbols';
    }
    function updateWatchlist(prev) {
        document.querySelectorAll('.watch-row').forEach((row) => {
            const s = row.dataset.sym, q = quotes[s];
            if (!q) return;
            row.querySelector('.last').textContent = q.last.toFixed(2);
            const chg = row.querySelector('.chg');
            chg.textContent = pct(q.change_pct);
            chg.className = 'chg num ' + cls(q.change);
            row.querySelector('.sp').innerHTML = sparkSvg(q.spark);
            const p = prev[s];
            if (p && p.last !== q.last) {
                const c = q.last > p.last ? 'flash-up' : 'flash-down';
                row.classList.add(c);
                setTimeout(() => row.classList.remove(c), 900);
            }
            row.classList.toggle('selected', s === selected);
        });
    }
    $('watchBody').addEventListener('click', (e) => {
        const row = e.target.closest('.watch-row');
        if (row) select(row.dataset.sym, true);
    });
    let searchTimer = null;
    $('search').addEventListener('input', (e) => {
        const term = e.target.value.trim().toLowerCase();
        document.querySelectorAll('.watch-row').forEach((row) => {
            const q = quotes[row.dataset.sym];
            const hit = !term || row.dataset.sym.toLowerCase().includes(term) || (q && q.name.toLowerCase().includes(term));
            row.classList.toggle('hidden', !hit);
        });
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { if (term) track('search', { term: term.slice(0, 40) }); }, 800);
    });

    function select(sym, byUser) {
        if (!quotes[sym]) return;
        selected = sym;
        document.querySelectorAll('.watch-row').forEach((r) => r.classList.toggle('selected', r.dataset.sym === sym));
        renderQuote();
        updateTicket();
        loadChart();
        if (byUser) track('symbol_select', { symbol: sym });
    }

    // ---- quote + chart ------------------------------------------------------------------------
    const VOL_LABEL = { low: 'Low volatility', medium: 'Medium volatility', high: 'High volatility' };
    function renderQuote() {
        const q = quotes[selected];
        if (!q) return;
        $('qSymbol').textContent = q.symbol;
        $('qVol').textContent = VOL_LABEL[q.vol] || '';
        $('qName').textContent = q.name;
        $('qLast').textContent = money(q.last);
        $('qChange').innerHTML = '<span class="' + cls(q.change) + '">' + signedMoney(q.change) + ' (' + pct(q.change_pct) + ')</span> <span class="muted">today</span>';
        $('qBid').textContent = q.bid.toFixed(2);
        $('qAsk').textContent = q.ask.toFixed(2);
        $('qOpen').textContent = q.open.toFixed(2);
        $('qPrev').textContent = q.prev_close.toFixed(2);
        $('qHigh').textContent = q.high.toFixed(2);
        $('qLow').textContent = q.low.toFixed(2);
        $('qVolume').textContent = q.volume;
        $('qAvgVol').textContent = q.avg_volume;
    }

    let chartReq = 0;
    async function loadChart() {
        if (!selected || typeof echarts === 'undefined') return;
        const my = ++chartReq;
        let d;
        try { d = await api('/api/chart-data?symbol=' + encodeURIComponent(selected) + '&range=' + chartRange); }
        catch (e) { return; }
        if (my !== chartReq) return;
        if (!chart) {
            chart = echarts.init($('chart'));
            window.addEventListener('resize', () => chart && chart.resize());
        }
        chart.setOption(chartRange === '3M' ? dailyOption(d) : intradayOption(d), true);
    }
    function intradayOption(d) {
        const labels = d.prices.map((_, i) => clockTime(startMs + i * d.step_seconds * 1000));
        const last = d.prices[d.prices.length - 1];
        const color = last >= d.prev_close ? '#0a7f45' : '#c62f2f';
        const all = d.prices.concat([d.prev_close]);
        const lo = Math.min.apply(null, all), hi = Math.max.apply(null, all), pad = (hi - lo) * 0.15 || last * 0.01;
        return {
            animation: false,
            grid: { left: 12, right: 12, top: 16, bottom: 8, containLabel: true },
            tooltip: { trigger: 'axis', valueFormatter: (v) => '$' + Number(v).toFixed(2) },
            xAxis: { type: 'category', data: labels, boundaryGap: false, axisLabel: { color: '#5b6878', fontSize: 10, alignMinLabel: 'left', alignMaxLabel: 'right' }, axisLine: { lineStyle: { color: '#e1e6ed' } } },
            yAxis: { type: 'value', position: 'right', min: +(lo - pad).toFixed(2), max: +(hi + pad).toFixed(2), axisLabel: { color: '#5b6878', fontSize: 10 }, splitLine: { lineStyle: { color: '#f0f2f5' } } },
            series: [{
                type: 'line', data: d.prices, symbol: d.prices.length < 3 ? 'circle' : 'none', lineStyle: { color: color, width: 2 },
                areaStyle: { color: color, opacity: 0.08 },
                markLine: { symbol: 'none', silent: true, lineStyle: { type: 'dashed', color: '#8a94a3' }, label: { formatter: 'Prev close', position: 'insideStartTop', color: '#5b6878', fontSize: 10 }, data: [{ yAxis: d.prev_close }] },
            }],
        };
    }
    function dailyOption(d) {
        return {
            animation: false,
            grid: [{ left: 8, right: 56, top: 16, height: '62%' }, { left: 8, right: 56, top: '80%', height: '14%' }],
            tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
            legend: { data: ['SMA 20', 'SMA 50'], top: 0, right: 60, textStyle: { fontSize: 10 } },
            xAxis: [
                { type: 'category', data: d.labels, axisLabel: { color: '#5b6878', fontSize: 10 } },
                { type: 'category', data: d.labels, gridIndex: 1, axisLabel: { show: false } },
            ],
            yAxis: [
                { scale: true, position: 'right', axisLabel: { color: '#5b6878', fontSize: 10 }, splitLine: { lineStyle: { color: '#f0f2f5' } } },
                { scale: true, gridIndex: 1, position: 'right', axisLabel: { show: false }, splitLine: { show: false } },
            ],
            series: [
                { name: 'Price', type: 'candlestick', data: d.candles, itemStyle: { color: '#0a7f45', color0: '#c62f2f', borderColor: '#0a7f45', borderColor0: '#c62f2f' } },
                { name: 'SMA 20', type: 'line', data: d.sma20, symbol: 'none', lineStyle: { width: 1.2, color: '#1d4ed8' } },
                { name: 'SMA 50', type: 'line', data: d.sma50, symbol: 'none', lineStyle: { width: 1.2, color: '#b45309' } },
                { name: 'Volume', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: d.volume, itemStyle: { color: '#c7d0dc' } },
            ],
        };
    }
    document.querySelectorAll('.seg-btn').forEach((b) => b.addEventListener('click', () => {
        document.querySelectorAll('.seg-btn').forEach((x) => x.classList.toggle('active', x === b));
        chartRange = b.dataset.range;
        $('chartNote').style.visibility = chartRange === '1D' ? 'visible' : 'hidden';
        loadChart();
        track('chart_range', { range: chartRange, symbol: selected });
    }));

    // ---- account state ------------------------------------------------------------------------
    async function loadState() {
        try {
            const d = await api('/api/state');
            if (d.closed) return goFinish();
            state = d;
            renderAccount();
            if (APP.gamified && d.game) renderGame(d.game, d.history);
            updateTicket();
        } catch (e) { /* next tick retries */ }
    }
    function renderAccount() {
        const a = state.account;
        $('aTotal').textContent = money(a.total_value);
        $('aChange').innerHTML = '<span class="' + cls(a.change) + '">' + signedMoney(a.change) + ' (' + pct(a.change_pct) + ')</span>';
        $('aCash').textContent = money(a.cash);
        $('aInvested').textContent = money(a.positions_value);
        $('aOrders').textContent = state.trade_count;

        $('tab-positions').innerHTML = a.positions.length ? '<div class="table-wrap"><table><thead><tr>' +
            '<th>Symbol</th><th>Qty</th><th>Avg cost</th><th>Last</th><th>Market value</th><th>Day change</th><th>Total gain/loss</th><th>% of account</th>' +
            '</tr></thead><tbody>' + a.positions.map((p) => '<tr class="clickable" data-sym="' + esc(p.symbol) + '">' +
                '<td><b>' + esc(p.symbol) + '</b></td><td>' + p.shares + '</td><td>' + p.avg_cost.toFixed(2) + '</td><td>' + p.last.toFixed(2) + '</td>' +
                '<td>' + money(p.market_value) + '</td><td class="' + cls(p.day_change) + '">' + signedMoney(p.day_change) + '</td>' +
                '<td class="' + cls(p.gain) + '">' + signedMoney(p.gain) + ' (' + pct(p.gain_pct) + ')</td><td>' + p.weight_pct.toFixed(1) + '%</td></tr>').join('') +
            '</tbody></table></div>' : '<div class="empty">You have no positions yet. Pick a symbol and place a buy order to get started.</div>';

        const pointsCol = APP.gamified;
        $('tab-orders').innerHTML = state.history.length ? '<div class="table-wrap"><table><thead><tr>' +
            '<th>Time</th><th>Side</th><th>Symbol</th><th>Qty</th><th>Fill price</th><th>Total</th>' + (pointsCol ? '<th>Points</th>' : '') +
            '</tr></thead><tbody>' + state.history.map((h) => '<tr>' +
                '<td>' + (h.elapsed != null ? clockTime(startMs + h.elapsed * 1000) : '') + '</td><td><span class="side-pill ' + h.side + '">' + h.side + '</span></td>' +
                '<td><b>' + esc(h.symbol) + '</b></td><td>' + h.shares + '</td><td>' + h.price.toFixed(2) + '</td><td>' + money(h.total) + '</td>' +
                (pointsCol ? '<td>' + (h.points != null ? '+' + h.points : '') + '</td>' : '') + '</tr>').join('') +
            '</tbody></table></div>' : '<div class="empty">No orders yet.</div>';

        $('tab-balances').innerHTML = '<div class="kv">' +
            '<span>Starting value</span><b>' + money(100000) + '</b>' +
            '<span>Cash</span><b>' + money(a.cash) + '</b>' +
            '<span>Market value of positions</span><b>' + money(a.positions_value) + '</b>' +
            '<span>Total account value</span><b>' + money(a.total_value) + '</b>' +
            '<span>Total gain / loss</span><b class="' + cls(a.change) + '">' + signedMoney(a.change) + ' (' + pct(a.change_pct) + ')</b>' +
            '</div>';
    }
    $('tab-positions').addEventListener('click', (e) => {
        const tr = e.target.closest('tr[data-sym]');
        if (tr) select(tr.dataset.sym, true);
    });

    // ---- tabs ---------------------------------------------------------------------------------
    function showTab(name) {
        document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
        document.querySelectorAll('.tab-pane').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + name));
        track(name === 'leaderboard' ? 'leaderboard_view' : name === 'badges' ? 'badges_view' : 'tab_view', { tab: name });
    }
    document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => showTab(t.dataset.tab)));
    document.querySelectorAll('[data-goto]').forEach((b) => b.addEventListener('click', () => {
        showTab(b.dataset.goto);
        document.querySelector('.tabs-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }));

    // ---- order ticket -------------------------------------------------------------------------
    document.querySelectorAll('.side-btn').forEach((b) => b.addEventListener('click', () => {
        side = b.dataset.side;
        document.querySelectorAll('.side-btn').forEach((x) => x.classList.toggle('active', x === b));
        updateTicket();
        track('order_side', { side: side });
    }));
    $('tQty').addEventListener('input', updateTicket);

    function heldShares(sym) {
        if (!state) return 0;
        const p = state.account.positions.find((x) => x.symbol === sym);
        return p ? p.shares : 0;
    }
    function ticketCheck() {
        const q = quotes[selected];
        const qty = parseInt($('tQty').value, 10);
        if (!q) return { ok: false };
        if (!qty || qty <= 0 || String(qty) !== $('tQty').value.trim()) return { ok: false, q: q };
        const total = qty * q.last;
        const a = state ? state.account : null;
        if (side === 'buy' && a && total > a.cash) return { ok: false, q: q, qty: qty, total: total, err: 'Not enough cash for this order. You have ' + money(a.cash) + ' available.' };
        if (side === 'sell' && qty > heldShares(selected)) return { ok: false, q: q, qty: qty, total: total, err: 'You can sell at most ' + heldShares(selected) + ' share' + (heldShares(selected) === 1 ? '' : 's') + ' of ' + selected + '.' };
        return { ok: true, q: q, qty: qty, total: total };
    }
    function updateTicket() {
        const q = quotes[selected];
        $('tSymbol').textContent = q ? q.symbol + ' · ' + q.name : 'Select a symbol';
        $('tPrice').textContent = q ? money(q.last) : '--';
        const held = heldShares(selected);
        $('tHeld').innerHTML = held ? 'You own ' + held + ' share' + (held === 1 ? '' : 's') +
            (side === 'sell' ? ' &middot; <button type="button" class="link" id="sellAll">Sell all</button>' : '') : '';
        const sa = $('sellAll');
        if (sa) sa.onclick = () => { $('tQty').value = held; updateTicket(); };
        const c = ticketCheck();
        const a = state ? state.account : null;
        if (c.total != null) {
            $('tTotal').textContent = money(c.total);
            $('tCashAfter').textContent = a ? money(a.cash + (side === 'buy' ? -c.total : c.total)) : '--';
            $('tPct').textContent = a && a.total_value ? (c.total / a.total_value * 100).toFixed(1) + '%' : '--';
        } else {
            $('tTotal').textContent = '--'; $('tCashAfter').textContent = '--'; $('tPct').textContent = '--';
        }
        $('tError').textContent = c.err || '';
        $('tError').classList.toggle('hidden', !c.err);
        const btn = $('tSubmit');
        btn.disabled = !c.ok;
        btn.textContent = APP.oneTap ? (side === 'buy' ? 'Buy now' : 'Sell now') : 'Preview order';
    }

    $('tSubmit').addEventListener('click', () => {
        const c = ticketCheck();
        if (!c.ok) return;
        if (APP.oneTap) return placeOrder(false);
        const a = state.account;
        $('previewLines').innerHTML =
            '<div><span>Action</span><b class="' + (side === 'buy' ? 'up' : 'down') + '">' + (side === 'buy' ? 'Buy' : 'Sell') + '</b></div>' +
            '<div><span>Symbol</span><b>' + esc(c.q.symbol) + '</b></div>' +
            '<div><span>Quantity</span><b>' + c.qty + ' shares</b></div>' +
            '<div><span>Order type</span><b>Market</b></div>' +
            '<div><span>Market price</span><b>' + money(c.q.last) + '</b></div>' +
            '<div><span>Estimated total</span><b>' + money(c.total) + '</b></div>' +
            '<div><span>Cash after order</span><b>' + money(a.cash + (side === 'buy' ? -c.total : c.total)) + '</b></div>' +
            '<div><span>Share of portfolio</span><b>' + (c.total / a.total_value * 100).toFixed(1) + '%</b></div>';
        $('previewModal').classList.remove('hidden');
        track('order_preview', { symbol: c.q.symbol, side: side, shares: c.qty, price: c.q.last });
    });
    $('previewCancel').addEventListener('click', () => {
        $('previewModal').classList.add('hidden');
        track('order_cancel', { symbol: selected, side: side });
    });
    $('previewPlace').addEventListener('click', () => placeOrder(true));

    let placing = false;
    async function placeOrder(previewed) {
        const c = ticketCheck();
        if (!c.ok || placing) return;
        placing = true;
        $('previewPlace').disabled = true;
        $('tSubmit').disabled = true;
        let d;
        try {
            d = await api('/trade', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ symbol: selected, shares: c.qty, action: side, previewed: previewed }),
            });
        } catch (e) {
            d = { success: false, message: 'Could not reach the server. Please try again.' };
        }
        placing = false;
        $('previewPlace').disabled = false;
        $('previewModal').classList.add('hidden');
        if (d.closed) return goFinish();
        const msg = $('tMsg');
        msg.textContent = d.message;
        msg.className = 'ticket-msg' + (d.success ? '' : ' err');
        setTimeout(() => msg.classList.add('hidden'), 6000);
        if (d.success) {
            $('tQty').value = '';
            await loadState();
            if (APP.gamified && d.reward) showReward(d.reward);
        }
        updateTicket();
    }

    // ---- finish + timer -----------------------------------------------------------------------
    $('finishBtn').addEventListener('click', () => $('finishModal').classList.remove('hidden'));
    $('finishCancel').addEventListener('click', () => $('finishModal').classList.add('hidden'));
    $('finishConfirm').addEventListener('click', goFinish);
    function goFinish() {
        if (finishing) return;
        finishing = true;
        const f = document.createElement('form');
        f.method = 'POST';
        f.action = withQs('/finish');
        document.body.appendChild(f);
        f.submit();
    }
    setInterval(() => {
        if (secondsLeft == null) return;
        const left = Math.max(0, Math.round(secondsLeft - (Date.now() - secondsLeftAt) / 1000));
        const m = Math.floor(left / 60), s = left % 60;
        $('timer').classList.remove('hidden');
        $('timer').classList.toggle('low', left <= 60);
        $('timeLeft').textContent = m + ':' + String(s).padStart(2, '0');
        if (left <= 0) goFinish();
    }, 1000);

    document.addEventListener('visibilitychange', () => track(document.hidden ? 'visibility_hidden' : 'visibility_visible'));

    // ---- gamified layer -----------------------------------------------------------------------
    function renderGame(g, history) {
        const pts = $('gPoints');
        if (pts.textContent !== String(g.points)) {
            pts.textContent = g.points;
            pts.parentElement.classList.remove('bump');
            void pts.parentElement.offsetWidth;
            pts.parentElement.classList.add('bump');
        }
        $('gLevel').textContent = g.level.name;
        $('gXpFill').style.width = g.level.pct + '%';
        $('gRank').textContent = g.leaderboard.rank;
        $('gBadgeCount').textContent = g.badges_unlocked;
        $('gBadgeTotal').textContent = g.badges.length;

        // Leaderboard tab
        const lb = g.leaderboard;
        $('tab-leaderboard').innerHTML =
            '<div class="lb-gap">' + (lb.rank === 1 ? 'You are #1. Keep trading to stay on top!' :
                'You are #' + lb.rank + ' of ' + lb.total + '. ' + lb.gap + ' pts to pass ' + esc(lb.ahead_name) + '.') + '</div>' +
            boardRows(lb.rows) +
            '<p class="small muted">Ranked by points. Earn points with every trade: bonuses for high-volatility stocks, big positions and quick combos.</p>';
        // Mini board: the participant and the people right around them
        const idx = lb.rows.findIndex((r) => r.is_you);
        $('miniBoard').innerHTML = boardRows(lb.rows.slice(Math.max(0, idx - 2), idx + 2)) +
            (lb.rank > 1 ? '<div class="small" style="margin-top:6px"><b>' + lb.gap + ' pts</b> to pass ' + esc(lb.ahead_name) + '</div>' : '');

        // Badges tab
        $('tab-badges').innerHTML = '<div class="badge-grid">' + g.badges.map((b) =>
            '<div class="badge-card ' + (b.unlocked ? 'on' : 'off') + '"><div class="ico"><i class="' + esc(b.icon) + '"></i></div>' +
            '<div class="nm">' + esc(b.name) + '</div><div class="ds">' + esc(b.description) + '</div>' +
            (b.unlocked ? '<div class="small up"><i class="fa-solid fa-check"></i> Unlocked</div>' :
                '<div class="progress"><span style="width:' + Math.round(100 * b.progress / b.target) + '%"></span></div><div class="small muted">' + b.progress + ' / ' + b.target + '</div>') +
            '</div>').join('') + '</div>';

        // Next badge card
        const nb = g.next_badge;
        $('nextBadgeBody').innerHTML = nb ? '<div class="nb-row"><div class="nb-icon"><i class="' + esc(nb.icon) + '"></i></div><div style="flex:1">' +
            '<b>' + esc(nb.name) + '</b><div class="small muted">' + esc(nb.description) + '</div>' +
            '<div class="progress"><span style="width:' + Math.round(100 * nb.progress / nb.target) + '%"></span></div></div></div>'
            : '<b>All badges unlocked!</b>';

        // Combo card
        comboState = { combo: g.combo, lastElapsed: history && history.length ? history[0].elapsed : null };
        renderCombo();
    }
    function boardRows(rows) {
        return '<div class="lb">' + rows.map((r, i) => (i && r.rank > rows[i - 1].rank + 1 ? '<div class="lb-sep">&middot;&middot;&middot;</div>' : '') +
            '<div class="lb-row' + (r.is_you ? ' you' : '') + (r.rank <= 3 ? ' top' + r.rank : '') + '">' +
            '<span class="lb-rank">#' + r.rank + '</span><span>' + esc(r.name) + '</span><b class="num">' + r.points.toLocaleString() + '</b></div>').join('') + '</div>';
    }
    let comboState = null;
    const COMBO_WINDOW = 90;
    function renderCombo() {
        if (!APP.gamified || !comboState) return;
        const body = $('comboBody');
        if (comboState.lastElapsed == null) {
            body.innerHTML = 'Trade within ' + COMBO_WINDOW + ' seconds of your last trade to build a combo bonus.';
            return;
        }
        const left = Math.round(COMBO_WINDOW - ((Date.now() - startMs) / 1000 - comboState.lastElapsed));
        if (left > 0) {
            body.innerHTML = '<div><span class="combo-count">x' + Math.max(1, comboState.combo) + '</span> combo</div>' +
                '<div class="combo-live">Trade in the next ' + left + 's for +' + (15 * Math.max(1, comboState.combo)) + ' bonus pts</div>';
        } else {
            body.innerHTML = 'Combo ended. Trade twice within ' + COMBO_WINDOW + ' seconds to start a new one.';
        }
    }
    if (APP.gamified) setInterval(renderCombo, 1000);

    let rewardTimer = null;
    function showReward(r) {
        const box = $('reward');
        let html = '<div class="pts">+' + r.points + ' pts</div>' +
            r.breakdown.map((b) => '<div class="line"><span>' + esc(b[0]) + '</span><b>+' + b[1] + '</b></div>').join('');
        if (r.level_up) html += '<div class="extra"><i class="fa-solid fa-arrow-up"></i> Level up! You are now ' + esc(r.level_up) + '</div>';
        if (r.rank_to < r.rank_from) html += '<div class="extra"><i class="fa-solid fa-trophy"></i> You climbed to #' + r.rank_to + ' on the leaderboard</div>';
        r.badges.forEach((b) => { html += '<div class="badge-new"><i class="' + esc(b.icon) + '"></i> Badge unlocked: ' + esc(b.name) + '</div>'; });
        box.innerHTML = html;
        box.classList.remove('hidden');
        clearTimeout(rewardTimer);
        rewardTimer = setTimeout(() => box.classList.add('hidden'), r.badges.length || r.level_up ? 6000 : 3500);
        confetti(r.badges.length || r.level_up ? 160 : 70);
        track('reward_shown', { points: r.points, badges: r.badges.map((b) => b.name), level_up: r.level_up, rank_to: r.rank_to });
    }

    function confetti(count) {
        const canvas = $('confetti');
        if (!canvas) return;
        const ctx = canvas.getContext('2d');
        canvas.width = window.innerWidth;
        canvas.height = window.innerHeight;
        const colors = ['#7c3aed', '#f59e0b', '#10b981', '#3b82f6', '#ef4444', '#fde68a'];
        const parts = [];
        for (let i = 0; i < count; i++) {
            parts.push({
                x: canvas.width / 2 + (Math.random() - 0.5) * 200, y: canvas.height * 0.35,
                vx: (Math.random() - 0.5) * 12, vy: -Math.random() * 11 - 3,
                s: Math.random() * 6 + 4, r: Math.random() * Math.PI, vr: (Math.random() - 0.5) * 0.3,
                c: colors[i % colors.length],
            });
        }
        const t0 = performance.now();
        (function frame(now) {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            parts.forEach((p) => {
                p.vy += 0.35; p.x += p.vx; p.y += p.vy; p.r += p.vr;
                ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.r);
                ctx.fillStyle = p.c; ctx.fillRect(-p.s / 2, -p.s / 4, p.s, p.s / 2);
                ctx.restore();
            });
            if (now - t0 < 2200) requestAnimationFrame(frame);
            else ctx.clearRect(0, 0, canvas.width, canvas.height);
        })(t0);
    }

    // ---- start --------------------------------------------------------------------------------
    loadState();
    pollQuotes();
})();
