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
        self.assertEqual(len(plan.channels), 5)
        self.assertEqual({channel.channel_id for channel in plan.channels
                          if channel.media == "익명 블로그"}, {"hanisa_jysang", "khdream7588"})
        self.assertEqual(len(plan.keywords), 60)
        self.assertTrue(all(entry["keyword"] for entry in plan.keywords))
        # 기획안 묶음 순서(본블로그 → 익명블 → 노출 카페 → NB블)를 지킨다.
        self.assertEqual(plan.keywords[0]["keyword"], "분당리체안한의원")
        self.assertEqual(plan.keywords[-1]["keyword"], "용인여드름한의원")
        self.assertEqual(plan.aliases()["여드름한의원찾는기준3가지"], "여드름한의원 (브랜딩 칼럼)")
        self.assertIn("여드름 생활 관리법 (브랜딩 칼럼)", [item["keyword"] for item in plan.keywords])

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

    def test_uses_actual_blog_title_even_when_plan_section_is_cafe(self):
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
            ("분당여드름", ("blog", "ekdowna735"), outside.url),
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
                         [(when, url, {ranked: "1위"}, None)])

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

        from unittest import mock as _mock

        with _mock.patch("unified_rank_tracker.discover.cached_title",
                         return_value="리체안 이야기, 브랜딩 칼럼"):
            pool = plan_pool(plan, [date(2026, 12, 1)], channel_info, CONFIG, {"key": "riche"},
                             discover=fake_discover, discover_cafe=fake_cafe)
        self.assertIn(("blog", "ekdowna735", "11"), pool)
        self.assertEqual(pool[("blog", "ekdowna735", "11")].keyword, "리체안 이야기")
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

        def entries(keyword, *, strict=False):
            self.assertTrue(strict)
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


    def test_cross_exposure_and_stale_rows_reconcile_by_url(self):
        keywords = [
            {"keyword": "여드름한의원", "sections": ["본블로그", "익명블"]},
            {"keyword": "서현 여드름 피부과", "sections": ["본블로그"]},
            {"keyword": "서현 여드름", "sections": ["익명블"]},
            {"keyword": "수내여드름한의원", "sections": ["본블로그"]},
        ]
        path = write_plan(dict(PLAN, keywords=keywords))
        self.addCleanup(Path(path).unlink)
        day = date(2026, 12, 11)
        real = parse_target("https://blog.naver.com/ekdowna735/224502447120")
        anon = parse_target("https://blog.naver.com/hanisa_jysang/224507693651")
        old = parse_target("https://blog.naver.com/ekdowna735/223923969458")
        other_real = parse_target("https://blog.naver.com/ekdowna735/224504000000")
        foreign = parse_target("https://blog.naver.com/other/4")
        real_media, anon_media = "실명 블로그 / ekdowna735", "익명 블로그 / hanisa_jysang"
        today = DATALABELS.index("12/11") + 3
        old_cells = []
        for keyword, when, media, rank in [("여드름한의원", "12/03", real_media, "2위"),
                                           ("", "12/07", anon_media, "4위"),
                                           ("수내여드름한의원", "2025-07-06", real_media, "4위")]:
            cells = [keyword, when, media] + [""] * len(DATALABELS)
            cells[today] = rank
            old_cells.append(cells)
        fake = PlanFakeSheets(old_cells)
        fake.hyperlinks = lambda *_: {2: real.url, 3: anon.url, 4: old.url}
        client = self._client(path)
        config = {"clients": [client], **CONFIG}
        posts = {
            real.key: Post(date(2026, 12, 3), "여드름한의원", real, real_media, 0),
            anon.key: Post(date(2026, 12, 7), "서현 여드름", anon, anon_media, 0),
            other_real.key: Post(date(2026, 12, 4), "분당여드름", other_real, real_media, 0),
        }
        searches = []

        def entries(keyword, *, strict=False):
            self.assertTrue(strict)
            searches.append(keyword)
            if keyword == "여드름한의원":
                return [(other_real, "다른 타겟으로 발행한 같은 블로그 글", 3)]
            if keyword == "서현 여드름 피부과":
                return [(anon, "다른 타겟으로 발행한 익명 글", 5)]
            if keyword == "서현 여드름":
                return [(anon, "원래 타겟", 2)]
            return [(foreign, "다른 업체 글", 1)]

        with mock.patch("unified_rank_tracker.discover.cached_blog_post_date",
                        side_effect=lambda blog, log_no: {"223923969458": date(2025, 7, 6)}.get(log_no)), \
                mock.patch.object(tracker_main, "fetch_entries", side_effect=entries), \
                mock.patch.object(tracker_main, "plan_pool", return_value=posts):
            summary = tracker_main.run_client(client, config, day, fake, flow_args())
        self.assertEqual(searches, [item["keyword"] for item in keywords])
        self.assertEqual(summary["rows"], 4)
        self.assertEqual(summary["added"], 2)
        self.assertEqual([(r[0], r[1], r[today]) for r in fake.written()], [
            ("여드름한의원", "12/03", "미노출"), ("여드름한의원", "12/04", "3위"),
            ("서현 여드름 피부과", "12/07", "5위"), ("서현 여드름", "12/07", "2위"),
        ])


    def test_wrong_targets_are_removed_without_fabricating_ranks(self):
        keywords = [
            {"keyword": "여드름한의원", "sections": ["본블로그", "익명블"]},
            {"keyword": "분당여드름한의원", "sections": ["노출 카페"]},
            {"keyword": "수내여드름한의원", "sections": ["본블로그"]},
        ]
        path = write_plan(dict(PLAN, keywords=keywords))
        self.addCleanup(Path(path).unlink)
        day = date(2026, 12, 11)
        today = DATALABELS.index("12/11") + 3
        yesterday = DATALABELS.index("12/10") + 3
        links = [parse_target("https://blog.naver.com/" + value) for value in (
            "ekdowna735/224502447120", "hanisa_jysang/224507693651",
            "ekdowna735/223923969458", "ekdowna735/224500111111")]
        posts = {links[0].key: Post(date(2026, 12, 3), "여드름한의원", links[0], "", 0),
                 links[1].key: Post(date(2026, 12, 7), "분당여드름한의원", links[1], "", 0)}
        media = "실명 블로그 / ekdowna735"
        for skip in (False, True):
            with self.subTest(skip_collect=skip):
                cells = []
                for keyword, when in [("여드름한의원", "12/03"), ("", "12/07"),
                                      ("수내여드름한의원", "2025-07-06"), ("", "12/05")]:
                    row = [keyword, when, media] + [""] * len(DATALABELS)
                    row[today] = "오류"
                    cells.append(row)
                cells[-1][yesterday] = "7위"
                fake = PlanFakeSheets(cells)
                fake.hyperlinks = lambda *_: {i + 2: link.url for i, link in enumerate(links)}
                client = self._client(path)
                with mock.patch("unified_rank_tracker.discover.cached_blog_post_date", return_value=None), \
                        mock.patch.object(tracker_main, "fetch_entries",
                                       side_effect=tracker_main.BlockedError("HTTP 403")) as search,                         mock.patch.object(tracker_main, "plan_pool", return_value=posts),                         mock.patch.object(tracker_main, "cached_title", side_effect=lambda target: {
                            links[2].post: "수내역피부과 좁쌀여드름 압출 후",
                            links[3].post: "분당여드름한의원 알아보기",
                        }.get(target.post, "")):
                    summary = tracker_main.run_client(client, {"clients": [client], **CONFIG}, day,
                                                      fake, flow_args(skip_collect=skip, no_titles=False))
                self.assertEqual(search.call_count, 0 if skip else 3)
                self.assertEqual(summary["rank_status"], "skipped" if skip else "failed")
                self.assertEqual(bool(summary.get("error")), not skip)
                self.assertEqual([(r[0], r[1], r[today], r[yesterday]) for r in fake.written()], [
                    ("여드름한의원", "12/03", "오류", ""),
                    ("분당여드름한의원", "12/07", "" if skip else "오류", ""),
                    ("수내여드름한의원", "12/05", "오류", "7위"),
                ])


