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


def write_results(results: list[dict], day: date, sheet_id: str = DEFAULT_SHEET_ID, dry_run: bool = False) -> None:
    if not results:
        return

    date_prefix = f"{day.month:02d}/{day.day:02d}"
    headers_wanted = [
        f"{date_prefix} 통합노출",
        f"{date_prefix} 블탭노출",
        f"{date_prefix} 게시글노출",
    ]

    if dry_run:
        LOG.info("[DRY RUN] %s 기준 %d건 결과:", date_prefix, len(results))
        for r in results:
            LOG.info("  행 %d | %s | 통합: %s | 블탭: %s | 게시글: %s",
                     r["row_num"], r["keyword"], r["integ_label"], r["blog_label"], r["exact_label"])
        return

    api = _values_api()
    header_resp = api.get(spreadsheetId=sheet_id, range=f"'{TAB_NAME}'!1:1").execute()
    existing_headers = header_resp.get("values", [[]])[0]

    # 같은 날짜 헤더가 이미 있으면 해당 열부터 덮어쓰고, 없으면 맨 오른쪽 새 열 3개 추가
    start_col = None
    for idx, h in enumerate(existing_headers, 1):
        if str(h).strip() == headers_wanted[0]:
            start_col = idx
            break
    if start_col is None:
        start_col = max(len(existing_headers), 9) + 1

    c1 = col_letter(start_col)
    c3 = col_letter(start_col + 2)
    max_row = max(r["row_num"] for r in results)

    # 행 번호에 맞춰 2행~max_row까지 매핑
    by_row = {r["row_num"]: r for r in results}
    body_rows = [headers_wanted]
    for rnum in range(2, max_row + 1):
        item = by_row.get(rnum)
        if item:
            body_rows.append([item["integ_label"], item["blog_label"], item["exact_label"]])
        else:
            body_rows.append(["", "", ""])

    target_range = f"'{TAB_NAME}'!{c1}1:{c3}{max_row}"
    api.update(
        spreadsheetId=sheet_id,
        range=target_range,
        valueInputOption="USER_ENTERED",
        body={"values": body_rows},
    ).execute()
    LOG.info("시트 기록 완료: %s (%d행)", target_range, len(body_rows))
