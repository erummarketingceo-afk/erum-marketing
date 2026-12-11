"""네이버 통합검색 1페이지에서 우리 글의 노출 순위를 찾는다.

에시르 트래커와 같은 기준을 쓴다.
- 결과 카드(`.fds-ugc-ur-desk`) 1개를 순위 1개로 센다.
  카드 안의 반복 링크나 이미지 메타데이터 JSON 주소를 세면 순위가 부풀려진다(2026-12-01 사고).
- 우리 글은 세 가지로 가린다.
  1) `모든 글 발행 시트` 전체 링크(정규화한 매체, 채널, 글번호) 풀 매칭
  2) 업체가 가진 블로그/카페 아이디 매칭
  3) 업체 고유 브랜드 문구 매칭
- 한 키워드에 우리 글이 여러 번 나오면 글마다 가장 높은 순위 하나만 쓴다.
"""

import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass

from bs4 import BeautifulSoup

from .media import Target, parse_target, same_target

LOG = logging.getLogger(__name__)

# 통합검색은 PC 화면(데스크톱 UA)으로 받아야 결과 카드(.fds-ugc-ur-desk)가 내려온다.
# 모바일 UA로 부르면 302로 모바일 검색으로 넘어가 카드가 하나도 없다.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

UNIFIED_CARD_SELECTOR = ".fds-ugc-ur-desk"
BLOCK_RETRY_WAITS = (60.0, 90.0)
BLOCK_TEXT_MARKERS = ("자동화된 요청", "접속이 일시적으로 제한")
NETWORK_RETRY_WAITS = (10.0, 20.0)

POST_HREF_RE = re.compile(r"https?://(?:m\.)?(?:blog|cafe)\.naver\.com/")


class BlockedError(RuntimeError):
    """네이버가 자동 요청을 막았다(403/429/차단 문구)."""


class QueryReadError(RuntimeError):
    """검색 결과를 읽지 못했다(구조 변경/빈 응답). 미노출로 적으면 오탐이 된다."""


def _block_marker(text: str):
    for marker in BLOCK_TEXT_MARKERS:
        if marker in text:
            return marker
    return None


def _fetch_html(url: str) -> str:
    attempts = len(BLOCK_RETRY_WAITS) + 1
    net_attempts = len(NETWORK_RETRY_WAITS) + 1
    net_try = 0
    while True:
        net_try += 1
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(url, headers=HEADERS)
            try:
                with urllib.request.urlopen(request, timeout=25) as resp:
                    text = resp.read().decode("utf-8", "ignore")
            except urllib.error.HTTPError as exc:
                if exc.code not in (403, 429):
                    raise QueryReadError(f"HTTP {exc.code}: {url}") from exc
                if attempt >= attempts:
                    raise BlockedError(f"HTTP {exc.code} 차단: {url}") from exc
                wait = BLOCK_RETRY_WAITS[attempt - 1]
                LOG.warning("HTTP %s 차단(%d/%d) - %.0f초 뒤 재시도: %s",
                            exc.code, attempt, attempts, wait, url)
                time.sleep(wait)
                continue
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if net_try >= net_attempts:
                    raise QueryReadError(f"연결 실패: {exc}") from exc
                wait = NETWORK_RETRY_WAITS[net_try - 1]
                LOG.warning("연결 실패(%d/%d) - %.0f초 뒤 재시도: %s", net_try, net_attempts, wait, exc)
                time.sleep(wait)
                break

            marker = _block_marker(text)
            if marker is None:
                return text
            if attempt >= attempts:
                raise BlockedError(f"차단 문구 감지({marker}): {url}")
            wait = BLOCK_RETRY_WAITS[attempt - 1]
            LOG.warning("차단 문구(%s)(%d/%d) - %.0f초 뒤 재시도: %s",
                        marker, attempt, attempts, wait, url)
            time.sleep(wait)
        else:
            raise BlockedError(f"차단 감지 후 재시도 실패: {url}")


