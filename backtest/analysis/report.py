"""
把一次回測的結果呈現出來：終端機的 print_summary、圖檔的 draw_summary。

跟 metrics.py 的分工：metrics 算數字（純函式、可驗算、零第三方依賴），這裡只負責
呈現，不做任何統計。所以想改指標定義是去改 metrics，想改長相才來這裡。
兩種呈現放在同一個檔案，是因為它們是同一件事的兩種輸出——只是一個吐字串、一個吐 PNG。

為什麼要圖不要只有終端機：print_summary 的 20 個數字回答「結果如何」，但回答不了
「什麼時候開始壞掉」「是一路陰跌還是某天崩掉」——那要看形狀。權益曲線、水下曲線、
每日損益三張圖共用同一條 x 軸，就是為了讓「這個回撤發生在哪幾天」用眼睛對得起來。

畫的只有這個引擎自己跑出來的 BacktestResult。跟 WT 的比對是 compare.py 的事，
這裡不碰 backtest_wt/outputs_bt/ 的任何東西。

為什麼是存檔而不是 plt.show()：一是這台機器沒裝任何桌面 GUI backend（tkinter/Qt/GTK
都沒有，只有 WebAgg），show() 不會有視窗；二是圖只在螢幕上閃一下就沒了，就沒辦法
並排比較兩次跑的結果，也留不下「這張圖是哪一次跑的」。要即時看，把 PNG 開成一個
編輯器分頁擺旁邊，它會跟著檔案重繪——或者用下面的 open_in_viewer 自動開。

配色規則（不要隨手改）：整張圖只有一組意義對應顏色——藍=獲利、紅=虧損，其餘一律
是文字灰階。理由是這張圖同時有三處在編碼正負號（每日損益、瀑布圖、分佈圖），三處
用同一組顏色才不用各自附一份圖例。這組雙極色通過色盲可分辨檢查（OKLab ΔE：
protan/deutan 最差 21.6 (light) / 19.2 (dark)，正常視覺 32.3 / 29.0），換色前請重驗。
另註：台股習慣紅漲綠跌，這裡採國際慣例紅=虧損，且長條的正負已由零軸上下位置決定，
顏色只是輔助編碼；要對調把 THEMES 裡的 pos/neg 互換即可。
"""

import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # 沒有 GUI，直接出檔

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
from analysis.metrics import Summary
from core.account import Trade
from core.engine import BacktestResult, EquityPoint
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

# 字型：中文缺字會變成豆腐方塊，且 matplotlib 只會警告不會報錯，所以明確指定。
# Mono 那支只給表格用——欄位要對齊才需要等寬數字，大字號用等寬反而鬆散。
plt.rcParams["font.sans-serif"] = [
    "Noto Sans CJK TC",
    "Noto Sans CJK SC",
    "DejaVu Sans",
]
plt.rcParams["axes.unicode_minus"] = False  # 用 ASCII 減號，免得負號變豆腐

MONO = ["Noto Sans Mono CJK TC", "DejaVu Sans Mono"]

# 取自 dataviz 參考配色。light/dark 是各自挑過的步階，不是把亮色調暗。
THEMES = {
    "light": {
        "surface": "#fcfcfb",
        "page": "#f9f9f7",
        "ink": "#0b0b0b",
        "ink2": "#52514e",
        "muted": "#898781",
        "grid": "#e1e0d9",
        "axis": "#c3c2b7",
        "pos": "#2a78d6",  # 獲利
        "neg": "#e34948",  # 虧損
        "critical": "#d03b3b",
    },
    "dark": {
        "surface": "#1a1a19",
        "page": "#0d0d0d",
        "ink": "#ffffff",
        "ink2": "#c3c2b7",
        "muted": "#898781",
        "grid": "#2c2c2a",
        "axis": "#383835",
        "pos": "#3987e5",
        "neg": "#e66767",
        "critical": "#e66767",
    },
}


