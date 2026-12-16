"""통화/음성 녹음 자동 요약 실행 진입점.

흐름
1. 두 드라이브 폴더에서 기준 시각 이후 새 오디오 파일을 찾는다.
2. 노션 상위 페이지의 하위 페이지 제목과 견줘 이미 등록된 파일은 건너뛴다(중복 방지).
3. 내려받아 화자 분리 전사 → 요약 → 노션 페이지 생성 → 최신 순 목록 링크 추가.
4. 전화 통화이고 `진행o` 업체 통화면 그 업체 `컴케` 칸에 `M/D - 주제` 페이지를 만들고
   텔레그램으로 알린다. API가 컬럼을 부모로 받지 않으면 업체 페이지 아래 임시 페이지와
   멘션으로 처리하고, 그때만 브라우저 마무리(독립 페이지 이동)가 필요하다.
5. 압축본(`*__compact.mp3`)을 처리했으면 원본 대신 처리한 것이므로 휴지통으로 보낸다.
"""
import datetime
import json
import os
import re
import tempfile
import traceback

from . import config, drive_api, openai_api
from .md2blocks import parse_markdown
from .notion_api import Notion, NotionError, page_url

WORK_DIR = os.path.join(tempfile.gettempdir(), "call_summary_sync")


def log(obj):
    if isinstance(obj, str):
        print(obj, flush=True)
    else:
        print(json.dumps(obj, ensure_ascii=False), flush=True)


def kst_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))


def md_date(filename, modified_time_utc=""):
    m = re.search(r"_(\d{2})(\d{2})(\d{2})_", filename)
    if m:
        return f"{int(m.group(2))}/{int(m.group(3))}"
    if modified_time_utc:
        try:
            dt = datetime.datetime.fromisoformat(modified_time_utc.replace("Z", "+00:00"))
            kst = dt.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
            return f"{kst.month}/{kst.day}"
        except Exception:
            pass
    now = kst_now()
    return f"{now.month}/{now.day}"


def compact_stem(name):
    suffix = f"{config.COMPACT_SUFFIX}.mp3"
    if name.lower().endswith(suffix):
        return name[: -len(suffix)]
    return None


def page_title(name):
    base = compact_stem(name)
    return base if base else os.path.splitext(name)[0]


def is_audio(f):
    ext = os.path.splitext(f.get("name", ""))[1].lower()
    return ext in config.AUDIO_EXTS or (f.get("mimeType") or "").startswith("audio/")


# ---------------------------------------------------------------- 노션 구성


def summary_nodes(summary):
    nodes = parse_markdown(summary)
    if not nodes:
        nodes = [{"type": "paragraph", "text": summary.strip()}]
    return nodes


def transcript_node(transcript):
    """녹취록은 한 문단에 rich_text 100개(20만 자)까지만 들어가므로 넘치면 문단을 나는다."""
    limit = 190000
    pieces = [transcript[i:i + limit] for i in range(0, len(transcript), limit)] or [""]
    return [{"type": "paragraph", "text": piece} for piece in pieces]


def call_page_nodes(summary, transcript):
    nodes = summary_nodes(summary)
    nodes.append({"type": "divider", "text": ""})
    nodes.append({
        "type": "heading_2",
        "text": "전체 녹취록",
        "toggle": True,
        "children": transcript_node(transcript),
    })
    return nodes


def comke_nodes(summary):
    """일반컴케 템플릿과 같은 형식: 맨 위 빈 문단, 🔥 결론 콜아웃, 그 아래 요약 본문."""
    nodes = [
        {"type": "paragraph", "text": ""},
        {"type": "callout", "text": "결론", "icon": "🔥", "color": "gray_bg"},
    ]
    nodes.extend(summary_nodes(summary))
    return nodes


