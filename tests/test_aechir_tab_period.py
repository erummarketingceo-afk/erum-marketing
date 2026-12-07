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


# 실제 운영 시트와 같은 순서. 새 회차 탭이 앞쪽에 생겨 마지막 탭이 `7~8월`이 된 상태.
REAL_TABS = [
    {"title": "채널관리", "sheet_id": 1, "index": 0},
    {"title": "11~12월", "sheet_id": 2, "index": 1},
    {"title": "10~11월", "sheet_id": 3, "index": 2},
    {"title": "9~10월", "sheet_id": 4, "index": 3},
    {"title": "8~9월", "sheet_id": 5, "index": 4},
    {"title": "7~8월", "sheet_id": 6, "index": 5},
]


class _FakeService:
    def __init__(self, tabs=None):
        self.state = {
            "tabs": [dict(t) for t in (tabs or [REAL_TABS[0], REAL_TABS[1]])],
            "requests": [],
            "cleared": [],
        }

    def spreadsheets(self):
        return _FakeSpreadsheets(self.state)


def test_period_start_and_titles():
    assert sw.contract_period_start(date(2026, 12, 1)) == date(2026, 11, 15)
    assert sw.contract_period_start(date(2026, 12, 15)) == date(2026, 12, 15)
    assert sw.contract_period_start(date(2027, 1, 10)) == date(2026, 12, 15)
    assert sw.contract_period_start(date(2027, 1, 15)) == date(2027, 1, 15)

    # 날짜만으로 회차 탭 이름을 계산한다(탭 순서와 무관).
    assert sw.tab_title_for(date(2026, 12, 1)) == "11~12월"
    assert sw.tab_title_for(date(2026, 12, 7)) == "11~12월"
    assert sw.tab_title_for(date(2026, 12, 14)) == "11~12월"
    assert sw.tab_title_for(date(2026, 12, 15)) == "12~1월"
    assert sw.tab_title_for(date(2027, 1, 10)) == "12~1월"
    assert sw.tab_title_for(date(2027, 1, 15)) == "1~2월"


def test_rank_label():
    assert sw.rank_label("2위") == "2위"
    assert sw.rank_label("2") == "2위"
    assert sw.rank_label("17.0") == "17위"
    assert sw.rank_label("미노출") == "미노출"
    assert sw.rank_label("오류") == "오류"
    assert sw.rank_label("") == ""


def test_picks_period_tab_not_last_tab():
    # 2026-12-04 사고 재현: 마지막 탭이 `7~8월`이어도 `11~12월`을 써야 한다.
    service = _FakeService(REAL_TABS)
    assert sw.ensure_current_tab("SID", date(2026, 12, 7), service=service) == "11~12월"
    assert service.state["requests"] == []
    assert service.state["cleared"] == []


def test_creates_new_tab_on_renewal_day():
    service = _FakeService(REAL_TABS)
    assert sw.ensure_current_tab("SID", date(2026, 12, 15), service=service) == "12~1월"
    assert len(service.state["requests"]) == 1
    dup = service.state["requests"][0]["duplicateSheet"]
    assert dup["sourceSheetId"] == 2  # 직전 회차(11~12월)를 복제, 7~8월이 아님
    assert dup["insertSheetIndex"] == len(REAL_TABS)
    assert dup["newSheetName"] == "12~1월"
    assert service.state["cleared"] == ["'12~1월'!A2:Z1000"]

    # 같은 회차 안에서는 다시 만들지 않는다
    assert sw.ensure_current_tab("SID", date(2026, 12, 20), service=service) == "12~1월"
    assert len(service.state["requests"]) == 1


def test_next_renewal_uses_previous_tab_as_source():
    service = _FakeService(REAL_TABS)
    assert sw.ensure_current_tab("SID", date(2026, 12, 15), service=service) == "12~1월"
    assert sw.ensure_current_tab("SID", date(2027, 1, 15), service=service) == "1~2월"
    dup = service.state["requests"][-1]["duplicateSheet"]
    assert dup["newSheetName"] == "1~2월"
    previous = [t for t in service.state["tabs"] if t["title"] == "12~1월"][0]
    assert dup["sourceSheetId"] == previous["sheet_id"]  # 직전 회차(12~1월) 탭을 복제


def test_matches_tab_title_ignoring_spaces():
    tabs = [
        {"title": "채널관리", "sheet_id": 1, "index": 0},
        {"title": "11~12 월", "sheet_id": 2, "index": 1},
    ]
    service = _FakeService(tabs)
    assert sw.ensure_current_tab("SID", date(2026, 12, 7), service=service) == "11~12 월"
    assert service.state["requests"] == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("모든 회차 탭 테스트 통과")
