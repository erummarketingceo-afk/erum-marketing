"""날짜 회차(재계약일 기준 한 달) 계산.

시트의 회차 탭은 재계약일부터 다음 달 재계약일 전날까지 한 달이다.
- 재계약일이 1일이면 탭 이름은 `12월`, `1월` 처럼 한 달 이름이다.
- 그 밖에는 `11~12월`, `12~1월` 처럼 두 달 이름을 붙인다.

탭은 반드시 '날짜'로 계산해 고른다. 탭 목록의 마지막을 쓰는 방식은 탭 순서가
바뀌면 엉뚱한 탭에 순위를 덮어쓴다(2026-12-04 에시르 사고).
"""

import calendar
import re
from datetime import date, timedelta

DATE_LABEL_RE = re.compile(r"^(\d{1,2})\s*[/.\-]\s*(\d{1,2})$")
FULL_DATE_RE = re.compile(r"^(\d{4})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})$")
SERIAL_RE = re.compile(r"^\d+(?:\.0+)?$")
EXCEL_EPOCH = date(1899, 12, 30)


def add_months(day: date, months: int) -> date:
    """달을 더한다. 그 달에 없는 날짜(1/31 + 1달)는 말일로 맞춘다."""
    total = day.year * 12 + (day.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def cycle_start(day: date, renewal_day: int) -> date:
    """그날이 속한 회차의 시작일(재계약일)."""
    if renewal_day <= 1:
        return day.replace(day=1)
    if day.day >= renewal_day:
        return day.replace(day=renewal_day)
    prev_month_end = day.replace(day=1) - timedelta(days=1)
    return prev_month_end.replace(day=min(renewal_day, prev_month_end.day))


def cycle_end(start: date, renewal_day: int) -> date:
    """회차 종료일(다음 재계약일 전날)."""
    return add_months(start, 1) - timedelta(days=1)


def cycle_dates(start: date, end: date) -> list:
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def tab_title(day: date, renewal_day: int) -> str:
    """그날 써야 할 회차 탭 이름."""
    start = cycle_start(day, renewal_day)
    if renewal_day <= 1:
        return f"{start.month}월"
    return f"{start.month}~{add_months(start, 1).month}월"


def tab_title_for_start(start: date, renewal_day: int) -> str:
    if renewal_day <= 1:
        return f"{start.month}월"
    return f"{start.month}~{add_months(start, 1).month}월"


def date_label(day: date) -> str:
    return f"{day.month:02d}/{day.day:02d}"


def parse_date(value, today: date | None = None):
    """셀 값을 날짜로 읽는다. `12/05`, `2026-12-05`, 엑셀 시리얼(46355) 모두 받는다.

    연도가 없는 표기는 오늘과 가장 가까운 연도로 맞춘다(12월 회차가 1월로 넘어가는 경우).
    """
    today = today or date.today()
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    if SERIAL_RE.fullmatch(text):
        try:
            return EXCEL_EPOCH + timedelta(days=int(float(text)))
        except (ValueError, OverflowError):
            return None
    match = FULL_DATE_RE.fullmatch(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = DATE_LABEL_RE.fullmatch(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        best = None
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if best is None or abs((candidate - today).days) < abs((best - today).days):
                best = candidate
        return best
    return None


def date_serial(day: date) -> int:
    return (day - EXCEL_EPOCH).days
