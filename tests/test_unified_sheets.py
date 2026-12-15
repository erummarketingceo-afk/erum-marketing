import unittest
from datetime import date

from unified_rank_tracker.archive import Row
from unified_rank_tracker.cycle import cycle_dates, date_serial
from unified_rank_tracker.layout import layout_rows
from unified_rank_tracker.media import parse_target
from unified_rank_tracker.sheets import (
    archive_tab,
    border_requests,
    ensure_cycle_tab,
    find_channel_block,
    find_table,
    keyword_group_ranges,
    write_rows,
)

DATES = ["12/01", "12/02", "12/03", "12/04"]


def simple_tab(data=()):
    rows = [["■ 사용법: 크루는 핵심 키워드와 글 링크만 적어 주세요."],
            ["핵심 키워드", "발행일", "매체 / 링크"] + DATES]
    for item in data:
        rows.append(item)
    return rows


def block_tab(channels, data=()):
    rows = [["📋 글 발행 블로그/카페 목록"],
            ["채널 구분", "블로그 ID / 카페 카테고리", "운영 방식", "매체 구분", "화자/브랜드 키워드"]]
    for channel in channels:
        rows.append(channel)
    rows += [[], [], ["📊 키워드별 통합검색 순위"],
             ["핵심 키워드", "발행일", "매체 / 링크"] + DATES]
    for item in data:
        rows.append(item)
    return rows


class FakeSheets:
    def __init__(self, cells=None):
        self.tabs = [
            {"title": "12~1월", "sheet_id": 11, "index": 0},
            {"title": "모든 글 발행 시트", "sheet_id": 22, "index": 1},
        ]
        self.cells = cells or {}
        self.links = {}
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(t) for t in self.tabs]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        if a1 in self.cells:
            return self.cells[a1]
        raise AssertionError(f"예상하지 못한 읽기: {a1}")

    def hyperlinks(self, sheet_id, a1):
        return self.links.get(a1, {})

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        for request in requests:
            dup = request.get("duplicateSheet")
            if dup:
                source = next(t for t in self.tabs if t["sheet_id"] == dup["sourceSheetId"])
                new = {"title": dup["newSheetName"], "sheet_id": 33, "index": dup["insertSheetIndex"],
                       "columns": source.get("columns")}
                self.tabs.insert(dup["insertSheetIndex"], new)
                for idx, tab in enumerate(self.tabs):
                    tab["index"] = idx
                self.cells[f"'{new['title']}'!A1:ZZ60"] = [
                    list(item) for item in self.cells[f"'{source['title']}'!A1:ZZ60"]]
        return {"replies": [{} for _ in requests]}


class FindTableTest(unittest.TestCase):
    def test_header_at_row_two(self):
        table = find_table(simple_tab(), date(2026, 12, 9))
        self.assertEqual(table["header_row"], 2)
        self.assertEqual([col for col, _ in table["dates"]], [4, 5, 6, 7])
        self.assertEqual(table["last_col"], 7)

    def test_header_below_channel_block(self):
        channels = [["블로그", "365ongyeol", "전용", "실명 블로그", "365온결"],
                    ["카페", "fncad(죽본맘)", "공용", "", ""],
                    ["카페", "cjyeonsu", "공용", "", ""]]
        rows = block_tab(channels,
                         [["망포 임폴란트", "12/03", "카페 / fncad(죽본맘)", "", "", "", ""]])
        table = find_table(rows, date(2026, 12, 9))
        self.assertEqual(table["header_row"], layout_rows(len(channels))["header_row"])
        self.assertEqual(table["dates"][0][0], 4)

    def test_missing_table_returns_none(self):
        self.assertIsNone(find_table([["안내"]], date(2026, 12, 9)))


class ChannelBlockTest(unittest.TestCase):
    def test_block_is_read_below_title(self):
        rows = block_tab([["블로그", "365ongyeol", "전용", "실명 블로그", "365온결, 온결치과"],
                          ["블로그", "drfenfox", "공용", "익명 블로그", ""],
                          ["카페", "fncad(죽본맘)", "공용", "", ""]])
        table = find_table(rows, date(2026, 12, 9))
        block = find_channel_block(rows, table["header_row"])
        self.assertEqual(block["header_row"], 2)
        self.assertEqual(len(block["channels"]), 3)
        self.assertEqual(block["channels"][2]["id"], "fncad(죽본맘)")
        self.assertEqual(block["channels"][0]["media"], "실명 블로그")

    def test_no_block_returns_none(self):
        self.assertIsNone(find_channel_block(simple_tab(), 2))