class PlannedPrefixAndCardTest(unittest.TestCase):
    def test_exact_plan_prefix_uses_whole_keyword_and_not_interior_words(self):
        from unified_rank_tracker.discover import derive_keyword

        candidates = ["서현 여드름", "서현 여드름 피부과", "수내 여드름 한의원", "여드름한의원"]
        for title, expected in [
            ("[안내] 수내여드름 한의원, 선택 기준", "수내 여드름 한의원"),
            ("서현 여드름피부과? 체크리스트", "서현 여드름 피부과"),
            ("수내역피부과 좁쌀여드름 압출 후", ""),
            ("분당여드름 한의원 고르는 법", ""),
            ("리체안의 여드름 한의원 관리 이야기", ""),
        ]:
            self.assertEqual(derive_keyword(title, target_keywords=candidates,
                                            planned_prefix_only=True), expected)

    def test_strict_cards_ignore_ambiguous_nested_and_hidden_links(self):
        from unified_rank_tracker import collector

        html = '''<div class="fds-ugc-ur-desk">
          <a href="https://blog.naver.com/example/1">글 1</a>
          <a href="https://blog.naver.com/example/2">글 2</a></div>
          <div class="fds-ugc-ur-desk">
            <div class="fds-ugc-ur-desk"><a href="https://blog.naver.com/example/9">추천 글</a></div>
            <a href="https://blog.naver.com/example/3">대표 글</a>
            <a hidden href="https://blog.naver.com/example/8">숨김 글</a>
            <a href="https://m.blog.naver.com/example/3">대표 글의 모바일 링크</a></div>'''
        with mock.patch.object(collector, "_fetch_html", return_value=html):
            entries = collector.fetch_entries("기획안 키워드", strict=True)
        self.assertEqual([(target.kind, target.post, rank) for target, _, rank in entries],
                         [("unknown", "", 1), ("blog", "3", 2)])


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


