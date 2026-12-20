"""365온결치과 스레드(@tooth_bae) 댓글 점검 및 보고 파일 저장.

- Meta 공식 Threads API(graph.threads.com)로 @tooth_bae의 글과 댓글을 읽는다.
- 하루 한 번 GitHub Actions 에서 실행된다.
- ① 미답변 원댓글: @tooth_bae 글에 달린 원댓글 중, 그 댓글 아래에 우리 답글이
  하나도 없는 댓글
- ② 내 답글 밑 추가 대댓글: 우리가 단 답글에 상대가 새로 단 답글(하위에 우리
  답글이 또 달려 있으면 이미 응대한 것으로 본다)
을 찾아 게시글·내 답글·상대 댓글 원문·작성자·링크를 threads_watch/latest_report.json
과 latest_report.md 에 저장한다(하루 한 번 최신 보고로 덮어씀).
이미 보고한 댓글은 state.json 에 기록해 다시 보고하지 않는다.

텔레그램 발송은 기본으로 하지 않는다. --telegram 를 준 실행에서만 발송한다.

장기 액세스 토큰은 token.json 에 암호화해 두고, 30일이 지나면 refresh 로
자동 갱신해 다시 기록한다. 암호화 키는 환경변수 THREADS_TOKEN_KEY 가 있으면
그것을, 없으면 저장소 시크릿 TELEGRAM_BOT_TOKEN 에서 파생한 값을 쓴다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
GRAPH = "https://graph.threads.com/v1.0"
TELEGRAM_LIMIT = 4000
REFRESH_AFTER_DAYS = 30
HTTP_TIMEOUT = 30

POST_FIELDS = (
    "id,media_type,media_product_type,permalink,username,text,timestamp,"
    "shortcode,has_replies,reply_audience"
)
REPLY_FIELDS = (
    "id,media_type,permalink,username,text,timestamp,shortcode,has_replies,"
    "root_post,replied_to,is_reply,is_reply_owned_by_me,hide_status"
)
# 숨김 처리된 댓글은 응대 대상으로 보지 않는다.
HIDDEN_STATUS = {"HIDDEN", "BLOCKED"}

LOG = logging.getLogger("threads_watch")


# ---------------------------------------------------------------- 파일/토큰


def load_json(path: Path, default: dict | None = None) -> dict:
    if not path.exists():
        return dict(default or {})
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict, indent: int = 1, sort_keys: bool = False) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent, sort_keys=sort_keys)
        f.write("\n")
    tmp.replace(path)


def _token_keys(key_hex: str) -> tuple[str, bytes]:
    raw = bytes.fromhex(key_hex.strip())
    if len(raw) < 16:
        raise ValueError("토큰 암호화 키 값이 너무 짧습니다(16바이트 이상 필요).")
    enc_key = hmac.new(raw, b"threads-token-enc", hashlib.sha256).hexdigest()
    mac_key = hmac.new(raw, b"threads-token-mac", hashlib.sha256).digest()
    return enc_key, mac_key


def get_key_hex() -> str:
    """토큰 암호화 키. THREADS_TOKEN_KEY 가 없으면 TELEGRAM_BOT_TOKEN 에서 파생한다.

    GitHub Actions 에서 새 시크릿을 추가하지 않고 이미 있는 텔레그램 봇 토큰
    시크릿으로 같은 키를 만들 수 있게 한 것이다.
    """
    key_hex = os.environ.get("THREADS_TOKEN_KEY", "").strip()
    if key_hex:
        return key_hex
    tg = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if tg:
        return hmac.new(
            b"threads-watch-token-key-v1", tg.encode("utf-8"), hashlib.sha256
        ).hexdigest()
    raise SystemExit("토큰 암호화 키가 없습니다. TELEGRAM_BOT_TOKEN 또는 THREADS_TOKEN_KEY 가 필요합니다.")


def encrypt_token(token: str, key_hex: str) -> dict:
    """토큰을 AES-256-CBC 로 암호화하고 HMAC-SHA256 으로 서명한 blob 을 만든다."""
    enc_key, mac_key = _token_keys(key_hex)
    iv = os.urandom(16).hex()
    proc = subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-K", enc_key, "-iv", iv, "-nosalt"],
        input=token.encode("utf-8"),
        capture_output=True,
        check=True,
    )
    ct = base64.b64encode(proc.stdout).decode("ascii")
    mac = hmac.new(mac_key, f"{iv}.{ct}".encode("ascii"), hashlib.sha256).hexdigest()
    return {"v": 1, "iv": iv, "ct": ct, "mac": mac}


def decrypt_token(blob: dict, key_hex: str) -> str:
    """encrypt_token 이 만든 blob 을 복호화한다. 서명이 다르면 오류."""
    if blob.get("v") != 1 or not blob.get("iv") or not blob.get("ct") or not blob.get("mac"):
        raise ValueError("token.json 형식이 올바르지 않습니다.")
    enc_key, mac_key = _token_keys(key_hex)
    expected = hmac.new(
        mac_key, f"{blob['iv']}.{blob['ct']}".encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, blob["mac"]):
        raise ValueError("token.json 서명이 맞지 않습니다(키 또는 파일 손상).")
    proc = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-K", enc_key, "-iv", blob["iv"], "-nosalt"],
        input=base64.b64decode(blob["ct"]),
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8").strip()


# ---------------------------------------------------------------- Threads API


class ThreadsAPIError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _request_json(url: str, data: bytes | None = None, method: str = "GET") -> dict:
    req = urllib.request.Request(url, data=data, method=method)
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                body = resp.read().decode("utf-8")
            return json.loads(body)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except Exception:
                payload = {}
            err = payload.get("error") or {}
            message = err.get("message") or f"HTTP {exc.code}"
            code = err.get("code")
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                last_exc = ThreadsAPIError(message, code)
                time.sleep(2 + attempt * 3)
                continue
            raise ThreadsAPIError(message, code)
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = ThreadsAPIError(f"네트워크 오류: {exc}")
            if attempt < 2:
                time.sleep(2 + attempt * 3)
                continue
            raise last_exc
    raise last_exc or ThreadsAPIError("응답 실패")


def api_get(token: str, path: str, params: dict | None = None) -> dict:
    """GET {GRAPH}/{path}. 오류 메시지에 토큰/URL 을 남기지 않는다."""
    query = dict(params or {})
    query["access_token"] = token
    url = f"{GRAPH}/{path.lstrip('/')}?{urllib.parse.urlencode(query)}"
    try:
        return _request_json(url)
    except ThreadsAPIError as exc:
        raise ThreadsAPIError(f"{path}: {exc}", exc.code) from None


def api_post(token: str, path: str, fields: dict) -> dict:
    body = dict(fields)
    body["access_token"] = token
    data = urllib.parse.urlencode(body).encode("utf-8")
    url = f"{GRAPH}/{path.lstrip('/')}"
    try:
        return _request_json(url, data=data, method="POST")
    except ThreadsAPIError as exc:
        raise ThreadsAPIError(f"{path}: {exc}", exc.code) from None


def paged_get(
    token: str, path: str, params: dict | None = None, max_pages: int = 60
) -> list[dict]:
    """Threads API 의 cursor 페이지를 끝까지 읽어 data 목록을 합친다."""
    items: list[dict] = []
    after: str | None = None
    base = dict(params or {})
    base.setdefault("limit", 100)
    for _ in range(max_pages):
        query = dict(base)
        if after:
            query["after"] = after
        payload = api_get(token, path, query)
        batch = payload.get("data") or []
        items.extend(batch)
        paging = payload.get("paging") or {}
        cursors = paging.get("cursors") or {}
        nxt = paging.get("next")
        after = cursors.get("after")
        if not nxt or not after or not batch:
            break
        time.sleep(0.15)
    return items


def refresh_long_lived_token(token: str) -> tuple[str, int | None]:
    """장기 토큰을 갱신한다(토큰 발급 24시간 이후, 만료 전에만 가능)."""
    query = urllib.parse.urlencode({"grant_type": "th_refresh_token", "access_token": token})
    url = f"https://graph.threads.com/refresh_access_token?{query}"
    payload = _request_json(url)
    new_token = payload.get("access_token")
    if not new_token:
        raise ThreadsAPIError("refresh 응답에 access_token 이 없습니다.")
    return new_token, payload.get("expires_in")


# ---------------------------------------------------------------- 댓글 분류


def is_owned(item: dict, me_username: str) -> bool:
    """이 댓글/답글이 @tooth_bae(우리 계정)가 쓴 것인지."""
    if item.get("is_reply_owned_by_me") is True:
        return True
    if item.get("is_reply_owned_by_me") is False:
        return False
    return (item.get("username") or "").lower() == me_username.lower()


def _parent_id(item: dict, root_id: str) -> str:
    replied = item.get("replied_to") or {}
    if isinstance(replied, dict) and replied.get("id"):
        return str(replied["id"])
    return root_id


def _is_hidden(item: dict) -> bool:
    return str(item.get("hide_status") or "").upper() in HIDDEN_STATUS


def classify_conversation(
    post: dict, items: list[dict], me_username: str
) -> tuple[list[dict], list[dict]]:
    """게시글 하나의 대화를 읽어 (미답변 원댓글 목록, 내 답글 밑 미응대 대댓글 목록)을 돌려준다."""
    root_id = str(post["id"])
    by_id: dict[str, dict] = {str(it["id"]): it for it in items if it.get("id")}
    children: dict[str, list[str]] = {}
    for it in items:
        node_id = str(it.get("id") or "")
        if not node_id:
            continue
        children.setdefault(_parent_id(it, root_id), []).append(node_id)

    owned: dict[str, bool] = {i: is_owned(it, me_username) for i, it in by_id.items()}

    def has_owned_reply_below(node_id: str) -> bool:
        """node_id 아래(자식부터)에 우리 답글이 하나라도 있는지."""
        stack = list(children.get(node_id, []))
        seen: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in by_id:
                continue
            seen.add(cur)
            if owned.get(cur):
                return True
            stack.extend(children.get(cur, []))
        return False

    unanswered: list[dict] = []
    followups: list[dict] = []

    for node_id, it in by_id.items():
        if owned.get(node_id) or _is_hidden(it):
            continue
        parent = _parent_id(it, root_id)
        if parent == root_id:
            # 원댓글(최상위). 아래에 우리 답글이 없으면 미답변.
            if not has_owned_reply_below(node_id):
                unanswered.append(it)
        elif owned.get(parent):
            # 우리 답글에 직접 달린 대댓글. 아래에 우리 답글이 또 없으면 미응대.
            if not has_owned_reply_below(node_id):
                followups.append({**it, "_parent_reply": by_id.get(parent)})

    unanswered.sort(key=lambda x: x.get("timestamp") or "")
    followups.sort(key=lambda x: x.get("timestamp") or "")
    return unanswered, followups


# ---------------------------------------------------------------- 스캔


def scan(
    token: str,
    state: dict,
    me: dict,
    full_report: bool = False,
) -> dict:
    """모든 글과 우리 답글을 훑어 보고 대상(새 항목)과 현황을 모은다."""
    me_username = me.get("username") or ""
    me_id = str(me.get("id") or "me")
    reported: dict = state.setdefault("reported", {})

    posts = paged_get(token, f"{me_id}/threads", {"fields": POST_FIELDS})

    errors: list[str] = []
    all_unanswered: list[dict] = []
    all_followups: list[dict] = []
    checked = 0

    for post in posts:
        post_id = str(post.get("id") or "")
        if not post_id:
            continue
        # has_replies 가 명시적으로 false 인 글만 건너뛴다(필드 누락 시엔 확인).
        if post.get("has_replies") is False:
            continue
        try:
            items = paged_get(token, f"{post_id}/conversation", {"fields": REPLY_FIELDS})
        except ThreadsAPIError as exc:
            LOG.warning("게시글 %s 댓글 확인 실패: %s", post_id, exc)
            errors.append(f"게시글 {post_id} 댓글 확인 실패: {exc}")
            continue
        checked += 1
        time.sleep(0.15)
        unanswered, followups = classify_conversation(post, items, me_username)
        for c in unanswered:
            all_unanswered.append({"post": post, "comment": c, "my_reply": None})
        for c in followups:
            all_followups.append({"post": post, "comment": c, "my_reply": c.get("_parent_reply")})

    # 참고: 다른 사람 글에 단 내 답글 밑 대댓글은 Threads API(threads_read_replies)로
    # 조회되지 않는다. /{reply_id}/replies 가 빈 data 를 돌려주므로 이 점검에서는
    # 우리 글이 아닌 곳의 추가 대댓글은 잡지 못한다(내 글 기준만 확인).

    # 새 항목만 = reported 에 없는 것. full_report 면 현재 미해결 전체.
    def unseen(item: dict) -> bool:
        cid = str(item["comment"].get("id") or "")
        return full_report or cid not in reported

    new_unanswered = [x for x in all_unanswered if unseen(x)]
    new_followups = [x for x in all_followups if unseen(x)]

    return {
        "posts_scanned": len(posts),
        "conversations_checked": checked,
        "errors": errors,
        "new_unanswered": new_unanswered,
        "new_followups": new_followups,
        "total_unanswered": len(all_unanswered),
        "total_followups": len(all_followups),
    }


# ---------------------------------------------------------------- 보고문


SPACE_RE = re.compile(r"\s+")


def shorten(text: str | None, limit: int | None) -> str:
    t = SPACE_RE.sub(" ", text or "").strip()
    if limit is None or len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


def fmt_time(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z").astimezone(KST)
    except ValueError:
        try:
            dt = datetime.fromisoformat(ts).astimezone(KST)
        except ValueError:
            return ""
    return f"{dt.month}.{dt.day} {dt.hour:02d}:{dt.minute:02d}"


def post_link(post: dict, me_username: str) -> str:
    link = (post.get("permalink") or "").strip()
    if link:
        return link
    shortcode = post.get("shortcode") or ""
    username = post.get("username") or me_username
    if shortcode:
        return f"https://www.threads.com/@{username}/post/{shortcode}"
    return ""


def comment_link(item: dict) -> str:
    link = (item.get("permalink") or "").strip()
    if link:
        return link
    shortcode = item.get("shortcode") or ""
    username = item.get("username") or ""
    if shortcode and username:
        return f"https://www.threads.com/@{username}/post/{shortcode}"
    return ""


def post_title(post: dict, me_username: str) -> str:
    text = shorten(post.get("text"), 60)
    if text:
        return f"“{text}”"
    media = post.get("media_type") or "IMAGE"
    if media == "CAROUSEL_ALBUM":
        media = "여러 장 사진"
    elif media == "VIDEO":
        media = "영상"
    elif media == "IMAGE":
        media = "사진"
    return f"(본문 없음, {media})"


def comment_text(item: dict, limit: int = 300) -> str:
    text = shorten(item.get("text"), limit)
    if text:
        return f"“{text}”"
    media = (item.get("media_type") or "").upper()
    if media == "IMAGE":
        return "(사진 댓글)"
    if media == "VIDEO":
        return "(영상 댓글)"
    if media == "CAROUSEL_ALBUM":
        return "(여러 장 사진 댓글)"
    if media == "AUDIO":
        return "(오디오 댓글)"
    return "(내용 없음)"


def _group_by_post(items: list[dict]) -> list[dict]:
    groups: list[dict] = []
    index: dict[str, int] = {}
    for item in items:
        key = str((item.get("post") or {}).get("id") or "")
        if key not in index:
            index[key] = len(groups)
            groups.append({"post": item.get("post") or {}, "items": []})
        groups[index[key]]["items"].append(item)
    return groups


def build_message(result: dict, now: datetime, me_username: str = "tooth_bae") -> str:
    new_unanswered = result["new_unanswered"]
    new_followups = result["new_followups"]
    errors = result.get("errors") or []
    total_unanswered = result.get("total_unanswered", len(new_unanswered))

    lines: list[str] = []
    lines.append(f"365온결치과 스레드 댓글 알림 ({now.month}월 {now.day}일)")

    def add_section(title_text: str, items: list[dict], is_followup: bool, no: int) -> int:
        lines.extend(["", f"[{title_text}] {len(items)}건"])
        for group in _group_by_post(items):
            post = group["post"]
            lines.append("")
            lines.append(f"ㅁ 게시글 {post_title(post, me_username)}")
            plink = post_link(post, me_username)
            if plink:
                lines.append(plink)
            for item in group["items"]:
                no += 1
                c = item["comment"]
                author = f"@{c.get('username')}" if c.get("username") else "작성자 확인 불가"
                when = fmt_time(c.get("timestamp"))
                lines.append("")
                lines.append(f"{no}. {author} ({when})")
                lines.append(comment_text(c))
                if is_followup:
                    my = item.get("my_reply") or {}
                    if my:
                        lines.append(
                            f"내 답글 ({fmt_time(my.get('timestamp'))}): {comment_text(my, 200)}"
                        )
                clink = comment_link(c)
                if clink:
                    lines.append(clink)
        return no

    if not new_unanswered and not new_followups:
        lines.extend(["", "새로 확인된 미답변 원댓글은 없습니다."])
        lines.append("새로 달린 추가 대댓글도 없습니다.")
    else:
        no = 0
        if new_unanswered:
            no = add_section("미답변 원댓글", new_unanswered, False, no)
        if new_followups:
            no = add_section("내 답글 밑 추가 대댓글", new_followups, True, no)

    if total_unanswered:
        lines.extend(["", f"(현재 미답변 원댓글 총 {total_unanswered}건)"])

    if errors:
        lines.extend(["", "❗ 확인 실패"])
        for e in errors[:20]:
            lines.append("")
            lines.append(e)

    return "\n".join(lines).strip()


def split_message(text: str, limit: int) -> list[str]:
    """텔레그램 4096자 제한에 맞게 항목(빈 줄 블록) 단위로 나눈다."""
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


# ---------------------------------------------------------------- 보고 파일(latest_report)


def _kst_iso(ts: str | None) -> str:
    """Threads 타임스탬프를 KST ISO 문자열로 바꾼다. 읽지 못하면 빈 문자열."""
    if not ts:
        return ""
    try:
        dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z").astimezone(KST)
    except ValueError:
        try:
            dt = datetime.fromisoformat(ts).astimezone(KST)
        except ValueError:
            return ""
    return dt.isoformat(timespec="seconds")


def _post_record(post: dict, me_username: str) -> dict:
    return {
        "id": str(post.get("id") or ""),
        "username": post.get("username") or me_username,
        "text": post.get("text") or "",
        "media_type": post.get("media_type") or "",
        "created_at": _kst_iso(post.get("timestamp")),
        "link": post_link(post, me_username),
    }


def _reply_record(reply: dict) -> dict:
    return {
        "id": str(reply.get("id") or ""),
        "text": reply.get("text") or "",
        "media_type": reply.get("media_type") or "",
        "created_at": _kst_iso(reply.get("timestamp")),
        "link": comment_link(reply),
    }


def _comment_record(item: dict, include_my_reply: bool = False) -> dict:
    c = item.get("comment") or {}
    rec = {
        "id": str(c.get("id") or ""),
        "author": c.get("username") or "",
        "text": c.get("text") or "",
        "media_type": c.get("media_type") or "",
        "created_at": _kst_iso(c.get("timestamp")),
        "link": comment_link(c),
    }
    if include_my_reply:
        my = item.get("my_reply") or {}
        if my:
            rec["my_reply"] = _reply_record(my)
    return rec


def build_report(result: dict, now: datetime, me_username: str = "tooth_bae") -> dict:
    """scan 결과를 latest_report.json 에 저장할 구조로 만든다.

    새 항목이 없어도 오늘 날짜와 has_new: false 를 담은 빈 보고를 돌려준다.
    """
    new_unanswered = result.get("new_unanswered") or []
    new_followups = result.get("new_followups") or []
    groups: list[dict] = []
    index: dict[str, int] = {}

    def add(item: dict, key: str, include_my_reply: bool) -> None:
        post = item.get("post") or {}
        pid = str(post.get("id") or "")
        if pid not in index:
            index[pid] = len(groups)
            groups.append(
                {
                    "post": _post_record(post, me_username),
                    "unanswered": [],
                    "followups": [],
                }
            )
        groups[index[pid]][key].append(_comment_record(item, include_my_reply))

    for item in new_unanswered:
        add(item, "unanswered", False)
    for item in new_followups:
        add(item, "followups", True)

    return {
        "version": 1,
        "report_date": now.strftime("%Y-%m-%d"),
        "generated_at": now.isoformat(timespec="seconds"),
        "has_new": bool(new_unanswered or new_followups),
        "unanswered_count": len(new_unanswered),
        "followup_count": len(new_followups),
        "total_unanswered": int(result.get("total_unanswered") or 0),
        "total_followup": int(result.get("total_followups") or 0),
        "posts_scanned": int(result.get("posts_scanned") or 0),
        "conversations_checked": int(result.get("conversations_checked") or 0),
        "errors": list(result.get("errors") or []),
        "posts": groups,
    }


def _fmt_iso(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    return f"{dt.month}.{dt.day} {dt.hour:02d}:{dt.minute:02d}"


def _record_text(rec: dict, comment: bool = True) -> str:
    """보고 레코드의 원문. 본문이 없는 미디어 항목은 종류로 대신한다."""
    text = (rec.get("text") or "").strip()
    if text:
        return text
    media = (rec.get("media_type") or "").upper()
    if comment:
        label = {
            "IMAGE": "사진 댓글",
            "VIDEO": "영상 댓글",
            "CAROUSEL_ALBUM": "여러 장 사진 댓글",
            "AUDIO": "오디오 댓글",
        }.get(media)
        return f"({label})" if label else "(내용 없음)"
    label = {
        "IMAGE": "사진",
        "VIDEO": "영상",
        "CAROUSEL_ALBUM": "여러 장 사진",
        "AUDIO": "오디오",
    }.get(media or "IMAGE")
    return f"(본문 없음, {label})"


def _md_quote(text: str) -> str:
    rows = []
    for line in (text or "").splitlines() or [""]:
        rows.append(f"  > {line}".rstrip() if line.strip() else "  >")
    return "\n".join(rows)


def build_markdown(report: dict) -> str:
    """latest_report.md 본문. 항목 원문을 자르지 않고 전부 싣는다."""
    lines: list[str] = [f"# 365온결치과 스레드 댓글 보고 ({report.get('report_date', '')})", ""]
    lines.append(f"- 새 미답변 원댓글: {report.get('unanswered_count', 0)}건")
    lines.append(f"- 새 추가 대댓글: {report.get('followup_count', 0)}건")
    lines.append(f"- 현재 미답변 원댓글 총 {report.get('total_unanswered', 0)}건")
    lines.append(
        f"- 확인한 게시글 {report.get('posts_scanned', 0)}개"
        f" (대화 {report.get('conversations_checked', 0)}개)"
    )

    posts = report.get("posts") or []
    if not report.get("has_new"):
        lines.extend(["", "새로 확인된 미답변 원댓글은 없습니다.", "새로 달린 추가 대댓글도 없습니다."])
        no = 0
    else:
        no = 0
        for key, title in (("unanswered", "미답변 원댓글"), ("followups", "내 답글 밑 추가 대댓글")):
            section_total = sum(len(g.get(key) or []) for g in posts)
            if not section_total:
                continue
            lines.extend(["", f"## {title} ({section_total}건)"])
            for g in posts:
                entries = g.get(key) or []
                if not entries:
                    continue
                post = g.get("post") or {}
                lines.append("")
                lines.append(f"### ㅁ 게시글 ({_fmt_iso(post.get('created_at'))})")
                lines.append(_md_quote(_record_text(post, comment=False)))
                if post.get("link"):
                    lines.append(post["link"])
                for rec in entries:
                    no += 1
                    author = f"@{rec.get('author')}" if rec.get("author") else "작성자 확인 불가"
                    lines.append("")
                    head = f"{no}. {author} ({_fmt_iso(rec.get('created_at'))})"
                    if rec.get("link"):
                        head += f" — {rec['link']}"
                    lines.append(head)
                    lines.append(_md_quote(_record_text(rec)))
                    my = rec.get("my_reply") if key == "followups" else None
                    if my:
                        lines.append("")
                        head = f"   내 답글 ({_fmt_iso(my.get('created_at'))})"
                        if my.get("link"):
                            head += f" — {my['link']}"
                        lines.append(head)
                        lines.append(_md_quote(_record_text(my)))

    errors = report.get("errors") or []
    if errors:
        lines.extend(["", f"## ❗ 확인 실패 ({len(errors)}건)"])
        for e in errors:
            lines.append(f"- {e}")

    return "\n".join(lines).strip() + "\n"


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
        time.sleep(0.4)


# ---------------------------------------------------------------- 실행


def load_access_token(token_path: Path, key_hex: str) -> tuple[str, dict | None]:
    """토큰 파일(암호화)에서 장기 토큰을 읽는다. env THREADS_ACCESS_TOKEN 이 있으면 그것을 우선."""
    env_token = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    blob = load_json(token_path, {})
    if blob.get("ct") and key_hex:
        return decrypt_token(blob, key_hex), blob
    if env_token:
        return env_token, None
    raise SystemExit(
        "스레드 액세스 토큰이 없습니다. threads_watch/token.json 과 THREADS_TOKEN_KEY 를 확인하세요."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="365온결치과 스레드 댓글 점검 및 보고 파일 저장")
    parser.add_argument("--dry-run", action="store_true", help="파일/기록을 쓰지 않고 보고문만 화면에 출력")
    parser.add_argument("--full-report", action="store_true", help="이미 보고한 항목까지 현재 미해결 전체를 보고")
    parser.add_argument("--print-report", action="store_true", help="보고문을 stdout 으로 출력")
    parser.add_argument("--telegram", action="store_true", help="보고문을 텔레그램으로도 발송(기본: 발송 안 함)")
    parser.add_argument("--state", default=str(BASE_DIR / "state.json"))
    parser.add_argument("--token-file", default=str(BASE_DIR / "token.json"))
    parser.add_argument("--report-json", default=str(BASE_DIR / "latest_report.json"))
    parser.add_argument("--report-md", default=str(BASE_DIR / "latest_report.md"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    now = datetime.now(KST)
    state_path = Path(args.state)
    token_path = Path(args.token_file)
    state = load_json(state_path, {"version": 1, "reported": {}})
    state.setdefault("reported", {})

    key_hex = get_key_hex()
    token, token_blob = load_access_token(token_path, key_hex)
    refreshed_now = False

    # 30일이 지났으면 장기 토큰을 갱신한다(60일 만료 전에 여유 있게).
    if token_blob is not None:
        refreshed_at = token_blob.get("refreshed_at") or ""
        try:
            age_days = (now - datetime.fromisoformat(refreshed_at)).total_seconds() / 86400
        except ValueError:
            age_days = REFRESH_AFTER_DAYS + 1
        if age_days >= REFRESH_AFTER_DAYS:
            try:
                new_token, expires_in = refresh_long_lived_token(token)
                token = new_token
                new_blob = encrypt_token(token, key_hex)
                new_blob["refreshed_at"] = now.isoformat(timespec="seconds")
                new_blob["expires_in"] = expires_in
                token_blob = new_blob
                refreshed_now = True
                LOG.info("스레드 장기 토큰 자동 갱신 완료 (age %.1f일)", age_days)
            except ThreadsAPIError as exc:
                LOG.warning("장기 토큰 자동 갱신 실패: %s", exc)

    try:
        me = api_get(token, "me", {"fields": "id,username"})
    except ThreadsAPIError as exc:
        message = f"스레드 댓글 알림 실패: 토큰 확인 오류 ({exc})"
        LOG.error(message)
        # 텔레그램은 --telegram 를 준 실행에서만 보낸다.
        if args.telegram and not args.dry_run:
            tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
            if tg_token and tg_chat:
                try:
                    send_telegram(tg_token, tg_chat, message)
                except SystemExit:
                    pass
        return 2

    result = scan(token, state, me, full_report=args.full_report)
    report = build_report(result, now)
    markdown = build_markdown(report)
    text = build_message(result, now)

    if args.print_report or args.dry_run:
        print("----- 보고문 -----")
        print(markdown if markdown else "(내용 없음)")
        print("------------------")

    if args.dry_run:
        LOG.info(
            "dry-run: 저장/발송 안 함 (새 미답변 %d, 새 대댓글 %d, 검사 대화 %d, 오류 %d)",
            len(result["new_unanswered"]),
            len(result["new_followups"]),
            result["conversations_checked"],
            len(result["errors"]),
        )
        return 0

    # 최신 보고 파일 저장: 새 항목이 없어도 오늘 날짜와 has_new: false 로 덮어쓴다.
    report_path = Path(args.report_json)
    md_path = Path(args.report_md)
    save_json(report_path, report)
    md_tmp = md_path.with_suffix(md_path.suffix + ".tmp")
    md_tmp.write_text(markdown, encoding="utf-8")
    md_tmp.replace(md_path)
    LOG.info(
        "보고 파일 저장 완료: %s, %s (새 미답변 %d, 새 대댓글 %d, has_new=%s)",
        report_path.name,
        md_path.name,
        report["unanswered_count"],
        report["followup_count"],
        report["has_new"],
    )

    # 보고한 항목을 기록
    reported = state["reported"]
    today = now.strftime("%Y-%m-%d")
    for it in result["new_unanswered"]:
        cid = str(it["comment"].get("id"))
        reported.setdefault(cid, {"kind": "unanswered", "date": today})
    for it in result["new_followups"]:
        cid = str(it["comment"].get("id"))
        reported.setdefault(cid, {"kind": "followup", "date": today})

    state["version"] = 1
    state["last_run_at"] = now.isoformat(timespec="seconds")
    state["last_report_date"] = today
    state["last_report"] = {
        "unanswered": len(result["new_unanswered"]),
        "followup": len(result["new_followups"]),
        "total_unanswered": result["total_unanswered"],
        "total_followup": result["total_followups"],
        "posts_scanned": result["posts_scanned"],
        "conversations_checked": result["conversations_checked"],
        "errors": len(result["errors"]),
    }
    save_json(state_path, state)

    if refreshed_now and token_blob is not None:
        save_json(token_path, token_blob)

    # 텔레그램 발송은 --telegram 를 명시한 실행에서만 한다.
    if args.telegram:
        tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not tg_token or not tg_chat:
            raise SystemExit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 환경변수가 없습니다.")
        send_telegram(tg_token, tg_chat, text)
        LOG.info("텔레그램 발송 완료 (%d자)", len(text))

    return 0


if __name__ == "__main__":
    sys.exit(main())
