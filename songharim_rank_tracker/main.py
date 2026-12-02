import argparse
import json
import logging
import os
import random
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from .collector import (
    BlockedError,
    check_keyword,
    parse_blog_id,
    parse_cafe_id,
    parse_target,
    resolve_cafe_slug,
)
from .sheets_writer import (
    DEFAULT_SHEET_ID,
    ensure_current_tab,
    read_sheet,
    write_results,
)

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)

# 오늘(KST) 이미 성공한 수집이 있는지 볼 때 쓰는 공개 API. 이 저장소는 공개라
# 토큰 없이 읽을 수 있다(그래서 워크플로에 토큰/권한 설정을 최소로 둔다).
RUNS_URL = "https://api.github.com/repos/{repo}/actions/workflows/songharim-rank.yml/runs?per_page=50"
API_HEADERS = {"User-Agent": "songharim-rank-tracker", "Accept": "application/vnd.github+json"}


def already_collected_today(today) -> bool:
    """오늘(KST) 성공한 수집 실행이 이미 있는지 본다.

    예약 크론이 밀려 같은 날 여러 번 돌면, 뒤 실행이 네이버를 다시 긁어 차단당하지 않도록
    먼저 성공한 실행이 있을 때 건너뛴다. 확인이 실패하면 그냥 수집을 진행한다.
    """
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    current_run = (os.getenv("GITHUB_RUN_ID") or "").strip()
    if not repo:
        return False

    try:
        req = urllib.request.Request(RUNS_URL.format(repo=repo), headers=API_HEADERS)
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception as exc:  # 확인 실패는 수집을 막지 않는다
        LOG.warning("오늘 수집 여부 확인 실패(그대로 진행): %s", exc)
        return False

    cutoff = datetime.combine(today, datetime.min.time(), tzinfo=KST).astimezone(timezone.utc)
    for run in payload.get("workflow_runs", []):
        if current_run and str(run.get("id")) == current_run:
            continue
        if run.get("event") not in ("schedule", "workflow_dispatch"):
            continue
        if run.get("conclusion") != "success":
            continue
        try:
            updated = datetime.fromisoformat(str(run.get("updated_at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if updated >= cutoff:
            LOG.info("오늘(KST) 이미 성공한 수집이 있습니다(run %s, %s 종료). 오늘 수집은 건너뜁니다.",
                     run.get("id"), run.get("updated_at"))
            return True
    return False


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="송하림 세무사 네이버 상위노출 일일 트래킹")
    parser.add_argument("--sheet-id", default=os.getenv("SONGHARIM_SHEET_ID", DEFAULT_SHEET_ID))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay-min", type=float, default=50.0)
    parser.add_argument("--delay-max", type=float, default=65.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="오늘 이미 수집했어도 다시 수집")
    parser.add_argument("--setup-sheet", action="store_true",
                        help="순위 수집 없이 시트 서식만 정리(드롭다운 적용, F/G열 메모 삭제)")
    args = parser.parse_args()

    today = datetime.now(KST).date()
    tab_title = ensure_current_tab(args.sheet_id, today)

    if args.setup_sheet:
        from .sheet_setup import setup

        setup(args.sheet_id, tab_title, args.dry_run)
        return

    # 예약 실행이 밀려 같은 날 두 번 돌면 두 번째는 수집 없이 끝낸다(네이버 차단 방지).
    # 수동 실행은 일부러 돌린 것이므로 그대로 진행한다.
    if not args.force and os.getenv("GITHUB_EVENT_NAME") == "schedule" and already_collected_today(today):
        return

    sheet = read_sheet(args.sheet_id, tab_title, today)
    items = sheet["items"]
    if not items:
        LOG.warning("'%s' 탭에 아직 등록된 키워드가 없습니다. 수집하지 않고 끝냅니다.", tab_title)
        return

    # H열 대표 링크(블로그/카페)와 각 행 D열 링크에서 우리 채널을 모은다.
    channel_urls = list(sheet["rep_links"]) + [it["target_url"] for it in items]
    blog_ids = {parse_blog_id(url) for url in channel_urls if parse_blog_id(url)}
    cafe_ids = {parse_cafe_id(url) for url in channel_urls if parse_cafe_id(url)}
    cafe_slugs = {}
    for cafe_id in sorted(cafe_ids):
        slug = resolve_cafe_slug(cafe_id)
        if slug:
            cafe_slugs[slug] = cafe_id
    cafe_id_to_slug = {cid: slug for slug, cid in cafe_slugs.items()}
    LOG.info("채널 확인: 블로그 %d개(%s), 카페 %d개(%s)",
             len(blog_ids), ", ".join(sorted(blog_ids)) or "-",
             len(cafe_ids),
             ", ".join(f"{cid}({cafe_id_to_slug.get(cid) or '주소 미확인'})"
                       for cid in sorted(cafe_ids)) or "-")

    rows_without_link = [it for it in items if not it["target_url"]]
    if rows_without_link:
        LOG.warning("D열 링크가 비어 있는 키워드 %d건은 채널 기준으로만 확인합니다: %s",
                    len(rows_without_link), ", ".join(it["keyword"] for it in rows_without_link))

    if args.limit:
        items = items[: args.limit]

    results = []
    blocked_error = None
    for idx, item in enumerate(items):
        try:
            res = check_keyword(
                item["keyword"],
                item["target_url"],
                blog_ids=blog_ids,
                cafe_ids=cafe_ids,
                cafe_slugs=cafe_slugs,
                delay=random.uniform(1.0, 2.0),
            )
            res["row_num"] = item["row_num"]
            results.append(res)
            LOG.info("[%d/%d] %s -> 통합:%s / 블탭:%s (D열 글:%s)",
                     idx + 1, len(items), item["keyword"],
                     res["integ_label"], res["blog_label"], res["exact_label"])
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
        LOG.error("차단으로 수집 중단: %d/%d건만 수집해 시트 기록을 건너뜁니다 (%s)",
                  len(results), len(items), blocked_error)
        sys.exit(1)

    write_results(results, today, sheet_id=args.sheet_id, tab_title=tab_title, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
