import argparse
import unittest
from datetime import date
from unittest import mock

from unified_rank_tracker import main as tracker_main
from unified_rank_tracker.cycle import cycle_dates
from unified_rank_tracker.layout import layout_rows
from unified_rank_tracker.media import parse_target

CHANNELS = [
    ["블로그", "365ongyeol", "전용", "실명 블로그", "365온결, 온결치과"],
    ["블로그", "drfenfox", "전용", "익명 블로그", "꼼꼼한 배원장, 화자 없음"],
    ["블로그", "daptimex12", "공용", "익명 블로그", ""],
    ["카페", "fncad(죽본맘)", "공용", "", ""],
    ["카페", "cjyeonsu(충주시닷컴)", "공용", "", ""],
]
DATALABELS = [f"{day.month:02d}/{day.day:02d}"
              for day in cycle_dates(date(2026, 12, 1), date(2026, 12, 31))]
COLUMNS = 3 + len(DATALABELS)
HEADER_ROW = layout_rows(len(CHANNELS))["header_row"]
DATA_ROW = HEADER_ROW + 1


def tab_row(keyword, when, media, ranks=None):
    row = [keyword, when, media] + [""] * len(DATALABELS)
    for label, value in (ranks or {}).items():
        row[3 + DATALABELS.index(label)] = value
    return row


def tab_values(data):
    rows = [["📋 글 발행 블로그/카페 목록"],
            ["채널 구분", "블로그 ID / 카페 카테고리", "운영 방식", "매체 구분", "화자/브랜드 키워드"]]
    rows += CHANNELS + [[], [], ["📊 키워드별 통합검색 순위"],
                        ["핵심 키워드", "발행일", "매체 / 링크"] + DATALABELS]
    return rows + list(data)


class FakeSheets:
    def __init__(self, data, archive=None, links=None, with_archive=True):
        self.tabs = [{"title": "12월", "sheet_id": 10, "index": 0}]
        if with_archive:
            self.tabs.append({"title": "모든 글 발행 시트", "sheet_id": 20, "index": 1})
        self.cells = {"'12월'!A1:ZZ1000": tab_values(data), "'12월'!A1:ZZ60": tab_values(data)}
        self.cells["'모든 글 발행 시트'!A3:D1000"] = archive or []
        self.links = {f"'12월'!C{DATA_ROW}:C1000": links or {}}
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(t) for t in self.tabs]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        if a1 in self.cells:
            return [list(row) for row in self.cells[a1]]
        raise AssertionError(f"예상하지 못한 읽기: {a1}")

    def hyperlinks(self, sheet_id, a1):
        return self.links.get(a1, {})

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        return {"replies": [{} for _ in requests]}

    def written(self):
        # 디자인 정리도 updateCells 를 쓰므로 마지막 것(순위 표 쓰기)을 본다.
        request = [r["updateCells"] for r in self.requests if "updateCells" in r][-1]
        rows = []
        for item in request["rows"]:
            cells = [cell.get("userEnteredValue", {}).get("stringValue", "") for cell in item["values"]]
            if any(cells):
                rows.append(cells)
        return request, rows


def args(**overrides):
    base = dict(dry_run=False, skip_collect=False, limit=None,
                delay_min=0.0, delay_max=0.0, no_master=True, max_new_posts=0,
                only_errors=False, no_titles=True)
    base.update(overrides)
    return argparse.Namespace(**base)


CONFIG = {
    "clients": [{"key": "ongyeol", "name": "365온결치과", "sheet_id": "s", "renewal_day": 1,
                 "channels": []}],
    "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
    "cafe_names": {"cjyeonsu": "충주시닷컴", "fncad": "죽본맘"},
}
CLIENT = CONFIG["clients"][0]
DAY = date(2026, 12, 9)


