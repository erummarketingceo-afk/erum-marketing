"""글 링크(URL) 정규화와 매체 표기(실명 블로그/익명 블로그/카페).

`모든 글 발행 시트`에는 크루가 naver.me 단축 주소를 그대로 붙이는 일이 많다.
순위 집계는 '우리 글'을 링크로 가려내므로, 모든 링크를 실제 글 주소로 바꾼 뒤
(매체, 채널, 글번호) 세 값으로 비교한다.

매체 표기는 `모든 글 발행 시트`의 C열 `매체 구분`(드롭다운 4종)을 가장 먼저 믿고,
비어 있으면 clients.json의 blog_types/cafe_types로 채운다.
마스터 시트가 `실명/익명 혼합`인 채널은 고정 구분 대신 글의 화자로 실명/익명을 정한다
(`speakers.py`, `media_label(..., auto=)`).
카페는 `카페 / fncad(죽본맘)`처럼 아이디 뒤 괄호에 카페 이름을 붙인다.
"""

import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

LOG = logging.getLogger(__name__)

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-G991N) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)

BLOG_PATH_RE = re.compile(r"blog\.naver\.com/([A-Za-z0-9_.\-]+)/(\d+)")
BLOG_POSTVIEW_RE = re.compile(r"blog\.naver\.com/PostView\.naver\?(.+)")
BLOG_REDIRECT_RE = re.compile(r"blog\.naver\.com/([A-Za-z0-9_.\-]+)\?(.+)")
CAFE_PATH_RE = re.compile(r"cafe\.naver\.com/([A-Za-z0-9_.\-]+)/(\d+)")
CAFE_READ_RE = re.compile(r"cafe\.naver\.com/ArticleRead\.nhn\?(.+)")
CAFE_FE_RE = re.compile(r"cafe\.naver\.com/ca-fe/cafes/(\d+)/articles/(\d+)")
SHORT_HOSTS = ("naver.me",)

# `모든 글 발행 시트` C열 드롭다운 값. 이 네 가지 밖의 값은 매체 구분으로 쓰지 않는다.
MEDIA_CLASSES = ("실명 블로그", "실명 카페", "익명 블로그", "익명 카페")
_CLASS_LOOKUP = {re.sub(r"\s+", "", name): name for name in MEDIA_CLASSES}

# 마스터 시트 매체 구분 `실명/익명 혼합`. 글마다 구분이 달라 채널 기본값으로 쓸 수 없다.
MIXED_MARKERS = ("혼합",)


@dataclass(frozen=True)
class Target:
    kind: str  # "blog" | "cafe" | "other"
    owner: str  # 블로그 아이디 / 카페 아이디(슬러그 또는 숫자)
    post: str  # 글번호
    url: str  # 정규화된 주소

    @property
    def key(self):
        return (self.kind, self.owner.lower(), self.post)


def _query_value(query: str, name: str):
    for key, values in urllib.parse.parse_qs(query).items():
        if key.lower() == name.lower() and values:
            return values[0]
    return None


def _from_blog(owner: str, post: str) -> Target:
    owner = owner.lower()
    return Target("blog", owner, str(post), f"https://blog.naver.com/{owner}/{post}")


def _from_cafe(owner: str, post: str) -> Target:
    owner = str(owner).lower()
    return Target("cafe", owner, str(post), f"https://cafe.naver.com/{owner}/{post}")


def parse_target(url: str) -> Target:
    """주소를 (매체, 채널, 글번호)로 읽는다. 글 주소가 아니면 kind="other"."""
    text = (url or "").strip()
    if not text:
        return Target("other", "", "", "")

    match = BLOG_POSTVIEW_RE.search(text)
    if match:
        query = match.group(1)
        blog_id = _query_value(query, "blogId")
        log_no = _query_value(query, "logNo")
        if blog_id and log_no:
            return _from_blog(blog_id, log_no)

    match = BLOG_PATH_RE.search(text)
    if match:
        return _from_blog(match.group(1), match.group(2))

    match = BLOG_REDIRECT_RE.search(text)
    if match:
        log_no = _query_value(match.group(2), "logNo")
        if log_no:
            return _from_blog(match.group(1), log_no)

    match = CAFE_FE_RE.search(text)
    if match:
        return _from_cafe(match.group(1), match.group(2))

    match = CAFE_READ_RE.search(text)
    if match:
        query = match.group(1)
        club_id = _query_value(query, "clubid") or _query_value(query, "cafeId")
        article_id = _query_value(query, "articleid") or _query_value(query, "articleId")
        if club_id and article_id:
            return _from_cafe(club_id, article_id)

    match = CAFE_PATH_RE.search(text)
    if match:
        return _from_cafe(match.group(1), match.group(2))

    parsed = urllib.parse.urlparse(text)
    return Target("other", parsed.netloc, "", text)


