"""텔레그램 새 댓글 보고문 포맷 테스트."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blog_comment_watch"))

import main  # noqa: E402

NOW = datetime(2026, 12, 9, 21, 0, tzinfo=timezone(timedelta(hours=9)))


def comment(no: int, text: str = "", secret: bool = False) -> dict:
    return {"comment_no": no, "contents": text, "secret": secret, "writer": "손님"}


def finding(vendor: str, blog_id: str, log_no: str, comments: list[dict]) -> dict:
    return {
        "vendor": vendor,
        "blog_id": blog_id,
        "log_no": log_no,
        "title": "",
        "comments": comments,
    }


def test_single_public_comment():
    text = main.build_message(
        [finding("이비안한의원", "777maim", "224341255490", [comment(1, "잘 봤습니다")])],
        [],
        NOW,
    )
    assert text == "\n".join(
        [
            "12월 9일 새 댓글 알림",
            "",
            "ㅁ이비안한의원",
            "",
            "https://blog.naver.com/777maim/224341255490",
            "",
            "댓글 1: “잘 봤습니다”",
        ]
    )


def test_public_comments_are_numbered_with_blank_lines():
    text = main.build_message(
        [
            finding(
                "이비안한의원",
                "777maim",
                "224341255490",
                [comment(1, "첫 번째 댓글"), comment(2, "두 번째 댓글")],
            )
        ],
        [],
        NOW,
    )
    assert "댓글 1: “첫 번째 댓글”\n\n댓글 2: “두 번째 댓글”" in text
    # 댓글 사이는 빈 줄 하나, 앞뒤로 붙어 있지 않다.
    assert "“첫 번째 댓글”\n댓글 2" not in text


def test_secret_comments_numbered_and_body_never_printed():
    text = main.build_message(
        [
            finding(
                "이비안한의원",
                "777maim",
                "224341255490",
                [comment(1, "비밀 내용입니다", secret=True), comment(2, "또 비밀", secret=True)],
            )
        ],
        [],
        NOW,
    )
    assert "비밀 댓글 1입니다.\n\n비밀 댓글 2입니다." in text
    assert "비밀 내용입니다" not in text
    assert "또 비밀" not in text


def test_public_and_secret_share_one_numbering_per_post():
    text = main.build_message(
        [
            finding(
                "라온누리치과",
                "365laonnuri",
                "224494419968",
                [
                    comment(1, "공개 하나"),
                    comment(2, "비밀 하나", secret=True),
                    comment(3, "공개 둘"),
                    comment(4, "비밀 둘", secret=True),
                ],
            )
        ],
        [],
        NOW,
    )
    assert "댓글 1: “공개 하나”" in text
    assert "비밀 댓글 2입니다." in text
    assert "댓글 3: “공개 둘”" in text
    assert "비밀 댓글 4입니다." in text
    # 번호는 받은 순서(오래된 것부터) 그대로다.
    assert text.index("댓글 1: “공개 하나”") < text.index("비밀 댓글 2입니다.")
    assert text.index("비밀 댓글 2입니다.") < text.index("댓글 3: “공개 둘”")


def test_posts_in_same_vendor_are_separated_by_two_blank_lines():
    text = main.build_message(
        [
            finding("이비안한의원", "777maim", "224341255490", [comment(1, "가")]),
            finding("이비안한의원", "yulya_minayeva_94", "224130954187", [comment(2, "나")]),
        ],
        [],
        NOW,
    )
    assert "“가”\n\n\nhttps://blog.naver.com/yulya_minayeva_94/224130954187" in text


def test_vendors_are_separated_by_two_blank_lines():
    text = main.build_message(
        [
            finding("이비안한의원", "777maim", "224341255490", [comment(1, "가")]),
            finding("온결치과", "365ongyeol", "224508557853", [comment(2, "나")]),
        ],
        [],
        NOW,
    )
    assert "“가”\n\n\nㅁ온결치과" in text


def test_vendor_name_followed_by_one_blank_line():
    text = main.build_message(
        [finding("이비안한의원", "777maim", "224341255490", [comment(1, "가")])],
        [],
        NOW,
    )
    assert "ㅁ이비안한의원\n\nhttps://blog.naver.com/777maim/224341255490" in text


def test_failures_section_after_findings():
    text = main.build_message(
        [finding("이비안한의원", "777maim", "224341255490", [comment(1, "가")])],
        [{"vendor": "온결치과", "blog_id": "365ongyeol", "url": "", "reason": "접속 실패"}],
        NOW,
    )
    assert "“가”\n\n\n❗ 확인 실패" in text
    assert "ㅁ온결치과\n365ongyeol\n이유: 접속 실패" in text


def test_no_comments_message_says_no_comments():
    """새 댓글이 없을 때도 빈 보고를 보내지 않고 한 줄 남긴다."""
    assert main.build_message([], [], NOW) == "12월 9일 새 댓글 알림\n\n금일 댓글은 없습니다."


def test_no_comments_with_failures_keeps_no_comment_line():
    text = main.build_message(
        [],
        [{"vendor": "온결치과", "blog_id": "365ongyeol", "url": "", "reason": "HTTP 500"}],
        NOW,
    )
    assert text == "\n".join(
        [
            "12월 9일 새 댓글 알림",
            "",
            "금일 댓글은 없습니다.",
            "",
            "",
            "❗ 확인 실패",
            "",
            "ㅁ온결치과",
            "365ongyeol",
            "이유: HTTP 500",
        ]
    )


def test_html_is_cleaned_inside_comment():
    text = main.build_message(
        [
            finding(
                "라온누리치과",
                "365laonnuri",
                "224494419968",
                [comment(1, "안녕하세요<br>반갑습니다")],
            )
        ],
        [],
        NOW,
    )
    assert "댓글 1: “안녕하세요 반갑습니다”" in text
    assert "<br>" not in text


def test_split_message_keeps_blank_line_layout():
    text = main.build_message(
        [
            finding("이비안한의원", "777maim", "224341255490", [comment(1, "가" * 50)]),
            finding("온결치과", "365ongyeol", "224508557853", [comment(2, "나" * 50)]),
        ],
        [],
        NOW,
    )
    chunks = main.split_message(text, 120)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")
