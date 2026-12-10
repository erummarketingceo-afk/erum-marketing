import unittest
from datetime import date, timedelta

from unified_rank_tracker.archive import (
    ExistingRow,
    build_rows,
    group_posts,
    insert_after_group,
    norm_keyword,
    read_archive_posts,
    Row,
)

CONFIG = {
    "blog_types": {"365ongyeol": "실명블로그", "drfenfox": "익명블로그"},
    "cafe_names": {"cjyeonsu": "충주시닷컴", "fncad": "죽본맘"},
}
TODAY = date(2026, 12, 9)


class ArchiveReadTest(unittest.TestCase):
    def test_norm_keyword_drops_spaces(self):
        self.assertEqual(norm_keyword(" 수원 수면임플란트 "), "수원수면임플란트")
        self.assertEqual(norm_keyword("수원수면 임플란트"), "수원수면임플란트")

    def test_read_posts_with_media_column(self):
        values = [
            ["12/03", "망포 임폴란트", "실명 블로그", "https://blog.naver.com/365ongyeol/1"],
            ["12/04", "수원임플란트", "익명 블로그", "https://blog.naver.com/drfenfox/2"],
            ["12/04", "병점치과", "", "https://cafe.naver.com/fncad/3"],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        self.assertEqual([p.media for p in posts],
                         ["실명 블로그 / 365ongyeol", "익명 블로그 / drfenfox",
                          "카페 / 죽본맘"])

    def test_read_posts_with_old_layout_still_works(self):
        """C열이 링크이던 옛 시트도 읽는다(이관 전 시트 보호)."""
        values = [["12/03", "오산치과", "https://blog.naver.com/365ongyeol/1"]]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].target.post, "1")
        self.assertEqual(posts[0].media, "실명 블로그 / 365ongyeol")

    def test_read_archive_posts_skips_bad_rows(self):
        values = [
            ["12/03", "오산치과", "실명 블로그", "https://blog.naver.com/365ongyeol/1"],
            ["", "", "", ""],
            ["", "망포치과", "", "https://cafe.naver.com/cjyeonsu/2"],
            ["12/04", "", "", "https://cafe.naver.com/cjyeonsu/3"],
            ["12/04", "병점치과", "카페", ""],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].keyword, "오산치과")

    def test_group_posts_keeps_first_spelling_and_order(self):
        values = [
            ["12/03", "망포 임폴란트", "", "https://blog.naver.com/365ongyeol/1"],
            ["12/04", "수원임플란트", "", "https://cafe.naver.com/cjyeonsu/2"],
            ["12/05", "망포임폴란트", "", "https://cafe.naver.com/cjyeonsu/3"],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        groups = group_posts(posts)
        self.assertEqual(list(groups.keys()), ["망포임폴란트", "수원임플란트"])
        self.assertEqual([p.keyword for p in groups["망포임폴란트"]], ["망포 임폴란트", "망포임폴란트"])


class BuildRowsTest(unittest.TestCase):
    def test_build_rows_preserves_past_ranks_by_keyword_and_media(self):
        values = [
            ["12/03", "망포 임폴란트", "", "https://blog.naver.com/365ongyeol/1"],
            ["12/04", "수원임플란트", "", "https://cafe.naver.com/cjyeonsu/2"],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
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
            ["11/01", "지난달키워드", "", "https://blog.naver.com/365ongyeol/9"],
            ["12/03", "이번달키워드", "", "https://blog.naver.com/365ongyeol/1"],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        rows = build_rows(posts, [], [date(2026, 12, 3)])
        self.assertEqual([r.keyword for r in rows], ["이번달키워드"])

    def test_rows_not_in_sheet_survive_with_their_ranks(self):
        """발행 목록에서 빠졌어도 순위 기록이 있는 행(자동 감지 행 포함)은 지우지 않는다."""
        posts = read_archive_posts(
            [["12/03", "망포 임폴란트", "", "https://blog.naver.com/365ongyeol/1"]],
            TODAY, config=CONFIG)
        existing = [
            ExistingRow("오산치과", date(2026, 12, 3), "카페 / fncad(죽본맘)",
                        {date(2026, 12, 9): "6위"},
                        "https://cafe.naver.com/fncad/555"),
        ]
        rows = build_rows(posts, existing, [date(2026, 12, 3), date(2026, 12, 9)])
        self.assertEqual([r.keyword for r in rows], ["망포 임폴란트", "오산치과"])
        self.assertEqual(rows[1].ranks, {date(2026, 12, 9): "6위"})
        self.assertEqual(rows[1].url, "https://cafe.naver.com/fncad/555")
        self.assertIsNotNone(rows[1].target)

    def test_rows_without_rank_are_not_kept(self):
        posts = read_archive_posts(
            [["12/03", "망포 임폴란트", "", "https://blog.naver.com/365ongyeol/1"]],
            TODAY, config=CONFIG)
        existing = [ExistingRow("오산치과", date(2026, 12, 3), "카페 / fncad(죽본맘)", {})]
        rows = build_rows(posts, existing, [date(2026, 12, 3), date(2026, 12, 9)])
        self.assertEqual([r.keyword for r in rows], ["망포 임폴란트"])


class LookbackTest(unittest.TestCase):
    """회차 시작일(재계약일) 전에 올린 글도 최근 글이면 표에 넣는다(송하림·이비안)."""

    def test_posts_before_cycle_start_are_included_with_lookback(self):
        values = [
            ["11/28", "상속세 신고", "", "https://blog.naver.com/skj34088/1"],
            ["12/02", "상속세 세무사", "", "https://blog.naver.com/viistaa/2"],
            ["12/08", "재건축 아파트 분담금", "", "https://blog.naver.com/skj34088/3"],
        ]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        dates = [date(2026, 12, 5) + timedelta(days=offset) for offset in range(6)]
        rows = build_rows(posts, [], dates, lookback_days=30)
        self.assertEqual([r.keyword for r in rows],
                         ["상속세 신고", "상속세 세무사", "재건축 아파트 분담금"])
        self.assertEqual(rows[1].date, date(2026, 12, 2))
        # 순위 칸은 회차 날짜 열과 짝을 찾지 못해 비어 있다.
        self.assertEqual(rows[1].ranks, {})

    def test_without_lookback_they_are_dropped(self):
        values = [["12/02", "상속세 세무사", "", "https://blog.naver.com/viistaa/2"]]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        dates = [date(2026, 12, 5) + timedelta(days=offset) for offset in range(3)]
        self.assertEqual(build_rows(posts, [], dates), [])

    def test_lookback_does_not_reach_too_far_back(self):
        values = [["10/01", "아주 오래된 글", "", "https://blog.naver.com/viistaa/9"]]
        posts = read_archive_posts(values, TODAY, config=CONFIG)
        dates = [date(2026, 12, 5) + timedelta(days=offset) for offset in range(3)]
        self.assertEqual(build_rows(posts, [], dates, lookback_days=30), [])


class InsertTest(unittest.TestCase):
    def test_insert_after_same_keyword_group(self):
        rows = [Row("망포치과", date(2026, 12, 3), "카페 / fncad(죽본맘)", "u1", {}),
                Row("수원임플란트", date(2026, 12, 4), "카페 / fncad(죽본맘)", "u2", {})]
        insert_after_group(rows, "망포 치과",
                           Row("망포치과", date(2026, 12, 5), "블로그 / drfenfox", "u3", {}))
        self.assertEqual([r.url for r in rows], ["u1", "u3", "u2"])

    def test_insert_appends_when_keyword_group_missing(self):
        rows = [Row("망포치과", date(2026, 12, 3), "카페 / fncad(죽본맘)", "u1", {})]
        insert_after_group(rows, "새 키워드", Row("새 키워드", date(2026, 12, 5), "x", "u9", {}))
        self.assertEqual([r.url for r in rows], ["u1", "u9"])


if __name__ == "__main__":
    unittest.main()
