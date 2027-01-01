// 每個指標在 `metrics.json` 的哪裡、怎麼寫成文字。總覽和比較共用，兩邊才不會寫得不一樣。

import { count, holding, money, percent, ratio, signed } from "./dom.js";
import { text } from "./text.js";

const amount = (x) => (x === null ? money(x) : text("amount", money(x)));
const tripCount = (x) => text("trip_count", count(x));

/**
 * 名字跟 `text.js` 的一樣。`value` 是拿哪個數字、`write` 寫成文字、`note` 是相關的數字；
 * `better` 是越大越好（1）還是越小越好（-1），沒寫的沒有好壞。
 */
export const METRICS = {
  net_pnl: {
    value: (m) => m.return_rate,
    write: (x) => signed(x, percent),
    note: (m) => amount(m.net_pnl),
    better: 1,
  },
  max_drawdown: {
    value: (m) => m.max_drawdown_rate, // 負的，越大越接近 0
    write: percent,
    note: (m) => amount(m.max_drawdown),
    better: 1,
  },
  sharpe: { value: (m) => m.sharpe, write: ratio, better: 1 },
  sortino: { value: (m) => m.sortino, write: ratio, better: 1 },
  win_rate: {
    value: (m) => m.trips.win_rate,
    write: percent,
    note: (m) => tripCount(m.trips.count),
    better: 1,
  },
  trips: { value: (m) => m.trips.count, write: count },
  payoff_ratio: { value: (m) => m.trips.payoff_ratio, write: ratio, better: 1 },
  profit_factor: { value: (m) => m.trips.profit_factor, write: ratio, better: 1 },
  average_pnl: {
    value: (m) => m.trips.average_pnl,
    write: (x) => signed(x, amount),
    better: 1,
  },
  losing_streak: {
    value: (m) => m.trips.max_losing_streak,
    write: tripCount,
    better: -1,
  },
  average_holding: { value: (m) => m.trips.average_holding, write: holding },
  days_in_market: {
    value: (m) => m.days_in_market,
    write: count,
    note: (m) => text("total_days", count(m.days)),
  },
};
