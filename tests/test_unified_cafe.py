import copy
import json
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from unified_rank_tracker import cafe
from unified_rank_tracker.archive import Row
from unified_rank_tracker.discover import discover_cafe_posts
from unified_rank_tracker.main import cafe_media, fill_cafe_speakers
from unified_rank_tracker.media import apply_cafe_contract, media_label, parse_target

CONFIG = {"mixed_cafe_ids": ["fncad", "cjyeonsu"],
          "cafe_names": {"fncad": "죽본맘", "cjyeonsu": "충주시닷컴"},
          "blog_types": {}, "cafe_types": {}}
SPEAKERS = {"real": ["365온결", "온결치과", "배상원"], "anon": []}


def article_payload(subject="", html=""):
    return {"result": {"article": {"subject": subject, "contentHtml": html}}}


class ArticleUrlTest(unittest.TestCase):
    def test_slug_uses_cafe_id_false(self):
        self.assertEqual(cafe.article_url("cjyeonsu", 123),
                         "https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/"
                         "cjyeonsu/articles/123?useCafeId=false")

    def test_numeric_uses_cafe_id_true(self):
        self.assertIn("cafes/17978951/articles/123?useCafeId=true",
                      cafe.article_url("17978951", "123"))


class HtmlTest(unittest.TestCase):
    def test_html_text_keeps_visible_words(self):
        html = "<div><p>안녕하세요</p><p>365온결치과입니다</p><script>var x=1</script></div>"
        text = cafe.html_text(html)
        self.assertIn("365온결치과", text)
        self.assertNotIn("var x", text)

    def test_image_urls_keeps_body_images_only(self):
        html = """
        <p>본문</p>
        <img src="https://cafeptthumb-phinf.pstatic.net/MjAx/abc_001.jpg?type=w740">
        <img src="https://blogpfthumb-phinf.pstatic.net/icon.png">
        <img src="//cafeptthumb-phinf.pstatic.net/MjAx/abc_002.jpg">
        <img src="https://cafeptthumb-phinf.pstatic.net/MjAx/abc_001.jpg?type=w740">
        <img src="https://example.com/other.jpg">
        """
        urls = cafe.image_urls(html)
        self.assertEqual(urls, ["https://cafeptthumb-phinf.pstatic.net/MjAx/abc_001.jpg?type=w740",
                                "https://cafeptthumb-phinf.pstatic.net/MjAx/abc_002.jpg"])

    def test_image_urls_honours_limit(self):
        html = "".join(f'<img src="https://cafeptthumb-phinf.pstatic.net/{i}.jpg">'
                       for i in range(20))
        self.assertEqual(len(cafe.image_urls(html, limit=5)), 5)