class RetryModeTest(unittest.TestCase):
    def _client(self, path):
        return {"key": "riche", "name": "리체안한의원", "sheet_id": "s", "renewal_day": 1,
                "keyword_plan": {"path": path}, "speakers": {"real": ["리체안"], "anon": []}}

    def _plan(self):
        keywords = [{"keyword": "여드름한의원", "sections": ["본블로그"]},
                    {"keyword": "분당여드름", "sections": ["본블로그"]},
                    {"keyword": "서현여드름", "sections": ["본블로그"]}]
        path = write_plan(dict(PLAN, keywords=keywords))
        self.addCleanup(Path(path).unlink)
        return path

    def test_blocked_probe_leaves_sheet_untouched(self):
        path = self._plan()

        class NoSheets:
            def __getattr__(self, name):
                raise AssertionError("차단된 실행이 시트를 건드림: " + name)

        client = self._client(path)
        with mock.patch.object(tracker_main, "fetch_entries",
                               side_effect=tracker_main.BlockedError("HTTP 403")) as search:
            summary = tracker_main.run_client(client, {"clients": [client], **CONFIG},
                                              date(2026, 12, 11), NoSheets(),
                                              flow_args(retry_mode=True))
        self.assertEqual(summary["rank_status"], "blocked_probe")
        self.assertEqual(search.call_count, 1)

    def test_progress_resumes_only_unchecked_keywords_and_keeps_ranks(self):
        path = self._plan()
        progress = str(Path(tempfile.gettempdir()) / f"rank-progress-test-{id(self)}")
        self.addCleanup(lambda: [p.unlink() for p in Path(progress).glob("*.json")])
        day = date(2026, 12, 11)
        today = DATALABELS.index("12/11") + 3
        link = parse_target("https://blog.naver.com/ekdowna735/224502447120")
        row = ["여드름한의원", "12/03", "실명 블로그 / ekdowna735"] + [""] * len(DATALABELS)
        row[today] = "오류"
        posts = {link.key: Post(date(2026, 12, 3), "여드름한의원", link, "", 0)}
        tracker_main.save_progress(progress, "riche", day, {"분당여드름"}, False)
        fake = PlanFakeSheets([row])
        fake.hyperlinks = lambda *_: {2: link.url}
        client = self._client(path)
        searches = []

        def entries(keyword, *, strict=False):
            searches.append(keyword)
            if keyword == "서현여드름":
                raise tracker_main.BlockedError("HTTP 403")
            if keyword == "여드름한의원":
                return [(link, "우리 글", 2)]
            return [(parse_target("https://blog.naver.com/other/1"), "남의 글", 1)]

        args = flow_args(retry_mode=True, only_errors=True, progress_dir=progress)
        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries), \
                mock.patch.object(tracker_main, "plan_pool", return_value=posts):
            summary = tracker_main.run_client(client, {"clients": [client], **CONFIG}, day, fake, args)
        # 확인 검색 1회 + 아직 못 본 키워드만(분당여드름은 이미 완료).
        self.assertEqual(searches, ["리체안한의원", "여드름한의원", "서현여드름"])
        self.assertEqual([(r[0], r[today]) for r in fake.written()], [("여드름한의원", "2위")])
        saved = tracker_main.load_progress(progress, "riche", day)
        self.assertEqual(saved["checked"], ["분당여드름", "여드름한의원"])
        self.assertFalse(saved["complete"])
        self.assertFalse(summary["complete"])

        searches.clear()
        fake2 = PlanFakeSheets([fake.written()[0]])
        fake2.hyperlinks = lambda *_: {2: link.url}
        entries_ok = lambda keyword, *, strict=False: (searches.append(keyword) or
                                                       [(parse_target("https://blog.naver.com/other/1"), "남의 글", 1)])
        with mock.patch.object(tracker_main, "fetch_entries", side_effect=entries_ok), \
                mock.patch.object(tracker_main, "plan_pool", return_value=posts):
            summary = tracker_main.run_client(client, {"clients": [client], **CONFIG}, day, fake2, args)
        self.assertEqual(searches, ["리체안한의원", "서현여드름"])
        self.assertTrue(summary["complete"])
        self.assertTrue(tracker_main.load_progress(progress, "riche", day)["complete"])

        with mock.patch.object(tracker_main, "fetch_entries") as search:
            summary = tracker_main.run_client(client, {"clients": [client], **CONFIG}, day,
                                              PlanFakeSheets([]), args)
        self.assertEqual(summary["rank_status"], "already_done")
        search.assert_not_called()


