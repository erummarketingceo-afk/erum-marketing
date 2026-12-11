"""`1번 구조` 회차 탭 배치.

시트 한 장 안에 두 표를 둔다.
- 맨 위 고정 영역: `📋 글 발행 블로그/카페 목록` (채널 구분 / 블로그 ID 또는 카페 카테고리 /
  운영 방식 / 매체 구분 / 화자 또는 브랜드 키워드)
- 빈 줄 두 줄 아래: `📊 키워드별 통합검색 순위` 표 (핵심 키워드 / 발행일 / 매체 / 링크 / 날짜별 순위)

기존 회차 탭에 이미 있는 순위 기록(과 매체 칸 링크)을 잃지 않도록, 내용을 다시 쓰지 않고
행과 열을 밀어 내려 자리를 만든 뒤 위쪽에 블록만 채운다.
"""

import logging
import re

from .cycle import date_label
from .media import MEDIA_CLASSES
from .sheets import (
    SheetClient,
    find_channel_block,
    find_table,
)

LOG = logging.getLogger(__name__)

CHANNEL_TITLE = "📋 글 발행 블로그/카페 목록"
CHANNEL_HEADER = ["채널 구분", "블로그 ID / 카페 카테고리", "운영 방식", "매체 구분", "화자/브랜드 키워드"]
RANK_TITLE = "📊 키워드별 통합검색 순위"
TABLE_HEADER = ["핵심 키워드", "발행일", "매체 / 링크"]
MIN_CHANNEL_ROWS = 3

HEADER_BG = {"red": 0.93, "green": 0.94, "blue": 0.96}
TITLE_BG = {"red": 0.85, "green": 0.90, "blue": 0.98}
GRID = {"style": "SOLID", "color": {"red": 0.80, "green": 0.82, "blue": 0.85}}
MISSING_BG = {"red": 0.898, "green": 0.898, "blue": 0.898}      # 미노출
TOP5_BG = {"red": 0.803, "green": 0.878, "blue": 0.717}         # 1~5위

KIND_VALUES = ("블로그", "카페")
MODE_VALUES = ("전용", "공용")
# 한 블로그가 실명·익명 글을 함께 올릴 수 있어 `실명/익명 혼합`을 넣고,
# `실명 블로그, 익명 블로그`처럼 여러 개를 적어도 막히지 않게 strict: false로 건다.
MEDIA_VALUES = ("실명 블로그", "익명 블로그", "실명 카페", "익명 카페", "실명/익명 혼합")

# ---------------------------------------------------------------- 표준 디자인
# 온결치과 `26년 12월` 탭과 똑같이 맞출 때 쓰는 값이다.
# 옛 `12~1월` 탭은 빨강·파랑이 뒤바뀐 조건부 서식(파란/청록 배경)에 셀 색이 남아 있었다.
STANDARD_HEADER = ["핵심 키워드", "발행일", "매체 / 링크"]
WHITE = {"red": 1.0, "green": 1.0, "blue": 1.0}
STD_TOP5_BG = {"red": 0.8, "green": 0.8745098, "blue": 0.7137255}      # 1~5위 초록
STD_MISSING_BG = {"red": 0.89411765, "green": 0.89411765, "blue": 0.89411765}  # 미노출 회색
STD_HEADER_BG = HEADER_BG
STD_LAST_ROW = 1000
STD_WIDTHS = ((0, 150), (1, 150), (2, 210))
STD_DATE_WIDTH = 52


def layout_rows(channel_count: int) -> dict:
    """블록·표의 행 번호를 계산한다(1부터). 블록과 표 사이는 빈 줄 2개."""
    channel_end = 2 + max(channel_count, MIN_CHANNEL_ROWS)
    blank_row = channel_end + 1
    rank_title_row = blank_row + 2
    header_row = rank_title_row + 1
    data_row = header_row + 1
    return {"channel_end": channel_end, "blank_row": blank_row, "rank_title_row": rank_title_row,
            "header_row": header_row, "data_row": data_row}


