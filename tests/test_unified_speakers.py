import json
import unittest
from datetime import date

from unified_rank_tracker.channels import channel_config
from unified_rank_tracker.discover import BlogEntry, discover_posts
from unified_rank_tracker.main import mixed_media
from unified_rank_tracker.master import Channel, media_config
from unified_rank_tracker.media import media_label, parse_target
from unified_rank_tracker.speakers import (
    speaker_class,
    speaker_phrases,
    speaker_reason,
)

DATES = [date(2026, 12, day) for day in range(1, 32)]


def entry(log_no, title, day=9, blog="abritaa"):
    return BlogEntry(blog_id=blog, log_no=str(log_no), title=title, date=date(2026, 12, day),
                     url=f"https://blog.naver.com/{blog}/{log_no}")


class SpeakerClassTest(unittest.TestCase):
    REAL = ["365온결", "온결치과", "배원장", "꼼꼼한 배원장"]
    ANON = ["유쾌한 한의사"]

    def test_real_speaker_is_real(self):
        for text in ("[365온결치과] 망포 임플란트 안내",
                     "안녕하세요 꼼꼼한 배원장입니다",
                     "온결치과 다녀온 후기"):
            self.assertEqual(speaker_class(text, self.REAL, self.ANON), "실명")

    def test_anon_speaker_is_anon(self):
        self.assertEqual(speaker_class("유쾌한 한의사가 알려드립니다", self.REAL, self.ANON), "익명")

    def test_no_speaker_is_anon(self):
        self.assertEqual(speaker_class("망포 임플란트 다녀왔어요", self.REAL, self.ANON), "익명")

    def test_real_wins_over_anon(self):
        self.assertEqual(speaker_class("유쾌한 한의사, 이비안 원장입니다", ["이비안"], self.ANON), "실명")

    def test_unreadable_text_has_no_class(self):
        self.assertEqual(speaker_class("", self.REAL, self.ANON), "")
        self.assertEqual(speaker_class("   ", self.REAL, self.ANON), "")

    def test_spaces_are_ignored(self):
        self.assertEqual(speaker_class("꼼꼼한배원장의 임플란트", ["꼼꼼한 배원장"]), "실명")

    def test_reason_names_the_hit(self):
        self.assertIn("365온결", speaker_reason("365온결 글", self.REAL, self.ANON))
        self.assertIn("유쾌한 한의사", speaker_reason("유쾌한 한의사 글", self.REAL, self.ANON))
        self.assertEqual(speaker_reason("그냥 글", self.REAL, self.ANON), "화자 없음")
        self.assertEqual(speaker_reason("", self.REAL, self.ANON), "글자 없음")


