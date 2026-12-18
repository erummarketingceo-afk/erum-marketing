"""구글 시트 읽기/쓰기.

두 가지 연결을 같은 인터페이스로 쓴다.
- `google`: 서비스 계정 키(GOOGLE_SERVICE_ACCOUNT_JSON). GitHub Actions 실행용.
- `gog`: 이 환경의 구글 연결(gog CLI). 개발 중 실제 시트로 검증할 때 쓴다.

모든 구조 변경(탭 복제, 셀 쓰기)은 Sheets API batchUpdate 요청 하나로 보낸다.
"""

import json
import logging
import os
import re
import subprocess
import tempfile
import time

from .cycle import date_label, date_serial, parse_date
from .media import MEDIA_CLASSES

LOG = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
RATE_RETRY_WAITS = (15.0, 30.0, 60.0, 60.0)


class SheetsError(RuntimeError):
    pass


def _norm_metadata(raw: dict) -> dict:
    sheets = []
    for sheet in raw.get("sheets", []) or []:
        props = sheet.get("properties") or {}
        grid = props.get("gridProperties") or {}
        sheets.append({
            "title": props.get("title", ""),
            "sheet_id": props.get("sheetId"),
            "index": props.get("index", 0),
            "columns": grid.get("columnCount"),
            "rows": grid.get("rowCount"),
            "frozen_rows": grid.get("frozenRowCount"),
            "frozen_cols": grid.get("frozenColumnCount"),
            "conditional_rules": len(sheet.get("conditionalFormats") or []),
        })
    sheets.sort(key=lambda s: s["index"])
    timezone = (raw.get("properties") or {}).get("timeZone") or raw.get("timeZone")
    return {"title": raw.get("title") or (raw.get("properties") or {}).get("title"),
            "timezone": timezone, "sheets": sheets}


