// 設定：這次填的參數，`settings.json` 的全部。

import { el, money, paramsText } from "./dom.js";
import { text } from "./text.js";

const day = (value) => value ?? text("every_day");

// 欄位 -> 怎麼寫成文字
const FIELDS = {
  symbol: String,
  first_day: day,
  last_day: day,
  strategy: String,
  params: paramsText,
  risk_plan: String,
  risk_params: (rules) =>
    Object.entries(rules)
      .map(([rule, params]) => `${rule}: ${paramsText(params)}`)
      .join("; "),
  initial_capital: (value) => text("amount", money(value)),
  fee_plan: String,
  data: String,
  slippage_ticks: String,
  latency: (seconds) => text("milliseconds", seconds * 1000),
};

export function renderSettings(page, run) {
  const rows = Object.entries(run.settings).map(([field, value]) => {
    const isKnown = field in FIELDS; // 之後多了參數、這裡還沒加，也照樣列出來
    return el(
      "tr",
      {},
      el(
        "td",
        {},
        isKnown ? `${text(field)} ` : "",
        el("span", { class: "small muted" }, field),
      ),
      el("td", {}, isKnown ? FIELDS[field](value) : JSON.stringify(value)),
    );
  });
  page.append(
    el(
      "section",
      { class: "card settings" },
      el("table", { class: "data" }, el("tbody", {}, ...rows)),
    ),
  );
}
