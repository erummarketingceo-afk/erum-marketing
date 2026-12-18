"""8개 업체 통합 네이버 상위노출 트래커.

`1번 구조` 회차 탭(예: `12월`) 한 장에서 동작한다.
- 맨 위 고정 블록: `글 발행 블로그/카페 목록`(업체가 쓰는 채널과 매체 구분·브랜드 키워드)
- 그 아래 순위 표: 핵심 키워드 / 발행일 / 매체·링크 / 날짜별 통합검색 순위

한 번 실행하면 업체별로:
1. 재계약일 기준 회차 탭을 준비한다(없으면 직전 탭을 복제).
2. 회차 탭 순위 표와 `모든 글 발행 시트`(아직 있으면)에서 발행 글을 모아 키워드별로 묶는다.
   지난 날짜의 순위 기록은 (정규화 키워드, 매체 표기)로 짝을 찾아 그대로 살린다.
3. 네이버 통합검색 1페이지에서 오늘(KST) 순위를 찾아 오늘 날짜 열에 적는다.
   - 같은 키워드에 우리 글이 여러 개 노출되면 글마다 행을 만든다.
   - 다른 키워드로 발행했거나 시트에 없는 우리 글도 링크·보유 아이디·브랜드 문구로 찾아
     그 키워드 묶음 아래에 행을 추가한다.
"""

import argparse
import json
import logging
import os
import random
import re
import sys
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .archive import (
    Post,
    Row,
    build_rows,
    insert_after_group,
    is_branding,
    norm_keyword,
    read_archive_posts,
)
from .channels import channel_config, master_channel_config
from .collector import (
    BlockedError,
    QueryReadError,
    detect_findings,
    fetch_entries,
    rank_label,
)
from .cycle import (
    cycle_dates,
    cycle_end,
    cycle_start,
    tab_title,
)
from . import cafe, collector, notify
from .discover import (cached_board_titles, cached_title, derive_keyword, discover_cafe_posts,
                       discover_posts, is_sentence)
from .history import post_urls as history_urls
from .history import read_history, record as record_history, seen_keys
from .layout import normalize_cycle_tab
from .daily import missing, write_incremental
from .observations import ObservationStore
from .master import MASTER_SHEET_ID, MASTER_TAB, channels_from_declared, read_channels
from .media import (apply_cafe_contract, is_mixed, media_label, normalize_class,
                    parse_target, same_media)
from .plan import build_plan_rows, finding_publish_date, load_plan, plan_pool, plan_post_key
from .speakers import ANON, REAL, found_speaker, speaker_class, speaker_phrases
from .sheets import (
    SheetClient,
    SheetsError,
    ensure_cycle_tab,
    find_channel_block,
    find_tab,
    find_table,
    parse_table_rows,
    read_archive_values,
    write_rows,
)

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)
CONFIG_PATH = Path(__file__).with_name("clients.json")

# 연속으로 이만큼 막히면 남은 키워드는 조회하지 않고 `오류`로 적는다(차단 악화 방지).
MAX_CONSECUTIVE_BLOCKS = 3


def progress_path(directory, client_key: str, day: date) -> Path:
    return Path(directory) / f"{client_key}-{day.isoformat()}.json"


def load_progress(directory, client_key: str, day: date):
    """그날 이미 검색을 마친 키워드 기록(차단 복구 재시도용). 없으면 None."""
    if not directory:
        return None
    try:
        data = json.loads(progress_path(directory, client_key, day).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("day") != day.isoformat():
        return None
    return data


def save_progress(directory, client_key: str, day: date, checked, complete: bool) -> None:
    path = progress_path(directory, client_key, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"client": client_key, "day": day.isoformat(),
                                "checked": sorted(checked), "complete": bool(complete)},
                               ensure_ascii=False, indent=1), encoding="utf-8")


def probe_search(keyword: str) -> bool:
    """재시도 없이 한 번만 검색해 이번 실행 IP가 막혔는지 본다. 막혔으면 False."""
    try:
        fetch_entries(keyword, strict=True)
    except BlockedError as exc:
        LOG.warning("확인 검색이 막혔습니다(이번 실행 IP 차단). 시트는 건드리지 않습니다: %s", exc)
        return False
    except QueryReadError as exc:
        LOG.warning("확인 검색 판독 실패(차단 아님), 계속 진행합니다: %s", exc)
    return True


def idle_summary(name: str, sheet_id: str, status: str) -> dict:
    return {"client": name, "sheet_id": sheet_id, "idle": True, "rank_status": status}

# 한 업체 실행에서 새로 찾아 넣을 글 수의 기본값. 회차(한 달) 안에 올린 글을 한 번에
# 다 담도록 넉넉히 두고, 업체별로 `clients.json` 의 `max_new_posts` 로 바꿀 수 있다
# (`--max-new-posts` 가 있으면 그 값이 가장 먼저다).
DEFAULT_MAX_NEW_POSTS = 50


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def load_master(sheets: SheetClient, config: dict, args=None) -> list:
    """마스터 시트의 블로그/카페 목록. 읽지 못하면 빈 목록(시트 블록으로 대체)."""
    if getattr(args, "no_master", False):
        return []
    settings = config.get("master") or {}
    sheet_id = settings.get("sheet_id") or MASTER_SHEET_ID
    tab = settings.get("tab") or MASTER_TAB
    try:
        return read_channels(sheets, sheet_id, tab, clients=config.get("clients"))
    except Exception as exc:  # noqa: BLE001 - 마스터가 없어도 트래커는 돌아야 한다
        LOG.warning("마스터 시트 '%s' 를 읽지 못해 시트 채널 목록으로 대체합니다: %s", tab, exc)
        return []


def pick_clients(config: dict, selector: str) -> list:
    clients = config["clients"]
    if not selector or selector in ("all", "전체"):
        return clients
    wanted = selector.strip()
    for client in clients:
        if wanted in (client["key"], client["name"], client["sheet_id"]):
            return [client]
    raise SystemExit(f"업체를 찾지 못했습니다: {wanted} (가능한 키: "
                     + ", ".join(c["key"] for c in clients) + ")")


def posts_from_rows(rows, config=None) -> list:
    """회차 탭 순위 표의 행을 발행 글 목록으로 읽는다(`1번 구조`에서는 이 표가 곧 글 목록).

    매체 칸 표기는 지금 규칙(예: `카페 / fncad(죽본맘)`)으로 다시 계산해, 옛 표기가 남아 있어도
    같은 채널로 이어지게 한다. 구분(실명/익명)은 행에 적힌 표기를 먼저 따른다.
    """
    config = config or {}
    posts = []
    for order, row in enumerate(rows or []):
        if not row.url or row.date is None:
            continue
        target = parse_target(row.url)
        if target.kind not in ("blog", "cafe"):
            continue
        declared = normalize_class(str(row.media or "").split("/")[0].strip())
        media = media_label(target, config, declared) if config else row.media
        posts.append(Post(row.date, row.keyword, target, media, order))
    return posts


def keyword_vocabulary(lexicon, target_keywords) -> str:
    """업체 낱말 목록과 기획안 키워드를 공백 없이 붙인 글자.

    다시 뽑은 키워드의 낱말이 여기에 다 들어 있는지 보고, `재개발입주권 보유하신` 처럼
    말이 안 되는 조각으로 고치는 것을 막는다(2026-12-10 확인).
    """
    parts = []
    for term in list(lexicon or ()) + list(target_keywords or ()):
        text = re.sub(r"\s+", "", str(term or ""))
        if text:
            parts.append(text)
    return " ".join(parts)


