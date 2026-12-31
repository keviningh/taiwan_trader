// 總覽：指標、淨利怎麼來的、要注意的事、權益和回撤。

import { read } from "./api.js";
import { el, minute, pnlTable } from "./dom.js";
import { drawEquity } from "./equity_chart.js";
import { explain } from "./help.js";
import { METRICS } from "./metric_list.js";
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

  try {
    const [found, curve] = await Promise.all([
      read(run, "alerts", signal),
      read(run, "equity", signal),
    ]);
    if (found.length) alerts.replaceWith(alertCard(found));
    drawEquity(chart, curve, run.settings.initial_capital, signal);
  } catch (error) {
    if (!signal.aborted) chart.replaceChildren(el("p", {}, text("no_equity", error.message)));
  }
}

function tiles(m) {
  // `note` 是相關的數字；這個詞的意思滑鼠移過去才顯示
  const tile = ([name, { value, write, note }]) =>
    explain(
      el(
        "div",
        { class: "tile" },
        el("div", { class: "muted" }, el("span", { class: "term" }, text(name))),
        el("div", { class: "value" }, write(value(m))),
        el("div", { class: "small muted" }, note ? note(m) : ""),
      ),
      name,
    );
  const shown = Object.entries(METRICS).filter(([name]) => name !== "trips"); // 寫在勝率底下
  return el("div", { class: "tiles" }, ...shown.map(tile));
}

function costs(m) {
  const difference = m.fill_difference ?? null; // 舊的紀錄沒有這一項
  const rows = [
    ["before_costs", m.before_costs],
    ["fill_difference", difference === null ? null : -difference],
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
        .map(([name, pnl]) => ({ name: costName(name), pnl, cells: [] })),
    ),
  );
}

/** 成交價差跟設定的滑價容易搞混，加上說明。 */
function costName(name) {
  if (name !== "fill_difference") return text(name);
  return explain(el("span", { class: "term" }, text(name)), name);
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