def plan_shift(old_header_row: int, old_dates, new_dates, positions: dict) -> dict:
    """기존 표와 새 배치를 비교해 몇 행·몇 열을 밀어야 하는지 계산한다.

    기존 날짜 열이 새 날짜의 뒤쪽과 그대로 겹칠 때만(예: 12/09~12/31 → 12/01~12/31)
    열을 앞에 덧붙이는 방식으로 옮긴다. 겹치지 않으면 순위 기록이 어긋나므로 손대지 않는다.
    """
    insert_rows = positions["header_row"] - old_header_row
    if insert_rows < 0:
        raise RuntimeError(f"이미 표가 더 아래에 있습니다(기존 머리글 {old_header_row}행).")
    old_days = [day for _, day in old_dates]
    new_days = list(new_dates)
    add_cols = len(new_days) - len(old_days)
    if old_days != new_days[-len(old_days):] or add_cols < 0:
        raise RuntimeError(
            f"기존 날짜 열({old_days[0] if old_days else '-'}~{old_days[-1] if old_days else '-'})이 "
            f"새 회차({new_days[0]}~{new_days[-1]})의 뒤쪽과 맞지 않아 자동 배치를 멈춥니다.")
    return {"insert_rows": insert_rows, "insert_cols": add_cols,
            "first_old_col": old_dates[0][0] if old_dates else 4,
            "leading_dates": new_days[:add_cols]}


def block_values(channels, positions: dict) -> list:
    """블록 영역(1행 ~ 순위 표 제목 행)의 값을 행 단위 목록으로 만든다."""
    rows = [[CHANNEL_TITLE], CHANNEL_HEADER]
    for channel in (channels or [])[:positions["channel_end"] - 2]:
        rows.append([channel.get("kind", ""), channel.get("id", ""), channel.get("mode", ""),
                     channel.get("media", ""), channel.get("brands", "")])
    while len(rows) < positions["rank_title_row"] - 1:
        rows.append([])
    rows.append([RANK_TITLE])
    return rows


def _grid_range(sheet_gid, start_row, end_row, start_col=0, end_col=None):
    grid = {"sheetId": sheet_gid, "startRowIndex": start_row - 1, "endRowIndex": end_row,
            "startColumnIndex": start_col}
    if end_col is not None:
        grid["endColumnIndex"] = end_col
    return grid


def _cells(values, width=5) -> list:
    cells = [{"userEnteredValue": {"stringValue": str(value)}} if value else {"userEnteredValue": {}}
             for value in values]
    cells.extend({"userEnteredValue": {}} for _ in range(width - len(cells)))
    return cells


