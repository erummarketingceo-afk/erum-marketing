"""`모든 글 발행 시트`를 읽어 회차 탭에 넣을 행을 만든다.

- 같은 키워드는 공백을 무시하고 한 덩어리로 묶어 위아래로 붙인다(대표 표기는 첫 등장 표기).
- 회차 탭에 이미 적혀 있던 지난 날짜의 순위는 (정규화 키워드, 매체)로 짝을 찾아 그대로 옮긴다.
"""

import logging
import re
from collections import OrderedDict
from dataclasses import dataclass, field

from .cycle import parse_date
from .media import Target, canonical_target, media_label

LOG = logging.getLogger(__name__)

ARCHIVE_TAB = "모든 글 발행 시트"
ARCHIVE_HEADER_KEYWORD = "핵심 키워드"
ARCHIVE_HEADER_URL = "링크(URL)"


@dataclass
class Post:
    date: object  # date
    keyword: str
    target: Target
    media: str
    order: int


@dataclass
class ExistingRow:
    keyword: str
    date: object  # date | None
    media: str
    ranks: dict = field(default_factory=dict)  # {date: "1위"|"미노출"|...}


@dataclass
class Row:
    keyword: str
    date: object
    media: str
    url: str
    ranks: dict = field(default_factory=dict)
    target: Target | None = None


def norm_keyword(keyword: str) -> str:
    return re.sub(r"\s+", "", keyword or "")


def norm_media(media: str) -> str:
    return re.sub(r"\s+", "", media or "")


def read_archive_posts(values, today, resolver=canonical_target, config=None) -> list:
    """`모든 글 발행 시트` 값(A3:C)을 글 목록으로 바꾼다.

    비어 있는 행, 날짜가 없는 행, 링크가 없는 행은 건너뛴다. 링크가 비어 있으면
    순위를 볼 글이 없으므로 조용히 넘기지 않고 로그로 남긴다.
    """
    config = config or {}
    posts = []
    skipped = []
    for offset, row in enumerate(values or [], start=3):
        cells = list(row) + [""] * max(0, 3 - len(row))
        date_text = str(cells[0]).strip()
        keyword = str(cells[1]).strip()
        url = str(cells[2]).strip()
        if not (date_text or keyword or url):
            continue
        day = parse_date(date_text, today)
        if day is None or not keyword or not url:
            skipped.append((offset, date_text, keyword, url))
            continue
        target = resolver(url)
        posts.append(Post(day, keyword, target, media_label(target, config), offset))
    if skipped:
        LOG.warning(
            "발행 시트에서 값을 읽지 못해 건너뛴 행 %d건: %s",
            len(skipped),
            "; ".join(f"{r}행({'/'.join(str(v) for v in rest[1:])})" for r, *rest in skipped[:5]),
        )
    return posts


def group_posts(posts) -> "OrderedDict[str, list]":
    """공백 무시 키워드로 묶는다. 묶음 순서는 첫 등장(발행일, 시트 순서) 순서."""
    groups = OrderedDict()
    for post in sorted(posts, key=lambda p: (p.date, p.order)):
        groups.setdefault(norm_keyword(post.keyword), []).append(post)
    for items in groups.values():
        items.sort(key=lambda p: (p.date, p.order))
    return groups


def build_rows(posts, existing_rows, dates) -> list:
    """회차 글 목록을 정렬된 행으로 만들고, 기존 순위를 짝지어 살린다."""
    allowed = set(dates)
    groups = group_posts([p for p in posts if p.date in allowed])

    pool = {}
    for row in existing_rows or []:
        pool.setdefault((norm_keyword(row.keyword), norm_media(row.media)), []).append(row)

    rows = []
    preserved = 0
    for items in groups.values():
        representative = items[0].keyword
        for post in items:
            key = (norm_keyword(post.keyword), norm_media(post.media))
            candidates = pool.get(key) or []
            match = None
            for idx, candidate in enumerate(candidates):
                if candidate.date == post.date:
                    match = candidates.pop(idx)
                    break
            if match is None and candidates:
                match = candidates.pop(0)
            ranks = dict(match.ranks) if match is not None else {}
            if ranks:
                preserved += 1
            rows.append(Row(representative, post.date, post.media, post.target.url, ranks,
                            target=post.target))

    leftover = sum(1 for items in pool.values() for row in items if row.ranks)
    if leftover:
        LOG.warning("회차 글 목록에 없는 기존 행 %d건의 순위 기록은 옮기지 못했습니다.", leftover)
    LOG.info("회차 행 %d건 구성(기존 순위 이어받은 행 %d건)", len(rows), preserved)
    return rows


def rows_for_today(rows) -> dict:
    """오늘 하루 순위를 볼 대상: (정규화 키워드) -> [행 인덱스]"""
    targets = OrderedDict()
    for idx, row in enumerate(rows):
        targets.setdefault(norm_keyword(row.keyword), []).append(idx)
    return targets
