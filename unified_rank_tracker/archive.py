"""`모든 글 발행 시트`를 읽어 회차 탭에 넣을 행을 만든다.

- 시트 구조: A 발행일자 / B 핵심 키워드 / C 매체 구분 / D 링크(URL)
  (옛 구조처럼 C열에 링크가 들어 있으면 그 행은 링크를 C열에서 읽는다)
- 같은 키워드는 공백을 무시하고 한 덩어리로 묶어 위아래로 붙인다(대표 표기는 첫 등장 표기).
- 회차 탭에 이미 적혀 있던 지난 날짜의 순위는 (정규화 키워드, 매체)로 짝을 찾아 그대로 옮긴다.
- 발행 시트에서 빠졌지만 회차 탭에 순위 기록이 남은 행(자동 감지로 추가된 행 포함)은 지우지 않고 옮긴다.
"""

import logging
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timedelta

from .cycle import parse_date
from .media import Target, canonical_target, media_label, parse_target, same_media

LOG = logging.getLogger(__name__)

ARCHIVE_TAB = "모든 글 발행 시트"
ARCHIVE_HEADER = ["발행일자", "핵심 키워드", "매체 구분", "링크(URL)"]
ARCHIVE_HEADER_KEYWORD = "핵심 키워드"
ARCHIVE_HEADER_URL = "링크(URL)"
ARCHIVE_HEADER_MEDIA = "매체 구분"
URL_RE = re.compile(r"^(?:https?://|www\.)", re.IGNORECASE)


@dataclass
class Post:
    date: object  # date
    keyword: str
    target: Target
    media: str
    order: int
    declared: str = ""  # 시트 C열에 적힌 매체 구분 원문


@dataclass
class ExistingRow:
    keyword: str
    date: object  # date | None
    media: str
    ranks: dict = field(default_factory=dict)  # {date: "1위"|"미노출"|...}
    url: str = ""  # 회차 탭 매체 칸의 링크(있으면 글 주소를 그대로 살린다)


@dataclass
class Row:
    keyword: str
    date: object
    media: str
    url: str
    ranks: dict = field(default_factory=dict)
    target: Target | None = None
    detected: bool = False  # 검색 결과에서 자동으로 찾아 추가한 행인지
    channel: tuple | None = None  # 기획안 모드에서 이 행이 맡은 채널 ("blog", "ekdowna735")
    target_checked: bool = False  # 원문으로 직접 타겟 여부를 확인했는가


def norm_keyword(keyword: str) -> str:
    return re.sub(r"\s+", "", keyword or "")


def is_branding(keyword: str) -> bool:
    """기획안 여부와 무관하게 A열에 표시한 브랜딩 칼럼은 순위 대상에서 제외한다."""
    return "브랜딩" in norm_keyword(keyword)


def norm_media(media: str) -> str:
    return re.sub(r"\s+", "", media or "")


def looks_like_url(value) -> bool:
    return bool(URL_RE.match(str(value or "").strip()))


def read_archive_posts(values, today, resolver=canonical_target, config=None) -> list:
    """`모든 글 발행 시트` 값(A3:D)을 글 목록으로 바꾼다.

    비어 있는 행, 날짜가 없는 행, 링크가 없는 행은 건너뛴다. 링크가 비어 있으면
    순위를 볼 글이 없으므로 조용히 넘기지 않고 로그로 남긴다.
    """
    config = config or {}
    posts = []
    skipped = []
    for offset, row in enumerate(values or [], start=3):
        cells = list(row) + [""] * max(0, 4 - len(row))
        date_text = str(cells[0]).strip()
        keyword = str(cells[1]).strip()
        third = str(cells[2]).strip()
        fourth = str(cells[3]).strip()
        if not (date_text or keyword or third or fourth):
            continue
        # 옛 구조(C열이 링크)와 새 구조(C열 매체 구분, D열 링크)를 모두 받는다.
        if looks_like_url(third) and not fourth:
            declared, url = "", third
        else:
            declared, url = third, fourth
        day = parse_date(date_text, today)
        if day is None or not keyword or not url:
            skipped.append((offset, date_text, keyword, url))
            continue
        target = resolver(url)
        posts.append(Post(day, keyword, target, media_label(target, config, declared), offset, declared))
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


