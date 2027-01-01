// 左邊的清單、上面的分頁。在看什麼寫在網址的 # 後面，重新整理還在同一頁：
//   #new/<資料夾名字>                        跑回測，帶入那一次的設定；沒寫的是最新的一次。什麼都沒有也是這裡
//   #<資料夾名字>/<分頁>                     回測結果；沒有這個名字（例如 #results）就是最新的一次
//   #compare/<資料夾名字>/<資料夾名字>/…    比較；還沒按執行的沒有名字

import { call } from "./api.js";
import { renderBreakdown } from "./breakdown.js";
import { renderCompare } from "./compare.js";
import { askDelete } from "./delete_run.js";
import { el, minute, paramsText, percent, signed } from "./dom.js";
import { renderOverview } from "./overview.js";
import { forgetDraft, renderRunForm } from "./run_form.js";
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

const MOST = 5; // 最多比幾次，再多線就分不清楚；一次一個顏色，見 `style.css` 的 --run-1 到 --run-5

const list = document.getElementById("runs");
const main = document.getElementById("main");
const modes = {
  new: document.getElementById("new"),
  results: document.getElementById("results"),
  compare: document.getElementById("compare"),
};
const startButton = document.getElementById("start"); // 比較的「執行」
const hint = document.getElementById("hint");
// 每種模式最後在看的，切換時才回得去
const lastSeen = { new: "#new", results: "#results", compare: "#compare" };
let runs = [];
let ticked = new Set(); // 勾起來要比較的，資料夾名字
let leaving = new AbortController();

const address = () => location.hash.slice(1).split("/").map(decodeURIComponent);

/**
 * 現在在看什麼。`mode` 是哪種模式，其他的照模式：
 * new 帶入哪一次的設定；results 是哪一次的哪個分頁；compare 是比哪幾次。
 */
function selected() {
  const [name, ...rest] = address();
  if (!name || name === "new") {
    const source = runs.find((r) => r.name === rest[0]) ?? runs[0]; // 可能刪掉了
    return { mode: "new", source: source?.name };
  }
  if (name === "compare") {
    const found = rest
      .map((one) => runs.find((r) => r.name === one && r.metrics))
      .filter(Boolean);
    const same = found.filter((r) => r.settings.symbol === found[0].settings.symbol);
    return { mode: "compare", compared: same.slice(0, MOST) };
  }
  const run =
    runs.find((r) => r.name === name) ?? runs.find((r) => r.metrics) ?? runs[0];
  return { mode: "results", run, tab: rest[0] in TABS ? rest[0] : "overview" };
}

const newLink = (name) => `#new/${encodeURIComponent(name)}`;
const link = (run, tab) => `#${encodeURIComponent(run.name)}/${tab}`;

/** 照清單的順序，上面的在左邊。 */
const compareLink = () =>
  `#${["compare", ...runs.map((r) => r.name).filter((name) => ticked.has(name))]
    .map(encodeURIComponent)
    .join("/")}`;

/** 重讀清單，有變才重畫。連不到伺服器時回傳 false。 */
async function refresh() {
  let latest;
  try {
    latest = await call("runs");
  } catch {
    runs = []; // 連上之後才會重畫
    main.replaceChildren(el("p", {}, text("no_server")));
    return false;
  }
  // 沒有變就都不動，不然正要點的那一下會落空
  const isSame = JSON.stringify(latest) === JSON.stringify(runs);
  if (isSame && runs.length && main.hasChildNodes()) return true;
  const before = JSON.stringify(selected()); // 讀完才看：讀的時候可能換頁了
  runs = latest;
  if (!ticked.size) syncTicks();
  showList();
  // 在看的那幾次沒有變就不重畫，圖才不會跳回原來的位置
  if (!main.hasChildNodes() || JSON.stringify(selected()) !== before) showPage();
  return true;
}

function showFrame() {
  document.documentElement.lang = language();
  document.title = text("title");
  document.getElementById("title").textContent = text("runs");
  document.getElementById("language").textContent = text("other_language");
  document.getElementById("charts-by").textContent = text("charts_by");
  modes.new.textContent = text("new_run");
  modes.results.textContent = text("results");
  modes.compare.textContent = text("compare");
  startButton.textContent = text("start");
}

const remember = () => {
  if (location.hash) lastSeen[selected().mode] = location.hash;
};

/** 網址寫著比哪幾次，就把它們勾起來。 */
function syncTicks() {
  const { compared } = selected();
  if (compared?.length) ticked = new Set(compared.map((run) => run.name));
}

