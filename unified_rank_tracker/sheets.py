"""구글 시트 읽기/쓰기.

두 가지 연결을 같은 인터페이스로 쓴다.
- `google`: 서비스 계정 키(GOOGLE_SERVICE_ACCOUNT_JSON). GitHub Actions 실행용.
- `gog`: 이 환경의 구글 연결(gog CLI). 개발 중 실제 시트로 검증할 때 쓴다.

모든 구조 변경(탭 복제, 셀 쓰기)은 Sheets API batchUpdate 요청 하나로 보낸다.
"""

import json
import logging
import os
import subprocess
import tempfile
import time

from .cycle import date_label, date_serial, parse_date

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
                if status is None or status < 500:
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
                    spreadsheetId=sheet_id, fields="properties,sheets.properties").execute(),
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

    def batch_update(self, sheet_id: str, requests: list) -> dict:
        if not requests:
            return {}
        self.clear_cache()  # 쓰기 뒤에는 다시 읽어야 한다(탭 복제 등).
        if self.backend == "google":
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
        if args and args[0] in ("sheets",) and args[1] in ("metadata", "get", "links"):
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


# ------------------------------------------------------------------ 탭 다루기

def _norm_title(title: str) -> str:
    return "".join(str(title or "").split())


def find_tab(meta: dict, title: str):
    wanted = _norm_title(title)
    for tab in meta["sheets"]:
        if _norm_title(tab["title"]) == wanted:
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


def read_header_dates(client: SheetClient, sheet_id: str, tab_title: str, today) -> list:
    """2행 날짜 머리글을 (열번호, 날짜) 목록으로 읽는다(D열부터)."""
    rows = client.values(sheet_id, f"'{tab_title}'!2:2")
    header = rows[0] if rows else []
    result = []
    for idx, value in enumerate(header, start=1):
        if idx < 4:
            continue
        day = parse_date(value, today)
        if day is not None:
            result.append((idx, day))
    return result


def ensure_cycle_tab(client: SheetClient, sheet_id: str, title: str, dates: list,
                    dry_run: bool = False) -> dict:
    """회차 탭을 찾고, 없으면 날짜가 맞는 탭을 복제해 만든다."""
    meta = client.metadata(sheet_id)
    found = find_tab(meta, title)
    if found is not None:
        LOG.info("회차 탭 사용: '%s'", found["title"])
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
    header_cells = [{"userEnteredValue": {"numberValue": date_serial(day)}} for day in dates]
    last_col = 3 + len(dates)
    client.batch_update(sheet_id, [_update_row2(new_tab["sheet_id"], header_cells, last_col)])
    LOG.info("새 회차 탭 준비 완료: '%s' (%s~%s, %d일)", title,
             date_label(dates[0]), date_label(dates[-1]), len(dates))
    return {"tab": new_tab, "created": True, "meta": meta}


def _update_row2(sheet_gid: int, cells: list, last_col: int) -> dict:
    return {
        "updateCells": {
            "range": {
                "sheetId": sheet_gid,
                "startRowIndex": 1,
                "endRowIndex": 2,
                "startColumnIndex": 3,
                "endColumnIndex": max(last_col, 4),
            },
            "rows": [{"values": cells}],
            "fields": "userEnteredValue",
        }
    }


def read_existing_rows(client: SheetClient, sheet_id: str, tab_title: str, today) -> list:
    """회차 탭의 지난 순위를 읽어 ExistingRow 목록으로 만든다."""
    from .archive import ExistingRow

    header = read_header_dates(client, sheet_id, tab_title, today)
    if not header:
        return []
    last_col = max(col for col, _ in header)
    rows = client.values(sheet_id, f"'{tab_title}'!A3:{col_letter(last_col)}1000")
    col_map = {col: day for col, day in header}
    result = []
    for row in rows:
        cells = list(row) + [""] * max(0, last_col - len(row))
        keyword = str(cells[0]).strip()
        if not keyword:
            continue
        date = parse_date(cells[1], today)
        media = str(cells[2]).strip()
        ranks = {}
        for col, day in col_map.items():
            value = str(cells[col - 1]).strip()
            if value:
                ranks[day] = value
        result.append(ExistingRow(keyword, date, media, ranks))
    return result


def write_rows(client: SheetClient, sheet_id: str, tab_gid: int, dates: list, rows: list,
               blank_rows: int = 0, dry_run: bool = False) -> None:
    """A3부터 회차 행 전체를 다시 쓴다(키워드, 발행일, 매체 링크, 날짜별 순위)."""
    total_rows = max(len(rows), blank_rows)
    if total_rows == 0:
        return
    values = []
    for row in rows:
        cells = [
            {"userEnteredValue": {"stringValue": row.keyword}},
            {"userEnteredValue": {"stringValue": date_label(row.date)}},
            {
                "userEnteredValue": {"stringValue": row.media},
                "textFormatRuns": [{"startIndex": 0, "format": {"link": {"uri": row.url}}}],
            },
        ]
        for day in dates:
            text = row.ranks.get(day, "")
            cells.append({"userEnteredValue": {"stringValue": text}} if text else {"userEnteredValue": {}})
        values.append({"values": cells})
    for _ in range(total_rows - len(rows)):
        values.append({"values": [{"userEnteredValue": {}} for _ in range(3 + len(dates))]})

    if dry_run:
        LOG.info("[DRY RUN] %d행 x %d열 시트 쓰기 예정", total_rows, 3 + len(dates))
        return

    request = {
        "updateCells": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": 2,
                "endRowIndex": 2 + total_rows,
                "startColumnIndex": 0,
                "endColumnIndex": 3 + len(dates),
            },
            "rows": values,
            "fields": "userEnteredValue,textFormatRuns",
        }
    }
    center = {
        "repeatCell": {
            "range": {
                "sheetId": tab_gid,
                "startRowIndex": 2,
                "endRowIndex": 1000,
                "startColumnIndex": 0,
                "endColumnIndex": 3 + len(dates),
            },
            "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER",
                                           "verticalAlignment": "MIDDLE"}},
            "fields": "userEnteredFormat(horizontalAlignment,verticalAlignment)",
        }
    }
    client.batch_update(sheet_id, [request, center])
    LOG.info("시트 기록 완료: %d행 x %d열", total_rows, 3 + len(dates))


def read_archive_values(client: SheetClient, sheet_id: str) -> list:
    tab = archive_tab(client.metadata(sheet_id))
    if tab is None:
        raise SheetsError("'모든 글 발행 시트' 탭이 없습니다.")
    return client.values(sheet_id, f"'{tab['title']}'!A3:C1000")