class FlowTest(unittest.TestCase):
    def test_past_rank_kept_and_table_rewritten_below_block(self):
        data = [tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)", {"12/09": "6위"})]
        links = {DATA_ROW: "https://cafe.naver.com/fncad/1"}
        fake = FakeSheets(data, links=links)
        entries = [(parse_target("https://cafe.naver.com/fncad/1"), "카페 글", 2)]
        with mock.patch.object(tracker_main, "fetch_entries", return_value=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        self.assertEqual(summary["rows"], 1)
        self.assertEqual(summary["ranked"], 1)
        request, rows = fake.written()
        self.assertEqual(request["range"]["startRowIndex"], HEADER_ROW)
        self.assertEqual(rows[0][0], "망포 임폴란트")
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "2위")
        # 매체 표기는 상단 채널 블록의 카페 이름을 그대로 쓴다.
        self.assertEqual(rows[0][2], "카페 / 죽본맘")

    def test_other_keyword_post_is_added_as_row_under_keyword(self):
        data = [
            tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)"),
            tab_row("수원임플란트", "12/07", "익명 블로그 / drfenfox"),
        ]
        links = {DATA_ROW: "https://cafe.naver.com/fncad/1",
                 DATA_ROW + 1: "https://blog.naver.com/drfenfox/777"}
        fake = FakeSheets(data, links=links)

        def entries(keyword):
            if keyword == "망포 임폴란트":
                return [(parse_target("https://blog.naver.com/drfenfox/777"), "익명 글", 1),
                        (parse_target("https://cafe.naver.com/fncad/1"), "카페 글", 3)]
            return [(parse_target("https://blog.naver.com/other/9"), "남의 글", 1)]

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        self.assertEqual(summary["added"], 1)
        _, rows = fake.written()
        self.assertEqual([row[0] for row in rows],
                         ["망포 임폴란트", "망포 임폴란트", "수원임플란트"])
        self.assertEqual(rows[0][2], "카페 / 죽본맘")
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "3위")
        # 다른 키워드로 발행한 우리 글은 새 행으로 붙고, 순위가 그 행에 들어간다.
        self.assertEqual(rows[1][2], "익명 블로그 / drfenfox")
        self.assertEqual(rows[1][3 + DATALABELS.index("12/09")], "1위")
        # 원래 키워드에서는 미노출
        self.assertEqual(rows[2][3 + DATALABELS.index("12/09")], "미노출")

    def test_new_post_from_our_blog_and_brand_phrase_are_added(self):
        data = [tab_row("망포치과", "12/05", "카페 / fncad(죽본맘)")]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/5"})

        def entries(keyword):
            return [
                (parse_target("https://blog.naver.com/drfenfox/888"), "새 익명 글", 1),
                (parse_target("https://blog.naver.com/daptimex12/999"), "365온결치과 후기", 2),
                (parse_target("https://blog.naver.com/studychamber/224348801128"),
                 "365온결치과 다녀온 후기", 3),
                (parse_target("https://blog.naver.com/other/1"), "남의 글", 4),
            ]

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        # 마스터 시트에 없는 외부 블로그(studychamber)는 시트에 새 행으로 넣지 않는다.
        self.assertEqual(summary["added"], 2)
        _, rows = fake.written()
        # 텔레그램 요약의 행 수는 실제로 쓴 행 수와 같아야 한다(검색에서 붙은 새 행 포함).
        self.assertEqual(summary["rows"], len(rows))
        medias = [row[2] for row in rows]
        self.assertIn("익명 블로그 / drfenfox", medias)
        self.assertIn("익명 블로그 / daptimex12", medias)
        self.assertNotIn("블로그 / studychamber", medias)
        # 새로 찾은 글의 발행일은 확인할 수 없으니 오늘로 적는다.
        for row in rows:
            if row[2] in ("익명 블로그 / drfenfox", "익명 블로그 / daptimex12"):
                self.assertEqual(row[1], "12/09")

    def test_rows_are_read_from_tab_even_without_archive_tab(self):
        data = [tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)")]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"},
                          with_archive=False)
        entries = [(parse_target("https://cafe.naver.com/fncad/1"), "카페 글", 4)]
        with mock.patch.object(tracker_main, "fetch_entries", return_value=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        self.assertEqual(summary["rows"], 1)
        _, rows = fake.written()
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "4위")

    def test_archive_posts_are_merged_into_the_table(self):
        data = [tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)")]
        archive = [["12/08", "수원치과", "", "https://cafe.naver.com/fncad/614569"]]
        fake = FakeSheets(data, archive=archive,
                          links={DATA_ROW: "https://cafe.naver.com/fncad/1"})

        def entries(keyword):
            if keyword == "수원치과":
                return [(parse_target("https://cafe.naver.com/fncad/614569"), "카페 글", 1)]
            return []

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        self.assertEqual(summary["rows"], 2)
        _, rows = fake.written()
        self.assertEqual([row[0] for row in rows], ["망포 임폴란트", "수원치과"])

    def test_blocked_keyword_marks_error_and_continues(self):
        from unified_rank_tracker.collector import BlockedError

        data = [tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)"),
                tab_row("수원임플란트", "12/04", "익명 블로그 / drfenfox")]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1",
                                       DATA_ROW + 1: "https://blog.naver.com/drfenfox/2"})
        calls = []

        def flaky(keyword):
            calls.append(keyword)
            if len(calls) == 1:
                raise BlockedError("차단")
            return []

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=flaky):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        self.assertEqual(summary["오류"], 1)
        self.assertEqual(summary["미노출"], 1)
        _, rows = fake.written()
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "오류")
        self.assertEqual(rows[1][3 + DATALABELS.index("12/09")], "미노출")

    def test_no_rows_clears_previous_rows(self):
        fake = FakeSheets([tab_row("지난 글", "11/20", "카페 / fncad(죽본맘)",
                                   {"12/09": "1위"})],
                          links={DATA_ROW: "https://cafe.naver.com/fncad/9"})
        with mock.patch.object(tracker_main, "fetch_entries",
                               side_effect=AssertionError("조회하면 안 됨")):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        # 지난 순위 기록이 있는 행은 지우지 않고 남긴다.
        self.assertEqual(summary["rows"], 1)

    def test_skip_collect_writes_list_only(self):
        data = [tab_row("망포 임폴란트", "12/03", "카페 / fncad(죽본맘)")]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        with mock.patch.object(tracker_main, "fetch_entries",
                               side_effect=AssertionError("조회하면 안 됨")):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake,
                                              args(skip_collect=True))
        self.assertEqual(summary["rows"], 1)
        self.assertEqual(summary["ranked"], 0)

    def test_shared_channel_post_is_ours_only_with_speaker(self):
        data = [tab_row("망포 임폴란트", "12/03", "카페 / 죽본맘")]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        ours = parse_target("https://blog.naver.com/daptimex12/501")
        rival = parse_target("https://blog.naver.com/daptimex12/502")

        def entries(keyword):
            return [(ours, "꼼꼼한 배원장의 임플란트 안내", 1),
                    (rival, "샤인더마 리프팅 후기", 2),
                    (parse_target("https://blog.naver.com/365ongyeol/9"), "온결 글", 3)]

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        _, rows = fake.written()
        medias = [row[2] for row in rows]
        # 공용 블로그 글이라도 우리 화자가 있으면 넣고, 다른 업체 화자면 넣지 않는다.
        self.assertIn("익명 블로그 / daptimex12", medias)
        self.assertNotIn("카페 / 죽본맘", medias[1:])
        self.assertEqual(summary["added"], 2)

    def test_new_post_from_blog_list_is_inserted_as_row(self):
        from unified_rank_tracker.archive import Post

        data = [tab_row("망포 임폴란트", "12/03", "카페 / 죽본맘", {"12/09": "미노출"})]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        new_post = Post(date(2026, 12, 8), "망포역임플란트 보증 기간",
                        parse_target("https://blog.naver.com/365ongyeol/224504484585"),
                        "실명 블로그 / 365ongyeol", 0)
        with mock.patch.object(tracker_main, "discover_posts", return_value=[new_post]), \
                mock.patch.object(tracker_main, "fetch_entries", return_value=[]):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake,
                                              args(max_new_posts=20))
        self.assertEqual(summary["detected"], 1)
        self.assertEqual(summary["rows"], 2)
        # 표가 한 줄 늘면 기존 표 아래에 행을 끼워 넣고 그 자리에 쓴다(아래 표 덮어쓰기 방지).
        insert = next(r["insertDimension"]["range"] for r in fake.requests
                      if "insertDimension" in r)
        self.assertEqual((insert["startIndex"], insert["endIndex"]),(DATA_ROW, DATA_ROW + 1))
        _, rows = fake.written()
        self.assertEqual([row[0] for row in rows], ["망포 임폴란트", "망포역임플란트 보증 기간"])
        self.assertEqual(rows[1][2], "실명 블로그 / 365ongyeol")



