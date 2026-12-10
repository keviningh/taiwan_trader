"""
績效指標：拿回測產出做統計，回答「這次跑得好不好」。

跟 compare.py 的分工：compare 是「兩份結果一不一致」（驗證），這裡是「這次表現如何」
（分析）——後者沒有 WT 可以對照，因為它的 WtBtAnalyst 在寫 Excel 時掛掉了。

跟 engine 的分工：engine 負責模擬（時間推進、成交、記帳），這裡只讀它的產出。
WonderTrader 自己也是這樣切的——WtBtEngine 跑回測，WtBtAnalyst 另外讀輸出算績效
（見 backtest_wt/bt_futures.py），而且分得比這裡更開（它是讀檔案，我們直接收物件）。

跟 report.py 的分工：這裡只算，report 只呈現（終端機與圖檔）。所以這個模組刻意
維持零第三方依賴——之後要對它做 property-based testing，不該連 matplotlib 一起裝。

全部是純函式，沒有狀態：餵一條手刻的權益曲線就能驗算，不用跑完整回測。
"""

import math
from datetime import date, datetime, timedelta
from typing import NamedTuple

from core.account import Trade
from core.engine import BacktestResult, EquityPoint


class Summary(NamedTuple):
    """一次回測的績效摘要。"""

    # ---- 損益 ----
    gross_pnl: float  # 已實現「毛」損益（未扣手續費）
    unrealized: float  # 未平倉部位的浮動損益（回測結束時還開著的那些）
    fee: float  # 交易成本總額 = commission + tax（含未平倉部位的開倉費用）
    commission: float  # 其中的手續費
    tax: float  # 其中的交易稅
    net_pnl: float  # 帳戶淨變化 = gross_pnl + unrealized - fee
    fee_ratio: float  # 交易成本 / |已實現毛損益|——看成本吃掉多少

    # ---- 風險 ----
    # 回撤的絕對金額本身沒有參照點（-170 萬是大是小？），所以配一個「佔初始資金
    # 幾倍」的比值。用初始資金當分母而不是業界慣用的「相對前高」，是因為這份資料的
    # 權益會穿越 0——固定且為正的分母才算得出東西。
    max_drawdown: float  # 最大回撤，絕對金額（負值）
    drawdown_ratio: float  # |最大回撤| / 初始資金
    drawdown_peak_date: datetime  # 回撤起點（當時的歷史最高點）
    drawdown_trough_date: datetime  # 回撤最低點
    drawdown_duration: timedelta  # 高點到低點花了多久
    peak_equity: float  # 整段期間的最高權益
    trough_equity: float  # 整段期間的最低權益
    max_daily_loss: float  # 最慘的一天賠多少
    max_daily_loss_date: date  # 那天是哪天
    underwater_ratio: float  # 權益低於歷史高點的時間佔比——1.0 代表從沒創過新高
    return_on_capital: float  # 淨損益 / 初始資金

    # ---- 交易 ----
    trade_count: int
    win_rate: float
    profit_factor: float  # 總獲利 / |總虧損|，>1 才是賺錢
    expectancy: float  # 每筆交易的平均淨損益 = net_pnl / trade_count
    max_consecutive_losses: int  # 最長連續虧損筆數——心理上撐不撐得住看這個
    avg_holding: timedelta  # 平均持倉時間

    # ---- 警訊 ----
    ruin_date: datetime | None  # 權益首次 <= 0 的交易日；沒發生就是 None


def max_drawdown(curve: list[EquityPoint]) -> tuple[float, datetime, datetime]:
    """
    回傳 (最大回撤金額, 回撤起點時間, 回撤低點時間)。回撤是負值，沒有回撤時為 0。
    """

    if not curve:
        raise ValueError("空的權益曲線")

    running_peak = curve[0].equity
    running_peak_dt = dd_peak_dt = dd_trough_dt = curve[0].dt
    max_dd = 0.0
    for point in curve:
        if point.equity > running_peak:
            running_peak = point.equity
            running_peak_dt = point.dt

        drawdown = point.equity - running_peak
        if drawdown < max_dd:
            max_dd = drawdown
            dd_peak_dt = running_peak_dt
            dd_trough_dt = point.dt

    return max_dd, dd_peak_dt, dd_trough_dt


