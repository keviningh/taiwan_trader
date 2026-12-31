// 左邊的清單、上面的分頁，選到哪一次、哪一頁寫在網址的 # 後面：`#<資料夾名字>/<分頁>`，重新整理還在同一頁。

import { renderBreakdown } from "./breakdown.js";
import { el, minute, paramsText, percent, signed } from "./dom.js";
import { renderOverview } from "./overview.js";
import { renderSettings } from "./settings.js";
import { language, switchLanguage, text } from "./text.js";
import { renderTrades } from "./trades.js";

// 分頁：怎麼畫、要不要等跑完才有東西。畫的時候給它一塊空的地方、那一次執行、離開這頁時會通知的 signal
const TABS = {
  overview: { render: renderOverview, needsMetrics: true },
  trades: { render: renderTrades, needsMetrics: true },
  breakdown: { render: renderBreakdown, needsMetrics: true },
  settings: { render: renderSettings, needsMetrics: false },
};

const list = document.getElementById("runs");
const main = document.getElementById("main");
let runs = [];
let leaving = new AbortController();

function selected() {
  const [name, tab] = location.hash.slice(1).split("/").map(decodeURIComponent);
  const run =
    runs.find((r) => r.name === name) ?? runs.find((r) => r.metrics) ?? runs[0];
  return { run, tab: tab in TABS ? tab : "overview" };
}

const link = (run, tab) => `#${encodeURIComponent(run.name)}/${tab}`;

async function refresh() {
  const before = JSON.stringify(selected().run);
  try {
    const response = await fetch("api/runs");
    if (!response.ok) throw new Error(response.statusText);
    runs = await response.json();
  } catch {
    main.replaceChildren(el("p", {}, text("no_server")));
    return;
  }
  showList();
  // 選到的那一次沒有變就不重畫，圖才不會跳回原來的位置
  if (!main.hasChildNodes() || JSON.stringify(selected().run) !== before) showRun();
}

function showFrame() {
  document.documentElement.lang = language();
  document.title = text("title");
  document.getElementById("title").textContent = text("runs");
  document.getElementById("language").textContent = text("other_language");
  document.getElementById("charts-by").textContent = text("charts_by");
}

/** 跑哪段期間、什麼參數、什麼時候執行的，一行一個。沒跑完的、舊的紀錄沒有期間。 */
function facts(run) {
  const { start_date: start, end_date: end } = run.metrics ?? {};
  return [
    ...(start ? [text("period", start, end)] : []),
    paramsText(run.settings.params),
    text("started", minute(run.started_at)),
  ];
}

function showList() {
  const { run: current, tab } = selected();
  list.replaceChildren(
    ...runs.map((run) =>
      el(
        "a",
        {
          class: "run",
          href: link(run, tab),
          "aria-current": run === current ? "true" : null,
        },
        el(
          "div",
          { class: "top" },
          el("strong", {}, run.settings.strategy),
          el(
            "span",
            {},
            run.metrics
              ? signed(run.metrics.return_rate, percent)
              : text("not_finished"),
          ),
        ),
        el("div", { class: "small" }, run.settings.symbol),
        ...facts(run).map((fact) => el("div", { class: "small muted" }, fact)),
      ),
    ),
  );
}

function showRun() {
  leaving.abort();
  leaving = new AbortController();
  const { run, tab } = selected();
  if (!run) {
    main.replaceChildren(el("p", {}, text("no_runs")));
    return;
  }
  const page = el("div");
  main.replaceChildren(
    el("h2", {}, `${run.settings.strategy} · ${run.settings.symbol}`),
    ...facts(run).map((fact) => el("p", { class: "muted" }, fact)),
    el(
      "nav",
      { class: "tabs" },
      ...Object.keys(TABS).map((name) =>
        el(
          "a",
          { href: link(run, name), "aria-current": name === tab ? "true" : null },
          text(name),
        ),
      ),
    ),
    page,
  );
  if (TABS[tab].needsMetrics && !run.metrics) {
    page.append(el("p", {}, text("wait_for_finish")));
    return;
  }
  TABS[tab].render(page, run, leaving.signal);
}

window.addEventListener("hashchange", () => {
  showList();
  showRun();
});
window.addEventListener("focus", refresh);
document.getElementById("language").addEventListener("click", () => {
  switchLanguage();
  showFrame();
  main.replaceChildren(); // 空的，重讀完才會重畫
  refresh();
});
// 圖的顏色是畫的時候讀的，換深淺色要重畫
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", showRun);
showFrame();
refresh();
