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
  selectedDate: null,
  chartMode: "donut",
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
  const md = $("export-md");
  const xlsx = $("export-xlsx");
  if (md) md.href = `/api/export/markdown?month=${month}`;
  if (xlsx) xlsx.href = `/api/export/excel?month=${month}`;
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
    ? `支出合计 ${yuan(summary.spending_cents, true)} 元`
    : "";
  renderBanner(summary);
  renderCalendar(summary);
  renderTotals(summary);
  renderChart();
  renderSide(summary);
  renderYuebao(summary);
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
  summary.days.forEach((day) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "day";
    if (day.count) button.classList.add("has-tx");
    if (day.date === state.selectedDate) button.classList.add("is-selected");
    if (day.date === todayKey) button.classList.add("is-today");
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
    button.addEventListener("click", () => selectDay(day.date));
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
    const name = document.createElement("span");
    name.textContent = item.key;
    const amount = document.createElement("strong");
    amount.textContent = yuan(item.cents, true);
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
    return `<li><button type="button" data-slice="${esc(item.key)}"><span><i class="dot" style="background:${color}"></i>${esc(item.key)}</span><span>${yuan(item.cents, true)}</span></button></li>`;
  }).join("");
  return `<div class="chart-layout"><svg viewBox="0 0 240 240" role="img" aria-label="${esc(title)}">${arcs}<text x="120" y="116" text-anchor="middle" font-size="12" fill="#6f6256">${esc(title)}</text><text x="120" y="136" text-anchor="middle" font-size="16" fill="#241c15">${yuan(total, true)}</text></svg><ul class="legend-list">${legend}</ul></div>`;
}

