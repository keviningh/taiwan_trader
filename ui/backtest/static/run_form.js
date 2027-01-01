// 跑回測：填設定的表單，和正在跑的那一次的進度。

import { call } from "./api.js";
import { el } from "./dom.js";
import { text } from "./text.js";

const POLL = 500; // 跑的時候多久問一次進度，毫秒
const SOURCES = { m1: "bars_m1", d: "bars_d", tick: "ticks" }; // 成交從哪讀

// 填到一半的，跟 `settings.json` 一樣；`source` 是從哪一次帶進來的。去看別頁再回來還在
let draft = { source: null, settings: null };

/** 不要填到一半的，下次畫的時候重新帶入。 */
export const forgetDraft = () => {
  draft = { source: null, settings: null };
};

/**
 * `source` 是帶入哪一次的設定（沒有跑過的話是 undefined）。
 * 一次跑完、失敗或停掉時叫 `onFinish`，給它跑完的資料夾名字，沒跑完是 null。
 */
export async function renderRunForm(page, source, onFinish, signal) {
  const form = el("form", { class: "card" }, el("p", { class: "muted" }, text("loading")));
  const progress = el("section", { class: "card", hidden: "" });
  page.append(el("h2", {}, text("new_run")), form, progress);

  let options;
  try {
    options = await call("options", { signal });
  } catch (error) {
    if (!signal.aborted) form.replaceChildren(el("p", {}, text("no_options", error.message)));
    return;
  }
  if (!options.symbols.length) {
    form.replaceChildren(el("p", {}, text("no_data")));
    return;
  }
  if (!draft.settings || draft.source !== source?.name) {
    draft = { source: source?.name, settings: startFrom(options, source?.settings) };
  }
  const submit = el("button", { type: "submit", class: "primary" }, text("start"));
  drawForm(form, options, draft.settings, submit);

  /** 一直看到跑完。`isMine`：剛剛從這頁開始的，或打開時就在跑的，跑完才通知。 */
  async function watch(isMine) {
    try {
      let status = await call("job", { signal });
      const isWatching = isMine || status.state === "running";
      while (status.state === "running") {
        showProgress(progress, status);
        submit.disabled = true;
        await new Promise((resolve) => setTimeout(resolve, POLL));
        status = await call("job", { signal });
      }
      submit.disabled = false;
      showProgress(progress, status);
      if (isWatching) onFinish(status.run);
    } catch (error) {
      if (!signal.aborted) showError(progress, error.message);
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    try {
      await call("job", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(draft.settings),
      });
    } catch (error) {
      submit.disabled = false;
      showError(progress, error.message);
      return;
    }
    watch(true);
  });
  watch(false);
}

/** 從某一次的設定開始；對照表裡已經沒有的、新加的，用表裡的。 */
function startFrom(options, old = {}) {
  const pick = (value, choices) => (choices.includes(value) ? value : choices[0]);
  const strategy = pick(old.strategy, Object.keys(options.strategies));
  const plan = pick(old.risk_plan, Object.keys(options.risk_plans));
  const symbol = pick(
    old.symbol,
    options.symbols.map((s) => s.symbol),
  );
  return {
    symbol,
    first_day: old.first_day ?? null,
    last_day: old.last_day ?? null,
    strategy,
    params: filled(
      options.strategies[strategy],
      strategy === old.strategy ? old.params : {},
    ),
    risk_plan: plan,
    risk_params: filledRules(
      options.risk_plans[plan],
      plan === old.risk_plan ? old.risk_params : {},
    ),
    initial_capital: old.initial_capital ?? null, // 沒有預設，要自己填
    fee_plan: pick(old.fee_plan, options.fee_plans),
    data: pick(old.data, sourcesOf(options, symbol)),
    slippage_ticks: old.slippage_ticks ?? 0,
    latency: old.latency ?? 0,
  };
}

const filled = (params, values = {}) =>
  Object.fromEntries(params.map((p) => [p.name, values[p.name] ?? p.default]));

const filledRules = (rules, values = {}) =>
  Object.fromEntries(
    Object.entries(rules).map(([rule, params]) => [rule, filled(params, values[rule])]),
  );

const daysOf = (options, symbol) => options.symbols.find((s) => s.symbol === symbol).days;
const sourcesOf = (options, symbol) => Object.keys(daysOf(options, symbol));