class SheetClient:
    def __init__(self, backend: str = "auto"):
        self.backend = self._pick(backend)
        self._cache = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    @staticmethod
    def _pick(backend: str) -> str:
        if backend and backend != "auto":
            return backend
        if os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"):
            return "google"
        return "gog"

    # ------------------------------------------------------------- 공통
    def _google_call(self, fn, what: str):
        """구글 API 호출. 끊김/5xx는 잠깐 쉬고 다시 보낸다(BrokenPipe 등)."""
        waits = (0.0, 5.0, 15.0, 30.0)
        last = None
        for wait in waits:
            if wait:
                time.sleep(wait)
            try:
                return fn()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError,
                    TimeoutError, OSError) as exc:
                last = exc
                LOG.warning("%s 호출이 끊겨 다시 시도합니다: %s", what, exc)
            except Exception as exc:  # noqa: BLE001 - 5xx만 재시도하고 나머지는 올린다
                status = getattr(getattr(exc, "resp", None), "status", None)
                try:
                    status = int(status)
                except (TypeError, ValueError):
                    status = None
                if status is None or (status < 500 and status != 429):
                    raise
                last = exc
                LOG.warning("%s 서버 오류(%s). 다시 시도합니다: %s", what, status, exc)
        raise SheetsError(f"{what} 실패(재시도 후): {last}")

    def metadata(self, sheet_id: str) -> dict:
        key = ("meta", sheet_id)
        if key in self._cache:
            return self._cache[key]
        if self.backend == "google":
            result = _norm_metadata(self._google_call(
                lambda: self._google().spreadsheets().get(
                    spreadsheetId=sheet_id,
                    fields="properties,sheets.properties,sheets.conditionalFormats").execute(),
                "시트 정보"))
        else:
            result = _norm_metadata(self._gog(["sheets", "metadata", sheet_id]))
        self._cache[key] = result
        return result

    def values(self, sheet_id: str, a1: str, render: str = "FORMATTED_VALUE") -> list:
        key = ("values", sheet_id, a1, render)
        if key in self._cache:
            return self._cache[key]
        if self.backend == "google":
            resp = self._google_call(
                lambda: self._google().spreadsheets().values().get(
                    spreadsheetId=sheet_id, range=a1, valueRenderOption=render).execute(),
                "시트 읽기")
            result = resp.get("values", [])
        else:
            args = ["sheets", "get", sheet_id, a1]
            if render and render != "FORMATTED_VALUE":
                args += ["--render", render]
            out = self._gog(args)
            result = (out or {}).get("values", []) or []
        self._cache[key] = result
        return result

    def hyperlinks(self, sheet_id: str, a1: str) -> dict:
        """범위 안 셀의 링크를 {시트 행번호: 첫 URL} 로 읽는다.

        회차 탭 C열(매체+링크)에는 글 주소가 링크로만 들어 있어, 값만 읽으면 주소를 잃는다.
        실패하면 빈 사전을 돌려주고 부르는 쪽이 링크 없이 진행한다.
        """
        key = ("links", sheet_id, a1)
        if key in self._cache:
            return self._cache[key]
        try:
            if self.backend == "google":
                result = self._google_hyperlinks(sheet_id, a1)
            else:
                result = self._gog_hyperlinks(sheet_id, a1)
        except Exception as exc:  # noqa: BLE001 - 링크는 있으면 좋은 정보라 실패해도 계속
            LOG.warning("회차 탭 링크를 읽지 못했습니다(%s): %s", a1, exc)
            result = {}
        self._cache[key] = result
        return result

    def _google_hyperlinks(self, sheet_id: str, a1: str) -> dict:
        resp = self._google_call(
            lambda: self._google().spreadsheets().get(
                spreadsheetId=sheet_id, ranges=[a1], includeGridData=True,
                fields="sheets(data(startRow,rowData(values(hyperlink,textFormatRuns))))").execute(),
            "시트 링크 읽기")
        start_row = _range_start_row(a1)
        result = {}
        for sheet in resp.get("sheets", []) or []:
            for block in sheet.get("data", []) or []:
                offset = int(block.get("startRow") or start_row - 1)
                for row_offset, row in enumerate(block.get("rowData", []) or []):
                    url = _row_link(row.get("values", []) or [])
                    if url:
                        result[offset + row_offset + 1] = url
        return result

    def _gog_hyperlinks(self, sheet_id: str, a1: str) -> dict:
        payload = self._gog(["sheets", "links", "get", sheet_id, a1])
        return _parse_gog_links(payload, _range_start_row(a1))

    # ------------------------------------------------------------- 값 쓰기(탭 아이디 불필요)
    def update_values(self, sheet_id: str, a1: str, rows: list,
                      input_mode: str = "RAW") -> dict:
        """범위에 값을 쓴다(서식·링크 없이 값만). 탭 아이디가 없어도 된다.

        `수집 이력` 같은 단순 기록 탭에 쓴다. 회차 탭 순위 표는 `write_rows` 를 쓴다.
        """
        if not rows:
            return {}
        self.clear_cache()
        if self.backend == "google":
            return self._google_call(
                lambda: self._google().spreadsheets().values().update(
                    spreadsheetId=sheet_id, range=a1, valueInputOption=input_mode,
                    body={"values": rows}).execute(),
                "시트 값 쓰기")
        return self._gog(["sheets", "update", sheet_id, a1,
                          f"--values-json={json.dumps(rows, ensure_ascii=False)}",
                          "--input", input_mode])

    def append_values(self, sheet_id: str, a1: str, rows: list,
                      input_mode: str = "RAW") -> dict:
        """표 끝에 행을 덧붙인다(값만). 탭 아이디가 없어도 된다."""
        if not rows:
            return {}
        self.clear_cache()
        if self.backend == "google":
            return self._google_call(
                lambda: self._google().spreadsheets().values().append(
                    spreadsheetId=sheet_id, range=a1, valueInputOption=input_mode,
                    insertDataOption="OVERWRITE", body={"values": rows}).execute(),
                "시트 행 덧붙이기")
        return self._gog(["sheets", "append", sheet_id, a1,
                          f"--values-json={json.dumps(rows, ensure_ascii=False)}",
                          "--input", input_mode])

    def batch_update(self, sheet_id: str, requests: list, *, retry=True) -> dict:
        if not requests:
            return {}
        self.clear_cache()  # 쓰기 뒤에는 다시 읽어야 한다(탭 복제 등).
        if self.backend == "google":
            if not retry:
                return self._google().spreadsheets().batchUpdate(
                    spreadsheetId=sheet_id, body={"requests": requests}).execute()
            return self._google_call(
                lambda: self._google().spreadsheets().batchUpdate(
                    spreadsheetId=sheet_id, body={"requests": requests}).execute(),
                "시트 쓰기")
        # gog는 작업공간 기준 상대 경로만 받으므로 작업공간 안에 임시 파일을 만든다.
        root = os.environ.get("WORKSPACE_ROOT") or "/workspace"
        folder = os.path.join(root, "tmp") if os.path.isdir(os.path.join(root, "tmp")) else root
        if not os.path.isdir(folder):
            folder = os.getcwd()
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                             encoding="utf-8", dir=folder)
        json.dump(requests, handle, ensure_ascii=False)
        handle.close()
        path = handle.name
        try:
            relative = os.path.relpath(path, root) if os.path.isdir(root) else path
            return self._gog(["sheets", "batch-request", "--force",
                              f"--requests-json=@{relative}", sheet_id])
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    # ------------------------------------------------------------- 백엔드
    _service = None

    def _google(self):
        if self._service is None:
            from google.oauth2.service_account import Credentials
            from googleapiclient.discovery import build

            raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
            path = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
            if raw:
                info = json.loads(raw)
                creds = Credentials.from_service_account_info(info, scopes=SCOPES)
            elif path:
                creds = Credentials.from_service_account_file(path, scopes=SCOPES)
            else:
                raise SheetsError("GOOGLE_SERVICE_ACCOUNT_JSON 이 없습니다.")
            self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return self._service

    def _gog(self, args: list) -> dict:
        """gog CLI 호출. 읽기 전용 명령에는 --readonly를 붙여 토큰 갱신을 허용한다."""
        command = ["gog"]
        account = os.getenv("GOG_ACCOUNT")
        if account:
            command += ["--account", account]
        if args and args[0] in ("sheets",) and len(args) > 1 and args[1] in (
                "metadata", "get", "links"):
            command.append("--readonly")
        command += args + ["--json"]
        last = ""
        for attempt in range(len(RATE_RETRY_WAITS) + 1):
            proc = subprocess.run(command, capture_output=True, text=True, timeout=180)
            text = proc.stdout.strip() or proc.stderr.strip()
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError:
                payload = None
            if payload and payload.get("ok"):
                return payload.get("data") or {}
            last = (payload or {}).get("message") or text[:500]
            rate_limited = (payload or {}).get("code") == "rate_limited" or proc.returncode == 7
            if not rate_limited or attempt >= len(RATE_RETRY_WAITS):
                break
            wait = RATE_RETRY_WAITS[attempt]
            LOG.warning("구글 시트 호출 제한(%s). %.0f초 뒤 다시 시도합니다. (%s)",
                        payload.get("code") if payload else proc.returncode, wait, args[:2])
            time.sleep(wait)
        raise SheetsError(f"gog {' '.join(args[:3])} 실패: {last}")


