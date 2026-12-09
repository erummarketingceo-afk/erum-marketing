"""`이룸 펜타 통합 블로그/카페 마스터` 시트에서 채널 목록을 읽는다.

마스터 시트 탭 `블로그/카페 목록` 의 열:
  A 블로그/카페 링크 | B 운영 방식(전용/공용) | C 매체 구분 | D 화자/브랜드 키워드

- 링크는 `https://blog.naver.com/<아이디>` 또는 `https://cafe.naver.com/<슬러그> (카페 한글명)`.
- `▼ 공용 채널 ...` 처럼 링크가 아닌 배너 행은 건너뛴다.
- `전용` 채널은 그 업체 글만, `공용` 채널은 본문 화자/브랜드 키워드로 업체를 가른다.
- `화자 없음` 은 업체별로 본문에 다른 업체 화자가 없고 핵심 키워드가 맞을 때 그 업체 글로 본다.

업체 귀속은 다음 순서로 정한다.
1. clients.json 의 `channel_ids` 에 아이디가 있으면 그 업체
2. clients.json 의 `brands` 에 화자/브랜드 문구가 있으면 그 업체
3. 업체 이름과 화자/브랜드 문구가 서로 들어 있으면(예: `365온결` ↔ `365온결치과`) 그 업체
4. 어디에도 맞지 않으면 귀속하지 않고 로그로 남긴다(다른 업체 글로만 취급).
"""

import copy
import logging
import re
import urllib.parse
from dataclasses import dataclass, field

from .media import MEDIA_CLASSES, is_mixed_media, mark_mixed, normalize_class

LOG = logging.getLogger(__name__)

MASTER_SHEET_ID = "1odaYyEAfFgFnOqOXUR-m2E4lq-7JZDcdP4auavEQX6g"
MASTER_TAB = "블로그/카페 목록"

LINK_RE = re.compile(r"https?://(?:m\.)?(blog|cafe)\.naver\.com/([^\s/?#()]+)", re.IGNORECASE)
CAFE_NAME_RE = re.compile(r"\(([^)]+)\)")
CHANNEL_ID_RE = re.compile(r"^([^(]+)\(([^)]+)\)$")
BRAND_SPLIT_RE = re.compile(r"[,，\n]+")

# 화자 칸에 업체 이름 대신 적는 표시. 브랜드 문구로 쓰지 않는다.
PLACEHOLDER_BRANDS = ("위의 화자 모두", "위의화자모두", "위 화자 모두", "공통", "전체")
NO_SPEAKER_MARKERS = ("화자 없음", "화자없음", "화자 없슴")

_MASTER_CACHE = {}


@dataclass
class Channel:
    owner: str
    kind: str          # "blog" | "cafe"
    name: str = ""     # 카페 한글명
    mode: str = "전용"  # 전용 | 공용
    media: str = ""    # 마스터 C열 매체 구분 원문
    brands: list = field(default_factory=list)
    url: str = ""
    row: int = 0
    client: str = ""   # 귀속된 업체 key (없으면 빈 문자열)

    @property
    def is_shared(self) -> bool:
        return self.mode == "공용"

    def channel_id(self) -> str:
        """시트 채널 목록·clients.json 과 같은 표기(카페는 `아이디(이름)`)."""
        if self.kind == "cafe" and self.name:
            return f"{self.owner}({self.name})"
        return self.owner

    def as_channel(self) -> dict:
        return {"kind": "카페" if self.kind == "cafe" else "블로그",
                "id": self.channel_id(), "mode": self.mode,
                "media": self.media, "brands": ", ".join(self.brands)}


def parse_link(text) -> Channel | None:
    """마스터 A열 링크를 채널로 읽는다. 링크가 아니면(배너·안내 행) None."""
    raw = str(text or "").strip()
    match = LINK_RE.search(raw)
    if not match:
        return None
    kind = "cafe" if match.group(1).lower() == "cafe" else "blog"
    owner = urllib.parse.unquote(match.group(2)).strip().lower()
    name = ""
    if kind == "cafe":
        found = CAFE_NAME_RE.search(raw)
        name = found.group(1).strip() if found else ""
    url = f"https://{'cafe' if kind == 'cafe' else 'blog'}.naver.com/{owner}"
    return Channel(owner=owner, kind=kind, name=name, url=url)


