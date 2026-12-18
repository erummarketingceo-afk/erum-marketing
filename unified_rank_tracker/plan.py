"""업체 노션 '키워드 기획안'에서 긁어 둔 핵심 키워드로 순위 표 행을 만든다.

경욱 님 지시(2026-12-11):
- 블로그 글 제목에서 키워드를 뽑지 않고, 업체 노션 페이지('내 워크스페이스' → 업체 페이지 →
  '키워드 기획안' → '00월 키워드 기획안')에 적힌 **발행할 키워드**를 맨 왼쪽 `핵심 키워드` 열에
  그대로 쓴다.
- 키워드마다 우리가 발행하는 매체 줄을 두고, 그 매체(실명 블로그 / 익명 블로그 / 익명 카페 /
  실명 카페)에서 노출되면 순위를, 아니면 `미노출`을 적는다.

노션은 GitHub Actions 안에서 읽을 수 없다(연결 토큰이 워크플로에 없다). 그래서 기획안 원문은
노션에서 한 번 긁어 `plans/<업체>-<회차>.json` 으로 저장해 두고, 트래커는 그 파일을 읽는다.
기획안이 바뀌면(주차가 넘어가거나 매체가 바뀌면) 그 파일만 다시 만들면 된다.

파일 형식:

```json
{
  "client": "riche",
  "cycle": "2026-12",
  "source": {"page_id": "...", "toggle": "12월 키워드 기획안(내부용)", "fetched_at": "2026-12-11"},
  "channels": [
    {"name": "본블로그", "kind": "blog", "id": "ekdowna735", "media": "실명 블로그"},
    {"name": "노출 카페", "kind": "cafe", "id": "fncad", "club_id": "25103732",
     "menu_id": "568", "media": "익명 카페"}
  ],
  "keywords": [
    {"keyword": "분당여름한의원", "sections": ["본블로그"], "published": true}
  ]
}
```

`channels` 는 기획안의 매체 묶음(본블로그 / 익명블 / 노출 카페 / NB블)과 우리 채널을 잇는 설정이다.
`media` 는 아직 글을 못 찾았을 때 보여 줄 기본 구분이고, 글을 찾으면 그 글의 화자로 다시 정한다.
"""

import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from .archive import Post, Row, is_branding, norm_keyword
from .media import (
    Target,
    channel_label,
    declared_class,
    media_label,
    parse_target,
)

LOG = logging.getLogger(__name__)
PLAN_DIR = Path(__file__).with_name("plans")

MEDIA_CLASSES = ("실명 블로그", "익명 블로그", "실명 카페", "익명 카페")
# 브랜딩 칼럼은 노출용이 아니라 랜딩 뒤 설득용 글이라 순위를 잡지 않는다(2026-12-11 지시).
# 핵심 키워드 칸에 '주제 (브랜딩 칼럼)'으로 적고 순위 칸은 비워 표 맨 아래에 둔다.
BRANDING_SUFFIX = " (브랜딩 칼럼)"


def branding_label(keyword: str) -> str:
    text = str(keyword or "").strip()
    return text if is_branding(text) else text + BRANDING_SUFFIX


class PlanError(RuntimeError):
    """기획안 파일을 읽을 수 없거나 형식이 맞지 않다."""


@dataclass(frozen=True)
class PlanChannel:
    name: str
    kind: str  # "blog" | "cafe"
    channel_id: str
    media: str = ""
    club_id: str = ""
    menu_id: str = ""

    @property
    def key(self):
        return (self.kind, self.channel_id.lower())

    def as_target(self) -> Target:
        host = "cafe.naver.com" if self.kind == "cafe" else "blog.naver.com"
        return Target(self.kind, self.channel_id.lower(), "", f"https://{host}/{self.channel_id}")

    def board(self) -> dict:
        """제휴 카페 게시판 설정(`cafe_boards` 와 같은 모양)."""
        return {"owner": self.channel_id, "club_id": self.club_id, "menu_id": self.menu_id}


