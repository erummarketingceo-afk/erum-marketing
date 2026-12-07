import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from bs4 import BeautifulSoup

LOG = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

OUR_BLOG_ID = "ulsanaechir"
POST_URL_RE = re.compile(r"https://(blog|cafe)\.naver\.com/([a-zA-Z0-9_-]+)/(\d+)")
BLOG_ONLY_RE = re.compile(r"https://blog\.naver\.com/([a-zA-Z0-9_-]+)/(\d+)")
# 블로그탭 응답의 <title>에 붙는 문구(`... : 네이버 블로그검색`).
BLOG_TAB_MARKER = "블로그검색"

# 통합검색 1페이지의 결과 카드(블로그/카페/인기글 등 글 단위 결과) 컨테이너.
# 카드 1개 = 순위 1개. 카드 안의 반복 링크와 하위 목록 링크는 순위로 세지 않는다.
UNIFIED_CARD_SELECTOR = ".fds-ugc-ur-desk"


class BlockedError(RuntimeError):
    pass


class QueryReadError(RuntimeError):
    """검색 결과 페이지를 읽지 못했다(차단이 아니라 구조/응답 문제).

    결과를 하나도 못 읽은 페이지를 그대로 미노출로 적으면 오탐이 되므로,
    이런 경우는 '오류'로 남기고 시트에 미노출을 쓰지 않는다.
    """


@dataclass
class TargetInfo:
    kind: str  # "blog" | "cafe" | "unknown"
    owner_id: str
    post_id: str


def parse_target(url: str) -> TargetInfo:
    m = POST_URL_RE.search(url or "")
    if not m:
        return TargetInfo("unknown", "", "")
    return TargetInfo(m.group(1), m.group(2).lower(), m.group(3))


# 403/429 또는 차단 문구가 나왔을 때 재시도까지 기다리는 시간(초).
# 재시도 2회(60초, 90초) 후에도 막히면 BlockedError를 올린다.
BLOCK_RETRY_WAITS = (60.0, 90.0)
BLOCK_TEXT_MARKERS = ("자동화된 요청", "접속이 일시적으로 제한")


def _block_text_message(text: str) -> str | None:
    for marker in BLOCK_TEXT_MARKERS:
        if marker in text:
            return marker
    return None


def _fetch_html(url: str) -> str:
    """HTML을 가져온다. 403/429/차단 문구는 60초, 90초 쉬고 최대 2번 재시도한다."""
    attempts = len(BLOCK_RETRY_WAITS) + 1
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, headers=HEADERS)
        text = None
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                text = resp.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 429):
                raise
            reason = f"HTTP {exc.code} 차단 감지"
            if attempt >= attempts:
                raise BlockedError(f"{reason}: {url}") from exc
            wait = BLOCK_RETRY_WAITS[attempt - 1]
            LOG.warning("%s (%d/%d회) - %.0f초 뒤 재시도: %s", reason, attempt, attempts, wait, url)
            time.sleep(wait)
            continue

        marker = _block_text_message(text)
        if marker is None:
            return text
        reason = f"네이버 자동화 차단 문구 감지({marker})"
        if attempt >= attempts:
            raise BlockedError(f"{reason}: {url}")
        wait = BLOCK_RETRY_WAITS[attempt - 1]
        LOG.warning("%s (%d/%d회) - %.0f초 뒤 재시도: %s", reason, attempt, attempts, wait, url)
        time.sleep(wait)

    raise BlockedError(f"차단 감지 후 재시도 실패: {url}")


def _has_post_links(html: str) -> bool:
    """응답 HTML 안에 블로그/카페 글 링크가 하나라도 있는지 본다."""
    return ("blog.naver.com" in html) or ("cafe.naver.com" in html)


def _strip_non_visible(html: str) -> str:
    cleaned = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<style\b[^>]*>.*?</style>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned


