import argparse
import unittest
from datetime import date
from unittest import mock

from unified_rank_tracker import main as tracker_main
from unified_rank_tracker.cycle import cycle_dates, date_serial


def month_header():
    days = cycle_dates(date(2026, 12, 1), date(2026, 12, 31))
    return ["키워드", "발행일", "링크(URL)"] + [f"{d.month:02d}/{d.day:02d}" for d in days]


class FakeSheets:
    def __init__(self):
        self.dates = cycle_dates(date(2026, 12, 1), date(2026, 12, 31))
        self.tabs = [
            {"title": "12월", "sheet_id": 10, "index": 0},
            {"title": "모든 글 발행 시트", "sheet_id": 20, "index": 1},
        ]
        self.cells = {
            "'12월'!2:2": [month_header()],
            "'12월'!A3:AH1000": [
                ["울산 리프팅", "11/29", "실명블로그 / ulsanaechir"] + [""] * 31,
            ],
            "'모든 글 발행 시트'!A3:C1000": [
                ["12/03", "망포 임폴란트", "https://blog.naver.com/365ongyeol/1"],
                ["12/04", "망포임폴란트", "https://cafe.naver.com/cjyeonsu/2"],
                ["12/05", "수원임플란트", "https://blog.naver.com/drfenfox/3"],
                ["11/20", "지난달 글", "https://blog.naver.com/365ongyeol/4"],
            ],
        }
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(t) for t in self.tabs]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        if a1 in self.cells:
            return self.cells[a1]
        raise AssertionError(f"예상하지 못한 읽기: {a1}")

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        return {"replies": [{} for _ in requests]}


def args(**overrides):
    base = dict(dry_run=False, skip_collect=False, limit=None,
                delay_min=0.0, delay_max=0.0)
    base.update(overrides)
    return argparse.Namespace(**base)


class FlowTest(unittest.TestCase):
    def test_archive_sort_and_rank_write(self):
        config = {
            "clients": [{"key": "ongyeol", "name": "365온결치과", "sheet_id": "s", "renewal_day": 1}],
            "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
            "cafe_names": {"cjyeonsu": "충주시닷컴"},
        }
        fake = FakeSheets()
        ranks = {}

        def fake_ranks(keyword, targets):
            ranks[keyword] = len(targets)
            return {key: 2 for key in targets}

        with mock.patch.object(tracker_main, "ranks_for_keyword", side_effect=fake_ranks):
            summary = tracker_main.run_client(config["clients"][0], config, date(2026, 12, 9),
                                              fake, args())

        self.assertEqual(summary["rows"], 3)
        self.assertEqual(ranks, {"망포 임폴란트": 2, "수원임플란트": 1})
        request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        rows = request["rows"]
        # 그룹 정렬: '망포 임폴란트' 두 건이 먼저(대표 표기는 첫 등장), 그다음 '수원임플란트'
        self.assertEqual([r["values"][0]["userEnteredValue"].get("stringValue") for r in rows[:3]],
                         ["망포 임폴란트", "망포 임폴란트", "수원임플란트"])
        self.assertEqual(rows[0]["values"][1]["userEnteredValue"]["numberValue"],
                         date_serial(date(2026, 12, 3)))
        self.assertEqual(rows[2]["values"][2]["userEnteredValue"]["stringValue"], "익명블로그 / drfenfox")
        # 12/09는 D열(인덱스 3) + 8 = 11번째 칸
        self.assertEqual(rows[0]["values"][11]["userEnteredValue"]["stringValue"], "2위")
        self.assertEqual(rows[2]["values"][11]["userEnteredValue"]["stringValue"], "2위")
        # 회차 밖 글은 넣지 않는다.
        self.assertEqual(len(rows), 3)
        # 예시 행(옛 3행)은 새 내용으로 덮인다.
        self.assertEqual(rows[0]["values"][0]["userEnteredValue"]["stringValue"], "망포 임폴란트")

    def test_empty_archive_clears_rows_without_error(self):
        config = {
            "clients": [{"key": "riche", "name": "리체안한의원", "sheet_id": "s", "renewal_day": 1}],
            "blog_types": {},
            "cafe_names": {},
        }
        fake = FakeSheets()
        fake.cells["'모든 글 발행 시트'!A3:C1000"] = []
        fake.cells["'12월'!A3:AH1000"] = [["울산 리프팅", "11/29", "실명블로그 / ulsanaechir"] + [""] * 31]
        with mock.patch.object(tracker_main, "ranks_for_keyword", side_effect=AssertionError("조회하면 안 됨")):
            summary = tracker_main.run_client(config["clients"][0], config, date(2026, 12, 9),
                                              fake, args())
        self.assertEqual(summary["rows"], 0)
        request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        self.assertEqual(request["rows"][0]["values"][0]["userEnteredValue"], {})

    def test_blocked_keyword_marks_error_and_continues(self):
        from unified_rank_tracker.collector import BlockedError

        config = {
            "clients": [{"key": "ongyeol", "name": "365온결치과", "sheet_id": "s", "renewal_day": 1}],
            "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
            "cafe_names": {},
        }
        fake = FakeSheets()
        calls = []

        def flaky(keyword, targets):
            calls.append(keyword)
            if len(calls) == 1:
                raise BlockedError("차단")
            return {}

        with mock.patch.object(tracker_main, "ranks_for_keyword", side_effect=flaky):
            summary = tracker_main.run_client(config["clients"][0], config, date(2026, 12, 9),
                                              fake, args())
        self.assertEqual(summary["오류"], 2)
        self.assertEqual(summary["미노출"], 1)
        request = next(r["updateCells"] for r in fake.requests if "updateCells" in r)
        self.assertEqual(request["rows"][0]["values"][11]["userEnteredValue"]["stringValue"], "오류")
        self.assertEqual(request["rows"][2]["values"][11]["userEnteredValue"]["stringValue"], "미노출")


if __name__ == "__main__":
    unittest.main()
