// 總覽：指標、淨利怎麼來的、要注意的事、權益和回撤。

import {
  count,
  el,
  holding,
  minute,
  money,
  percent,
  pnlTable,
  ratio,
  signed,
} from "./dom.js";
import { drawEquity } from "./equity_chart.js";
import { explain } from "./help.js";
import { nameOf, text } from "./text.js";

const SHOWN_ALERTS = 5;
// 紀錄裡的名字 -> 畫面上的；自己多寫的規則沒列在這裡，照紀錄裡的顯示
const ALERT_KINDS = {
  reduce_only: "reduce_only",
  halt: "halt",
  flatten: "flatten",
  stuck: "stuck",
  trade_issue: "trade_issue",
};
const ALERT_RULES = { margin: "margin", daily_loss: "daily_loss" };

export async function renderOverview(page, run, signal) {
  const alerts = el("div");
  const chart = el("section", { class: "card" }, el("p", { class: "muted" }, text("loading")));
  page.append(tiles(run.metrics), alerts, chart, costs(run.metrics));

  const url = `api/runs/${encodeURIComponent(run.name)}`;
  const read = async (path) => (await fetch(`${url}/${path}`, { signal })).json();
  try {
    const [found, curve] = await Promise.all([read("alerts"), read("equity")]);
    if (found.length) alerts.replaceWith(alertCard(found));
    drawEquity(chart, curve, run.settings.initial_capital, signal);
  } catch (error) {
    if (!signal.aborted) chart.replaceChildren(el("p", {}, text("no_equity", error.message)));
  }
}

function tiles(m) {
  const t = m.trips;
  // `note` 是相關的數字；這個詞的意思滑鼠移過去才顯示
  const tile = (name, value, note = "") =>
    explain(
      el(
        "div",
        { class: "tile" },
        el("div", { class: "muted" }, el("span", { class: "term" }, text(name))),
        el("div", { class: "value" }, value),
        el("div", { class: "small muted" }, note),
      ),
      name,
    );
  return el(
    "div",
    { class: "tiles" },
    tile(
      "net_pnl",
      signed(m.return_rate, percent),
      text("amount", money(m.net_pnl)),
    ),
    tile(
      "max_drawdown",
      percent(m.max_drawdown_rate),
      text("amount", money(m.max_drawdown)),
    ),
    tile("sharpe", ratio(m.sharpe)),
    tile("sortino", ratio(m.sortino)),
    tile("win_rate", percent(t.win_rate), text("trip_count", count(t.count))),
    tile("payoff_ratio", ratio(t.payoff_ratio)),
    tile("profit_factor", ratio(t.profit_factor)),
    tile(
      "average_pnl",
      signed(t.average_pnl, (x) => (x === null ? money(x) : text("amount", money(x)))),
    ),
    tile("losing_streak", text("trip_count", count(t.max_losing_streak))),
    tile("average_holding", holding(t.average_holding)),
    tile(
      "days_in_market",
      count(m.days_in_market),
      text("total_days", count(m.days)),
    ),
  );
}

function costs(m) {
  const rows = [
    ["before_costs", m.before_costs],
    ["slippage", m.slippage === null ? null : -m.slippage],
    ["commission", -m.commission],
    ["tax", -m.tax],
    ["net_pnl", m.net_pnl],
  ];
  return el(
    "section",
    { class: "card" },
    el("h3", {}, text("costs_title")),
    pnlTable(
      [],
      rows
        .filter(([, pnl]) => pnl !== null)
        .map(([name, pnl]) => ({ name: text(name), pnl, cells: [] })),
    ),
  );
}

function alertCard(alerts) {
  const rest = alerts.slice(SHOWN_ALERTS);
  return el(
    "section",
    { class: "card" },
    el("h3", {}, text("alerts_title")),
    alertTable(alerts.slice(0, SHOWN_ALERTS)),
    rest.length
      ? el("details", {}, el("summary", {}, text("more_alerts", rest.length)), alertTable(rest))
      : null,
  );
}

function alertTable(alerts) {
  const row = (a) =>
    el(
      "tr",
      {},
      el(
        "td",
        {},
        el("span", { class: `icon ${a.level}` }, a.level === "error" ? "✖" : "▲"),
        text(a.level),
      ),
      el("td", {}, minute(a.dt)),
      el("td", {}, a.contract),
      el("td", {}, nameOf(ALERT_KINDS, a.kind)),
      el("td", {}, nameOf(ALERT_RULES, a.rule)),
      el("td", {}, a.detail),
    );
  const headers = ["time", "contract", "kind", "rule", "detail"].map((name) => text(name));
  return el(
    "div",
    { class: "table-scroll" },
    el(
      "table",
      { class: "data alerts" },
      el("thead", {}, el("tr", {}, ...["", ...headers].map((h) => el("th", {}, h)))),
      el("tbody", {}, ...alerts.map(row)),
    ),
  );
}