def format_requests(sheet_gid: int, positions: dict, width: int) -> list:
    """제목·머리글 강조, 구분선, 틀 고정, 열 너비, 드롭다운, 순위 색."""
    header_row = positions["header_row"]
    data_row = positions["data_row"]
    requests = []

    def merge(row, end_col):
        return {"mergeCells": {"range": _grid_range(sheet_gid, row, row, 0, end_col),
                               "mergeType": "MERGE_ALL"}}

    def style(row, end_col, bg, size=None, border=False):
        cell_format = {"textFormat": {"bold": True}}
        fields = ["userEnteredFormat.textFormat.bold"]
        if bg:
            cell_format["backgroundColor"] = bg
            fields.append("userEnteredFormat.backgroundColor")
        if size:
            cell_format["textFormat"]["fontSize"] = size
            fields.append("userEnteredFormat.textFormat.fontSize")
        if border:
            cell_format["borders"] = {"top": GRID, "bottom": GRID, "left": GRID, "right": GRID}
            fields.append("userEnteredFormat.borders")
        return {"repeatCell": {"range": _grid_range(sheet_gid, row, row, 0, end_col),
                               "cell": {"userEnteredFormat": cell_format},
                               "fields": ",".join(fields)}}

    # 고정 열(0~2)과 고정되지 않은 열을 넘나들며 병합할 수 없어 제목은 A~C에서만 병합한다.
    requests.append(merge(1, 3))
    requests.append(style(1, 5, TITLE_BG, 11))
    requests.append(style(2, 5, HEADER_BG, border=True))
    requests.append(merge(positions["rank_title_row"], 3))
    requests.append(style(positions["rank_title_row"], min(width, 8), TITLE_BG, 11))
    requests.append(style(header_row, width, HEADER_BG, border=True))

    requests.append({"repeatCell": {
        "range": _grid_range(sheet_gid, 3, positions["channel_end"], 0, 5),
        "cell": {"userEnteredFormat": {
            "verticalAlignment": "MIDDLE",
            "borders": {"top": GRID, "bottom": GRID, "left": GRID, "right": GRID}}},
        "fields": "userEnteredFormat(verticalAlignment,borders)"}})
    requests.append({"repeatCell": {
        "range": _grid_range(sheet_gid, data_row, 1000, 0, width),
        "cell": {"userEnteredFormat": {
            "horizontalAlignment": "CENTER",
            "verticalAlignment": "MIDDLE",
            "borders": {"top": GRID, "bottom": GRID, "left": GRID, "right": GRID}}},
        "fields": "userEnteredFormat(horizontalAlignment,verticalAlignment,borders)"}})

    requests.append({"updateSheetProperties": {
        "properties": {"sheetId": sheet_gid,
                       "gridProperties": {"frozenRowCount": header_row, "frozenColumnCount": 3}},
        "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}})

    for col, pixels in (("A", 150), ("B", 150), ("C", 210)):
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": sheet_gid, "dimension": "COLUMNS",
                      "startIndex": ord(col) - 65, "endIndex": ord(col) - 64},
            "properties": {"pixelSize": pixels}, "fields": "pixelSize"}})
    requests.append({"updateDimensionProperties": {
        "range": {"sheetId": sheet_gid, "dimension": "COLUMNS",
                  "startIndex": 3, "endIndex": width},
        "properties": {"pixelSize": 52}, "fields": "pixelSize"}})

    requests.append(_validation(sheet_gid, 3, positions["channel_end"], 0, KIND_VALUES))
    requests.append(_validation(sheet_gid, 3, positions["channel_end"], 2, MODE_VALUES))
    requests.append(_validation(sheet_gid, 3, positions["channel_end"], 3, MEDIA_VALUES))

    # 순위 색: 1~5위 초록, 미노출 회색(기존 깨진 #REF! 규칙을 대신한다).
    for formula, color in ((f'=REGEXMATCH(TO_TEXT({_col(3)}{data_row}),"^[1-5]위$")', TOP5_BG),
                           (f'={_col(3)}{data_row}="미노출"', MISSING_BG)):
        requests.append({"addConditionalFormatRule": {"rule": {
            "ranges": [_grid_range(sheet_gid, data_row, 1000, 3, width)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA",
                                          "values": [{"userEnteredValue": formula}]},
                            "format": {"backgroundColor": color}}}}})
    return requests


def _col(index: int) -> str:
    """0부터 세는 열 번호를 A1 표기 열 문자로."""
    letters = ""
    index += 1
    while index:
        index, digit = divmod(index - 1, 26)
        letters = chr(65 + digit) + letters
    return letters