class EnsureTabTest(unittest.TestCase):
    def test_existing_tab_is_reused(self):
        fake = FakeSheets({"'12~1월'!A1:ZZ60": simple_tab()})
        result = ensure_cycle_tab(fake, "s", "12~1월", [], dry_run=False)
        self.assertFalse(result["created"])
        self.assertEqual(fake.requests, [])

    def test_new_cycle_tab_duplicates_previous_and_sets_dates_below_block(self):
        rows = block_tab([["블로그", "365ongyeol", "전용", "실명 블로그", ""],
                          ["카페", "fncad(죽본맘)", "공용", "", ""],
                          ["카페", "cjyeonsu", "공용", "", ""]])
        fake = FakeSheets({"'12~1월'!A1:ZZ60": rows})
        dates = cycle_dates(date(2026, 11, 10), date(2026, 12, 9))
        result = ensure_cycle_tab(fake, "s", "11~12월", dates, dry_run=False)
        self.assertTrue(result["created"])
        duplicate = fake.requests[0]["duplicateSheet"]
        self.assertEqual(duplicate["sourceSheetId"], 11)
        self.assertEqual(duplicate["insertSheetIndex"], 0)

        header_request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        # 블록 아래 표 머리글에 날짜를 쓴다.
        self.assertEqual(header_request["range"]["startRowIndex"],
                         layout_rows(3)["header_row"] - 1)
        values = [cell["userEnteredValue"].get("numberValue")
                  for cell in header_request["rows"][0]["values"]]
        self.assertEqual(values[0], date_serial(date(2026, 11, 10)))
        self.assertEqual(len(values), 30)


class WriteRowsTest(unittest.TestCase):
    def test_row_payload_has_date_link_and_ranks_at_given_row(self):
        fake = FakeSheets()
        dates = [date(2026, 12, 1), date(2026, 12, 2)]
        rows = [Row("망포 임폴란트", date(2026, 12, 1), "실명 블로그 / 365ongyeol",
                    "https://blog.naver.com/365ongyeol/1", {date(2026, 12, 2): "3위"},
                    target=parse_target("https://blog.naver.com/365ongyeol/1"))]
        write_rows(fake, "s", 11, dates, rows, blank_rows=3, start_row=10)
        request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        self.assertEqual(request["range"]["startRowIndex"], 9)
        self.assertEqual(request["range"]["endRowIndex"], 12)
        first = request["rows"][0]["values"]
        self.assertEqual(first[0]["userEnteredValue"]["stringValue"], "망포 임폴란트")
        self.assertEqual(first[1]["userEnteredValue"]["stringValue"], "12/01")
        self.assertEqual(first[2]["textFormatRuns"][0]["format"]["link"]["uri"],
                         "https://blog.naver.com/365ongyeol/1")
        self.assertEqual(first[2]["userEnteredValue"]["stringValue"],
                         "실명 블로그 / 365ongyeol")
        self.assertEqual(first[3]["userEnteredValue"], {})
        self.assertEqual(first[4]["userEnteredValue"]["stringValue"], "3위")
        # 남는 행은 비운다.
        self.assertEqual(request["rows"][2]["values"][0]["userEnteredValue"], {})
        self.assertTrue(any("repeatCell" in r for r in fake.requests))

    def test_rows_without_link_have_no_link_run(self):
        fake = FakeSheets()
        rows = [Row("오산치과", date(2026, 12, 1), "카페 / fncad(죽본맘)", "", {})]
        write_rows(fake, "s", 11, [date(2026, 12, 1)], rows, start_row=10)
        request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        cell = request["rows"][0]["values"][2]
        self.assertNotIn("textFormatRuns", cell)

    def test_keyword_groups_get_black_outer_border(self):
        fake = FakeSheets()
        rows = [Row("망포치과", date(2026, 12, 1), "카페 / fncad", "", {}),
                Row("망포치과", date(2026, 12, 2), "카페 / fncad", "", {}),
                Row("수원치과", date(2026, 12, 3), "카페 / fncad", "", {})]
        write_rows(fake, "s", 11, [date(2026, 12, 1)], rows, blank_rows=4, start_row=10,
                   last_col=34)
        merges = [r for r in fake.requests if "mergeCells" in r]
        self.assertEqual(len(merges), 1)
        self.assertLess(fake.requests.index(merges[0]),
                        next(i for i, r in enumerate(fake.requests) if "updateBorders" in r))
        borders = [r["updateBorders"] for r in fake.requests if "updateBorders" in r]
        self.assertEqual([(item["range"]["startRowIndex"], item["range"]["endRowIndex"])
                          for item in borders], [(9, 11), (11, 12)])
        for item in borders:
            self.assertNotIn("innerHorizontal", item)
            self.assertNotIn("innerVertical", item)
            for edge in ("top", "bottom", "left", "right"):
                self.assertEqual(item[edge]["style"], "SOLID")
                self.assertEqual(item[edge]["colorStyle"]["rgbColor"],
                                 {"red": 0.0, "green": 0.0, "blue": 0.0})
            self.assertEqual(item["range"]["startColumnIndex"], 0)
            self.assertEqual(item["range"]["endColumnIndex"], 34)

    def test_old_post_keeps_its_publish_year(self):
        fake = FakeSheets()
        rows = [Row("수내여드름한의원", date(2025, 7, 6), "블로그", "", {})]
        write_rows(fake, "s", 11, [date(2026, 12, 1)], rows)
        cells = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        self.assertEqual(cells["rows"][0]["values"][1]["userEnteredValue"],
                         {"stringValue": "2025-07-06"})