@dataclass
class KeywordPlan:
    client: str
    cycle: str
    source: dict
    channels: list
    keywords: list
    path: str = ""

    def aliases(self) -> dict:
        """이전 키워드와 글 제목의 별칭을 현재 검색 키워드에 연결한다."""
        result = {norm_keyword(entry["keyword"]): entry["keyword"] for entry in self.keywords}
        for entry in self.keywords:
            for alias in entry.get("aliases") or ():
                key = norm_keyword(alias)
                if key in result and result[key] != entry["keyword"]:
                    raise PlanError(f"다른 키워드와 겹치는 별칭: {alias}")
                result[key] = entry["keyword"]
        return result

    def targets_by_owner(self) -> dict:
        return {
            channel.channel_id.lower(): [phrase for entry in self.keywords
                                         if channel.name in entry["sections"]
                                         for phrase in [entry["keyword"], *entry.get("aliases", [])]]
            for channel in self.channels
        }

    def branding_keys(self) -> set:
        """순위를 잡지 않는 브랜딩 칼럼 키워드(정규화)."""
        return {norm_keyword(entry["keyword"]) for entry in self.keywords
                if entry.get("branding") or is_branding(entry["keyword"])}

    def labels(self, config: dict) -> dict:
        return {channel.key: plan_label(channel, config) for channel in self.channels}

    def cafe_boards(self) -> list:
        return [channel.board() for channel in self.channels
                if channel.kind == "cafe" and channel.club_id and channel.menu_id]


