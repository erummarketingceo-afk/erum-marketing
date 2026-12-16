"""노션 REST API 클라이언트 (기본 API 버전 2025-09-03).

피클 내장 `notion` CLI가 하던 일(페이지 생성, 블록 추가, 하위 페이지 조회, 아이콘 변경)을
`NOTION_TOKEN` 환경변수만으로 할 수 있게 옮겼다.
"""
import json
import time
import urllib.error
import urllib.request

from . import config
from .md2blocks import to_block_json

API = "https://api.notion.com/v1"
BATCH = 100          # 한 요청에 넣을 수 있는 블록 수
MIN_INTERVAL = 0.34  # 초당 3회 제한


class NotionError(RuntimeError):
    def __init__(self, message, status=None, body=""):
        super().__init__(message)
        self.status = status
        self.body = body


class Notion:
    def __init__(self, token, version=None):
        if not token:
            raise NotionError("NOTION_TOKEN is missing")
        self.token = token
        self.version = version or config.NOTION_VERSION
        self._last = 0.0
        self._h4_ok = True

    # ------------------------------------------------------------ http

    def _throttle(self):
        wait = MIN_INTERVAL - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def request(self, method, path, payload=None, tries=5):
        url = path if path.startswith("http") else API + path
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        last = None
        for attempt in range(tries):
            self._throttle()
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Notion-Version": self.version,
                    "Content-Type": "application/json",
                },
                method=method,
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                last = exc
                if exc.code == 429:
                    retry_after = float(exc.headers.get("Retry-After") or 2)
                    time.sleep(min(retry_after, 30))
                    continue
                if 500 <= exc.code < 600:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise NotionError(f"Notion {method} {path} failed: HTTP {exc.code}", exc.code, raw) from None
            except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
                last = exc
                time.sleep(3 * (attempt + 1))
                continue
        raise NotionError(f"Notion {method} {path} failed: {last}")

    # ------------------------------------------------------- read

    def list_children(self, block_id):
        """블록의 하위 블록 전부(페이지네이션 포함)."""
        out = []
        cursor = None
        while True:
            path = f"/blocks/{block_id}/children?page_size=100"
            if cursor:
                path += f"&start_cursor={cursor}"
            data = self.request("GET", path)
            out.extend(data.get("results", []))
            cursor = data.get("next_cursor")
            if not data.get("has_more") or not cursor:
                return out

    def child_page_titles(self, page_id):
        """하위 페이지 제목 집합 (중복 등록 방지용)."""
        titles = set()
        for block in self.list_children(page_id):
            if block.get("type") == "child_page":
                title = ((block.get("child_page") or {}).get("title") or "").strip()
                if title:
                    titles.add(title)
        return titles

    # ------------------------------------------------------- write

    def _blocks(self, nodes):
        blocks = []
        for node in nodes:
            try:
                blocks.append(to_block_json(node, include_children=False))
            except Exception as exc:  # 변환 실패한 블록 하나 때문에 전체를 잃지 않는다
                blocks.append({
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {"rich_text": [{"type": "text", "text": {"content": node.get("text", "")}}]},
                })
                print(f"warn: block convert fallback ({type(exc).__name__})", flush=True)
        return blocks

    def _append_batch(self, container_id, blocks, after=None):
        payload = {"children": blocks}
        if after:
            payload["after"] = after
        try:
            data = self.request("PATCH", f"/blocks/{container_id}/children", payload)
        except NotionError as exc:
            # 노션 API 버전에 따라 heading_4를 모르면 heading_3로 낮춰 다시 보낸다.
            if exc.status == 400 and "heading_4" in (exc.body or "") and self._h4_ok:
                self._h4_ok = False
                print("warn: heading_4 not accepted, falling back to heading_3", flush=True)
                blocks = [_downgrade_h4(b) for b in blocks]
                data = self.request("PATCH", f"/blocks/{container_id}/children", {"children": blocks, **({"after": after} if after else {})})
            else:
                raise
        return data.get("results", [])

    def append_blocks(self, container_id, blocks, after=None):
        """이미 만든 블록 JSON을 그대로 붙인다(멘션, 목록 링크 등)."""
        return self._append_batch(container_id, blocks, after)

    def append_tree(self, container_id, nodes, after=None):
        """블록 목록을 순서대로 붙이고, 하위 블록은 부모 블록 id에 이어 붙인다."""
        first = True
        i = 0
        while i < len(nodes):
            chunk = nodes[i:i + BATCH]
            results = self._append_batch(container_id, self._blocks(chunk), after if first else None)
            first = False
            for node, created in zip(chunk, results):
                children = node.get("children") or []
                if children and created.get("id"):
                    self.append_tree(created["id"], children)
            i += BATCH

    def create_page(self, parent, title, nodes, icon=None):
        """하위 페이지를 만들고 본문 블록을 넣는다.

        parent는 페이지 id 문자열이거나 `("block", 블록 id)`이다. 노션에서는 컬럼(column)
        같은 블록 아래에 페이지를 두는 경우 부모를 block_id로 지정해야 한다.
        """
        if isinstance(parent, (tuple, list)) and len(parent) == 2 and parent[0] == "block":
            parent_obj = {"type": "block_id", "block_id": parent[1]}
        elif isinstance(parent, dict):
            parent_obj = parent
        else:
            parent_obj = {"page_id": parent}
        payload = {
            "parent": parent_obj,
            "properties": {"title": {"title": [{"type": "text", "text": {"content": title[:2000]}}]}},
        }
        if icon:
            payload["icon"] = {"type": "emoji", "emoji": icon}
        chunk = nodes[:BATCH]
        if chunk:
            payload["children"] = self._blocks(chunk)
        try:
            page = self.request("POST", "/pages", payload)
        except NotionError as exc:
            if exc.status == 400 and "heading_4" in (exc.body or "") and self._h4_ok:
                self._h4_ok = False
                print("warn: heading_4 not accepted, falling back to heading_3", flush=True)
                payload["children"] = [_downgrade_h4(b) for b in payload.get("children", [])]
                page = self.request("POST", "/pages", payload)
            else:
                raise
        # 페이지 생성 응답에는 하위 블록 id가 없으므로, 하위 블록이 있는 노드가 있으면
        # 방금 만든 페이지의 첫 블록 목록을 읽어 순서대로 짝지어 준다.
        if any((n.get("children") or []) for n in chunk):
            created = [b for b in self.list_children(page["id"])][:len(chunk)]
            for node, block in zip(chunk, created):
                children = node.get("children") or []
                if children and block.get("id"):
                    self.append_tree(block["id"], children)
        if len(nodes) > BATCH:
            self.append_tree(page["id"], nodes[BATCH:])
        return page

    def update_page(self, page_id, icon=None, title=None):
        payload = {}
        if icon:
            payload["icon"] = {"type": "emoji", "emoji": icon}
        if title:
            payload["properties"] = {"title": {"title": [{"type": "text", "text": {"content": title[:2000]}}]}}
        if not payload:
            return {}
        return self.request("PATCH", f"/pages/{page_id}", payload)


def _downgrade_h4(block):
    if block.get("type") != "heading_4":
        return block
    payload = dict(block["heading_4"])
    return {"object": "block", "type": "heading_3", "heading_3": payload}


def page_url(page):
    url = page.get("url")
    if url:
        return url
    page_id = page.get("id", "")
    return f"https://www.notion.so/{page_id.replace('-', '')}" if page_id else ""
