// 每一張圖共用的設定：顏色跟網頁一樣、時間軸、可以縮到看全部。

import { language } from "./text.js";
import { createChart } from "./vendor/lightweight-charts/lightweight-charts.standalone.production.mjs";

/** `style.css` 裡的顏色，畫的當下是深色就拿深色的。 */
export const color = (name) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export function newChart(box, localization = {}) {
  return createChart(box, {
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
    localization: { locale: language(), dateFormat: "yyyy-MM-dd", ...localization },
    rightPriceScale: { borderVisible: false, entireTextOnly: true },
    timeScale: {
      timeVisible: true,
      borderColor: color("--baseline"),
      minBarSpacing: 0.0005, // 預設最小 0.5，幾十萬點縮不進一個畫面
      enableConflation: true, // 縮小時擠在同一個像素的點合成一點
    },
  });
}
