const COLORS = {
  衣: "#c4552a",
  食: "#c4892a",
  住: "#2f6b52",
  行: "#2c5f8a",
  其他: "#8d735b",
  未分类: "#a33b3b",
};
const SUB_COLORS = ["#2c5f8a", "#c4552a", "#2f6b52", "#c4892a", "#6b4c7a", "#8d735b", "#3d6f8a", "#a33b3b"];

const state = {
  month: "",
  summary: null,
  chartMode: "donut",
  homeTab: "overview",
  filter: {
    preset: "month",
    direction: "all",
    start: "",
    end: "",
    incomeBucket: "",
    expenseCategory: "",
    expenseSubcategory: "",
  },
};

const $ = (id) => document.getElementById(id);

function setCurrent(node, on) {
  if (on) node.setAttribute("aria-current", "page");
  else node.removeAttribute("aria-current");
}

function currentMonth() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function yuan(cents, grouped = false) {
  const negative = cents < 0;
  const value = Math.abs(Number(cents) || 0);
  const whole = Math.floor(value / 100);
  const frac = String(value % 100).padStart(2, "0");
  const body = grouped ? whole.toLocaleString("zh-CN") : String(whole);
  return `${negative ? "-" : ""}${body}.${frac}`;
}

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

async function readError(response) {
  let data = null;
  try {
    data = await response.json();
  } catch (_err) {
    data = null;
  }
  if (data && typeof data.detail === "string") return data.detail;
  if (response.status === 422) return "请先选择要导入的文件。";
  return "没有完成这次操作。";
}

function showView() {
  const path = location.pathname;
  $("home-view").hidden = path !== "/";
  $("import-view").hidden = path !== "/import";
  $("review-view").hidden = path !== "/review";
  $("settings-view").hidden = path !== "/settings";
  $("orders-view").hidden = path !== "/orders";
  setCurrent($("import-link"), path === "/import" || path === "/settings");
  setCurrent($("review-link"), path === "/review");
}

function monthLabel(month) {
  const [year, mon] = (month || "").split("-");
  if (!year || !mon) return "选择月份";
  return `${year}年${Number(mon)}月`;
}

function homeHref(month, drill) {
  const params = new URLSearchParams();
  if (month) params.set("month", month);
  if (drill) params.set("drill", drill);
  const query = params.toString();
  return query ? `/?${query}` : "/";
}

function syncLinks() {
  const month = state.month;
  $("brand").href = homeHref(month);
  $("review-link").href = `/review?month=${month}&queue=refund`;
  $("import-link").href = `/import?month=${month}`;
  const monthLabelNode = $("month-label");
  if (monthLabelNode) monthLabelNode.textContent = monthLabel(month);
  const reviewBack = $("review-back");
  if (reviewBack) reviewBack.href = homeHref(month);
}

async function refreshChrome() {
  const response = await fetch(`/api/summary?month=${state.month}`);
  if (!response.ok) {
    $("review-count").textContent = "—";
    if (location.pathname === "/") {
      const alert = $("home-alert");
      alert.hidden = false;
      alert.className = "banner err";
      alert.textContent = await readError(response);
    }
    return null;
  }
  const summary = await response.json();
  state.summary = summary;
  $("review-count").textContent = String(summary.review.total);
  return summary;
}

function renderHome(summary) {
  const title = summary.month.replace("-", "年") + "月";
  $("cal-title").textContent = title;
  $("cal-meta").textContent = summary.transaction_count
    ? `已导入 ${summary.transaction_count} 笔`
    : "还没有流水";
  $("report-total").textContent = summary.transaction_count
    ? `支出合计 ¥${yuan(summary.spending_cents, true)}`
    : "";
  const heroSpend = $("hero-spending");
  if (heroSpend) heroSpend.textContent = yuan(summary.spending_cents, true);
  const heroCount = $("hero-tx-count");
  if (heroCount) heroCount.textContent = summary.transaction_count ? `共 ${summary.transaction_count} 笔流水` : "暂无流水";
  renderBanner(summary);
  renderCalendar(summary);
  renderMiniCalendar(summary);
  syncDateStrip();
  renderTotals(summary);
  renderChart();
  const note = $("cross-note");
  if (summary.cross_platform_open > 0) {
    note.hidden = false;
    note.textContent = `有 ${summary.cross_platform_open} 对流水可能是微信和支付宝记了同一笔（时间接近、金额相同）。点开当天可以看见标记。这一版不会自动删。`;
  } else {
    note.hidden = true;
  }
}

function renderBanner(summary) {
  const alert = $("home-alert");
  if (summary.transaction_count > 0) {
    alert.hidden = true;
    return;
  }
  alert.hidden = false;
  alert.className = "banner info";
  alert.textContent = "";
  const others = (summary.available_months || []).filter((item) => item !== summary.month);
  if (others.length) {
    alert.append("这个月还没有账单。已有数据的月份：");
    others.forEach((month, index) => {
      if (index) alert.append("、");
      const link = document.createElement("a");
      link.href = `/?month=${month}`;
      link.textContent = month;
      alert.append(link);
    });
    return;
  }
  alert.textContent = "这个月还没有账单。从右上角「导入」上传微信个人对账 Excel 或支付宝交易 CSV。";
}

function renderCalendar(summary) {
  const calendar = $("calendar");
  calendar.replaceChildren();
  ["日", "一", "二", "三", "四", "五", "六"].forEach((label) => {
    const cell = document.createElement("div");
    cell.className = "weekday";
    cell.textContent = label;
    calendar.append(cell);
  });
  const [year, month] = summary.month.split("-").map(Number);
  const lead = new Date(year, month - 1, 1).getDay();
  for (let i = 0; i < lead; i += 1) {
    const pad = document.createElement("div");
    pad.className = "day-pad";
    calendar.append(pad);
  }
  const today = new Date();
  const todayKey = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  const maxSpend = Math.max(0, ...summary.days.map((d) => d.spending_cents || 0));
  summary.days.forEach((day) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "day";
    if (day.count) button.classList.add("has-tx");
    if (day.date === todayKey) button.classList.add("is-today");
    const spendCents = day.spending_cents || 0;
    if (spendCents > 0) {
      const ratio = maxSpend > 0 ? spendCents / maxSpend : 0;
      if (ratio >= 0.65 || spendCents >= 30000) button.classList.add("spend-high");
      else if (ratio >= 0.25 || spendCents >= 8000) button.classList.add("spend-mid");
      else button.classList.add("spend-low");
    }
    let ariaLabel = day.date;
    if (day.spending_cents > 0) {
      ariaLabel += `，支出 ${yuan(day.spending_cents)} 元`;
    }
    if (day.side_income_cents > 0) {
      ariaLabel += `，外快 ${yuan(day.side_income_cents)} 元`;
    }
    button.setAttribute("aria-label", ariaLabel);
    const num = document.createElement("span");
    num.className = "num";
    num.textContent = String(day.day);
    button.append(num);
    if (day.spending_cents > 0) {
      const spend = document.createElement("span");
      spend.className = "spend";
      spend.textContent = yuan(day.spending_cents);
      button.append(spend);
    }
    if (day.side_income_cents > 0) {
      const extra = document.createElement("span");
      extra.className = "extra";
      extra.textContent = yuan(day.side_income_cents);
      button.append(extra);
    }
    button.addEventListener("click", () => openDayDialog(day.date));
    calendar.append(button);
  });
}

function renderTotals(summary) {
  const host = $("totals");
  host.replaceChildren();
  summary.categories.forEach((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "total-card";
    if (state.chartMode === "drill" && $("drill").value === item.key) button.classList.add("is-on");
    if (!item.cents) button.classList.add("is-zero");
    const name = document.createElement("span");
    const dot = document.createElement("i");
    dot.className = "dot";
    dot.style.background = COLORS[item.key] || "#8d735b";
    name.append(dot, document.createTextNode(item.key));
    const amount = document.createElement("strong");
    amount.textContent = `¥${yuan(item.cents, true)}`;
    button.append(name, amount);
    button.addEventListener("click", () => {
      $("drill").value = item.key;
      state.chartMode = "drill";
      updateModePressed();
      renderChart();
      renderTotals(summary);
    });
    host.append(button);
  });
}

function fillDrillOptions(summary) {
  const select = $("drill");
  const current = select.value;
  select.replaceChildren();
  const top = document.createElement("option");
  top.value = "";
  top.textContent = "衣食住行构成";
  select.append(top);
  summary.categories.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.key;
    option.textContent = item.key;
    select.append(option);
  });
  select.value = [...select.options].some((option) => option.value === current) ? current : "";
}

function updateModePressed() {
  $("mode-donut").setAttribute("aria-pressed", state.chartMode === "donut" ? "true" : "false");
  $("mode-trend").setAttribute("aria-pressed", state.chartMode === "trend" ? "true" : "false");
}

function renderChart() {
  const summary = state.summary;
  const host = $("chart");
  if (!summary) return;
  updateModePressed();
  if (state.chartMode === "trend") {
    host.innerHTML = trendSvg(summary);
    host.querySelectorAll("[data-date]").forEach((node) => {
      node.addEventListener("click", () => selectDay(node.dataset.date));
      node.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          selectDay(node.dataset.date);
        }
      });
    });
    return;
  }
  const drill = $("drill").value;
  if (state.chartMode === "drill" && drill) {
    const major = summary.categories.find((item) => item.key === drill);
    host.innerHTML = compositionSvg(major ? major.subs : [], `${drill} · 小类`, major ? major.cents : 0);
  } else {
    const slices = summary.categories.filter((item) => item.cents > 0);
    host.innerHTML = compositionSvg(slices, "衣食住行", summary.spending_cents);
  }
  host.querySelectorAll("[data-slice]").forEach((node) => {
    const go = () => {
      if (state.chartMode === "drill") {
        const major = $("drill").value;
        const sub = node.dataset.slice;
        if (!major || !sub) return;
        const params = new URLSearchParams({
          month: state.month,
          category: major,
          subcategory: sub,
        });
        location.href = `/orders?${params.toString()}`;
        return;
      }
      $("drill").value = node.dataset.slice;
      state.chartMode = "drill";
      renderChart();
      renderTotals(summary);
    };
    node.addEventListener("click", go);
    node.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        go();
      }
    });
  });
}

function compositionSvg(slices, title, total) {
  if (!slices.length || total <= 0) {
    return `<div class="chart-empty">${esc(title)}这个月还没有可计入的支出。</div>`;
  }
  const arcs = donutArcs(slices);
  const legend = slices.map((item, index) => {
    const color = item.color || COLORS[item.key] || SUB_COLORS[index % SUB_COLORS.length];
    const ratio = total > 0 ? Math.min(1, Math.max(0, item.cents / total)) : 0;
    const pct = (ratio * 100).toFixed(1);
    const barPct = item.cents > 0 ? Math.max(2, ratio * 100).toFixed(1) : "0";
    return `<li><button type="button" data-slice="${esc(item.key)}"><div class="legend-row-top"><span class="legend-name"><i class="dot" style="background:${color}"></i>${esc(item.key)}</span><span class="legend-right"><span class="legend-pct">${pct}%</span><span class="legend-amt">¥${yuan(item.cents, true)}</span><span class="legend-chev" aria-hidden="true">›</span></span></div><div class="legend-bar" aria-hidden="true"><span style="width:${barPct}%;background:${color}"></span></div></button></li>`;
  }).join("");
  return `<div class="chart-layout"><svg class="donut-svg" viewBox="0 0 240 240" role="img" aria-label="${esc(title)}">${arcs}<text x="120" y="112" text-anchor="middle" font-size="11.5" fill="#6f6256">${esc(title)}</text><text x="120" y="136" text-anchor="middle" font-size="16" font-weight="700" fill="#241c15">¥${yuan(total, true)}</text></svg><ul class="legend-list">${legend}</ul></div>`;
}

function donutArcs(slices) {
  const total = slices.reduce((sum, item) => sum + item.cents, 0);
  if (slices.length === 1) {
    const color = COLORS[slices[0].key] || SUB_COLORS[0];
    return `<circle data-slice="${esc(slices[0].key)}" cx="120" cy="120" r="78" fill="none" stroke="${color}" stroke-width="30" tabindex="0" role="button" aria-label="${esc(slices[0].key)} ${yuan(slices[0].cents)} 元"><title>${esc(slices[0].key)} ${yuan(slices[0].cents)} 元</title></circle>`;
  }
  let angle = -Math.PI / 2;
  return slices.map((item, index) => {
    const color = COLORS[item.key] || SUB_COLORS[index % SUB_COLORS.length];
    item.color = color;
    const span = (item.cents / total) * Math.PI * 2;
    const next = angle + span;
    const gap = Math.min(0.032, span * 0.25);
    const path = arcPath(120, 120, 78, angle, Math.max(angle + 0.002, next - gap));
    angle = next;
    return `<path data-slice="${esc(item.key)}" d="${path}" fill="none" stroke="${color}" stroke-width="30" stroke-linecap="butt" tabindex="0" role="button" aria-label="${esc(item.key)} ${yuan(item.cents)} 元，查看小类"><title>${esc(item.key)} ${yuan(item.cents)} 元</title></path>`;
  }).join("");
}

