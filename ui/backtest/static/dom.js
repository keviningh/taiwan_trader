// 建網頁元素、把數字寫成文字。文字一律當成純文字放進去，不拼 HTML。

import { text } from "./text.js";

/** 例如 `el("a", { href: "#x", class: "run" }, "文字", 子元素)`。 */
export function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined) node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null));
  return node;
}

// 沒有東西可以算的（null）寫成一槓，不寫 0
const orDash = (format) => (value) => (value === null ? "—" : format(value));

export const money = orDash((x) => (Math.round(x) + 0).toLocaleString("en-US"));
// 先四捨五入再寫一次，不然 -0.01% 會變成 -0.0%
export const percent = orDash((x) => `${Number((x * 100).toFixed(1)).toFixed(1)}%`);
export const ratio = orDash((x) => x.toFixed(2));
export const count = orDash((x) => x.toLocaleString("en-US"));
export const holding = orDash((seconds) =>
  seconds < 86400
    ? text("minutes", count(Math.round(seconds / 60)))
    : text("days", (seconds / 86400).toFixed(1)),
);

/** `2026-10-29T09:20:59` 寫成 `2026-10-29 09:20`。 */
export const minute = (time) => time.replace("T", " ").slice(0, 16);

/** 伺服器給的秒數（台灣時間當成 UTC）寫成 `2026-10-29 09:20`。 */
export const clock = (seconds) => minute(new Date(seconds * 1000).toISOString());

export const paramsText = (params) =>
  Object.entries(params)
    .map(([name, value]) => `${name} ${value}`)
    .join(", ");

export const gainOrLoss = (value) => (value > 0 ? "gain" : value < 0 ? "loss" : "");

/** 賺、賠各一個顏色；0 和沒有東西可以算的不上色。`write` 是怎麼把數字寫成文字。 */
export const signed = (value, write) =>
  el("span", { class: `signed ${gainOrLoss(value)}` }, write(value));

/**
 * 表格，第二欄是損益的長條，從 0 往右是賺、往左是賠。
 * `rows` 是 `{ name, pnl, cells }`，`headers` 是損益之後各欄的名字，跟 `cells` 對齊。
 */
export function pnlTable(headers, rows) {
  const low = Math.min(0, ...rows.map((row) => row.pnl));
  const high = Math.max(0, ...rows.map((row) => row.pnl));
  const at = (pnl) => (high === low ? 0 : ((pnl - low) / (high - low)) * 100);

  const bar = (pnl) => {
    const [from, to] = [at(Math.min(pnl, 0)), at(Math.max(pnl, 0))];
    return el(
      "div",
      { class: "bar" },
      el("div", {
        class: `fill ${gainOrLoss(pnl)}`,
        style: `left:${from}%;width:${to - from}%`,
      }),
      el("div", { class: "zero", style: `left:${at(0)}%` }),
    );
  };
  return el(
    "div",
    { class: "table-scroll" },
    el(
      "table",
      { class: "data pnl", style: `min-width:${340 + 92 * headers.length}px` },
      el(
        "thead",
        {},
        el("tr", {}, ...["", "", text("pnl"), ...headers].map((h) => el("th", {}, h))),
      ),
      el(
        "tbody",
        {},
        ...rows.map((row) =>
          el(
            "tr",
            {},
            el("td", {}, row.name),
            el("td", { class: "bar-cell" }, bar(row.pnl)),
            ...[signed(row.pnl, money), ...row.cells].map((cell) => el("td", {}, cell)),
          ),
        ),
      ),
    ),
  );
}
