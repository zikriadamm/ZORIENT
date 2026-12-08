/* Main Frontend Application Controller for Antigravity Realtime Trading Desk */

const TF_SECONDS = { M1: 60, M5: 300, M15: 900, H1: 3600, H4: 14400, D1: 86400 };

const appState = {
  symbol: 'XAUUSD',
  brokerSymbol: 'XAUUSD-STDc',
  timeframe: 'M15',
  digits: 2,
  spec: null,
  tick: null,
  analysis: null,
  paper: null,
  orderType: 'MARKET', // 'MARKET' | 'LIMIT' | 'STOP'
  ws: null,
  aiCardVisible: true,
};

const $ = (id) => document.getElementById(id);

function showToast(msg, tone = '') {
  const el = document.createElement('div');
  el.className = `toast ${tone}`;
  el.textContent = msg;
  $('toastStack').appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function apiFetch(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

// ---------- Initialize Interactive Chart ----------

const chart = new window.TradingChartEngine($('mainChart'), {
  onHover(candle, price) {
    if (!candle) return;
    const diff = candle.c - candle.o;
    const cls = diff >= 0 ? 'text-bull' : 'text-bear';
    const d = appState.digits;
    $('ohlcReadout').innerHTML =
      `<b>${appState.brokerSymbol} · ${appState.timeframe}</b> · ${candle.dt} WITA · ` +
      `O:${candle.o.toFixed(d)} H:${candle.h.toFixed(d)} L:${candle.l.toFixed(d)} ` +
      `C:<b class="${cls}">${candle.c.toFixed(d)}</b>` +
      (candle.e20 ? ` · EMA20:${candle.e20.toFixed(d)}` : '') +
      (candle.vwap ? ` · VWAP:${candle.vwap.toFixed(d)}` : '');
  },
  async onSaveDrawing({ kind, data }) {
    try {
      await apiFetch('/api/drawings', {
        method: 'POST',
        body: JSON.stringify({ symbol: appState.symbol, timeframe: appState.timeframe, kind, data }),
      });
      const list = await apiFetch(`/api/drawings?symbol=${encodeURIComponent(appState.symbol)}`);
      chart.setManualDrawings(list.drawings || []);
      showToast(`Gambar ${kind.toUpperCase()} tersimpan (klik kanan di garis untuk hapus)`, 'bull');
      setActiveTool('pointer');
    } catch (err) {
      showToast(`Gagal simpan gambar: ${err.message}`, 'bear');
    }
  },
  async onDeleteDrawing(id) {
    try {
      await apiFetch(`/api/drawings/${encodeURIComponent(id)}`, { method: 'DELETE' });
      const list = await apiFetch(`/api/drawings?symbol=${encodeURIComponent(appState.symbol)}`);
      chart.setManualDrawings(list.drawings || []);
      showToast('1 garis manual dihapus', 'warn');
    } catch (err) {
      showToast(`Gagal hapus garis: ${err.message}`, 'bear');
    }
  },
  onPlannerChange(pl) {
    if (!pl || pl.mode === 'modify') return;
    const isBuyLimit = pl.side === 'BUY' && appState.tick && pl.entry < appState.tick.ask;
    const isSellLimit = pl.side === 'SELL' && appState.tick && pl.entry > appState.tick.bid;
    const mode = (isBuyLimit || isSellLimit) ? 'LIMIT' : 'STOP';
    appState.orderType = mode;
    document.querySelectorAll('#orderTypeTabs .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.otype === mode);
    });
    $('rowTriggerPrice').classList.remove('hidden');
    $('inputTrigger').value = pl.entry;
    if (pl.sl != null) $('inputSL').value = pl.sl;
    if (pl.tp != null) $('inputTP').value = pl.tp;
    refreshTicketRiskPreview();
  },
  async onPlannerConfirm(pl) {
    if (!pl) return;
    if (pl.mode === 'modify') {
      try {
        const res = await apiFetch(`/api/paper/position/${pl.posId}/modify`, {
          method: 'POST',
          body: JSON.stringify({ sl: pl.sl, tp: pl.tp }),
        });
        renderPaperState(res.paper);
        chart.clearOrderPlanner();
        showToast(`SL & TP posisi #${pl.posId} berhasil disimpan`, 'bull');
      } catch (err) {
        showToast(`Gagal simpan SL/TP: ${err.message}`, 'bear');
      }
      return;
    }
    const isBuyLimit = pl.side === 'BUY' && appState.tick && pl.entry < appState.tick.ask;
    const isSellLimit = pl.side === 'SELL' && appState.tick && pl.entry > appState.tick.bid;
    appState.orderType = (isBuyLimit || isSellLimit) ? 'LIMIT' : 'STOP';
    $('rowTriggerPrice').classList.remove('hidden');
    $('inputTrigger').value = pl.entry;
    if (pl.sl != null) $('inputSL').value = pl.sl;
    if (pl.tp != null) $('inputTP').value = pl.tp;
    await submitDemoOrder(pl.side);
    chart.clearOrderPlanner();
  },
  onPlannerCancel() {
    showToast('Mode garis order dibatalkan', 'warn');
  },
  async onModifyPositionLine(posId, field, newPrice) {
    const all = [...(appState.paper?.open_positions || []), ...(appState.paper?.pending_orders || [])];
    const target = all.find((p) => p.id === posId);
    if (!target) return;
    const sl = field === 'sl' ? newPrice : target.sl;
    const tp = field === 'tp' ? newPrice : target.tp;
    try {
      const res = await apiFetch(`/api/paper/position/${posId}/modify`, {
        method: 'POST',
        body: JSON.stringify({ sl, tp }),
      });
      renderPaperState(res.paper);
      showToast(`${field.toUpperCase()} #${posId} digeser ke ${newPrice.toFixed(appState.digits)}`, 'bull');
    } catch (err) {
      showToast(`Gagal geser ${field.toUpperCase()}: ${err.message}`, 'bear');
      syncChartPositions();
    }
  },
});

function setActiveTool(tool) {
  chart.setTool(tool);
  document.querySelectorAll('.tool-btn[data-tool]').forEach((b) => {
    b.classList.toggle('active', b.dataset.tool === tool);
  });
}

// ---------- Load Symbol + Timeframe Data ----------

async function loadChartData(symbol = appState.symbol, tf = appState.timeframe, preserveView = false) {
  if (symbol.toUpperCase() !== appState.symbol) chart.clearOrderPlanner();
  appState.symbol = symbol.toUpperCase();
  appState.timeframe = tf.toUpperCase();

  // Sync topbar pills
  document.querySelectorAll('#watchlistPills .pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.sym === appState.symbol);
  });
  document.querySelectorAll('#tfPills .tf-btn').forEach((b) => {
    b.classList.toggle('active', b.dataset.tf === appState.timeframe);
  });

  // Notify WebSocket subscription
  if (appState.ws && appState.ws.readyState === WebSocket.OPEN) {
    appState.ws.send(JSON.stringify({ action: 'subscribe', symbol: appState.symbol, tf: appState.timeframe }));
  }

  try {
    const [candleRes, analysisRes, drawRes] = await Promise.all([
      apiFetch(`/api/candles?symbol=${encodeURIComponent(appState.symbol)}&tf=${appState.timeframe}&count=220`),
      apiFetch(`/api/analysis?symbol=${encodeURIComponent(appState.symbol)}&tf=${appState.timeframe}`),
      apiFetch(`/api/drawings?symbol=${encodeURIComponent(appState.symbol)}`),
    ]);

    appState.brokerSymbol = candleRes.broker_symbol;
    appState.digits = candleRes.digits;
    appState.spec = candleRes.spec;
    appState.tick = candleRes.tick;
    $('ticketSymbolTitle').textContent = `Entry Demo · ${candleRes.broker_symbol}`;

    // Feed freshness badge
    const fb = $('feedBadge');
    const sb = $('staleBanner');
    if (candleRes.feed_status === 'LIVE') {
      fb.className = 'status-pill live';
      fb.textContent = '● LIVE MT5';
      sb.classList.add('hidden');
    } else if (candleRes.feed_status === 'STALE') {
      fb.className = 'status-pill stale';
      fb.textContent = '● CACHE DELAY';
      sb.textContent = `⚠ ${candleRes.stale_note}`;
      sb.classList.remove('hidden');
    } else {
      fb.className = 'status-pill offline';
      fb.textContent = '● SIMULASI';
      sb.textContent = `⚠ ${candleRes.stale_note || 'MT5 tidak terhubung.'}`;
      sb.classList.remove('hidden');
    }

    chart.setData({
      candles: candleRes.candles,
      digits: candleRes.digits,
      tfSeconds: TF_SECONDS[appState.timeframe] || 900,
      tick: candleRes.tick,
      preserveView,
    });
    chart.setManualDrawings(drawRes.drawings || []);
    applyAnalysisOverlay(analysisRes, false);
    updateQuoteTicket(candleRes.tick);
    syncChartPositions();

    const last = candleRes.candles[candleRes.candles.length - 1];
    if (last) {
      $('ohlcReadout').textContent = `${candleRes.broker_symbol} · ${appState.timeframe} · Close ${last.c.toFixed(appState.digits)} (${last.dt} WITA)`;
    }
  } catch (err) {
    showToast(`Gagal muat ${symbol}: ${err.message}`, 'bear');
  }
}