function arcPath(cx, cy, radius, start, end) {
  const large = end - start > Math.PI ? 1 : 0;
  const x0 = cx + radius * Math.cos(start);
  const y0 = cy + radius * Math.sin(start);
  const x1 = cx + radius * Math.cos(end);
  const y1 = cy + radius * Math.sin(end);
  return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${radius} ${radius} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

function trendSvg(summary) {
  const days = summary.days;
  const maxCents = Math.max(0, ...days.map((day) => day.spending_cents));
  if (summary.spending_cents === 0 || maxCents === 0) {
    return `<div class="chart-empty">这个月还没有支出记录。</div>`;
  }
  const width = 560;
  const height = 220;
  const left = 52;
  const right = 12;
  const bottom = 28;
  const top = 28;
  const innerW = width - left - right;
  const innerH = height - top - bottom;
  const gap = 3.5;
  const barW = (innerW - gap * days.length) / days.length;
  const gridTicks = [0, 0.5, 1];
  const gridLines = gridTicks.map((ratio) => {
    const y = top + innerH * (1 - ratio);
    const valYuan = Math.round((maxCents * ratio) / 100);
    return `<line x1="${left}" y1="${y.toFixed(1)}" x2="${width - right}" y2="${y.toFixed(1)}" stroke="#ddcfb8" stroke-width="0.75" stroke-dasharray="3 3" /><text x="${left - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6f6256">¥${valYuan}</text>`;
  }).join("");
  const bars = days.map((day, index) => {
    const h = (day.spending_cents / maxCents) * innerH;
    const x = left + index * (barW + gap);
    const y = top + innerH - h;
    const barH = day.spending_cents ? Math.max(h, 3) : 0;
    const barY = day.spending_cents ? top + innerH - barH : top + innerH;
    return `<rect class="trend-bar" data-date="${day.date}" x="${x.toFixed(2)}" y="${barY.toFixed(2)}" width="${Math.max(barW, 2).toFixed(2)}" height="${barH.toFixed(2)}" rx="3" fill="url(#trend-seal-grad)" tabindex="0" role="button" aria-label="${day.date} 支出 ${yuan(day.spending_cents)} 元"><title>${day.date} 支出 ¥${yuan(day.spending_cents)}</title></rect>`;
  }).join("");
  const lastDay = days.length;
  const labels = days.filter((day) => day.day === 1 || (day.day % 5 === 0 && lastDay - day.day >= 3) || day.day === lastDay).map((day) => {
    const index = day.day - 1;
    const x = left + index * (barW + gap) + barW / 2;
    return `<text x="${x.toFixed(1)}" y="${height - 8}" text-anchor="middle" font-size="10.5" fill="#6f6256">${day.day}日</text>`;
  }).join("");
  const peakLabel = `<text x="${width - right}" y="14" text-anchor="end" font-size="11" fill="#6f6256">单日最高 ¥${yuan(maxCents, true)}</text>`;
  return `<svg class="trend-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="每日支出趋势"><defs><linearGradient id="trend-seal-grad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#b9413a" /><stop offset="100%" stop-color="#9c2f2f" /></linearGradient></defs>${peakLabel}${gridLines}${bars}${labels}</svg>`;
}

function setHomeTab(tab) {
  const next = tab === "ledger" ? "ledger" : "overview";
  state.homeTab = next;
  const overviewTab = $("tab-overview");
  const ledgerTab = $("tab-ledger");
  const overviewPanel = $("overview-panel");
  const ledgerPanel = $("ledger-panel");
  if (overviewTab) overviewTab.setAttribute("aria-selected", next === "overview" ? "true" : "false");
  if (ledgerTab) ledgerTab.setAttribute("aria-selected", next === "ledger" ? "true" : "false");
  if (overviewPanel) overviewPanel.hidden = next !== "overview";
  if (ledgerPanel) ledgerPanel.hidden = next !== "ledger";
}

function wireHomeTabs() {
  const overviewTab = $("tab-overview");
  const ledgerTab = $("tab-ledger");
  if (overviewTab) overviewTab.addEventListener("click", () => setHomeTab("overview"));
  if (ledgerTab) ledgerTab.addEventListener("click", () => setHomeTab("ledger"));
  setHomeTab(state.homeTab);
}

let miniCalMonths = [];
let miniCalMonth = "";
let miniCalRangeKey = "";
const miniCalSummaryCache = new Map();

function monthsInRange(start, end) {
  if (!start || !end || start > end) return [];
  const list = [];
  let current = start.slice(0, 7);
  const last = end.slice(0, 7);
  while (current <= last && list.length < 120) {
    list.push(current);
    current = shiftMonth(current, 1);
  }
  return list;
}

function syncDateStrip() {
  const monthNode = $("date-strip-month");
  const prevBtn = $("mini-cal-prev");
  const nextBtn = $("mini-cal-next");
  const shown = miniCalMonth || state.month;
  if (monthNode) monthNode.textContent = monthLabel(shown);
  const multi = miniCalMonths.length > 1;
  const idx = miniCalMonths.indexOf(shown);
  if (prevBtn) {
    prevBtn.hidden = !multi;
    prevBtn.disabled = !multi || idx <= 0;
  }
  if (nextBtn) {
    nextBtn.hidden = !multi;
    nextBtn.disabled = !multi || idx === -1 || idx >= miniCalMonths.length - 1;
  }
}

async function fetchMiniCalSummary(month) {
  if (!month) return null;
  if (state.summary && state.summary.month === month) {
    miniCalSummaryCache.set(month, state.summary);
    return state.summary;
  }
  if (miniCalSummaryCache.has(month)) return miniCalSummaryCache.get(month);
  try {
    const response = await fetch(`/api/summary?month=${month}`);
    if (!response.ok) return null;
    const data = await response.json();
    miniCalSummaryCache.set(month, data);
    return data;
  } catch (_err) {
    return null;
  }
}

async function syncMiniCalendarRange(start, end) {
  const months = monthsInRange(start, end);
  const key = `${start}|${end}`;
  const rangeChanged = key !== miniCalRangeKey;
  miniCalRangeKey = key;
  miniCalMonths = months;
  if (!months.length) {
    miniCalMonth = state.month || "";
  } else if (rangeChanged || !months.includes(miniCalMonth)) {
    miniCalMonth = months[0];
  }
  syncDateStrip();
  if (!miniCalMonth) return;
  const summary = await fetchMiniCalSummary(miniCalMonth);
  if (summary) renderMiniCalendar(summary);
}

async function shiftMiniCalendar(delta) {
  const idx = miniCalMonths.indexOf(miniCalMonth);
  const nextIdx = idx + delta;
  if (idx === -1 || nextIdx < 0 || nextIdx >= miniCalMonths.length) return;
  miniCalMonth = miniCalMonths[nextIdx];
  syncDateStrip();
  const summary = await fetchMiniCalSummary(miniCalMonth);
  if (summary) renderMiniCalendar(summary);
}

function renderMiniCalendar(summary) {
  const calendar = $("mini-calendar");
  if (!calendar || !summary) return;
  calendar.replaceChildren();
  ["日", "一", "二", "三", "四", "五", "六"].forEach((label) => {
    const cell = document.createElement("div");
    cell.className = "weekday";
    cell.textContent = label;
    calendar.append(cell);
  });
  const [year, month] = summary.month.split("-").map(Number);
  const lead = new Date(year, month - 1, 1).getDay();
  for (let i = 0; i < lead; i += 1) {
    const pad = document.createElement("div");
    pad.className = "day-pad";
    calendar.append(pad);
  }
  const today = new Date();
  const todayKey = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  const maxSpend = Math.max(0, ...summary.days.map((d) => d.spending_cents || 0));
  summary.days.forEach((day) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "day";
    if (day.count) button.classList.add("has-tx");
    if (day.date === todayKey) button.classList.add("is-today");
    const spend = day.spending_cents || 0;
    if (spend > 0 && maxSpend > 0) {
      const ratio = spend / maxSpend;
      if (ratio >= 0.6) button.classList.add("spend-high");
      else if (ratio >= 0.25) button.classList.add("spend-mid");
      else button.classList.add("spend-low");
    }
    let ariaLabel = day.date;
    if (spend > 0) ariaLabel += `，支出 ${yuan(spend)} 元`;
    button.setAttribute("aria-label", ariaLabel);
    const num = document.createElement("span");
    num.className = "num";
    num.textContent = String(day.day);
    button.append(num);
    if (spend > 0) {
      const amount = document.createElement("span");
      amount.className = "mini-spend";
      if (spend >= 100000) {
        amount.textContent = `¥${(spend / 100000).toFixed(1)}k`;
      } else if (spend % 100 === 0) {
        amount.textContent = `¥${Math.floor(spend / 100)}`;
      } else {
        amount.textContent = `¥${yuan(spend)}`;
      }
      button.append(amount);
    }
    button.addEventListener("click", () => {
      openDayDialog(day.date);
    });
    calendar.append(button);
  });
}

let dayDialogDate = null;
let dayDialogDirty = false;
let dayDialogReturnFocus = null;

function daySpendingFromSummary(date) {
  const month = (date || "").slice(0, 7);
  const cached = miniCalSummaryCache.get(month) || (state.summary && state.summary.month === month ? state.summary : null);
  if (!cached || !Array.isArray(cached.days)) return 0;
  const match = cached.days.find((item) => item.date === date);
  return match ? (match.spending_cents || 0) : 0;
}

async function loadDayDialog(date) {
  const title = $("day-dialog-title");
  const meta = $("day-dialog-meta");
  const notice = $("day-dialog-notice");
  const body = $("day-dialog-body");
  if (!title || !meta || !body) return;
  title.textContent = date;
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
  const month = (date || "").slice(0, 7);
  if (month && !miniCalSummaryCache.has(month) && !(state.summary && state.summary.month === month)) {
    await fetchMiniCalSummary(month);
  }
  const spend = daySpendingFromSummary(date);
  meta.textContent = `当天支出合计 ${yuan(spend, true)} 元（净支出，已扣确认退款，与日历格子口径一致；列表显示原始金额并标注退款）`;
  body.innerHTML = `<p class="empty">正在加载当天账单…</p>`;
  try {
    const response = await fetch(`/api/transactions?start=${date}&end=${date}&direction=all`);
    if (!response.ok) {
      body.textContent = await readError(response);
      return;
    }
    const data = await response.json();
    if (data.transactions.some((tx) => tx.direction === "out")) await loadLedgerSubcategories();
    if (!data.transactions.length) {
      body.innerHTML = `<p class="empty">这一天没有导入的账单。</p>`;
      return;
    }
    body.replaceChildren(transactionList(data.transactions, { showDate: false, detailModal: true, inDayDialog: true }));
  } catch (_err) {
    body.textContent = "加载当天账单失败，请确认本机服务还在运行。";
  }
}

async function openDayDialog(date) {
  const dialog = $("day-dialog");
  if (!dialog) return;
  dayDialogReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  dayDialogDate = date;
  dayDialogDirty = false;
  if (typeof dialog.showModal === "function") {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute("open", "");
  }
  if (!document.body.classList.contains("using-keyboard") && document.activeElement && typeof document.activeElement.blur === "function") {
    document.activeElement.blur();
  }
  document.body.classList.add("dialog-open");
  await loadDayDialog(date);
}

function wireDayDialog() {
  const dialog = $("day-dialog");
  const closeBtn = $("day-dialog-close");
  if (!dialog) return;
  if (closeBtn) closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    document.body.classList.remove("dialog-open");
    const shouldRefresh = dayDialogDirty;
    const returnEl = dayDialogReturnFocus;
    dayDialogDirty = false;
    dayDialogDate = null;
    dayDialogReturnFocus = null;
    if (returnEl && returnEl.isConnected) {
      returnEl.focus({ preventScroll: true });
    }
    if (shouldRefresh) loadFilteredTransactions();
  });
}

function wireFocusMode() {
  window.addEventListener("keydown", (event) => {
    if (event.key === "Tab" || event.key.startsWith("Arrow")) {
      document.body.classList.add("using-keyboard");
    }
  }, true);
  window.addEventListener("pointerdown", () => {
    document.body.classList.remove("using-keyboard");
  }, true);
}

function wireDateStrip() {
  const prevBtn = $("mini-cal-prev");
  const nextBtn = $("mini-cal-next");
  if (prevBtn) prevBtn.addEventListener("click", () => shiftMiniCalendar(-1));
  if (nextBtn) nextBtn.addEventListener("click", () => shiftMiniCalendar(1));
  wireFocusMode();
  wireDayDialog();
  wireTxDetailDialog();
}

let txDetailState = null;

function shortDateTitle(dateStr) {
  const parts = String(dateStr || "").split("-").map(Number);
  if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) return dateStr || "";
  const [y, m, d] = parts;
  const weekdays = ["日", "一", "二", "三", "四", "五", "六"];
  const wd = weekdays[new Date(y, m - 1, d).getDay()] || "";
  return `${m}月${d}日 周${wd}`;
}

