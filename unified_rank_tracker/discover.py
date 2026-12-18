"""업체 채널의 새 글을 찾아 회차 탭에 넣을 글 목록으로 만든다.

- 블로그는 네이버 글 목록 API(`PostTitleListAsync.naver`)로 최근 글을 본다(카페는 목록 API가 없어 넘긴다).
- 이미 시트에 있는 글(같은 매체·채널·글번호)은 본문을 다시 읽지 않고 건너뛴다.
- `전용` 채널 글은 그 업체 글로 본다. `공용` 채널 글은 제목 → (필요하면) 본문에서
  화자/브랜드 키워드를 찾아 업체를 가른다. `화자 없음` 은 다른 업체 화자가 없고
  핵심 키워드가 맞을 때만 그 업체 글로 본다.
- 새 글의 핵심 키워드는 제목에서 뽑는다. 이미 쓰는 키워드가 제목에 있으면 그 키워드를 쓴다.
- `실명/익명 혼합` 채널은 글마다 구분이 다르므로, 제목과 본문의 화자를 보고
  `실명 블로그`/`익명 블로그`(카페는 `실명 카페`/`익명 카페`)를 정한다.
  글자를 읽지 못했으면 `블로그`/`카페` 기본 표기를 쓴다.
"""

import html
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from bs4 import BeautifulSoup

from .archive import Post
from .cafe import list_board_articles
from .cycle import parse_date
from .media import Target, is_mixed_channel, media_label
from .speakers import speaker_class, speaker_reason

LOG = logging.getLogger(__name__)

BLOG_LIST_URL = "https://blog.naver.com/PostTitleListAsync.naver"
BLOG_POST_VIEW_URL = "https://blog.naver.com/PostView.naver"
MOBILE_POST_URL = "https://m.blog.naver.com/{blog_id}/{log_no}"
KST = timezone(timedelta(hours=9), "KST")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; SM-G991N) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

DATE_RE = re.compile(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.")
# 글 목록 API 는 방금 올린 글을 `3시간 전`, `22시간 전`, `2일 전` 처럼 상대 시간으로 준다.
# 이걸 못 읽으면 새 글이 발행일 없음으로 빠져 자동 수집에서 빠졌다(2026-12-11 확인).
RELATIVE_RE = re.compile(r"(\d+)\s*(분|시간|일)\s*전")
BRACKET_RE = re.compile(r"[\[\(（【][^\]\)）】]{0,40}[\]\)）】]")
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
SPLIT_RE = re.compile(r"[,，/|·?？!！\.。:：]")
SPACE_RE = re.compile(r"\s+")

# 제목이 문장인지 보는 꼬리말. `상속세세무사한테 맡겨도 1억 세금폭탄 부과됩니다` 처럼
# 쉼표·물음표 없이 서술어로 끝나는 제목은 통째로 키워드가 되면 안 되므로,
# 업체별 낱말 목록(`keyword_lexicon`)에서 검색어만 골라 쓴다.
PREDICATE_RE = re.compile(
    r"(니다|합니다|됩니다|입니다|습니다|습니|어요|아요|에요|예요|해요|네요|까요|나요|는데|지만|면서|려고|도록|"
    r"거든|잖아|했다|한다|된다|였다|이다|아도|어도|해도|왔|갔|줬|봤|했|됐|던|면|다|요|죠|네|까|"
    r"하신|하는|하실|하시는|하던|하러|되신|되시는|있으신|없으신|계신|보신|드신|가신|오)$")
# 제목에서 떼어 내는 군살: 접속 부사·시간 표지는 검색어가 아니고, 끝에 붙은 조사도 뺀다.
ADVERBS = ("또", "그리고", "하지만", "그런데", "이제", "아직", "정말", "진짜", "너무", "매우",
           "아주", "모두", "다시", "먼저", "결국", "특히", "바로", "함께", "거의")
STOPWORDS = ("후", "전", "때", "뒤", "이후", "때문에", "위해", "대해", "관한")
LONG_JOSA_RE = re.compile(r"(에서|으로|한테|에게|부터|까지|보다|처럼|라고|이라는|라는)$")
SHORT_JOSA_RE = re.compile(r"(은|는|이|가|을|를|의|에|로|와|과|도|만)$")
MAX_LEXICON_TERMS = 3


def strip_josa(word: str, single_ok: bool = True) -> str:
    """낱말 끝 조사를 뗀다.

    한 글자 조사는 낱말의 일부일 때가 많아(`치과`, `광고`) 여러 낱말로 된 구의 끝에서만 뗀다.
    뗴고 나서 두 글자보다 짧아져도 그대로 둔다.
    """
    text = str(word or "")
    for pattern, allowed in ((LONG_JOSA_RE, True), (SHORT_JOSA_RE, single_ok)):
        match = pattern.search(text)
        if match and allowed and len(text) - len(match.group(0)) >= 2:
            return text[:match.start()]
    return text

LIST_RETRY_WAITS = (5.0, 15.0)
POST_TEXT_LIMIT = 20000
KEYWORD_LIMIT = 30

# 제휴 카페는 첫날 일상글로 올렸다가 다음 날 같은 글을 업체 글로 고쳐 쓰는 경우가 있다
# (죽본맘, 2026-12-10 확인). 그런 일상글을 시트에 넣으면 고친 업체 글이 새 글로 안 잡히므로,
# 제목에 업체·업종 키워드가 하나도 없으면 일상글로 보고 이번 회차에서 건너뛴다.
DEFAULT_TITLE_KEYWORDS = (
    "치과", "임플란트", "라미네이트", "충치", "사랑니", "교정", "스케일링", "미백",
    "신경치료", "잇몸", "보철", "크라운", "인레이", "틀니", "발치", "검진", "진료",
    "원장", "병원", "의원", "한의원", "피부과", "세무사",
)

# 8개 업체를 한 번에 돌 때 공용 블로그를 업체마다 다시 읽지 않도록 실행 안에서만 캐시한다.
_LIST_CACHE = {}
_BODY_CACHE = {}
_POST_DATE_CACHE = {}


@dataclass
class BlogEntry:
    blog_id: str
    log_no: str
    title: str
    date: object  # date | None
    url: str

    @property
    def target(self) -> Target:
        return Target("blog", self.blog_id.lower(), str(self.log_no),
                      f"https://blog.naver.com/{self.blog_id}/{self.log_no}")


def _get(url: str, timeout: int = 20, waits=LIST_RETRY_WAITS) -> str:
    last = None
    for wait in (0.0,) + tuple(waits):
        if wait:
            time.sleep(wait)
        try:
            request = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "ignore")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            LOG.warning("네이버 글 목록 연결 실패(%s): %s", url, exc)
    raise RuntimeError(f"네이버 글 목록을 읽지 못했습니다: {last}")


