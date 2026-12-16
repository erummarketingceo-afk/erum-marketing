"""마크다운을 노션 블록 JSON으로 바꾼다.

`notion pages create --file <md>`가 만들어 주던 결과(제목/목록/표/토글/콜아웃)를
Notion REST API로 직접 만들기 위한 변환기다. 지원하는 문법은 지금까지 요약본에
실제로 쓰인 것들이다.

- `#`~`######` 제목
- `-`, `*`, `+` 글머리 목록, `1.` 번호 목록 (들여쓰기로 하위 항목)
- `| a | b |` 표 (두 번째 줄이 `---` 구분선이면 머리글 행)
- `---` 구분선, `> ` 인용, ``` 코드 블록
- `<toggle heading="h2">` … `</toggle>` 접이식 제목
- `<callout icon="🔥" color="gray_bg">` … `</callout>` 콜아웃
- 인라인 `**굵게**`, `*기울임*`, `~~취소선~~`, `` `코드` ``, `[글자](주소)`
"""
import re

LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
DIVIDER_RE = re.compile(r"^(\*\*\*|---|___)\s*$")
TOGGLE_RE = re.compile(r'^<toggle(?:\s+heading="(?P<h>h[1-6])")?\s*>\s*$')
CALLOUT_RE = re.compile(r'^<callout(?:\s+icon="(?P<icon>[^"]*)")?(?:\s+color="(?P<color>[^"]*)")?\s*>\s*$')
FENCE_RE = re.compile(r"^```(.*)$")
TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")

MAX_RICH_TEXT_CHARS = 2000
MAX_RICH_TEXT_ITEMS = 100
MAX_TABLE_ROWS = 90  # 표 하나에 넣을 최대 행(요청당 100블록 제한 여유)


def indent_of(line):
    expanded = line.replace("\t", "    ")
    return len(expanded) - len(expanded.lstrip(" "))


def is_blank(line):
    return not line.strip()


def _is_block_start(line):
    s = line.strip()
    return bool(
        LIST_RE.match(line)
        or HEADING_RE.match(s)
        or s.startswith("|")
        or s.startswith(">")
        or DIVIDER_RE.match(s)
        or FENCE_RE.match(s)
        or TOGGLE_RE.match(s)
        or CALLOUT_RE.match(s)
        or s in ("</toggle>", "</callout>")
    )


# ---------------------------------------------------------------- inline


INLINE_RE = re.compile(
    r"(?P<code>`[^`]+`)"
    r"|(?P<link>\[[^\]]+\]\([^)\s]+\))"
    r"|(?P<bold>\*\*.+?\*\*)"
    r"|(?P<strike>~~.+?~~)"
    r"|(?P<italic>\*[^*\s][^*]*\*|_[^_\s][^_]*_)"
)


def parse_inline(text, annotations=None, link=None):
    """인라인 마크다운을 (글자, 서식) 조각 목록으로 나눈다."""
    annotations = dict(annotations or {})
    segments = []
    pos = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            segments.append({"text": text[pos:m.start()], "annotations": dict(annotations), "link": link})
        kind = m.lastgroup
        token = m.group(0)
        if kind == "code":
            inner = dict(annotations)
            inner["code"] = True
            segments.append({"text": token[1:-1], "annotations": inner, "link": link})
        elif kind == "link":
            label, url = re.match(r"\[([^\]]+)\]\(([^)\s]+)\)", token).groups()
            segments.extend(parse_inline(label, annotations, url))
        elif kind == "bold":
            inner = dict(annotations)
            inner["bold"] = True
            segments.extend(parse_inline(token[2:-2], inner, link))
        elif kind == "strike":
            inner = dict(annotations)
            inner["strikethrough"] = True
            segments.extend(parse_inline(token[2:-2], inner, link))
        elif kind == "italic":
            inner = dict(annotations)
            inner["italic"] = True
            segments.extend(parse_inline(token[1:-1], inner, link))
        pos = m.end()
    if pos < len(text):
        segments.append({"text": text[pos:], "annotations": dict(annotations), "link": link})
    return [s for s in segments if s["text"]]


def _split_long(segment):
    if len(segment["text"]) <= MAX_RICH_TEXT_CHARS:
        return [segment]
    out = []
    text = segment["text"]
    for i in range(0, len(text), MAX_RICH_TEXT_CHARS):
        piece = dict(segment)
        piece["text"] = text[i:i + MAX_RICH_TEXT_CHARS]
        out.append(piece)
    return out


