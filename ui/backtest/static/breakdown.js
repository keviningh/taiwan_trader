// 交易分類：同一批來回照四種分法各分一次，每一組算一樣的統計。

import { count, el, holding, money, percent, pnlTable, ratio } from "./dom.js";
import { explain } from "./help.js";
import { nameOf, text } from "./text.js";

// 四種分法，和裡面要換成人話的組名；其他的照紀錄裡寫的
const GROUPINGS = {
  side: { long: "long", short: "short" },
  section: { day: "day", night: "night" },
  exit_tag: { "": "no_tag" },
  month: {},
};
const HEADERS = [
  "trips",
  "win_rate",
  "payoff_ratio",
  "profit_factor",
  "average_pnl",
  "losing_streak",
  "average_holding",
];

const header = (name) => explain(el("span", { class: "term" }, text(name)), name);

export function renderBreakdown(page, run) {
  const { breakdown, trips } = run.metrics;
  if (!breakdown) {
    page.append(el("p", {}, text("old_run")));
    return;
  }
  if (!trips.count) {
    page.append(el("p", {}, text("no_trips")));
    return;
  }
  for (const [grouping, names] of Object.entries(GROUPINGS)) {
    const rows = Object.entries(breakdown[grouping]).map(([name, t]) => ({
      name: nameOf(names, name),
      pnl: t.total_pnl,
      cells: [
        count(t.count),
        percent(t.win_rate),
        ratio(t.payoff_ratio),
        ratio(t.profit_factor),
        money(t.average_pnl),
        count(t.max_losing_streak),
        holding(t.average_holding),
      ],
    }));
    page.append(
      el(
        "section",
        { class: "card" },
        el("h3", {}, text(grouping)),
        pnlTable(HEADERS.map(header), rows),
      ),
    );
  }
}