def _result_entries(html: str, *, strict: bool = False) -> list:
    """결과 카드마다 글 주소와 카드 글자를 돌려준다."""
    soup = BeautifulSoup(html, "html.parser")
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

    def hidden(node, stop=None):
        while node is not None and node is not stop and hasattr(node, "attrs"):
            style = re.sub(r"\s+", "", node.get("style") or "").lower()
            if (node.has_attr("hidden") or str(node.get("aria-hidden", "")).lower() == "true"
                    or "display:none" in style or "visibility:hidden" in style):
                return True
            node = node.parent
        return False

    entries = []
    for card in top_level:
        if strict and hidden(card):
            continue
        anchors = card.find_all("a", href=True)
        candidates = []
        for anchor in anchors:
            if not POST_HREF_RE.match(anchor["href"]):
                continue
            # 카드 안에 또 다른 카드(인기글 묶음)가 있으면 그 안의 링크는 이 카드의 대표 글이 아니다.
            parent = anchor.parent
            inside_nested = False
            while parent is not None and parent is not card:
                if id(parent) in card_ids:
                    inside_nested = True
                    break
                parent = parent.parent
            candidates.append((inside_nested, anchor))
        if strict:
            # 다른 카드나 숨겨진 추천 글을 대표 게시물로 택하지 않는다.
            direct = {}
            for nested, anchor in candidates:
                if nested or hidden(anchor, card):
                    continue
                target = parse_target(anchor["href"])
                if target.kind in ("blog", "cafe") and target.post:
                    direct.setdefault(target.key, target)
            if len(direct) == 1:
                entries.append((next(iter(direct.values())), card.get_text(" ", strip=True)))
            elif len(direct) > 1:
                # 대표 글이 모호한 카드는 순위 자리만 남겨 뒤 카드의 순위를 당기지 않는다.
                entries.append((Target("unknown", "", "", ""), ""))
            continue
        # 블로그 홈(프로필) 링크가 먼저 나오므로, 글 주소가 되는 링크를 찾을 때까지 본다.
        ordered = [anchor for nested, anchor in candidates if not nested]
        ordered += [anchor for nested, anchor in candidates if nested]
        for anchor in ordered:
            target = parse_target(anchor["href"])
            if target.kind in ("blog", "cafe"):
                entries.append((target, card.get_text(" ", strip=True)))
                break
    return entries


def _result_cards(html: str) -> list:
    """결과 카드마다 첫 글 링크 Target만 돌려준다."""
    return [target for target, _ in _result_entries(html)]


def search_url(keyword: str) -> str:
    return "https://search.naver.com/search.naver?query=" + urllib.parse.quote(keyword)


def ranks_from_cards(cards, our_targets: dict) -> dict:
    """카드 순서(=순위)와 우리 글을 맞춰 본다. 우리 글은 가장 높은 순위 하나만 남긴다."""
    best = {}
    for rank, card_target in enumerate(cards, start=1):
        for key, our in our_targets.items():
            if key in best:
                continue
            if same_target(card_target, our):
                best[key] = rank
    return best


def fetch_entries(keyword: str, *, strict: bool = False) -> list:
    """키워드 1회 조회로 카드 목록 (Target, 카드 글자, 순위)을 돌려준다."""
    html = _fetch_html(search_url(keyword))
    entries = _result_entries(html, strict=strict)
    if not any(target.kind in ("blog", "cafe") for target, _ in entries):
        raise QueryReadError(f"통합검색 결과 카드를 읽지 못했습니다(응답 {len(html)}자): {keyword}")
    return [(target, text, rank) for rank, (target, text) in enumerate(entries, start=1)]


def ranks_for_keyword(keyword: str, our_targets: dict) -> dict:
    """키워드 1회 조회로 우리 글별 가장 높은 순위를 돌려준다.

    `our_targets`는 {키: Target}. 결과에 없는 글은 결과에서 빠진다(미노출).
    """
    entries = fetch_entries(keyword)
    return ranks_from_cards([target for target, _, _ in entries], our_targets)