def _strip_embedded_url_attrs(html: str) -> str:
    """href가 아닌 속성값(이미지 메타데이터 JSON 등)에 박힌 포스트 URL을 지운다.

    통합검색 카드에는 이미지 뷰어용 JSON 속성에 다른 블로그 글 URL이 수십 개 들어 있어,
    링크를 정규식으로 순서대로 세면 그 값들이 순위로 잡힌다.
    """
    return re.sub(
        r"""\s(?![hH][rR][eE][fF]\s*=)[\w:.-]+\s*=\s*(?:"[^"]*(?:blog|cafe)\.naver\.com[^"]*"|'[^']*(?:blog|cafe)\.naver\.com[^']*')""",
        " ",
        html,
    )


def _extract_cards_for_match(html: str, pattern: re.Pattern, limit: int | None = None):
    """HTML에서 스크립트를 제외한 본문 포스트 URL과 주변 텍스트를 순서대로 추출한다."""
    visible = _strip_non_visible(html)
    seen = set()
    ordered = []
    for match in pattern.finditer(visible):
        if pattern is POST_URL_RE:
            kind, owner, pid = match.group(1), match.group(2).lower(), match.group(3)
        else:
            kind, owner, pid = "blog", match.group(1).lower(), match.group(2)
        key = (kind, owner, pid)
        if key not in seen:
            seen.add(key)
            start = max(0, match.start() - 300)
            end = min(len(visible), match.end() + 900)
            snippet = re.sub(r"<[^>]+>", " ", visible[start:end])
            ordered.append((kind, owner, pid, snippet))
            if limit and len(ordered) >= limit:
                break
    return ordered


def _unified_result_cards(soup: BeautifulSoup) -> list:
    """통합검색 결과 카드를 문서 순서대로 돌려준다(중첩 카드는 제외)."""
    cards = soup.select(UNIFIED_CARD_SELECTOR)
    if not cards:
        return []
    card_ids = {id(card) for card in cards}
    top_level = []
    for card in cards:
        parent = card.parent
        nested = False
        while parent is not None:
            if id(parent) in card_ids:
                nested = True
                break
            parent = parent.parent
        if not nested:
            top_level.append(card)
    return top_level


def _extract_unified_posts(html: str, pattern: re.Pattern = POST_URL_RE, limit: int | None = None):
    """통합검색 1페이지를 '결과 카드' 단위로 집계한다.

    카드 1개를 순위 1개로 본다. 카드 하나에는 같은 글로 가는 링크가 여러 번(제목/썸네일/
    프로필) 나오고, 사이트·공식블로그 카드(fds-web-doc-root)나 인기글 묶음은 최근 글
    목록을 수십 개 링크로 품고 있어서 링크를 순서대로 세면 뒤에 오는 실제 글 카드의
    순위가 부풀려진다(예: 6위 글이 38위로 집계).
    """
    soup = BeautifulSoup(html, "html.parser")
    cards = _unified_result_cards(soup)
    if not cards:
        LOG.warning("통합검색 결과 카드 구조를 찾지 못해 링크 순차 집계로 대체합니다.")
        return _extract_cards_for_match(_strip_embedded_url_attrs(html), pattern, limit)

    seen = set()
    ordered = []
    for card in cards:
        match = None
        for anchor in card.find_all("a", href=True):
            match = pattern.search(anchor["href"])
            if match:
                break
        if not match:
            continue
        if pattern is POST_URL_RE:
            kind, owner, pid = match.group(1), match.group(2).lower(), match.group(3)
        else:
            kind, owner, pid = "blog", match.group(1).lower(), match.group(2)
        key = (kind, owner, pid)
        if key in seen:
            continue
        seen.add(key)
        snippet = re.sub(r"\s+", " ", card.get_text(" ", strip=True))[:1200]
        ordered.append((kind, owner, pid, snippet))
        if limit and len(ordered) >= limit:
            break
    return ordered


