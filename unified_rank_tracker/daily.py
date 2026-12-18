"""일일 증분 기록. 조회 중 편집될 수 있는 기존 순위 표를 통째로 다시 쓰지 않는다."""

from collections import defaultdict
from itertools import groupby
import logging
import re

from .archive import is_branding, norm_keyword
from .cycle import date_label
from .media import parse_target
from .sheets import SheetsError, border_requests, col_letter, find_table

LOG = logging.getLogger(__name__)


def missing(value):
    return str(value or "").strip() in ("", "오류")


def _put(gid, row, col, values, fields="userEnteredValue"):
    return {"updateCells": {
        "start": {"sheetId": gid, "rowIndex": row, "columnIndex": col},
        "rows": [{"values": values}], "fields": fields}}


def _text(value):
    return {"userEnteredValue": {"stringValue": value}}


def clear_branding(gid, table, live):
    """A열 병합의 하위 행도 검사한다. 날짜 열의 순위·미노출·오류만 지운다."""
    marked = False
    first = table["header_row"]
    for index, cells in enumerate(live[first:], first):
        if not any(cells):
            marked = False
            continue
        if cells[0]:
            marked = is_branding(str(cells[0]))
        if marked:
            for col, _ in table["dates"]:
                value = str(cells[col - 1]).strip() if col <= len(cells) else ""
                if re.fullmatch(r"\d+\s*위|미노출|오류", value):
                    yield _put(gid, index, col - 1, [{}])


def _merge(gid, begin, end):
    return {"sheetId": gid, "startRowIndex": begin, "endRowIndex": end,
            "startColumnIndex": 0, "endColumnIndex": 1}


def _insert(gid, at, new_rows, day, col):
    yield {"insertDimension": {
        "range": {"sheetId": gid, "dimension": "ROWS", "startIndex": at,
                  "endIndex": at + len(new_rows)}, "inheritFromBefore": at > 1}}
    for offset, row in enumerate(new_rows, at):
        media = _text(row.media)
        media["textFormatRuns"] = [{"startIndex": 0, "format": {"link": {"uri": row.url}}}]
        yield _put(gid, offset, 0, [_text(row.keyword), _text(date_label(row.date)), media],
                   "userEnteredValue,textFormatRuns")
        if not is_branding(row.keyword) and row.ranks.get(day):
            yield _put(gid, offset, col, [_text(row.ranks[day])])


