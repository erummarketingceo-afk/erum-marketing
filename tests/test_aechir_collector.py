"""에시르 트래커 수집/판정 테스트.

실행: python -m tests.test_aechir_collector  (저장소 루트에서)
네이버에 접속하지 않는다. `_fetch_html`을 가짜 응답으로 바꿔 쓴다.
"""

from aechir_rank_tracker import collector as c

CARD = '<div class="fds-ugc-ur-desk"><a href="https://blog.naver.com/{bid}/{pid}">{title}</a></div>'
CAFE_CARD = '<div class="fds-ugc-ur-desk"><a href="https://cafe.naver.com/{cid}/{pid}?art=x">cafe</a></div>'


def _unified(cards, title="키워드 : 네이버 검색"):
    return f"<html><head><title>{title}</title></head><body>{''.join(cards)}</body></html>"


def _blogtab(posts, title="키워드 : 네이버 블로그검색"):
    body = "".join(
        f'<div class="bx"><a href="https://blog.naver.com/{bid}/{pid}">글</a></div>' for bid, pid in posts
    )
    return f"<html><head><title>{title}</title></head><body>{body}</body></html>"


def _run(monkeypatch_pages, keyword="울산 쥬베룩", target="https://blog.naver.com/ulsanaechir/1",
         known_blog_ids=None, known_cafe_ids=None, known_cafe_posts=None):
    def fake_fetch(url):
        return monkeypatch_pages["blog" if "tab.blog" in url else "integ"]

    original = c._fetch_html
    c._fetch_html = fake_fetch
    try:
        return c.check_keyword(
            keyword,
            target,
            known_blog_ids=known_blog_ids,
            known_cafe_ids=known_cafe_ids,
            known_cafe_posts=known_cafe_posts,
            delay=0,
        )
    finally:
        c._fetch_html = original


def test_our_post_rank_found():
    integ = _unified([
        CARD.format(bid="other1", pid=11, title="남의 글"),
        CARD.format(bid="ulsanaechir", pid=1, title="우리 글"),
        CARD.format(bid="other2", pid=12, title="남의 글"),
    ])
    blog = _blogtab([("other1", 11), ("ulsanaechir", 1)])
    res = _run({"integ": integ, "blog": blog})
    assert res["integ_label"] == "2위", res
    assert res["blog_label"] == "2위", res


def test_cafe_channel_counts_as_exposed():
    integ = _unified([
        CAFE_CARD.format(cid="fncad", pid=999),
        CAFE_CARD.format(cid="other", pid=998),
    ])
    blog = _blogtab([("a", 1), ("b", 2)])
    res = _run({"integ": integ, "blog": blog}, keyword="울산쥬베룩",
               target="https://cafe.naver.com/fncad/495833",
               known_cafe_ids={"fncad"})
    assert res["integ_label"] == "1위", res
    assert res["blog_label"] == "미노출", res


def test_no_our_post_is_exposed_absent():
    integ = _unified([CARD.format(bid="other1", pid=11, title="남의 글")])
    blog = _blogtab([("other1", 11)])
    res = _run({"integ": integ, "blog": blog})
    assert res["integ_label"] == "미노출", res
    assert res["blog_label"] == "미노출", res


def test_empty_unified_page_is_read_error_not_unexposed():
    # 카드도 글 링크도 없는 응답(구조 변경/빈 페이지)은 '미노출'이 아니라 읽기 실패다.
    integ = _unified([], title="키워드 : 네이버 검색")
    blog = _blogtab([("a", 1)])
    try:
        _run({"integ": integ, "blog": blog})
    except c.QueryReadError:
        return
    raise AssertionError("빈 통합검색 페이지를 미노출로 처리했습니다.")


def test_unified_page_without_cards_but_with_links_is_ok():
    # 카드 선택자가 사라져도 글 링크가 있으면 예전 방식으로 순위를 읽는다.
    integ = _unified(['<a href="https://blog.naver.com/ulsanaechir/1">우리 글</a>'])
    blog = _blogtab([("ulsanaechir", 1)])
    res = _run({"integ": integ, "blog": blog})
    assert res["integ_label"] == "1위", res


def test_blog_tab_without_marker_is_read_error():
    # 블로그탭 파라미터가 먹지 않아 통합검색 페이지가 오면 블탭 순위로 읽지 않는다.
    integ = _unified([CARD.format(bid="other1", pid=11, title="남의 글")])
    blog = _blogtab([("other1", 11)], title="키워드 : 네이버 검색")
    try:
        _run({"integ": integ, "blog": blog})
    except c.QueryReadError:
        return
    raise AssertionError("블로그탭이 아닌 응답을 그대로 읽었습니다.")


def test_has_post_links():
    assert c._has_post_links('<a href="https://blog.naver.com/a/1">x</a>')
    assert c._has_post_links('<a href="https://cafe.naver.com/a/1">x</a>')
    assert not c._has_post_links("<html><body>차단</body></html>")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("모든 에시르 수집 테스트 통과")
