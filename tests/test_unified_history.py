import unittest
from datetime import date

from unified_rank_tracker.archive import Row
from unified_rank_tracker.history import (
    HISTORY_HEADER,
    HISTORY_TAB,
    ensure_tab,
    post_urls,
    read_history,
    record,
    seen_keys,
)
from unified_rank_tracker.media import parse_target

SHEET = "master"


class FakeSheets:
    """`수집 이력` 탭 읽기/덧붙이기만 흉내 내는 시트."""

    def __init__(self, tabs=(), values=None):
        self.tabs = list(tabs)
        self.cells = values or {}
        self.appended = []
        self.updates = []
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "sheets": [
            {"title": title, "sheet_id": index + 1, "index": index}
            for index, title in enumerate(self.tabs)]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        return [list(row) for row in self.cells.get(a1, [])]

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        for request in requests:
            props = (request.get("addSheet") or {}).get("properties") or {}
            if props.get("title"):
                self.tabs.append(props["title"])
                self.hidden = props.get("hidden")
        return {"replies": [{} for _ in requests]}

    def update_values(self, sheet_id, a1, rows, input_mode="RAW"):
        self.updates.append((a1, rows))
        return {}

    def append_values(self, sheet_id, a1, rows, input_mode="RAW"):
        self.appended.append((a1, rows))
        return {}


class ReadHistoryTest(unittest.TestCase):
    def test_reads_rows_into_client_map(self):
        fake = FakeSheets(tabs=[HISTORY_TAB], values={
            f"'{HISTORY_TAB}'!A2:C50000": [
                ["ongyeol", "https://blog.naver.com/365ongyeol/1", "2026-12-01"],
                ["ongyeol", "https://cafe.naver.com/fncad/2", "2026-12-02"],
                ["riche", "https://blog.naver.com/hanisa_jysang/3", "2026-12-03"],
                ["", "https://blog.naver.com/x/4", "2026-12-03"],
            ]})
        history = read_history(fake, SHEET)
        self.assertEqual(history["ongyeol"],
                         {"https://blog.naver.com/365ongyeol/1": "2026-12-01",
                          "https://cafe.naver.com/fncad/2": "2026-12-02"})
        self.assertEqual(list(history["riche"]), ["https://blog.naver.com/hanisa_jysang/3"])

    def test_missing_tab_is_empty(self):
        self.assertEqual(read_history(FakeSheets(tabs=["블로그/카페 목록"]), SHEET), {})

    def test_seen_keys_from_history(self):
        history = {"ongyeol": {"https://blog.naver.com/365ongyeol/1": "2026-12-01",
                               "https://cafe.naver.com/fncad/2": "2026-12-02",
                               "https://naver.me/abc": "2026-12-02"}}
        self.assertEqual(seen_keys(history, "ongyeol"),
                         {("blog", "365ongyeol", "1"), ("cafe", "fncad", "2")})
        self.assertEqual(seen_keys(history, "riche"), set())


class EnsureTabTest(unittest.TestCase):
    def test_creates_hidden_tab_with_header(self):
        fake = FakeSheets(tabs=["블로그/카페 목록"])
        ensure_tab(fake, SHEET)
        self.assertEqual(fake.tabs[-1], HISTORY_TAB)
        self.assertTrue(fake.hidden)
        self.assertEqual(fake.updates[0][0], f"'{HISTORY_TAB}'!A1:C1")
        self.assertEqual(fake.updates[0][1], [HISTORY_HEADER])

    def test_existing_tab_is_left_alone(self):
        fake = FakeSheets(tabs=[HISTORY_TAB])
        ensure_tab(fake, SHEET)
        self.assertEqual(fake.requests, [])
        self.assertEqual(fake.updates, [])

    def test_dry_run_does_not_create(self):
        fake = FakeSheets(tabs=[])
        self.assertIsNone(ensure_tab(fake, SHEET, dry_run=True))
        self.assertEqual(fake.requests, [])


class RecordTest(unittest.TestCase):
    def test_only_new_urls_are_appended(self):
        fake = FakeSheets(tabs=[HISTORY_TAB], values={
            f"'{HISTORY_TAB}'!A2:C50000": [
                ["ongyeol", "https://blog.naver.com/365ongyeol/1", "2026-12-01"]]})
        added = record(fake, SHEET, "ongyeol",
                       ["https://blog.naver.com/365ongyeol/1",
                        "https://blog.naver.com/365ongyeol/2",
                        "https://blog.naver.com/365ongyeol/2"],
                       date(2026, 12, 10))
        self.assertEqual(added, 1)
        self.assertEqual(fake.appended[0][1],
                         [["ongyeol", "https://blog.naver.com/365ongyeol/2", "2026-12-10"]])

    def test_nothing_new_writes_nothing(self):
        fake = FakeSheets(tabs=[HISTORY_TAB], values={
            f"'{HISTORY_TAB}'!A2:C50000": [
                ["ongyeol", "https://blog.naver.com/365ongyeol/1", "2026-12-01"]]})
        self.assertEqual(record(fake, SHEET, "ongyeol",
                                ["https://blog.naver.com/365ongyeol/1"], date(2026, 12, 10)), 0)
        self.assertEqual(fake.appended, [])

    def test_missing_tab_is_created_before_appending(self):
        fake = FakeSheets(tabs=[])
        added = record(fake, SHEET, "ongyeol",
                       ["https://blog.naver.com/365ongyeol/1"], date(2026, 12, 10))
        self.assertEqual(added, 1)
        self.assertIn(HISTORY_TAB, fake.tabs)
        self.assertEqual(fake.appended[0][1],
                         [["ongyeol", "https://blog.naver.com/365ongyeol/1", "2026-12-10"]])

    def test_dry_run_writes_nothing(self):
        fake = FakeSheets(tabs=[HISTORY_TAB])
        self.assertEqual(record(fake, SHEET, "ongyeol",
                                ["https://blog.naver.com/365ongyeol/1"], date(2026, 12, 10),
                                dry_run=True), 0)
        self.assertEqual(fake.appended, [])
        self.assertEqual(fake.requests, [])


class PostUrlsTest(unittest.TestCase):
    def test_uses_normalized_target_url(self):
        rows = [Row("망포치과", date(2026, 12, 2), "카페 / 죽본맘",
                    "https://cafe.naver.com/fncad/1", target=parse_target(
                        "https://cafe.naver.com/fncad/1")),
                Row("망포치과", date(2026, 12, 2), "카페 / 죽본맘",
                    "https://naver.me/xyz")]
        self.assertEqual(post_urls(rows),
                         ["https://cafe.naver.com/fncad/1", "https://naver.me/xyz"])


if __name__ == "__main__":
    unittest.main()
