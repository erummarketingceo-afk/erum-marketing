"""송하림 세무사 네이버 상위노출 수집기.

에시르의원 트래커(`aechir_rank_tracker`)의 검증된 로직을 그대로 가져와
송하림 세무사 시트 구조(대표 링크 H열, 일자별 누적 열)에 맞게 고쳤다.

- 통합검색은 `.fds-ugc-ur-desk` 카드 1개를 순위 1개로 센다(카드 안의 반복 링크,
  이미지 메타데이터 JSON 속의 다른 글 URL은 순위로 세지 않는다).
- 블로그탭은 상위 30개 글을 문서 순서대로 세고, 같은 글의 반복 링크는 한 번만 센다.
- 우리 글 판별: 시트 D열 게시글과 정확히 같은 글 > H열 대표 블로그/카페 채널.
  카페는 지역 맘카페(죽본맘, 충주시닷컴)처럼 남의 글이 섞여 있는 곳이라,
  채널만 같다고 우리 글로 세지 않고 글 제목/본문에 송하림 또는 세무가 있을 때만 센다.
"""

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

# 통합검색 1페이지의 결과 카드(글 단위 결과) 컨테이너. 카드 1개 = 순위 1개.
UNIFIED_CARD_SELECTOR = ".fds-ugc-ur-desk"

BLOG_POST_RE = re.compile(r"https?://(?:m\.)?blog\.naver\.com/([A-Za-z0-9_.-]+)/(\d+)")
# cafe.naver.com/{카페주소}/{글번호} 형태. ca-fe, f-e 는 새 카페 주소 체계라 따로 본다.
CAFE_POST_RE = re.compile(r"https?://cafe\.naver\.com/(?!ca-fe/|f-e/)([A-Za-z0-9_-]+)/(\d+)")
CAFE_FE_RE = re.compile(r"https?://cafe\.naver\.com/(?:ca-fe|f-e)/cafes/(\d+)(?:/articles/(\d+))?")
CAFE_SLUG_LINK_RE = re.compile(
    r'<a[^>]+class="[^"]*Layout_cafe_link[^"]*"[^>]+href="https?://cafe\.naver\.com/([A-Za-z0-9_-]+)"'
)

# 카페 글을 우리 글로 볼지 판단할 때 카드 본문에서 찾는 표지.
# 죽본맘/충주시닷컴 같은 지역 카페에는 남의 글이 훨씬 많아 채널 일치만으로는 오탐이 난다.
CAFE_TEXT_HINTS = ("송하림", "세무")

# 403/429 또는 차단 문구가 나왔을 때 재시도까지 기다리는 시간(초).
BLOCK_RETRY_WAITS = (60.0, 90.0)
BLOCK_TEXT_MARKERS = ("자동화된 요청", "접속이 일시적으로 제한")


class BlockedError(RuntimeError):
    pass


@dataclass
class PostRef:
    """검색 결과에서 뽑아낸 글 하나의 식별자."""

    kind: str  # "blog" | "cafe"
    channel: str  # 블로그 아이디 또는 카페 주소(슬러그)
    article_id: str
    cafe_id: str = ""  # 카페 숫자 ID(있으면)

    def key(self) -> tuple:
        return (self.kind, self.channel, self.article_id)

    def label(self) -> str:
        return f"{self.kind}:{self.channel}/{self.article_id}"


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


def parse_post(url: str) -> PostRef | None:
    """글 주소 하나를 PostRef로 바꾼다(글 번호가 없는 채널 주소면 None)."""
    url = (url or "").strip()
    m = CAFE_FE_RE.search(url)
    if m:
        cafe_id, article_id = m.group(1), m.group(2) or ""
        if not article_id:
            return None
        return PostRef("cafe", cafe_id, article_id, cafe_id)
    m = BLOG_POST_RE.search(url)
    if m:
        return PostRef("blog", m.group(1).lower(), m.group(2))
    m = CAFE_POST_RE.search(url)
    if m:
        return PostRef("cafe", m.group(1).lower(), m.group(2))
    return None


