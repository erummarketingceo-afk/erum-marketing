"""시트 상단 `글 발행 블로그/카페 목록`(또는 마스터 시트)을 트래커 설정으로 바꾼다.

표의 열: 채널 구분 / 블로그 ID 또는 카페 카테고리 / 운영 방식 / 매체 구분 / 화자 또는 브랜드 키워드
- 운영 방식이 `전용` 인 채널은 그 업체 글만 담긴다(아이디만 맞으면 우리 글).
- `공용` 채널은 여러 업체가 함께 쓰므로, 본문(또는 카드 글자)의 화자/브랜드 키워드로 업체를 가른다.
  그래서 전용 채널 아이디(`blog_ids`/`cafe_ids`)와 공용 채널 아이디(`shared_*`)를 나눠 돌려준다.
- 매체 구분은 `실명 블로그`, `익명 블로그`, `실명 카페`, `익명 카페`, `실명/익명 혼합`을 받는다.
  `실명/익명 혼합` 은 글마다 구분이 다르므로 고정 구분을 쓰지 않고, 글의 화자를 보고
  `speakers.py` 가 실명/익명을 정하게 한다(글자를 못 읽으면 `블로그`/`카페` 기본값).
"""

import copy
import logging
import re

from .media import MEDIA_CLASSES, is_mixed_media, mark_mixed, normalize_class

LOG = logging.getLogger(__name__)

CHANNEL_SPLIT_RE = re.compile(r"[,/，\n]+")
BRAND_SPLIT_RE = re.compile(r"[,，\n]+")
CAFE_ID_RE = re.compile(r"([^(]+)\(([^)]+)\)")
PLACEHOLDER_RE = re.compile(r"^(위의?\s*화자\s*모두|공통|전체)$")
NO_SPEAKER_RE = re.compile(r"^화자\s*없(음|슴)$")


def split_channel_id(raw: str) -> tuple:
    """`fncad(죽본맘)` → ("fncad", "죽본맘"). 괄호가 없으면 이름은 빈 문자열."""
    text = str(raw or "").strip()
    match = CAFE_ID_RE.fullmatch(text)
    if match:
        return match.group(1).strip().lower(), match.group(2).strip()
    return text.split()[0].lower() if text else "", ""


def channel_classes(raw) -> list:
    """매체 구분 칸을 구분 목록으로 읽는다(중복 표기 허용). `실명/익명 혼합` 은 빈 목록."""
    text = str(raw or "").strip()
    if "혼합" in text:
        return []
    classes = []
    for part in CHANNEL_SPLIT_RE.split(text):
        found = normalize_class(part)
        if found and found not in classes:
            classes.append(found)
    return classes


def brand_phrases(raw) -> list:
    """화자/브랜드 칸을 쉼표로 나눈다. 하나만 걸려도 그 업체 글(OR)."""
    phrases = []
    for part in BRAND_SPLIT_RE.split(str(raw or "")):
        phrase = part.strip()
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def is_placeholder(phrase) -> bool:
    return bool(PLACEHOLDER_RE.match(re.sub(r"\s+", " ", str(phrase or "")).strip()))


def is_no_speaker(phrase) -> bool:
    return bool(NO_SPEAKER_RE.match(re.sub(r"\s+", "", str(phrase or ""))))


def channel_config(channels, base_config: dict, brands=None, other_brands=None,
                   no_speaker: bool = False, core_keywords=None) -> dict:
    """채널 목록을 media_label 이 쓰는 설정과 판별 기준으로 바꾼다."""
    config = copy.deepcopy(base_config or {})
    config["blog_types"] = dict(config.get("blog_types") or {})
    config["cafe_types"] = dict(config.get("cafe_types") or {})
    config["cafe_names"] = dict(config.get("cafe_names") or {})
    cafe_names = config["cafe_names"]
    blog_ids = set()
    cafe_ids = set()
    shared_blog_ids = set()
    shared_cafe_ids = set()
    own_brands = list(brands or [])

    for channel in channels or []:
        if isinstance(channel, str):
            continue
        owner, cafe_name = split_channel_id(channel.get("id"))
        if not owner:
            continue
        kind = str(channel.get("kind") or "").strip()
        mode = str(channel.get("mode") or "").strip()
        shared = "공용" in mode
        classes = channel_classes(channel.get("media"))
        single = classes[0] if len(classes) == 1 else ""
        is_cafe = "카페" in kind or bool(cafe_name) or owner in cafe_names
        if is_cafe:
            (shared_cafe_ids if shared else cafe_ids).add(owner)
            if cafe_name:
                cafe_names[owner] = cafe_name
        else:
            (shared_blog_ids if shared else blog_ids).add(owner)
        if is_mixed_media(channel.get("media")):
            # 글마다 화자를 보고 실명/익명을 정한다. 고정 구분은 지운다.
            mark_mixed(config, "cafe" if is_cafe else "blog", owner)
        elif single:
            types_key = "cafe_types" if is_cafe else "blog_types"
            config[types_key][owner] = single
        for phrase in brand_phrases(channel.get("brands")):
            if is_placeholder(phrase) or is_no_speaker(phrase):
                continue
            if phrase not in own_brands:
                own_brands.append(phrase)

    unknown = [name for name in list(config["blog_types"].values())
               + list(config["cafe_types"].values())
               if normalize_class(name) not in MEDIA_CLASSES]
    if unknown:
        LOG.warning("알 수 없는 매체 구분 표기: %s", ", ".join(sorted(set(map(str, unknown)))))
    return {"config": config, "blog_ids": blog_ids, "cafe_ids": cafe_ids,
            "shared_blog_ids": shared_blog_ids, "shared_cafe_ids": shared_cafe_ids,
            "brands": own_brands, "other_brands": list(other_brands or []),
            "no_speaker": bool(no_speaker) or any(
                is_no_speaker(phrase) for channel in channels or []
                if isinstance(channel, dict)
                for phrase in brand_phrases(channel.get("brands"))),
            "core_keywords": list(core_keywords or [])}


def master_channel_config(channels, client: dict, base_config: dict,
                          core_keywords=None) -> dict:
    """마스터 시트 채널 목록으로 그 업체의 설정·판별 기준을 만든다."""
    from .master import media_config, own_and_shared

    picked = own_and_shared(channels, client["key"])
    declared = [channel.as_channel() for channel in picked["channels"]]
    media = media_config(channels, base_config)
    info = channel_config(declared, media, brands=picked["brands"],
                          other_brands=picked["other_brands"],
                          no_speaker=picked["no_speaker"],
                          core_keywords=core_keywords or client.get("core_keywords"))
    info["master"] = True
    # 새 글을 훑을 때는 이 업체가 쓰는 채널(전용 + 공용)만 본다.
    info["channels"] = picked["channels"]
    return info
