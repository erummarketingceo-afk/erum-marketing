import argparse
import json
import logging
import os
import random
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from .collector import BlockedError, QueryReadError, check_keyword, parse_target
from .sheets_writer import (
    DEFAULT_SHEET_ID,
    ensure_current_tab,
    read_sheet_rows,
    reformat_rank_labels,
    write_results,
)

KST = timezone(timedelta(hours=9), "KST")
LOG = logging.getLogger(__name__)

# 오늘(KST) 이미 성공한 수집이 있는지 볼 때 쓰는 공개 API. 이 저장소는 공개라
# 토큰 없이 읽을 수 있다(그래서 워크플로에 권한/토큰 설정을 추가하지 않는다).
RUNS_URL = "https://api.github.com/repos/{repo}/actions/workflows/aechir-rank.yml/runs?per_page=50"
API_HEADERS = {"User-Agent": "aechir-rank-tracker", "Accept": "application/vnd.github+json"}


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
    parser = argparse.ArgumentParser(description="에시르의원 네이버 상위노출 일일 트래킹")
    parser.add_argument("--sheet-id", default=os.getenv("AECHIR_SHEET_ID", DEFAULT_SHEET_ID))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay-min", type=float, default=50.0)
    parser.add_argument("--delay-max", type=float, default=65.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reformat-only", action="store_true",
                        help="수집 없이 시트에 이미 적힌 순위 표기만 `N위`로 정리")
    parser.add_argument("--force", action="store_true",
                        help="오늘 이미 수집했어도 다시 수집")
    parser.add_argument("--tab", default=None,
                        help="쓸 회차 탭 이름을 직접 지정(비우면 날짜로 계산한 회차 탭)")
    args = parser.parse_args()

    today = datetime.now(KST).date()
    # 읽고 쓰는 대상은 그날의 회차 탭 하나(15일이면 새 회차 탭이 없을 때 만들어 준다)
    tab_title = args.tab or ensure_current_tab(args.sheet_id, today)
    LOG.info("대상 시트: %s / 탭: '%s' (기준일 %s)", args.sheet_id, tab_title, today.isoformat())

    if args.reformat_only:
        reformat_rank_labels(today, sheet_id=args.sheet_id, tab_title=tab_title, dry_run=args.dry_run)
        return

    # 예약 실행이 밀려 같은 날 두 번 돌면 두 번째는 수집 없이 끝낸다(네이버 차단 방지).
    # 수동 실행(workflow_dispatch)은 경욱 님이 일부러 돌린 것이므로 그대로 진행한다.
    if not args.force and os.getenv("GITHUB_EVENT_NAME") == "schedule" and already_collected_today(today):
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
        except QueryReadError as exc:
            # 결과를 못 읽은 것을 미노출로 적지 않는다. '오류'로 남기고 다음 키워드로 넘어간다.
            LOG.warning("[%d/%d] %s 읽기 실패: %s", idx + 1, len(items), item["keyword"], exc)
            results.append({
                "row_num": item["row_num"],
                "keyword": item["keyword"],
                "integ_label": "오류",
                "blog_label": "오류",
            })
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
