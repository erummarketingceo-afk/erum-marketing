import unittest
from datetime import date

from unified_rank_tracker import notify

DAY = date(2026, 12, 10)
ONE = [{"client": "365온결치과", "sheet_id": "13-pAgJRmKXCsx9ib1KCwuTcRV0_jNKmB7X51OJp2aF0",
        "tab": "26년 12월", "rows": 43, "added": 0, "detected": 3, "cafe_filled": 0,
        "ranked": 12, "미노출": 20, "오류": 1, "errors": ["망포치과: 차단"]}]
MANY = ONE + [{"client": "송하림 세무사", "sheet_id": "1otGtJ", "rows": 5, "ranked": 4,
               "미노출": 1, "오류": 0, "errors": []},
              {"client": "이비안한의원", "sheet_id": "1abc", "error": "SheetsError: boom"}]


class MessageTest(unittest.TestCase):
    def test_single_client_message(self):
        text = notify.build_message(ONE, DAY, run_url="https://github.com/x/y/actions/runs/1")
        self.assertIn("[365온결치과] 12/10 순위 수집 미완료", text)
        self.assertIn("행 43", text)
        self.assertIn("새 글 3", text)
        self.assertIn("노출 12", text)
        self.assertIn("미노출 20", text)
        self.assertIn("오류 1", text)
        self.assertIn("https://docs.google.com/spreadsheets/d/13-pAgJRmKXCsx9ib1KCwuTcRV0_jNKmB7X51OJp2aF0/edit",
                      text)
        self.assertIn("\n\n시트: ", text)
        self.assertIn("\n\n실행: https://github.com/x/y/actions/runs/1", text)
        self.assertNotIn("·", text)

    def test_multi_client_message_lists_each_and_failures(self):
        text = notify.build_message(MANY, DAY)
        self.assertIn("3개 업체 순위 수집 일부 미완료", text)
        self.assertIn("송하림 세무사: 행 5", text)
        self.assertIn("이비안한의원: 실패", text)
        self.assertIn("실패: 이비안한의원", text)

    def test_message_is_short_enough(self):
        self.assertLessEqual(len(notify.build_message(MANY, DAY)), notify.MESSAGE_LIMIT)

    def test_links_message_lists_clients_and_master(self):
        text = notify.build_links_message({
            "clients": [{"name": "365온결치과", "sheet_id": "abc"}],
            "master": {"sheet_id": "master123"},
        })
        self.assertIn("[상위노출 트래킹 시트 모음]", text)
        self.assertIn("365온결치과\nhttps://docs.google.com/spreadsheets/d/abc/edit", text)
        self.assertIn("이룸 펜타 통합 블로그/카페 마스터\nhttps://docs.google.com/spreadsheets/d/master123/edit", text)


class SendTest(unittest.TestCase):
    def test_send_skips_without_token(self):
        self.assertFalse(notify.send("본문", "", "7870055402", sender=lambda url, body: True))

    def test_run_finished_without_token_does_not_send(self):
        calls = []
        result = notify.run_finished(ONE, DAY, environment={},
                                     sender=lambda url, body: calls.append(url) or True)
        self.assertFalse(result)
        self.assertEqual(calls, [])

    def test_run_finished_uses_default_chat_id(self):
        calls = []

        def sender(url, body):
            calls.append((url, body))
            return True

        result = notify.run_finished(ONE, DAY, environment={"TELEGRAM_BOT_TOKEN": "123:abc"},
                                     sender=sender)
        self.assertTrue(result)
        self.assertEqual(len(calls), 1)
        self.assertIn("/bot123:abc/sendMessage", calls[0][0])
        import json
        payload = json.loads(calls[0][1].decode("utf-8"))
        self.assertEqual(payload["chat_id"], "7870055402")
        self.assertIn("365온결치과", payload["text"])

    def test_custom_chat_id_is_used(self):
        calls = []

        def sender(url, body):
            calls.append(body)
            return True

        notify.run_finished(ONE, DAY,
                            environment={"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "999"},
                            sender=sender)
        import json
        self.assertEqual(json.loads(calls[0].decode("utf-8"))["chat_id"], "999")

    def test_failed_send_does_not_raise(self):
        def sender(url, body):
            raise ConnectionError("down")

        self.assertFalse(notify.run_finished(
            ONE, DAY, environment={"TELEGRAM_BOT_TOKEN": "t"}, sender=sender))


if __name__ == "__main__":
    unittest.main()