def decode_title(raw) -> str:
    """글 목록 API 제목은 URL 인코딩(`+`, `%XX`)으로 온다."""
    text = html.unescape(str(raw or "")).strip()
    if "%" in text or "+" in text:
        text = urllib.parse.unquote_plus(text)
    return html.unescape(text).strip()


def parse_add_date(value, now=None):
    text = str(value or "").strip()
    match = DATE_RE.search(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    relative = RELATIVE_RE.search(text)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2)
        moment = now or datetime.now(KST)
        if unit == "분":
            moment -= timedelta(minutes=amount)
        elif unit == "시간":
            moment -= timedelta(hours=amount)
        else:
            moment -= timedelta(days=amount)
        return moment.date()
    return parse_date(text)


LIST_PAGE_SIZES = (5, 10, 15, 20, 30)


def list_blog_entries(blog_id: str, count: int = 20, page: int = 1) -> list:
    """블로그 최근 글 목록. 실패하면 빈 목록(다음 업체로 넘어간다).

    네이버 목록 API 는 한 쪽에 5/10/15/20/30개만 받는다. 그 밖의 값(예: 40)을 주면 오류 없이
    5개만 돌려줘서 이번 달 글 대부분을 놓쳤다(2026-12-11 리체안). 30개를 넘게 원하면
    30개씩 여러 쪽을 읽는다.
    """
    if count <= 0 or page < 1:
        return []
    per = next((size for size in LIST_PAGE_SIZES if size >= count), LIST_PAGE_SIZES[-1])
    # 40개씩 읽을 때 두 번째 묶음은 네이버 2쪽의 11번째 글부터 시작한다.
    # API 쪽 수를 반올림해 건너뛰면 공용 블로그의 41~60번째 글이 누락된다.
    start = (page - 1) * count
    first, offset = divmod(start, per)
    last = (start + count - 1) // per
    entries, seen = [], set()
    for index in range(first, last + 1):
        chunk = _list_page(blog_id, per, index + 1)
        for entry in chunk[offset:]:
            if entry.log_no not in seen:
                seen.add(entry.log_no)
                entries.append(entry)
        if len(chunk) < per:
            break
        offset = 0
    return entries[:count]


