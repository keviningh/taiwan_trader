// K 線與交易：一次看一個合約。上面選合約、週期，中間是圖，下面是每一趟來回，點一趟圖就跳過去。

import { read } from "./api.js";
import { drawCandles } from "./candle_chart.js";
import { clock, count, el, money, signed } from "./dom.js";
import { text } from "./text.js";

const PERIODS = { m1: "m1", m5: "m5", m15: "m15", m60: "m60", day: "day_bar" };
const SORTS = {
  time: (a, b) => a.exit_time - b.exit_time,
  worst: (a, b) => a.pnl - b.pnl,
  best: (a, b) => b.pnl - a.pnl,
};

export async function renderTrades(page, run, signal) {
  const controls = el("div", { class: "controls" });
  const chartCard = el("section", { class: "card" });
  const tableCard = el("section", { class: "card" });
  let contracts;
  try {
    contracts = await read(run, "contracts", signal);
  } catch (error) {
    if (!signal.aborted) page.append(el("p", {}, text("no_trades", error.message)));
    return;
  }
  page.append(controls, chartCard, tableCard);

  let contract = contracts.find((c) => c.trips) ?? contracts[0]; // 先看有交易的
  let period, trades, chart, chosen; // 週期、這個合約的交易、畫好的圖、選到的那一趟
  let loading = new AbortController();
  signal.addEventListener("abort", () => {
    loading.abort();
    chart?.remove();
  });

  /** 換了合約或週期：重讀、重畫。換週期時還是停在同一趟。 */
  async function load() {
    loading.abort();
    loading = new AbortController();
    const mine = loading.signal;
    const path = `contracts/${encodeURIComponent(contract.name)}`;
    try {
      if (!trades) {
        trades = await read(run, `${path}/trades`, mine);
        chosen = trades.trips[0];
        if (!trades.periods.includes(period)) period = trades.periods[0];
        showTrips();
      }
      showControls();
      const bars = await read(run, `${path}/bars/${period}`, mine);
      chart?.remove();
      chart = drawCandles(chartCard, bars, trades.fills, period);
      if (chosen) chart.select(chosen);
    } catch (error) {
      if (mine.aborted) return;
      chart?.remove();
      chart = undefined;
      if (!trades) tableCard.replaceChildren();
      chartCard.replaceChildren(el("p", {}, text("no_trades", error.message)));
    }
  }

  function showControls() {
    const choose = el(
      "select",
      { "aria-label": text("contract") },
      ...contracts.map((c) =>
        el("option", { value: c.name }, `${c.name}　${text("trip_count", count(c.trips))}`),
      ),
    );
    choose.value = contract.name;
    choose.addEventListener("change", () => {
      contract = contracts.find((c) => c.name === choose.value);
      trades = undefined;
      load();
    });
    const periods = trades.periods.map((name) => {
      const button = el(
        "button",
        { type: "button", "aria-pressed": String(name === period) },
        text(PERIODS[name]),
      );
      button.addEventListener("click", () => {
        period = name;
        load();
      });
      return button;
    });
    controls.replaceChildren(choose, el("div", { class: "periods" }, ...periods));
  }

  function showTrips(sort = "time") {
    if (!trades.trips.length) {
      tableCard.replaceChildren(el("p", {}, text("no_trips_in_contract")));
      return;
    }
    const rows = [...trades.trips].sort(SORTS[sort]).map((trip) => tripRow(trip));
    // 點「損益」：先看賠最多的，再點是賺最多的；點「出場」回到照時間
    const sorter = (name, label, next) => {
      const button = el("button", { type: "button", class: "sort" }, label);
      button.addEventListener("click", () => showTrips(next));
      return el("th", { "aria-sort": name.includes(sort) ? "other" : null }, button);
    };
    const mark = { time: "", worst: " ▲", best: " ▼" }[sort];
    tableCard.replaceChildren(
      el(
        "div",
        { class: "table-scroll trips" },
        el(
          "table",
          { class: "data" },
          el(
            "thead",
            {},
            el(
              "tr",
              {},
              el("th", {}, text("entry")),
              sorter(["time"], text("exit"), "time"),
              ...["side", "qty", "entry_price", "exit_price"].map((name) =>
                el("th", {}, text(`trip_${name}`)),
              ),
              sorter(
                ["worst", "best"],
                `${text("pnl")}${mark}`,
                sort === "worst" ? "best" : "worst",
              ),
              el("th", {}, text("exit_tag")),
            ),
          ),
          el("tbody", {}, ...rows),
        ),
      ),
    );
  }

  function tripRow(trip) {
    const cells = [
      clock(trip.entry_time),
      clock(trip.exit_time),
      text(trip.qty > 0 ? "long" : "short"),
      count(Math.abs(trip.qty)),
      count(trip.entry_price),
      count(trip.exit_price),
      signed(trip.pnl, money),
      trip.exit_tag || text("no_tag"),
    ];
    const row = el(
      "tr",
      { tabindex: "0", "aria-current": trip === chosen ? "true" : null },
      ...cells.map((cell) => el("td", {}, cell)),
    );
    const choose = () => {
      chosen = trip;
      row.parentElement.querySelector("[aria-current]")?.removeAttribute("aria-current");
      row.setAttribute("aria-current", "true");
      chart?.select(trip);
    };
    row.addEventListener("click", choose);
    row.addEventListener("keydown", (event) => event.key === "Enter" && choose());
    return row;
  }

  load();
}
