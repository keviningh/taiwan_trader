"""
把自己引擎的結果跟 WonderTrader 的 closes.csv 對照。

分四階段看，順序不可換——訊號不一致時比損益毫無意義，這等於做二分搜尋定位差異：
  階段一：訊號序列——同一時間進場、同一時間出場、同方向。
          先確認 dual_thrust.py 的翻譯是忠實的。
  階段二：逐筆成交價。
  階段三：逐筆**毛損益**。手續費與稅分開列出，不參與斷言。
  階段四：逐交易日權益曲線，只斷言 realized / unrealized。費用與最終權益只列出、不斷言
          （見 Design 決策 #1、#16）。
          這也是唯一碰得到未平倉評價與交易日歸屬的階段。

任何一個階段有差（或費用的量級檢查沒過），`compare()` 回傳 False，verify 腳本以 exit 1 結束 —— 不用靠人眼看輸出。

比對目標是 closes.csv（完整來回），不是 trades.csv（單次成交）——
後者每列是一個 OPEN 或 CLOSE 動作，跟 Trade 的結構不同。

WT 每個商品只有一個費率，`wt_config` 把稅與手續費折進去：手續費按金額比例（股票）就一起折，
每口固定（期貨）就只剩稅。所以 WT 的費用欄位裝什麼要由呼叫端說（`wt_fee_has_commission`）。
WT 那側載入時一律放在 `tax`、`commission` 為 0，比對時用 `fee`（兩者之和）就是那個欄位。

費用只做量級檢查（`fee_tolerance`，相對差）：擋的是設定被 WT 解讀錯，例如比率沒乘上合約乘數會差好幾個
數量級。容許多少由呼叫端給 —— 期貨 WT 用 HOT 價算稅，差的是復權係數；股票只差 csv 的捨入。
"""

from datetime import date, datetime
from pathlib import Path
from typing import NamedTuple

from core.account import Trade
from core.engine import BacktestResult, EquityPoint

# funds.csv 寫到小數 2 位，比對留一點浮點誤差空間
EQUITY_TOLERANCE = 0.01

MAX_MISMATCHES_SHOWN = 1

# WT 的 closes.csv 價格只寫到小數 1 位，我們的來源資料是 2 位。比對時把自己的值
# 也四捨五入到同樣精度，否則會被純顯示差異淹沒（WT 內部是用完整精度算的——損益逐筆
# 完全一致就是證明，所以階段三不需要這個處理）。
WT_PRICE_DECIMALS = 1

# WT 的 closes.csv 用 YYYYMMDDHHMM，例如 202608140847
WT_DT_FORMAT = "%Y%m%d%H%M"


class RoundTrip(NamedTuple):
    """兩邊共通的比對格式，欄位取交集——WT 有的 maxprofit/tag 等這裡用不到。"""

    qty: int  # 帶號：正為多、負為空（跟 account.Trade 同一個表示法）
    entry_dt: datetime
    entry_price: float
    exit_dt: datetime
    exit_price: float
    gross_pnl: float  # 未扣手續費——WT 的 profit 就是這個口徑，載入時統一
    commission: float = 0.0  # 這一趟的手續費（WT 的 closes.csv 沒有這欄，填 0）
    tax: float = 0.0  # 這一趟的交易稅（WT 收不到，恆為 0）


class DailyEquity(NamedTuple):
    """每個交易日收盤時的帳戶狀態，兩邊共通的比對格式（對應 WT 的 funds.csv 一列）。"""

    date: date
    realized: float  # 累計已實現「毛」損益  <-> closeprofit
    unrealized: float  # 當下未實現            <-> positionprofit
    commission: float  # 累計手續費。WT 收不到，永遠是 0
    dynbalance: float  # 權益相對初始資金的變化。自己這邊含手續費，WT 那邊沒有
    tax: float = 0.0  # 累計交易稅            <-> WT funds.csv 的 fee 欄

    @property
    def fee(self) -> float:
        """總費用 = 手續費 + 交易稅。跟 `Lot.fee` / `Trade.fee` / `Account.fee` 同一個口徑。"""
        return self.commission + self.tax


class ComparableRun(NamedTuple):
    """
    一次回測的產出，正規化成兩邊共通的口徑。
    """

    trades: list[RoundTrip]
    daily_equity: list[DailyEquity]
    closed_commission: float  # 已平倉交易的手續費總和。WT 收不到，是 0
    closed_tax: float = 0.0  # 已平倉交易的交易稅總和（兩邊都有，可對照）


