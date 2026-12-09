import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blog_comment_watch"))

import commands  # noqa: E402

BOT = "erum_blog_comment_bot"


@pytest.mark.parametrize(
    "text,action,blog_id,vendor",
    [
        (f"@{BOT} 추가 라온누리치과 https://blog.naver.com/saqina654", "add", "saqina654", "라온누리치과"),
        (f"@{BOT} 추가 라온누리치과 https://blog.naver.com/saqina654 추가해줘", "add", "saqina654", "라온누리치과"),
        (f"@{BOT} 추가 https://blog.naver.com/newblog19", "add", "newblog19", ""),
        ("/add 라온누리치과 https://blog.naver.com/saqina654", "add", "saqina654", "라온누리치과"),
        (f"/add@{BOT} 라온누리치과 https://blog.naver.com/saqina654", "add", "saqina654", "라온누리치과"),
        (f"@{BOT} 라온누리치과 블로그 https://m.blog.naver.com/saqina654/224494419968 추가해줘", "add", "saqina654", "라온누리치과"),
        (f"@{BOT} 삭제 https://blog.naver.com/saqina654", "remove", "saqina654", ""),
        (f"@{BOT} 목록", "list", "", ""),
        ("/list", "list", "", ""),
        (f"/list@{BOT}", "list", "", ""),
        (f"@{BOT} 현재 목록 보여줘", "list", "", ""),
        (f"@{BOT} 목록에서 https://blog.naver.com/saqina654 빼줘", "remove", "saqina654", ""),
        (f"@{BOT} 송하림 세무사 hrhrhrhrhr09 추가해줘", "add", "hrhrhrhrhr09", "송하림 세무사"),
    ],
)
def test_parse_message(text, action, blog_id, vendor):
    parsed = commands.parse_message(text, BOT)
    assert parsed is not None, text
    assert parsed["action"] == action
    assert parsed["blog_id"] == blog_id
    assert parsed["vendor"] == vendor


def test_mention_without_command_is_help():
    parsed = commands.parse_message(f"@{BOT}", BOT)
    assert parsed["action"] == "help"


def test_plain_chat_is_ignored():
    assert commands.parse_message("오늘 댓글 확인 부탁드립니다", BOT) is None


def test_add_remove_roundtrip():
    targets = [
        {"vendor": "라온누리치과", "blog_ids": ["saqina654"]},
        {"vendor": "기타", "blog_ids": ["abritaa"]},
    ]
    assert commands.add_blog(targets, "newid22", "에시르의원")[1] == "에시르의원"
    assert targets[-1]["vendor"] == "기타"
    assert targets[1] == {"vendor": "에시르의원", "blog_ids": ["newid22"]}

    assert commands.add_blog(targets, "saqina654", "라온누리치과")[0] is False

    ok, vendor = commands.remove_blog(targets, "newid22")
    assert ok and vendor == "에시르의원"
    assert all(t["vendor"] != "에시르의원" for t in targets)


def test_add_existing_blog_moves_vendor():
    targets = [
        {"vendor": "기타", "blog_ids": ["saqina654"]},
        {"vendor": "라온누리치과", "blog_ids": ["365laonnuri"]},
    ]
    commands.add_blog(targets, "saqina654", "라온누리치과")
    assert targets == [{"vendor": "라온누리치과", "blog_ids": ["365laonnuri", "saqina654"]}]
