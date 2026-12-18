import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from unified_rank_tracker import discover
from unified_rank_tracker.discover import (
    BlogEntry,
    classify,
    clean_title,
    decode_title,
    derive_keyword,
    discover_posts,
    parse_add_date,
)
from unified_rank_tracker.master import Channel

DATES = [date(2026, 12, day) for day in range(1, 32)]
CONFIG = {"blog_types": {"365ongyeol": "실명 블로그"}, "cafe_names": {"fncad": "죽본맘"}}


def entry(log_no, title, day=9, blog="365ongyeol"):
    return BlogEntry(blog_id=blog, log_no=str(log_no), title=title, date=date(2026, 12, day),
                     url=f"https://blog.naver.com/{blog}/{log_no}")


class TitleTest(unittest.TestCase):
    def test_decode_percent_and_plus(self):
        self.assertEqual(decode_title("%EB%A7%9D%ED%8F%AC+%EC%9E%84%ED%94%8C%EB%9E%80%ED%8A%B8"),
                         "망포 임플란트")
        self.assertEqual(decode_title("그냥 제목"), "그냥 제목")

    def test_parse_add_date(self):
        self.assertEqual(parse_add_date("2026. 12. 8."), date(2026, 12, 8))
        self.assertEqual(parse_add_date("2026. 1. 2."), date(2026, 1, 2))
        self.assertIsNone(parse_add_date("언젠가"))

    def test_parse_add_date_reads_relative_time(self):
        now = datetime(2026, 12, 11, 11, 0, tzinfo=timezone(timedelta(hours=9)))
        self.assertEqual(parse_add_date("3시간 전", now=now), date(2026, 12, 11))
        self.assertEqual(parse_add_date("22시간 전", now=now), date(2026, 12, 10))
        self.assertEqual(parse_add_date("2일 전", now=now), date(2026, 12, 9))
        self.assertEqual(parse_add_date("5분 전", now=now), date(2026, 12, 11))

    def test_clean_title_drops_brackets_and_emoji(self):
        self.assertEqual(clean_title("[365온결치과 배상원 대표원장] 누군가의 행복한 한 끼 🍚"),
                         "누군가의 행복한 한 끼")

    def test_derive_keyword_prefers_known_keyword(self):
        self.assertEqual(derive_keyword("수원 수면임플란트, 걱정이 이만저만이 아닌 분들께",
                                        ["수원 수면임플란트", "망포치과"]),
                         "수원 수면임플란트")

    def test_derive_keyword_uses_title_head(self):
        self.assertEqual(derive_keyword("망포 임플란트 치과, 체크리스트 3가지"), "망포 임플란트 치과")
        self.assertEqual(derive_keyword("[마취프로토콜] 치과 공포증을 덜어드리는 법"),
                         "치과 공포증을 덜어드리는 법")

    def test_derive_keyword_is_short(self):
        keyword = derive_keyword("가" * 60)
        self.assertLessEqual(len(keyword), 30)


