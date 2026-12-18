import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from unified_rank_tracker import main
from unified_rank_tracker.archive import Post, Row, is_branding, rows_for_today
from unified_rank_tracker.daily import incremental_requests, write_incremental
from unified_rank_tracker.media import parse_target
from unified_rank_tracker.observations import KST, ObservationStore
from unified_rank_tracker.plan import build_plan_rows, load_plan
from unified_rank_tracker.sheets import SheetsError, find_table

DAY = date(2026, 12, 16)
STAMP = datetime(2026, 12, 16, 22, 1, tzinfo=KST)
HEADER = ["핵심 키워드", "발행일", "매체 / 링크", "12/15", "12/16", "12/17"]
MEDIA = "실명 블로그 / example"
TAB = {"sheet_id": 10, "title": "12월", "index": 0}


def url(i):
    return f"https://blog.naver.com/example/{i}"


def post(i, keyword, rank):
    return Row(keyword, DAY, MEDIA, url(i), {DAY: rank}, target=parse_target(url(i)))


def updates(requests):
    result = []
    for request in requests:
        if "updateCells" in request:
            change = request["updateCells"]
            cell = change["rows"][0]["values"][0]
            result.append((change["start"]["rowIndex"], change["start"]["columnIndex"],
                           cell.get("userEnteredValue", {}).get("stringValue")))
    return result


