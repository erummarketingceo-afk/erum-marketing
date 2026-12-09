"""8개 업체 통합 네이버 상위노출 트래커.

한 번 실행하면 업체별로:
1. 재계약일 기준 회차 탭을 준비한다(없으면 직전 탭을 복제).
2. `모든 글 발행 시트`의 글을 회차 탭으로 옮기고, 같은 키워드(공백 무시)끼리 묶어 정렬한다.
   지난 날짜의 순위 기록은 (정규화 키워드, 매체)로 짝을 찾아 그대로 살린다.
3. 네이버 통합검색 1페이지에서 오늘(KST) 순위를 찾아 오늘 날짜 열에 적는다.
"""

import argparse
import json
import logging
import os
import random
import sys
import time
import urllib.request
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .archive import (
    build_rows,
    norm_keyword,
    read_archive_posts,
)
from .collector import BlockedError, QueryReadError, rank_label, ranks_for_keyword
from .cycle import (
    cycle_dates,
    cycle_end,
    cycle_start,
    tab_title,
)
from .media import canonical_target
from .sheets import (
    SheetClient,
    SheetsError,
    ensure_cycle_tab,
    find_tab,
    read_archive_values,
    read_existing_rows,
    read_header_dates,
    write_rows,
)

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)
CONFIG_PATH = Path(__file__).with_name("clients.json")

# 연속으로 이만큼 막히면 남은 키워드는 조회하지 않고 `오류`로 적는다(차단 악화 방지).
MAX_CONSECUTIVE_BLOCKS = 3


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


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


