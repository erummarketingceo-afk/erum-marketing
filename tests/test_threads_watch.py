"""스레드 댓글 점검(threads_watch) 분류/보고문/보고 파일/토큰 암호화 검증."""

import importlib.util
import json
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


# ---------------------------------------------------------------- latest_report
def _fixture_result():
    post2 = {
        "id": "200",
        "text": "두 번째 게시글 본문입니다.",
        "permalink": "https://www.threads.com/@tooth_bae/post/DEF",
        "shortcode": "DEF",
    }
    long_comment = "가" * 350  # 보고 파일에는 자르지 않고 전체가 실려야 한다
    return {
        "posts_scanned": 2,
        "conversations_checked": 2,
        "errors": [],
        "new_unanswered": [
            {
                "post": POST,
                "comment": item("1", "user_a", long_comment, ts="2026-12-20T01:00:00+0000"),
                "my_reply": None,
            },
            {"post": post2, "comment": item("2", "user_b", "원댓글 내용", parent="200"), "my_reply": None},
        ],
        "new_followups": [
            {
                "post": POST,
                "comment": item("4", "user_c", "추가 대댓글 내용", parent="3"),
                "my_reply": item("3", ME, "우리 답글 내용", parent="2", owned=True),
            }
        ],
        "total_unanswered": 2,
        "total_followups": 1,
    }


def test_build_report_and_markdown():
    now = datetime(2026, 12, 20, 13, 20, tzinfo=main.KST)
    report = main.build_report(_fixture_result(), now)
    assert report["version"] == 1
    assert report["report_date"] == "2026-12-20"
    assert report["has_new"] is True
    assert report["unanswered_count"] == 2
    assert report["followup_count"] == 1
    assert report["total_unanswered"] == 2 and report["total_followup"] == 1
    assert report["posts_scanned"] == 2 and report["conversations_checked"] == 2
    assert report["errors"] == []

    assert len(report["posts"]) == 2
    first = report["posts"][0]
    assert first["post"]["id"] == "100"
    assert first["post"]["text"] == POST["text"]
    assert first["post"]["link"] == POST["permalink"]
    assert [c["id"] for c in first["unanswered"]] == ["1"]
    c1 = first["unanswered"][0]
    assert c1["author"] == "user_a"
    assert c1["text"] == "가" * 350
    assert c1["link"] == "https://www.threads.com/@user_a/post/1"
    assert c1["created_at"] == "2026-12-20T10:00:00+09:00"
    assert "my_reply" not in c1
    assert [c["id"] for c in first["followups"]] == ["4"]
    assert first["followups"][0]["my_reply"]["id"] == "3"
    assert first["followups"][0]["my_reply"]["text"] == "우리 답글 내용"
    assert first["followups"][0]["my_reply"]["link"] == "https://www.threads.com/@tooth_bae/post/3"
    assert report["posts"][1]["post"]["id"] == "200"
    assert [c["id"] for c in report["posts"][1]["unanswered"]] == ["2"]
    assert report["posts"][1]["followups"] == []

    md = main.build_markdown(report)
    assert "# 365온결치과 스레드 댓글 보고 (2026-12-20)" in md
    assert "- 새 미답변 원댓글: 2건" in md
    assert "- 새 추가 대댓글: 1건" in md
    assert "- 현재 미답변 원댓글 총 2건" in md
    assert "## 미답변 원댓글 (2건)" in md
    assert "## 내 답글 밑 추가 대댓글 (1건)" in md
    assert "가" * 350 in md  # 자르지 않은 전문
    assert "우리 답글 내용" in md
    assert "추가 대댓글 내용" in md
    assert "https://www.threads.com/@user_a/post/1" in md
    assert "https://www.threads.com/@tooth_bae/post/DEF" in md
    assert md.count("### ㅁ 게시글") == 3


def test_build_report_empty_has_new_false():
    report = main.build_report(
        {
            "new_unanswered": [],
            "new_followups": [],
            "errors": [],
            "total_unanswered": 3,
            "total_followups": 0,
            "posts_scanned": 11,
            "conversations_checked": 11,
        },
        datetime(2026, 12, 21, 10, 32, tzinfo=main.KST),
    )
    assert report["report_date"] == "2026-12-21"
    assert report["has_new"] is False
    assert report["unanswered_count"] == 0
    assert report["followup_count"] == 0
    assert report["posts"] == []
    assert report["total_unanswered"] == 3
    md = main.build_markdown(report)
    assert "새로 확인된 미답변 원댓글은 없습니다." in md
    assert "새로 달린 추가 대댓글도 없습니다." in md
    assert "### ㅁ 게시글" not in md


def _set_main_env(monkeypatch):
    monkeypatch.setenv("THREADS_TOKEN_KEY", secrets.token_hex(32))
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "TEST_TOKEN")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-BOT")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "7870055402")
    monkeypatch.setattr(main, "api_get", lambda token, path, params=None: {"id": "1", "username": ME})