def split_brands(raw) -> list:
    """화자/브랜드 칸을 쉼표로 나눈다(쉼표 중 하나만 걸려도 그 업체 글)."""
    brands = []
    for part in BRAND_SPLIT_RE.split(str(raw or "")):
        phrase = part.strip()
        if phrase and phrase not in brands:
            brands.append(phrase)
    return brands


def is_placeholder(phrase) -> bool:
    flat = re.sub(r"\s+", "", str(phrase or ""))
    return flat in {re.sub(r"\s+", "", item) for item in PLACEHOLDER_BRANDS}


def is_no_speaker(phrase) -> bool:
    flat = re.sub(r"\s+", "", str(phrase or ""))
    return flat in {re.sub(r"\s+", "", item) for item in NO_SPEAKER_MARKERS}


def _norm(text) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _name_matches(client: dict, channel: Channel) -> bool:
    """업체 이름과 화자/브랜드 문구가 서로 들어 있는지 본다."""
    client_name = _norm(client.get("name"))
    if not client_name:
        return False
    for phrase in channel.brands:
        flat = _norm(phrase)
        if len(flat) < 2 or is_placeholder(phrase) or is_no_speaker(phrase):
            continue
        if flat in client_name or client_name in flat:
            return True
    return False


def attribute(channels, clients) -> list:
    """전용 채널마다 업체 key 를 붙인다. 공용 채널은 귀속하지 않는다."""
    for channel in channels:
        if channel.is_shared:
            continue
        for client in clients or []:
            ids = {_norm(value) for value in client.get("channel_ids") or []}
            brands = {_norm(value) for value in client.get("brands") or []}
            if channel.owner in ids or any(_norm(phrase) in brands for phrase in channel.brands):
                channel.client = client["key"]
                break
        if channel.client:
            continue
        for client in clients or []:
            if _name_matches(client, channel):
                channel.client = client["key"]
                break
    unknown = [f"{c.channel_id()}({', '.join(c.brands) or '화자 없음'})"
               for c in channels if not c.is_shared and not c.client]
    if unknown:
        LOG.warning("마스터 시트에서 업체를 정하지 못한 전용 채널 %d개: %s",
                    len(unknown), " / ".join(unknown))
    return channels


def read_channels(client, sheet_id: str = MASTER_SHEET_ID, tab: str = MASTER_TAB,
                  clients=None, use_cache: bool = True) -> list:
    """마스터 시트 A:D 를 읽어 Channel 목록으로 돌려준다(업체 귀속 포함)."""
    key = (sheet_id, tab)
    if use_cache and key in _MASTER_CACHE:
        return copy.deepcopy(_MASTER_CACHE[key])
    rows = client.values(sheet_id, f"'{tab}'!A1:F300")
    channels = []
    for index, row in enumerate(rows or [], start=1):
        cells = [str(value).strip() for value in (row or [])]
        cells += [""] * (4 - len(cells))
        link, mode, media, brands = cells[0], cells[1], cells[2], cells[3]
        parsed = parse_link(link)
        if parsed is None:
            continue
        parsed.mode = "공용" if "공용" in mode else "전용"
        parsed.media = media
        parsed.brands = split_brands(brands)
        parsed.row = index
        channels.append(parsed)
    if not channels:
        LOG.warning("마스터 시트 '%s' 에서 채널을 하나도 읽지 못했습니다.", tab)
    attribute(channels, clients)
    _MASTER_CACHE[key] = copy.deepcopy(channels)
    LOG.info("마스터 시트 채널 %d개 읽음(전용 %d / 공용 %d, 업체 귀속 %d)",
             len(channels), sum(1 for c in channels if not c.is_shared),
             sum(1 for c in channels if c.is_shared),
             sum(1 for c in channels if c.client))
    return channels


def clear_cache() -> None:
    _MASTER_CACHE.clear()