class PlanPublicationListTest(unittest.TestCase):
    def test_blog_list_uses_allowed_page_sizes(self):
        from unified_rank_tracker import discover

        calls = []

        def fake_get(url, *args, **kwargs):
            query = dict(item.split("=", 1) for item in url.split("?", 1)[1].split("&"))
            per, page = int(query["countPerPage"]), int(query["currentPage"])
            calls.append((per, page))
            start = (page - 1) * per
            posts = [{"logNo": str(1000 - n), "title": f"t{n}", "addDate": "2026. 12. 1."}
                     for n in range(start, min(start + per, 45))]
            return json.dumps({"resultCode": "S", "postList": posts})

        with mock.patch.object(discover, "_get", side_effect=fake_get):
            entries = discover.list_blog_entries("ekdowna735", count=60)
            short = discover.list_blog_entries("ekdowna735", count=12)
        self.assertEqual(calls, [(30, 1), (30, 2), (15, 1)])
        self.assertEqual(len(entries), 45)
        self.assertEqual(len({entry.log_no for entry in entries}), 45)
        self.assertEqual(len(short), 12)

    def test_bracketed_title_and_topic_alias_match_plan(self):
        from unified_rank_tracker.discover import derive_keyword

        keywords = ["분당리체안한의원", "여드름 생활 관리법", "익명 글쓰기", "분당한의원"]
        topics = ["익명으로 글을 쓰는 이유"]
        for title, expected in [
            ("[분당 리체안한의원 상지영 대표원장] 16년이라는 시간", "분당리체안한의원"),
            ("[여드름 생활관리법] 16년 차 한의사가 알려드립니다.", "여드름 생활 관리법"),
            ("16년 차 한의사가 익명으로 글을 쓰는 이유", "익명으로 글을 쓰는 이유"),
            ("[안내] 분당한의원 고르는 법", "분당한의원"),
            ("리체안 분당한의원 이야기", ""),
        ]:
            self.assertEqual(derive_keyword(title, target_keywords=keywords + topics,
                                            planned_prefix_only=True, topic_phrases=topics),
                             expected)

    def test_old_posts_are_not_targets_and_plan_posts_are(self):
        from unified_rank_tracker.plan import apply_plan_posts

        payload = dict(PLAN, keywords=[
            {"keyword": "서현역여드름한의원", "sections": ["본블로그"]},
            {"keyword": "여드름 한방 치료", "sections": ["익명블"],
             "posts": ["https://blog.naver.com/hanisa_jysang/224511609011"]},
        ])
        plan = load_plan(write_plan(payload))
        topic = Target("blog", "hanisa_jysang", "224511609011",
                       "https://blog.naver.com/hanisa_jysang/224511609011")
        pool = {topic.key: Post(date(2026, 12, 10), "", topic, "익명 블로그 / hanisa_jysang", 0)}
        apply_plan_posts(plan, pool)
        old = ExistingRow("서현역여드름한의원", date(2026, 9, 28), "실명 블로그 / ekdowna735",
                          {}, "https://blog.naver.com/ekdowna735/224400000000")
        rows = build_plan_rows(plan, [old], CONFIG, posts=pool, cycle_start=date(2026, 12, 1),
                               title_lookup=lambda target: "서현역여드름한의원, 고르는 기준")
        self.assertEqual([(r.keyword, r.channel is not None, r.url) for r in rows], [
            ("서현역여드름한의원", False, old.url),
            ("여드름 한방 치료", True, topic.url),
        ])


