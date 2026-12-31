// 權益和回撤的圖：上下兩格共用時間軸，每分鐘一點。

import { color, newChart } from "./chart_base.js";
import { clock, el, gainOrLoss, money } from "./dom.js";
import { text } from "./text.js";
import {
  BaselineSeries,
  LineStyle,
} from "./vendor/lightweight-charts/lightweight-charts.standalone.production.mjs";

/** `curve` 是 `/equity` 給的三個陣列；離開這頁（`signal`）時把圖拆掉。 */
export function drawEquity(card, curve, initialCapital, signal) {
  const readout = el("span", { class: "muted" });
  const equityText = el("span");
  const drawdownText = el("span");
  const reset = el("button", { type: "button" }, text("show_all"));
  const equityKey = el("span", { class: "key" });
  const drawdownKey = el("span", { class: "key", style: "background:var(--loss)" });
  const box = el("div", { class: "chart" });
  card.replaceChildren(
    el(
      "div",
      { class: "chart-head" },
      el("h3", {}, text("equity_title")),
      readout,
      el("span", {}, equityKey, `${text("equity")} `, equityText),
      el("span", {}, drawdownKey, `${text("drawdown")} `, drawdownText),
      reset,
    ),
    box,
  );

  const chart = newChart(box, { priceFormatter: money });
  // 塗在 `base` 和曲線之間，以上是 `above` 的顏色、以下是賠的顏色
  const curveAt = (pane, base, above) =>
    chart.addSeries(
      BaselineSeries,
      {
        baseValue: { type: "price", price: base },
        topLineColor: color(above),
        topFillColor1: `${color(above)}1a`,
        topFillColor2: `${color(above)}1a`,
        bottomLineColor: color("--loss"),
        bottomFillColor1: `${color("--loss")}1a`,
        bottomFillColor2: `${color("--loss")}1a`,
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
      },
      pane,
    );
  const equity = curveAt(0, initialCapital, "--gain");
  const drawdown = curveAt(1, 0, "--loss"); // 不會高於 0，整條都是賠的顏色
  equity.createPriceLine({
    price: initialCapital,
    color: color("--text-secondary"),
    lineWidth: 1,
    lineStyle: LineStyle.Dashed,
    title: text("initial_capital"),
  });
  const points = (values) => values.map((value, i) => ({ time: curve.times[i], value }));
  equity.setData(points(curve.equity));
  drawdown.setData(points(curve.drawdown));
  chart.panes()[0].setStretchFactor(2);
  chart.panes()[1].setStretchFactor(1);
  chart.timeScale().fitContent();

  const show = (i) => {
    readout.textContent = clock(curve.times[i]);
    const side = gainOrLoss(curve.equity[i] - initialCapital) || "gain";
    equityKey.style.background = `var(--${side})`;
    equityText.textContent = money(curve.equity[i]);
    drawdownText.textContent = money(curve.drawdown[i]);
  };
  const last = curve.times.length - 1;
  show(last);
  chart.subscribeCrosshairMove(({ logical }) =>
    show(logical === undefined ? last : Math.min(Math.max(logical, 0), last)),
  );
  reset.addEventListener("click", () => chart.timeScale().fitContent());
  signal.addEventListener("abort", () => chart.remove());
}
