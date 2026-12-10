import unittest
from datetime import date

from unified_rank_tracker.discover import derive_keyword, is_sentence, lexicon_terms

TAX = ["상속세", "상속", "증여", "절세", "상담", "세무사", "세무", "종합소득세",
       "부가세", "재건축", "아파트", "분담금", "신고", "양도세", "양도소득세", "자금출처", "증빙"]
HAN = ["돌발성난청", "난청", "이명", "한의원", "침치료", "한약", "벨마비", "한방치료",
       "증상", "원인", "초기", "관리", "자연치유"]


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
        # 낱말 목록이 없어도 문장 꼬리(서술어)는 떼어 낸다.
        self.assertEqual(derive_keyword("세무사가 알려주는 절세 비법입니다", [], ()),
                         "세무사가 알려주는 절세")

    def test_sentence_tail_words_are_dropped(self):
        self.assertEqual(derive_keyword("돌발성난청 증상 또 왔다면", [], HAN),
                         "돌발성난청 증상")
        self.assertEqual(derive_keyword("벨마비 한의원 찾던 임용 앞둔 30대", [], HAN),
                         "벨마비 한의원")
        self.assertEqual(derive_keyword("돌발성난청 한방치료 선택 후", [], HAN),
                         "돌발성난청 한방치료")

    def test_leading_qualifier_is_kept(self):
        self.assertEqual(derive_keyword("비거주자 양도소득세, 3가지 쟁점", [], TAX),
                         "비거주자 양도소득세")

    def test_compound_word_is_split_into_terms(self):
        self.assertEqual(derive_keyword("양도세세무사", [], TAX), "양도세 세무사")

    def test_long_title_is_cut_on_a_word_boundary(self):
        keyword = derive_keyword("2026 포브스코리아 프리미엄 브랜드 대상을 수상했습니다", [], HAN)
        self.assertEqual(keyword, "2026 포브스코리아 프리미엄 브랜드 대상")

    def test_short_word_keeps_its_syllable(self):
        self.assertEqual(derive_keyword("망포치과", [], HAN), "망포치과")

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


class CleanKeywordsTest(unittest.TestCase):
    """시트에 남은 문장형 키워드도 행을 읽을 때 검색어로 고친다."""

    def test_sentence_keyword_in_sheet_is_shortened(self):
        from unified_rank_tracker.archive import ExistingRow
        from unified_rank_tracker.main import clean_keywords

        rows = [ExistingRow("상속세세무사한테 맡겨도 1억 세금폭탄 부과됩니다", date(2026, 12, 9),
                            "실명 블로그 / eis43114", {}),
                ExistingRow("재건축 아파트 분담금", date(2026, 12, 8), "실명 블로그 / skj34088", {})]
        fixed = clean_keywords(rows, TAX)
        self.assertEqual(fixed, 1)
        self.assertEqual([row.keyword for row in rows], ["상속세 세무사", "재건축 아파트 분담금"])

    def test_without_lexicon_nothing_changes(self):
        from unified_rank_tracker.archive import ExistingRow
        from unified_rank_tracker.main import clean_keywords

        rows = [ExistingRow("상속세세무사한테 맡겨도 1억 세금폭탄 부과됩니다", date(2026, 12, 9),
                            "실명 블로그 / eis43114", {})]
        self.assertEqual(clean_keywords(rows, []), 0)


class TargetKeywordTest(unittest.TestCase):
    """노션 기획안 타겟 키워드가 제목에 있으면 그것이 1순위다(2026-12-10 지시)."""

    TARGETS = ["상속세 세무사", "상속세 세무사 수수료", "상속세 수임료", "상속세 세무조사",
               "재개발 입주권 세금"]

    def test_planned_keyword_wins_over_known_single_word(self):
        self.assertEqual(
            derive_keyword("상속세 세무사 수수료, 어느 정도가 적당한가요", ["상속세"], TAX,
                           self.TARGETS),
            "상속세 세무사 수수료")

    def test_longest_planned_keyword_wins(self):
        self.assertEqual(
            derive_keyword("상속세 세무사 수수료와 비용, 어떻게 다를까", [], TAX, self.TARGETS),
            "상속세 세무사 수수료")

    def test_planned_keyword_ignores_spacing(self):
        self.assertEqual(derive_keyword("재개발입주권세금, 미리 알아두세요", [], TAX, self.TARGETS),
                         "재개발 입주권 세금")

    def test_single_word_known_keyword_does_not_cut_the_title(self):
        # 낱말 목록에 `수임료`가 없어도 `상속세` 한 낱말로 잘리지 않는다.
        self.assertEqual(derive_keyword("상속세 수임료만 고려하면 절세할 수 있을까요", [], TAX),
                         "상속세 수임료")

    def test_multi_word_known_keyword_beats_single_word(self):
        self.assertEqual(derive_keyword("상속세 세무조사 대비는 어떻게", ["상속세"], TAX),
                         "상속세 세무조사")


class CleanSingleWordTest(unittest.TestCase):
    """시트에 남은 낱말 하나짜리 키워드를 원글 제목으로 다시 정리한다."""

    def test_single_word_keyword_is_rewritten_from_title(self):
        from unified_rank_tracker.archive import ExistingRow
        from unified_rank_tracker.main import clean_keywords

        rows = [ExistingRow("상속세", date(2026, 11, 23), "실명 카페 / 죽본맘", {},
                            "https://cafe.naver.com/fncad/496114"),
                ExistingRow("저가양수도", date(2026, 12, 2), "실명 카페 / 죽본맘", {},
                            "https://cafe.naver.com/fncad/497651")]
        titles = iter(["상속세 수임료만 고려하면 절세할 수 있을까요",
                       "저가양수도, 계약 전 확인할 것"])
        seen = []

        def reader(target):
            seen.append((target.kind, target.owner, target.post))
            return next(titles)

        fixed = clean_keywords(rows, [], ["상속세 수임료", "저가양수도"], title_reader=reader)
        self.assertEqual(fixed, 1)
        self.assertEqual([row.keyword for row in rows], ["상속세 수임료", "저가양수도"])
        # 시트 행은 글 주소만 있으므로 주소로 글을 찾아 제목을 읽는다.
        self.assertEqual(seen[0], ("cafe", "fncad", "496114"))

    def test_fragment_keyword_is_not_applied(self):
        from unified_rank_tracker.archive import ExistingRow
        from unified_rank_tracker.main import clean_keywords

        rows = [ExistingRow("재개발", date(2026, 12, 1), "실명 카페 / 죽본맘", {},
                            "https://cafe.naver.com/fncad/497345")]
        fixed = clean_keywords(
            rows, TAX, ["재개발 입주권 세금"],
            title_reader=lambda target: "재개발입주권 보유하신 분들이 궁금해하는 세금")
        # 낱말 목록·기획안에 없는 조각(`보유하신`)으로 끝나면 그대로 둔다.
        self.assertEqual(fixed, 0)
        self.assertEqual(rows[0].keyword, "재개발")

    def test_without_title_the_single_word_stays(self):
        from unified_rank_tracker.archive import ExistingRow
        from unified_rank_tracker.main import clean_keywords

        rows = [ExistingRow("세무조사", date(2026, 11, 15), "실명 카페 / 죽본맘", {})]
        self.assertEqual(clean_keywords(rows, [], ["세무조사 대응"],
                                        title_reader=lambda target: ""), 0)
        self.assertEqual(rows[0].keyword, "세무조사")


if __name__ == "__main__":
    unittest.main()