def _list_page(blog_id: str, count: int, page: int) -> list:
    query = urllib.parse.urlencode({
        "blogId": blog_id, "countPerPage": count, "currentPage": page,
        "_": int(time.time() * 1000),
    })
    try:
        text = _get(f"{BLOG_LIST_URL}?{query}")
    except RuntimeError as exc:
        LOG.warning("%s 글 목록 실패: %s", blog_id, exc)
        return []
    text = text.replace("\\'", "'")
    try:
        import json
        payload = json.loads(text)
    except ValueError:
        LOG.warning("%s 글 목록 응답을 해석하지 못했습니다(응답 %d자)", blog_id, len(text))
        return []
    if payload.get("resultCode") != "S":
        LOG.warning("%s 글 목록 응답 이상: %s", blog_id,
                    payload.get("resultMessage") or payload.get("resultCode"))
        return []
    entries = []
    for item in payload.get("postList") or []:
        log_no = str(item.get("logNo") or "").strip()
        if not log_no:
            continue
        entries.append(BlogEntry(blog_id=blog_id, log_no=log_no,
                                 title=decode_title(item.get("title")),
                                 date=parse_add_date(item.get("addDate")),
                                 url=f"https://blog.naver.com/{blog_id}/{log_no}"))
    return entries


def post_text(blog_id: str, log_no: str) -> str:
    """글 본문 글자. 화자/브랜드 키워드를 찾는 데만 쓴다."""
    try:
        text = _get(MOBILE_POST_URL.format(blog_id=blog_id, log_no=log_no), waits=())
    except RuntimeError as exc:
        LOG.warning("%s/%s 본문을 읽지 못했습니다: %s", blog_id, log_no, exc)
        return ""
    soup = BeautifulSoup(text, "html.parser")
    node = (soup.select_one(".se-main-container") or soup.select_one("#postViewArea")
            or soup.select_one(".post-view") or soup.select_one("#content"))
    body = node.get_text(" ", strip=True) if node is not None else soup.get_text(" ", strip=True)
    return body[:POST_TEXT_LIMIT]


def cached_blog_entries(blog_id: str, count: int = 20, page: int = 1) -> list:
    """같은 실행에서 같은 블로그를 여러 업체가 봐도 네이버는 한 번만 부른다."""
    key = (str(blog_id).lower(), count, page)
    if key not in _LIST_CACHE:
        _LIST_CACHE[key] = list_blog_entries(blog_id, count, page)
    return copy.deepcopy(_LIST_CACHE[key])


def post_page_date(html_text: str):
    """글 자체의 발행일만 읽는다. 본문과 댓글의 날짜는 사용하지 않는다."""
    soup = BeautifulSoup(html_text, "html.parser")
    for selector, attr in (
        ('meta[property="article:published_time"]', "content"),
        ('meta[itemprop="datePublished"]', "content"),
        ('time[itemprop="datePublished"]', "datetime"),
        (".se-documentTitle .se_publishDate", None),
        (".se_publishDate", None),
        (".blog_date", None),
        (".post_title .date", None),
    ):
        node = soup.select_one(selector)
        if node is None:
            continue
        value = str(node.get(attr) or "") if attr else node.get_text(" ", strip=True)
        try:
            moment = datetime.fromisoformat(value)
            return moment.astimezone(KST).date() if moment.tzinfo is not None else moment.date()
        except ValueError:
            parsed = parse_add_date(value)
            if parsed is not None:
                return parsed
    return None


def cached_blog_post_date(blog_id: str, log_no: str, pages: int = 3):
    """확인된 글의 발행일을 목록 또는 같은 글의 발행일 표기에서 확인한다."""
    key = (blog_id.lower(), str(log_no))
    if key in _POST_DATE_CACHE:
        return _POST_DATE_CACHE[key]
    for page in range(1, pages + 1):
        entries = cached_blog_entries(blog_id, count=40, page=page)
        if not entries:
            break
        for entry in entries:
            if entry.log_no == str(log_no) and entry.date is not None:
                _POST_DATE_CACHE[key] = entry.date
                return entry.date
    # 모바일 글 주소는 발행일이 없는 틀만 반환할 수 있으므로 실제 본문도 읽는다.
    query = urllib.parse.urlencode({"blogId": blog_id, "logNo": log_no})
    urls = (f"{BLOG_POST_VIEW_URL}?{query}", MOBILE_POST_URL.format(blog_id=blog_id, log_no=log_no))
    for url in urls:
        try:
            day = post_page_date(_get(url, waits=()))
        except RuntimeError as exc:
            LOG.warning("%s/%s 발행일 화면을 읽지 못했습니다: %s", blog_id, log_no, exc)
            continue
        if day is not None:
            _POST_DATE_CACHE[key] = day
            return day
    _POST_DATE_CACHE[key] = None
    return None