def find_comke_column(notion, client_page_id):
    """업체 페이지에서 `컴케` 칸(column)과 그 안의 마지막 페이지 블록을 찾는다."""
    tops = notion.list_children(client_page_id)
    for block in tops:
        if block.get("type") != "column_list":
            continue
        for col in notion.list_children(block["id"]):
            if col.get("type") != "column":
                continue
            items = notion.list_children(col["id"])
            if not any(it.get("type") == "heading_3" and "컴케" in _plain(it) for it in items):
                continue
            anchor = None
            for it in items:
                if it.get("type") == "child_page":
                    anchor = it["id"]
                elif it.get("type") == "heading_3" and "컴케" in _plain(it):
                    anchor = it["id"]
            return col["id"], anchor
    return None, None


def _plain(block):
    payload = block.get(block.get("type"), {}) or {}
    parts = payload.get("rich_text") or []
    return "".join(p.get("plain_text", "") for p in parts)


def active_clients(notion):
    clients = []
    for block in notion.list_children(config.CLIENTS_PARENT_COLUMN_ID):
        if block.get("type") != "child_page":
            continue
        title = ((block.get("child_page") or {}).get("title") or "").strip()
        if title and title not in config.EXCLUDED_CLIENT_TITLES:
            clients.append({"id": block["id"], "name": title, "hints": config.CLIENT_HINTS.get(title, "")})
    return clients


# ---------------------------------------------------------------- 텔레그램


