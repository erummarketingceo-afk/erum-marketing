#!/usr/bin/env python3
"""스레드(@jeolsewang) 세무사 찾는 글 0토큰 모니터 — GitHub Actions용.

무료 검색 경로(Bing HTML/RSS, DuckDuckGo HTML, Google HTML, 선택 Serper)로
`site:threads.com <키워드>` 를 검색해 최근 스레드 글 링크(threads.com/@user/post/CODE)를
모은다. 처음 보는 글만 state/seen_threads_tax.json 에 기록하고,
새 글이 있으면 state/latest_threads_tax.json 을 갱신한다.

- latest_threads_tax.json 은 "새 글이 있을 때만" 다시 쓴다(run_id 가 바뀜).
  -> 바깥(check.sh)은 이 파일의 run_id/해시 변화만 보고 0토큰으로 깨어나면 된다.
- 텔레그램 발송은 기본 꺼짐. --send-telegram (또는 SEND_TELEGRAM=true) 일 때만
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID(기본 7870055402) 로 링크만 보낸다.
- 첫 실행(상태 파일 없음)은 기존 글을 새 글로 보고하지 않고 기준선(seen)만 저장한다.
  기준선 없이 알림을 받고 싶으면 --no-baseline.

외부 패키지 없이 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html as html_lib
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_KEYWORDS = [
    "세무법인",
    "세무상담",
    "세무사사무실",
    "세무사님",
    "기장",
    "청년창업세액감면",
    "세무사 추천",
    "세무사 구해요",
]

TAX_RE = re.compile(
    r"세무|세금|기장|부가세|부가가치세|종소세|종합소득세|법인세|상속세|증여세|양도세|양도소득세|"
    r"절세|세액감면|세무서|홈택스|경정청구|세무조사|원천세|소득세"
)
DIRECT_RE = re.compile(
    r"(세무사|세무법인|세무사님|세무사무소|세무회계)[^.!?\n]{0,25}"
    r"(추천|소개|구합니다|구해요|구해|찾아요|찾습니다|찾는|선임|바꾸|변경|어디|있나요|있을까|없을까|계신가요|계실까)"
    r"|(세무사|세무법인)[^.!?\n]{0,10}(상담\s*(받|원|하고|가능|문의))"
)

THREADS_URL_RE = re.compile(
    r"https?://(?:www\.)?threads\.(?:com|net)/(@[A-Za-z0-9_.]+)/post/([A-Za-z0-9_-]+)"
)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
HTTP_TIMEOUT = 25


def log(msg: str) -> None:
    print(msg, flush=True)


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
    except Exception as exc:  # 깨진 상태 파일은 백업 후 새로 시작
        log(f"[warn] 상태 파일 읽기 실패 {path}: {exc}")
        try:
            path.replace(path.with_suffix(path.suffix + ".broken"))
        except Exception:
            pass
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    tmp.replace(path)


def http_get(url: str, headers: dict | None = None, data: bytes | None = None, timeout: int = HTTP_TIMEOUT):
    req = urllib.request.Request(url, data=data, headers={**HEADERS, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, resp.read().decode(charset, "replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        return exc.code, body


class EngineBlocked(Exception):
    """검색 엔진이 봇 차단/캡차로 응답했다."""


# ------------------------------------------------------------------ 파싱 유틸


def clean_text(raw: str, limit: int = 400) -> str:
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def canonical_threads_url(url: str) -> tuple[str, str, str] | None:
    """threads 글 URL이면 (canonical_url, author, post_code) 를 돌려준다."""
    if not url:
        return None
    url = html_lib.unescape(url.strip())
    m = THREADS_URL_RE.search(url)
    if not m:
        return None
    author = m.group(1).lstrip("@")
    code = m.group(2)
    return f"https://www.threads.com/@{author}/post/{code}", author, code


def decode_bing_redirect(href: str) -> str:
    """Bing ck/a 리다이렉트 링크면 실제 대상 URL을 꺼낸다."""
    if "bing.com/ck/a" not in href:
        return href
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
        u = (qs.get("u") or [""])[0]
        if u.startswith("a1"):
            raw = u[2:]
            raw += "=" * (-len(raw) % 4)
            return base64.urlsafe_b64decode(raw).decode("utf-8", "replace")
    except Exception:
        pass
    return href


def make_item(url: str, title: str, snippet: str, keyword: str, source: str) -> dict | None:
    found = canonical_threads_url(url)
    if not found:
        return None
    canon, author, code = found
    text = clean_text(snippet) or clean_text(title)
    title_clean = clean_text(title, 200)
    combined = f"{title_clean} {text}"
    return {
        "url": canon,
        "author": author,
        "post_code": code,
        "title": title_clean,
        "text": text,
        "keyword": keyword,
        "source": source,
        "intent": "direct" if DIRECT_RE.search(combined) else "general",
        "is_tax_related": bool(TAX_RE.search(combined)),
    }


# ------------------------------------------------------------------ 검색 엔진


def _bing_headers():
    return {"Referer": "https://www.bing.com/"}


def _proxy_get(target_url: str, timeout: int = 12):
    """무료 CORS 프록시(allorigins)를 거쳐 다른 IP로 검색 페이지를 받는다."""
    url = "https://api.allorigins.win/raw?url=" + urllib.parse.quote(target_url, safe="")
    return http_get(url, timeout=timeout)


def search_bing_html(query: str, freshness: str | None = "ez5_2", plain: bool = False, proxy: bool = False) -> list[dict]:
    if plain:
        qs = {"q": query, "count": "30"}
    else:
        qs = {"q": query, "count": "30", "setlang": "ko", "cc": "KR"}
        if freshness:
            qs["filters"] = f'ex1:"{freshness}"'
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(qs)
    status, body = (_proxy_get(url) if proxy else http_get(url, headers=_bing_headers()))
    if status in (403, 429) or "마지막 한 단계" in body or "b_captcha" in body:
        raise EngineBlocked(f"bing_html status={status}")
    if status != 200:
        raise EngineBlocked(f"bing_html status={status}")
    out = []
    for block in body.split('<li class="b_algo')[1:]:
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        href = decode_bing_redirect(html_lib.unescape(m.group(1)))
        title = clean_text(m.group(2), 200)
        sm = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = clean_text(sm.group(1)) if sm else ""
        out.append({"url": href, "title": title, "snippet": snippet})
    return out


def search_bing_plain(query: str) -> list[dict]:
    return search_bing_html(query, freshness=None, plain=True)


def search_bing_proxy(query: str) -> list[dict]:
    return search_bing_html(query, freshness=None, plain=True, proxy=True)


def search_bing_rss(query: str, freshness: str | None = "ez5_2") -> list[dict]:
    qs = {"q": query, "format": "rss", "count": "30", "setlang": "ko"}
    if freshness:
        qs["filters"] = f'ex1:"{freshness}"'
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(qs)
    status, body = http_get(url, headers=_bing_headers())
    if status != 200:
        raise EngineBlocked(f"bing_rss status={status}")
    try:
        root = ET.fromstring(body.encode("utf-8"))
    except ET.ParseError as exc:
        raise EngineBlocked(f"bing_rss xml error: {exc}")
    out = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        title = clean_text(item.findtext("title") or "", 200)
        desc = clean_text(item.findtext("description") or "")
        out.append({"url": link, "title": title, "snippet": desc})
    return out


def search_ddg_html(query: str, df: str = "w") -> list[dict]:
    """df: d=하루, w=일주일, m=한 달."""
    data = urllib.parse.urlencode({"q": query, "df": df, "kl": "kr-ko"}).encode()
    status, body = http_get("https://html.duckduckgo.com/html/", data=data)
    low = body.lower()
    if status != 200 or "anomaly" in low or "challenge" in low:
        raise EngineBlocked(f"ddg_html status={status}")
    out = []
    for m in re.finditer(r'<a[^>]*class="result__a"[^>]*>(.*?)</a>', body, re.S):
        tag = m.group(0)
        hm = re.search(r'href="([^"]+)"', tag)
        if not hm:
            continue
        href = html_lib.unescape(hm.group(1))
        if "uddg=" in href:
            try:
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
                href = (qs.get("uddg") or [href])[0]
            except Exception:
                pass
        title = clean_text(m.group(1), 200)
        tail = body[m.end(): m.end() + 1200]
        sm = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', tail, re.S)
        snippet = clean_text(sm.group(1)) if sm else ""
        out.append({"url": href, "title": title, "snippet": snippet})
    return out


def search_ddg_lite(query: str) -> list[dict]:
    data = urllib.parse.urlencode({"q": query, "kl": "kr-ko"}).encode()
    status, body = http_get("https://lite.duckduckgo.com/lite/", data=data)
    low = body.lower()
    if status != 200 or "anomaly" in low or "challenge" in low:
        raise EngineBlocked(f"ddg_lite status={status}")
    out = []
    for m in re.finditer(r'<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        href = html_lib.unescape(m.group(1))
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
            href = (qs.get("uddg") or [href])[0]
        out.append({"url": href, "title": clean_text(m.group(2), 200), "snippet": ""})
    return out


def search_google_html(query: str, proxy: bool = False) -> list[dict]:
    qs = {"q": query, "num": "20", "hl": "ko", "gl": "kr", "tbs": "qdr:w", "pws": "0"}
    url = "https://www.google.com/search?" + urllib.parse.urlencode(qs)
    status, body = (_proxy_get(url) if proxy else http_get(url))
    if status in (403, 429) or "enablejs" in body or "/sorry/" in body or "captcha" in body.lower():
        raise EngineBlocked(f"google_html status={status}")
    if status != 200:
        raise EngineBlocked(f"google_html status={status}")
    out = []
    seen = set()
    for m in re.finditer(r'href="(?:/url\?q=|/url\?esrc=[^"]*?q=)?(https?://[^"&]+)', body):
        href = urllib.parse.unquote(html_lib.unescape(m.group(1)))
        if href in seen:
            continue
        seen.add(href)
        out.append({"url": href, "title": "", "snippet": ""})
    return out


def search_google_proxy(query: str) -> list[dict]:
    return search_google_html(query, proxy=True)


def search_serper(query: str) -> list[dict]:
    key = os.environ.get("SERPER_API_KEY", "").strip()
    if not key:
        raise EngineBlocked("serper: SERPER_API_KEY 없음")
    payload = json.dumps({"q": query, "num": 10, "gl": "kr", "hl": "ko", "tbs": "qdr:w"}).encode()
    req = urllib.request.Request(
        "https://google.serper.dev/search",
        data=payload,
        headers={"X-API-KEY": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        raise EngineBlocked(f"serper HTTP {exc.code}: {body}")
    except Exception as exc:
        raise EngineBlocked(f"serper error: {exc}")
    out = []
    for item in data.get("organic", []) or []:
        out.append({
            "url": item.get("link", ""),
            "title": clean_text(item.get("title", ""), 200),
            "snippet": clean_text(item.get("snippet", "")),
        })
    return out


ENGINES = [
    ("threads_api", None),  # 아래에서 정의
    ("bing_html", search_bing_html),
    ("bing_plain", search_bing_plain),
    ("bing_rss", search_bing_rss),
    ("ddg_html", search_ddg_html),
    ("ddg_lite", search_ddg_lite),
    ("bing_proxy", search_bing_proxy),
    ("google_html", search_google_html),
    ("google_proxy", search_google_proxy),
    ("serper", search_serper),
]
ENGINE_FUNCS = dict(ENGINES)
DEFAULT_ENGINE_ORDER = "serper,threads_api,bing_html,bing_plain,bing_rss,ddg_html,ddg_lite,bing_proxy,google_html,google_proxy"


# ------------------------------------------------------------------ Meta Threads 공식 API (키워드 검색)
# threads_watch 가 쓰는 @tooth_bae 앱 토큰(threads_watch/token.json, TELEGRAM_BOT_TOKEN 키로 복호화)을
# 그대로 쓴다. 앱에 threads_keyword_search 권한이 있어야 동작한다. 0비용.
THREADS_GRAPH = "https://graph.threads.com/v1.0"
_THREADS_TOKEN_CACHE: dict = {}


def _threads_key_hex() -> str:
    key_hex = os.environ.get("THREADS_TOKEN_KEY", "").strip()
    if key_hex:
        return key_hex
    tg = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if tg:
        return hmac.new(b"threads-watch-token-key-v1", tg.encode("utf-8"), hashlib.sha256).hexdigest()
    return ""


def load_threads_access_token() -> str:
    if "token" in _THREADS_TOKEN_CACHE:
        return _THREADS_TOKEN_CACHE["token"]
    env_token = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    if env_token:
        _THREADS_TOKEN_CACHE["token"] = env_token
        return env_token
    token_path = Path(os.environ.get("THREADS_TOKEN_FILE", str(REPO_ROOT / "threads_watch" / "token.json")))
    blob = load_json(token_path, {})
    key_hex = _threads_key_hex()
    if not blob.get("ct") or not key_hex:
        raise EngineBlocked("threads_api: 토큰/키 없음 (threads_watch/token.json, TELEGRAM_BOT_TOKEN)")
    raw = bytes.fromhex(key_hex.strip())
    enc_key = hmac.new(raw, b"threads-token-enc", hashlib.sha256).hexdigest()
    mac_key = hmac.new(raw, b"threads-token-mac", hashlib.sha256).digest()
    expected = hmac.new(mac_key, f"{blob['iv']}.{blob['ct']}".encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, blob["mac"]):
        raise EngineBlocked("threads_api: token.json 서명 불일치")
    proc = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-K", enc_key, "-iv", blob["iv"], "-nosalt"],
        input=base64.b64decode(blob["ct"]),
        capture_output=True,
        check=True,
    )
    token = proc.stdout.decode("utf-8").strip()
    _THREADS_TOKEN_CACHE["token"] = token
    return token


def search_threads_api(query: str) -> list[dict]:
    """Meta 공식 keyword_search(RECENT). query 예: 'site:threads.com 세무법인' -> '세무법인'."""
    kw = re.sub(r"^\s*site:\s*threads\.(?:com|net)\s*", "", query, flags=re.I).strip().strip('"')
    token = load_threads_access_token()
    params = {
        "q": kw,
        "search_type": "RECENT",
        "limit": "50",
        "fields": "id,text,username,permalink,timestamp,media_type",
        "access_token": token,
    }
    url = f"{THREADS_GRAPH}/keyword_search?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise EngineBlocked(f"threads_api HTTP {exc.code}: {body}")
    except Exception as exc:
        raise EngineBlocked(f"threads_api error: {exc}")
    out = []
    for post in data.get("data", []) or []:
        text = post.get("text") or ""
        out.append({
            "url": post.get("permalink") or "",
            "title": clean_text(text.splitlines()[0] if text else "", 120),
            "snippet": clean_text(text, 400),
            "published": post.get("timestamp") or "",
            "author_hint": post.get("username") or "",
        })
    return out


ENGINE_FUNCS["threads_api"] = search_threads_api


# ------------------------------------------------------------------ 수집


def collect(
    keywords: list[str],
    engine_order: list[str],
    fresh_only: bool = True,
    sleep_s: float = 1.2,
    debug: bool = False,
) -> tuple[list[dict], list[dict], dict]:
    """키워드별로 엔진을 순서대로 시도해 스레드 글 후보를 모은다.

    반환: (items, errors, engine_stats)
    """
    items: dict[str, dict] = {}
    errors: list[dict] = []
    stats: dict[str, dict] = {name: {"calls": 0, "raw": 0, "threads_posts": 0, "blocked": 0} for name, _ in ENGINES}
    # 이번 실행에서 잘 되는 엔진을 맨 앞으로 올린다.
    order = [e for e in engine_order if e in ENGINE_FUNCS]

    for kw in keywords:
        query = f"site:threads.com {kw}"
        got_for_kw = 0
        for ename in order:
            fn = ENGINE_FUNCS[ename]
            stats[ename]["calls"] += 1
            try:
                if ename in ("bing_html", "bing_rss") and not fresh_only:
                    raw = fn(query, None)
                elif ename == "ddg_html" and not fresh_only:
                    raw = fn(query, "m")
                else:
                    raw = fn(query)
            except EngineBlocked as exc:
                stats[ename]["blocked"] += 1
                errors.append({"keyword": kw, "engine": ename, "error": str(exc)[:200]})
                log(f"[blocked] {ename} '{kw}': {exc}")
                continue
            except Exception as exc:  # 네트워크 오류 등
                stats[ename]["blocked"] += 1
                errors.append({"keyword": kw, "engine": ename, "error": f"{type(exc).__name__}: {exc}"[:200]})
                log(f"[error] {ename} '{kw}': {exc}")
                continue
            stats[ename]["raw"] += len(raw)
            n_kw = 0
            for r in raw:
                item = make_item(r.get("url", ""), r.get("title", ""), r.get("snippet", ""), kw, ename)
                if not item or not item["is_tax_related"]:
                    continue
                n_kw += 1
                stats[ename]["threads_posts"] += 1
                if item["url"] not in items:
                    items[item["url"]] = item
                    if r.get("published"):
                        items[item["url"]]["published"] = r["published"]
            got_for_kw += n_kw
            if debug and n_kw == 0 and raw:
                sample = " | ".join((r.get("url") or "")[:110] for r in raw[:4])
                log(f"[debug] {ename} '{kw}' raw {len(raw)}건, threads 0건 -> {sample}")
            if n_kw > 0:
                # 이 엔진이 이번에 먹혔다 -> 다음 키워드에서도 1순위로
                order.remove(ename)
                order.insert(0, ename)
                break
            time.sleep(sleep_s + random.random() * 0.8)
        if got_for_kw == 0:
            log(f"[none] '{kw}' -> 0건")
        else:
            log(f"[ok] '{kw}' -> {got_for_kw}건")
        time.sleep(sleep_s)
    return list(items.values()), errors, stats


# ------------------------------------------------------------------ 텔레그램


def send_telegram(items: list[dict], token: str, chat_id: str, max_send: int = 5) -> dict:
    if not token:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN 없음"}
    lines = [f"🛰️ 스레드 세무사 찾는 글 {len(items)}건"]
    for i, it in enumerate(items[:max_send], 1):
        preview = (it.get("text") or it.get("title") or "").replace("\n", " ").strip()
        if len(preview) > 80:
            preview = preview[:80] + "…"
        tag = " [직접]" if it.get("intent") == "direct" else ""
        lines.append(f"\n{i}. @{it['author']}{tag}\n{preview}\n{it['url']}")
    if len(items) > max_send:
        lines.append(f"\n… 외 {len(items) - max_send}건은 state/latest_threads_tax.json 참고")
    text = "\n".join(lines)[:3900]
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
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


# ------------------------------------------------------------------ 메인


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="스레드 세무사 글 0토큰 모니터")
    ap.add_argument("--dry-run", action="store_true", help="상태 저장/텔레그램 없이 결과만 출력")
    ap.add_argument("--send-telegram", action="store_true", help="새 글을 텔레그램으로도 발송")
    ap.add_argument("--max-new", type=int, default=int(os.environ.get("MAX_NEW_PER_RUN", "10")),
                    help="한 실행에서 새 글로 처리할 최대 건수(알림 폭탄 방지)")
    ap.add_argument("--keywords", default=os.environ.get("TAX_MONITOR_KEYWORDS", ""),
                    help="쉼표로 구분한 검색 키워드 (비우면 기본 목록)")
    ap.add_argument("--engines", default=os.environ.get("TAX_MONITOR_ENGINES", DEFAULT_ENGINE_ORDER),
                    help="시도할 검색 엔진 순서")
    ap.add_argument("--seen", default=os.environ.get("SEEN_PATH", str(REPO_ROOT / "state" / "seen_threads_tax.json")))
    ap.add_argument("--latest", default=os.environ.get("LATEST_PATH", str(REPO_ROOT / "state" / "latest_threads_tax.json")))
    ap.add_argument("--no-baseline", action="store_true", help="첫 실행에서도 찾은 글을 새 글로 보고")
    ap.add_argument("--no-fresh", action="store_true", help="검색 엔진 최근(7일) 필터를 끈다")
    ap.add_argument("--sleep", type=float, default=1.2)
    args = ap.parse_args(argv)

    keywords = [k.strip() for k in (args.keywords or "").split(",") if k.strip()] or DEFAULT_KEYWORDS
    engine_order = [e.strip() for e in args.engines.split(",") if e.strip() in ENGINE_FUNCS]
    # Meta Threads 공식 keyword_search(무료)를 항상 1순위로 먼저 시도한다(환경변수로 끌 수 있음).
    if "threads_api" not in engine_order and os.environ.get("THREADS_API_DISABLED", "").lower() not in ("1", "true"):
        pos = 1 if (engine_order and engine_order[0] == "serper") else 0
        engine_order.insert(pos, "threads_api")
    seen_path = Path(args.seen)
    latest_path = Path(args.latest)

    run_dt = now_kst()
    run_id = run_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    log(f"[start] run_id={run_id} keywords={len(keywords)} engines={engine_order}")

    items, errors, stats = collect(
        keywords, engine_order, fresh_only=not args.no_fresh, sleep_s=args.sleep, debug=args.dry_run
    )
    log("[collected] " + json.dumps({"found": len(items), "stats": stats, "errors": len(errors)}, ensure_ascii=False))

    state = load_json(seen_path, {"version": 1, "seen": {}})
    seen: dict = state.setdefault("seen", {})
    # 기준선은 "상태 파일을 처음 쓸 때 딱 한 번"만. 검색이 0건인 날에도 다음에 처음 찾은 글이 묻히지 않게.
    baseline = (not seen_path.exists() or not state.get("initialized")) and not args.no_baseline
    state["initialized"] = True

    # 오래된 기록은 45일 뒤 정리
    cutoff = run_dt - timedelta(days=45)
    for u in list(seen):
        ts = seen[u].get("first_seen")
        try:
            if ts and datetime.fromisoformat(ts) < cutoff:
                seen.pop(u)
        except Exception:
            pass

    if baseline:
        for it in items:
            seen[it["url"]] = {"first_seen": iso(run_dt), "keyword": it["keyword"], "text": it["text"][:120]}
        state["last_run_at"] = iso(run_dt)
        if not args.dry_run:
            save_json(seen_path, state)
        log(f"[baseline] 기존 {len(items)}건을 기준선으로 저장 (알림 없음)")
        return 0

    fresh = [it for it in items if it["url"] not in seen]
    # 직접 찾는 글(direct)을 먼저
    fresh.sort(key=lambda it: (0 if it["intent"] == "direct" else 1))
    batch = fresh[: max(0, args.max_new)]

    log(f"[new] {len(fresh)}건 중 {len(batch)}건 처리")
    for i, it in enumerate(batch, 1):
        log(f"  {i}. [{it['intent']}] @{it['author']} ({it['source']}/{it['keyword']}) {it['url']} :: {it['text'][:90]}")

    if args.dry_run:
        log("[dry-run] 상태 저장/텔레그램 생략")
        return 0

    if not batch:
        state["last_run_at"] = iso(run_dt)
        state["last_check_at"] = iso(run_dt)
        save_json(seen_path, state)
        log("[done] 새 글 없음 — latest_threads_tax.json 은 그대로 둔다")
        return 0

    latest = {
        "version": 1,
        "run_id": run_id,
        "generated_at": iso(run_dt),
        "has_new": True,
        "new_count": len(batch),
        "remaining_unreported": max(0, len(fresh) - len(batch)),
        "items": [
            {
                "url": it["url"],
                "author": it["author"],
                "text": it["text"],
                "title": it["title"],
                "keyword": it["keyword"],
                "source": it["source"],
                "intent": it["intent"],
                "published": it.get("published", ""),
                "found_at": iso(run_dt),
            }
            for it in batch
        ],
        "source_status": {k: {"calls": v["calls"], "threads_posts": v["threads_posts"], "blocked": v["blocked"]} for k, v in stats.items()},
        "errors": errors[:20],
    }
    save_json(latest_path, latest)
    for it in batch:
        seen[it["url"]] = {"first_seen": iso(run_dt), "keyword": it["keyword"], "intent": it["intent"], "text": it["text"][:120]}
    state["last_run_at"] = iso(run_dt)
    state["last_new_at"] = iso(run_dt)
    save_json(seen_path, state)

    send = args.send_telegram or os.environ.get("SEND_TELEGRAM", "").strip().lower() in ("1", "true", "yes")
    if send:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "7870055402").strip() or "7870055402"
        res = send_telegram(batch, token, chat_id)
        log("[telegram] " + json.dumps(res, ensure_ascii=False))
        if not res.get("ok"):
            return 3
    log(f"[done] latest_threads_tax.json 갱신 ({len(batch)}건)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