def cached_post_text(blog_id: str, log_no: str) -> str:
    key = (str(blog_id).lower(), str(log_no))
    if key not in _BODY_CACHE:
        _BODY_CACHE[key] = post_text(blog_id, log_no)
    return _BODY_CACHE[key]


def post_title(blog_id: str, log_no: str) -> str:
    """블로그 글 제목. 목록에 없는 옛 글의 키워드를 다시 정할 때만 쓴다."""
    key = ("title", str(blog_id).lower(), str(log_no))
    if key in _BODY_CACHE:
        return _BODY_CACHE[key]
    title = ""
    try:
        text = _get(MOBILE_POST_URL.format(blog_id=blog_id, log_no=log_no), waits=())
    except RuntimeError as exc:
        LOG.warning("%s/%s 제목을 읽지 못했습니다: %s", blog_id, log_no, exc)
        _BODY_CACHE[key] = ""
        return ""
    soup = BeautifulSoup(text, "html.parser")
    node = soup.find("meta", attrs={"property": "og:title"})
    if node is not None:
        title = str(node.get("content") or "")
    if not title and soup.title is not None:
        title = soup.title.get_text(" ", strip=True)
    _BODY_CACHE[key] = title.strip()
    return _BODY_CACHE[key]


def cached_title(target) -> str:
    """글 주소의 제목. 블로그는 최근 글 목록을 먼저 보고, 없으면 글 화면을 읽는다."""
    if target is None:
        return ""
    if getattr(target, "kind", "") == "blog":
        for entry in cached_blog_entries(target.owner, count=30):
            if str(entry.log_no) == str(target.post):
                return entry.title
        return post_title(target.owner, target.post)
    if getattr(target, "kind", "") == "cafe":
        from . import cafe
        data = cafe.article(target.owner, target.post) or {}
        return str(data.get("subject") or "")
    return ""


_BOARD_TITLES = {}


def cached_board_titles(club_id, menu_id) -> dict:
    """제휴 게시판 글 목록의 `{글번호: 제목}`.

    카페 글 본문 API 는 회원 전용 카페에서 401 이 오는데, 게시판 목록 API 는 열려 있다.
    그래서 글 제목은 게시판 목록에서 먼저 찾는다(2026-12-10 이비안 죽본맘 1낱말 키워드 정리).
    """
    key = (str(club_id), str(menu_id))
    if key not in _BOARD_TITLES:
        try:
            entries = list_board_articles(club_id, menu_id)
        except Exception as exc:  # noqa: BLE001 - 목록이 막혀도 트래커는 돌아야 한다
            LOG.warning("카페 게시판 %s/%s 목록을 읽지 못했습니다: %s", club_id, menu_id, exc)
            entries = []
        _BOARD_TITLES[key] = {str(entry.article_id): entry.title
                              for entry in entries if entry.title}
    return _BOARD_TITLES[key]


def clear_cache() -> None:
    _LIST_CACHE.clear()
    _BODY_CACHE.clear()
    _POST_DATE_CACHE.clear()


def clean_title(title) -> str:
    text = decode_title(title)
    text = BRACKET_RE.sub(" ", text)
    text = EMOJI_RE.sub(" ", text)
    return SPACE_RE.sub(" ", text).strip()


def is_sentence(text) -> bool:
    """제목 머리가 검색어가 아니라 문장인지 본다(길거나 서술어로 끝나면 문장)."""
    words = SPACE_RE.split(str(text or "").strip())
    if len(str(text or "")) > 20:
        return True
    return any(len(word) > 1 and PREDICATE_RE.search(word) for word in words if word)