class RaonnuriPlanTest(unittest.TestCase):
    def test_cafe_posts_from_plan_start_become_targets(self):
        from datetime import timedelta

        from unified_rank_tracker.cafe import BoardArticle
        from unified_rank_tracker.cycle import cycle_dates, cycle_end, cycle_start
        from unified_rank_tracker.discover import discover_cafe_posts
        from unified_rank_tracker.main import load_config, pick_clients

        client = pick_clients(load_config(), "raonnuri")[0]
        start = cycle_start(date(2026, 12, 11), client["renewal_day"])
        self.assertEqual(start, date(2026, 12, 5))
        plan = load_plan(client["keyword_plan"]["path"], client_key="raonnuri",
                         cycle=f"{start.year}-{start.month:02d}")
        self.assertEqual(len(plan.keywords), 37)
        self.assertIn(norm_keyword("365라온누리치과 2주년 송년회 (브랜딩 칼럼)"),
                      plan.branding_keys())
        self.assertIn("365laonnuri", client["channel_ids"])
        official = next(c for c in plan.channels if c.channel_id == "365laonnuri")
        self.assertEqual(official.media, "실명 블로그")
        anon = [e for e in plan.keywords if "익명블" in e["sections"]]
        self.assertEqual(len(anon), 11)
        self.assertTrue(all(len(e.get("posts", [])) == 1 for e in anon))
        self.assertEqual([c.menu_id for c in plan.channels if c.kind == "cafe"], ["567"])
        dates = cycle_dates(start, cycle_end(start, client["renewal_day"]))
        lookback = client["post_lookback_days"]
        board = [
            BoardArticle("497632", "오산치과, 임플란트 상담 꼼꼼하게 해주는 곳 있을까요?", date(2026, 12, 1)),
            BoardArticle("498035", "오산 임플란트, 딱딱한 음식보다 무서운 건 'OO'입니다", date(2026, 12, 3)),
            BoardArticle("498370", "오산역 임플란트, 안 아픈 충치를 방치하면 위험합니다", date(2026, 12, 5)),
            BoardArticle("498746", "오산치과추천, 기저질환 60대 환자 전악 재건 사례", date(2026, 12, 8)),
            BoardArticle("499338", "뚜벅이 겨울 힐링여행, 어디 가면 좋을까요?", date(2026, 12, 11)),
        ]
        found = discover_cafe_posts(plan.cafe_boards(), set(), dates, [], CONFIG,
                                    fetcher=lambda club, menu: board,
                                    title_keywords=[e["keyword"] for e in plan.keywords],
                                    lookback_days=lookback,
                                    target_keywords_by_owner=plan.targets_by_owner())
        pool = {post.target.key: post for post in found}
        rows = build_plan_rows(plan, [], CONFIG, posts=pool,
                               cycle_start=dates[0] - timedelta(days=lookback))
        self.assertEqual(sorted((r.keyword, r.date.day) for r in rows), [
            ("오산역임플란트", 5), ("오산임플란트", 3), ("오산치과", 1), ("오산치과추천", 8),
        ])
        self.assertTrue(all(r.channel is not None for r in rows))

        from unified_rank_tracker.plan import apply_plan_posts

        blog = {"224494310955": date(2026, 11, 27), "224508305633": date(2026, 12, 8),
                "224511427859": date(2026, 12, 10),
                "224494419968": date(2026, 11, 27)}
        apply_plan_posts(plan, pool, date_lookup=lambda target, channel: blog.get(target.post))
        rows = build_plan_rows(plan, [], CONFIG, posts=pool,
                               cycle_start=dates[0] - timedelta(days=lookback))
        picked = {(r.keyword, r.date.day) for r in rows if r.channel is not None}
        self.assertTrue({("익명블 재개 글 (브랜딩 칼럼)", 27), ("오산전체임플란트", 8),
                         ("오산 앞니 크라운", 10), ("임플란트 즉시 식립 (브랜딩 칼럼)", 27)} <= picked)
        self.assertIn(norm_keyword("임플란트 즉시 식립 (브랜딩 칼럼)"), plan.branding_keys())


