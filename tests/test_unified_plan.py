import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from unified_rank_tracker.archive import ExistingRow, Post, norm_keyword
from unified_rank_tracker.master import Channel
from unified_rank_tracker.media import Target, parse_target
from unified_rank_tracker.plan import (
    PlanError,
    PlanChannel,
    build_plan_rows,
    channel_key_of,
    load_plan,
    plan_label,
    plan_pool,
)

CONFIG = {
    "blog_types": {"ekdowna735": "실명블로그"},
    "cafe_types": {"fncad": "익명카페"},
    "cafe_names": {"fncad": "죽본맘"},
    "mixed_blog_ids": ["daptimex12"],
}

PLAN = {
    "client": "riche",
    "cycle": "2026-12",
    "source": {"toggle": "12월 키워드 기획안(내부용)"},
    "channels": [
        {"name": "본블로그", "kind": "blog", "id": "ekdowna735", "media": "실명 블로그"},
        {"name": "익명블", "kind": "blog", "id": "hanisa_jysang", "media": "익명 블로그"},
        {"name": "노출 카페", "kind": "cafe", "id": "fncad", "club_id": "25103732",
         "menu_id": "568", "media": "익명 카페"},
    ],
    "keywords": [
        {"keyword": "분당여드름", "sections": ["노출 카페"], "published": True},
        {"keyword": "수내여드름한의원", "sections": ["본블로그"], "published": False},
    ],
}


def write_plan(payload) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(payload, handle, ensure_ascii=False)
    handle.close()
    return handle.name


class LoadPlanTest(unittest.TestCase):
    def test_reads_real_riche_plan(self):
        plan = load_plan("unified_rank_tracker/plans/riche-2026-12.json",
                         client_key="riche", cycle="2026-12")
        self.assertEqual(plan.client, "riche")
        self.assertEqual(len(plan.channels), 4)
        self.assertEqual(len(plan.keywords), 60)
        self.assertTrue(all(entry["keyword"] for entry in plan.keywords))
        # 기획안 묶음 순서(본블로그 → 익명블 → 노출 카페 → NB블)를 지킨다.
        self.assertEqual(plan.keywords[0]["keyword"], "분당리체안한의원")
        self.assertEqual(plan.keywords[-1]["keyword"], "용인여드름한의원")
        self.assertEqual(plan.aliases()["여드름한의원찾는기준3가지"], "여드름한의원")
        self.assertIn("여드름 생활 관리법", [item["keyword"] for item in plan.keywords])

    def test_rejects_wrong_cycle(self):
        path = write_plan(PLAN)
        with self.assertRaises(PlanError):
            load_plan(path, client_key="riche", cycle="2027-01")
        Path(path).unlink()

    def test_rejects_wrong_client(self):
        path = write_plan(PLAN)
        with self.assertRaises(PlanError):
            load_plan(path, client_key="ongyeol")
        Path(path).unlink()

    def test_rejects_unknown_media(self):
        broken = dict(PLAN)
        broken["channels"] = [dict(PLAN["channels"][0], media="실명블로그")]
        path = write_plan(broken)
        with self.assertRaises(PlanError):
            load_plan(path)
        Path(path).unlink()

    def test_dedupes_keywords_and_drops_blanks(self):
        payload = dict(PLAN)
        payload["keywords"] = [{"keyword": "분당 여드름"}, {"keyword": "분당여드름"},
                               {"keyword": "  "}]
        path = write_plan(payload)
        plan = load_plan(path)
        self.assertEqual([entry["keyword"] for entry in plan.keywords], ["분당 여드름"])
        Path(path).unlink()

    def test_cafe_boards_come_from_plan(self):
        plan = load_plan(write_plan(PLAN))
        self.assertEqual(plan.cafe_boards(),
                         [{"owner": "fncad", "club_id": "25103732", "menu_id": "568"}])

    def test_missing_file_raises(self):
        with self.assertRaises(PlanError):
            load_plan("unified_rank_tracker/plans/없는파일.json")