def lexicon_terms(text, lexicon) -> list:
    """제목(공백 무시)에 들어 있는 업체 낱말을 제목 순서대로 고른다.

    같은 자리에 긴 낱말과 짧은 낱말이 겹치면 긴 쪽만 쓴다(`상속세` > `상속`,
    `세무사` > `세무`). 그래서 `상속세세무사한테 ...` 에서 `상속세 세무사` 가 나온다.
    """
    flat = SPACE_RE.sub("", str(text or ""))
    spans = []
    for word in lexicon or ():
        norm = SPACE_RE.sub("", str(word or ""))
        if len(norm) < 2:
            continue
        start = flat.find(norm)
        if start < 0:
            continue
        spans.append((start, start + len(norm), str(word).strip()))
    spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    picked = []
    for start, end, word in spans:
        if any(not (end <= used_start or start >= used_end)
               for used_start, used_end, _ in picked):
            continue
        picked.append((start, end, word))
    return [word for _, _, word in picked[:MAX_LEXICON_TERMS]]


def trim_sentence(text) -> str:
    """제목 머리에서 문장 꼬리와 군살을 떼어 검색어만 남긴다.

    `돌발성난청 증상 또 왔다면` → `돌발성난청 증상`,
    `벨마비 한의원 찾던 임용 앞둔 30대` → `벨마비 한의원`.
    떼고 나면 남는 말이 없으면 원문을 그대로 돌려준다.
    """
    words = [word for word in SPACE_RE.split(str(text or "").strip()) if word]
    kept = []
    for word in words:
        if kept and (word in ADVERBS or word in STOPWORDS or PREDICATE_RE.search(word)):
            break
        kept.append(word)
    if kept:
        last = strip_josa(kept[-1], single_ok=len(kept) > 1)
        if last:
            kept[-1] = last
    trimmed = " ".join(part for part in kept if part and part not in ADVERBS).strip()
    return trimmed or str(text or "").strip()


def keyword_from_words(trimmed, lexicon) -> str:
    """제목 머리를 검색어로 다듬는다.

    - 한 낱말 안에 업체 낱말이 둘 이상 붙어 있으면 나눈다(`상속세세무사` → `상속세 세무사`).
    - 마지막 업체 낱말 뒤에 붙은 군살은 뗀다(`돌발성난청 초기 놓치고 2년` → `돌발성난청 초기`).
    - 다만 낱말 목록에 없는 말 때문에 한 낱말로 잘리지는 않는다
      (`상속세 수임료만 고려하면` → `상속세`, 2026-12-10 지적 → `상속세 수임료`).
    - 앞쪽의 수식어는 그대로 둔다(`비거주자 양도소득세`).
    """
    words = [word for word in SPACE_RE.split(str(trimmed or "").strip()) if word]
    if not lexicon or not words:
        return " ".join(strip_josa(word, single_ok=len(words) > 1) if index == len(words) - 1
                        else word for index, word in enumerate(words))
    built = []
    last_term = 0
    for word in words:
        found = lexicon_terms(word, lexicon)
        if len(found) >= 2:
            built.extend(found)
            last_term = len(built)
        else:
            built.append(strip_josa(word, single_ok=len(words) > 1))
            if found:
                last_term = len(built)
    if not last_term:
        return " ".join(built)
    # 업체 낱말 뒤에서 끊되, 그러고 한 낱말만 남으면 뒤 낱말 하나를 더 붙여 두 낱말로 둔다.
    keep = max(last_term, min(2, len(built)))
    return " ".join(part for part in built[:keep] if part)


