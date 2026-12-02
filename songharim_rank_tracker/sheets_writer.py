"""송하림 세무사 네이버 순위 시트 읽기/쓰기.

시트: `송하림 세무사 - 상위노출 현황 트래킹`
- 탭 이름은 `26/12`(YY/MM) 형식이고, 매달 1일이 되면 직전 달 탭을 복제해
  새 달 탭(`27/01`)을 만들고 순위/날짜 열만 비운다. 키워드, 링크, H열 대표 링크는 남는다.
- 열 구성: A 글 발행 일자, B 키워드, C 분야, D 링크(URL), E 발행 매체,
  F 통합노출, G 블탭노출, H 확인할 대표 링크, I *비고, 그 오른쪽 J~ 가 일자별 누적.
- F/G는 실행 당일 순위(`2위` / `미노출`)를 매번 덮어쓰고,
  J~ 일자별 열은 `1일`, `2일` ... 헤더 아래에 실행한 날짜 칸에만 쌓는다.
"""

import csv
import io
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from datetime import date

LOG = logging.getLogger(__name__)

DEFAULT_SHEET_ID = "1CKzTO_Iollsxi4yPa5hs4IKkpfoDScJ5buKcdEfJSN4"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

RANK_HEADERS = ["통합노출", "블탭노출"]
NOTE_HEADER = "*비고"
DEFAULT_RANK_COL = 6  # F열: 헤더를 못 찾았을 때 통합노출/블탭노출을 쓸 기본 위치
DEFAULT_NOTE_COL = 9  # I열

KEYWORD_COL = 2  # B열
URL_COL = 4  # D열
REP_LINK_COL = 8  # H열: 확인할 대표 링크
LAST_DAY = 31


def col_letter(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


def day_header(day_of_month: int) -> str:
    return f"{day_of_month}일"


def tab_title_for(day: date) -> str:
    """그날 써야 할 탭 이름. 예: 2026-12-02 -> `26/12`."""
    return f"{day.year % 100:02d}/{day.month:02d}"


# ------------------------------------------------------------------ 구글 연결


def _service():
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
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _values_api(service=None):
    return (service or _service()).spreadsheets().values()


def list_tabs(sheet_id: str = DEFAULT_SHEET_ID, service=None) -> list[dict]:
    """시트의 탭 목록을 왼쪽부터 돌려준다."""
    svc = service or _service()
    meta = svc.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties").execute()
    tabs = []
    for sheet in meta.get("sheets", []):
        props = sheet.get("properties", {})
        tabs.append({
            "title": props.get("title", ""),
            "sheet_id": props.get("sheetId"),
            "index": props.get("index", 0),
        })
    tabs.sort(key=lambda t: t["index"])
    return tabs


def ensure_current_tab(sheet_id: str = DEFAULT_SHEET_ID, day: date | None = None, service=None) -> str:
    """그달 탭 이름을 돌려주고, 없으면(매달 1일) 직전 탭을 복제해 새 달 탭을 만든다."""
    day = day or date.today()
    wanted = tab_title_for(day)
    svc = service or _service()
    tabs = list_tabs(sheet_id, svc)
    if not tabs:
        raise RuntimeError(f"시트에 탭이 없습니다: {sheet_id}")

    if any(t["title"] == wanted for t in tabs):
        return wanted

    source = tabs[-1]
    LOG.info("새 달 탭 생성: %s (복제 원본: %s)", wanted, source["title"])
    svc.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id,
        body={"requests": [{
            "duplicateSheet": {
                "sourceSheetId": source["sheet_id"],
                "insertSheetIndex": len(tabs),
                "newSheetName": wanted,
            }
        }]},
    ).execute()

    # 복제한 탭에서 순위/날짜 열만 비운다(키워드, 링크, H열 대표 링크는 그대로 둔다).
    headers = _headers(svc, sheet_id, wanted)
    rank_col = _find_header(headers, RANK_HEADERS[0]) or DEFAULT_RANK_COL
    note_col = _find_header(headers, NOTE_HEADER) or DEFAULT_NOTE_COL
    start = col_letter(rank_col)
    daily_start = col_letter(note_col + 1)
    api = _values_api(svc)
    api.clear(spreadsheetId=sheet_id, range=f"'{wanted}'!{start}2:ZZ1000").execute()
    api.clear(spreadsheetId=sheet_id, range=f"'{wanted}'!{daily_start}1:ZZ1").execute()
    LOG.info("새 달 탭 준비 완료: %s (F열~ 순위/날짜 비움)", wanted)
    return wanted