def is_short_link(url: str) -> bool:
    host = urllib.parse.urlparse((url or "").strip()).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in SHORT_HOSTS)


def resolve_short_link(url: str, timeout: int = 15) -> str:
    """naver.me 같은 단축 주소를 실제 글 주소로 바꾼다.

    HEAD를 먼저 시도하고, 막히면 GET으로 1바이트만 받아 리다이렉트를 따라간다.
    실패하면 원래 주소를 그대로 돌려준다(그 행은 매체를 확인하지 못한 것으로 남는다).
    """
    current = url
    headers = {"User-Agent": MOBILE_UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    for _ in range(5):
        if not is_short_link(current):
            return current
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(current, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    final = resp.geturl()
                    if method == "GET":
                        resp.read(1)
                if final and final != current:
                    current = final
                    break
            except urllib.error.HTTPError as exc:
                location = exc.headers.get("Location") if exc.headers else None
                if location:
                    current = urllib.parse.urljoin(current, location)
                    break
            except Exception as exc:  # noqa: BLE001 - 해석 실패는 원 주소 유지
                LOG.warning("단축 주소 확인 실패(%s): %s", current, exc)
                return url
        else:
            return url
    return current


def canonical_target(url: str) -> Target:
    """단축 주소를 풀고 정규화한다."""
    text = (url or "").strip()
    if is_short_link(text):
        text = resolve_short_link(text)
    return parse_target(text)


def same_target(left: Target, right: Target) -> bool:
    """같은 글인지 비교한다. 카페는 슬러그/숫자 아이디가 섞여도 글번호로 맞춘다."""
    if left.kind != right.kind or not left.kind or left.kind == "other":
        return False
    if left.post != right.post:
        return False
    if left.owner == right.owner:
        return True
    return left.owner.isdigit() or right.owner.isdigit()


def normalize_class(value) -> str:
    """`실명블로그`, `실명 블로그` 같은 표기를 드롭다운 값으로 맞춘다. 모르면 빈 문자열."""
    text = re.sub(r"\s+", "", str(value or ""))
    return _CLASS_LOOKUP.get(text, "")


def channel_label(target: Target, config: dict) -> str:
    """매체 칸에서 구분 뒤에 붙는 채널 표기.

    블로그는 아이디, 카페는 한글 카페 이름(`죽본맘`, `충주시닷컴`)을 쓴다.
    카페 이름을 모르면 아이디를 그대로 쓴다.
    """
    if target.kind == "cafe":
        name = (config.get("cafe_names") or {}).get(target.owner)
        return name or target.owner
    if target.kind == "blog":
        return target.owner
    host = urllib.parse.urlparse(target.url).netloc or target.owner
    return host


def declared_class(target: Target, config: dict) -> str:
    """C열 매체 구분이 비었을 때 clients.json 쪽에서 짐작할 수 있는 구분."""
    if target.kind == "blog":
        return normalize_class((config.get("blog_types") or {}).get(target.owner))
    if target.kind == "cafe":
        return normalize_class((config.get("cafe_types") or {}).get(target.owner))
    return ""


def is_mixed_media(value) -> bool:
    """매체 구분 칸이 `실명/익명 혼합`(또는 그와 비슷한 표기)인지."""
    text = str(value or "")
    return any(marker in text for marker in MIXED_MARKERS)


def mixed_owners(config: dict | None, kind: str) -> set:
    key = "mixed_cafe_ids" if kind == "cafe" else "mixed_blog_ids"
    return {str(value).lower() for value in (config or {}).get(key) or ()}


def is_mixed_channel(kind: str, owner: str, config: dict | None) -> bool:
    """그 채널(블로그 아이디/카페 아이디)이 `실명/익명 혼합`인지."""
    return str(owner or "").lower() in mixed_owners(config, kind)


def is_mixed(target: Target, config: dict | None) -> bool:
    return is_mixed_channel(getattr(target, "kind", ""), getattr(target, "owner", ""), config)


def mark_mixed(config: dict, kind: str, owner: str) -> dict:
    """`실명/익명 혼합` 채널을 설정에 적고, 그 채널에 박혀 있던 고정 구분은 지운다.

    마스터 시트가 혼합이라고 하면 clients.json 의 `blog_types`/`cafe_types` 보다 우선한다.
    그래야 글마다 화자를 보고 구분을 정할 수 있다.
    """
    owner = str(owner or "").lower()
    if not owner:
        return config
    key = "mixed_cafe_ids" if kind == "cafe" else "mixed_blog_ids"
    owners = list(config.get(key) or [])
    if owner not in owners:
        owners.append(owner)
    config[key] = owners
    types_key = "cafe_types" if kind == "cafe" else "blog_types"
    types = dict(config.get(types_key) or {})
    types.pop(owner, None)
    config[types_key] = types
    return config


def class_label(kind: str, speaker: str) -> str:
    """`실명` + `blog` → `실명 블로그`. 구분이 없으면 빈 문자열."""
    if not speaker:
        return ""
    return f"{speaker} {'카페' if kind == 'cafe' else '블로그'}"


def apply_cafe_contract(config: dict, boards) -> dict:
    """업체가 계약한 제휴 카페 게시판의 구분(실명/익명)을 고정한다.

    카페 제휴 계약은 업체마다 실명/익명 중 하나로 통일되므로(2026-12-10 확정),
    그 게시판 글은 본문을 열지 않고 계약 구분으로 표기한다.
    `cafe_boards` 에 없는 카페는 건드리지 않는다(글마다 본문/OCR/스니펫으로 판별).
    """
    for board in boards or []:
        if not isinstance(board, dict):
            continue
        owner = str(board.get("owner") or "").strip().lower()
        media = normalize_class(board.get("media"))
        if not owner or not media:
            continue
        config.setdefault("cafe_types", {})[owner] = media
        config["mixed_cafe_ids"] = [value for value in config.get("mixed_cafe_ids") or []
                                    if str(value).lower() != owner]
    return config


def media_label(target: Target, config: dict, declared=None, auto=None) -> str:
    """매체 칸 표기.

    우선순위: C열 `매체 구분`(declared) → clients.json·마스터 고정 구분 →
    `실명/익명 혼합` 채널이면 글자로 판별한 구분(`auto`: `실명`/`익명`) → `블로그`/`카페` 기본값.
    `auto` 는 혼합 채널에서만 쓰인다.
    """
    kind_class = normalize_class(declared) or declared_class(target, config)
    if not kind_class and auto and is_mixed(target, config):
        kind_class = normalize_class(class_label(target.kind, auto))
    channel = channel_label(target, config)
    if kind_class:
        return f"{kind_class} / {channel}"
    if target.kind == "blog":
        return f"블로그 / {channel}" if channel else "블로그"
    if target.kind == "cafe":
        return f"카페 / {channel}" if channel else "카페"
    return f"기타 / {channel}" if channel else "기타"


def _cafe_aliases(value: str, config) -> set:
    """카페 아이디와 한글 이름을 서로 바꿔 볼 수 있게 별칭을 만든다.

    표기 규칙이 `카페 / fncad` → `카페 / 죽본맘` 으로 바뀌어도 지난 순위를 이어받도록
    아이디와 이름을 같은 키로 본다.
    """
    names = (config or {}).get("cafe_names") or {}
    wanted = re.sub(r"\s+", "", str(value or "")).lower()
    for owner, name in names.items():
        pair = {str(owner).lower(), re.sub(r"\s+", "", str(name or "")).lower()}
        if wanted in pair:
            return pair
    return set()


def media_keys(label: str, config: dict | None = None) -> set:
    """매체 표기를 비교용 키 집합으로 바꾼다.

    표기 규칙이 바뀌어도(실명블로그/실명 블로그, 카페 이름 괄호 추가·한글 이름만) 지난 순위를
    이어받도록, 띄어쓰기를 지운 원문과 구분/채널/카페 이름을 모두 넣는다.
    """
    text = re.sub(r"\s+", "", str(label or ""))
    if not text:
        return set()
    keys = {text}
    if "/" in text:
        kind, channel = text.split("/", 1)
        keys.add(kind + "/" + channel)
        match = re.fullmatch(r"(.+?)\((.+?)\)", channel)
        if match:
            owner, name = match.group(1), match.group(2)
            keys.update({kind + "/" + owner, kind + "/" + name, owner, name})
        else:
            keys.add(channel)
            for alias in _cafe_aliases(channel, config):
                keys.update({kind + "/" + alias, alias})
    return keys


def same_media(left: str, right: str, config: dict | None = None) -> bool:
    return bool(media_keys(left, config) & media_keys(right, config))