def derive_keyword(title, known_keywords=(), lexicon=(), target_keywords=(), *,
                   planned_prefix_only: bool = False, topic_phrases=()) -> str:
    """제목에서 핵심 키워드를 뽑는다.

    1) 노션 `키워드 기획안` 의 공식 타겟 키워드(`target_keywords`)가 제목에 들어 있으면
       그중 가장 긴 것(2026-12-10 지시: 기획안이 키워드 추출 1순위)
    2) 이미 쓰는 키워드가 제목에 들어 있으면 그중 가장 긴 것.
       한 낱말짜리 키워드(`상속세`)는 두 낱말 이상 키워드가 걸릴 때 양보한다.
    3) 쉼표·물음표·파이프 앞 머리에서 문장 꼬리를 떼고(trim_sentence),
       업체 낱말 목록이 있으면 검색어만 남긴 뒤(keyword_from_words) 30자 안이면 그것
    4) 30자를 넘으면 단어 경계에서 자른 것
    """
    text = clean_title(title)
    flat = SPACE_RE.sub("", text)
    if planned_prefix_only:
        # 기획안 모드: 띄어쓰기를 무시한 제목 첫 구절에서 가장 긴 계획 검색어만 인정한다.
        # 말머리 대괄호를 뗀 제목과, 대괄호 안이 곧 검색어인 제목([분당 리체안한의원 ...]) 둘 다 본다.
        heads = (flat.lstrip("\"'“‘("), _flat(title).lstrip("\"'“‘([【"))
        matches = [str(keyword).strip() for keyword in target_keywords or ()
                   if len(_flat(keyword)) >= 2
                   and any(head.startswith(_flat(keyword)) for head in heads)]
        # 기획안의 글 주제 문구(별칭, 예: '익명으로 글을 쓰는 이유')는 제목 어디에 있어도 인정한다.
        whole = _flat(title)
        matches += [str(phrase).strip() for phrase in topic_phrases or ()
                    if len(_flat(phrase)) >= 6 and _flat(phrase) in whole]
        return max(matches, key=lambda keyword: len(_flat(keyword)), default="")

    def longest(candidates, require_space=None):
        best = ""
        for keyword in candidates or ():
            norm = SPACE_RE.sub("", str(keyword or ""))
            if len(norm) < 2 or norm not in flat:
                continue
            if require_space is True and " " not in str(keyword).strip():
                continue
            if require_space is False and " " in str(keyword).strip():
                continue
            if len(norm) > len(SPACE_RE.sub("", best)):
                best = str(keyword).strip()
        return best

    planned = longest(target_keywords)
    if planned:
        return planned
    best = longest(known_keywords, require_space=True)
    if best:
        return best
    single = longest(known_keywords, require_space=False)
    head = SPLIT_RE.split(text)[0].strip()
    head = SPACE_RE.sub(" ", head)
    trimmed = keyword_from_words(trim_sentence(head), lexicon)
    if len(trimmed) > KEYWORD_LIMIT:
        # 단어 중간에서 자르지 않는다.
        cut = trimmed[:KEYWORD_LIMIT]
        if " " in cut and trimmed[KEYWORD_LIMIT:KEYWORD_LIMIT + 1] != " ":
            cut = cut[:cut.rfind(" ")]
        trimmed = cut.strip()
    if single and len(trimmed.split()) <= 1:
        return single
    return trimmed or single or text[:KEYWORD_LIMIT]


def _flat(text) -> str:
    return SPACE_RE.sub("", str(text or ""))


def business_title_keywords(board=None, *sources) -> list:
    """카페 글 제목이 업체 글인지 볼 때 쓰는 키워드 목록.

    게시판의 `title_keywords`, 넘겨받은 업체 키워드(시트 기존 키워드·핵심 키워드·브랜드·화자)에
    기본 의료·업종 키워드(`DEFAULT_TITLE_KEYWORDS`)를 더한다.
    """
    words = []
    groups = list(sources) + [DEFAULT_TITLE_KEYWORDS]
    if isinstance(board, dict):
        groups.append(board.get("title_keywords"))
    for group in groups:
        if isinstance(group, str):
            group = [group]
        for word in group or ():
            text = str(word or "").strip()
            if len(_flat(text)) < 2 or text in words:
                continue
            words.append(text)
    return words


def is_business_title(title, keywords) -> bool:
    """제목(공백 무시)에 업체·업종 키워드가 하나라도 있으면 업체 글이다."""
    flat = _flat(decode_title(title))
    if not flat:
        return False
    return any(len(_flat(word)) >= 2 and _flat(word) in flat for word in keywords or ())


def _hits(text_flat: str, phrases) -> list:
    return [phrase for phrase in phrases or ()
            if len(_flat(phrase)) >= 2 and _flat(phrase) in text_flat]


def classify(entry, is_exclusive: bool, brands, other_brands, no_speaker, core_keywords,
             fetch_body=True, body_fetcher=None):
    """이 글이 그 업체 글인지 가른다. 돌려주는 값: (우리 글인가, 판단 이유, 본문)"""
    own = _hits(_flat(entry.title), brands)
    if own:
        return True, f"제목 화자({own[0]})", ""
    if is_exclusive:
        return True, "전용 채널", ""
    others = _hits(_flat(entry.title), other_brands)
    if others:
        return False, f"다른 업체 화자({others[0]})", ""
    body = (body_fetcher or cached_post_text)(entry.blog_id, entry.log_no) if fetch_body else ""
    if body:
        body_flat = _flat(body)
        own = _hits(body_flat, brands)
        if own:
            return True, f"본문 화자({own[0]})", body
        others = _hits(body_flat, other_brands)
        if others:
            return False, f"다른 업체 화자({others[0]})", body
        if no_speaker and _hits(body_flat, core_keywords):
            return True, "화자 없음(핵심 키워드)", body
        return False, "화자 없음·키워드 불일치", body
    if no_speaker and _hits(_flat(entry.title), core_keywords):
        return True, "화자 없음(제목 키워드)", body
    return False, "판별 근거 없음", body