# ---------------------------------------------------------------- 版面座標
# 最上面那塊（標題、主數字、指標卡、分隔線）不歸 GridSpec 管，是直接用 figure 分數
# 座標疊出來的。這些值看起來像魔術數字，其實是「由上往下一層層疊」的結果：
#
#   1.0 ┬
#       │   TITLE_Y          主標題（TITLE_SIZE pt）
#       │   SUBTITLE_Y       副標題（沒傳 subtitle 就不畫這行）
#       ├── RULE_TOP         分隔線
#       │   TILE_TOP         指標卡第一列：標籤
#       │     +VALUE_DY        數值
#       │     +NOTE_DY         註解
#       │   TILE_TOP-ROW_STEP 指標卡第二列（同樣三層）
#       ├── RULE_BOTTOM      分隔線
#       │   GRID_TOP         以下全部交給 GridSpec
#   0.0 ┴
#
# RULE_BOTTOM 特別敏感：權益曲線的標題文字頂端在 0.8427、指標卡第二列註解底部在
# 0.8503，這條線只能塞在那 0.0076 的空檔裡。動到 TILE_TOP / ROW_STEP / 任何字級 /
# GRID_TOP 之後都要重新量，量法是 draw 之後讀 ax._left_title 的 window_extent。
LEFT, RIGHT = 0.055, 0.975
TITLE_Y, TITLE_SIZE = 0.985, 19
SUBTITLE_Y = 0.9695
RULE_TOP, RULE_BOTTOM = 0.9565, 0.8465
TILE_TOP, ROW_STEP = 0.9435, 0.053
VALUE_DY, NOTE_DY = -0.016, -0.0335
TILE_X0, TILE_COLS = 0.295, 4
HERO_VALUE_Y, HERO_NOTE_Y = 0.9245, 0.8815
GRID_TOP, GRID_BOTTOM = 0.824, 0.038


def _money(v: float) -> str:
    return f"{v:,.0f}"


def _fmt_holding(td) -> str:
    """timedelta -> '3 分 12 秒' / '1 天 2 時'。平均持倉常是幾分鐘，秒數不能捨掉。"""
    total = int(td.total_seconds())
    if total >= 86400:
        return f"{total // 86400} 天 {total % 86400 // 3600} 時"
    if total >= 3600:
        return f"{total // 3600} 時 {total % 3600 // 60} 分"
    if total >= 60:
        return f"{total // 60} 分 {total % 60} 秒"
    return f"{total} 秒"


def _fmt_duration(td) -> str:
    """回撤歷時用「N 天 N 時」，比 str(timedelta) 的 '2 days, 21:06:00' 好讀。"""
    total = int(td.total_seconds())
    if total >= 86400:
        return f"{total // 86400} 天 {total % 86400 // 3600} 時"
    return _fmt_holding(td)


