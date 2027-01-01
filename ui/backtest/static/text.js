// 畫面上的每一句，中文、英文寫在一起。紀錄裡的內容（策略名字、標記、原因）不在這裡，檔案怎麼寫就怎麼顯示。

const LANGUAGES = ["zh-Hant", "en"]; // 跟下面每一句的順序一樣

const TEXTS = {
  // 外框
  title: ["回測", "Backtests"],
  runs: ["跑過的回測", "Past runs"],
  other_language: ["EN", "中文"], // 按鈕寫的是按下去會變成哪一種
  charts_by: ["圖表：", "Charts: "],
  not_finished: ["沒跑完", "unfinished"],
  period: ["{} ～ {}", "{} to {}"],
  started: ["執行於 {}", "started {}"],
  no_server: [
    "連不到伺服器，請確認 run_backtest_ui.py 還開著。",
    "Cannot reach the server. Is run_backtest_ui.py still running?",
  ],
  no_runs: [
    "還沒有跑過的回測，先到「跑回測」跑一次。",
    "No runs yet. Start one under New run.",
  ],
  new_run: ["跑回測", "New run"],
  results: ["回測結果", "Results"],
  compare: ["比較", "Compare"],
  start: ["執行", "Start"],
  ticked: [
    "勾 2 到 {} 次，要同一個商品，已勾 {} 次",
    "Tick 2 to {} runs of the same symbol, {} ticked",
  ],
  copy_hint: ["點哪一次，就帶入那次的設定", "Click a run to copy its settings"],
  compare_hint: [
    "在左邊勾 2 到 {} 次同一個商品的，再按「執行」。",
    "Tick 2 to {} runs of the same symbol on the left, then press Start.",
  ],
  wait_for_finish: [
    "這次還沒跑完，或中途停掉了。跑完再回到這個視窗就會更新。",
    "This run has not finished, or was stopped. Come back to this window once it is done.",
  ],
  delete: ["刪除", "Delete"],
  still_running: ["正在跑，先停掉才能刪", "Still running, stop it before deleting"],
  delete_title: ["刪除這次回測？", "Delete this run?"],
  delete_warning: [
    "整個資料夾都會刪掉，不能復原。",
    "The whole folder will be deleted. This cannot be undone.",
  ],
  cancel: ["取消", "Cancel"],
  delete_failed: ["刪不掉：{}", "Cannot delete it: {}"],
  overview: ["總覽", "Overview"],
  trades: ["K 線與交易", "Chart and trips"],
  breakdown: ["交易分類", "Breakdown"],
  settings: ["設定", "Settings"],

  // 單位
  amount: ["{} 元", "{} TWD"],
  minutes: ["{} 分鐘", "{} min"],
  days: ["{} 天", "{} days"],
  trip_count: ["{} 趟", "{} trips"],

  // 指標；`_help` 是這個詞的意思，滑鼠移過去才顯示
  net_pnl: ["淨利", "Net P&L"],
  net_pnl_help: [
    "總共賺賠多少，扣掉手續費和稅，包括還沒平倉的部位。百分比是除以初始資金。",
    "Everything won and lost, after commission and tax, open position included. The percentage is of the initial capital.",
  ],
  max_drawdown: ["最大回撤", "Max drawdown"],
  max_drawdown_help: [
    "權益從最高點往下掉，最多掉了多少，看的是中間最慘會賠多少。百分比是除以那個最高點。",
    "The deepest fall of the equity from a peak: how bad it got on the way. The percentage is of that peak.",
  ],
  sharpe: ["夏普比率", "Sharpe ratio"],
  sharpe_help: [
    "Sharpe ratio：平均每天的報酬 ÷ 每天報酬上下跳的幅度，換算成一年。越高代表賺得越穩，負的是賠錢。",
    "Average daily return ÷ how much the daily returns jump around, scaled to a year. Higher is steadier; negative means a loss.",
  ],
  sortino: ["索丁諾比率", "Sortino ratio"],
  sortino_help: [
    "Sortino ratio：跟夏普比率一樣，但只算賠錢那幾天的波動，大賺的日子不會被當成風險。",
    "Like the Sharpe ratio, but only losing days count as volatility, so big winning days are not treated as risk.",
  ],
  win_rate: ["勝率", "Win rate"],
  win_rate_help: [
    "有賺錢的趟數 ÷ 全部的趟數，扣掉手續費和稅之後算。",
    "Trips that made money ÷ all trips, after commission and tax.",
  ],
  payoff_ratio: ["盈虧比", "Payoff"],
  payoff_ratio_help: [
    "賺錢的那些趟平均賺多少 ÷ 賠錢的那些趟平均賠多少。",
    "Average gain of the winning trips ÷ average loss of the losing trips.",
  ],
  profit_factor: ["獲利因子", "Profit factor"],
  profit_factor_help: [
    "總共賺的 ÷ 總共賠的。大於 1 才是賺錢。",
    "Total gains ÷ total losses. Above 1 means a profit.",
  ],
  average_pnl: ["平均每趟", "Average trip"],
  average_pnl_help: [
    "平均一趟賺賠多少元，扣掉手續費和稅。",
    "Average profit or loss of one trip in TWD, after commission and tax.",
  ],
  losing_streak: ["最多連賠", "Losing streak"],
  losing_streak_help: [
    "最多連續幾趟沒有賺錢，剛好打平的也算。",
    "The most trips in a row that made no money. Breaking even counts as no money.",
  ],
  average_holding: ["平均持有", "Avg. holding"],
  average_holding_help: ["一趟從進場到出場，平均多久。", "Average time from entry to exit."],
  days_in_market: ["有部位的天數", "Days in market"],
  days_in_market_help: [
    "有部位、或當天有成交的交易日。",
    "Trading days with a position or a fill.",
  ],
  total_days: ["總共 {} 個交易日", "of {} trading days"],
  trips: ["趟數", "Trips"],
  trips_help: [
    "進場到出場算一趟，分批平倉會算成好幾趟。",
    "One entry to one exit. A position closed in parts counts as several trips.",
  ],
  pnl: ["損益", "P&L"],

  // 總覽
  costs_title: ["淨利怎麼來的（元）", "Where the net P&L comes from (TWD)"],
  before_costs: ["不算成本", "Before costs"],
  fill_difference: ["成交價差", "Fill difference"],
  fill_difference_help: [
    "市價單的成交價，跟送單那一刻的最新價差多少。包括設定的滑價，和等到成交這段時間價格的變動，所以滑價填 0 也會有。",
    "How far market orders filled from the last price when they were sent. It covers the slippage in the settings plus any price move before the fill, so it is there even with zero slippage.",
  ],
  commission: ["手續費", "Commission"],
  tax: ["稅", "Tax"],
  alerts_title: ["要注意的事", "Alerts"],
  warning: ["警告", "Warning"],
  error: ["錯誤", "Error"],
  more_alerts: ["還有 {} 件", "{} more"],
  time: ["時間", "Time"],
  contract: ["合約", "Contract"],
  kind: ["發生什麼", "What happened"],
  rule: ["規則", "Rule"],
  detail: ["原因", "Reason"],
  reduce_only: ["只准減倉", "Reduce only"],
  halt: ["停止交易", "Trading stopped"],
  flatten: ["平倉", "Position closed"],
  stuck: ["平不掉", "Cannot close"],
  trade_issue: ["有問題的成交", "Bad market data"],
  margin: ["保證金", "Margin"],
  daily_loss: ["單日虧損", "Daily loss"],
  equity_title: ["權益和回撤（元）", "Equity and drawdown (TWD)"],
  equity: ["權益", "Equity"],
  drawdown: ["回撤", "Drawdown"],
  show_all: ["看全部", "Show all"],
  loading: ["讀取中…", "Loading…"],
  no_equity: ["讀不到權益：{}", "Cannot read the equity curve: {}"],

  // 跑回測；欄位的名字跟「設定」共用
  no_options: ["讀不到可以選的項目：{}", "Cannot read the options: {}"],
  no_data: [
    "storage 裡沒有行情資料，先用 market_updater 下載。",
    "There is no market data in storage. Download some with market_updater first.",
  ],
  whole_product: ["{}（每個合約接著跑）", "{} (every contract in turn)"],
  bars_m1: ["1 分 K", "1-min bars"],
  bars_d: ["日 K", "Daily bars"],
  ticks: ["逐筆", "Ticks"],
  data_days: [
    "資料從 {} 到 {}，日期空白就是全部。",
    "Data covers {} to {}. Leave the days empty for all of it.",
  ],
  capital: ["初始資金（元）", "Initial capital (TWD)"],
  latency_ms: ["單程延遲（毫秒）", "One-way latency (ms)"],
  latency_only_tick: ["讀逐筆才能填", "Only when reading ticks"],
  stop: ["停止", "Stop"],
  job_running: ["正在跑", "Running"],
  job_done: ["跑完了。", "Finished."],
  see_result: ["看結果", "See the result"],
  job_stopped: ["停掉了。", "Stopped."],
  job_failed: ["沒有跑完：{}", "The run failed: {}"],
  job_details: ["印出來的全部", "Everything it printed"],

  // 比較
  compare_title: ["比較 {} 次回測", "Comparing {} runs"],
  period_differs: [
    "期間不一樣，數字不能直接比。",
    "The periods differ, so the numbers cannot be compared directly.",
  ],
  started_at: ["執行於", "Started"],
  period_name: ["期間", "Period"],
  different_settings: ["不一樣的設定", "Settings that differ"],
  same_settings: ["設定都一樣", "All settings are the same"],
  metrics: ["指標", "Metrics"],
  returns_title: ["報酬率（每個交易日一點）", "Return (one point per trading day)"],

  // 交易分類
  side: ["多空", "Long and short"],
  long: ["做多", "Long"],
  short: ["放空", "Short"],
  section: ["日夜盤（看進場在哪一節）", "Session (of the entry)"],
  day: ["日盤", "Day"],
  night: ["夜盤", "Night"],
  exit_tag: ["出場原因", "Exit reason"],
  no_tag: ["（沒有標記）", "(no tag)"],
  month: ["月份（看出場的交易日）", "Month (trading day of the exit)"],
  old_run: [
    "這次是加上「交易分類」之前跑的，重跑一次就會有。",
    "This run is from before the breakdown existed. Run it again to get one.",
  ],
  no_trips: ["這次沒有平掉的交易。", "This run has no closed trips."],

  // K 線與交易
  m1: ["1 分", "1 min"],
  m5: ["5 分", "5 min"],
  m15: ["15 分", "15 min"],
  m60: ["60 分", "60 min"],
  day_bar: ["日", "Day"],
  ohlcv: ["開 {}　高 {}　低 {}　收 {}　量 {}", "O {}  H {}  L {}  C {}  Vol {}"],
  zoom_in: ["買賣點太密，放大才會顯示", "Too many trades to mark, zoom in to see them"],
  buy: ["買 {}", "Buy {}"],
  sell: ["賣 {}", "Sell {}"],
  entry: ["進場", "Entry"],
  exit: ["出場", "Exit"],
  trip_side: ["多空", "Side"],
  trip_qty: ["數量", "Qty"],
  trip_entry_price: ["進場價", "Entry price"],
  trip_exit_price: ["出場價", "Exit price"],
  no_trips_in_contract: ["這個合約沒有平掉的交易。", "No closed trips in this contract."],
  no_trades: ["讀不到交易：{}", "Cannot read the trades: {}"],

  // 設定
  symbol: ["商品", "Symbol"],
  first_day: ["從哪個交易日", "First trading day"],
  last_day: ["到哪個交易日", "Last trading day"],
  every_day: ["有資料的全部", "all there is data for"],
  strategy: ["策略", "Strategy"],
  params: ["策略參數", "Strategy parameters"],
  risk_plan: ["風控", "Risk plan"],
  risk_params: ["風控參數", "Risk parameters"],
  initial_capital: ["初始資金", "Initial capital"],
  fee_plan: ["手續費方案", "Fee plan"],
  data: ["成交從哪讀", "Trades read from"],
  slippage_ticks: ["滑價（tick）", "Slippage (ticks)"],
  latency: ["單程延遲", "One-way latency"],
  milliseconds: ["{} 毫秒", "{} ms"],
};

const saved = LANGUAGES.indexOf(localStorage.getItem("language"));
let current = saved === -1 ? 0 : saved;

export const language = () => LANGUAGES[current];

/** 換成另一種，記在瀏覽器裡。換完要自己重畫。 */
export function switchLanguage() {
  current = 1 - current;
  localStorage.setItem("language", language());
}

/** 這一句用現在的語言寫；`values` 照順序填進 `{}`。 */
export function text(key, ...values) {
  if (!(key in TEXTS)) throw new Error(`no text named ${key}`);
  return values.reduce(
    (sentence, value) => sentence.replace("{}", () => value),
    TEXTS[key][current],
  );
}

/** 紀錄裡的名字換成人話：`names` 是紀錄裡的名字 -> 上面的 key，沒列的照原樣。 */
export const nameOf = (names, raw) => (raw in names ? text(names[raw]) : raw);
