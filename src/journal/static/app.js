(() => {
  const urlParams = new URLSearchParams(window.location.search);
  const initialPrivacy =
    urlParams.get("public") === "1" || localStorage.getItem("journal_privacy") === "1";
  const initialTheme = localStorage.getItem("journal_theme") || "dark";
  const initialCollapsed = localStorage.getItem("journal_sidebar_collapsed") === "1";

  const state = {
    days: "all",
    privacy: initialPrivacy,
    theme: initialTheme,
    sidebarCollapsed: initialCollapsed,
    adminPin: sessionStorage.getItem("journal_admin_pin") || "",
    curveMode: "pct",
    dashboard: null,
    calYear: new Date().getFullYear(),
    calMonth: new Date().getMonth(),
    selectedTrade: null,
    selectedRating: 0,
    chartPoints: [],
  };

  const MONTHS_ID = [
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
  ];

  const el = (id) => document.getElementById(id);

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function applyTheme() {
    document.documentElement.setAttribute("data-theme", state.theme);
    el("themeIconDark").classList.toggle("hidden", state.theme === "light");
    el("themeIconLight").classList.toggle("hidden", state.theme !== "light");
    if (state.dashboard) renderEquityChart();
  }

  function applySidebarState() {
    el("workspace").classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
  }

  function fmtMoney(val, currency = "USD", signed = false) {
    if (state.privacy) return "•••••";
    const num = Number(val || 0);
    const absStr = Math.abs(num).toLocaleString("en-US", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    const prefix = currency === "USC" ? "USC " : "$";
    if (num < 0) return `-${prefix}${absStr}`;
    if (signed && num > 0) return `+${prefix}${absStr}`;
    return `${prefix}${absStr}`;
  }

  function fmtPct(val, signed = false) {
    const num = Number(val || 0);
    const s = num.toFixed(2) + "%";
    return signed && num > 0 ? `+${s}` : s;
  }

  function fmtTimeLocal(isoStr) {
    if (!isoStr) return "-";
    try {
      const d = new Date(isoStr);
      return d.toLocaleString("id-ID", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return isoStr;
    }
  }

  function fmtDuration(mins) {
    const m = Math.round(Number(mins || 0));
    if (m < 60) return `${m}m`;
    const h = Math.floor(m / 60);
    const rem = m % 60;
    if (h < 24) return `${h}j ${rem}m`;
    const d = Math.floor(h / 24);
    return `${d}h ${h % 24}j`;
  }

  function pnlClass(val) {
    const n = Number(val || 0);
    if (n > 0) return "text-profit";
    if (n < 0) return "text-loss";
    return "";
  }

  function updateHeaderButtons() {
    const privBtn = el("privacyToggleBtn");
    privBtn.classList.toggle("active-state", state.privacy);
    el("privacyIconOpen").classList.toggle("hidden", state.privacy);
    el("privacyIconClosed").classList.toggle("hidden", !state.privacy);

    const admBtn = el("adminToggleBtn");
    const unlocked = Boolean(state.adminPin);
    admBtn.classList.toggle("active-state", unlocked);
    el("adminIconLocked").classList.toggle("hidden", unlocked);
    el("adminIconUnlocked").classList.toggle("hidden", !unlocked);
  }

  function renderStatus(online, message, lastSyncedUtc) {
    const card = el("liveStatusPill");
    const text = el("liveStatusText");
    card.classList.toggle("online", Boolean(online));
    card.classList.toggle("offline", !online);
    if (online) {
      text.textContent = "MT5 Live";
      card.title = message || "Terhubung langsung ke MetaTrader 5";
    } else {
      const synced = lastSyncedUtc ? fmtTimeLocal(lastSyncedUtc) : "Belum sync";
      text.textContent = `Offline • ${synced}`;
      card.title = message || "MT5 sedang tutup, menampilkan snapshot terakhir";
    }
  }

  function renderAccountAndKPIs() {
    const d = state.dashboard;
    if (!d) return;
    const acct = d.account;
    const sum = d.summary || {};
    const cur = acct ? acct.currency : "USD";

    const titleEl = el("pageTitle");
    if (titleEl) titleEl.textContent = d.title || "ZORIENT";
    el("timezoneBadge").textContent = d.timezone || "Asia/Makassar";
    el("currencyBadge").textContent = cur;

    if (acct) {
      if (state.privacy) {
        el("accountBadge").textContent = `${acct.trade_mode} • #••••••`;
      } else {
        el("accountBadge").textContent = `${acct.trade_mode} • #${acct.login}`;
      }
    } else {
      el("accountBadge").textContent = "Menunggu MT5";
    }

    const growthVal = state.days === "all" ? sum.all_time_growth_pct : sum.period_growth_pct;
    const growthEl = el("kpiGrowth");
    growthEl.textContent = fmtPct(growthVal || 0, true);
    growthEl.className = `metric-value mono ${pnlClass(growthVal)}`;
    el("kpiNetProfit").textContent = `Net: ${fmtMoney(sum.net_profit || 0, cur, true)}`;

    const balance = acct ? Number(acct.balance) : 0;
    const equity = acct ? Number(acct.equity) : 0;
    const floating = equity - balance;
    el("kpiBalance").textContent = fmtMoney(balance, cur);
    el("kpiEquityFloating").innerHTML = `Eq: <span class="mono">${fmtMoney(equity, cur)}</span> (<span class="mono ${pnlClass(floating)}">${fmtMoney(floating, cur, true)}</span>)`;

    el("kpiWinRate").textContent = `${Number(sum.win_rate_pct || 0).toFixed(1)}%`;
    el("kpiWinLossCount").textContent = `${sum.wins_count || 0}W / ${sum.losses_count || 0}L (${sum.total_trades || 0} total)`;

    el("kpiProfitFactor").textContent = Number(sum.profit_factor || 0).toFixed(2);
    el("kpiPayoff").textContent = `Avg: ${fmtMoney(sum.avg_win || 0, cur)} / ${fmtMoney(sum.avg_loss || 0, cur)}`;

    el("kpiMaxDD").textContent = `-${Number(sum.max_drawdown_pct || 0).toFixed(2)}%`;
    el("kpiMaxDDUsd").textContent = state.privacy ? "•••••" : `-${fmtMoney(sum.max_drawdown_usd || 0, cur)}`;

    const expEl = el("kpiExpectancy");
    expEl.textContent = fmtMoney(sum.expectancy_usd || 0, cur, true);
    expEl.className = `metric-value mono ${pnlClass(sum.expectancy_usd)}`;
    const streak = Number(sum.current_streak || 0);
    const streakStr = streak > 0 ? `+${streak}W` : streak < 0 ? `${streak}L` : "0";
    el("kpiTotalTrades").textContent = `${sum.total_trades || 0} Trade • Streak: ${streakStr}`;
  }

  function renderOpenPositions(positions, currency = "USD") {
    const body = el("openPositionsBody");
    const countBadge = el("openCountBadge");
    const navCount = el("navOpenCount");
    const floatBadge = el("totalFloatingBadge");
    const list = positions || [];

    countBadge.textContent = String(list.length);
    if (navCount) navCount.textContent = String(list.length);

    const totalFloat = list.reduce((acc, p) => acc + Number(p.profit || 0) + Number(p.swap || 0), 0);
    floatBadge.textContent = `Floating: ${fmtMoney(totalFloat, currency, true)}`;
    floatBadge.className = `mono ${pnlClass(totalFloat) || "muted-text"}`;

    if (!list.length) {
      body.innerHTML = `<tr><td colspan="9" class="empty-cell">Tidak ada posisi terbuka saat ini.</td></tr>`;
      return;
    }

    body.innerHTML = list
      .map((p) => {
        const sideCls = p.side === "BUY" ? "badge-buy" : "badge-sell";
        const pnl = Number(p.profit || 0);
        const ticketDisplay = state.privacy ? "••••" : `#${p.ticket}`;
        return `
          <tr>
            <td class="mono">${ticketDisplay}</td>
            <td><strong>${p.symbol}</strong></td>
            <td><span class="badge ${sideCls}">${p.side}</span></td>
            <td class="num mono">${Number(p.volume).toFixed(2)}</td>
            <td class="num mono">${p.open_price}</td>
            <td class="num mono">${p.current_price}</td>
            <td class="num mono muted-text">${p.sl || "-"} / ${p.tp || "-"}</td>
            <td class="num mono">${fmtMoney(p.swap || 0, currency)}</td>
            <td class="num mono ${pnlClass(pnl)}"><strong>${fmtMoney(pnl, currency, true)}</strong></td>
          </tr>
        `;
      })
      .join("");
  }

  function renderEquityChart() {
    const canvas = el("equityChart");
    const ctx = canvas.getContext("2d");
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const width = Math.max(280, Math.floor(rect.width - 24));
    const height = Math.max(220, Math.floor(rect.height - 24));
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const axisCol = cssVar("--chart-axis") || "#787882";
    const gridCol = cssVar("--chart-grid") || "rgba(161,161,170,0.1)";
    const profitCol = cssVar("--profit") || "#10b981";
    const lossCol = cssVar("--loss") || "#f43f5e";

    const raw = (state.dashboard && state.dashboard.equity_curve) || [];
    if (!raw.length) {
      ctx.fillStyle = axisCol;
      ctx.font = "13px 'IBM Plex Sans', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Belum ada data histori trade untuk digambar.", width / 2, height / 2);
      state.chartPoints = [];
      return;
    }

    const usePct = state.curveMode === "pct" || state.privacy;
    const values = raw.map((p) => (usePct ? Number(p.growth_pct) : Number(p.equity)));
    let minV = Math.min(...values);
    let maxV = Math.max(...values);
    if (Math.abs(maxV - minV) < 1e-6) {
      minV -= 1;
      maxV += 1;
    } else {
      const pad = (maxV - minV) * 0.14;
      minV -= pad;
      maxV += pad;
    }

    const padL = 52;
    const padR = 14;
    const padT = 14;
    const padB = 22;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.fillStyle = axisCol;
    ctx.font = "11px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";

    const steps = 4;
    for (let i = 0; i <= steps; i++) {
      const ratio = i / steps;
      const y = padT + plotH * (1 - ratio);
      const val = minV + (maxV - minV) * ratio;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      const label = usePct ? `${val.toFixed(1)}%` : val.toFixed(0);
      ctx.fillText(label, padL - 8, y + 4);
    }

    const pts = raw.map((p, idx) => {
      const x = raw.length === 1 ? padL + plotW / 2 : padL + (idx / (raw.length - 1)) * plotW;
      const v = usePct ? Number(p.growth_pct) : Number(p.equity);
      const y = padT + plotH * (1 - (v - minV) / (maxV - minV));
      return { x, y, raw: p, val: v };
    });
    state.chartPoints = pts;

    const isPositive = values[values.length - 1] >= (usePct ? 0 : values[0]);
    const strokeCol = isPositive ? profitCol : lossCol;

    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, isPositive ? "rgba(16, 185, 129, 0.18)" : "rgba(244, 63, 94, 0.18)");
    grad.addColorStop(1, "rgba(16, 185, 129, 0.0)");

    ctx.beginPath();
    ctx.moveTo(pts[0].x, padT + plotH);
    pts.forEach((pt) => ctx.lineTo(pt.x, pt.y));
    ctx.lineTo(pts[pts.length - 1].x, padT + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.beginPath();
    pts.forEach((pt, idx) => {
      if (idx === 0) ctx.moveTo(pt.x, pt.y);
      else ctx.lineTo(pt.x, pt.y);
    });
    ctx.strokeStyle = strokeCol;
    ctx.lineWidth = 2;
    ctx.stroke();

    const last = pts[pts.length - 1];
    ctx.beginPath();
    ctx.arc(last.x, last.y, 3.5, 0, Math.PI * 2);
    ctx.fillStyle = strokeCol;
    ctx.fill();
  }

  function setupChartHover() {
    const canvas = el("equityChart");
    const tooltip = el("chartTooltip");

    canvas.addEventListener("mousemove", (e) => {
      if (!state.chartPoints.length) return;
      const cur = (state.dashboard && state.dashboard.account && state.dashboard.account.currency) || "USD";
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      let nearest = state.chartPoints[0];
      let bestDist = Math.abs(mx - nearest.x);
      for (const pt of state.chartPoints) {
        const dist = Math.abs(mx - pt.x);
        if (dist < bestDist) {
          bestDist = dist;
          nearest = pt;
        }
      }
      const p = nearest.raw;
      tooltip.innerHTML = `
        <div class="muted-text">${fmtTimeLocal(p.time_utc)}${p.is_live ? " • Live" : ""}</div>
        <div class="mono">Growth: <strong class="${pnlClass(p.growth_pct)}">${fmtPct(p.growth_pct, true)}</strong></div>
        <div class="mono">Equity: <strong>${fmtMoney(p.equity, cur)}</strong></div>
        <div class="mono muted-text">DD: ${Number(p.drawdown_pct).toFixed(2)}%</div>
      `;
      tooltip.classList.remove("hidden");
      const left = Math.min(rect.width - 165, Math.max(12, nearest.x + 14));
      const top = Math.max(10, nearest.y - 44);
      tooltip.style.left = `${left}px`;
      tooltip.style.top = `${top}px`;
    });

    canvas.addEventListener("mouseleave", () => {
      tooltip.classList.add("hidden");
    });
  }

  function renderCalendar() {
    const grid = el("calendarGrid");
    const label = el("calMonthLabel");
    const monthTotalEl = el("calendarMonthTotal");
    const cur = (state.dashboard && state.dashboard.account && state.dashboard.account.currency) || "USD";

    label.textContent = `${MONTHS_ID[state.calMonth]} ${state.calYear}`;

    const dailyMap = {};
    let monthTotal = 0;
    const dailyList = (state.dashboard && state.dashboard.daily_pnl) || [];
    for (const item of dailyList) {
      dailyMap[item.date] = item;
      const [y, m] = item.date.split("-").map(Number);
      if (y === state.calYear && m === state.calMonth + 1) {
        monthTotal += Number(item.net_profit || 0);
      }
    }
    monthTotalEl.textContent = fmtMoney(monthTotal, cur, true);
    monthTotalEl.className = `mono ${pnlClass(monthTotal) || "muted-text"}`;

    const firstDay = new Date(state.calYear, state.calMonth, 1);
    const daysInMonth = new Date(state.calYear, state.calMonth + 1, 0).getDate();
    const startOffset = (firstDay.getDay() + 6) % 7;

    let html = "";
    for (let i = 0; i < startOffset; i++) {
      html += `<div class="cal-cell empty"></div>`;
    }

    for (let day = 1; day <= daysInMonth; day++) {
      const mm = String(state.calMonth + 1).padStart(2, "0");
      const dd = String(day).padStart(2, "0");
      const key = `${state.calYear}-${mm}-${dd}`;
      const rec = dailyMap[key];
      if (!rec) {
        html += `<div class="cal-cell"><span class="cal-day">${day}</span></div>`;
      } else {
        const pnl = Number(rec.net_profit || 0);
        const cls = pnl > 0 ? "win" : pnl < 0 ? "loss" : "";
        html += `
          <div class="cal-cell ${cls}" title="${key}: ${rec.trades} trade (${rec.wins}W/${rec.losses}L)">
            <span class="cal-day">${day}</span>
            <span class="cal-pnl mono ${pnlClass(pnl)}">${fmtMoney(pnl, cur, true)}</span>
            <span class="cal-trades">${rec.trades}T</span>
          </div>
        `;
      }
    }
    grid.innerHTML = html;
  }

  function renderBreakdowns() {
    const d = state.dashboard;
    if (!d) return;
    const cur = (d.account && d.account.currency) || "USD";

    const symBody = el("bySymbolBody");
    const symbols = d.by_symbol || [];
    symBody.innerHTML = symbols.length
      ? symbols
          .map(
            (s) => `
          <tr>
            <td><strong>${s.symbol}</strong></td>
            <td class="num mono">${s.trades}</td>
            <td class="num mono">${Number(s.win_rate_pct).toFixed(1)}%</td>
            <td class="num mono ${pnlClass(s.net_profit)}">${fmtMoney(s.net_profit, cur, true)}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="4" class="empty-cell">Belum ada data.</td></tr>`;

    const sessBody = el("bySessionBody");
    const sessions = d.by_session || [];
    sessBody.innerHTML = sessions.length
      ? sessions
          .map(
            (s) => `
          <tr>
            <td><strong>${s.session}</strong></td>
            <td class="num mono">${s.trades}</td>
            <td class="num mono">${Number(s.win_rate_pct).toFixed(1)}%</td>
            <td class="num mono ${pnlClass(s.net_profit)}">${fmtMoney(s.net_profit, cur, true)}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="4" class="empty-cell">Belum ada data.</td></tr>`;

    const sideList = el("bySideList");
    const sides = d.by_side || [];
    sideList.innerHTML = sides.length
      ? sides
          .map(
            (s) => `
          <div class="mini-stat-row">
            <div>
              <span class="badge ${s.side === "BUY" ? "badge-buy" : "badge-sell"}">${s.side}</span>
              <span class="muted-text" style="margin-left:8px">${s.trades} trade • ${Number(s.win_rate_pct).toFixed(1)}%</span>
            </div>
            <strong class="mono ${pnlClass(s.net_profit)}">${fmtMoney(s.net_profit, cur, true)}</strong>
          </div>`
          )
          .join("")
      : `<div class="muted-text">Belum ada statistik BUY/SELL.</div>`;

    const cf = d.cashflows || {};
    el("cashflowSummaryBox").innerHTML = `
      <div>
        <div class="cf-label">Total Deposit</div>
        <div class="cf-val mono">${fmtMoney(cf.total_deposits || 0, cur)}</div>
      </div>
      <div>
        <div class="cf-label">Total Withdrawal</div>
        <div class="cf-val mono">${fmtMoney(cf.total_withdrawals || 0, cur)}</div>
      </div>
      <div>
        <div class="cf-label">Modal Bersih</div>
        <div class="cf-val mono">${fmtMoney(cf.base_capital || 0, cur)}</div>
      </div>
      <div>
        <div class="cf-label">Profit Trading</div>
        <div class="cf-val mono ${pnlClass(cf.all_time_trading_profit)}">${fmtMoney(cf.all_time_trading_profit || 0, cur, true)}</div>
      </div>
    `;
  }

  function renderClosedTrades() {
    const d = state.dashboard;
    if (!d) return;
    const cur = (d.account && d.account.currency) || "USD";
    const query = (el("globalSearchInput").value || "").trim().toUpperCase();
    const sideFilter = el("sideFilterSelect").value;

    const trades = (d.trades || []).filter((t) => {
      if (sideFilter !== "ALL" && t.side !== sideFilter) return false;
      if (query) {
        const hay = `${t.symbol} ${t.setup_tag || ""} ${t.notes || ""} ${t.session || ""}`.toUpperCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });

    el("tradesCountBadge").textContent = String(trades.length);
    const body = el("closedTradesBody");
    if (!trades.length) {
      body.innerHTML = `<tr><td colspan="9" class="empty-cell">Tidak ada histori trade yang cocok dengan filter.</td></tr>`;
      return;
    }

    body.innerHTML = trades
      .slice(0, 200)
      .map((t) => {
        const sideCls = t.side === "BUY" ? "badge-buy" : "badge-sell";
        const tagHtml = t.setup_tag
          ? `<span class="badge badge-tag">${t.setup_tag}</span>`
          : `<span class="muted-text">-</span>`;
        const ratingHtml = t.rating ? ` <span class="mono muted-text">(${t.rating}/5)</span>` : "";
        return `
          <tr data-pos-id="${t.position_id}">
            <td class="muted-text">${fmtTimeLocal(t.close_time_utc)}</td>
            <td><strong>${t.symbol}</strong></td>
            <td><span class="badge ${sideCls}">${t.side}</span></td>
            <td class="num mono">${Number(t.volume).toFixed(2)}</td>
            <td class="num mono">${t.open_price} → ${t.close_price}</td>
            <td>${t.session}</td>
            <td>${tagHtml}${ratingHtml}</td>
            <td class="num mono muted-text">${fmtDuration(t.duration_minutes)}</td>
            <td class="num mono ${pnlClass(t.net_profit)}"><strong>${fmtMoney(t.net_profit, cur, true)}</strong></td>
          </tr>
        `;
      })
      .join("");

    body.querySelectorAll("tr[data-pos-id]").forEach((row) => {
      row.addEventListener("click", () => {
        const pid = Number(row.getAttribute("data-pos-id"));
        const trade = (state.dashboard.trades || []).find((x) => x.position_id === pid);
        if (trade) openTradeDrawer(trade);
      });
    });
  }

  function openTradeDrawer(trade) {
    state.selectedTrade = trade;
    state.selectedRating = Number(trade.rating || 0);
    const cur = (state.dashboard && state.dashboard.account && state.dashboard.account.currency) || "USD";

    el("modalTradeTitle").textContent = `${trade.symbol} • ${trade.side} (${Number(trade.volume).toFixed(2)} lot)`;
    el("modalTradeSub").textContent = state.privacy
      ? `${fmtTimeLocal(trade.open_time_utc)} → ${fmtTimeLocal(trade.close_time_utc)}`
      : `#${trade.position_id} • ${fmtTimeLocal(trade.open_time_utc)} → ${fmtTimeLocal(trade.close_time_utc)}`;

    el("modalTradeMetrics").innerHTML = `
      <div class="td-item"><div class="cf-label">Net P&L</div><div class="cf-val mono ${pnlClass(trade.net_profit)}">${fmtMoney(trade.net_profit, cur, true)}</div></div>
      <div class="td-item"><div class="cf-label">Entry → Exit</div><div class="cf-val mono">${trade.open_price} → ${trade.close_price}</div></div>
      <div class="td-item"><div class="cf-label">Sesi & Durasi</div><div class="cf-val">${trade.session} • ${fmtDuration(trade.duration_minutes)}</div></div>
      <div class="td-item"><div class="cf-label">Gross Profit</div><div class="cf-val mono">${fmtMoney(trade.gross_profit, cur, true)}</div></div>
      <div class="td-item"><div class="cf-label">Komisi</div><div class="cf-val mono">${fmtMoney(trade.commission, cur)}</div></div>
      <div class="td-item"><div class="cf-label">Swap</div><div class="cf-val mono">${fmtMoney(trade.swap, cur)}</div></div>
    `;

    el("noteSetupInput").value = trade.setup_tag || "";
    el("noteEmotionSelect").value = trade.emotion_tag || "";
    el("noteTextInput").value = trade.notes || "";
    updateRatingButtons();

    const unlocked = Boolean(state.adminPin);
    el("noteSetupInput").disabled = !unlocked;
    el("noteEmotionSelect").disabled = !unlocked;
    el("noteTextInput").disabled = !unlocked;
    el("saveNoteBtn").disabled = !unlocked;
    el("noteLockBanner").classList.toggle("hidden", unlocked);
    el("noteSaveStatus").classList.add("hidden");

    el("tradeDrawerBackdrop").classList.remove("hidden");
  }

  function closeTradeDrawer() {
    el("tradeDrawerBackdrop").classList.add("hidden");
  }

  function updateRatingButtons() {
    const unlocked = Boolean(state.adminPin);
    el("ratingButtons")
      .querySelectorAll(".rate-btn")
      .forEach((btn) => {
        const val = Number(btn.getAttribute("data-val"));
        btn.classList.toggle("active", val <= state.selectedRating);
        btn.disabled = !unlocked;
      });
  }

  function renderAll() {
    if (!state.dashboard) return;
    const d = state.dashboard;
    renderStatus(d.mt5_online, d.status_message, d.account ? d.account.last_synced_utc : null);
    renderAccountAndKPIs();
    renderOpenPositions(d.open_positions, d.account ? d.account.currency : "USD");
    renderEquityChart();
    renderCalendar();
    renderBreakdowns();
    renderClosedTrades();
  }

  async function fetchDashboard() {
    const params = new URLSearchParams();
    if (state.days !== "all") params.set("days", state.days);
    const res = await fetch(`/api/dashboard?${params.toString()}`);
    if (!res.ok) return;
    state.dashboard = await res.json();
    renderAll();
  }

  function connectWebSocket() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/live`);

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "live_tick") {
          if (state.dashboard) {
            state.dashboard.mt5_online = msg.online;
            state.dashboard.status_message = msg.message;
            if (msg.account) state.dashboard.account = msg.account;
            if (msg.open_positions) state.dashboard.open_positions = msg.open_positions;
            renderStatus(msg.online, msg.message, msg.account ? msg.account.last_synced_utc : null);
            renderAccountAndKPIs();
            renderOpenPositions(msg.open_positions, msg.account ? msg.account.currency : "USD");
          }
          if (msg.history_updated) {
            fetchDashboard();
          }
        }
      } catch {
        // ignore malformed frames
      }
    };

    ws.onclose = () => {
      setTimeout(connectWebSocket, 3000);
    };
  }

  function setupScrollSpy() {
    const navItems = Array.from(document.querySelectorAll(".nav-item[data-section]"));
    const sections = navItems
      .map((item) => document.getElementById(item.getAttribute("data-section")))
      .filter(Boolean);

    const setActive = (sectionId) => {
      navItems.forEach((item) => {
        const isMatch = item.getAttribute("data-section") === sectionId;
        item.classList.toggle("active", isMatch);
        if (isMatch) {
          el("breadcrumbCurrent").textContent = item.getAttribute("data-crumb") || "Overview";
        }
      });
    };

    navItems.forEach((item) => {
      item.addEventListener("click", () => {
        setActive(item.getAttribute("data-section"));
        el("workspace").classList.remove("mobile-nav-open");
        el("sidebarOverlay").classList.add("hidden");
      });
    });

    if ("IntersectionObserver" in window) {
      const obs = new IntersectionObserver(
        (entries) => {
          const visible = entries
            .filter((e) => e.isIntersecting)
            .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
          if (visible.length) setActive(visible[0].target.id);
        },
        { rootMargin: "-20% 0px -65% 0px", threshold: [0.1, 0.4] }
      );
      sections.forEach((sec) => obs.observe(sec));
    }
  }

  function bindEvents() {
    el("sidebarCollapseBtn").addEventListener("click", () => {
      state.sidebarCollapsed = !state.sidebarCollapsed;
      localStorage.setItem("journal_sidebar_collapsed", state.sidebarCollapsed ? "1" : "0");
      applySidebarState();
      setTimeout(() => {
        if (state.dashboard) renderEquityChart();
      }, 220);
    });

    el("mobileMenuBtn").addEventListener("click", () => {
      el("workspace").classList.add("mobile-nav-open");
      el("sidebarOverlay").classList.remove("hidden");
    });

    el("sidebarOverlay").addEventListener("click", () => {
      el("workspace").classList.remove("mobile-nav-open");
      el("sidebarOverlay").classList.add("hidden");
    });

    el("themeToggleBtn").addEventListener("click", () => {
      state.theme = state.theme === "dark" ? "light" : "dark";
      localStorage.setItem("journal_theme", state.theme);
      applyTheme();
    });

    el("rangeSelector").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        el("rangeSelector").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.days = btn.getAttribute("data-days");
        fetchDashboard();
      });
    });

    el("curveModeToggle").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        el("curveModeToggle").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.curveMode = btn.getAttribute("data-mode");
        renderEquityChart();
      });
    });

    el("privacyToggleBtn").addEventListener("click", () => {
      state.privacy = !state.privacy;
      localStorage.setItem("journal_privacy", state.privacy ? "1" : "0");
      updateHeaderButtons();
      renderAll();
    });

    el("adminToggleBtn").addEventListener("click", () => {
      if (state.adminPin) {
        state.adminPin = "";
        sessionStorage.removeItem("journal_admin_pin");
        updateHeaderButtons();
      } else {
        el("pinErrorMsg").classList.add("hidden");
        el("pinInput").value = "";
        el("pinModal").classList.remove("hidden");
        el("pinInput").focus();
      }
    });

    el("closePinModalBtn").addEventListener("click", () => el("pinModal").classList.add("hidden"));
    el("cancelPinBtn").addEventListener("click", () => el("pinModal").classList.add("hidden"));

    el("pinForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const pin = el("pinInput").value.trim();
      const res = await fetch("/api/auth/verify-pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin }),
      });
      if (!res.ok) {
        el("pinErrorMsg").textContent = "PIN salah. Cek JOURNAL_ADMIN_PIN di .env.";
        el("pinErrorMsg").classList.remove("hidden");
        return;
      }
      state.adminPin = pin;
      sessionStorage.setItem("journal_admin_pin", pin);
      el("pinModal").classList.add("hidden");
      updateHeaderButtons();
      if (state.selectedTrade && !el("tradeDrawerBackdrop").classList.contains("hidden")) {
        openTradeDrawer(state.selectedTrade);
      }
    });

    el("syncNowBtn").addEventListener("click", async () => {
      if (!state.adminPin) {
        el("pinErrorMsg").classList.add("hidden");
        el("pinInput").value = "";
        el("pinModal").classList.remove("hidden");
        el("pinInput").focus();
        return;
      }
      const res = await fetch("/api/sync", {
        method: "POST",
        headers: { "X-Admin-Pin": state.adminPin },
      });
      if (res.status === 403) {
        state.adminPin = "";
        sessionStorage.removeItem("journal_admin_pin");
        updateHeaderButtons();
        el("pinModal").classList.remove("hidden");
        return;
      }
      await fetchDashboard();
    });

    el("calPrevBtn").addEventListener("click", () => {
      state.calMonth -= 1;
      if (state.calMonth < 0) {
        state.calMonth = 11;
        state.calYear -= 1;
      }
      renderCalendar();
    });

    el("calNextBtn").addEventListener("click", () => {
      state.calMonth += 1;
      if (state.calMonth > 11) {
        state.calMonth = 0;
        state.calYear += 1;
      }
      renderCalendar();
    });

    el("globalSearchInput").addEventListener("input", renderClosedTrades);
    el("globalSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        const journalEl = el("journal");
        if (journalEl) journalEl.scrollIntoView({ behavior: "smooth" });
      }
    });
    el("sideFilterSelect").addEventListener("change", renderClosedTrades);

    el("closeTradeModalBtn").addEventListener("click", closeTradeDrawer);
    el("closeTradeFooterBtn").addEventListener("click", closeTradeDrawer);
    el("tradeDrawerBackdrop").addEventListener("click", (e) => {
      if (e.target === el("tradeDrawerBackdrop")) closeTradeDrawer();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
        e.preventDefault();
        el("globalSearchInput").focus();
      } else if (e.key === "Escape") {
        closeTradeDrawer();
        el("pinModal").classList.add("hidden");
      }
    });

    el("ratingButtons").querySelectorAll(".rate-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!state.adminPin) return;
        const val = Number(btn.getAttribute("data-val"));
        state.selectedRating = state.selectedRating === val ? 0 : val;
        updateRatingButtons();
      });
    });

    el("tradeNoteForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.selectedTrade || !state.adminPin) return;
      const payload = {
        login: state.dashboard && state.dashboard.account ? state.dashboard.account.login : null,
        setup_tag: el("noteSetupInput").value.trim(),
        emotion_tag: el("noteEmotionSelect").value,
        rating: state.selectedRating,
        notes: el("noteTextInput").value.trim(),
      };
      const res = await fetch(`/api/trades/${state.selectedTrade.position_id}/note`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Admin-Pin": state.adminPin,
        },
        body: JSON.stringify(payload),
      });
      const statusEl = el("noteSaveStatus");
      if (!res.ok) {
        statusEl.textContent = "Gagal menyimpan catatan (cek PIN admin).";
        statusEl.className = "error-text";
        statusEl.classList.remove("hidden");
        return;
      }
      statusEl.textContent = "Catatan jurnal tersimpan.";
      statusEl.className = "status-text";
      statusEl.classList.remove("hidden");
      await fetchDashboard();
    });

    window.addEventListener("resize", () => {
      if (state.dashboard) renderEquityChart();
    });
  }

  applyTheme();
  applySidebarState();
  updateHeaderButtons();
  setupScrollSpy();
  bindEvents();
  setupChartHover();
  fetchDashboard().then(connectWebSocket);
})();