class PlanLabelTest(unittest.TestCase):
    def test_fixed_channels_use_master_class(self):
        plan = load_plan(write_plan(PLAN))
        labels = plan.labels(CONFIG)
        self.assertEqual(labels[("blog", "ekdowna735")], "실명 블로그 / ekdowna735")
        self.assertEqual(labels[("cafe", "fncad")], "익명 카페 / 죽본맘")

    def test_hanisa_is_anonymous_blog(self):
        channel = PlanChannel("익명블", "blog", "hanisa_jysang", media="익명 블로그")
        self.assertEqual(plan_label(channel, CONFIG), "익명 블로그 / hanisa_jysang")

    def test_mixed_channel_uses_plan_default_class(self):
        channel = PlanChannel("NB블", "blog", "daptimex12", media="실명 블로그")
        self.assertEqual(plan_label(channel, CONFIG), "실명 블로그 / daptimex12")


class ChannelKeyTest(unittest.TestCase):
    def setUp(self):
        self.plan = load_plan(write_plan(PLAN))

    def test_blog_by_id(self):
        target = Target("blog", "ekdowna735", "224501", "u")
        self.assertEqual(channel_key_of(target, self.plan.channels), ("blog", "ekdowna735"))

    def test_cafe_by_slug_and_number(self):
        slug = Target("cafe", "fncad", "499316", "u")
        number = Target("cafe", "25103732", "499316", "u")
        key = ("cafe", "fncad")
        self.assertEqual(channel_key_of(slug, self.plan.channels), key)
        self.assertEqual(channel_key_of(number, self.plan.channels), key)

    def test_unknown_channel_is_none(self):
        target = Target("blog", "someoneelse", "1", "u")
        self.assertIsNone(channel_key_of(target, self.plan.channels))