def known_words(keyword, vocabulary: str) -> bool:
    """키워드의 낱말이 모두 업체 낱말/기획안에 있는 말인지 본다(한 글자 낱말은 통과)."""
    if not vocabulary:
        return True
    for word in str(keyword or "").split():
        if len(word) < 2:
            continue
        if word not in vocabulary:
            return False
    return True


def clean_keywords(rows, lexicon, target_keywords=(), title_reader=None) -> int:
    """시트에 남은 잘못된 핵심 키워드를 다시 정한다.

    - `상속세세무사한테 맡겨도 1억 세금폭탄 부과됩니다` 처럼 문장 통째로 들어간 키워드는
      제목에서 다시 뽑아 `상속세 세무사` 처럼 고친다.
    - `상속세`, `재개발`, `세무조사` 처럼 낱말 하나짜리 키워드도 그 글의 제목을 읽어
      `상속세 수임료`, `재개발 입주권 세금` 처럼 더 자세한 키워드로 고친다(2026-12-10 지시).
      제목을 못 읽었거나 다시 뽑아도 한 낱말이면 그대로 둔다.
    - `target_keywords`(노션 기획안)를 먼저 맞춰 보므로 기획안에 있는 검색어로 정리된다.

    행을 읽자마자 고쳐야 글 목록과 기존 행의 키워드가 같은 말이 되어 지난 순위도 그대로 이어진다.
    """
    if not lexicon and not target_keywords and title_reader is None:
        return 0
    vocabulary = keyword_vocabulary(lexicon, target_keywords)
    fixed = 0
    for row in rows or ():
        keyword = str(getattr(row, "keyword", "") or "")
        if is_branding(keyword):
            continue
        # 한 낱말이거나 두 낱말짜리 짧은 말은 사람이 고른 키워드일 수 있어 건드리지 않는다.
        as_sentence = bool(keyword) and (is_sentence(keyword) or len(keyword.split()) > 2
                                        or len(keyword) > 20)
        single_word = bool(keyword) and " " not in keyword
        unknown = bool(keyword) and not known_words(keyword, vocabulary)
        if not keyword or not (as_sentence or single_word or unknown):
            continue
        source = keyword
        if title_reader is not None and (single_word or unknown):
            target = getattr(row, "target", None)
            if target is None and getattr(row, "url", ""):
                # 시트 행은 글 주소만 가지고 있어서 주소로 글을 찾는다.
                target = parse_target(row.url)
            title = title_reader(target) or ""
            if title:
                source = title
        new = derive_keyword(source, [], lexicon, target_keywords)
        if not new or new == keyword:
            continue
        if single_word and source == keyword:
            continue  # 제목을 못 읽었으면 낱말 하나짜리 그대로 둔다
        if single_word and " " not in new:
            continue  # 다시 뽑아도 한 낱말이면 건드리지 않는다
        if not known_words(new, vocabulary):
            continue  # 낱말 목록·기획안에 없는 말로 끝나면 그대로 둔다
        LOG.info("[키워드 정리] '%s' → '%s'%s", keyword, new,
                 " (제목에서)" if source != keyword else "")
        row.keyword = new
        fixed += 1
    return fixed


def merge_posts(preferred, extra) -> list:
    """같은 (키워드, 글) 은 한 번만 남긴다. 앞쪽 목록을 우선한다."""
    seen = set()
    result = []
    for post in list(preferred) + list(extra):
        key = (norm_keyword(post.keyword), post.target.key)
        if key in seen:
            continue
        seen.add(key)
        result.append(post)
    return result


def mixed_media(target, config: dict, speakers: dict, text: str = "", current: str = "") -> str:
    """`실명/익명 혼합` 채널 글의 매체 표기를 글자(스니펫/제목)로 정한다.

    이미 구분이 적혀 있으면 그대로 두고, 비어 있을 때만 화자를 보고 채운다.
    혼합 채널이 아니거나 글자를 읽지 못했으면 들어온 표기(current)를 그대로 돌려준다.
    """
    if not is_mixed(target, config):
        return current
    if normalize_class(str(current or "").split("/")[0].strip()):
        return current
    speaker = speaker_class(text, (speakers or {}).get("real") or (),
                            (speakers or {}).get("anon") or ())
    if not speaker:
        return current
    return media_label(target, config, auto=speaker)


def cafe_media(target, config: dict, speakers: dict, snippet: str = "", current: str = "",
               reader=None) -> str:
    """`실명/익명 혼합` 카페 글의 매체 표기를 정한다. 못 정하면 빈 문자열.

    - 공개 카페 글은 본문(+본문 이미지 OCR) 전체를 읽어 정한다. 글이 200 으로 오면
      실명 화자가 없을 때 `익명` 이다(검색 스니펫만 보고 단정하지 않는다).
    - 비공개(401 등)라 본문을 읽지 못했으면 검색 스니펫에 화자가 **명시된 경우에만**
      정한다. 화자가 안 보이면 빈 문자열을 돌려 기본 표기(`카페 / 죽본맘`)를 지킨다.

    이미 구분이 붙은 행, 혼합 채널이 아닌 행도 빈 문자열(현재 표기 유지)이다.
    """
    if not is_mixed(target, config):
        return ""
    if normalize_class(str(current or "").split("/")[0].strip()):
        return ""
    real = (speakers or {}).get("real") or ()
    anon = (speakers or {}).get("anon") or ()
    read = reader or cafe.read_text
    result = read(target.owner, target.post, real=real, anon=anon) or {}
    if result.get("ok"):
        text = result.get("text") or ""
        speaker = speaker_class(text, real, anon)
        if not speaker:
            return ""
        LOG.info("[카페 본문] %s/%s → %s(%s%s)", target.owner, target.post, speaker,
                 "화자: " + found_speaker(text, real if speaker == REAL else anon)
                 if found_speaker(text, real if speaker == REAL else anon) else "화자 없음",
                 ", OCR" if result.get("ocr") else "")
        return media_label(target, config, auto=speaker)
    if found_speaker(snippet, real):
        LOG.info("[카페 비공개] %s/%s → 실명(스니펫 화자: %s)",
                 target.owner, target.post, found_speaker(snippet, real))
        return media_label(target, config, auto=REAL)
    if found_speaker(snippet, anon):
        LOG.info("[카페 비공개] %s/%s → 익명(스니펫 화자: %s)",
                 target.owner, target.post, found_speaker(snippet, anon))
        return media_label(target, config, auto=ANON)
    return ""


def row_media(target, config: dict, speakers: dict, snippet: str = "", current: str = "",
              reader=None) -> str:
    """행 하나의 매체 표기를 정한다(카페는 본문/OCR, 블로그는 스니펫). 정하지 못하면 현재 표기."""
    if target is None:
        return current
    if getattr(target, "kind", "") == "cafe":
        return cafe_media(target, config, speakers, snippet, current, reader=reader) or current
    return mixed_media(target, config, speakers, snippet, current) or current


def fill_cafe_speakers(rows, config: dict, speakers: dict, reader=None) -> int:
    """아직 `실명`/`익명`이 없는 혼합 카페 행을 글 본문(+OCR)으로 판별한다.

    오늘 검색 결과에 없어(미노출) 순위를 못 찾은 행도 공개 카페 글이면 본문을 읽을 수 있으므로
    실행에서 한 번 판별해 둔다. 같은 글은 `cafe` 모듈 캐시로 한 번만 부른다.
    """
    filled = 0
    for row in rows or []:
        target = row.target
        if target is None or getattr(target, "kind", "") != "cafe":
            continue
        if not is_mixed(target, config):
            continue
        if normalize_class(str(row.media or "").split("/")[0].strip()):
            continue
        label = cafe_media(target, config, speakers, "", row.media, reader=reader)
        if label:
            row.media = label
            filled += 1
    if filled:
        LOG.info("카페 본문으로 실명/익명 %d건을 판별했습니다.", filled)
    return filled


