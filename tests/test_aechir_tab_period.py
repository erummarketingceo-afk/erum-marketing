"""에시르 트래커 회차 탭 규칙 테스트.

실행: python -m tests.test_aechir_tab_period  (저장소 루트에서)
실제 구글 시트에는 접속하지 않는다(가짜 서비스 객체 사용).
"""

from datetime import date

from aechir_rank_tracker import sheets_writer as sw


class _Req:
    def __init__(self, result=None):
        self._result = result or {}

    def execute(self):
        return self._result


class _FakeValues:
    def __init__(self, state):
        self.state = state

    def get(self, spreadsheetId, range):
        return _Req({"values": []})

    def clear(self, spreadsheetId, range):
        self.state["cleared"].append(range)
        return _Req({})


class _FakeSpreadsheets:
    def __init__(self, state):
        self.state = state

    def get(self, spreadsheetId, fields=None):
        tabs = self.state["tabs"]
        return _Req({"sheets": [
            {"properties": {"title": t["title"], "sheetId": t["sheet_id"], "index": t["index"]}}
            for t in tabs
        ]})

    def batchUpdate(self, spreadsheetId, body):
        self.state["requests"].append(body["requests"][0])
        request = body["requests"][0]
        if "duplicateSheet" in request:
            dup = request["duplicateSheet"]
            self.state["tabs"].append({
                "title": dup["newSheetName"],
                "sheet_id": 100 + len(self.state["tabs"]),
                "index": dup["insertSheetIndex"],
            })
        return _Req({})

    def values(self):
        return _FakeValues(self.state)


class _FakeService:
    def __init__(self):
        self.state = {"tabs": [
            {"title": "채널관리", "sheet_id": 1, "index": 0},
            {"title": "11~12월", "sheet_id": 2, "index": 1},
        ], "requests": [], "cleared": []}

    def spreadsheets(self):
        return _FakeSpreadsheets(self.state)


def test_period_start_and_titles():
    assert sw.contract_period_start(date(2026, 12, 1)) == date(2026, 11, 15)
    assert sw.contract_period_start(date(2026, 12, 15)) == date(2026, 12, 15)
    assert sw.contract_period_start(date(2027, 1, 10)) == date(2026, 12, 15)
    assert sw.contract_period_start(date(2027, 1, 15)) == date(2027, 1, 15)

    # 2026-12-14까지는 기존 탭(마지막 탭)을 그대로 쓴다
    assert sw.tab_title_for(date(2026, 12, 1)) is None
    assert sw.tab_title_for(date(2026, 12, 14)) is None
    # 2026-12-15부터 새 회차 탭 규칙(시트 기존 이름 규칙 `11~12월`과 동일)
    assert sw.tab_title_for(date(2026, 12, 15)) == "12~1월"
    assert sw.tab_title_for(date(2027, 1, 10)) == "12~1월"
    assert sw.tab_title_for(date(2027, 1, 15)) == "1~2월"


def test_plain_rank():
    assert sw.plain_rank("2위") == "2"
    assert sw.plain_rank("17위") == "17"
    assert sw.plain_rank("미노출") == "미노출"
    assert sw.plain_rank("오류") == "오류"
    assert sw.plain_rank("") == ""


def test_uses_last_tab_before_renewal():
    service = _FakeService()
    assert sw.ensure_current_tab("SID", date(2026, 12, 1), service=service) == "11~12월"
    assert service.state["requests"] == []
    assert service.state["cleared"] == []


def test_creates_new_tab_on_renewal_day():
    service = _FakeService()
    assert sw.ensure_current_tab("SID", date(2026, 12, 15), service=service) == "12~1월"
    assert len(service.state["requests"]) == 1
    dup = service.state["requests"][0]["duplicateSheet"]
    assert dup["sourceSheetId"] == 2
    assert dup["insertSheetIndex"] == 2
    assert dup["newSheetName"] == "12~1월"
    assert service.state["cleared"] == ["'12~1월'!A2:Z1000"]

    # 같은 회차 안에서는 다시 만들지 않는다
    assert sw.ensure_current_tab("SID", date(2026, 12, 20), service=service) == "12~1월"
    assert len(service.state["requests"]) == 1


def test_next_renewal_uses_previous_tab_as_source():
    service = _FakeService()
    assert sw.ensure_current_tab("SID", date(2026, 12, 15), service=service) == "12~1월"
    assert sw.ensure_current_tab("SID", date(2027, 1, 15), service=service) == "1~2월"
    dup = service.state["requests"][-1]["duplicateSheet"]
    assert dup["newSheetName"] == "1~2월"
    previous = [t for t in service.state["tabs"] if t["title"] == "12~1월"][0]
    assert dup["sourceSheetId"] == previous["sheet_id"]  # 직전 회차(12~1월) 탭을 복제


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("모든 회차 탭 테스트 통과")