// ---------- Apply AI / Auto-Scan Overlay ----------

function applyAnalysisOverlay(analysis, notify = false) {
  if (!analysis) return;
  appState.analysis = analysis;
  chart.setAnalysis(analysis);

  // Badges: SSMT, CRT, QT
  const ssmt = analysis.ssmt;
  const ssmtEl = $('ssmtBadge');
  if (ssmt) {
    ssmtEl.textContent = ssmt.headline || 'SSMT';
    ssmtEl.title = ssmt.detail || '';
    ssmtEl.className = 'mini-badge ' + (
      ssmt.status === 'BULLISH_SSMT' || ssmt.status === 'ALIGNED_BULL' ? 'bull'
      : ssmt.status === 'BEARISH_SSMT' || ssmt.status === 'ALIGNED_BEAR' ? 'bear'
      : 'neutral'
    );
  }

  const crt = analysis.crt;
  const crtEl = $('crtBadge');
  if (crt) {
    const labelMap = {
      BULLISH_TURTLE_SOUP: `CRT ${crt.htf_timeframe}: BULL SWEEP`,
      BEARISH_TURTLE_SOUP: `CRT ${crt.htf_timeframe}: BEAR SWEEP`,
      BREAKOUT_UP: `CRT ${crt.htf_timeframe}: BREAK UP`,
      BREAKOUT_DOWN: `CRT ${crt.htf_timeframe}: BREAK DN`,
      INSIDE_RANGE: `CRT ${crt.htf_timeframe}: INSIDE`,
    };
    crtEl.textContent = labelMap[crt.sweep_status] || `CRT ${crt.htf_timeframe}`;
    crtEl.title = crt.sweep_detail || '';
    crtEl.className = 'mini-badge ' + (
      crt.sweep_status.includes('BULL') || crt.sweep_status === 'BREAKOUT_UP' ? 'bull'
      : crt.sweep_status.includes('BEAR') || crt.sweep_status === 'BREAKOUT_DOWN' ? 'bear'
      : 'neutral'
    );
  } else {
    crtEl.textContent = 'CRT: -';
    crtEl.className = 'mini-badge neutral';
  }

  const qtCur = analysis.quarterly?.current;
  const qtEl = $('qtBadge');
  if (qtCur) {
    qtEl.textContent = `QT: ${qtCur.macro_session} ${qtCur.quarter} (${qtCur.phase})`;
    qtEl.className = 'mini-badge ' + (qtCur.quarter === 'Q3' ? 'bull' : qtCur.quarter === 'Q2' ? 'warn' : 'neutral');
  }

  const ch = analysis.cup_handle;
  const cupEl = $('cupBadge');
  if (ch) {
    cupEl.textContent = `Cup&H ${ch.direction === 'BULLISH' ? '▲' : '▼'} ${ch.status === 'BREAKOUT' ? 'BREAKOUT' : 'HANDLE'} (1:${ch.rr})`;
    cupEl.title = ch.detail || '';
    cupEl.className = 'mini-badge ' + (ch.direction === 'BULLISH' ? 'bull' : 'bear');
    cupEl.classList.remove('hidden');
  } else {
    cupEl.classList.add('hidden');
  }

  const of = analysis.order_flow;
  const ofEl = $('ofBadge');
  if (of && ofEl) {
    ofEl.textContent = of.headline || 'OF: -';
    ofEl.title = of.detail || '';
    ofEl.className = 'mini-badge ' + (
      of.status === 'BUYER_DOMINANT' || of.status === 'BULLISH_CVD_DIV' ? 'bull'
      : of.status === 'SELLER_DOMINANT' || of.status === 'BEARISH_CVD_DIV' ? 'bear'
      : 'neutral'
    );
  }

  const op = analysis.ote_poc;
  const oteEl = $('oteBadge');
  if (op && oteEl) {
    const d = appState.digits;
    oteEl.textContent = `OTE ${op.fib_705.toFixed(d)} · PoC ${op.poc.toFixed(d)}${op.poc_in_ote ? ' ★A+' : ''}`;
    oteEl.title = op.detail || '';
    oteEl.className = 'mini-badge ' + (op.poc_in_ote ? 'warn' : (op.direction === 'BULLISH' ? 'bull' : 'bear'));
  } else if (oteEl) {
    oteEl.textContent = 'OTE: -';
    oteEl.className = 'mini-badge neutral';
  }

  // Floating AI Note Card
  $('aiSourceTag').textContent = analysis.source === 'ai_chat' ? 'AI CHAT' : 'AUTO-SCAN';
  $('aiTitle').textContent = analysis.title || `${analysis.symbol} ${analysis.timeframe}`;
  const bEl = $('aiBiasBadge');
  bEl.textContent = analysis.bias || 'NEUTRAL';
  bEl.className = `bias-pill ${analysis.bias || 'NEUTRAL'}`;
  $('aiTime').textContent = `Update: ${analysis.generated_at_wita || '-'}`;

  const ul = $('aiNotesList');
  ul.innerHTML = '';
  (analysis.notes || []).forEach((n) => {
    const li = document.createElement('li');
    li.textContent = n;
    ul.appendChild(li);
  });

  if (analysis.rr_box) {
    const rr = analysis.rr_box;
    const d = appState.digits;
    $('aiRrText').textContent = `${rr.side} @ ${Number(rr.entry).toFixed(d)} · SL ${Number(rr.sl).toFixed(d)} · TP ${Number(rr.tp).toFixed(d)} (1:${rr.rr})`;
    $('aiRrRow').classList.remove('hidden');
  } else {
    $('aiRrRow').classList.add('hidden');
  }

  if (appState.aiCardVisible) {
    $('aiOverlayCard').classList.remove('hidden');
  }
  if (notify) {
    showToast(`Analisa baru digambar: ${analysis.title}`, analysis.bias === 'BULLISH' ? 'bull' : analysis.bias === 'BEARISH' ? 'bear' : '');
  }
}

