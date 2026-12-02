import argparse
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone

from .collector import BlockedError, check_keyword, parse_target
from .sheets_writer import (
    DEFAULT_SHEET_ID,
    ensure_current_tab,
    read_sheet_rows,
    reformat_rank_labels,
    write_results,
)

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="에시르의원 네이버 상위노출 일일 트래킹")
    parser.add_argument("--sheet-id", default=os.getenv("AECHIR_SHEET_ID", DEFAULT_SHEET_ID))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay-min", type=float, default=50.0)
    parser.add_argument("--delay-max", type=float, default=65.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reformat-only", action="store_true",
                        help="수집 없이 시트에 이미 적힌 순위 표기만 `N위`로 정리")
    args = parser.parse_args()

    today = datetime.now(KST).date()
    # 읽고 쓰는 대상은 그날의 회차 탭 하나(15일이면 새 회차 탭이 없을 때 만들어 준다)
    tab_title = ensure_current_tab(args.sheet_id, today)

    if args.reformat_only:
        reformat_rank_labels(today, sheet_id=args.sheet_id, tab_title=tab_title, dry_run=args.dry_run)
        return

    items = read_sheet_rows(args.sheet_id, tab_title, today)
    if not items:
        LOG.warning("새 회차 탭에 아직 등록된 키워드가 없습니다. ('%s' 탭)", tab_title)
        return

    known_blog_ids = {
        parse_target(it["target_url"]).owner_id
        for it in items
        if parse_target(it["target_url"]).kind == "blog"
    }
    known_cafe_posts = {
        (parse_target(it["target_url"]).owner_id, parse_target(it["target_url"]).post_id)
        for it in items
        if parse_target(it["target_url"]).kind == "cafe"
    }
    known_cafe_ids = {
        parse_target(it["target_url"]).owner_id
        for it in items
        if parse_target(it["target_url"]).kind == "cafe"
    }
    if args.limit:
        items = items[: args.limit]
    LOG.info("시트에서 키워드 %d건, 블로그 ID %d개, 카페 글 %d개, 카페 채널 %d개 로드 완료",
             len(items), len(known_blog_ids), len(known_cafe_posts), len(known_cafe_ids))

    results = []
    blocked_error = None
    for idx, item in enumerate(items):
        try:
            res = check_keyword(
                item["keyword"],
                item["target_url"],
                known_blog_ids=known_blog_ids,
                known_cafe_posts=known_cafe_posts,
                known_cafe_ids=known_cafe_ids,
                delay=random.uniform(1.0, 2.0),
            )
            res["row_num"] = item["row_num"]
            results.append(res)
            LOG.info("[%d/%d] %s -> 통합:%s / 블탭:%s",
                     idx + 1, len(items), item["keyword"],
                     res["integ_label"], res["blog_label"])
        except BlockedError as exc:
            LOG.error("네이버 차단 감지 중단 (%s): %s", item["keyword"], exc)
            blocked_error = exc
            break
        except Exception as exc:
            LOG.warning("[%d/%d] %s 오류: %s", idx + 1, len(items), item["keyword"], exc)
            results.append({
                "row_num": item["row_num"],
                "keyword": item["keyword"],
                "integ_label": "오류",
                "blog_label": "오류",
            })
        if idx + 1 < len(items):
            time.sleep(random.uniform(args.delay_min, args.delay_max))

    if blocked_error is not None:
        # 차단이면 일부만 채운 순위로 시트를 덮어쓰지 않는다(이전 실행 결과 유지).
        # 워크플로가 실패로 표시되도록 0이 아닌 종료 코드로 끝낸다.
        LOG.error("차단으로 수집 중단: %d/%d건만 수집해 시트 기록을 건너뜁니다 (%s)",
                  len(results), len(items), blocked_error)
        sys.exit(1)

    write_results(results, today, sheet_id=args.sheet_id, tab_title=tab_title, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
