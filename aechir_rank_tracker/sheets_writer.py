"""에시르의원 네이버 순위 시트 읽기/쓰기.

2026-12-01 부터 시트는 새 운영 시트(월 회차 탭 구조)를 쓴다.
- 매일 읽고 쓰는 대상은 '현재 회차 탭' 하나다.
- 재계약일은 매월 15일이라, 15일이 되면 직전 회차 탭을 복제해 `12~1월` 같은
  새 회차 탭을 만들어 쓰고, 15일 이전이면 그 회차 탭(`11~12월`)에 쓴다.
- 탭은 날짜로 계산해 고른다. 탭 목록의 마지막(`tabs[-1]`)을 쓰면 시트 탭 순서가
  바뀌었을 때 `7~8월` 같은 엉뚱한 탭에 순위를 덮어쓴다(2026-12-04 사고).
- 순위는 `2위` 표기로 쓴다(미노출은 `미노출` 그대로).
- 순위 두 열은 쓸 때마다 가운데 정렬을 다시 걸어 아래에 새로 추가된
  키워드 행까지 자동으로 맞춰진다.
"""

import csv
import io
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from datetime import date, timedelta

LOG = logging.getLogger(__name__)

DEFAULT_SHEET_ID = "1QaSbgvbt6Vf7khoFxFbpmLFStfTqbo-MbV_sQtiuiSs"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# 재계약일(회차 시작일). 이 날짜를 기준으로 쓸 회차 탭 이름을 계산한다.
PERIOD_START_DAY = 15

RANK_HEADERS = ["통합노출", "블탭노출"]
NOTE_HEADER = "*비고"
DEFAULT_RANK_COL = 6  # F열: 헤더를 못 찾았을 때 통합노출/블탭노출을 쓸 기본 위치

KEYWORD_COL = 2  # B열
URL_COL = 4  # D열