function dateGroupCards(items, options) {
  const wrap = document.createElement("div");
  wrap.className = "day-group-list";
  const order = [];
  const map = new Map();
  items.forEach((tx) => {
    const dateKey = (tx.transacted_at || "").slice(0, 10) || "未知日期";
    if (!map.has(dateKey)) {
      order.push(dateKey);
      map.set(dateKey, []);
    }
    map.get(dateKey).push(tx);
  });
  order.forEach((dateKey) => {
    const groupItems = map.get(dateKey);
    const daySpend = groupItems
      .filter((tx) => tx.direction === "out" && tx.counts_as_spending)
      .reduce((sum, tx) => sum + Math.max(0, Number(tx.net_cents ?? (tx.amount_cents - (tx.refund_offset_cents || 0)))), 0);
    const dayIncome = groupItems
      .filter((tx) => tx.direction === "in" && !(tx.refund_status === "confirmed" || tx.refund_status === "partial"))
      .reduce((sum, tx) => sum + Number(tx.amount_cents || 0), 0);
    const card = document.createElement("section");
    card.className = "day-group-card";
    const head = document.createElement("div");
    head.className = "day-group-head";
    const title = document.createElement("strong");
    title.textContent = shortDateTitle(dateKey);
    const stats = document.createElement("span");
    stats.className = "day-group-stats";
    const isCategoryFiltered = Boolean(
      (state.filter.direction === "out" && state.filter.expenseCategory)
      || (state.filter.direction === "in" && state.filter.incomeBucket)
    );
    const statParts = [];
    if (state.filter.direction === "in") {
      statParts.push(`收入 ¥${yuan(dayIncome, true)}`);
    } else if (state.filter.direction === "out") {
      statParts.push(`净支 ¥${yuan(daySpend, true)}`);
    } else {
      statParts.push(`净支 ¥${yuan(daySpend, true)}`);
      if (dayIncome > 0) statParts.push(`收 ¥${yuan(dayIncome, true)}`);
    }
    stats.textContent = statParts.join(" · ") + (isCategoryFiltered ? "（仅当前筛选）" : "");
    head.append(title, stats);
    card.append(head, transactionList(groupItems, { ...options, showDate: false, detailModal: true }));
    wrap.append(card);
  });
  return wrap;
}

function detailKvRow(label, value, monospaced = false) {
  const row = document.createElement("div");
  row.className = "detail-kv-row";
  const k = document.createElement("span");
  k.className = "detail-kv-label";
  k.textContent = label;
  const v = document.createElement("span");
  v.className = monospaced ? "detail-kv-val is-mono" : "detail-kv-val";
  v.textContent = value;
  row.append(k, v);
  return row;
}