// ---------- Order Ticket & Soft Risk Guardrail ----------

function updateQuoteTicket(tick) {
  if (!tick) return;
  const d = appState.digits;
  $('liveBid').textContent = Number(tick.bid).toFixed(d);
  $('liveAsk').textContent = Number(tick.ask).toFixed(d);
  $('ticketSpread').textContent = `Spread ${tick.spread_pips}p`;
  refreshTicketRiskPreview();
}

function getTicketSideGuess() {
  const entry = appState.orderType === 'MARKET'
    ? (appState.tick?.ask || 0)
    : (parseFloat($('inputTrigger').value) || appState.tick?.ask || 0);
  const sl = parseFloat($('inputSL').value);
  if (sl > 0 && entry > 0) {
    return sl < entry ? 'BUY' : 'SELL';
  }
  return 'BUY';
}

function refreshTicketRiskPreview() {
  const acc = appState.paper?.account;
  const spec = appState.spec;
  if (!acc || !spec || !appState.tick) return;

  const lot = parseFloat($('inputLot').value) || 0;
  const sl = parseFloat($('inputSL').value) || 0;
  const tp = parseFloat($('inputTP').value) || 0;
  const side = getTicketSideGuess();
  const entry = appState.orderType === 'MARKET'
    ? (side === 'BUY' ? appState.tick.ask : appState.tick.bid)
    : (parseFloat($('inputTrigger').value) || appState.tick.ask);

  const warnBox = $('riskWarningBox');
  const warnings = [];

  // Approximate P&L multiplier matching backend paper_engine
  let perUnit = (spec.tick_size > 0 && spec.tick_value > 0) ? (spec.tick_value / spec.tick_size) : Math.max(1, spec.contract_size);
  const accC = (acc.currency || 'USC').toUpperCase();
  const spC = (spec.account_currency || accC).toUpperCase();
  if (accC === 'USD' && spC === 'USC') perUnit /= 100;
  else if (accC === 'USC' && spC === 'USD') perUnit *= 100;

  let riskAmt = null;
  if (!sl || sl <= 0) {
    $('estRisk').textContent = 'Tanpa SL';
    warnings.push('⚠ Tanpa Stop Loss — disarankan pasang SL untuk melindungi saldo demo.');
  } else {
    riskAmt = Math.abs(entry - sl) * lot * perUnit;
    const pct = acc.balance > 0 ? (riskAmt / acc.balance) * 100 : 0;
    $('estRisk').textContent = `${riskAmt.toFixed(2)} ${accC} (${pct.toFixed(1)}%)`;
    if (pct > 2.0) {
      warnings.push(`⚠ Risiko ${pct.toFixed(1)}% melebihi batas aman 2% per trade (tetap boleh klik).`);
    }
  }

  if (tp > 0 && riskAmt && riskAmt > 0) {
    const rewAmt = Math.abs(tp - entry) * lot * perUnit;
    const rr = rewAmt / riskAmt;
    $('estRR').textContent = `1 : ${rr.toFixed(2)}`;
    if (rr < 1.0) warnings.push(`⚠ Risk:Reward 1:${rr.toFixed(2)} di bawah 1:1.`);
  } else {
    $('estRR').textContent = '-';
  }

  if (warnings.length > 0) {
    warnBox.innerHTML = warnings.join('<br>');
    warnBox.classList.remove('hidden');
  } else {
    warnBox.classList.add('hidden');
  }
}

async function submitDemoOrder(side) {
  const lot = parseFloat($('inputLot').value);
  const sl = parseFloat($('inputSL').value) || null;
  const tp = parseFloat($('inputTP').value) || null;
  const trig = parseFloat($('inputTrigger').value) || null;
  const tag = $('inputSetupTag').value;

  let orderType = 'MARKET';
  if (appState.orderType === 'LIMIT') orderType = side === 'BUY' ? 'BUY_LIMIT' : 'SELL_LIMIT';
  if (appState.orderType === 'STOP') orderType = side === 'BUY' ? 'BUY_STOP' : 'SELL_STOP';

  try {
    const res = await apiFetch('/api/paper/order', {
      method: 'POST',
      body: JSON.stringify({
        symbol: appState.symbol,
        side,
        order_type: orderType,
        volume: lot,
        trigger_price: orderType === 'MARKET' ? null : trig,
        sl,
        tp,
        setup_tag: tag,
      }),
    });
    renderPaperState(res.paper);
    if (res.position?.status === 'PENDING') {
      document.querySelector('.dock-tab[data-tab="pending"]')?.click();
    } else if (res.position?.status === 'OPEN') {
      document.querySelector('.dock-tab[data-tab="open"]')?.click();
    }
    showToast(
      `${orderType === 'MARKET' ? side : orderType} ${lot} lot ${appState.symbol} @ ${res.position.open_price}`,
      side === 'BUY' ? 'bull' : 'bear'
    );
  } catch (err) {
    showToast(`Order ditolak: ${err.message}`, 'bear');
  }
}

