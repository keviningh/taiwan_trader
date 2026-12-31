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
import { text } from "./text.js";

const SHOWN_ALERTS = 5;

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
  const tile = (name, value, note = text(`${name}_note`)) =>
    el(
      "div",
      { class: "tile" },
      el("div", { class: "muted" }, text(name)),
      el("div", { class: "value" }, value),
      el("div", { class: "small muted" }, note),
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
      text("max_drawdown_note", money(m.max_drawdown)),
    ),
    tile("sharpe", ratio(m.sharpe)),
    tile("sortino", ratio(m.sortino)),
    tile("win_rate", percent(t.win_rate), text("trip_count", count(t.count))),
    tile("payoff_ratio", ratio(t.payoff_ratio)),
    tile("profit_factor", ratio(t.profit_factor)),
    tile("average_pnl", signed(t.average_pnl, money)),
    tile("losing_streak", text("trip_count", count(t.max_losing_streak))),
    tile("average_holding", holding(t.average_holding)),
    tile(
      "days_in_market",
      count(m.days_in_market),
      text("days_in_market_note", count(m.days)),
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
  const line = (a) =>
    el(
      "div",
      { class: "alert" },
      el(
        "span",
        {},
        el("span", { class: `icon ${a.level}` }, a.level === "error" ? "✖" : "▲"),
        text(a.level),
      ),
      el("span", {}, minute(a.dt)),
      el("span", { class: "muted" }, a.contract),
      el("span", {}, `${a.kind}: ${a.detail}`),
    );
  const rest = alerts.slice(SHOWN_ALERTS);
  return el(
    "section",
    { class: "card" },
    el("h3", {}, text("alerts_title")),
    ...alerts.slice(0, SHOWN_ALERTS).map(line),
    rest.length
      ? el("details", {}, el("summary", {}, text("more_alerts", rest.length)), ...rest.map(line))
      : null,
  );
}
