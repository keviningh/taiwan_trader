// 比較：好幾次回測並排，一次一欄。設定只列不一樣的。

import { read } from "./api.js";
import { el, minute, paramsText } from "./dom.js";
import { explain } from "./help.js";
import { METRICS } from "./metric_list.js";
import { drawReturns } from "./return_chart.js";
import { settingName, settingText } from "./settings.js";
import { text } from "./text.js";

const MISSING = "—";
// 另外寫在表頭和「期間」；填的日期可以是空的，實際跑到哪一天才算數
const SHOWN_ABOVE = ["strategy", "symbol", "first_day", "last_day"];

/** `picked` 是 `{ run, colorName, href }`：哪一次、線的顏色、點了去哪裡。 */
export async function renderCompare(page, picked, signal) {
  const runs = picked.map(({ run }) => run);
  const periods = runs.map(periodOf);
  const isSamePeriod = new Set(periods.filter((p) => p !== MISSING)).size <= 1;
  const warning = el(
    "p",
    {},
    el("span", { class: "icon warning" }, "▲"),
    text("period_differs"),
  );
  page.append(
    el("h2", {}, text("compare_title", picked.length)),
    ...(isSamePeriod ? [] : [warning]),
  );
  const chart = el("section", { class: "card" }, el("p", { class: "muted" }, text("loading")));
  page.append(table(picked, periods, isSamePeriod), chart);

  try {
    const curves = await Promise.all(runs.map((run) => read(run, "returns", signal)));
    const lines = picked.map(({ run, colorName }, i) => ({
      name: run.settings.strategy,
      colorName,
      curve: curves[i],
    }));
    drawReturns(chart, lines, signal);
  } catch (error) {
    if (!signal.aborted) chart.replaceChildren(el("p", {}, text("no_equity", error.message)));
  }
}

function periodOf({ metrics }) {
  // 舊的紀錄沒有
  return metrics.start_date
    ? text("period", metrics.start_date, metrics.end_date)
    : MISSING;
}

function table(picked, periods, isSamePeriod) {
  const runs = picked.map(({ run }) => run);
  const row = (name, cells) =>
    el("tr", {}, el("td", {}, name), ...cells.map((cell) => el("td", {}, cell)));
  const group = (name) =>
    el("tr", { class: "group" }, el("th", { colspan: runs.length + 1 }, name));

  const settings = differentSettings(runs);
  return el(
    "section",
    { class: "card" },
    el(
      "div",
      { class: "table-scroll" },
      el(
        "table",
        { class: "data compare" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th"),
            ...picked.map(({ run, colorName, href }) =>
              el(
                "th",
                {},
                el("span", { class: "key", style: `background:var(${colorName})` }),
                el("a", { href }, run.settings.strategy),
                el("div", { class: "small" }, run.settings.symbol),
              ),
            ),
          ),
        ),
        el(
          "tbody",
          {},
          row(
            text("started_at"),
            runs.map((run) => minute(run.started_at)),
          ),
          row(text("period_name"), periods),
          group(text(settings.length ? "different_settings" : "same_settings")),
          ...settings.map(({ name, values }) => row(name, values)),
          group(text("metrics")),
          ...Object.entries(METRICS).map(([name, metric]) =>
            row(
              explain(el("span", { class: "term" }, text(name)), name),
              metricCells(metric, runs, isSamePeriod),
            ),
          ),
        ),
      ),
    ),
  );
}

/**
 * 每一次的這個指標，最好的用粗體：寫出來一樣的算一樣好，全部一樣就都不標。
 * 期間不同不能直接比，也不標；沒有交易過的不算，不然什麼都沒做的回撤最小。
 */
function metricCells({ value, write, better }, runs, isSamePeriod) {
  const values = runs.map((run) => value(run.metrics));
  const cells = values.map((x) => el("span", {}, write(x)));
  const known = values.filter((x, i) => x !== null && runs[i].metrics.days_in_market);
  if (!better || !isSamePeriod || !known.length) return cells;
  const best = better > 0 ? Math.max(...known) : Math.min(...known);
  const bestText = cells[values.indexOf(best)].textContent;
  const isBest = cells.map((cell) => cell.textContent === bestText);
  if (!isBest.every(Boolean)) {
    cells.forEach((cell, i) => isBest[i] && cell.classList.add("best"));
  }
  return cells;
}

/** 不一樣的設定：`{ name, values }`，`values` 一次一個，那一次沒有的寫一槓。 */
function differentSettings(runs) {
  const all = runs.map((run) => flat(run.settings));
  const names = new Set(all.flatMap((settings) => [...settings.keys()]));
  return [...names]
    .map((name) => ({ name, values: all.map((s) => s.get(name) ?? MISSING) }))
    .filter(({ values }) => new Set(values).size > 1);
}

/** 名字 -> 寫成文字的值。策略參數一個一項，風控規則一條一項。 */
function flat(settings) {
  const { params, risk_params: rules, ...others } = settings;
  return new Map([
    ...Object.entries(params).map(([name, value]) => [name, String(value)]),
    ...Object.entries(others)
      .filter(([field]) => !SHOWN_ABOVE.includes(field))
      .map(([field, value]) => [settingName(field), settingText(field, value)]),
    ...Object.entries(rules).map(([rule, values]) => [rule, paramsText(values)]),
  ]);
}
