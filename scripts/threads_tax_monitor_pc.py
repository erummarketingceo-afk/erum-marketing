#!/usr/bin/env python3
"""집 PC용 스레드 세무사 찾는 글 모니터 (Playwright, 0토큰).

로그인해 둔 스레드 세션(전용 Chrome 프로필)으로
`after_date={오늘-2일}` + 단일 키워드 검색을 돌며 새 글(/@user/post/CODE)을 찾는다.
처음 보는 글만 seen_threads_tax.json 에 기록하고,
새 글이 있으면 latest_threads_tax.json 을 갱신한다(새 글이 있을 때만 다시 씀).
텔레그램(TELEGRAM_BOT_TOKEN, 기본 수신 7870055402)으로 새 글 링크 + 첫 줄만 보낸다.

처음 사용:
  1) pip install playwright  (chromium 대신 설치된 Chrome을 씀: channel="chrome")
  2) python pc_threads_monitor.py --login     # 열린 창에서 @jeolsewang 로그인 후 콘솔 Enter
  3) python pc_threads_monitor.py             # 1회 검색 (작업 스케줄러로 1시간마다 실행)
  텔레그램 토큰: 환경변수 TELEGRAM_BOT_TOKEN 또는 이 스크립트 옆 telegram.env 파일에
  TELEGRAM_BOT_TOKEN=... 한 줄. (없으면 알림 없이 latest_threads_tax.json 만 갱신)

계속 켜 두려면: python pc_threads_monitor.py --loop --interval 3600
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
SEEN_PATH = BASE / "seen_threads_tax.json"
LATEST_PATH = BASE / "latest_threads_tax.json"
PROFILE_DIR = BASE / "chrome-profile"
ENV_FILE = BASE / "telegram.env"
KST = timezone(timedelta(hours=9))

# after_date + 단일 키워드 조합이 스레드 검색에서 통한다(2026-12-28 확인).
DEFAULT_KEYWORDS = [
    "세무법인",
    "세무상담",
    "세무사사무실",
    "세무사님",
    "기장",
    "청년창업세액감면",
    "세무사 추천",
    "부가세",
    "종합소득세",
]
OWN_HANDLE = "jeolsewang"
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "7870055402")

TAX_RE = re.compile(
    r"세무|세금|기장|부가세|부가가치세|종소세|종합소득세|법인세|상속세|증여세|양도세|양도소득세|"
    r"절세|세액감면|세무서|홈택스|경정청구|세무조사|원천세|소득세"
)
DIRECT_RE = re.compile(
    r"(세무사|세무법인|세무사님|세무사무소|세무회계)[^.!?\n]{0,25}"
    r"(추천|소개|구합니다|구해요|구해|찾아요|찾습니다|찾는|선임|바꾸|변경|어디|있나요|있을까|없을까|계신가요|계실까)"
    r"|(세무사|세무법인)[^.!?\n]{0,10}(상담\s*(받|원|하고|가능|문의))"
)
POST_URL_RE = re.compile(r"https?://(?:www\.)?threads\.(?:com|net)/(@[A-Za-z0-9_.]+)/post/([A-Za-z0-9_-]+)")

# 검색 결과 페이지에서 게시글 링크와 카드 텍스트를 뽑는 JS
EXTRACT_JS = r"""
() => {
  const out = [];
  const anchors = document.querySelectorAll('a[href*="/post/"]');
  for (const a of anchors) {
    const href = a.href || a.getAttribute('href') || '';
    if (!href.includes('/post/')) continue;
    let el = a;
    let text = '';
    for (let i = 0; i < 10 && el; i++) {
      el = el.parentElement;
      if (!el) break;
      const t = (el.innerText || '').trim();
      if (t.length > 40) { text = t; break; }
    }
    if (!text) text = (a.innerText || '').trim();
    out.push({href, text: text.slice(0, 800)});
  }
  return out;
}
"""


def log(msg: str) -> None:
    line = f"[{datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with (BASE / "pc_threads_monitor.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def now_kst() -> datetime:
    return datetime.now(KST)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_kst()).isoformat(timespec="seconds")


def load_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as exc:
        log(f"[warn] 상태 파일 읽기 실패 {path}: {exc}")
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    tmp.replace(path)


def load_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        return token
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def canonical(href: str) -> tuple[str, str] | None:
    m = POST_URL_RE.search(href or "")
    if not m:
        return None
    author = m.group(1).lstrip("@")
    code = m.group(2)
    return f"https://www.threads.com/@{author}/post/{code}", author


def clean_post_text(raw: str, author: str) -> str:
    """검색 카드 텍스트에서 안내 문구(팔로우/더 보기 등)를 덜어내고 첫 줄 중심으로 정리."""
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    drop = re.compile(r"^(팔로우|더 보기|번역|좋아요|답글|공유|저장|리포스트|세무사|세금신고|전문가)$")
    keep = []
    for ln in lines:
        if ln.lower() in ("@" + author.lower(), author.lower()):
            continue
        if drop.match(ln):
            continue
        if re.match(r"^\d+\s*(분|시간|일|주|개월)$", ln):
            continue
        if ln.startswith("@"):
            continue
        keep.append(ln)
    text = " ".join(keep)
    return re.sub(r"\s+", " ", text).strip()[:400]


def send_telegram(items: list[dict], token: str, chat_id: str, max_send: int = 5) -> dict:
    if not token:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN 없음"}
    lines = [f"🛰️ 스레드 세무사 찾는 글 {len(items)}건 (PC)"]
    for i, it in enumerate(items[:max_send], 1):
        preview = (it.get("text") or "").split("\n")[0][:80]
        tag = " [직접]" if it.get("intent") == "direct" else ""
        lines.append(f"\n{i}. @{it['author']}{tag}\n{preview}\n{it['url']}")
    if len(items) > max_send:
        lines.append(f"\n… 외 {len(items) - max_send}건은 latest_threads_tax.json 참고")
    payload = {"chat_id": chat_id, "text": "\n".join(lines)[:3900], "disable_web_page_preview": True}
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read().decode("utf-8", "replace"))
        return {"ok": bool(out.get("ok")), "message_id": (out.get("result") or {}).get("message_id")}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def open_context(p, headless: bool):
    """전용 프로필로 Chrome(없으면 번들 Chromium) persistent context를 연다."""
    kwargs = dict(
        user_data_dir=str(PROFILE_DIR),
        headless=headless,
        locale="ko-KR",
        timezone_id="Asia/Seoul",
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled", "--lang=ko-KR"],
    )
    try:
        return p.chromium.launch_persistent_context(channel="chrome", **kwargs)
    except Exception as exc:
        log(f"[warn] 설치된 Chrome 실행 실패({exc}) -> Playwright Chromium으로 시도")
        return p.chromium.launch_persistent_context(**kwargs)


def do_login() -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = open_context(p, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.threads.com/", wait_until="domcontentloaded")
        print("\n열린 Chrome 창에서 @jeolsewang 계정으로 로그인하세요. 로그인 끝났으면 여기서 Enter: ", flush=True)
        try:
            input()
        except EOFError:
            time.sleep(60)
        ctx.close()
    print("로그인 세션을 저장했습니다:", PROFILE_DIR)
    return 0


def search_keyword(page, keyword: str, after_date: str) -> list[dict]:
    url = (
        "https://www.threads.com/search?"
        + urllib.parse.urlencode({"after_date": after_date, "q": keyword, "serp_type": "default"})
    )
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(random.randint(2500, 4000))
    # 결과가 늦게 뜨면 한 번 더 기다린다
    try:
        page.wait_for_selector('a[href*="/post/"]', timeout=8000)
    except Exception:
        pass
    for _ in range(2):
        page.mouse.wheel(0, 1400)
        page.wait_for_timeout(random.randint(1200, 2000))
    rows = page.evaluate(EXTRACT_JS) or []
    out = []
    for r in rows:
        c = canonical(r.get("href", ""))
        if not c:
            continue
        curl, author = c
        if author.lower() == OWN_HANDLE:
            continue
        text = clean_post_text(r.get("text", ""), author)
        combined = text
        if not TAX_RE.search(combined):
            continue
        out.append({
            "url": curl,
            "author": author,
            "text": text,
            "keyword": keyword,
            "source": "pc_playwright",
            "intent": "direct" if DIRECT_RE.search(combined) else "general",
        })
    return out


def run_once(args) -> int:
    from playwright.sync_api import sync_playwright

    keywords = [k.strip() for k in (args.keywords or "").split(",") if k.strip()] or DEFAULT_KEYWORDS
    after_date = (now_kst() - timedelta(days=2)).strftime("%Y-%m-%d")
    run_dt = now_kst()
    run_id = run_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    log(f"[start] run_id={run_id} after_date={after_date} keywords={len(keywords)}")

    collected: dict[str, dict] = {}
    with sync_playwright() as p:
        ctx = open_context(p, headless=not args.headful)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            for kw in keywords:
                try:
                    rows = search_keyword(page, kw, after_date)
                except Exception as exc:
                    log(f"[warn] '{kw}' 검색 실패: {exc}")
                    rows = []
                log(f"  '{kw}': {len(rows)}건")
                for it in rows:
                    if it["url"] not in collected:
                        collected[it["url"]] = it
                page.wait_for_timeout(random.randint(2500, 5000))
        finally:
            ctx.close()

    items = list(collected.values())
    log(f"[collected] {len(items)}건")

    state = load_json(SEEN_PATH, {"version": 1, "seen": {}})
    seen: dict = state.setdefault("seen", {})
    cutoff = run_dt - timedelta(days=45)
    for u in list(seen):
        try:
            if seen[u].get("first_seen") and datetime.fromisoformat(seen[u]["first_seen"]) < cutoff:
                seen.pop(u)
        except Exception:
            pass

    baseline = (not SEEN_PATH.exists() or not state.get("initialized")) and not args.no_baseline
    state["initialized"] = True
    if baseline:
        for it in items:
            seen[it["url"]] = {"first_seen": iso(run_dt), "keyword": it["keyword"], "text": it["text"][:120]}
        state["last_run_at"] = iso(run_dt)
        if not args.dry_run:
            save_json(SEEN_PATH, state)
        log(f"[baseline] 기존 {len(items)}건 기준선 저장 (알림 없음)")
        return 0

    fresh = [it for it in items if it["url"] not in seen]
    fresh.sort(key=lambda it: (0 if it["intent"] == "direct" else 1))
    batch = fresh[: args.max_new]
    log(f"[new] {len(fresh)}건 중 {len(batch)}건 처리")
    for i, it in enumerate(batch, 1):
        log(f"  {i}. [{it['intent']}] @{it['author']} ({it['keyword']}) {it['url']} :: {it['text'][:90]}")

    if args.dry_run:
        log("[dry-run] 저장/발송 생략")
        return 0

    state["last_run_at"] = iso(run_dt)
    if not batch:
        save_json(SEEN_PATH, state)
        log("[done] 새 글 없음 — latest_threads_tax.json 유지")
        return 0

    latest = {
        "version": 1,
        "run_id": run_id,
        "generated_at": iso(run_dt),
        "has_new": True,
        "new_count": len(batch),
        "remaining_unreported": max(0, len(fresh) - len(batch)),
        "items": [dict(it, found_at=iso(run_dt)) for it in batch],
        "source_status": {"pc_playwright": {"keywords": len(keywords), "found": len(items)}},
        "errors": [],
    }
    save_json(LATEST_PATH, latest)
    for it in batch:
        seen[it["url"]] = {"first_seen": iso(run_dt), "keyword": it["keyword"], "intent": it["intent"], "text": it["text"][:120]}
    state["last_new_at"] = iso(run_dt)
    save_json(SEEN_PATH, state)

    if not args.no_telegram:
        token = load_token()
        if token:
            res = send_telegram(batch, token, args.chat_id)
            log("[telegram] " + json.dumps(res, ensure_ascii=False))
        else:
            log("[telegram] 토큰 없음 -> 발송 생략 (telegram.env 또는 TELEGRAM_BOT_TOKEN 필요)")
    log(f"[done] latest_threads_tax.json 갱신 ({len(batch)}건)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="집 PC용 스레드 세무사 글 모니터")
    ap.add_argument("--login", action="store_true", help="로그인용 Chrome 창을 열고 세션 저장")
    ap.add_argument("--loop", action="store_true", help="계속 떠 있으며 interval 간격으로 반복")
    ap.add_argument("--interval", type=int, default=3600, help="반복 간격(초), 기본 3600")
    ap.add_argument("--dry-run", action="store_true", help="저장/발송 없이 결과만")
    ap.add_argument("--no-baseline", action="store_true", help="첫 실행에서도 찾은 글을 새 글로 보고")
    ap.add_argument("--no-telegram", action="store_true", help="텔레그램 발송 안 함")
    ap.add_argument("--headful", action="store_true", help="브라우저 창을 보이게")
    ap.add_argument("--max-new", type=int, default=10)
    ap.add_argument("--keywords", default="", help="쉼표 구분 키워드 (비우면 기본 목록)")
    ap.add_argument("--chat-id", default=TELEGRAM_CHAT_ID)
    args = ap.parse_args(argv)

    if args.login:
        return do_login()

    if not PROFILE_DIR.exists():
        log(f"[warn] 로그인 프로필이 없습니다({PROFILE_DIR}). 먼저 --login 으로 로그인하세요.")

    if not args.loop:
        return run_once(args)
    while True:
        try:
            run_once(args)
        except Exception as exc:
            log(f"[error] {type(exc).__name__}: {exc}")
        log(f"[wait] {args.interval}초 뒤 다시")
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
