/* High-DPI 60fps TradingView-grade Interactive Canvas Chart Engine
 * Supports: Live MT5 Candlesticks, Pan/Zoom, EMA 20/50, VWAP,
 * SMC (OB, FVG + C.E 50%, BOS/CHoCH, BSL/SSL), Quarterly Theory (Q1-Q4 + TDO),
 * CRT (CRH/50%/CRL + Turtle Soup), Scenario Arrows, RR Box, Paper Positions,
 * and Manual Drawing Tools (Horizontal SNR, Zone Box, Trendline).
 */

class TradingChartEngine {
  constructor(canvas, callbacks = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.cb = callbacks;

    this.candles = [];
    this.digits = 2;
    this.tfSeconds = 900;
    this.tick = null;
    this.analysis = null;
    this.positions = [];
    this.pendingOrders = [];
    this.manualDrawings = [];

    this.layers = {
      ema: true,
      vwap: true,
      smc: true,
      struct: true,
      qt: true,
      crt: true,
      cup: true,
      otepoc: true,
      orderflow: true,
      scenario: true,
    };

    // Viewport state: visible index range [viewStart, viewEnd] + manual Y-axis zoom/pan
    this.viewStart = 0;
    this.viewEnd = 80;
    this.futureSlots = 16;
    this.yScale = 1.0; // >1 zooms candles taller, <1 compresses vertically
    this.yOffset = 0.0; // manual vertical price offset when yScale != 1.0
    this.yDragging = false;
    this.yDragOrigin = null;

    this.tool = 'pointer'; // 'pointer' | 'hline' | 'box' | 'trendline'
    this.hover = null; // { x, y, idx, price }
    this.dragging = false;
    this.dragOrigin = null;
    this.draftDrawing = null;
    this.orderPlanner = null; // { side, entry, sl, tp, pipSize }
    this.dragHandle = null; // { target: 'planner'|'position', field, posId?, price? }
    this.plannerButtons = null; // { confirm: {x,y,w,h}, cancel: {x,y,w,h} }

    this.layout = { pad: { top: 16, right: 72, bottom: 26, left: 8 }, plotW: 100, plotH: 100, minP: 0, maxP: 1 };
    this._rafId = null;
    this._cssW = 0;
    this._cssH = 0;
    this._rect = null;

    this._bindEvents();
    this._ro = new ResizeObserver(() => {
      this._syncSize();
      this.scheduleDraw();
    });
    this._ro.observe(canvas.parentElement || canvas);
    this._syncSize();
  }

  _syncSize() {
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    this._rect = rect;
    this._cssW = rect.width;
    this._cssH = rect.height;
    const dpr = window.devicePixelRatio || 1;
    const cw = Math.round(rect.width * dpr);
    const ch = Math.round(rect.height * dpr);
    if (this.canvas.width !== cw || this.canvas.height !== ch) {
      this.canvas.width = cw;
      this.canvas.height = ch;
    }
  }

  scheduleDraw() {
    if (this._rafId !== null) return;
    this._rafId = requestAnimationFrame(() => {
      this._rafId = null;
      this._renderNow();
    });
  }

  draw() {
    this.scheduleDraw();
  }

  setData({ candles, digits, tfSeconds, tick, preserveView = false }) {
    this.candles = candles || [];
    this.digits = digits ?? 2;
    this.tfSeconds = tfSeconds || 900;
    this.tick = tick || this.tick;
    if (!preserveView || this.candles.length === 0) {
      this.fitView();
    } else {
      this.draw();
    }
  }

  updateLiveTick(tick) {
    if (!tick) return;
    this.tick = tick;
    if (this.candles.length > 0) {
      const last = this.candles[this.candles.length - 1];
      const bucketTs = Math.floor(tick.ts / this.tfSeconds) * this.tfSeconds;
      if (bucketTs > last.ts && bucketTs - last.ts <= this.tfSeconds * 2) {
        // Roll over to new live forming candle
        const dt = new Date(bucketTs * 1000);
        const witaStr = dt.toLocaleTimeString('en-GB', { timeZone: 'Asia/Makassar', hour: '2-digit', minute: '2-digit', hour12: false });
        const dStr = dt.toLocaleDateString('en-CA', { timeZone: 'Asia/Makassar' }).slice(5) + ' ' + witaStr;
        const px = tick.bid;
        this.candles.push({
          ts: bucketTs,
          t: witaStr,
          dt: dStr,
          o: px,
          h: px,
          l: px,
          c: px,
          v: 1,
          e20: last.e20,
          e50: last.e50,
          vwap: last.vwap,
        });
        if (this.viewEnd >= this.candles.length - 2) {
          this.viewStart += 1;
          this.viewEnd += 1;
        }
      } else if (Math.abs(bucketTs - last.ts) <= this.tfSeconds) {
        // Update live forming candle close/high/low
        last.c = tick.bid;
        if (tick.bid > last.h) last.h = tick.bid;
        if (tick.bid < last.l) last.l = tick.bid;
      }
    }
    this.draw();
  }

  setAnalysis(analysis) {
    this.analysis = analysis;
    this.draw();
  }

  setPositions(openPositions, pendingOrders) {
    this.positions = openPositions || [];
    this.pendingOrders = pendingOrders || [];
    this.draw();
  }

  setManualDrawings(drawings) {
    this.manualDrawings = drawings || [];
    this.draw();
  }

  setLayer(name, enabled) {
    this.layers[name] = enabled;
    this.draw();
  }

  setTool(tool) {
    this.tool = tool;
    this.draftDrawing = null;
    this.canvas.style.cursor = tool === 'pointer' ? 'crosshair' : 'cell';
    this.draw();
  }

  setOrderPlanner(planner) {
    this.orderPlanner = planner ? { ...planner } : null;
    this.draw();
  }

  clearOrderPlanner() {
    this.orderPlanner = null;
    this.plannerButtons = null;
    this.draw();
  }

  fitView(visibleBars = 72) {
    this.yScale = 1.0;
    this.yOffset = 0.0;
    const n = this.candles.length;
    if (n === 0) {
      this.viewStart = 0;
      this.viewEnd = 60;
    } else {
      const span = Math.min(n, visibleBars);
      this.viewStart = Math.max(0, n - span);
      this.viewEnd = n + this.futureSlots;
    }
    this.draw();
  }

  _theme() {
    const isLight = document.documentElement.getAttribute('data-theme') === 'light';
    return {
      isLight,
      bg: isLight ? '#ffffff' : '#0d1118',
      grid: isLight ? 'rgba(15,23,42,0.06)' : 'rgba(148,163,184,0.07)',
      axisText: isLight ? '#475569' : '#8b9bb4',
      fg: isLight ? '#181c24' : '#e6edf7',
      // Clean Light uses crisp iBall Cycle minimalist graphite/white candles
      bullFill: isLight ? '#ffffff' : '#10b981',
      bullStroke: isLight ? '#1f2937' : '#10b981',
      bearFill: isLight ? '#334155' : '#ef4444',
      bearStroke: isLight ? '#1e293b' : '#ef4444',
      ema20: '#f59e0b',
      ema50: '#38bdf8',
      vwap: '#a855f7',
      rrProfit: isLight ? 'rgba(219, 112, 147, 0.28)' : 'rgba(16, 185, 129, 0.16)',
      rrProfitBorder: isLight ? 'rgba(190, 24, 93, 0.55)' : 'rgba(16, 185, 129, 0.65)',
      rrLoss: isLight ? 'rgba(148, 163, 184, 0.28)' : 'rgba(239, 68, 68, 0.16)',
      rrLossBorder: isLight ? 'rgba(100, 116, 139, 0.55)' : 'rgba(239, 68, 68, 0.65)',
    };
  }