class KeywordBorderTest(unittest.TestCase):
    def rows(self):
        return [Row("망포치과", date(2026, 12, 1), "카페 / fncad", "", {}),
                Row("망포치과", date(2026, 12, 2), "카페 / fncad", "", {}),
                Row("수원치과", date(2026, 12, 3), "카페 / fncad", "", {})]

    def test_groups_follow_keyword_boundaries(self):
        self.assertEqual(keyword_group_ranges(self.rows(), start_row=10), [(10, 11), (12, 12)])

    def test_old_borders_are_reset_before_drawing(self):
        requests = border_requests(11, self.rows(), 10, 8, 4)
        self.assertIn("repeatCell", requests[0])
        reset = requests[0]["repeatCell"]
        self.assertEqual(reset["fields"], "userEnteredFormat.borders")
        self.assertEqual(reset["cell"]["userEnteredFormat"]["borders"]["top"]["style"], "SOLID")
        self.assertEqual(reset["cell"]["userEnteredFormat"]["borders"]["top"]["color"],
                         {"red": 0.8, "green": 0.82, "blue": 0.85})
        self.assertEqual(len(requests), 3)

    def test_empty_rows_still_reset_borders(self):
        requests = border_requests(11, [], 10, 8, 3)
        self.assertEqual(len(requests), 1)
        self.assertIn("repeatCell", requests[0])


class GridColumnsTest(unittest.TestCase):
    """회차가 하루 더 길어 복제한 탭의 열이 모자랄 때 열을 늘리는지(2026-12-15 에시르 사고)."""

    class NarrowSheets(FakeSheets):
        def __init__(self, cells=None, columns=33):
            super().__init__(cells)
            for tab in self.tabs:
                tab["columns"] = columns

        def batch_update(self, sheet_id, requests):
            for request in requests:
                append = request.get("appendDimension")
                if append and append["dimension"] == "COLUMNS":
                    tab = next(t for t in self.tabs if t["sheet_id"] == append["sheetId"])
                    tab["columns"] += append["length"]
            return super().batch_update(sheet_id, requests)

    def test_narrow_existing_tab_gets_columns_appended(self):
        fake = self.NarrowSheets({"'12~1월'!A1:ZZ60": simple_tab()})
        dates = cycle_dates(date(2026, 12, 15), date(2027, 1, 14))
        self.assertEqual(len(dates), 31)
        ensure_cycle_tab(fake, "s", "12~1월", dates)
        appended = [r["appendDimension"] for r in fake.requests if "appendDimension" in r]
        self.assertEqual(appended, [{"sheetId": 11, "dimension": "COLUMNS", "length": 1}])

    def test_duplicated_tab_gets_columns_before_header_write(self):
        rows = simple_tab()
        fake = self.NarrowSheets({"'12~1월'!A1:ZZ60": rows})
        dates = cycle_dates(date(2026, 12, 15), date(2027, 1, 14))
        ensure_cycle_tab(fake, "s", "1~2월", dates)
        appended = [r["appendDimension"] for r in fake.requests if "appendDimension" in r]
        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0]["length"], 1)
        header = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        self.assertEqual(header["range"]["endColumnIndex"], 3 + 31)

    def test_wide_tab_is_left_alone(self):
        fake = self.NarrowSheets({"'12~1월'!A1:ZZ60": simple_tab()}, columns=40)
        dates = cycle_dates(date(2026, 12, 15), date(2027, 1, 14))
        ensure_cycle_tab(fake, "s", "12~1월", dates)
        self.assertFalse([r for r in fake.requests if "appendDimension" in r])


class ArchiveTabTest(unittest.TestCase):
    def test_archive_tab_lookup(self):
        meta = {"sheets": [{"title": "12월"}, {"title": "모든 글 발행 시트"}]}
        self.assertEqual(archive_tab(meta)["title"], "모든 글 발행 시트")
        self.assertIsNone(archive_tab({"sheets": [{"title": "12월"}]}))


if __name__ == "__main__":
    unittest.main()

