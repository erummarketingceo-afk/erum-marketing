"""트래커 실행이 끝나면 텔레그램으로 결과를 알린다.

`TELEGRAM_BOT_TOKEN` 이 환경에 있을 때만 보낸다(없으면 조용히 건너뛴다).
받는 사람은 `TELEGRAM_CHAT_ID`(없으면 경욱 님 개인 Chat ID `7870055402`).

워크플로가 `TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}` 을 넘겨 주면
GitHub Actions 실행에서도 같은 메시지가 간다. 토큰이 없으면 알림만 건너뛰고
순위 수집은 그대로 끝난다(알림 때문에 실행이 실패하지 않는다).
"""

import json
import logging
import os
import urllib.error
import urllib.request

LOG = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
DEFAULT_CHAT_ID = "7870055402"
SHEET_URL = "https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
MESSAGE_LIMIT = 4000


def token(environment=None) -> str:
    environment = environment if environment is not None else os.environ
    return str(environment.get("TELEGRAM_BOT_TOKEN") or "").strip()


def chat_id(environment=None) -> str:
    environment = environment if environment is not None else os.environ
    return str(environment.get("TELEGRAM_CHAT_ID") or "").strip() or DEFAULT_CHAT_ID


def sheet_url(sheet_id) -> str:
    return SHEET_URL.format(sheet_id=sheet_id or "")


def _client_line(client: dict) -> str:
    name = client.get("client") or "?"
    if client.get("error"):
        return f"{name}: 실패 ({client['error']})"
    parts = [f"행 {client.get('rows', 0)}"]
    if client.get("detected"):
        parts.append(f"새 글 {client['detected']}")
    if client.get("added"):
        parts.append(f"새 행 {client['added']}")
    line = f"{name}: {', '.join(parts)}"
    line += (f" / 노출 {client.get('ranked', 0)}"
             f" / 미노출 {client.get('미노출', 0)}"
             f" / 오류 {client.get('오류', 0)}")
    if client.get("pending"):
        line += f" / 미수집 {client['pending']}"
    if client.get("excluded"):
        line += f" / 브랜딩 제외 {client['excluded']}"
    return line


def build_message(summaries, day, run_url: str = "") -> str:
    """알림 본문. 업체가 하나면 자세히, 여럿이면 업체별 한 줄."""
    summaries = list(summaries or [])
    if len(summaries) == 1:
        item = summaries[0]
        status = ("순위 수집 실패" if item.get("error") else
                  "순위 수집 미완료" if item.get("complete") is False or item.get("오류") else
                  "발행 목록 정리 (순위 조회 안 함)" if item.get("rank_status") == "skipped" else
                  "순위 수집 완료")
        head = f"[{item.get('client', '?')}] {day.month}/{day.day} {status}"
        lines = [head, _client_line(item)]
        if item.get("cafe_filled"):
            lines.append(f"카페 본문으로 판별 {item['cafe_filled']}건")
        if item.get("errors"):
            lines.append("오류: " + ", ".join(str(value) for value in item["errors"][:5]))
        url = sheet_url(item.get("sheet_id"))
        if item.get("sheet_id"):
            lines.extend(["", f"시트: {url}"])
    else:
        partial = any(s.get("error") or s.get("오류") or s.get("complete") is False for s in summaries)
        status = "일부 미완료" if partial else "완료"
        lines = [f"{day.month}/{day.day} {len(summaries)}개 업체 순위 수집 {status}", ""]
        lines.extend(_client_line(item) for item in summaries)
        failed = [item.get("client") for item in summaries if item.get("error")]
        if failed:
            lines.extend(["", "실패: " + ", ".join(str(name) for name in failed)])
    if run_url:
        lines.extend(["", f"실행: {run_url}"])
    text = "\n".join(lines)
    return text[:MESSAGE_LIMIT]


def build_links_message(config: dict) -> str:
    """8개 업체 시트와 마스터 시트 링크 모음."""
    blocks = ["[상위노출 트래킹 시트 모음]"]
    for client in config.get("clients") or []:
        name = client.get("name") or "?"
        sid = client.get("sheet_id")
        if sid:
            blocks.append(f"{name}\n{sheet_url(sid)}")
    master = (config.get("master") or {}).get("sheet_id")
    if master:
        blocks.append(f"이룸 펜타 통합 블로그/카페 마스터\n{sheet_url(master)}")
    return "\n\n".join(blocks)[:MESSAGE_LIMIT]


def send(text: str, bot_token: str, chat: str, sender=None) -> bool:
    """텔레그램 sendMessage. 실패해도 예외를 올리지 않는다."""
    if not text or not bot_token or not chat:
        return False
    send_request = sender or _post
    payload = json.dumps({"chat_id": chat, "text": text,
                          "disable_web_page_preview": True}).encode("utf-8")
    try:
        result = send_request(TELEGRAM_API.format(token=bot_token), payload)
    except Exception as exc:  # noqa: BLE001 - 알림 실패로 실행을 막지 않는다
        LOG.warning("텔레그램 알림을 보내지 못했습니다: %s", exc)
        return False
    return bool(result)


def _post(url: str, payload: bytes) -> bool:
    request = urllib.request.Request(url, data=payload, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8", "ignore") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200].decode("utf-8", "ignore")
        LOG.warning("텔레그램 알림 실패(HTTP %s): %s", exc.code, detail)
        return False
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
        LOG.warning("텔레그램 알림 연결 실패: %s", exc)
        return False
    return bool(body.get("ok"))


def run_finished(summaries, day, run_url: str = "", environment=None, sender=None) -> bool:
    """실행 완료 알림. 토큰이 없으면 아무 것도 하지 않는다."""
    environment = environment if environment is not None else os.environ
    bot_token = token(environment)
    if not bot_token:
        LOG.info("TELEGRAM_BOT_TOKEN 이 없어 완료 알림을 건너뜁니다.")
        return False
    text = build_message(summaries, day, run_url=run_url)
    sent = send(text, bot_token, chat_id(environment), sender=sender)
    if sent:
        LOG.info("텔레그램으로 완료 알림을 보냈습니다.")
    return sent


__all__ = ["DEFAULT_CHAT_ID", "build_message", "chat_id", "run_finished", "send",
           "sheet_url", "token"]