def _style_axes(ax, c) -> None:
    """共用的軸樣式：格線與軸線都退到背景去，只留資料。"""
    ax.set_facecolor(c["surface"])
    ax.grid(True, axis="y", color=c["grid"], linewidth=0.8, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(c["axis"])
        ax.spines[side].set_linewidth(0.8)
    ax.tick_params(colors=c["muted"], labelsize=8.5, length=3, width=0.8)


def _daily_pnl(
    curve: list[EquityPoint], initial: float
) -> tuple[list[date], list[float]]:
    """
    每個交易日的權益變化。口徑跟 metrics.worst_day 完全一致（每天取最後一筆權益、
    第一天的比較基準是初始資金），所以圖上最深的那根一定等於 max_daily_loss。
    """
    by_day: dict[date, float] = {}
    for p in curve:
        by_day[p.trading_date] = p.equity

    days, changes = [], []
    prev = initial
    for d in sorted(by_day):
        days.append(d)
        changes.append(by_day[d] - prev)
        prev = by_day[d]
    return days, changes


# ---------------------------------------------------------------- 各個區塊


def _draw_header(fig, s: Summary, c, title: str, subtitle: str) -> None:
    fig.text(
        LEFT,
        TITLE_Y,
        title,
        color=c["ink"],
        fontsize=TITLE_SIZE,
        fontweight="bold",
        va="top",
    )
    if subtitle:
        fig.text(LEFT, SUBTITLE_Y, subtitle, color=c["ink2"], fontsize=9.5, va="top")

    if s.ruin_date is not None:
        fig.text(
            RIGHT,
            TITLE_Y,
            f"權益在 {s.ruin_date:%Y-%m-%d %H:%M} 跌破 0\n以下統計不具真實意義",
            color=c["critical"],
            fontsize=10.5,
            fontweight="bold",
            va="top",
            ha="right",
            linespacing=1.5,
            bbox=dict(
                boxstyle="round,pad=0.5",
                facecolor=c["surface"],
                edgecolor=c["critical"],
                linewidth=1.2,
            ),
        )


def _draw_hero_and_tiles(fig, s: Summary, c) -> None:
    """
    最上面一排：一個主數字 + 8 格指標。這層是「掃一眼」用的，完整 20 個欄位在最下面
    的表格裡——所以這裡只挑會影響判斷的，不求齊全。
    """
    hero_color = c["pos"] if s.net_pnl > 0 else c["neg"]
    fig.text(LEFT, TILE_TOP, "淨損益（元）", color=c["muted"], fontsize=9.5, va="top")
    fig.text(
        LEFT,
        HERO_VALUE_Y,
        _money(s.net_pnl),
        color=hero_color,
        fontsize=31,
        fontweight="bold",
        va="top",
    )
    fig.text(
        LEFT,
        HERO_NOTE_Y,
        f"報酬 / 初始資金  {s.return_on_capital:.1%}",
        color=c["ink2"],
        fontsize=10.5,
        va="top",
    )

    pf = "∞" if s.profit_factor == float("inf") else f"{s.profit_factor:.2f}"
    tiles = [
        ("交易次數", f"{s.trade_count:,}", f"平均持倉 {_fmt_holding(s.avg_holding)}"),
        ("勝率（淨）", f"{s.win_rate:.1%}", f"最大連虧 {s.max_consecutive_losses} 筆"),
        ("獲利因子", pf, "總獲利 / |總虧損|，> 1 才賺"),
        ("期望值", f"{_money(s.expectancy)}", "元 / 筆"),
        ("最大回撤", _money(s.max_drawdown), f"初始資金的 {s.drawdown_ratio:.2f} 倍"),
        ("水下時間", f"{s.underwater_ratio:.1%}", "權益低於歷史高點的時間"),
        (
            "交易成本 / 毛損益",
            f"{s.fee_ratio:.1%}",
            f"手續費 {_money(s.commission)}・稅 {_money(s.tax)}",
        ),
        ("最大單日虧損", _money(s.max_daily_loss), f"{s.max_daily_loss_date}"),
    ]

    step = (RIGHT - TILE_X0) / TILE_COLS
    for i, (label, value, note) in enumerate(tiles):
        col, row = i % TILE_COLS, i // TILE_COLS
        x = TILE_X0 + col * step
        y = TILE_TOP - row * ROW_STEP
        fig.text(x, y, label, color=c["muted"], fontsize=8.5, va="top")
        fig.text(
            x,
            y + VALUE_DY,
            value,
            color=c["ink"],
            fontsize=15,
            fontweight="bold",
            va="top",
        )
        fig.text(x + 0.001, y + NOTE_DY, note, color=c["muted"], fontsize=7.5, va="top")

    for y in (RULE_TOP, RULE_BOTTOM):
        fig.add_artist(
            Line2D(
                [LEFT, RIGHT],
                [y, y],
                color=c["grid"],
                linewidth=0.9,
                transform=fig.transFigure,
            )
        )


def _draw_equity(ax, curve: list[EquityPoint], s: Summary, initial: float, c) -> None:
    dts = [p.dt for p in curve]
    eq = [p.equity for p in curve]

    _style_axes(ax, c)
    # 說明寫進標題而不是圖例：圖例是浮動的，一定會跟某個角落的標註搶位置
    # （高點落在左端時尤其明顯），標題則永遠在軸外。
    ax.set_title(
        f"權益曲線　·　陰影為最大回撤區間（{_fmt_duration(s.drawdown_duration)}）",
        color=c["ink"],
        fontsize=12,
        fontweight="bold",
        loc="left",
        pad=10,
    )

    # 回撤區間先畫，當背景。這是整張圖唯一的區塊填色，所以透明度壓很低。
    ax.axvspan(
        s.drawdown_peak_date,
        s.drawdown_trough_date,
        color=c["neg"],
        alpha=0.07,
        zorder=1,
    )

    # 兩條參考線用虛線——虛線在這裡代表「門檻」而不是格線，所以格線一律實線。
    ax.axhline(
        initial, color=c["muted"], linewidth=1.1, linestyle=(0, (5, 4)), zorder=2
    )
    # 標註靠右：左端是曲線起點所在，會疊在資料上。
    ax.annotate(
        f"初始資金 {_money(initial)}",
        xy=(dts[-1], initial),
        xytext=(-4, 5),
        textcoords="offset points",
        color=c["muted"],
        fontsize=8.5,
        va="bottom",
        ha="right",
    )

    if min(eq) <= 0:
        ax.axhline(
            0, color=c["critical"], linewidth=1.3, linestyle=(0, (5, 4)), zorder=2
        )
        ax.annotate(
            "權益 0（爆倉線）",
            xy=(dts[-1], 0),
            xytext=(-4, 5),
            textcoords="offset points",
            color=c["critical"],
            fontsize=8.5,
            fontweight="bold",
            va="bottom",
            ha="right",
        )

    ax.plot(dts, eq, color=c["pos"], linewidth=2.0, zorder=4, solid_joinstyle="round")

    # 只標三個點：高點、低點、結束。每個點都標數字是噪音，軸線負責其餘。
    peak_dt = dts[eq.index(s.peak_equity)]
    trough_dt = dts[eq.index(s.trough_equity)]
    # 標記用墨色空心圈。不用曲線的藍：同色會讀成「曲線的一部分」而不是「這是標註」；
    # 也不用紅——紅在這張圖裡已經是「虧損」。空心是關鍵：實心加白描邊會擦掉自己周圍
    # 11px 的曲線，於是「看得見的最低點」永遠落在標記左邊 11px，看起來像標錯位置。
    # 最低點貼著軸底，往下標會壓到軸線，所以它往右側放。
    for dt_, val, text, offset, ha in (
        (peak_dt, s.peak_equity, f"最高 {_money(s.peak_equity)}", (0, 14), "center"),
        (
            trough_dt,
            s.trough_equity,
            f"最低 {_money(s.trough_equity)}",
            (11, -4),
            "left",
        ),
        # (dts[-1], eq[-1], f"結束 {_money(eq[-1])}", (0, 14), "center"),
    ):
        ax.plot(
            [dt_],
            [val],
            marker="o",
            markersize=9,
            markerfacecolor="none",
            markeredgecolor=c["ink"],
            markeredgewidth=1.8,
            zorder=5,
        )
        ax.annotate(
            text,
            xy=(dt_, val),
            xytext=offset,
            textcoords="offset points",
            color=c["ink"],
            fontsize=9,
            fontweight="bold",
            ha=ha,
            zorder=6,
        )

    if s.ruin_date is not None:
        ax.axvline(s.ruin_date, color=c["critical"], linewidth=1.3, zorder=3)

    ax.set_ylabel("權益（元）", color=c["ink2"], fontsize=9.5)
    ax.yaxis.set_major_formatter(lambda v, _: _money(v))
    ax.margins(x=0.01, y=0.11)  # 留白給「最高／最低」那三個標註，不然會掉出座標軸


def _draw_underwater(ax, curve: list[EquityPoint], s: Summary, c) -> None:
    """
    每個時刻距離「當時為止的歷史最高點」有多遠，以佔該高點的百分比表示。

    用百分比而不是金額：金額會讓早期的回撤看起來比實際輕。08/03 那次跌掉當時高點的
    61%、08/29 那次只跌 13%，但以金額計前者只比後者深一倍——嚴重性差快五倍卻看不出來。
    分母是 running peak，起點是初始權益，恆正，不會除以 0。

    代價：權益跌破 0 時百分比會超過 -100%（基準版 DualThrust 是 -311%）。那個敘述仍然
    成立（虧掉高點的 3.1 倍），只是「-100% 是地板」的直覺不適用。

    標註的是**這條曲線自己的最低點**，不是 Summary.max_drawdown ——後者是金額口徑。
    同一段回撤裡兩者必定一致（分母固定），但跨段時最深的金額與最深的比例可能不同段。
    """
    dts = [p.dt for p in curve]
    peak, dd = -float("inf"), []
    for p in curve:
        peak = max(peak, p.equity)
        dd.append((p.equity - peak) / peak)

    worst = min(dd)
    worst_dt = dts[dd.index(worst)]

    _style_axes(ax, c)
    ax.set_title(
        f"水下曲線（距離歷史高點多遠）　·　水下時間 {s.underwater_ratio:.1%}",
        color=c["ink"],
        fontsize=11,
        fontweight="bold",
        loc="left",
        pad=8,
    )
    ax.fill_between(dts, dd, 0, color=c["neg"], alpha=0.16, zorder=2, linewidth=0)
    ax.plot(dts, dd, color=c["neg"], linewidth=1.4, zorder=3)
    ax.axhline(0, color=c["axis"], linewidth=1.0, zorder=1)

    ax.plot(
        [worst_dt],
        [worst],
        marker="o",
        markersize=9,
        markerfacecolor="none",
        markeredgecolor=c["ink"],
        markeredgewidth=1.8,
        zorder=4,
    )
    # 低點落在後半段時標註往左放，否則會被右邊界切掉。
    span = (dts[-1] - dts[0]).total_seconds()
    late = span > 0 and (worst_dt - dts[0]).total_seconds() / span > 0.6
    ax.annotate(
        f"最大回撤 {worst:.1%}（{_money(s.max_drawdown)}）",
        xy=(worst_dt, worst),
        xytext=(-11, 2) if late else (11, 2),
        textcoords="offset points",
        ha="right" if late else "left",
        color=c["ink"],
        fontsize=9,
        fontweight="bold",
    )

    ax.set_ylabel("回撤（佔當時高點）", color=c["ink2"], fontsize=9.5)
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.margins(x=0.01)


def _draw_daily(ax, curve: list[EquityPoint], s: Summary, initial: float, c) -> None:
    days, changes = _daily_pnl(curve, initial)
    colors = [c["pos"] if v >= 0 else c["neg"] for v in changes]

    _style_axes(ax, c)
    ax.set_title(
        "每個交易日損益",
        color=c["ink"],
        fontsize=11,
        fontweight="bold",
        loc="left",
        pad=8,
    )
    ax.bar(days, changes, width=0.68, color=colors, zorder=2)
    ax.axhline(0, color=c["axis"], linewidth=1.0, zorder=1)

    # 只標最慘的一天。它必然等於 tiles 裡的 max_daily_loss（同一個口徑）。
    ax.annotate(
        f"最慘 {_money(s.max_daily_loss)}",
        xy=(s.max_daily_loss_date, s.max_daily_loss),
        xytext=(0, -16),
        textcoords="offset points",
        color=c["ink"],
        fontsize=9,
        fontweight="bold",
        ha="center",
    )

    ax.set_ylabel("當日損益", color=c["ink2"], fontsize=9.5)
    ax.yaxis.set_major_formatter(lambda v, _: _money(v))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=6, maxticks=14))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%y/%m/%d"))
    ax.margins(x=0.01, y=0.34)
    leg = ax.legend(
        handles=[
            Patch(facecolor=c["pos"], label="獲利"),
            Patch(facecolor=c["neg"], label="虧損"),
        ],
        loc="upper right",
        frameon=False,
        fontsize=8.5,
        ncols=2,
    )
    for t in leg.get_texts():
        t.set_color(c["ink2"])