# ------------------------------------------------------------------ 시트 읽기


def _read_rows_public(sheet_id: str, tab_title: str) -> list[list[str]]:
    """공개 시트일 때 탭 이름으로 CSV를 받아온다(서비스 계정이 없을 때 대비)."""
    quoted = urllib.parse.quote(tab_title, safe="")
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&sheet={quoted}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", "ignore")
    return list(csv.reader(io.StringIO(raw)))


def _headers(service, sheet_id: str, tab: str) -> list[str]:
    resp = _values_api(service).get(spreadsheetId=sheet_id, range=f"'{tab}'!1:1").execute()
    return resp.get("values", [[]])[0]


def read_sheet(
    sheet_id: str = DEFAULT_SHEET_ID,
    tab_title: str | None = None,
    day: date | None = None,
    service=None,
) -> dict:
    """탭에서 키워드 행과 채널 정보를 읽는다.

    키워드 행은 B열 키워드가 있는 행이다. D열 링크(그 키워드로 발행한 글)가 있고,
    H열에는 모든 행을 통틀어 대표 블로그/카페 채널이 들어 있다.
    """
    tab = tab_title or ensure_current_tab(sheet_id, day, service)

    rows: list[list[str]] = []
    try:
        resp = _values_api(service).get(spreadsheetId=sheet_id, range=f"'{tab}'!A1:J1000").execute()
        rows = resp.get("values", [])
    except Exception as exc:  # 인증 정보가 없거나 권한이 없을 때 공개 CSV로 대체
        LOG.warning("Sheets API로 읽지 못해 공개 CSV로 대체합니다(%s): %s", tab, exc)
        rows = _read_rows_public(sheet_id, tab)

    items = []
    rep_links = []
    for row_idx, row in enumerate(rows[1:], 2):
        padded = list(row) + [""] * (REP_LINK_COL - len(row))
        keyword = str(padded[KEYWORD_COL - 1]).strip()
        target_url = str(padded[URL_COL - 1]).strip()
        rep_link = str(padded[REP_LINK_COL - 1]).strip()
        if rep_link.startswith("http"):
            rep_links.append(rep_link)
        if not keyword:
            continue
        items.append({
            "row_num": row_idx,
            "date": str(padded[0]).strip(),
            "keyword": keyword,
            "category": str(padded[2]).strip(),
            "target_url": target_url,
            "rep_link": rep_link,
        })
    LOG.info("'%s' 탭에서 키워드 %d건, H열 대표 링크 %d건 로드", tab, len(items), len(rep_links))
    return {"tab": tab, "items": items, "rep_links": rep_links}


# ------------------------------------------------------------------ 시트 쓰기


def _find_header(headers: list, wanted: str, start_idx: int = 1) -> int | None:
    for idx, header in enumerate(headers, 1):
        if idx < start_idx:
            continue
        if str(header).strip() == wanted:
            return idx
    return None


NUMERIC_RE = re.compile(r"\d+")
RANK_LABEL_RE = re.compile(r"(\d+)\s*위")


def rank_label(label) -> str:
    """순위 표기를 `N위`로 맞춘다. `2`, `2위` -> `2위`. `미노출`·`오류`·빈 값은 그대로."""
    text = str("" if label is None else label).strip()
    text = re.sub(r"^(\d+)\.0+$", r"\1", text)
    if NUMERIC_RE.fullmatch(text):
        return f"{text}위"
    match = RANK_LABEL_RE.fullmatch(text)
    if match:
        return f"{match.group(1)}위"
    return text


def day_cell(integ_label, blog_label) -> str:
    """일자별 칸 표기: `통합 2위 / 블탭 1위`."""
    if "오류" in (str(integ_label).strip(), str(blog_label).strip()):
        return "오류"
    return f"통합 {rank_label(integ_label)} / 블탭 {rank_label(blog_label)}"