# ------------------------------------------------------------------ 링크 파싱
def _range_start_row(a1: str) -> int:
    """`'12월'!C3:C1000` 에서 3을 읽는다."""
    match = re.search(r"![A-Za-z]*(\d+)", a1 or "")
    return int(match.group(1)) if match else 1


def _cell_link(cell: dict) -> str:
    if not isinstance(cell, dict):
        return ""
    if cell.get("hyperlink"):
        return str(cell["hyperlink"]).strip()
    for run in cell.get("textFormatRuns", []) or []:
        link = (run.get("format") or {}).get("link") or {}
        if link.get("uri"):
            return str(link["uri"]).strip()
    return ""


def _row_link(values: list) -> str:
    """한 행에서 첫 링크(보통 C열 매체 칸)를 찾는다."""
    for cell in values:
        url = _cell_link(cell)
        if url:
            return url
    return ""


def _parse_gog_links(payload, start_row: int) -> dict:
    """gog `sheets links get` 결과를 {행번호: URL} 로 바꾼다.

    gog 출력 모양이 바뀌어도 읽히도록 목록/행 목록/중첩 세 모양을 모두 받는다.
    """
    result = {}

    def take(container):
        link = None
        if isinstance(container, str):
            link = container
        elif isinstance(container, dict):
            for name in ("url", "uri", "link", "hyperlink", "value"):
                value = container.get(name)
                if isinstance(value, str) and value.strip().startswith("http"):
                    link = value
                    break
        if link:
            return str(link).strip().split()[0]
        return ""

    def walk(node, row_number):
        if isinstance(node, list):
            if node and all(isinstance(item, (dict, str)) for item in node):
                # 행 단위 목록: 한 항목이 한 행의 링크 목록일 수 있다.
                if any(isinstance(item, list) for item in node):
                    for offset, item in enumerate(node):
                        walk(item, row_number + offset)
                    return
            for item in node:
                link = take(item)
                if link and row_number not in result:
                    result[row_number] = link
                    return
        elif isinstance(node, dict):
            link = take(node)
            if link:
                result.setdefault(row_number, link)

    # 자주 쓰는 모양: {"values": [[{"url": ...}], ...]} / {"links": [...]}
    for name in ("values", "links", "rows", "cells", "data", "items"):
        if isinstance(payload, dict) and name in payload:
            node = payload[name]
            if isinstance(node, list):
                for offset, item in enumerate(node):
                    if isinstance(item, dict) and "row" in item:
                        try:
                            row_number = int(item["row"])
                        except (TypeError, ValueError):
                            row_number = start_row + offset
                        link = take(item)
                        if link:
                            result.setdefault(row_number, link)
                    else:
                        walk(item, start_row + offset)
            return result
    walk(payload, start_row)
    return result