def _draw_pnl_breakdown(ax, s: Summary, c) -> None:
    """
    淨損益是由哪幾塊組成的：毛損益 - 手續費 - 期交稅 + 未實現 = 淨損益。

    手續費與稅分兩根而不是合成「交易成本」一根：兩者性質不同（券商收的 vs 政府收的），
    而且在台指期**稅是手續費的 4.5 倍** —— 合起來看不出成本結構。

    刻意**不用**瀑布圖。瀑布圖的長條位置編碼的是「累計到哪」，不是「這個值是多少」
    ——手續費 -567,000 那根會整根浮在 119 萬到 176 萬之間，對著 y 軸讀就是錯的。
    而同一張圖裡的「每個交易日損益」是以 0 軸為基準，兩種讀法混在一起必然誤導。
    所以這裡每根都從 0 量起，負的在軸下，跟每日損益同一個讀法。

    代價是看不到「累計」的串接感，但成分不多，加總心算得出來。
    """
    report_items = [
        ("已實現\n毛損益", s.gross_pnl),
        ("手續費", -s.commission),
        ("期交稅", -s.tax),
        ("未實現", s.unrealized),
        ("淨損益", s.net_pnl),
    ]

    _style_axes(ax, c)
    ax.set_title(
        "淨損益怎麼來的",
        color=c["ink"],
        fontsize=11,
        fontweight="bold",
        loc="left",
        pad=14,
    )

    # 合計跟前面幾個成分之間空一格：它是總和，不是又一個成分
    xs = [0, 1, 2, 3, 4.35]
    values = [v for _, v in report_items]
    ax.bar(
        xs,
        values,
        width=0.6,
        color=[c["pos"] if v >= 0 else c["neg"] for v in values],
        zorder=2,
    )
    ax.axhline(0, color=c["axis"], linewidth=1.0, zorder=1)

    for x, v in zip(xs, values):
        va, dy = ("bottom", 5) if v >= 0 else ("top", -5)
        ax.annotate(
            _money(v),
            xy=(x, v),
            xytext=(0, dy),
            textcoords="offset points",
            ha="center",
            va=va,
            color=c["ink"],
            fontsize=8.5,
            fontweight="bold",
        )

    ax.set_xticks(xs, [n for n, _ in report_items], fontsize=8.5)
    ax.tick_params(axis="x", colors=c["ink2"])
    ax.yaxis.set_major_formatter(lambda v, _: _money(v))
    ax.margins(y=0.20)