def _norm(text) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def load_plan(path, client_key: str = "", cycle: str = "") -> KeywordPlan:
    """기획안 JSON 을 읽는다. 형식이 틀리면 PlanError 로 멈춘다(엉뚱한 행을 만들지 않는다)."""
    if "{cycle}" in str(path):
        if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[012])", cycle):
            raise PlanError("기획안 회차는 YYYY-MM 형식이어야 합니다.")
        path = str(path).replace("{cycle}", cycle)
    plan_path = Path(path)
    if not plan_path.is_absolute():
        if str(path).startswith("unified_rank_tracker"):
            plan_path = PLAN_DIR.parent.parent / plan_path
        else:
            plan_path = PLAN_DIR / plan_path
    try:
        raw = json.loads(plan_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PlanError(f"키워드 기획안 파일이 없습니다: {path}") from exc
    except ValueError as exc:
        raise PlanError(f"키워드 기획안 JSON 을 읽지 못했습니다({path}): {exc}") from exc
    if not isinstance(raw, dict):
        raise PlanError(f"키워드 기획안 형식이 아닙니다: {path}")
    channels = []
    for item in raw.get("channels") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        channel_id = str(item.get("id") or "").strip()
        if kind not in ("blog", "cafe") or not channel_id:
            raise PlanError(f"기획안 채널 설정이 모자랍니다(킨드/아이디): {item}")
        media = str(item.get("media") or "").strip()
        if media and media not in MEDIA_CLASSES:
            raise PlanError(f"기획안 채널 매체 구분이 올바르지 않습니다: {item}")
        channels.append(PlanChannel(name=str(item.get("name") or channel_id), kind=kind,
                                    channel_id=channel_id, media=media,
                                    club_id=str(item.get("club_id") or ""),
                                    menu_id=str(item.get("menu_id") or "")))
    if not channels:
        raise PlanError(f"기획안에 채널이 없습니다: {path}")
    keywords = []
    seen = set()
    for item in raw.get("keywords") or []:
        keyword = str((item or {}).get("keyword") or "").strip() if isinstance(item, dict) else str(item).strip()
        if keyword and isinstance(item, dict) and item.get("branding"):
            keyword = branding_label(keyword)
        if not keyword or _norm(keyword) in seen:
            continue
        seen.add(_norm(keyword))
        entry = dict(item) if isinstance(item, dict) else {"keyword": keyword}
        entry["keyword"] = keyword
        entry["sections"] = list(entry.get("sections") or [])
        entry["aliases"] = list(entry.get("aliases") or [])
        if is_branding(keyword):
            entry["branding"] = True
        keywords.append(entry)
    if not keywords:
        raise PlanError(f"기획안에 키워드가 없습니다: {path}")
    plan = KeywordPlan(client=str(raw.get("client") or ""), cycle=str(raw.get("cycle") or ""),
                       source=dict(raw.get("source") or {}), channels=channels,
                       keywords=keywords, path=str(plan_path))
    if client_key and plan.client and plan.client != client_key:
        raise PlanError(f"기획안 업체({plan.client})가 실행 업체({client_key})와 다릅니다: {path}")
    if cycle and plan.cycle and plan.cycle != cycle:
        raise PlanError(f"기획안 회차({plan.cycle})가 이번 회차({cycle})와 다릅니다: {path}")
    plan.aliases()  # 중복 별칭이 있으면 다른 글과 순위가 합쳐지기 전에 멈춘다.
    return plan


def plan_label(channel: PlanChannel, config: dict) -> str:
    """매체 칸 표기. 채널에 고정 구분이 없으면 기획안의 기본 구분을 쓴다."""
    target = channel.as_target()
    if declared_class(target, config) or not channel.media:
        return media_label(target, config)
    name = channel_label(target, config)
    return f"{channel.media} / {name}" if name else channel.media


def channel_key_of(target, channels) -> tuple | None:
    """검색 결과 글 주소가 기획안 어느 채널의 글인지 찾는다. 카페는 숫자 아이디도 같은 채널로 본다."""
    if target is None:
        return None
    kind = str(getattr(target, "kind", "") or "")
    owner = str(getattr(target, "owner", "") or "").lower()
    if not kind or not owner:
        return None
    for channel in channels or ():
        if channel.kind != kind:
            continue
        if kind == "blog" and owner == channel.channel_id.lower():
            return channel.key
        if kind == "cafe" and owner in (channel.channel_id.lower(),
                                        str(channel.club_id or "").lower()):
            return channel.key
    return None


def plan_pool(plan: KeywordPlan, dates, channel_info: dict, config: dict, client: dict,
              lookback_days: int = 0, discover=None, discover_cafe=None) -> dict:
    """기획안 채널의 이번 회차 글 목록 `{글 키: Post}`.

    검색 결과에서 우리 글을 링크로 바로 알아보고(특히 공용 카페·공용 블로그), 행의 발행일도
    채우려고 실행 전에 채널 글 목록을 한 번 읽는다.
    """
    from .discover import discover_cafe_posts, discover_posts

    discover = discover or discover_posts
    discover_cafe = discover_cafe or discover_cafe_posts
    lexicon = client.get("keyword_lexicon") or []
    targets = plan.targets_by_owner()
    by_owner = {channel.owner: channel for channel in (channel_info.get("channels") or [])}
    blog_channels = [by_owner[channel.channel_id.lower()] for channel in plan.channels
                     if channel.kind == "blog" and channel.channel_id.lower() in by_owner]
    posts = []
    if blog_channels:
        posts.extend(discover(
            blog_channels, set(), dates, [], config,
            brands=channel_info.get("brands") or (),
            other_brands=channel_info.get("other_brands") or (),
            no_speaker=channel_info.get("no_speaker", False),
            core_keywords=channel_info.get("core_keywords") or (),
            speakers=channel_info.get("speakers") or {},
            max_per_channel=60, max_body=80, max_new=500, list_count=60,
            lexicon=lexicon, lookback_days=lookback_days,
            target_keywords=[phrase for entry in plan.keywords
                             for phrase in [entry["keyword"], *entry.get("aliases", [])]],
            planned_prefix_only=True,
            topic_phrases=[alias for entry in plan.keywords for alias in entry.get("aliases", [])]))
    boards = plan.cafe_boards()
    if boards:
        posts.extend(discover_cafe(
            boards, set(), dates, [], config, max_new=300,
            title_keywords=_cafe_keywords(channel_info, lexicon, plan),
            lexicon=lexicon, lookback_days=lookback_days, target_keywords_by_owner=targets))
    # 같은 게시판을 여러 업체가 쓸 때 다른 업체의 글을 교차 노출로 오인하지 않는다.
    allowed = {owner: {norm_keyword(word) for word in words} for owner, words in targets.items()}
    shared = set(config.get("shared_board_owners") or ())
    posts = [post for post in posts if post.target.kind != "cafe" or post.target.owner not in shared
             or norm_keyword(post.keyword) in allowed.get(post.target.owner, set())]
    pool = {post.target.key: post for post in posts}
    # 카페 글 주소가 슬러그(fncad)가 아니라 숫자 아이디(25103732)로 와도 같은 글로 찾게 한다.
    for post in posts:
        target = post.target
        if target.kind != "cafe":
            continue
        for channel in plan.channels:
            if (channel.kind == "cafe" and channel.club_id
                    and target.owner == channel.channel_id.lower()):
                pool[("cafe", channel.club_id.lower(), target.post)] = post
    apply_plan_posts(plan, pool)
    add_title_keywords(plan, pool, lexicon=lexicon)
    LOG.info("[기획안] 채널 글 %d건(게시판 %d개)을 미리 확인했습니다.", len(posts), len(boards))
    return pool


def title_keyword(title, lexicon=()) -> str:
    """기획안 검색어로 시작하지 않는 우리 블로그 글의 제목 검색어(쉼표, 물음표, ' - ' 앞)."""
    from .discover import derive_keyword

    keyword = derive_keyword(str(title or ""), [], lexicon)
    keyword = re.split(r"\s+[-–]\s+", keyword)[0].strip()
    return keyword if len(norm_keyword(keyword)) >= 2 else ""


def add_title_keywords(plan: KeywordPlan, pool: dict, lexicon=(), title_lookup=None) -> list:
    """기획안 블로그 채널에 올라간 이번 회차 글은 기획안 검색어와 맞지 않아도 빠뜨리지 않는다.

    브랜딩 칼럼, 치료사례처럼 기획안에 주제만 적힌 글은 제목 검색어로 키워드를 만들어
    기획안 뒤에 붙인다(2026-12-11 지시: 우리 블로그에 발행한 글은 모두 시트에 보여야 한다).
    """
    if title_lookup is None:
        from .discover import cached_title as title_lookup
    aliases = plan.aliases()
    channels = {channel.key: channel for channel in plan.channels if channel.kind == "blog"}
    added = []
    for key, post in sorted(pool.items(), key=lambda item: (item[1].date or date.min, item[0])):
        target = post.target
        channel = channels.get((target.kind, target.owner))
        if channel is None or aliases.get(norm_keyword(post.keyword)):
            continue
        keyword = title_keyword(title_lookup(target), lexicon)
        if not keyword:
            LOG.warning("[기획안] 제목 검색어를 정하지 못한 글: %s", target.url)
            continue
        if norm_keyword(keyword) not in aliases:
            plan.keywords.append({"keyword": keyword, "sections": [channel.name],
                                  "aliases": [], "published": True, "auto": True})
            aliases[norm_keyword(keyword)] = keyword
            added.append(keyword)
        else:
            entry = next(item for item in plan.keywords
                         if item["keyword"] == aliases[norm_keyword(keyword)])
            if channel.name not in entry["sections"]:
                entry["sections"].append(channel.name)
        pool[key] = replace(post, keyword=aliases[norm_keyword(keyword)])
        LOG.info("[기획안] 기획안 밖 발행 글 → 제목 검색어 '%s': %s", aliases[norm_keyword(keyword)],
                 target.url)
    return added


def apply_plan_posts(plan: KeywordPlan, pool: dict, date_lookup=None) -> None:
    """기획안에 글 주소를 직접 적은 검색어(`posts`)는 제목과 상관없이 그 글을 직접 타겟으로 둔다.

    제목에 검색어가 들어가지 않은 주제형 글(예: '여드름 한방 치료' 글 제목이
    '여드름 치료, 피부과와 한의원은 뭐가 다를까?')을 기획안에서 지정할 때 쓴다.
    """
    date_lookup = date_lookup or _known_date
    for entry in plan.keywords:
        for url in entry.get("posts") or ():
            target = parse_target(str(url))
            key = channel_key_of(target, plan.channels)
            if not (target and target.post and key):
                LOG.warning("[기획안] '%s' 지정 글이 기획안 채널 글이 아닙니다: %s", entry["keyword"], url)
                continue
            post = pool.get(target.key)
            if post is None:
                channel = next(item for item in plan.channels if item.key == key)
                when = date_lookup(target, channel)
                if when is None:
                    LOG.warning("[기획안] '%s' 지정 글의 발행일을 확인하지 못했습니다: %s",
                                entry["keyword"], url)
                    continue
                post = Post(when, entry["keyword"], target, "", 0)
            pool[target.key] = replace(post, keyword=entry["keyword"])
            LOG.info("[기획안] '%s' 지정 글: %s", entry["keyword"], target.url)


def _cafe_keywords(channel_info: dict, lexicon, plan=None) -> list:
    """제휴 카페 글 제목이 업체 글인지 볼 때 쓰는 말(기획안 키워드 포함)."""
    words = []
    for entry in (plan.keywords if plan is not None else ()):
        for text in [entry["keyword"], *entry.get("aliases", [])]:
            if text and text not in words:
                words.append(text)
    for word in lexicon or ():
        text = str(word or "").strip()
        if text and text not in words:
            words.append(text)
    for group in (channel_info.get("core_keywords") or (), channel_info.get("brands") or (),
                  (channel_info.get("speakers") or {}).get("real") or ()):
        for word in group:
            text = str(word or "").strip()
            if text and text not in words:
                words.append(text)
    return words


def plan_post_key(target, channels) -> tuple | None:
    """제휴 카페의 슬러그 주소와 숫자 주소를 같은 글로 다룬다."""
    channel = channel_key_of(target, channels)
    if channel is None or not target.post:
        return None
    return (*channel, target.post)


def _known_date(target, channel):
    from .discover import cached_blog_post_date
    from .cafe import list_board_articles

    if channel.kind == "blog":
        return cached_blog_post_date(channel.channel_id, target.post)
    if channel.club_id and channel.menu_id:
        try:
            articles = list_board_articles(channel.club_id, channel.menu_id)
        except Exception as exc:  # 게시판 접근 실패를 발행일로 추정하지 않는다.
            LOG.warning("[기획안] 게시판 발행일 확인 실패(%s): %s", channel.name, exc)
            return None
        return next((article.date for article in articles
                     if str(article.article_id) == target.post and not article.notice), None)
    return None


def finding_publish_date(target, channels):
    """교차 노출 새 행에는 발견일이 아니라 확인된 원문 발행일만 쓴다."""
    if target.kind == "blog":
        from .discover import cached_blog_post_date
        return cached_blog_post_date(target.owner, target.post)
    key = channel_key_of(target, channels)
    channel = next((item for item in channels if item.key == key), None)
    return _known_date(target, channel) if channel is not None else None


def build_plan_rows(plan: KeywordPlan, existing_rows, config: dict, posts=None,
                    date_lookup=None, title_lookup=None, cycle_start=None,
                    refresh_blog_dates=False) -> list:
    """현재 회차의 직접 타겟만 미리 편성하고, 기존 링크는 재검증을 위해 읽는다."""
    labels = plan.labels(config)
    aliases = plan.aliases()
    date_lookup = date_lookup or _known_date
    groups = {entry["keyword"]: [] for entry in plan.keywords}
    sections = {entry["keyword"]: entry["sections"] for entry in plan.keywords}
    channels = {channel.key: channel for channel in plan.channels}
    def direct_target(keyword, channel):
        # 블로그는 실제 제목을 우선한다. 기획안 매체 칸은 예정 구분이며 제목과 다른 곳에 발행될 수 있다.
        return bool(keyword in sections and channel and
                    (channel.kind == "blog" or channel.name in sections[keyword]))

    planned_phrases = [phrase for entry in plan.keywords
                       for phrase in [entry["keyword"], *entry.get("aliases", [])]]
    topics = [alias for entry in plan.keywords for alias in entry.get("aliases", [])]

    # 이번 기획안에서 직접 지정한 글은 실제 작성일을 유지한다. 특히 이전에 작성한
    # 제휴 카페 글을 이번 회차에 수정 발행한 경우까지 전체 조회 기간을 늘리지 않는다.
    specified = {(entry["keyword"], plan_post_key(parse_target(url), plan.channels))
                 for entry in plan.keywords for url in entry.get("posts", [])}

    def in_cycle(when, keyword, key):
        return (cycle_start is None or when is None or when >= cycle_start
                or (key is not None and (keyword, key) in specified))

    discovered, seen = {}, set()
    branded_posts = set()
    for post in (posts or {}).values():
        key = plan_post_key(post.target, plan.channels)
        if key and post.date:
            discovered.setdefault(key, post)

    for row in existing_rows or ():
        target = parse_target(row.url) if row.url else None
        ranked = any(re.fullmatch(r"\d+\s*위", str(value).strip()) for value in row.ranks.values())
        if not (target and target.post) and not ranked:
            continue
        keyword = aliases.get(norm_keyword(row.keyword), row.keyword)
        if is_branding(row.keyword) and not is_branding(keyword):
            keyword = row.keyword
        key = plan_post_key(target, plan.channels)
        if key and is_branding(keyword):
            # 시트에 사람이 표시한 브랜딩 글을 원문 제목으로 다시 추가하지 않는다.
            branded_posts.add(key)
        identity = (keyword, key or target.key) if target and target.post else None
        if identity and identity in seen:
            continue
        if identity:
            seen.add(identity)
        post = discovered.get(key)
        channel = channels.get(key[:2]) if key else None
        when = (post.date if post else None) or row.date
        if (refresh_blog_dates and not post and channel and channel.kind == "blog"
                and target and target.post):
            # 예전 방식이 적은 발행일(발견일)이 틀린 경우가 있어 블로그 원문 발행일로 다시 맞춘다.
            when = date_lookup(target, channel) or when
        if when is None and channel:
            when = date_lookup(target, channel)
        verified_keyword = post.keyword if post else ""
        target_checked = bool(post)
        if not post and channel and channel.kind == "blog" and title_lookup:
            from .discover import derive_keyword

            title = title_lookup(target)
            if title:
                target_checked = True
                verified_keyword = derive_keyword(title, target_keywords=planned_phrases,
                                                    planned_prefix_only=True, topic_phrases=topics)
        direct = bool(aliases.get(norm_keyword(verified_keyword)) == keyword
                      and direct_target(keyword, channel) and in_cycle(when, keyword, key))
        groups.setdefault(keyword, []).append(
            Row(keyword, when, (post.media if post else "") or row.media,
                row.url, dict(row.ranks), target=target, channel=channel.key if direct else None,
                target_checked=target_checked))

    for channel in plan.channels:
        for key, post in discovered.items():
            if key[:2] != channel.key or key in branded_posts:
                continue
            keyword = aliases.get(norm_keyword(post.keyword))
            if (not direct_target(keyword, channel) or not in_cycle(post.date, keyword, key)
                    or (keyword, key) in seen):
                continue
            groups[keyword].append(Row(keyword, post.date, post.media or labels[channel.key],
                                       post.target.url, {}, target=post.target, channel=channel.key))

    result = [row for group in groups.values() for row in group]
    LOG.info("[기획안] 행 %d건 구성(기획안 키워드 %d개, 발행 타겟 확인 행 %d건)",
             len(result), len(plan.keywords), sum(row.channel is not None for row in result))
    return result
