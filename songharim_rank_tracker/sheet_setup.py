"""시트 서식 정리: 드롭다운(데이터 확인)과 셀 메모 삭제.

경욱 님 요청(2026-12-02):
- C열(분야) 데이터 행: 상속세 / 증여세 / 양도세 / 조사 드롭다운
- E열(발행 매체) 데이터 행: 블로그 / 카페 드롭다운
- F열(통합노출), G열(블탭노출) 셀 메모 전부 삭제

새 달 탭은 직전 달 탭을 복제해 만들기 때문에 이 서식이 그대로 따라온다.
그래도 서식이 빠졌을 때는 `python -m songharim_rank_tracker.sheet_setup`으로 다시 적용한다.
"""

import logging

from .sheets_writer import DEFAULT_SHEET_ID, _headers, _service, ensure_current_tab, list_tabs

LOG = logging.getLogger(__name__)

# (열, 조건 값 목록) - 데이터 행(2행~)에 적용한다.
VALIDATIONS = [
    ("C", "분야", ["상속세", "증여세", "양도세", "조사"]),
    ("E", "발행 매체", ["블로그", "카페"]),
]

# 메모를 지울 열 (F 통합노출, G 블탭노출)
NOTE_CLEAR_COLS = ("F", "G")

LAST_ROW = 1000


def _col_index(letter: str) -> int:
    result = 0
    for ch in letter:
        result = result * 26 + (ord(ch) - 64)
    return result - 1


def _grid_id(service, sheet_id: str, tab: str) -> int:
    for t in list_tabs(sheet_id, service):
        if t["title"] == tab:
            return t["sheet_id"]
    raise RuntimeError(f"탭을 찾지 못했습니다: {tab}")


def _data_validations(service, sheet_id: str, tab: str, col: str,
                      last_row: int = LAST_ROW) -> set[tuple[str, ...]]:
    """한 열에 실제로 걸려 있는 드롭다운 값 목록들을 읽는다(적용 결과 확인용)."""
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id,
        ranges=[f"'{tab}'!{col}2:{col}{last_row}"],
        includeGridData=True,
        fields="sheets.data(rowData.values.dataValidation)",
    ).execute()
    found = set()
    for sheet in meta.get("sheets", []):
        for block in sheet.get("data", []):
            for row in block.get("rowData", []):
                for cell in row.get("values", []):
                    dv = (cell or {}).get("dataValidation") or {}
                    values = tuple(
                        v.get("userEnteredValue")
                        for v in dv.get("condition", {}).get("values", [])
                        if v.get("userEnteredValue")
                    )
                    if values:
                        found.add(values)
    return found


def _notes(service, sheet_id: str, tab: str, col: str, last_row: int = LAST_ROW) -> list[tuple[int, str]]:
    """한 열에 남아 있는 셀 메모 목록을 (행 번호, 메모)로 돌려준다."""
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id,
        ranges=[f"'{tab}'!{col}1:{col}{last_row}"],
        includeGridData=True,
        fields="sheets.data(startRow,rowData.values.note)",
    ).execute()
    found = []
    for sheet in meta.get("sheets", []):
        for block in sheet.get("data", []):
            base_row = block.get("startRow", 0)
            for offset, row in enumerate(block.get("rowData", [])):
                for cell in row.get("values", []):
                    note = (cell or {}).get("note")
                    if note:
                        found.append((base_row + offset + 1, note))
    return found


def apply_validations(service, sheet_id: str, tab: str, dry_run: bool = False) -> None:
    grid = _grid_id(service, sheet_id, tab)

    # setDataValidation은 같은 범위에 이미 걸린 규칙을 대체한다
    # (에시르 템플릿에서 복사된 잔재 규칙도 이 범위면 함께 정리된다).
    requests = []
    for letter, name, values in VALIDATIONS:
        start = _col_index(letter)
        spec = {
            "range": {
                "sheetId": grid,
                "startRowIndex": 1,  # 2행부터 데이터 행
                "endRowIndex": LAST_ROW,
                "startColumnIndex": start,
                "endColumnIndex": start + 1,
            },
            "rule": {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [{"userEnteredValue": v} for v in values],
                },
                "showCustomUi": True,
                "strict": False,
            },
        }
        requests.append({"setDataValidation": spec})

    if dry_run:
        LOG.info("[DRY RUN] 데이터 확인 규칙 %d개 적용 예정: %s", len(VALIDATIONS),
                 ", ".join(f"{letter}열({name}): {'/'.join(values)}" for letter, name, values in VALIDATIONS))
        return

    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id, body={"requests": requests}
    ).execute()
    for letter, name, values in VALIDATIONS:
        LOG.info("드롭다운 적용: %s열(%s) 2~%d행 -> %s", letter, name, LAST_ROW, ", ".join(values))