def _draw_trade_hist(ax, trades: list[Trade], s: Summary, c) -> None:
    """
    每筆交易的淨損益分佈。看的是「形狀」：是靠少數大賺撐著、還是整團被交易成本
    往左推——後者的話，分佈會整個位移到 0 的左邊而不是散開。
    """
    nets = np.array([t.gross_pnl - t.fee for t in trades])
    grosses = np.array([t.gross_pnl for t in trades])

    _style_axes(ax, c)
    ax.grid(True, axis="x", color=c["grid"], linewidth=0.8, zorder=0)
    ax.set_title(
        "每筆交易淨損益分佈",
        color=c["ink"],
        fontsize=11,
        fontweight="bold",
        loc="left",
        pad=8,
    )

    # 少數極端值會把整團壓成一根柱子，看不出形狀。裁到 1~99 百分位，被裁掉的
    # 筆數直接寫在圖上——裁切必須看得見，不然就是在美化分佈。
    lo, hi = np.percentile(nets, [1, 99])
    shown = nets[(nets >= lo) & (nets <= hi)]
    clipped = len(nets) - len(shown)

    counts, edges = np.histogram(shown, bins=min(40, max(10, len(shown) // 8)))
    centers = (edges[:-1] + edges[1:]) / 2
    colors = [c["pos"] if v >= 0 else c["neg"] for v in centers]
    ax.bar(centers, counts, width=(edges[1] - edges[0]) * 0.9, color=colors, zorder=2)

    ax.axvline(0, color=c["axis"], linewidth=1.2, zorder=3)
    ax.axvline(
        s.expectancy, color=c["ink"], linewidth=1.3, linestyle=(0, (5, 4)), zorder=4
    )
    ax.annotate(
        f"期望值 {_money(s.expectancy)}",
        xy=(s.expectancy, ax.get_ylim()[1]),
        xytext=(5, -12),
        textcoords="offset points",
        color=c["ink"],
        fontsize=8.5,
        fontweight="bold",
        va="top",
    )

    # 這行是「交易成本 / 毛損益」那一格的另一種說法：扣費前後勝率差多少。
    gross_win = float((grosses > 0).mean())
    note = f"勝率（淨）{s.win_rate:.1%}\n勝率（未扣費）{gross_win:.1%}"
    if clipped:
        note += f"\nx 軸裁到 1~99 百分位，圖外 {clipped} 筆"
    ax.text(
        0.995,
        0.95,
        note,
        transform=ax.transAxes,
        ha="right",
        va="top",
        color=c["muted"],
        fontsize=8.5,
        linespacing=1.6,
    )

    ax.set_xlabel("單筆淨損益（元）", color=c["ink2"], fontsize=9.5)
    ax.set_ylabel("筆數", color=c["ink2"], fontsize=9.5)
    ax.xaxis.set_major_formatter(lambda v, _: _money(v))


def _draw_table(ax, s: Summary, c, settings: dict[str, str] | None = None) -> None:
    """
    完整 20 個欄位。圖只挑得出重點，但 PNG 沒有 tooltip，所以每個數字都要在圖上
    找得到——這格就是那份保證，也對應 print_summary 的三個分組。

    settings 是這次跑的參數。它不在別的地方出現過（初始資金還有權益圖的虛線標註，
    但 k1/k2 那些沒有），少了它這張圖就回答不了「這是哪一組參數跑出來的」，
    兩張圖也沒辦法並排比較。
    """
    ax.set_facecolor(c["surface"])
    ax.axis("off")
    ax.set_title(
        "完整指標", color=c["ink"], fontsize=11, fontweight="bold", loc="left", pad=8
    )

    pf = "∞" if s.profit_factor == float("inf") else f"{s.profit_factor:.2f}"
    groups = [
        (
            "損益",
            [
                ("已實現毛損益", _money(s.gross_pnl)),
                ("未實現損益", _money(s.unrealized)),
                ("手續費", _money(s.commission)),
                ("期交稅", _money(s.tax)),
                ("交易成本合計", _money(s.fee)),
                ("淨損益", _money(s.net_pnl)),
                ("報酬 / 初始資金", f"{s.return_on_capital:.1%}"),
                ("交易成本 / 毛損益", f"{s.fee_ratio:.1%}"),
            ],
        ),
        (
            "風險",
            [
                ("最大回撤", _money(s.max_drawdown)),
                ("回撤 / 初始資金", f"{s.drawdown_ratio:.2f} 倍"),
                ("回撤高點", f"{s.drawdown_peak_date:%Y-%m-%d %H:%M}"),
                ("回撤低點", f"{s.drawdown_trough_date:%Y-%m-%d %H:%M}"),
                ("回撤歷時", _fmt_duration(s.drawdown_duration)),
                (
                    "權益最高 / 最低",
                    f"{_money(s.peak_equity)} / {_money(s.trough_equity)}",
                ),
                (
                    "最大單日虧損",
                    f"{_money(s.max_daily_loss)}（{s.max_daily_loss_date}）",
                ),
                ("水下時間比例", f"{s.underwater_ratio:.1%}"),
            ],
        ),
        (
            "交易",
            [
                ("交易次數", f"{s.trade_count:,}"),
                ("勝率（淨）", f"{s.win_rate:.1%}"),
                ("獲利因子", pf),
                ("期望值", f"{_money(s.expectancy)} 元/筆"),
                ("最大連續虧損", f"{s.max_consecutive_losses} 筆"),
                ("平均持倉", _fmt_holding(s.avg_holding)),
                (
                    "爆倉時點",
                    "無" if s.ruin_date is None else f"{s.ruin_date:%Y-%m-%d %H:%M}",
                ),
            ],
        ),
    ]
    if settings:
        groups.append(("設定", list(settings.items())))

    # 欄寬依欄數平分，這樣加不加【設定】都不會擠在一起
    span = 0.96 / len(groups)
    for col, (heading, rows) in enumerate(groups):
        x = 0.02 + col * span
        ax.text(
            x,
            0.94,
            f"【{heading}】",
            transform=ax.transAxes,
            color=c["ink2"],
            fontsize=9.5,
            fontweight="bold",
            va="top",
        )
        for i, (label, value) in enumerate(rows):
            y = 0.80 - i * 0.108
            ax.text(
                x,
                y,
                label,
                transform=ax.transAxes,
                color=c["muted"],
                fontsize=8.5,
                va="top",
            )
            ax.text(
                x + span - 0.045,
                y,
                value,
                transform=ax.transAxes,
                color=c["ink"],
                fontsize=8.5,
                va="top",
                ha="right",
                fontfamily=MONO,
            )


def _editor_cli() -> list[str]:
    """
    挑出對應「正在跑的那個編輯器」的 CLI，依偏好排序。

    這裡不能寫死 `code`：這台機器同時裝了 Cursor（/usr/share/cursor）和真正的
    VS Code（/usr/bin/code -> /usr/share/code），對著 Cursor 下 `code -r` 會去叫**另一個
    應用程式**，於是彈出新視窗而不是在現有視窗開分頁。所以先看環境變數裡的路徑
    屬於哪一套，再決定順序。
    """
    env = " ".join(v for k, v in os.environ.items() if k.startswith("VSCODE_")).lower()
    order = ["cursor", "code"] if "cursor" in env else ["code", "cursor"]
    return [c for c in order if shutil.which(c)]


def open_in_viewer(path: Path) -> bool:
    """
    把圖檔開在現有的編輯器視窗裡（`-r` = reuse window，開成分頁不開新視窗），
    回傳有沒有成功叫起來。編輯器都找不到才退回 xdg-open。

    這是「方便」不是「功能」，所以任何失敗都只回傳 False，不讓它中斷回測。
    """
    cmds = [[cli, "-r", str(path)] for cli in _editor_cli()]
    if shutil.which("xdg-open"):
        cmds.append(["xdg-open", str(path)])

    for cmd in cmds:
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------- 進入點


def draw_summary(
    result: BacktestResult,
    s: Summary,
    path: str | Path,
    *,
    title: str = "回測績效摘要",
    subtitle: str = "",
    settings: dict[str, str] | None = None,
    dark: bool = False,
) -> Path:
    """
    把一次回測畫成一張 PNG，回傳實際寫出的路徑。

    參數跟 print_summary 對齊（都吃 Summary），差別是這裡還需要 result——
    曲線、每日損益、單筆分佈都要原始資料，Summary 只有彙總後的數字。
    """
    c = THEMES["dark" if dark else "light"]
    curve = result.equity_curve
    if not curve:
        raise ValueError("空的權益曲線")

    # 由上往下：完整指標（文字）→ 三張共用 x 軸的時間圖 → 兩張分佈圖。
    # 數字全部集中在上半部，看完再往下看圖——指標卡是結論，完整指標是分項明細，
    # 兩層相鄰才看得出層次。表格留在 GridSpec 裡而不是併進 header，是為了讓垂直
    # 堆疊仍由 matplotlib 管；header 那塊已經是手算座標，不要再往下長。
    fig = plt.figure(figsize=(16, 15.5), facecolor=c["page"])
    gs = fig.add_gridspec(
        5,
        2,
        height_ratios=[1.25, 2.45, 0.95, 1.15, 1.55],
        left=LEFT,
        right=RIGHT,
        top=GRID_TOP,
        bottom=GRID_BOTTOM,
        hspace=0.42,
        wspace=0.13,
    )

    ax_tbl = fig.add_subplot(gs[0, :])
    ax_eq = fig.add_subplot(gs[1, :])
    ax_uw = fig.add_subplot(gs[2, :], sharex=ax_eq)
    ax_day = fig.add_subplot(gs[3, :], sharex=ax_eq)
    ax_wf = fig.add_subplot(gs[4, 0])
    ax_hist = fig.add_subplot(gs[4, 1])

    _draw_header(fig, s, c, title, subtitle)
    _draw_hero_and_tiles(fig, s, c)
    _draw_table(ax_tbl, s, c, settings)
    _draw_equity(ax_eq, curve, s, result.initial_capital, c)
    _draw_underwater(ax_uw, curve, s, c)
    _draw_daily(ax_day, curve, s, result.initial_capital, c)
    _draw_pnl_breakdown(ax_wf, s, c)
    _draw_trade_hist(ax_hist, result.trades, s, c)

    # 文字區與圖表區的分界線。位置由表格軸的下緣算出來，不是再挑一個魔術數字——
    # 改 height_ratios 或 hspace 它會自己跟著走。
    fig.add_artist(
        Line2D(
            [LEFT, RIGHT],
            [ax_tbl.get_position().y0 - 0.012] * 2,
            color=c["grid"],
            linewidth=0.9,
            transform=fig.transFigure,
        )
    )

    # 上面兩張共用 x 軸，刻度只留最下面那張，免得同一組日期印三遍。
    for ax in (ax_eq, ax_uw):
        ax.tick_params(axis="x", labelbottom=False)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150, facecolor=c["page"])
    plt.close(fig)
    return path


def print_summary(s: Summary) -> None:
    """
    把摘要排版印出來。
    """
    title = "績效摘要"
    if s.ruin_date is not None:
        title += (
            f" 權益在 {s.ruin_date:%Y-%m-%d %H:%M} 跌破 0, 以下統計不具真實意義 !!!!"
        )

    lines = [
        "=" * 60,
        title,
        "=" * 60,
        "【損益】",
        f"  已實現毛損益   {s.gross_pnl:>16,.0f}",
        f"  未實現損益     {s.unrealized:>16,.0f}",
        f"  手續費         {s.commission:>16,.0f}",
        f"  期交稅         {s.tax:>16,.0f}",
        f"  交易成本合計   {s.fee:>16,.0f}",
        f"  淨損益         {s.net_pnl:>16,.0f}",
        f"  報酬 / 初始資金 {s.return_on_capital:>15.1%}",
        f"  交易成本/毛損益 {s.fee_ratio:>15.1%}",
        "",
        "【風險】",
        f"  最大回撤       {s.max_drawdown:>16,.0f}   （初始資金的 {s.drawdown_ratio:.1f} 倍）",
        f"    高點  {s.drawdown_peak_date:%Y-%m-%d %H:%M}",
        f"    低點  {s.drawdown_trough_date:%Y-%m-%d %H:%M}",
        f"    歷時  {s.drawdown_duration}",
        f"  權益最高       {s.peak_equity:>16,.0f}",
        f"  權益最低       {s.trough_equity:>16,.0f}",
        f"  最大單日虧損   {s.max_daily_loss:>16,.0f}   （{s.max_daily_loss_date}）",
        f"  水下時間比例   {s.underwater_ratio:>15.1%}   （權益低於歷史高點的時間）",
        "",
        "【交易】",
        f"  交易次數       {s.trade_count:>16,}",
        f"  勝率（淨）     {s.win_rate:>15.1%}",
        f"  獲利因子       {s.profit_factor:>16.2f}",
        f"  期望值         {s.expectancy:>16,.0f}   元/筆",
        f"  最大連續虧損   {s.max_consecutive_losses:>16,} 筆",
        f"  平均持倉       {_fmt_holding(s.avg_holding):>16}",
    ]

    print("\n".join(lines))
