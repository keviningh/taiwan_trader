"""
把 `storage/reference/` 的正本轉成 WonderTrader 吃的格式 —— 正本照我們的需要設計，WT 那份由這裡產生，
不手動維護兩份，才不會無聲分岔。

基本檔：`products.json` -> 品種、交易時段；`instruments.json` -> 合約；`calendar.json` -> 假日。
產生的檔都放在 `backtest_wt/common/`（不進 git、不要手改），configbt.yaml 讀那裡。

費用：`products.json` 的稅 + `brokers.json` 的手續費（完整的費用模型）-> `common/fees.json`。
WT 每個方向只有一個數字（open/close/closetoday）加一個 byvolume 開關，塞不下「固定手續費 + 比例稅」兩種型態，
所以期貨必須捨棄其中一項 —— **我們保留稅、捨棄手續費**（理由見 `to_wt_fees` 的 docstring）。
"""

import json
from datetime import time
from pathlib import Path

from common.calendar import TradingCalendar, parse_calendar, read_calendars
from common.products import ProductCatalog


def to_wt_fees(source: dict) -> dict:
    """
    完整費用模型 -> WonderTrader 格式。純函式，好測。

    **輸出一律是比率（`byvolume: false`）**，因為交易稅一定是按成交金額計的。

    依正本的計費方式分兩種：

      手續費也按金額計（股票）：兩者都是比率，**加起來就好，什麼都不丟**
          open       = commission + tax_buy            台股買進不課證交稅 -> 等於純手續費
          close      = commission + tax_sell
          closetoday = commission + tax_sell_daytrade  當沖稅減半

      手續費按口數計（期貨）：固定額與比率塞不進同一個欄位，**只好丟掉一個**。
          open = tax_buy, close = tax_sell, closetoday = tax_sell_daytrade
          -> 保留【稅】、丟掉【手續費】。WT 算出來的成本不含手續費。

          WT 用 HOT 復權價算稅、回測用真實金額，兩邊差的是復權係數（reconciliation.md #16）。

    以 `_` 開頭的鍵是註解，跳過。
    """
    out = {}
    for key, cfg in source.items():
        if key.startswith("_"):
            continue
        comm = cfg["commission"]
        # 欄位可能不存在，也可能存在但為 null。
        today_rate = cfg.get("tax_sell_daytrade")
        if today_rate is None:
            today_rate = cfg["tax_sell"]

        if cfg["commission_by_volume"]:
            # 期貨：`comm` 是【金額】（40 元/口），稅是【比率】（成交金額的十萬分之二）。
            # 單位不同，加不起來 —— 而上面已經決定整份輸出走比率（byvolume=False），
            # 所以這裡**只放得下稅**，`comm` 直接丟掉。
            #
            # 後果：WT 的成本【不含手續費】，兩邊權益的差額就是手續費。這是明知的
            # 取捨，不是漏掉。
            open_, close_, today_ = cfg["tax_buy"], cfg["tax_sell"], today_rate
        else:
            # 股票：手續費本來就是比率，跟稅同單位，直接相加 —— 這一支什麼都不用丟。
            open_ = round(comm + cfg["tax_buy"], 10)
            close_ = round(comm + cfg["tax_sell"], 10)
            today_ = round(comm + today_rate, 10)
        out[key] = {
            "open": open_,
            "close": close_,
            "closetoday": today_,
            # 恆為 false：兩個分支輸出的都是比率（見 docstring）。
            "byvolume": False,
        }
    return out


def combine_fees(products: ProductCatalog, brokers: dict, broker: str) -> dict:
    """
    稅（products.json 的 `taxes` 表）+ 某一家券商的手續費（brokers.json）
    -> `to_wt_fees` 吃的 {"交易所.商品": {commission, commission_by_volume, tax_*}}。
    """
    out = {}
    for key, fee in brokers[broker].items():
        exchg, product = key.split(".")
        tax = products.tax_of(products.get(exchg, product))
        out[key] = {
            "commission_by_volume": fee["commission_by_volume"],
            "commission": fee["commission"],
            "tax_buy": tax.buy,
            "tax_sell": tax.sell,
            "tax_sell_daytrade": tax.sell_daytrade,
        }
    return out