def _ensure_daily_headers(service, sheet_id: str, tab: str, start_col: int) -> None:
    """1행에 `1일`~`31일` 헤더를 채운다(비어 있는 칸만)."""
    headers = _headers(service, sheet_id, tab)
    padded = list(headers) + [""] * (start_col + LAST_DAY - len(headers))
    missing = [d for d in range(1, LAST_DAY + 1) if not str(padded[start_col + d - 2]).strip()]
    if not missing:
        return
    first, last = missing[0], missing[-1]
    row = []
    for d in range(first, last + 1):
        cell = str(padded[start_col + d - 2]).strip()
        row.append(cell or day_header(d))
    _values_api(service).update(
        spreadsheetId=sheet_id,
        range=f"'{tab}'!{col_letter(start_col + first - 1)}1:{col_letter(start_col + last - 1)}1",
        valueInputOption="USER_ENTERED",
        body={"values": [row]},
    ).execute()
    LOG.info("일자별 헤더 준비: %s일~%s일", first, last)


def _center_align(service, sheet_id: str, tab: str, ranges: list[tuple[int, int, int]]) -> None:
    """(시작열, 끝열, 끝행) 목록을 가운데 정렬한다."""
    grid_id = next((t["sheet_id"] for t in list_tabs(sheet_id, service) if t["title"] == tab), None)
    if grid_id is None:
        LOG.warning("탭 '%s'의 sheetId를 찾지 못해 가운데 정렬을 건너뜁니다.", tab)
        return
    requests = [{
        "repeatCell": {
            "range": {
                "sheetId": grid_id,
                "startRowIndex": 0,
                "endRowIndex": end_row,
                "startColumnIndex": start_col - 1,
                "endColumnIndex": end_col,
            },
            "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
            "fields": "userEnteredFormat.horizontalAlignment",
        }
    } for start_col, end_col, end_row in ranges]
    if requests:
        service.spreadsheets().batchUpdate(
            spreadsheetId=sheet_id, body={"requests": requests}
        ).execute()


def write_results(
    results: list[dict],
    day: date,
    sheet_id: str = DEFAULT_SHEET_ID,
    tab_title: str | None = None,
    dry_run: bool = False,
    service=None,
) -> None:
    """F/G열(당일 최신)과 그날 날짜 칸(일자별 누적)에 순위를 적는다."""
    if not results:
        return

    if dry_run:
        LOG.info("[DRY RUN] %s 기준 %d건 결과:", day.isoformat(), len(results))
        for r in results:
            LOG.info("  행 %d | %s | 통합: %s | 블탭: %s | 칸: %s",
                     r["row_num"], r["keyword"], rank_label(r["integ_label"]),
                     rank_label(r["blog_label"]),
                     day_cell(r["integ_label"], r["blog_label"]))
        return

    service = service or _service()
    tab = tab_title or ensure_current_tab(sheet_id, day, service)
    headers = _headers(service, sheet_id, tab)

    rank_col = _find_header(headers, RANK_HEADERS[0]) or DEFAULT_RANK_COL
    note_col = _find_header(headers, NOTE_HEADER) or DEFAULT_NOTE_COL
    daily_start = note_col + 1

    _ensure_daily_headers(service, sheet_id, tab, daily_start)

    c1 = col_letter(rank_col)
    c2 = col_letter(rank_col + 1)
    today_col = col_letter(daily_start + day.day - 1)

    updates = []
    for r in results:
        row = r["row_num"]
        updates.append({
            "range": f"'{tab}'!{c1}{row}:{c2}{row}",
            "values": [[rank_label(r["integ_label"]), rank_label(r["blog_label"])]],
        })
        updates.append({
            "range": f"'{tab}'!{today_col}{row}",
            "values": [[day_cell(r["integ_label"], r["blog_label"])]],
        })

    _values_api(service).batchUpdate(
        spreadsheetId=sheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": updates},
    ).execute()

    max_row = max(r["row_num"] for r in results)
    _center_align(service, sheet_id, tab, [
        (rank_col, rank_col + 1, max_row),
        (daily_start, daily_start + LAST_DAY - 1, max_row),
    ])
    LOG.info("시트 기록 완료: '%s' %s%d, %s%d:%s%d (%d행, %s 기준)",
             tab, c1, 2, c2, max_row, today_col, max_row, len(results), day.isoformat())
