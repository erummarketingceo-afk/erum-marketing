import unittest
from datetime import date

from unified_rank_tracker.archive import Post
from unified_rank_tracker.collector import (
    _result_cards,
    _result_entries,
    detect_findings,
    ranks_from_cards,
)
from unified_rank_tracker.media import parse_target

HTML = """
<html><body>
<div class="fds-ugc-ur-desk">
  <a href="https://blog.naver.com/otherblog/111">남의 블로그</a>
</div>
<div class="fds-ugc-ur-desk">
  <a href="https://cafe.naver.com/cjyeonsu/613853">우리 카페 글</a>
  <a href="https://cafe.naver.com/cjyeonsu/613853?art=1">같은 글 링크</a>
</div>
<div class="fds-ugc-ur-desk">
  <div class="fds-ugc-ur-desk">
    <a href="https://blog.naver.com/inner/9">중첩 카드</a>
  </div>
  <a href="https://blog.naver.com/365ongyeol/224507649230">우리 블로그 글</a>
</div>
<div class="fds-ugc-ur-desk">
  <a href="https://place.naver.com/hospital/123">플레이스(글 링크 없음)</a>
</div>
</body></html>
"""


def post(keyword, url, day=date(2026, 12, 3)):
    target = parse_target(url)
    return Post(day, keyword, target, f"매체 / {target.owner}", 0)


class CollectorTest(unittest.TestCase):
    def test_cards_take_first_post_link_and_skip_nested(self):
        cards = _result_cards(HTML)
        self.assertEqual([(c.kind, c.owner, c.post) for c in cards], [
            ("blog", "otherblog", "111"),
            ("cafe", "cjyeonsu", "613853"),
            ("blog", "365ongyeol", "224507649230"),
        ])

    def test_entries_carry_card_text(self):
        entries = _result_entries(HTML)
        self.assertIn("우리 블로그 글", entries[2][1])

    def test_rank_is_card_position_without_place_card(self):
        cards = _result_cards(HTML)
        ours = {
            "cafe": parse_target("https://cafe.naver.com/cjyeonsu/613853"),
            "blog": parse_target("https://blog.naver.com/365ongyeol/224507649230"),
            "missing": parse_target("https://blog.naver.com/365ongyeol/999"),
        }
        ranks = ranks_from_cards(cards, ours)
        self.assertEqual(ranks["cafe"], 2)
        self.assertEqual(ranks["blog"], 3)
        self.assertNotIn("missing", ranks)

    def test_profile_link_before_post_link_is_skipped(self):
        html = """
        <div class="fds-ugc-ur-desk">
          <a href="https://blog.naver.com/ourblog">블로그 홈</a>
          <a href="https://blog.naver.com/ourblog/224500000001">우리 글</a>
        </div>
        """
        cards = _result_cards(html)
        self.assertEqual([(c.kind, c.owner, c.post) for c in cards],
                         [("blog", "ourblog", "224500000001")])

    def test_highest_rank_wins_when_post_appears_twice(self):
        cards = [
            parse_target("https://blog.naver.com/365ongyeol/1"),
            parse_target("https://blog.naver.com/other/2"),
            parse_target("https://blog.naver.com/365ongyeol/1"),
        ]
        ranks = ranks_from_cards(cards, {"k": parse_target("https://blog.naver.com/365ongyeol/1")})
        self.assertEqual(ranks["k"], 1)


class DetectTest(unittest.TestCase):
    def test_pool_blog_id_and_brand_are_all_found(self):
        known = post("망포 임폴란트", "https://cafe.naver.com/fncad/1")
        other_keyword = post("수원임플란트", "https://blog.naver.com/365ongyeol/50")
        new_from_our_blog = parse_target("https://blog.naver.com/drfenfox/777")
        branded = parse_target("https://blog.naver.com/stranger/888")
        stranger = parse_target("https://blog.naver.com/stranger/999")
        entries = [
            (other_keyword.target, "다른 키워드로 쓴 우리 글", 1),
            (known.target, "망포 임폴란트 후기", 2),
            (new_from_our_blog, "새로 쓴 익명 글", 3),
            (branded, "365온결치과 다녀온 후기", 4),
            (stranger, "아무 병원 후기", 5),
        ]
        findings = detect_findings(entries, {known.target.key: known,
                                             other_keyword.target.key: other_keyword},
                                   blog_ids={"drfenfox"}, cafe_ids={"fncad"},
                                   brands=["365온결", "온결치과"])
        self.assertEqual(list(findings.keys()), [
            other_keyword.target.key,   # 다른 키워드로 발행한 우리 글도 링크로 찾음
            known.target.key,
            new_from_our_blog.key,   # 보유 블로그 아이디
            branded.key,             # 브랜드 문구
        ])
        self.assertEqual(findings[new_from_our_blog.key].reason, "blog")
        self.assertEqual(findings[branded.key].reason, "brand")
        self.assertIsNone(findings[new_from_our_blog.key].post)
        self.assertIs(findings[known.target.key].post, known)

    def test_multiple_posts_under_one_keyword_keep_their_own_rank(self):
        first = post("망포 임폴란트", "https://blog.naver.com/365ongyeol/1")
        second = post("망포 임폴란트", "https://cafe.naver.com/fncad/2")
        entries = [
            (first.target, "글1", 1),
            (parse_target("https://blog.naver.com/other/9"), "남의 글", 2),
            (second.target, "글2", 3),
        ]
        findings = detect_findings(entries, {first.target.key: first, second.target.key: second})
        self.assertEqual(findings[first.target.key].rank, 1)
        self.assertEqual(findings[second.target.key].rank, 3)

    def test_brand_phrase_ignores_place_and_other_cards(self):
        entries = [(parse_target("https://place.naver.com/hospital/1"), "365온결치과", 1)]
        self.assertEqual(detect_findings(entries, {}, brands=["365온결치과"]), {})

    def test_brand_phrase_ignores_spaces(self):
        target = parse_target("https://blog.naver.com/stranger/1")
        entries = [(target, "365 온결 치과 후기", 1)]
        findings = detect_findings(entries, {}, brands=["365온결치과"])
        self.assertIn(target.key, findings)


if __name__ == "__main__":
    unittest.main()