class BuildPlanRowsTest(unittest.TestCase):
    def test_no_posts_means_no_rows_even_for_marked_published_keyword(self):
        plan = load_plan(write_plan(PLAN))
        self.assertEqual(build_plan_rows(plan, [], CONFIG), [])

    def test_uses_sections_and_actual_posts_not_plan_published_flag(self):
        plan = load_plan(write_plan(PLAN))
        cafe = Target("cafe", "fncad", "1", "https://cafe.naver.com/fncad/1")
        blog = Target("blog", "ekdowna735", "2", "https://blog.naver.com/ekdowna735/2")
        outside = Target("blog", "ekdowna735", "3", "https://blog.naver.com/ekdowna735/3")
        when = date(2026, 12, 4)
        posts = {cafe.key: Post(when, "분당여드름", cafe, "", 0),
                 blog.key: Post(when, "수내여드름한의원", blog, "", 0),
                 outside.key: Post(when, "분당여드름", outside, "", 0)}
        rows = build_plan_rows(plan, [], CONFIG, posts=posts)
        self.assertEqual([(r.keyword, r.channel, r.url) for r in rows], [
            ("분당여드름", ("cafe", "fncad"), cafe.url),
            ("수내여드름한의원", ("blog", "ekdowna735"), blog.url),
        ])
        self.assertTrue(all(r.date == when for r in rows))

    def test_carries_link_and_rank_under_original_keyword_alias(self):
        payload = dict(PLAN, keywords=[{"keyword": "분당 여드름", "aliases": ["분당여드름 관리 기준"],
                                       "sections": ["노출 카페"]}])
        plan = load_plan(write_plan(payload))
        when, ranked = date(2026, 12, 7), date(2026, 12, 10)
        existing = [
            ExistingRow("분당여드름 관리 기준", when, "익명 카페 / 죽본맘",
                        {ranked: "3위"}, "https://cafe.naver.com/fncad/498561"),
            ExistingRow("분당여드름 관리 기준", None, "실명 블로그 / ekdowna735", {ranked: "미노출"}),
        ]
        rows = build_plan_rows(plan, existing, CONFIG)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].keyword, "분당 여드름")
        self.assertEqual(rows[0].ranks, {ranked: "3위"})
        self.assertEqual(rows[0].url, existing[0].url)
        self.assertEqual(rows[0].date, when)

    def test_keeps_rows_outside_plan_when_they_have_ranks(self):
        plan = load_plan(write_plan(PLAN))
        existing = [
            ExistingRow("옛 키워드", date(2026, 12, 3), "실명 블로그 / ekdowna735",
                        {date(2026, 12, 9): "6위"}, "https://blog.naver.com/ekdowna735/1"),
        ]
        rows = build_plan_rows(plan, existing, CONFIG)
        self.assertEqual(rows[0].keyword, "옛 키워드")
        self.assertEqual(rows[0].ranks, {date(2026, 12, 9): "6위"})
        self.assertIsNone(rows[0].channel)

    def test_backfills_shared_blog_date_from_exact_list_log_number(self):
        from unified_rank_tracker.discover import BlogEntry

        plan = load_plan("riche-2026-12.json")
        when, ranked = date(2026, 12, 8), date(2026, 12, 11)
        url = "https://blog.naver.com/daptimex12/123"
        existing = [ExistingRow("분당리체안한의원", None, "실명 블로그 / daptimex12", {ranked: "1위"}, url)]
        neighbors = [BlogEntry("daptimex12", "777", "다른 글", ranked, "u")]
        found = [BlogEntry("daptimex12", "123", "기존 글", when, url)]
        with mock.patch("unified_rank_tracker.discover.cached_blog_entries", side_effect=[neighbors, found]) as listing:
            rows = build_plan_rows(plan, existing, CONFIG, posts={})
        self.assertEqual(listing.call_args_list, [mock.call("daptimex12", count=40, page=1),
                                                mock.call("daptimex12", count=40, page=2)])
        self.assertEqual([(r.date, r.url, r.ranks, r.channel) for r in rows],
                         [(when, url, {ranked: "1위"}, ("blog", "daptimex12"))])

    def test_backfills_date_from_post_page_when_list_omits_old_link(self):
        from unified_rank_tracker import discover

        discover.clear_cache()
        self.addCleanup(discover.clear_cache)
        page = ('<div class="se-documentTitle"><span class="se_publishDate">'
                '2026. 12. 4. 16:08</span></div><p>2026. 12. 11.</p>')
        with mock.patch.object(discover, "cached_blog_entries", return_value=[]), \
                mock.patch.object(discover, "_get", return_value=page) as get:
            for _ in range(2):
                self.assertEqual(discover.cached_blog_post_date("daptimex12", "224502825447"),
                                 date(2026, 12, 4))
        get.assert_called_once_with(
            "https://blog.naver.com/PostView.naver?blogId=daptimex12&logNo=224502825447", waits=())
        self.assertIsNone(discover.post_page_date("<p>2026. 12. 11.</p>"))
        self.assertEqual(discover.post_page_date(
            '<meta property="article:published_time" content="2026-12-03T19:00:00Z">'),
            date(2026, 12, 4))

    def test_backfills_date_from_mobile_if_desktop_is_unavailable(self):
        from unified_rank_tracker import discover

        discover.clear_cache()
        self.addCleanup(discover.clear_cache)
        page = '<span class="se_publishDate">2025. 7. 6. 20:44</span>'
        with mock.patch.object(discover, "cached_blog_entries", return_value=[]), \
                mock.patch.object(discover, "_get", side_effect=[RuntimeError("blocked"), page]) as get:
            self.assertEqual(discover.cached_blog_post_date("ekdowna735", "223923969458"),
                             date(2025, 7, 6))
        self.assertEqual(get.call_args_list[-1],
                         mock.call("https://m.blog.naver.com/ekdowna735/223923969458", waits=()))

    def test_rejects_alias_collision(self):
        payload = dict(PLAN, keywords=[{"keyword": "분당여드름", "aliases": ["수내 여드름"]},
                                       {"keyword": "수내여드름"}])
        with self.assertRaises(PlanError):
            load_plan(write_plan(payload))


