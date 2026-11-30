import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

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


class BlockedError(RuntimeError):
    pass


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


def _fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise BlockedError(f"HTTP {exc.code} 차단 감지: {url}") from exc
        raise
    if "자동화된 요청" in text or "접속이 일시적으로 제한" in text:
        raise BlockedError(f"네이버 자동화 차단 문구 감지: {url}")
    return text


def _strip_non_visible(html: str) -> str:
    cleaned = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<style\b[^>]*>.*?</style>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned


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


def check_keyword(
    keyword: str,
    target_url: str,
    known_blog_ids: set[str] | None = None,
    known_cafe_posts: set[tuple[str, str]] | None = None,
    delay: float = 2.0,
) -> dict:
    target = parse_target(target_url)
    blog_ids = set(known_blog_ids or set()) | {OUR_BLOG_ID}
    cafe_posts = set(known_cafe_posts or set())
    if target.kind == "blog" and target.owner_id:
        blog_ids.add(target.owner_id)
    if target.kind == "cafe" and target.owner_id and target.post_id:
        cafe_posts.add((target.owner_id, target.post_id))
    q = urllib.parse.quote(keyword)

    # 1. 통합검색 1페이지 (비로그인 시크릿 세션)
    integ_url = f"https://search.naver.com/search.naver?query={q}"
    integ_html = _fetch_html(integ_url)
    integ_posts = _extract_cards_for_match(integ_html, POST_URL_RE)

    integ_channel_rank = None
    integ_exact_rank = None
    for idx, (kind, owner, pid, snippet) in enumerate(integ_posts, 1):
        is_exact = (kind == target.kind and owner == target.owner_id and pid == target.post_id)
        is_our_channel = (
            (kind == "blog" and owner in blog_ids)
            or (kind == "cafe" and (owner, pid) in cafe_posts)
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
    blog_posts = _extract_cards_for_match(blog_html, BLOG_ONLY_RE, limit=30)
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