def own_and_shared(channels, client_key: str):
    """이 업체가 볼 채널(전용 + 공용)과 화자 판별 기준을 만든다."""
    own = [channel for channel in channels
           if channel.is_shared or channel.client == client_key]
    own_brands = []
    for channel in channels:
        if channel.client != client_key:
            continue
        for phrase in channel.brands:
            if is_placeholder(phrase) or is_no_speaker(phrase):
                continue
            if phrase not in own_brands:
                own_brands.append(phrase)
    other_brands = []
    for channel in channels:
        if channel.client == client_key:
            continue
        for phrase in channel.brands:
            if is_placeholder(phrase) or is_no_speaker(phrase):
                continue
            if phrase not in other_brands:
                other_brands.append(phrase)
    no_speaker = any(is_no_speaker(phrase)
                     for channel in channels if channel.client == client_key
                     for phrase in channel.brands)
    return {"channels": own, "brands": own_brands,
            "other_brands": other_brands, "no_speaker": no_speaker}


def media_config(channels, base_config=None) -> dict:
    """채널 목록의 매체 구분·카페 이름을 media_label 이 쓰는 설정으로 만든다.

    `실명/익명 혼합` 채널은 `mixed_blog_ids`/`mixed_cafe_ids` 에 적고,
    clients.json 에 박혀 있던 고정 구분은 지운다(글마다 화자로 다시 정한다).
    """
    config = copy.deepcopy(base_config or {})
    config["blog_types"] = dict(config.get("blog_types") or {})
    config["cafe_types"] = dict(config.get("cafe_types") or {})
    config["cafe_names"] = dict(config.get("cafe_names") or {})
    for channel in channels or []:
        if channel.kind == "cafe" and channel.name:
            config["cafe_names"][channel.owner] = channel.name
        if is_mixed_media(channel.media):
            mark_mixed(config, channel.kind, channel.owner)
            continue
        media = normalize_class(channel.media)
        if not media:
            continue
        types_key = "cafe_types" if channel.kind == "cafe" else "blog_types"
        config[types_key][channel.owner] = media
    unknown = [channel.media for channel in channels or []
               if channel.media and not normalize_class(channel.media)
               and not is_mixed_media(channel.media)]
    if unknown:
        LOG.warning("마스터 시트에서 알 수 없는 매체 구분: %s", ", ".join(sorted(set(unknown))))
    return config


def channels_from_declared(declared) -> list:
    """시트 상단 채널 목록(clients.json channels)을 master.Channel 목록으로 바꾼다.

    마스터 시트를 읽지 못했을 때 새 글 수집이 같은 모양으로 돌도록 맞춘다.
    """
    channels = []
    for item in declared or []:
        if isinstance(item, str):
            continue
        owner, name = _split_id(item.get("id"))
        if not owner:
            continue
        kind = "카페" if "카페" in str(item.get("kind") or "") or name else "블로그"
        channel = Channel(owner=owner, kind="cafe" if kind == "카페" else "blog", name=name,
                          mode="공용" if "공용" in str(item.get("mode") or "") else "전용",
                          media=str(item.get("media") or ""),
                          brands=split_brands(item.get("brands")))
        channel.client = ""
        channels.append(channel)
    return channels


def _split_id(raw):
    text = str(raw or "").strip()
    found = CHANNEL_ID_RE.match(text)
    if found:
        return found.group(1).strip().lower(), found.group(2).strip()
    head = text.split()[0].lower() if text else ""
    return head, ""


def media_classes(channels) -> dict:
    """`{채널 아이디: 매체 구분}` (검증·디버그용)."""
    return {channel.owner: normalize_class(channel.media)
            for channel in channels or [] if normalize_class(channel.media)}


__all__ = [
    "MASTER_SHEET_ID", "MASTER_TAB", "MEDIA_CLASSES", "Channel", "parse_link",
    "split_brands", "is_placeholder", "is_no_speaker", "attribute", "read_channels",
    "clear_cache", "own_and_shared", "media_config", "media_classes",
    "channels_from_declared",
]
