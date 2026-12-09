import unittest
from datetime import date, timedelta

from unified_rank_tracker.channels import channel_classes, channel_config, split_channel_id
from unified_rank_tracker.layout import (
    CHANNEL_HEADER,
    CHANNEL_TITLE,
    MEDIA_VALUES,
    RANK_TITLE,
    TABLE_HEADER,
    apply_layout,
    block_values,
    layout_rows,
    plan_shift,
)

CHANNELS = [
    {"kind": "블로그", "id": "365ongyeol", "mode": "전용", "media": "실명 블로그", "brands": "365온결, 온결치과"},
    {"kind": "블로그", "id": "drfenfox", "mode": "공용", "media": "익명 블로그", "brands": ""},
    {"kind": "카페", "id": "fncad(죽본맘)", "mode": "공용", "media": "", "brands": ""},
    {"kind": "카페", "id": "cjyeonsu(충주시닷컴)", "mode": "공용", "media": "", "brands": ""},
    {"kind": "블로그", "id": "daptimex12", "mode": "공용", "media": "익명 블로그", "brands": ""},
]
DATES = [date(2026, 12, 1) + timedelta(days=offset) for offset in range(31)]
OLD_DATES = [(col, day) for col, day in enumerate(DATES[8:], start=4)]


class LayoutRowsTest(unittest.TestCase):
    def test_positions_push_table_below_block(self):
        positions = layout_rows(5)
        self.assertEqual(positions["channel_end"], 7)
        self.assertEqual(positions["rank_title_row"], 10)
        self.assertEqual(positions["header_row"], 11)
        self.assertEqual(positions["data_row"], 12)

    def test_few_channels_still_leave_room(self):
        self.assertEqual(layout_rows(1)["channel_end"], 5)


class PlanShiftTest(unittest.TestCase):
    def test_old_month_tail_aligns_with_new_month(self):
        plan = plan_shift(2, OLD_DATES, DATES, layout_rows(5))
        self.assertEqual(plan["insert_rows"], 9)
        self.assertEqual(plan["insert_cols"], 8)
        self.assertEqual([date_label(day) for day in plan["leading_dates"]],
                         ["12/01", "12/02", "12/03", "12/04", "12/05", "12/06", "12/07", "12/08"])

    def test_mismatched_dates_stop_the_move(self):
        old = [(4, date(2026, 11, 20)), (5, date(2026, 11, 21))]
        with self.assertRaises(RuntimeError):
            plan_shift(2, old, DATES, layout_rows(5))


def date_label(day):
    return f"{day.month:02d}/{day.day:02d}"


class BlockValuesTest(unittest.TestCase):
    def test_block_rows_fill_title_header_and_channels(self):
        positions = layout_rows(len(CHANNELS))
        rows = block_values(CHANNELS, positions)
        self.assertEqual(len(rows), positions["rank_title_row"])
        self.assertEqual(rows[0], [CHANNEL_TITLE])
        self.assertEqual(rows[1], CHANNEL_HEADER)
        self.assertEqual(rows[2][0], "블로그")
        self.assertEqual(rows[2][1], "365ongyeol")
        self.assertEqual(rows[6][1], "daptimex12")
        self.assertEqual(rows[7], [])
        self.assertEqual(rows[8], [])
        self.assertEqual(rows[9], [RANK_TITLE])


class FakeClient:
    def __init__(self, values, conditional_rules=2, columns=26):
        self.tab = {"title": "12월", "sheet_id": 7, "index": 0, "columns": columns,
                    "rows": 1000, "conditional_rules": conditional_rules}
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
    ["키워드", "발행일", "링크(URL)"] + [date_label(day) for _, day in OLD_DATES],
    ["망포 임폴란트", "12/03", "카페 / fncad", "6위"],
]


