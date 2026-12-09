import unittest

from unified_rank_tracker.media import (
    MEDIA_CLASSES,
    canonical_target,
    channel_label,
    media_keys,
    media_label,
    normalize_class,
    parse_target,
    same_media,
    same_target,
)

CONFIG = {
    "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
    "cafe_names": {"cjyeonsu": "충주시닷컴", "fncad": "죽본맘"},
}


class MediaTest(unittest.TestCase):
    def test_blog_forms(self):
        for url in (
            "https://blog.naver.com/365ongyeol/224507649230",
            "https://m.blog.naver.com/365ongyeol/224507649230?tab=1",
            "https://blog.naver.com/PostView.naver?blogId=365ongyeol&logNo=224507649230&categoryNo=1",
        ):
            target = parse_target(url)
            self.assertEqual((target.kind, target.owner, target.post),
                             ("blog", "365ongyeol", "224507649230"))
            self.assertEqual(target.url, "https://blog.naver.com/365ongyeol/224507649230")

    def test_cafe_forms(self):
        for url in (
            "https://cafe.naver.com/cjyeonsu/613853",
            "https://m.cafe.naver.com/ca-fe/cafes/12345678/articles/613853",
            "https://cafe.naver.com/ArticleRead.nhn?clubid=cjyeonsu&articleid=613853",
        ):
            target = parse_target(url)
            self.assertEqual((target.kind, target.post), ("cafe", "613853"))

    def test_same_target_matches_numeric_cafe_id(self):
        a = parse_target("https://cafe.naver.com/cjyeonsu/613853")
        b = parse_target("https://m.cafe.naver.com/ca-fe/cafes/30555744/articles/613853")
        self.assertTrue(same_target(a, b))
        c = parse_target("https://cafe.naver.com/cjyeonsu/613854")
        self.assertFalse(same_target(a, c))
        d = parse_target("https://blog.naver.com/365ongyeol/613853")
        self.assertFalse(same_target(a, d))

    def test_media_labels(self):
        self.assertEqual(media_label(parse_target("https://blog.naver.com/365ongyeol/1"), CONFIG),
                         "실명 블로그 / 365ongyeol")
        self.assertEqual(media_label(parse_target("https://blog.naver.com/drfenfox/1"), CONFIG),
                         "익명 블로그 / drfenfox")
        self.assertEqual(media_label(parse_target("https://blog.naver.com/newblog/1"), CONFIG),
                         "블로그 / newblog")

    def test_cafe_label_uses_korean_cafe_name(self):
        # C열은 `실명 카페 / 죽본맘`처럼 슬래시 뒤에 카페 한글 이름을 쓴다(아이디 아님).
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/cjyeonsu/1"), CONFIG),
                         "카페 / 충주시닷컴")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/fncad/1"), CONFIG),
                         "카페 / 죽본맘")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/rapiesta/1"), CONFIG),
                         "카페 / rapiesta")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/fncad/1"), CONFIG,
                                     "익명 카페"),
                         "익명 카페 / 죽본맘")

    def test_declared_class_is_read_first(self):
        target = parse_target("https://blog.naver.com/365ongyeol/1")
        self.assertEqual(media_label(target, CONFIG, "익명 블로그"), "익명 블로그 / 365ongyeol")
        self.assertEqual(media_label(target, CONFIG, "실명블로그"), "실명 블로그 / 365ongyeol")
        # 실명/익명이 섞인 표기는 한쪽으로 정할 수 없으므로 설정(실명 블로그)으로 돌아간다.
        self.assertEqual(media_label(target, CONFIG, "실명 블로그, 익명 블로그"),
                         "실명 블로그 / 365ongyeol")
        self.assertEqual(media_label(target, CONFIG, "실명/익명 혼합"),
                         "실명 블로그 / 365ongyeol")

    def test_normalize_class(self):
        self.assertEqual(normalize_class(" 실명 블로그 "), "실명 블로그")
        self.assertEqual(normalize_class("익명카페"), "익명 카페")
        self.assertEqual(normalize_class("카페"), "")
        self.assertEqual(set(MEDIA_CLASSES),
                         {"실명 블로그", "실명 카페", "익명 블로그", "익명 카페"})

    def test_channel_label_for_cafe_with_paren_id(self):
        self.assertEqual(channel_label(parse_target("https://cafe.naver.com/fncad/1"), CONFIG),
                         "죽본맘")

    def test_media_keys_tolerate_label_changes(self):
        self.assertTrue(same_media("실명블로그 / 365ongyeol", "실명 블로그 / 365ongyeol"))
        self.assertTrue(same_media("카페 / fncad", "카페 / fncad(죽본맘)"))
        self.assertTrue(same_media("카페 / 충주시닷컴", "카페 / cjyeonsu(충주시닷컴)"))
        self.assertFalse(same_media("실명 블로그 / 365ongyeol", "익명 블로그 / drfenfox"))
        self.assertTrue({"fncad", "죽본맘"} <= media_keys("카페 / fncad(죽본맘)"))

    def test_same_media_maps_cafe_id_and_name(self):
        """`카페 / fncad` → `카페 / 죽본맘` 로 표기가 바뀌어도 같은 채널로 본다."""
        self.assertTrue(same_media("카페 / fncad", "카페 / 죽본맘", CONFIG))
        self.assertTrue(same_media("카페 / fncad(죽본맘)", "카페 / 죽본맘", CONFIG))
        self.assertTrue(same_media("카페 / 충주시닷컴", "카페 / cjyeonsu", CONFIG))
        self.assertFalse(same_media("카페 / 죽본맘", "카페 / 충주시닷컴", CONFIG))
        self.assertTrue({"카페/죽본맘", "fncad", "죽본맘"} <= media_keys("카페 / 죽본맘", CONFIG))

    def test_unknown_link_is_other(self):
        self.assertEqual(parse_target("https://example.com/x").kind, "other")


if __name__ == "__main__":
    unittest.main()