class OngyeolPlanTest(unittest.TestCase):
    def test_reads_ongyeol_plan(self):
        from unified_rank_tracker.main import load_config, pick_clients

        client = pick_clients(load_config(), "ongyeol")[0]
        plan = load_plan(client["keyword_plan"]["path"], client_key="ongyeol", cycle="2026-12")
        self.assertEqual(len(plan.keywords), 40)
        self.assertEqual({(c.channel_id, c.menu_id) for c in plan.channels if c.kind == "cafe"},
                         {("cjyeonsu", "963"), ("fncad", "569")})
        self.assertEqual(plan.aliases()[norm_keyword("내가 익명으로 글을 쓰는 이유")],
                         "익명으로 글을 쓰는 이유 (브랜딩 칼럼)")
        self.assertEqual(plan.branding_keys(), {norm_keyword(text + " (브랜딩 칼럼)") for text in (
            "임플란트 보증기간", "마취 프로토콜", "익명으로 글을 쓰는 이유", "삼성 임직원분들께 드리는 편지")})
        self.assertEqual(plan.aliases()[norm_keyword("망포역임플란트")], "망포역임플란트")

    def test_unplanned_keywords_are_dropped_even_with_history(self):
        from unified_rank_tracker.archive import Row
        from unified_rank_tracker.main import finish_plan_rows

        plan = load_plan(write_plan(PLAN))
        day = date(2026, 12, 11)
        rows = [Row("망포역임플란트", date(2026, 12, 4), "실명 블로그", "https://blog.naver.com/x/1",
                    {date(2026, 12, 9): "1위"}),
                Row("분당여드름", date(2026, 12, 4), "익명 카페", "https://cafe.naver.com/fncad/2",
                    {date(2026, 12, 9): "2위"})]
        kept = finish_plan_rows(plan, rows, set(), day, full_run=True, keep_current_ranks=True)
        self.assertEqual([row.keyword for row in kept], ["분당여드름"])

    def test_branding_rows_go_last_without_ranks(self):
        from unified_rank_tracker.archive import Row
        from unified_rank_tracker.main import finish_plan_rows

        payload = json.loads(json.dumps(PLAN))
        payload["keywords"].insert(0, {"keyword": "마취 프로토콜", "sections": ["본블로그"],
                                        "published": True, "branding": True})
        plan = load_plan(write_plan(payload))
        label = "마취 프로토콜 (브랜딩 칼럼)"
        day = date(2026, 12, 11)
        ranks = {date(2026, 12, 10): "1위"}
        rows = [Row(label, date(2026, 12, 4), "실명 블로그", "https://blog.naver.com/ekdowna735/1",
                    dict(ranks), channel=("blog", "ekdowna735")),
                Row(label, date(2026, 12, 7), "실명 블로그", "https://blog.naver.com/daptimex12/2",
                    dict(ranks)),
                Row("분당여드름", date(2026, 12, 4), "익명 카페", "https://cafe.naver.com/fncad/3",
                    dict(ranks), channel=("cafe", "fncad"))]
        kept = finish_plan_rows(plan, rows, set(), day, full_run=True, keep_current_ranks=True)
        self.assertEqual([(row.keyword, row.url[-1]) for row in kept],
                         [("분당여드름", "3"), (label, "1")])
        self.assertEqual(kept[1].ranks, {})

    def test_cross_rows_before_cycle_are_dropped(self):
        from unified_rank_tracker.archive import Row
        from unified_rank_tracker.main import finish_plan_rows

        plan = load_plan(write_plan(PLAN))
        day = date(2026, 12, 11)
        rows = [Row("분당여드름", date(2026, 8, 28), "실명 블로그", "https://blog.naver.com/ekdowna735/1",
                    {date(2026, 12, 10): "2위"}),
                Row("분당여드름", date(2026, 12, 7), "실명 블로그", "https://blog.naver.com/daptimex12/2",
                    {date(2026, 12, 10): "3위"})]
        kept = finish_plan_rows(plan, rows, set(), day, full_run=True, keep_current_ranks=True,
                                cycle_start=date(2026, 12, 1))
        self.assertEqual([row.url[-1] for row in kept], ["2"])

    def test_old_post_found_in_search_is_not_added(self):
        from types import SimpleNamespace

        from unified_rank_tracker.main import record_plan_results

        plan = load_plan(write_plan(PLAN))
        old = Target("blog", "ekdowna735", "1", "https://blog.naver.com/ekdowna735/1")
        new = Target("blog", "ekdowna735", "2", "https://blog.naver.com/ekdowna735/2")
        findings = {old.key: SimpleNamespace(target=old, rank=2, text="",
                                             post=Post(date(2026, 8, 28), "", old, "실명 블로그", 0)),
                    new.key: SimpleNamespace(target=new, rank=3, text="",
                                             post=Post(date(2026, 12, 7), "", new, "실명 블로그", 0))}
        rows = []
        summary = {"ranked": 0, "added": 0}
        added = record_plan_results(plan, "분당여드름", rows, [], findings, CONFIG, {},
                                    date(2026, 12, 11), summary, cycle_start=date(2026, 12, 1))
        self.assertEqual(added, 1)
        self.assertEqual([row.url for row in rows], [new.url])

    def test_existing_blog_row_date_is_refreshed(self):
        plan = load_plan(write_plan(PLAN))
        old = ExistingRow("분당여드름", date(2026, 12, 10), "실명 블로그 / ekdowna735",
                          {date(2026, 12, 9): "2위"}, "https://blog.naver.com/ekdowna735/224393296731")
        rows = build_plan_rows(plan, [old], CONFIG, posts={},
                               date_lookup=lambda target, channel: date(2026, 10, 2),
                               refresh_blog_dates=True)
        self.assertEqual(rows[0].date, date(2026, 10, 2))
        rows = build_plan_rows(plan, [old], CONFIG, posts={},
                               date_lookup=lambda target, channel: date(2026, 10, 2))
        self.assertEqual(rows[0].date, date(2026, 12, 10))