/** 填的直接寫進 `settings`；換了策略、風控、商品，底下的欄位跟著換，整張重畫。 */
function drawForm(form, options, settings, submit) {
  const redraw = () => drawForm(form, options, settings, submit);
  const names = (list) => list.map((name) => [name, name]);
  const [first, last] = daysOf(options, settings.symbol)[settings.data];
  const isTick = settings.data === "tick";
  if (!isTick) settings.latency = 0; // 讀 K 棒不能有延遲

  form.replaceChildren(
    group(
      choice(text("strategy"), settings.strategy, names(Object.keys(options.strategies)), (name) => {
        settings.strategy = name;
        settings.params = filled(options.strategies[name]);
        redraw();
      }),
      ...options.strategies[settings.strategy].map((p) =>
        param(p.name, p, settings.params),
      ),
    ),
    group(
      choice(
        text("symbol"),
        settings.symbol,
        options.symbols.map(({ symbol, is_whole: isWhole }) => [
          symbol,
          isWhole ? text("whole_product", symbol) : symbol,
        ]),
        (symbol) => {
          settings.symbol = symbol;
          const sources = sourcesOf(options, symbol);
          if (!sources.includes(settings.data)) settings.data = sources[0];
          redraw();
        },
      ),
      choice(
        text("data"),
        settings.data,
        sourcesOf(options, settings.symbol).map((name) => [name, text(SOURCES[name])]),
        (name) => {
          settings.data = name;
          redraw();
        },
      ),
      dayInput(text("first_day"), settings, "first_day"),
      dayInput(text("last_day"), settings, "last_day"),
      el("p", { class: "note small muted" }, text("data_days", first, last)),
    ),
    group(
      choice(text("risk_plan"), settings.risk_plan, names(Object.keys(options.risk_plans)), (name) => {
        settings.risk_plan = name;
        settings.risk_params = filledRules(options.risk_plans[name]);
        redraw();
      }),
      ...Object.entries(options.risk_plans[settings.risk_plan]).flatMap(([rule, params]) =>
        params.map((p) => param(`${rule} · ${p.name}`, p, settings.risk_params[rule])),
      ),
    ),
    group(
      numberInput(text("capital"), settings, "initial_capital", { min: 1 }),
      choice(text("fee_plan"), settings.fee_plan, names(options.fee_plans), (name) => {
        settings.fee_plan = name;
      }),
      numberInput(text("slippage_ticks"), settings, "slippage_ticks", { min: 0, step: 1 }),
      latencyInput(settings, isTick),
    ),
    submit,
  );
}

// ---- 欄位 ----

const group = (...fields) => el("div", { class: "fields" }, ...fields);

const field = (label, input) =>
  el("label", { class: "field" }, el("span", { class: "small muted" }, label), input);

/** `choices` 是 `[值, 寫成什麼]`。 */
function choice(label, value, choices, onPick) {
  const select = el(
    "select",
    {},
    ...choices.map(([name, shown]) => el("option", { value: name }, shown)),
  );
  select.value = value;
  select.addEventListener("change", () => onPick(select.value));
  return field(label, select);
}

function numberInput(label, target, name, limits = {}) {
  const input = el("input", { type: "number", step: "any", required: "", ...limits });
  input.value = target[name] ?? "";
  input.addEventListener("input", () => {
    target[name] = input.value === "" ? null : Number(input.value);
  });
  return field(label, input);
}

/** 交易日，空白是有資料的全部。 */
function dayInput(label, target, name) {
  const input = el("input", { type: "date" });
  input.value = target[name] ?? "";
  input.addEventListener("input", () => {
    target[name] = input.value || null;
  });
  return field(label, input);
}

/** 設定存的是秒，畫面填毫秒。 */
function latencyInput(settings, isTick) {
  const input = el("input", {
    type: "number",
    min: 0,
    step: "any",
    required: "",
    disabled: isTick ? null : "",
    title: isTick ? null : text("latency_only_tick"),
  });
  input.value = Number((settings.latency * 1000).toFixed(3)); // 0.07 秒乘出來會有尾數
  input.addEventListener("input", () => {
    settings.latency = Number(input.value) / 1000;
  });
  return field(text("latency_ms"), input);
}

/** 對照表裡的一個參數，照它的型別給對應的欄位；其他型別只顯示，不能在這裡改。 */
function param(label, { name, type }, target) {
  if (type === "int") return numberInput(label, target, name, { step: 1 });
  if (type === "float") return numberInput(label, target, name);
  const input = el("input", {
    type: type === "bool" ? "checkbox" : "text",
    disabled: ["bool", "str"].includes(type) ? null : "",
  });
  if (type === "bool") input.checked = target[name];
  else input.value = type === "str" ? target[name] : JSON.stringify(target[name]);
  input.addEventListener("input", () => {
    target[name] = type === "bool" ? input.checked : input.value;
  });
  return field(label, input);
}

// ---- 進度 ----

function showProgress(card, { state, lines, run }) {
  card.hidden = state === "idle";
  if (state === "idle") return;
  const printed = el("pre", {}, lines.join("\n"));
  if (state === "running") {
    const stop = el("button", { type: "button" }, text("stop"));
    stop.addEventListener("click", () => {
      stop.disabled = true;
      call("job", { method: "DELETE" });
    });
    card.replaceChildren(
      el("div", { class: "chart-head" }, el("h3", {}, text("job_running")), stop),
      printed,
    );
  } else if (state === "done") {
    const link = `#${encodeURIComponent(run)}/overview`;
    card.replaceChildren(
      el("p", {}, `${text("job_done")} `, el("a", { href: link }, text("see_result"))),
    );
  } else if (state === "stopped") {
    card.replaceChildren(el("p", {}, text("job_stopped")));
  } else {
    showError(card, lines.at(-1) ?? "");
    card.append(el("details", {}, el("summary", {}, text("job_details")), printed));
  }
}

function showError(card, reason) {
  card.hidden = false;
  card.replaceChildren(
    el("p", {}, el("span", { class: "icon error" }, "✖"), text("job_failed", reason)),
  );
}
