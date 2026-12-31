// 左邊的清單、上面的分頁。在看什麼寫在網址的 # 後面，重新整理還在同一頁：
//   #<資料夾名字>/<分頁>                     看單次
//   #compare/<資料夾名字>/<資料夾名字>/…    比較；還沒按執行的沒有名字

import { renderBreakdown } from "./breakdown.js";
import { renderCompare } from "./compare.js";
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

const COMPARE = "compare";
const MOST = 5; // 最多比幾次，再多線就分不清楚；一次一個顏色，見 `style.css` 的 --run-1 到 --run-5

const list = document.getElementById("runs");
const main = document.getElementById("main");
const modes = {
  single: document.getElementById("single"),
  compare: document.getElementById("compare"),
};
const startButton = document.getElementById("start"); // 比較的「執行」
const tickedCount = document.getElementById("ticked");
const lastSeen = { single: "#", compare: `#${COMPARE}` }; // 切換時回到原本在看的
let runs = [];
let ticked = new Set(); // 勾起來要比較的，資料夾名字
let leaving = new AbortController();

const address = () => location.hash.slice(1).split("/").map(decodeURIComponent);

/** 在看單次的話，是哪一次的哪個分頁；在比較的話，`compared` 是哪幾次。 */
function selected() {
  const [name, ...rest] = address();
  if (name === COMPARE) {
    const found = rest.map((one) => runs.find((r) => r.name === one && r.metrics));
    return { compared: found.filter(Boolean).slice(0, MOST) };
  }
  const run =
    runs.find((r) => r.name === name) ?? runs.find((r) => r.metrics) ?? runs[0];
  return { run, tab: rest[0] in TABS ? rest[0] : "overview" };
}

const link = (run, tab) => `#${encodeURIComponent(run.name)}/${tab}`;

/** 照清單的順序，上面的在左邊。 */
const compareLink = () =>
  `#${[COMPARE, ...runs.map((r) => r.name).filter((name) => ticked.has(name))]
    .map(encodeURIComponent)
    .join("/")}`;

async function refresh() {
  let latest;
  try {
    const response = await fetch("api/runs");
    if (!response.ok) throw new Error(response.statusText);
    latest = await response.json();
  } catch {
    runs = []; // 連上之後才會重畫
    main.replaceChildren(el("p", {}, text("no_server")));
    return;
  }
  // 沒有變就都不動，不然正要點的那一下會落空
  const isSame = JSON.stringify(latest) === JSON.stringify(runs);
  if (isSame && runs.length && main.hasChildNodes()) return;
  const before = JSON.stringify(selected()); // 讀完才看：讀的時候可能換頁了
  runs = latest;
  if (!ticked.size) syncTicks();
  showList();
  // 在看的那幾次沒有變就不重畫，圖才不會跳回原來的位置
  if (!main.hasChildNodes() || JSON.stringify(selected()) !== before) showPage();
}

function showFrame() {
  document.documentElement.lang = language();
  document.title = text("title");
  document.getElementById("title").textContent = text("runs");
  document.getElementById("language").textContent = text("other_language");
  document.getElementById("charts-by").textContent = text("charts_by");
  modes.single.textContent = text("single");
  modes.compare.textContent = text("compare");
  startButton.textContent = text("start");
}

/** 記下單次、比較各自最後在看的，切換時才回得去。 */
function remember() {
  lastSeen[address()[0] === COMPARE ? "compare" : "single"] = location.hash || "#";
}

/** 網址寫著比哪幾次，就把它們勾起來。 */
function syncTicks() {
  const { compared } = selected();
  if (compared?.length) ticked = new Set(compared.map((run) => run.name));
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
  const { compared, run: current, tab } = selected();
  modes.single.setAttribute("aria-pressed", String(!compared));
  modes.compare.setAttribute("aria-pressed", String(Boolean(compared)));
  startButton.hidden = !compared;
  tickedCount.hidden = !compared;
  showStart();
  list.replaceChildren(
    ...runs.map((run) =>
      compared
        ? tickRow(run)
        : el(
            "a",
            {
              class: "run",
              href: link(run, tab),
              "aria-current": run === current ? "true" : null,
            },
            summary(run),
          ),
    ),
  );
}

/** 清單裡的一次。 */
const summary = (run) =>
  el(
    "div",
    { class: "summary" },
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
  );

/** 比較時的一次，點整塊都可以勾。沒跑完的不能勾。 */
function tickRow(run) {
  const box = el("input", { type: "checkbox", disabled: run.metrics ? null : "" });
  box.checked = ticked.has(run.name);
  box.addEventListener("change", () => {
    if (box.checked) ticked.add(run.name);
    else ticked.delete(run.name);
    showStart();
  });
  return el("label", { class: "run" }, box, summary(run));
}

/** 勾的次數不對、或就是現在畫的那幾次，不能按執行。 */
function showStart() {
  const count = runs.filter((run) => ticked.has(run.name)).length;
  startButton.disabled =
    count < 2 || count > MOST || compareLink() === location.hash;
  tickedCount.textContent = text("ticked", MOST, count);
}

function showPage() {
  leaving.abort();
  leaving = new AbortController();
  const { compared, run, tab } = selected();
  if (compared) {
    main.replaceChildren();
    if (compared.length < 2) {
      main.append(
        el("h2", {}, text("compare")),
        el("p", { class: "muted" }, text("compare_hint", MOST)),
      );
      return;
    }
    const picked = compared.map((one, i) => ({
      run: one,
      colorName: `--run-${i + 1}`,
      href: link(one, "overview"),
    }));
    renderCompare(main, picked, leaving.signal);
    return;
  }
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
  // 去看單次再回來，勾到一半的還在；換成另一組比較才照網址重勾
  if (location.hash !== lastSeen.compare) syncTicks();
  remember();
  showList();
  showPage();
});
modes.single.addEventListener("click", () => {
  location.hash = lastSeen.single;
});
modes.compare.addEventListener("click", () => {
  location.hash = lastSeen.compare;
});
startButton.addEventListener("click", () => {
  location.hash = compareLink();
});
window.addEventListener("focus", refresh);
document.getElementById("language").addEventListener("click", () => {
  switchLanguage();
  showFrame();
  main.replaceChildren(); // 空的，重讀完才會重畫
  refresh();
});
// 圖的顏色是畫的時候讀的，換深淺色要重畫
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", showPage);
remember();
showFrame();
refresh();
