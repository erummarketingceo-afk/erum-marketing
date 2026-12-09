"""텔레그램 방에서 온 목록 변경 명령(추가/삭제/목록)을 읽어 반영한다.

- 봇은 Privacy Mode(그룹에서 멘션과 '/' 명령만 수신) 상태를 그대로 쓴다.
- 처리한 update_id 를 state 에 남겨 같은 명령을 두 번 처리하지 않는다.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request

import naver

LOG = logging.getLogger(__name__)

BLOG_URL_RE = re.compile(
    r"(?:https?://)?(?:m\.)?blog\.naver\.com/([A-Za-z0-9_.\-]{2,})(?:/\d+)?",
    re.IGNORECASE,
)
BLOG_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{1,}$")
# 명령어에서 걷어낼 군더더기(조사/어미/요청 표현)
NOISE_RE = re.compile(
    r"(추가해\s*줘|추가해주세요|추가해|추가|등록해\s*줘|등록해주세요|등록|넣어\s*줘|넣어줘|"
    r"삭제해\s*줘|삭제해주세요|삭제해|삭제|빼\s*줘|빼줘|빼|제외해\s*줘|제외해줘|제외|"
    r"목록\s*보여\s*줘|목록\s*보여줘|목록\s*좀|목록|리스트|현황|보여줘|보여\s*줘|알려줘|"
    r"부탁해|부탁|좀|해주세요)",
)
STOPWORDS = {"해줘", "좀", "부탁", "부탁해", "요", "해주세요", "please"}


# ---------------------------------------------------------------- 텔레그램


def api(token: str, method: str, params: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(f"텔레그램 {method} 실패: {payload}")
    return payload


def send_message(token: str, chat_id: str, text: str) -> None:
    """안내 문구 발송. 실패해도 목록 변경은 계속 진행한다."""
    try:
        api(
            token,
            "sendMessage",
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"},
        )
    except Exception as exc:  # noqa: BLE001
        LOG.warning("안내 문구 발송 실패: %s", exc)


def get_updates(token: str, offset: int | None) -> list[dict]:
    params = {"timeout": 0, "allowed_updates": json.dumps(["message"])}
    if offset:
        params["offset"] = offset
    try:
        return api(token, "getUpdates", params)["result"]
    except Exception as exc:  # noqa: BLE001
        LOG.warning("getUpdates 실패: %s", exc)
        return []


# ---------------------------------------------------------------- 파싱


def _strip_mention(text: str, bot_username: str) -> str:
    if not bot_username:
        return text
    return re.sub(rf"@{re.escape(bot_username)}(?![A-Za-z0-9_])", " ", text, flags=re.IGNORECASE)


def detect_action(text: str) -> str | None:
    low = text.lower()
    if re.search(r"(^|\s)/(add|remove|list|start|help)\b", low):
        cmd = re.search(r"(^|\s)/(add|remove|list|start|help)\b", low).group(2)
        return {"add": "add", "remove": "remove", "list": "list"}.get(cmd)
    if re.search(r"삭제|빼|제외|지워", text):
        return "remove"
    if re.search(r"추가|등록|넣어", text):
        return "add"
    if re.search(r"목록|리스트|현황|뭐가\s*있|어떤\s*블로그", text):
        return "list"
    return None


def parse_message(text: str, bot_username: str) -> dict | None:
    """{'action','blog_id','vendor'} 로 해석한다. 해석 불가면 None."""
    raw = text or ""
    mention_only = bool(bot_username and re.search(rf"@{re.escape(bot_username)}(?![A-Za-z0-9_])", raw, re.I))

    cleaned = _strip_mention(raw, bot_username)
    # /add@bot형 명령을 /add로 정리
    if bot_username:
        cleaned = re.sub(rf"/(\w+)@{re.escape(bot_username)}", r"/\1", cleaned, flags=re.I)
    action = detect_action(cleaned)

    if action is None:
        if mention_only:
            return {"action": "help", "blog_id": "", "vendor": ""}
        return None

    m = BLOG_URL_RE.search(cleaned)
    blog_id = m.group(1) if m else ""
    rest = cleaned
    if m:
        rest = rest[: m.start()] + " " + rest[m.end():]
    rest = re.sub(r"/(add|remove|list|start|help)\b", " ", rest, flags=re.I)

    if not blog_id:
        # 주소 없이 아이디만 적은 경우 (예: "@봇 추가 라온누리치과 saqina654")
        for token in rest.split():
            token_clean = token.strip(",.·()[]\"'")
            if BLOG_ID_RE.match(token_clean) and not token_clean.isdigit() and len(token_clean) >= 3:
                blog_id = token_clean
                rest = rest.replace(token, " ")
                break

    vendor = NOISE_RE.sub(" ", rest)
    vendor = re.sub(r"[\(\)\[\]\"'<>]", " ", vendor)
    vendor = re.sub(r"\s+", " ", vendor).strip(" ,.-~")
    if action != "add":
        vendor = ""
    words = [w for w in vendor.split() if w.lower() not in STOPWORDS]
    while words and words[-1] in ("블로그", "blog", "주소", "링크"):
        words.pop()
    vendor = " ".join(words).strip()

    return {"action": action, "blog_id": blog_id, "vendor": vendor}


# ---------------------------------------------------------------- 목록 조작


def find_entry(targets: list[dict], blog_id: str) -> tuple[int, str] | None:
    for i, t in enumerate(targets):
        if blog_id in t["blog_ids"]:
            return i, t["vendor"]
    return None


def add_blog(targets: list[dict], blog_id: str, vendor: str | None) -> tuple[bool, str]:
    """추가 성공 여부와 업체명을 돌려준다."""
    existing = find_entry(targets, blog_id)
    vendor = (vendor or "").strip()
    if existing:
        idx, current_vendor = existing
        if vendor and vendor != current_vendor:
            targets[idx]["blog_ids"].remove(blog_id)
            if not targets[idx]["blog_ids"]:
                targets.pop(idx)
            return _insert_alphabetically(targets, blog_id, vendor), vendor
        return False, current_vendor
    return _insert_alphabetically(targets, blog_id, vendor or "기타"), vendor or "기타"


def _insert_alphabetically(targets: list[dict], blog_id: str, vendor: str) -> bool:
    for t in targets:
        if t["vendor"] == vendor:
            if blog_id not in t["blog_ids"]:
                t["blog_ids"].append(blog_id)
            return True
    entry = {"vendor": vendor, "blog_ids": [blog_id]}
    # '기타' 는 항상 맨 뒤에 둔다.
    for i, t in enumerate(targets):
        if t["vendor"] == "기타":
            targets.insert(i, entry)
            return True
    targets.append(entry)
    return True


def remove_blog(targets: list[dict], blog_id: str) -> tuple[bool, str]:
    found = find_entry(targets, blog_id)
    if not found:
        return False, ""
    idx, vendor = found
    targets[idx]["blog_ids"].remove(blog_id)
    if not targets[idx]["blog_ids"]:
        targets.pop(idx)
    return True, vendor


def describe_targets(targets: list[dict]) -> str:
    lines = []
    total = 0
    for t in targets:
        total += len(t["blog_ids"])
        lines.append(f"ㅁ{t['vendor']}")
        lines.append(", ".join(t["blog_ids"]))
    lines.append("")
    lines.append(f"총 {len(targets)}개 업체, 블로그 {total}개")
    return "\n".join(lines)


# ---------------------------------------------------------------- 실행


def apply_commands(
    token: str,
    chat_id: str,
    bot_username: str,
    targets: list[dict],
    state: dict,
    baseline_func,
) -> bool:
    """명령을 처리한다. 목록이 바뀌었으면 True."""
    tg_state = state.setdefault("telegram", {})
    offset = int(tg_state.get("offset") or 0)
    updates = get_updates(token, offset or None)
    if not updates:
        return False

    changed = False
    for upd in updates:
        upd_id = int(upd.get("update_id") or 0)
        tg_state["offset"] = max(offset, upd_id + 1)
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if str(chat.get("id")) != str(chat_id):
            continue
        text = msg.get("text") or ""
        if not text:
            continue

        parsed = parse_message(text, bot_username)
        if not parsed:
            continue
        action = parsed["action"]

        if action == "list":
            send_message(token, chat_id, describe_targets(targets))
            continue

        if action == "help":
            send_message(
                token,
                chat_id,
                "블로그 목록은 이렇게 바꿀 수 있습니다.\n"
                f"@{bot_username} 추가 라온누리치과 https://blog.naver.com/saqina654\n"
                f"@{bot_username} 삭제 https://blog.naver.com/saqina654\n"
                f"@{bot_username} 목록",
            )
            continue

        blog_id = parsed["blog_id"].lower()
        if not blog_id:
            send_message(
                token,
                chat_id,
                "블로그 주소를 못 찾았습니다. 예: "
                f"@{bot_username} 추가 라온누리치과 https://blog.naver.com/saqina654",
            )
            continue

        if action == "add":
            try:
                naver.get_blog_no(blog_id)
            except naver.ScoutError as exc:
                send_message(
                    token,
                    chat_id,
                    f"{blog_id} 블로그를 네이버에서 확인하지 못했습니다({exc}). 아이디를 다시 확인해 주세요.",
                )
                continue

            existing = find_entry(targets, blog_id)
            if existing and existing[1] == (parsed["vendor"] or existing[1]):
                send_message(
                    token,
                    chat_id,
                    f"{existing[1]} {blog_id} 는 이미 목록에 있습니다.",
                )
                continue

            _, vendor = add_blog(targets, blog_id, parsed["vendor"])
            changed = True
            note = "업체 변경" if existing else "추가"
            send_message(token, chat_id, f"목록 업데이트 완료: {vendor} {blog_id} {note}했습니다.")
            if not existing:
                # 처음 추가한 블로그만 기준 기록을 만든다(이미 보던 블로그는 그대로 이어간다).
                try:
                    baseline_func(blog_id)
                    send_message(
                        token,
                        chat_id,
                        f"{blog_id} 기준 기록을 만들었습니다. 오늘부터 새 댓글만 보고합니다.",
                    )
                except Exception as exc:  # noqa: BLE001
                    LOG.warning("기준 기록 실패 %s: %s", blog_id, exc)
                    send_message(
                        token,
                        chat_id,
                        f"{blog_id} 기준 기록을 만들지 못했습니다({exc}). 다음 실행에서 한 번 더 시도합니다.",
                    )
            continue

        if action == "remove":
            ok, vendor = remove_blog(targets, blog_id)
            if not ok:
                send_message(token, chat_id, f"{blog_id} 는 목록에 없습니다.")
                continue
            changed = True
            send_message(token, chat_id, f"목록 업데이트 완료: {vendor} {blog_id} 삭제했습니다.")
            continue

    if changed:
        tg_state["last_change_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return changed
