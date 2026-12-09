"""네이버 블로그 새 댓글을 모아 텔레그램으로 보고한다.

- 하루 한 번(한국 시간 21시) GitHub Actions 에서 실행된다.
- 업체별 블로그의 최근 글 목록을 읽고, 글마다 댓글 번호(commentNo)를 지난 기록과 비교해
  새로 달린 댓글만 보고한다. 이미 보고한 댓글은 다시 보내지 않는다.
- 접속 실패, 파싱 오류가 난 블로그는 '확인 실패'로 따로 표시한다.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

import commands
import naver

BASE_DIR = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
TELEGRAM_LIMIT = 4000

LOG = logging.getLogger("blog_comment_watch")


# ---------------------------------------------------------------- 설정/기록


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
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


# ---------------------------------------------------------------- 수집


def scan(
    targets: list[dict],
    state: dict,
    baseline: bool,
    limit: int | None = None,
    only: str | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    """반환: (updated_state, findings, failures)."""
    blogs_state = state.setdefault("blogs", {})
    findings: list[dict] = []
    failures: list[dict] = []
    scanned = 0
    suppliers = _flatten(targets)
    if only:
        suppliers = [s for s in suppliers if s["blog_id"] == only]

    for idx, item in enumerate(suppliers):
        if limit and scanned >= limit:
            break
        scanned += 1
        vendor, blog_id = item["vendor"], item["blog_id"]
        blog_state = blogs_state.setdefault(blog_id, {"posts": {}})
        blog_state.setdefault("posts", {})

        try:
            blog_no = blog_state.get("blog_no") or naver.get_blog_no(blog_id)
            blog_state["blog_no"] = blog_no
            listing = naver.get_posts(blog_id, count_per_page=30, page=1)
        except naver.ScoutError as exc:
            LOG.warning("[확인 실패] %s (%s): %s", blog_id, vendor, exc)
            failures.append({"vendor": vendor, "blog_id": blog_id, "url": "", "reason": str(exc)})
            _pause(idx, len(suppliers))
            continue

        if not blog_no:
            blog_no = listing.get("blog_no", "")
            blog_state["blog_no"] = blog_no

        posts = listing["posts"]
        posts_state = blog_state["posts"]

        for post in posts:
            log_no = str(post.get("logNo") or "")
            if not log_no:
                continue
            try:
                comment_count = int(post.get("commentCount") or 0)
            except (TypeError, ValueError):
                comment_count = 0

            stored = posts_state.get(log_no)
            if baseline:
                if stored is None:
                    stored = {"last_comment_no": 0, "comment_count": 0}
                    posts_state[log_no] = stored
                if comment_count > 0 and stored.get("last_comment_no", 0) == 0:
                    try:
                        top = naver.top_comment_no(blog_id, blog_no, log_no)
                        if top:
                            stored["last_comment_no"] = top
                    except naver.ScoutError as exc:
                        failures.append(
                            {
                                "vendor": vendor,
                                "blog_id": blog_id,
                                "url": post_url(blog_id, log_no),
                                "reason": f"기준 댓글 번호 확인 실패: {exc}",
                            }
                        )
                stored["comment_count"] = comment_count
                stored["add_date"] = post.get("addDate", "")
                stored["seen"] = now_ts()
                continue  # 기준 기록 실행에서는 새 댓글로 보고하지 않는다

            if stored is None:
                # 처음 보는 글: 이 글의 댓글은 모두 새 댓글로 본다(기준 기록 이후 올라온 글).
                stored = {"last_comment_no": 0, "comment_count": 0}
                posts_state[log_no] = stored

            last_no = int(stored.get("last_comment_no") or 0)
            already = int(stored.get("comment_count") or 0)
            if comment_count == 0:
                stored["comment_count"] = 0
                stored["add_date"] = post.get("addDate", "")
                stored["last_comment_no"] = last_no
                stored["seen"] = now_ts()
                continue
            if comment_count == already and last_no > 0:
                # 댓글 수가 그대로면 새 댓글이 없다고 보고 조회를 건너뛴다.
                stored["add_date"] = post.get("addDate", "")
                stored["seen"] = now_ts()
                continue

            try:
                new_comments = naver.get_new_comments(blog_id, blog_no, log_no, last_no)
            except naver.ScoutError as exc:
                LOG.warning("[확인 실패] %s/%s: %s", blog_id, log_no, exc)
                failures.append(
                    {
                        "vendor": vendor,
                        "blog_id": blog_id,
                        "url": post_url(blog_id, log_no),
                        "reason": f"댓글 확인 실패: {exc}",
                    }
                )
                continue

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
                stored["last_comment_no"] = max(c["comment_no"] for c in new_comments)
            stored["comment_count"] = comment_count
            stored["add_date"] = post.get("addDate", "")
            stored["seen"] = now_ts()

        _pause(idx, len(suppliers))

    return state, findings, failures


def baseline_blog(blog_id: str, state: dict) -> int:
    """블로그 하나의 기준 기록(글별 최신 댓글 번호)을 만든다. 새로 추가된 블로그용."""
    blog_state = state.setdefault("blogs", {}).setdefault(blog_id, {"posts": {}})
    blog_state.setdefault("posts", {})
    blog_no = blog_state.get("blog_no") or naver.get_blog_no(blog_id)
    blog_state["blog_no"] = blog_no
    listing = naver.get_posts(blog_id, count_per_page=30, page=1)
    count = 0
    for post in listing["posts"]:
        log_no = str(post.get("logNo") or "")
        if not log_no:
            continue
        try:
            comment_count = int(post.get("commentCount") or 0)
        except (TypeError, ValueError):
            comment_count = 0
        stored = blog_state["posts"].setdefault(
            log_no, {"last_comment_no": 0, "comment_count": 0}
        )
        if comment_count > 0 and not stored.get("last_comment_no"):
            top = naver.top_comment_no(blog_id, blog_no, log_no)
            if top:
                stored["last_comment_no"] = top
        stored["comment_count"] = comment_count
        stored["add_date"] = post.get("addDate", "")
        stored["seen"] = now_ts()
        count += 1
    return count


def _flatten(targets: list[dict]) -> list[dict]:
    out = []
    for t in targets:
        for blog_id in t["blog_ids"]:
            out.append({"vendor": t["vendor"], "blog_id": blog_id})
    return out


def _pause(index: int, total: int) -> None:
    if index < total - 1:
        time.sleep(0.8)


def now_ts() -> int:
    return int(time.time())


# ---------------------------------------------------------------- 보고문


def build_message(findings: list[dict], failures: list[dict], now: datetime) -> str:
    lines: list[str] = []

    if findings:
        lines.append(f"{now.month}월 {now.day}일 새 댓글 알림")
        lines.append("")
        current_vendor = None
        for f in findings:
            if f["vendor"] != current_vendor:
                if current_vendor is not None:
                    lines.append("")
                lines.append(f"ㅁ{f['vendor']}")
                current_vendor = f["vendor"]
            lines.append(post_url(f["blog_id"], f["log_no"]))
            secret_noted = False
            for c in f["comments"]:
                if c["secret"]:
                    if not secret_noted:
                        lines.append("비밀 댓글입니다.")
                        secret_noted = True
                else:
                    text = clean_comment_text(c["contents"])
                    if not text:
                        text = "(내용 없음)"
                    lines.append(f"댓글: “{text}”")

    if failures:
        if lines:
            lines.append("")
        lines.append("❗ 확인 실패")
        for f in failures:
            where = f.get("url") or f["blog_id"]
            lines.append(f"{f['vendor']} / {where}")
            lines.append(f"  {f['reason']}")

    if not lines:
        return ""
    return "\n".join(lines).strip()


def build_baseline_message(scanned: int, failed: int, now: datetime) -> str:
    text = (
        "봇 연결 확인 완료.\n"
        f"네이버 블로그 {scanned - failed}곳의 기준 기록을 만들었습니다.\n"
        "오늘 밤 9시부터 새로 달린 댓글만 이 방에 보고합니다."
    )
    if failed:
        text += f"\n(기준 기록을 못 만든 블로그 {failed}곳은 처음 실행 때 다시 확인합니다.)"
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
    parser.add_argument("--limit", type=int, default=None, help="앞에서부터 몇 개 블로그만 확인")
    parser.add_argument("--only", default=None, help="특정 블로그 아이디만 확인")
    parser.add_argument("--targets", default=str(BASE_DIR / "targets.json"))
    parser.add_argument("--state", default=str(BASE_DIR / "state.json"))
    parser.add_argument("--force-send-empty", action="store_true", help="새 댓글이 없어도 빈 보고를 보낸다(테스트용)")
    parser.add_argument("--no-send", action="store_true", help="텔레그램으로 보내지 않고 기록(state)만 저장")
    parser.add_argument("--apply-commands", action="store_true", help="텔레그램 방의 목록 추가/삭제/조회 명령을 처리")
    parser.add_argument("--bot-username", default=os.environ.get("TELEGRAM_BOT_USERNAME", "erum_blog_comment_bot"))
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
            save_json(targets_path, config)
            LOG.info("목록 파일(targets.json) 갱신")
        save_json(state_path, state)
        LOG.info("명령 처리 완료 (목록 변경 %s)", "있음" if changed else "없음")
        return 0

    started = time.time()
    state, findings, failures = scan(
        targets, state, baseline=args.baseline, limit=args.limit, only=args.only
    )

    total_blogs = len(_flatten(targets))
    if args.baseline:
        text = build_baseline_message(total_blogs, len({f["blog_id"] for f in failures}), now)
    else:
        text = build_message(findings, failures, now)

    if args.print_report or args.dry_run:
        print("----- 보고문 -----")
        print(text if text else "(새 댓글 없음)")
        print("------------------")

    if not text and not args.force_send_empty:
        LOG.info("보낼 내용 없음 (새 댓글 0, 확인 실패 %d)", len(failures))
        if not args.dry_run:
            state["last_run_at"] = now.isoformat(timespec="seconds")
            state["last_report_date"] = now.strftime("%Y-%m-%d")
            save_json(state_path, state)
        return 0

    if args.dry_run or args.no_send:
        LOG.info("발송 생략(dry-run/no-send): state만 저장")
        state["version"] = 1
        state["last_run_at"] = now.isoformat(timespec="seconds")
        state["last_report_date"] = now.strftime("%Y-%m-%d")
        prune(state)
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
    state["last_report_date"] = now.strftime("%Y-%m-%d")
    state["last_report"] = {
        "new_comments": sum(len(f["comments"]) for f in findings),
        "vendors": sorted({f["vendor"] for f in findings}),
        "failed_blogs": sorted({f["blog_id"] for f in failures}),
        "elapsed_sec": round(time.time() - started, 1),
    }
    prune(state, keep_per_blog=120)
    save_json(state_path, state)
    return 0


def prune(state: dict, keep_per_blog: int = 120) -> None:
    """블로그마다 최근 글 기록만 남겨 state 파일이 커지지 않게 한다."""
    for blog_state in (state.get("blogs") or {}).values():
        posts = blog_state.get("posts") or {}
        if len(posts) <= keep_per_blog:
            continue
        ordered = sorted(posts.items(), key=lambda kv: kv[1].get("seen", 0), reverse=True)
        blog_state["posts"] = dict(ordered[:keep_per_blog])


if __name__ == "__main__":
    sys.exit(main())
