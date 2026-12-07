import json
import logging
import os
import re
import time
from collections import defaultdict
from datetime import date

LOG = logging.getLogger(__name__)
SHEET_ID = "1AfXs5ruvm2MYBcIqevsNKnDOrVAFcFnxUF84KPr7d4A"
TAB = "'일일 순위'!"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetConfigError(ValueError):
    pass


def _values_api():
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    if not (raw or path):
        raise SheetConfigError("구글 서비스 계정 JSON 또는 파일 경로를 설정하세요.")
    try:
        if raw:
            creds = Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        else:
            creds = Credentials.from_service_account_file(path, scopes=SCOPES)
    except (OSError, TypeError, ValueError, AttributeError) as exc:
        raise SheetConfigError("서비스 계정 JSON 내용과 파일 경로를 확인하세요.") from exc
    return build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets().values()


def _column(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


def _date_columns(headers):
    """2행에서 '23일' 같은 날짜 헤더의 열 번호와 일자를 뽑는다."""
    found = []
    for number, cell in enumerate(headers[2:], 3):
        match = re.fullmatch(r"(\d{1,2})\s*일", str(cell).strip())
        if match:
            found.append((number, int(match.group(1))))
    return found


def _target_column(headers, day, allow_new_column):
    """오늘 날짜 열을 찾고, 없으면 마지막 날짜 다음 빈 열을 새로 쓴다."""
    label = f"{day.day}일"
    dates = _date_columns(headers)
    matches = [number for number, value in dates if value == day.day]
    if len(matches) == 1:
        return matches[0], {}
    if len(matches) > 1:
        LOG.warning("날짜 헤더 %s 일치 %d개, 시트 기입 생략", label, len(matches))
        return None, {}
    if not allow_new_column:
        LOG.warning("날짜 헤더 %s 없음, 시트 기입 생략", label)
        return None, {}
    number = max((n for n, _ in dates), default=2) + 1
    extra = {2: label}
    previous = [value for n, value in dates if n == number - 1]
    if day.day == 1 or (previous and previous[0] > day.day):
        extra[1] = f"{day.month}월"
    LOG.info("새 날짜 열 %s 생성 (%s)", _column(number), label)
    return number, extra


def write_sheet(rows: list[dict], day: date, dry_run: bool, allow_new_column: bool = True) -> None:
    from googleapiclient.errors import HttpError

    if not rows:
        return
    api = _values_api()
    layout = api.batchGet(
        spreadsheetId=SHEET_ID, ranges=[TAB + "1:2", TAB + "A3:A42"],
        valueRenderOption="FORMATTED_VALUE",
    ).execute(num_retries=0)["valueRanges"]
    grid = layout[0].get("values", [])
    headers = grid[1] if len(grid) > 1 else []
    column, fixed = _target_column(headers, day, allow_new_column)
    if column is None:
        return
    prefix = TAB + _column(column)
    positions = defaultdict(list)
    for n, cells in enumerate(layout[1].get("values", []), 3):
        if cells and str(cells[0]).strip():
            positions[str(cells[0]).strip()].append(n)
    pending = {}
    missing = []
    for row in rows:
        key = row["keyword"].strip()
        rank = row.get("rank")
        if len(positions[key]) != 1:
            LOG.warning("%s 키워드 행 일치 %d개, 순위 기입 생략", key, len(positions[key]))
        elif type(rank) is int and 1 <= rank <= 50:
            pending[positions[key][0]] = rank
        elif rank is None and row.get("unexposed") is True:
            pending[positions[key][0]] = "미노출"
        else:
            missing.append(key)
        # 같은 업체의 리뷰 수는 마지막으로 확인된 정수를 각각 사용한다.
        for field, number in (("visitor_reviews", 43), ("blog_reviews", 44)):
            count = row.get(field)
            if type(count) is int and count >= 0:
                pending[number] = count
    if missing:
        LOG.warning("순위를 확인하지 못해 빈칸으로 남긴 키워드 %d개: %s", len(missing), ", ".join(missing))
    data = [{"range": prefix + str(n), "values": [[v]]} for n, v in sorted(fixed.items())]
    data += [{"range": prefix + str(n), "values": [[v]]} for n, v in sorted(pending.items())]
    if dry_run:
        for cell in data:
            LOG.info("쓰기 미리보기 %s = %s", cell["range"], cell["values"][0][0])
        return
    if not data:
        return
    body = {"valueInputOption": "RAW", "data": data}
    for attempt in range(2):
        try:
            api.batchUpdate(spreadsheetId=SHEET_ID, body=body).execute(num_retries=0)
            LOG.info("시트 %d셀 기입 완료", len(data))
            return
        except HttpError as exc:
            if exc.resp.status != 429 or attempt:
                raise
            LOG.warning("구글 시트 HTTP 429, 120초 후 한 번 재시도")
            time.sleep(120)