class PlanPoolTest(unittest.TestCase):
    def test_collects_blog_and_cafe_posts_with_cafe_alias(self):
        plan = load_plan(write_plan(PLAN))
        channel_info = {
            "channels": [
                Channel(owner="ekdowna735", kind="blog", mode="전용"),
                Channel(owner="hanisa_jysang", kind="blog", mode="전용"),
                Channel(owner="fncad", kind="cafe", name="죽본맘", mode="공용"),
            ],
            "brands": ["리체안"], "other_brands": [], "no_speaker": False,
            "core_keywords": [], "speakers": {"real": ["리체안"], "anon": []},
        }

        def fake_discover(channels, known, dates, keywords, config, **kwargs):
            return [Post(date(2026, 12, 7), "x", Target("blog", "ekdowna735", "11", "u1"),
                         "실명 블로그 / ekdowna735", 0)]

        def fake_cafe(boards, known, dates, keywords, config, **kwargs):
            self.assertEqual(boards[0]["menu_id"], "568")
            return [Post(date(2026, 12, 8), "y", Target("cafe", "fncad", "499316", "u2"),
                         "익명 카페 / 죽본맘", 0)]

        pool = plan_pool(plan, [date(2026, 12, 1)], channel_info, CONFIG, {"key": "riche"},
                         discover=fake_discover, discover_cafe=fake_cafe)
        self.assertIn(("blog", "ekdowna735", "11"), pool)
        self.assertIn(("cafe", "fncad", "499316"), pool)
        self.assertIn(("cafe", "25103732", "499316"), pool)


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ 실행 흐름
import argparse
from unittest import mock

from unified_rank_tracker import main as tracker_main
from unified_rank_tracker.cycle import cycle_dates

DATALABELS = [f"{day.month:02d}/{day.day:02d}"
              for day in cycle_dates(date(2026, 12, 1), date(2026, 12, 31))]


def plan_tab(data):
    return ([["핵심 키워드", "발행일", "매체 / 링크"] + DATALABELS] + list(data))


class PlanFakeSheets:
    """리체안처럼 상단 채널 블록 없이 순위 표만 있는 탭."""

    def __init__(self, data):
        self.tabs = [{"title": "12월", "sheet_id": 10, "index": 0}]
        self.cells = {"'12월'!A1:ZZ1000": plan_tab(data), "'12월'!A1:ZZ60": plan_tab(data)}
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(t) for t in self.tabs]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        if a1 in self.cells:
            return [list(row) for row in self.cells[a1]]
        raise AssertionError(f"예상하지 못한 읽기: {a1}")

    def hyperlinks(self, sheet_id, a1):
        return {}

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        return {"replies": [{} for _ in requests]}

    def written(self):
        request = [r["updateCells"] for r in self.requests if "updateCells" in r][-1]
        rows = []
        for item in request["rows"]:
            cells = [cell.get("userEnteredValue", {}).get("stringValue", "")
                     for cell in item["values"]]
            if any(cells):
                rows.append(cells)
        return rows


def flow_args(**overrides):
    base = dict(dry_run=False, skip_collect=False, limit=None, delay_min=0.0, delay_max=0.0,
                no_master=True, max_new_posts=0, only_errors=False, no_titles=True,
                seed_history=False)
    base.update(overrides)
    return argparse.Namespace(**base)