def normalize_cycle_tab(client: SheetClient, sheet_id: str, tab_title: str, today, dates,
                        dry_run: bool = False) -> dict:
    """이미 있던 회차 탭을 온결치과(`26년 12월`)와 같은 디자인으로 맞춘다.

    옛 탭을 그대로 쓰면 그 탭에 남아 있던 `■ 사용법` 머리글, 빨강·파랑이 뒤바뀐
    조건부 서식(파란 배경), 셀 색이 그대로 남아 온결치과와 달라진다. 그래서
    1) 표 머리글 위의 옛 줄을 지워 머리글을 1행으로 올리고
    2) 옛 조건부 서식을 모두 지운 뒤
    3) 데이터 배경을 흰색으로 되돌리고 옛 탭만 연한 회색 격자로 초기화하고
    4) 머리글(핵심 키워드 / 발행일 / 매체·링크 + 날짜)을 다시 쓰고
    5) 1~5위 초록 / 미노출 회색을 표 첫 데이터 행부터 다시 건다.

    키워드 묶음별 검은 테두리는 순위를 쓴 뒤 `write_rows` 가 그린다.
    """
    meta = client.metadata(sheet_id)
    tab = next((item for item in meta["sheets"] if item["title"] == tab_title), None)
    if tab is None:
        raise RuntimeError(f"'{tab_title}' 탭이 없습니다.")
    gid = tab["sheet_id"]
    values = client.values(sheet_id, f"'{tab_title}'!A1:ZZ60")
    table = find_table(values, today)
    if table is None:
        raise RuntimeError(f"'{tab_title}' 탭에서 순위 표 머리글을 찾지 못했습니다.")
    header_row = table["header_row"]
    legacy_layout = header_row != 1 or values[0][:3] != list(STANDARD_HEADER)
    width = max(3 + len(dates), table["last_col"], 4)
    summary = {"tab": tab_title, "old_header_row": header_row, "deleted_rows": 0,
               "rules_deleted": int(tab.get("conditional_rules") or 0), "applied": False}
    requests = []
    if header_row > 1:
        requests.append({"deleteDimension": {
            "range": {"sheetId": gid, "dimension": "ROWS",
                      "startIndex": 0, "endIndex": header_row - 1}}})
        summary["deleted_rows"] = header_row - 1
        header_row = 1
    for _ in range(int(tab.get("conditional_rules") or 0)):
        requests.append({"deleteConditionalFormatRule": {"sheetId": gid, "index": 0}})

    # 수집이 오래 걸리거나 중단되어도 기존 키워드 박스가 지워지지 않게 한다.
    data_format = {"backgroundColor": WHITE, "horizontalAlignment": "CENTER",
                   "verticalAlignment": "MIDDLE", "textFormat": {"bold": False}}
    data_fields = "backgroundColor,horizontalAlignment,verticalAlignment,textFormat.bold"
    if legacy_layout:
        data_format["borders"] = {"top": GRID, "bottom": GRID, "left": GRID, "right": GRID}
        data_fields += ",borders"
    requests.append({"repeatCell": {
        "range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": STD_LAST_ROW,
                  "startColumnIndex": 0, "endColumnIndex": width},
        "cell": {"userEnteredFormat": data_format},
        "fields": f"userEnteredFormat({data_fields})"}})

    aligned = bool(table["dates"]) and table["dates"][0][1] == dates[0]
    header_cells = [{"userEnteredValue": {"stringValue": label}} for label in STANDARD_HEADER]
    if aligned:
        header_cells += [{"userEnteredValue": {"stringValue": date_label(day)}} for day in dates]
        header_cells += [{"userEnteredValue": {}} for _ in range(width - len(header_cells))]
        requests.append({"updateCells": {
            "range": _grid_range(gid, header_row, header_row, 0, max(len(header_cells), 3)),
            "rows": [{"values": header_cells}],
            "fields": "userEnteredValue"}})
    else:
        requests.append({"updateCells": {
            "range": _grid_range(gid, header_row, header_row, 0, 3),
            "rows": [{"values": header_cells}],
            "fields": "userEnteredValue"}})
        LOG.warning("'%s' 탭 날짜 머리글이 %s 부터가 아니라 %s 부터라 날짜 칸은 그대로 둡니다.",
                    tab_title, date_label(dates[0]),
                    date_label(table["dates"][0][1]) if table["dates"] else "-")
    header_format = {"backgroundColor": STD_HEADER_BG, "horizontalAlignment": "CENTER",
                     "verticalAlignment": "MIDDLE", "textFormat": {"bold": True}}
    if legacy_layout:
        header_format["borders"] = {"top": GRID, "bottom": GRID, "left": GRID, "right": GRID}
    requests.append({"repeatCell": {
        "range": _grid_range(gid, header_row, header_row, 0, width),
        "cell": {"userEnteredFormat": header_format},
        "fields": f"userEnteredFormat({data_fields})"}})

    requests.append({"updateSheetProperties": {
        "properties": {"sheetId": gid,
                       "gridProperties": {"frozenRowCount": header_row,
                                          "frozenColumnCount": 3}},
        "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}})
    for column, pixels in STD_WIDTHS:
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": gid, "dimension": "COLUMNS",
                      "startIndex": column, "endIndex": column + 1},
            "properties": {"pixelSize": pixels}, "fields": "pixelSize"}})
    requests.append({"updateDimensionProperties": {
        "range": {"sheetId": gid, "dimension": "COLUMNS",
                  "startIndex": 3, "endIndex": width},
        "properties": {"pixelSize": STD_DATE_WIDTH}, "fields": "pixelSize"}})

    data_row = header_row + 1
    rules = ((f'=REGEXMATCH(TO_TEXT({_col(3)}{data_row}),"^[1-5]위$")', STD_TOP5_BG),
             (f'={_col(3)}{data_row}="미노출"', STD_MISSING_BG))
    for formula, color in rules:
        requests.append({"addConditionalFormatRule": {"rule": {
            "ranges": [_grid_range(gid, data_row, STD_LAST_ROW, 3, width)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA",
                                          "values": [{"userEnteredValue": formula}]},
                            "format": {"backgroundColor": color}}}}})

    summary["requests"] = len(requests)
    if dry_run:
        LOG.info("[DRY RUN] '%s' 디자인 정리: 옛 줄 %d개 삭제, 규칙 %d개 삭제, 요청 %d개",
                 tab_title, summary["deleted_rows"], summary["rules_deleted"], len(requests))
        return summary
    client.batch_update(sheet_id, requests)
    summary["applied"] = True
    LOG.info("'%s' 디자인 정리 완료: 옛 줄 %d개 삭제, 조건부 서식 %d개 교체, 첫 데이터 행 %d",
             tab_title, summary["deleted_rows"], summary["rules_deleted"], data_row)
    return summary


