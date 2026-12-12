"""네이버 블로그 새 댓글을 모아 텔레그램으로 보고한다.

- 하루 한 번(한국 시간 21시) GitHub Actions 에서 실행된다.
- 업체별 블로그의 전체 글 목록을 읽고(최대 1,500개), 글마다 댓글 번호(commentNo)를
  지난 기록과 비교해 새로 달린 댓글만 보고한다. 이미 보고한 댓글은 다시 보내지 않는다.
- 최근 30개 글은 댓글이 있으면 매번 확인하고, 그보다 오래된 글은 댓글 수가 달라졌을 때만 확인한다.
- 접속 실패, 파싱 오류가 난 블로그는 '확인 실패'로 따로 표시한다.
- 방에서 온 목록 추가/삭제/조회 명령은 commands.py 가 처리한다(--apply-commands).
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import commands
import naver

BASE_DIR = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
TELEGRAM_LIMIT = 4000
RECENT_WINDOW = 30  # 매일 commentBox 를 무조건 확인하는 최신 글 수

LOG = logging.getLogger("blog_comment_watch")


# ---------------------------------------------------------------- 설정/기록


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict, indent: int = 1, sort_keys: bool = True) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent, sort_keys=sort_keys)
        f.write("\n")
    tmp.replace(path)


def load_config(path: Path) -> dict:
    data = load_json(path)
    targets = data.get("targets") or []
    for t in targets:
        if not t.get("vendor") or not t.get("blog_ids"):
            raise SystemExit(f"targets.json 형식 오류: {t}")
    data["targets"] = targets
    return data


def load_targets(path: Path) -> list[dict]:
    return load_config(path)["targets"]


# ---------------------------------------------------------------- 댓글 정리


TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"[ \t\u00a0]+")


def clean_comment_text(raw: str) -> str:
    """댓글 본문의 <br> 등 HTML 을 줄바꿈/공백으로 정리한다."""
    text = raw or ""
    text = re.sub(r"(?i)<br\s*/?>", " ", text)
    text = re.sub(r"(?i)</p>", " ", text)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\u200b", "")
    text = SPACE_RE.sub(" ", text)
    return text.strip()


def post_url(blog_id: str, log_no: str) -> str:
    return f"https://blog.naver.com/{blog_id}/{log_no}"


def now_ts() -> int:
    return int(time.time())


def _pause(index: int, total: int) -> None:
    if index < total - 1:
        time.sleep(0.6)


def _flatten(targets: list[dict]) -> list[dict]:
    out = []
    for t in targets:
        for blog_id in t["blog_ids"]:
            out.append({"vendor": t["vendor"], "blog_id": blog_id})
    return out


# ---------------------------------------------------------------- 수집


def _fetch_job(job: dict) -> tuple[str, object]:
    try:
        if job["kind"] == "top":
            return "ok", naver.top_comment_no(job["blog_id"], job["blog_no"], job["log_no"])
        return "ok", naver.get_new_comments(
            job["blog_id"],
            job["blog_no"],
            job["log_no"],
            job["last_no"],
            max_pages=job["max_pages"],
        )
    except naver.ScoutError as exc:
        return "err", str(exc)


def _run_jobs(jobs: list[dict], workers: int) -> list[tuple[str, object]]:
    if not jobs:
        return []
    if workers <= 1:
        return [_fetch_job(job) for job in jobs]
    results: dict[int, tuple[str, object]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_fetch_job, job): i for i, job in enumerate(jobs)}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    return [results[i] for i in range(len(jobs))]


def scan(
    targets: list[dict],
    state: dict,
    baseline: bool,
    limit: int | None = None,
    only: str | None = None,
    workers: int = 4,
    budget: float = 0,
) -> tuple[dict, list[dict], list[dict]]:
    """전체 글을 훑어 새 댓글을 모은다. 반환: (updated_state, findings, failures)."""
    blogs_state = state.setdefault("blogs", {})
    findings: list[dict] = []
    failures: list[dict] = []
    scanned = 0
    suppliers = _flatten(targets)
    if only:
        suppliers = [s for s in suppliers if s["blog_id"] == only]

    started_at = time.time()
    for idx, item in enumerate(suppliers):
        if limit and scanned >= limit:
            break
        if budget and time.time() - started_at > budget:
            LOG.info("시간 예산(%.0f초) 도달, 남은 블로그는 다음 실행에서 이어간다", budget)
            break
        scanned += 1
        vendor, blog_id = item["vendor"], item["blog_id"]
        blog_state = blogs_state.setdefault(blog_id, {"posts": {}})
        blog_state.setdefault("posts", {})
        if baseline and blog_state.get("baseline_done"):
            continue

        try:
            blog_no = blog_state.get("blog_no") or naver.get_blog_no(blog_id)
            blog_state["blog_no"] = blog_no
            listing = naver.get_all_posts(blog_id, workers=workers)
        except naver.ScoutError as exc:
            LOG.warning("[확인 실패] %s (%s): %s", blog_id, vendor, exc)
            failures.append({"vendor": vendor, "blog_id": blog_id, "url": "", "reason": str(exc)})
            _pause(idx, len(suppliers))
            continue

        blog_no = blog_no or listing.get("blog_no", "")
        blog_state["blog_no"] = blog_no
        posts = listing["posts"]
        LOG.info(
            "%s(%s): 글 %d개(전체 %d), %d페이지",
            blog_id,
            vendor,
            len(posts),
            listing["total_count"],
            listing["pages"],
        )
        recent = {str(p.get("logNo") or "") for p in posts[:RECENT_WINDOW]}
        posts_state = blog_state["posts"]

        # 1단계: 확인이 필요한 글을 추린다.
        plan: list[dict] = []
        counts: dict[str, int] = {}
        for post in posts:
            log_no = str(post.get("logNo") or "")
            if not log_no:
                continue
            try:
                comment_count = int(post.get("commentCount") or 0)
            except (TypeError, ValueError):
                comment_count = 0
            counts[log_no] = comment_count
            stored = posts_state.get(log_no)

            if baseline:
                if comment_count <= 0:
                    continue
                if stored and stored.get("last_comment_no"):
                    continue
                plan.append(
                    {
                        "kind": "top",
                        "post": post,
                        "log_no": log_no,
                        "comment_count": comment_count,
                        "stored": stored,
                        "last_no": 0,
                        "max_pages": 1,
                    }
                )
                continue

            if comment_count <= 0:
                continue
            first_sight = stored is None
            last_no = int(stored.get("last_comment_no") or 0) if stored else 0
            already = int(stored.get("comment_count") or 0) if stored else 0
            is_recent = log_no in recent
            if not first_sight and not is_recent and comment_count == already:
                if stored:
                    stored["seen"] = now_ts()
                continue
            plan.append(
                {
                    "kind": "new",
                    "post": post,
                    "log_no": log_no,
                    "comment_count": comment_count,
                    "stored": stored,
                    "last_no": last_no,
                    "max_pages": 1 if first_sight else 6,
                }
            )

        # 2단계: 댓글 API 를 병렬로 부른다.
        for job in plan:
            job["blog_id"] = blog_id
            job["blog_no"] = blog_no
        results = _run_jobs(plan, workers)

        # 3단계: 결과를 글 순서대로 반영한다.
        checked = 0
        for job, (status, value) in zip(plan, results):
            log_no = job["log_no"]
            post = job["post"]
            if status == "err":
                LOG.warning("[확인 실패] %s/%s: %s", blog_id, log_no, value)
                failures.append(
                    {
                        "vendor": vendor,
                        "blog_id": blog_id,
                        "url": post_url(blog_id, log_no),
                        "reason": ("기준 댓글 번호 확인 실패" if baseline else "댓글 확인 실패")
                        + f": {value}",
                    }
                )
                continue
            checked += 1

            if baseline:
                rec = posts_state.get(log_no) or {"last_comment_no": 0, "comment_count": 0}
                if value and not rec.get("last_comment_no"):
                    rec["last_comment_no"] = value
                rec["comment_count"] = job["comment_count"]
                rec["add_date"] = post.get("addDate", "")
                rec["seen"] = now_ts()
                posts_state[log_no] = rec
                continue

            new_comments = value or []
            rec = job["stored"] or {"last_comment_no": 0, "comment_count": 0}
            if new_comments:
                findings.append(
                    {
                        "vendor": vendor,
                        "blog_id": blog_id,
                        "log_no": log_no,
                        "title": urllib.parse.unquote(post.get("title") or ""),
                        "comments": naver.ordered_comments(new_comments),
                    }
                )
                LOG.info("  새 댓글 %d개: %s/%s", len(new_comments), blog_id, log_no)
                rec["last_comment_no"] = max(c["comment_no"] for c in new_comments)
            rec["comment_count"] = job["comment_count"]
            rec["add_date"] = post.get("addDate", "")
            rec["seen"] = now_ts()
            posts_state[log_no] = rec

        if not baseline:
            # 댓글이 하나도 없는 글은 기록에서 뺀다(나중에 달리면 처음 본 글로 처리된다).
            for log_no, count in counts.items():
                if count <= 0:
                    posts_state.pop(log_no, None)

        blog_state["last_scan_pages"] = listing["pages"]
        blog_state["total_posts"] = listing["total_count"]
        if baseline:
            blog_state["baseline_done"] = True
        LOG.info("%s: 댓글 API 확인 %d건 / 대상 %d건", blog_id, checked, len(plan))
        _pause(idx, len(suppliers))

    return state, findings, failures


def baseline_blog(blog_id: str, state: dict) -> int:
    """블로그 하나의 기준 기록을 만든다. 방에서 새 블로그를 추가했을 때 쓴다."""
    blog_state = state.setdefault("blogs", {}).setdefault(blog_id, {"posts": {}})
    blog_state.setdefault("posts", {})
    blog_no = blog_state.get("blog_no") or naver.get_blog_no(blog_id)
    blog_state["blog_no"] = blog_no
    listing = naver.get_all_posts(blog_id)
    count = 0
    for post in listing["posts"]:
        log_no = str(post.get("logNo") or "")
        if not log_no:
            continue
        try:
            comment_count = int(post.get("commentCount") or 0)
        except (TypeError, ValueError):
            comment_count = 0
        if comment_count <= 0:
            blog_state["posts"].pop(log_no, None)
            continue
        stored = blog_state["posts"].get(log_no) or {"last_comment_no": 0, "comment_count": 0}
        if not stored.get("last_comment_no"):
            try:
                top = naver.top_comment_no(blog_id, blog_no, log_no)
                if top:
                    stored["last_comment_no"] = top
            except naver.ScoutError as exc:
                LOG.warning("기준 댓글 번호 확인 실패 %s/%s: %s", blog_id, log_no, exc)
        stored["comment_count"] = comment_count
        stored["add_date"] = post.get("addDate", "")
        stored["seen"] = now_ts()
        blog_state["posts"][log_no] = stored
        count += 1
    blog_state["total_posts"] = listing["total_count"]
    blog_state["baseline_done"] = True
    return count


# ---------------------------------------------------------------- 보고문


def comment_lines(comments: list[dict]) -> list[str]:
    """글 하나에 달린 새 댓글을 번호를 붙인 줄 목록으로 만든다.

    번호는 한 글 안에서 달린 순서대로 1부터 매기고, 공개 댓글은
    '댓글 N: “내용”', 비밀 댓글은 '비밀 댓글 N입니다.'로 적는다.
    각 댓글 사이에 빈 줄을 넣어 텔레그램에서 한 덩어리로 붙어 보이지 않게 하고,
    비밀 댓글은 본문을 읽지 않고 안내 문구만 적는다.
    """
    lines: list[str] = []
    no = 0
    for c in comments or []:
        no += 1
        if c.get("secret"):
            entry = f"비밀 댓글 {no}입니다."
        else:
            text = clean_comment_text(c.get("contents")) or "(내용 없음)"
            entry = f"댓글 {no}: “{text}”"
        if lines:
            lines.append("")
        lines.append(entry)
    return lines


def build_message(findings: list[dict], failures: list[dict], now: datetime) -> str:
    lines: list[str] = []
    lines.append(f"{now.month}월 {now.day}일 새 댓글 알림")

    if not findings:
        # 새 댓글이 없어도 알림이 왔다는 것을 알 수 있게 한 줄 남긴다.
        lines.extend(["", "금일 댓글은 없습니다."])
    else:
        current_vendor = None
        for f in findings:
            if f["vendor"] != current_vendor:
                # 업체와 업체 사이는 빈 줄 두 줄로 확실히 띄운다(첫 업체 앞은 한 줄).
                lines.extend(["", ""] if current_vendor is not None else [""])
                lines.append(f"ㅁ{f['vendor']}")
                # 업체명 아래 한 줄 띄운 뒤 첫 글 주소를 적는다.
                lines.append("")
                current_vendor = f["vendor"]
            else:
                # 한 업체 안에서 글과 글 사이도 빈 줄 두 줄로 구분한다.
                lines.extend(["", ""])
            lines.append(post_url(f["blog_id"], f["log_no"]))
            entries = comment_lines(f["comments"])
            if entries:
                lines.append("")
                lines.extend(entries)

    if failures:
        lines.extend(["", ""])
        lines.append("❗ 확인 실패")
        for f in failures:
            lines.append("")
            where = f.get("url") or f["blog_id"]
            lines.append(f"ㅁ{f['vendor']}")
            lines.append(where)
            lines.append(f"이유: {f['reason']}")

    return "\n".join(lines).strip()


def build_baseline_message(scanned: int, failed: int, now: datetime) -> str:
    text = (
        "봇 연결 확인 완료.\n"
        f"네이버 블로그 {scanned - failed}곳의 기준 기록을 만들었습니다.\n"
        "오늘 밤 9시부터 새로 달린 댓글만 이 방에 보고합니다."
    )
    if failed:
        text += f"\n(기준 기록을 못 만든 블로그 {failed}곳은 다음 실행에서 다시 확인합니다.)"
    return text


# ---------------------------------------------------------------- 텔레그램


def send_telegram(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in split_message(text, TELEGRAM_LIMIT):
        data = urllib.parse.urlencode(
            {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": "true"}
        ).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"텔레그램 발송 실패: {exc}")
        if not payload.get("ok"):
            raise SystemExit(f"텔레그램 발송 실패: {payload}")
        time.sleep(0.3)


def split_message(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        candidate = block if not current else current + "\n\n" + block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(block) <= limit:
            current = block
            continue
        for line in block.split("\n"):
            candidate = line if not current else current + "\n" + line
            if len(candidate) > limit:
                chunks.append(current)
                current = line
            else:
                current = candidate
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------- 실행


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="네이버 블로그 새 댓글 텔레그램 보고")
    parser.add_argument("--baseline", action="store_true", help="기준 기록만 만들고 댓글은 보고하지 않는다")
    parser.add_argument("--dry-run", action="store_true", help="텔레그램으로 보내지 않고 화면에만 출력")
    parser.add_argument("--print-report", action="store_true", help="보고문을 stdout 으로 출력")
    parser.add_argument("--no-send", action="store_true", help="텔레그램으로 보내지 않고 기록(state)만 저장")
    parser.add_argument("--apply-commands", action="store_true", help="텔레그램 방의 목록 추가/삭제/조회 명령을 처리")
    parser.add_argument("--limit", type=int, default=None, help="앞에서부터 몇 개 블로그만 확인")
    parser.add_argument("--only", default=None, help="특정 블로그 아이디만 확인")
    parser.add_argument("--workers", type=int, default=4, help="동시 요청 수")
    parser.add_argument("--budget", type=float, default=0, help="한 실행에 쓸 시간(초). 0이면 제한 없음")
    parser.add_argument("--bot-username", default=os.environ.get("TELEGRAM_BOT_USERNAME", "erum_blog_comment_bot"))
    parser.add_argument("--targets", default=str(BASE_DIR / "targets.json"))
    parser.add_argument("--state", default=str(BASE_DIR / "state.json"))
    parser.add_argument(
        "--recover",
        action="store_true",
        help="수동 복구 실행: 보고는 보내되 오늘 보고 완료 표시(last_report_date)는 남기지 않는다",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    now = datetime.now(KST)
    targets_path = Path(args.targets)
    targets = load_targets(targets_path)
    state_path = Path(args.state)
    state = load_json(state_path) if state_path.exists() else {"version": 1, "blogs": {}}

    if args.apply_commands:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            raise SystemExit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 환경변수가 없습니다.")
        config = load_config(targets_path)
        changed = commands.apply_commands(
            token,
            chat_id,
            args.bot_username,
            config["targets"],
            state,
            lambda blog_id: baseline_blog(blog_id, state),
        )
        if changed:
            config["updated"] = now.strftime("%Y-%m-%d")
            save_json(targets_path, config, indent=2, sort_keys=False)
            LOG.info("목록 파일(targets.json) 갱신")
        save_json(state_path, state)
        LOG.info("명령 처리 완료 (목록 변경 %s)", "있음" if changed else "없음")
        return 0

    started = time.time()
    state, findings, failures = scan(
        targets,
        state,
        baseline=args.baseline,
        limit=args.limit,
        only=args.only,
        workers=max(1, args.workers),
        budget=args.budget,
    )

    total_blogs = len(_flatten(targets))
    if args.baseline:
        failed_blogs = len({f["blog_id"] for f in failures})
        text = build_baseline_message(total_blogs, failed_blogs, now)
    else:
        text = build_message(findings, failures, now)

    if args.print_report or args.dry_run:
        print("----- 보고문 -----")
        print(text if text else "(새 댓글 없음)")
        print("------------------")

    if not text:
        # build_message 는 항상 한 줄 이상을 만든다. 여기 오면 코드가 깨진 것이므로
        # 조용히 지나가지 않고 실패로 남긴다.
        raise SystemExit("보고문이 비어 있습니다(발송 중단).")

    if args.dry_run:
        LOG.info("dry-run: state 저장/발송 없음")
        return 0

    if args.no_send:
        LOG.info("no-send: 발송 없이 state만 저장(오늘 보고 표시는 하지 않음)")
        state["version"] = 1
        state["last_run_at"] = now.isoformat(timespec="seconds")
        save_json(state_path, state)
        return 0

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise SystemExit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 환경변수가 없습니다.")

    send_telegram(token, chat_id, text)
    LOG.info("텔레그램 발송 완료 (%d자)", len(text))

    state["version"] = 1
    state["last_run_at"] = now.isoformat(timespec="seconds")
    if not args.recover:
        # 복구 실행은 낮에 돌기 때문에 오늘 보고 완료로 찍으면 밤 9시 정기 보고가 건너뛰어진다.
        state["last_report_date"] = now.strftime("%Y-%m-%d")
    state["last_report"] = {
        "new_comments": sum(len(f["comments"]) for f in findings),
        "vendors": sorted({f["vendor"] for f in findings}),
        "failed_blogs": sorted({f["blog_id"] for f in failures}),
        "elapsed_sec": round(time.time() - started, 1),
    }
    save_json(state_path, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