def discover_posts(channels, known_keys, dates, known_keywords, config,
                   brands=(), other_brands=(), no_speaker=False, core_keywords=(),
                   speakers=None, max_per_channel: int = 10, max_body: int = 30,
                   max_new: int = 20, list_count: int = 20, fetcher=None,
                   body_fetcher=None, lexicon=(), lookback_days: int = 0,
                   target_keywords=(), target_keywords_by_owner=None,
                   planned_prefix_only: bool = False, topic_phrases=()) -> list:
    """채널들의 최근 글 중 시트에 없는 우리 글을 Post 목록으로 돌려준다.

    `channels` 는 master.Channel 목록(전용 + 공용). 블로그만 본다(카페는 목록 API가 없다).
    `speakers` 는 그 업체의 `{"real": [...], "anon": [...]}` 화자 키워드로, 혼합 채널 글의
    실명/익명을 정하는 데 쓴다(없으면 config 안의 `speakers`).
    """
    if not dates:
        return []
    speakers = speakers or (config or {}).get("speakers") or {}
    real = speakers.get("real") or ()
    anon = speakers.get("anon") or ()
    start, end = dates[0], dates[-1]
    if lookback_days > 0:
        # 회차 시작일(재계약일) 전에 올린 글도 이번 달 글로 보고 넣는다.
        start = start - timedelta(days=lookback_days)
    fetcher = fetcher or cached_blog_entries
    known = set(known_keys or ())
    found = []
    bodies = 0
    for channel in channels:
        if channel.kind != "blog":
            continue
        entries = fetcher(channel.owner, count=list_count)
        mixed = is_mixed_channel(channel.kind, channel.owner, config)
        usable = []
        for entry in entries:
            if entry.date is None or not (start <= entry.date <= end):
                continue
            if entry.target.key in known:
                continue
            usable.append(entry)
        usable = usable[:max_per_channel]
        added = 0
        for entry in usable:
            if len(found) >= max_new:
                LOG.info("새 글 %d건을 채워 더 찾지 않습니다.", max_new)
                return found
            # 전용 채널은 채널만으로 우리 글이고, 공용 채널만 본문을 읽어 화자를 본다.
            # 혼합 채널은 전용이라도 실명/익명을 정하려고 본문을 본다.
            want_body = (channel.is_shared or mixed) and bodies < max_body
            ours, reason, body = classify(
                entry, is_exclusive=not channel.is_shared, brands=brands,
                other_brands=other_brands, no_speaker=no_speaker,
                core_keywords=core_keywords, fetch_body=want_body,
                body_fetcher=body_fetcher)
            if ours and mixed and not body and bodies < max_body:
                body = (body_fetcher or cached_post_text)(entry.blog_id, entry.log_no)
            if body:
                bodies += 1
            if not ours:
                LOG.info("[새 글] %s 건너뜀(%s): %s", channel.channel_id(), reason, entry.title[:40])
                continue
            planned = (target_keywords if planned_prefix_only else
                       (target_keywords_by_owner or {}).get(channel.owner, target_keywords))
            keyword = derive_keyword(entry.title, known_keywords, lexicon, planned,
                                     planned_prefix_only=planned_prefix_only,
                                     topic_phrases=topic_phrases)
            target = entry.target
            speaker = ""
            if mixed:
                speaker = speaker_class(" ".join(part for part in (entry.title, body) if part),
                                        real=real, anon=anon)
                reason += f", {speaker_reason(entry.title + ' ' + body, real, anon)}"
            found.append(Post(entry.date, keyword, target,
                              media_label(target, config, auto=speaker), 0))
            known.add(target.key)
            added += 1
            LOG.info("[새 글] %s %s %s → 키워드 '%s' (%s)",
                     channel.channel_id(), entry.date.isoformat(), entry.log_no, keyword, reason)
        if added:
            LOG.info("%s 새 글 %d건 추가", channel.channel_id(), added)
    return found