def write_wt_fees(reference_dir: Path, broker: str, dest_path: Path) -> Path:
    """讀正本、折算、寫出給 WT 的設定檔。回傳實際寫出的路徑。"""
    source = combine_fees(
        ProductCatalog.load(reference_dir),
        json.loads((reference_dir / "brokers.json").read_text(encoding="utf-8")),
        broker,
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(
        json.dumps(to_wt_fees(source), indent=4, ensure_ascii=False), encoding="utf-8"
    )
    return dest_path


def to_wt_holidays(calendars: list[TradingCalendar]) -> dict:
    """
    交易日曆 -> WonderTrader 的假日格式（`{"TAIWAN": ["YYYYMMDD", ...]}`）。純函式，好測。

    正本把證交所公告的假日（`holidays`）與臨時停市（`closures`，例如颱風）分開、各帶名稱；
    WT 只要一串休市日期：`TradingCalendar.closed_days` 就是兩者的聯集，只留日期。
    """
    return {cal.market: sorted(d.strftime("%Y%m%d") for d in cal.closed_days) for cal in calendars}


# WT 品種設定裡正本沒有的欄位，照 security_type 給
_WT_COMMODITY_FIELDS = {
    "stock": {"category": 0, "covermode": 0, "pricemode": 1, "trademode": 1, "precision": 2},
    "etf": {"category": 0, "covermode": 0, "pricemode": 1, "trademode": 1, "precision": 2},
    "future": {"category": 1, "covermode": 0, "pricemode": 0, "precision": 0},
}


def to_wt_commodities(products: ProductCatalog) -> dict:
    """products.json -> WT 的品種設定 {交易所: {商品: {...}}}。"""
    out = {}
    for p in products.all():
        out.setdefault(p.exchg, {})[p.product] = {
            **_WT_COMMODITY_FIELDS[p.security_type],
            # WT 只吃單一跳動：取最小的一級，分級跳動（股票）的任何合法價都不會被擋掉
            "pricetick": products.ticks_of(p).levels[0].tick,
            "volscale": p.multiplier,
            "name": p.name,
            "exchg": p.exchg,
            "session": p.session,
            "holiday": p.calendar,
        }
    return out


# 見 to_wt_sessions
_WT_DAY_START_BUFFER_MINUTES = 60


def _hhmm(t: time) -> int:
    """15:00 -> 1500：WT 的時間是 HHMM 整數。"""
    return t.hour * 100 + t.minute


def to_wt_sessions(products: ProductCatalog) -> dict:
    """
    商品用到的交易時段 -> WT 的格式。WT 一個時段只有一個集合競價，用第一段的開盤集合競價。

    WT 用 `offset`（分鐘）判斷交易日：掛鐘時間加上它取日期。我們的正本是 `day_boundary`（夜盤開盤 15:00 之後算隔天），
    換成 offset 時分界要比開盤早 _WT_DAY_START_BUFFER_MINUTES：剛好從開盤那刻算（9 小時）時 WT 把 15:00 + 9 小時
    = 24:00 整算進前一天，逐日權益整條錯開。前提是收盤到下一段開盤的空檔比它長（台指期 13:45 -> 15:00）。
    """
    out = {}
    sessions = {s.name: s for s in (products.session_of(p) for p in products.all())}
    for name, s in sessions.items():
        if s.day_boundary == time(0):  # 交易日就是日曆日
            offset = 0
        else:
            start = s.day_boundary.hour * 60 + s.day_boundary.minute - _WT_DAY_START_BUFFER_MINUTES
            offset = 24 * 60 - start
        session = {
            "name": name,
            "offset": offset,
            "sections": [{"from": _hhmm(x.open), "to": _hhmm(x.close)} for x in s.sections],
        }
        if s.sections[0].opening_auction:
            start, end = s.sections[0].opening_auction
            session["auction"] = {"from": _hhmm(start), "to": _hhmm(end)}
        out[name] = session
    return out


def to_wt_contracts(instruments: dict) -> dict:
    """instruments.json（{"TAIFEX.TX202611": {name, product, ...}}）-> WT 的合約設定 {交易所: {代號: {...}}}。"""
    out = {}
    for inst_id, info in instruments.items():
        exchg, symbol = inst_id.split(".")
        out.setdefault(exchg, {})[symbol] = {
            "code": symbol,
            "exchg": exchg,
            "name": info["name"],
            "product": info["product"],
        }
    return out


def write_wt_basefiles(reference_dir: Path, dest_dir: Path) -> list[Path]:
    """讀正本、轉換、寫出 WT 的品種、合約、交易時段、假日。回傳寫出的路徑。"""

    def read(name: str) -> dict:
        return json.loads((reference_dir / name).read_text(encoding="utf-8"))

    products = ProductCatalog.load(reference_dir)
    files = {
        "commodities.json": to_wt_commodities(products),
        "contracts.json": to_wt_contracts(read("instruments.json")),
        "sessions.json": to_wt_sessions(products),
        "holidays.json": to_wt_holidays(
            [TradingCalendar(m, parse_calendar(raw)) for m, raw in read_calendars(reference_dir).items()]
        ),
    }
    dest_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in files.items():
        path = dest_dir / name
        path.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
        written.append(path)
    return written