def load_wt_closes(path: Path) -> list[RoundTrip]:
    """讀 WT 的 closes.csv。欄位：
    code,direct,opentime,openprice,closetime,closeprice,qty,profit,maxprofit,maxloss,
    totalprofit,entertag,exittag,openbarno,closebarno
    """
    rows = []
    lines = path.read_text(encoding="utf-8").splitlines()[1:]
    for line in lines:
        if not line:
            continue
        f = line.split(",")
        rows.append(
            RoundTrip(
                # WT 把方向跟口數分成兩欄，這裡合併成帶號口數，跟自己的表示法一致
                qty=int(f[6]) * (1 if f[1] == "LONG" else -1),
                entry_dt=datetime.strptime(f[2], WT_DT_FORMAT),
                entry_price=float(f[3]),
                exit_dt=datetime.strptime(f[4], WT_DT_FORMAT),
                exit_price=float(f[5]),
                gross_pnl=float(f[7]),  # profit 是毛損益，手續費 WT 記在 funds.csv
                commission=0.0,  # closes.csv 沒有這欄
                tax=0.0,  # WT 收不到稅
            )
        )
    return rows


def load_wt_final_net(path: Path) -> float:
    """
    closes.csv 最後一列的 totalprofit：已平倉交易的累計「淨」損益（毛 - 手續費）。

    WT 的 closes.csv 沒有逐筆手續費欄位，但有這個累計淨值，所以拿它跟毛損益總和
    相減就能反推出手續費——不需要去讀 funds.csv（那是階段四的事，而且口徑不同：
    funds.csv 的 fee 含未平倉部位的開倉費，這裡只涵蓋已平倉的交易）。
    """
    last = path.read_text(encoding="utf-8").splitlines()[-1].split(",")
    return float(last[10])


def load_wt_funds(path: Path, *, holidays: set[date]) -> list[DailyEquity]:
    """
    讀 WT 的 funds.csv。欄位：date,closeprofit,positionprofit,dynbalance,fee

    假日前一晚的夜盤，WT 會在午夜多寫一列、標成假日當天，下一個交易日因此出現兩列
    （見 Design 決策 #35）—— 所以跳過假日、同一天取最後一列。
    """
    by_day: dict[date, DailyEquity] = {}
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if not line:
            continue
        f = line.split(",")
        d = datetime.strptime(f[0], "%Y%m%d").date()
        if d in holidays:
            continue
        by_day[d] = DailyEquity(
            date=d,
            realized=float(f[1]),
            unrealized=float(f[2]),
            dynbalance=float(f[3]),
            commission=0.0,  # WT 收不到手續費
            tax=float(f[4]),  # 交易稅。
        )
    return sorted(by_day.values(), key=lambda r: r.date)


def to_round_trip(t: Trade) -> RoundTrip:
    """
    把自己的 Trade 轉成共通格式。時間兩邊都已經是 datetime、損益兩邊都是毛值，
    所以這裡是純粹的欄位搬運，不需要任何換算。
    """
    return RoundTrip(
        qty=t.qty,
        entry_dt=t.entry_dt,
        entry_price=t.entry_price,
        exit_dt=t.exit_dt,
        exit_price=t.exit_price,
        gross_pnl=t.gross_pnl,
        commission=t.commission,
        tax=t.tax,
    )


def to_daily_equity(curve: list[EquityPoint]) -> list[DailyEquity]:
    """
    把逐根 bar 的權益曲線彙總成每個交易日一筆——取每個交易日的最後一根。

    dynbalance 這裡是從三個成分算出來的（realized + unrealized - fee），而不是用
    EquityPoint.equity 減初始資金，這樣就不需要把初始資金一路傳進來，而且跟 WT 的
    公式定義一致。
    """
    by_day: dict[date, EquityPoint] = {}
    for p in curve:
        # 同一天後面的點會覆蓋前面的，迴圈結束時留下的自然就是當日最後一根。
        by_day[p.trading_date] = p

    return [
        DailyEquity(
            date=d,
            realized=p.realized,
            unrealized=p.unrealized,
            commission=p.commission,
            # dynbalance 放**真實**權益變化（含稅）。
            dynbalance=p.realized + p.unrealized - p.fee,
            tax=p.tax,
        )
        for d, p in sorted(by_day.items())
    ]