def discover_cafe_posts(boards, known, dates, known_keywords, config, max_new: int = 20,
                        fetcher=None, title_keywords=(), lexicon=(), lookback_days: int = 0,
                        target_keywords=(), target_keywords_by_owner=None) -> list:
    """제휴 카페 게시판의 새 글을 이번 회차 범위에서 찾는다.

    카페는 글 목록 API 가 없어 블로그처럼 훑지 못했는데, 제휴 게시판은 비로그인으로도
    글 목록(`ArticleListV2.json`)이 열린다. `cafe_boards` 에 적힌 게시판만 본다.

    - 공지글은 제외하고, 이번 회차(회차 시작일~종료일) 글만 본다.
    - 이미 시트에 있거나 `수집 이력`(`known`)에 있는 글은 건너뛴다.
    - 제목에 업체·업종 키워드가 하나도 없는 일상글은 건너뛴다(시트·수집 이력에 남기지 않아,
      다음 날 업체 글로 고쳐 쓰면 그때 새 글로 수집된다).
    - 키워드는 `discover_posts` 와 같은 방식(`derive_keyword`)으로 제목에서 뽑는다.
    - 매체 표기는 설정(`config`)을 따른다. `cafe_boards` 의 계약 구분이 들어가 있어
      그 게시판 글은 본문을 열지 않고도 `실명 카페`/`익명 카페` 로 붙는다.
    """
    extra_keywords = []
    for group in (title_keywords, known_keywords):
        if isinstance(group, str):
            group = [group]
        for word in group or ():
            text = str(word or "").strip()
            if text and text not in extra_keywords:
                extra_keywords.append(text)
    if not dates or not boards:
        return []
    fetch = fetcher or list_board_articles
    start, end = dates[0], dates[-1]
    if lookback_days > 0:
        start = start - timedelta(days=lookback_days)
    known = set(known or ())
    found = []
    for board in boards:
        if not isinstance(board, dict):
            continue
        owner = str(board.get("owner") or "").strip().lower()
        club_id = str(board.get("club_id") or "").strip()
        menu_id = str(board.get("menu_id") or "").strip()
        if not owner or not club_id or not menu_id:
            LOG.warning("카페 게시판 설정이 모자랍니다(owner/club_id/menu_id): %s", board)
            continue
        try:
            entries = fetch(club_id, menu_id)
        except Exception as exc:  # noqa: BLE001 - 게시판 하나가 막혀도 나머지는 계속
            LOG.warning("카페 게시판 %s(%s/%s) 목록을 읽지 못했습니다: %s",
                        owner, club_id, menu_id, exc)
            continue
        keywords = business_title_keywords(board, extra_keywords)
        added = 0
        daily = 0
        for entry in entries:
            if getattr(entry, "notice", False):
                continue
            if entry.date is None or not (start <= entry.date <= end):
                continue
            target = Target("cafe", owner, str(entry.article_id),
                            f"https://cafe.naver.com/{owner}/{entry.article_id}")
            if target.key in known:
                LOG.info("[카페 새 글] %s %s 은 이미 있는 글이라 건너뜀", owner, entry.article_id)
                continue
            if not is_business_title(entry.title, keywords):
                # 일상글: 시트에도 `수집 이력`에도 남기지 않는다(다음 날 업체 글로 고쳐 쓰면 수집된다).
                daily += 1
                LOG.info("[카페 일상글] %s %s 건너뜀(제목에 업체 키워드 없음): %s",
                         owner, entry.article_id, str(entry.title or "")[:40])
                continue
            planned = (target_keywords_by_owner or {}).get(owner, target_keywords)
            keyword = derive_keyword(entry.title, known_keywords, lexicon, planned)
            found.append(Post(entry.date, keyword, target, media_label(target, config), 0))
            known.add(target.key)
            added += 1
            LOG.info("[카페 새 글] %s %s %s → 키워드 '%s'",
                     owner, entry.date.isoformat(), entry.article_id, keyword)
            if len(found) >= max_new:
                LOG.info("카페 새 글 %d건을 채워 더 찾지 않습니다.", max_new)
                return found
        if daily:
            LOG.info("카페 게시판 %s 일상글 %d건은 수집하지 않았습니다.", owner, daily)
        if added:
            LOG.info("카페 게시판 %s 새 글 %d건 추가", owner, added)
    return found
