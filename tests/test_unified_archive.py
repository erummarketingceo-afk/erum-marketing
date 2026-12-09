import unittest
from datetime import date

from unified_rank_tracker.archive import (
    ExistingRow,
    build_rows,
    group_posts,
    norm_keyword,
    read_archive_posts,
)
from unified_rank_tracker.media import (
    canonical_target,
    media_label,
    parse_target,
    same_target,
)

CONFIG = {
    "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
    "cafe_names": {"cjyeonsu": "충주시닷컴"},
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
                         "실명블로그 / 365ongyeol")
        self.assertEqual(media_label(parse_target("https://blog.naver.com/drfenfox/1"), CONFIG),
                         "익명블로그 / drfenfox")
        self.assertEqual(media_label(parse_target("https://blog.naver.com/newblog/1"), CONFIG),
                         "블로그 / newblog")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/cjyeonsu/1"), CONFIG),
                         "카페 / 충주시닷컴")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/fncad/1"), CONFIG),
                         "카페 / fncad")

    def test_unknown_link_is_other(self):
        self.assertEqual(parse_target("https://example.com/x").kind, "other")


class ArchiveTest(unittest.TestCase):
    def test_norm_keyword_drops_spaces(self):
        self.assertEqual(norm_keyword(" 수원 수면임플란트 "), "수원수면임플란트")
        self.assertEqual(norm_keyword("수원수면 임플란트"), "수원수면임플란트")

    def test_read_archive_posts_skips_bad_rows(self):
        values = [
            ["12/03", "오산치과", "https://blog.naver.com/365ongyeol/1"],
            ["", "", ""],
            ["", "망포치과", "https://cafe.naver.com/cjyeonsu/2"],
            ["12/04", "", "https://cafe.naver.com/cjyeonsu/3"],
            ["12/04", "병점치과", ""],
        ]
        posts = read_archive_posts(values, date(2026, 12, 9), config=CONFIG)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].keyword, "오산치과")
        self.assertEqual(posts[0].media, "실명블로그 / 365ongyeol")

    def test_group_posts_keeps_first_spelling_and_order(self):
        values = [
            ["12/03", "망포 임폴란트", "https://blog.naver.com/365ongyeol/1"],
            ["12/04", "수원임플란트", "https://cafe.naver.com/cjyeonsu/2"],
            ["12/05", "망포임폴란트", "https://cafe.naver.com/cjyeonsu/3"],
        ]
        posts = read_archive_posts(values, date(2026, 12, 9), config=CONFIG)
        groups = group_posts(posts)
        self.assertEqual(list(groups.keys()), ["망포임폴란트", "수원임플란트"])
        self.assertEqual([p.keyword for p in groups["망포임폴란트"]], ["망포 임폴란트", "망포임폴란트"])

    def test_build_rows_preserves_past_ranks_by_keyword_and_media(self):
        values = [
            ["12/03", "망포 임폴란트", "https://blog.naver.com/365ongyeol/1"],
            ["12/04", "수원임플란트", "https://cafe.naver.com/cjyeonsu/2"],
        ]
        posts = read_archive_posts(values, date(2026, 12, 9), config=CONFIG)
        existing = [
            ExistingRow("망포임폴란트", date(2026, 12, 3), "실명블로그 / 365ongyeol",
                        {date(2026, 12, 3): "5위", date(2026, 12, 4): "3위"}),
            ExistingRow("수원임플란트", date(2026, 12, 4), "카페 / 충주시닷컴",
                        {date(2026, 12, 4): "미노출"}),
        ]
        dates = [date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5)]
        rows = build_rows(posts, existing, dates)
        self.assertEqual([r.keyword for r in rows], ["망포 임폴란트", "수원임플란트"])
        self.assertEqual(rows[0].ranks, {date(2026, 12, 3): "5위", date(2026, 12, 4): "3위"})
        self.assertEqual(rows[1].ranks, {date(2026, 12, 4): "미노출"})
        self.assertEqual(rows[0].url, "https://blog.naver.com/365ongyeol/1")

    def test_build_rows_drops_posts_outside_cycle(self):
        values = [
            ["11/01", "지난달키워드", "https://blog.naver.com/365ongyeol/9"],
            ["12/03", "이번달키워드", "https://blog.naver.com/365ongyeol/1"],
        ]
        posts = read_archive_posts(values, date(2026, 12, 9), config=CONFIG)
        rows = build_rows(posts, [], [date(2026, 12, 3)])
        self.assertEqual([r.keyword for r in rows], ["이번달키워드"])


if __name__ == "__main__":
    unittest.main()
