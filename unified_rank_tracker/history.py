"""마스터 시트 `수집 이력` 탭.

한 번이라도 업체 시트에 들어갔던 글을 (업체 | 글 URL | 최초 수집일) 로 남긴다.
사용자가 업체 시트에서 보기 싫은 행을 직접 지워도, 그 글이 이력에 남아 있으면
다음 실행의 새 글 자동 수집(`discover.py`)과 검색 결과 행 추가가 그 글을 다시 넣지 않는다.

- 탭이 없으면 숨김 탭으로 만든다(`hidden: true`).
- `--dry-run` 과 `--skip-collect` 에서는 이력을 쓰지 않는다(`record` 를 부르지 않는다).
"""

import logging
from datetime import date

from .media import parse_target
from .sheets import SheetsError, find_tab

LOG = logging.getLogger(__name__)

HISTORY_TAB = "수집 이력"
HISTORY_HEADER = ["업체", "글 URL", "최초 수집일"]
HISTORY_RANGE = "A2:C50000"
HEADER_RANGE = "A1:C1"


def read_history(sheets, sheet_id: str, tab: str = HISTORY_TAB) -> dict:
    """`{업체키: {글 URL: 최초 수집일}}`. 탭이 없거나 못 읽으면 빈 사전."""
    try:
        meta = sheets.metadata(sheet_id)
    except Exception as exc:  # noqa: BLE001 - 이력이 없어도 트래커는 돌아야 한다
        LOG.warning("마스터 시트를 읽지 못해 수집 이력을 건너뜁니다: %s", exc)
        return {}
    if find_tab(meta, tab) is None:
        return {}
    try:
        rows = sheets.values(sheet_id, f"'{tab}'!{HISTORY_RANGE}")
    except Exception as exc:  # noqa: BLE001 - 이력이 없어도 트래커는 돌아야 한다
        LOG.warning("수집 이력을 읽지 못했습니다: %s", exc)
        return {}
    history = {}
    for row in rows or []:
        cells = [str(value).strip() for value in (row or [])]
        cells += [""] * (3 - len(cells))
        client, url, when = cells[0], cells[1], cells[2]
        if not client or not url:
            continue
        history.setdefault(client, {}).setdefault(url, when)
    return history


def seen_keys(history: dict, client_key: str) -> set:
    """이 업체 이력에 남은 글의 (매체, 채널, 글번호) 키 집합."""
    keys = set()
    for url in (history or {}).get(client_key) or {}:
        target = parse_target(url)
        if target.kind in ("blog", "cafe"):
            keys.add(target.key)
    return keys


def post_urls(rows) -> list:
    """순위 표 행에서 이력에 남길 글 주소(정규화된 글 주소)를 모은다."""
    urls = []
    for row in rows or []:
        target = getattr(row, "target", None)
        if target is not None and target.kind in ("blog", "cafe"):
            url = target.url
        else:
            url = str(getattr(row, "url", "") or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def ensure_tab(sheets, sheet_id: str, tab: str = HISTORY_TAB, dry_run: bool = False):
    """`수집 이력` 탭을 찾고, 없으면 숨김 탭으로 만든 뒤 머리글을 쓴다."""
    found = find_tab(sheets.metadata(sheet_id), tab)
    if found is not None:
        return found
    if dry_run:
        LOG.info("[DRY RUN] 마스터 시트에 '%s' 숨김 탭을 만듭니다.", tab)
        return None
    LOG.info("마스터 시트에 '%s' 숨김 탭을 만듭니다.", tab)
    sheets.batch_update(sheet_id, [{"addSheet": {"properties": {
        "title": tab,
        "hidden": True,
        "gridProperties": {"rowCount": 1000, "columnCount": 3},
    }}}])
    found = find_tab(sheets.metadata(sheet_id), tab)
    if found is None:
        raise SheetsError(f"마스터 시트에 '{tab}' 탭을 만들지 못했습니다.")
    sheets.update_values(sheet_id, f"'{tab}'!{HEADER_RANGE}", [HISTORY_HEADER])
    return found


def record(sheets, sheet_id: str, client_key: str, urls, day: date,
           known: dict | None = None, dry_run: bool = False,
           tab: str = HISTORY_TAB) -> int:
    """새 URL 만 `(업체 | URL | 최초 수집일)` 로 남긴다. 이미 있는 URL 은 건너뛴다."""
    wanted = []
    for url in urls or []:
        text = str(url or "").strip()
        if text and text not in wanted:
            wanted.append(text)
    if not wanted:
        return 0
    if known is None:
        known = (read_history(sheets, sheet_id, tab) or {}).get(client_key) or {}
    fresh = [url for url in wanted if url not in known]
    if not fresh:
        return 0
    if dry_run:
        LOG.info("[DRY RUN] 수집 이력에 %d건 기록 예정(%s)", len(fresh), client_key)
        return 0
    ensure_tab(sheets, sheet_id, tab, dry_run=False)
    sheets.append_values(sheet_id, f"'{tab}'!A1",
                         [[client_key, url, day.isoformat()] for url in fresh])
    LOG.info("[%s] 수집 이력 %d건 기록", client_key, len(fresh))
    return len(fresh)


__all__ = ["HISTORY_TAB", "HISTORY_HEADER", "read_history", "seen_keys", "post_urls",
           "ensure_tab", "record"]
