import unittest
from datetime import date, timedelta

from unified_rank_tracker.layout import (
    STD_MISSING_BG,
    STD_TOP5_BG,
    STANDARD_HEADER,
    normalize_cycle_tab,
)

DATES = [date(2026, 12, 5) + timedelta(days=offset) for offset in range(31)]


def date_label(day):
    return f"{day.month:02d}/{day.day:02d}"


class FakeClient:
    def __init__(self, values, rules=2):
        self.tab = {"title": "12~1월", "sheet_id": 31, "index": 0, "columns": 34,
                    "rows": 1013, "conditional_rules": rules}
        self.values_rows = values
        self.requests = []

    def metadata(self, sheet_id):
        return {"title": "가짜", "timezone": "Asia/Seoul", "sheets": [dict(self.tab)]}

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        return [list(row) for row in self.values_rows]

    def batch_update(self, sheet_id, requests):
        self.requests.extend(requests)
        return {"replies": [{} for _ in requests]}


OLD_TAB = [
    ["■ 사용법: 크루는 핵심 키워드와 글 링크만 적어 주세요."],
    ["키워드", "발행일", "링크(URL)", "12/05", "12/06"],
    ["상속세 세무사", "12/09", "실명 블로그 / eis43114"],
]


class NormalizeTest(unittest.TestCase):
    def build(self):
        client = FakeClient(OLD_TAB)
        summary = normalize_cycle_tab(client, "s", "12~1월", date(2026, 12, 10), DATES)
        return client, summary

    def test_old_usage_row_is_deleted_so_header_moves_to_row_one(self):
        client, summary = self.build()
        self.assertEqual(summary["deleted_rows"], 1)
        self.assertEqual(client.requests[0]["deleteDimension"]["range"],
                         {"sheetId": 31, "dimension": "ROWS", "startIndex": 0, "endIndex": 1})

    def test_old_conditional_rules_are_removed(self):
        client, _ = self.build()
        deletes = [request for request in client.requests if "deleteConditionalFormatRule" in request]
        self.assertEqual(len(deletes), 2)

    def test_all_cells_go_back_to_white_with_gray_grid(self):
        client, _ = self.build()
        clear = next(request["repeatCell"] for request in client.requests
                     if "repeatCell" in request)
        self.assertEqual(clear["cell"]["userEnteredFormat"]["backgroundColor"],
                         {"red": 1.0, "green": 1.0, "blue": 1.0})
        self.assertEqual(clear["range"]["startColumnIndex"], 0)
        self.assertGreaterEqual(clear["range"]["endColumnIndex"], 34)

    def test_header_is_rewritten_with_standard_labels_and_dates(self):
        client, _ = self.build()
        writes = [request["updateCells"] for request in client.requests if "updateCells" in request]
        header = writes[0]
        self.assertEqual(header["range"]["startRowIndex"], 0)
        cells = [cell["userEnteredValue"].get("stringValue", "") for cell in header["rows"][0]["values"]]
        self.assertEqual(cells[:3], STANDARD_HEADER)
        self.assertEqual(cells[3], "12/05")
        self.assertEqual(cells[3 + len(DATES) - 1], date_label(DATES[-1]))

    def test_green_and_gray_rules_start_at_first_data_row(self):
        client, _ = self.build()
        rules = [request["addConditionalFormatRule"]["rule"] for request in client.requests
                 if "addConditionalFormatRule" in request]
        self.assertEqual(len(rules), 2)
        colors = [rule["booleanRule"]["format"]["backgroundColor"] for rule in rules]
        self.assertIn(STD_TOP5_BG, colors)
        self.assertIn(STD_MISSING_BG, colors)
        for rule in rules:
            self.assertEqual(rule["ranges"][0]["startRowIndex"], 1)   # 2행부터
            self.assertEqual(rule["ranges"][0]["startColumnIndex"], 3)  # D열부터
        green = rules[0]["booleanRule"]["condition"]["values"][0]["userEnteredValue"]
        self.assertIn("^[1-5]위$", green)

    def test_freeze_and_column_widths(self):
        client, _ = self.build()
        freeze = next(request["updateSheetProperties"] for request in client.requests
                      if "updateSheetProperties" in request)
        self.assertEqual(freeze["properties"]["gridProperties"],
                         {"frozenRowCount": 1, "frozenColumnCount": 3})
        widths = {request["updateDimensionProperties"]["range"]["startIndex"]:
                  request["updateDimensionProperties"]["properties"]["pixelSize"]
                  for request in client.requests if "updateDimensionProperties" in request}
        self.assertEqual(widths[0], 200)
        self.assertEqual(widths[1], 150)
        self.assertEqual(widths[2], 210)
        self.assertEqual(widths[3], 52)

    def test_established_tab_keeps_keyword_borders_during_collection(self):
        modern = [list(STANDARD_HEADER) + ["12/05", "12/06"], OLD_TAB[2]]
        client = FakeClient(modern)
        normalize_cycle_tab(client, "s", "12~1월", date(2026, 12, 10), DATES)
        for request in client.requests:
            if "repeatCell" in request:
                self.assertNotIn("borders", request["repeatCell"]["fields"])

    def test_dry_run_writes_nothing(self):
        client = FakeClient(OLD_TAB)
        summary = normalize_cycle_tab(client, "s", "12~1월", date(2026, 12, 10), DATES, dry_run=True)
        self.assertFalse(summary["applied"])
        self.assertEqual(client.requests, [])


if __name__ == "__main__":
    unittest.main()