class HistoryFlowTest(unittest.TestCase):
    """마스터 `수집 이력` 으로 지운 행 재추가를 막는 흐름."""

    CONFIG = {
        "clients": [{"key": "ongyeol", "name": "365온결치과", "sheet_id": "s",
                     "renewal_day": 1,
                     "channels": [
                         {"kind": "블로그", "id": "365ongyeol", "mode": "전용",
                          "media": "실명 블로그", "brands": "365온결"},
                         {"kind": "카페", "id": "fncad(죽본맘)", "mode": "공용",
                          "media": "", "brands": ""},
                     ]}],
        "blog_types": {"365ongyeol": "실명블로그"},
        "cafe_names": {"fncad": "죽본맘"},
    }

    def sheet(self):
        data = [tab_row("망포임플란트", "12/02", "실명 블로그 / 365ongyeol")]
        return FakeSheets(data, links={DATA_ROW: "https://blog.naver.com/365ongyeol/1"})

    def run_with(self, fake, history, entries=(), **overrides):
        captured = {}

        def fake_discover(channels, known, dates, keywords, config, **kwargs):
            captured["known"] = set(known)
            return []

        with mock.patch.object(tracker_main, "load_master", return_value=[]), \
                mock.patch.object(tracker_main, "read_history", return_value=history), \
                mock.patch.object(tracker_main, "discover_posts", side_effect=fake_discover), \
                mock.patch.object(tracker_main, "record_history") as recorder, \
                mock.patch.object(tracker_main, "fetch_entries", return_value=list(entries)):
            summary = tracker_main.run_client(self.CONFIG["clients"][0], self.CONFIG, DAY,
                                              fake, args(no_master=False,
                                                         max_new_posts=20, **overrides))
        return summary, captured, recorder

    def test_history_urls_are_treated_as_already_seen(self):
        history = {"ongyeol": {"https://blog.naver.com/365ongyeol/777": "2026-12-01"}}
        fake = self.sheet()
        _, captured, recorder = self.run_with(fake, history)
        # 시트에는 없지만 수집 이력에 남은 글은 새 글 수집에서 건너뛴다.
        self.assertIn(("blog", "365ongyeol", "777"), captured["known"])
        self.assertIn(("blog", "365ongyeol", "1"), captured["known"])
        # 실행이 끝나면 지금 시트에 있는 글 URL 을 다시 이력에 남긴다.
        recorder.assert_called_once()
        self.assertIn("https://blog.naver.com/365ongyeol/1", list(recorder.call_args.args[3]))

    def test_deleted_post_found_in_search_is_not_added_again(self):
        history = {"ongyeol": {"https://blog.naver.com/365ongyeol/888": "2026-12-01"}}
        fake = self.sheet()
        entries = [(parse_target("https://blog.naver.com/365ongyeol/888"), "온결 글", 2),
                   (parse_target("https://blog.naver.com/365ongyeol/999"), "온결 새 글", 3)]
        summary, _, _ = self.run_with(fake, history, entries=entries)
        _, rows = fake.written()
        self.assertEqual(summary["added"], 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual([row[2] for row in rows], ["실명 블로그 / 365ongyeol"] * 2)

    def test_skip_collect_does_not_write_history(self):
        fake = self.sheet()
        _, _, recorder = self.run_with(fake, {}, skip_collect=True)
        recorder.assert_not_called()

    def test_seed_history_writes_without_collecting(self):
        fake = self.sheet()
        captured = {}

        def fake_discover(*args, **kwargs):
            captured["called"] = True
            return []

        with mock.patch.object(tracker_main, "load_master", return_value=[]), \
                mock.patch.object(tracker_main, "read_history", return_value={}), \
                mock.patch.object(tracker_main, "discover_posts", side_effect=fake_discover), \
                mock.patch.object(tracker_main, "record_history") as recorder, \
                mock.patch.object(tracker_main, "fetch_entries",
                                  side_effect=AssertionError("조회하면 안 됨")):
            tracker_main.run_client(self.CONFIG["clients"][0], self.CONFIG, DAY, fake,
                                    args(no_master=False, seed_history=True))
        self.assertNotIn("called", captured)
        recorder.assert_called_once()


class WriteTableRetryTest(unittest.TestCase):
    """회차 탭을 새로 만든 직후 그리드 아이디가 어긋나도 한 번 다시 써서 끝낸다."""

    class Fake:
        def __init__(self):
            self.gid = 11
            self.calls = []
            self.failed = False

        def metadata(self, sheet_id):
            return {"sheets": [{"title": "1월", "sheet_id": self.gid, "index": 0}]}

        def clear_cache(self):
            self.gid = 12  # 탭을 다시 만들며 아이디가 바뀐 상황

        def batch_update(self, sheet_id, requests):
            self.calls.append(self.gid)
            if self.gid == 11 and not self.failed:
                self.failed = True
                raise RuntimeError("Invalid requests[0].updateCells: No grid with id: 11")
            return {}

    def test_retries_once_with_fresh_tab_id(self):
        from unified_rank_tracker.archive import Row
        from unified_rank_tracker.main import write_table

        fake = self.Fake()
        rows = [Row("망포치과", date(2026, 1, 2), "카페 / 죽본맘", "", {})]
        write_table(fake, "s", "1월", [date(2026, 1, 2)], rows, start_row=2)
        self.assertEqual(fake.calls, [11, 12])


class NewPostLimitTest(unittest.TestCase):
    """새 글 수 상한: CLI → clients.json `max_new_posts` → 기본값, 카페 게시판은 따로 센다."""

    class Channel:
        kind = "blog"
        owner = "hrhrhrhrhr09"
        is_shared = False

        def channel_id(self):
            return self.owner

    def run_add(self, channel_info, max_new_posts, cafe_boards=()):
        from unified_rank_tracker.archive import Post
        from unified_rank_tracker.main import add_new_posts

        posts = [Post(date(2026, 12, 2), "상속세",
                      parse_target("https://blog.naver.com/hrhrhrhrhr09/1"),
                      "실명 블로그 / hrhrhrhrhr09", 0)]
        new_blog = [Post(date(2026, 12, 8), "증여세",
                         parse_target("https://blog.naver.com/hrhrhrhrhr09/2"),
                         "실명 블로그 / hrhrhrhrhr09", 0)]
        seen = {}

        def fake_discover(channels, known, dates, keywords, config, **kwargs):
            seen["blog"] = kwargs.get("max_new")
            return list(new_blog)

        def fake_cafe(boards, known, dates, keywords, config, **kwargs):
            seen["cafe"] = kwargs.get("max_new")
            return []

        info = {"channels": [self.Channel()], "brands": ["송하림"],
                "speakers": {"real": ["송하림"], "anon": []}}
        info.update(channel_info)
        with mock.patch.object(tracker_main, "discover_posts", side_effect=fake_discover), \
                mock.patch.object(tracker_main, "discover_cafe_posts", side_effect=fake_cafe):
            found = add_new_posts(posts, [date(2026, 12, 1)], info, {}, args(max_new_posts=max_new_posts),
                                  cafe_boards=list(cafe_boards))
        return seen, found

    def test_client_setting_is_used_when_cli_is_empty(self):
        seen, _ = self.run_add({"max_new_posts": 70}, None)
        self.assertEqual(seen["blog"], 70)

    def test_default_limit_is_50(self):
        seen, _ = self.run_add({}, None)
        self.assertEqual(seen["blog"], tracker_main.DEFAULT_MAX_NEW_POSTS)
        self.assertEqual(seen["blog"], 50)

    def test_cli_value_wins_over_client_setting(self):
        seen, _ = self.run_add({"max_new_posts": 70}, 12)
        self.assertEqual(seen["blog"], 12)

    def test_cafe_board_budget_is_not_reduced_by_blog_posts(self):
        board = [{"owner": "fncad", "club_id": "25103732", "menu_id": "518", "media": "실명 카페"}]
        seen, found = self.run_add({"max_new_posts": 70}, None, cafe_boards=board)
        # 블로그에서 새 글 1건을 찾아도 카페 게시판은 상한을 그대로 받는다.
        self.assertEqual(seen["cafe"], 70)
        self.assertEqual(len(found), 1)


class ErrorKeepsPreviousValueTest(unittest.TestCase):
    """차단으로 값을 못 받아도 오늘 이미 적힌 순위·미노출은 지우지 않는다."""

    def run_with(self, ranks, error):
        data = [tab_row("망포 임플란트", "12/03", "카페 / 죽본맘", ranks)]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        with mock.patch.object(tracker_main, "fetch_entries", side_effect=error):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        _, rows = fake.written()
        return summary, rows

    def test_block_keeps_today_value(self):
        summary, rows = self.run_with({"12/09": "2위"}, tracker_main.BlockedError("403"))
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "2위")
        self.assertEqual(summary["kept"], 1)
        self.assertEqual(summary["오류"], 0)

    def test_block_marks_error_when_today_is_blank(self):
        summary, rows = self.run_with({}, tracker_main.BlockedError("403"))
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "오류")
        self.assertEqual(summary["오류"], 1)
        self.assertEqual(summary["kept"], 0)

    def test_consecutive_block_keeps_other_groups_values(self):
        data = [tab_row("망포 임플란트", "12/03", "카페 / 죽본맘", {"12/09": "3위"}),
                tab_row("망포치과", "12/04", "카페 / 죽본맘", {"12/09": "미노출"})]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        with mock.patch.object(tracker_main, "fetch_entries",
                               side_effect=tracker_main.BlockedError("403")):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake, args())
        _, rows = fake.written()
        # 연속 3회 차단으로 중단되도 남은 키워드 묶음의 기존 값을 지우지 않는다.
        self.assertEqual([row[3 + DATALABELS.index("12/09")] for row in rows], ["3위", "미노출"])
        self.assertEqual(summary["오류"], 0)
        self.assertEqual(summary["kept"], 2)


