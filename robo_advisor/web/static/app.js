"use strict";

/* ---------- State ---------- */

let S = null; // server state, with the plan on screen
const ui = {
  view: "plans",
  step: "research",
  confirmDiscard: false,
  sessionError: "",
  pollFailures: 0,
  pollTimer: null,
  newStop: false,
  saving: null,
  skills: null,
  skillOptions: [],
  skillActive: 0,
  skillsLoading: false,
  skillsTried: false,
  report: null,
};

const $ = (selector, root = document) => root.querySelector(selector);

/* ---------- Formatting ---------- */

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ESCAPES[c]);

const money = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const moneyWhole = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 0,
});
const dateLong = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });
const dateShort = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

const parseDate = (iso) => new Date(`${iso.slice(0, 10)}T00:00:00`);
const fmtDate = (iso) => dateLong.format(parseDate(iso));
const pct = (value, digits = 1) => (value == null ? "n/a" : `${(value * 100).toFixed(digits)}%`);
const signedPct = (value) => {
  if (value == null) return "n/a";
  const text = Math.abs(value * 100).toFixed(1);
  if (text === "0.0") return "0.0%";
  return `${value > 0 ? "+" : "−"}${text}%`;
};
const ratio = (value) => (value == null ? "n/a" : value.toFixed(2));
const signedRatio = (value) => `${value < 0 ? "−" : "+"}${Math.abs(value).toFixed(2)}`;
const shares = (value) => (Number.isInteger(value) ? String(value) : value.toFixed(4).replace(/0+$/, ""));
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const ASSET_CLASSES = ["equity", "bond", "commodity", "real_estate", "alternative"];
const LINES = ["equity", "bond", "commodity", "real_estate", "alternative", "cash"];
const lineOf = (assetClass) => (LINES.includes(assetClass) ? assetClass : "other");
const className = (assetClass) => {
  const text = String(assetClass).replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

const STRATEGIES = {
  mean_variance: "Mean-variance",
  risk_parity: "Risk parity",
  min_cvar: "Minimum CVaR",
};

/* ---------- API ---------- */

async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "The request failed.";
    throw new Error(detail);
  }
  return data;
}

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => {
    element.hidden = true;
  }, 5000);
}

/* ---------- Band ---------- */

function bandStatus() {
  const { schedule, session, job } = S;
  if (job.status === "running") return "Optimizing";
  if (S.agent && S.agent.job.status === "running") return "Claude is working";
  if (session) return "Session open";
  switch (schedule.status) {
    case "never":
      return "No session recorded yet";
    case "overdue":
      return `Overdue by ${plural(-schedule.days_until, "day")}`;
    case "due":
      return "Rebalance due";
    case "due_soon":
      return `Next stop in ${plural(schedule.days_until, "day")}`;
    default:
      return `Next stop ${fmtDate(schedule.next_due)}`;
  }
}

/* ---------- Route line ---------- */

function renderRoute() {
  const map = $("#route-map");
  const { schedule, history, session } = S;
  const today = new Date();
  today.setHours(0, 0, 0, 0);

  if (!map.dataset.ready) {
    map.innerHTML = `
      <div class="track track--lead" aria-hidden="true"></div>
      <div class="track track--done" aria-hidden="true"></div>
      <div class="track track--ahead" aria-hidden="true"></div>
      <div class="stops" aria-hidden="true"></div>
      <div class="today" aria-hidden="true"><span class="today-label"></span><span class="today-pin"></span></div>`;
    map.dataset.ready = "1";
  }

  const narrow = window.matchMedia("(max-width: 40rem)").matches;
  const shown = history.slice(narrow ? -2 : -5);
  const nextDue = parseDate(schedule.next_due);
  const dayMs = 86400000;

  const start = shown.length
    ? parseDate(shown[0].date)
    : new Date(today.getTime() - schedule.cadence_months * 30 * dayMs);
  const end = new Date(Math.max(nextDue.getTime(), today.getTime()));
  const span = Math.max(end - start, dayMs);
  const at = (date) => Math.min(100, Math.max(0, ((date - start) / span) * 100));

  const todayAt = at(today);
  const nextAt = at(nextDue);
  const done = $(".track--done", map);
  const ahead = $(".track--ahead", map);
  // With no history there is no travelled line yet, only the way to the first stop.
  const travelled = shown.length ? todayAt : 0;
  const reach = Math.max(nextAt, todayAt, travelled);
  done.style.clipPath = `inset(0 ${100 - travelled}% 0 0)`;
  ahead.style.clipPath = `inset(0 ${100 - reach}% 0 ${travelled}%)`;
  $(".track--lead", map).hidden = shown.length === 0;

  const stops = shown.map((entry, index) => {
    const count = entry.placed.length;
    const isLast = index === shown.length - 1;
    const classes = ["stop"];
    if (index === 0) classes.push("stop--first");
    if (isLast && ui.newStop) classes.push("is-new");
    return {
      key: `${entry.date}#${history.length - shown.length + index}`,
      classes,
      left: at(parseDate(entry.date)),
      title: fmtDate(entry.date),
      detail: count ? plural(count, "order") : "No trades",
    };
  });

  const isDue = ["never", "due", "overdue"].includes(schedule.status);
  let nextTitle = fmtDate(schedule.next_due);
  let nextDetail = "Next stop";
  if (schedule.status === "never") {
    nextTitle = "First stop";
    nextDetail = "Today";
  } else if (schedule.status === "overdue" || (schedule.status === "due" && schedule.days_until < 0)) {
    nextDetail = "Was due";
  } else if (schedule.status === "due") {
    nextDetail = "Due today";
  }
  const nextClasses = ["stop", "stop--next"];
  if (isDue) nextClasses.push("is-due");
  if (nextAt > 85) nextClasses.push("stop--last");
  stops.push({ key: "next", classes: nextClasses, left: nextAt, title: nextTitle, detail: nextDetail });

  // Stops are updated in place so an existing station slides instead of jumping.
  const holder = $(".stops", map);
  const existing = new Map([...holder.children].map((element) => [element.dataset.key, element]));
  const elements = stops.map((stop) => {
    let element = existing.get(stop.key);
    if (!element) {
      element = document.createElement("div");
      element.dataset.key = stop.key;
      element.innerHTML = '<span class="stop-dot"></span><span class="stop-label"><strong></strong><span></span></span>';
    }
    existing.delete(stop.key);
    element.className = stop.classes.join(" ");
    element.style.left = `${stop.left}%`;
    $("strong", element).textContent = stop.title;
    $(".stop-label span", element).textContent = stop.detail;
    holder.append(element);
    return element;
  });
  existing.forEach((element) => element.remove());

  // Sessions close together would print their labels over each other: the later one keeps its label.
  const width = map.getBoundingClientRect().width;
  let limit = Infinity;
  for (let i = elements.length - 1; i >= 0; i -= 1) {
    elements[i].classList.remove("is-crowded");
    const label = $(".stop-label", elements[i]);
    const labelWidth = label.getBoundingClientRect().width;
    const centre = (stops[i].left / 100) * width;
    const classes = stops[i].classes;
    let right = centre + labelWidth / 2;
    if (classes.includes("stop--first")) right = centre - 16 + labelWidth;
    if (classes.includes("stop--last")) right = centre + 24;
    const crowded = right + 12 > limit;
    elements[i].classList.toggle("is-crowded", crowded);
    if (!crowded) limit = right - labelWidth;
  }

  const todayMark = $(".today", map);
  todayMark.style.left = `${todayAt}%`;
  todayMark.classList.toggle("is-edge-right", todayAt > 88);
  todayMark.classList.toggle("is-edge-left", todayAt < 6);
  $(".today-label", map).textContent = session
    ? `Today, session open`
    : `Today, ${dateShort.format(today)}`;

  const last = schedule.last ? `Last session ${fmtDate(schedule.last)}. ` : "No session recorded yet. ";
  map.setAttribute("aria-label", `${last}${bandStatus()}.`);
  ui.newStop = false;
}

/* ---------- Allocation ---------- */

function strip(allocation) {
  const entries = Object.entries(allocation).filter(([, weight]) => weight > 0.0005);
  const order = (name) => {
    const index = LINES.indexOf(name);
    return index === -1 ? LINES.length - 1.5 : index;
  };
  entries.sort((a, b) => order(a[0]) - order(b[0]));
  return `<div class="strip">${entries
    .map(([name, weight]) => `<span data-line="${lineOf(name)}" style="flex:0 0 ${(weight * 100).toFixed(2)}%"></span>`)
    .join("")}</div>`;
}

function holdAllocation(result, settings = S.settings) {
  const current = result.allocation.current_by_class;
  const { allocation, allocation_tolerance: tolerance } = settings;
  const names = [...new Set([...Object.keys(current), ...Object.keys(allocation)])].filter(
    (name) => (current[name] || 0) > 0.0005 || name in allocation
  );
  const rows = names
    .map((name) => {
      const goal = allocation[name];
      const range =
        goal == null ? "" : `${pct(Math.max(0, goal - tolerance), 0)} to ${pct(Math.min(1, goal + tolerance), 0)}`;
      return `<tr>
        <th scope="row"><span class="swatch" data-line="${lineOf(name)}"></span>${esc(className(name))}</th>
        <td class="num">${pct(current[name] || 0)}</td>
        <td class="num">${goal == null ? "" : pct(goal, 0)}</td>
        <td class="num muted">${range}</td>
      </tr>`;
    })
    .join("");
  return `<dl class="bands" aria-hidden="true">
      <dt>Now</dt><dd>${strip(current)}</dd>
      <dt>Target</dt><dd>${strip(allocation)}</dd>
    </dl>
    <div class="table-wrap"><table>
      <thead><tr><th scope="col">Asset class</th><th scope="col" class="num">Now</th><th scope="col" class="num">Target</th><th scope="col" class="num">Allowed range</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
}

function sessionAllocation(result) {
  const current = result.allocation.current_by_class;
  const target = result.allocation.target_by_class;
  const names = [...new Set([...Object.keys(current), ...Object.keys(target)])];
  const order = (name) => {
    const index = LINES.indexOf(name);
    return index === -1 ? LINES.length - 1.5 : index;
  };
  names.sort((a, b) => order(a) - order(b));
  const rows = names
    .map((name) => {
      const now = current[name] || 0;
      const after = target[name] || 0;
      return `<tr>
        <th scope="row"><span class="swatch" data-line="${lineOf(name)}"></span>${esc(className(name))}</th>
        <td class="num">${pct(now)}</td>
        <td class="num">${pct(after)}</td>
        <td class="num muted">${signedPct(after - now)}</td>
      </tr>`;
    })
    .join("");
  return `<dl class="bands" aria-hidden="true">
      <dt>Now</dt><dd>${strip(current)}</dd>
      <dt>Target</dt><dd>${strip(target)}</dd>
    </dl>
    <div class="table-wrap"><table>
      <thead><tr><th scope="col">Asset class</th><th scope="col" class="num">Now</th><th scope="col" class="num">Target</th><th scope="col" class="num">Change</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
}

/* ---------- Holdings ---------- */

function holdingsTable() {
  const { holdings, cash } = S.portfolio;
  const rows = holdings
    .map(
      (h) => `<tr>
        <th scope="row">${esc(h.ticker)}</th>
        <td class="num">${esc(shares(h.shares))}</td>
        <td class="num">${money.format(h.cost_basis_per_share)}</td>
        <td class="num">${money.format(h.shares * h.cost_basis_per_share)}</td>
      </tr>`
    )
    .join("");
  const empty = holdings.length
    ? ""
    : `<tr><td colspan="4" class="muted">No holdings yet. Set the cash you have to invest, then run an analysis.</td></tr>`;
  return `<div class="table-wrap"><table>
      <thead><tr><th scope="col">Holding</th><th scope="col" class="num">Shares</th><th scope="col" class="num">Cost per share</th><th scope="col" class="num">Cost basis</th></tr></thead>
      <tbody>${rows}${empty}</tbody>
    </table></div>
    <form class="actions" id="cash-form">
      <label for="cash-input">Cash to invest</label>
      <span class="field-suffix">$ <input type="number" id="cash-input" name="cash" min="0" step="0.01" value="${cash.toFixed(2)}" inputmode="decimal"></span>
      <button class="button button--small" type="submit">Update cash</button>
      <span class="hint">Change this when you deposit or withdraw money.</span>
    </form>`;
}

/* ---------- Rebalance: session ---------- */

function sessionLead(session) {
  const { summary, optimization } = session.result;
  const orders = session.orders;
  if (session.verdict === "none") {
    return `<div class="lead"><div class="lead-text">
      <h1>No recommendation</h1>
      <p>The optimization did not produce a portfolio, so there is nothing to trade.</p>
    </div></div>
    <div class="notice"><strong>Reason.</strong> ${esc(optimization.message)}</div>`;
  }
  if (session.verdict === "hold") {
    const why = summary.rebalance_reasons.length
      ? `${summary.rebalance_reasons.join(" ")} No trade is large enough or worth its cost.`
      : `The invested holdings are ${pct(summary.drift)} from the target mix, below the ${pct(summary.rebalance_threshold, 0)} threshold, and uninvested cash is ${pct(summary.idle_cash_weight)}.`;
    return `<div class="lead"><div class="lead-text">
      <h1>Hold. Nothing is worth trading.</h1>
      <p>${esc(why)}</p>
    </div></div>`;
  }
  const total = orders.reduce((sum, o) => sum + o.value, 0);
  return `<div class="lead">
      <div class="figure">${orders.length}<small>${orders.length === 1 ? "order" : "orders"}</small></div>
      <div class="lead-text"><h1>Rebalance</h1>
      <p>${moneyWhole.format(total)} to trade on a ${moneyWhole.format(summary.portfolio_value)} portfolio, about ${money.format(summary.total_transaction_cost)} in costs.</p></div>
    </div>
    <ul class="reasons">${summary.rebalance_reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
    ${session.plan ? "" : '<p><a href="#orders" data-action="jump-orders">Skip the analysis and go to the orders</a></p>'}`;
}

