"""
剛 clone 下來還沒跑過 market_updater，本機沒有日曆核對到哪天，`Instrument` 會報錯。不看行情的測試不該因此失敗，
沒有的時候給一個日期代替；檔案在的話就用真的。
"""

from datetime import date

import common.calendar

_read_confirmed = common.calendar.read_confirmed
common.calendar.read_confirmed = lambda path: _read_confirmed(path) or {"TAIWAN": date(2026, 12, 18)}