@dataclass
class Finding:
    target: Target
    rank: int
    post: object  # archive.Post | None
    reason: str  # pool | blog | cafe | brand
    text: str = ""  # 검색 결과 카드 글자(제목·스니펫). 혼합 채널 실명/익명 판별에 쓴다.


def _brand_hit(text: str, brands) -> bool:
    flat = re.sub(r"\s+", "", text or "")
    if not flat:
        return False
    for phrase in brands or ():
        cleaned = re.sub(r"\s+", "", str(phrase or ""))
        if len(cleaned) >= 2 and cleaned in flat:
            return True
    return False


def _brand_phrase(text: str, brands):
    """글자에 걸린 첫 화자/브랜드 문구(없으면 빈 문자열)."""
    flat = re.sub(r"\s+", "", text or "")
    for phrase in brands or ():
        cleaned = re.sub(r"\s+", "", str(phrase or ""))
        if len(cleaned) >= 2 and cleaned in flat:
            return str(phrase)
    return ""


def detect_findings(entries, posts_by_key: dict, blog_ids=(), cafe_ids=(), brands=(),
                    shared_blog_ids=(), shared_cafe_ids=(), other_brands=(),
                    no_speaker: bool = False, core_keywords=()) -> "OrderedDict":
    """검색 결과에서 우리 글을 전부 찾는다.

    - `blog_ids`/`cafe_ids`: 그 업체 전용 채널. 아이디만 맞으면 우리 글.
    - `shared_blog_ids`/`shared_cafe_ids`: 여러 업체가 쓰는 공용 채널. 카드 글자에
      그 업체 화자/브랜드가 있을 때만 우리 글(다른 업체 화자가 보이면 남의 글).
    - `화자 없음`: 다른 업체 화자가 없고 핵심 키워드가 맞으면 우리 글.
    - 마스터 시트에 등록되지 않은 외부 블로그/카페는 화자가 같아도 우리 글로 보지 않는다.
      (검색 결과의 브랜드 문구만으로 남의 블로그까지 시트에 새 행으로 들어오던 것을 막는다,
      2026-12-10 확정. 예: `블로그 / studychamber`)

    글마다 가장 높은 순위만 남기고, 왜 우리 글이라고 판단했는지(reason)를 함께 남긴다.
    """
    blog_ids = {str(value).lower() for value in blog_ids or ()}
    cafe_ids = {str(value).lower() for value in cafe_ids or ()}
    shared_blog = {str(value).lower() for value in shared_blog_ids or ()}
    shared_cafe = {str(value).lower() for value in shared_cafe_ids or ()}
    findings = OrderedDict()
    for target, text, rank in entries:
        key = target.key
        if key in findings:
            continue
        shared = ((target.kind == "blog" and target.owner in shared_blog)
                  or (target.kind == "cafe" and target.owner in shared_cafe))
        # 마스터 시트에 이 업체 채널(전용/공용)로 등록된 곳인가.
        registered = ((target.kind == "blog" and (target.owner in blog_ids or shared))
                      or (target.kind == "cafe" and (target.owner in cafe_ids or shared)))
        post = posts_by_key.get(key)
        if post is not None:
            reason = "pool"
        elif target.kind == "blog" and target.owner in blog_ids:
            reason = "blog"
        elif target.kind == "cafe" and target.owner in cafe_ids:
            reason = "cafe"
        elif target.kind not in ("blog", "cafe"):
            continue
        elif not registered:
            continue  # 마스터에 없는 외부 블로그/카페
        elif _brand_hit(text, brands):
            reason = "brand"
        elif _brand_hit(text, other_brands):
            continue  # 공용 채널에 다른 업체 화자로 올린 글
        elif shared and no_speaker and _brand_hit(text, core_keywords):
            reason = "nospeaker"
        else:
            continue
        findings[key] = Finding(target, rank, post, reason, text)
    return findings


def rank_label(rank) -> str:
    return f"{rank}위" if rank else "미노출"
