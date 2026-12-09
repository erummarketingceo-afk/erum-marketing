import unittest
from datetime import date

from unified_rank_tracker.archive import Row
from unified_rank_tracker.cycle import date_serial
from unified_rank_tracker.media import parse_target
from unified_rank_tracker.sheets import ensure_cycle_tab, write_rows

HEADER = ["키워드", "발행일", "링크(URL)"] + [f"12/{d:02d}" for d in range(5, 32)] + \
         [f"01/{d:02d}" for d in range(1, 5)]


class FakeSheets:
    def __init__(self):
        self.tabs = [
            {"title": "12~1월", "sheet_id": 11, "index": 0},
            {"title": "모든 글 발행 시트", "sheet_id": 22, "index": 1},
        ]
        self.cells = {"'12~1월'!2:2": [HEADER]}
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(t) for t in self.tabs]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        if a1 in self.cells:
            return self.cells[a1]
        raise AssertionError(f"예상하지 못한 읽기: {a1}")

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        for request in requests:
            dup = request.get("duplicateSheet")
            if dup:
                source = next(t for t in self.tabs if t["sheet_id"] == dup["sourceSheetId"])
                new = {"title": dup["newSheetName"], "sheet_id": 33, "index": dup["insertSheetIndex"]}
                self.tabs.insert(dup["insertSheetIndex"], new)
                for idx, tab in enumerate(self.tabs):
                    tab["index"] = idx
                self.cells[f"'{new['title']}'!2:2"] = [list(self.cells[f"'{source['title']}'!2:2"][0])]
        return {"replies": [{} for _ in requests]}


class EnsureTabTest(unittest.TestCase):
    def test_existing_tab_is_reused(self):
        fake = FakeSheets()
        result = ensure_cycle_tab(fake, "s", "12~1월", [], dry_run=False)
        self.assertFalse(result["created"])
        self.assertEqual(fake.requests, [])

    def test_new_cycle_tab_duplicates_previous_and_sets_dates(self):
        fake = FakeSheets()
        dates = [date(2026, 11, 10)] * 0  # placeholder
        from unified_rank_tracker.cycle import cycle_dates
        dates = cycle_dates(date(2026, 11, 10), date(2026, 12, 9))
        result = ensure_cycle_tab(fake, "s", "11~12월", dates, dry_run=False)
        self.assertTrue(result["created"])
        self.assertEqual(result["tab"]["title"], "11~12월")
        duplicate = fake.requests[0]["duplicateSheet"]
        self.assertEqual(duplicate["sourceSheetId"], 11)
        self.assertEqual(duplicate["newSheetName"], "11~12월")
        # 새 회차는 기존 회차보다 앞선 날짜이므로 첫 탭 자리에 들어간다.
        self.assertEqual(duplicate["insertSheetIndex"], 0)

        header_request = fake.requests[1]["updateCells"]
        values = [cell["userEnteredValue"].get("numberValue") for cell in header_request["rows"][0]["values"]]
        self.assertEqual(values[0], date_serial(date(2026, 11, 10)))
        self.assertEqual(len(values), 30)


class WriteRowsTest(unittest.TestCase):
    def test_row_payload_has_date_serial_link_and_ranks(self):
        fake = FakeSheets()
        dates = [date(2026, 12, 5), date(2026, 12, 6)]
        rows = [Row("망포 임폴란트", date(2026, 12, 5), "실명블로그 / 365ongyeol",
                    "https://blog.naver.com/365ongyeol/1", {date(2026, 12, 6): "3위"},
                    target=parse_target("https://blog.naver.com/365ongyeol/1"))]
        write_rows(fake, "s", 11, dates, rows, blank_rows=3)
        request = fake.requests[0]["updateCells"]
        self.assertEqual(request["range"]["endRowIndex"], 5)
        first = request["rows"][0]["values"]
        self.assertEqual(first[0]["userEnteredValue"]["stringValue"], "망포 임폴란트")
        self.assertEqual(first[1]["userEnteredValue"]["numberValue"], date_serial(date(2026, 12, 5)))
        self.assertEqual(first[2]["textFormatRuns"][0]["format"]["link"]["uri"],
                         "https://blog.naver.com/365ongyeol/1")
        self.assertEqual(first[2]["userEnteredValue"]["stringValue"], "실명블로그 / 365ongyeol")
        self.assertEqual(first[3]["userEnteredValue"], {})
        self.assertEqual(first[4]["userEnteredValue"]["stringValue"], "3위")
        # 남는 행은 비운다.
        self.assertEqual(request["rows"][2]["values"][0]["userEnteredValue"], {})
        # 가운데 정렬 요청이 함께 나간다.
        self.assertIn("repeatCell", fake.requests[1])


if __name__ == "__main__":
    unittest.main()
