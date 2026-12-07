import argparse
import json
import logging
import math
import os
import random
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .rank_collector import Blocked, Collector, TARGET
from .sheets_writer import write_sheet, SheetConfigError

KST = timezone(timedelta(hours=9), "KST")
DEFAULT_KEYWORDS = Path(__file__).with_name("config") / "keywords.txt"
LOG = logging.getLogger(__name__)


def options():
    parser = argparse.ArgumentParser(description="네이버 플레이스 일일 순위 수집")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--keywords", help="쉼표로 구분한 키워드")
    group.add_argument("--keywords-file", type=Path, default=DEFAULT_KEYWORDS)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--delay-min", type=float, default=60)
    parser.add_argument("--delay-max", type=float, default=110)
    parser.add_argument("--break-every", type=int, default=10)
    parser.add_argument("--break-min", type=float, default=240)
    parser.add_argument("--break-max", type=float, default=360)
    parser.add_argument("--no-sheets", action="store_true")
    parser.add_argument("--no-new-column", action="store_true", help="오늘 날짜 열이 없을 때 새 열을 만들지 않고 기입 생략")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--mobile-check", nargs="?", const="*", metavar="키워드목록",
                        help="값 생략 시 전체, 값 지정 시 쉼표로 구분한 키워드만 확인")
    parser.add_argument("--fallback-request", action="store_true",
                        help="PC 파싱 실패 시 같은 키워드의 모바일 지도 요청 1회 허용")
    parser.add_argument("--subrequest-jitter", type=float, default=2.0,
                        help="같은 키워드의 추가 요청 전 무작위 대기 상한(초)")
    args = parser.parse_args()
    if not math.isfinite(args.subrequest_jitter) or args.subrequest_jitter < 0:
        parser.error("--subrequest-jitter는 0 이상인 유한한 값이어야 합니다.")
    for low, high in [(args.delay_min, args.delay_max), (args.break_min, args.break_max)]:
        if not (math.isfinite(low) and math.isfinite(high) and 0 <= low <= high):
            parser.error("대기 시간은 0 이상인 유한한 값이어야 하며 최솟값 <= 최댓값이어야 합니다.")
    if args.break_every < 0 or (args.limit is not None and args.limit < 1):
        parser.error("--break-every는 0 이상, --limit은 1 이상이어야 합니다.")
    try:
        raw = (args.keywords.split(",") if args.keywords is not None else
               args.keywords_file.read_text(encoding="utf-8-sig").splitlines())
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    keywords = list(dict.fromkeys(word.strip() for word in raw if word.strip()))[:args.limit]
    if not keywords:
        parser.error("수집할 키워드가 없습니다.")
    mobile = set(keywords) if args.mobile_check == "*" else {
        word.strip() for word in (args.mobile_check or "").split(",") if word.strip()
    }
    if mobile.difference(keywords):
        parser.error("--mobile-check 목록에 이번 실행 대상에 없는 키워드가 있습니다.")
    return args, keywords, mobile


def save(path, data):
    # 같은 디렉터리에서 파일을 교체해 쓰던 중 중단돼도 JSON을 읽을 수 있게 한다.
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def label(row):
    if row["rank"] is not None:
        return str(row["rank"])
    return "미노출" if row["unexposed"] is True else "확인 불가"


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args, keywords, mobile = options()
    started = datetime.now(KST)
    clock = time.monotonic()
    day = started.date()
    path = args.out or Path("results") / f"{day}.json"
    rows = []
    data = {"started_at": started.isoformat(), "place_id": TARGET, "rows": rows}
    collector = Collector(args.fallback_request, args.subrequest_jitter)
    code = 0
    gaps = len(keywords) - 1
    breaks = gaps // args.break_every if args.break_every else 0
    avg_wait = ((gaps - breaks) * (args.delay_min + args.delay_max)
                + breaks * (args.break_min + args.break_max)) / 120
    LOG.info("%d개 수집, 요청과 재시도를 제외한 평균 대기 합계 %.1f분", len(keywords), avg_wait)

    def checkpoint():
        data.update(elapsed_seconds=round(time.monotonic() - clock, 2),
                    total_requests=collector.requests_count)
        save(path, data)

    try:
        for index, keyword in enumerate(keywords, 1):
            tick = time.monotonic()
            check = keyword in mobile
            row = dict(keyword=keyword, rank=None, unexposed=None, visitor_reviews=None,
                       blog_reviews=None, source="none", mobile_first_screen_order=None,
                       mobile_first_screen_status="unknown" if check else "not_checked")
            try:
                collector.collect(keyword, check, row)
            except Blocked as exc:
                row["error"] = str(exc)
                LOG.error("차단으로 중단, %s: %s", keyword, exc)
                code = 3
            except Exception as exc:
                row["error"] = str(exc)
                LOG.warning("수집 오류, %s: %s", keyword, exc)
            row["elapsed_seconds"] = round(time.monotonic() - tick, 2)
            rows.append(row)
            checkpoint()
            LOG.info("[%d/%d] %s 순위 %s, 네이버 누적 요청 %d회",
                     index, len(keywords), keyword, label(row), collector.requests_count)
            if code == 3 or index == len(keywords):
                break
            long_break = args.break_every and index % args.break_every == 0
            bounds = ((args.break_min, args.break_max) if long_break else
                      (args.delay_min, args.delay_max))
            pause = random.uniform(*bounds)
            LOG.info("다음 키워드까지 %.1f초 대기", pause)
            time.sleep(pause)
        if not args.no_sheets:
            try:
                write_sheet(rows, day, args.dry_run, allow_new_column=not args.no_new_column)
            except SheetConfigError as exc:
                LOG.error("시트 인증 설정 오류: %s", exc)
                code = code or 2
            except Exception as exc:
                LOG.error("시트 처리 실패: %s", exc)
                code = code or 4
        data.update(finished_at=datetime.now(KST).isoformat(), exit_code=code)
        checkpoint()
    except OSError as exc:
        LOG.error("결과 파일 저장 실패 %s: %s", path, exc)
        return code or 2
    finally:
        collector.close()

    LOG.info("키워드 | 순위 | 출처 | 모바일 상태 | 모바일 위치(0부터)")
    for row in rows:
        LOG.info("%s | %s | %s | %s | %s", row["keyword"], label(row), row["source"],
                 row["mobile_first_screen_status"], row["mobile_first_screen_order"])
    unread = [row["keyword"] for row in rows
              if row["rank"] is None and row.get("unexposed") is not True]
    if unread:
        LOG.warning("순위 확인 불가 %d개, 시트는 빈칸으로 남습니다: %s", len(unread), ", ".join(unread))
    LOG.info("결과 %s, %d/%d개, 네이버 %d회, %.1f초",
             path, len(rows), len(keywords), data["total_requests"], data["elapsed_seconds"])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