def trade_stats(trades: list[Trade]) -> tuple[int, float, float, timedelta]:
    """
    回傳 (交易次數, 勝率, 獲利因子, 平均持倉時間)。

    「勝」的定義用「淨」損益（已扣交易成本）——一趟來回手續費 80 元、期交稅約 360 元，
    而持倉常常只有一兩分鐘，很多交易毛是正的但扣完成本變負，用毛算會得到一個好看
    但不誠實的勝率。**稅是手續費的 4.5 倍，所以真正在殺勝率的是稅**。
    獲利因子同樣以淨損益計算，兩者口徑一致。
    """
    if not trades:
        raise ValueError("空的交易")

    total_win = total_loss = 0.0
    win_count = 0
    total_holding = timedelta()
    for trade in trades:
        total_holding += trade.exit_dt - trade.entry_dt
        net_pnl = trade.gross_pnl - trade.fee

        if net_pnl > 0:
            total_win += net_pnl
            win_count += 1
        else:
            total_loss += net_pnl

    trade_count = len(trades)
    win_rate = win_count / trade_count
    profit_factor = math.inf if total_loss == 0 else total_win / abs(total_loss)
    avg_holding = total_holding / trade_count
    return trade_count, win_rate, profit_factor, avg_holding


def worst_day(curve: list[EquityPoint], initial_capital: float) -> tuple[float, date]:
    """
    回傳 (最大單日虧損, 那天的日期)。虧損是負值；全部都是賺的話回傳最小的那個漲幅。

    按交易日彙總（每天取最後一筆權益），再看相鄰兩天的差。第一天的比較基準是初始資金。
    """
    by_day: dict[date, float] = {}
    for p in curve:
        by_day[p.trading_date] = p.equity  # 後蓋前，留下當日最後一筆

    prev = initial_capital
    changes = []
    for d in sorted(by_day):
        changes.append((by_day[d] - prev, d))
        prev = by_day[d]
    return min(changes)


def underwater_ratio(curve: list[EquityPoint]) -> float:
    """
    權益低於「當時歷史最高點」的時間佔比。

    1.0 代表整段期間從沒創過新高——比最大回撤更能說明「這個策略有沒有在賺錢的時候」。
    """
    peak = curve[0].equity
    under = 0
    for p in curve:
        peak = max(peak, p.equity)
        under += p.equity < peak
    return under / len(curve)


def max_consecutive_losses(trades: list[Trade]) -> int:
    """
    最長的連續虧損筆數（以淨損益判斷，跟 trade_stats 的勝敗口徑一致）。
    """
    longest = current = 0
    for t in trades:
        current = current + 1 if t.gross_pnl - t.fee <= 0 else 0
        longest = max(longest, current)
    return longest


def find_ruin_date(curve: list[EquityPoint]) -> datetime | None:
    """
    權益首次跌到 0 以下的交易日；沒發生就回傳 None。
    """

    for point in curve:
        if point.equity <= 0:
            return point.dt

    return None


def summarize(result: BacktestResult) -> Summary:
    """
    把上面幾個湊成一份摘要。

    損益的三個數字取自權益曲線的最後一點而不是 trades 加總——後者只涵蓋已平倉的
    交易，會漏掉回測結束時還開著的部位（那筆的浮動損益跟開倉費都是真實的帳戶變化）。
    """
    curve = result.equity_curve
    if not curve:
        raise ValueError("空的權益曲線")

    last = curve[-1]
    initial = result.initial_capital
    net_pnl = last.realized + last.unrealized - last.fee
    max_dd, dd_peak_dt, dd_trough_dt = max_drawdown(curve)
    trade_count, win_rate, profit_factor, avg_holding = trade_stats(result.trades)
    daily_loss, daily_loss_date = worst_day(curve, initial)
    equities = [p.equity for p in curve]

    return Summary(
        gross_pnl=last.realized,
        unrealized=last.unrealized,
        fee=last.fee,
        commission=last.commission,
        tax=last.tax,
        net_pnl=net_pnl,
        fee_ratio=last.fee / abs(last.realized) if last.realized else math.inf,
        max_drawdown=max_dd,
        drawdown_ratio=abs(max_dd) / initial,
        drawdown_peak_date=dd_peak_dt,
        drawdown_trough_date=dd_trough_dt,
        drawdown_duration=dd_trough_dt - dd_peak_dt,
        peak_equity=max(equities),
        trough_equity=min(equities),
        max_daily_loss=daily_loss,
        max_daily_loss_date=daily_loss_date,
        underwater_ratio=underwater_ratio(curve),
        return_on_capital=net_pnl / initial,
        trade_count=trade_count,
        win_rate=win_rate,
        profit_factor=profit_factor,
        expectancy=net_pnl / trade_count,
        max_consecutive_losses=max_consecutive_losses(result.trades),
        avg_holding=avg_holding,
        ruin_date=find_ruin_date(curve),
    )
