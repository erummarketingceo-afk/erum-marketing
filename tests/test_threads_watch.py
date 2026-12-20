"""스레드 댓글 점검(threads_watch) 분류/보고문/토큰 암호화 검증."""

import importlib.util
import secrets
from datetime import datetime
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "threads_watch_main", Path(__file__).resolve().parents[1] / "threads_watch" / "main.py"
)
main = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(main)

ME = "tooth_bae"
POST = {
    "id": "100",
    "text": "치과 관련 글 본문입니다.",
    "permalink": "https://www.threads.com/@tooth_bae/post/ABC",
    "shortcode": "ABC",
}


def item(
    id_,
    username,
    text="",
    parent="100",
    owned=False,
    hidden="NOT_HUSHED",
    ts="2026-12-19T01:00:00+0000",
    media_type="TEXT_POST",
):
    node = {
        "id": id_,
        "username": username,
        "text": text,
        "timestamp": ts,
        "permalink": f"https://www.threads.com/@{username}/post/{id_}",
        "hide_status": hidden,
        "is_reply_owned_by_me": owned,
        "media_type": media_type,
    }
    if parent:
        node["replied_to"] = {"id": parent}
    return node


def test_roundtrip_token_encrypt_decrypt():
    key = secrets.token_hex(32)
    blob = main.encrypt_token("THLONGTOKEN123", key)
    assert "THLONGTOKEN123" not in str(blob)
    assert main.decrypt_token(blob, key) == "THLONGTOKEN123"

    other = secrets.token_hex(32)
    with pytest.raises(ValueError):
        main.decrypt_token(blob, other)

    tampered = dict(blob)
    tampered["ct"] = blob["ct"][:-2] + ("AA" if not blob["ct"].endswith("AA") else "BB")
    with pytest.raises(ValueError):
        main.decrypt_token(tampered, key)