// ---------- Render Demo Account, Tables & Stats ----------

function syncChartPositions() {
  if (!appState.paper) return;
  const open = (appState.paper.open_positions || []).filter((p) => p.symbol === appState.symbol);
  const pend = (appState.paper.pending_orders || []).filter((p) => p.symbol === appState.symbol);
  chart.setPositions(open, pend);
}

const _renderCache = {
  openSig: '',
  pendSig: '',
  histSig: '',
};

function renderPaperState(paper) {
  if (!paper) return;
  appState.paper = paper;
  const acc = paper.account;
  const c = acc.currency;

  $('accBalance').textContent = `${acc.balance.toFixed(2)} ${c}`;
  $('accEquity').textContent = `${acc.equity.toFixed(2)} ${c}`;
  const flEl = $('accFloating');
  flEl.textContent = `${acc.floating_pnl >= 0 ? '+' : ''}${acc.floating_pnl.toFixed(2)} ${c}`;
  flEl.className = `mono ${acc.floating_pnl > 0 ? 'text-bull' : acc.floating_pnl < 0 ? 'text-bear' : ''}`;
  $('accFreeMargin').textContent = `${acc.free_margin.toFixed(2)} ${c}`;

  $('countOpen').textContent = paper.open_positions.length;
  $('countPending').textContent = paper.pending_orders.length;
  $('countClosed').textContent = paper.closed_trades.length;

  // 1. Open Positions Table: rebuild DOM ONLY when structure (ids/vol/sl/tp) changes; otherwise update Live & P&L in-place!
  const tbOpen = $('tbodyOpen');
  const openSig = paper.open_positions.map((p) => `${p.id}:${p.volume}:${p.sl}:${p.tp}`).join('|');
  if (openSig !== _renderCache.openSig) {
    _renderCache.openSig = openSig;
    if (paper.open_positions.length === 0) {
      tbOpen.innerHTML = `<tr><td colspan="11" class="empty-row">Belum ada posisi demo aktif. Gunakan panel kanan untuk simulasi entry.</td></tr>`;
    } else {
      tbOpen.innerHTML = paper.open_positions.map((p) => {
        const d = p.digits || 2;
        const pnlCls = p.floating_pnl >= 0 ? 'text-bull' : 'text-bear';
        const sign = p.floating_pnl >= 0 ? '+' : '';
        return `<tr data-pos-id="${p.id}">
          <td>#${p.id}</td>
          <td><b>${p.symbol}</b></td>
          <td><span class="side-tag ${p.side}">${p.side}</span></td>
          <td>${p.volume.toFixed(2)}</td>
          <td>${p.open_price.toFixed(d)}</td>
          <td id="px-${p.id}">${(p.current_price ?? p.open_price).toFixed(d)}</td>
          <td>${p.sl ? p.sl.toFixed(d) : '-'}</td>
          <td>${p.tp ? p.tp.toFixed(d) : '-'}</td>
          <td>${p.setup_tag || '-'}</td>
          <td id="pnl-${p.id}" class="${pnlCls}"><b>${sign}${p.floating_pnl.toFixed(2)} ${c}</b></td>
          <td>
            <div class="act-group">
              <button class="act-btn be" onclick="window.actBE(${p.id})" title="Geser SL ke Breakeven+">BE+</button>
              <button class="act-btn" onclick="window.actPartial(${p.id})" title="Tutup 50% posisi">50%</button>
              <button class="act-btn" onclick="window.openModify(${p.id}, ${p.sl || 'null'}, ${p.tp || 'null'}, '${p.symbol}')">SL/TP</button>
              <button class="act-btn close" onclick="window.actClose(${p.id})">Close</button>
            </div>
          </td>
        </tr>`;
      }).join('');
    }
  } else {
    // Ultra-fast in-place text update (zero DOM thrashing!)
    for (const p of paper.open_positions) {
      const d = p.digits || 2;
      const pxEl = $(`px-${p.id}`);
      if (pxEl) pxEl.textContent = (p.current_price ?? p.open_price).toFixed(d);
      const pnlEl = $(`pnl-${p.id}`);
      if (pnlEl) {
        const sign = p.floating_pnl >= 0 ? '+' : '';
        pnlEl.className = p.floating_pnl >= 0 ? 'text-bull' : 'text-bear';
        pnlEl.firstElementChild.textContent = `${sign}${p.floating_pnl.toFixed(2)} ${c}`;
      }
    }
  }

  // 2. Pending Orders Table: rebuild ONLY when pending list changes
  const pendSig = paper.pending_orders.map((o) => `${o.id}:${o.trigger_price}:${o.sl}:${o.tp}`).join('|');
  if (pendSig !== _renderCache.pendSig) {
    _renderCache.pendSig = pendSig;
    const tbPend = $('tbodyPending');
    if (paper.pending_orders.length === 0) {
      tbPend.innerHTML = `<tr><td colspan="10" class="empty-row">Tidak ada pending order (Limit / Stop).</td></tr>`;
    } else {
      tbPend.innerHTML = paper.pending_orders.map((o) => {
        const d = o.digits || 2;
        return `<tr>
          <td>#${o.id}</td>
          <td><b>${o.symbol}</b></td>
          <td><span class="side-tag ${o.side}">${o.order_type}</span></td>
          <td>${o.volume.toFixed(2)}</td>
          <td>${o.trigger_price.toFixed(d)}</td>
          <td>${o.sl ? o.sl.toFixed(d) : '-'}</td>
          <td>${o.tp ? o.tp.toFixed(d) : '-'}</td>
          <td>${o.setup_tag || '-'}</td>
          <td>${o.opened_wita}</td>
          <td><button class="act-btn close" onclick="window.actCancelPending(${o.id})">Batal</button></td>
        </tr>`;
      }).join('');
    }
  }

  // 3. Closed Journal Table: rebuild ONLY when closed trades actually change
  const topClosed = paper.closed_trades[0]?.id ?? 0;
  const histSig = `${paper.closed_trades.length}:${topClosed}`;
  if (histSig !== _renderCache.histSig) {
    _renderCache.histSig = histSig;
    const tbHist = $('tbodyHistory');
    if (paper.closed_trades.length === 0) {
      tbHist.innerHTML = `<tr><td colspan="10" class="empty-row">Belum ada riwayat trade tertutup.</td></tr>`;
    } else {
      tbHist.innerHTML = paper.closed_trades.map((t) => {
        const d = t.digits || 2;
        const cls = t.realized_pnl >= 0 ? 'text-bull' : 'text-bear';
        const sign = t.realized_pnl >= 0 ? '+' : '';
        return `<tr>
          <td>#${t.id}</td>
          <td><b>${t.symbol}</b></td>
          <td><span class="side-tag ${t.side}">${t.side}</span></td>
          <td>${t.volume.toFixed(2)}</td>
          <td>${t.open_price.toFixed(d)}</td>
          <td>${t.close_price != null ? t.close_price.toFixed(d) : '-'}</td>
          <td>${t.close_reason || '-'}</td>
          <td>${t.setup_tag || '-'}</td>
          <td class="${cls}"><b>${sign}${t.realized_pnl.toFixed(2)} ${c}</b></td>
          <td>${t.closed_wita}</td>
        </tr>`;
      }).join('');
    }
  }

  syncChartPositions();
}