function renderTxDetailBody(tx, options) {
  const body = $("tx-detail-body");
  const title = $("tx-detail-title");
  const meta = $("tx-detail-meta");
  if (!body) return;
  if (title) title.textContent = "账单详情";
  if (meta) meta.textContent = `${tx.platform_label || ""} · ${tx.transacted_at || ""}`;
  body.replaceChildren();

  const detailOpts = {
    inDetailDialog: true,
    inDayDialog: Boolean(options && options.inDayDialog),
    inOrders: Boolean(options && options.inOrders) || location.pathname === "/orders",
    orderNet: Boolean(options && options.orderNet),
  };

  // 1. Header summary card
  const hero = document.createElement("section");
  hero.className = "detail-hero";
  const merchant = document.createElement("div");
  merchant.className = "detail-merchant";
  merchant.textContent = tx.merchant || "（无对方）";
  const amt = document.createElement("div");
  amt.className = `detail-amount ${tx.direction === "in" ? "in" : "out"}`;
  const sign = tx.direction === "in" ? "+" : tx.direction === "out" ? "-" : "";
  const orderNet = Boolean(options && options.orderNet);
  if (orderNet && tx.direction === "out" && tx.refund_offset_cents > 0) {
    const net = Math.max(0, Number(tx.net_cents ?? (tx.amount_cents - tx.refund_offset_cents)));
    amt.textContent = `¥${yuan(net, true)}`;
    const original = document.createElement("span");
    original.className = "money-original";
    original.textContent = `¥${yuan(tx.amount_cents, true)}`;
    amt.append(original);
    hero.append(merchant, amt);
  } else {
    amt.textContent = `${sign}¥${yuan(tx.amount_cents, true)}`;
    hero.append(merchant, amt);
    if (tx.direction === "out" && tx.refund_offset_cents > 0) {
      const net = Math.max(0, Number(tx.net_cents ?? (tx.amount_cents - tx.refund_offset_cents)));
      const sub = document.createElement("p");
      sub.className = "meta detail-refund-sub";
      sub.textContent = `已确认退款抵消 ¥${yuan(tx.refund_offset_cents, true)}，净支出 ¥${yuan(net, true)}`;
      hero.append(sub);
    }
  }
  body.append(hero);

  // 2. Quick review banner (refund pending / suggested category / suggested income)
  if (tx.refund_pending) {
    const banner = document.createElement("section");
    banner.className = "detail-review-banner is-refund";
    const info = document.createElement("div");
    info.innerHTML = `<span class="detail-review-kicker">待审核 · 退款</span><div class="detail-review-text">这笔账单有关联的待确认退款</div>`;
    const link = document.createElement("a");
    link.className = "detail-review-btn";
    const month = (tx.transacted_at || "").slice(0, 7) || state.month;
    link.href = `/review?month=${month}&queue=refund&tx=${tx.id}`;
    link.textContent = "去处理退款 ›";
    banner.append(info, link);
    body.append(banner);
  } else if (tx.direction === "out" && tx.counts_as_spending && tx.category_origin === "suggested" && tx.category) {
    const banner = document.createElement("section");
    banner.className = "detail-review-banner";
    const info = document.createElement("div");
    const suggestedText = `${tx.category} / ${tx.subcategory || "其他"}`;
    info.innerHTML = `<span class="detail-review-kicker">待审核确认</span><div class="detail-review-text">建议归为「${esc(suggestedText)}」</div>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "detail-review-btn";
    btn.textContent = "采用并确认";
    btn.addEventListener("click", () => saveRowCategory("/api/review/category", {
      tx_id: tx.id,
      category: tx.category,
      subcategory: tx.subcategory || "其他",
      remember: true,
    }, banner, detailOpts));
    banner.append(info, btn);
    body.append(banner);
  } else if (tx.direction === "in" && tx.income_bucket_origin !== "confirmed" && tx.income_bucket) {
    const banner = document.createElement("section");
    banner.className = "detail-review-banner";
    const info = document.createElement("div");
    info.innerHTML = `<span class="detail-review-kicker">待审核确认</span><div class="detail-review-text">建议归为「${esc(tx.income_bucket)}」</div>`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "detail-review-btn";
    btn.textContent = "采用并确认";
    btn.addEventListener("click", () => saveRowCategory("/api/review/income", {
      tx_id: tx.id,
      bucket: tx.income_bucket,
      whitelist: false,
    }, banner, detailOpts));
    banner.append(info, btn);
    body.append(banner);
  }

  // 3. Edit category & note card
  if (tx.direction === "out" || tx.direction === "in") {
    const editCard = document.createElement("section");
    editCard.className = "detail-card";
    const h = document.createElement("h3");
    h.className = "detail-card-title";
    h.textContent = tx.direction === "out" ? "分类与备注" : "收入分类与备注";
    editCard.append(h);
    const catLabel = document.createElement("p");
    catLabel.className = "detail-field-label";
    catLabel.textContent = tx.direction === "out" ? "支出分类" : "收入分类（点选即确认）";
    editCard.append(catLabel);
    editCard.append(tx.direction === "in" ? rowIncomeEditor(tx, detailOpts) : rowExpenseEditor(tx, detailOpts));
    const hr = document.createElement("div");
    hr.className = "detail-divider";
    editCard.append(hr);
    const noteLabel = document.createElement("p");
    noteLabel.className = "detail-field-label";
    noteLabel.textContent = "我的备注";
    editCard.append(noteLabel);
    editCard.append(rowNoteEditor(tx, detailOpts));
    body.append(editCard);
  }

  // 4. Metadata card
  const metaCard = document.createElement("section");
  metaCard.className = "detail-card detail-meta-card";
  metaCard.append(detailKvRow("交易时间", tx.transacted_at || "—", true));
  metaCard.append(detailKvRow("平台", tx.platform_label || "—"));
  metaCard.append(detailKvRow("收支类型", tx.direction_label || "—"));
  let catSummary = "—";
  if (tx.direction === "out") {
    if (tx.counts_as_spending) {
      const suggested = tx.category ? `${tx.category} / ${tx.subcategory || "其他"}` : "";
      if (tx.category_origin === "confirmed" && suggested) {
        catSummary = suggested;
      } else if (suggested) {
        catSummary = `未分类（建议：${suggested}）`;
      } else {
        catSummary = "未分类";
      }
    } else {
      catSummary = tx.platform_category ? `${tx.platform_category}（未计入）` : "未计入";
    }
  } else if (tx.direction === "in") {
    if (tx.income_bucket_origin === "confirmed" && tx.income_bucket) {
      catSummary = tx.income_bucket;
    } else if (tx.income_bucket) {
      catSummary = `待定（建议：${tx.income_bucket}）`;
    } else {
      catSummary = "待定";
    }
  }
  metaCard.append(detailKvRow("当前分类", catSummary));
  if (tx.description) metaCard.append(detailKvRow("商品说明", tx.description));
  if (tx.status) metaCard.append(detailKvRow("交易状态", tx.status));
  if (tx.remark) metaCard.append(detailKvRow("原始备注", tx.remark));
  body.append(metaCard);
}

async function openTxDetailDialog(tx, options) {
  const dialog = $("tx-detail-dialog");
  if (!dialog) return;
  const returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  if (tx.direction === "out") await loadLedgerSubcategories();
  txDetailState = { tx, options: options || {}, returnFocus };
  const notice = $("tx-detail-notice");
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
  renderTxDetailBody(tx, options);
  if (typeof dialog.showModal === "function") {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute("open", "");
  }
  if (!document.body.classList.contains("using-keyboard") && document.activeElement && typeof document.activeElement.blur === "function") {
    document.activeElement.blur();
  }
  document.body.classList.add("dialog-open");
}

async function refreshTxDetailDialog(feedback) {
  if (!txDetailState || !txDetailState.tx) return;
  const { tx, options } = txDetailState;
  const date = (tx.transacted_at || "").slice(0, 10);
  if (date) {
    try {
      const resp = await fetch(`/api/transactions?start=${date}&end=${date}&direction=all`);
      if (resp.ok) {
        const data = await resp.json();
        const updated = (data.transactions || []).find((row) => row.id === tx.id);
        if (updated) {
          txDetailState.tx = updated;
          if (updated.direction === "out") await loadLedgerSubcategories();
          renderTxDetailBody(updated, options);
        }
      }
    } catch (_err) {
      // Keep current rendered view if reload fails.
    }
  }
  const notice = $("tx-detail-notice");
  if (notice && feedback) {
    notice.hidden = false;
    notice.className = "banner ok";
    notice.textContent = feedback;
  }
}

function wireTxDetailDialog() {
  const dialog = $("tx-detail-dialog");
  const closeBtn = $("tx-detail-close");
  if (!dialog) return;
  if (closeBtn) closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    const dayDlg = $("day-dialog");
    if (!dayDlg || !dayDlg.open) {
      document.body.classList.remove("dialog-open");
    }
    const prevState = txDetailState;
    txDetailState = null;
    if (prevState) {
      let target = prevState.returnFocus;
      if ((!target || !target.isConnected) && prevState.tx && prevState.tx.id != null) {
        const scope = (dayDlg && dayDlg.open)
          ? dayDlg
          : (location.pathname === "/orders" ? $("orders-list") : $("filter-list"));
        if (scope) target = scope.querySelector(`[data-tx-id="${prevState.tx.id}"]`);
      }
      if (target && target.isConnected) {
        target.focus({ preventScroll: true });
      }
    }
  });
}

async function selectDay(date) {
  await openDayDialog(date);
}

function transactionList(items, options) {
  const list = document.createElement("ul");
  list.className = "tx-list";
  items.forEach((tx) => list.append(transactionItem(tx, options)));
  return list;
}

function transactionItem(tx, options) {
  const showDate = Boolean(options && options.showDate);
  const detailModal = Boolean(options && options.detailModal);
  const li = document.createElement("li");
  if (detailModal) {
    li.className = "tx tx-readonly";
    li.dataset.txId = String(tx.id);
    li.tabIndex = 0;
    li.setAttribute("role", "button");
    const open = () => openTxDetailDialog(tx, options);
    li.addEventListener("click", open);
    li.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
  } else {
    li.className = showDate ? "tx tx-dated" : "tx";
  }
  const time = document.createElement("time");
  if (showDate && tx.transacted_at) {
    time.textContent = `${tx.transacted_at.slice(5, 10)} ${tx.time}`;
  } else {
    time.textContent = tx.time;
  }
  const body = document.createElement("div");
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = tx.merchant || "（无对方）";
  const desc = document.createElement("div");
  desc.className = "desc";
  desc.textContent = tx.description || "";
  const tags = document.createElement("div");
  tags.className = "tags";
  if (detailModal) tags.append(time);
  tags.append(tag(tx.platform_label));
  if (!detailModal) tags.append(tag(tx.direction_label));
  if (tx.counts_as_spending) {
    tags.append(tag(tx.category ? `${tx.category} / ${tx.subcategory || "其他"}` : "未分类"));
    if (tx.category_origin === "suggested") tags.append(tag("建议"));
  } else if (tx.platform_category && tx.direction === "out") {
    tags.append(tag(`账单分类：${tx.platform_category}`));
  }
  if (tx.income_category && tx.direction === "in") {
    // Income list under the category filter: show the category it is counted in.
    if (tx.income_bucket_origin === "confirmed") {
      tags.append(tag(tx.income_category));
    } else {
      tags.append(tag(tx.income_bucket ? `待定 · 建议：${tx.income_bucket}` : "待定"));
    }
  } else if (tx.income_bucket && tx.direction !== "out") {
    const prefix = tx.income_bucket_origin === "confirmed" ? "" : "建议：";
    tags.append(tag(`${prefix}${tx.income_bucket}`));
  }
  let pendingRefund = null;
  const isOffsetRefund = tx.direction === "in" && (tx.refund_status === "confirmed" || tx.refund_status === "partial");
  if (tx.cross_platform) tags.append(tag("可能与另一平台重复", "flag"));
  if (isOffsetRefund) tags.append(tag("退款 / 已冲减", "refund"));
  else if (tx.refund_status === "partial") tags.append(tag(`已确认部分退款 ${yuan(tx.refund_offset_cents)}`, "refund"));
  else if (tx.refund_pending) {
    if (detailModal) tags.append(tag("退款待确认", "refund"));
    else pendingRefund = refundReviewLink(tx);
  }
  if (!tx.counts_as_spending && tx.direction === "out") tags.append(tag("未计入"));
  body.append(who);
  if (tx.description && tx.description !== tx.merchant) body.append(desc);
  if (tx.user_note) {
    const noteLine = document.createElement("div");
    noteLine.className = "row-note-text";
    noteLine.textContent = `备注：${tx.user_note}`;
    body.append(noteLine);
  }
  const tagsRow = document.createElement("div");
  tagsRow.className = "tags-row";
  tagsRow.append(tags);
  body.append(tagsRow);
  const rowActions = document.createElement("div");
  rowActions.className = "row-actions";
  const money = document.createElement("div");
  money.className = `money ${tx.direction === "in" ? "in" : "out"}`;
  const orderNet = Boolean(options && options.orderNet);
  if (orderNet && tx.direction === "out" && tx.refund_offset_cents > 0) {
    const net = Math.max(0, Number(tx.net_cents ?? (tx.amount_cents - tx.refund_offset_cents)));
    money.textContent = yuan(net);
    const original = document.createElement("span");
    original.className = "money-original";
    original.textContent = yuan(tx.amount_cents);
    money.append(original);
  } else {
    money.textContent = detailModal
      ? `${tx.direction === "in" ? "+" : tx.direction === "out" ? "-" : ""}¥${yuan(tx.amount_cents)}`
      : yuan(tx.amount_cents);
    if (tx.direction === "out" && tx.refund_offset_cents > 0) {
      const isFullRefund = tx.refund_offset_cents >= tx.amount_cents;
      const refundNote = document.createElement("span");
      refundNote.className = "meta money-refund";
      refundNote.textContent = isFullRefund ? "（已退款）" : `（退款 ¥${yuan(tx.refund_offset_cents)}）`;
      money.append(refundNote);
    }
  }
  // 「退款待确认」 stays at the far right of the tag row on non-detail lists.
  if (pendingRefund) rowActions.append(pendingRefund);
  if (rowActions.childElementCount) tagsRow.append(rowActions);
  if (detailModal) {
    const dot = document.createElement("span");
    dot.className = "tx-dot";
    dot.setAttribute("aria-hidden", "true");
    dot.style.background = tx.direction === "in"
      ? "var(--moss)"
      : (COLORS[tx.category || "未分类"] || COLORS["未分类"]);
    const right = document.createElement("div");
    right.className = "tx-right";
    const chev = document.createElement("span");
    chev.className = "tx-chev";
    chev.setAttribute("aria-hidden", "true");
    chev.textContent = "›";
    right.append(money, chev);
    li.append(dot, body, right);
  } else {
    li.append(time, body, money);
  }
  return li;
}

// 账单明细 row editors. They reuse the review endpoints, so the saving rules
// (validation, merchant rules, whitelist) stay the same as on 待审核.
let ledgerSubcategories = null;

async function loadLedgerSubcategories() {
  if (ledgerSubcategories) return;
  try {
    const response = await fetch(`/api/review?month=${state.month}&queue=category`);
    if (response.ok) ledgerSubcategories = (await response.json()).subcategories || [];
  } catch (_err) {
    ledgerSubcategories = null;
  }
}

async function saveRowCategory(url, payload, actions, options) {
  const inDayDialog = Boolean(options && options.inDayDialog);
  const inDetailDialog = Boolean(options && options.inDetailDialog);
  const inOrders = Boolean(options && options.inOrders) || location.pathname === "/orders";
  const controls = [...actions.querySelectorAll("button, select, input")];
  controls.forEach((node) => { node.disabled = true; });
  const notice = $("filter-notice");
  const detailNotice = $("tx-detail-notice");
  let result = {};
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      const message = await readError(response);
      controls.forEach((node) => { node.disabled = false; });
      if (inDetailDialog && detailNotice) {
        detailNotice.hidden = false;
        detailNotice.className = "banner err";
        detailNotice.textContent = message;
      } else if (inDayDialog) {
        window.alert(message);
      } else {
        notice.hidden = false;
        notice.className = "banner err";
        notice.textContent = message;
      }
      return;
    }
    result = await response.json().catch(() => ({}));
  } catch (_err) {
    controls.forEach((node) => { node.disabled = false; });
    const message = "没有连上本机服务，请确认工作台还在运行。";
    if (inDetailDialog && detailNotice) {
      detailNotice.hidden = false;
      detailNotice.className = "banner err";
      detailNotice.textContent = message;
    } else if (inDayDialog) {
      window.alert(message);
    } else {
      notice.hidden = false;
      notice.className = "banner err";
      notice.textContent = message;
    }
    return;
  }
  let feedback = "";
  if (url === "/api/review/category") {
    const merchant = (result && result.remembered_merchant) || "";
    const total = Number((result && result.updated_count) || 1);
    const extra = Math.max(0, total - 1);
    if (payload.remember === false) {
      feedback = "已保存该笔支出分类（仅改本笔，未记住商家）。";
    } else if (merchant && extra > 0) {
      feedback = `已记住「${merchant}」分类，同时确认了另外 ${extra} 笔同商家账单。`;
    } else if (merchant) {
      feedback = `已记住「${merchant}」分类。`;
    } else {
      feedback = "已保存该笔支出分类。";
    }
  } else {
    feedback = "已更新该笔收入分类（仅改单笔，不记住商家）。";
  }
  // A saved expense may add a custom小类, so reload the dropdown options.
  ledgerSubcategories = null;
  miniCalSummaryCache.clear();
  const summary = await refreshChrome();
  if (summary) renderHome(summary);
  if (miniCalMonth && miniCalMonth !== state.month) {
    const miniSummary = await fetchMiniCalSummary(miniCalMonth);
    if (miniSummary) renderMiniCalendar(miniSummary);
    syncDateStrip();
  }
  if (inDetailDialog) {
    if (inDayDialog && dayDialogDate) {
      dayDialogDirty = true;
      await loadDayDialog(dayDialogDate);
    } else if (inOrders) {
      await loadOrders();
    } else {
      await loadFilteredTransactions();
    }
    await refreshTxDetailDialog(feedback);
    return;
  }
  if (inDayDialog && dayDialogDate) {
    dayDialogDirty = true;
    await loadDayDialog(dayDialogDate);
    const dialogNotice = $("day-dialog-notice");
    if (dialogNotice) {
      dialogNotice.hidden = false;
      dialogNotice.className = "banner ok";
      dialogNotice.textContent = feedback;
    }
    return;
  }
  if (inOrders) {
    await loadOrders();
    return;
  }
  await loadFilteredTransactions();
  if (notice) {
    notice.hidden = false;
    notice.className = "banner ok";
    notice.textContent = feedback;
  }
}

function rowNoteEditor(tx, options) {
  const wrap = document.createElement("div");
  wrap.className = "row-note-editor";
  wrap.dataset.rowEdit = "note";
  if (tx.remark) {
    const raw = document.createElement("p");
    raw.className = "fine row-raw-remark";
    raw.textContent = `原始备注：${tx.remark}`;
    wrap.append(raw);
  }
  const actions = document.createElement("div");
  actions.className = "actions row-edit";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "row-note-input";
  input.maxLength = 500;
  input.placeholder = "添加备注（不改原始账单备注）";
  input.setAttribute("aria-label", "账单备注");
  input.value = tx.user_note || "";

  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "保存备注";
  save.addEventListener("click", () => saveRowNote(tx.id, input.value, actions, options));

  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "quiet";
  clear.textContent = "清空";
  clear.disabled = !(tx.user_note || input.value);
  input.addEventListener("input", () => {
    clear.disabled = !(tx.user_note || input.value);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      saveRowNote(tx.id, input.value, actions, options);
    }
  });
  clear.addEventListener("click", () => saveRowNote(tx.id, "", actions, options));

  actions.append(input, save, clear);
  wrap.append(actions);
  return wrap;
}

async function saveRowNote(txId, userNote, actions, options) {
  const inDayDialog = Boolean(options && options.inDayDialog);
  const inDetailDialog = Boolean(options && options.inDetailDialog);
  const inOrders = Boolean(options && options.inOrders) || location.pathname === "/orders";
  const controls = [...actions.querySelectorAll("button, input")];
  controls.forEach((node) => { node.disabled = true; });
  const notice = $("filter-notice");
  const detailNotice = $("tx-detail-notice");
  try {
    const response = await fetch("/api/transactions/note", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tx_id: txId, user_note: userNote }),
    });
    if (!response.ok) {
      const message = await readError(response);
      controls.forEach((node) => { node.disabled = false; });
      if (inDetailDialog && detailNotice) {
        detailNotice.hidden = false;
        detailNotice.className = "banner err";
        detailNotice.textContent = message;
      } else if (inDayDialog) {
        window.alert(message);
      } else {
        notice.hidden = false;
        notice.className = "banner err";
        notice.textContent = message;
      }
      return;
    }
  } catch (_err) {
    controls.forEach((node) => { node.disabled = false; });
    const message = "没有连上本机服务，请确认工作台还在运行。";
    if (inDetailDialog && detailNotice) {
      detailNotice.hidden = false;
      detailNotice.className = "banner err";
      detailNotice.textContent = message;
    } else if (inDayDialog) {
      window.alert(message);
    } else {
      notice.hidden = false;
      notice.className = "banner err";
      notice.textContent = message;
    }
    return;
  }
  if (inDetailDialog) {
    if (inDayDialog && dayDialogDate) {
      dayDialogDirty = true;
      await loadDayDialog(dayDialogDate);
    } else if (inOrders) {
      await loadOrders();
    } else {
      await loadFilteredTransactions();
    }
    await refreshTxDetailDialog(userNote ? "已保存备注。" : "已清空备注。");
    return;
  }
  if (inDayDialog && dayDialogDate) {
    dayDialogDirty = true;
    await loadDayDialog(dayDialogDate);
    return;
  }
  await loadFilteredTransactions();
}

function rowIncomeEditor(tx, options) {
  const actions = document.createElement("div");
  actions.className = "actions row-edit";
  actions.dataset.rowEdit = "income";

  const otherNote = document.createElement("input");
  otherNote.type = "text";
  otherNote.maxLength = 500;
  otherNote.placeholder = "填写其他收入名称/备注（可选）";
  otherNote.setAttribute("aria-label", "其他收入名称或备注");
  otherNote.value = tx.user_note || "";
  const isCurrentOther = tx.income_bucket_origin === "confirmed" && tx.income_bucket === "其他";
  otherNote.hidden = !isCurrentOther;

  const saveOther = document.createElement("button");
  saveOther.type = "button";
  saveOther.textContent = "保存分类";
  saveOther.hidden = !isCurrentOther;

  const submitOther = () => saveRowCategory("/api/review/income", {
    tx_id: tx.id,
    bucket: "其他",
    whitelist: false,
    user_note: otherNote.value,
  }, actions, options);

  saveOther.addEventListener("click", submitOther);
  otherNote.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      submitOther();
    }
  });

  ["人情往来", "退款或AA冲减", "外快", "生活费", "余额宝收入", "内部转账/还款", "其他"].forEach((bucket) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = bucket;
    if (tx.income_bucket_origin === "confirmed" && tx.income_bucket === bucket) {
      button.className = "is-current";
      button.setAttribute("aria-pressed", "true");
    }
    if (bucket === "其他") {
      button.addEventListener("click", () => {
        otherNote.hidden = false;
        saveOther.hidden = false;
        otherNote.focus();
      });
    } else {
      // No whitelist here: a row change only touches this one bill.
      button.addEventListener("click", () => saveRowCategory("/api/review/income", {
        tx_id: tx.id,
        bucket,
        whitelist: false,
      }, actions, options));
    }
    actions.append(button);
  });
  actions.append(otherNote, saveOther);
  return actions;
}

function rowExpenseEditor(tx, options) {
  const actions = document.createElement("div");
  actions.className = "actions row-edit";
  actions.dataset.rowEdit = "expense";
  const major = document.createElement("select");
  major.setAttribute("aria-label", "大类");
  const blankMajor = document.createElement("option");
  blankMajor.value = "";
  blankMajor.textContent = "请选择大类";
  major.append(blankMajor);
  ["衣", "食", "住", "行", "其他"].forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    major.append(option);
  });
  const sub = document.createElement("select");
  sub.setAttribute("aria-label", "小类");
  const custom = document.createElement("input");
  custom.type = "text";
  custom.maxLength = 30;
  custom.placeholder = "自己输入小类，不填则记为其他";
  custom.hidden = true;
  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "保存分类";
  const chosenSubcategory = () => {
    if (sub.value === "其他") {
      const typed = custom.value.trim();
      return typed || "其他";
    }
    return sub.value;
  };
  const syncSaveState = () => {
    save.disabled = !(major.value && sub.value);
    custom.hidden = sub.value !== "其他";
  };
  const fillSubs = () => {
    sub.replaceChildren();
    if (!major.value) {
      const blankSub = document.createElement("option");
      blankSub.value = "";
      blankSub.textContent = "先选大类";
      sub.append(blankSub);
      syncSaveState();
      return;
    }
    const seen = new Set();
    (ledgerSubcategories || []).filter((entry) => entry.major === major.value).forEach((entry) => {
      if (seen.has(entry.name)) return;
      seen.add(entry.name);
      const option = document.createElement("option");
      option.value = entry.name;
      option.textContent = entry.name;
      sub.append(option);
    });
    if (!seen.has("其他")) {
      const option = document.createElement("option");
      option.value = "其他";
      option.textContent = "其他";
      sub.append(option);
    }
    syncSaveState();
  };
  major.addEventListener("change", () => {
    custom.value = "";
    fillSubs();
  });
  sub.addEventListener("change", syncSaveState);
  if (tx.category) major.value = tx.category;
  fillSubs();
  if (tx.subcategory) {
    const known = [...sub.options].some((option) => option.value === tx.subcategory);
    if (known) {
      sub.value = tx.subcategory;
    } else {
      sub.value = "其他";
      custom.value = tx.subcategory;
    }
  }
  syncSaveState();
  const rememberLabel = document.createElement("label");
  rememberLabel.className = "fine";
  const rememberBox = document.createElement("input");
  rememberBox.type = "checkbox";
  rememberBox.checked = true;
  rememberLabel.append(rememberBox, document.createTextNode(" 记住该商家分类"));
  save.addEventListener("click", () => saveRowCategory("/api/review/category", {
    tx_id: tx.id,
    category: major.value,
    subcategory: chosenSubcategory(),
    remember: rememberBox.checked,
  }, actions, options));
  actions.append(major, sub, custom, rememberLabel, save);
  return actions;
}

function tag(text, kind) {
  const span = document.createElement("span");
  span.className = kind ? `tag ${kind}` : "tag";
  span.textContent = text;
  return span;
}

function refundReviewLink(tx) {
  const link = document.createElement("a");
  link.className = "tag refund";
  link.textContent = "退款待确认";
  const month = (tx.transacted_at || "").slice(0, 7) || state.month;
  link.href = `/review?month=${month}&queue=refund&tx=${tx.id}`;
  return link;
}

async function loadReview() {
  const params = new URLSearchParams(location.search);
  const queue = params.get("queue") || "refund";
  const response = await fetch(`/api/review?month=${state.month}&queue=${queue}`);
  if (!response.ok) {
    $("review-list").textContent = await readError(response);
    return;
  }
  const data = await response.json();
  state.review = data;
  $("review-note").textContent = data.note;
  ["refund", "category", "side"].forEach((name) => {
    const link = $(`tab-${name}`);
    link.href = `/review?month=${state.month}&queue=${name}`;
    link.querySelector("span").textContent = String(data.counts[name] ?? 0);
    setCurrent(link, name === queue);
  });
  const host = $("review-list");
  host.replaceChildren();
  if (!data.items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = {
      refund: "这个月没有待确认的退款。",
      category: "这个月的支出都确认过分类了。",
      side: "这个月没有待确认的收入。",
    }[queue];
    host.append(empty);
    return;
  }
  if (queue === "refund") data.items.forEach((item) => host.append(refundCard(item)));
  if (queue === "category") data.items.forEach((item) => host.append(categoryCard(item, data.subcategories)));
  if (queue === "side") data.items.forEach((item) => host.append(incomeCard(item)));
  const focus = params.get("tx");
  if (queue === "refund" && focus) {
    const card = [...host.querySelectorAll(".case")].find((node) => (node.dataset.txIds || "").split(",").includes(focus));
    if (card) {
      card.classList.add("is-focus");
      card.scrollIntoView({ block: "center" });
    }
  }
}

function refundCard(item) {
  const card = document.createElement("article");
  card.className = "case";
  const ids = [];
  if (item.original && item.original.id != null) ids.push(String(item.original.id));
  if (item.refund && item.refund.id != null) ids.push(String(item.refund.id));
  if (item.id != null) ids.push(String(item.id));
  card.dataset.txIds = ids.join(",");
  const title = document.createElement("h4");
  title.textContent = item.method_label;
  card.append(title);
  if (item.original) card.append(miniLine("原支出", item.original));
  else if (item.original_candidates && item.original_candidates.length) {
    item.original_candidates.forEach((row) => card.append(miniLine("原支出", row)));
  } else if (item.kind === "unmatched") {
    const missing = document.createElement("p");
    missing.textContent = "原支出 · 没有找到能对上的付款";
    card.append(missing);
  }
  if (item.original_note) card.append(fineNote(item.original_note, item.original_unclear));
  if (item.refund) card.append(miniLine("退回", item.refund));
  else if (item.refund_returns && item.refund_returns.length) {
    item.refund_returns.forEach((row) => card.append(miniLine("退回", row)));
  } else if (item.kind === "inline") {
    const missing = document.createElement("p");
    missing.textContent = "退回 · 没有找到单独的退回流水";
    card.append(missing);
  }
  if (item.refund_return_note) card.append(fineNote(item.refund_return_note, item.refund_return_unclear));
  if (item.kind === "pair") {
    const remaining = item.original
      ? (item.original.remaining_cents ?? Math.max(0, item.original.amount_cents - (item.original.refund_offset_cents || 0)))
      : 0;
    const isSmallerRefund = Boolean(item.refund && item.original && item.refund.amount_cents < remaining);
    const actions = document.createElement("div");
    actions.className = "actions";
    const full = document.createElement("button");
    full.type = "button";
    full.textContent = "确认全额抵消";
    if (isSmallerRefund) {
      full.disabled = true;
      full.title = "退回金额小于剩余可抵消的支出，请使用部分退款";
    }
    full.addEventListener("click", () => postReview("/api/review/refund", { link_id: item.id, action: "confirm_full" }, actions));
    const amount = document.createElement("input");
    amount.inputMode = "decimal";
    amount.placeholder = "部分金额";
    if (isSmallerRefund) amount.value = yuan(item.refund.amount_cents);
    const partial = document.createElement("button");
    partial.type = "button";
    partial.textContent = "记部分退款";
    partial.addEventListener("click", () => postReview("/api/review/refund", { link_id: item.id, action: "partial", amount: amount.value }, actions));
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "quiet";
    reject.textContent = "不是同一笔";
    reject.addEventListener("click", () => postReview("/api/review/refund", { link_id: item.id, action: "reject" }, actions));
    actions.append(full, amount, partial, reject);
    card.append(actions);
  } else if (item.kind === "unmatched" && item.refund) {
    const actions = document.createElement("div");
    actions.className = "actions";
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "quiet";
    dismiss.textContent = "暂不抵消，移入收入审核";
    dismiss.addEventListener("click", () => postReview("/api/review/refund", { action: "dismiss_unmatched", tx_id: item.refund.id }, actions));
    actions.append(dismiss);
    card.append(actions);
  } else if (item.kind === "inline" && item.original) {
    const stated = item.inline_refund_cents || 0;
    const note = document.createElement("p");
    note.className = "fine";
    note.textContent = item.method === "status_refund"
      ? `账单状态写了退款 ${yuan(stated)} 元。不确认就不会从支出里扣。`
      : `账单「成功退款」${yuan(stated)} 元。不确认就不会从支出里扣。`;
    const actions = document.createElement("div");
    actions.className = "actions";
    const accept = document.createElement("button");
    accept.type = "button";
    accept.textContent = "确认扣掉这笔退款";
    accept.addEventListener("click", () => postReview("/api/review/refund", {
      action: "confirm_inline",
      tx_id: item.original.id,
    }, actions));
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "quiet";
    dismiss.textContent = "不扣，按原支出算";
    dismiss.addEventListener("click", () => postReview("/api/review/refund", {
      action: "dismiss_inline",
      tx_id: item.original.id,
    }, actions));
    actions.append(accept, dismiss);
    card.append(note, actions);
  }
  return card;
}

function categoryCard(item, subs) {
  const card = document.createElement("article");
  card.className = "case";
  card.append(miniLine("支出", {
    transacted_at: item.transacted_at,
    merchant: item.merchant,
    description: item.description,
    amount_cents: item.amount_cents,
  }));
  const hint = document.createElement("p");
  hint.className = "fine";
  const label = item.category ? `${item.category} / ${item.subcategory}` : "未分类";
  hint.textContent = `建议：${label} · 置信 ${Math.round((item.confidence || 0) * 100)}%`;
  card.append(hint);
  const actions = document.createElement("div");
  actions.className = "actions";
  const major = document.createElement("select");
  const blankMajor = document.createElement("option");
  blankMajor.value = "";
  blankMajor.textContent = "请选择大类";
  major.append(blankMajor);
  ["衣", "食", "住", "行", "其他"].forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    major.append(option);
  });
  const sub = document.createElement("select");
  const custom = document.createElement("input");
  custom.type = "text";
  custom.maxLength = 30;
  custom.placeholder = "自己输入小类，不填则记为其他";
  custom.hidden = true;
  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "保存分类";
  const chosenSubcategory = () => {
    if (sub.value === "其他") {
      const typed = custom.value.trim();
      return typed || "其他";
    }
    return sub.value;
  };
  const syncCustom = () => {
    custom.hidden = sub.value !== "其他";
  };
  const syncSaveState = () => {
    save.disabled = !(major.value && sub.value);
    syncCustom();
  };
  const fillSubs = () => {
    sub.replaceChildren();
    if (!major.value) {
      const blankSub = document.createElement("option");
      blankSub.value = "";
      blankSub.textContent = "先选大类";
      sub.append(blankSub);
      syncSaveState();
      return;
    }
    const seen = new Set();
    (subs || []).filter((entry) => entry.major === major.value).forEach((entry) => {
      if (seen.has(entry.name)) return;
      seen.add(entry.name);
      const option = document.createElement("option");
      option.value = entry.name;
      option.textContent = entry.name;
      sub.append(option);
    });
    if (!seen.has("其他")) {
      const option = document.createElement("option");
      option.value = "其他";
      option.textContent = "其他";
      sub.append(option);
    }
    syncSaveState();
  };
  major.addEventListener("change", () => {
    custom.value = "";
    fillSubs();
  });
  sub.addEventListener("change", syncSaveState);
  if (item.category) major.value = item.category;
  fillSubs();
  if (item.subcategory) {
    const known = [...sub.options].some((option) => option.value === item.subcategory);
    if (known) {
      sub.value = item.subcategory;
    } else {
      sub.value = "其他";
      custom.value = item.subcategory;
    }
  }
  syncSaveState();
  save.addEventListener("click", () => postReview("/api/review/category", {
    tx_id: item.id,
    category: major.value,
    subcategory: chosenSubcategory(),
  }, actions));
  actions.append(major, sub, custom, save);
  if (item.category_origin === "suggested") {
    const accept = document.createElement("button");
    accept.type = "button";
    accept.className = "is-suggested";
    accept.textContent = "采用建议";
    accept.addEventListener("click", () => postReview("/api/review/category", {
      tx_id: item.id,
      category: item.category,
      subcategory: item.subcategory,
    }, actions));
    actions.append(accept);
  }
  if (item.user_note) {
    card.append(fineNote(`备注：${item.user_note}`));
  }
  card.append(actions);
  return card;
}

function incomeCard(item) {
  const card = document.createElement("article");
  card.className = "case";
  card.append(miniLine(item.direction_label, {
    transacted_at: item.transacted_at,
    merchant: item.merchant,
    description: item.description,
    amount_cents: item.amount_cents,
  }));
  const hint = document.createElement("p");
  hint.className = "fine";
  hint.textContent = `当前建议：${item.income_bucket || "待定"}`;
  if (item.user_note) {
    card.append(fineNote(`备注：${item.user_note}`));
  }
  const actions = document.createElement("div");
  actions.className = "actions";
  const whitelist = document.createElement("label");
  whitelist.className = "fine";
  const box = document.createElement("input");
  box.type = "checkbox";
  whitelist.append(box, document.createTextNode(" 以后这个对方都按这个记"));

  const otherNote = document.createElement("input");
  otherNote.type = "text";
  otherNote.maxLength = 500;
  otherNote.placeholder = "填写其他收入名称/备注（可选）";
  otherNote.setAttribute("aria-label", "其他收入名称或备注");
  otherNote.value = item.user_note || "";
  otherNote.hidden = true;

  const saveOther = document.createElement("button");
  saveOther.type = "button";
  saveOther.textContent = "保存分类";
  saveOther.hidden = true;

  const submitOther = () => postReview("/api/review/income", {
    tx_id: item.id,
    bucket: "其他",
    whitelist: box.checked,
    user_note: otherNote.value,
  }, actions);

  saveOther.addEventListener("click", submitOther);
  otherNote.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      submitOther();
    }
  });

  ["人情往来", "退款或AA冲减", "外快", "生活费", "余额宝收入", "内部转账/还款", "其他"].forEach((bucket) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = bucket;
    if (item.income_bucket === bucket) button.className = "is-suggested";
    if (bucket === "其他") {
      button.addEventListener("click", () => {
        otherNote.hidden = false;
        saveOther.hidden = false;
        otherNote.focus();
      });
    } else {
      button.addEventListener("click", () => postReview("/api/review/income", {
        tx_id: item.id,
        bucket,
        whitelist: box.checked,
      }, actions));
    }
    actions.append(button);
  });
  actions.append(otherNote, saveOther);
  card.append(hint, actions, whitelist);
  return card;
}

function fineNote(text, unclear) {
  const note = document.createElement("p");
  note.className = unclear ? "fine unclear" : "fine";
  note.textContent = text;
  return note;
}

function miniLine(label, row) {
  const p = document.createElement("p");
  p.textContent = `${label} · ${row.transacted_at || ""} · ${row.merchant || "（无对方）"} · ${row.description || ""} · ${yuan(row.amount_cents)} 元`;
  return p;
}

async function postReview(url, payload, container) {
  const buttons = container ? [...container.querySelectorAll("button")] : [];
  const prevDisabled = buttons.map((btn) => btn.disabled);
  buttons.forEach((btn) => { btn.disabled = true; });
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      $("review-note").textContent = await readError(response);
      buttons.forEach((btn, idx) => { btn.disabled = prevDisabled[idx]; });
      return;
    }
    await refreshChrome();
    await loadReview();
  } catch (_err) {
    $("review-note").textContent = "没有连上本机服务，请确认工作台还在运行。";
    buttons.forEach((btn, idx) => { btn.disabled = prevDisabled[idx]; });
  }
}

async function loadMailList() {
  const host = $("mail-list");
  if (!host) return;
  const response = await fetch("/api/mailbox/pending");
  if (!response.ok) {
    host.textContent = await readError(response);
    return;
  }
  const data = await response.json();
  host.replaceChildren();
  if (!data.items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "没有待导入的邮件附件。";
    host.append(empty);
    return;
  }
  data.items.forEach((item) => {
    const card = document.createElement("article");
    card.className = "case";
    const title = document.createElement("h4");
    title.textContent = item.filename;
    const meta = document.createElement("p");
    meta.className = "fine";
    meta.textContent = `${item.subject || "（无主题）"} · ${item.from_addr || ""}`;
    const actions = document.createElement("div");
    actions.className = "actions";
    const password = document.createElement("input");
    password.type = "password";
    password.placeholder = "解压密码，可空";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "导入这份附件";
    button.addEventListener("click", () => importMail(item.id, password.value, button));
    actions.append(password, button);
    card.append(title, meta, actions);
    host.append(card);
  });
}

async function importMail(id, password, button) {
  const result = $("import-result");
  if (button) {
    button.disabled = true;
    button.textContent = "正在导入…";
  }
  try {
    const response = await fetch("/api/mailbox/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, password }),
    });
    result.hidden = false;
    if (!response.ok) {
      result.className = "banner err";
      result.textContent = await readError(response);
      return;
    }
    const data = await response.json();
    result.className = "banner ok";
    result.textContent = data.message;
    await loadMailList();
    await refreshChrome();
  } catch (_err) {
    result.hidden = false;
    result.className = "banner err";
    result.textContent = "导入没有完成。请确认本机服务还在运行。";
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "导入这份附件";
    }
  }
}

function wireMail() {
  const form = $("mail-form");
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const response = await fetch("/api/mailbox", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        host: $("mail-host").value,
        port: $("mail-port").value,
        security: $("mail-security").value,
        username: $("mail-username").value,
        secret: $("mail-secret").value,
        folder: $("mail-folder").value,
      }),
    });
    const result = $("mail-result");
    result.hidden = false;
    if (!response.ok) {
      result.className = "banner err";
      result.textContent = await readError(response);
      return;
    }
    result.className = "banner ok";
    result.textContent = "已经保存在这台电脑上。";
    $("mail-secret").value = "";
  });
  $("mail-scan").addEventListener("click", async () => {
    const button = $("mail-scan");
    const result = $("mail-result");
    button.disabled = true;
    result.hidden = false;
    result.className = "banner info";
    result.textContent = "正在只读扫描…";
    try {
      const response = await fetch("/api/mailbox/scan", { method: "POST" });
      if (!response.ok) {
        result.className = "banner err";
        result.textContent = await readError(response);
        return;
      }
      const data = await response.json();
      result.className = "banner ok";
      result.textContent = `看到 ${data.seen_messages} 封相关邮件，新附件 ${data.new_attachments} 个。 `;
      const link = document.createElement("a");
      link.href = `/import?month=${state.month}`;
      link.textContent = "前往导入页查看附件";
      result.append(link);
    } catch (_err) {
      result.className = "banner err";
      result.textContent = "扫描没有完成。请确认本机服务还在运行。";
    } finally {
      button.disabled = false;
    }
  });
}

async function loadMailSettings() {
  const response = await fetch("/api/mailbox");
  if (!response.ok) return;
  const data = await response.json();
  $("mail-host").value = data.host || "";
  $("mail-port").value = data.port || 993;
  $("mail-security").value = data.security === "starttls" ? "starttls" : "ssl";
  $("mail-username").value = data.username || "";
  $("mail-folder").value = data.folder || "INBOX";
}

function wireImport() {
  const form = $("import-form");
  const drop = $("drop");
  const fileInput = $("file");
  const result = $("import-result");
  drop.addEventListener("dragover", (event) => {
    event.preventDefault();
    drop.classList.add("hot");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("hot"));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    drop.classList.remove("hot");
    if (event.dataTransfer.files[0]) fileInput.files = event.dataTransfer.files;
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!fileInput.files[0]) {
      result.hidden = false;
      result.className = "banner err";
      result.textContent = "请先选择要导入的文件。";
      return;
    }
    const button = $("import-submit");
    button.disabled = true;
    button.textContent = "正在解析…";
    result.hidden = true;
    const body = new FormData();
    body.append("file", fileInput.files[0]);
    body.append("password", $("password").value || "");
    try {
      const response = await fetch("/api/import", { method: "POST", body });
      if (!response.ok) {
        result.hidden = false;
        result.className = "banner err";
        result.textContent = await readError(response);
        return;
      }
      const data = await response.json();
      const warn = data.inserted_count === 0 && data.duplicate_count > 0;
      result.hidden = false;
      result.className = warn ? "banner warn" : "banner ok";
      result.textContent = "";
      result.append(data.message + " ");
      const month = (data.months && data.months[0]) || state.month;
      const link = document.createElement("a");
      link.href = `/?month=${month}`;
      link.textContent = "回到这个月";
      result.append(link);
      const chromeSummary = await refreshChrome();
      let reviewSummary = chromeSummary;
      if (month !== state.month) {
        try {
          const sumResp = await fetch(`/api/summary?month=${month}`);
          if (sumResp.ok) reviewSummary = await sumResp.json();
        } catch (_err) {
          reviewSummary = null;
        }
      }
      const reviewTotal = reviewSummary && reviewSummary.review ? Number(reviewSummary.review.total || 0) : 0;
      if (reviewTotal > 0) {
        result.append(" · ");
        const reviewLink = document.createElement("a");
        reviewLink.href = `/review?month=${month}&queue=refund`;
        reviewLink.textContent = `去待审核（${reviewTotal}）`;
        result.append(reviewLink);
      }
    } catch (_err) {
      result.hidden = false;
      result.className = "banner err";
      result.textContent = "导入没有完成。请确认本机服务还在运行。";
    } finally {
      button.disabled = false;
      button.textContent = "开始导入";
    }
  });
}

function wireChrome() {
  wireMonthPicker();
  wireExportDialog();
  wireHomeTabs();
  wireDateStrip();
  wireLedgerFilter();
  $("mode-donut").addEventListener("click", () => {
    state.chartMode = "donut";
    $("drill").value = "";
    renderChart();
    if (state.summary) renderTotals(state.summary);
  });
  $("mode-trend").addEventListener("click", () => {
    state.chartMode = "trend";
    renderChart();
    if (state.summary) renderTotals(state.summary);
  });
  $("drill").addEventListener("change", () => {
    state.chartMode = $("drill").value ? "drill" : "donut";
    renderChart();
    if (state.summary) renderTotals(state.summary);
  });
}

async function boot() {
  const params = new URLSearchParams(location.search);
  state.month = params.get("month") || currentMonth();
  showView();
  syncLinks();
  wireChrome();
  wireImport();
  wireMail();
  const summary = await refreshChrome();
  if (location.pathname === "/" && summary) {
    fillDrillOptions(summary);
    renderHome(summary);
  }
  if (location.pathname === "/" && summary) {
    const drill = params.get("drill");
    if (drill && [...$("drill").options].some((option) => option.value === drill)) {
      $("drill").value = drill;
      state.chartMode = "drill";
      renderChart();
      renderTotals(summary);
    }
  }
  if (location.pathname === "/") await loadFilteredTransactions();
  if (location.pathname === "/review") await loadReview();
  if (location.pathname === "/import") await loadMailList();
  if (location.pathname === "/settings") await loadMailSettings();
  if (location.pathname === "/orders") await loadOrders();
}

const WHEEL_ITEM = 40;
let wheelYears = [];
let wheelYearIndex = 0;
let wheelMonthIndex = 0;

function availableMonthSet() {
  const months = (state.summary && state.summary.available_months) || [];
  return new Set(months);
}

function wheelYearsFor(selectedYear) {
  const years = new Set([selectedYear]);
  availableMonthSet().forEach((month) => {
    const year = Number(String(month).slice(0, 4));
    if (Number.isFinite(year)) years.add(year);
  });
  const sorted = [...years].sort((a, b) => a - b);
  const list = [];
  for (let year = sorted[0]; year <= sorted[sorted.length - 1]; year += 1) list.push(year);
  return list;
}

function wheelItem(text, value, hasData, label) {
  const item = document.createElement("div");
  item.className = "month-wheel-item";
  item.setAttribute("role", "option");
  item.dataset.value = String(value);
  const textEl = document.createElement("span");
  textEl.className = "month-wheel-text";
  textEl.textContent = text;
  item.append(textEl);
  if (hasData) {
    item.classList.add("has-data");
    const dot = document.createElement("i");
    dot.className = "month-dot";
    dot.setAttribute("aria-hidden", "true");
    textEl.append(dot);
  }
  item.setAttribute("aria-label", label);
  return item;
}

function wheelSpacers(col) {
  const top = document.createElement("div");
  const bottom = document.createElement("div");
  top.className = bottom.className = "month-wheel-spacer";
  top.setAttribute("aria-hidden", "true");
  bottom.setAttribute("aria-hidden", "true");
  col.append(top);
  return bottom;
}

function renderYearWheel() {
  const col = $("month-wheel-year");
  const have = availableMonthSet();
  col.replaceChildren();
  const bottom = wheelSpacers(col);
  wheelYears.forEach((year) => {
    const hasData = [...have].some((month) => String(month).startsWith(year + "-"));
    col.append(wheelItem(year + "年", year, hasData, year + "年" + (hasData ? "，已有账单" : "")));
  });
  col.append(bottom);
}

function renderMonthWheel() {
  const col = $("month-wheel-month");
  const have = availableMonthSet();
  const year = wheelYears[wheelYearIndex];
  col.replaceChildren();
  const bottom = wheelSpacers(col);
  for (let mon = 1; mon <= 12; mon += 1) {
    const key = year + "-" + String(mon).padStart(2, "0");
    col.append(wheelItem(mon + "月", mon, have.has(key), year + "年" + mon + "月" + (have.has(key) ? "，已有账单" : "")));
  }
  col.append(bottom);
}

function wheelCount(col) {
  return col.querySelectorAll(".month-wheel-item").length;
}

function wheelIndexOf(col) {
  const count = wheelCount(col);
  return Math.max(0, Math.min(count - 1, Math.round(col.scrollTop / WHEEL_ITEM)));
}

// 正在播放的切换动画。动画期间以目标格为准，连续滚动时从目标格接着算，不会因为停在半路而算错
const wheelAnims = new WeakMap();

function wheelBaseIndex(col) {
  const anim = wheelAnims.get(col);
  return anim ? anim.index : wheelIndexOf(col);
}

function stopWheelAnim(col, finish) {
  const anim = wheelAnims.get(col);
  if (!anim) return;
  cancelAnimationFrame(anim.raf);
  wheelAnims.delete(col);
  // finish：直接落到动画的目标格，确认时不会停在两格之间
  if (finish) col.scrollTop = anim.index * WHEEL_ITEM;
  col.style.scrollSnapType = "";
}

// 浏览器自带的 smooth 滚动在只走一格（40px）时太短：WebKit 里几乎是直接跳过去。
// 这里自己按时间滑动，时长随距离略增，一格约 260ms。动画期间暂时关掉吸附，否则中途位置会被吸到格子上。
function animateWheelTo(col, index) {
  const from = col.scrollTop;
  const to = index * WHEEL_ITEM;
  const distance = Math.abs(to - from);
  stopWheelAnim(col);
  if (distance < 0.5) {
    col.scrollTop = to;
    return;
  }
  const duration = Math.min(420, 220 + distance * 1);
  const anim = { index, raf: 0 };
  wheelAnims.set(col, anim);
  col.style.scrollSnapType = "none";
  const t0 = performance.now();
  const step = (now) => {
    if (wheelAnims.get(col) !== anim) return;
    const t = Math.min(1, (now - t0) / duration);
    const eased = 1 - Math.pow(1 - t, 3);
    col.scrollTop = from + (to - from) * eased;
    if (t < 1) {
      anim.raf = requestAnimationFrame(step);
      return;
    }
    col.scrollTop = to;
    wheelAnims.delete(col);
    col.style.scrollSnapType = "";
  };
  anim.raf = requestAnimationFrame(step);
}

function markWheelSelection(col, index) {
  col.querySelectorAll(".month-wheel-item").forEach((item, i) => {
    item.classList.toggle("is-centered", i === index);
    item.setAttribute("aria-selected", i === index ? "true" : "false");
  });
}

function scrollWheelTo(col, index, smooth) {
  if (smooth) animateWheelTo(col, index);
  else {
    stopWheelAnim(col);
    col.scrollTo({ top: index * WHEEL_ITEM, behavior: "auto" });
  }
  markWheelSelection(col, index);
}

function onYearWheelSettled() {
  const col = $("month-wheel-year");
  // 动画中途触发时按动画的目标格算；动画结束后不一定再有滚动事件，所以这里不能直接跳过
  const index = wheelBaseIndex(col);
  markWheelSelection(col, index);
  if (index !== wheelYearIndex) {
    wheelYearIndex = index;
    renderMonthWheel();
    scrollWheelTo($("month-wheel-month"), wheelMonthIndex, false);
  }
}

function onMonthWheelSettled() {
  const col = $("month-wheel-month");
  wheelMonthIndex = wheelBaseIndex(col);
  markWheelSelection(col, wheelMonthIndex);
}

function wireWheelColumn(col, onSettled) {
  let timer = null;
  // 手指或鼠标按下列时，停下正在播放的动画，之后照常跟手滚动
  col.addEventListener("pointerdown", () => stopWheelAnim(col), { passive: true });
  col.addEventListener("scroll", () => {
    markWheelSelection(col, wheelIndexOf(col));
    clearTimeout(timer);
    timer = setTimeout(onSettled, 90);
  }, { passive: true });
  col.addEventListener("scrollend", () => {
    clearTimeout(timer);
    onSettled();
  });
  // 鼠标滚轮 / 触控板：累计一小段后只走一格，避免一格滚轮跳过好几年
  let wheelAccum = 0;
  let wheelLocked = false;
  col.addEventListener("wheel", (event) => {
    if (event.ctrlKey) return;
    event.preventDefault();
    if (wheelLocked) return;
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? col.clientHeight : 1;
    wheelAccum += event.deltaY * unit;
    if (Math.abs(wheelAccum) < 30) return;
    const dir = wheelAccum > 0 ? 1 : -1;
    wheelAccum = 0;
    wheelLocked = true;
    setTimeout(() => { wheelLocked = false; wheelAccum = 0; }, 140);
    const next = wheelBaseIndex(col) + dir;
    scrollWheelTo(col, Math.max(0, Math.min(wheelCount(col) - 1, next)), true);
  }, { passive: false });
  col.addEventListener("click", (event) => {
    const item = event.target.closest(".month-wheel-item");
    if (!item) return;
    const index = [...col.querySelectorAll(".month-wheel-item")].indexOf(item);
    scrollWheelTo(col, index, true);
  });
  col.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const next = wheelBaseIndex(col) + (event.key === "ArrowDown" ? 1 : -1);
    scrollWheelTo(col, Math.max(0, Math.min(wheelCount(col) - 1, next)), true);
  });
}

function openMonthWheel() {
  const dialog = $("month-dialog");
  const selected = state.month || currentMonth();
  const [yearText, monText] = selected.split("-");
  const selectedYear = Number(yearText);
  wheelYears = wheelYearsFor(Number.isFinite(selectedYear) ? selectedYear : new Date().getFullYear());
  wheelYearIndex = Math.max(0, wheelYears.indexOf(selectedYear));
  wheelMonthIndex = Math.max(0, Math.min(11, (Number(monText) || 1) - 1));
  renderYearWheel();
  renderMonthWheel();
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
  document.body.classList.add("dialog-open");
  $("month-button").setAttribute("aria-expanded", "true");
  scrollWheelTo($("month-wheel-year"), wheelYearIndex, false);
  scrollWheelTo($("month-wheel-month"), wheelMonthIndex, false);
}

function confirmMonthWheel() {
  const dialog = $("month-dialog");
  stopWheelAnim($("month-wheel-year"), true);
  stopWheelAnim($("month-wheel-month"), true);
  onYearWheelSettled();
  onMonthWheelSettled();
  const year = wheelYears[wheelYearIndex];
  const key = year + "-" + String(wheelMonthIndex + 1).padStart(2, "0");
  dialog.close();
  if (key === state.month) return;
  const url = new URL(location.href);
  url.searchParams.set("month", key);
  location.href = url.pathname + url.search;
}

function currentFilterBounds() {
  const anchor = state.month || currentMonth();
  if (state.filter.preset === "custom" && state.filter.start && state.filter.end) {
    return { start: state.filter.start, end: state.filter.end };
  }
  return rangeForPreset(state.filter.preset, anchor);
}

function wireExportDialog() {
  const btn = $("export-btn");
  const dialog = $("export-dialog");
  if (!btn || !dialog) return;
  const customBox = $("export-custom-dates");
  const startInput = $("export-start");
  const endInput = $("export-end");
  const errorNode = $("export-error");
  const scopeRadios = [...dialog.querySelectorAll('input[name="export-scope"]')];
  const syncCustomVisibility = () => {
    const picked = scopeRadios.find((r) => r.checked);
    if (customBox) customBox.hidden = !(picked && picked.value === "custom");
  };
  scopeRadios.forEach((radio) => radio.addEventListener("change", syncCustomVisibility));
  const openDialog = () => {
    if (errorNode) {
      errorNode.hidden = true;
      errorNode.textContent = "";
    }
    const monthHint = $("export-month-hint");
    if (monthHint) monthHint.textContent = `（${state.month || currentMonth()}）`;
    const bounds = currentFilterBounds();
    const currentHint = $("export-current-hint");
    if (currentHint) {
      const dirLabel = state.filter.direction === "in" ? "收入" : state.filter.direction === "out" ? "支出" : "全部";
      currentHint.textContent = `（${bounds.start} 至 ${bounds.end}，${dirLabel}）`;
    }
    if (startInput && !startInput.value) startInput.value = bounds.start;
    if (endInput && !endInput.value) endInput.value = bounds.end;
    syncCustomVisibility();
    refreshIcloudSyncStatus();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    document.body.classList.add("dialog-open");
  };
  const syncStatusNode = $("sync-icloud-status");
  const syncBtn = $("sync-icloud-btn");
  const deletedSection = $("deleted-restore-section");
  const deletedTitle = $("deleted-restore-title");
  const deletedList = $("deleted-restore-list");
  const refreshDeletedRestoreList = async () => {
    if (!deletedSection || !deletedList || !deletedTitle) return;
    try {
      const resp = await fetch("/api/transactions/deleted");
      if (!resp.ok) return;
      const data = await resp.json();
      if (!data.count) {
        deletedSection.hidden = true;
        deletedList.innerHTML = "";
        return;
      }
      deletedSection.hidden = false;
      deletedTitle.textContent = `已软删除记录（${data.count} 条，可点右侧恢复）：`;
      deletedList.innerHTML = data.items
        .map(
          (item) => `
          <li class="deleted-restore-item">
            <span>${esc(item.transacted_at.slice(0, 10))} · ${esc(item.merchant || item.description || "（无对方）")} · ¥${yuan(item.amount_cents)}</span>
            <button type="button" class="quiet" data-restore-id="${item.id}">恢复</button>
          </li>`
        )
        .join("");
      deletedList.querySelectorAll("button[data-restore-id]").forEach((btnNode) => {
        btnNode.addEventListener("click", async () => {
          btnNode.disabled = true;
          const txId = Number(btnNode.dataset.restoreId);
          const r = await fetch("/api/transactions/restore", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tx_id: txId }),
          });
          if (r.ok) {
            await refreshDeletedRestoreList();
            await refreshIcloudSyncStatus();
            await renderHome();
          } else {
            btnNode.disabled = false;
          }
        });
      });
    } catch (_err) {
      // ignore
    }
  };
  const refreshIcloudSyncStatus = async () => {
    refreshDeletedRestoreList();
    if (!syncStatusNode) return;
    try {
      const resp = await fetch("/api/sync/icloud/status");
      if (!resp.ok) return;
      const info = await resp.json();
      syncStatusNode.hidden = false;
      syncStatusNode.classList.remove("sync-status-err");
      if (info.last_ok === false && info.last_error) {
        syncStatusNode.classList.add("sync-status-err");
        const modeText = info.last_mode === "manual" ? "手动同步" : "自动同步";
        const prevText =
          info.exists && info.exported_at
            ? `（上次成功：${new Date(info.exported_at).toLocaleString("zh-CN", { hour12: false })}）`
            : "";
        syncStatusNode.textContent = `${modeText}失败：${info.last_error}${prevText}`;
      } else if (info.exists && info.exported_at) {
        const localTime = new Date(info.exported_at).toLocaleString("zh-CN", { hour12: false });
        const modeTag =
          info.last_mode === "auto"
            ? "自动"
            : info.last_mode === "manual"
              ? "手动"
              : info.last_mode === "pull"
                ? "拉取合并"
                : "";
        const prefix = modeTag ? `上次${modeTag}同步` : "上次同步";
        const mergedNote = info.last_merged_count > 0 ? `，已合并 ${info.last_merged_count} 条` : "";
        syncStatusNode.textContent = `${prefix}：${localTime}（共 ${info.transaction_count ?? 0} 条${mergedNote} → iCloud Drive / ${info.folder}）`;
      } else if (info.icloud_available) {
        syncStatusNode.textContent = `自动同步已开启，尚未写入文件（目标：iCloud Drive / ${info.folder} / ${info.filename}）`;
      } else {
        syncStatusNode.textContent = "本机未检测到 iCloud Drive 目录，可点击「下载同步 JSON」手动拷贝。";
      }
    } catch (_err) {
      // ignore status lookup failure
    }
  };
  if (syncBtn) {
    syncBtn.addEventListener("click", async () => {
      syncBtn.disabled = true;
      if (errorNode) {
        errorNode.hidden = true;
        errorNode.textContent = "";
      }
      try {
        const resp = await fetch("/api/sync/icloud", { method: "POST" });
        if (!resp.ok) {
          if (errorNode) {
            errorNode.hidden = false;
            errorNode.textContent = await readError(resp);
          }
          await refreshIcloudSyncStatus();
          return;
        }
        const result = await resp.json();
        if (syncStatusNode) {
          syncStatusNode.hidden = false;
          syncStatusNode.classList.remove("sync-status-err");
          const localTime = new Date(result.exported_at).toLocaleString("zh-CN", { hour12: false });
          syncStatusNode.textContent = `上次手动同步：${localTime}（共 ${result.transaction_count} 条 → iCloud Drive / ${result.folder}）`;
        }
      } catch (_err) {
        if (errorNode) {
          errorNode.hidden = false;
          errorNode.textContent = "同步到 iCloud 失败，请重试。";
        }
      } finally {
        syncBtn.disabled = false;
      }
    });
  }
  btn.addEventListener("click", openDialog);
  $("export-cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    document.body.classList.remove("dialog-open");
  });
  $("export-confirm").addEventListener("click", () => {
    const scope = (scopeRadios.find((r) => r.checked) || {}).value || "month";
    const formatRadio = dialog.querySelector('input[name="export-format"]:checked');
    const format = formatRadio ? formatRadio.value : "markdown";
    let url = "";
    if (scope === "month") {
      url = `/api/export/${format}?month=${state.month}`;
    } else if (scope === "current") {
      const bounds = currentFilterBounds();
      const query = new URLSearchParams({
        start: bounds.start,
        end: bounds.end,
        direction: state.filter.direction,
      });
      if (state.filter.direction === "in" && state.filter.incomeBucket) {
        query.set("income_bucket", state.filter.incomeBucket);
      }
      if (state.filter.direction === "out" && state.filter.expenseCategory) {
        query.set("expense_category", state.filter.expenseCategory);
        if (state.filter.expenseSubcategory) {
          query.set("expense_subcategory", state.filter.expenseSubcategory);
        }
      }
      url = `/api/export/range/${format}?${query.toString()}`;
    } else {
      const start = startInput ? startInput.value : "";
      const end = endInput ? endInput.value : "";
      if (!start || !end) {
        if (errorNode) {
          errorNode.hidden = false;
          errorNode.textContent = "请选择完整的开始和结束日期。";
        }
        return;
      }
      if (start > end) {
        if (errorNode) {
          errorNode.hidden = false;
          errorNode.textContent = "开始日期不能晚于结束日期。";
        }
        return;
      }
      const query = new URLSearchParams({ start, end, direction: "all" });
      url = `/api/export/range/${format}?${query.toString()}`;
    }
    const link = document.createElement("a");
    link.href = url;
    document.body.append(link);
    link.click();
    link.remove();
    dialog.close();
  });
}

function wireMonthPicker() {
  const button = $("month-button");
  const dialog = $("month-dialog");
  if (!button || !dialog) return;
  button.addEventListener("click", openMonthWheel);
  dialog.addEventListener("close", () => {
    document.body.classList.remove("dialog-open");
    button.setAttribute("aria-expanded", "false");
  });
  $("month-cancel").addEventListener("click", () => dialog.close());
  $("month-confirm").addEventListener("click", confirmMonthWheel);
  wireWheelColumn($("month-wheel-year"), onYearWheelSettled);
  wireWheelColumn($("month-wheel-month"), onMonthWheelSettled);
}

async function loadOrders() {
  const params = new URLSearchParams(location.search);
  const category = params.get("category") || "";
  const subcategory = params.get("subcategory") || "";
  const back = $("orders-back");
  if (back) back.href = homeHref(state.month, category);
  const title = $("orders-title");
  const meta = $("orders-meta");
  const host = $("orders-list");
  if (!category || !subcategory) {
    title.textContent = "小类订单";
    meta.textContent = "";
    host.innerHTML = `<p class="empty">没有指定要查看的小类。</p>`;
    return;
  }
  title.textContent = `${category} / ${subcategory}`;
  await loadLedgerSubcategories();
  const query = new URLSearchParams({
    month: state.month,
    category,
    subcategory,
  });
  const response = await fetch(`/api/category-orders?${query.toString()}`);
  if (!response.ok) {
    meta.textContent = "";
    host.textContent = await readError(response);
    return;
  }
  const data = await response.json();
  meta.textContent = data.count
    ? `${data.count} 笔 · 计入 ${yuan(data.spending_cents, true)} 元`
    : "这个小类这个月没有计入的订单";
  if (!data.transactions.length) {
    host.innerHTML = `<p class="empty">没有订单。</p>`;
    return;
  }
  host.replaceChildren(transactionList(data.transactions, {
    showDate: true,
    orderNet: true,
    detailModal: true,
    inOrders: true,
  }));
}


function shiftMonth(ym, delta) {
  const [year, mon] = ym.split("-").map(Number);
  const date = new Date(year, mon - 1 + delta, 1);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

function monthStartEnd(ym) {
  const [year, mon] = ym.split("-").map(Number);
  const lastDay = new Date(year, mon, 0).getDate();
  return {
    start: `${year}-${String(mon).padStart(2, "0")}-01`,
    end: `${year}-${String(mon).padStart(2, "0")}-${String(lastDay).padStart(2, "0")}`,
  };
}

function rangeForPreset(preset, anchorMonth) {
  if (preset === "prev") return monthStartEnd(shiftMonth(anchorMonth, -1));
  if (preset === "last3") {
    return {
      start: monthStartEnd(shiftMonth(anchorMonth, -2)).start,
      end: monthStartEnd(anchorMonth).end,
    };
  }
  return monthStartEnd(anchorMonth);
}

function chooseExpenseCategory(bucket) {
  // Clicking a major selects it. If one of its subcategories is selected,
  // clicking the major goes back to the whole major. Clicking the selected
  // major again keeps it; only 「全部支出分类」 returns to all expenses.
  state.filter.expenseCategory = bucket;
  state.filter.expenseSubcategory = "";
  loadFilteredTransactions();
}

function expenseCard(label, count, cents, on, onClick, dataKey) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "total-card";
  if (dataKey !== undefined) button.dataset.expenseCategory = dataKey;
  if (on) button.classList.add("is-on");
  button.setAttribute("aria-pressed", on ? "true" : "false");
  const name = document.createElement("span");
  name.textContent = `${label} · ${count} 笔`;
  const amount = document.createElement("strong");
  amount.textContent = yuan(cents, true);
  button.append(name, amount);
  button.addEventListener("click", onClick);
  return button;
}

function renderExpenseCategories(data) {
  const panel = $("expense-category-panel");
  if (!panel) return;
  const show = data.direction === "out" && Array.isArray(data.expense_categories);
  panel.hidden = !show;
  if (!show) return;
  const categories = data.expense_categories;
  const subs = Array.isArray(data.expense_subcategories) ? data.expense_subcategories : [];
  const selectedMajor = state.filter.expenseCategory;
  const selectedSub = state.filter.expenseSubcategory;
  const total = $("expense-category-total");
  const sum = categories.reduce((acc, item) => acc + item.cents, 0);
  total.textContent = `支出总额 ${yuan(data.expense_total_cents, true)} 元 · 各大类合计 ${yuan(sum, true)} 元`;

  // First row: 「全部支出分类」, the majors, then 「未分类」. Cards double as filters.
  const cards = $("expense-category-totals");
  cards.replaceChildren();
  const allCount = categories.reduce((acc, item) => acc + item.count, 0);
  cards.append(expenseCard("全部支出分类", allCount, data.expense_total_cents, selectedMajor === "", () => {
    state.filter.expenseCategory = "";
    state.filter.expenseSubcategory = "";
    loadFilteredTransactions();
  }, ""));
  categories.forEach((item) => {
    cards.append(expenseCard(item.key, item.count, item.cents, selectedMajor === item.key, () => chooseExpenseCategory(item.key), item.key));
  });

  // Second row: only after a major other than 「未分类」 is selected.
  const block = $("expense-subcategory-block");
  const showSubs = selectedMajor !== "" && selectedMajor !== "未分类";
  block.hidden = !showSubs;
  if (!showSubs) return;
  const visibleSubs = subs.filter((item) => item.major === selectedMajor);
  const majorItem = categories.find((item) => item.key === selectedMajor);
  const inner = visibleSubs.reduce((acc, item) => acc + item.cents, 0);
  $("expense-subcategory-label").textContent = `「${selectedMajor}」下的小类 · 小类合计 ${yuan(inner, true)} 元 · 该大类 ${yuan(majorItem ? majorItem.cents : 0, true)} 元`;

  const subCards = $("expense-subcategory-totals");
  subCards.replaceChildren();
  if (!visibleSubs.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "当前时间范围这个大类下没有支出。";
    subCards.append(empty);
  }
  visibleSubs.forEach((item) => {
    const on = selectedSub !== "" && selectedMajor === item.major && selectedSub === item.key;
    const card = expenseCard(item.label, item.count, item.cents, on, () => chooseExpenseSubcategory(item.major, item.key));
    card.dataset.expenseSubcategory = item.key;
    subCards.append(card);
  });
}

function chooseExpenseSubcategory(major, subcategory) {
  // Clicking the selected subcategory again keeps it.
  state.filter.expenseCategory = major;
  state.filter.expenseSubcategory = subcategory;
  loadFilteredTransactions();
}

function chooseIncomeBucket(bucket) {
  // Clicking the selected income category again keeps it.
  // Only 「全部收入分类」 returns to all income.
  state.filter.incomeBucket = bucket;
  loadFilteredTransactions();
}

function renderIncomeCategories(data) {
  const panel = $("income-category-panel");
  if (!panel) return;
  const show = data.direction === "in" && Array.isArray(data.income_categories);
  panel.hidden = !show;
  if (!show) return;
  const categories = data.income_categories;
  const total = $("income-category-total");
  const sum = categories.reduce((acc, item) => acc + item.cents, 0);
  total.textContent = `收入总额 ${yuan(data.income_total_cents, true)} 元 · 各类合计 ${yuan(sum, true)} 元`;

  const cards = $("income-category-totals");
  cards.replaceChildren();
  const allCount = categories.reduce((acc, item) => acc + item.count, 0);
  const allCard = document.createElement("button");
  allCard.type = "button";
  allCard.className = "total-card";
  allCard.dataset.incomeBucket = "";
  if (state.filter.incomeBucket === "") allCard.classList.add("is-on");
  allCard.setAttribute("aria-pressed", state.filter.incomeBucket === "" ? "true" : "false");
  const allName = document.createElement("span");
  allName.textContent = `全部收入分类 · ${allCount} 笔`;
  const allAmount = document.createElement("strong");
  allAmount.textContent = yuan(data.income_total_cents, true);
  allCard.append(allName, allAmount);
  allCard.addEventListener("click", () => chooseIncomeBucket(""));
  cards.append(allCard);
  categories.forEach((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "total-card";
    button.dataset.incomeBucket = item.key;
    if (state.filter.incomeBucket === item.key) button.classList.add("is-on");
    button.setAttribute("aria-pressed", state.filter.incomeBucket === item.key ? "true" : "false");
    const name = document.createElement("span");
    name.textContent = `${item.key} · ${item.count} 笔`;
    const amount = document.createElement("strong");
    amount.textContent = yuan(item.cents, true);
    button.append(name, amount);
    button.addEventListener("click", () => chooseIncomeBucket(item.key));
    cards.append(button);
  });
}

function syncFilterControls() {
  const panel = $("ledger-panel");
  if (!panel) return;
  panel.querySelectorAll("[data-range]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.range === state.filter.preset ? "true" : "false");
  });
  panel.querySelectorAll("[data-direction]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.direction === state.filter.direction ? "true" : "false");
  });
  panel.querySelectorAll("[data-income-bucket]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.incomeBucket === state.filter.incomeBucket ? "true" : "false");
  });
  panel.querySelectorAll("[data-expense-category]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.expenseCategory === state.filter.expenseCategory ? "true" : "false");
  });
  const customBox = $("filter-custom-dates");
  if (customBox) customBox.hidden = state.filter.preset !== "custom";
  const startInput = $("filter-start");
  const endInput = $("filter-end");
  if (startInput && state.filter.start) startInput.value = state.filter.start;
  if (endInput && state.filter.end) endInput.value = state.filter.end;
}

function wireLedgerFilter() {
  const panel = $("ledger-panel");
  if (!panel) return;
  panel.querySelectorAll("[data-range]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.range;
      syncDateStrip();
      state.filter.preset = preset;
      if (preset === "custom") {
        if (!state.filter.start || !state.filter.end) {
          const fallback = rangeForPreset("month", state.month || currentMonth());
          state.filter.start = fallback.start;
          state.filter.end = fallback.end;
        }
        syncFilterControls();
      }
      if (state.summary) {
        renderCalendar(state.summary);
        renderMiniCalendar(state.summary);
      }
      loadFilteredTransactions();
    });
  });
  panel.querySelectorAll("[data-direction]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filter.direction = btn.dataset.direction;
      if (state.filter.direction !== "in") state.filter.incomeBucket = "";
      if (state.filter.direction !== "out") {
        state.filter.expenseCategory = "";
        state.filter.expenseSubcategory = "";
      }
      syncFilterControls();
      loadFilteredTransactions();
    });
  });
  const onDateChange = () => {
    syncDateStrip();
    state.filter.preset = "custom";
    state.filter.start = $("filter-start").value;
    state.filter.end = $("filter-end").value;
    syncFilterControls();
    if (state.summary) {
      renderCalendar(state.summary);
      renderMiniCalendar(state.summary);
    }
    loadFilteredTransactions();
  };
  $("filter-start").addEventListener("change", onDateChange);
  $("filter-end").addEventListener("change", onDateChange);
}

async function loadFilteredTransactions() {
  const panel = $("ledger-panel");
  if (!panel) return;
  const notice = $("filter-notice");
  const subtotal = $("filter-subtotal");
  const host = $("filter-list");
  const rangeLabel = $("filter-range-label");
  notice.hidden = true;
  notice.className = "banner warn";
  notice.textContent = "";

  const anchor = state.month || currentMonth();
  let start;
  let end;
  if (state.filter.preset !== "custom") {
    const computed = rangeForPreset(state.filter.preset, anchor);
    state.filter.start = computed.start;
    state.filter.end = computed.end;
  }
  syncFilterControls();

  start = state.filter.start;
  end = state.filter.end;
  if (!start || !end) {
    notice.hidden = false;
    notice.textContent = "请选择完整的开始和结束日期。";
    subtotal.textContent = "";
    host.replaceChildren();
    return;
  }
  if (start > end) {
    const swappedStart = end;
    const swappedEnd = start;
    state.filter.start = swappedStart;
    state.filter.end = swappedEnd;
    start = swappedStart;
    end = swappedEnd;
    syncFilterControls();
    notice.hidden = false;
    notice.textContent = `开始日期晚于结束日期，已自动调整为 ${start} 至 ${end}。`;
  }
  if (rangeLabel) rangeLabel.textContent = `${start} 至 ${end}`;
  await syncMiniCalendarRange(start, end);
  const query = new URLSearchParams({
    start,
    end,
    direction: state.filter.direction,
  });
  if (state.filter.direction === "in" && state.filter.incomeBucket) {
    query.set("income_bucket", state.filter.incomeBucket);
  }
  if (state.filter.direction === "out" && state.filter.expenseCategory) {
    query.set("expense_category", state.filter.expenseCategory);
    if (state.filter.expenseSubcategory) {
      query.set("expense_subcategory", state.filter.expenseSubcategory);
    }
  }
  try {
    const response = await fetch(`/api/transactions?${query.toString()}`);
    if (!response.ok) {
      notice.hidden = false;
      notice.className = "banner err";
      notice.textContent = await readError(response);
      subtotal.textContent = "";
      host.replaceChildren();
      return;
    }
    const data = await response.json();
    if (data.transactions.some((tx) => tx.direction === "out")) await loadLedgerSubcategories();
    renderIncomeCategories(data);
    renderExpenseCategories(data);
    const prefix = `当前筛选小计（原始金额口径，不影响上方总览）：共 ${data.count} 笔`;
    if (data.direction === "in") {
      subtotal.textContent = `${prefix} · 收入合计 ${yuan(data.in_cents, true)} 元`;
    } else if (data.direction === "out") {
      subtotal.textContent = `${prefix} · 支出合计 ${yuan(data.out_cents, true)} 元`;
    } else {
      subtotal.textContent = `${prefix} · 支出 ${yuan(data.out_cents, true)} 元 · 收入 ${yuan(data.in_cents, true)} 元`;
    }
    if (!data.transactions.length) {
      host.innerHTML = `<p class="empty">当前筛选条件下没有账单。</p>`;
      return;
    }
    host.replaceChildren(dateGroupCards(data.transactions, { detailModal: true }));
  } catch (_err) {
    notice.hidden = false;
    notice.className = "banner err";
    notice.textContent = "加载账单明细失败，请确认本机服务还在运行。";
    subtotal.textContent = "";
    host.replaceChildren();
  }
}

boot();