class ArticleTest(unittest.TestCase):
    def setUp(self):
        cafe.clear_cache()

    def test_reads_subject_and_body_once(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return article_payload("망포 임플란트 후기",
                                   '<p>본문입니다</p><img src="https://cafeptthumb-phinf.pstatic.net/a.jpg">')

        first = cafe.article("cjyeonsu", 7, fetcher=fetcher)
        second = cafe.article("cjyeonsu", 7, fetcher=fetcher)
        self.assertTrue(first["ok"])
        self.assertIn("망포 임플란트 후기", first["text"])
        self.assertIn("본문입니다", first["text"])
        self.assertEqual(first["images"], ["https://cafeptthumb-phinf.pstatic.net/a.jpg"])
        self.assertEqual(len(calls), 1)
        self.assertIs(first, second)

    def test_private_cafe_is_none_and_not_cached_as_text(self):
        cafe.article("fncad", 11, fetcher=lambda url: None)
        self.assertIsNone(cafe.article("fncad", 11, fetcher=lambda url: None))


class ReadTextTest(unittest.TestCase):
    def setUp(self):
        cafe.clear_cache()

    def test_skips_ocr_when_speaker_already_in_text(self):
        ocr_calls = []
        fetcher = lambda url: article_payload(
            "안녕하세요 365온결치과입니다",
            '<p>본문</p><img src="https://cafeptthumb-phinf.pstatic.net/a.jpg">')
        result = cafe.read_text("cjyeonsu", 1, real=SPEAKERS["real"], fetcher=fetcher,
                                ocr=lambda url: ocr_calls.append(url) or "글자")
        self.assertTrue(result["ok"])
        self.assertFalse(result["ocr"])
        self.assertEqual(ocr_calls, [])

    def test_ocr_text_is_added_when_no_speaker(self):
        fetcher = lambda url: article_payload(
            "부동산 이야기", '<p>본문</p><img src="https://cafeptthumb-phinf.pstatic.net/a.jpg">')
        result = cafe.read_text("cjyeonsu", 2, real=SPEAKERS["real"], fetcher=fetcher,
                                ocr=lambda url: "꼼꼼한 배원장이 알려드립니다")
        self.assertTrue(result["ocr"])
        self.assertIn("꼼꼼한 배원장", result["text"])

    def test_ocr_stops_after_real_speaker_found(self):
        ocr_calls = []

        def ocr(url):
            ocr_calls.append(url)
            return "365온결치과 배상원 원장" if len(ocr_calls) == 1 else "다른 글자"

        html = "".join(f'<img src="https://cafeptthumb-phinf.pstatic.net/{i}.jpg">'
                       for i in range(5))
        fetcher = lambda url: article_payload("제목", html)
        result = cafe.read_text("cjyeonsu", 3, real=SPEAKERS["real"], fetcher=fetcher, ocr=ocr)
        self.assertEqual(len(ocr_calls), 1)
        self.assertTrue(result["ocr"])

    def test_unreadable_article_returns_not_ok(self):
        result = cafe.read_text("fncad", 4, real=SPEAKERS["real"], fetcher=lambda url: None,
                                ocr=lambda url: "글자")
        self.assertFalse(result["ok"])
        self.assertEqual(result["text"], "")

    @mock.patch("unified_rank_tracker.cafe.tesseract_available", return_value=False)
    def test_ocr_image_without_tesseract_is_quiet(self, _available):
        cafe.clear_cache()
        with mock.patch("unified_rank_tracker.cafe._install_tesseract", return_value=False):
            self.assertEqual(cafe.ocr_image("https://cafeptthumb-phinf.pstatic.net/a.jpg"), "")


class InstallTest(unittest.TestCase):
    class Done:
        returncode = 0
        stderr = b""

    def test_install_is_skipped_outside_ci(self):
        calls = []
        result = cafe._install_tesseract(environment={},
                                         run=lambda *args, **kwargs: calls.append(args))
        self.assertFalse(result)
        self.assertEqual(calls, [])

    def test_install_runs_on_github_actions(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return self.Done()

        with mock.patch("unified_rank_tracker.cafe.shutil.which", return_value="/usr/bin/tool"), \
                mock.patch("unified_rank_tracker.cafe.tesseract_available", return_value=True):
            result = cafe._install_tesseract(environment={"GITHUB_ACTIONS": "true"}, run=run)
        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertIn("tesseract-ocr-kor", calls[1])

    def test_install_failure_does_not_raise(self):
        class Failed:
            returncode = 100
            stderr = b"E: Could not open lock file"

        with mock.patch("unified_rank_tracker.cafe.shutil.which", return_value="/usr/bin/tool"):
            self.assertFalse(cafe._install_tesseract(
                environment={"GITHUB_ACTIONS": "true"}, run=lambda *a, **k: Failed()))


class CafeMediaTest(unittest.TestCase):
    def setUp(self):
        cafe.clear_cache()

    def reader(self, text, ok=True):
        calls = []

        def read(owner, post, real=(), anon=()):
            calls.append((owner, post))
            return {"ok": ok, "text": text, "ocr": False, "images": 0}
        read.calls = calls
        return read

    def test_public_article_without_real_speaker_is_anon(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        label = cafe_media(target, CONFIG, SPEAKERS, "", "카페 / 죽본맘",
                           reader=self.reader("부동산 시세 이야기"))
        self.assertEqual(label, "익명 카페 / 죽본맘")

    def test_public_article_with_real_speaker_is_real(self):
        target = parse_target("https://cafe.naver.com/cjyeonsu/5")
        label = cafe_media(target, CONFIG, SPEAKERS, "", "카페 / 충주시닷컴",
                           reader=self.reader("꼼꼼한 배원장입니다 365온결"))
        self.assertEqual(label, "실명 카페 / 충주시닷컴")

    def test_private_article_with_real_speaker_snippet_is_real(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        label = cafe_media(target, CONFIG, SPEAKERS, "365온결치과 임플란트 후기", "카페 / 죽본맘",
                           reader=self.reader("", ok=False))
        self.assertEqual(label, "실명 카페 / 죽본맘")

    def test_private_article_without_speaker_keeps_default(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        label = cafe_media(target, CONFIG, SPEAKERS, "망포 임플란트 다녀왔어요", "카페 / 죽본맘",
                           reader=self.reader("", ok=False))
        self.assertEqual(label, "")

    def test_private_article_with_named_anon_speaker_is_anon(self):
        speakers = {"real": ["365온결"], "anon": ["유쾌한 한의사"]}
        target = parse_target("https://cafe.naver.com/fncad/9")
        label = cafe_media(target, CONFIG, speakers, "유쾌한 한의사가 말합니다", "카페 / 죽본맘",
                           reader=self.reader("", ok=False))
        self.assertEqual(label, "익명 카페 / 죽본맘")

    def test_already_labelled_row_is_left_alone(self):
        target = parse_target("https://cafe.naver.com/fncad/9")
        read = self.reader("365온결")
        label = cafe_media(target, CONFIG, SPEAKERS, "", "익명 카페 / 죽본맘", reader=read)
        self.assertEqual(label, "")
        self.assertEqual(read.calls, [])

    def test_fixed_channel_is_left_alone(self):
        target = parse_target("https://cafe.naver.com/somecafe/1")
        label = cafe_media(target, CONFIG, SPEAKERS, "365온결", "카페 / somecafe",
                           reader=self.reader("365온결"))
        self.assertEqual(label, "")


class FillCafeSpeakersTest(unittest.TestCase):
    def test_blank_cafe_rows_are_filled_including_unranked(self):
        rows = [
            Row("망포치과", None, "카페 / 충주시닷컴", "https://cafe.naver.com/cjyeonsu/1",
                target=parse_target("https://cafe.naver.com/cjyeonsu/1")),
            Row("망포치과", None, "카페 / 죽본맘", "https://cafe.naver.com/fncad/2",
                target=parse_target("https://cafe.naver.com/fncad/2")),
            Row("망포치과", None, "실명 블로그 / 365ongyeol", "https://blog.naver.com/365ongyeol/3",
                target=parse_target("https://blog.naver.com/365ongyeol/3")),
            Row("망포치과", None, "익명 카페 / 죽본맘", "https://cafe.naver.com/fncad/4",
                target=parse_target("https://cafe.naver.com/fncad/4")),
        ]
        bodies = {("cjyeonsu", "1"): {"ok": True, "text": "365온결치과 원장입니다"},
                  ("fncad", "2"): {"ok": False, "text": ""},
                  ("fncad", "4"): {"ok": True, "text": "365온결"}}

        def reader(owner, post, real=(), anon=()):
            return bodies.get((owner, post), {"ok": False, "text": ""})

        filled = fill_cafe_speakers(rows, CONFIG, SPEAKERS, reader=reader)
        self.assertEqual(filled, 1)
        self.assertEqual(rows[0].media, "실명 카페 / 충주시닷컴")
        self.assertEqual(rows[1].media, "카페 / 죽본맘")
        self.assertEqual(rows[2].media, "실명 블로그 / 365ongyeol")
        self.assertEqual(rows[3].media, "익명 카페 / 죽본맘")


class BoardListTest(unittest.TestCase):
    def payload(self, articles, has_next=False, error_code=""):
        return {"message": {"status": "200", "error": {"code": error_code, "msg": ""},
                           "result": {"hasNext": has_next, "articleList": articles}}}

    def item(self, article_id, subject, ts, **extra):
        base = {"articleId": article_id, "subject": subject,
                "writeDateTimestamp": ts, "writerNickname": "꼼꼼한 배원장"}
        base.update(extra)
        return base

    def test_board_articles_parses_message_result(self):
        # 2026-12-09 18:28 KST
        payload = self.payload([self.item(614734, "영통임플란트, 어금니", 1796808480000)])
        entries = cafe.board_articles(payload)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].article_id, "614734")
        self.assertEqual(entries[0].date, date(2026, 12, 9))
        self.assertFalse(entries[0].notice)
        self.assertEqual(entries[0].writer, "꼼꼼한 배원장")

    def test_notice_flags_are_excluded(self):
        payload = self.payload([
            self.item(1, "공지 안내", 1796808480000, notice=True),
            self.item(2, "[공지] 게시판 규칙", 1796808480000),
            self.item(3, "일반 글", 1796808480000, noticeType="N"),
        ])
        entries = cafe.board_articles(payload)
        self.assertEqual([e.article_id for e in entries], ["1", "2", "3"])
        self.assertEqual([e.notice for e in entries], [True, True, False])

    def test_error_code_returns_empty(self):
        payload = self.payload([self.item(1, "글", 1796808480000)])
        payload["message"]["error"] = {"code": "0004", "msg": "로그인 필요"}
        self.assertEqual(cafe.board_articles(payload), [])

    def test_items_without_id_are_skipped(self):
        payload = self.payload([{"subject": "아이디 없음"}, self.item(9, "글", 1796808480000)])
        self.assertEqual([e.article_id for e in cafe.board_articles(payload)], ["9"])

    def test_list_board_articles_stops_when_no_next(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return self.payload([self.item(3, "글", 1796808480000)], has_next=False)

        entries = cafe.list_board_articles("25103732", "569", fetcher=fetcher)
        self.assertEqual(len(entries), 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("search.clubid=25103732", calls[0])
        self.assertIn("search.menuid=569", calls[0])

    def test_list_board_articles_reads_next_page(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return self.payload([self.item(len(calls), "글", 1796808480000)], has_next=True)

        entries = cafe.list_board_articles("1", "2", fetcher=fetcher, max_pages=2)
        self.assertEqual(len(entries), 2)
        self.assertEqual(len(calls), 2)

    def test_list_board_articles_blocked_returns_empty(self):
        self.assertEqual(cafe.list_board_articles("1", "2", fetcher=lambda url: None), [])


CONTRACT_CONFIG = {"mixed_cafe_ids": ["fncad", "cjyeonsu", "somecafe"],
                   "cafe_types": {}, "blog_types": {},
                   "cafe_names": {"fncad": "죽본맘", "cjyeonsu": "충주시닷컴",
                                  "somecafe": "다른카페"}}
BOARDS = [{"owner": "cjyeonsu", "club_id": "17978951", "menu_id": "963", "media": "실명 카페"},
          {"owner": "fncad", "club_id": "25103732", "menu_id": "569", "media": "익명 카페"}]


class CafeContractTest(unittest.TestCase):
    def test_contract_fixes_media_and_drops_mixed(self):
        config = apply_cafe_contract(copy.deepcopy(CONTRACT_CONFIG), BOARDS)
        self.assertEqual(config["mixed_cafe_ids"], ["somecafe"])
        self.assertEqual(config["cafe_types"]["fncad"], "익명 카페")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/fncad/498368"), config),
                         "익명 카페 / 죽본맘")
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/cjyeonsu/614734"), config),
                         "실명 카페 / 충주시닷컴")

    def test_unlisted_cafe_stays_mixed(self):
        config = apply_cafe_contract(copy.deepcopy(CONTRACT_CONFIG), BOARDS)
        self.assertEqual(media_label(parse_target("https://cafe.naver.com/somecafe/1"), config),
                         "카페 / 다른카페")

    def test_unknown_media_is_ignored(self):
        config = apply_cafe_contract(copy.deepcopy(CONTRACT_CONFIG),
                                     [{"owner": "fncad", "media": "아무말"}])
        self.assertNotIn("fncad", config["cafe_types"])
        self.assertIn("fncad", config["mixed_cafe_ids"])

    def test_ongyeol_clients_json_has_boards(self):
        path = Path(__file__).resolve().parent.parent / "unified_rank_tracker" / "clients.json"
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        ongyeol = next(client for client in data["clients"] if client["key"] == "ongyeol")
        boards = {board["owner"]: board for board in ongyeol["cafe_boards"]}
        self.assertEqual(boards["cjyeonsu"]["club_id"], "17978951")
        self.assertEqual(boards["cjyeonsu"]["menu_id"], "963")
        self.assertEqual(boards["cjyeonsu"]["media"], "실명 카페")
        self.assertEqual(boards["fncad"]["club_id"], "25103732")
        self.assertEqual(boards["fncad"]["menu_id"], "569")
        self.assertEqual(boards["fncad"]["media"], "익명 카페")

    def test_ibian_clients_json_has_boards(self):
        path = Path(__file__).resolve().parent.parent / "unified_rank_tracker" / "clients.json"
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        ibian = next(client for client in data["clients"] if client["key"] == "ibian")
        boards = {board["owner"]: board for board in ibian["cafe_boards"]}
        self.assertEqual(boards["fncad"]["club_id"], "25103732")
        self.assertEqual(boards["fncad"]["menu_id"], "521")
        self.assertEqual(boards["fncad"]["media"], "익명 카페")
        # 제목에 "한의원" 없이 질환명만 있는 글도 업체 글로 보도록 핵심 키워드를 둔다.
        for word in ("이비안", "한의원", "돌발성난청", "안면마비", "메니에르", "매선"):
            self.assertIn(word, ibian["core_keywords"])
        for word in ("메니에르", "매선", "어지럼증", "고주파"):
            self.assertIn(word, ibian["keyword_lexicon"])

    def test_songharim_clients_json_has_boards(self):
        path = Path(__file__).resolve().parent.parent / "unified_rank_tracker" / "clients.json"
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        songharim = next(client for client in data["clients"] if client["key"] == "songharim")
        boards = {board["owner"]: board for board in songharim["cafe_boards"]}
        self.assertEqual(boards["fncad"]["club_id"], "25103732")
        self.assertEqual(boards["fncad"]["menu_id"], "518")
        self.assertEqual(boards["fncad"]["media"], "실명 카페")
        self.assertEqual(boards["cjyeonsu"]["club_id"], "17978951")
        self.assertEqual(boards["cjyeonsu"]["menu_id"], "929")
        self.assertEqual(boards["cjyeonsu"]["media"], "실명 카페")
        for word in ("상속세", "증여세", "양도세", "자금출처", "경정청구", "세무조사",
                     "세무사", "세무"):
            self.assertIn(word, songharim["core_keywords"])


class DiscoverCafePostsTest(unittest.TestCase):
    DATES = [date(2026, 12, day) for day in range(1, 32)]
    CONFIG = apply_cafe_contract(copy.deepcopy(CONTRACT_CONFIG), BOARDS)

    def entry(self, article_id, title, day, notice=False):
        return cafe.BoardArticle(article_id=str(article_id), title=title,
                                 date=date(2026, 12, day), notice=notice)

    def test_collects_new_posts_with_contract_media(self):
        table = {("17978951", "963"): [self.entry(614734, "영통임플란트, 어금니 하나", 9),
                                         self.entry(613969, "망포치과, 충전재", 5)],
                 ("25103732", "569"): [self.entry(499068, "망포치과, 어금니 임플란트", 9)]}
        posts = discover_cafe_posts(BOARDS, {("cafe", "cjyeonsu", "613969")}, self.DATES,
                                    [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        by_target = {post.target.post: post for post in posts}
        self.assertEqual(set(by_target), {"614734", "499068"})
        self.assertEqual(by_target["614734"].keyword, "영통임플란트")
        self.assertEqual(by_target["614734"].media, "실명 카페 / 충주시닷컴")
        self.assertEqual(by_target["499068"].media, "익명 카페 / 죽본맘")

    def test_skips_notice_and_out_of_cycle(self):
        table = {("17978951", "963"): [self.entry(1, "공지", 9, notice=True),
                                         cafe.BoardArticle("2", "11월 글", date(2026, 11, 11))],
                 ("25103732", "569"): []}
        posts = discover_cafe_posts(BOARDS, set(), [date(2026, 12, day)
                                                    for day in range(1, 32)],
                                    [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual(posts, [])

    def test_history_key_is_excluded(self):
        table = {("25103732", "569"): [self.entry(499068, "망포치과 임플란트", 9)],
                 ("17978951", "963"): []}
        known = {("cafe", "fncad", "499068")}
        posts = discover_cafe_posts(BOARDS, known, self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual(posts, [])

    def test_max_new_is_respected(self):
        entries = [self.entry(1000 + i, f"망포치과 임플란트 {i}", 9) for i in range(5)]
        table = {("17978951", "963"): entries, ("25103732", "569"): []}
        posts = discover_cafe_posts(BOARDS, set(), self.DATES, [], self.CONFIG, max_new=2,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual(len(posts), 2)

    def test_fetcher_failure_does_not_raise(self):
        def fetcher(club, menu):
            raise ConnectionError("blocked")
        self.assertEqual(discover_cafe_posts(BOARDS, set(), self.DATES, [], self.CONFIG,
                                             fetcher=fetcher), [])


class CafeDailyPostFilterTest(unittest.TestCase):
    """죽본맘: 첫날 일상글로 올린 글은 거르고, 다음 날 업체 글로 고친 같은 글은 모은다."""

    DATES = [date(2026, 12, day) for day in range(1, 32)]
    CONFIG = apply_cafe_contract(copy.deepcopy(CONTRACT_CONFIG), BOARDS)

    def entry(self, article_id, title, day, notice=False):
        return cafe.BoardArticle(article_id=str(article_id), title=title,
                                 date=date(2026, 12, day), notice=notice)

    def test_daily_titles_are_skipped(self):
        table = {("25103732", "569"): [self.entry(499068, "배달 음식 남으면 다음 날에도 드시나요", 9),
                                         self.entry(498875, "연말에 가족끼리 외식하시나요", 9),
                                         self.entry(498900, "망포치과, 사랑니 발치 후기", 9)],
                 ("17978951", "963"): []}
        posts = discover_cafe_posts(BOARDS, set(), self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual([post.target.post for post in posts], ["498900"])

    def test_skipped_daily_post_is_not_recorded(self):
        table = {("25103732", "569"): [self.entry(499068, "배달 음식 남으면 다음 날에도 드시나요", 9)],
                 ("17978951", "963"): []}
        known = set()
        posts = discover_cafe_posts(BOARDS, known, self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual(posts, [])
        self.assertEqual(known, set())

    def test_same_article_is_collected_after_retitle(self):
        table = {("25103732", "569"): [self.entry(499068, "배달 음식 남으면 다음 날에도 드시나요", 9)],
                 ("17978951", "963"): []}
        known = set()
        self.assertEqual(discover_cafe_posts(BOARDS, known, self.DATES, [], self.CONFIG,
                                             fetcher=lambda club, menu: table[(club, menu)]), [])
        # 다음 날 같은 글번호의 제목·내용을 업체 글로 고쳐 쓴 경우
        table[("25103732", "569")] = [self.entry(499068, "망포치과, 임플란트 상담 후기", 10)]
        posts = discover_cafe_posts(BOARDS, known, self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual([post.target.post for post in posts], ["499068"])
        self.assertEqual(posts[0].keyword, "망포치과")

    def test_client_keywords_make_a_post_business(self):
        table = {("25103732", "569"): [self.entry(498900, "365온결 이야기", 9)],
                 ("17978951", "963"): []}
        posts = discover_cafe_posts(BOARDS, set(), self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)],
                                    title_keywords=["365온결"])
        self.assertEqual([post.target.post for post in posts], ["498900"])

    def test_board_title_keywords_are_used(self):
        boards = copy.deepcopy(BOARDS)
        for board in boards:
            if board["owner"] == "fncad":
                board["title_keywords"] = ["죽본맘"]
        table = {("25103732", "569"): [self.entry(498900, "죽본맘 모임 후기", 9)],
                 ("17978951", "963"): []}
        posts = discover_cafe_posts(boards, set(), self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual([post.target.post for post in posts], ["498900"])

    def test_sheet_keywords_are_used(self):
        table = {("25103732", "569"): [self.entry(498900, "어금니 하나 없이도 드실 수 있어요", 9)],
                 ("17978951", "963"): []}
        posts = discover_cafe_posts(BOARDS, set(), self.DATES, ["어금니 하나"], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual([post.target.post for post in posts], ["498900"])

    def test_space_insensitive_title_match(self):
        table = {("25103732", "569"): [self.entry(498900, "임 플 란 트 걱정", 9)],
                 ("17978951", "963"): []}
        posts = discover_cafe_posts(BOARDS, set(), self.DATES, [], self.CONFIG,
                                    fetcher=lambda club, menu: table[(club, menu)])
        self.assertEqual([post.target.post for post in posts], ["498900"])


if __name__ == "__main__":
    unittest.main()
