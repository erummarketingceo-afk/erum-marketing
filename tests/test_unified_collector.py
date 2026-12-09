import unittest

from unified_rank_tracker.collector import _result_cards, ranks_from_cards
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


class CollectorTest(unittest.TestCase):
    def test_cards_take_first_post_link_and_skip_nested(self):
        cards = _result_cards(HTML)
        self.assertEqual([(c.kind, c.owner, c.post) for c in cards], [
            ("blog", "otherblog", "111"),
            ("cafe", "cjyeonsu", "613853"),
            ("blog", "365ongyeol", "224507649230"),
        ])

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


if __name__ == "__main__":
    unittest.main()
