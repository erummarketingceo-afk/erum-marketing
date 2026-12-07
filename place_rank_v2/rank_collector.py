import json
import logging
import random
import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from lxml import etree
from lxml.html import fromstring


LOG = logging.getLogger(__name__)
TARGET = "2072068513"
MAP_URLS = {"pcmap": "https://pcmap.place.naver.com/place/list",
            "mplace": "https://m.place.naver.com/place/list"}
MOBILE_URL = "https://m.search.naver.com/search.naver"
BLOCK_TEXT = re.compile(
    r"자동화된\s*요청|비정상(?:적인)?\s*(?:접근|요청)|너무\s*많은\s*요청|"
    r"(?:접속|서비스\s*이용|접근)(?:이|을)?\s*(?:일시적(?:으로)?\s*)?제한|"
    r"too many requests|rate limit exceeded", re.I)
CHALLENGE_TEXT = re.compile(
    r"자동입력\s*방지(?:문자|\s*확인)|보안\s*(?:문자를?\s*입력|확인이\s*필요)|"
    r"captcha|verify (?:that )?you are human|access denied", re.I)


def _count(value):
    text = str(value).strip()
    if re.fullmatch(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+", text):
        return int(text.replace(",", ""))
    return None


def _rank(rows, total, ended, target):
    # 순위는 목록의 위치 순서이므로 다른 카드의 ID를 못 읽어도 대상 카드의 순위는 확정된다.
    for rank, (place_id, data) in enumerate(rows[:50], 1):
        if place_id and place_id == target:
            blog = _count(data.get("blogReviewCount"))
            if blog is None:
                blog = _count(data.get("blogCafeReviewCount"))
            return rank, _count(data.get("visitorReviewCount")), blog
    # 전체 50개 또는 목록의 끝을 확인했고 모든 카드의 ID를 읽었을 때만 미노출로 판정한다.
    if len(rows) >= 50 or ended is True or _count(total) == len(rows):
        if all(place_id for place_id, _ in rows[:50]):
            return None, None, None
        raise ValueError("업체 ID를 판독할 수 없음")
    raise ValueError("목록의 끝을 확인할 수 없음")


def parse_pc(html: str, target: str) -> tuple[int | None, int | None, int | None]:
    marker = re.search(r"window\s*\.\s*__APOLLO_STATE__\s*=\s*", html)
    if not marker:
        raise ValueError("APOLLO_STATE 없음")
    state, _ = json.JSONDecoder().raw_decode(html, marker.end())
    if not isinstance(state, dict):
        raise ValueError("APOLLO_STATE 형식 변경")

    def entity(obj):
        if isinstance(obj, dict) and isinstance(obj.get("__ref"), str):
            obj = state.get(obj["__ref"])
        return obj if isinstance(obj, dict) else {}

    root = entity(state.get("ROOT_QUERY", state))
    lists = [entity(v) for k, v in root.items() if re.fullmatch(r"placeList(?:\(.*\)|:\{.*\})?", k)]
    if len(lists) != 1:
        raise ValueError("placeList를 하나로 특정할 수 없음")
    businesses = entity(lists[0].get("businesses"))
    items = businesses.get("items")
    if not isinstance(items, list):
        raise ValueError("businesses.items 없음")
    rows = []
    for item in items[:50]:
        data = entity(item)
        ref = item.get("__ref") if isinstance(item, dict) else None
        if ref is None:
            place_id = str(data.get("id", ""))
        else:
            # 캐시 키 뒤에 ':7;*_새해 첫날' 같은 공휴일 라벨이 공백과 함께 붙는다. 앞의 업체 ID만 읽는다.
            match = re.match(r"PlaceListBusinessesItem:([0-9]+)(?::|$)", str(ref))
            place_id = match[1] if match else ""
            if data.get("id") is not None and str(data["id"]) != place_id:
                place_id = ""
        rows.append((place_id if place_id.isascii() and place_id.isdigit() else None, data))
    more = entity(businesses.get("pageInfo")).get("hasNextPage", businesses.get("hasMore"))
    return _rank(rows, businesses.get("total", businesses.get("totalCount")), more is False, target)


def _url_id(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme not in ("", "http", "https"):
        return None
    if host and host not in {
        "map.naver.com", "m.map.naver.com", "place.naver.com", "m.place.naver.com",
        "pcmap.place.naver.com",
    }:
        return None
    prefix = r"/(?:p/(?:entry|search/[^/]+)/)?"
    path = r"(?:place|hospital|dentist|restaurant|hairshop|nailshop)/([0-9]+)(?:/.*)?"
    match = re.fullmatch(prefix + path, parsed.path)
    return match[1] if match else None


def _document(html):
    try:
        return fromstring(html)
    except (etree.ParserError, ValueError) as exc:
        raise ValueError("HTML 판독 실패") from exc


def _result_lists(doc):
    roots, nodes = [], []
    for script in doc.xpath('//script[@type="application/ld+json"]'):
        try:
            obj = json.loads(script.text or "")
        except ValueError:
            continue
        roots.extend(n for n in (obj if isinstance(obj, list) else [obj]) if isinstance(n, dict))
    nodes.extend(roots)
    for node in nodes:
        graph = node.get("@graph")
        if isinstance(graph, list):
            nodes.extend(n for n in graph if isinstance(n, dict))
    by_id = {n["@id"]: n for n in nodes if isinstance(n.get("@id"), str) and "@type" in n}
    pages = [n for n in nodes if n.get("@type") == "SearchResultsPage"]
    candidates = []
    if pages:
        for page in pages:
            entity = page.get("mainEntity")
            for item in entity if isinstance(entity, list) else [entity]:
                if isinstance(item, dict) and "itemListElement" not in item:
                    item = item.get("@id")
                candidates.append(by_id.get(item) if isinstance(item, str) else item)
    else:
        candidates = roots
    seen = set()
    for node in candidates:
        if not isinstance(node, dict) or node.get("@type") != "ItemList" or id(node) in seen:
            continue
        name = str(node.get("name", ""))
        if re.search(r"함께\s*본|주변\s*추천|추천\s*(?:업체|장소|치과)|관련\s*(?:업체|장소)|recommend|related", name, re.I):
            continue
        seen.add(id(node))
        if isinstance(node.get("itemListElement"), list):
            yield node


def parse_backup(html: str, target: str) -> tuple[int | None, int | None, int | None]:
    try:
        return parse_pc(html, target)
    except ValueError:
        pass
    doc = _document(html)
    lists = list(_result_lists(doc))
    if len(lists) == 1:
        rows = []
        for index, entry in enumerate(lists[0]["itemListElement"], 1):
            entry = entry if isinstance(entry, dict) else {}
            item = entry.get("item", entry)
            data = item if isinstance(item, dict) else {}
            url = (data.get("url") or data.get("@id")) if isinstance(item, dict) else item
            valid = _count(entry.get("position", index)) == index
            rows.append((_url_id(url) if valid else None, data))
        if any(pid for pid, _ in rows):
            try:
                return _rank(rows, lists[0].get("numberOfItems"), False, target)
            except ValueError:
                pass
    return _rank(*_card_list(doc, map_page=True), target)


_VISIBLE = ('[not(ancestor-or-self::*[@hidden or @inert or @aria-hidden="true" '
            'or contains(translate(@style," ",""),"display:none") '
            'or contains(translate(@style," ",""),"visibility:hidden")])]')


def _card_list(doc, map_page=False):
    scope = ('//*[@id="place-main-section-root" or @id="place-app-root" or @id="_place_section" '
             'or @id="place_section" or @data-collection="place" or @data-template-type="place" '
             'or @data-slog-container="place"]')
    heading = ('//*[self::h2 or self::h3 or @role="heading"][normalize-space(.)="플레이스"]'
               + _VISIBLE + '/ancestor::*[self::section or @role="region"][1]')
    if map_page:
        scope += (' | //*[@id="_list_scroll_container" or @id="_pcmap_list_scroll_container" '
                  'or @id="place-list" or @data-place-list or @data-list-type="place"]')
    candidates = {}
    for pack in doc.xpath(scope + ' | ' + heading):
        pack_cards = set(pack.xpath('descendant-or-self::*[self::li or @role="listitem"]'))
        for listing in pack.xpath('descendant-or-self::*[self::ul or self::ol or @role="list"]' + _VISIBLE):
            if listing in candidates or any(parent in pack_cards for parent in listing.iterancestors()):
                continue
            rows = []
            for card in listing.xpath('./*[self::li or @role="listitem"]' + _VISIBLE):
                ids, name = set(), card.get("data-place-name")
                for link in card.xpath('.//a[@href]' + _VISIBLE):
                    if link.xpath('ancestor::*[self::li or @role="listitem"][1]')[0] is not card:
                        continue
                    pid = _url_id(link.get("href"))
                    if pid:
                        ids.add(pid)
                        name = name or link.get("aria-label") or link.text_content().strip()
                if re.fullmatch("[0-9]+", card.get("data-place-id", "")):
                    ids.add(card.get("data-place-id"))
                data = {"name": name, "visitorReviewCount": card.get("data-visitor-review-count"),
                        "blogReviewCount": card.get("data-blog-review-count")}
                rows.append((next(iter(ids)) if len(ids) == 1 else None, data))
            if any(pid for pid, _ in rows):
                total = listing.get("data-total") or pack.get("data-total")
                ended = (listing.get("data-has-more") or pack.get("data-has-more")) == "false"
                candidates[listing] = (rows, total, ended)
    if len(candidates) != 1:
        raise ValueError("업체 카드 목록을 하나로 특정할 수 없음")
    return next(iter(candidates.values()))


def parse_mobile(html: str, target: str) -> tuple[str, int | None]:
    # 최초 HTML에서 판독 가능한 플레이스 카드의 순서만 측정한다.
    try:
        rows, _, _ = _card_list(_document(html))
    except ValueError:
        return "unknown", None
    for index, (place_id, _) in enumerate(rows):
        if place_id is None:
            return "unknown", None
        if place_id == target:
            return "exposed", index
    return "not_exposed", None


class Blocked(RuntimeError):
    pass


class Unreachable(RuntimeError):
    """보조 확인(모바일 통합검색)이 막힌 경우. 전체 실행을 중단하지 않는다."""


def _retry_after(value):
    if not value:
        return 0
    try:
        if value.strip().isdigit():
            return int(value)
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return 0


def _notice(html):
    # 스크립트 안의 오류 문구와 업체 리뷰를 차단 화면으로 오인하지 않는다.
    if not (BLOCK_TEXT.search(html) or CHALLENGE_TEXT.search(html)):
        return None
    try:
        doc = _document(html)
    except ValueError:
        return None
    parts = doc.xpath('//text()[not(ancestor::script or ancestor::style or ancestor::noscript)]')
    visible = " ".join(" ".join(parts).split())
    title = " ".join(doc.xpath('//title//text() | //h1//text()'))
    message = visible if len(visible) <= 1400 else title
    if CHALLENGE_TEXT.search(message):
        return "challenge"
    if BLOCK_TEXT.search(message):
        return "limited"
    return None


class Collector:
    def __init__(self, fallback_request=False, subrequest_jitter=2.0):
        self.session = requests.Session()
        self.session.headers.update({
            # 네이버는 봇 이름이 들어간 UA를 403으로 막는다. 실제 데스크톱 크롬 UA를 쓴다.
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            "Referer": "https://map.naver.com/",
            "Sec-CH-UA": '"Chromium";v="139", "Google Chrome";v="139", "Not-A.Brand";v="24"',
            "Sec-CH-UA-Mobile": "?0",
            "Sec-CH-UA-Platform": '"Windows"',
        })
        self.requests_count = 0
        self.list_source = "pcmap"
        self.mobile_blocked = False
        self.fallback_request = fallback_request
        self.subrequest_jitter = subrequest_jitter

    def close(self):
        self.session.close()

    def _get(self, url, params, abort_on_block=True):
        for attempt in range(3):
            self.requests_count += 1
            with self.session.get(url, params=params, timeout=(8, 25), allow_redirects=True) as res:
                # 리디렉션은 정상 동작이다(예: /place/list 가 /hospital/list 로 이동).
                # 다만 로그인이나 본인 확인 화면으로 넘어간 경우는 차단으로 본다.
                for hop in res.history:
                    location = hop.headers.get("Location", "")
                    try:
                        parsed = urlsplit(location)
                    except ValueError:
                        continue
                    if parsed.hostname == "nid.naver.com" or re.search(
                        r"(?:^|/)(?:nidlogin|login|captcha|challenge)(?:[./_-]|$)", parsed.path, re.I
                    ):
                        raise Blocked(f"로그인 또는 본인 확인 리디렉션, HTTP {hop.status_code}")
                enc = res.encoding
                if not enc or enc.lower() == "iso-8859-1":
                    enc = "utf-8-sig"
                html = res.content.decode(enc, errors="replace")
                notice = _notice(html)
                if res.status_code in (401, 403) or notice == "challenge":
                    if not abort_on_block:
                        raise Unreachable(f"접근 제한 또는 본인 확인 요청, HTTP {res.status_code}")
                    raise Blocked(f"접근 제한 또는 본인 확인 요청, HTTP {res.status_code}")
                if res.status_code != 429 and notice != "limited":
                    res.raise_for_status()
                    return html
                minimum = _retry_after(res.headers.get("Retry-After"))
            if attempt == 2 or minimum > 600:
                raise Blocked(f"요청 제한, 시도 {attempt + 1}회, Retry-After {minimum:.0f}초")
            pause = max((120, 300)[attempt], minimum)
            LOG.warning("요청 제한, %.0f초 후 같은 요청 재시도 (%d/2)", pause, attempt + 1)
            time.sleep(pause)

    def _map(self, source, keyword):
        params = {"query": keyword, "x": "127.0585", "y": "37.2415", "display": 50}
        html = self._get(MAP_URLS[source], params)
        return parse_backup(html, TARGET)

    def collect(self, keyword, mobile, row):
        # 한 키워드의 판독 실패가 다음 키워드의 조회 경로까지 바꾸지 않게 한다.
        # mplace 목록 HTML은 서버 응답에 업체 데이터가 없는 SPA 껍데기라 보조 경로로 쓸 수 없다.
        sources = [self.list_source]
        if self.fallback_request:
            sources.append("mplace" if self.list_source == "pcmap" else "pcmap")
        for index, source in enumerate(sources):
            if index:
                time.sleep(random.uniform(0, self.subrequest_jitter))
            try:
                rank, visitor, blog = self._map(source, keyword)
            except requests.RequestException as exc:
                row["rank_error"] = str(exc)
                break
            except ValueError as exc:
                row["rank_error"] = str(exc)
                LOG.warning("%s %s 목록 판독 실패: %s", keyword, source, exc)
                continue
            row.update(rank=rank, unexposed=rank is None, visitor_reviews=visitor,
                       blog_reviews=blog, source=source)
            row.pop("rank_error", None)
            break
        if mobile and not self.mobile_blocked:
            time.sleep(random.uniform(0, self.subrequest_jitter))
            try:
                html = self._get(MOBILE_URL, {"where": "m", "query": keyword}, abort_on_block=False)
                status, order = parse_mobile(html, TARGET)
                row.update(mobile_first_screen_status=status, mobile_first_screen_order=order)
            except Unreachable as exc:
                # 서버 IP에서 모바일 통합검색이 막히면 이번 실행의 나머지 확인도 건너뛴다.
                self.mobile_blocked = True
                row.update(mobile_first_screen_status="blocked", mobile_first_screen_order=None)
                row["mobile_error"] = str(exc)
                LOG.warning("모바일 통합검색 접근 제한, 이번 실행의 모바일 확인 생략: %s", exc)
            except (requests.RequestException, ValueError) as exc:
                row["mobile_error"] = str(exc)
        for key in ("rank_error", "mobile_error"):
            if key in row:
                LOG.warning("%s %s: %s", keyword, key, row[key])