def load_wt_run(output_dir: Path, *, holidays: set[date]) -> ComparableRun:
    """從 WT 的輸出目錄組出可比對的結果。"""
    trades = load_wt_closes(output_dir / "closes.csv")
    # closes.csv 沒有費用欄，但有 totalprofit（累計淨損益），毛 - 淨即為 WT 收的費用。
    # 注意這只涵蓋已平倉的交易，跟 funds.csv 的 fee（含未平倉部位的開倉費）口徑不同。
    net = load_wt_final_net(output_dir / "closes.csv")
    return ComparableRun(
        trades=trades,
        daily_equity=load_wt_funds(output_dir / "funds.csv", holidays=holidays),
        closed_commission=0.0,  # WT 收不到手續費
        closed_tax=sum(t.gross_pnl for t in trades) - net,
    )


def to_comparable(result: BacktestResult) -> ComparableRun:
    """把自己引擎的產出轉成同一個格式。"""
    trades = [to_round_trip(t) for t in result.trades]
    return ComparableRun(
        trades=trades,
        daily_equity=to_daily_equity(result.equity_curve),
        closed_commission=sum(t.commission for t in trades),
        closed_tax=sum(t.tax for t in trades),
    )


def compare_signals(mine: ComparableRun, wt: ComparableRun) -> bool:
    """階段一：只比進出場時間與方向，不看價格。回傳是否完全一致。"""
    mine, wt = mine.trades, wt.trades
    print(f"筆數  mine={len(mine)}  wt={len(wt)}")

    shown = 0
    for i in range(min(len(mine), len(wt))):
        m, w = mine[i], wt[i]
        if (m.entry_dt, m.exit_dt, m.qty) == (w.entry_dt, w.exit_dt, w.qty):
            continue
        if shown == 0:
            print(f"\n第一筆不一致在 index {i}：")
        if shown < MAX_MISMATCHES_SHOWN:
            fmt = "%m/%d %H:%M"
            print(
                f"  [{i}] mine: {m.entry_dt:{fmt}} -> {m.exit_dt:{fmt}}  qty={m.qty:+d}"
            )
            print(
                f"       wt  : {w.entry_dt:{fmt}} -> {w.exit_dt:{fmt}}  qty={w.qty:+d}"
            )
        shown += 1

    if shown:
        print(f"\n共 {shown} 筆訊號不一致 → 翻譯還沒對齊，先別看損益")
        return False
    if len(mine) != len(wt):
        print("\n前面重疊的部分訊號一致，但筆數不同（暖身期或收尾處理不同？）")
        return False

    print("\n訊號完全一致 ✓")
    return True


def compare_fills(mine: ComparableRun, wt: ComparableRun) -> int:
    """階段二：訊號一致後，比成交價——差異只可能來自成交假設。回傳不同的筆數。"""
    mine, wt = mine.trades, wt.trades
    shown = 0
    for i, (m, w) in enumerate(zip(mine, wt)):
        d = WT_PRICE_DECIMALS
        if (round(m.entry_price, d), round(m.exit_price, d)) == (
            w.entry_price,
            w.exit_price,
        ):
            continue
        if shown < MAX_MISMATCHES_SHOWN:
            print(
                f"  [{i}] 進場 mine={m.entry_price} wt={w.entry_price}"
                f"   出場 mine={m.exit_price} wt={w.exit_price}"
            )
        shown += 1

    print(f"成交價不同的筆數：{shown} / {len(mine)}")
    return shown