class OnlyErrorsTest(unittest.TestCase):
    """`--only-errors` 는 오늘 칸이 비었거나 오류인 키워드 묶음만 다시 조회한다."""

    def test_only_error_group_is_collected(self):
        data = [tab_row("망포 임플란트", "12/03", "카페 / 죽본맘", {"12/09": "3위"}),
                tab_row("망포치과", "12/04", "카페 / 죽본맘", {"12/09": "오류"})]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        called = []

        def entries(keyword):
            called.append(keyword)
            return []

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake,
                                              args(only_errors=True))
        self.assertEqual(called, ["망포치과"])
        _, rows = fake.written()
        self.assertEqual(rows[0][3 + DATALABELS.index("12/09")], "3위")

    def test_nothing_to_fill_skips_searches(self):
        data = [tab_row("망포 임플란트", "12/03", "카페 / 죽본맘", {"12/09": "3위"})]
        fake = FakeSheets(data, links={DATA_ROW: "https://cafe.naver.com/fncad/1"})
        with mock.patch.object(tracker_main, "fetch_entries",
                               side_effect=AssertionError("조회하면 안 됨")):
            summary = tracker_main.run_client(CLIENT, CONFIG, DAY, fake,
                                              args(only_errors=True))
        self.assertEqual(summary["rows"], 1)


if __name__ == "__main__":
    unittest.main()