def rich_text(text):
    """문자열을 노션 rich_text 배열로. 2000자 제한과 100개 제한을 지킨다."""
    if not text:
        return []
    segments = []
    for seg in parse_inline(text):
        segments.extend(_split_long(seg))
    out = []
    for seg in segments:
        item = {"type": "text", "text": {"content": seg["text"]}}
        if seg.get("link"):
            item["text"]["link"] = {"url": seg["link"]}
        ann = seg.get("annotations") or {}
        for key in ("bold", "italic", "strikethrough", "code"):
            if ann.get(key):
                item["annotations"] = {**item.get("annotations", {}), key: True}
        out.append(item)
    if len(out) > MAX_RICH_TEXT_ITEMS:
        print(f"warn: rich_text truncated ({len(out)} > {MAX_RICH_TEXT_ITEMS})", flush=True)
    return out[:MAX_RICH_TEXT_ITEMS]


# ---------------------------------------------------------------- blocks


def _parse_sequence(lines, i, indent_floor):
    nodes = []
    while i < len(lines):
        line = lines[i]
        if is_blank(line):
            i += 1
            continue
        ind = indent_of(line)
        if ind < indent_floor:
            break
        stripped = line.strip()

        m = LIST_RE.match(line)
        if m:
            numbered = m.group(2)[0].isdigit()
            node = {
                "type": "numbered_list_item" if numbered else "bulleted_list_item",
                "text": m.group(3).strip(),
                "children": [],
            }
            item_indent = ind
            i += 1
            # 이어지는 들여쓴 문단은 항목 본문에 붙인다.
            while i < len(lines) and not is_blank(lines[i]):
                nxt = lines[i]
                if LIST_RE.match(nxt) or _is_block_start(nxt):
                    break
                if indent_of(nxt) <= item_indent:
                    break
                node["text"] += "\n" + nxt.strip()
                i += 1
            # 하위 목록 (사이에 빈 줄이 있어도 들여쓰였으면 하위 항목으로 본다)
            look = i
            while look < len(lines) and is_blank(lines[look]):
                look += 1
            if look < len(lines) and indent_of(lines[look]) > item_indent and LIST_RE.match(lines[look]):
                i = look
                children, i = _parse_sequence(lines, i, item_indent + 1)
                node["children"] = children
            nodes.append(node)
            continue

        h = HEADING_RE.match(stripped)
        if h:
            level = min(len(h.group(1)), 4)
            nodes.append({"type": f"heading_{level}", "text": h.group(2).strip(), "children": []})
            i += 1
            continue

        t = TOGGLE_RE.match(stripped)
        if t:
            inner, i = _collect_container(lines, i + 1, "</toggle>")
            level = (t.group("h") or "h2")[1]
            text, children = _split_container_body(inner)
            nodes.append({
                "type": f"heading_{min(int(level), 4)}",
                "text": text,
                "toggle": True,
                "children": children,
            })
            continue

        c = CALLOUT_RE.match(stripped)
        if c:
            inner, i = _collect_container(lines, i + 1, "</callout>")
            text, children = _split_container_body(inner)
            nodes.append({
                "type": "callout",
                "text": text,
                "icon": c.group("icon") or "",
                "color": c.group("color") or "default",
                "children": children,
            })
            continue

        if stripped in ("<p />", "<p/>", "<p>", "</p>"):
            nodes.append({"type": "paragraph", "text": "", "children": []})
            i += 1
            continue

        if stripped.startswith("|"):
            rows = []
            i0 = i
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            nodes.extend(_table_nodes(rows))
            if i == i0:
                i += 1
            continue

        if DIVIDER_RE.match(stripped):
            nodes.append({"type": "divider", "text": ""})
            i += 1
            continue

        if stripped.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].lstrip())
                i += 1
            nodes.append({"type": "quote", "text": "\n".join(buf), "children": []})
            continue

        f = FENCE_RE.match(stripped)
        if f:
            lang = f.group(1).strip() or "plain text"
            i += 1
            buf = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1  # 닫는 울타리
            nodes.append({"type": "code", "text": "\n".join(buf), "language": lang, "children": []})
            continue

        # 일반 문단: 빈 줄이나 다른 블록이 나올 때까지 이어 붙인다.
        buf = []
        while i < len(lines) and not is_blank(lines[i]):
            if buf and _is_block_start(lines[i]):
                break
            buf.append(lines[i].strip())
            i += 1
        nodes.append({"type": "paragraph", "text": "\n".join(buf), "children": []})
    return nodes, i


