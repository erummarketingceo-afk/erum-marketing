import json

from call_summary_sync.md2blocks import (
    blocks_json,
    parse_markdown,
    rich_text,
    to_block_json,
)


def types_of(nodes):
    return [n["type"] for n in nodes]


def test_headings_and_paragraphs():
    md = "# 제목\n\n## 1. 핵심 요약\n\n### 1.1 세부\n\n#### 더 세부\n\n보통 문단입니다."
    nodes = parse_markdown(md)
    assert types_of(nodes) == ["heading_1", "heading_2", "heading_3", "heading_4", "paragraph"]
    assert nodes[1]["text"] == "1. 핵심 요약"
    assert nodes[-1]["text"] == "보통 문단입니다."


def test_bullets_with_nesting_and_numbers():
    md = (
        "- 첫 항목\n"
        "- 둘째 항목\n"
        "  - 하위 항목\n"
        "    1. 하위 번호\n"
        "    2. 하위 번호 둘\n"
        "- 셋째 항목"
    )
    nodes = parse_markdown(md)
    assert types_of(nodes) == ["bulleted_list_item"] * 3
    assert [c["type"] for c in nodes[1]["children"]] == ["bulleted_list_item"]
    assert [c["type"] for c in nodes[1]["children"][0]["children"]] == [
        "numbered_list_item",
        "numbered_list_item",
    ]
    assert nodes[1]["children"][0]["children"][1]["text"] == "하위 번호 둘"


def test_blank_line_between_parent_and_child():
    md = "- 상위\n\n  - 하위\n- 다음"
    nodes = parse_markdown(md)
    assert nodes[0]["children"][0]["text"] == "하위"
    assert nodes[1]["text"] == "다음"


def test_table_block():
    md = "| 구분 | 값 |\n| --- | --- |\n| 시간 | 10시 |\n| 장소 | 구리역 |"
    nodes = parse_markdown(md)
    assert nodes[0]["type"] == "table"
    assert nodes[0]["header"] is True
    assert nodes[0]["rows"] == [["구분", "값"], ["시간", "10시"], ["장소", "구리역"]]
    block = to_block_json(nodes[0])
    assert block["table"]["table_width"] == 2
    assert len(block["table"]["children"]) == 3
    assert block["table"]["children"][1]["table_row"]["cells"][1][0]["text"]["content"] == "10시"


def test_huge_table_is_split_into_several_tables():
    header = "| a | b |\n| --- | --- |"
    rows = "\n".join(f"| {i} | 값{i} |" for i in range(200))
    nodes = parse_markdown(header + "\n" + rows)
    assert len(nodes) == 3
    assert all(n["type"] == "table" for n in nodes)
    assert all(n["header"] for n in nodes)
    total = sum(len(n["rows"]) for n in nodes)
    assert total == 203  # 본문 200행 + 표마다 반복된 머리글 3줄
    assert all(len(n["rows"]) <= 90 for n in nodes)


def test_divider_quote_code():
    md = "문단\n\n---\n\n> 인용문\n\n```python\nprint(1)\n```"
    nodes = parse_markdown(md)
    assert types_of(nodes) == ["paragraph", "divider", "quote", "code"]
    assert nodes[3]["text"] == "print(1)"
    assert nodes[3]["language"] == "python"


def test_toggle_heading_with_transcript():
    md = "요약\n\n---\n\n<toggle heading=\"h2\">\n전체 녹취록\n\n화자 A: 안녕하세요\n화자 B: 네\n</toggle>\n"
    nodes = parse_markdown(md)
    toggle = nodes[-1]
    assert toggle["type"] == "heading_2" and toggle["toggle"] is True
    assert toggle["children"][0]["type"] == "paragraph"
    block = to_block_json(toggle)
    assert block["heading_2"]["is_toggleable"] is True
    assert "화자 B: 네" in json.dumps(block, ensure_ascii=False)


def test_callout_block():
    md = '<callout icon="🔥" color="gray_bg">\n결론\n</callout>\n\n본문'
    nodes = parse_markdown(md)
    assert nodes[0]["type"] == "callout"
    block = to_block_json(nodes[0])
    assert block["callout"]["icon"] == {"type": "emoji", "emoji": "🔥"}
    assert block["callout"]["color"] == "gray_bg"
    assert block["callout"]["rich_text"][0]["text"]["content"] == "결론"


def test_inline_formatting():
    rt = rich_text("**굵은** 글자와 `코드` 그리고 [링크](https://example.com) 끝")
    assert rt[0]["annotations"]["bold"] is True
    assert rt[0]["text"]["content"] == "굵은"
    assert any(i.get("annotations", {}).get("code") for i in rt)
    link = [i for i in rt if i["text"].get("link")]
    assert link and link[0]["text"]["content"] == "링크"
    assert link[0]["text"]["link"]["url"] == "https://example.com"


def test_long_text_is_split_under_2000_chars():
    rt = rich_text("가" * 4500)
    assert all(len(i["text"]["content"]) <= 2000 for i in rt)
    assert sum(len(i["text"]["content"]) for i in rt) == 4500


def test_empty_paragraph():
    nodes = parse_markdown("<p />")
    block = to_block_json(nodes[0])
    assert block["type"] == "paragraph"
    assert block["paragraph"]["rich_text"] == []


def test_plain_marker_is_not_confused():
    # [확인 필요]는 링크가 아니라 글자 그대로 남아야 한다.
    rt = rich_text("가격은 [확인 필요]하다")
    assert "".join(i["text"]["content"] for i in rt) == "가격은 [확인 필요]하다"
    assert not any(i["text"].get("link") for i in rt)


def test_children_not_deep_in_single_block_json():
    nodes = parse_markdown("- 상위\n  - 중간\n    - 하위")
    block = to_block_json(nodes[0], include_children=False)
    assert "children" not in block["bulleted_list_item"]
    full = blocks_json(nodes, max_child_depth=2)
    assert full[0]["bulleted_list_item"]["children"][0]["bulleted_list_item"]["children"]