def col_letter(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


# ---------------------------------------------------------------- 회차 탭 규칙


def contract_period_start(day: date) -> date:
    """계약 회차 시작일. 매월 15일이 재계약일이므로 15일 이전이면 지난달 15일."""
    if day.day >= PERIOD_START_DAY:
        return day.replace(day=PERIOD_START_DAY)
    prev_month_end = day.replace(day=1) - timedelta(days=1)
    return prev_month_end.replace(day=PERIOD_START_DAY)


def next_month_of(day: date) -> int:
    return day.month % 12 + 1


def period_title(start: date) -> str:
    """회차 시작일을 시트 탭 이름으로 바꾼다(`2026-11-15` -> `11~12월`)."""
    return f"{start.month}~{next_month_of(start)}월"


def tab_title_for(day: date) -> str:
    """그날 써야 할 회차 탭 이름.

    시트의 기존 탭 이름 규칙(`7~8월`, `11~12월`)을 그대로 따른다.
    날짜만으로 계산하므로 탭 순서가 바뀌어도 엉뚱한 탭을 고르지 않는다.
    """
    return period_title(contract_period_start(day))


def previous_period_start(day: date) -> date:
    """직전 회차 시작일(새 회차 탭을 만들 때 복제할 탭을 정하는 데 쓴다)."""
    return contract_period_start(contract_period_start(day) - timedelta(days=1))


def _normalize_title(title: str) -> str:
    """탭 이름 비교용. 공백과 유무로 다른 탭을 놓치지 않게 한다."""
    return re.sub(r"\s+", "", str(title or ""))


def _find_tab(tabs: list[dict], wanted: str) -> dict | None:
    target = _normalize_title(wanted)
    for tab in tabs:
        if _normalize_title(tab["title"]) == target:
            return tab
    return None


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
    """그날 써야 할 회차 탭 이름을 돌려주고, 필요하면 새 회차 탭을 만든다."""
    day = day or date.today()
    svc = service or _service()
    tabs = list_tabs(sheet_id, svc)
    if not tabs:
        raise RuntimeError(f"시트에 탭이 없습니다: {sheet_id}")

    wanted = tab_title_for(day)
    found = _find_tab(tabs, wanted)
    if found is not None:
        LOG.info("이번 회차 탭: '%s' (기준일 %s)", found["title"], day.isoformat())
        return found["title"]

    prev_title = period_title(previous_period_start(day))
    source = _find_tab(tabs, prev_title)
    if source is None:
        source = tabs[-1]
        LOG.warning("직전 회차 탭('%s')이 없어 마지막 탭('%s')을 복제합니다.",
                    prev_title, source["title"])
    LOG.info("새 회차 탭 생성: %s (복제 원본: %s)", wanted, source["title"])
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
    svc.spreadsheets().values().clear(
        spreadsheetId=sheet_id,
        range=f"'{wanted}'!A2:Z1000",
    ).execute()
    LOG.info("새 회차 탭 준비 완료: %s (2행~ 데이터 비움)", wanted)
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


def read_sheet_rows(
    sheet_id: str = DEFAULT_SHEET_ID,
    tab_title: str | None = None,
    day: date | None = None,
    service=None,
) -> list[dict]:
    """현재 회차 탭에서 A~E열 기본 데이터를 읽어온다."""
    tab = tab_title or ensure_current_tab(sheet_id, day, service)

    rows: list[list[str]] = []
    try:
        resp = _values_api(service).get(
            spreadsheetId=sheet_id,
            range=f"'{tab}'!A1:J",
        ).execute()
        rows = resp.get("values", [])
    except Exception as exc:  # 인증 정보가 없거나 권한이 없을 때 공개 CSV로 대체
        LOG.warning("Sheets API로 읽지 못해 공개 CSV로 대체합니다(%s): %s", tab, exc)
        rows = _read_rows_public(sheet_id, tab)

    items = []
    for row_idx, row in enumerate(rows[1:], 2):
        padded = list(row) + [""] * (URL_COL - len(row))
        keyword = str(padded[KEYWORD_COL - 1]).strip()
        target_url = str(padded[URL_COL - 1]).strip()
        if not keyword or not target_url:
            continue
        items.append({
            "row_num": row_idx,
            "date": str(padded[0]).strip(),
            "keyword": keyword,
            "category": str(padded[2]).strip(),
            "target_url": target_url,
        })
    LOG.info("'%s' 탭에서 키워드 %d건 로드", tab, len(items))
    return items


# ------------------------------------------------------------------ 시트 쓰기

def _find_header(headers: list, wanted: str, start_idx: int = 1) -> int | None:
    """헤더 목록에서 wanted와 같은 열 번호(1부터)를 start_idx부터 찾는다."""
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


def _sheet_id_of(service, sheet_id: str, tab_title: str) -> int | None:
    for tab in list_tabs(sheet_id, service):
        if tab["title"] == tab_title:
            return tab["sheet_id"]
    return None


def _center_align(service, sheet_id: str, tab_title: str, start_col: int, end_col: int, max_row: int) -> None:
    """순위 열을 가운데 정렬한다(아래에 새로 추가된 행까지 매번 다시 적용)."""
    grid_id = _sheet_id_of(service, sheet_id, tab_title)
    if grid_id is None:
        LOG.warning("탭 '%s'의 sheetId를 찾지 못해 가운데 정렬을 건너뜁니다.", tab_title)
        return
    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {
                    "sheetId": grid_id,
                    "startRowIndex": 0,
                    "endRowIndex": max_row,
                    "startColumnIndex": start_col - 1,
                    "endColumnIndex": end_col,
                },
                "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                "fields": "userEnteredFormat.horizontalAlignment",
            }
        }]},
    ).execute()