function ordersTable(session) {
  const orders = [...session.orders].sort(
    (a, b) => (a.action === b.action ? b.value - a.value : a.action === "SELL" ? -1 : 1)
  );
  const largest = Math.max(...orders.map((o) => o.value), 1);
  const rows = orders
    .map((o) => {
      const id = `order-${o.ticker}`;
      const side = o.action === "BUY" ? "Buy" : "Sell";
      return `<tr data-ticker="${esc(o.ticker)}" class="${o.placed ? "is-placed" : ""}">
        <td class="check"><input type="checkbox" id="${esc(id)}" data-field="placed" ${o.placed ? "checked" : ""} aria-label="${side} ${esc(o.ticker)} placed"></td>
        <td class="side">${side}</td>
        <th scope="row" class="ticker"><label for="${esc(id)}">${esc(o.ticker)}</label></th>
        <td class="num"><input type="number" data-field="fill_shares" min="0" step="any" value="${o.fill_shares}" aria-label="${esc(o.ticker)} shares" inputmode="decimal"></td>
        <td class="num"><input type="number" data-field="fill_price" min="0" step="0.01" value="${o.fill_price.toFixed(2)}" aria-label="${esc(o.ticker)} price" inputmode="decimal"></td>
        <td class="num value">${money.format(o.fill_shares * o.fill_price)}</td>
        <td class="size" aria-hidden="true"><span class="size-bar ${o.action === "SELL" ? "size-bar--sell" : ""}" style="width:${Math.max(2, (o.value / largest) * 100).toFixed(1)}%"></span></td>
      </tr>`;
    })
    .join("");
  return `<div class="table-wrap"><table class="orders">
      <thead><tr>
        <th scope="col" class="check"><span class="visually-hidden">Placed</span></th>
        <th scope="col">Side</th><th scope="col">ETF</th>
        <th scope="col" class="num">Shares</th><th scope="col" class="num">Price</th>
        <th scope="col" class="num">Value</th><th scope="col" class="size">Size</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
}

function tally(session) {
  const orders = session.orders;
  const placed = orders.filter((o) => o.placed);
  const problem = ui.sessionError ? `<p class="error-text" role="alert">${esc(ui.sessionError)}</p>` : "";
  if (ui.confirmDiscard) {
    return `<div class="tally" id="tally">
      <p>Discard this session?<span>The order list and what you ticked will be lost. Holdings stay as they are.</span></p>
      <div class="actions">
        <button class="button" data-action="discard-confirm">Discard session</button>
        <button class="button button--quiet" data-action="discard-cancel">Keep it</button>
      </div></div>`;
  }
  if (session.verdict === "none") {
    return `<div class="tally" id="tally">
      <p>Nothing to record<span>Change your limits or ask Claude to build again.</span></p>
      <div class="actions">
        <button class="button button--primary" data-action="discard-confirm">Close this session</button>
      </div></div>`;
  }
  if (!orders.length) {
    return `<div class="tally" id="tally">
      <p>Record this check<span>It becomes a stop on the line with no trades, and the next one is scheduled from today.</span></p>
      <div class="actions">
        <button class="button button--quiet" data-action="discard">Discard</button>
        <button class="button button--primary" data-action="record">Record session</button>
      </div></div>`;
  }
  const left = orders.length - placed.length;
  const part = session.recorded_part ? ` Orders placed earlier were recorded on ${fmtDate(session.recorded_part)}.` : "";
  if (left && placed.length) {
    return `<div class="tally" id="tally">
      <p>${placed.length} of ${orders.length} placed<span>Recording updates your holdings with the ticked orders. Keep the other ${plural(left, "order")} open to place them later, for example once your sales settle, or close the plan and drop them.${esc(part)}</span></p>
      <div class="actions">
        <button class="button button--quiet" data-action="record" data-close="1">Record and close the plan</button>
        <button class="button button--primary" data-action="record" data-keep="1">Record ${plural(placed.length, "order")}, keep ${left} open</button>
      </div>${problem}</div>`;
  }
  const detail = left
    ? `Tick each order once it is filled at your broker. Recording now closes the plan with ${plural(left, "order")} skipped.`
    : "Every order is ticked. Recording updates your holdings file and closes the plan.";
  return `<div class="tally" id="tally">
    <p>${placed.length} of ${orders.length} placed<span>${esc(detail + part)}</span></p>
    <div class="actions">
      <button class="button button--quiet" data-action="discard">Discard</button>
      <button class="button button--primary" data-action="record">Record session</button>
    </div>${problem}</div>`;
}

function portfolioSection(result) {
  const { current, target } = result.weights;
  const details = result.etfs || {};
  const tickers = [...new Set([...Object.keys(current), ...Object.keys(target)])]
    .filter((t) => t !== "_CASH" && ((current[t] || 0) > 0.0005 || (target[t] || 0) > 0.0005))
    .sort((a, b) => (target[b] || 0) - (target[a] || 0));
  const largest = Math.max(...tickers.map((t) => Math.max(current[t] || 0, target[t] || 0)), 0.01);
  const rows = tickers
    .map((t) => {
      const info = details[t] || {};
      const name = info.name && info.name !== t ? info.name : "";
      const fee = info.expense_ratio == null ? "n/a" : pct(info.expense_ratio, 2);
      const line = lineOf(info.asset_class || "other");
      return `<tr>
        <th scope="row"><span class="swatch" data-line="${line}"></span>${esc(t)}${name ? `<span class="etf-name">${esc(name)}</span>` : ""}</th>
        <td class="num">${pct(current[t] || 0)}</td>
        <td class="num">${pct(target[t] || 0)}</td>
        <td class="num muted">${signedPct((target[t] || 0) - (current[t] || 0))}</td>
        <td class="num muted">${fee}</td>
        <td class="size" aria-hidden="true"><span class="weight-bar" data-line="${line}" style="width:${(((target[t] || 0) / largest) * 100).toFixed(1)}%"></span></td>
      </tr>`;
    })
    .join("");
  const cash = target._CASH || 0;
  const cashNote = cash > 0.0005 ? ` ${pct(cash)} is held as cash by design.` : "";
  return `<h2>Proposed portfolio</h2>
    <p class="section-note">${plural(tickers.filter((t) => (target[t] || 0) > 0.0005).length, "position")}, coloured by asset class. The bar is the target weight.${esc(cashNote)}</p>
    <div class="table-wrap"><table class="positions">
      <thead><tr><th scope="col">ETF</th><th scope="col" class="num">Now</th><th scope="col" class="num">Target</th><th scope="col" class="num">Change</th><th scope="col" class="num">Fee</th><th scope="col" class="size"><span class="visually-hidden">Target weight</span></th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

/* The companies owned most through all the funds. */
function companiesSection(companies) {
  const mine = companies && companies.target;
  if (!mine) return "";
  const now = Object.fromEntries(((companies.current || {}).companies || []).map((c) => [c.name, c.weight]));
  const rows = mine.companies
    .map(
      (c) => `<tr><th scope="row">${esc(c.name)}<span class="etf-name">${Object.entries(c.through)
        .map(([t, w]) => `${esc(t)} ${pct(w, 2)}`)
        .join(", ")}</span></th><td class="num">${now[c.name] == null ? '<span class="muted">not in the top ten</span>' : pct(now[c.name], 2)}</td><td class="num">${pct(c.weight, 2)}</td></tr>`
    )
    .join("");
  const source = mine.at_least
    ? "Yahoo lists only each fund's ten largest holdings, so read every figure as at least that much."
    : `From the funds' SEC filings${mine.as_of ? `, the oldest as of ${esc(fmtDate(mine.as_of))}` : ""}.`;
  return `<h2>Largest companies inside</h2>
    <p class="section-note">What the portfolio owns through all its ETFs together, so a company held by a core fund and a tilt is counted once, in full. ${source}</p>
    <div class="table-wrap"><table class="companies">
      <thead><tr><th scope="col">Company, and through which ETFs</th><th scope="col" class="num">Now</th><th scope="col" class="num">Proposed</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

const BACKTEST_ROWS = [
  ["annualized_return", "Annual return", pct],
  ["annualized_volatility", "Volatility", pct],
  ["sharpe_ratio", "Sharpe ratio", ratio],
  ["max_drawdown", "Largest drawdown", pct],
];

/* How sure the lead over the naive mix is, given chance and how many setups were tried. */
function leadNote(edge, luck) {
  if (!edge) return "";
  const range = `${signedRatio(edge.sharpe_low)} to ${signedRatio(edge.sharpe_high)}`;
  const reading =
    edge.sharpe_low > 0
      ? "The lead over the naive mix is larger than chance alone would explain in this period."
      : edge.sharpe_high < 0
        ? "The strategy trailed the naive mix by more than chance alone would explain in this period."
        : "The range includes zero, so this period cannot tell the two apart. That is usual with a few years of data.";
  const tried = luck
    ? ` Claude tried ${plural(luck.tries, "setup")}${luck.tries > 1 ? ", and the best of many looks good by luck alone" : ""}: the chance that the strategy's return lead is more than that is ${pct(luck.chance_real, 0)}. 95% is the usual bar.`
    : "";
  return `<p class="section-note"><strong>Could it be luck?</strong> The difference in Sharpe ratio has a 95% range of ${range}. ${reading}${tried}</p>`;
}

function backtestSection(result, luck = null) {
  const b = result.backtest;
  if (!b) {
    return `<h2>Out-of-sample backtest</h2><p class="section-note">Switched off in the settings, so there is no evidence here beyond the in-sample figures above.</p>`;
  }
  if (!b.ran) {
    return `<h2>Out-of-sample backtest</h2><p class="section-note">Not run. ${esc(b.message)}</p>`;
  }
  const rows = BACKTEST_ROWS.map(
    ([key, label, format]) => `<tr><th scope="row">${label}</th>
      <td class="num">${format(b.strategy[key])}</td><td class="num">${format(b.naive_mix[key])}</td>
      <td class="num">${format(b.benchmark[key])}</td></tr>`
  ).join("");
  const mine = b.strategy.sharpe_ratio;
  const naive = b.naive_mix.sharpe_ratio;
  const verdict =
    mine == null || naive == null
      ? ""
      : mine > naive
        ? "Its Sharpe ratio was higher than from simply splitting the money across the same ETFs."
        : "Its Sharpe ratio was no higher than from simply splitting the money across the same ETFs.";
  return `<h2>Out-of-sample backtest</h2>
    <p class="section-note">How this strategy would have done if followed from ${esc(fmtDate(b.start))} to ${esc(fmtDate(b.end))} (${b.days} trading days), re-optimizing every ${b.rebalance_days} days with only the data available at the time. ${verdict}</p>
    <div class="table-wrap"><table>
      <thead><tr><th scope="col">Measure</th><th scope="col" class="num">This strategy</th><th scope="col" class="num">Naive mix</th><th scope="col" class="num">S&amp;P 500</th></tr></thead>
      <tbody>${rows}
        <tr><th scope="row">Turnover per rebalance</th><td class="num">${pct(b.average_turnover)}</td><td class="num muted">n/a</td><td class="num muted">n/a</td></tr>
      </tbody></table></div>
    ${leadNote(b.edge, luck)}
    ${b.message ? `<p class="section-note">${esc(b.message)}</p>` : ""}`;
}

const METRIC_ROWS = [
  ["annualized_return", "Annual return", pct],
  ["annualized_volatility", "Volatility", pct],
  ["sharpe_ratio", "Sharpe ratio", ratio],
  ["max_drawdown", "Largest drawdown", pct],
  ["cvar_95", "Average loss on the worst 5% of days", (v) => pct(v, 2)],
  ["beta", "Beta to the S&P 500", ratio],
];

function riskSection(result) {
  const { current, projected } = result.metrics;
  const { summary, optimization } = result;
  const rows = METRIC_ROWS.filter(([key]) => key in current || key in projected)
    .map(
      ([key, label, format]) => `<tr><th scope="row">${label}</th>
        <td class="num">${format(current[key])}</td><td class="num">${format(projected[key])}</td></tr>`
    )
    .join("");
  return `<h2>Risk and return</h2>
    <p class="section-note">The optimizer's own estimate for the proposed portfolio is ${pct(optimization.expected_return)} a year at ${pct(optimization.expected_volatility)} volatility (Sharpe ratio ${ratio(optimization.sharpe_ratio)}). The table measures both portfolios on the same past data the optimizer was fitted on, so the right-hand column flatters the proposal.</p>
    <div class="table-wrap"><table>
      <thead><tr><th scope="col">Measure, in-sample</th><th scope="col" class="num">Current</th><th scope="col" class="num">Proposed</th></tr></thead>
      <tbody>${rows}
        <tr><th scope="row">Fund fees per year</th><td class="num">${pct(summary.current_expense_ratio, 2)}</td><td class="num">${pct(summary.projected_expense_ratio, 2)}</td></tr>
      </tbody></table></div>`;
}

function sessionNotes(session) {
  const { result } = session;
  const { data, optimization, summary, backtest } = result;
  const notes = [];

  if (session.warnings && session.warnings.length) {
    notes.push(`<section class="note"><h2>${plural(session.warnings.length, "warning")} from the run</h2>
      <ul>${session.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></section>`);
  }

  if (session.verdict !== "none") {
    notes.push(`<section class="note"><h2>${esc(STRATEGIES[session.optimizer])}</h2>
      <p>Estimated return ${pct(optimization.expected_return)} a year at ${pct(optimization.expected_volatility)} volatility. These are estimates shrunk towards a common prior, not forecasts.</p></section>`);
  }

  if (data.estimation_days) {
    notes.push(`<section class="note"><h2>History used</h2>
      <p>${data.estimation_days} trading days, ${esc(fmtDate(data.estimation_start))} to ${esc(fmtDate(data.estimation_end))}.</p></section>`);
  }

  const excluded = Object.entries(data.excluded_tickers || {});
  if (excluded.length) {
    notes.push(`<section class="note"><h2>${plural(excluded.length, "ETF")} left out</h2>
      <ul>${excluded
        .sort((a, b) => a[0].localeCompare(b[0]))
        .map(([ticker, reason]) => `<li><strong>${esc(ticker)}</strong> ${esc(reason)}</li>`)
        .join("")}</ul></section>`);
  }

  if (backtest) {
    let text = backtest.message;
    if (backtest.ran) {
      const mine = backtest.strategy.sharpe_ratio;
      const naive = backtest.naive_mix.sharpe_ratio;
      text = `Out of sample over ${backtest.days} days, this strategy's Sharpe ratio was ${ratio(mine)}, ${mine > naive ? "ahead of" : "behind"} ${ratio(naive)} for a naive mix of the same ETFs.`;
    }
    notes.push(`<section class="note"><h2>Backtest</h2><p>${esc(text)}</p></section>`);
  }

  if (session.orders.length) {
    const tax = summary.estimated_tax > 0 ? ` Estimated tax on gains ${money.format(summary.estimated_tax)}.` : "";
    notes.push(`<section class="note"><h2>After these orders</h2>
      <p>${money.format(summary.residual_cash)} stays in cash. Sales realize ${money.format(summary.realized_gains)} of gains.${tax}</p></section>`);
  }

  const created = new Date(session.created);
  notes.push(`<section class="note"><h2>Prices</h2><p>Fetched ${esc(dateLong.format(created))} at ${esc(created.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }))}. Enter the price you actually got if it differs.</p></section>`);
  return notes.join("");
}

function renderSession() {
  const session = S.session;
  const { result } = session;
  const showDetail = session.verdict !== "none";
  return `<div class="work">
    <div class="sheet">
      ${sessionLead(session)}
      ${showDetail ? `<h2>Allocation</h2>${session.verdict === "hold" ? holdAllocation(result) : sessionAllocation(result)}` : ""}
      ${showDetail ? sleevesTable(result.allocation.sleeves, true) : ""}
      ${showDetail ? `${portfolioSection(result)}${riskSection(result)}${backtestSection(result)}` : ""}
      ${session.orders.length ? `<h2 id="orders">Orders</h2><p class="section-note">If you like the proposal, place these at your broker and tick each one off. If not, change the settings and run it again, or discard.</p>${ordersTable(session)}` : ""}
      ${tally(session)}
    </div>
    <aside class="shoulder" aria-label="Notes">${sessionNotes(session)}</aside>
  </div>`;
}

/* ---------- History ---------- */

function reopenBlock(planId) {
  return `<div class="reopen"><p class="section-note">Not done trading? Reopen the plan. What you recorded stays recorded; Claude's setup runs again on your holdings as they are now, so the new orders are what is left to do, at today's prices.</p>
    <button class="button" data-action="plan-reopen" data-plan="${esc(planId)}">Reopen the plan</button></div>`;
}

function renderHistory() {
  const history = [...S.history].reverse();
  if (!history.length) {
    return `<div class="sheet"><h1>History</h1>
      <p class="empty"><strong>No sessions yet</strong>Each plan you record appears here with the orders you placed, and as a stop on the line above. Start a plan from Plans.</p></div>`;
  }
  const items = history
    .map((entry, index) => {
      const count = entry.placed.length;
      const outcome = count ? `${plural(count, "order")}, ${moneyWhole.format(entry.traded_value)} traded` : "No trades";
      const rows = entry.placed
        .map(
          (o) => `<tr><td>${o.action === "BUY" ? "Buy" : "Sell"}</td><th scope="row">${esc(o.ticker)}</th>
            <td class="num">${esc(shares(o.shares))}</td><td class="num">${money.format(o.price)}</td>
            <td class="num">${money.format(o.shares * o.price)}</td></tr>`
        )
        .join("");
      const table = count
        ? `<div class="table-wrap"><table>
            <thead><tr><th scope="col">Side</th><th scope="col">ETF</th><th scope="col" class="num">Shares</th><th scope="col" class="num">Price</th><th scope="col" class="num">Value</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`
        : "";
      const skipped = entry.skipped.length ? `<p class="muted">Skipped: ${esc(entry.skipped.join(", "))}.</p>` : "";
      const reasons = entry.reasons.length ? `<p>${esc(entry.reasons.join(" "))}</p>` : "";
      const open = entry.still_open && entry.still_open.length ? `<p class="muted">Left open to place later: ${esc(entry.still_open.join(", "))}.</p>` : "";
      const recorded = S.plans.find((p) => p.id === entry.plan && p.step === "done");
      const last = history.find((h) => h.plan === entry.plan) === entry;
      const plan = entry.plan
        ? `<p><a href="#plan/${esc(entry.plan)}/orders">Open the plan</a></p>${recorded && last ? reopenBlock(entry.plan) : ""}`
        : "";
      return `<details ${index === 0 ? "open" : ""}><summary>${esc(fmtDate(entry.date))}<span>${esc(outcome)}</span></summary><div>
        <p>${esc(STRATEGIES[entry.optimizer] || entry.optimizer)} on a ${moneyWhole.format(entry.portfolio_value)} portfolio. Drift before the session ${pct(entry.drift)}; cash afterwards ${money.format(entry.cash_after)}.</p>
        ${reasons}${table}${skipped}${open}${plan}</div></details>`;
    })
    .join("");
  return `<div class="sheet"><h1>History</h1><div>${items}</div></div>`;
}

/* ---------- Track record ---------- */

const CHECK_STATES = { holding: "Still holds", weakening: "Weakening", broken: "Broken", unknown: "No evidence found" };

function trackIdeas(plan, horizons, latest) {
  const cell = (m) =>
    m ? `${signedPct(m.return)}<span class="etf-name">${m.excess == null ? "no comparison" : `${signedPct(m.excess)} against ${signedPct(m.yardstick)}`}</span>` : '<span class="muted">not yet</span>';
  const row = (i) => {
    const check = i.checks[i.checks.length - 1];
    const reason = i.invalidation ? `<span class="etf-name">Drop it if: ${esc(i.invalidation)}</span>` : "";
    const found = check
      ? `<span class="etf-name"><strong>${CHECK_STATES[check.state]}</strong>, ${esc(fmtDate(check.at))}. ${esc(check.evidence)}${check.url ? ` <a href="${esc(check.url)}" target="_blank" rel="noopener noreferrer">Source</a>` : ""}</span>`
      : "";
    return `<tr><th scope="row">${esc(i.title)}<span class="etf-name">${KIND[i.kind] || ""}${i.taken ? `, ${pct(i.weight)} of the portfolio` : ""} · ${esc(Object.keys(i.basket).join(", "))}</span>${reason}${found}</th>
      <td class="num">${cell(i.to_date)}</td>${horizons.map((h) => `<td class="num">${cell(i.reviews[h])}</td>`).join("")}</tr>`;
  };
  const table = (title, ideas) =>
    ideas.length
      ? `<h3>${title}</h3><div class="table-wrap"><table class="track-ideas">
          <thead><tr><th scope="col">Idea</th><th scope="col" class="num">So far</th>${horizons.map((h) => `<th scope="col" class="num">${h} months</th>`).join("")}</tr></thead>
          <tbody>${ideas.map(row).join("")}</tbody></table></div>`
      : "";
  return `<details ${plan.id === latest ? "open" : ""}><summary>Plan recorded ${esc(fmtDate(plan.opened))}<span>${plural(plan.ideas.filter((i) => i.taken).length, "idea")} taken</span></summary><div>
    ${table("Ideas you took", plan.ideas.filter((i) => i.taken))}
    ${table("Ideas left out", plan.ideas.filter((i) => !i.taken))}
    <p><a href="#plan/${esc(plan.id)}">Open the plan</a></p></div></details>`;
}

function renderTrack() {
  const t = S.track;
  const result = t.result;
  const intro = `<div class="lead"><div class="lead-text"><h1>Track record</h1>
    <p>What came of past plans. Claude reads this before it researches again; the optimizer never does.</p></div></div>`;
  if (ui.tracking && !result) return `<div class="sheet">${intro}<p class="stage" role="status">Measuring with today's prices</p></div>`;
  const failed = ui.trackError
    ? `<div class="notice" role="alert"><strong>Not up to date.</strong> ${esc(ui.trackError)} <div class="actions"><button class="button button--small" data-action="track-refresh">Try again</button></div></div>`
    : "";
  if (!result) {
    return `<div class="sheet">${intro}${failed || '<p class="empty"><strong>Nothing to measure yet</strong>Once you record a plan, its ideas and your portfolio are followed here.</p>'}</div>`;
  }
  const paths = result.paths
    .map(
      (p) => `<tr><th scope="row">${esc(p.label)}</th><td class="num">${signedPct(p.return)}</td>
        <td class="num">${pct(Math.abs(p.drawdown))}</td><td class="num">${p.volatility == null ? '<span class="muted">too early</span>' : pct(p.volatility)}</td></tr>`
    )
    .join("");
  return `<div class="work"><div class="sheet">${intro}${failed}
    <h2>Were the decisions worth it?</h2>
    ${paths
      ? `<p class="section-note">Return since ${esc(fmtDate(result.since))}, all from the same holdings, to ${esc(fmtDate(result.as_of))}.</p>
        <div class="table-wrap"><table><thead><tr><th scope="col">Portfolio</th><th scope="col" class="num">Return</th><th scope="col" class="num">Largest drawdown</th><th scope="col" class="num">Volatility</th></tr></thead><tbody>${paths}</tbody></table></div>`
      : `<p class="section-note">Not available: the recorded orders do not add up to your holdings file, or a price is missing.</p>`}
    <h2>How the ideas did</h2>
    <p class="section-note">The return of each idea's ETFs since its plan was recorded, and below it the difference from a broad fund of the same asset class. The 3, 6 and 12 month figures are written once and stay.</p>
    <div class="track-plans">${t.plans.map((p) => trackIdeas(p, t.horizons, t.latest)).join("")}</div>
  </div>
  <aside class="shoulder" aria-label="Notes">
    <section class="note"><h2>Read it slowly</h2><p>Over months, luck outweighs skill. Differences of a few percent say little before several plans have run for a year or more.</p></section>
    <section class="note"><h2>What is counted</h2><p>Dividends and the trading spread are in. Taxes and money you add or withdraw are left out. Trades are priced at that day's close, not at your fill.</p></section>
    <section class="note"><h2>Compared with</h2><p>Stocks with VT, bonds with BND, real estate with VNQ, commodities with DBC, cash with BIL.</p></section>
    ${result.missing.length ? `<section class="note"><h2>No prices</h2><p>${esc(result.missing.join(", "))}.</p></section>` : ""}
    <section class="note"><h2>Updated</h2><p>${esc(fmtDate(result.computed_at))}${ui.tracking ? ", updating now" : ""}.</p></section>
  </aside></div>`;
}

async function refreshTrack() {
  if (ui.tracking) return;
  ui.tracking = true;
  ui.trackError = "";
  if (ui.view === "track") render();
  try {
    S.track = (await api("POST", "/api/track/refresh")).track;
  } catch (error) {
    ui.trackError = error.message;
  }
  ui.tracking = false;
  if (route().view === "track") render();
}

/* Skill picker: chosen skills as tags, a search over the installed ones. */

const skillDraft = () => {
  if (!ui.skills) ui.skills = [...A().options.skills];
  return ui.skills;
};
const catalog = () => (A().catalog ? A().catalog.skills : []);
const skillInfo = (name) => catalog().find((s) => s.name === name);

function skillTags() {
  const always = catalog().filter((s) => s.always);
  const fixed = [always.find((s) => !s.name.includes(":")) || always[0] || { name: "deep-research" }]
    .map((s) => `<li class="tag tag--fixed"><span>${esc(s.name)}</span><span class="tag-note">always</span></li>`)
    .join("");
  const chosen = skillDraft()
    .map(
      (name) => `<li class="tag" title="${esc((skillInfo(name) || {}).description || "")}"><span>${esc(name)}</span>
        <button type="button" class="tag-x" data-action="skill-remove" data-skill="${esc(name)}" aria-label="Remove ${esc(name)}">×</button></li>`
    )
    .join("");
  return fixed + chosen;
}

function skillMatches(query) {
  const q = query.trim().toLowerCase();
  const chosen = new Set(skillDraft());
  return catalog()
    .filter((s) => !s.always && !chosen.has(s.name))
    .map((s) => {
      const name = s.name.toLowerCase();
      const rank = !q ? 0 : name.startsWith(q) || name.includes(`:${q}`) ? 0 : name.includes(q) ? 1 : s.description.toLowerCase().includes(q) ? 2 : -1;
      return { ...s, rank };
    })
    .filter((s) => s.rank >= 0)
    .sort((a, b) => a.rank - b.rank || b.suggested - a.suggested || a.name.localeCompare(b.name))
    .slice(0, 8);
}

function skillOptions(query) {
  const matches = skillMatches(query);
  ui.skillOptions = matches.map((s) => s.name);
  if (!matches.length) {
    return `<li class="skill-none" role="presentation">${catalog().length ? "No installed skill matches." : "Loading the installed skills…"}</li>`;
  }
  return matches
    .map(
      (s, i) => `<li role="option" id="skill-opt-${i}" data-skill="${esc(s.name)}" aria-selected="${i === ui.skillActive}">
        <strong>${esc(s.name)}</strong>${s.suggested ? '<span class="tag-note">markets</span>' : ""}
        <span class="skill-desc">${esc(s.description || "Built into Claude Code.")}</span></li>`
    )
    .join("");
}

function skillSuggest() {
  const agent = A();
  if (!agent.catalog) return `<span class="help">Reading the installed skills from Claude Code…</span>`;
  const chosen = new Set(skillDraft());
  const suggested = catalog().filter((s) => s.suggested && !chosen.has(s.name));
  const any = catalog().some((s) => s.suggested);
  const list = suggested.length
    ? `<span class="help">About markets:</span> ${suggested
        .map((s) => `<button type="button" class="button button--small" data-action="skill-add" data-skill="${esc(s.name)}" title="${esc(s.description)}">Add ${esc(s.name)}</button>`)
        .join(" ")}`
    : any
      ? ""
      : `<span class="help">None of your ${catalog().length} installed skills is about markets. Market skills, for example from claude-trading-skills, show up here once installed.</span>`;
  return `${list} <button type="button" class="button button--quiet button--small" data-action="skills-reload">Reload the list</button>`;
}

function skillPicker() {
  return `<div class="field field--wide skill-picker" id="skill-picker">
    <label for="skill-search">Also use these skills</label>
    <ul class="tags" id="skill-tags" aria-label="Skills for this run">${skillTags()}</ul>
    <div class="combo">
      <input type="text" id="skill-search" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="skill-options"
        autocomplete="off" spellcheck="false" placeholder="Search installed skills by name or what they do">
      <ul id="skill-options" class="skill-options" role="listbox" aria-label="Installed skills" hidden></ul>
    </div>
    <div class="skill-suggest" id="skill-suggest">${skillSuggest()}</div>
  </div>`;
}

function refreshSkillPicker(open) {
  const input = $("#skill-search");
  if (!input) return;
  $("#skill-tags").innerHTML = skillTags();
  $("#skill-suggest").innerHTML = skillSuggest();
  const list = $("#skill-options");
  if (open === false) {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    return;
  }
  list.innerHTML = skillOptions(input.value);
  list.hidden = false;
  input.setAttribute("aria-expanded", "true");
  if (ui.skillOptions.length) input.setAttribute("aria-activedescendant", `skill-opt-${ui.skillActive}`);
  else input.removeAttribute("aria-activedescendant");
}

function addSkill(name) {
  if (!name || skillDraft().includes(name)) return;
  if (skillDraft().length >= 10) {
    toast("Pick at most 10 skills.");
    return;
  }
  ui.skills = [...skillDraft(), name];
  const input = $("#skill-search");
  if (input) input.value = "";
  ui.skillActive = 0;
  refreshSkillPicker(document.activeElement === input ? true : false);
}

async function loadSkills(refresh = false) {
  if (ui.skillsLoading) return;
  ui.skillsLoading = true;
  try {
    S = await api("POST", `/api/research/skills${refresh ? "?refresh=true" : ""}`);
    if (refresh) toast(`${plural(catalog().length, "skill")} installed.`);
  } catch (error) {
    toast(`Could not read the installed skills. ${error.message}`);
  } finally {
    ui.skillsLoading = false;
    ui.skillsTried = true;
  }
  refreshSkillPicker(document.activeElement === $("#skill-search") ? true : false);
}

/* A small Markdown reader for the research report: headings, paragraphs,
   lists, tables, emphasis, code and links. Text is escaped first. */
function inlineMd(text) {
  return esc(text)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
}

function renderMarkdown(source) {
  const lines = source.replace(/\r/g, "").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      const level = Math.min(heading[1].length + 1, 5);
      out.push(`<h${level}>${inlineMd(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }
    if (/^\s*\|/.test(line)) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r));
      const [head, ...rest] = body;
      out.push(`<div class="table-wrap"><table><thead><tr>${cells(head).map((c) => `<th scope="col">${inlineMd(c)}</th>`).join("")}</tr></thead><tbody>${rest
        .map((r) => `<tr>${cells(r).map((c) => `<td>${inlineMd(c)}</td>`).join("")}</tr>`)
        .join("")}</tbody></table></div>`);
      continue;
    }
    const bullet = /^\s*([-*]|\d+\.)\s+/;
    if (bullet.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      while (i < lines.length && (bullet.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (bullet.test(lines[i])) items.push(lines[i].replace(bullet, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i += 1;
      }
      const tag = ordered ? "ol" : "ul";
      out.push(`<${tag}>${items.map((t) => `<li>${inlineMd(t)}</li>`).join("")}</${tag}>`);
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(line.trim())) {
      i += 1;
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|\s*\||\s*([-*]|\d+\.)\s)/.test(lines[i])) para.push(lines[i++].trim());
    out.push(`<p>${inlineMd(para.join(" "))}</p>`);
  }
  return out.join("");
}

/* ---------- Sleeves ---------- */

function sleevesTable(sleeves, withResult) {
  if (!sleeves || !sleeves.length) return "";
  const range = (s) => `${pct(s.min, 0)} to ${s.max >= 1 ? "100%" : pct(s.max, 0)}`;
  const rows = sleeves
    .map(
      (s) => `<tr><th scope="row">${esc(s.name)}<span class="etf-name">${esc(s.tickers.join(", "))}</span></th>
        ${withResult ? `<td class="num">${s.current == null ? "n/a" : pct(s.current)}</td><td class="num">${pct(s.target)}</td>` : ""}
        <td class="num muted">${range(s)}</td></tr>`
    )
    .join("");
  return `<h2>Sleeves</h2>
    <p class="section-note">One per idea: its ticked ETFs, with limits on their combined weight.${
      withResult ? " Now is measured on what is invested, leaving cash out." : ""
    }</p>
    <div class="table-wrap"><table class="sleeves">
      <thead><tr><th scope="col">Sleeve</th>${withResult ? `<th scope="col" class="num">Now</th><th scope="col" class="num">Target</th>` : ""}<th scope="col" class="num">Allowed range</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

/* ---------- Settings sidebar ---------- */

const percentField = (name, label, value, help, step = 1, wide = false) => `<div class="field ${wide ? "field--wide" : ""}">
    <label for="f-${name}">${label}</label>
    <span class="field-suffix"><input type="number" id="f-${name}" name="${name}" data-percent step="${step}" min="0" value="${value == null ? "" : +(value * 100).toFixed(3)}" inputmode="decimal"> %</span>
    ${help ? `<span class="help">${help}</span>` : ""}</div>`;

const numberField = (name, label, value, help, attrs = "", wide = false) => `<div class="field ${wide ? "field--wide" : ""}">
    <label for="f-${name}">${label}</label>
    <input type="number" id="f-${name}" name="${name}" value="${value == null ? "" : value}" ${attrs} inputmode="decimal">
    ${help ? `<span class="help">${help}</span>` : ""}</div>`;

const selectField = (name, label, value, options, help = "") => `<div class="field field--wide">
    <label for="f-${name}">${label}</label>
    <select id="f-${name}" name="${name}">${options
      .map(([v, text]) => `<option value="${v}" ${String(v) === String(value) ? "selected" : ""}>${text}</option>`)
      .join("")}</select>
    ${help ? `<span class="help">${help}</span>` : ""}</div>`;

const checkField = (name, label, value, help) => `<div class="field field--wide field--check">
    <input type="checkbox" id="f-${name}" name="${name}" ${value ? "checked" : ""}>
    <label for="f-${name}">${label}${help ? `<span class="help">${help}</span>` : ""}</label></div>`;

const tickersField = (name, label, value, help) => `<div class="field field--wide">
    <label for="f-${name}">${label}</label>
    <input type="text" id="f-${name}" name="${name}" value="${esc(value.join(", "))}" autocomplete="off" autocapitalize="characters" spellcheck="false">
    <span class="help">${help}</span></div>`;

function allocationRow(name, weight) {
  return `<div class="alloc-row">
    <span class="swatch" data-line="${lineOf(name)}"></span>
    <select name="alloc-name" aria-label="Asset class">${[...new Set([...ASSET_CLASSES, ...(name ? [name] : [])])]
      .map((c) => `<option value="${esc(c)}" ${c === name ? "selected" : ""}>${esc(className(c))}</option>`)
      .join("")}</select>
    <span class="field-suffix"><input type="number" name="alloc-weight" value="${+(weight * 100).toFixed(2)}" min="0" max="100" step="1" aria-label="Target percent" inputmode="decimal"> %</span>
    <button type="button" class="button button--quiet button--small" data-action="alloc-remove">Remove</button>
  </div>`;
}

const group = (id, title, open, body) => `<details class="group" data-group="${id}" ${open ? "open" : ""}>
    <summary>${title}</summary><div>${body}</div></details>`;

/* ---------- Plans ---------- */

const PLAN_STEPS = [
  ["research", "Research"],
  ["ideas", "Ideas"],
  ["limits", "Limits"],
  ["allocation", "Allocation"],
  ["orders", "Orders"],
];
const STEP_LABEL = { ...Object.fromEntries(PLAN_STEPS), etfs: "Limits", parameters: "Limits" };
const stepAt = (step) => (step === "done" ? PLAN_STEPS.length : PLAN_STEPS.findIndex(([key]) => key === step));
const P = () => S.plan;
const A = () => S.agent;
const agentBusy = () => A().job.status === "running";
const claudeOnPlan = (kind) => agentBusy() && A().job.plan === P().id && (!kind || A().job.kind === kind);
const engineOnPlan = () => S.job.status === "running" && S.job.plan === P().id;
const chosenIdeas = () => P().ideas.filter((i) => i.status === "selected");
const ideaById = (id) => P().ideas.find((i) => i.id === id);
const planUrl = (step) => `#plan/${P().id}/${step}`;
const planDate = (plan) => {
  const d = new Date(plan.created);
  return `${dateLong.format(d)}, ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
};
const KIND = { core: "Core", tilt: "Tilt" };

const minutes = (seconds) =>
  seconds == null ? "" : seconds < 60 ? `${Math.round(seconds)} s` : `${Math.floor(seconds / 60)} min ${String(Math.round(seconds % 60)).padStart(2, "0")} s`;
const usd = (value) => (value == null ? "n/a" : `$${value.toFixed(2)}`);
const bigMoney = (value) => {
  if (value == null) return "n/a";
  if (value >= 1e9) return `$${(value / 1e9).toFixed(1)}B`;
  if (value >= 1e6) return `$${Math.round(value / 1e6)}M`;
  return moneyWhole.format(value);
};
const years = (value) => (value >= 4.9 ? "5+ yr" : value >= 1 ? `${value.toFixed(1)} yr` : `${Math.round(value * 12)} mo`);

/* A button that runs the next step, or a link once the plan is past it. */
function nextButton(target, label, action, attrs = "") {
  if (stepAt(P().step) >= stepAt(target)) {
    return `<a class="button button--primary" href="${planUrl(target)}">${esc(label)}</a>`;
  }
  return `<button class="button button--primary" data-action="${action}" data-step="${target}" ${attrs}>${esc(label)}</button>`;
}

function stepNav() {
  const plan = P();
  const reached = stepAt(plan.step);
  const facts = {
    research: plan.runs.research && plan.runs.research.status === "done" ? plural(plan.ideas.length, "idea") : "",
    ideas: plan.ideas.length ? `${chosenIdeas().length} selected` : "",
    limits: reached > stepAt("limits") ? (plan.build_stale ? "Changed" : "Set") : "",
    allocation: claudeOnPlan("build")
      ? "Building"
      : plan.allocation
        ? { rebalance: "Rebalance", hold: "Hold", none: "No result" }[plan.allocation.verdict]
        : "",
    orders: plan.step === "done" ? "Recorded" : "",
  };
  return `<nav class="steps" aria-label="Plan steps"><ol>${PLAN_STEPS.map(([key, label], index) => {
    const inner = `<span class="step-n">${index + 1}</span>${label}${facts[key] ? `<span class="step-sub">${esc(facts[key])}</span>` : ""}`;
    if (index > reached) return `<li><span class="step-off" aria-disabled="true">${inner}</span></li>`;
    return `<li><a href="${planUrl(key)}" ${ui.step === key ? 'aria-current="step"' : ""}>${inner}</a></li>`;
  }).join("")}</ol></nav>`;
}

function claudeLive() {
  const job = A().job;
  const c = job.counts || {};
  const tally = [
    c.trials ? plural(c.trials, "trial") : "",
    c.researchers ? plural(c.researchers, "researcher") : "",
    c.searches ? plural(c.searches, "search", "searches") : "",
    c.pages ? plural(c.pages, "page") + " read" : "",
  ]
    .filter(Boolean)
    .join(", ");
  const WHO = { text: "Claude", thinking: "Thinking", result: "Result", plan: "Plan", warning: "Note" };
  const lines = (job.activity || [])
    .slice()
    .reverse()
    .map((a) => {
      const at = new Date(a.at * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      const who = WHO[a.kind] ? `<span class="who">${WHO[a.kind]}</span> ` : "";
      return `<li class="log--${esc(a.kind || "tool")}"><time>${at}</time><span>${who}${esc(a.text)}</span></li>`;
    })
    .join("");
  const working = job.stage && job.stage !== "Claude is working" ? job.stage : job.now || "Working";
  const facts = [`${minutes(job.elapsed)} so far`, tally, job.thought_tokens ? `about ${Math.round(job.thought_tokens / 100) / 10}k thinking tokens` : ""]
    .filter(Boolean)
    .join(", ");
  const todos = (job.todos || []).length
    ? `<ol class="todos" aria-label="Claude's plan">${job.todos
        .map((t) => `<li class="todo--${esc(t.status)}"><span aria-hidden="true">${t.status === "completed" ? "✓" : t.status === "in_progress" ? "▸" : "○"}</span> ${esc(t.content)}</li>`)
        .join("")}</ol>`
    : "";
  const build = job.kind === "build" && P() && P().build ? P().build : null;
  return `<div id="agent-live">
    <p class="stage" role="status"><strong>${esc(working.startsWith("Thinking:") ? "Thinking" : working)}</strong><span class="stage-facts">${esc(facts)}${job.model ? `, ${esc(job.model)}` : ""}</span></p>
    ${job.thinking ? `<blockquote class="thinking-live" aria-live="off"><p>${esc(job.thinking)}</p></blockquote>` : ""}
    ${todos}
    ${build ? concernsBlock(build.concerns, "Concerns so far") + requestsBlock(build.requests, false) : ""}
    <ol class="activity" aria-label="Claude's log, newest first">${lines || "<li><span>Starting Claude Code</span></li>"}</ol>
    ${build && build.trials.length ? trialsTable(build.trials, null) : ""}
    <p class="help">Every event is also saved in <span class="path">events.jsonl</span> in the run's folder.</p>
    <div class="actions"><button class="button" data-action="claude-stop">Stop</button></div>
  </div>`;
}

function runFacts(run) {
  if (!run) return "";
  const c = run.counts || {};
  const counts = run.counts
    ? `, ${[c.trials ? plural(c.trials, "trial") : "", c.researchers ? plural(c.researchers, "researcher") : "", c.searches ? plural(c.searches, "search", "searches") : ""].filter(Boolean).join(", ")}`
    : "";
  return `${esc(fmtDate(run.finished || run.started))}, ${esc(minutes(run.duration_s))}, ${usd(run.cost_usd)} of usage${counts}.`;
}

function runFailure(run, what) {
  if (!run || run.status === "done") return "";
  return `<div class="notice" role="alert"><strong>${esc(what)} did not finish.</strong> ${esc(run.error || "")}</div>`;
}

function reportBlock(kind) {
  const run = P().runs[kind];
  if (!run || !run.report) return "";
  const key = `${P().id}/${kind}/${run.id || run.finished}`; // a new run is a new report
  const open = ui.report && ui.report.key === key;
  return `<details class="report-details" data-report="${esc(key)}" ${open ? "open" : ""}>
    <summary>Full report<span>${esc(run.report)}</span></summary>
    <div class="report" id="report-${esc(kind)}">${open && ui.report.html ? ui.report.html : '<p class="muted">Loading…</p>'}</div>
  </details>`;
}

async function loadReport(key) {
  const [planId, kind] = key.split("/");
  if (!(ui.report && ui.report.key === key && ui.report.html)) {
    try {
      const report = await api("GET", `/api/plans/${planId}/report/${kind}`);
      ui.report = { key, html: renderMarkdown(report.markdown) };
    } catch (error) {
      ui.report = { key, html: `<p class="error-text">${esc(error.message)}</p>` };
    }
  }
  const target = document.getElementById(`report-${kind}`);
  if (target) target.innerHTML = ui.report.html;
}

/* ----- Step 1: research ----- */

const MODEL_LABELS = { "": "Claude Code's default", opus: "Opus", sonnet: "Sonnet", fable: "Fable" };

function modelField(id) {
  const o = A().options;
  const models = A()
    .models.map((m) => `<option value="${esc(m)}" ${o.model === m ? "selected" : ""}>${esc(MODEL_LABELS[m] || m)}</option>`)
    .join("");
  return `<div class="field"><label for="${id}-model">Model</label><select id="${id}-model" name="model">${models}</select></div>`;
}

function budgetField(id, help) {
  return `<div class="field"><label for="${id}-budget">Spending cap</label>
    <div class="field-suffix"><span>$</span><input type="number" id="${id}-budget" name="budget" min="0.5" max="100" step="0.5" value="${A().options.budget}"></div>
    <span class="help">${help}</span></div>`;
}

function researchForm(primary, label) {
  const o = A().options;
  return `<form class="idea-form agent-form" data-form="research">
    <div class="field"><label for="agent-focus">Anything to look at</label>
      <textarea id="agent-focus" name="focus" rows="2" maxlength="1000" placeholder="Is Japan's reform story priced in? Do T-bills still beat intermediate Treasuries?">${esc(o.focus)}</textarea>
      <span class="help">Optional. Claude covers growth, inflation, rates, credit and the strongest and weakest themes anyway.</span></div>
    <div class="fields">
      ${modelField("agent")}
      ${budgetField("agent", "Claude Code stops the run here. A full deep research usually needs $5 to $15.")}
      ${skillPicker()}
    </div>
    <div class="actions"><button class="button ${primary ? "button--primary" : ""}" type="submit" ${agentBusy() ? "disabled" : ""}>${esc(label)}</button>
      ${agentBusy() && !claudeOnPlan() ? '<span class="hint">Claude is busy with another plan.</span>' : ""}</div>
  </form>`;
}

function signalsBlock() {
  const regime = P().signals.regime;
  if (!regime) return "";
  return `<details class="signals-details"><summary>Polena's own signals<span>${esc(regime.result.regime)}, computed ${esc(fmtDate(regime.computed_at))}</span></summary><div>
    ${regimeTable(regime.result)}${themesTable(P().signals.themes)}</div></details>`;
}

function stepResearch() {
  const plan = P();
  const run = plan.runs.research;
  const intro = `<div class="lead"><div class="lead-text"><h1>Research</h1>
    <p>Claude Code reads Polena's market signals, runs the deep-research skill with several researchers on the web, writes a report and proposes core and tilt ideas. Takes 10 to 30 minutes.</p></div></div>`;
  if (!A().available) {
    return `${intro}<div class="notice"><strong>Claude Code was not found.</strong> Polena calls <code>${esc(A().command)}</code>. Install Claude Code and sign in, or start Polena with <code>--claude</code> and its path.</div>`;
  }
  if (claudeOnPlan("research")) return `${intro}${claudeLive()}`;
  if (!run || run.status !== "done") {
    return `${intro}${runFailure(run, "The research")}${researchForm(true, run ? "Run the research again" : "Run the research")}`;
  }
  const from = run.from_plan ? ` Taken from the plan of ${esc(fmtDate(run.from_plan))}.` : "";
  return `<div class="lead"><div class="lead-text"><h1>What Claude found</h1>
      <p>${runFacts(run)}${from}</p></div></div>
    ${plan.summary ? `<p class="agent-summary">${esc(plan.summary)}</p>` : ""}
    ${reportBlock("research")}
    ${signalsBlock()}
    <details class="agent-again"><summary>Research again<span>replaces the ideas</span></summary><div>${researchForm(false, "Run the research again")}</div></details>
    <div class="actions step-next">${nextButton("ideas", `Next: review ${plural(plan.ideas.length, "idea")}`, "step")}</div>`;
}

/* ----- Step 2: ideas ----- */

const DECISIONS = [
  ["proposed", "Undecided"],
  ["selected", "Selected"],
  ["rejected", "Rejected"],
];

function ideaCard(idea) {
  const radios = DECISIONS.map(
    ([value, label]) => `<label class="seg"><input type="radio" name="status-${esc(idea.id)}" value="${value}" data-action-change="idea-status" data-idea="${esc(idea.id)}" ${idea.status === value ? "checked" : ""}><span>${label}</span></label>`
  ).join("");
  const sources = idea.sources
    .map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a></li>`)
    .join("");
  const evidence = idea.risks || idea.invalidation || sources
    ? `<details class="idea-edit idea-evidence"><summary>Risks and sources${idea.confidence ? `<span>${esc(idea.confidence)} confidence</span>` : ""}</summary><div>
        ${idea.risks ? `<p><strong>What would make it wrong.</strong> ${esc(idea.risks)}</p>` : ""}
        ${idea.invalidation ? `<p><strong>Drop it if.</strong> ${esc(idea.invalidation)}</p>` : ""}
        ${sources ? `<ul class="sources">${sources}</ul>` : ""}</div></details>`
    : "";
  return `<li class="idea idea--${idea.status}">
    <div class="idea-head">
      <h3>${esc(idea.title)}${idea.from_build ? ' <span class="tag-note">Claude asked for it</span>' : ""}</h3>
      <fieldset class="segmented"><legend class="visually-hidden">Decision on ${esc(idea.title)}</legend>${radios}</fieldset>
    </div>
    ${idea.thesis ? `<p class="idea-thesis">${esc(idea.thesis)}</p>` : ""}
    ${idea.hints.length ? `<p class="idea-meta">ETFs the research mentions: ${esc(idea.hints.join(", "))}.</p>` : ""}
    ${evidence}
    <div class="field idea-note"><label for="fb-${esc(idea.id)}">Your note for Claude</label>
      <textarea id="fb-${esc(idea.id)}" rows="2" maxlength="2000" data-action-change="idea-feedback" data-idea="${esc(idea.id)}" placeholder="${idea.kind === "core" ? "Prefer accumulating funds; keep bonds short." : "Only physical gold; no miners."}">${esc(idea.feedback)}</textarea></div>
  </li>`;
}

function stepIdeas() {
  const plan = P();
  if (claudeOnPlan("research")) {
    return `<div class="lead"><div class="lead-text"><h1>Claude is revising the ideas</h1><p>It follows your notes and keeps your decisions on ideas that stay.</p></div></div>${claudeLive()}`;
  }
  const group = (kind, title, note) => {
    const ideas = plan.ideas.filter((i) => i.kind === kind);
    return ideas.length ? `<h2>${title}</h2><p class="section-note">${note}</p><ol class="ideas">${ideas.map(ideaCard).join("")}</ol>` : "";
  };
  const count = chosenIdeas().length;
  return `<div class="lead"><div class="lead-text"><h1>Which ideas make sense?</h1>
      <p>Select the ideas worth a place in the portfolio. They are what the portfolio is about: Claude builds the allocation from them, choosing the ETFs for each, and your notes go with them.</p></div></div>
    ${runFailure(plan.runs.research, "The revision")}
    ${group("core", "Core", "The broad base of the portfolio, covering each asset class of the target allocation.")}
    ${group("tilt", "Tilts", "Smaller positions on a trend, each with a ceiling on its weight.")}
    <h2>Feedback on the whole list</h2>
    <div class="field idea-note"><label for="plan-feedback">Your note for Claude</label>
      <textarea id="plan-feedback" rows="3" maxlength="2000" data-action-change="plan-feedback" placeholder="Too much in US tech already; look for value outside the US.">${esc(plan.feedback)}</textarea>
      <span class="help">Saved as you leave the field.</span></div>
    <div class="actions">
      <button class="button" data-action="research-revise" ${agentBusy() ? "disabled" : ""}>Revise the ideas with my notes</button>
      <span class="hint">Claude reruns the research where your notes ask for it.</span></div>
    <div class="actions step-next">${
      count ? nextButton("limits", `Next: limits for ${plural(count, "idea")}`, "step") : '<button class="button button--primary" disabled>Select at least one idea</button>'
    }</div>`;
}

/* ----- Step 3: limits ----- */

function ideaBoundsTable() {
  const rows = chosenIdeas()
    .map(
      (idea) => `<tr data-idea="${esc(idea.id)}">
        <th scope="row">${esc(idea.title)}<span class="etf-name">${KIND[idea.kind]}${idea.confidence ? `, ${esc(idea.confidence)} confidence` : ""}</span></th>
        <td class="num"><span class="field-suffix"><input type="number" name="idea-min" min="0" max="100" step="0.5" value="${+(idea.min * 100).toFixed(2)}" aria-label="${esc(idea.title)}: at least" inputmode="decimal"> %</span></td>
        <td class="num"><span class="field-suffix"><input type="number" name="idea-max" min="0" max="100" step="0.5" value="${+(idea.max * 100).toFixed(2)}" aria-label="${esc(idea.title)}: at most" inputmode="decimal"> %</span></td>
      </tr>`
    )
    .join("");
  return `<div class="table-wrap"><table class="bounds-table">
    <thead><tr><th scope="col">Idea</th><th scope="col" class="num">At least</th><th scope="col" class="num">At most</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function checkBlock(check) {
  return `${check.problems.length ? `<div class="notice" role="alert"><strong>Fix these before Claude builds.</strong><ul>${check.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>` : ""}
    ${check.warnings.length ? `<div class="notice"><strong>Worth a look.</strong><ul>${check.warnings.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>` : ""}`;
}

function buildFields(id) {
  return `<div class="fields build-fields">
      <div class="field field--wide"><label for="${id}-note">Anything Claude should know for this build</label>
        <textarea id="${id}-note" name="note" rows="2" maxlength="2000" placeholder="I would rather hold fewer funds. Bonds are in a tax-sheltered account."></textarea>
        <span class="help">Optional. Your notes on the ideas go to Claude anyway.</span></div>
      ${modelField(id)}
      ${budgetField(id, "Claude Code stops the run here. A build usually needs $2 to $8.")}
    </div>`;
}

function stepLimits() {
  const plan = P();
  const s = plan.parameters;
  const fields = (html) => `<div class="fields">${html}</div>`;
  const blocked = S.session && S.session.plan !== plan.id;
  const busy = agentBusy() || engineOnPlan();
  return `<div class="lead"><div class="lead-text"><h1>Your limits</h1>
      <p>What the portfolio may not do. Claude chooses the ETFs, the objective and how the optimizer estimates return and risk, and tries setups until the allocation holds up. It may tighten these limits, never loosen them: when it thinks one should change, it asks you.</p></div></div>
    ${blocked ? `<div class="notice"><strong>An order list from ${esc(fmtDate(S.session.created))} is still open.</strong> <a href="${S.session.plan ? `#plan/${S.session.plan}/orders` : "#session"}">Record or discard it</a> before building this plan.</div>` : ""}
    <h2>Portfolio</h2>
    ${holdingsTable()}
    <form id="params-form" class="params" novalidate>
      <h2>Target allocation</h2>
      <div id="alloc-rows">${Object.entries(s.allocation).map(([n, w]) => allocationRow(n, w)).join("")}</div>
      <p class="alloc-total" id="alloc-total" aria-live="polite"></p>
      <div class="actions"><button type="button" class="button button--small" data-action="alloc-add">Add asset class</button></div>
      ${fields(percentField("allocation_tolerance", "Tolerance", s.allocation_tolerance, "How far each class may sit from its target."))}

      <h2>Ideas</h2>
      <p class="section-note">The combined weight of each idea's ETFs. A tilt usually stays small; a core idea can take most of the portfolio.</p>
      ${ideaBoundsTable()}

      ${group("positions", "Positions", true, fields(
        percentField("max_position_weight", "Largest position", s.max_position_weight, "Cap on any single ETF.") +
          numberField("min_positions", "Fewest positions", s.min_positions, "", 'min="1" step="1"') +
          numberField("max_positions", "Most positions", s.max_positions, "Blank for no limit.", 'min="1" step="1"') +
          tickersField("required_tickers", "Must hold", s.required_tickers, "Tickers Claude must use, separated by commas.") +
          tickersField("excluded_tickers", "Never hold", s.excluded_tickers, "Tickers Claude may not use, separated by commas.")
      ))}

      ${group("trading", "Costs and tax", false, fields(
        numberField("min_trade_value", "Smallest order", s.min_trade_value, "Dollars.", 'min="0" step="50"') +
          numberField("commission_per_trade", "Commission", s.commission_per_trade, "Dollars per order.", 'min="0" step="0.5"') +
          numberField("spread_bps", "Bid-ask spread", s.spread_bps, "Basis points.", 'min="0" step="1"') +
          percentField("tax_rate", "Tax on gains", s.tax_rate, "0 if tax-sheltered.") +
          numberField("cost_horizon_years", "Cost horizon", s.cost_horizon_years, "Years over which trading costs and taxes are expected to pay back.", 'min="0.05" step="0.25"') +
          percentField("risk_free_rate", "Cash interest rate", s.risk_free_rate, "The risk-free rate.", 0.25)
      ))}

      ${group("schedule", "Schedule and triggers", false, fields(
        selectField("cadence_months", "Rebalance every", s.cadence_months, [1, 2, 3, 4, 6, 12].map((m) => [m, plural(m, "month")]), "Counted from the last recorded session.") +
          percentField("rebalance_threshold", "Drift trigger", s.rebalance_threshold, "Gap from the target mix that calls for trading.") +
          percentField("cash_threshold", "Cash trigger", s.cash_threshold, "Uninvested cash that calls for investing.")
      ))}

      ${group("evidence", "Evidence", false, fields(
        numberField("min_history_days", "Shortest history", s.min_history_days, "Trading days. Younger ETFs are left out.", 'min="20" step="1"') +
          checkField("run_backtest", "Backtest the final allocation out of sample", s.run_backtest, "Claude may also backtest its trials.") +
          numberField("backtest_train_days", "First fit after", s.backtest_train_days, "Trading days.", 'min="20" step="1"') +
          numberField("backtest_rebalance_days", "Re-fit every", s.backtest_rebalance_days, "Trading days.", 'min="1" step="1"')
      ))}

      ${checkBlock(plan.check)}
      <h2>Build</h2>
      <p class="section-note">Claude picks ETFs for each idea, compares objectives and runs Polena's optimizer trial after trial; you see its trials and concerns as they come. Polena then runs the setup it settles on with the backtest. Usually 5 to 20 minutes.</p>
      ${buildFields("limits")}
      <p class="error-text" id="params-error" role="alert"></p>
      <div class="actions step-next">
        <button class="button button--primary" type="submit" data-run="1" ${busy || blocked || plan.check.problems.length ? "disabled" : ""}>Save and ask Claude to build</button>
        <button class="button" type="submit">Save</button>
        <span class="hint" id="params-dirty" aria-live="polite">${agentBusy() && !claudeOnPlan() ? "Claude is busy with another plan." : ""}</span>
      </div>
    </form>`;
}

/* ----- Step 4: allocation ----- */

const VERDICTS = {
  sound: ["Sound", "Does what you set out to do, inside your limits."],
  adjust: ["Worth adjusting", "One of Claude's requests would clearly improve it."],
  rethink: ["Rethink", "Your limits or ideas cannot give a sound allocation as they stand."],
};
const SEVERITY = { high: "High", medium: "Medium", low: "Low" };
const ORDER = { high: 0, medium: 1, low: 2 };

function concernsBlock(concerns, title = null) {
  if (!concerns || !concerns.length) return "";
  const sorted = [...concerns].sort((a, b) => ORDER[a.severity] - ORDER[b.severity]);
  return `<section class="concerns-block"><h3>${esc(title || plural(concerns.length, "concern"))}</h3><ol class="concerns">${sorted
    .map(
      (c) => `<li class="concern concern--${esc(c.severity)}">
        <p class="concern-head"><span class="severity">${SEVERITY[c.severity]}</span> <strong>${esc(c.title)}</strong>${c.trial ? ` <span class="muted">trial ${c.trial}</span>` : ""}</p>
        ${c.detail ? `<p>${esc(c.detail)}</p>` : ""}
      </li>`
    )
    .join("")}</ol></section>`;
}

function describeRequest(r) {
  const c = r.change;
  if (r.kind === "idea_bounds") return `${c.title}: from ${pct(c.was[0], 0)}–${pct(c.was[1], 0)} to ${pct(c.min, 0)}–${pct(c.max, 0)}`;
  if (r.kind === "asset_classes") {
    const mix = Object.entries(c.allocation).map(([k, v]) => `${className(k)} ${pct(v, 0)}`).join(", ");
    return `Target ${mix}, tolerance ${pct(c.tolerance, 0)}`;
  }
  if (r.kind === "limits" || r.kind === "positions") {
    return Object.keys(c.was)
      .map((k) => {
        const [label, show] = LIMIT_LABELS[k] || [k, (v) => String(v)];
        return `${label} ${show(c.was[k])} to ${show(c[k])}`;
      })
      .join("; ")
      .replace(/^./, (x) => x.toUpperCase());
  }
  if (r.kind === "new_idea") return `Add “${c.title}” (${KIND[c.kind].toLowerCase()}, ${pct(c.min, 0)} to ${pct(c.max, 0)})`;
  if (r.kind === "drop_idea") return `Drop “${c.title}”`;
  return "A suggestion";
}

const share = (v) => pct(v, (v * 100) % 1 ? 1 : 0);
const LIMIT_LABELS = {
  max_position_weight: ["largest position", share],
  min_positions: ["fewest positions", String],
  max_positions: ["most positions", (v) => (v == null ? "no limit" : String(v))],
  excluded_tickers: ["never hold", (v) => v.join(", ") || "none"],
  required_tickers: ["must hold", (v) => v.join(", ") || "none"],
  spread_bps: ["bid-ask spread", (v) => `${v} bp`],
  commission_per_trade: ["commission", usd],
  min_trade_value: ["smallest order", (v) => moneyWhole.format(v)],
  tax_rate: ["tax on gains", share],
  cost_horizon_years: ["cost horizon", (v) => plural(v, "year")],
  rebalance_threshold: ["drift trigger", share],
  cash_threshold: ["cash trigger", share],
  cadence_months: ["rebalance every", (v) => plural(v, "month")],
  risk_free_rate: ["cash interest rate", (v) => pct(v, 2)],
  min_history_days: ["shortest history", (v) => `${v} trading days`],
  run_backtest: ["backtest", (v) => (v ? "on" : "off")],
  backtest_train_days: ["first fit after", (v) => `${v} trading days`],
  backtest_rebalance_days: ["re-fit every", (v) => `${v} trading days`],
};

const DECIDED = { accepted: "Accepted, and applied to your limits.", rejected: "Rejected." };

function requestsBlock(requests, decide) {
  if (!requests || !requests.length) return "";
  const items = requests
    .map((r) => {
      const actions = decide && r.decision === "open"
        ? `<div class="actions"><button class="button button--small" data-action="request-decide" data-request="${esc(r.id)}" data-decision="accepted">${r.kind === "other" ? "Noted" : "Accept"}</button>
            <button class="button button--quiet button--small" data-action="request-decide" data-request="${esc(r.id)}" data-decision="rejected">Reject</button></div>`
        : r.decision !== "open"
          ? `<p class="request-decision">${DECIDED[r.decision]}</p>`
          : "";
      return `<li class="request request--${esc(r.decision)}">
        <p class="request-head"><strong>${esc(describeRequest(r))}</strong>${r.trial ? ` <span class="muted">trial ${r.trial}</span>` : ""}</p>
        <p>${esc(r.reason)}</p>
        ${r.expected ? `<p class="concern-fix">${esc(r.expected)}</p>` : ""}
        ${actions}
      </li>`;
    })
    .join("");
  const open = requests.filter((r) => r.decision === "open").length;
  const note = decide && open
    ? `<p class="section-note">Claude cannot change your limits itself. Accepting makes the change; then build again, and Claude continues from this allocation.</p>`
    : "";
  return `<section class="requests-block"><h3>Claude asks you to change ${plural(requests.length, "limit")}</h3>${note}<ol class="requests">${items}</ol></section>`;
}

function trialsTable(trials, chosen) {
  const rows = [...trials]
    .reverse()
    .map((t) => {
      const what = t.note || (t.method ? `${STRATEGIES[t.method]}, ${plural(t.etfs, "ETF")}` : "");
      if (!t.solved) {
        return `<tr class="trial--failed"><th scope="row">${t.n}</th><td>${esc(what)}<span class="etf-name">${esc(t.error || "No portfolio")}</span></td>
          <td class="num muted" colspan="5">${t.method ? "Not solved" : "Refused"}</td></tr>`;
      }
      return `<tr ${t.n === chosen ? 'class="trial--chosen"' : ""}><th scope="row">${t.n}${t.n === chosen ? '<span class="etf-name">chosen</span>' : ""}</th>
        <td>${esc(what)}${t.backtest ? '<span class="etf-name">with backtest</span>' : ""}</td>
        <td class="num">${ratio(t.sharpe)}</td><td class="num">${pct(t.volatility)}</td>
        <td class="num">${pct(t.largest)}</td><td class="num">${t.effective == null ? "n/a" : t.effective.toFixed(1)}</td>
        <td class="num">${pct(t.turnover)}</td></tr>`;
    })
    .join("");
  return `<div class="table-wrap"><table class="trials">
    <thead><tr><th scope="col">Trial</th><th scope="col">What it tested</th><th scope="col" class="num">Sharpe</th><th scope="col" class="num">Volatility</th>
      <th scope="col" class="num">Largest</th><th scope="col" class="num">Effective positions</th><th scope="col" class="num">Turnover</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="help">Sharpe ratio and volatility are the optimizer's in-sample estimates. Effective positions is how many equal positions the weights amount to.</p>`;
}

function setupLine(setup) {
  const o = setup.objective;
  const e = setup.estimates;
  let objective = STRATEGIES[o.method];
  if (o.method === "mean_variance") objective += o.mvo_mode === "max_sharpe" ? ", highest Sharpe ratio" : `, risk aversion ${o.risk_aversion}`;
  if (o.method === "risk_parity" && o.target_volatility) objective += `, volatility target ${pct(o.target_volatility, 0)}`;
  if (o.method === "min_cvar") objective += `, worst ${pct(1 - o.cvar_confidence, 0)} of days`;
  const estimates = `${e.return_estimator === "shrunk" ? "shrunk" : "historical"} returns over ${plural(e.lookback_years, "year")}`;
  const t = setup.tighter || {};
  const tighter = [
    t.max_position_weight != null ? `largest position ${pct(t.max_position_weight, 0)}` : "",
    t.min_positions != null ? `at least ${t.min_positions} positions` : "",
    t.max_positions != null ? `at most ${t.max_positions} positions` : "",
    ...Object.entries(t.ideas || {}).map(([id, b]) => `${(ideaById(id) || { title: id }).title} ${pct(b.min, 0)} to ${pct(b.max, 0)}`),
  ].filter(Boolean);
  const sells = setup.sell_outside_ideas ? " Sells every holding that is in no idea." : "";
  return `${objective}; ${estimates}.${sells}${tighter.length ? ` Tighter than your limits: ${tighter.join(", ")}.` : ""}`;
}

function etfsBlock(build) {
  const plan = P();
  const target = plan.allocation && plan.allocation.result ? plan.allocation.result.weights.target : {};
  const held = new Set(S.portfolio.holdings.map((h) => h.ticker));
  const byIdea = {};
  build.etfs.forEach((e) => (byIdea[e.idea] = byIdea[e.idea] || []).push(e));
  const blocks = Object.entries(byIdea)
    .map(([id, etfs]) => {
      const idea = ideaById(id) || { title: id, kind: "tilt" };
      const items = etfs
        .map((e) => {
          const f = plan.facts[e.ticker];
          const facts = f
            ? [
                `Fee ${f.expense_ratio == null ? "n/a" : pct(f.expense_ratio, 2)}`,
                `size ${bigMoney(f.total_assets)}`,
                f.history_years ? `${years(f.history_years)} of history` : "",
                f.score == null ? "" : `score ${Math.round(f.score)}`,
              ].filter(Boolean).join(" · ")
            : "";
          const vetoed = e.ticker in plan.vetoed;
          return `<li class="etf etf--plain ${(target[e.ticker] || 0) > 0.0005 ? "is-chosen" : ""}">
            <div>
              <p class="etf-head"><strong>${esc(e.ticker)}</strong> ${esc(e.name || (f && f.name) || "")}
                ${held.has(e.ticker) ? '<span class="tag-held">you hold this</span>' : ""}<span class="tag-note">${esc(className(e.asset_class))}</span>
                <span class="etf-weight">${pct(target[e.ticker] || 0)}</span></p>
              ${e.why ? `<p class="why">${esc(e.why)}</p>` : ""}
              ${facts ? `<p class="facts">${esc(facts)}</p>` : ""}
              ${f && f.flags && f.flags.length ? `<p class="facts"><span class="flag">${esc(f.flags.join(". "))}.</span></p>` : ""}
              ${vetoed ? `<p class="facts"><span class="flag">Vetoed for the next build.</span></p>` : `<details class="veto"><summary>Veto</summary>
                <form class="veto-form" data-form="veto" data-ticker="${esc(e.ticker)}">
                  <label for="veto-${esc(e.ticker)}">Why, for Claude</label>
                  <input type="text" id="veto-${esc(e.ticker)}" name="note" maxlength="400" placeholder="Too small a fund; I prefer accumulating share classes.">
                  <button class="button button--small" type="submit">Keep it out of the next build</button></form></details>`}
            </div></li>`;
        })
        .join("");
      return `<section class="idea-block"><h3>${esc(idea.title)} <span class="tag-note">${KIND[idea.kind] || ""}</span></h3><ul class="etf-list">${items}</ul></section>`;
    })
    .join("");
  const vetoes = Object.entries(plan.vetoed);
  const vetoList = vetoes.length
    ? `<p class="section-note">Vetoed: ${vetoes
        .map(([t, note]) => `<strong>${esc(t)}</strong>${note ? ` (${esc(note)})` : ""} <button class="button button--quiet button--small" data-action="unveto" data-ticker="${esc(t)}">Allow again</button>`)
        .join(" ")}</p>`
    : "";
  return `<h2>The ETFs Claude chose</h2>
    <p class="section-note">Each is a candidate the optimizer may hold, including at 0%. Veto one to keep it out of the next build; Claude reads your reason.</p>
    ${blocks}${vetoList}`;
}

function holdingsNotes(build) {
  if (!build.holdings.length) return "";
  return `<h2>What happens to your holdings</h2>
    <ul class="held-list">${build.holdings.map((h) => `<li><strong>${esc(h.ticker)}</strong><p class="why">${esc(h.note)}</p></li>`).join("")}</ul>`;
}

function buildAgainForm(label, primary) {
  const busy = agentBusy() || engineOnPlan();
  const blocked = S.session && S.session.plan !== P().id;
  return `<form class="agent-form" data-form="build">
    ${buildFields("again")}
    <div class="actions"><button class="button ${primary ? "button--primary" : ""}" type="submit" ${busy || blocked || P().check.problems.length ? "disabled" : ""}>${esc(label)}</button>
      ${agentBusy() && !claudeOnPlan() ? '<span class="hint">Claude is busy with another plan.</span>' : ""}
      ${blocked ? '<span class="hint">Another plan has an open order list.</span>' : ""}</div>
  </form>`;
}

function stepAllocation() {
  const plan = P();
  if (claudeOnPlan("build")) {
    return `<div class="lead"><div class="lead-text"><h1>Claude is building the allocation</h1>
      <p>It picks ETFs for ${plural(chosenIdeas().length, "idea")}, compares objectives and tries setups on Polena's optimizer inside your limits. Concerns and requests appear here as soon as it raises them. Usually 5 to 20 minutes; you can leave this page.</p></div></div>${claudeLive()}`;
  }
  if (engineOnPlan()) {
    return `<div class="sheet-inner running" aria-busy="true"><div class="lead"><div class="lead-text"><h1>Running Claude's setup</h1>
      <p>Polena runs the setup Claude settled on once more, with the out-of-sample backtest.</p></div></div>
      <p class="stage" id="stage" role="status">${esc(S.job.stage || "Starting")}</p>
      <div class="skeleton" aria-hidden="true"><span></span><span></span><span></span><span></span></div></div>`;
  }
  const run = plan.runs.build;
  const attempt = plan.build;
  // A build that did not finish keeps what Claude found on the way; the last good one still stands.
  const build = attempt && attempt.setup ? attempt : plan.build_previous && plan.build_previous.setup ? plan.build_previous : null;
  const failedAttempt = attempt && !attempt.setup ? attempt : null;
  const engineFailed = S.job.status === "failed" && S.job.plan === plan.id;
  const failure = `${runFailure(run, "Claude's build")}
    ${engineFailed ? `<div class="notice" role="alert"><strong>Claude's setup could not be run.</strong> ${esc(S.job.error)}
      <div class="actions"><button class="button button--small" data-action="final-run">Run it again</button></div></div>` : ""}
    ${failedAttempt ? concernsBlock(failedAttempt.concerns, "Concerns Claude raised before it stopped") + requestsBlock(failedAttempt.requests, false) : ""}`;

  if (!build) {
    return `<div class="lead"><div class="lead-text"><h1>No allocation yet</h1>
        <p>Claude builds it inside your limits: it picks the ETFs, chooses the objective and tries setups on the optimizer until one holds up.</p></div></div>
      ${failure}${checkBlock(plan.check)}${buildAgainForm("Ask Claude to build", true)}`;
  }

  const session = S.session && S.session.plan === plan.id ? S.session : plan.allocation ? { ...plan.allocation, orders: [] } : null;
  const result = session && session.result;
  const detail = session && session.verdict !== "none";
  const count = session ? session.orders.length : 0;
  const [label, meaning] = VERDICTS[build.verdict];
  const stale = plan.build_stale
    ? `<div class="notice"><strong>Your limits changed since Claude built this.</strong> Build again for an allocation inside them; Claude continues from this one.</div>`
    : "";
  const lead = session
    ? sessionLead(session)
    : `<div class="lead"><div class="lead-text"><h1>Claude's setup has not been run</h1><p>Run it to see the allocation and the orders.</p></div></div>
       <div class="actions"><button class="button button--primary" data-action="final-run">Run Claude's setup</button></div>`;
  return `${lead}
    ${stale}${failure}
    <section class="review" id="claude-build">
      <h2>How Claude built it</h2>
      <p class="muted">${runFacts(build === attempt ? run : null) || ""}</p>
      <p class="review-verdict review-verdict--${esc(build.verdict)}"><strong>${label}.</strong> ${esc(meaning)}</p>
      ${build.summary ? `<p class="agent-summary">${esc(build.summary)}</p>` : ""}
      <p class="setup-line"><strong>Setup.</strong> ${esc(setupLine(build.setup))}</p>
      ${build.objective_why ? `<p>${esc(build.objective_why)}</p>` : ""}
      ${build.strengths.length ? `<h3>What holds up</h3><ul class="review-points">${build.strengths.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
      ${requestsBlock(build.requests, true)}
      ${concernsBlock(build.concerns)}
    </section>
    ${detail ? `<h2>Allocation</h2>${session.verdict === "hold" ? holdAllocation(result, plan.parameters) : sessionAllocation(result)}` : ""}
    ${detail ? sleevesTable(result.allocation.sleeves, true) : ""}
    ${detail ? `${portfolioSection(result)}${companiesSection((plan.allocation || {}).companies)}${riskSection(result)}${backtestSection(result, (plan.allocation || {}).luck)}` : ""}
    ${etfsBlock(build)}
    ${holdingsNotes(build)}
    <h2>What Claude tried</h2>
    ${build.trials.length ? trialsTable(build.trials, build.trial) : '<p class="section-note">No trial was recorded.</p>'}
    ${build === attempt ? reportBlock("build") : ""}
    <details class="agent-again" ${plan.build_stale ? "open" : ""}><summary>Build again<span>continues from this allocation</span></summary><div>${buildAgainForm("Ask Claude to build again", plan.build_stale)}</div></details>
    <div class="actions step-next">
      ${detail && S.session && S.session.plan === plan.id ? nextButton("orders", count ? `Next: ${plural(count, "order")}` : "Next: record the check", "step") : ""}
      <a class="button button--quiet" href="${planUrl("limits")}">Change your limits</a></div>`;
}

/* ----- Step 5: orders ----- */

function stepOrders() {
  const plan = P();
  if (plan.step === "done") {
    const entry = [...S.history].reverse().find((h) => h.plan === plan.id);
    return `<div class="lead"><div class="lead-text"><h1>Recorded</h1>
      <p>This plan was recorded on ${esc(fmtDate(plan.recorded))}${entry ? `: ${plural(entry.placed.length, "order")} placed, ${moneyWhole.format(entry.traded_value)} traded` : ""}. Your holdings file is updated.</p></div></div>
      <div class="actions"><button class="button button--primary" data-action="plan-new">Start a new plan</button><a class="button" href="#history">See the history</a></div>
      ${reopenBlock(plan.id)}`;
  }
  if (!S.session || S.session.plan !== plan.id) {
    return `<div class="lead"><div class="lead-text"><h1>No order list</h1><p>The order list was discarded. Run Claude's setup again from the allocation.</p></div></div>
      <div class="actions"><a class="button button--primary" href="${planUrl("allocation")}">Back to the allocation</a></div>`;
  }
  const session = S.session;
  const intro = session.orders.length
    ? `Place these at your broker and tick each one off, correcting shares or price if they differed. Recording updates your holdings.`
    : "Nothing needs trading. Record the check to schedule the next one.";
  return `<div class="lead"><div class="lead-text"><h1>${session.orders.length ? "Buy and sell" : "Nothing to trade"}</h1><p>${intro}</p></div></div>
    ${session.orders.length ? ordersTable(session) : ""}
    ${tally(session)}`;
}

/* ----- Notes ----- */

function planNotes() {
  const plan = P();
  const notes = [];
  if (["allocation", "orders"].includes(ui.step) && S.session && S.session.plan === plan.id) notes.push(sessionNotes(S.session));
  if (["research", "ideas"].includes(ui.step)) {
    notes.push(`<section class="note"><h2>Ideas are not forecasts</h2>
      <p>Themes that have already run tend to disappoint: specialized ETFs lost about 6% a year on a risk-adjusted basis in their first five years (Ben-David et al., 2023). Keep tilts small.</p></section>`);
    notes.push(`<section class="note"><h2>What Claude sees</h2><p>Polena's signals, your target allocation, the tickers you hold (no amounts), your ideas and notes. It runs in this plan's folder and may search the web and write there, nothing else.</p></section>`);
  }
  if (ui.step === "limits") {
    notes.push(`<section class="note"><h2>Yours and Claude's</h2><p>Yours: the ideas and everything on this page. Claude's: the ETFs for each idea, the objective (mean-variance, risk parity or minimum CVaR) and its settings, the estimates, and whether to sell holdings that fit no idea. Claude may tighten a limit for a trial; Polena refuses any setup that loosens one.</p></section>`);
  }
  if (ui.step === "allocation" && (plan.build || claudeOnPlan("build"))) {
    notes.push(`<section class="note"><h2>What Claude sees</h2><p>Your ideas and notes, your limits, the tickers you hold with their weights, and each trial's result. Trades and costs go as shares of the portfolio with its size as a band, never in dollars. It reaches the optimizer through Polena, on this machine only.</p></section>`);
    notes.push(`<section class="note"><h2>In-sample figures</h2><p>Every trial is fitted and measured on the same past data, so its figures flatter it. The out-of-sample backtest of the final setup is the check.</p></section>`);
  }
  notes.push(`<section class="note"><h2>Saved</h2><p>Every step is saved as you go; come back to it from Plans. Folder: <span class="path">${esc(plan.folder)}</span>.</p></section>`);
  return notes.join("");
}

/* ----- Plans list ----- */

function renderPlans() {
  const plans = S.plans;
  const latest = plans.find((p) => p.ideas > 0);
  const legacy = S.session && !S.session.plan;
  const rows = plans
    .map((p) => {
      const where = p.step === "done" ? `Recorded ${fmtDate(p.recorded)}` : `At ${STEP_LABEL[p.step]}`;
      const ideas = p.selected.length ? p.selected.join(", ") : p.ideas ? plural(p.ideas, "idea") + ", none selected" : "No ideas yet";
      return `<li class="plan-row"><a href="#plan/${esc(p.id)}">
        <strong>${esc(planDate(p))}</strong><span class="plan-where">${esc(where)}</span>
        <span class="plan-ideas">${esc(ideas)}</span></a></li>`;
    })
    .join("");
  return `<div class="work"><div class="sheet">
    <div class="lead"><div class="lead-text"><h1>Plans</h1>
      <p>A plan goes from research to orders: Claude researches the trends, you pick the ideas and set the limits, Claude builds the allocation on Polena's optimizer inside them, and you place the trades. Each step is saved in the plan's folder, so you can stop and come back.</p></div></div>
    ${legacy ? `<div class="notice"><strong>An order list from ${esc(fmtDate(S.session.created))} is still open.</strong> It was made before plans. <a href="#session">Record or discard it</a>.</div>` : ""}
    <div class="actions">
      <button class="button button--primary" data-action="plan-new">Start a new plan</button>
      ${latest ? `<button class="button" data-action="plan-reuse">New plan from the latest research</button>` : ""}
    </div>
    ${plans.length ? `<h2>Your plans</h2><ol class="plan-list">${rows}</ol>` : `<p class="empty"><strong>No plans yet</strong>Start one; the first step is Claude's research.</p>`}
  </div>
  <aside class="shoulder" aria-label="Notes"><section class="note"><h2>Where plans live</h2><p>One folder per plan in <span class="path">${esc(S.plans_folder)}</span>, with Claude's reports, notes, trials and every step's choices.</p></section></aside></div>`;
}

function renderPlanView() {
  const plan = P();
  if (!plan) {
    return `<div class="sheet"><h1>That plan is not there</h1><p><a href="#plans">See all plans</a></p></div>`;
  }
  const body = {
    research: stepResearch,
    ideas: stepIdeas,
    limits: stepLimits,
    allocation: stepAllocation,
    orders: stepOrders,
  }[ui.step]();
  return `<p class="plan-head"><a href="#plans">Plans</a> / Plan of ${esc(planDate(plan))}</p>
  <div class="work">
    <div class="sheet sheet--plan">
      ${stepNav()}${body}
    </div>
    <aside class="shoulder" aria-label="Notes">${planNotes()}</aside>
  </div>`;
}

function renderLegacySession() {
  if (!S.session) return `<div class="sheet"><h1>No open order list</h1><p><a href="#plans">Back to plans</a></p></div>`;
  return renderSession();
}

/* ---------- Signals ---------- */

function regimeTable(r) {
  const rows = r.components
    .map(
      (c) => `<tr><th scope="row">${esc(c.name)}<span class="etf-name">${esc(c.pair)}</span></th>
        <td>${esc(c.direction ? className(c.direction) : "n/a")}</td>
        <td class="num muted">${c.trend == null ? "n/a" : signedPct(c.trend)}</td>
        <td class="reading">${esc(c.reading)}</td></tr>`
    )
    .join("");
  return `<h3>Macro regime: ${esc(r.regime)}</h3>
    <p class="section-note">${esc(r.summary)} ${esc(r.posture)}</p>
    <div class="table-wrap"><table class="signals">
      <thead><tr><th scope="col">Signal</th><th scope="col">Direction</th><th scope="col" class="num">6 against 12 mo</th><th scope="col">What it says</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

function themesTable(entry) {
  if (!entry) return "";
  const rows = entry.rows
    .map((t) => {
      const ret = (k) => (t.returns && t.returns[k] != null ? signedPct(t.returns[k]) : "n/a");
      return `<tr>
        <th scope="row"><span class="swatch" data-line="${lineOf(t.asset_class)}"></span>${esc(t.name)}<span class="etf-name">${esc(t.proxy)} · ${esc(className(t.asset_class))}</span></th>
        <td class="num">${ret("1m")}</td><td class="num">${ret("3m")}</td><td class="num">${ret("6m")}</td>
        <td>${esc(t.stage)}</td></tr>`;
    })
    .join("");
  return `<h3>Themes</h3>
    <p class="section-note">Each theme measured by one ETF, strongest trend first, adjusted for volatility. Stretched marks prices far above their 200-day average.</p>
    <div class="table-wrap"><table class="themes">
      <thead><tr><th scope="col">Theme</th><th scope="col" class="num">1 mo</th><th scope="col" class="num">3 mo</th><th scope="col" class="num">6 mo</th><th scope="col">Stage</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

/* ---------- Parameters form ---------- */

const splitTickers = (text) =>
  text
    .split(/[\s,;]+/)
    .map((t) => t.trim().toUpperCase())
    .filter(Boolean);

function syncParamsForm() {
  const form = $("#params-form");
  if (!form) return;
  let total = 0;
  form.querySelectorAll(".alloc-row").forEach((row) => {
    $(".swatch", row).dataset.line = lineOf($('[name="alloc-name"]', row).value);
    total += parseFloat($('[name="alloc-weight"]', row).value) || 0;
  });
  const totalLine = $("#alloc-total");
  const rounded = Math.round(total * 100) / 100;
  totalLine.textContent =
    Math.abs(rounded - 100) < 0.05 ? "Adds up to 100%." : `Adds up to ${rounded}%. It must add up to 100%.`;
  totalLine.classList.toggle("error-text", Math.abs(rounded - 100) >= 0.05);
}

function readParamsForm(form) {
  const settings = { allocation: {} };
  form.querySelectorAll(".alloc-row").forEach((row) => {
    const name = $('[name="alloc-name"]', row).value.trim();
    const weight = parseFloat($('[name="alloc-weight"]', row).value);
    settings.allocation[name] = (settings.allocation[name] || 0) + (Number.isFinite(weight) ? weight : 0) / 100;
  });
  for (const element of form.elements) {
    const name = element.name;
    if (!name || name.startsWith("alloc-") || name.startsWith("idea-") || ["note", "model", "budget"].includes(name)) continue;
    if (name === "excluded_tickers" || name === "required_tickers") {
      settings[name] = [...new Set(splitTickers(element.value))];
    } else if (element.type === "checkbox") {
      settings[name] = element.checked;
    } else if (element.tagName === "SELECT") {
      settings[name] = name === "cadence_months" ? Number(element.value) : element.value;
    } else if (element.value === "") {
      settings[name] = null;
    } else {
      const value = parseFloat(element.value);
      settings[name] = "percent" in element.dataset ? value / 100 : value;
    }
  }
  return settings;
}

/* ---------- Render ---------- */

function route() {
  const [section, id, step] = location.hash.slice(1).split("/");
  if (section === "history" || section === "session" || section === "track") return { view: section };
  if (section === "plan" && id) return { view: "plan", plan: id, step: step || null };
  return { view: "plans" };
}

function render() {
  const r = route();
  ui.view = r.view;
  document.querySelectorAll(".nav a").forEach((link) => {
    const current = link.dataset.view === (["history", "track"].includes(r.view) ? r.view : "plans");
    if (current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  $("#band-status").textContent = bandStatus();
  renderRoute();

  const view = $("#view");
  if (r.view === "history") {
    view.innerHTML = renderHistory();
    document.title = "History · Polena";
  } else if (r.view === "track") {
    view.innerHTML = renderTrack();
    document.title = "Track record · Polena";
  } else if (r.view === "session") {
    view.innerHTML = renderLegacySession();
    document.title = "Order list · Polena";
  } else if (r.view === "plan") {
    const plan = P();
    if (plan) {
      const reached = Math.min(stepAt(plan.step), PLAN_STEPS.length - 1);
      const wanted = PLAN_STEPS.findIndex(([key]) => key === r.step);
      ui.step = PLAN_STEPS[wanted === -1 || wanted > reached ? reached : wanted][0];
    }
    view.innerHTML = renderPlanView();
    document.title = plan ? `${STEP_LABEL[ui.step]} · Plan · Polena` : "Polena";
    if (plan && ui.step === "limits") syncParamsForm();
    if (plan && ui.step === "research" && A().available && !A().catalog && !ui.skillsTried) loadSkills();
    const open = $("details[data-report][open]");
    if (open) loadReport(open.dataset.report);
  } else {
    view.innerHTML = renderPlans();
    document.title = "Plans · Polena";
  }
}

const stateUrl = () => {
  const r = route();
  return r.view === "plan" ? `/api/state?plan=${encodeURIComponent(r.plan)}` : "/api/state";
};

async function setView() {
  const r = route();
  const planChanged = r.view === "plan" && (!S || !S.plan || S.plan.id !== r.plan);
  if (planChanged || !S) {
    if (planChanged) {
      ui.skills = null;
      ui.report = null;
    }
    try {
      S = await api("GET", stateUrl());
    } catch (error) {
      showUnreachable(error);
      return;
    }
    watch();
  }
  ui.confirmDiscard = false;
  ui.sessionError = "";
  render();
  if (r.view === "track" && S.track.stale) refreshTrack();
  $("#work").focus({ preventScroll: true });
  window.scrollTo({ top: 0 });
}

function go(hash) {
  if (location.hash === hash) render();
  else location.hash = hash;
}

/* One poll while Claude or the optimizer works; the page updates in place. */
function watch() {
  clearInterval(ui.pollTimer);
  const busy = () => S.job.status === "running" || agentBusy();
  if (!busy()) return;
  const was = { agent: agentBusy(), job: S.job.status === "running" };
  ui.pollTimer = setInterval(async () => {
    try {
      S = await api("GET", stateUrl());
      ui.pollFailures = 0;
    } catch (error) {
      ui.pollFailures += 1;
      if (ui.pollFailures >= 5) {
        clearInterval(ui.pollTimer);
        showUnreachable(error);
      }
      return;
    }
    const agentDone = was.agent && !agentBusy();
    const jobDone = was.job && S.job.status !== "running";
    if (agentDone || jobDone) {
      clearInterval(ui.pollTimer);
      render();
      if (agentDone) {
        const kind = { build: ["Claude's build", "is"] }[A().job.kind] || ["Claude's research", "is"];
        toast(A().job.status === "failed" ? `${kind[0]} did not finish. The reason is on the page.` : `${kind[0]} ${kind[1]} in.`);
      }
      if (jobDone) {
        const verdict = P() && P().allocation ? P().allocation.verdict : null;
        toast(
          S.job.status === "failed"
            ? "The optimization did not finish."
            : verdict === "none"
              ? "The optimizer found no portfolio. The reason is on the page."
              : "The allocation is ready."
        );
      }
      watch();
      return;
    }
    const live = $("#agent-live");
    if (live && agentBusy()) live.outerHTML = claudeLive();
    const stage = $("#stage");
    if (stage) stage.textContent = S.job.stage || "Starting";
    $("#band-status").textContent = bandStatus();
  }, 1500);
}

function showUnreachable(error) {
  $("#view").innerHTML = `<div class="sheet"><h1>Polena is not reachable</h1><p role="alert">${esc(error.message)} The server has stopped. Start it again with <code>just web</code>, then reload this page.</p></div>`;
}

async function act(run, failure, { quiet = false } = {}) {
  const focused = document.activeElement && document.activeElement.id;
  try {
    S = await run();
    if (quiet) {
      const nav = $(".steps");
      if (nav && P()) nav.outerHTML = stepNav();
    } else {
      render();
      if (focused && document.getElementById(focused)) document.getElementById(focused).focus({ preventScroll: true });
    }
    watch();
    return true;
  } catch (error) {
    toast(failure ? `${failure} ${error.message}` : error.message);
    return false;
  }
}

/* Notes are saved when a field loses focus; an action waits for that save. */
function saving(promise) {
  ui.saving = Promise.resolve(ui.saving).then(() => promise);
  return promise;
}

async function loadSkills(refresh = false) {
  if (ui.skillsLoading) return;
  ui.skillsLoading = true;
  try {
    const next = await api("POST", `/api/research/skills${refresh ? "?refresh=true" : ""}`);
    S.agent = next.agent;
    if (refresh) toast(`${plural(catalog().length, "skill")} installed.`);
  } catch (error) {
    toast(`Could not read the installed skills. ${error.message}`);
  } finally {
    ui.skillsLoading = false;
    ui.skillsTried = true;
  }
  refreshSkillPicker(document.activeElement === $("#skill-search") ? true : false);
}

/* ---------- Events ---------- */

const planApi = (method, path, body) => api(method, `/api/plans/${P().id}${path}`, body);

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const action = button.dataset.action;

  if (action === "track-refresh") {
    refreshTrack();
    return;
  }
  if (action === "plan-reopen") {
    button.disabled = true;
    const id = button.dataset.plan;
    try {
      S = await api("POST", `/api/plans/${id}/reopen`);
    } catch (error) {
      toast(`The plan was not reopened. ${error.message}`);
      button.disabled = false;
      return;
    }
    go(`#plan/${id}/allocation`);
    watch();
    toast("Reopened. Polena runs Claude's setup on your holdings as they are now.");
    return;
  }
  if (action === "plan-new" || action === "plan-reuse") {
    button.disabled = true;
    try {
      S = await api("POST", "/api/plans", action === "plan-reuse" ? { reuse: true } : {});
    } catch (error) {
      toast(`No plan was created. ${error.message}`);
      button.disabled = false;
      return;
    }
    ui.skills = null;
    ui.report = null;
    go(`#plan/${S.plan.id}/${S.plan.step}`);
  } else if (action === "step") {
    button.disabled = true;
    await ui.saving;
    const step = button.dataset.step;
    if (await act(() => planApi("POST", "/step", { step }), "Could not go on.")) go(planUrl(step));
    else button.disabled = false;
  } else if (action === "claude-stop") {
    button.disabled = true;
    await act(() => planApi("DELETE", "/run"), "Could not stop it.");
  } else if (action === "research-revise") {
    button.disabled = true;
    await ui.saving;
    if (await act(() => planApi("POST", "/research", { revise: true }), "Claude did not start."))
      toast("Claude is revising the ideas. You can leave this page; it keeps going.");
  } else if (action === "request-decide") {
    button.disabled = true;
    const decision = button.dataset.decision;
    const ok = await act(() => planApi("PATCH", `/requests/${button.dataset.request}`, { decision }), "The decision was not saved.");
    if (ok) toast(decision === "accepted" ? "Applied to your limits. Build again when you are ready." : "Rejected.");
    else button.disabled = false;
  } else if (action === "unveto") {
    button.disabled = true;
    if (await act(() => planApi("DELETE", `/vetoes/${encodeURIComponent(button.dataset.ticker)}`), "Not saved."))
      toast(`${button.dataset.ticker} may be used again.`);
  } else if (action === "final-run") {
    button.disabled = true;
    if (!(await act(() => planApi("POST", "/build/run"), "Claude's setup did not run."))) button.disabled = false;
  } else if (action === "discard") {
    ui.confirmDiscard = true;
    $("#tally").outerHTML = tally(S.session);
    $('[data-action="discard-confirm"]').focus();
  } else if (action === "discard-cancel") {
    ui.confirmDiscard = false;
    $("#tally").outerHTML = tally(S.session);
    $('[data-action="discard"]').focus();
  } else if (action === "discard-confirm") {
    ui.confirmDiscard = false;
    const planId = S.session && S.session.plan;
    if (await act(() => api("DELETE", `/api/session`))) {
      if (planId && P() && P().id === planId) go(planUrl("allocation"));
      else if (!planId) go("#plans");
    }
  } else if (action === "record") {
    button.disabled = true;
    const placed = S.session.orders.filter((o) => o.placed).length;
    const fromPlan = Boolean(S.session.plan);
    const keep = Boolean(button.dataset.keep);
    ui.newStop = true;
    ui.sessionError = "";
    try {
      S = await api("POST", "/api/session/record", { keep_rest: keep });
    } catch (error) {
      ui.newStop = false;
      ui.sessionError = `The session was not recorded. ${error.message}`;
      $("#tally").outerHTML = tally(S.session);
      return;
    }
    if (fromPlan) render();
    else go("#history");
    window.scrollTo({ top: 0, behavior: "smooth" });
    toast(
      keep
        ? `Recorded ${plural(placed, "order")}; holdings updated. ${plural(S.session.orders.length, "order")} still open.`
        : placed
        ? `Recorded. Holdings updated with ${plural(placed, "order")}; next stop ${fmtDate(S.schedule.next_due)}.`
        : `Recorded with no trades; next stop ${fmtDate(S.schedule.next_due)}.`
    );
  } else if (action === "jump-orders") {
    event.preventDefault();
    $("#orders").scrollIntoView({ behavior: "smooth", block: "start" });
  } else if (action === "alloc-add") {
    const used = [...document.querySelectorAll('[name="alloc-name"]')].map((element) => element.value);
    const free = ASSET_CLASSES.find((c) => !used.includes(c));
    if (!free) {
      toast("Every asset class is already in the allocation.");
      return;
    }
    $("#alloc-rows").insertAdjacentHTML("beforeend", allocationRow(free, 0));
    const rows = document.querySelectorAll(".alloc-row");
    $('[name="alloc-weight"]', rows[rows.length - 1]).focus();
    syncParamsForm();
    $("#params-dirty").textContent = "Unsaved changes.";
  } else if (action === "alloc-remove") {
    button.closest(".alloc-row").remove();
    syncParamsForm();
    $("#params-dirty").textContent = "Unsaved changes.";
  } else if (action === "skill-add") {
    addSkill(button.dataset.skill);
  } else if (action === "skill-remove") {
    ui.skills = skillDraft().filter((n) => n !== button.dataset.skill);
    refreshSkillPicker(false);
    $("#skill-search").focus();
  } else if (action === "skills-reload") {
    button.disabled = true;
    await loadSkills(true);
  }
});

document.addEventListener(
  "toggle",
  (event) => {
    const details = event.target;
    if (!(details instanceof HTMLDetailsElement) || !details.dataset.report) return;
    const key = details.dataset.report;
    if (details.open) {
      if (!ui.report || ui.report.key !== key) ui.report = { key, html: "" };
      loadReport(key);
    } else if (ui.report && ui.report.key === key) {
      ui.report = null;
    }
  },
  true
);

document.addEventListener("change", async (event) => {
  const target = event.target.closest("[data-action-change]");
  if (!target || !P()) return;
  const kind = target.dataset.actionChange;
  const ideaId = target.dataset.idea;
  if (kind === "idea-status") {
    const card = target.closest(".idea");
    if (card) card.className = `idea idea--${target.value}`;
    await saving(act(() => planApi("PATCH", `/ideas/${ideaId}`, { status: target.value }), "The decision was not saved."));
  } else if (kind === "idea-feedback") {
    await saving(act(() => planApi("PATCH", `/ideas/${ideaId}`, { feedback: target.value }), "The note was not saved.", { quiet: true }));
  } else if (kind === "plan-feedback") {
    await saving(act(() => planApi("PUT", "/feedback", { feedback: target.value }), "The note was not saved.", { quiet: true }));
  }
});

document.addEventListener("change", async (event) => {
  const row = event.target.closest(".orders tr[data-ticker]");
  if (!row) return;
  const ticker = row.dataset.ticker;
  const order = S.session.orders.find((o) => o.ticker === ticker);
  const sharesInput = $('[data-field="fill_shares"]', row);
  const priceInput = $('[data-field="fill_price"]', row);
  const fillShares = parseFloat(sharesInput.value);
  const fillPrice = parseFloat(priceInput.value);
  const valid = fillShares > 0 && fillPrice > 0;
  sharesInput.setAttribute("aria-invalid", String(!(fillShares > 0)));
  priceInput.setAttribute("aria-invalid", String(!(fillPrice > 0)));
  const placedBox = $('[data-field="placed"]', row);
  if (!valid) {
    placedBox.checked = order.placed;
    ui.sessionError = `${ticker}: shares and price must be above zero. Nothing was saved for this order.`;
    $("#tally").outerHTML = tally(S.session);
    return;
  }
  const update = { placed: placedBox.checked, fill_shares: fillShares, fill_price: fillPrice };
  try {
    const next = await api("PATCH", `/api/session/orders/${encodeURIComponent(ticker)}`, update);
    S = { ...next, plan: S.plan };
    ui.sessionError = "";
    row.classList.toggle("is-placed", update.placed);
    $(".value", row).textContent = money.format(fillShares * fillPrice);
    $("#tally").outerHTML = tally(S.session);
  } catch (error) {
    placedBox.checked = order.placed;
    sharesInput.value = order.fill_shares;
    priceInput.value = order.fill_price.toFixed(2);
    ui.sessionError = `${ticker} was not saved. ${error.message}`;
    $("#tally").outerHTML = tally(S.session);
  }
});

document.addEventListener("input", (event) => {
  if (event.target.id === "skill-search") {
    ui.skillActive = 0;
    refreshSkillPicker(true);
    return;
  }
  if (!event.target.closest("#params-form")) return;
  syncParamsForm();
  $("#params-dirty").textContent = "Unsaved changes.";
});

document.addEventListener("keydown", (event) => {
  if (event.target.id !== "skill-search") return;
  const count = (ui.skillOptions || []).length;
  const open = $("#skill-options") && !$("#skill-options").hidden;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (!open) {
      ui.skillActive = 0;
      refreshSkillPicker(true);
      return;
    }
    if (!count) return;
    ui.skillActive = (ui.skillActive + (event.key === "ArrowDown" ? 1 : count - 1)) % count;
    refreshSkillPicker(true);
    document.getElementById(`skill-opt-${ui.skillActive}`)?.scrollIntoView({ block: "nearest" });
  } else if (event.key === "Enter") {
    event.preventDefault();
    if (open && count) addSkill(ui.skillOptions[ui.skillActive]);
  } else if (event.key === "Escape" && open) {
    event.preventDefault();
    refreshSkillPicker(false);
  } else if (event.key === "Backspace" && !event.target.value && skillDraft().length) {
    ui.skills = skillDraft().slice(0, -1);
    refreshSkillPicker(true);
  }
});

document.addEventListener("focusin", (event) => {
  if (event.target.id === "skill-search") refreshSkillPicker(true);
});

document.addEventListener("focusout", (event) => {
  if (event.target.id === "skill-search")
    setTimeout(() => {
      if (document.activeElement !== $("#skill-search")) refreshSkillPicker(false);
    }, 120);
});

document.addEventListener("mousedown", (event) => {
  const option = event.target.closest("#skill-options [role=option]");
  if (!option) return;
  event.preventDefault(); // keep focus in the search box
  addSkill(option.dataset.skill);
});

const buildBody = (form) => {
  const values = Object.fromEntries(new FormData(form));
  return { note: values.note || "", model: values.model, budget: parseFloat(values.budget) };
};

/* The limits form saves the owner's limits and each idea's bounds; with run, Claude builds next. */
async function submitParams(form, run) {
  const error = $("#params-error");
  try {
    S = await planApi("PUT", "/limits", readParamsForm(form));
    for (const row of form.querySelectorAll("tr[data-idea]")) {
      const idea = ideaById(row.dataset.idea);
      const min = parseFloat($('[name="idea-min"]', row).value) / 100;
      const max = parseFloat($('[name="idea-max"]', row).value) / 100;
      if (!(min >= 0) || !(max >= 0)) throw new Error(`${idea.title}: enter both limits as percentages.`);
      if (Math.abs(min - idea.min) > 1e-9 || Math.abs(max - idea.max) > 1e-9) {
        S = await planApi("PATCH", `/ideas/${idea.id}`, { min, max });
      }
    }
  } catch (failure) {
    error.textContent = failure.message;
    return;
  }
  error.textContent = "";
  if (!run) {
    render();
    toast("Limits saved.");
    return;
  }
  if (await act(() => planApi("POST", "/build", buildBody(form)), "Saved, but Claude did not start.")) {
    go(planUrl("allocation"));
    toast("Claude is building. You can leave this page; it keeps going.");
  }
}

document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  if (form.id === "cash-form") {
    const cash = parseFloat(form.elements.cash.value);
    if (!(cash >= 0)) {
      toast("Cash must be zero or more.");
      return;
    }
    if (await act(() => api("PUT", "/api/portfolio/cash", { cash }).then(() => api("GET", stateUrl()))))
      toast(`Cash set to ${money.format(cash)}.`);
  } else if (form.id === "params-form") {
    await submitParams(form, Boolean(event.submitter && event.submitter.dataset.run));
  } else if (form.dataset.form === "research") {
    const values = Object.fromEntries(new FormData(form));
    const body = { focus: values.focus, model: values.model, budget: parseFloat(values.budget), skills: skillDraft() };
    if (await act(() => planApi("POST", "/research", body), "Claude did not start.")) {
      ui.skills = null;
      window.scrollTo({ top: 0 });
      toast("Claude is researching. You can leave this page; it keeps going.");
    }
  } else if (form.dataset.form === "build") {
    if (await act(() => planApi("POST", "/build", buildBody(form)), "Claude did not start.")) {
      window.scrollTo({ top: 0 });
      toast("Claude is building. You can leave this page; it keeps going.");
    }
  } else if (form.dataset.form === "veto") {
    const ticker = form.dataset.ticker;
    if (await act(() => planApi("POST", "/vetoes", { ticker, note: form.elements.note.value }), `${ticker} was not vetoed.`))
      toast(`${ticker} stays out of the next build.`);
  }
});

window.addEventListener("hashchange", setView);
window.matchMedia("(max-width: 40rem)").addEventListener("change", () => S && renderRoute());

setView();