def cafe_business_keywords(channel_info: dict) -> list:
    """카페 글 제목을 업체 글로 볼 때 쓰는 업체 키워드(핵심 키워드·브랜드·화자)."""
    words = []
    sources = [channel_info.get("core_keywords") or (), channel_info.get("brands") or ()]
    speakers = channel_info.get("speakers") or {}
    sources.extend([speakers.get("real") or (), speakers.get("anon") or ()])
    for group in sources:
        if isinstance(group, str):
            group = [group]
        for word in group:
            text = str(word or "").strip()
            if text and text not in words:
                words.append(text)
    return words


def add_new_posts(posts, dates, channel_info, effective, args, extra_known=(),
                  cafe_boards=(), lexicon=(), lookback_days: int = 0,
                  target_keywords=()) -> list:
    """채널의 새 글 중 우리 글로 판별된 것을 찾아 글 목록에 더한다.

    `extra_known` 에는 `수집 이력`에 남은 글 키를 넘긴다. 사용자가 시트에서 지운 행이라도
    이력에 남아 있으면 새 글로 다시 넣지 않는다.
    """
    if args.skip_collect or getattr(args, "seed_history", False):
        return []
    limit = getattr(args, "max_new_posts", None)
    if limit is None:
        limit = channel_info.get("max_new_posts")
    if limit is None:
        limit = DEFAULT_MAX_NEW_POSTS
    else:
        limit = int(limit)
    if limit <= 0:
        return []
    known = {post.target.key for post in posts}
    known.update(extra_known or ())
    keywords = []
    for post in posts:
        if post.keyword and post.keyword not in keywords:
            keywords.append(post.keyword)
    channels = channel_info.get("channels") or []
    if not channels:
        return []
    found = discover_posts(
        channels, known, dates, keywords, effective,
        brands=channel_info.get("brands") or (),
        other_brands=channel_info.get("other_brands") or (),
        no_speaker=channel_info.get("no_speaker", False),
        core_keywords=channel_info.get("core_keywords") or (),
        speakers=channel_info.get("speakers") or {},
        max_new=limit, lexicon=lexicon, lookback_days=lookback_days,
        target_keywords=target_keywords)
    # 제휴 카페 게시판(ArticleListV2)은 블로그 목록 API 가 없는 카페 글을 직접 모은다.
    # 제목이 업체 글인지 볼 때는 시트 기존 키워드에 더해 핵심 키워드·브랜드·화자를 함께 쓴다.
    # 카페 게시판은 블로그에서 찾은 글 수와 상관없이 `limit` 만큼 따로 담는다. 블로그 글이
    # 예산을 다 쓰면 제휴 게시판 글이 밀려 회차 안의 글이 한 실행에서 다 들어가지 못했다.
    if cafe_boards:
        cafe_title_keywords = cafe_business_keywords(channel_info)
        cafe_found = discover_cafe_posts(
            cafe_boards, known | {post.target.key for post in found},
            dates, keywords, effective, max_new=limit,
            title_keywords=cafe_title_keywords, lexicon=lexicon,
            lookback_days=lookback_days, target_keywords=target_keywords)
        found.extend(cafe_found)
    if found:
        LOG.info("새 글 %d건을 찾아 순위 표에 넣습니다: %s", len(found),
                 "; ".join(f"{post.target.owner}/{post.target.post}" for post in found[:8]))
    return found


def error_value(rows, indexes, day, *, keep_existing=True) -> tuple:
    """차단·읽기 실패한 키워드 묶음에 `오류`를 적는다.

    오늘 칸에 이미 값(순위·미노출)이 있으면 지우지 않고 그대로 둔다. 나중에 다시 돌렸을 때
    차단이 겹쳤다고 이미 받아 둔 순위를 잃지 않게 한다(2026-12-10 송하림 재실행에서 차단으로
    값이 덮어써질 뻔한 것을 막음).
    돌려주는 값: (오류로 적은 행 수, 지키던 값을 남긴 행 수)
    """
    marked = kept = 0
    for idx in indexes:
        current = str(rows[idx].ranks.get(day) or "")
        if keep_existing and current and current != "오류":
            kept += 1
            continue
        rows[idx].ranks[day] = "오류"
        marked += 1
    return marked, kept