def write_results(
    results: list[dict],
    day: date,
    sheet_id: str = DEFAULT_SHEET_ID,
    tab_title: str | None = None,
    dry_run: bool = False,
) -> None:
    """통합노출/블탭노출 두 열을 매 실행마다 같은 자리에 덮어쓴다.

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
                     r["row_num"], r["keyword"], rank_label(r["integ_label"]), rank_label(r["blog_label"]))
        return

    tab = tab_title or ensure_current_tab(sheet_id, day)
    service = _service()
    api = _values_api(service)
    header_resp = api.get(spreadsheetId=sheet_id, range=f"'{tab}'!1:1").execute()
    existing_headers = header_resp.get("values", [[]])[0]

    start_col = _find_header(existing_headers, RANK_HEADERS[0])
    if start_col is None:
        start_col = DEFAULT_RANK_COL

    c1 = col_letter(start_col)
    c2 = col_letter(start_col + 1)
    max_row = max(r["row_num"] for r in results)

    # 행 번호에 맞춰 2행~max_row까지 매핑
    by_row = {r["row_num"]: r for r in results}
    body_rows = [RANK_HEADERS]
    for rnum in range(2, max_row + 1):
        item = by_row.get(rnum)
        if item:
            body_rows.append([rank_label(item["integ_label"]), rank_label(item["blog_label"])])
        else:
            body_rows.append(["", ""])

    target_range = f"'{tab}'!{c1}1:{c2}{max_row}"
    api.update(
        spreadsheetId=sheet_id,
        range=target_range,
        valueInputOption="USER_ENTERED",
        body={"values": body_rows},
    ).execute()
    LOG.info("시트 기록 완료: %s (%d행, %s 기준)", target_range, len(body_rows), day.isoformat())

    _center_align(service, sheet_id, tab, start_col, start_col + 1, max_row)


def reformat_rank_labels(
    day: date,
    sheet_id: str = DEFAULT_SHEET_ID,
    tab_title: str | None = None,
    dry_run: bool = False,
) -> int:
    """이미 기록된 순위를 다시 수집하지 않고 `N위` 표기로만 바꾼다.

    숫자만 있던 셀(`2`)은 `2위`가 되고, `미노출`·`오류`·빈 셀은 그대로 둔다.
    표기 변경이 끝나면 순위 두 열의 가운데 정렬을 다시 건다.
    """
    tab = tab_title or ensure_current_tab(sheet_id, day)
    service = _service()
    api = _values_api(service)
    header_resp = api.get(spreadsheetId=sheet_id, range=f"'{tab}'!1:1").execute()
    existing_headers = header_resp.get("values", [[]])[0]

    start_col = _find_header(existing_headers, RANK_HEADERS[0]) or DEFAULT_RANK_COL
    c1 = col_letter(start_col)
    c2 = col_letter(start_col + 1)

    resp = api.get(spreadsheetId=sheet_id, range=f"'{tab}'!{c1}2:{c2}").execute()
    values = resp.get("values", [])
    if not values:
        LOG.info("'%s' 탭 %s2:%s 에 순위 값이 없습니다.", tab, c1, c2)
        return 0

    changed = 0
    body_rows = []
    for row in values:
        padded = list(row) + [""] * max(0, 2 - len(row))
        cells = []
        for cell in padded[:2]:
            after = rank_label(cell)
            if after != str("" if cell is None else cell).strip():
                changed += 1
            cells.append(after)
        body_rows.append(cells)

    if dry_run:
        LOG.info("[DRY RUN] '%s' 탭 %s2:%s 표기 변경 대상 %d칸", tab, c1, c2, changed)
        return changed

    api.update(
        spreadsheetId=sheet_id,
        range=f"'{tab}'!{c1}2:{c2}{len(body_rows) + 1}",
        valueInputOption="USER_ENTERED",
        body={"values": body_rows},
    ).execute()
    _center_align(service, sheet_id, tab, start_col, start_col + 1, len(body_rows) + 1)
    LOG.info("'%s' 탭 %s2:%s 표기를 `N위`로 정리했습니다(변경 %d칸).", tab, c1, c2, changed)
    return changed