def test_key_derived_from_telegram_token(monkeypatch):
    monkeypatch.delenv("THREADS_TOKEN_KEY", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-BOT-TOKEN")
    k1 = main.get_key_hex()
    k2 = main.get_key_hex()
    assert k1 == k2 and len(k1) == 64
    blob = main.encrypt_token("THREADS_LONG_TOKEN", k1)
    assert main.decrypt_token(blob, k1) == "THREADS_LONG_TOKEN"


def test_classify_unanswered_and_followups():
    items = [
        item("1", "user_a", "답글 없는 원댓글"),                      # 미답변 원댓글
        item("2", "user_b", "답글 단 원댓글"),
        item("3", ME, "우리 답글", parent="2", owned=True),             # 2 아래 우리 답글 -> 2는 미답변 아님
        item("4", "user_b", "추가 대댓글", parent="3"),                  # 3(우리 답글) 밑 추가 대댓글
        item("5", "user_c", "또 다른 원댓글"),
        item("6", "user_d", "다른 사람끼리 대화", parent="5"),           # 5 아래 우리 답글 없음 -> 5 미답변
        item("7", "user_e", "이미 답한 대댓글"),
        item("8", ME, "우리 답글", parent="7", owned=True),
        item("9", "user_f", "숨긴 댓글", hidden="HIDDEN"),
        item("10", "user_g", "우리가 답한 원댓글"),
        item("11", ME, "우리 답글", parent="10", owned=True),
        item("12", "user_g", "그 답글 밑 추가 대댓글", parent="11"),
        item("13", ME, "재답글", parent="12", owned=True),             # 12는 이미 응대 -> 제외
    ]
    unanswered, followups = main.classify_conversation(POST, items, ME)
    assert [c["id"] for c in unanswered] == ["1", "5"]
    assert [c["id"] for c in followups] == ["4"]
    assert followups[0]["_parent_reply"]["id"] == "3"


def test_comment_text_for_media_only_comment():
    assert main.comment_text(item("1", "u", "", media_type="IMAGE")) == "(사진 댓글)"
    assert main.comment_text(item("2", "u", "", media_type="TEXT_POST")) == "(내용 없음)"
    assert main.comment_text(item("3", "u", "안녕", media_type="IMAGE")) == "“안녕”"


def test_build_message_sections_and_links():
    result = {
        "new_unanswered": [
            {"post": POST, "comment": item("1", "user_a", "원댓글 내용", ts="2026-12-19T01:00:00+0000"), "my_reply": None},
            {"post": POST, "comment": item("2", "user_b", "두 번째 댓글", ts="2026-12-19T02:00:00+0000"), "my_reply": None},
        ],
        "new_followups": [
            {
                "post": POST,
                "comment": item("4", "user_c", "추가 대댓글 내용", parent="3"),
                "my_reply": item("3", ME, "우리 답글 내용", parent="2", owned=True),
            }
        ],
        "errors": [],
        "total_unanswered": 2,
    }
    msg = main.build_message(result, datetime(2026, 12, 20, 10, 32, tzinfo=main.KST))
    assert "12월 20일" in msg
    assert "[미답변 원댓글] 2건" in msg
    assert "[내 답글 밑 추가 대댓글] 1건" in msg
    # 게시글 제목/링크는 게시글당 한 번만
    assert msg.count("ㅁ 게시글 “치과 관련 글 본문입니다.”") == 2
    assert msg.count("https://www.threads.com/@tooth_bae/post/ABC") == 2
    assert "1. @user_a (12.19 10:00)" in msg
    assert "“원댓글 내용”" in msg
    assert "https://www.threads.com/@user_a/post/1" in msg
    assert "3. @user_c (12.19 10:00)" in msg
    assert "내 답글 (12.19 10:00): “우리 답글 내용”" in msg
    assert "(현재 미답변 원댓글 총 2건)" in msg


def test_build_message_when_nothing_new():
    msg = main.build_message(
        {"new_unanswered": [], "new_followups": [], "errors": [], "total_unanswered": 0},
        datetime(2026, 12, 20, 10, 32, tzinfo=main.KST),
    )
    assert "새로 확인된 미답변 원댓글은 없습니다." in msg
    assert "새로 달린 추가 대댓글도 없습니다." in msg


def test_split_message_respects_limit():
    blocks = [f"항목 {i}: " + "가" * 80 for i in range(30)]
    text = "\n\n".join(blocks)
    chunks = main.split_message(text, 500)
    assert all(len(c) <= 500 for c in chunks)
    assert sum(c.count("항목 ") for c in chunks) == 30


def test_scan_collects_unanswered_and_followups(monkeypatch):
    posts = [
        {"id": "100", "text": "우리 글", "permalink": "https://www.threads.com/@tooth_bae/post/P1", "has_replies": True},
        {"id": "200", "text": "댓글 없는 글", "permalink": "https://www.threads.com/@tooth_bae/post/P2", "has_replies": False},
    ]
    conversation = [
        item("c1", "user_a", "미답변 원댓글", parent="100"),
        item("c2", "user_b", "답글 있는 원댓글", parent="100"),
        item("r1", ME, "우리 글 답글", parent="c2", owned=True),
        item("c3", "user_b", "추가 대댓글", parent="r1"),
    ]

    def fake_paged(token, path, params=None, max_pages=60):
        if path == "1/threads":
            return posts
        if path == "100/conversation":
            return conversation
        raise AssertionError("unexpected path " + path)

    monkeypatch.setattr(main, "paged_get", fake_paged)
    state = {"version": 1, "reported": {}}
    res = main.scan("token", state, {"id": "1", "username": ME})

    assert [x["comment"]["id"] for x in res["new_unanswered"]] == ["c1"]
    assert [x["comment"]["id"] for x in res["new_followups"]] == ["c3"]
    assert res["total_unanswered"] == 1
    assert res["total_followups"] == 1
    assert res["posts_scanned"] == 2
    assert res["conversations_checked"] == 1
    assert res["errors"] == []

    # 보고 후에는 새 항목이 없다
    state["reported"]["c1"] = {"kind": "unanswered", "date": "2026-12-20"}
    state["reported"]["c3"] = {"kind": "followup", "date": "2026-12-20"}
    res2 = main.scan("token", state, {"id": "1", "username": ME})
    assert res2["new_unanswered"] == [] and res2["new_followups"] == []
    assert res2["total_unanswered"] == 1 and res2["total_followups"] == 1