class BlogPaginationTest(unittest.TestCase):
    @staticmethod
    def page(blog_id, count, page):
        start = (page - 1) * count
        return [entry(i, "분당피부한의원", day=4, blog=blog_id)
                for i in range(start + 1, min(start + count, 115) + 1)]

    def test_logical_pages_are_contiguous_even_when_api_page_size_differs(self):
        with mock.patch.object(discover, "_list_page", side_effect=self.page):
            for size in (12, 30, 40, 60):
                with self.subTest(size=size):
                    posts = [item for page in range(1, 115 // size + 3)
                             for item in discover.list_blog_entries("daptimex12", size, page)]
                    self.assertEqual([int(item.log_no) for item in posts], list(range(1, 116)))

    def test_dap_publication_date_found_between_logical_pages(self):
        discover.clear_cache()
        self.addCleanup(discover.clear_cache)
        with mock.patch.object(discover, "_list_page", side_effect=self.page), \
                mock.patch.object(discover, "_get", side_effect=AssertionError("unexpected post lookup")):
            for log_no in ("41", "60", "101", "115"):
                self.assertEqual(discover.cached_blog_post_date("daptimex12", log_no), date(2026, 12, 4))


class ClassifyTest(unittest.TestCase):
    def test_exclusive_channel_is_ours_without_body(self):
        ours, reason, body = classify(entry(1, "아무 제목"), is_exclusive=True,
                                      brands=["365온결"], other_brands=["샤인더마"],
                                      no_speaker=True, core_keywords=["망포"], fetch_body=False)
        self.assertTrue(ours)
        self.assertEqual(reason, "전용 채널")
        self.assertEqual(body, "")

    def test_shared_channel_title_brand(self):
        ours, reason, _ = classify(entry(1, "꼼꼼한 배원장이 알려주는 임플란트"), is_exclusive=False,
                                   brands=["꼼꼼한 배원장"], other_brands=["샤인더마"],
                                   no_speaker=True, core_keywords=["임플란트"], fetch_body=False)
        self.assertTrue(ours)
        self.assertIn("화자", reason)

    def test_shared_channel_other_client_brand_is_not_ours(self):
        ours, reason, _ = classify(entry(1, "샤인더마 리프팅 후기"), is_exclusive=False,
                                   brands=["365온결"], other_brands=["샤인더마"],
                                   no_speaker=True, core_keywords=["임플란트"], fetch_body=False)
        self.assertFalse(ours)
        self.assertIn("다른 업체", reason)

    def test_shared_channel_no_speaker_needs_core_keyword(self):
        entry_ = entry(1, "망포 임플란트 다녀왔어요")
        ours, reason, _ = classify(entry_, is_exclusive=False, brands=["365온결"],
                                   other_brands=["샤인더마"], no_speaker=True,
                                   core_keywords=["망포"], fetch_body=False)
        self.assertTrue(ours)
        self.assertIn("화자 없음", reason)
        ours, _, _ = classify(entry(2, "요즘 읽은 책"), is_exclusive=False, brands=["365온결"],
                              other_brands=[], no_speaker=True, core_keywords=["망포"],
                              fetch_body=False)
        self.assertFalse(ours)


class DiscoverTest(unittest.TestCase):
    def setUp(self):
        self.body_calls = []

    def fake_fetcher(self, table):
        def fetch(blog_id, count=20, page=1):
            return [BlogEntry(blog_id=blog_id, log_no=str(item["log"]), title=item["title"],
                              date=item["date"],
                              url=f"https://blog.naver.com/{blog_id}/{item['log']}")
                    for item in table.get(blog_id, [])]
        return fetch

    def test_only_cycle_posts_and_known_urls_are_skipped(self):
        table = {"365ongyeol": [
            {"log": 1, "title": "망포 임플란트 치과", "date": date(2026, 12, 8)},
            {"log": 2, "title": "이미 시트에 있는 글", "date": date(2026, 12, 5)},
            {"log": 3, "title": "지난달 글", "date": date(2026, 11, 20)},
        ]}
        channels = [Channel(owner="365ongyeol", kind="blog", mode="전용")]
        known = {("blog", "365ongyeol", "2")}
        posts = discover_posts(channels, known, DATES, ["수원 수면임플란트"], CONFIG,
                               fetcher=self.fake_fetcher(table))
        self.assertEqual([post.target.post for post in posts], ["1"])
        self.assertEqual(posts[0].keyword, "망포 임플란트 치과")
        self.assertEqual(posts[0].date, date(2026, 12, 8))
        self.assertEqual(posts[0].media, "실명 블로그 / 365ongyeol")

    def test_shared_blog_uses_body_to_pick_client(self):
        table = {"daptimex12": [
            {"log": 11, "title": "망포 임플란트 후기", "date": date(2026, 12, 7)},
            {"log": 12, "title": "샤인더마 후기", "date": date(2026, 12, 7)},
            {"log": 13, "title": "오늘의 기록", "date": date(2026, 12, 6)},
            {"log": 14, "title": "다른 기록", "date": date(2026, 12, 6)},
        ]}
        bodies = {"11": "안녕하세요, 꼼꼼한 배원장입니다. 임플란트 안내",
                  "13": "안녕하세요, 에시르 원장입니다.",
                  "14": "읽은 책 정리"}
        channels = [Channel(owner="daptimex12", kind="blog", mode="공용", media="익명 블로그")]
        posts = discover_posts(channels, set(), DATES, [], CONFIG,
                               brands=["꼼꼼한 배원장"], other_brands=["샤인더마", "에시르"],
                               no_speaker=True, core_keywords=["망포"],
                               fetcher=self.fake_fetcher(table),
                               body_fetcher=lambda blog, log: bodies.get(log, ""))
        # 제목에 다른 업체 화자가 있으면 본문을 읽지 않고 건너뛰고,
        # 본문에 우리 화자가 있으면 우리 글로, 다른 업체 화자가 있으면 남의 글로 본다.
        self.assertEqual([post.target.post for post in posts], ["11"])
        self.assertEqual(posts[0].media, "블로그 / daptimex12")

    def test_cafe_channels_are_skipped(self):
        channels = [Channel(owner="fncad", kind="cafe", name="죽본맘", mode="공용")]
        posts = discover_posts(channels, set(), DATES, [], CONFIG, fetcher=self.fake_fetcher({}))
        self.assertEqual(posts, [])

    def test_shared_blog_is_listed_once_for_many_clients(self):
        discover.clear_cache()
        calls = []

        def fake_list(blog_id, count=20, page=1):
            calls.append(blog_id)
            return [BlogEntry(blog_id=blog_id, log_no="1", title="망포 임플란트",
                              date=date(2026, 12, 5),
                              url=f"https://blog.naver.com/{blog_id}/1")]

        channel = Channel(owner="daptimex12", kind="blog", mode="공용")
        with mock.patch.object(discover, "list_blog_entries", side_effect=fake_list), \
                mock.patch.object(discover, "post_text", return_value=""):
            for _ in range(3):
                discover.discover_posts([channel], set(), DATES, [], CONFIG,
                                        no_speaker=False)
        self.assertEqual(calls, ["daptimex12"])
        discover.clear_cache()

    def test_max_new_limits_rows(self):
        table = {"365ongyeol": [
            {"log": n, "title": f"망포 {n}", "date": date(2026, 12, 1)} for n in range(1, 8)
        ]}
        channels = [Channel(owner="365ongyeol", kind="blog", mode="전용")]
        posts = discover_posts(channels, set(), DATES, [], CONFIG, max_new=3,
                               fetcher=self.fake_fetcher(table))
        self.assertEqual(len(posts), 3)


if __name__ == "__main__":
    unittest.main()