def _pick_match(candidates, post, config=None):
    """기존 행 후보에서 이 글의 지난 순위를 이어받을 행의 위치를 고른다."""
    # 같은 날 같은 채널에 같은 키워드로 두 글을 쓴 경우도 글 번호를 우선한다.
    for idx, (_, candidate) in enumerate(candidates):
        if candidate.url and parse_target(candidate.url).key == post.target.key:
            return idx
    candidates = [(idx, candidate) for idx, (_, candidate) in enumerate(candidates)
                  if not candidate.url]
    # 1) 매체 표기가 같고 발행일도 같은 행
    for idx, candidate in candidates:
        if same_media(candidate.media, post.media, config) and candidate.date == post.date:
            return idx
    # 2) 매체 표기가 같은 행(표기 규칙이 바뀌어도 여기서 이어진다)
    for idx, candidate in candidates:
        if same_media(candidate.media, post.media, config):
            return idx
    # 3) 발행일이 같은 행이 하나뿐이면 매체 표기가 달라도 이어받는다
    same_date = [idx for idx, candidate in candidates if candidate.date == post.date]
    if len(same_date) == 1 and len(candidates) == 1:
        return same_date[0]
    return None


def has_rank(row) -> bool:
    return any(str(value).strip() for value in (row.ranks or {}).values())


def build_rows(posts, existing_rows, dates, carry_over: bool = True, config=None,
               lookback_days: int = 0) -> list:
    """회차 글 목록을 정렬된 행으로 만들고, 기존 순위를 짝지어 살린다.

    회차 시작일(재계약일)보다 며칠 앞서 올린 글도 `lookback_days` 안이면 함께 넣는다.
    그래야 12월 5일 회차에서 12월 1~4일 발행 글이 빠지지 않는다.
    """
    allowed = set(dates)
    floor = dates[0] - timedelta(days=lookback_days) if (dates and lookback_days > 0) else None

    def keep(post):
        if post.date in allowed:
            return True
        return floor is not None and floor <= post.date <= dates[-1]

    groups = group_posts([p for p in posts if keep(p)])

    pool = {}  # 정규화 키워드 -> [(원래 순서, ExistingRow)]
    for order, row in enumerate(existing_rows or []):
        pool.setdefault(norm_keyword(row.keyword), []).append((order, row))

    rows = []
    preserved = 0
    used = set()
    for items in groups.values():
        representative = items[0].keyword
        for post in items:
            candidates = pool.get(norm_keyword(post.keyword)) or []
            position = _pick_match(candidates, post, config)
            match = None
            if position is not None:
                order, match = candidates.pop(position)
                used.add(order)
            ranks = dict(match.ranks) if match is not None else {}
            if ranks:
                preserved += 1
            rows.append(Row(representative, post.date, post.media, post.target.url, ranks,
                            target=post.target))

    # 짝을 찾지 못한 기존 행: 순위 기록이 있으면 지우지 않고 그 자리에 남긴다.
    leftovers = [(order, row) for order, row in enumerate(existing_rows or [])
                 if order not in used and has_rank(row)]
    carried = 0
    for order, row in leftovers:
        if not carry_over:
            continue
        target = parse_target(row.url) if row.url else None
        new_row = Row(row.keyword, row.date, row.media, row.url, dict(row.ranks), target=target)
        position = None
        wanted = norm_keyword(row.keyword)
        for idx, built in enumerate(rows):
            if norm_keyword(built.keyword) == wanted:
                position = idx + 1
        if position is None:
            rows.append(new_row)
        else:
            rows.insert(position, new_row)
        carried += 1

    missing = sum(1 for items in pool.values() for _, row in items if has_rank(row))
    if missing and not carry_over:
        LOG.warning("회차 글 목록에 없는 기존 행 %d건의 순위 기록은 옮기지 못했습니다.", missing)
    LOG.info("회차 행 %d건 구성(기존 순위 이어받은 행 %d건, 남겨 둔 행 %d건)",
             len(rows), preserved, carried)
    return rows


def insert_after_group(rows, keyword: str, row) -> int:
    """같은 키워드 묶음 맨 뒤에 행을 넣는다. 묶음이 없으면 맨 끝에 붙인다."""
    wanted = norm_keyword(keyword)
    position = None
    for idx, built in enumerate(rows):
        if norm_keyword(built.keyword) == wanted:
            position = idx + 1
    if position is None:
        rows.append(row)
        return len(rows) - 1
    rows.insert(position, row)
    return position


def rows_for_today(rows) -> dict:
    """오늘 하루 순위를 볼 대상: (정규화 키워드) -> [행 인덱스]"""
    targets = OrderedDict()
    for idx, row in enumerate(rows):
        if is_branding(row.keyword):
            continue
        targets.setdefault(norm_keyword(row.keyword), []).append(idx)
    return targets