class ApplyLayoutTest(unittest.TestCase):
    def test_requests_shift_rows_and_columns_then_fill_block(self):
        client = FakeClient(OLD_TAB)
        summary = apply_layout(client, "s", "12월", date(2026, 12, 9), DATES, CHANNELS)
        self.assertTrue(summary["applied"])
        self.assertEqual(summary["header_row"], 11)
        kinds = [next(iter(request)) for request in client.requests]
        # 깨진 조건부 서식 → 열 밀기 → 행 밀기 → 블록 쓰기 → 머리글 쓰기 순서
        self.assertEqual(kinds[:5], ["deleteConditionalFormatRule", "deleteConditionalFormatRule",
                                     "insertDimension", "insertDimension", "updateCells"])
        column_insert = client.requests[2]["insertDimension"]
        self.assertEqual(column_insert["range"]["dimension"], "COLUMNS")
        self.assertEqual(column_insert["range"]["startIndex"], 3)
        self.assertEqual(column_insert["range"]["endIndex"], 11)
        row_insert = client.requests[3]["insertDimension"]
        self.assertEqual(row_insert["range"]["dimension"], "ROWS")
        self.assertEqual(row_insert["range"]["endIndex"], 9)
        block_write = client.requests[4]["updateCells"]
        self.assertEqual(block_write["range"]["startRowIndex"], 0)
        self.assertEqual(block_write["range"]["endRowIndex"], 10)
        self.assertEqual(block_write["rows"][0]["values"][0]["userEnteredValue"]["stringValue"],
                         CHANNEL_TITLE)
        header_write = client.requests[5]["updateCells"]
        self.assertEqual(header_write["range"]["startRowIndex"], 10)
        header = [cell["userEnteredValue"].get("stringValue", "")
                  for cell in header_write["rows"][0]["values"]]
        self.assertEqual(header[:3], TABLE_HEADER)
        self.assertEqual(header[3], "12/01")
        self.assertEqual(header[10], "12/08")

    def test_media_dropdown_allows_mixed_values(self):
        client = FakeClient(OLD_TAB)
        apply_layout(client, "s", "12월", date(2026, 12, 9), DATES, CHANNELS)
        rules = [request["setDataValidation"] for request in client.requests
                 if "setDataValidation" in request]
        self.assertEqual(len(rules), 3)
        media_rule = rules[2]["rule"]
        values = [item["userEnteredValue"] for item in media_rule["condition"]["values"]]
        self.assertEqual(tuple(values), MEDIA_VALUES)
        self.assertIn("실명/익명 혼합", values)
        self.assertFalse(media_rule["strict"])
        self.assertTrue(media_rule["condition"]["type"] == "ONE_OF_LIST")

    def test_already_laid_out_tab_is_skipped(self):
        values = [[CHANNEL_TITLE],
                  CHANNEL_HEADER,
                  ["블로그", "365ongyeol", "전용", "실명 블로그", "365온결"],
                  [], [],
                  [RANK_TITLE],
                  ["핵심 키워드", "발행일", "매체 / 링크"] + [date_label(day) for day in DATES]]
        client = FakeClient(values)
        summary = apply_layout(client, "s", "12월", date(2026, 12, 9), DATES, CHANNELS)
        self.assertFalse(summary["applied"])
        self.assertEqual(client.requests, [])

    def test_dry_run_changes_nothing(self):
        client = FakeClient(OLD_TAB)
        summary = apply_layout(client, "s", "12월", date(2026, 12, 9), DATES, CHANNELS, dry_run=True)
        self.assertFalse(summary["applied"])
        self.assertEqual(client.requests, [])


class ChannelConfigTest(unittest.TestCase):
    BASE = {
        "blog_types": {"365ongyeol": "실명블로그"},
        "cafe_names": {"cjyeonsu": "충주시닷컴"},
    }

    def test_id_with_cafe_name(self):
        self.assertEqual(split_channel_id("fncad(죽본맘)"), ("fncad", "죽본맘"))
        self.assertEqual(split_channel_id("365ongyeol"), ("365ongyeol", ""))

    def test_single_and_mixed_classes(self):
        self.assertEqual(channel_classes("실명 블로그"), ["실명 블로그"])
        self.assertEqual(channel_classes("실명 블로그, 익명 블로그"),
                         ["실명 블로그", "익명 블로그"])
        self.assertEqual(channel_classes("실명/익명 혼합"), [])

    def test_channels_become_label_config(self):
        info = channel_config(CHANNELS, self.BASE)
        config = info["config"]
        self.assertEqual(config["blog_types"]["drfenfox"], "익명 블로그")
        self.assertEqual(config["cafe_names"]["fncad"], "죽본맘")
        # 전용은 아이디만으로 우리 글, 공용은 화자/브랜드로 가른다.
        self.assertEqual(info["blog_ids"], {"365ongyeol"})
        self.assertEqual(info["shared_blog_ids"], {"drfenfox", "daptimex12"})
        self.assertEqual(info["cafe_ids"], set())
        self.assertEqual(info["shared_cafe_ids"], {"fncad", "cjyeonsu"})
        self.assertEqual(info["brands"], ["365온결", "온결치과"])

    def test_no_speaker_marker_is_read(self):
        channels = [{"kind": "블로그", "id": "drfenfox", "mode": "전용",
                     "media": "익명 블로그", "brands": "꼼꼼한 배원장, 화자 없음"}]
        info = channel_config(channels, {}, core_keywords=["망포"])
        self.assertTrue(info["no_speaker"])
        self.assertEqual(info["brands"], ["꼼꼼한 배원장"])
        self.assertEqual(info["core_keywords"], ["망포"])

    def test_mixed_channel_keeps_base_class(self):
        channels = [{"kind": "블로그", "id": "365ongyeol", "mode": "전용",
                     "media": "실명 블로그, 익명 블로그", "brands": ""}]
        info = channel_config(channels, self.BASE)
        self.assertEqual(info["config"]["blog_types"]["365ongyeol"], "실명블로그")

    def test_mixed_channel_without_base_has_no_class(self):
        channels = [{"kind": "블로그", "id": "newblog", "mode": "공용",
                     "media": "실명/익명 혼합", "brands": ""}]
        info = channel_config(channels, {})
        self.assertNotIn("newblog", info["config"]["blog_types"])
        self.assertIn("newblog", info["shared_blog_ids"])


if __name__ == "__main__":
    unittest.main()