def _validation(sheet_gid: int, start_row: int, end_row: int, col: int, values) -> dict:
    return {"setDataValidation": {
        "range": _grid_range(sheet_gid, start_row, end_row, col, col + 1),
        "rule": {"condition": {"type": "ONE_OF_LIST",
                               "values": [{"userEnteredValue": value} for value in values]},
                 "showCustomUi": True, "strict": False}}}


def apply_layout(client: SheetClient, sheet_id: str, tab_title: str, today, dates,
                 channels, dry_run: bool = False) -> dict:
    """회차 탭을 `1번 구조`로 다시 배치한다. 기존 순위 기록은 아래로 그대로 내려 둔다."""
    meta = client.metadata(sheet_id)
    tab = next((item for item in meta["sheets"] if item["title"] == tab_title), None)
    if tab is None:
        raise RuntimeError(f"'{tab_title}' 탭이 없습니다.")
    values = client.values(sheet_id, f"'{tab_title}'!A1:ZZ60")
    positions = layout_rows(len(channels or []))
    summary = {"tab": tab_title, "sheet_id": sheet_id, "channels": len(channels or []),
               "header_row": positions["header_row"], "data_row": positions["data_row"],
               "dates": f"{dates[0].isoformat()}~{dates[-1].isoformat()}", "applied": False}

    block = find_channel_block(values)
    if block:
        summary["skipped"] = "이미 1번 구조입니다."
        LOG.info("'%s' 탭은 이미 1번 구조입니다.", tab_title)
        return summary

    table = find_table(values, today)
    if table is None:
        raise RuntimeError(f"'{tab_title}' 탭에서 순위 표 머리글을 찾지 못했습니다.")
    plan = plan_shift(table["header_row"], table["dates"], dates, positions)
    summary.update(plan_up=plan["insert_rows"], shift_right=plan["insert_cols"],
                   old_header_row=table["header_row"])

    requests = []
    for _ in range(int(tab.get("conditional_rules") or 0)):
        requests.append({"deleteConditionalFormatRule": {"sheetId": tab["sheet_id"], "index": 0}})
    if plan["insert_cols"]:
        requests.append({"insertDimension": {
            "range": {"sheetId": tab["sheet_id"], "dimension": "COLUMNS",
                      "startIndex": 3, "endIndex": 3 + plan["insert_cols"]},
            "inheritFromBefore": False}})
    if plan["insert_rows"]:
        requests.append({"insertDimension": {
            "range": {"sheetId": tab["sheet_id"], "dimension": "ROWS",
                      "startIndex": 0, "endIndex": plan["insert_rows"]},
            "inheritFromBefore": False}})

    block_rows = block_values(channels, positions)
    requests.append({"updateCells": {
        "range": _grid_range(tab["sheet_id"], 1, positions["rank_title_row"], 0, 5),
        "rows": [{"values": _cells(row)} for row in block_rows],
        "fields": "userEnteredValue"}})

    header_cells = _cells(TABLE_HEADER, width=3)
    for day in plan["leading_dates"]:
        header_cells.append({"userEnteredValue": {"stringValue": date_label(day)}})
    requests.append({"updateCells": {
        "range": _grid_range(tab["sheet_id"], positions["header_row"], positions["header_row"],
                             0, 3 + plan["insert_cols"]),
        "rows": [{"values": header_cells}],
        "fields": "userEnteredValue"}})

    width = max(3 + len(dates), tab.get("columns") or 0)
    requests.extend(format_requests(tab["sheet_id"], positions, width))

    summary["requests"] = len(requests)
    if dry_run:
        LOG.info("[DRY RUN] '%s': %d행 아래로, %d열 오른쪽으로 밀고 블록 %d개를 채웁니다.",
                 tab_title, plan["insert_rows"], plan["insert_cols"], len(channels or []))
        return summary
    client.batch_update(sheet_id, requests)
    summary["applied"] = True
    LOG.info("'%s' 1번 구조 배치 완료: %d행 아래로, %d열 오른쪽으로, 표 머리글 %d행",
             tab_title, plan["insert_rows"], plan["insert_cols"], positions["header_row"])
    return summary


