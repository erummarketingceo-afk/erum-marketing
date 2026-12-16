import json

from call_summary_sync import notion_api
from call_summary_sync.notion_api import Notion


class FakeNotion(Notion):
    """HTTP 없이 호출만 기록하는 클라이언트."""

    def __init__(self):
        super().__init__("test-token")
        self.calls = []
        self._kids = {}

    def request(self, method, path, payload=None, tries=5):
        self.calls.append((method, path, payload))
        if method == "POST" and path == "/pages":
            page_id = f"page-{len(self.calls)}"
            self._kids[page_id] = [
                {"id": f"{page_id}-b{i}", "type": b.get("type")} for i, b in enumerate(payload.get("children") or [])
            ]
            return {"id": page_id, "url": f"https://notion.so/{page_id}"}
        if method == "GET" and "/children" in path:
            block_id = path.split("/blocks/")[1].split("/children")[0]
            return {"results": self._kids.get(block_id, []), "has_more": False}
        if method == "PATCH" and "/children" in path:
            block_id = path.split("/blocks/")[1].split("/children")[0]
            results = [
                {"id": f"{block_id}-c{i}", "type": b.get("type")}
                for i, b in enumerate(payload.get("children") or [])
            ]
            self._kids[block_id] = results
            return {"results": results}
        return {}


def nodes_of(n):
    return [{"type": "paragraph", "text": f"문단 {i}"} for i in range(n)]


def test_create_page_batches_over_100_blocks():
    api = FakeNotion()
    page = api.create_page("parent", "제목", nodes_of(150))
    assert page["url"] == "https://notion.so/page-1"
    post = [c for c in api.calls if c[0] == "POST"][0]
    assert len(post[2]["children"]) == 100
    patches = [c for c in api.calls if c[0] == "PATCH"]
    assert sum(len(c[2]["children"]) for c in patches) == 50


def test_create_page_puts_nested_children_under_their_parent():
    api = FakeNotion()
    nodes = [
        {"type": "bulleted_list_item", "text": "상위", "children": [
            {"type": "bulleted_list_item", "text": "하위", "children": []},
        ]},
        {"type": "paragraph", "text": "다음"},
    ]
    api.create_page("parent", "제목", nodes)
    patches = [c for c in api.calls if c[0] == "PATCH"]
    assert len(patches) == 1
    assert patches[0][1].endswith("-b0/children")
    assert patches[0][2]["children"][0]["type"] == "bulleted_list_item"


def test_table_rows_stay_inside_table():
    api = FakeNotion()
    nodes = [{
        "type": "table", "text": "", "header": True,
        "rows": [["가", "나"], ["다", "라"]], "children": [],
    }]
    api.create_page("parent", "제목", nodes)
    table = [c for c in api.calls if c[0] == "POST"][0][2]["children"][0]
    assert table["type"] == "table"
    assert len(table["table"]["children"]) == 2
    assert table["table"]["children"][0]["table_row"]["cells"][0][0]["text"]["content"] == "가"


def test_append_after_uses_position_argument():
    api = FakeNotion()
    api.append_blocks("column-1", [{"object": "block", "type": "divider", "divider": {}}], after="anchor-1")
    method, path, payload = api.calls[0]
    assert path == "/blocks/column-1/children"
    assert payload["after"] == "anchor-1"


def test_heading_4_falls_back_to_heading_3():
    api = FakeNotion()
    real_request = FakeNotion.request

    def reject_h4(method, path, payload=None, tries=5):
        api.calls.append((method, path, payload))
        if any(b.get("type") == "heading_4" for b in (payload or {}).get("children", [])):
            raise notion_api.NotionError("bad", 400, '{"message":"heading_4 is not a valid block type"}')
        return real_request(api, method, path, payload)

    api.request = reject_h4
    api._append_batch("page-1", [{"object": "block", "type": "heading_4", "heading_4": {"rich_text": []}}])
    assert api.calls[0][2]["children"][0]["type"] == "heading_4"
    assert api.calls[1][2]["children"][0]["type"] == "heading_3"


def test_child_page_titles():
    api = FakeNotion()
    api._kids["p1"] = [
        {"id": "a", "type": "child_page", "child_page": {"title": "통화 아빠_261215_101010"}},
        {"id": "b", "type": "paragraph"},
        {"id": "c", "type": "child_page", "child_page": {"title": "음성 261210"}},
    ]
    assert api.child_page_titles("p1") == {"통화 아빠_261215_101010", "음성 261210"}


def test_create_page_with_block_parent():
    api = FakeNotion()
    api.create_page(("block", "col-1"), "제목", nodes_of(1), icon="💬")
    payload = [c for c in api.calls if c[0] == "POST"][0][2]
    assert payload["parent"] == {"type": "block_id", "block_id": "col-1"}


def test_page_payload_has_title_and_icon():
    api = FakeNotion()
    api.create_page("parent", "제목", nodes_of(1), icon="📞")
    payload = [c for c in api.calls if c[0] == "POST"][0][2]
    assert payload["parent"] == {"page_id": "parent"}
    assert payload["icon"] == {"type": "emoji", "emoji": "📞"}
    assert json.loads(json.dumps(payload["properties"]))["title"]["title"][0]["text"]["content"] == "제목"