def run_client(client: dict, config: dict, day: date, sheets: SheetClient, args) -> dict:
    name = client["name"]
    sheet_id = client["sheet_id"]
    renewal = int(client["renewal_day"])
    start = cycle_start(day, renewal)
    end = cycle_end(start, renewal)
    dates = cycle_dates(start, end)
    title = tab_title(day, renewal)

    LOG.info("=" * 70)
    LOG.info("[%s] 시트 %s / 회차 %s ~ %s / 탭 '%s'",
             name, sheet_id, start.isoformat(), end.isoformat(), title)

    ensured = ensure_cycle_tab(sheets, sheet_id, title, dates, dry_run=args.dry_run)
    tab = ensured["tab"]
    tab_title_actual = tab["title"]

    existing_all = read_existing_rows(sheets, sheet_id, tab_title_actual, day)
    existing = [] if ensured["created"] else existing_all
    blank_rows = len(existing_all)
    archive_values = read_archive_values(sheets, sheet_id)
    posts = read_archive_posts(archive_values, day, config=config)
    cycle_posts = [p for p in posts if start <= p.date <= end]
    if len(posts) != len(cycle_posts):
        LOG.info("발행 시트 글 %d건 중 이번 회차(%s~%s) 글 %d건만 옮깁니다.",
                 len(posts), start.isoformat(), end.isoformat(), len(cycle_posts))

    rows = build_rows(posts, existing, dates)
    summary = {"client": name, "sheet_id": sheet_id, "tab": tab_title_actual,
               "cycle": f"{start.isoformat()}~{end.isoformat()}", "created": ensured["created"],
               "rows": len(rows), "ranked": 0, "미노출": 0, "오류": 0, "errors": []}

    if not rows:
        LOG.info("[%s] 이번 회차에 옮길 글이 없습니다. 시트만 정리하고 끝냅니다.", name)
        write_rows(sheets, sheet_id, tab["sheet_id"], dates, [], blank_rows=blank_rows,
                   dry_run=args.dry_run)
        return summary

    header = read_header_dates(sheets, sheet_id, tab_title_actual, day)
    if not header and ensured["created"]:
        header = [(4 + offset, d) for offset, d in enumerate(dates)]
    today_col = next((col for col, d in header if d == day), None)
    if today_col is None:
        LOG.error("[%s] '%s' 탭에 오늘(%s) 날짜 열이 없습니다. 순위는 적지 않고 글 목록만 정리합니다.",
                  name, tab_title_actual, day.isoformat())
        summary["errors"].append(f"오늘 날짜 열 없음({day.isoformat()})")
        write_rows(sheets, sheet_id, tab["sheet_id"], dates, rows, blank_rows=blank_rows,
                   dry_run=args.dry_run)
        return summary

    if args.skip_collect:
        LOG.info("[%s] 수집 생략(--skip-collect). 글 목록만 정리합니다.", name)
        write_rows(sheets, sheet_id, tab["sheet_id"], dates, rows, blank_rows=blank_rows,
                   dry_run=args.dry_run)
        return summary

    groups = OrderedDict()
    for idx, row in enumerate(rows):
        groups.setdefault(norm_keyword(row.keyword), []).append(idx)
    group_items = list(groups.items())
    if args.limit:
        group_items = group_items[: args.limit]

    delay_min = args.delay_min
    delay_max = args.delay_max
    blocked_streak = 0
    for order, (_, indexes) in enumerate(group_items):
        keyword = rows[indexes[0]].keyword
        key_to_indexes = {}
        for idx in indexes:
            target = rows[idx].target
            key_to_indexes.setdefault((target.kind, target.owner.lower(), target.post), []).append(idx)
        targets = {key: rows[idx[0]].target for key, idx in key_to_indexes.items()}
        started = time.monotonic()
        try:
            best = ranks_for_keyword(keyword, targets)
            for key, idx_list in key_to_indexes.items():
                value = rank_label(best.get(key))
                for idx in idx_list:
                    rows[idx].ranks[day] = value
                    summary["ranked" if value != "미노출" else "미노출"] += 1
            blocked_streak = 0
            LOG.info("[%s][%d/%d] %s -> %s", name, order + 1, len(group_items), keyword,
                     ", ".join(f"{rows[key_to_indexes[k][0]].media}:{rank_label(best.get(k))}" for k in key_to_indexes))
        except BlockedError as exc:
            blocked_streak += 1
            LOG.error("[%s][%d/%d] %s 차단/재시도 실패: %s", name, order + 1, len(group_items), keyword, exc)
            for idx in indexes:
                rows[idx].ranks[day] = "오류"
                summary["오류"] += 1
            summary["errors"].append(f"{keyword}: 차단")
            if blocked_streak >= MAX_CONSECUTIVE_BLOCKS:
                LOG.error("[%s] 연속 %d회 차단으로 남은 키워드는 조회하지 않고 '오류'로 적습니다.",
                          name, blocked_streak)
                for _, rest in group_items[order + 1:]:
                    for idx in rest:
                        rows[idx].ranks[day] = "오류"
                        summary["오류"] += 1
                summary["errors"].append(f"연속 차단으로 중단(남은 {len(group_items) - order - 1}건 오류)")
                break
        except Exception as exc:  # noqa: BLE001 - 키워드 단위로 남기고 계속
            blocked_streak = 0
            LOG.warning("[%s][%d/%d] %s 읽기 실패: %s", name, order + 1, len(group_items), keyword, exc)
            for idx in indexes:
                rows[idx].ranks[day] = "오류"
                summary["오류"] += 1
            summary["errors"].append(f"{keyword}: {exc}")
        elapsed = time.monotonic() - started
        if order + 1 < len(group_items):
            wait = max(0.0, random.uniform(delay_min, delay_max) - elapsed)
            time.sleep(wait)

    write_rows(sheets, sheet_id, tab["sheet_id"], dates, rows, blank_rows=blank_rows,
               dry_run=args.dry_run)
    LOG.info("[%s] 완료: 행 %d / 노출 %d / 미노출 %d / 오류 %d",
             name, len(rows), summary["ranked"], summary["미노출"], summary["오류"])
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="8개 업체 통합 네이버 상위노출 트래커")
    parser.add_argument("--client", default="all", help="업체 키/이름/시트ID (기본: all)")
    parser.add_argument("--date", default=None, help="기준일 YYYY-MM-DD (기본: 오늘 KST)")
    parser.add_argument("--limit", type=int, default=None, help="업체별 최대 키워드 수(시험용)")
    parser.add_argument("--delay-min", type=float, default=45.0)
    parser.add_argument("--delay-max", type=float, default=65.0)
    parser.add_argument("--backend", default="auto", choices=["auto", "google", "gog"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-collect", action="store_true", help="순위 조회 없이 글 목록만 정리")
    parser.add_argument("--force", action="store_true", help="오늘 이미 성공한 실행이 있어도 진행")
    parser.add_argument("--workflow", default="unified-rank-tracker.yml")
    parser.add_argument("--summary-out", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    day = date.fromisoformat(args.date) if args.date else datetime.now(KST).date()
    config = load_config()
    clients = pick_clients(config, args.client)

    sheets = SheetClient(args.backend)
    summaries = []
    failures = 0
    for client in clients:
        try:
            summaries.append(run_client(client, config, day, sheets, args))
        except Exception as exc:  # noqa: BLE001 - 한 업체가 실패해도 나머지는 계속 돈다
            failures += 1
            LOG.exception("[%s] 작업 실패: %s", client["name"], exc)
            summaries.append({"client": client["name"], "sheet_id": client["sheet_id"],
                              "error": f"{type(exc).__name__}: {exc}"})

    LOG.info("=" * 70)
    for item in summaries:
        if item.get("error"):
            LOG.info("%s: 실패 - %s", item["client"], item["error"])
        else:
            LOG.info("%s: 탭 '%s' 행 %d / 노출 %d / 미노출 %d / 오류 %d%s",
                     item["client"], item["tab"], item["rows"], item["ranked"],
                     item["미노출"], item["오류"], " (새 탭)" if item["created"] else "")

    if args.summary_out:
        with open(args.summary_out, "w", encoding="utf-8") as handle:
            json.dump(summaries, handle, ensure_ascii=False, indent=2)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