async function loadStatsTab() {
  try {
    const st = await apiFetch('/api/paper/stats');
    const c = st.currency;
    $('statsKpis').innerHTML = `
      <div class="kpi-box"><span>Total Trade</span><strong>${st.total_trades} (${st.wins}W / ${st.losses}L)</strong></div>
      <div class="kpi-box"><span>Winrate</span><strong class="${st.winrate_pct >= 50 ? 'text-bull' : 'text-bear'}">${st.winrate_pct}%</strong></div>
      <div class="kpi-box"><span>Net P&amp;L</span><strong class="${st.net_pnl >= 0 ? 'text-bull' : 'text-bear'}">${st.net_pnl >= 0 ? '+' : ''}${st.net_pnl.toFixed(2)} ${c}</strong></div>
      <div class="kpi-box"><span>Profit Factor</span><strong>${st.profit_factor}</strong></div>
      <div class="kpi-box"><span>Avg Win / Loss</span><strong>+${st.avg_win} / -${st.avg_loss}</strong></div>
      <div class="kpi-box"><span>Max Drawdown</span><strong class="text-bear">-${st.max_drawdown_pct}%</strong></div>
    `;

    $('setupBreakdown').innerHTML =
      `<div class="equity-title">Performa per Setup</div>` +
      (st.by_setup.length === 0
        ? `<div class="muted-sm">Belum ada data jurnal.</div>`
        : st.by_setup.map((b) =>
            `<div class="setup-row"><span>${b.tag} (${b.trades}x)</span><span class="mono ${b.net_pnl >= 0 ? 'text-bull' : 'text-bear'}">${b.winrate}% · ${b.net_pnl >= 0 ? '+' : ''}${b.net_pnl}</span></div>`
          ).join(''));

    drawEquityCurve(st.equity_curve || []);
  } catch (err) {
    showToast(`Gagal muat statistik: ${err.message}`, 'bear');
  }
}