  _idxForTs(ts) {
    const n = this.candles.length;
    if (n === 0) return 0;
    if (ts <= this.candles[0].ts) {
      return (ts - this.candles[0].ts) / this.tfSeconds;
    }
    const lastTs = this.candles[n - 1].ts;
    if (ts >= lastTs) {
      return (n - 1) + (ts - lastTs) / this.tfSeconds;
    }
    // Binary search nearest candle
    let lo = 0, hi = n - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (this.candles[mid].ts === ts) return mid;
      if (this.candles[mid].ts < ts) lo = mid + 1;
      else hi = mid - 1;
    }
    return Math.max(0, Math.min(n - 1, hi));
  }

  _tsForIdx(idx) {
    const n = this.candles.length;
    if (n === 0) return Math.floor(Date.now() / 1000);
    const i = Math.round(idx);
    if (i >= 0 && i < n) return this.candles[i].ts;
    if (i < 0) return this.candles[0].ts + i * this.tfSeconds;
    return this.candles[n - 1].ts + (i - (n - 1)) * this.tfSeconds;
  }

  _hitRect(x, y, r) {
    return r && x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;
  }

  _hitTestHandle(x, y) {
    const { pad, plotH, minP, maxP } = this.layout;
    if (y < pad.top - 10 || y > pad.top + plotH + 10) return null;
    const yOf = (p) => pad.top + ((maxP - p) / Math.max(1e-6, maxP - minP)) * plotH;
    const tol = 8;

    // 1. Order Planner buttons & draggable lines
    if (this.orderPlanner) {
      if (this.plannerButtons) {
        if (this._hitRect(x, y, this.plannerButtons.confirm)) return { target: 'planner_confirm' };
        if (this._hitRect(x, y, this.plannerButtons.cancel)) return { target: 'planner_cancel' };
      }
      for (const field of ['entry', 'tp', 'sl']) {
        if (field === 'entry' && this.orderPlanner.mode === 'modify') continue;
        const val = this.orderPlanner[field];
        if (val != null && Math.abs(y - yOf(val)) <= tol) {
          return { target: 'planner', field };
        }
      }
    }

    // 2. Draggable SL / TP lines of existing open positions & pending orders
    for (const p of [...this.positions, ...this.pendingOrders]) {
      if (p.sl != null && Math.abs(y - yOf(p.sl)) <= tol) {
        return { target: 'position', posId: p.id, field: 'sl', price: p.sl };
      }
      if (p.tp != null && Math.abs(y - yOf(p.tp)) <= tol) {
        return { target: 'position', posId: p.id, field: 'tp', price: p.tp };
      }
    }
    return null;
  }

  _hitTestManualDrawing(x, y) {
    const { pad, plotW, plotH, minP, maxP } = this.layout;
    const span = Math.max(10, this.viewEnd - this.viewStart);
    const xOfTs = (ts) => pad.left + ((this._idxForTs(ts) - this.viewStart) / span) * plotW;
    const yOf = (p) => pad.top + ((maxP - p) / Math.max(1e-6, maxP - minP)) * plotH;
    for (let i = this.manualDrawings.length - 1; i >= 0; i--) {
      const d = this.manualDrawings[i];
      const data = d.data || {};
      if (d.kind === 'hline' && Math.abs(y - yOf(data.price)) <= 8) return d;
      if (d.kind === 'box') {
        const x1 = Math.min(xOfTs(data.ts1), xOfTs(data.ts2));
        const x2 = Math.max(xOfTs(data.ts1), xOfTs(data.ts2));
        const y1 = Math.min(yOf(data.p1), yOf(data.p2));
        const y2 = Math.max(yOf(data.p1), yOf(data.p2));
        if (x >= x1 - 4 && x <= x2 + 4 && y >= y1 - 4 && y <= y2 + 4) return d;
      }
      if (d.kind === 'trendline') {
        const x1 = xOfTs(data.ts1), y1 = yOf(data.p1);
        const x2 = xOfTs(data.ts2), y2 = yOf(data.p2);
        const dx = x2 - x1, dy = y2 - y1;
        const len2 = dx * dx + dy * dy || 1;
        const t = Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / len2));
        const dist = Math.hypot(x - (x1 + t * dx), y - (y1 + t * dy));
        if (dist <= 8) return d;
      }
    }
    return null;
  }

  _bindEvents() {
    const c = this.canvas;
    c.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = this._rect || c.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const dy = Math.max(-140, Math.min(140, e.deltaY));
      // Scrolling on the right price axis zooms candle height (Y-axis) smoothly
      if (mx > rect.width - this.layout.pad.right) {
        this.yScale = Math.max(0.35, Math.min(6.0, this.yScale * Math.exp(-dy * 0.0018)));
        this.scheduleDraw();
        return;
      }
      const frac = Math.max(0, Math.min(1, (mx - this.layout.pad.left) / Math.max(1, this.layout.plotW)));
      const span = this.viewEnd - this.viewStart;
      const anchor = this.viewStart + frac * span;
      const zoomFactor = Math.exp(dy * 0.0018);
      const newSpan = Math.max(16, Math.min(Math.max(this.candles.length + 30, 80), span * zoomFactor));
      this.viewStart = anchor - frac * newSpan;
      this.viewEnd = this.viewStart + newSpan;
      this.scheduleDraw();
    }, { passive: false });

    c.addEventListener('dblclick', () => this.fitView());

    c.addEventListener('contextmenu', (e) => {
      const pt = this._mouseToChart(e);
      const hitDraw = this._hitTestManualDrawing(pt.x, pt.y);
      if (hitDraw && this.cb.onDeleteDrawing) {
        e.preventDefault();
        this.cb.onDeleteDrawing(hitDraw.id);
      }
    });

    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.orderPlanner) {
        this.clearOrderPlanner();
        if (this.cb.onPlannerCancel) this.cb.onPlannerCancel();
      }
    });

    c.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      const rect = c.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      // Dragging up/down on the right price axis zooms candle height (Y-axis)
      if (mx > rect.width - this.layout.pad.right) {
        this.yDragging = true;
        this.yDragOrigin = { y: my, scale: this.yScale };
        c.style.cursor = 'ns-resize';
        return;
      }
      const pt = this._mouseToChart(e);
      if (this.tool === 'pointer') {
        const handle = this._hitTestHandle(pt.x, pt.y);
        if (handle) {
          if (handle.target === 'planner_confirm') {
            if (this.cb.onPlannerConfirm && this.orderPlanner) {
              this.cb.onPlannerConfirm({ ...this.orderPlanner });
            }
            return;
          }
          if (handle.target === 'planner_cancel') {
            this.clearOrderPlanner();
            if (this.cb.onPlannerCancel) this.cb.onPlannerCancel();
            return;
          }
          this.dragging = true;
          this.dragHandle = handle;
          c.style.cursor = 'ns-resize';
          return;
        }
        this.dragging = true;
        this.dragOrigin = {
          x: pt.x,
          y: pt.y,
          start: this.viewStart,
          end: this.viewEnd,
          yOffset: this.yOffset,
          priceSpan: this.layout.maxP - this.layout.minP,
        };
        c.style.cursor = 'grabbing';
      } else if (this.tool === 'hline') {
        const price = Number(pt.price.toFixed(this.digits));
        if (this.cb.onSaveDrawing) {
          this.cb.onSaveDrawing({ kind: 'hline', data: { price, label: `SNR ${price.toFixed(this.digits)}` } });
        }
      } else if (this.tool === 'box' || this.tool === 'trendline') {
        this.dragging = true;
        this.draftDrawing = {
          kind: this.tool,
          ts1: this._tsForIdx(pt.idx),
          p1: Number(pt.price.toFixed(this.digits)),
          ts2: this._tsForIdx(pt.idx),
          p2: Number(pt.price.toFixed(this.digits)),
        };
      }
    });

    window.addEventListener('mousemove', (e) => {
      const rect = c.getBoundingClientRect();
      if (this.yDragging && this.yDragOrigin) {
        const dy = (e.clientY - rect.top) - this.yDragOrigin.y;
        // Dragging UP stretches candles taller; dragging DOWN compresses them
        this.yScale = Math.max(0.35, Math.min(6.0, this.yDragOrigin.scale * Math.exp(-dy * 0.006)));
        this.draw();
        return;
      }
      const inside =
        e.clientX >= rect.left && e.clientX <= rect.right &&
        e.clientY >= rect.top && e.clientY <= rect.bottom;
      if (!inside && !this.dragging) {
        if (this.hover) {
          this.hover = null;
          this.draw();
        }
        return;
      }

      const pt = this._mouseToChart(e);
      this.hover = pt;

      if (this.dragging && this.dragHandle) {
        const snapped = Number(pt.price.toFixed(this.digits));
        if (this.dragHandle.target === 'planner' && this.orderPlanner) {
          this.orderPlanner[this.dragHandle.field] = snapped;
          if (this.cb.onPlannerChange) this.cb.onPlannerChange({ ...this.orderPlanner });
        } else if (this.dragHandle.target === 'position') {
          this.dragHandle.price = snapped;
        }
      } else if (this.dragging && this.tool === 'pointer' && this.dragOrigin) {
        const dx = pt.x - this.dragOrigin.x;
        const span = this.dragOrigin.end - this.dragOrigin.start;
        const shiftIdx = -(dx / Math.max(1, this.layout.plotW)) * span;
        this.viewStart = this.dragOrigin.start + shiftIdx;
        this.viewEnd = this.dragOrigin.end + shiftIdx;
        // Allow vertical panning when user has manually zoomed the Y-axis
        if (Math.abs(this.yScale - 1.0) > 0.02) {
          const dy = pt.y - this.dragOrigin.y;
          this.yOffset = this.dragOrigin.yOffset + (dy / Math.max(1, this.layout.plotH)) * this.dragOrigin.priceSpan;
        }
      } else if (this.dragging && this.draftDrawing) {
        this.draftDrawing.ts2 = this._tsForIdx(pt.idx);
        this.draftDrawing.p2 = Number(pt.price.toFixed(this.digits));
      } else if (this.tool === 'pointer') {
        if (pt.x > rect.width - this.layout.pad.right) {
          c.style.cursor = 'ns-resize';
        } else {
          const h = this._hitTestHandle(pt.x, pt.y);
          if (h?.target === 'planner_confirm' || h?.target === 'planner_cancel') {
            c.style.cursor = 'pointer';
          } else if (h) {
            c.style.cursor = 'ns-resize';
          } else {
            c.style.cursor = 'crosshair';
          }
        }
      }

      if (this.cb.onHover) {
        const idx = Math.round(pt.idx);
        const candle = (idx >= 0 && idx < this.candles.length) ? this.candles[idx] : null;
        this.cb.onHover(candle, pt.price);
      }
      this.draw();
    });

    window.addEventListener('mouseup', () => {
      if (this.yDragging) {
        this.yDragging = false;
        this.yDragOrigin = null;
        c.style.cursor = this.tool === 'pointer' ? 'crosshair' : 'cell';
        return;
      }
      if (!this.dragging) return;
      this.dragging = false;
      c.style.cursor = this.tool === 'pointer' ? 'crosshair' : 'cell';
      if (this.dragHandle) {
        const dh = this.dragHandle;
        this.dragHandle = null;
        if (dh.target === 'position' && this.cb.onModifyPositionLine) {
          this.cb.onModifyPositionLine(dh.posId, dh.field, dh.price);
        }
        this.draw();
        return;
      }
      if (this.draftDrawing && this.cb.onSaveDrawing) {
        const d = this.draftDrawing;
        if (Math.abs(d.p2 - d.p1) > 0 || d.ts2 !== d.ts1) {
          this.cb.onSaveDrawing({ kind: d.kind, data: { ts1: d.ts1, p1: d.p1, ts2: d.ts2, p2: d.p2 } });
        }
      }
      this.draftDrawing = null;
      this.dragOrigin = null;
      this.draw();
    });
  }

  _mouseToChart(e) {
    const rect = this._rect || this.canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    const { pad, plotW, plotH, minP, maxP } = this.layout;
    const span = Math.max(1, this.viewEnd - this.viewStart);
    const idx = this.viewStart + ((x - pad.left) / Math.max(1, plotW)) * span;
    const price = maxP - ((y - pad.top) / Math.max(1, plotH)) * (maxP - minP);
    return { x, y, idx, price };
  }

  _drawArrow(x1, y1, x2, y2, color) {
    const ctx = this.ctx;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.setLineDash([]);
    const ang = Math.atan2(y2 - y1, x2 - x1);
    const head = 8;
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - head * Math.cos(ang - Math.PI / 6), y2 - head * Math.sin(ang - Math.PI / 6));
    ctx.lineTo(x2 - head * Math.cos(ang + Math.PI / 6), y2 - head * Math.sin(ang + Math.PI / 6));
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  _renderNow() {
    const canvas = this.canvas;
    const ctx = this.ctx;
    if (this._cssW < 10 || this._cssH < 10) {
      this._syncSize();
      if (this._cssW < 10 || this._cssH < 10) return;
    }

    const dpr = window.devicePixelRatio || 1;
    const W = this._cssW;
    const H = this._cssH;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const theme = this._theme();
    ctx.fillStyle = theme.bg;
    ctx.fillRect(0, 0, W, H);

    const qtStripH = (this.layers.qt && this.analysis?.quarterly?.blocks?.length) ? 24 : 0;
    const ofPaneH = this.layers.orderflow ? 54 : 0;
    const pad = { top: 14, right: 74, bottom: 22 + qtStripH + ofPaneH, left: 8 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    if (this.candles.length === 0) {
      ctx.fillStyle = theme.axisText;
      ctx.font = '13px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('Memuat grafik realtime...', W / 2, H / 2);
      return;
    }

    const span = Math.max(10, this.viewEnd - this.viewStart);
    const iStart = Math.max(0, Math.floor(this.viewStart));
    const iEnd = Math.min(this.candles.length - 1, Math.ceil(this.viewEnd));

    // Auto-scale Y strictly on visible candlesticks so far targets NEVER flatten candles!
    let minP = Infinity;
    let maxP = -Infinity;
    for (let i = iStart; i <= iEnd; i++) {
      const b = this.candles[i];
      if (b.l < minP) minP = b.l;
      if (b.h > maxP) maxP = b.h;
    }
    if (!isFinite(minP) || !isFinite(maxP)) {
      minP = this.candles[0].l;
      maxP = this.candles[0].h;
    }

    const baseMid = (minP + maxP) / 2.0 + this.yOffset;
    const baseHalf = Math.max(1e-5, ((maxP - minP) * 0.58) / Math.max(0.35, this.yScale));
    minP = baseMid - baseHalf;
    maxP = baseMid + baseHalf;

    this.layout = { pad, plotW, plotH, minP, maxP };

    const xOfIdx = (idx) => pad.left + ((idx - this.viewStart) / span) * plotW;
    const xOfTs = (ts) => xOfIdx(this._idxForTs(ts));
    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * plotH;
    const stepX = plotW / span;

    // 1. Price Grid & Right Price Axis
    const gridSteps = 7;
    ctx.font = '11px ui-monospace, SFMono-Regular, monospace';
    ctx.textBaseline = 'middle';
    for (let g = 0; g <= gridSteps; g++) {
      const p = minP + ((maxP - minP) * g) / gridSteps;
      const y = yOf(p);
      ctx.strokeStyle = theme.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(W - pad.right, y);
      ctx.stroke();

      ctx.fillStyle = theme.axisText;
      ctx.textAlign = 'left';
      ctx.fillText(p.toFixed(this.digits), W - pad.right + 6, y);
    }

    // 2. Time Grid & Bottom Axis
    const labelEvery = Math.max(1, Math.round(span / 8));
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    for (let i = iStart; i <= iEnd; i += labelEvery) {
      const x = xOfIdx(i);
      if (x < pad.left || x > W - pad.right) continue;
      ctx.strokeStyle = theme.grid;
      ctx.beginPath();
      ctx.moveTo(x, pad.top);
      ctx.lineTo(x, H - pad.bottom);
      ctx.stroke();
      ctx.fillStyle = theme.axisText;
      ctx.fillText(this.candles[i].t, x, H - pad.bottom + 5);
    }

    // Clip chart area for overlays and candles
    ctx.save();
    ctx.beginPath();
    ctx.rect(pad.left, pad.top, plotW, plotH);
    ctx.clip();

    // 3. Quarterly Theory Vertical Dividers
    if (this.layers.qt && this.analysis?.quarterly?.blocks) {
      for (const b of this.analysis.quarterly.blocks) {
        const x1 = xOfTs(b.start_ts);
        if (x1 > pad.left && x1 < W - pad.right) {
          ctx.save();
          ctx.strokeStyle = theme.isLight ? 'rgba(15,23,42,0.12)' : 'rgba(148,163,184,0.14)';
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(x1, pad.top);
          ctx.lineTo(x1, pad.top + plotH);
          ctx.stroke();
          ctx.restore();
        }
      }
    }

    // 4. CRT (Candle Range Theory) Band + CRH / 50% / CRL + Turtle Soup Marker
    if (this.layers.crt && this.analysis?.crt) {
      const crt = this.analysis.crt;
      const xStart = Math.max(pad.left, xOfTs(crt.candle_time_ts));
      const yH = yOf(crt.crh);
      const yM = yOf(crt.mid);
      const yL = yOf(crt.crl);

      ctx.fillStyle = theme.isLight ? 'rgba(99, 102, 241, 0.05)' : 'rgba(129, 140, 248, 0.06)';
      ctx.fillRect(xStart, yH, W - pad.right - xStart, yL - yH);

      const drawCrtLine = (y, color, text, dash = [5, 4]) => {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.1;
        ctx.setLineDash(dash);
        ctx.beginPath();
        ctx.moveTo(xStart, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = color;
        ctx.font = '700 10px system-ui, sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'bottom';
        ctx.fillText(text, xStart + 4, y - 2);
      };

      drawCrtLine(yH, '#818cf8', `CRH (${crt.htf_timeframe}) ${crt.crh.toFixed(this.digits)}`);
      drawCrtLine(yM, '#a78bfa', `CRT 50% ${crt.mid.toFixed(this.digits)}`, [2, 4]);
      drawCrtLine(yL, '#818cf8', `CRL (${crt.htf_timeframe}) ${crt.crl.toFixed(this.digits)}`);

      if (crt.sweep_time_ts && crt.sweep_price) {
        const sx = xOfTs(crt.sweep_time_ts);
        const sy = yOf(crt.sweep_price);
        const scCol = crt.sweep_status === 'BULLISH_TURTLE_SOUP' ? '#10b981' : '#ef4444';
        ctx.save();
        ctx.strokeStyle = scCol;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(sx, sy, 7, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = scCol;
        ctx.font = '700 10px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = crt.sweep_status === 'BULLISH_TURTLE_SOUP' ? 'top' : 'bottom';
        ctx.fillText('CRT SWEEP', sx, crt.sweep_status === 'BULLISH_TURTLE_SOUP' ? sy + 9 : sy - 9);
        ctx.restore();
      }
    }

    // 4b. Cup & Handle Breakout + 100% Measured-Move Target (Trading Elite Style!)
    if (this.layers.cup && this.analysis?.cup_handle) {
      const ch = this.analysis.cup_handle;
      const isBull = ch.direction === 'BULLISH';
      const xL = xOfTs(ch.left_rim_ts);
      const xB = xOfTs(ch.cup_extreme_ts);
      const xR = xOfTs(ch.right_rim_ts);
      const xH = xOfTs(ch.handle_end_ts);
      const yNeck = yOf(ch.neckline);
      const yExt = yOf(ch.cup_extreme_price);
      const yTgt = yOf(ch.target_100);
      const ySl = yOf(ch.sl);

      // Shaded orange U-Cup Arc
      const ctrlY = yExt + (yExt - yNeck) * 0.85;
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(xL, yNeck);
      ctx.quadraticCurveTo(xB, ctrlY, xR, yNeck);
      ctx.closePath();
      ctx.fillStyle = 'rgba(249, 115, 22, 0.14)';
      ctx.fill();
      ctx.strokeStyle = '#f97316';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(xL, yNeck);
      ctx.quadraticCurveTo(xB, ctrlY, xR, yNeck);
      ctx.stroke();

      // Handle Channel (two parallel orange trendlines)
      const yHTop = yOf(ch.handle_high);
      const yHBot = yOf(ch.handle_low);
      ctx.fillStyle = 'rgba(249, 115, 22, 0.10)';
      ctx.fillRect(xR, yHTop, Math.max(12, xH - xR), Math.max(4, yHBot - yHTop));
      ctx.strokeStyle = '#fb923c';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([4, 3]);
      ctx.strokeRect(xR, yHTop, Math.max(12, xH - xR), Math.max(4, yHBot - yHTop));
      ctx.setLineDash([]);

      // Neckline (RESISTANCE LINE / SUPPORT LINE)
      const neckCol = isBull ? '#ef4444' : '#10b981';
      ctx.strokeStyle = neckCol;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(xL, yNeck);
      ctx.lineTo(W - pad.right, yNeck);
      ctx.stroke();
      ctx.fillStyle = neckCol;
      ctx.font = '700 10px system-ui, sans-serif';
      ctx.textAlign = 'left';
      ctx.textBaseline = isBull ? 'bottom' : 'top';
      ctx.fillText(
        `${isBull ? 'RESISTANCE LINE' : 'SUPPORT LINE'} · ${ch.neckline.toFixed(this.digits)}`,
        xL + 4,
        isBull ? yNeck - 3 : yNeck + 3
      );

      // Vertical 100% Cup Depth Arrow inside cup
      this._drawArrow(xB, yExt, xB, yNeck, '#38bdf8');
      ctx.fillStyle = '#38bdf8';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('100%', xB + 16, (yExt + yNeck) / 2);

      // Projected 100% Target Arrow + TARGET & STOP-LOSS lines
      const xProj = Math.min(W - pad.right - 22, xH + stepX * 5);
      this._drawArrow(xH, yNeck, xProj, yTgt, '#38bdf8');

      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 1.5;
      ctx.setLineDash([5, 3]);
      ctx.beginPath();
      ctx.moveTo(xH, yTgt);
      ctx.lineTo(W - pad.right, yTgt);
      ctx.stroke();
      ctx.fillStyle = '#38bdf8';
      ctx.textAlign = 'right';
      ctx.textBaseline = isBull ? 'bottom' : 'top';
      ctx.fillText(
        `TARGET 100% · ${ch.target_100.toFixed(this.digits)} (1:${ch.rr})`,
        W - pad.right - 6,
        isBull ? yTgt - 3 : yTgt + 3
      );

      ctx.strokeStyle = '#ef4444';
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(xR, ySl);
      ctx.lineTo(W - pad.right, ySl);
      ctx.stroke();
      ctx.fillStyle = '#f87171';
      ctx.textBaseline = isBull ? 'top' : 'bottom';
      ctx.fillText(`STOP-LOSS (Handle) · ${ch.sl.toFixed(this.digits)}`, W - pad.right - 6, isBull ? ySl + 3 : ySl - 3);
      ctx.restore();
    }

    // 4c. ICT OTE (0.62 / 0.705 / 0.79) + Fixed Range Volume Profile (FRVP) PoC
    if (this.layers.otepoc && this.analysis?.ote_poc) {
      const op = this.analysis.ote_poc;
      const xOrig = Math.max(pad.left, xOfTs(op.origin_ts));
      const xExt = xOfTs(op.extreme_ts);
      const y62 = yOf(op.fib_62);
      const y705 = yOf(op.fib_705);
      const y79 = yOf(op.fib_79);
      const yPoc = yOf(op.poc);

      ctx.save();
      // Fixed Range Volume Profile horizontal histogram along impulse leg
      const maxBarW = Math.min(72, Math.max(26, (xExt - xOrig) * 0.45));
      for (const b of (op.bins || [])) {
        const by1 = yOf(b.p_high);
        const by2 = yOf(b.p_low);
        const bw = Math.max(2, b.pct * maxBarW);
        ctx.fillStyle = b.is_poc
          ? 'rgba(239, 68, 68, 0.42)'
          : (theme.isLight ? 'rgba(59, 130, 246, 0.20)' : 'rgba(56, 189, 248, 0.18)');
        ctx.fillRect(xOrig, by1, bw, Math.max(1.5, by2 - by1 - 0.5));
      }

      // OTE Golden Zone box (0.62 - 0.79)
      const oteTop = Math.min(y62, y79);
      const oteH = Math.max(4, Math.abs(y79 - y62));
      ctx.fillStyle = 'rgba(245, 158, 11, 0.13)';
      ctx.fillRect(xOrig, oteTop, W - pad.right - xOrig, oteH);
      ctx.strokeStyle = 'rgba(245, 158, 11, 0.55)';
      ctx.lineWidth = 1;
      ctx.strokeRect(xOrig, oteTop, W - pad.right - xOrig, oteH);

      // OTE 0.705 Sweet Spot dashed line
      ctx.strokeStyle = '#fbbf24';
      ctx.lineWidth = 1.3;
      ctx.setLineDash([5, 3]);
      ctx.beginPath();
      ctx.moveTo(xOrig, y705);
      ctx.lineTo(W - pad.right, y705);
      ctx.stroke();
      ctx.fillStyle = '#fbbf24';
      ctx.font = '700 10px ui-monospace, monospace';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'bottom';
      ctx.fillText(
        `OTE 0.705 · ${op.fib_705.toFixed(this.digits)}${op.poc_in_ote ? ' ★ A+' : ''}`,
        xOrig + 4,
        y705 - 2
      );

      // Volume Profile PoC crimson line
      ctx.strokeStyle = '#ef4444';
      ctx.lineWidth = 1.5;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.moveTo(xOrig, yPoc);
      ctx.lineTo(W - pad.right, yPoc);
      ctx.stroke();
      ctx.fillStyle = '#f87171';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(`PoC ${op.poc.toFixed(this.digits)}`, xOrig + 4, yPoc + 2);
      ctx.restore();
    }

    // Right-side label collision tracker so FVG/OB/BSL/SSL/TDO labels stay legible
    const usedRightYs = [];
    const safeRightY = (rawY) => {
      let y = Math.max(pad.top + 8, Math.min(pad.top + plotH - 8, rawY));
      for (let guard = 0; guard < 6; guard++) {
        const hit = usedRightYs.find((uy) => Math.abs(uy - y) < 12);
        if (hit === undefined) break;
        y += 12;
      }
      usedRightYs.push(y);
      return y;
    };

    // 5. SMC Zones: OB & FVG + C.E (50% Midpoint)
    if (this.layers.smc && this.analysis?.zones) {
      for (const z of this.analysis.zones) {
        const x1 = Math.max(pad.left, xOfTs(z.start_ts));
        const y1 = yOf(z.top);
        const y2 = yOf(z.bottom);
        const isBull = z.direction === 'BULLISH';
        const fill = z.kind === 'OB'
          ? (isBull ? 'rgba(16, 185, 129, 0.14)' : 'rgba(239, 68, 68, 0.14)')
          : (isBull ? 'rgba(56, 189, 248, 0.13)' : 'rgba(249, 115, 22, 0.14)');
        const stroke = z.kind === 'OB'
          ? (isBull ? 'rgba(16, 185, 129, 0.55)' : 'rgba(239, 68, 68, 0.55)')
          : (isBull ? 'rgba(56, 189, 248, 0.5)' : 'rgba(249, 115, 22, 0.55)');
        const textCol = z.kind === 'OB'
          ? (isBull ? '#34d399' : '#f87171')
          : (isBull ? '#38bdf8' : '#fb923c');

        ctx.fillStyle = fill;
        ctx.fillRect(x1, y1, W - pad.right - x1, Math.max(3, y2 - y1));
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1;
        ctx.strokeRect(x1, y1, W - pad.right - x1, Math.max(3, y2 - y1));

        // C.E (50% Consequent Encroachment) dashed line for FVG
        if (z.kind === 'FVG' && z.ce) {
          const yCe = yOf(z.ce);
          ctx.save();
          ctx.strokeStyle = textCol;
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(x1, yCe);
          ctx.lineTo(W - pad.right, yCe);
          ctx.stroke();
          ctx.restore();
        }

        ctx.fillStyle = textCol;
        ctx.font = '700 10px system-ui, sans-serif';
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';
        ctx.fillText(z.label || z.kind, W - pad.right - 5, safeRightY(y1 + 6));
      }
    }

    // 6. Structure Lines (BOS/CHoCH) & Key Levels (BSL/SSL/TDO)
    if (this.layers.struct && this.analysis) {
      for (const st of (this.analysis.structures || [])) {
        const x1 = xOfTs(st.start_ts);
        const x2 = xOfTs(st.end_ts);
        const y = yOf(st.price);
        const col = st.direction === 'BULLISH' ? '#10b981' : '#ef4444';
        ctx.save();
        ctx.strokeStyle = col;
        ctx.lineWidth = st.type === 'CHOCH' ? 1.5 : 1.1;
        ctx.setLineDash(st.type === 'CHOCH' ? [4, 3] : [2, 2]);
        ctx.beginPath();
        ctx.moveTo(x1, y);
        ctx.lineTo(x2, y);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = col;
        ctx.font = '700 10px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = st.direction === 'BULLISH' ? 'bottom' : 'top';
        ctx.fillText(st.label || st.type, (x1 + x2) / 2, st.direction === 'BULLISH' ? y - 2 : y + 2);
      }

      for (const kl of (this.analysis.key_levels || [])) {
        const x1 = Math.max(pad.left, xOfTs(kl.start_ts));
        const y = yOf(kl.price);
        const col = kl.kind === 'BSL' ? '#f43f5e' : (kl.kind === 'SSL' ? '#10b981' : '#38bdf8');
        ctx.save();
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.15;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(x1, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = col;
        ctx.font = '700 10px system-ui, sans-serif';
        ctx.textAlign = 'right';
        ctx.textBaseline = 'middle';
        ctx.fillText(kl.label || kl.kind, W - pad.right - 5, safeRightY(y - 6));
      }
    }

    // 7. TradingView / iBall Cycle Risk-Reward Position Box
    if (this.layers.scenario && this.analysis?.rr_box) {
      const rr = this.analysis.rr_box;
      const x1 = xOfTs(rr.start_ts);
      const x2 = Math.max(x1 + 36, xOfTs(rr.end_ts));
      const yEntry = yOf(rr.entry);
      const ySl = yOf(rr.sl);
      const yTp = yOf(rr.tp);

      // Profit zone
      ctx.fillStyle = theme.rrProfit;
      ctx.fillRect(x1, Math.min(yEntry, yTp), x2 - x1, Math.abs(yTp - yEntry));
      ctx.strokeStyle = theme.rrProfitBorder;
      ctx.lineWidth = 1;
      ctx.strokeRect(x1, Math.min(yEntry, yTp), x2 - x1, Math.abs(yTp - yEntry));

      // Loss zone
      ctx.fillStyle = theme.rrLoss;
      ctx.fillRect(x1, Math.min(yEntry, ySl), x2 - x1, Math.abs(ySl - yEntry));
      ctx.strokeStyle = theme.rrLossBorder;
      ctx.strokeRect(x1, Math.min(yEntry, ySl), x2 - x1, Math.abs(ySl - yEntry));

      ctx.fillStyle = theme.fg;
      ctx.font = '700 10px ui-monospace, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(`${rr.side} · 1:${rr.rr}`, (x1 + x2) / 2, (yEntry + yTp) / 2);
    }

    // 8. EMA 20, EMA 50 & Session VWAP
    const drawSeries = (key, color, width = 1.4, dash = []) => {
      ctx.save();
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.setLineDash(dash);
      let started = false;
      for (let i = iStart; i <= iEnd; i++) {
        const val = this.candles[i][key];
        if (val == null) continue;
        const x = xOfIdx(i);
        const y = yOf(val);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.restore();
    };
    if (this.layers.ema) {
      drawSeries('e50', theme.ema50, 1.4);
      drawSeries('e20', theme.ema20, 1.5);
    }
    if (this.layers.vwap) {
      drawSeries('vwap', theme.vwap, 1.3, [4, 3]);
    }

    // 9. Candlesticks
    const bodyW = Math.max(2, Math.min(13, stepX * 0.66));
    for (let i = iStart; i <= iEnd; i++) {
      const b = this.candles[i];
      const x = xOfIdx(i);
      const isUp = b.c >= b.o;
      const strokeCol = isUp ? theme.bullStroke : theme.bearStroke;
      const fillCol = isUp ? theme.bullFill : theme.bearFill;

      // Wick
      ctx.strokeStyle = strokeCol;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(x, yOf(b.h));
      ctx.lineTo(x, yOf(b.l));
      ctx.stroke();

      // Body
      const yO = yOf(b.o);
      const yC = yOf(b.c);
      const top = Math.min(yO, yC);
      const bh = Math.max(1.5, Math.abs(yC - yO));
      ctx.fillStyle = fillCol;
      ctx.fillRect(x - bodyW / 2, top, bodyW, bh);
      if (theme.isLight) {
        ctx.strokeStyle = strokeCol;
        ctx.lineWidth = 0.9;
        ctx.strokeRect(x - bodyW / 2, top, bodyW, bh);
      }
    }

    // 9b. Order Flow Absorption Markers (ABS ▲ / ABS ▼)
    if (this.layers.orderflow && this.analysis?.order_flow?.absorptions?.length) {
      for (const ab of this.analysis.order_flow.absorptions) {
        const ax = xOfTs(ab.ts);
        if (ax < pad.left || ax > W - pad.right) continue;
        const ay = yOf(ab.price);
        const isBull = ab.direction === 'BULLISH';
        const col = isBull ? '#10b981' : '#f43f5e';
        ctx.save();
        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(ax, isBull ? ay + 5 : ay - 5, 3.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.font = '700 9.5px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = isBull ? 'top' : 'bottom';
        ctx.fillText(isBull ? 'ABS▲' : 'ABS▼', ax, isBull ? ay + 9 : ay - 9);
        ctx.restore();
      }
    }

    // 10. Projected Scenario Arrows (Skenario A & B)
    if (this.layers.scenario && this.analysis?.scenarios) {
      for (const sc of this.analysis.scenarios) {
        const pts = sc.points || [];
        const col = sc.color === 'bull' ? '#10b981' : (sc.color === 'bear' ? '#f43f5e' : '#38bdf8');
        for (let k = 0; k < pts.length - 1; k++) {
          this._drawArrow(xOfTs(pts[k].ts), yOf(pts[k].price), xOfTs(pts[k + 1].ts), yOf(pts[k + 1].price), col);
        }
        if (pts.length > 0) {
          const end = pts[pts.length - 1];
          ctx.fillStyle = col;
          ctx.font = '700 10px system-ui, sans-serif';
          const lbl = sc.name || '';
          const tw = ctx.measureText(lbl).width;
          const lx = Math.max(pad.left + tw / 2 + 6, Math.min(W - pad.right - tw / 2 - 6, xOfTs(end.ts)));
          ctx.textAlign = 'center';
          ctx.textBaseline = sc.color === 'bull' ? 'bottom' : 'top';
          ctx.fillText(lbl, lx, yOf(end.price) + (sc.color === 'bull' ? -5 : 5));
        }
      }
    }

    // 11. Manual Drawings (Persisted + Live Draft)
    const allDrawings = [...this.manualDrawings];
    if (this.draftDrawing) {
      allDrawings.push({ kind: this.draftDrawing.kind, data: this.draftDrawing, draft: true });
    }
    for (const d of allDrawings) {
      const data = d.data || {};
      ctx.save();
      if (d.kind === 'hline') {
        const y = yOf(data.price);
        ctx.strokeStyle = '#fbbf24';
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(W - pad.right, y);
        ctx.stroke();
        ctx.fillStyle = '#fbbf24';
        ctx.font = '700 10px ui-monospace, monospace';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'bottom';
        ctx.fillText(data.label || `SNR ${Number(data.price).toFixed(this.digits)}`, pad.left + 6, y - 2);
      } else if (d.kind === 'box') {
        const x1 = xOfTs(data.ts1), x2 = xOfTs(data.ts2);
        const y1 = yOf(data.p1), y2 = yOf(data.p2);
        ctx.fillStyle = 'rgba(251, 191, 36, 0.14)';
        ctx.fillRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
        ctx.strokeStyle = '#fbbf24';
        ctx.lineWidth = 1.2;
        ctx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
      } else if (d.kind === 'trendline') {
        ctx.strokeStyle = '#fbbf24';
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(xOfTs(data.ts1), yOf(data.p1));
        ctx.lineTo(xOfTs(data.ts2), yOf(data.p2));
        ctx.stroke();
      }
      ctx.restore();
    }

    // 12. Open Demo Positions & Pending Orders on Chart
    const drawOrderLine = (price, color, label, dash = [5, 3]) => {
      if (price == null) return;
      const y = yOf(price);
      if (y < pad.top - 10 || y > pad.top + plotH + 10) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.3;
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(W - pad.right, y);
      ctx.stroke();
      ctx.restore();

      ctx.font = '700 10px ui-monospace, monospace';
      const tw = ctx.measureText(label).width + 10;
      ctx.fillStyle = color;
      ctx.fillRect(pad.left + 6, y - 9, tw, 18);
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, pad.left + 11, y);
    };

    for (const p of this.positions) {
      const fl = p.floating_pnl ?? 0;
      const sign = fl >= 0 ? '+' : '';
      const entryCol = p.side === 'BUY' ? '#10b981' : '#ef4444';
      const slPx = (this.dragHandle?.target === 'position' && this.dragHandle.posId === p.id && this.dragHandle.field === 'sl')
        ? this.dragHandle.price : p.sl;
      const tpPx = (this.dragHandle?.target === 'position' && this.dragHandle.posId === p.id && this.dragHandle.field === 'tp')
        ? this.dragHandle.price : p.tp;
      drawOrderLine(p.open_price, entryCol, `#${p.id} ${p.side} ${p.volume} @ ${p.open_price.toFixed(this.digits)} (${sign}${fl.toFixed(2)})`, [6, 3]);
      if (slPx) drawOrderLine(slPx, '#ef4444', `↕ SL #${p.id} · ${slPx.toFixed(this.digits)}`, [3, 3]);
      if (tpPx) drawOrderLine(tpPx, '#10b981', `↕ TP #${p.id} · ${tpPx.toFixed(this.digits)}`, [3, 3]);
    }
    for (const o of this.pendingOrders) {
      const slPx = (this.dragHandle?.target === 'position' && this.dragHandle.posId === o.id && this.dragHandle.field === 'sl')
        ? this.dragHandle.price : o.sl;
      const tpPx = (this.dragHandle?.target === 'position' && this.dragHandle.posId === o.id && this.dragHandle.field === 'tp')
        ? this.dragHandle.price : o.tp;
      drawOrderLine(o.trigger_price, '#f59e0b', `#${o.id} ${o.order_type} ${o.volume} @ ${o.trigger_price.toFixed(this.digits)}`, [4, 4]);
      if (slPx) drawOrderLine(slPx, '#ef4444', `↕ SL #${o.id} · ${slPx.toFixed(this.digits)}`, [3, 3]);
      if (tpPx) drawOrderLine(tpPx, '#10b981', `↕ TP #${o.id} · ${tpPx.toFixed(this.digits)}`, [3, 3]);
    }

    // 12b. Interactive Draggable Visual Order Planner (Entry + SL + TP)
    this.plannerButtons = null;
    if (this.orderPlanner) {
      const pl = this.orderPlanner;
      const yE = yOf(pl.entry);
      const ySL = pl.sl != null ? yOf(pl.sl) : null;
      const yTP = pl.tp != null ? yOf(pl.tp) : null;
      const pip = pl.pipSize || 0.1;

      // Shaded Risk & Reward bands
      const bandX = pad.left + plotW * 0.55;
      const bandW = W - pad.right - bandX;
      if (yTP != null) {
        ctx.fillStyle = 'rgba(16, 185, 129, 0.14)';
        ctx.fillRect(bandX, Math.min(yE, yTP), bandW, Math.abs(yTP - yE));
      }
      if (ySL != null) {
        ctx.fillStyle = 'rgba(239, 68, 68, 0.14)';
        ctx.fillRect(bandX, Math.min(yE, ySL), bandW, Math.abs(ySL - yE));
      }

      // Compute dynamic pending type (LIMIT vs STOP) relative to live Bid/Ask
      let pType = pl.side === 'BUY' ? 'BUY_LIMIT' : 'SELL_LIMIT';
      if (this.tick) {
        if (pl.side === 'BUY' && pl.entry >= this.tick.ask) pType = 'BUY_STOP';
        if (pl.side === 'SELL' && pl.entry <= this.tick.bid) pType = 'SELL_STOP';
      }
      const slDist = pl.sl != null ? Math.abs(pl.entry - pl.sl) : 0;
      const tpDist = pl.tp != null ? Math.abs(pl.tp - pl.entry) : 0;
      const slPips = pip > 0 ? (slDist / pip).toFixed(0) : '0';
      const tpPips = pip > 0 ? (tpDist / pip).toFixed(0) : '0';
      const rrTxt = slDist > 0 && tpDist > 0 ? ` · 1:${(tpDist / slDist).toFixed(2)}` : '';

      // Draw draggable SL & TP lines
      if (pl.tp != null) {
        drawOrderLine(pl.tp, '#047857', `↕ GESER TP · ${pl.tp.toFixed(this.digits)} (+${tpPips}p${rrTxt})`, [4, 3]);
      }
      if (pl.sl != null) {
        drawOrderLine(pl.sl, '#b91c1c', `↕ GESER SL · ${pl.sl.toFixed(this.digits)} (-${slPips}p)`, [4, 3]);
      }

      const isModify = pl.mode === 'modify';
      const entryCol = isModify ? '#0284c7' : '#2563eb';
      ctx.save();
      ctx.strokeStyle = entryCol;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(pad.left, yE);
      ctx.lineTo(W - pad.right, yE);
      ctx.stroke();
      ctx.restore();

      const lblEntry = isModify
        ? `EDIT #${pl.posId} ${pl.side} · ${pl.entry.toFixed(this.digits)}`
        : `↕ GESER ${pType} · ${pl.entry.toFixed(this.digits)}`;
      ctx.font = '700 11px ui-monospace, monospace';
      const wEntry = ctx.measureText(lblEntry).width + 14;
      const bx = pad.left + 8;
      const by = yE - 11;
      ctx.fillStyle = entryCol;
      ctx.fillRect(bx, by, wEntry, 22);
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(lblEntry, bx + 7, yE);

      // Confirm button [✓ Pasang] or [✓ Simpan SL/TP]
      const confirmTxt = isModify ? '✓ Simpan SL/TP' : '✓ Pasang';
      const wConf = ctx.measureText(confirmTxt).width + 14;
      const cx = bx + wEntry + 4;
      ctx.fillStyle = isModify ? '#047857' : (pl.side === 'BUY' ? '#047857' : '#b91c1c');
      ctx.fillRect(cx, by, wConf, 22);
      ctx.fillStyle = '#ffffff';
      ctx.fillText(confirmTxt, cx + 7, yE);

      // Cancel button [×]
      const cancelX = cx + wConf + 4;
      ctx.fillStyle = '#475569';
      ctx.fillRect(cancelX, by, 22, 22);
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'center';
      ctx.fillText('×', cancelX + 11, yE);

      this.plannerButtons = {
        confirm: { x: cx, y: by, w: wConf, h: 22 },
        cancel: { x: cancelX, y: by, w: 22, h: 22 },
      };
    }

    // 13. Live Bid Line
    if (this.tick) {
      const yBid = yOf(this.tick.bid);
      const last = this.candles[this.candles.length - 1];
      const liveCol = last && this.tick.bid >= last.o ? '#10b981' : '#ef4444';
      ctx.save();
      ctx.strokeStyle = liveCol;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(pad.left, yBid);
      ctx.lineTo(W - pad.right, yBid);
      ctx.stroke();
      ctx.restore();
    }

    ctx.restore(); // end clip

    // 14. Live Price Badge on Right Price Axis
    if (this.tick) {
      const yBid = Math.max(pad.top + 9, Math.min(pad.top + plotH - 9, yOf(this.tick.bid)));
      const last = this.candles[this.candles.length - 1];
      const liveCol = last && this.tick.bid >= last.o ? '#10b981' : '#ef4444';
      ctx.fillStyle = liveCol;
      ctx.fillRect(W - pad.right + 1, yBid - 10, pad.right - 2, 20);
      ctx.fillStyle = '#ffffff';
      ctx.font = '700 11px ui-monospace, monospace';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(this.tick.bid.toFixed(this.digits), W - pad.right + 5, yBid);
    }

    // 14b. Order Flow Sub-Pane (Tick Delta Histogram + CVD Curve)
    if (ofPaneH > 0) {
      const ofTop = H - qtStripH - ofPaneH - 2;
      const ofH = ofPaneH - 4;
      const ofMid = ofTop + ofH / 2;

      ctx.save();
      ctx.fillStyle = theme.isLight ? 'rgba(15,23,42,0.025)' : 'rgba(15,23,42,0.35)';
      ctx.fillRect(pad.left, ofTop, plotW, ofH);
      ctx.strokeStyle = theme.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.left, ofTop);
      ctx.lineTo(W - pad.right, ofTop);
      ctx.moveTo(pad.left, ofMid);
      ctx.lineTo(W - pad.right, ofMid);
      ctx.stroke();

      let maxDelta = 1;
      let minCvd = Infinity;
      let maxCvd = -Infinity;
      for (let i = iStart; i <= iEnd; i++) {
        const d = this.candles[i].delta ?? 0;
        const cv = this.candles[i].cvd ?? 0;
        if (Math.abs(d) > maxDelta) maxDelta = Math.abs(d);
        if (cv < minCvd) minCvd = cv;
        if (cv > maxCvd) maxCvd = cv;
      }
      const cvdSpan = Math.max(1, maxCvd - minCvd);

      ctx.beginPath();
      ctx.rect(pad.left, ofTop, plotW, ofH);
      ctx.clip();

      // Delta histogram bars
      const barW = Math.max(2, Math.min(11, stepX * 0.62));
      for (let i = iStart; i <= iEnd; i++) {
        const d = this.candles[i].delta ?? 0;
        const x = xOfIdx(i);
        const hBar = (Math.abs(d) / maxDelta) * (ofH * 0.44);
        ctx.fillStyle = d >= 0 ? 'rgba(16, 185, 129, 0.55)' : 'rgba(239, 68, 68, 0.55)';
        if (d >= 0) ctx.fillRect(x - barW / 2, ofMid - hBar, barW, hBar);
        else ctx.fillRect(x - barW / 2, ofMid, barW, hBar);
      }

      // CVD line overlaid
      ctx.beginPath();
      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 1.5;
      let started = false;
      for (let i = iStart; i <= iEnd; i++) {
        const cv = this.candles[i].cvd ?? 0;
        const x = xOfIdx(i);
        const y = ofTop + 4 + ((maxCvd - cv) / cvdSpan) * (ofH - 8);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.restore();

      // Right axis label for Order Flow pane
      ctx.fillStyle = '#38bdf8';
      ctx.font = '700 9.5px ui-monospace, monospace';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText('DELTA/CVD', W - pad.right + 5, ofMid);
    }

    // 15. Bottom 4-Color Quarterly Theory Strip (iBall Cycle Style!)
    if (qtStripH > 0) {
      const stripY = H - qtStripH - 1;
      const colorMap = {
        Q1: { fill: 'rgba(16, 185, 129, 0.22)', border: '#10b981' },
        Q2: { fill: 'rgba(56, 189, 248, 0.22)', border: '#38bdf8' },
        Q3: { fill: 'rgba(168, 85, 247, 0.25)', border: '#a855f7' },
        Q4: { fill: 'rgba(244, 63, 94, 0.22)', border: '#f43f5e' },
      };
      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.left, stripY, plotW, qtStripH);
      ctx.clip();
      for (const b of this.analysis.quarterly.blocks) {
        const x1 = xOfTs(b.start_ts);
        const x2 = xOfTs(b.end_ts);
        if (x2 < pad.left || x1 > W - pad.right) continue;
        const bw = Math.max(2, x2 - x1 - 1);
        const style = colorMap[b.quarter] || colorMap.Q1;
        ctx.fillStyle = style.fill;
        ctx.fillRect(x1, stripY, bw, qtStripH - 2);
        ctx.strokeStyle = style.border;
        ctx.lineWidth = 1;
        ctx.strokeRect(x1, stripY, bw, qtStripH - 2);
        if (bw >= 24) {
          let txt = b.quarter;
          if (bw >= 112) txt = b.label;
          else if (bw >= 56) {
            const tm = (b.label.match(/\(([^)]+)\)/) || [])[1] || '';
            txt = tm ? `${b.quarter} ${tm}` : b.quarter;
          }
          ctx.save();
          ctx.beginPath();
          ctx.rect(x1 + 2, stripY, Math.max(1, bw - 4), qtStripH - 2);
          ctx.clip();
          ctx.fillStyle = theme.fg;
          ctx.font = '700 9.5px system-ui, sans-serif';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(txt, x1 + bw / 2, stripY + (qtStripH - 2) / 2);
          ctx.restore();
        }
      }
      ctx.restore();
    }

    // 16. Crosshair & Hover Pills
    if (this.hover && this.hover.x >= pad.left && this.hover.x <= W - pad.right && this.hover.y >= pad.top && this.hover.y <= pad.top + plotH) {
      const { x, y, price, idx } = this.hover;
      ctx.save();
      ctx.strokeStyle = theme.isLight ? 'rgba(15,23,42,0.28)' : 'rgba(226,232,240,0.25)';
      ctx.setLineDash([3, 3]);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, pad.top); ctx.lineTo(x, pad.top + plotH);
      ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y);
      ctx.stroke();
      ctx.restore();

      // Right price pill
      ctx.fillStyle = theme.isLight ? '#1e293b' : '#334155';
      ctx.fillRect(W - pad.right + 1, y - 9, pad.right - 2, 18);
      ctx.fillStyle = '#ffffff';
      ctx.font = '700 10.5px ui-monospace, monospace';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(price.toFixed(this.digits), W - pad.right + 5, y);

      // Bottom time pill
      const rIdx = Math.round(idx);
      const tLabel = (rIdx >= 0 && rIdx < this.candles.length) ? this.candles[rIdx].dt : '';
      if (tLabel) {
        ctx.fillStyle = theme.isLight ? '#1e293b' : '#334155';
        ctx.fillRect(x - 38, H - pad.bottom + 1, 76, 17);
        ctx.fillStyle = '#ffffff';
        ctx.font = '700 10px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(tLabel, x, H - pad.bottom + 10);
      }
    }
  }
}

window.TradingChartEngine = TradingChartEngine;