def compare_pnl(
    mine: ComparableRun, wt: ComparableRun, *, wt_fee_has_commission: bool
) -> int:
    """
    階段三：損益。兩邊在載入時都已經正規化成毛損益，所以這裡若還有差，
    代表的是記帳本身的問題（契約乘數、方向、口數），而不是手續費口徑。回傳逐筆毛損益不同的筆數。

    csv 只寫到小數 2 位，所以總計層級出現個位數的差異是顯示精度，不是記帳錯誤。
    """
    mine_comm, wt_comm = mine.closed_commission, wt.closed_commission
    mine_tax, wt_tax = mine.closed_tax, wt.closed_tax
    mine, wt = mine.trades, wt.trades
    shown = 0
    for i, (m, w) in enumerate(zip(mine, wt)):
        diff = m.gross_pnl - w.gross_pnl
        if abs(diff) < 0.01:
            continue
        if shown < MAX_MISMATCHES_SHOWN:
            print(
                f"  [{i}] 毛損益 mine={m.gross_pnl:>12,.0f}  wt={w.gross_pnl:>12,.0f}"
                f"   差={diff:>12,.0f}"
            )
        shown += 1

    print(f"逐筆毛損益不同的筆數：{shown} / {len(mine)}")
    print()
    mine_gross = sum(m.gross_pnl for m in mine)
    wt_gross = sum(w.gross_pnl for w in wt)

    print(f"  毛損益合計   mine={mine_gross:>14,.0f}  wt={wt_gross:>14,.0f}")
    if wt_fee_has_commission:
        print(
            f"  費用合計     mine={mine_comm + mine_tax:>14,.0f}  wt={wt_comm + wt_tax:>14,.0f}"
            "   <-- WT 的費率含手續費與稅，可對照"
        )
        print(f"    手續費     mine={mine_comm:>14,.0f}")
        print(f"    交易稅     mine={mine_tax:>14,.0f}")
    else:
        print(
            f"  交易稅       mine={mine_tax:>14,.0f}  wt={wt_tax:>14,.0f}   <-- 兩邊都有，可對照"
        )
        print(
            f"  手續費合計   mine={mine_comm:>14,.0f}  wt={wt_comm:>14,.0f}   <-- WT 收不到"
        )
    print(
        f"  淨損益       mine={mine_gross - mine_comm - mine_tax:>14,.0f}"
        f"  wt={wt_gross - wt_comm - wt_tax:>14,.0f}"
    )
    print()
    print("  ※ 斷言的只有【逐筆毛損益】。費用兩行是對照用的：")
    return shown


def compare_equity(
    mine: ComparableRun,
    wt: ComparableRun,
) -> None:
    """
    階段四：逐交易日對照權益曲線。**只斷言 `realized` 與 `unrealized`**。

    為什麼費用不進斷言：期貨的 WT 只收稅（每口固定的手續費塞不進它的費率），權益必然不相等。
    費用改成列出來並說明差在哪，讀的人自己看得懂，比一個假的勾號有用。

    為什麼這一階段不能省：`realized` / `unrealized` 是**唯一**碰得到「未平倉部位的
    評價」與「損益歸到哪個交易日」的地方 —— 前三階段的來源是 closes.csv，只有已平倉
    的來回。實測把 unrealized 改用 bar.open 評價、或把交易日歸屬改成掛鐘日期
    （不滾夜盤，違反決策 #10），前三階段全綠，只有這裡會紅（25/42 與 40/42 天）。

    以 WT 的日期為準 —— 自己的曲線若多出暖身期那幾天（還沒開始交易，全是 0），
    那不是錯誤。
    """
    mine_rows, wt_rows = mine.daily_equity, wt.daily_equity
    mine_by_date = {d.date: d for d in mine_rows}
    extra = len(mine_rows) - len(wt_rows)
    print(
        f"交易日數  mine={len(mine_rows)}  wt={len(wt_rows)}"
        + (f"（多 {extra} 天，多半是暖身期）" if extra > 0 else "")
    )

    missing = [w.date for w in wt_rows if w.date not in mine_by_date]
    if missing:
        print(
            f"⚠️ 自己的曲線缺少 {len(missing)} 個 WT 有的交易日，第一個是 {missing[0]}"
        )

    shown = 0
    for w in wt_rows:
        m = mine_by_date.get(w.date)
        if m is None:
            continue
        diffs = {
            "realized": m.realized - w.realized,
            "unrealized": m.unrealized - w.unrealized,
        }
        if all(abs(v) < EQUITY_TOLERANCE for v in diffs.values()):
            continue
        if shown < MAX_MISMATCHES_SHOWN:
            print(f"\n  {w.date} 不一致：")
            for k, diff in diffs.items():
                mark = "  <-- 差這裡" if abs(diff) >= EQUITY_TOLERANCE else ""
                print(
                    f"    {k:<11} mine={getattr(m, k):>14,.0f}"
                    f"  wt={getattr(w, k):>14,.0f}  差={diff:>12,.0f}{mark}"
                )
        shown += 1

    print(f"\n逐日不一致的天數：{shown} / {len(wt_rows)}")
    if not shown and not missing:
        print("✓ realized / unrealized 逐日完全一致")
    return shown + len(missing)


