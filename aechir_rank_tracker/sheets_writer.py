import csv
import io
import json
import logging
import os
from datetime import date

import urllib.request

LOG = logging.getLogger(__name__)

DEFAULT_SHEET_ID = "1qOC4kPyxORTq5jzyg_YCzsFJEDDqWaJL4zIOdT0xPcA"
TAB_NAME = "시트1"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def col_letter(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


def read_sheet_rows_public(sheet_id: str = DEFAULT_SHEET_ID) -> list[dict]:
    """공개 CSV export로 시트 A~E열 기본 데이터를 읽어온다."""
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid=0"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", "ignore")
    reader = csv.reader(io.StringIO(raw))
    rows = list(reader)
    items = []
    for row_idx, row in enumerate(rows[1:], 2):
        if len(row) < 4:
            continue
        keyword = row[1].strip()
        target_url = row[3].strip()
        if not keyword or not target_url:
            continue
        items.append({
            "row_num": row_idx,
            "date": row[0].strip(),
            "keyword": keyword,
            "category": row[2].strip() if len(row) > 2 else "",
            "target_url": target_url,
        })
    return items


def _values_api():
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
    if not (raw or path):
        raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON 또는 FILE 환경변수가 필요합니다.")
    creds = (
        Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        if raw
        else Credentials.from_service_account_file(path, scopes=SCOPES)
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets().values()


HEADERS_WANTED = ["통합노출", "블탭노출"]
NOTE_HEADER = "*비고"
DEFAULT_RANK_COL = 6  # F열: 헤더를 못 찾았을 때 통합노출/블탭노출을 쓸 기본 위치


def _find_header(headers: list, wanted: str, start_idx: int = 1) -> int | None:
    """헤더 목록에서 wanted와 같은 열 번호(1부터)를 start_idx부터 찾는다."""
    for idx, h in enumerate(headers, 1):
        if idx < start_idx:
            continue
        if str(h).strip() == wanted:
            return idx
    return None


def write_results(results: list[dict], day: date, sheet_id: str = DEFAULT_SHEET_ID, dry_run: bool = False) -> None:
    """통합노출/블탭노출 두 열만 매 실행마다 같은 자리에 덮어쓴다.

    날짜가 붙은 열을 새로 만들지 않으므로 시트에는 항상 그날 순위만 남는다.
    시트 구조는 A~E(기본 정보), F '통합노출', G '블탭노출', H '*비고' 8열이다.
    1행에서 '통합노출' 헤더를 찾아 그 열과 다음 열에 쓰고, 못 찾으면 F열부터 쓴다.
    """
    if not results:
        return

    if dry_run:
        LOG.info("[DRY RUN] %s 기준 %d건 결과:", day.isoformat(), len(results))
        for r in results:
            LOG.info("  행 %d | %s | 통합: %s | 블탭: %s",
                     r["row_num"], r["keyword"], r["integ_label"], r["blog_label"])
        return

    api = _values_api()
    header_resp = api.get(spreadsheetId=sheet_id, range=f"'{TAB_NAME}'!1:1").execute()
    existing_headers = header_resp.get("values", [[]])[0]

    start_col = _find_header(existing_headers, HEADERS_WANTED[0])
    if start_col is None:
        start_col = DEFAULT_RANK_COL

    c1 = col_letter(start_col)
    c2 = col_letter(start_col + 1)
    max_row = max(r["row_num"] for r in results)

    # 행 번호에 맞춰 2행~max_row까지 매핑
    by_row = {r["row_num"]: r for r in results}
    body_rows = [HEADERS_WANTED]
    for rnum in range(2, max_row + 1):
        item = by_row.get(rnum)
        if item:
            body_rows.append([item["integ_label"], item["blog_label"]])
        else:
            body_rows.append(["", ""])

    target_range = f"'{TAB_NAME}'!{c1}1:{c2}{max_row}"
    api.update(
        spreadsheetId=sheet_id,
        range=target_range,
        valueInputOption="USER_ENTERED",
        body={"values": body_rows},
    ).execute()
    LOG.info("시트 기록 완료: %s (%d행, %s 기준)", target_range, len(body_rows), day.isoformat())
