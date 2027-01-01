// 一個合約的 K 線、成交量、買賣點，和選到的那一趟。

import { color, newChart } from "./chart_base.js";
import { clock, count, el, gainOrLoss } from "./dom.js";
import { text } from "./text.js";
import {
  CandlestickSeries,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createSeriesMarkers,
} from "./vendor/lightweight-charts/lightweight-charts.standalone.production.mjs";

// 一根幾秒；日 K 不固定，用不到
const LENGTHS = { m1: 60, m5: 300, m15: 900, m60: 3600, day: 0 };
const MARGIN = 40; // 跳到某一趟時，左右至少多看幾根
const EDGE = 2; // 頭尾留幾根的空白
// 一個標記大概要多少像素寬，畫面裡放不下就少畫一點
const ARROW_WIDTH = 12;
const LABEL_WIDTH = 40;

/**
 * 畫在 `card` 裡。`bars` 是 `/bars` 給的那幾欄，`fills` 是每一筆成交。
 * 回傳 `select(trip)`：跳到那一趟，把進場、出場連起來；`remove()`：把圖拆掉。
 */
export function drawCandles(card, bars, fills, period) {
  const { times, open, high, low, close } = bars;
  const isWhole = [open, high, low, close].every((c) => c.every(Number.isInteger));
  const readout = el("span");
  const hint = el("span", { class: "small muted" });
  const reset = el("button", { type: "button" }, text("show_all"));
  const box = el("div", { class: "chart tall" });
  card.replaceChildren(el("div", { class: "chart-head" }, readout, hint, reset), box);

  const chart = newChart(box);
  const plain = { priceLineVisible: false, lastValueVisible: false };
  const candles = chart.addSeries(CandlestickSeries, {
    ...plain,
    upColor: color("--gain"),
    downColor: color("--loss"),
    wickUpColor: color("--gain"),
    wickDownColor: color("--loss"),
    borderVisible: false,
    priceFormat: {
      type: "custom",
      minMove: isWhole ? 1 : 0.01,
      formatter: (price) => count(Number(price.toFixed(2))),
    },
  });
  const volume = chart.addSeries(
    HistogramSeries,
    { ...plain, priceFormat: { type: "volume" } },
    1,
  );
  candles.setData(
    times.map((time, i) => ({
      time,
      open: open[i],
      high: high[i],
      low: low[i],
      close: close[i],
    })),
  );
  const [up, down] = [`${color("--gain")}80`, `${color("--loss")}80`];
  volume.setData(
    times.map((time, i) => ({
      time,
      value: bars.volume[i],
      color: close[i] < open[i] ? down : up,
    })),
  );
  chart.panes()[0].setStretchFactor(4);
  chart.panes()[1].setStretchFactor(1);

  // 標記太密會蓋住 K 線：先拿掉字，再不夠就整個不畫，放大才出現
  const marks = mergeFills(times, fills, period);
  const drawn = createSeriesMarkers(candles, []);
  let level;
  chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
    if (!range) return;
    const inView = marks.filter((m) => m.at >= range.from && m.at <= range.to).length;
    const room = chart.timeScale().width() / inView;
    const now = room < ARROW_WIDTH ? "none" : room < LABEL_WIDTH ? "arrow" : "label";
    if (now === level) return;
    level = now;
    drawn.setMarkers(now === "none" ? [] : marks.map((m) => marker(times, m, now)));
    hint.textContent = now === "none" ? text("zoom_in") : "";
  });

  const show = (i) => {
    const values = [open[i], high[i], low[i], close[i], bars.volume[i]].map(count);
    readout.textContent = `${clock(times[i])}　${text("ohlcv", ...values)}`;
  };
  const last = times.length - 1;
  show(last);
  chart.subscribeCrosshairMove(({ logical }) =>
    show(logical === undefined ? last : Math.min(Math.max(logical, 0), last)),
  );
  reset.addEventListener("click", () => chart.timeScale().fitContent());

  const path = chart.addSeries(LineSeries, {
    ...plain,
    lineWidth: 2,
    lineStyle: LineStyle.Dashed,
    pointMarkersVisible: true,
    crosshairMarkerVisible: false,
  });
  return {
    select(trip) {
      const from = barAt(times, trip.entry_time, period);
      const to = barAt(times, trip.exit_time, period);
      const points = [
        { time: times[from], value: trip.entry_price },
        { time: times[to], value: trip.exit_price },
      ];
      path.applyOptions({
        color: color(`--${gainOrLoss(trip.pnl) || "gain"}`),
        lineVisible: from !== to, // 同一根裡進出，連不成線，只點出場價
      });
      path.setData(from === to ? points.slice(1) : points);
      const margin = Math.max(MARGIN, (to - from) / 2);
      chart.timeScale().setVisibleLogicalRange({
        from: Math.max(from - margin, -EDGE),
        to: Math.min(to + margin, last + EDGE),
      });
    },
    remove: () => chart.remove(),
  };
}

/** 每一筆成交在第幾根。同一根裡同方向的合成一個，寫總共幾口。 */
function mergeFills(times, fills, period) {
  const merged = new Map();
  for (const { time, side, qty } of fills) {
    const at = barAt(times, time, period);
    const key = `${at} ${side}`;
    merged.set(key, { at, side, qty: (merged.get(key)?.qty ?? 0) + qty });
  }
  return [...merged.values()].sort((a, b) => a.at - b.at);
}

/** 買在 K 棒下面、賣在上面，顏色跟成交明細一樣，買紅賣綠。 */
const marker = (times, { at, side, qty }, level) => ({
  time: times[at],
  position: side === "buy" ? "belowBar" : "aboveBar",
  shape: side === "buy" ? "arrowUp" : "arrowDown",
  color: color(side === "buy" ? "--gain" : "--loss"),
  text: level === "label" ? text(side, count(qty)) : "",
});

/**
 * 這個時刻在第幾根。K 棒的時間是收完那一刻，剛好等於的屬於下一根；
 * 只有收盤那一刻併進最後一根，它的下一根是另一節的，中間隔得比一根還久。
 */
function barAt(times, time, period) {
  let [low, high] = [0, times.length]; // 找第一根收在 `time` 之後的
  while (low < high) {
    const middle = (low + high) >> 1;
    if (times[middle] > time) high = middle;
    else low = middle + 1;
  }
  const isClosing =
    times[low - 1] === time && !(times[low] - time <= LENGTHS[period]);
  return isClosing || low === times.length ? low - 1 : low;
}
