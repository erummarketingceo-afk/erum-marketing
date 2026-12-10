import unittest
from unittest import mock

from unified_rank_tracker import cafe
from unified_rank_tracker.archive import Row
from unified_rank_tracker.main import cafe_media, fill_cafe_speakers
from unified_rank_tracker.media import parse_target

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


if __name__ == "__main__":
    unittest.main()
