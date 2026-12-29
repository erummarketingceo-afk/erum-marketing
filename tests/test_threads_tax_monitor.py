"""스레드 세무사 찾는 글 모니터(scripts/threads_tax_monitor.py) 파서/중복/기준선 검증."""

import base64
import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "threads_tax_monitor", Path(__file__).resolve().parents[1] / "scripts" / "threads_tax_monitor.py"
)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def bing_ck(url: str) -> str:
    u = "a1" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=abc&ptn=3&u={u}"


BING_HTML = f"""
<html><body><ol id="b_results">
<li class="b_algo"><h2><a href="{bing_ck('https://www.threads.com/@taxuser1/post/ABC123?xmt=1')}" h="ID=SERP">세무사 추천 좀 해주세요</a></h2>
<div class="b_caption"><p>부산에서 개인사업자 기장 맡을 세무사 추천 부탁드립니다.</p></div></li>
<li class="b_algo"><h2><a href="https://www.threads.net/@taxuser2/post/DEF456">세무법인 어디가 좋을까요</a></h2>
<p>법인 세무조사 대응 가능한 세무법인 찾습니다.</p></li>
<li class="b_algo"><h2><a href="https://example.com/not-threads">잡글</a></h2><p>세무사 광고 페이지</p></li>
</ol></body></html>
"""

DDG_HTML = """
<html><body>
<div class="result"><h2><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.threads.com%2F%40ddguser%2Fpost%2FZZZ999&rut=1">청년창업세액감면 질문</a></h2>
<a class="result__snippet">청년창업세액감면 받으려는데 세무사 상담 필요해요</a></div>
</body></html>
"""

BING_RSS = """<?xml version="1.0" encoding="utf-8" ?><rss version="2.0"><channel><title>Bing</title>
<item><title>세무사님 소개해주세요</title><link>https://www.threads.com/@rssuser/post/RSS001</link>
<description>서울 종로 쪽 세무사님 소개 부탁드려요</description><pubDate>Mon, 29 Dec 2026 01:00:00 GMT</pubDate></item>
</channel></rss>"""

GOOGLE_HTML = """
<html><body>
<a href="/url?q=https://www.threads.com/@guser/post/GGG001&sa=U&ved=x"><h3>세무법인 추천</h3></a>
<a href="https://www.threads.com/@guser2/post/GGG002"><h3>부가세 신고</h3></a>
</body></html>
"""


def test_canonical_url_and_intent():
    found = m.canonical_threads_url("https://www.threads.net/@some.user/post/XYZ-1_2?hl=ko")
    assert found == ("https://www.threads.com/@some.user/post/XYZ-1_2", "some.user", "XYZ-1_2")
    assert m.canonical_threads_url("https://example.com/@a/post/b") is None
    assert m.DIRECT_RE.search("세무사 추천 좀 해주세요")
    assert m.DIRECT_RE.search("세무법인 어디가 좋을까요")
    assert not m.DIRECT_RE.search("부가세 신고 기간이네요")


def test_bing_html_parser(monkeypatch):
    monkeypatch.setattr(m, "http_get", lambda url, headers=None, data=None, timeout=25: (200, BING_HTML))
    raw = m.search_bing_html("site:threads.com 세무사 추천")
    assert [r["url"] for r in raw] == [
        "https://www.threads.com/@taxuser1/post/ABC123?xmt=1",
        "https://www.threads.net/@taxuser2/post/DEF456",
        "https://example.com/not-threads",
    ]
    item = m.make_item(raw[0]["url"], raw[0]["title"], raw[0]["snippet"], "세무사 추천", "bing_html")
    assert item["url"] == "https://www.threads.com/@taxuser1/post/ABC123"
    assert item["intent"] == "direct" and item["is_tax_related"]
    assert m.make_item(raw[2]["url"], raw[2]["title"], raw[2]["snippet"], "세무사 추천", "bing_html") is None


def test_bing_rss_parser(monkeypatch):
    monkeypatch.setattr(m, "http_get", lambda url, headers=None, data=None, timeout=25: (200, BING_RSS))
    raw = m.search_bing_rss("site:threads.com 세무사님")
    assert len(raw) == 1 and raw[0]["url"].endswith("/@rssuser/post/RSS001")
    assert "종로" in raw[0]["snippet"]


def test_ddg_html_parser(monkeypatch):
    monkeypatch.setattr(m, "http_get", lambda url, headers=None, data=None, timeout=25: (200, DDG_HTML))
    raw = m.search_ddg_html("site:threads.com 청년창업세액감면")
    assert raw[0]["url"] == "https://www.threads.com/@ddguser/post/ZZZ999"
    assert "세무사 상담" in raw[0]["snippet"]


def test_ddg_blocked(monkeypatch):
    monkeypatch.setattr(m, "http_get", lambda url, headers=None, data=None, timeout=25: (202, "<html>anomaly challenge</html>"))
    with pytest.raises(m.EngineBlocked):
        m.search_ddg_html("site:threads.com 세무법인")