def main(argv=None) -> int:
    """`python -m unified_rank_tracker.layout --client ongyeol` 로 회차 탭을 1번 구조로 배치한다."""
    import argparse
    import json
    from datetime import date as date_type, datetime, timedelta, timezone

    from .cycle import cycle_dates, cycle_end, cycle_start, tab_title as make_title
    from .main import load_config, pick_clients

    parser = argparse.ArgumentParser(description="회차 탭을 1번 구조(상단 채널 목록 + 아래 순위 표)로 배치")
    parser.add_argument("--client", required=True, help="업체 키/이름/시트ID")
    parser.add_argument("--date", default=None, help="기준일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--tab", default=None, help="탭 이름을 직접 지정(기본: 기준일의 회차 탭)")
    parser.add_argument("--backend", default="auto", choices=["auto", "google", "gog"])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    kst = timezone(timedelta(hours=9), "KST")
    day = date_type.fromisoformat(args.date) if args.date else datetime.now(kst).date()
    config = load_config()
    client_config = pick_clients(config, args.client)[0]
    renewal = int(client_config["renewal_day"])
    start = cycle_start(day, renewal)
    dates = cycle_dates(start, cycle_end(start, renewal))
    title = args.tab or make_title(day, renewal)
    channels = client_config.get("channels") or []
    summary = apply_layout(SheetClient(args.backend), client_config["sheet_id"], title, day,
                           dates, channels, dry_run=args.dry_run)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main())