def test_main_writes_latest_report_without_telegram(monkeypatch, tmp_path):
    _set_main_env(monkeypatch)
    monkeypatch.setattr(main, "scan", lambda token, state, me, full_report=False: _fixture_result())

    def fail_send(*args, **kwargs):
        raise AssertionError("기본 실행에서는 텔레그램을 보내면 안 된다")

    monkeypatch.setattr(main, "send_telegram", fail_send)

    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps({"version": 1, "reported": {"old1": {"kind": "unanswered", "date": "2026-12-19"}}}),
        encoding="utf-8",
    )
    report_path = tmp_path / "latest_report.json"
    md_path = tmp_path / "latest_report.md"

    rc = main.main(
        [
            "--state", str(state_path),
            "--token-file", str(tmp_path / "no_token.json"),
            "--report-json", str(report_path),
            "--report-md", str(md_path),
        ]
    )
    assert rc == 0

    today = datetime.now(main.KST).strftime("%Y-%m-%d")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["report_date"] == today
    assert report["has_new"] is True
    assert report["unanswered_count"] == 2
    assert report["followup_count"] == 1
    assert len(report["posts"]) == 2
    assert "## 미답변 원댓글 (2건)" in md_path.read_text(encoding="utf-8")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    # 기존 reported 목록은 유지되고 새 항목만 추가된다
    assert "old1" in state["reported"]
    assert state["reported"]["1"]["kind"] == "unanswered"
    assert state["reported"]["2"]["kind"] == "unanswered"
    assert state["reported"]["4"]["kind"] == "followup"
    assert state["last_report_date"] == today
    assert state["last_report"] == {
        "unanswered": 2,
        "followup": 1,
        "total_unanswered": 2,
        "total_followup": 1,
        "posts_scanned": 2,
        "conversations_checked": 2,
        "errors": 0,
    }


def test_main_telegram_only_with_flag(monkeypatch, tmp_path):
    _set_main_env(monkeypatch)
    monkeypatch.setattr(main, "scan", lambda token, state, me, full_report=False: _fixture_result())
    sent = []
    monkeypatch.setattr(main, "send_telegram", lambda token, chat, text: sent.append((token, chat, text)))

    rc = main.main(
        [
            "--telegram",
            "--state", str(tmp_path / "state.json"),
            "--token-file", str(tmp_path / "no_token.json"),
            "--report-json", str(tmp_path / "latest_report.json"),
            "--report-md", str(tmp_path / "latest_report.md"),
        ]
    )
    assert rc == 0
    assert len(sent) == 1
    assert sent[0][0] == "123456:TEST-BOT"
    assert sent[0][1] == "7870055402"
    assert "[미답변 원댓글] 2건" in sent[0][2]
    # 파일도 같이 저장된다
    assert (tmp_path / "latest_report.json").exists()
    assert (tmp_path / "latest_report.md").exists()


def test_main_zero_new_updates_date_and_has_new_false(monkeypatch, tmp_path):
    _set_main_env(monkeypatch)
    empty = {
        "posts_scanned": 11,
        "conversations_checked": 11,
        "errors": [],
        "new_unanswered": [],
        "new_followups": [],
        "total_unanswered": 7,
        "total_followups": 2,
    }
    monkeypatch.setattr(main, "scan", lambda token, state, me, full_report=False: empty)

    def fail_send(*args, **kwargs):
        raise AssertionError("텔레그램 발송 금지")

    monkeypatch.setattr(main, "send_telegram", fail_send)

    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps({"version": 1, "reported": {"keep": {"kind": "followup", "date": "2026-12-19"}}}),
        encoding="utf-8",
    )
    report_path = tmp_path / "latest_report.json"
    md_path = tmp_path / "latest_report.md"
    report_path.write_text(
        json.dumps(
            {
                "version": 1,
                "report_date": "2026-12-19",
                "has_new": True,
                "unanswered_count": 5,
                "followup_count": 0,
                "posts": [{"post": {"id": "x"}}],
            }
        ),
        encoding="utf-8",
    )
    md_path.write_text("어제 보고", encoding="utf-8")

    rc = main.main(
        [
            "--state", str(state_path),
            "--token-file", str(tmp_path / "no_token.json"),
            "--report-json", str(report_path),
            "--report-md", str(md_path),
        ]
    )
    assert rc == 0

    today = datetime.now(main.KST).strftime("%Y-%m-%d")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["report_date"] == today
    assert report["has_new"] is False
    assert report["unanswered_count"] == 0
    assert report["followup_count"] == 0
    assert report["posts"] == []
    assert report["total_unanswered"] == 7
    assert report["total_followup"] == 2
    md = md_path.read_text(encoding="utf-8")
    assert "새로 확인된 미답변 원댓글은 없습니다." in md
    assert "어제 보고" not in md

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["reported"] == {"keep": {"kind": "followup", "date": "2026-12-19"}}
    assert state["last_report_date"] == today
    assert state["last_report"]["unanswered"] == 0 and state["last_report"]["followup"] == 0


def test_main_dry_run_writes_nothing(monkeypatch, tmp_path, capsys):
    _set_main_env(monkeypatch)
    monkeypatch.setattr(main, "scan", lambda token, state, me, full_report=False: _fixture_result())

    def fail_send(*args, **kwargs):
        raise AssertionError("dry-run 에서는 텔레그램 발송 금지")

    monkeypatch.setattr(main, "send_telegram", fail_send)
    state_path = tmp_path / "state.json"
    report_path = tmp_path / "latest_report.json"
    md_path = tmp_path / "latest_report.md"

    rc = main.main(
        [
            "--dry-run",
            "--state", str(state_path),
            "--token-file", str(tmp_path / "no_token.json"),
            "--report-json", str(report_path),
            "--report-md", str(md_path),
        ]
    )
    assert rc == 0
    assert not state_path.exists()
    assert not report_path.exists()
    assert not md_path.exists()
    out = capsys.readouterr().out
    assert "## 미답변 원댓글 (2건)" in out
