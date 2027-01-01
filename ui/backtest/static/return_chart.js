// 好幾次回測的累計報酬率，一次一條線，每個交易日一點。

import { color, newChart } from "./chart_base.js";
import { el, percent } from "./dom.js";
import { text } from "./text.js";
import {
  LineSeries,
  LineStyle,
} from "./vendor/lightweight-charts/lightweight-charts.standalone.production.mjs";

/**
 * 畫在 `card` 裡。`lines` 是 `{ name, colorName, curve }`，`curve` 是 `/returns` 給的兩欄；
 * 離開這頁（`signal`）時把圖拆掉。
 */
export function drawReturns(card, lines, signal) {
  const readout = el("span", { class: "muted" });
  const reset = el("button", { type: "button" }, text("show_all"));
  const box = el("div", { class: "chart" });
  const values = lines.map(() => el("span"));
  card.replaceChildren(
    el(
      "div",
      { class: "chart-head" },
      el("h3", {}, text("returns_title")),
      readout,
      ...lines.map(({ name, colorName }, i) =>
        el(
          "span",
          {},
          el("span", { class: "key", style: `background:var(${colorName})` }),
          `${name} `,
          values[i],
        ),
      ),
      reset,
    ),
    box,
  );

  const chart = newChart(box, { priceFormatter: percent });
  chart.timeScale().applyOptions({ timeVisible: false }); // 一天一點，沒有時刻
  const drawn = lines.map(({ colorName, curve }) => {
    const series = chart.addSeries(LineSeries, {
      color: color(colorName),
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      priceFormat: { type: "price", precision: 3, minMove: 0.001 },
    });
    series.setData(
      curve.dates.map((time, i) => ({ time, value: curve.return_rates[i] })),
    );
    return series;
  });
  drawn[0].createPriceLine({
    price: 0,
    color: color("--text-secondary"),
    lineWidth: 1,
    lineStyle: LineStyle.Dashed,
    axisLabelVisible: false,
  });
  chart.timeScale().fitContent();

  /** 滑鼠在哪一天就寫那天的，那天沒跑的是一槓；不在圖上時寫各自最後一天的。 */
  const show = ({ time, seriesData } = {}) => {
    readout.textContent = time ?? "";
    lines.forEach(({ curve }, i) => {
      const value = time ? seriesData.get(drawn[i])?.value : curve.return_rates.at(-1);
      values[i].textContent = percent(value ?? null);
    });
  };
  show();
  chart.subscribeCrosshairMove(show);
  reset.addEventListener("click", () => chart.timeScale().fitContent());
  signal.addEventListener("abort", () => chart.remove());
}
