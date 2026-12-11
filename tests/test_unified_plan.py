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
    def test_makes_one_row_per_keyword_and_channel(self):
        plan = load_plan(write_plan(PLAN))
        rows = build_plan_rows(plan, [], CONFIG)
        self.assertEqual(len(rows), 6)
        self.assertEqual([row.keyword for row in rows],
                         ["분당여드름"] * 3 + ["수내여드름한의원"] * 3)
        self.assertEqual([row.channel for row in rows],
                         [("blog", "ekdowna735"), ("blog", "hanisa_jysang"), ("cafe", "fncad")] * 2)
        self.assertEqual(rows[0].media, "실명 블로그 / ekdowna735")
        self.assertEqual(rows[2].media, "익명 카페 / 죽본맘")
        self.assertEqual(rows[2].ranks, {})

    def test_carries_past_ranks_and_link_by_media(self):
        plan = load_plan(write_plan(PLAN))
        existing = [
            ExistingRow("분당여드름", date(2026, 12, 7), "익명 카페 / 죽본맘",
                        {date(2026, 12, 10): "3위"}, "https://cafe.naver.com/fncad/498561"),
        ]
        rows = build_plan_rows(plan, existing, CONFIG)
        cafe_row = rows[2]
        self.assertEqual(cafe_row.ranks, {date(2026, 12, 10): "3위"})
        self.assertEqual(cafe_row.url, "https://cafe.naver.com/fncad/498561")
        self.assertEqual(cafe_row.date, date(2026, 12, 7))
        self.assertIsNotNone(cafe_row.target)
        # 다른 매체 줄은 지난 값이 없다.
        self.assertEqual(rows[0].ranks, {})

    def test_keeps_rows_outside_plan_when_they_have_ranks(self):
        plan = load_plan(write_plan(PLAN))
        existing = [
            ExistingRow("옛 키워드", date(2026, 12, 3), "실명 블로그 / ekdowna735",
                        {date(2026, 12, 9): "6위"}, "https://blog.naver.com/ekdowna735/1"),
        ]
        rows = build_plan_rows(plan, existing, CONFIG)
        self.assertEqual(rows[-1].keyword, "옛 키워드")
        self.assertEqual(rows[-1].ranks, {date(2026, 12, 9): "6위"})

    def test_row_order_matches_keyword_order_of_plan(self):
        plan = load_plan(write_plan(PLAN))
        rows = build_plan_rows(plan, [], CONFIG)
        self.assertEqual(norm_keyword(rows[0].keyword), "분당여드름")
        self.assertEqual(norm_keyword(rows[-1].keyword), "수내여드름한의원")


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
        path = write_plan(PLAN)
        fake = PlanFakeSheets([])
        client = self._client(path)
        config = {"clients": [client], **CONFIG}
        day = date(2026, 12, 11)
        cafe_post = Post(date(2026, 12, 7), "분당여드름",
                         Target("cafe", "fncad", "499316", "u2"), "익명 카페 / 죽본맘", 0)
        posts = {
            ("blog", "ekdowna735", "11"): Post(date(2026, 12, 3), "분당여드름",
                                               Target("blog", "ekdowna735", "11", "u1"),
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
        self.assertEqual(summary["rows"], 6)
        rows = fake.written()
        self.assertEqual([row[0] for row in rows],
                         ["분당여드름"] * 3 + ["수내여드름한의원"] * 3)
        self.assertEqual([row[2] for row in rows],
                         ["실명 블로그 / ekdowna735", "익명 블로그 / hanisa_jysang",
                          "익명 카페 / 죽본맘"] * 2)
        today = DATALABELS.index("12/11") + 3
        self.assertEqual([row[today] for row in rows[:3]], ["2위", "미노출", "6위"])
        self.assertEqual([row[today] for row in rows[3:]], ["미노출"] * 3)
        self.assertEqual(rows[0][1], "12/03")
        self.assertEqual(rows[2][1], "12/07")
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