class PlanFlowTest(unittest.TestCase):
    def _client(self, path):
        return {"key": "riche", "name": "리체안한의원", "sheet_id": "s", "renewal_day": 1,
                "keyword_plan": {"path": path},
                "speakers": {"real": ["리체안"], "anon": []}}

    def test_plan_mode_fills_keyword_rows_and_ranks_per_media(self):
        entries_plan = [dict(PLAN["keywords"][0], sections=["노출 카페", "본블로그", "익명블"]),
                        PLAN["keywords"][1]]
        path = write_plan(dict(PLAN, keywords=entries_plan))
        fake = PlanFakeSheets([])
        client = self._client(path)
        config = {"clients": [client], **CONFIG}
        day = date(2026, 12, 11)
        cafe_post = Post(date(2026, 12, 7), "분당여드름",
                         Target("cafe", "fncad", "499316", "https://cafe.naver.com/fncad/499316"), "익명 카페 / 죽본맘", 0)
        standby = Target("blog", "ekdowna735", "12", "https://blog.naver.com/ekdowna735/12")
        posts = {
            standby.key: Post(date(2026, 12, 4), "수내여드름한의원", standby, "실명 블로그 / ekdowna735", 0),
            ("blog", "ekdowna735", "11"): Post(date(2026, 12, 3), "분당여드름",
                                               Target("blog", "ekdowna735", "11", "https://blog.naver.com/ekdowna735/11"),
                                               "실명 블로그 / ekdowna735", 0),
            ("cafe", "fncad", "499316"): cafe_post,
            ("cafe", "25103732", "499316"): cafe_post,
        }

        def entries(keyword):
            # 분당여드름: 실명 블로그 2위, 카페 6위. 수내여드름한의원: 노출 없음.
            if keyword != "분당여드름":
                return [(parse_target("https://blog.naver.com/other/1"), "남의 글", 1)]
            return [(parse_target("https://blog.naver.com/other/1"), "남의 글", 1),
                    (Target("blog", "ekdowna735", "11", "u1"), "우리 글", 2),
                    (Target("cafe", "25103732", "499316", "u2"), "우리 카페 글", 6)]

        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries), \
                mock.patch.object(tracker_main, "plan_pool", return_value=posts):
            summary = tracker_main.run_client(client, config, day, fake, flow_args())
        self.assertTrue(summary["plan"])
        self.assertEqual(summary["plan_keywords"], 2)
        self.assertEqual(summary["rows"], 3)
        rows = fake.written()
        self.assertEqual([row[0] for row in rows], ["분당여드름", "분당여드름", "수내여드름한의원"])
        self.assertEqual([row[2] for row in rows],
                         ["실명 블로그 / ekdowna735", "익명 카페 / 죽본맘", "실명 블로그 / ekdowna735"])
        today = DATALABELS.index("12/11") + 3
        self.assertEqual([row[today] for row in rows], ["2위", "6위", "미노출"])
        self.assertEqual([row[1] for row in rows], ["12/03", "12/07", "12/04"])
        request = [r["updateCells"] for r in fake.requests if "updateCells" in r][-1]
        self.assertEqual(request["rows"][2]["values"][2]["textFormatRuns"][0]["format"]["link"]["uri"],
                         standby.url)
        ranges = [r["mergeCells"]["range"] for r in fake.requests if "mergeCells" in r]
        self.assertTrue(any(r["startRowIndex"] == 1 and r["endRowIndex"] == 3 for r in ranges))
        Path(path).unlink()


class CafeTitleKeywordTest(unittest.TestCase):
    def test_plan_keywords_count_as_business_words(self):
        from unified_rank_tracker.discover import business_title_keywords, is_business_title
        from unified_rank_tracker.plan import _cafe_keywords

        plan = load_plan(write_plan(PLAN))
        words = _cafe_keywords({}, [], plan)
        self.assertIn("분당여드름", words)
        keywords = business_title_keywords({"owner": "fncad"}, words)
        self.assertTrue(is_business_title("분당여드름관리, 이 3가지만 기억하세요.", keywords))
        self.assertTrue(is_business_title("분당여드름, 압출 전 꼭 물어봐야 하는 2가지", keywords))
        self.assertFalse(is_business_title("혼자서도 고깃집 잘 가시나요?", keywords))