class DailyTests(unittest.TestCase):
    def test_branding_even_in_merged_rows_and_only_rank_cells(self):
        live = [HEADER, ["생활 (브랜딩 칼럼)", "12/07", MEDIA, "1위", "미노출", "오류"],
                ["", "12/09", MEDIA, "10위", '=IF(TRUE,"","")', "확인"],
                ["일반 글", "12/12", MEDIA, "1위", "2위"],
                ["글 [브 랜 딩]", "12/08", MEDIA, "", "오류"]]
        rows = [post(2, live[1][0], "6위"), post(3, live[1][0], "미노출"), post(4, "일반 글", "3위")]
        links = {i: url(i) for i in range(2, 5)}
        requests = incremental_requests(10, DAY, find_table(live, DAY), live, links, rows, {})
        self.assertEqual(updates(requests), [(1, 3, None), (1, 4, None), (1, 5, None),
                                             (2, 3, None), (4, 4, None)])
        self.assertTrue(all(r["updateCells"]["fields"] == "userEnteredValue" for r in requests))
        self.assertTrue(is_branding("주제 (브랜딩)"))
        self.assertEqual(list(rows_for_today(rows)), ["일반글"])

    def test_only_blank_or_error_of_exact_post_is_changed(self):
        live = [HEADER] + [["같은 검색어" if i == 2 else "", "12/08", MEDIA, "2위", v]
                           for i, v in enumerate(["1위", "미노출", "오류", "", '=IF(1,"","")'], 2)]
        rows = [post(i, "같은 검색어", f"{i}위") for i in reversed(range(2, 7))]
        links = {i: url(i) for i in range(2, 7)}
        requests = incremental_requests(10, DAY, find_table(live, DAY), live, links, rows, {})
        self.assertEqual(updates(requests), [(3, 4, "4위"), (4, 4, "5위")])

    def test_new_branding_row_has_link_and_date_without_any_rank(self):
        live = [HEADER]
        rows = [post(2, "소개 (브랜딩)", "7위"), Row("예정", DAY, MEDIA, "")]
        requests = incremental_requests(10, DAY, find_table(live, DAY), live, {}, rows, {})
        self.assertEqual(updates(requests), [(1, 0, "소개 (브랜딩)")])
        fields = requests[1]["updateCells"]["rows"][0]["values"]
        self.assertEqual(fields[1]["userEnteredValue"]["stringValue"], "12/16")
        self.assertEqual(fields[2]["textFormatRuns"][0]["format"]["link"]["uri"], url(2))

    def test_recheck_before_writing_preserves_concurrent_results_and_stops_on_reorder(self):
        client = mock.Mock()
        data = [HEADER, ["키워드", "12/16", MEDIA]]
        client.values.return_value = [HEADER, [*data[1], "", "5위"]]
        links = {2: url(2)}
        client.hyperlinks.return_value = links
        args = (client, "s", TAB, DAY, data, links, [post(2, "키워드", "2위")], {}, False)
        write_incremental(*args)
        client.batch_update.assert_not_called()
        client.hyperlinks.return_value = {2: url(3)}
        with self.assertRaises(SheetsError):
            write_incremental(*args)
        client.batch_update.assert_not_called()

    def test_observations_require_same_local_day_client_and_matching_cards(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ObservationStore(folder, DAY, "client", True)
            cards = [(parse_target(url(2)), "실측", 1)]
            store.save("검색어", cards, STAMP + timedelta(days=1))
            self.assertIsNone(store.read("검색어"))
            store.save("검색어", cards, STAMP)
            self.assertEqual(store.read("검색 어"), cards)
            self.assertIsNone(ObservationStore(folder, DAY, "client", False).read("검색어"))
            path = store.path("검색어")
            data = json.loads(path.read_text(encoding="utf8"))
            for changes in [{"client": "other"}, {"keyword": "무관"}, {"when": "2026-12-16T15:00:01+00:00"},
                            {"cards": []}, {"cards": [[vars(cards[0][0]), "글", 2]]}]:
                path.write_text(json.dumps(dict(data, **changes)), encoding="utf8")
                self.assertIsNone(store.read("검색어"))

    def test_replay_skips_branding_and_never_falls_back_to_naver_or_replaces_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            client = {"key": "sample", "name": "테스트", "sheet_id": "s", "renewal_day": 1}
            sheets = mock.Mock()
            sheets.metadata.return_value = {"sheets": [TAB]}
            sheets.values.return_value = [HEADER, ["검색어", "12/15", MEDIA],
                                          ["미확인", "12/15", MEDIA],
                                          ["소개 (브랜딩 칼럼)", "12/15", MEDIA, "", "8위"]]
            sheets.hyperlinks.return_value = {i: url(i) for i in range(2, 5)}
            args = SimpleNamespace(only_errors=True, published_only=True, replay_only=True,
                                   progress_dir=folder, dry_run=False, no_master=True, no_titles=True,
                                   skip_collect=False, limit=None)
            store = ObservationStore(folder, DAY, "sample", False)
            store.save("검색어", [(parse_target(url(2)), "실측", 1)], STAMP)
            with mock.patch.object(main, "fetch_entries") as fetch, mock.patch.object(main, "save_progress") as save:
                result = main.run_client(client, {}, DAY, sheets, args)
            fetch.assert_not_called()
            save.assert_not_called()
            self.assertFalse(result["complete"])
            self.assertEqual((result["ranked"], result["pending"], result["excluded"]), (1, 1, 1))
            self.assertEqual(updates(sheets.batch_update.call_args.args[1]), [(3, 4, None), (1, 4, "1위")])
            self.assertFalse(sheets.batch_update.call_args.kwargs["retry"])

    def test_riche_cafe_keyword_and_manual_branding_take_precedence_over_shorter_title(self):
        plan = load_plan("riche-2026-12.json")
        link = "https://cafe.naver.com/fncad/500159"
        target = parse_target(link)
        keyword = "분당여드름압출"
        entry = next(i for i in plan.keywords if i["keyword"] == keyword)
        self.assertIn(link, entry["posts"])
        self.assertIn(keyword, plan.targets_by_owner()["fncad"])
        pool = {target.key: Post(DAY, keyword, target, "익명 카페 / 죽본맘", 0)}
        existing = Row(keyword + " (브랜딩)", DAY, "익명 카페 / 죽본맘", link)
        rows = build_plan_rows(plan, [existing], {}, posts=pool)
        self.assertEqual([r.keyword for r in rows], [existing.keyword])

    def test_all_december_plans_use_cycle_and_lunia_matches_publication_count(self):
        plans = {}
        for client in main.load_config()["clients"]:
            if "keyword_plan" in client:
                template = client["keyword_plan"]["path"]
                self.assertIn("{cycle}", template)
                plans[client["key"]] = load_plan(Path(template.format(cycle="2026-12")),
                                                 client_key=client["key"], cycle="2026-12")
        self.assertEqual(len(plans), 6)
        self.assertEqual(len(plans["lunia"].keywords), 36)
        self.assertEqual(sum(len(e.get("posts", [])) for e in plans["lunia"].keywords), 4)
        self.assertIn("khdream7588", {c.channel_id for c in plans["riche"].channels})
