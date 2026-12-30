"""
WonderTrader 的設定：把一個期貨合約的規格、日曆、稅轉成它的格式。只寫這個合約用得到的，每次重新產生，不手動維護第二份。
"""

import json
from datetime import time
from pathlib import Path

from common.products import ProductSpec, Session
from engine import Instrument

# WonderTrader 的交易日分界要比開盤早一小時：剛好從開盤那刻算，它會把那一刻算進前一天，逐日權益整條錯開
_DAY_START_BUFFER = 60  # 分鐘


def write_config(instrument: Instrument, root: Path) -> dict:
    """設定檔寫進 `root/common/`，回傳啟動時要給它的設定；裡面的路徑都從 `root` 算起。"""
    spec = instrument.spec
    exchange, product, month = instrument.symbol.split(".")
    code = f"{product}{month}"
    closed_days = instrument.calendar.closed_days
    files = {
        "commodity": {exchange: {product: _commodity(spec)}},
        "contract": {
            exchange: {
                code: {
                    "code": code,
                    "exchg": exchange,
                    "name": instrument.symbol,
                    "product": product,
                }
            }
        },
        "session": {spec.session.name: _session(spec.session)},
        "holiday": {spec.calendar_name: sorted(f"{d:%Y%m%d}" for d in closed_days)},
        "fees": {spec.key: _fees(spec)},
    }
    (root / "common").mkdir(parents=True)
    paths = {}
    for name, data in files.items():
        paths[name] = f"common/{name}.json"
        text = json.dumps(data, indent=4, ensure_ascii=False)
        (root / paths[name]).write_text(text, encoding="utf-8")

    fees = paths.pop("fees")
    return {
        "env": {"mocker": "cta"},
        "replayer": {
            "basefiles": paths,
            "fees": fees,
            # 補的平盤 K 不撮合，跟 engine 等下一筆成交一樣
            "dont_simtick_if_notrade": True,
        },
    }


def _commodity(spec: ProductSpec) -> dict:
    return {
        "name": spec.name,
        "exchg": spec.exchange,
        "session": spec.session.name,
        "holiday": spec.calendar_name,
        "pricetick": spec.tick_sizes.levels[0].tick,
        "volscale": spec.multiplier,
        "category": 1,  # 期貨
        "covermode": 0,
        "pricemode": 0,
        "precision": 0,
    }


def _session(session: Session) -> dict:
    """它用 `offset` 判斷交易日：時鐘加上這麼多分鐘，再取日期。"""
    boundary = session.day_boundary
    offset = 0
    if boundary != time(0):
        start = boundary.hour * 60 + boundary.minute - _DAY_START_BUFFER
        offset = 24 * 60 - start
    return {
        "name": session.name,
        "offset": offset,
        "sections": [
            {"from": _clock(s.open), "to": _clock(s.close)} for s in session.sections
        ],
    }


def _fees(spec: ProductSpec) -> dict:
    """只有稅。它每個方向只放得下一個數字，期貨的手續費照口數收，跟稅的比率加不起來。"""
    tax = spec.tax_rates
    return {
        "open": tax.buy,
        "close": tax.sell,
        "closetoday": tax.sell_daytrade,
        "byvolume": False,
    }


def _clock(t: time) -> int:
    """15:00 -> 1500。"""
    return t.hour * 100 + t.minute