function drawEquityCurve(points) {
  const cv = $('equityCanvas');
  const ctx = cv.getContext('2d');
  const rect = cv.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const W = Math.max(200, rect.width);
  const H = Math.max(90, rect.height || 105);
  cv.width = W * dpr;
  cv.height = H * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  if (points.length < 2) {
    ctx.fillStyle = '#8b9bb4';
    ctx.font = '11px system-ui, sans-serif';
    ctx.fillText('Tutup minimal 1 trade untuk melihat kurva equity.', 10, H / 2);
    return;
  }

  const vals = points.map((p) => p.balance);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(1, maxV - minV);
  const pad = 10;

  ctx.beginPath();
  ctx.strokeStyle = vals[vals.length - 1] >= vals[0] ? '#10b981' : '#ef4444';
  ctx.lineWidth = 2;
  points.forEach((p, i) => {
    const x = pad + (i / (points.length - 1)) * (W - pad * 2);
    const y = H - pad - ((p.balance - minV) / span) * (H - pad * 2);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
}

async function loadLiveMt5Readonly() {
  try {
    const data = await apiFetch('/api/live-mt5/readonly');
    if (!data.connected || !data.account) {
      $('liveMt5Summary').textContent = 'Terminal MT5 belum terhubung.';
      $('tbodyLiveMt5').innerHTML = `<tr><td colspan="10" class="empty-row">Tidak terhubung ke MT5.</td></tr>`;
      return;
    }
    const a = data.account;
    $('liveMt5Summary').innerHTML =
      `<span>Login: <b>${a.login}</b> (${a.trade_mode})</span>` +
      `<span>Server: <b>${a.server}</b></span>` +
      `<span>Balance: <b>${a.balance} ${a.currency}</b></span>` +
      `<span>Equity: <b>${a.equity} ${a.currency}</b></span>` +
      `<span>Margin Level: <b>${a.margin_level}%</b></span>`;

    if (data.positions.length === 0) {
      $('tbodyLiveMt5').innerHTML = `<tr><td colspan="10" class="empty-row">Tidak ada posisi aktif di akun live MT5.</td></tr>`;
    } else {
      $('tbodyLiveMt5').innerHTML = data.positions.map((p) => {
        const cls = p.profit >= 0 ? 'text-bull' : 'text-bear';
        return `<tr>
          <td>${p.ticket}</td>
          <td><b>${p.symbol}</b></td>
          <td><span class="side-tag ${p.side}">${p.side}</span></td>
          <td>${p.volume}</td>
          <td>${p.open_price}</td>
          <td>${p.current_price}</td>
          <td>${p.sl || '-'}</td>
          <td>${p.tp || '-'}</td>
          <td class="${cls}"><b>${p.profit >= 0 ? '+' : ''}${p.profit} ${a.currency}</b></td>
          <td>${p.open_wita}</td>
        </tr>`;
      }).join('');
    }
  } catch (err) {
    showToast(`Gagal baca Live MT5: ${err.message}`, 'bear');
  }
}

// ---------- Position Quick Actions (Window Global) ----------

window.actBE = async (id) => {
  try {
    const res = await apiFetch(`/api/paper/position/${id}/breakeven`, { method: 'POST' });
    renderPaperState(res.paper);
    showToast(`SL #${id} digeser ke Breakeven+ (${res.position.sl})`, 'bull');
  } catch (err) {
    showToast(err.message, 'warn');
  }
};

window.actPartial = async (id) => {
  try {
    const res = await apiFetch(`/api/paper/position/${id}/partial-close`, {
      method: 'POST',
      body: JSON.stringify({ fraction: 0.5 }),
    });
    renderPaperState(res.paper);
    showToast(`Partial Close 50% posisi #${id} selesai`, 'bull');
  } catch (err) {
    showToast(err.message, 'bear');
  }
};

window.actClose = async (id) => {
  try {
    const res = await apiFetch(`/api/paper/position/${id}/close`, { method: 'POST' });
    renderPaperState(res.paper);
    const p = res.position;
    showToast(`Close #${id} (${p.symbol}): ${p.realized_pnl >= 0 ? '+' : ''}${p.realized_pnl}`, p.realized_pnl >= 0 ? 'bull' : 'bear');
  } catch (err) {
    showToast(err.message, 'bear');
  }
};

window.actCancelPending = async (id) => {
  try {
    const res = await apiFetch(`/api/paper/pending/${id}`, { method: 'DELETE' });
    renderPaperState(res.paper);
    showToast(`Pending #${id} dibatalkan`, 'warn');
  } catch (err) {
    showToast(err.message, 'bear');
  }
};

window.openModify = async (id, sl, tp, sym) => {
  const all = [...(appState.paper?.open_positions || []), ...(appState.paper?.pending_orders || [])];
  const pos = all.find((p) => p.id === id);
  if (!pos) return;
  if (pos.symbol !== appState.symbol) {
    await loadChartData(pos.symbol, appState.timeframe);
  }
  setActiveTool('pointer');
  const d = pos.digits ?? appState.digits;
  const pip = pos.pip_size || appState.spec?.pip_size || 0.1;
  const ref = pos.current_price || pos.open_price;
  const atr = appState.analysis?.metrics?.atr14 || Math.max(pip * 25, ref * 0.002);
  const initSl = pos.sl ?? Number((pos.side === 'BUY' ? ref - atr * 1.1 : ref + atr * 1.1).toFixed(d));
  const initTp = pos.tp ?? Number((pos.side === 'BUY' ? ref + atr * 2.0 : ref - atr * 2.0).toFixed(d));
  chart.setOrderPlanner({
    mode: 'modify',
    posId: pos.id,
    side: pos.side,
    entry: pos.open_price,
    sl: initSl,
    tp: initTp,
    pipSize: pip,
  });
  showToast(`Geser garis SL & TP #${pos.id} di chart, lalu klik "✓ Simpan SL/TP"`, 'bull');
};

// ---------- WebSocket Realtime Stream ----------

function connectWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/ws/live?symbol=${encodeURIComponent(appState.symbol)}&tf=${appState.timeframe}`;
  const ws = new WebSocket(url);
  appState.ws = ws;

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.server_wita) {
      $('clockWita').textContent = `${msg.server_wita} WITA`;
    }
    if (msg.type === 'hello' && msg.paper) {
      renderPaperState(msg.paper);
    } else if (msg.type === 'tick') {
      const q = msg.quotes?.[appState.symbol];
      if (q) {
        appState.tick = q;
        chart.updateLiveTick(q);
        updateQuoteTicket(q);
      }
      if (msg.paper) renderPaperState(msg.paper);
      for (const evItem of (msg.events || [])) {
        if (evItem.event === 'TP_HIT') {
          showToast(`🎯 TP HIT #${evItem.id} ${evItem.symbol}: +${evItem.pnl}`, 'bull');
        } else if (evItem.event === 'SL_HIT') {
          showToast(`🛑 SL HIT #${evItem.id} ${evItem.symbol}: ${evItem.pnl}`, 'bear');
        } else if (evItem.event === 'PENDING_FILLED') {
          showToast(`⚡ Pending #${evItem.id} ${evItem.side} ${evItem.symbol} aktif @ ${evItem.price}`, 'warn');
        }
      }
    } else if (msg.type === 'paper_update' && msg.paper) {
      renderPaperState(msg.paper);
    } else if (msg.type === 'analysis_update') {
      const shouldNotify = !msg.silent;
      if (msg.switch_view && (msg.symbol !== appState.symbol || msg.timeframe !== appState.timeframe)) {
        appState.aiCardVisible = true;
        loadChartData(msg.symbol, msg.timeframe, false).then(() => {
          applyAnalysisOverlay(msg.analysis, shouldNotify);
        });
      } else if (msg.symbol === appState.symbol && (!msg.timeframe || msg.timeframe === appState.timeframe)) {
        if (shouldNotify) appState.aiCardVisible = true;
        applyAnalysisOverlay(msg.analysis, shouldNotify);
      }
    } else if (msg.type === 'analysis_cleared' && msg.symbol === appState.symbol) {
      chart.setAnalysis(null);
      $('aiOverlayCard').classList.add('hidden');
    }
  };

  ws.onclose = () => {
    setTimeout(connectWebSocket, 1800);
  };
}

// ---------- Wire UI Events ----------

