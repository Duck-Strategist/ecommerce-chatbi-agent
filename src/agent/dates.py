"""相对时间锚点：以语义层 data_coverage 的截止日为"今天"（Router 与 SQL 生成共用，避免两处口径漂移）。"""

from __future__ import annotations

import re
from datetime import date, timedelta


def coverage_dates(date_range: str) -> tuple[date, date]:
    days = re.findall(r"\d{4}-\d{2}-\d{2}", date_range)
    return date.fromisoformat(days[0]), date.fromisoformat(days[-1])


def date_anchor(date_range: str) -> str:
    start, end = coverage_dates(date_range)
    return (f"数据覆盖 {start} 至 {end}，以 {end} 作为\"今天\"：\"上个月\" = {end:%Y-%m}；"
            f"\"近 7 天\" = {end - timedelta(days=6)} 至 {end}；\"近 30 天\" = {end - timedelta(days=29)} 至 {end}。"
            f"{end} 之后没有任何数据。")