def write_table(sheets: SheetClient, sheet_id: str, tab_title: str, dates: list, rows: list,
                **kwargs) -> None:
    """순위 표를 쓴다.

    회차 탭을 새로 만든 직후처럼 그리드 아이디가 어긋나면(No grid with id),
    탭 정보를 다시 읽어 한 번만 다시 쓴다. 1월처럼 새 탭을 만드는 실행을 지킨다.
    """
    meta = sheets.metadata(sheet_id)
    tab = find_tab(meta, tab_title)
    if tab is None:
        raise SheetsError(f"'{tab_title}' 탭을 찾지 못했습니다.")
    try:
        write_rows(sheets, sheet_id, tab["sheet_id"], dates, rows, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 그리드 아이디 불일치만 다시 시도한다
        if "No grid with id" not in str(exc):
            raise
        LOG.warning("탭 '%s' 그리드 아이디가 어긋나 다시 읽고 씁니다: %s", tab_title, exc)
        sheets.clear_cache()
        fresh = find_tab(sheets.metadata(sheet_id), tab_title) or tab
        write_rows(sheets, sheet_id, fresh["sheet_id"], dates, rows, **kwargs)


def record_plan_results(plan, keyword, rows, indexes, findings, effective, speakers, day, summary,
                        cycle_start=None, keep_existing=False):
    """검색 카드에서 실제 확인한 글 번호에만 순위를 쓰고 누락된 우리 글을 붙인다."""
    def key_of(target):
        return (plan_post_key(target, plan.channels) or target.key) if target and target.post else None

    best = {}
    for finding in findings.values():
        key = key_of(finding.target)
        if key and (key not in best or finding.rank < best[key].rank):
            best[key] = finding

    existing = set()
    for idx in indexes:
        row = rows[idx]
        key = key_of(row.target)
        finding = best.get(key)
        if key:
            existing.add(key)
        if keep_existing and not missing(row.ranks.get(day)):
            summary["kept"] += 1
            continue
        if finding is None:
            row.ranks[day] = "미노출"
            continue
        row.ranks[day] = rank_label(finding.rank)
        row.media = row_media(row.target, effective, speakers, finding.text, row.media) or row.media
        if row.channel is None or row.date is None:
            verified_date = (finding.post.date if finding.post else None) or finding_publish_date(
                row.target, plan.channels)
            if verified_date:
                row.date = verified_date
            else:
                LOG.warning("[기획안 검증] 기존 글의 원문 발행일 재확인 실패: %s", row.url)
        LOG.info("[기획안 검증] 검색어=%s / %s / %s / %s",
                 keyword, row.ranks[day], row.url, "발행 타겟" if row.channel else "교차 노출")
        summary["ranked"] += 1

    added = 0
    for key, finding in best.items():
        if key in existing:
            continue
        post = finding.post
        target = post.target if post else finding.target
        when = (post.date if post else None) or finding_publish_date(target, plan.channels)
        if when is None:
            LOG.warning("[기획안 검증] 검색어=%s / %s위 / %s 발행일 미확인: 새 행 보류",
                        keyword, finding.rank, target.url)
            continue
        if cycle_start is not None and when < cycle_start:
            # 지난 회차 글(예: 8월 글)이 검색에 보여도 이번 달 표에는 넣지 않는다.
            LOG.info("[기획안 검증] 검색어=%s / %s / 회차 전 글(%s)이라 제외",
                     keyword, target.url, when.isoformat())
            continue
        media = row_media(target, effective, speakers, finding.text, post.media if post else "")
        if not media:
            media = media_label(target, effective)
        row = Row(keyword, when, media, target.url, {day: rank_label(finding.rank)},
                  target=target, detected=True)
        insert_after_group(rows, keyword, row)
        added += 1
        summary["added"] += 1
        summary["ranked"] += 1
        LOG.info("[기획안 검증] 검색어=%s / %s / %s / 교차 노출 새 행",
                 keyword, row.ranks[day], row.url)
    return added


def finish_plan_rows(plan, rows, checked, day, *, full_run, keep_current_ranks=False,
                     cycle_start=None):
    """기획안 키워드의 직접 발행, 확인된 교차 노출 또는 과거 순위 기록이 있는 행만 남긴다.

    기획안에 없는 검색어는 지난 순위 기록이 있어도 정리한다(2026-12-11 지시: 기획안 키워드만 추적).
    회차 시작 전 글의 교차 노출 행은 지운다(8월 글이 12월 표에 들어오던 문제).
    브랜딩 칼럼은 기획안이 지정한 글만 남기고 순위 칸을 비워 표 맨 아래로 보낸다.
    """
    order = {norm_keyword(entry["keyword"]): index for index, entry in enumerate(plan.keywords)}
    branding = plan.branding_keys()
    kept = []
    for row in rows:
        key = norm_keyword(row.keyword)
        if key in branding or is_branding(row.keyword):
            if row.channel is None and key in branding:
                LOG.info("[기획안 정리] 브랜딩 칼럼 지정 글 아님=%s / %s", row.keyword, row.url)
                continue
            row.ranks = {}
            kept.append(row)
            continue
        if (cycle_start is not None and row.channel is None and row.date is not None
                and row.date < cycle_start):
            LOG.info("[기획안 정리] 검색어=%s / 회차 전 글(%s) / %s", row.keyword,
                     row.date.isoformat(), row.url)
            continue
        historical = any(d != day and re.fullmatch(r"\d+\s*위", str(value).strip())
                         for d, value in row.ranks.items())
        if full_run and key not in order:
            LOG.info("[기획안 정리] 기획안에 없는 검색어=%s / %s", row.keyword, row.url)
            continue
        confirmed = (key in checked or keep_current_ranks) and re.fullmatch(
            r"\d+\s*위", str(row.ranks.get(day, "")).strip())
        if ((full_run or key in checked) and row.channel is None and not historical and not confirmed
                and (row.target_checked or row.target is None or row.ranks.get(day) == "미노출")):
            LOG.info("[기획안 정리] 검색어=%s / 직접 타겟 아님, 확인된 노출 없음 / %s", row.keyword, row.url)
            continue
        kept.append(row)
    return sorted(kept, key=lambda row: (norm_keyword(row.keyword) in branding,
                                         order.get(norm_keyword(row.keyword), len(order))))


def run_client(client: dict, config: dict, day: date, sheets: SheetClient, args) -> dict:
    name = client["name"]
    sheet_id = client["sheet_id"]
    renewal = int(client["renewal_day"])
    start = cycle_start(day, renewal)
    end = cycle_end(start, renewal)
    dates = cycle_dates(start, end)
    title = tab_title(day, renewal)
    lexicon = client.get("keyword_lexicon") or []
    lookback = int(client.get("post_lookback_days") or 0)

    LOG.info("=" * 70)
    LOG.info("[%s] 시트 %s / 회차 %s ~ %s / 탭 '%s'",
             name, sheet_id, start.isoformat(), end.isoformat(), title)

    retry_mode = bool(getattr(args, "retry_mode", False))
    progress_dir = getattr(args, "progress_dir", None)
    progress = load_progress(progress_dir, client["key"], day)
    if retry_mode and progress and progress.get("complete"):
        LOG.info("[%s] %s 순위 수집이 이미 끝났습니다. 다시 검색하지 않습니다.", name, day.isoformat())
        return idle_summary(name, sheet_id, "already_done")
    if retry_mode and not args.skip_collect:
        # 막힌 IP로 시트를 고치지 않도록, 시트를 읽기 전에 검색 한 번으로 차단 여부만 본다.
        if not probe_search(name):
            return idle_summary(name, sheet_id, "blocked_probe")
        time.sleep(random.uniform(args.delay_min, args.delay_max))

    # 기획안이 없을 때 이전 회차의 순위가 새 탭에 복제되는 것을 막는다.
    published_only = getattr(args, "published_only", False)
    only_errors = getattr(args, "only_errors", False)
    incremental = only_errors and published_only
    replay = getattr(args, "replay_only", False)
    live_today = getattr(args, "live_today", False)
    plan = None
    plan_setting = client.get("keyword_plan") or {}
    if plan_setting:
        cycle_label = f"{start.year}-{start.month:02d}"
        plan = load_plan(plan_setting["path"], client_key=client["key"], cycle=cycle_label)
        LOG.info("[%s] 기획안 %s, 키워드 %d개", name, cycle_label, len(plan.keywords))
    store = (ObservationStore(progress_dir, day, client["key"], plan is not None)
             if progress_dir and only_errors else None)
    if replay and store is None:
        raise ValueError("--replay-only requires --progress-dir and --only-errors")
    if live_today and not replay and day != datetime.now(KST).date():
        raise SheetsError("KST 기준일이 달라 실시간 검색을 중지했습니다.")
    if replay and not find_tab(sheets.metadata(sheet_id), title):
        raise SheetsError("복구할 회차 탭이 없습니다.")
    ensured = ensure_cycle_tab(sheets, sheet_id, title, dates, dry_run=args.dry_run)
    tab = ensured["tab"]
    tab_title_actual = tab["title"]
    # 기존 탭을 그대로 쓰면 옛 머리글·파란 배경·잘못된 조건부 서식이 남는다.
    # 순위를 읽기 전에 온결치과(`26년 12월`)와 같은 디자인으로 맞춰 둔다.
    design = {}
    if not incremental or ensured["created"]:
        design = normalize_cycle_tab(sheets, sheet_id, tab_title_actual, day, dates,
                                     dry_run=args.dry_run)

    values = sheets.values(sheet_id, f"'{tab_title_actual}'!A1:ZZ1000")
    table = find_table(values, day)
    if table is None:
        raise SheetsError(f"'{tab_title_actual}' 탭에서 순위 표 머리글을 찾지 못했습니다.")
    header_row = table["header_row"]
    today_col = next((col for col, value in table["dates"] if value == day), None)

    links = sheets.hyperlinks(sheet_id, f"'{tab_title_actual}'!C{header_row + 1}:C1000")
    existing_all = parse_table_rows(values, table, day, links)
    target_keywords = client.get("target_keywords") or []
    # 낱말 하나짜리 키워드는 그 글의 제목을 읽어 더 자세한 키워드로 정리한다(테스트에서는 끈다).
    cafe_board_by_owner = {str(board.get("owner") or "").lower(): board
                           for board in client.get("cafe_boards") or []
                           if isinstance(board, dict)}

    def read_post_title(target):
        """글 제목. 제휴 게시판 글은 목록 API 에서, 나머지는 글 화면에서 읽는다."""
        if target is not None and getattr(target, "kind", "") == "cafe":
            board = cafe_board_by_owner.get(str(target.owner).lower())
            if board:
                titles = cached_board_titles(board.get("club_id"), board.get("menu_id"))
                if titles.get(str(target.post)):
                    return titles[str(target.post)]
        return cached_title(target)

    title_reader = None if getattr(args, "no_titles", False) else read_post_title
    if plan is None and not incremental:
        clean_keywords(existing_all, lexicon, target_keywords=target_keywords, title_reader=title_reader)
    existing = [] if ensured["created"] else existing_all
    blank_rows = len(existing_all)

    block = find_channel_block(values, header_row)
    declared_channels = (block["channels"] if block else None) or client.get("channels") or []
    master_channels = load_master(sheets, config, args)
    if incremental and not master_channels and not getattr(args, "no_master", False):
        raise SheetsError("마스터 채널을 읽지 못해 순위 기록을 보류합니다.")
    if published_only:
        foreign = {(channel.kind, channel.owner) for channel in master_channels
                   if channel.client and channel.client != client["key"] and not channel.is_shared}
        existing = [row for row in existing if parse_target(row.url).key[:2] not in foreign]
    if master_channels:
        channel_info = master_channel_config(master_channels, client, config)
        LOG.info("[%s] 마스터 시트 기준 채널 %d개(전용 %d / 공용 %d), 우리 화자 %d개, 다른 업체 화자 %d개%s",
                 name, len(channel_info["blog_ids"]) + len(channel_info["cafe_ids"])
                 + len(channel_info["shared_blog_ids"]) + len(channel_info["shared_cafe_ids"]),
                 len(channel_info["blog_ids"]) + len(channel_info["cafe_ids"]),
                 len(channel_info["shared_blog_ids"]) + len(channel_info["shared_cafe_ids"]),
                 len(channel_info["brands"]), len(channel_info["other_brands"]),
                 " (화자 없음 인식)" if channel_info["no_speaker"] else "")
    else:
        channel_info = channel_config(declared_channels, config)
        channel_info["channels"] = channels_from_declared(declared_channels)
    effective = channel_info["config"]
    # 업체별 새 글 수 상한(clients.json `max_new_posts`). 없으면 기본값을 쓴다.
    channel_info["max_new_posts"] = client.get("max_new_posts")
    channel_info["target_keywords"] = target_keywords
    new_post_limit = getattr(args, "max_new_posts", None) \
        or client.get("max_new_posts") or DEFAULT_MAX_NEW_POSTS
    LOG.info("[%s] 한 실행에 새로 넣을 글 수 상한: %s", name, new_post_limit)
    if lookback:
        LOG.info("[%s] 회차 시작일 %d일 전에 올린 글까지 발행 글에 넣습니다.", name, lookback)
    cafe_boards = list(client.get("cafe_boards") or [])
    if plan is not None:
        # 기획안에 적힌 제휴 카페 게시판도 계약 구분으로 고정한다.
        for board in plan.cafe_boards():
            if not any(str(item.get("owner") or "").lower() == str(board.get("owner")).lower()
                       and str(item.get("menu_id") or "") == str(board.get("menu_id"))
                       for item in cafe_boards if isinstance(item, dict)):
                cafe_boards.append(dict(board, media=next(
                    (channel.media for channel in plan.channels
                     if channel.kind == "cafe"
                     and channel.channel_id.lower() == str(board.get("owner")).lower()), "")))
    if cafe_boards:
        # 제휴 카페 게시판은 계약 구분(실명/익명)이 고정이다(2026-12-10 확정).
        apply_cafe_contract(effective, cafe_boards)
        LOG.info("[%s] 제휴 카페 게시판 %d개: %s", name, len(cafe_boards),
                 ", ".join(f"{b.get('owner')}={b.get('media')}" for b in cafe_boards
                           if isinstance(b, dict)))
    channel_info["speakers"] = speaker_phrases(client)
    if not channel_info["speakers"]["real"] and (effective.get("mixed_blog_ids")
                                                   or effective.get("mixed_cafe_ids")):
        LOG.warning("[%s] 실명 화자 키워드가 없어 혼합 채널 글을 모두 익명으로 적습니다.", name)
    if not master_channels and declared_channels:
        LOG.info("[%s] 채널 목록 %d개(블로그 %d / 카페 %d), 브랜드 문구 %d개",
                 name, len(declared_channels), len(channel_info["blog_ids"]),
                 len(channel_info["cafe_ids"]), len(channel_info["brands"]))

    posts = []
    new_posts = []
    cafe_filled = 0
    deleted = set()
    if replay:
        # 과거 복구에 현재 발행 목록과 새로 발견한 글을 섞지 않는다.
        rows = [Row(r.keyword, r.date, r.media, r.url, dict(r.ranks), target=parse_target(r.url))
                for r in existing if r.url and r.date and r.date <= day]
        pool = {}
    elif plan is not None:
        # 순위와 무관하게 실제 발행이 확인된 키워드와 매체만 먼저 구성한다.
        pool = plan_pool(plan, dates, channel_info, effective, client, lookback_days=lookback)
        rows = build_plan_rows(plan, existing, effective, posts=pool, title_lookup=title_reader,
                               cycle_start=dates[0] - timedelta(days=lookback),
                               refresh_blog_dates=True)
    else:
        archive_values = read_archive_values(sheets, sheet_id)
        archive_posts = read_archive_posts(archive_values, day, config=effective)
        rank_posts = posts_from_rows(existing if published_only else existing_all, effective)
        posts = merge_posts(archive_posts, rank_posts)
        if archive_posts or rank_posts:
            LOG.info("[%s] 발행 글 %d건(발행 시트 %d건, 회차 탭 %d건)", name, len(posts),
                     len(archive_posts), len(rank_posts))

        # 수집 이력: 한 번이라도 시트에 들어갔던 글. 사용자가 지운 행은 여기 남아 다시 들어오지 않는다.
        master_id = (config.get("master") or {}).get("sheet_id") or MASTER_SHEET_ID
        remembered = set()
        if getattr(args, "no_master", False):
            history = {}
        else:
            history = read_history(sheets, master_id)
            remembered = seen_keys(history, client["key"])
        deleted = remembered - {post.target.key for post in posts}
        if deleted:
            LOG.info("[%s] 예전에 지운 행 %d건은 다시 넣지 않습니다.", name, len(deleted))

        rows = build_rows(posts, existing, dates, config=effective, lookback_days=lookback)
        new_posts = add_new_posts(posts, dates, channel_info, effective, args,
                                  extra_known=remembered,
                                  cafe_boards=cafe_boards, lexicon=lexicon,
                                  lookback_days=lookback, target_keywords=target_keywords)
        if new_posts:
            posts = merge_posts(posts, new_posts)
            rows = build_rows(posts, existing, dates, config=effective, lookback_days=lookback)
        # 카페 혼합 행은 순위 조회 전에 본문(+OCR)으로 실명/익명을 먼저 정한다.
        cafe_filled = fill_cafe_speakers(rows, effective, channel_info.get("speakers") or {})
        pool = {post.target.key: post for post in posts}
    if published_only:
        rows = [r for r in rows if r.target and r.target.post and r.date and r.date <= day]
    branding = plan.branding_keys() if plan else set()
    if plan:
        branding.update(alias for alias, canonical in plan.aliases().items()
                        if is_branding(canonical))
    branding.update(norm_keyword(r.keyword) for r in rows if is_branding(r.keyword))
    for row in rows:
        if norm_keyword(row.keyword) in branding:
            row.ranks.clear()
    master_id = (config.get("master") or {}).get("sheet_id") or MASTER_SHEET_ID
    summary = {"client": name, "sheet_id": sheet_id, "tab": tab_title_actual,
               "cycle": f"{start.isoformat()}~{end.isoformat()}", "created": ensured["created"],
               "header_row": header_row, "rows": len(rows), "added": 0,
               "detected": len(new_posts), "cafe_filled": cafe_filled,
               "plan": bool(plan), "plan_keywords": len(plan.keywords) if plan else 0,
               "plan_channels": len(plan.channels) if plan else 0,
               "design": {"deleted_rows": design.get("deleted_rows", 0),
                          "rules": design.get("rules_deleted", 0),
                          "applied": design.get("applied", False)},
               "ranked": 0, "미노출": 0, "오류": 0, "kept": 0, "errors": []}
    start_row = header_row + 1
    write_common = dict(blank_rows=blank_rows, dry_run=args.dry_run,
                        start_row=start_row, last_col=table["last_col"])
    remember_history = not replay and (not args.skip_collect
                        or bool(getattr(args, "seed_history", False))) and not getattr(
                            args, "no_master", False)

    def remember(rows_written):
        """시트에 남은 글 URL 을 마스터 `수집 이력` 에 기록한다(지운 행 재추가 방지).

        `--dry-run` 과 `--skip-collect` 에서는 이력을 쓰지 않는다.
        """
        if args.dry_run or not remember_history or not rows_written:
            return
        try:
            record_history(sheets, master_id, client["key"], history_urls(rows_written), day)
        except Exception as exc:  # noqa: BLE001 - 이력이 없어도 트래커는 돌아야 한다
            LOG.warning("[%s] 수집 이력을 남기지 못했습니다: %s", name, exc)

    def persist(current):
        if incremental:
            write_incremental(sheets, sheet_id, tab, day, values, links, current,
                              plan.aliases() if plan and not replay else {}, args.dry_run)
        else:
            write_table(sheets, sheet_id, tab_title_actual, dates, current, **write_common)
        remember(current)

    if not rows and plan is None:
        LOG.info("[%s] 이번 회차에 옮길 글이 없습니다. 시트만 정리하고 끝냅니다.", name)
        if incremental and today_col is not None:
            persist([])
        elif not incremental:
            write_table(sheets, sheet_id, tab_title_actual, dates, [], **write_common)
        summary["complete"] = True
        return summary

    if today_col is None:
        LOG.error("[%s] '%s' 탭에 오늘(%s) 날짜 열이 없습니다. 순위는 적지 않고 글 목록만 정리합니다.",
                  name, tab_title_actual, day.isoformat())
        summary["errors"].append(f"오늘 날짜 열 없음({day.isoformat()})")
        summary["rows"] = len(rows)
        summary["error"] = summary["errors"][-1]
        if not incremental:
            persist(rows)
        return summary

    if args.skip_collect or getattr(args, "seed_history", False):
        LOG.info("[%s] 수집 생략(%s). 글 목록만 정리합니다.", name,
                 "--skip-collect" if args.skip_collect else "--seed-history")
        if plan is not None and args.skip_collect and not getattr(args, "seed_history", False):
            summary["rank_status"] = "skipped"
            if pool or not existing:
                rows = finish_plan_rows(plan, rows, set(), day, full_run=True, keep_current_ranks=True,
                                        cycle_start=dates[0] - timedelta(days=lookback))
            else:
                # 원문 목록을 확보하지 못했을 때 기존 발행 타겟을 지우지 않는다.
                summary["error"] = "원문 글 목록 미확인: 기존 시트 유지"
                return summary
            summary["오류"] = sum(row.ranks.get(day) == "오류" for row in rows)
        summary["rows"] = len(rows)
        persist(rows)
        return summary

    # 검색 결과 판별에 쓸 글 풀: 이번 회차 밖의 글도 포함한다(기획안 모드는 채널 글 목록).
    group_keys = OrderedDict()
    if plan is not None and not published_only:
        # 발행 타겟 행이 없는 기획안 검색어도 실제 교차 노출을 확인한다. 브랜딩 칼럼은 검색하지 않는다.
        for entry in plan.keywords:
            keyword = entry["keyword"]
            if norm_keyword(keyword) in branding:
                continue
            group_keys.setdefault(norm_keyword(keyword), keyword)
    else:
        for row in rows:
            if norm_keyword(row.keyword) in branding:
                continue
            group_keys.setdefault(norm_keyword(row.keyword), row.keyword)
    checked_plan = set()
    group_items = list(group_keys.items())
    # `--only-errors`: 오늘 칸이 비었거나 `오류`인 키워드 묶음만 다시 조회한다.
    # 차단으로 못 받은 칸을 채울 때 검색 요청을 크게 줄여 차단을 다시 사지 않는다.
    if getattr(args, "only_errors", False):
        wanted = []
        previously = set((progress or {}).get("checked") or ())
        for norm, keyword in group_items:
            cells = [str(row.ranks.get(day) or "") for row in rows
                     if norm_keyword(row.keyword) == norm]
            # 행이 없는 기획안 검색어는 오늘 이미 검색을 마쳤으면 다시 보지 않는다.
            unchecked = plan is not None and not cells and norm not in previously
            if unchecked or any(cell in ("", "오류") for cell in cells):
                wanted.append((norm, keyword))
            else:
                checked_plan.add(norm)
        LOG.info("[%s] 오류·빈칸 키워드 %d개만 다시 조회합니다(전체 %d개).",
                 name, len(wanted), len(group_items))
        group_items = wanted
        if not group_items:
            LOG.info("[%s] 채울 오류 칸이 없어 조회 없이 글 목록만 정리합니다.", name)
    if args.limit:
        group_items = group_items[:args.limit]

    blocked_streak = 0
    # 재시도 모드는 한 번 막히면 바로 멈추고 다음 실행(새 IP)에 넘긴다.
    # collector는 최초 요청과 60/90초 재시도가 모두 차단되면 BlockedError를 보낸다.
    block_limit = 1 if retry_mode or incremental else MAX_CONSECUTIVE_BLOCKS
    # 오늘 이미 받아 둔 값은 차단이 겹쳐도 지우지 않는다.
    keep_today = plan is None or bool(getattr(args, "only_errors", False))
    for order, (norm, keyword) in enumerate(group_items):
        indexes = [idx for idx, row in enumerate(rows) if norm_keyword(row.keyword) == norm]
        ours = {}
        for idx in indexes:
            target = rows[idx].target
            if target is not None and target.kind in ("blog", "cafe"):
                ours.setdefault(target.key, idx)
        for idx in indexes:
            rows[idx].ranks.setdefault(day, "")
        started = time.monotonic()
        entries = store.read(keyword) if store else None
        if replay and not entries:
            LOG.warning("[%s] %s 당일 실측 카드 없음, 보류", name, keyword)
            continue
        queried = entries is None
        if queried and live_today and datetime.now(KST).date() != day:
            summary["error"] = "기준일 종료로 중단"
            break
        try:
            if queried:
                entries = fetch_entries(keyword, strict=True) if plan is not None else fetch_entries(keyword)
                when = datetime.now(KST)
                if live_today and when.date() != day:
                    summary["error"] = "자정 이후 응답 제외"
                    break
                if store and not args.dry_run:
                    store.save(keyword, entries, when)
            if replay:
                # 등록된 발행 URL과 정확히 일치하는 첫 카드만 사용한다.
                def identity(target):
                    return (plan_post_key(target, plan.channels) if plan else None) or target.key
                ranks = {}
                for target, _, rank in entries:
                    ranks.setdefault(identity(target), rank)
                for idx in indexes:
                    row = rows[idx]
                    if missing(row.ranks.get(day)):
                        row.ranks[day] = rank_label(ranks.get(identity(row.target)))
                checked_plan.add(norm)
                continue
            match_pool = pool
            if plan is not None:
                # 기존 링크가 있어도 아래 실제 카드에 등장한 경우에만 순위를 인정한다.
                match_pool = dict(pool)
                for idx in indexes:
                    row = rows[idx]
                    if plan_post_key(row.target, plan.channels):
                        # 시트의 월/일은 연도가 잘릴 수 있으므로 기존 링크만 신뢰한다.
                        match_pool.setdefault(row.target.key, Post(None, row.keyword, row.target, row.media, 0))
            findings = detect_findings(
                entries, match_pool, channel_info["blog_ids"], channel_info["cafe_ids"],
                channel_info["brands"],
                shared_blog_ids=channel_info["shared_blog_ids"],
                shared_cafe_ids=channel_info["shared_cafe_ids"],
                other_brands=channel_info["other_brands"],
                no_speaker=channel_info["no_speaker"],
                core_keywords=channel_info["core_keywords"])
            # 1) 이 키워드 묶음의 행마다 오늘 순위를 적는다.
            ours_indexes = set(ours.values())
            speakers = channel_info.get("speakers") or {}
            added_here = 0
            if plan is not None:
                added_here = record_plan_results(plan, keyword, rows, indexes, findings,
                                                 effective, speakers, day, summary,
                                                 keep_existing=only_errors,
                                                 cycle_start=dates[0] - timedelta(days=lookback))
                checked_plan.add(norm)
            else:
                for idx in indexes:
                    target = rows[idx].target
                    if only_errors and not missing(rows[idx].ranks.get(day)):
                        summary["kept"] += 1
                        continue
                    finding = findings.get(target.key) if target is not None else None
                    if finding is not None:
                        rows[idx].ranks[day] = rank_label(finding.rank)
                        rows[idx].media = row_media(target, effective, speakers,
                                                    finding.text, rows[idx].media)
                        summary["ranked"] += 1
                    elif idx in ours_indexes or (published_only and target and target.post):
                        rows[idx].ranks[day] = "미노출"
                        summary["미노출"] += 1
                # 2) 이 묶음에 행이 없는 우리 글은 그 키워드 아래에 행으로 추가한다.
                unclaimed = [idx for idx in indexes if idx not in ours_indexes
                             and (not only_errors or missing(rows[idx].ranks.get(day)))]
                for key, finding in findings.items():
                    if key in ours:
                        continue
                    if key in deleted:
                        # 사용자가 시트에서 지운 행은 검색 결과에 다시 보여도 넣지 않는다.
                        LOG.info("[%s] %s → 지운 행이라 다시 넣지 않음: %s",
                                 name, keyword, finding.target.url)
                        continue
                    post = finding.post
                    media = post.media if post is not None else media_label(
                        finding.target, effective, auto=speaker_class(
                            finding.text, speakers.get("real") or (),
                            speakers.get("anon") or ()))
                    media = row_media(finding.target, effective, speakers, finding.text, media)
                    when = post.date if post is not None else (
                        finding_publish_date(finding.target, ()) if published_only else day)
                    if published_only and (not when or when > day or when < dates[0] - timedelta(days=lookback)):
                        LOG.info("발행일 미확인 또는 회차 밖 교차 글 보류: %s", finding.target.url)
                        continue
                    claimed = None
                    for idx in unclaimed:
                        if rows[idx].date == when and same_media(rows[idx].media, media, effective):
                            claimed = idx
                            break
                    if claimed is not None:
                        unclaimed.remove(claimed)
                        rows[claimed].target = finding.target
                        rows[claimed].url = finding.target.url
                        rows[claimed].ranks[day] = rank_label(finding.rank)
                        summary["ranked"] += 1
                        continue
                    new_row = Row(keyword, when, media, finding.target.url,
                                  {day: rank_label(finding.rank)},
                                  target=finding.target, detected=True)
                    insert_after_group(rows, keyword, new_row)
                    summary["added"] += 1
                    summary["ranked"] += 1
                    added_here += 1
                    pool.setdefault(key, Post(when, keyword, finding.target, media, 0))
                    LOG.info("[%s] %s → 다른 곳에서 찾은 우리 글 추가: %s (%s위, %s)",
                             name, keyword, media, finding.rank, finding.reason)
            checked_plan.add(norm)
            blocked_streak = 0
            LOG.info("[%s][%d/%d] %s -> 우리 글 %d건(새 행 %d건)",
                     name, order + 1, len(group_items), keyword, len(findings), added_here)
        except BlockedError as exc:
            blocked_streak += 1
            LOG.error("[%s][%d/%d] %s 차단/재시도 실패: %s", name, order + 1, len(group_items), keyword, exc)
            marked, kept = error_value(rows, indexes, day, keep_existing=keep_today)
            summary["오류"] += marked
            summary["kept"] += kept
            summary["errors"].append(f"{keyword}: 차단")
            if blocked_streak >= block_limit:
                summary["blocked"] = True
                LOG.error("[%s] 연속 %d회 차단으로 남은 키워드는 조회하지 않고 '오류'로 적습니다.",
                          name, blocked_streak)
                for rest_norm, _ in group_items[order + 1:]:
                    rest_indexes = [idx for idx, row in enumerate(rows)
                                    if norm_keyword(row.keyword) == rest_norm]
                    marked, kept = error_value(rows, rest_indexes, day, keep_existing=keep_today)
                    summary["오류"] += marked
                    summary["kept"] += kept
                summary["errors"].append(f"연속 차단으로 중단(남은 {len(group_items) - order - 1}건 오류)")
                break
        except Exception as exc:  # noqa: BLE001 - 키워드 단위로 남기고 계속
            blocked_streak = 0
            LOG.warning("[%s][%d/%d] %s 읽기 실패: %s", name, order + 1, len(group_items), keyword, exc)
            marked, kept = error_value(rows, indexes, day, keep_existing=keep_today)
            summary["오류"] += marked
            summary["kept"] += kept
            summary["errors"].append(f"{keyword}: {exc}")
        elapsed = time.monotonic() - started
        if queried and order + 1 < len(group_items):
            wait = max(0.0, random.uniform(args.delay_min, args.delay_max) - elapsed)
            time.sleep(wait)

    if plan is not None and not only_errors:
        rows = finish_plan_rows(plan, rows, checked_plan, day,
                                full_run=bool(pool) and not args.limit
                                and not getattr(args, "only_errors", False),
                                cycle_start=dates[0] - timedelta(days=lookback))
        summary["미노출"] = sum(row.ranks.get(day) == "미노출" for row in rows)
        summary["오류"] = sum(row.ranks.get(day) == "오류" for row in rows)
        if group_items and not checked_plan:
            summary["rank_status"] = "failed"
            summary["error"] = "검색 결과를 확인한 키워드가 없음(차단 또는 판독 실패)"

    # 새로 붙은 행까지 반영한 최종 행 수를 남긴다(텔레그램 요약이 실제보다 적게 적히던 문제).
    summary["rows"] = len(rows)
    persist(rows)
    active = [r for r in rows if norm_keyword(r.keyword) not in branding]
    summary["ranked"] = sum(bool(re.fullmatch(r"\d+\s*위", str(r.ranks.get(day, "")))) for r in active)
    summary["미노출"] = sum(r.ranks.get(day) == "미노출" for r in active)
    summary["오류"] = sum(r.ranks.get(day) == "오류" for r in active)
    summary["pending"] = sum(not r.ranks.get(day) for r in active)
    summary["excluded"] = len(rows) - len(active)
    done = set((progress or {}).get("checked") or ()) | checked_plan
    complete = (not summary.get("error") and not summary["errors"]
                and not summary["오류"] and not summary["pending"]
                and all(norm in done for norm in group_keys))
    summary["complete"] = complete
    if progress_dir and not args.dry_run and not replay:
        save_progress(progress_dir, client["key"], day, done, complete)
        summary["was_complete"] = bool(progress and progress.get("complete"))
        LOG.info("[%s] 오늘 검색 완료 키워드 %d/%d개%s", name, len(done & set(group_keys)),
                 len(group_keys), " (오늘 수집 완료)" if complete else "")
    LOG.info("[%s] 완료: 행 %d(새 행 %d) / 노출 %d / 미노출 %d / 오류 %d%s",
             name, len(rows), summary["added"], summary["ranked"], summary["미노출"], summary["오류"],
             f" (차단 전에 받은 값 유지 {summary['kept']}행)" if summary.get("kept") else "")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="8개 업체 통합 네이버 상위노출 트래커")
    parser.add_argument("--client", default="all", help="업체 키/이름/시트ID (기본: all)")
    parser.add_argument("--date", default=None, help="기준일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--limit", type=int, default=None, help="업체별 최대 키워드 수(시험용)")
    parser.add_argument("--delay-min", type=float, default=50.0)
    parser.add_argument("--delay-max", type=float, default=65.0)
    parser.add_argument("--backend", default="auto", choices=["auto", "google", "gog"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-collect", action="store_true", help="순위 조회 없이 글 목록만 정리")
    parser.add_argument("--force", action="store_true", help="오늘 이미 성공한 실행이 있어도 진행")
    parser.add_argument("--max-new-posts", type=int, default=None,
                        help="한 업체 실행에서 새로 찾아 넣을 최대 글 수"
                             f"(기본 {DEFAULT_MAX_NEW_POSTS}, clients.json 의 max_new_posts 로 업체별 지정)")
    parser.add_argument("--only-errors", action="store_true",
                        help="오늘 칸이 비었거나 오류인 키워드 묶음만 다시 조회(차단 복구용)")
    parser.add_argument("--published-only", action="store_true", help="발행 글이 있는 키워드만 조회")
    parser.add_argument("--live-today", action="store_true", help="KST 자정 이후 실시간 검색 중단")
    parser.add_argument("--replay-only", action="store_true",
                        help="실시간 검색 없이 당일에 저장한 검색 카드로만 복구")
    parser.add_argument("--all-keywords", action="store_true",
                        help="날짜를 지정한 실행에서도 모든 키워드를 다시 조회한다"
                             "(지정하지 않으면 비었거나 오류인 칸만 조회)")
    parser.add_argument("--no-master", action="store_true",
                        help="마스터 시트를 읽지 않고 시트 상단 채널 목록만 쓴다")
    parser.add_argument("--seed-history", action="store_true",
                        help="순위 조회 없이 지금 시트에 있는 글을 마스터 `수집 이력`에 기록만 한다")
    parser.add_argument("--workflow", default="unified-rank-tracker.yml")
    parser.add_argument("--summary-out", default=None)
    parser.add_argument("--no-notify", action="store_true",
                        help="완료 알림(텔레그램)을 보내지 않는다")
    parser.add_argument("--retry-mode", action="store_true",
                        help="차단 복구 재시도: 확인 검색이 막히면 시트를 건드리지 않고 끝내고, "
                             "검색 중 한 번 막히면 멈춘다(다음 실행의 새 IP로 이어서)")
    parser.add_argument("--progress-dir", default=None,
                        help="그날 검색을 마친 키워드 기록을 둘 폴더(재시도 실행이 이어받는다)")
    parser.add_argument("--notify-chat", default=None,
                        help="완료 알림을 받을 텔레그램 대화 ID(기본: 개인 Chat ID)")
    args = parser.parse_args(argv)
    if args.replay_only and (not args.progress_dir or args.retry_mode or args.all_keywords):
        parser.error("--replay-only requires --progress-dir and cannot probe or refresh")
    if args.replay_only and (args.skip_collect or args.seed_history):
        parser.error("--replay-only cannot change publication history")
    if not args.all_keywords:
        args.only_errors = args.published_only = True

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    day = date.fromisoformat(args.date) if args.date else datetime.now(KST).date()
    if not (args.replay_only or args.skip_collect or args.seed_history):
        args.live_today = True
        if day != datetime.now(KST).date():
            parser.error("다른 날짜는 --replay-only --progress-dir 로 당일 검색 카드만 사용하세요.")
    config = load_config()
    if str(args.client).strip().lower() == "links":
        text = notify.build_links_message(config)
        environment = dict(os.environ)
        if getattr(args, "notify_chat", None):
            environment["TELEGRAM_CHAT_ID"] = str(args.notify_chat)
        bot_token = notify.token(environment)
        if bot_token:
            notify.send(text, bot_token, notify.chat_id(environment))
        else:
            LOG.info("TELEGRAM_BOT_TOKEN 이 없어 링크 알림을 건너뜁니다.")
        return 0
    clients = pick_clients(config, args.client)
    if getattr(args, "retry_mode", False):
        collector.BLOCK_RETRY_WAITS = ()

    sheets = SheetClient(args.backend)
    summaries = []
    failures = 0
    for client in clients:
        try:
            result = run_client(client, config, day, sheets, args)
            summaries.append(result)
            blocked_retry = (getattr(args, "retry_mode", False)
                             and result.get("rank_status") == "failed")
            if (result.get("error") or (result.get("complete") is False and not args.limit)) and not blocked_retry:
                failures += 1
            if result.get("blocked") and not args.retry_mode:
                for remaining in clients[len(summaries):]:
                    summaries.append({"client": remaining["name"], "sheet_id": remaining["sheet_id"],
                                      "error": "검색 차단으로 미실행"})
                break
        except Exception as exc:  # noqa: BLE001 - 한 업체가 실패해도 나머지는 계속 돈다
            failures += 1
            LOG.exception("[%s] 작업 실패: %s", client["name"], exc)
            summaries.append({"client": client["name"], "sheet_id": client["sheet_id"],
                              "error": f"{type(exc).__name__}: {exc}"})

    LOG.info("=" * 70)
    for item in summaries:
        if item.get("idle"):
            LOG.info("%s: %s", item["client"], {"already_done": "오늘 수집 이미 완료",
                                                 "blocked_probe": "확인 검색 차단, 다음 실행에서 재시도"}
                     .get(item["rank_status"], item["rank_status"]))
        elif item.get("error"):
            LOG.info("%s: 실패 - %s", item["client"], item["error"])
        else:
            LOG.info("%s: 탭 '%s' 행 %d(새 행 %d, 새 글 %d) / 노출 %d / 미노출 %d / 오류 %d%s",
                     item["client"], item["tab"], item["rows"], item.get("added", 0),
                     item.get("detected", 0),
                     item["ranked"], item["미노출"], item["오류"],
                     " (새 탭)" if item["created"] else "")
            if item.get("cafe_filled"):
                LOG.info("%s: 카페 본문으로 실명/익명 %d건 판별", item["client"],
                         item["cafe_filled"])

    if args.summary_out:
        with open(args.summary_out, "w", encoding="utf-8") as handle:
            json.dump(summaries, handle, ensure_ascii=False, indent=2)
    if getattr(args, "retry_mode", False):
        # 재시도 실행은 그날 수집을 이번에 끝낸 업체만 알린다(10분마다 알림이 쌓이지 않게).
        summaries = [item for item in summaries
                     if item.get("complete") and not item.get("was_complete")]
    if not args.no_notify and not args.skip_collect and not args.dry_run and summaries:
        environment = dict(os.environ)
        if getattr(args, "notify_chat", None):
            environment["TELEGRAM_CHAT_ID"] = str(args.notify_chat)
        run_url = ""
        repository = os.getenv("GITHUB_REPOSITORY", "")
        run_id = os.getenv("GITHUB_RUN_ID", "")
        if repository and run_id:
            run_url = f"https://github.com/{repository}/actions/runs/{run_id}"
        notify.run_finished(summaries, day, run_url=run_url, environment=environment)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