function bindUI() {
  // Watchlist pills
  document.querySelectorAll('#watchlistPills .pill').forEach((btn) => {
    btn.addEventListener('click', () => loadChartData(btn.dataset.sym, appState.timeframe));
  });

  // Timeframe pills
  document.querySelectorAll('#tfPills .tf-btn').forEach((btn) => {
    btn.addEventListener('click', () => loadChartData(appState.symbol, btn.dataset.tf));
  });

  // Layer toggles
  document.querySelectorAll('#layerToggles .layer-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const key = btn.dataset.layer;
      const next = !btn.classList.contains('active');
      btn.classList.toggle('active', next);
      chart.setLayer(key, next);
    });
  });

  // Symbol Search
  let searchTimer = null;
  const searchIn = $('symbolSearch');
  const drop = $('searchDropdown');
  searchIn.addEventListener('input', () => {
    clearTimeout(searchTimer);
    const q = searchIn.value.trim();
    if (!q) { drop.classList.add('hidden'); return; }
    searchTimer = setTimeout(async () => {
      try {
        const res = await apiFetch(`/api/symbols?q=${encodeURIComponent(q)}`);
        const items = res.matches || [];
        if (items.length === 0) {
          drop.innerHTML = `<div class="search-item muted">Tidak ditemukan di MT5</div>`;
        } else {
          drop.innerHTML = items.map((s) => `<div class="search-item" data-pick="${s}"><span>${s}</span><small class="muted">MT5</small></div>`).join('');
          drop.querySelectorAll('[data-pick]').forEach((el) => {
            el.addEventListener('click', () => {
              drop.classList.add('hidden');
              searchIn.value = '';
              loadChartData(el.dataset.pick, appState.timeframe);
            });
          });
        }
        drop.classList.remove('hidden');
      } catch (_) {}
    }, 220);
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.search-wrap')) drop.classList.add('hidden');
  });

  // Auto-Scan button
  $('btnAutoScan').addEventListener('click', async () => {
    const btn = $('btnAutoScan');
    btn.disabled = true;
    btn.textContent = 'Scanning...';
    try {
      const payload = await apiFetch(`/api/analysis/auto?symbol=${encodeURIComponent(appState.symbol)}&tf=${appState.timeframe}`, { method: 'POST' });
      appState.aiCardVisible = true;
      applyAnalysisOverlay(payload, true);
    } catch (err) {
      showToast(`Auto-Scan gagal: ${err.message}`, 'bear');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Auto-Scan';
    }
  });

  // Theme Toggle (Dark TradingView Pro <-> Clean Light iBall Cycle)
  $('btnTheme').addEventListener('click', () => {
    const html = document.documentElement;
    const isDark = html.getAttribute('data-theme') === 'dark';
    html.setAttribute('data-theme', isDark ? 'light' : 'dark');
    $('btnTheme').textContent = isDark ? '☾ Dark' : '☀ Light';
    chart.draw();
  });

  // Left Drawing Rail
  document.querySelectorAll('.tool-btn[data-tool]').forEach((btn) => {
    btn.addEventListener('click', () => setActiveTool(btn.dataset.tool));
  });
  $('btnFitChart').addEventListener('click', () => chart.fitView());
  $('btnClearDrawings').addEventListener('click', async () => {
    await apiFetch(`/api/drawings?symbol=${encodeURIComponent(appState.symbol)}`, { method: 'DELETE' });
    chart.setManualDrawings([]);
    showToast('Semua gambar manual dibersihkan', 'warn');
  });

  // AI Card toggle & Copy RR plan into demo ticket
  $('btnToggleAiCard').addEventListener('click', () => {
    appState.aiCardVisible = !appState.aiCardVisible;
    $('aiOverlayCard').classList.toggle('hidden', !appState.aiCardVisible);
  });
  $('btnCloseAiCard').addEventListener('click', () => {
    appState.aiCardVisible = false;
    $('aiOverlayCard').classList.add('hidden');
  });
  $('btnCopyPlanToTicket').addEventListener('click', async () => {
    const rr = appState.analysis?.rr_box;
    if (!rr) return;
    const side = (rr.side || 'BUY').toUpperCase();
    const bid = appState.tick?.bid;
    const ask = appState.tick?.ask;
    const isBuyLimit = side === 'BUY' && ask != null && rr.entry < ask;
    const isSellLimit = side === 'SELL' && bid != null && rr.entry > bid;
    const targetMode = (isBuyLimit || isSellLimit) ? 'LIMIT' : 'STOP';

    appState.orderType = targetMode;
    document.querySelectorAll('#orderTypeTabs .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.otype === targetMode);
    });
    $('rowTriggerPrice').classList.remove('hidden');
    $('inputTrigger').value = rr.entry;
    $('inputSL').value = rr.sl;
    $('inputTP').value = rr.tp;
    refreshTicketRiskPreview();

    await submitDemoOrder(side);
  });

  // Visual Chart Order Drag launchers (+ Garis BUY / + Garis SELL)
  const launchVisualPlanner = (side) => {
    if (!appState.tick) {
      showToast('Tunggu harga live termuat terlebih dahulu', 'warn');
      return;
    }
    setActiveTool('pointer');
    const d = appState.digits;
    const pip = appState.spec?.pip_size || 0.1;
    const atr = appState.analysis?.metrics?.atr14 || Math.max(pip * 25, appState.tick.bid * 0.002);
    const entry = side === 'BUY'
      ? Number((appState.tick.ask - atr * 0.5).toFixed(d))
      : Number((appState.tick.bid + atr * 0.5).toFixed(d));
    const sl = side === 'BUY'
      ? Number((entry - atr * 1.1).toFixed(d))
      : Number((entry + atr * 1.1).toFixed(d));
    const tp = side === 'BUY'
      ? Number((entry + atr * 2.2).toFixed(d))
      : Number((entry - atr * 2.2).toFixed(d));

    const planner = { side, entry, sl, tp, pipSize: pip };
    chart.setOrderPlanner(planner);
    chart.cb.onPlannerChange(planner);
    showToast(`Geser garis Entry / SL / TP di chart, lalu klik "✓ Pasang"`, side === 'BUY' ? 'bull' : 'bear');
  };
  $('btnVisualBuy').addEventListener('click', () => launchVisualPlanner('BUY'));
  $('btnVisualSell').addEventListener('click', () => launchVisualPlanner('SELL'));

  // Order Type tabs: auto-spawn draggable Limit/Stop + SL/TP lines on chart!
  document.querySelectorAll('#orderTypeTabs .seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      appState.orderType = btn.dataset.otype;
      document.querySelectorAll('#orderTypeTabs .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
      const isPending = appState.orderType !== 'MARKET';
      $('rowTriggerPrice').classList.toggle('hidden', !isPending);
      if (isPending && appState.tick) {
        const biasSide = appState.analysis?.bias === 'BEARISH' ? 'SELL' : 'BUY';
        const side = chart.orderPlanner?.side || biasSide;
        const d = appState.digits;
        const pip = appState.spec?.pip_size || 0.1;
        const atr = appState.analysis?.metrics?.atr14 || Math.max(pip * 25, appState.tick.bid * 0.002);
        let entry;
        if (appState.orderType === 'LIMIT') {
          entry = side === 'BUY'
            ? Number((appState.tick.ask - atr * 0.5).toFixed(d))
            : Number((appState.tick.bid + atr * 0.5).toFixed(d));
        } else {
          entry = side === 'BUY'
            ? Number((appState.tick.ask + atr * 0.5).toFixed(d))
            : Number((appState.tick.bid - atr * 0.5).toFixed(d));
        }
        const sl = side === 'BUY'
          ? Number((entry - atr * 1.1).toFixed(d))
          : Number((entry + atr * 1.1).toFixed(d));
        const tp = side === 'BUY'
          ? Number((entry + atr * 2.2).toFixed(d))
          : Number((entry - atr * 2.2).toFixed(d));
        $('inputTrigger').value = entry;
        $('inputSL').value = sl;
        $('inputTP').value = tp;
        chart.setOrderPlanner({ side, entry, sl, tp, pipSize: pip });
        showToast(`Garis ${side} ${appState.orderType}, SL & TP muncul di chart — tinggal geser!`, side === 'BUY' ? 'bull' : 'bear');
      } else if (!isPending && chart.orderPlanner?.mode !== 'modify') {
        chart.clearOrderPlanner();
      }
      refreshTicketRiskPreview();
    });
  });

  // Auto Risk % Chips -> calculate lot from API
  document.querySelectorAll('.risk-chips .chip').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const riskPct = parseFloat(btn.dataset.risk);
      const sl = parseFloat($('inputSL').value);
      const entry = appState.orderType === 'MARKET'
        ? (appState.tick?.ask || 0)
        : (parseFloat($('inputTrigger').value) || appState.tick?.ask || 0);
      if (!sl || sl <= 0 || !entry) {
        showToast('Isi harga SL terlebih dahulu untuk auto-hitung Lot!', 'warn');
        return;
      }
      try {
        const res = await apiFetch('/api/paper/calc-lot', {
          method: 'POST',
          body: JSON.stringify({ symbol: appState.symbol, risk_pct: riskPct, entry_price: entry, sl_price: sl }),
        });
        $('inputLot').value = res.recommended_lot;
        refreshTicketRiskPreview();
        showToast(`Lot ${riskPct}% risk = ${res.recommended_lot} lot (${res.actual_risk_amount} ${res.currency})`, 'bull');
      } catch (err) {
        showToast(err.message, 'bear');
      }
    });
  });

  // Live risk preview & sync manual typing back onto chart planner lines
  ['inputLot', 'inputSL', 'inputTP', 'inputTrigger'].forEach((id) => {
    $(id).addEventListener('input', () => {
      if (chart.orderPlanner && chart.orderPlanner.mode !== 'modify') {
        const trig = parseFloat($('inputTrigger').value);
        const sl = parseFloat($('inputSL').value);
        const tp = parseFloat($('inputTP').value);
        if (trig > 0) chart.orderPlanner.entry = trig;
        if (sl > 0) chart.orderPlanner.sl = sl;
        if (tp > 0) chart.orderPlanner.tp = tp;
        chart.draw();
      }
      refreshTicketRiskPreview();
    });
  });

  // Place Demo Order Buttons
  $('btnPlaceBuy').addEventListener('click', async () => { await submitDemoOrder('BUY'); chart.clearOrderPlanner(); });
  $('btnPlaceSell').addEventListener('click', async () => { await submitDemoOrder('SELL'); chart.clearOrderPlanner(); });
  $('btnQuickBuy').addEventListener('click', () => submitDemoOrder('BUY'));
  $('btnQuickSell').addEventListener('click', () => submitDemoOrder('SELL'));

  // Close All Demo Positions & Pending Orders button
  $('btnCloseAll').addEventListener('click', async () => {
    const openN = appState.paper?.open_positions?.length || 0;
    const pendN = appState.paper?.pending_orders?.length || 0;
    if (openN === 0 && pendN === 0) {
      showToast('Tidak ada posisi aktif atau pending order untuk ditutup', 'warn');
      return;
    }
    try {
      const res = await apiFetch('/api/paper/close-all', { method: 'POST' });
      renderPaperState(res.paper);
      chart.clearOrderPlanner();
      const sign = res.total_pnl >= 0 ? '+' : '';
      showToast(
        `Close All: ${res.closed_count} posisi ditutup (${sign}${res.total_pnl.toFixed(2)}), ${res.cancelled_count} pending dibatalkan`,
        res.total_pnl >= 0 ? 'bull' : 'bear'
      );
    } catch (err) {
      showToast(`Close All gagal: ${err.message}`, 'bear');
    }
  });

  // Bottom Dock Tabs
  document.querySelectorAll('.dock-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const name = tab.dataset.tab;
      document.querySelectorAll('.dock-tab').forEach((t) => t.classList.toggle('active', t === tab));
      document.querySelectorAll('.dock-pane').forEach((p) => p.classList.toggle('active', p.id === `pane-${name}`));
      if (name === 'stats') loadStatsTab();
      if (name === 'live_mt5') loadLiveMt5Readonly();
    });
  });
  $('btnRefreshLiveMt5').addEventListener('click', loadLiveMt5Readonly);

  // Modals
  document.querySelectorAll('[data-close-modal]').forEach((btn) => {
    btn.addEventListener('click', () => $(btn.dataset.closeModal).classList.add('hidden'));
  });
  $('btnOpenResetModal').addEventListener('click', () => {
    if (appState.paper?.account) {
      $('resetBalance').value = appState.paper.account.initial_balance;
      $('resetCurrency').value = appState.paper.account.currency;
      $('resetLeverage').value = appState.paper.account.leverage;
    }
    $('modalReset').classList.remove('hidden');
  });
  $('btnConfirmReset').addEventListener('click', async () => {
    try {
      const res = await apiFetch('/api/paper/reset', {
        method: 'POST',
        body: JSON.stringify({
          balance: parseFloat($('resetBalance').value),
          currency: $('resetCurrency').value,
          leverage: parseInt($('resetLeverage').value, 10),
        }),
      });
      renderPaperState(res.paper);
      $('modalReset').classList.add('hidden');
      showToast(`Akun demo direset ke ${res.account.balance} ${res.account.currency}`, 'bull');
    } catch (err) {
      showToast(err.message, 'bear');
    }
  });
  $('btnConfirmModify').addEventListener('click', async () => {
    const id = parseInt($('modifyPosId').value, 10);
    const sl = parseFloat($('modifySL').value) || null;
    const tp = parseFloat($('modifyTP').value) || null;
    try {
      const res = await apiFetch(`/api/paper/position/${id}/modify`, {
        method: 'POST',
        body: JSON.stringify({ sl, tp }),
      });
      renderPaperState(res.paper);
      $('modalModify').classList.add('hidden');
      showToast(`SL / TP posisi #${id} diperbarui`, 'bull');
    } catch (err) {
      showToast(err.message, 'bear');
    }
  });
}

// ---------- Boot ----------

(async function init() {
  bindUI();
  await loadChartData('XAUUSD', 'M15');
  try {
    const pState = await apiFetch('/api/paper/state');
    renderPaperState(pState);
  } catch (_) {}
  connectWebSocket();
})();