function donutArcs(slices) {
  const total = slices.reduce((sum, item) => sum + item.cents, 0);
  if (slices.length === 1) {
    const color = COLORS[slices[0].key] || SUB_COLORS[0];
    return `<circle data-slice="${esc(slices[0].key)}" cx="120" cy="120" r="78" fill="none" stroke="${color}" stroke-width="28" tabindex="0" role="button" aria-label="${esc(slices[0].key)} ${yuan(slices[0].cents)} 元"><title>${esc(slices[0].key)} ${yuan(slices[0].cents)} 元</title></circle>`;
  }
  let angle = -Math.PI / 2;
  return slices.map((item, index) => {
    const color = COLORS[item.key] || SUB_COLORS[index % SUB_COLORS.length];
    item.color = color;
    const span = (item.cents / total) * Math.PI * 2;
    const next = angle + span;
    const gap = Math.min(0.01, span * 0.25);
    const path = arcPath(120, 120, 78, angle, Math.max(angle + 0.002, next - gap));
    angle = next;
    return `<path data-slice="${esc(item.key)}" d="${path}" fill="none" stroke="${color}" stroke-width="28" stroke-linecap="butt" tabindex="0" role="button" aria-label="${esc(item.key)} ${yuan(item.cents)} 元，查看小类"><title>${esc(item.key)} ${yuan(item.cents)} 元</title></path>`;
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
  const max = Math.max(1, ...days.map((day) => day.spending_cents));
  const width = 640;
  const height = 220;
  const left = 36;
  const bottom = 28;
  const top = 16;
  const innerW = width - left - 8;
  const innerH = height - top - bottom;
  const gap = 3;
  const barW = (innerW - gap * days.length) / days.length;
  const bars = days.map((day, index) => {
    const h = (day.spending_cents / max) * innerH;
    const x = left + index * (barW + gap);
    const y = top + innerH - h;
    const selected = day.date === state.selectedDate;
    return `<rect data-date="${day.date}" x="${x.toFixed(2)}" y="${y.toFixed(2)}" width="${Math.max(barW, 1).toFixed(2)}" height="${Math.max(h, day.spending_cents ? 2 : 0).toFixed(2)}" rx="2" fill="${selected ? "#9c2f2f" : "#2c5f8a"}" tabindex="0" role="button" aria-label="${day.date} 支出 ${yuan(day.spending_cents)} 元"><title>${day.date} 支出 ${yuan(day.spending_cents)} 元</title></rect>`;
  }).join("");
  const labels = days.filter((day) => day.day === 1 || day.day % 5 === 0).map((day) => {
    const index = day.day - 1;
    const x = left + index * (barW + gap) + barW / 2;
    return `<text x="${x.toFixed(1)}" y="${height - 8}" text-anchor="middle" font-size="11" fill="#6f6256">${day.day}</text>`;
  }).join("");
  const empty = summary.spending_cents === 0 ? `<text x="${width / 2}" y="40" text-anchor="middle" font-size="13" fill="#6f6256">这个月还没有支出</text>` : "";
  return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="每日支出趋势">${empty}${bars}${labels}</svg>`;
}

function renderSide(summary) {
  const host = $("side-list");
  host.replaceChildren();
  if (!summary.side_income.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "还没有已确认的外快。收入会先停在待审核里，确认之后才出现在这里。";
    host.append(empty);
    return;
  }
  const list = document.createElement("ul");
  list.className = "side-list";
  summary.side_income.forEach((item) => {
    const li = document.createElement("li");
    li.className = "tx";
    const time = document.createElement("time");
    time.textContent = `${item.date.slice(5)} ${item.time}`;
    const body = document.createElement("div");
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = item.merchant || "（无对方）";
    const desc = document.createElement("div");
    desc.className = "desc";
    desc.textContent = item.description || "";
    body.append(who, desc);
    const money = document.createElement("div");
    money.className = "money in";
    money.textContent = yuan(item.amount_cents);
    li.append(time, body, money);
    list.append(li);
  });
  host.append(list);
}


function renderYuebao(summary) {
  const host = $("yuebao-list");
  if (!host) return;
  host.replaceChildren();
  const rows = summary.yuebao_income || [];
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "这个月还没有余额宝收入。收益会自动确认，不算外快。";
    host.append(empty);
    return;
  }
  const list = document.createElement("ul");
  list.className = "side-list";
  rows.forEach((item) => {
    const li = document.createElement("li");
    li.className = "tx";
    const time = document.createElement("time");
    time.textContent = `${item.date.slice(5)} ${item.time}`;
    const body = document.createElement("div");
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = item.merchant || "（无对方）";
    const desc = document.createElement("div");
    desc.className = "desc";
    desc.textContent = item.description || "";
    body.append(who, desc);
    const money = document.createElement("div");
    money.className = "money in";
    money.textContent = yuan(item.amount_cents);
    li.append(time, body, money);
    list.append(li);
  });
  host.append(list);
}

async function selectDay(date) {
  state.selectedDate = date;
  if (state.summary) renderCalendar(state.summary);
  if (state.chartMode === "trend") renderChart();
  const response = await fetch(`/api/days/${date}`);
  if (!response.ok) {
    $("day-title").textContent = await readError(response);
    $("day-list").replaceChildren();
    return;
  }
  renderDay(await response.json());
}

function renderDay(data) {
  let title = data.date;
  if (data.spending_cents > 0) {
    title += ` · 支出 ${yuan(data.spending_cents)}`;
  }
  if (data.side_income_cents > 0) {
    title += ` · 外快 ${yuan(data.side_income_cents)}`;
  }
  $("day-title").textContent = title;
  const host = $("day-list");
  if (!data.transactions.length) {
    host.innerHTML = `<p class="empty">这一天没有导入的流水。</p>`;
    return;
  }
  const open = data.transactions.filter((tx) => !tx.folded);
  const folded = data.transactions.filter((tx) => tx.folded);
  host.replaceChildren(transactionList(open));
  if (folded.length) {
    const details = document.createElement("details");
    details.className = "folded";
    const summary = document.createElement("summary");
    summary.textContent = `已抵消的退款 ${folded.length} 笔`;
    details.append(summary, transactionList(folded));
    host.append(details);
  }
}

function transactionList(items, options) {
  const list = document.createElement("ul");
  list.className = "tx-list";
  items.forEach((tx) => list.append(transactionItem(tx, options)));
  return list;
}

function transactionItem(tx, options) {
  const showDate = Boolean(options && options.showDate);
  const li = document.createElement("li");
  li.className = showDate ? "tx tx-dated" : "tx";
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
  tags.append(tag(tx.platform_label), tag(tx.direction_label));
  if (tx.counts_as_spending) {
    tags.append(tag(tx.category ? `${tx.category} / ${tx.subcategory || "其他"}` : "未分类"));
    if (tx.category_origin === "suggested") tags.append(tag("建议"));
  } else if (tx.platform_category && tx.direction === "out") {
    tags.append(tag(`账单分类：${tx.platform_category}`));
  }
  if (tx.income_bucket && tx.direction !== "out") {
    const prefix = tx.income_bucket_origin === "confirmed" ? "" : "建议：";
    tags.append(tag(`${prefix}${tx.income_bucket}`));
  }
  if (tx.cross_platform) tags.append(tag("可能与另一平台重复", "flag"));
  if (tx.refund_status === "partial") tags.append(tag(`已确认部分退款 ${yuan(tx.refund_offset_cents)}`, "refund"));
  else if (tx.refund_candidate && tx.refund_status !== "confirmed") tags.append(refundReviewLink(tx));
  if (!tx.counts_as_spending && tx.direction === "out") tags.append(tag("未计入"));
  body.append(who, desc, tags);
  const money = document.createElement("div");
  money.className = `money ${tx.direction === "in" ? "in" : "out"}`;
  const useNet = Boolean(options && options.showNet) && tx.net_cents != null && tx.net_cents !== tx.amount_cents;
  money.textContent = yuan(useNet ? tx.net_cents : tx.amount_cents);
  li.append(time, body, money);
  return li;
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
      side: "这个月没有待确认的收入或中性流水。",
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
  const actions = document.createElement("div");
  actions.className = "actions";
  const whitelist = document.createElement("label");
  whitelist.className = "fine";
  const box = document.createElement("input");
  box.type = "checkbox";
  whitelist.append(box, document.createTextNode(" 以后这个对方都按这个记"));
  ["人情往来", "退款或AA冲减", "外快", "生活费", "余额宝收入", "内部转账/还款"].forEach((bucket) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = bucket;
    if (item.income_bucket === bucket) button.className = "is-suggested";
    button.addEventListener("click", () => postReview("/api/review/income", {
      tx_id: item.id,
      bucket,
      whitelist: box.checked,
    }, actions));
    actions.append(button);
  });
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
      result.textContent = `看到 ${data.seen_messages} 封相关邮件，新附件 ${data.new_attachments} 个。`;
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
      refreshChrome();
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

function showClosedState() {
  $("home-view").hidden = true;
  $("import-view").hidden = true;
  $("review-view").hidden = true;
  $("settings-view").hidden = true;
  const closed = $("closed-view");
  if (closed) closed.hidden = false;
  const actions = document.querySelector(".top-actions");
  if (actions) actions.hidden = true;
}

async function quitWorkbench() {
  const button = $("quit-btn");
  if (!button) return;
  button.disabled = true;
  button.textContent = "正在关闭…";
  try {
    const response = await fetch("/api/shutdown", { method: "POST" });
    if (!response.ok) {
      const detail = await readError(response);
      button.disabled = false;
      button.textContent = "退出工作台";
      const alert = $("home-alert");
      if (alert && !$("home-view").hidden) {
        alert.hidden = false;
        alert.className = "banner err";
        alert.textContent = detail;
      } else {
        window.alert(detail);
      }
      return;
    }
    showClosedState();
    window.close();
  } catch (_err) {
    showClosedState();
  }
}

function wireChrome() {
  const quitBtn = $("quit-btn");
  if (quitBtn) quitBtn.addEventListener("click", quitWorkbench);
  wireMonthPicker();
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
  if (location.pathname === "/review") await loadReview();
  if (location.pathname === "/import") await loadMailList();
  if (location.pathname === "/settings") await loadMailSettings();
  if (location.pathname === "/orders") await loadOrders();
}

let monthPickerYear = null;

function availableMonthSet() {
  const months = (state.summary && state.summary.available_months) || [];
  return new Set(months);
}

function renderMonthGrid() {
  const grid = $("month-grid");
  const title = $("month-dialog-title");
  if (!grid || monthPickerYear == null) return;
  title.textContent = `${monthPickerYear}年`;
  const have = availableMonthSet();
  grid.replaceChildren();
  for (let mon = 1; mon <= 12; mon += 1) {
    const key = `${monthPickerYear}-${String(mon).padStart(2, "0")}`;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "month-cell";
    if (key === state.month) button.classList.add("is-selected");
    if (have.has(key)) button.classList.add("has-data");
    button.textContent = `${mon}月`;
    if (have.has(key)) {
      const dot = document.createElement("i");
      dot.className = "month-dot";
      dot.setAttribute("aria-hidden", "true");
      button.append(dot);
    }
    button.setAttribute("aria-label", `${monthPickerYear}年${mon}月${have.has(key) ? "，已有账单" : ""}`);
    button.addEventListener("click", () => {
      const url = new URL(location.href);
      url.searchParams.set("month", key);
      location.href = url.pathname + url.search;
    });
    grid.append(button);
  }
}

function wireMonthPicker() {
  const button = $("month-button");
  const dialog = $("month-dialog");
  if (!button || !dialog) return;
  button.addEventListener("click", () => {
    const year = Number((state.month || currentMonth()).slice(0, 4));
    monthPickerYear = Number.isFinite(year) ? year : new Date().getFullYear();
    renderMonthGrid();
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    button.setAttribute("aria-expanded", "true");
  });
  dialog.addEventListener("close", () => {
    button.setAttribute("aria-expanded", "false");
  });
  $("month-prev-year").addEventListener("click", () => {
    monthPickerYear -= 1;
    renderMonthGrid();
  });
  $("month-next-year").addEventListener("click", () => {
    monthPickerYear += 1;
    renderMonthGrid();
  });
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
  host.replaceChildren(transactionList(data.transactions, { showDate: true, showNet: true }));
}


boot();