def _report_costs(
    mine_by_date: dict,
    wt_rows: list[DailyEquity],
    *,
    wt_fee_has_commission: bool,
    fee_tolerance: float,
) -> bool:
    """
    階段四的費用區塊：費用的值**只列出、不斷言**（原因見 `compare_equity` 的 docstring），
    只有量級檢查算數 —— 回傳是否在 `fee_tolerance` 以內。

    WT 的費用欄位含手續費時（股票），拿自己的手續費 + 稅跟它比；只有稅時（期貨），只比稅。
    比的那一行有個量級檢查 —— 它擋不了小數點後的差異（本來也不該擋），但擋得住
    「WT 把設定解讀錯」那一類，例如比率沒乘上合約乘數會差 200 倍。這是目前唯一在守
    `products.json` 的稅 + `fee_plans.json` 的手續費 → `wt_config.py` → WT 這條鏈的東西。
    """
    if not wt_rows:
        return True
    w = wt_rows[-1]
    m = mine_by_date.get(w.date)
    if m is None:  # 缺的那天已經算在階段四
        return True

    print()
    print("  ── 交易成本（只列出；量級超過容許值才算失敗）" + "─" * 12)
    mine_cost, wt_cost = (m.fee, w.fee) if wt_fee_has_commission else (m.tax, w.tax)
    diff = mine_cost - wt_cost
    rel = abs(diff) / mine_cost if mine_cost else 0.0
    if rel > fee_tolerance:
        flag = f"  <-- ⚠️ 差 {rel:.1e}，超過 {fee_tolerance:.1e}，檢查 backtest_wt/common/fees.json"
    elif wt_fee_has_commission:
        flag = f"  <-- 差 {diff:,.0f}（{rel:.1e}）"
    else:
        flag = f"  <-- 差 {diff:,.0f}（{rel:.1e}，自己用 RAW 價、WT 用 HOT 價）"

    if wt_fee_has_commission:
        print(f"  費用合計   mine={m.fee:>14,.0f}  wt={w.fee:>14,.0f}{flag}")
        print(f"    手續費   mine={m.commission:>14,.0f}")
        print(f"    交易稅   mine={m.tax:>14,.0f}")
    else:
        print(f"  交易稅     mine={m.tax:>14,.0f}  wt={w.tax:>14,.0f}{flag}")
        print(
            f"  手續費     mine={m.commission:>14,.0f}  wt={w.commission:>14,.0f}"
            "   <-- WT 的費用欄位拿去收稅了，收不到手續費"
        )
    print(f"  最終權益   mine={m.dynbalance:>14,.0f}  wt={w.dynbalance:>14,.0f}")
    explained = (
        "兩邊收一樣的費用" if wt_fee_has_commission else "-(手續費 + 稅的復權校正)"
    )
    print(f"  權益差距   {m.dynbalance - w.dynbalance:>33,.0f}   = {explained}")
    return rel <= fee_tolerance


def compare(
    mine: ComparableRun,
    wt: ComparableRun,
    *,
    wt_fee_has_commission: bool,
    fee_tolerance: float,
) -> bool:
    """
    四階段對帳的進入點。兩邊都已經轉成 ComparableRun 才進來。全部一致（費用量級也在容許內）才回傳 True。

    `wt_fee_has_commission`：WT 的費用欄位有沒有含手續費；`fee_tolerance`：費用容許的相對差
    （都見模組說明）。只影響費用怎麼對照，不影響四階段的斷言。
    """
    print("=" * 60)
    print("階段一：進出場時機與方向")
    print("=" * 60)
    if not compare_signals(mine, wt):
        return _verdict(["階段一 訊號"])

    failed = []

    print()
    print("=" * 60)
    print("階段二：成交價")
    print("=" * 60)
    if compare_fills(mine, wt):
        failed.append("階段二 成交價")

    print()
    print("=" * 60)
    print("階段三：損益（毛損益口徑）")
    print("=" * 60)
    if compare_pnl(mine, wt, wt_fee_has_commission=wt_fee_has_commission):
        failed.append("階段三 逐筆毛損益")

    print()
    print("=" * 60)
    print("階段四：權益曲線（逐交易日）")
    print("=" * 60)
    if compare_equity(mine, wt):
        failed.append("階段四 逐日 realized / unrealized")
    fees_ok = _report_costs(
        {d.date: d for d in mine.daily_equity},
        wt.daily_equity,
        wt_fee_has_commission=wt_fee_has_commission,
        fee_tolerance=fee_tolerance,
    )
    if not fees_ok:
        failed.append("費用量級")
    return _verdict(failed)


def _verdict(failed: list[str]) -> bool:
    """最後一行結論：哪幾項有差。全部一致回傳 True。"""
    print()
    print("=" * 60)
    if failed:
        print(f"✗ 對帳失敗：{'、'.join(failed)}")
        return False
    print("✓ 四個階段全部一致，費用量級在容許內")
    return True
