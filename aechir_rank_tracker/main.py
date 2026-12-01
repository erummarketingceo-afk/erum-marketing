import argparse
import logging
import os
import random
import time
from datetime import datetime, timedelta, timezone

from .collector import BlockedError, check_keyword, parse_target
from .sheets_writer import DEFAULT_SHEET_ID, read_sheet_rows_public, write_results

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="에시르의원 네이버 상위노출 일일 트래킹")
    parser.add_argument("--sheet-id", default=os.getenv("AECHIR_SHEET_ID", DEFAULT_SHEET_ID))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay-min", type=float, default=3.0)
    parser.add_argument("--delay-max", type=float, default=6.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    items = read_sheet_rows_public(args.sheet_id)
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

    today = datetime.now(KST).date()
    write_results(results, today, sheet_id=args.sheet_id, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