def incremental_requests(gid, day, table, live, links, rows, aliases):
    """기존 글은 키워드와 글 번호로 연결한다. 새 행은 해당 묶음 아래에 역순으로 삽입한다."""
    col, = [i - 1 for i, d in table["dates"] if d == day]
    start = table["header_row"]
    requests = list(clear_branding(gid, table, live))
    wanted = {}
    for row in rows:
        if not (row.target and row.target.post and row.url):
            continue
        canonical = aliases.get(norm_keyword(row.keyword), row.keyword)
        key = (norm_keyword(canonical), row.target.key)
        # 동일 링크의 중복 행은 한 번 조회해 빈칸에만 같은 값을 반영한다.
        if key not in wanted or not missing(row.ranks.get(day)):
            wanted[key] = row

    groups = {}
    existing = set()
    keyword = ""
    for i, cells in enumerate(live[start:], start):
        if not any(cells):
            keyword = ""
            continue
        if cells[0]:
            keyword = str(cells[0]).strip()
        if not keyword:
            raise SheetsError(f"순위 표가 아닌 데이터 확인 필요: {i + 1}행")
        canonical = aliases.get(norm_keyword(keyword), keyword)
        norm = norm_keyword(canonical)
        if norm not in groups or groups[norm][1] != i:
            groups[norm] = [i, i + 1]
        else:
            groups[norm][1] += 1
        target = parse_target(links.get(i + 1, ""))
        if not target.post or len(cells) < 3:
            LOG.warning("C%d 발행 링크가 없어 해당 행만 건너뜁니다.", i + 1)
            continue
        key = norm, target.key
        existing.add(key)
        row = wanted.get(key)
        if not row:
            continue
        if (cells[0] and norm_keyword(keyword) != norm and row.keyword == canonical
                and not is_branding(keyword) and not is_branding(canonical)):
            requests.append(_put(gid, i, 0, [_text(canonical)]))
        if not cells[1] and row.date:
            requests.append(_put(gid, i, 1, [_text(date_label(row.date))]))
        current = cells[col] if len(cells) > col else ""
        result = row.ranks.get(day)
        if (not is_branding(keyword) and not is_branding(canonical)
                and missing(current) and result and current != result):
            requests.append(_put(gid, i, col, [_text(result)]))

    additions = defaultdict(list)
    for key, row in wanted.items():
        if key not in existing and row.date and row.date <= day:
            additions[key[0]].append(row)
    # 표 끝의 새 키워드부터 넣어야 기존 그룹의 삽입 위치가 바뀌지 않는다.
    tail = [row for key, items in additions.items() if key not in groups for row in items]
    width = table["last_col"]
    if tail:
        at = len(live)
        requests.extend(_insert(gid, at, tail, day, col))
        requests.extend(border_requests(gid, tail, at + 1, width, len(tail)))
        for _, block in groupby(tail, key=lambda row: row.keyword):
            size = len(list(block))
            if size > 1:
                requests.append({"mergeCells": {"range": _merge(gid, at, at + size),
                                                 "mergeType": "MERGE_ALL"}})
            at += size
    for key, (begin, end) in sorted(groups.items(), key=lambda item: -item[1][1]):
        extra = additions.get(key)
        if not extra:
            continue
        if end - begin > 1:
            requests.append({"unmergeCells": {"range": _merge(gid, begin, end)}})
        requests.extend(_insert(gid, end, extra, day, col))
        # 첫 행의 키워드만 유지한다. 순위 열은 병합하지 않는다.
        size = end - begin + len(extra)
        requests.append({"mergeCells": {"range": _merge(gid, begin, begin + size),
                                         "mergeType": "MERGE_ALL"}})
        requests.extend(border_requests(gid, [extra[0]] * size, begin + 1, width, size))
    return requests


def write_incremental(client, sheet_id, tab, day, original, links, rows, aliases, dry_run):
    table = find_table(original, day)
    if not table or sum(d == day for _, d in table["dates"]) != 1:
        raise SheetsError(f"기준일 열이 없거나 중복되었습니다: {day}")
    title = tab["title"]
    last = col_letter(table["last_col"])
    header = table["header_row"]
    client.clear_cache()
    # FORMULA 옵션으로 화면에 빈칸이나 오류로 보이는 수식도 보호한다.
    live = client.values(sheet_id, f"'{title}'!A1:{last}1000", render="FORMULA")
    now_links = client.hyperlinks(sheet_id, f"'{title}'!C{header + 1}:C1000")
    def structure(values):
        return find_table(values, day), [r[:3] for r in values[header:]]

    if structure(live) != structure(original):
        # 날짜 셀이 텍스트가 아닌 경우 FORMULA 응답은 일련번호다.
        # A~C와 머리글은 표시값으로 비교하되 순위 열 수식은 원문을 유지한다.
        formatted = client.values(sheet_id, f"'{title}'!A1:{last}1000")
        if len(formatted) != len(live) or structure(formatted) != structure(original):
            raise SheetsError("수집 중 날짜 또는 행이 바뀌었습니다. 다시 읽어 실행하세요.")
    if links != now_links:
        raise SheetsError("수집 중 날짜, 행 또는 링크가 바뀌었습니다. 다시 읽어 실행하세요.")
    requests = incremental_requests(tab["sheet_id"], day, table, live, now_links, rows, aliases)
    LOG.info("%s '%s' 기존 순위 보호, 증분 요청 %d건", "[DRY RUN]" if dry_run else "",
             title, len(requests))
    if requests and not dry_run:
        # 연결이 끊긴 쓰기는 적용되었을 수도 있다. 원래 행 번호로 같은 삽입을 재시도하지 않는다.
        # 다음 실행은 시트를 다시 읽고 저장된 검색 카드만으로 미완료 행을 복원한다.
        client.batch_update(sheet_id, requests, retry=False)