def delete_notes(service, sheet_id: str, tab: str, dry_run: bool = False) -> int:
    """지정 열의 셀 메모를 모두 지우고, 지운 메모 목록을 로그로 남긴다."""
    grid = _grid_id(service, sheet_id, tab)
    ranges = [f"'{tab}'!{col}1:{col}{LAST_ROW}" for col in NOTE_CLEAR_COLS]
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id,
        ranges=ranges,
        includeGridData=True,
        fields="sheets.data.rowData.values.note,sheets.data.startRow",
    ).execute()

    found = []
    for sheet in meta.get("sheets", []):
        for block in sheet.get("data", []):
            base_row = block.get("startRow", 0)
            for offset, row in enumerate(block.get("rowData", [])):
                for col_offset, cell in enumerate(row.get("values", [])):
                    note = (cell or {}).get("note")
                    if note:
                        found.append((base_row + offset + 1, NOTE_CLEAR_COLS[col_offset], note))

    if found:
        for row_num, col, note in found:
            LOG.info("발견한 메모 %s%d: %s", col, row_num, note.replace("\n", " ")[:120])
    else:
        LOG.info("%s열 데이터 행에 셀 메모가 없습니다.", "/".join(NOTE_CLEAR_COLS))

    if dry_run or not found:
        return len(found)

    requests = []
    for col in NOTE_CLEAR_COLS:
        start = _col_index(col)
        requests.append({
            "updateCells": {
                "range": {
                    "sheetId": grid,
                    "startRowIndex": 0,
                    "endRowIndex": LAST_ROW,
                    "startColumnIndex": start,
                    "endColumnIndex": start + 1,
                },
                "fields": "note",
            }
        })
    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id, body={"requests": requests}
    ).execute()
    LOG.info("%s열 셀 메모 %d개 삭제 완료", "/".join(NOTE_CLEAR_COLS), len(found))
    return len(found)


def verify(service, sheet_id: str, tab: str) -> None:
    """적용 결과를 다시 읽어 로그로 확인한다."""
    for letter, name, values in VALIDATIONS:
        found = _data_validations(service, sheet_id, tab, letter)
        LOG.info("확인: %s열(%s) 드롭다운 %s", letter, name,
                 " / ".join("/".join(v) for v in found) if found else "없음")
    for col in NOTE_CLEAR_COLS:
        remaining = _notes(service, sheet_id, tab, col)
        LOG.info("확인: %s열 남은 셀 메모 %d개", col, len(remaining))


def setup(sheet_id: str = DEFAULT_SHEET_ID, tab: str | None = None,
          dry_run: bool = False, service=None) -> None:
    service = service or _service()
    tab = tab or ensure_current_tab(sheet_id, None, service)
    headers = _headers(service, sheet_id, tab)
    LOG.info("시트 서식 정리 대상: '%s' (헤더: %s)", tab, ", ".join(headers) or "-")
    delete_notes(service, sheet_id, tab, dry_run)
    apply_validations(service, sheet_id, tab, dry_run)
    if not dry_run:
        verify(service, sheet_id, tab)


def main():
    import argparse
    from datetime import datetime, timedelta, timezone

    from .sheets_writer import tab_title_for

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="송하림 세무사 트래킹 시트 서식 정리(드롭다운/메모 삭제)")
    parser.add_argument("--sheet-id", default=DEFAULT_SHEET_ID)
    parser.add_argument("--tab", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    kst = timezone(timedelta(hours=9))
    tab = args.tab or tab_title_for(datetime.now(kst).date())
    setup(args.sheet_id, tab, args.dry_run)


if __name__ == "__main__":
    main()
