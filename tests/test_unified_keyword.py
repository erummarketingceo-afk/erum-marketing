import unittest
from datetime import date

from unified_rank_tracker.discover import derive_keyword, is_sentence, lexicon_terms

TAX = ["상속세", "상속", "증여", "절세", "상담", "세무사", "세무", "종합소득세",
       "부가세", "재건축", "아파트", "분담금", "신고", "양도세"]


class LexiconKeywordTest(unittest.TestCase):
    """제목에 쉼표·물음표가 없어도 문장이 아니라 검색어가 나와야 한다."""

    def test_title_without_separator_uses_lexicon(self):
        self.assertEqual(
            derive_keyword("상속세세무사한테 맡겨도 1억 세금폭탄 부과됩니다", [], TAX),
            "상속세 세무사")

    def test_long_sentence_title_picks_terms(self):
        self.assertEqual(
            derive_keyword("상속 절세상담 받아도 1억 세금폭탄 못 피한다", [], TAX),
            "상속 절세 상담")

    def test_short_head_stays_even_with_lexicon(self):
        self.assertEqual(derive_keyword("재건축 아파트 분담금", [], TAX), "재건축 아파트 분담금")

    def test_comma_and_question_mark_cut_the_head(self):
        self.assertEqual(derive_keyword("상속세 신고, 3가지만 보세요", [], TAX), "상속세 신고")
        self.assertEqual(derive_keyword("증여 상속 세무사? 이렇게 고르세요", [], TAX),
                         "증여 상속 세무사")

    def test_known_keyword_still_wins(self):
        self.assertEqual(derive_keyword("상속세 신고, 3가지만 보세요", ["상속세 신고"], TAX),
                         "상속세 신고")

    def test_no_lexicon_match_falls_back_to_trimmed_head(self):
        self.assertEqual(derive_keyword("세무사가 알려주는 절세 비법입니다", [], ()),
                         "세무사가 알려주는 절세 비법입니다")

    def test_long_title_is_cut_to_limit(self):
        keyword = derive_keyword("아무말이나 길게 적어놓은 제목입니다 그리고 더 길게", [])
        self.assertLessEqual(len(keyword), 30)

    def test_is_sentence(self):
        self.assertTrue(is_sentence("상속 절세상담 받아도 1억 세금폭탄 못 피한다"))
        self.assertFalse(is_sentence("돌발성난청 원인"))
        self.assertFalse(is_sentence("치과 공포증을 덜어드리는 법"))

    def test_longer_term_wins_at_same_position(self):
        self.assertEqual(lexicon_terms("상속세세무사한테", ["상속", "상속세", "세무", "세무사"]),
                         ["상속세", "세무사"])


if __name__ == "__main__":
    unittest.main()