def _collect_container(lines, i, closing):
    inner = []
    while i < len(lines):
        if lines[i].strip() == closing:
            return inner, i + 1
        inner.append(lines[i])
        i += 1
    return inner, i


def _split_container_body(inner_lines):
    """토글/콜아웃 안의 첫 문단은 블록 제목, 나머지는 하위 블록으로 나눈다.

    `notion` CLI가 `<toggle heading="h2">\n전체 녹취록\n\n본문`을 제목 '전체 녹취록'과
    본문 하위 블록으로 만들던 것과 같은 결과를 낸다.
    """
    blocks = _parse_sequence(inner_lines, 0, 0)[0]
    if not blocks:
        return "", []
    first = blocks[0]
    if first["type"] == "paragraph":
        return first.get("text", ""), (first.get("children") or []) + blocks[1:]
    return "", blocks


def _table_nodes(rows):
    """표를 노드로 만든다. 한 요청에 100블록까지만 넣을 수 있어 행이 많으면 표를 나는다."""
    node = _table_node(rows)
    if node["type"] != "table" or len(node["rows"]) <= MAX_TABLE_ROWS:
        return [node]
    header = node["rows"][0] if node["header"] else None
    body = node["rows"][1:] if node["header"] else node["rows"]
    step = MAX_TABLE_ROWS - (1 if header else 0)
    out = []
    for start in range(0, len(body), step):
        part = ([header] if header else []) + body[start:start + step]
        part_node = dict(node)
        part_node["rows"] = part
        part_node["header"] = bool(header)
        out.append(part_node)
    return out


def _table_node(rows):
    cells = []
    for row in rows:
        if TABLE_SEP_RE.match(row):
            continue
        body = row.strip()
        if body.startswith("|"):
            body = body[1:]
        if body.endswith("|"):
            body = body[:-1]
        cells.append([c.strip() for c in body.split("|")])
    if not cells:
        return {"type": "paragraph", "text": "", "children": []}
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]
    header = len(rows) > 1 and bool(TABLE_SEP_RE.match(rows[1]))
    return {"type": "table", "text": "", "rows": cells, "header": header, "children": []}


def parse_markdown(md):
    """마크다운 문자열을 블록 노드 목록으로."""
    lines = md.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return _parse_sequence(lines, 0, 0)[0]


def to_block_json(node, include_children=True, max_child_depth=2):
    """노드 하나를 노션 블록 JSON으로. 하위 블록은 max_child_depth 단계까지만 넣는다."""
    kind = node["type"]
    children = node.get("children") or []
    payload = {}
    if kind in ("paragraph", "quote", "code", "heading_1", "heading_2", "heading_3", "heading_4",
                "bulleted_list_item", "numbered_list_item", "toggle"):
        payload["rich_text"] = rich_text(node.get("text", ""))
        if kind in ("heading_1", "heading_2", "heading_3", "heading_4"):
            if node.get("toggle"):
                payload["is_toggleable"] = True
        if kind == "code":
            payload["language"] = node.get("language") or "plain text"
    elif kind == "callout":
        payload["rich_text"] = rich_text(node.get("text", ""))
        payload["color"] = node.get("color") or "default"
        icon = node.get("icon") or ""
        if icon:
            payload["icon"] = {"type": "emoji", "emoji": icon}
    elif kind == "divider":
        pass
    elif kind == "table":
        rows = node.get("rows") or []
        payload["table_width"] = len(rows[0]) if rows else 1
        payload["has_column_header"] = bool(node.get("header"))
        payload["has_row_header"] = False
        # 표는 행이 같은 요청에 들어 있어야 만들어지므로 깊이 제한과 무관하게 넣는다.
        payload["children"] = [
            {
                "object": "block",
                "type": "table_row",
                "table_row": {"cells": [rich_text(c) for c in row]},
            }
            for row in rows
        ]
        children = []
    else:
        payload["rich_text"] = rich_text(node.get("text", ""))

    block = {"object": "block", "type": kind, kind: payload}

    if include_children and children and kind != "table" and max_child_depth > 0:
        if kind in ("paragraph", "quote", "code", "divider"):
            children = []
        if children:
            payload["children"] = [
                to_block_json(c, include_children=True, max_child_depth=max_child_depth - 1)
                for c in children
            ]
    return block


def blocks_json(nodes, max_child_depth=2):
    return [to_block_json(n, max_child_depth=max_child_depth) for n in nodes]