# ------------------------------------------------------------------ 탭 다루기
def _norm_title(title: str) -> str:
    return "".join(str(title or "").split())


def find_tab(meta: dict, title: str):
    wanted = _norm_title(title)
    for tab in meta["sheets"]:
        if _norm_title(tab["title"]) == wanted:
            return tab
    for tab in meta["sheets"]:
        stripped = re.sub(r"^\d{2,4}년", "", _norm_title(tab["title"]))
        if stripped == wanted:
            return tab
    return None


def archive_tab(meta: dict):
    for tab in meta["sheets"]:
        if "모든" in tab["title"] and "발행" in tab["title"]:
            return tab
    return None


def col_letter(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


def find_table(rows, today) -> dict | None:
    """탭 값에서 순위 표의 머리글 행을 찾는다.

    `1번 구조`에서는 탭 맨 위에 글 발행 채널 목록이 있고 그 아래에 순위 표가 있다.
    그래서 머리글 행을 2행으로 고정하지 않고, '핵심 키워드'(또는 '키워드')로 시작하면서
    오른쪽에 날짜 칸이 있는 행을 찾는다.
    """
    for index, row in enumerate(rows or [], start=1):
        if not row:
            continue
        first = str(row[0]).strip()
        if first not in ("핵심 키워드", "키워드"):
            continue
        dates = []
        for col, value in enumerate(row, start=1):
            if col < 4:
                continue
            day = parse_date(value, today)
            if day is not None:
                dates.append((col, day))
        if dates:
            return {"header_row": index, "dates": dates, "last_col": max(col for col, _ in dates)}
    return None


def read_table(client: SheetClient, sheet_id: str, tab_title: str, today) -> dict | None:
    rows = client.values(sheet_id, f"'{tab_title}'!A1:ZZ60")
    return find_table(rows, today)


def find_channel_block(rows, table_header_row: int | None = None) -> dict | None:
    """순위 표 머리글 위쪽에 있는 `글 발행 블로그/카페 목록` 블록을 읽는다."""
    limit = table_header_row or len(rows or []) + 1
    for index, row in enumerate(rows or [], start=1):
        if index >= limit:
            break
        cells = [str(cell).strip() for cell in (row or [])]
        joined = " ".join(cells)
        if "채널 구분" not in joined or ("블로그 ID" not in joined and "카페" not in joined):
            continue
        channels = []
        for data in (rows or [])[index:]:
            values = [str(cell).strip() for cell in (data or [])]
            values += [""] * (5 - len(values))
            if not any(values):
                break
            if values[0].startswith(("📊", "📋", "■")):
                break
            channels.append({"kind": values[0], "id": values[1], "mode": values[2],
                             "media": values[3], "brands": values[4]})
        return {"header_row": index, "header": cells, "channels": channels}
    return None


def read_header_dates(client: SheetClient, sheet_id: str, tab_title: str, today) -> list:
    """순위 표 머리글의 (열번호, 날짜) 목록. 표를 찾지 못하면 빈 목록."""
    table = read_table(client, sheet_id, tab_title, today)
    return table["dates"] if table else []


def ensure_grid_columns(client: SheetClient, sheet_id: str, tab: dict, need: int) -> int:
    """탭의 열 수가 모자라면 늘린다(모자라면 머리글 쓰기가 400으로 막힌다).

    직전 회차 탭을 복제하면 열 수가 원본에 맞춰지는데(예: 30일 회차 = 33열),
    다음 회차가 하루 더 길면(12/15~01/14 = 31일 = 34열) 날짜 머리글을 쓸 열이 없어
    `Attempting to write column: 33, beyond the last requested column of: 32` 오류가 난다
    (2026-12-15 에시르의원). 열 수를 모르는 탭(테스트 대역)은 그대로 둔다.
    """
    have = tab.get("columns")
    if have is None:
        return need
    have = int(have)
    if have >= need:
        return have
    client.batch_update(sheet_id, [{
        "appendDimension": {"sheetId": tab["sheet_id"], "dimension": "COLUMNS",
                            "length": need - have}}])
    LOG.info("'%s' 탭 열을 %d개에서 %d개로 늘렸습니다(회차가 %d열 필요).",
             tab["title"], have, need, need)
    return need


def ensure_cycle_tab(client: SheetClient, sheet_id: str, title: str, dates: list,
                    dry_run: bool = False) -> dict:
    """회차 탭을 찾고, 없으면 날짜가 맞는 탭을 복제해 만든다."""
    meta = client.metadata(sheet_id)
    found = find_tab(meta, title)
    if found is not None:
        LOG.info("회차 탭 사용: '%s'", found["title"])
        if dates and not dry_run:
            ensure_grid_columns(client, sheet_id, found, 3 + len(dates))
        return {"tab": found, "created": False, "meta": meta}

    if not dates:
        raise SheetsError("회차 날짜가 비어 있어 탭을 만들 수 없습니다.")
    new_start = dates[0]

    # 복제 원본: 날짜가 가장 가까운(직전) 회차 탭. 없으면 첫 회차 탭.
    ranked = []
    for tab in meta["sheets"]:
        if "모든" in tab["title"] and "발행" in tab["title"]:
            continue
        header = read_header_dates(client, sheet_id, tab["title"], new_start)
        if header:
            ranked.append((header[0][1], tab))
    if not ranked:
        raise SheetsError(f"'{title}' 탭을 복제할 기준 탭을 찾지 못했습니다.")
    past = [item for item in ranked if item[0] < new_start]
    source = max(past, key=lambda item: item[0])[1] if past else min(ranked, key=lambda i: i[0])[1]
    insert_at = source["index"] + 1 if past else min(tab["index"] for _, tab in ranked)

    LOG.info("새 회차 탭 생성: '%s' (복제 원본 '%s', 위치 %d)", title, source["title"], insert_at)
    if dry_run:
        return {"tab": {"title": title, "sheet_id": None, "index": insert_at}, "created": True, "meta": meta}

    client.batch_update(sheet_id, [{
        "duplicateSheet": {
            "sourceSheetId": source["sheet_id"],
            "insertSheetIndex": insert_at,
            "newSheetName": title,
        }
    }])
    meta = client.metadata(sheet_id)
    new_tab = find_tab(meta, title)
    if new_tab is None:
        raise SheetsError(f"복제 후 '{title}' 탭을 찾지 못했습니다.")

    # 날짜 머리글을 새 회차로 채우고, 남는 머리글 칸은 비운다.
    table = read_table(client, sheet_id, title, new_start)
    header_row = table["header_row"] if table else 2
    last_col = 3 + len(dates)
    old_last = table["last_col"] if table else last_col
    ensure_grid_columns(client, sheet_id, new_tab, last_col)
    requests = [_update_header(table, new_tab["sheet_id"], header_row, dates, last_col)]
    # 새 회차의 날짜와 빈 본문을 같은 요청에서 적용한다. 수집이 중간에 끊겨도
    # 복제한 이전 달의 순위가 이번 달의 기입값으로 취급되지 않는다.
    body = {"sheetId": new_tab["sheet_id"], "startRowIndex": header_row,
            "startColumnIndex": 0, "endColumnIndex": max(old_last, last_col)}
    requests.append({"unmergeCells": {"range": dict(body, endColumnIndex=1)}})
    requests.append({"repeatCell": {"range": body, "cell": {},
                                    "fields": "userEnteredValue,textFormatRuns"}})
    if old_last > last_col:
        requests.append({
            "updateCells": {
                "range": {
                    "sheetId": new_tab["sheet_id"],
                    "startRowIndex": header_row - 1,
                    "endRowIndex": header_row,
                    "startColumnIndex": last_col,
                    "endColumnIndex": old_last,
                },
                "rows": [{"values": [{"userEnteredValue": {}}
                                    for _ in range(old_last - last_col)]}],
                "fields": "userEnteredValue",
            }
        })
    client.batch_update(sheet_id, requests)
    LOG.info("새 회차 탭 준비 완료: '%s' (%s~%s, %d일)", title,
             date_label(dates[0]), date_label(dates[-1]), len(dates))
    return {"tab": new_tab, "created": True, "meta": meta}


def _update_header(table, sheet_gid: int, header_row: int, dates: list, last_col: int) -> dict:
    cells = [{"userEnteredValue": {"numberValue": date_serial(day)}} for day in dates]
    return {
        "updateCells": {
            "range": {
                "sheetId": sheet_gid,
                "startRowIndex": header_row - 1,
                "endRowIndex": header_row,
                "startColumnIndex": 3,
                "endColumnIndex": max(last_col, 4),
            },
            "rows": [{"values": cells}],
            "fields": "userEnteredValue",
        }
    }


def parse_table_rows(values, table, today, links: dict | None = None) -> list:
    """탭 전체 값에서 순위 표 데이터 행만 ExistingRow 목록으로 뽑는다."""
    from .archive import ExistingRow

    if not table:
        return []
    start_row = table["header_row"] + 1
    last_col = table["last_col"]
    col_map = dict(table["dates"])
    links = links or {}
    result = []
    last_keyword = ""
    for offset, row in enumerate((values or [])[start_row - 1:], start=start_row):
        cells = list(row) + [""] * max(0, last_col - len(row))
        keyword = str(cells[0]).strip()
        date_text = str(cells[1]).strip()
        media = str(cells[2]).strip()
        if keyword:
            last_keyword = keyword
        elif (date_text or media) and last_keyword:
            keyword = last_keyword
        else:
            last_keyword = ""
            continue
        date = parse_date(cells[1], today)
        ranks = {}
        for col, day in col_map.items():
            value = str(cells[col - 1]).strip()
            if value:
                ranks[day] = value
        result.append(ExistingRow(keyword, date, media, ranks, links.get(offset, "")))
    return result


def read_existing_rows(client: SheetClient, sheet_id: str, tab_title: str, today,
                       links: dict | None = None, table: dict | None = None) -> list:
    """회차 탭 순위 표의 지난 순위를 ExistingRow 목록으로 만든다.

    표 머리글 행은 고정이 아니라 탭 위쪽에서 찾는다(`1번 구조`의 상단 채널 목록을 건드리지 않는다).
    """
    if table is None:
        values = client.values(sheet_id, f"'{tab_title}'!A1:ZZ1000")
        table = find_table(values, today)
    else:
        values = client.values(sheet_id, f"'{tab_title}'!A1:ZZ1000")
    return parse_table_rows(values, table, today, links)


GRID_BORDER = {"style": "SOLID", "color": {"red": 0.80, "green": 0.82, "blue": 0.85}}
# 키워드 묶음 구분선은 얇은 검정 실선(2026-12-11 지시: 굵은 선이 너무 두껍다).
OUTER_BORDER = {"style": "SOLID",
                "colorStyle": {"rgbColor": {"red": 0.0, "green": 0.0, "blue": 0.0}}}


def keyword_group_ranges(rows, start_row: int = 1) -> list:
    """핵심 키워드(A열)가 같은 행 묶음의 (시작행, 끝행). 행 번호는 1부터 센다."""
    groups = []
    idx = 0
    while idx < len(rows):
        keyword = rows[idx].keyword
        end = idx + 1
        while end < len(rows) and rows[end].keyword == keyword:
            end += 1
        if keyword:
            groups.append((start_row + idx, start_row + end - 1))
        idx = end
    return groups


def border_requests(tab_gid: int, rows, start_row: int, width: int, total_rows: int) -> list:
    """키워드 묶음마다 바깥 4면을 검은 실선으로 두른다(안쪽은 연한 회색 격자 유지).

    지난 실행에서 그린 검은 테두리는 먼저 연한 회색 격자로 되돌려, 행이 늘거나 줄어도
    지금 키워드 묶음 경계에만 박스가 남게 한다.
    """
    requests = []
    if total_rows > 0:
        requests.append({"repeatCell": {
            "range": {"sheetId": tab_gid, "startRowIndex": start_row - 1,
                      "endRowIndex": start_row - 1 + total_rows,
                      "startColumnIndex": 0, "endColumnIndex": width},
            "cell": {"userEnteredFormat": {"borders": {"top": GRID_BORDER, "bottom": GRID_BORDER,
                                                       "left": GRID_BORDER, "right": GRID_BORDER}}},
            "fields": "userEnteredFormat.borders"}})
    for first, last in keyword_group_ranges(rows, start_row):
        requests.append({"updateBorders": {
            "range": {"sheetId": tab_gid, "startRowIndex": first - 1, "endRowIndex": last,
                      "startColumnIndex": 0, "endColumnIndex": width},
            "top": OUTER_BORDER, "bottom": OUTER_BORDER,
            "left": OUTER_BORDER, "right": OUTER_BORDER}})
    return requests


def write_rows(client: SheetClient, sheet_id: str, tab_gid: int, dates: list, rows: list,
               blank_rows: int = 0, dry_run: bool = False, start_row: int = 3,
               last_col: int | None = None) -> None:
    """순위 표를 다시 쓴다(키워드, 발행일, 매체 링크, 날짜별 순위).

    start_row는 표의 첫 데이터 행(1부터), 마지막 열은 `3 + 날짜 수`와 기존 표 마지막 열 중 넓은 쪽을 쓴다.
    행이 늘면(새 글 자동 추가) 기존 표 아래에 행을 **끼워 넣어** 그 아래 다른 표를 덮어쓰지 않는다.
    끼워 넣은 행은 위 행 서식을 이어받아 1~5위 초록색/미노출 회색 조건부 서식 범위에 그대로 든다.
    """
    total_rows = max(len(rows), blank_rows)
    if total_rows == 0:
        return
    width = max(3 + len(dates), last_col or 0)
    values = []
    reference_date = dates[0] if dates else None
    for row in rows:
        published = date_label(row.date) if row.date else ""
        # 오래된 글의 발행 연도가 다음 실행에서 달라지지 않도록 보존한다.
        if row.date and parse_date(published, reference_date) != row.date:
            published = row.date.isoformat()
        media_cell = {"userEnteredValue": {"stringValue": row.media}}
        if row.url:
            media_cell["textFormatRuns"] = [{"startIndex": 0, "format": {"link": {"uri": row.url}}}]
        cells = [
            {"userEnteredValue": {"stringValue": row.keyword}},
            {"userEnteredValue": {"stringValue": published}},
            media_cell,
        ]
        for day in dates:
            text = row.ranks.get(day, "")
            cells.append({"userEnteredValue": {"stringValue": text}} if text else {"userEnteredValue": {}})
        cells.extend({"userEnteredValue": {}} for _ in range(width - len(cells)))
        values.append({"values": cells})
    for _ in range(total_rows - len(rows)):
        values.append({"values": [{"userEnteredValue": {}} for _ in range(width)]})

    if dry_run:
        LOG.info("[DRY RUN] %d행 x %d열 시트 쓰기 예정(늘어난 행 %d)",
                 total_rows, width, max(0, total_rows - blank_rows))
        return

    requests = []
    grow = total_rows - blank_rows
    if grow > 0:
        # 표 아래에 다른 표가 있어도 밀어내지 않도록 빈 행을 끼워 넣고 그 자리에 쓴다.
        at = start_row - 1 + max(0, blank_rows)
        requests.append({"insertDimension": {
            "range": {"sheetId": tab_gid, "dimension": "ROWS",
                      "startIndex": at, "endIndex": at + grow},
            "inheritFromBefore": True}})
    requests.append({
        "unmergeCells": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": start_row - 1,
                "endRowIndex": start_row - 1 + total_rows,
                "startColumnIndex": 0,
                "endColumnIndex": 1,
            }
        }
    })
    requests.append({
        "updateCells": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": start_row - 1,
                "endRowIndex": start_row - 1 + total_rows,
                "startColumnIndex": 0,
                "endColumnIndex": width,
            },
            "rows": values,
            "fields": "userEnteredValue,textFormatRuns",
        }
    })
    center = {
        "repeatCell": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": start_row - 1,
                "endRowIndex": 1000,
                "startColumnIndex": 0,
                "endColumnIndex": width,
            },
            "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER",
                                           "verticalAlignment": "MIDDLE"}},
            "fields": "userEnteredFormat(horizontalAlignment,verticalAlignment)",
        }
    }
    # 긴 핵심 키워드(예: '삼성 임직원분들께 드리는 편지 (브랜딩 칼럼)')가 잘리지 않게 A열은 줄바꿈한다.
    wrap = {
        "repeatCell": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": start_row - 1,
                "endRowIndex": 1000,
                "startColumnIndex": 0,
                "endColumnIndex": 1,
            },
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}},
            "fields": "userEnteredFormat.wrapStrategy",
        }
    }
    merges = []
    for first, last in keyword_group_ranges(rows, start_row):
        if first == last:
            continue
        merges.append({"mergeCells": {
            "range": {"sheetId": tab_gid, "startRowIndex": first - 1,
                      "endRowIndex": last, "startColumnIndex": 0, "endColumnIndex": 1},
            "mergeType": "MERGE_ALL"}})

    client.batch_update(sheet_id, requests + [center, wrap] + merges
                        + border_requests(tab_gid, rows, start_row, width, total_rows))
    LOG.info("시트 기록 완료: %d행 x %d열(늘어난 행 %d)", total_rows, width, max(0, grow))


