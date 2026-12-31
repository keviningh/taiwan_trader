// 權益和回撤的圖：上下兩格共用時間軸，每分鐘一點。

import { el, gainOrLoss, money } from "./dom.js";
import { language, text } from "./text.js";
import {
  BaselineSeries,
  LineStyle,
  createChart,
} from "./vendor/lightweight-charts/lightweight-charts.standalone.production.mjs";

/** `curve` 是 `/equity` 給的三個陣列；離開這頁（`signal`）時把圖拆掉。 */
export function drawEquity(card, curve, initialCapital, signal) {
  const style = getComputedStyle(document.documentElement);
  const color = (name) => style.getPropertyValue(name).trim();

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

  const chart = createChart(box, {
    autoSize: true,
    layout: {
      background: { color: color("--surface") },
      textColor: color("--text-secondary"),
      panes: { separatorColor: color("--text-secondary") },
      attributionLogo: false, // 授權要的聲明和連結在 index.html 左下角，那邊不能拿掉
    },
    grid: {
      vertLines: { visible: false },
      horzLines: { color: color("--grid") },
    },
    localization: { locale: language(), dateFormat: "yyyy-MM-dd", priceFormatter: money },
    rightPriceScale: { borderVisible: false, entireTextOnly: true },
    timeScale: {
      timeVisible: true,
      borderColor: color("--baseline"),
      minBarSpacing: 0.0005, // 預設最小 0.5，幾十萬點縮不進一個畫面
      enableConflation: true, // 縮小時擠在同一個像素的點合成一點
    },
  });
  // 塗在 `base` 和曲線之間，以上是 `above` 的顏色、以下是紅的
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
  const drawdown = curveAt(1, 0, "--loss"); // 不會高於 0，整條都是紅的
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
    readout.textContent = new Date(curve.times[i] * 1000)
      .toISOString()
      .slice(0, 16)
      .replace("T", " ");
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