def parse_target(url: str) -> PostRef | None:
    """시트 D열 링크(게시글 주소)를 읽는다."""
    if not (url or "").strip():
        return None
    ref = parse_post(url)
    if ref is None and url:
        LOG.warning("게시글 주소로 읽지 못했습니다: %s", url)
    return ref


def parse_blog_id(url: str) -> str:
    """블로그 채널 주소에서 블로그 아이디만 뽑는다(blog.naver.com/hrhrhrhrhr09)."""
    m = re.search(r"blog\.naver\.com/([A-Za-z0-9_.-]+)", url or "")
    return m.group(1).lower() if m else ""


def parse_cafe_id(url: str) -> str:
    """카페 채널 주소에서 숫자 카페 ID를 뽑는다(cafe.naver.com/f-e/cafes/25103732/menus/518)."""
    m = re.search(r"cafe\.naver\.com/(?:ca-fe|f-e)/cafes/(\d+)", url or "")
    return m.group(1) if m else ""


def resolve_cafe_slug(cafe_id: str) -> str:
    """숫자 카페 ID를 카페 주소(슬러그)로 바꾼다. 검색 결과 카페 글은 슬러그로 나온다."""
    if not cafe_id:
        return ""
    try:
        html = _fetch_html(f"https://cafe.naver.com/f-e/cafes/{cafe_id}")
    except Exception as exc:
        LOG.warning("카페 주소 확인 실패(%s): %s", cafe_id, exc)
        return ""
    m = CAFE_SLUG_LINK_RE.search(html)
    if m:
        return m.group(1).lower()
    LOG.warning("카페 %s 의 주소(슬러그)를 찾지 못했습니다.", cafe_id)
    return ""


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


def _card_post(card) -> PostRef | None:
    """카드 안에서 글 하나를 고른다.

    네이버 카드의 링크는 프로필 주소(blog.naver.com/아이디)만 걸린 경우가 많고,
    글 주소는 `data-nlog-target-url` 속성에 따로 들어 있다. 그래서 두 곳을 모두 보고
    글 번호가 붙은 주소를 먼저 고른다.
    """
    candidates = []
    for anchor in card.find_all("a"):
        for attr in ("data-nlog-target-url", "href"):
            value = anchor.get(attr)
            if isinstance(value, str) and (".naver.com" in value):
                candidates.append(value)

    first_cafe_with_id = None
    first_any = None
    for value in candidates:
        ref = parse_post(value)
        if ref is None:
            continue
        if ref.kind == "cafe" and ref.cafe_id:
            return ref
        if ref.kind == "cafe" and first_cafe_with_id is None:
            first_cafe_with_id = ref
        if first_any is None:
            first_any = ref
    return first_cafe_with_id or first_any


def _extract_unified_posts(html: str) -> list[tuple[PostRef, str]]:
    """통합검색 1페이지를 카드 단위로 집계해 (글, 카드 본문) 목록을 순서대로 돌려준다."""
    soup = BeautifulSoup(html, "html.parser")
    cards = _unified_result_cards(soup)
    if not cards:
        LOG.warning("통합검색 결과 카드 구조를 찾지 못했습니다. 이번 키워드는 미노출로 기록됩니다.")
        return []

    seen = set()
    ordered = []
    for card in cards:
        ref = _card_post(card)
        if ref is None:
            LOG.debug("카드에서 글 주소를 찾지 못했습니다: %s",
                      re.sub(r"\s+", " ", card.get_text(" ", strip=True))[:80])
            continue
        key = ref.key()
        if key in seen:
            continue
        seen.add(key)
        text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
        ordered.append((ref, text))
    return ordered