def read_archive_values(client: SheetClient, sheet_id: str) -> list:
    """`모든 글 발행 시트` 값. 탭이 없으면(1번 구조로 옮긴 뒤) 빈 목록."""
    tab = archive_tab(client.metadata(sheet_id))
    if tab is None:
        LOG.info("'모든 글 발행 시트' 탭이 없어 회차 탭 순위 표를 글 목록으로 씁니다.")
        return []
    return client.values(sheet_id, f"'{tab['title']}'!A3:D1000")


def read_archive_header(client: SheetClient, sheet_id: str) -> list:
    tab = archive_tab(client.metadata(sheet_id))
    if tab is None:
        raise SheetsError("'모든 글 발행 시트' 탭이 없습니다.")
    rows = client.values(sheet_id, f"'{tab['title']}'!A2:D2")
    return [str(value).strip() for value in (rows[0] if rows else [])]


def media_validation_request(tab_gid: int, last_row: int = 1000) -> dict:
    """C열 `매체 구분`에 드롭다운(실명 블로그/실명 카페/익명 블로그/익명 카페)을 건다."""
    return {
        "setDataValidation": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": 2,
                "endRowIndex": max(last_row, 3),
                "startColumnIndex": 2,
                "endColumnIndex": 3,
            },
            "rule": {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [{"userEnteredValue": name} for name in MEDIA_CLASSES],
                },
                "showCustomUi": True,
                "strict": False,
            },
        }
    }