class TitleKeywordTest(unittest.TestCase):
    def test_unplanned_own_blog_posts_get_title_keywords(self):
        from unified_rank_tracker.discover import derive_keyword
        from unified_rank_tracker.plan import add_title_keywords

        plan = load_plan(write_plan(PLAN))
        titles = {"1": "삼성 임직원분들께 드리는 편지 - 대표원장 배상원",
                  "2": "수내여드름한의원, 고르는 기준",
                  "3": "분당여드름 이야기"}
        pool = {}
        for no, when in (("1", 11), ("2", 4), ("3", 5)):
            target = Target("blog", "ekdowna735", no, f"https://blog.naver.com/ekdowna735/{no}")
            keyword = derive_keyword(titles[no], target_keywords=["분당여드름", "수내여드름한의원"],
                                     planned_prefix_only=True)
            pool[target.key] = Post(date(2026, 12, when), keyword, target, "", 0)
        cafe = Target("cafe", "fncad", "9", "https://cafe.naver.com/fncad/9")
        pool[cafe.key] = Post(date(2026, 12, 6), "", cafe, "", 0)
        added = add_title_keywords(plan, pool, title_lookup=lambda target: titles[target.post])
        self.assertEqual(added, ["삼성 임직원분들께 드리는 편지"])
        self.assertEqual(plan.keywords[-1]["sections"], ["본블로그"])
        self.assertEqual(pool[("blog", "ekdowna735", "1")].keyword, "삼성 임직원분들께 드리는 편지")
        self.assertEqual(pool[("blog", "ekdowna735", "2")].keyword, "수내여드름한의원")
        self.assertEqual(pool[cafe.key].keyword, "")
        rows = build_plan_rows(plan, [], CONFIG, posts=pool)
        self.assertIn(("삼성 임직원분들께 드리는 편지", ("blog", "ekdowna735")),
                      [(row.keyword, row.channel) for row in rows])