const runTitle = (run) => `${run.settings.strategy} · ${run.settings.symbol}`;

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
  const { mode, source, run: current, tab } = selected();
  for (const [name, button] of Object.entries(modes)) {
    button.setAttribute("aria-pressed", String(name === mode));
  }
  startButton.hidden = mode !== "compare";
  hint.hidden = mode === "results" || !runs.length;
  hint.textContent = text("copy_hint");
  if (mode === "compare") showStart();
  const row = {
    new: (run) => linkRow(run, newLink(run.name), run.name === source),
    results: (run) => linkRow(run, link(run, tab), run === current),
    compare: tickRow,
  };
  list.replaceChildren(...runs.map(row[mode]));
}

function linkRow(run, href, isCurrent) {
  const row = el(
    "a",
    { class: "run", href, "aria-current": isCurrent ? "true" : null },
    summary(run),
  );
  row.addEventListener("click", () => {
    if (href !== location.hash || selected().mode !== "new") return;
    forgetDraft(); // 再點同一次：不要改到一半的，重新帶入
    showPage();
  });
  return row;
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

/** 跑完的才能勾，而且商品要跟已經勾的一樣，不然差別大多是行情造成的。 */
function canTick(run) {
  const first = runs.find((r) => ticked.has(r.name));
  const isSame = !first || run.settings.symbol === first.settings.symbol;
  return Boolean(run.metrics) && isSame;
}

/** 比較時的一次，點整塊都可以勾。 */
function tickRow(run) {
  const box = el("input", { type: "checkbox" });
  box.checked = ticked.has(run.name);
  box.disabled = !canTick(run);
  box.addEventListener("change", () => {
    if (box.checked) ticked.add(run.name);
    else ticked.delete(run.name);
    showStart();
    list.querySelectorAll("input").forEach((other, i) => {
      other.disabled = !canTick(runs[i]);
    });
  });
  return el("label", { class: "run" }, box, summary(run));
}

/** 勾的次數不對、或就是現在畫的那幾次，不能按執行。 */
function showStart() {
  const count = runs.filter((run) => ticked.has(run.name)).length;
  startButton.disabled =
    count < 2 || count > MOST || compareLink() === location.hash;
  hint.textContent = text("ticked", MOST, count);
}

function showPage() {
  leaving.abort();
  leaving = new AbortController();
  const { mode, source, compared, run, tab } = selected();
  if (mode === "new") {
    if (source) {
      history.replaceState(null, "", newLink(source)); // 之後多了新的，也還是這一次
      remember();
    }
    main.replaceChildren();
    const from = runs.find((r) => r.name === source);
    renderRunForm(main, from, finishRun, leaving.signal);
    return;
  }
  if (mode === "compare") {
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
    el(
      "div",
      { class: "heading" },
      el("h2", {}, runTitle(run)),
      run.is_running
        ? el("span", { class: "small muted" }, text("still_running"))
        : null,
      deleteButton(run),
    ),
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

function deleteButton(run) {
  const button = el(
    "button",
    { type: "button", disabled: run.is_running ? "" : null },
    text("delete"),
  );
  button.addEventListener("click", () =>
    askDelete(run, [runTitle(run), ...facts(run)], finishDelete, leaving.signal),
  );
  return button;
}

/** 刪掉了：清單少了它，改看最新的一次。 */
async function finishDelete(name) {
  ticked.delete(name);
  history.replaceState(null, "", "#results");
  remember();
  main.replaceChildren(); // 空的，重讀完才會重畫
  await refresh();
}

/** 從網頁跑的結束了：清單多了它，跑完的就打開。`name` 是跑完的資料夾，沒跑完是 null。 */
async function finishRun(name) {
  await refresh();
  if (!name) return;
  lastSeen.new = newLink(name); // 回來改的時候，從這次的設定開始
  location.hash = link({ name }, "overview");
}

window.addEventListener("hashchange", async () => {
  // 網址寫的那一次不在清單裡，可能是剛跑完的，先重讀，不然會開到別次
  const isListed = runs.some((run) => run.name === address()[0]);
  if (!isListed && !(await refresh())) return;
  // 去看結果再回來，勾到一半的還在；換成另一組比較才照網址重勾
  if (location.hash !== lastSeen.compare) syncTicks();
  remember();
  showList();
  showPage();
});
for (const [name, button] of Object.entries(modes)) {
  button.addEventListener("click", () => {
    location.hash = lastSeen[name];
  });
}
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
