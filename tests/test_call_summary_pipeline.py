import os

from call_summary_sync import pipeline


class FakeDrive:
    def __init__(self):
        self.trashed = []


def fake_download(drive, file_id, path):
    with open(path, "wb") as fh:
        fh.write(b"0" * 10)
    return 10


class FakeNotion:
    def __init__(self):
        self.pages = []
        self.appends = []

    def create_page(self, parent, title, nodes, icon=None):
        page_id = f"page-{len(self.pages)}"
        key = parent[1] if isinstance(parent, (tuple, list)) else parent
        self.pages.append({"parent": parent, "parent_key": key, "title": title,
                           "nodes": nodes, "icon": icon, "id": page_id})
        return {"id": page_id, "url": f"https://notion.so/{page_id}"}

    def update_page(self, page_id, icon=None, title=None):
        return {}

    def append_blocks(self, container_id, blocks, after=None):
        self.appends.append({"container": container_id, "blocks": blocks, "after": after})
        return [{"id": "b1"}]

    def child_page_titles(self, page_id):
        return set()

    def list_children(self, block_id):
        if block_id == pipeline.config.CLIENTS_PARENT_COLUMN_ID:
            return [
                {"id": "client-1", "type": "child_page", "child_page": {"title": "365온결치과"}},
                {"id": "client-2", "type": "child_page", "child_page": {"title": "진행x"}},
            ]
        if block_id == "client-1":
            return [{"id": "col-list", "type": "column_list"}]
        if block_id == "col-list":
            return [{"id": "col-1", "type": "column"}]
        if block_id == "col-1":
            return [
                {"id": "h3", "type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "컴케"}]}},
                {"id": "old-page", "type": "child_page", "child_page": {"title": "12/7 - 라미네이트"}},
            ]
        return []


def make_item(name="통화 테스트_261216_101010.m4a", kind="call", parent="call-parent"):
    return {
        "id": "file-1",
        "name": name,
        "modifiedTime": "2026-12-16T01:10:10Z",
        "_kind": kind,
        "_parent_id": parent,
        "_list_after_id": "list-anchor",
    }


def setup(monkeypatch, summary="- 핵심 하나\n- 핵심 둘", transcript="화자 A: 안녕\n화자 B: 네"):
    monkeypatch.setattr(pipeline.drive_api, "download", fake_download)
    monkeypatch.setattr(pipeline.drive_api, "trash", lambda drive, file_id: None)
    monkeypatch.setattr(pipeline.openai_api, "transcribe", lambda *a, **k: transcript)
    monkeypatch.setattr(pipeline.openai_api, "summarize", lambda *a, **k: summary)
    monkeypatch.setattr(pipeline.config, "DRY_RUN", False)


def test_personal_call_creates_page_and_list_link(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(pipeline.openai_api, "detect_client", lambda *a, **k: None)
    notion = FakeNotion()
    result = pipeline.process_one(notion, FakeDrive(), "key", make_item(), {}, str(tmp_path))

    assert result["status"] == "created"
    assert notion.pages[0]["parent"] == "call-parent"
    assert notion.pages[0]["title"] == "통화 테스트_261216_101010"
    kinds = [n["type"] for n in notion.pages[0]["nodes"]]
    assert kinds[-2:] == ["divider", "heading_2"]
    toggle = notion.pages[0]["nodes"][-1]
    assert toggle["toggle"] is True and toggle["children"][0]["text"].startswith("화자 A")
    link = notion.appends[0]
    assert link["container"] == "call-parent" and link["after"] == "list-anchor"
    assert "link" in link["blocks"][0]["bulleted_list_item"]["rich_text"][0]["text"]


def test_client_call_creates_comke_page_and_mention(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(
        pipeline.openai_api, "detect_client",
        lambda *a, **k: {"client_id": "client-1", "client_name": "365온결치과", "topic": "유튜브 방향"},
    )
    sent = {}
    monkeypatch.setattr(pipeline, "send_telegram", lambda text: sent.setdefault("text", text))
    notion = FakeNotion()

    result = pipeline.process_one(notion, FakeDrive(), "key", make_item(), {}, str(tmp_path))

    client_page = [p for p in notion.pages if p["icon"] == "💬"][0]
    assert client_page["title"] == "12/16 - 유튜브 방향"
    assert client_page["nodes"][0]["type"] == "paragraph"
    assert client_page["nodes"][1]["type"] == "callout"
    assert result["client_notion"]["comke_linked"] is True
    assert result["client_notion"]["comke_column_id"] == "col-1"
    assert "365온결치과" in sent["text"]
    assert "여러분~ 온결치과 전화 컴케 내용 공유 드립니다~" in sent["text"]


def test_client_call_into_column_when_api_allows(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(
        pipeline.openai_api, "detect_client",
        lambda *a, **k: {"client_id": "client-1", "client_name": "365온결치과", "topic": "유튜브 방향"},
    )
    monkeypatch.setattr(pipeline, "send_telegram", lambda text: None)
    notion = FakeNotion()

    result = pipeline.process_one(notion, FakeDrive(), "key", make_item(), {}, str(tmp_path))

    # 컴케 칸을 부모로 쓸 수 있으면 그 자리에 만들고 브라우저 마무리가 필요 없다.
    assert [p["parent_key"] for p in notion.pages if p["icon"] == "💬"] == ["col-1"]
    assert notion.pages[-1]["parent"] == ("block", "col-1")
    assert result["client_notion"]["in_column"] is True
    assert result["client_notion"]["needs_browser_page"] is False
    assert not [a for a in notion.appends if a["container"] == "col-1"]


def test_client_call_falls_back_to_temp_page_and_mention(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(
        pipeline.openai_api, "detect_client",
        lambda *a, **k: {"client_id": "client-1", "client_name": "365온결치과", "topic": "유튜브 방향"},
    )
    monkeypatch.setattr(pipeline, "send_telegram", lambda text: None)
    notion = FakeNotion()
    original = notion.create_page

    def reject_column(parent, title, nodes, icon=None):
        if isinstance(parent, (tuple, list)) and parent[1] == "col-1":
            raise pipeline.NotionError("bad parent", 400, '{"message":"parent is not a page"}')
        return original(parent, title, nodes, icon=icon)

    notion.create_page = reject_column
    result = pipeline.process_one(notion, FakeDrive(), "key", make_item(), {}, str(tmp_path))

    assert result["client_notion"]["in_column"] is False
    assert result["client_notion"]["needs_browser_page"] is True
    mention = [a for a in notion.appends if a["container"] == "col-1"][0]
    assert mention["after"] == "old-page"
    rt = mention["blocks"][0]["paragraph"]["rich_text"][0]
    assert rt["type"] == "mention" and rt["mention"]["page"]["id"] == "page-1"


def test_already_registered_title_is_skipped(monkeypatch, tmp_path):
    setup(monkeypatch)
    notion = FakeNotion()
    existing = {"call-parent": {"통화 테스트_261216_101010"}}
    result = pipeline.process_one(notion, FakeDrive(), "key", make_item(), existing, str(tmp_path))
    assert result["status"] == "already_registered"
    assert result["compact"] is False
    assert notion.pages == []


def test_compact_file_uses_original_title(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(pipeline.openai_api, "detect_client", lambda *a, **k: None)
    notion = FakeNotion()
    item = make_item(name="음성 261210_204217__compact.mp3", kind="voice", parent="voice-parent")
    result = pipeline.process_one(notion, FakeDrive(), "key", item, {}, str(tmp_path))
    assert notion.pages[0]["title"] == "음성 261210_204217"
    assert result["status"] == "created"


def test_budget_exceeded_is_reported(monkeypatch, tmp_path):
    setup(monkeypatch)

    def boom(*a, **k):
        raise pipeline.openai_api.BudgetExceeded("budget")

    monkeypatch.setattr(pipeline.openai_api, "transcribe", boom)
    notion = FakeNotion()
    try:
        pipeline.process_one(notion, FakeDrive(), "key", make_item(), {}, str(tmp_path))
    except pipeline.openai_api.BudgetExceeded:
        assert notion.pages == []
    else:
        raise AssertionError("BudgetExceeded should surface")


def test_md_date_and_title_helpers():
    assert pipeline.md_date("통화 아빠_261215_101010.m4a") == "12/15"
    assert pipeline.md_date("녹음", "2026-12-14T20:17:00Z") == "12/15"
    assert pipeline.page_title("통화 A__compact.mp3") == "통화 A"
    assert pipeline.transcript_node("가" * 250000)[0]["text"][:1] == "가"
    assert len(pipeline.transcript_node("가" * 250000)) == 2