def test_google_parser(monkeypatch):
    monkeypatch.setattr(m, "http_get", lambda url, headers=None, data=None, timeout=25: (200, GOOGLE_HTML))
    raw = m.search_google_html("site:threads.com 세무법인")
    urls = [r["url"] for r in raw]
    assert "https://www.threads.com/@guser/post/GGG001" in urls
    assert "https://www.threads.com/@guser2/post/GGG002" in urls


def test_collect_falls_back_and_prioritizes(monkeypatch):
    calls = []

    def fake_bing(query, freshness="ez5_2"):
        calls.append(("bing", query))
        raise m.EngineBlocked("blocked")

    def fake_rss(query, freshness="ez5_2"):
        calls.append(("rss", query))
        return [{"url": f"https://www.threads.com/@u/post/P{len(calls)}", "title": "세무사 찾아요", "snippet": "세무사 구해요 사업자 기장"}]

    monkeypatch.setitem(m.ENGINE_FUNCS, "bing_html", fake_bing)
    monkeypatch.setitem(m.ENGINE_FUNCS, "bing_rss", fake_rss)
    items, errors, stats = m.collect(["세무법인", "기장"], ["bing_html", "bing_rss"], sleep_s=0)
    assert len(items) == 2
    assert stats["bing_html"]["blocked"] == 1
    assert stats["bing_rss"]["calls"] == 2  # 첫 키워드에서 성공 -> 1순위 고정, bing_html 재시도 없음
    assert all(it["source"] == "bing_rss" for it in items)


def test_main_baseline_then_new_only(tmp_path, monkeypatch):
    found = [
        {"url": "https://www.threads.com/@a/post/1", "author": "a", "post_code": "1", "title": "세무사 추천",
         "text": "세무사 추천해 주세요", "keyword": "세무사 추천", "source": "bing_html", "intent": "direct", "is_tax_related": True},
    ]
    monkeypatch.setattr(m, "collect", lambda *a, **k: (list(found), [], {"bing_html": {"calls": 1, "raw": 1, "threads_posts": 1, "blocked": 0}}))
    seen, latest = tmp_path / "seen.json", tmp_path / "latest.json"
    args = ["--seen", str(seen), "--latest", str(latest), "--keywords", "세무사 추천", "--sleep", "0"]

    # 첫 실행: 기준선만 저장, latest 없음
    assert m.main(args) == 0
    assert seen.exists() and not latest.exists()

    # 같은 글뿐이면 새 글 없음 -> latest 그대로 없음
    assert m.main(args) == 0
    assert not latest.exists()

    # 새 글이 생기면 latest 갱신 + seen 추가
    found.append({"url": "https://www.threads.com/@b/post/2", "author": "b", "post_code": "2", "title": "세무법인",
                  "text": "세무법인 찾아요", "keyword": "세무법인", "source": "bing_html", "intent": "direct", "is_tax_related": True})
    assert m.main(args) == 0
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["has_new"] and data["new_count"] == 1 and data["items"][0]["author"] == "b"
    first_run_id = data["run_id"]

    # 또 같은 상태면 latest 는 손대지 않는다 (run_id 유지)
    assert m.main(args) == 0
    assert json.loads(latest.read_text(encoding="utf-8"))["run_id"] == first_run_id


def test_empty_first_run_still_reports_later(tmp_path, monkeypatch):
    """첫 실행에 검색이 0건이어도, 그 다음 찾은 글은 새 글로 보고돼야 한다."""
    results = [[], [{"url": "https://www.threads.com/@c/post/9", "author": "c", "post_code": "9", "title": "세무법인",
                      "text": "세무법인 찾아요", "keyword": "세무법인", "source": "serper", "intent": "direct", "is_tax_related": True}]]
    monkeypatch.setattr(m, "collect", lambda *a, **k: (results.pop(0), [], {}))
    seen, latest = tmp_path / "seen.json", tmp_path / "latest.json"
    args = ["--seen", str(seen), "--latest", str(latest), "--keywords", "세무법인", "--sleep", "0"]
    assert m.main(args) == 0   # 첫 실행: 기준선(0건) + initialized
    assert seen.exists() and not latest.exists()
    assert m.main(args) == 0   # 다음 실행에서 찾은 글은 새 글로 보고
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["new_count"] == 1 and data["items"][0]["author"] == "c"


def test_max_new_caps_and_leaves_rest(tmp_path, monkeypatch):
    found = [
        {"url": f"https://www.threads.com/@u/post/{i}", "author": "u", "post_code": str(i), "title": "세무사",
         "text": f"세무사 구해요 {i}", "keyword": "세무사 구해요", "source": "bing_html", "intent": "direct", "is_tax_related": True}
        for i in range(5)
    ]
    state = {"version": 1, "initialized": True, "seen": {f"https://www.threads.com/@old/post/{i}": {"first_seen": m.iso()} for i in range(3)}}
    (tmp_path / "seen.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(m, "collect", lambda *a, **k: (list(found), [], {}))
    latest = tmp_path / "latest.json"
    rc = m.main(["--seen", str(tmp_path / "seen.json"), "--latest", str(latest), "--max-new", "2", "--keywords", "x", "--sleep", "0"])
    assert rc == 0
    data = json.loads(latest.read_text(encoding="utf-8"))
    assert data["new_count"] == 2 and data["remaining_unreported"] == 3
