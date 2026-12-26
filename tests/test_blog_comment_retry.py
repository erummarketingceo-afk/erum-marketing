"""네이버 댓글 API 일시적 서버 오류 시 자동 재시도 확인."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blog_comment_watch"))

import naver  # noqa: E402


def jsonp(payload: dict) -> str:
    return "cb(" + json.dumps(payload, ensure_ascii=False) + ");"


VERTX_ERROR = jsonp(
    {
        "success": False,
        "code": "E",
        "message": "Error [VertxException] : Back-end server error.",
    }
)
OK_RESPONSE = jsonp(
    {
        "success": True,
        "code": 1000,
        "result": {
            "commentList": [{"commentNo": 101, "contents": "반갑습니다"}],
            "pageModel": {"totalPages": 1},
        },
    }
)


def test_retry_once_then_success(monkeypatch):
    responses = [VERTX_ERROR, OK_RESPONSE]
    calls = []
    sleeps = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return responses[len(calls) - 1]

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: sleeps.append(seconds))

    page = naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert len(calls) == 2
    assert sleeps == [1]
    assert page["comments"] == [{"commentNo": 101, "contents": "반갑습니다"}]
    assert page["total_pages"] == 1


def test_retry_twice_then_success(monkeypatch):
    responses = [VERTX_ERROR, VERTX_ERROR, OK_RESPONSE]
    calls = []
    sleeps = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return responses[len(calls) - 1]

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: sleeps.append(seconds))

    page = naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert len(calls) == 3
    assert sleeps == [1, 2]
    assert page["comments"][0]["commentNo"] == 101


def test_three_failures_raise_scout_error(monkeypatch):
    calls = []
    sleeps = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return VERTX_ERROR

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: sleeps.append(seconds))

    with pytest.raises(naver.ScoutError, match="VertxException"):
        naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert len(calls) == 3
    assert sleeps == [1, 2]


def test_non_transient_error_is_not_retried(monkeypatch):
    calls = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return jsonp({"success": False, "code": "E", "message": "권한이 없습니다."})

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: pytest.fail("sleep called"))

    with pytest.raises(naver.ScoutError, match="권한이 없습니다"):
        naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert len(calls) == 1


def test_closed_post_still_returns_closed_without_retry(monkeypatch):
    calls = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return jsonp({"success": False, "code": "E", "message": "게시중단된 게시물입니다."})

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: pytest.fail("sleep called"))

    page = naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert page == {"comments": [], "total_pages": 1, "closed": True}
    assert len(calls) == 1


def test_json_decode_error_still_raises_without_retry(monkeypatch):
    calls = []

    def fake_http(url, referer=None, retries=3):
        calls.append(url)
        return "cb(not-json);"

    monkeypatch.setattr(naver, "_http_get", fake_http)
    monkeypatch.setattr(naver, "_sleep", lambda seconds: pytest.fail("sleep called"))

    with pytest.raises(naver.ScoutError, match="댓글 응답 해석 실패"):
        naver.get_comments_page("shinederma12", "1000001", "224242004965", 1)

    assert len(calls) == 1
