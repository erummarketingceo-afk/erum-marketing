"""시트 상단 `글 발행 블로그/카페 목록`을 트래커 설정으로 바꾼다.

표의 열: 채널 구분 / 블로그 ID 또는 카페 카테고리 / 운영 방식 / 매체 구분 / 화자 또는 브랜드 키워드
- 매체 구분은 `실명 블로그`, `익명 블로그`, `실명 카페`, `익명 카페`, `실명/익명 혼합`을 받는다.
- 한 블로그가 실명 글과 익명 글을 함께 올리면 `실명 블로그, 익명 블로그`처럼 쉼표로 적는다.
  이때는 글마다 구분을 알 수 없으므로 채널 구분을 매체 표기에 붙이지 않는다.
"""

import copy
import logging
import re

from .media import MEDIA_CLASSES, normalize_class

LOG = logging.getLogger(__name__)

CHANNEL_SPLIT_RE = re.compile(r"[,/\n]+")
CAFE_ID_RE = re.compile(r"([^(]+)\(([^)]+)\)")


def split_channel_id(raw: str) -> tuple:
    """`fncad(죽본맘)` → ("fncad", "죽본맘"). 괄호가 없으면 이름은 빈 문자열."""
    text = str(raw or "").strip()
    match = CAFE_ID_RE.fullmatch(text)
    if match:
        return match.group(1).strip().lower(), match.group(2).strip()
    return text.split()[0].lower() if text else "", ""


def channel_classes(raw) -> list:
    """매체 구분 칸을 구분 목록으로 읽는다(중복 표기 허용)."""
    classes = []
    for part in CHANNEL_SPLIT_RE.split(str(raw or "")):
        found = normalize_class(part)
        if found and found not in classes:
            classes.append(found)
    return classes


def channel_config(channels, base_config: dict) -> dict:
    """채널 목록을 media_label 이 쓰는 설정과 판별 기준으로 바꾼다."""
    config = copy.deepcopy(base_config or {})
    blog_types = dict(config.get("blog_types") or {})
    cafe_types = dict(config.get("cafe_types") or {})
    cafe_names = dict(config.get("cafe_names") or {})
    blog_ids = set()
    cafe_ids = set()
    brands = []

    for channel in channels or []:
        if isinstance(channel, str):
            continue
        owner, cafe_name = split_channel_id(channel.get("id"))
        if not owner:
            continue
        kind = str(channel.get("kind") or "").strip()
        classes = channel_classes(channel.get("media"))
        single = classes[0] if len(classes) == 1 else ""
        is_cafe = "카페" in kind or bool(cafe_name) or owner in cafe_names
        if is_cafe:
            cafe_ids.add(owner)
            if cafe_name:
                cafe_names[owner] = cafe_name
            if single:
                cafe_types[owner] = single
        else:
            blog_ids.add(owner)
            if single:
                blog_types[owner] = single
        for phrase in CHANNEL_SPLIT_RE.split(str(channel.get("brands") or "")):
            phrase = phrase.strip()
            if phrase and phrase not in brands:
                brands.append(phrase)

    config["blog_types"] = blog_types
    config["cafe_types"] = cafe_types
    config["cafe_names"] = cafe_names
    for name in cafe_names.values():
        if not name:
            continue
    unknown = [name for name in blog_types.values()
               if normalize_class(name) not in MEDIA_CLASSES]
    if unknown:
        LOG.warning("알 수 없는 매체 구분 표기: %s", ", ".join(sorted(set(map(str, unknown)))))
    return {"config": config, "blog_ids": blog_ids, "cafe_ids": cafe_ids, "brands": brands}