def send_telegram(text):
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        log("warn: TELEGRAM_BOT_TOKEN 없음, 알림 생략")
        return False
    import urllib.request

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = [text[i:i + 3800] for i in range(0, len(text), 3800)] or [""]
    ok = True
    for chunk in chunks:
        data = json.dumps({
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read()
        except Exception as exc:
            ok = False
            log(f"warn: telegram send failed ({type(exc).__name__})")
    return ok


def client_notice(client_name, title, comke_url, client_page_url, summary):
    short = client_name.replace("365", "") if client_name.startswith("365") else client_name
    head = "\n".join(
        line for line in summary.splitlines() if line.startswith("- ") or line.startswith("- **")
    )
    head = head[:1200] if head else summary[:800]
    return (
        f"[통화 컴케] {client_name}\n\n"
        f"제목: {title}\n"
        f"컴케 페이지: {comke_url}\n"
        f"업체 페이지: {client_page_url}\n\n"
        f"핵심 요약\n{head}\n\n"
        "―――\n"
        f"여러분~ {short} 전화 컴케 내용 공유 드립니다~\n\n"
        f"{client_page_url}"
    )


# ---------------------------------------------------------------- 실행


def collect_candidates(drive):
    candidates = []
    empty_slots = 0
    for src in config.SOURCES:
        files = drive_api.list_files(drive, src["folder_id"], src.get("min_modified_utc", ""))
        for f in files:
            if not is_audio(f):
                continue
            name = f.get("name", "")
            if compact_stem(name):
                try:
                    if int(f.get("size") or 0) < config.MIN_FILLED_BYTES:
                        empty_slots += 1
                        continue  # 예전 파이프라인이 만들어 둔 빈 압축본
                except (TypeError, ValueError):
                    empty_slots += 1
                    continue
            item = dict(f)
            item["_kind"] = src["kind"]
            item["_parent_id"] = src["notion_parent_id"]
            item["_list_after_id"] = src["notion_list_after_id"]
            candidates.append(item)
    candidates.sort(key=lambda x: x.get("modifiedTime", ""))
    return candidates, empty_slots


def process_one(notion, drive, api_key, item, existing_titles, work_dir):
    file_id = item["id"]
    name = item["name"]
    title = page_title(name)
    kind = item["_kind"]
    parent_id = item["_parent_id"]

    if title in existing_titles.get(parent_id, set()):
        # 압축본인데 원본 페이지가 이미 있으면 임시 파일이라 휴지통으로 보낸다.
        return {"file_id": file_id, "status": "already_registered",
                "compact": bool(compact_stem(name))}

    ext = os.path.splitext(name)[1].lower() or ".m4a"
    local_audio = os.path.join(work_dir, f"{file_id}{ext}")
    try:
        size = drive_api.download(drive, file_id, local_audio)
        transcript = openai_api.transcribe(api_key, local_audio, work_dir)
        if not transcript.strip():
            raise RuntimeError("empty transcript")
        summary = openai_api.summarize(api_key, name, transcript, kind=kind)

        if config.DRY_RUN:
            return {
                "file_id": file_id,
                "status": "dry_run",
                "bytes": size,
                "transcript_chars": len(transcript),
                "summary_chars": len(summary),
            }

        page = notion.create_page(
            parent_id, title, call_page_nodes(summary, transcript), icon="📞" if kind == "call" else "🔊",
        )
        url = page_url(page)

        # 최신 순 목록 맨 위에 링크 추가(실패해도 페이지는 이미 만들어졌으므로 치명적으로 다루지 않는다)
        after = item.get("_list_after_id")
        if url and after:
            link_block = {
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {
                    "rich_text": [{
                        "type": "text",
                        "text": {"content": title, "link": {"url": url}},
                    }]
                },
            }
            try:
                notion.append_blocks(parent_id, [link_block], after=after)
            except NotionError as exc:
                log({"warn": "list link failed", "status": exc.status})
        existing_titles.setdefault(parent_id, set()).add(title)

        entry = {"file_id": file_id, "status": "created", "notion_url": url, "page_id": page.get("id", "")}

        if kind == "call":
            notice = maybe_client_comke(notion, api_key, name, item, summary)
            if notice:
                entry["client_notion"] = notice
        return entry
    finally:
        try:
            os.remove(local_audio)
        except OSError:
            pass


def maybe_client_comke(notion, api_key, name, item, summary):
    clients = active_clients(notion)
    matched = openai_api.detect_client(api_key, name, summary, clients)
    if not matched:
        return None
    client_title = f"{md_date(name, item.get('modifiedTime', ''))} - {matched['topic']}"
    client_page_id = matched["client_id"]
    client_page_url = f"https://www.notion.so/{client_page_id.replace('-', '')}"
    column_id, anchor = find_comke_column(notion, client_page_id)

    # 1) 컴케 칸(column) 바로 아래에 독립 페이지로 만드는 것이 목표다. API가 컬럼을 부모로
    #    허용하면 이 한 번으로 끝나고, 팀원도 바로 열람할 수 있다.
    page = None
    in_column = False
    if column_id and config.COMKE_IN_COLUMN:
        try:
            page = notion.create_page(("block", column_id), client_title, comke_nodes(summary), icon="💬")
            in_column = True
        except NotionError as exc:
            if exc.status not in (400, 403, 404):
                raise
            page = None
            log({"warn": "comke column parent rejected", "status": exc.status})

    # 2) 안 되면 업체 페이지 아래에 임시 페이지를 만들고 컴케 칸에는 멘션만 붙인다.
    #    멘션은 팀원이 열람하지 못하므로 브라우저 단계(피클)가 독립 페이지로 옮겨야 한다.
    linked = in_column
    if page is None:
        page = notion.create_page(client_page_id, client_title, comke_nodes(summary), icon="💬")
        notion.update_page(page["id"], icon="💬")
        if column_id:
            notion.append_blocks(column_id, [{
                "object": "block",
                "type": "paragraph",
                "paragraph": {
                    "rich_text": [{
                        "type": "mention",
                        "mention": {"type": "page", "page": {"id": page["id"]}},
                    }]
                },
            }], after=anchor)
            linked = True

    comke_url = page_url(page)
    send_telegram(client_notice(matched["client_name"], client_title, comke_url, client_page_url, summary))
    return {
        "client": matched["client_name"],
        "client_page_id": client_page_id,
        "client_page_url": client_page_url,
        "title": client_title,
        "page_id": page["id"],
        "url": comke_url,
        "comke_column_id": column_id or "",
        "comke_linked": linked,
        "in_column": in_column,
        "needs_browser_page": not in_column,
    }


def main():
    os.makedirs(WORK_DIR, exist_ok=True)
    started = datetime.datetime.now(datetime.timezone.utc)

    drive = drive_api.service()
    candidates, empty_slots = collect_candidates(drive)
    log({"ok": True, "step": "scan", "candidates": len(candidates), "empty_compact_slots": empty_slots})

    if not candidates:
        log({"ok": True, "created": [], "note": "no new audio"})
        return 0

    missing = [key for key in ("NOTION_TOKEN", "OPENAI_API_KEY") if not (os.environ.get(key) or "").strip()]
    if missing:
        log({"ok": False, "skipped": "missing secrets", "missing": missing,
             "note": "저장소 시크릿을 등록하면 다음 주기부터 처리합니다."})
        return 0

    notion = Notion(os.environ["NOTION_TOKEN"].strip())
    api_key = openai_api.load_openai_key()

    # 중복 방지: 노션 상위 페이지의 하위 페이지 제목을 모아 둔다.
    existing_titles = {}
    for src in config.SOURCES:
        if any(c["_parent_id"] == src["notion_parent_id"] for c in candidates):
            existing_titles[src["notion_parent_id"]] = notion.child_page_titles(src["notion_parent_id"])

    created, skipped, deferred, errors = [], [], [], []
    limit = config.MAX_FILES
    processed = 0
    for item in candidates:
        if limit and processed >= limit:
            break
        if openai_api.budget_left() < 180:
            deferred.append({"file_id": item["id"], "reason": "time budget"})
            continue
        try:
            result = process_one(notion, drive, api_key, item, existing_titles, WORK_DIR)
            processed += 1
            if result.get("status") == "created":
                created.append(result)
                if compact_stem(item["name"]):
                    try:
                        drive_api.trash(drive, item["id"])
                    except Exception:
                        pass
            else:
                skipped.append(result)
                if result.get("compact"):
                    try:
                        drive_api.trash(drive, item["id"])
                    except Exception:
                        pass
        except openai_api.BudgetExceeded as exc:
            deferred.append({"file_id": item["id"], "reason": str(exc)})
        except (NotionError, RuntimeError) as exc:
            errors.append({"file_id": item["id"], "error": type(exc).__name__, "message": str(exc)[:300]})
            log({"warn": "file failed", "file_id": item["id"], "error": type(exc).__name__})
        except Exception as exc:  # 예상 못 한 오류도 다음 파일 처리를 막지 않는다
            errors.append({"file_id": item["id"], "error": type(exc).__name__, "message": str(exc)[:300]})
            log({"warn": "file failed", "file_id": item["id"], "error": type(exc).__name__})
            traceback.print_exc()

    for entry in created:
        cn = entry.get("client_notion")
        if cn and cn.get("needs_browser_page"):
            # 로그에는 파일명·업체명을 남기지 않는다(공개 저장소). 브라우저 마무리가 필요하다는
            # 사실과 페이지 id만 남겨 피클 쪽 점검이 grep으로 찾아갈 수 있게 한다.
            log({"comke_pending": True, "page_id": cn["page_id"],
                 "client_page_id": cn["client_page_id"], "comke_column_id": cn["comke_column_id"]})

    log({
        "ok": not errors,
        "created": [{"file_id": e["file_id"], "page_id": e.get("page_id", ""),
                     "client": bool(e.get("client_notion"))} for e in created],
        "skipped": [{"file_id": s["file_id"], "status": s["status"]} for s in skipped],
        "deferred": deferred,
        "errors": errors,
        "elapsed_seconds": int((datetime.datetime.now(datetime.timezone.utc) - started).total_seconds()),
    })

    if errors and config.TELEGRAM_CHAT_ID:
        lines = [f"[통화 자동요약] 실패 {len(errors)}건"]
        for e in errors[:5]:
            lines.append(f"- {e['file_id']}: {e['error']} {e['message'][:160]}")
        send_telegram("\n".join(lines))
    return 1 if errors else 0