def check_keyword(
    keyword: str,
    target_url: str,
    known_blog_ids: set[str] | None = None,
    known_cafe_posts: set[tuple[str, str]] | None = None,
    known_cafe_ids: set[str] | None = None,
    delay: float = 2.0,
) -> dict:
    target = parse_target(target_url)
    blog_ids = set(known_blog_ids or set()) | {OUR_BLOG_ID}
    cafe_posts = set(known_cafe_posts or set())
    # 우리가 글을 올리는 카페 채널(시트 D열의 카페 주소에서 수집). 같은 카페의 다른 글이
    # 더 위에 노출되면 그 글을 우리 노출로 본다(예: 울산 울쎄라 → ▶뷰티이벤트룸◀ 3위).
    cafe_ids = set(known_cafe_ids or set())
    if target.kind == "blog" and target.owner_id:
        blog_ids.add(target.owner_id)
    if target.kind == "cafe" and target.owner_id and target.post_id:
        cafe_posts.add((target.owner_id, target.post_id))
    if target.kind == "cafe" and target.owner_id:
        cafe_ids.add(target.owner_id)
    q = urllib.parse.quote(keyword)

    # 1. 통합검색 1페이지 (비로그인 시크릿 세션) - 결과 카드 단위로 순위 집계
    integ_url = f"https://search.naver.com/search.naver?query={q}"
    integ_html = _fetch_html(integ_url)
    integ_posts = _extract_unified_posts(integ_html, POST_URL_RE)
    if not integ_posts and not _has_post_links(integ_html):
        # 결과 카드도 글 링크도 없는 응답이면 구조가 바뀌었거나 빈 페이지를 받은 것이다.
        # 이걸 그대로 미노출로 적으면 오탐이 되므로 읽기 실패로 남긴다.
        raise QueryReadError(
            f"통합검색 결과를 읽지 못했습니다(응답 {len(integ_html)}자, 카드 0개): {integ_url}"
        )

    integ_channel_rank = None
    integ_exact_rank = None
    for idx, (kind, owner, pid, snippet) in enumerate(integ_posts, 1):
        is_exact = (kind == target.kind and owner == target.owner_id and pid == target.post_id)
        is_our_channel = (
            (kind == "blog" and owner in blog_ids)
            or (kind == "cafe" and (owner in cafe_ids or (owner, pid) in cafe_posts))
            or ("에시르" in snippet)
            or is_exact
        )
        if is_our_channel and integ_channel_rank is None:
            integ_channel_rank = idx
        if is_exact and integ_exact_rank is None:
            integ_exact_rank = idx

    time.sleep(delay)

    # 2. 블로그 탭 1페이지 (상위 30개) - 카페 행이어도 무조건 함께 확인
    blog_channel_rank = None
    blog_exact_rank = None
    blog_url = f"https://search.naver.com/search.naver?ssc=tab.blog.all&sm=tab_jum&query={q}"
    blog_html = _fetch_html(blog_url)
    if BLOG_TAB_MARKER not in blog_html:
        # 블로그탭 파라미터가 먹지 않아 통합검색 페이지가 오면, 그 목록을 블탭 순위로
        # 읽게 되므로 읽기 실패로 남긴다.
        raise QueryReadError(f"블로그탭 응답이 블로그 검색 페이지가 아닙니다: {blog_url}")
    blog_posts = _extract_cards_for_match(blog_html, BLOG_ONLY_RE, limit=30)
    if not blog_posts and not _has_post_links(blog_html):
        raise QueryReadError(
            f"블로그탭 결과를 읽지 못했습니다(응답 {len(blog_html)}자, 글 0개): {blog_url}"
        )
    for idx, (_, owner, pid, snippet) in enumerate(blog_posts, 1):
        is_exact = (target.kind == "blog" and owner == target.owner_id and pid == target.post_id)
        is_our_channel = (owner in blog_ids) or ("에시르" in snippet) or is_exact
        if is_our_channel and blog_channel_rank is None:
            blog_channel_rank = idx
        if is_exact and blog_exact_rank is None:
            blog_exact_rank = idx

    integ_label = f"{integ_channel_rank}위" if integ_channel_rank else "미노출"
    blog_label = f"{blog_channel_rank}위" if blog_channel_rank else "미노출"

    # 해당 게시글 노출도 가장 높은 순위 1개만 표기
    best_exact = min([r for r in (integ_exact_rank, blog_exact_rank) if r is not None], default=None)
    exact_label = f"{best_exact}위" if best_exact else "미노출"

    return {
        "keyword": keyword,
        "target_url": target_url,
        "kind": target.kind,
        "integ_label": integ_label,
        "blog_label": blog_label,
        "exact_label": exact_label,
    }