def _extract_blog_tab_posts(html: str, limit: int = 30) -> list[tuple[PostRef, str]]:
    """블로그탭 1페이지(상위 30개)를 문서 순서대로 집계한다."""
    visible = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    visible = re.sub(r"<style\b[^>]*>.*?</style>", " ", visible, flags=re.DOTALL | re.IGNORECASE)
    seen = set()
    ordered = []
    for match in BLOG_POST_RE.finditer(visible):
        ref = PostRef("blog", match.group(1).lower(), match.group(2))
        if ref.key() in seen:
            continue
        seen.add(ref.key())
        start = max(0, match.start() - 200)
        end = min(len(visible), match.end() + 400)
        snippet = re.sub(r"<[^>]+>", " ", visible[start:end])
        ordered.append((ref, snippet))
        if len(ordered) >= limit:
            break
    return ordered


def _cafe_known(ref: PostRef, cafe_ids: set[str], cafe_slugs: dict[str, str]) -> bool:
    """카페 글이 우리가 아는 카페(숫자 ID 또는 슬러그)의 글인지 본다."""
    if not cafe_ids:
        return False
    if ref.channel in cafe_ids or (ref.cafe_id and ref.cafe_id in cafe_ids):
        return True
    return cafe_slugs.get(ref.channel, "") in cafe_ids


def check_keyword(
    keyword: str,
    target_url: str,
    blog_ids: set[str] | None = None,
    cafe_ids: set[str] | None = None,
    cafe_slugs: dict[str, str] | None = None,
    delay: float = 2.0,
) -> dict:
    """키워드 하나의 통합검색/블로그탭 순위를 확인한다."""
    blog_ids = set(blog_ids or set())
    cafe_ids = set(cafe_ids or set())
    cafe_slugs = dict(cafe_slugs or {})
    target = parse_target(target_url)

    q = urllib.parse.quote(keyword)

    # 1. 통합검색 1페이지 - 결과 카드 단위로 순위 집계
    integ_posts = _extract_unified_posts(_fetch_html(f"https://search.naver.com/search.naver?query={q}"))
    integ_rank, integ_exact = _best_rank(integ_posts, target, blog_ids, cafe_ids, cafe_slugs)

    time.sleep(delay)

    # 2. 블로그탭 1페이지 (상위 30개) - D열이 카페 글이어도 함께 확인
    blog_posts = _extract_blog_tab_posts(
        _fetch_html(f"https://search.naver.com/search.naver?ssc=tab.blog.all&sm=tab_jum&query={q}"),
        limit=30,
    )
    blog_rank, blog_exact = _best_rank(blog_posts, target, blog_ids, set(), {})

    return {
        "keyword": keyword,
        "target_url": target_url,
        "kind": target.kind if target else "unknown",
        "integ_label": f"{integ_rank}위" if integ_rank else "미노출",
        "blog_label": f"{blog_rank}위" if blog_rank else "미노출",
        "exact_label": (
            f"{min(r for r in (integ_exact, blog_exact) if r)}위"
            if (integ_exact or blog_exact) else "미노출"
        ),
    }


def _best_rank(posts, target, blog_ids, cafe_ids, cafe_slugs) -> tuple[int | None, int | None]:
    """(우리 글 최고 순위, D열 게시글 최고 순위)를 돌려준다."""
    channel_rank = None
    exact_rank = None
    for idx, (ref, text) in enumerate(posts, 1):
        is_exact = False
        if target is not None and ref.article_id == target.article_id:
            if ref.kind == "blog" and target.kind == "blog":
                is_exact = ref.channel == target.channel
            elif ref.kind == "cafe" and target.kind == "cafe":
                same_cafe = (
                    ref.channel == target.channel
                    or (ref.cafe_id and ref.cafe_id == target.cafe_id)
                    or (
                        cafe_slugs.get(ref.channel, "") == cafe_slugs.get(target.channel, target.channel)
                    )
                )
                is_exact = bool(same_cafe)

        if is_exact and exact_rank is None:
            exact_rank = idx

        if is_exact:
            ours = True
        elif ref.kind == "blog":
            ours = ref.channel in blog_ids
        else:
            ours = _cafe_known(ref, cafe_ids, cafe_slugs) and any(h in text for h in CAFE_TEXT_HINTS)

        if ours and channel_rank is None:
            channel_rank = idx
    return channel_rank, exact_rank
