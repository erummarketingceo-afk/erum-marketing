"""새 댓글이 0건인 날에도 텔레그램 보고가 나가고 보고 기록이 남는지 확인한다."""

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blog_comment_watch"))

import main  # noqa: E402
import naver  # noqa: E402


def write_inputs(tmp_path: Path) -> tuple[Path, Path]:
    targets = tmp_path / "targets.json"
    targets.write_text(
        json.dumps(
            {"targets": [{"vendor": "이비안한의원", "blog_ids": ["777maim"]}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps({"version": 1, "blogs": {}, "last_report_date": "2026-12-10"}),
        encoding="utf-8",
    )
    return targets, state


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1003150158468")
    messages: list[str] = []
    monkeypatch.setattr(main, "send_telegram", lambda token, chat_id, text: messages.append(text))
    monkeypatch.setattr(main, "scan", lambda targets, state, **kwargs: (state, [], []))
    return messages


def test_zero_comments_is_sent_and_recorded(tmp_path, sent):
    targets, state_path = write_inputs(tmp_path)
    assert main.main(["--targets", str(targets), "--state", str(state_path)]) == 0

    assert len(sent) == 1
    assert sent[0].endswith("새 댓글 알림\n\n금일 댓글은 없습니다.")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["last_report_date"] == datetime.now(main.KST).strftime("%Y-%m-%d")
    assert state["last_report"]["new_comments"] == 0


def test_recover_run_sends_without_marking_today(tmp_path, sent):
    targets, state_path = write_inputs(tmp_path)
    assert main.main(["--targets", str(targets), "--state", str(state_path), "--recover"]) == 0

    assert len(sent) == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    # 복구 실행은 낮에 돌기 때문에 오늘 보고 완료 표시를 남기지 않아야 밤 9시 보고가 산다.
    assert state["last_report_date"] == "2026-12-10"
    assert state["last_report"]["new_comments"] == 0


TEMP_LIST_ERROR = json.dumps(
    {
        "resultCode": "E",
        "resultMessage": "일시적으로 목록보기 기능에 장애가 발생하였습니다.잠시 후에 다시 이용해주시기 바랍니다.",
    },
    ensure_ascii=False,
)
EMPTY_BLOG_HTML = (
    '<div class="new_blog"><div class="new_blog_inner2">'
    '<strong class="pcol1">아직 작성된 글이 없습니다.</strong></div></div>'
)
NORMAL_BLOG_HTML = '<ul data-innerHTML="postList" class="list"><li>글</li></ul>'


def test_empty_blog_is_zero_posts_not_failure(monkeypatch):
    calls = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        if "PostTitleListAsync.naver" in url:
            return TEMP_LIST_ERROR
        if "PostList.naver" in url:
            return EMPTY_BLOG_HTML
        raise AssertionError(url)

    monkeypatch.setattr(naver, "_http_get", fake_http)

    listing = naver.get_all_posts("dellice1")
    assert listing["posts"] == []
    assert listing["total_count"] == 0
    assert listing["pages"] == 1
    assert len(calls) == 2


def test_listing_error_with_posts_page_is_still_failure(monkeypatch):
    def fake_http(url, referer=None, retries=3):
        if "PostTitleListAsync.naver" in url:
            return TEMP_LIST_ERROR
        return NORMAL_BLOG_HTML

    monkeypatch.setattr(naver, "_http_get", fake_http)

    with pytest.raises(naver.ScoutError, match="글 목록 응답 이상"):
        naver.get_all_posts("dellice1")


def test_empty_blog_check_failure_is_still_failure(monkeypatch):
    def fake_http(url, referer=None, retries=3):
        if "PostTitleListAsync.naver" in url:
            return TEMP_LIST_ERROR
        raise naver.ScoutError("HTTP 500")

    monkeypatch.setattr(naver, "_http_get", fake_http)

    with pytest.raises(naver.ScoutError, match="글 목록 응답 이상"):
        naver.get_all_posts("dellice1")


def test_targets_dellice1_moved_to_ibian():
    path = Path(__file__).resolve().parents[1] / "blog_comment_watch" / "targets.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    by_vendor = {t["vendor"]: t["blog_ids"] for t in data["targets"]}

    assert "dellice1" in by_vendor["이비안한의원"]
    assert "dellice1" not in by_vendor["기타"]
    all_ids = [b for t in data["targets"] for b in t["blog_ids"]]
    assert len(data["targets"]) == 9
    assert len(all_ids) == 24
    assert len(set(all_ids)) == 24