class SpeakerPhrasesTest(unittest.TestCase):
    def test_explicit_speakers_are_used(self):
        client = {"brands": ["365온결", "꼼꼼한 배원장"],
                  "speakers": {"real": ["365온결", "배원장"], "anon": ["꼼꼼한 배원장"]}}
        self.assertEqual(speaker_phrases(client),
                         {"real": ["365온결", "배원장"], "anon": ["꼼꼼한 배원장"]})

    def test_brands_fallback_drops_anon_speakers(self):
        client = {"brands": ["이비안", "유쾌한 한의사"],
                  "speakers": {"anon": ["유쾌한 한의사"]}}
        self.assertEqual(speaker_phrases(client),
                         {"real": ["이비안"], "anon": ["유쾌한 한의사"]})

    def test_one_letter_phrases_are_dropped(self):
        self.assertEqual(speaker_phrases({"brands": ["A", "송하림"]}),
                         {"real": ["송하림"], "anon": []})

    def test_clients_json_has_speakers_for_every_client(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "unified_rank_tracker" / "clients.json"
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
        for client in config["clients"]:
            speakers = speaker_phrases(client)
            self.assertTrue(speakers["real"], client["key"])


class LabelTest(unittest.TestCase):
    CONFIG = {"blog_types": {}, "cafe_names": {"fncad": "죽본맘"},
              "mixed_blog_ids": ["abritaa"], "mixed_cafe_ids": ["fncad"]}

    def test_mixed_blog_uses_auto_class(self):
        target = parse_target("https://blog.naver.com/abritaa/1")
        self.assertEqual(media_label(target, self.CONFIG, auto="실명"), "실명 블로그 / abritaa")
        self.assertEqual(media_label(target, self.CONFIG, auto="익명"), "익명 블로그 / abritaa")
        self.assertEqual(media_label(target, self.CONFIG), "블로그 / abritaa")

    def test_mixed_cafe_uses_korean_name(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        self.assertEqual(media_label(target, self.CONFIG, auto="익명"), "익명 카페 / 죽본맘")

    def test_auto_is_ignored_for_fixed_channel(self):
        target = parse_target("https://blog.naver.com/drfenfox/1")
        config = dict(self.CONFIG, blog_types={"drfenfox": "익명 블로그"})
        self.assertEqual(media_label(target, config, auto="실명"), "익명 블로그 / drfenfox")

    def test_declared_class_beats_auto(self):
        target = parse_target("https://blog.naver.com/abritaa/1")
        self.assertEqual(media_label(target, self.CONFIG, declared="익명 블로그", auto="실명"),
                         "익명 블로그 / abritaa")


class ConfigMixedTest(unittest.TestCase):
    def test_master_mixed_media_is_marked_and_static_type_dropped(self):
        channels = [Channel(owner="daptimex12", kind="blog", mode="공용", media="실명/익명 혼합"),
                    Channel(owner="365ongyeol", kind="blog", mode="전용", media="실명 블로그"),
                    Channel(owner="fncad", kind="cafe", name="죽본맘", mode="공용",
                            media="실명/익명 혼합")]
        base = {"blog_types": {"daptimex12": "익명 블로그"}, "cafe_names": {}}
        config = media_config(channels, base)
        self.assertEqual(config["mixed_blog_ids"], ["daptimex12"])
        self.assertEqual(config["mixed_cafe_ids"], ["fncad"])
        self.assertNotIn("daptimex12", config["blog_types"])
        self.assertEqual(config["blog_types"]["365ongyeol"], "실명 블로그")

    def test_declared_channels_mark_mixed_too(self):
        declared = [{"kind": "블로그", "id": "abritaa", "mode": "공용",
                     "media": "실명/익명 혼합", "brands": ""}]
        info = channel_config(declared, {"blog_types": {"abritaa": "익명 블로그"}})
        self.assertEqual(info["config"]["mixed_blog_ids"], ["abritaa"])
        self.assertNotIn("abritaa", info["config"]["blog_types"])


class MixedMediaTest(unittest.TestCase):
    SPEAKERS = {"real": ["365온결", "꼼꼼한 배원장"], "anon": ["유쾌한 한의사"]}
    CONFIG = {"mixed_blog_ids": ["abritaa"], "mixed_cafe_ids": ["fncad"],
              "cafe_names": {"fncad": "죽본맘"}, "blog_types": {}, "cafe_types": {}}

    def test_blank_row_gets_class_from_snippet(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        self.assertEqual(mixed_media(target, self.CONFIG, self.SPEAKERS,
                                     "365온결치과 임플란트 후기", "카페 / 죽본맘"),
                         "실명 카페 / 죽본맘")
        self.assertEqual(mixed_media(target, self.CONFIG, self.SPEAKERS,
                                     "망포 임플란트 다녀왔어요", "카페 / 죽본맘"),
                         "익명 카페 / 죽본맘")

    def test_existing_class_is_kept(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        self.assertEqual(mixed_media(target, self.CONFIG, self.SPEAKERS,
                                     "365온결 후기", "익명 카페 / 죽본맘"),
                         "익명 카페 / 죽본맘")

    def test_fixed_channel_and_empty_text_keep_label(self):
        fixed = parse_target("https://blog.naver.com/365ongyeol/1")
        self.assertEqual(mixed_media(fixed, self.CONFIG, self.SPEAKERS,
                                     "365온결 글", "실명 블로그 / 365ongyeol"),
                         "실명 블로그 / 365ongyeol")
        target = parse_target("https://blog.naver.com/abritaa/1")
        self.assertEqual(mixed_media(target, self.CONFIG, self.SPEAKERS, "", "블로그 / abritaa"),
                         "블로그 / abritaa")


class DiscoverMixedTest(unittest.TestCase):
    CONFIG = {"blog_types": {}, "cafe_names": {}, "mixed_blog_ids": ["abritaa", "shinederma11"],
              "speakers": {"real": ["365온결", "꼼꼼한 배원장", "샤인더마"],
                           "anon": ["유쾌한 한의사"]}}

    def fetcher(self, table):
        def fetch(blog_id, count=20, page=1):
            return [BlogEntry(blog_id=blog_id, log_no=str(item["log"]), title=item["title"],
                              date=item["date"],
                              url=f"https://blog.naver.com/{blog_id}/{item['log']}")
                    for item in table.get(blog_id, [])]
        return fetch

    def test_mixed_shared_blog_gets_real_or_anon_label(self):
        table = {"abritaa": [
            {"log": 1, "title": "망포 임플란트 후기", "date": date(2026, 12, 8)},
            {"log": 2, "title": "망포치과 다녀왔어요", "date": date(2026, 12, 8)},
        ]}
        bodies = {"1": "안녕하세요 꼼꼼한 배원장입니다", "2": "망포에서 다녀온 기록"}
        channels = [Channel(owner="abritaa", kind="blog", mode="공용", media="실명/익명 혼합")]
        posts = discover_posts(channels, set(), DATES, [], self.CONFIG,
                               brands=["365온결", "꼼꼼한 배원장"], other_brands=["샤인더마"],
                               no_speaker=True, core_keywords=["망포"],
                               fetcher=self.fetcher(table),
                               body_fetcher=lambda blog, log: bodies.get(log, ""))
        labels = {post.target.post: post.media for post in posts}
        self.assertEqual(labels["1"], "실명 블로그 / abritaa")
        self.assertEqual(labels["2"], "익명 블로그 / abritaa")

    def test_mixed_exclusive_blog_reads_body_for_class(self):
        table = {"shinederma11": [
            {"log": 5, "title": "12월 이벤트 안내", "date": date(2026, 12, 7)},
        ]}
        channels = [Channel(owner="shinederma11", kind="blog", mode="전용",
                            media="실명/익명 혼합")]
        posts = discover_posts(channels, set(), DATES, [], self.CONFIG,
                               brands=["샤인더마"], fetcher=self.fetcher(table),
                               body_fetcher=lambda blog, log: "샤인더마의원 전도영 원장입니다")
        self.assertEqual(posts[0].media, "실명 블로그 / shinederma11")

    def test_mixed_without_readable_text_keeps_default_label(self):
        table = {"shinederma11": [
            {"log": 3, "title": "", "date": date(2026, 12, 8)},
        ]}
        channels = [Channel(owner="shinederma11", kind="blog", mode="전용",
                            media="실명/익명 혼합")]
        posts = discover_posts(channels, set(), DATES, [], self.CONFIG,
                               fetcher=self.fetcher(table),
                               body_fetcher=lambda blog, log: "")
        self.assertEqual(posts[0].media, "블로그 / shinederma11")

    def test_fixed_channel_keeps_its_class(self):
        table = {"365ongyeol": [
            {"log": 4, "title": "망포 임플란트 후기", "date": date(2026, 12, 8)},
        ]}
        channels = [Channel(owner="365ongyeol", kind="blog", mode="전용", media="실명 블로그")]
        config = dict(self.CONFIG, blog_types={"365ongyeol": "실명 블로그"})
        posts = discover_posts(channels, set(), DATES, [], config, fetcher=self.fetcher(table))
        self.assertEqual(posts[0].media, "실명 블로그 / 365ongyeol")


if __name__ == "__main__":
    unittest.main()
