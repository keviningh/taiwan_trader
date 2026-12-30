"""
逐月跑要切成哪幾段：一個期貨商品，每個合約各跑它是主要合約的那幾天。哪一天是哪個合約照換月排程。
"""

from datetime import date

from engine import RolloverSchedule, TradingCalendar


def split_months(
    schedule: RolloverSchedule,
    calendar: TradingCalendar,
    reader,
    first_day: date | None,
    last_day: date | None,
) -> dict[str, tuple[date, date]]:
    """
    合約 -> 從哪個交易日跑到哪個交易日，照時間排。日期是 None 就是 `reader` 有資料的全部。
    資料要完整，缺一天就報錯。
    """
    symbols = [schedule.rollovers[0].from_symbol]
    symbols += [r.to_symbol for r in schedule.rollovers]
    available = {
        day
        for symbol in symbols
        for day in reader.days(str(symbol))
        if schedule.contract_on(day) == symbol
    }
    if not available:
        raise ValueError(f"no data for {symbols[0]} or any later contract")

    first_day = first_day or min(available)
    last_day = last_day or max(available)
    days = calendar.trading_days(first_day, last_day)
    if not days:
        raise ValueError(f"no trading day between {first_day} and {last_day}")
    if missing := [str(day) for day in days if day not in available]:
        raise ValueError(
            f"no data for {len(missing)} trading days, from {missing[0]} to {missing[-1]}; "
            f"data covers {min(available)} to {max(available)}"
        )

    by_contract: dict[str, list[date]] = {}
    for day in days:
        by_contract.setdefault(str(schedule.contract_on(day)), []).append(day)
    return {symbol: (own[0], own[-1]) for symbol, own in by_contract.items()}
