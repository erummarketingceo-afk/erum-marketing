import unittest

from unified_rank_tracker.channels import master_channel_config
from unified_rank_tracker.master import (
    Channel,
    attribute,
    channels_from_declared,
    clear_cache,
    is_no_speaker,
    is_placeholder,
    media_config,
    own_and_shared,
    parse_link,
    read_channels,
    split_brands,
)

MASTER_ROWS = [
    ["📋 이룸/펜타 통합 블로그/카페 마스터"],
    ["블로그/카페 링크", "운영 방식", "매체 구분", "화자/브랜드 키워드"],
    ["https://blog.naver.com/365ongyeol", "전용", "실명 블로그", "365온결, 온결치과"],
    ["https://blog.naver.com/drfenfox", "전용", "익명 블로그", "꼼꼼한 배원장, 화자 없음"],
    ["https://blog.naver.com/shinederma11", "전용", "실명/익명 혼합", "샤인더마, 전도영"],
    ["https://blog.naver.com/nailchampion", "전용", "실명 블로그", "민예은"],
    ["▼ 공용 채널 (위 모든 업체 화자/브랜드 공통 적용)"],
    ["https://blog.naver.com/daptimex12", "공용", "실명/익명 혼합", "위의 화자 모두"],
    ["https://cafe.naver.com/fncad (죽본맘)", "공용", "실명/익명 혼합", "위의 화자 모두"],
    ["https://cafe.naver.com/cjyeonsu (충주시닷컴)", "공용", "실명/익명 혼합", "위의 화자 모두"],
]

CLIENTS = [
    {"key": "ongyeol", "name": "365온결치과", "brands": ["365온결", "온결치과", "꼼꼼한 배원장"],
     "channel_ids": ["365ongyeol", "drfenfox"], "core_keywords": ["망포", "영등포"]},
    {"key": "shinederma", "name": "샤인더마의원", "brands": ["샤인더마"]},
]


class FakeSheets:
    def __init__(self, rows):
        self.rows = rows
        self.reads = []

    def values(self, sheet_id, a1, render="FORMATTED_VALUE"):
        self.reads.append(a1)
        return [list(row) for row in self.rows]


class ParseTest(unittest.TestCase):
    def test_blog_and_cafe_links(self):
        blog = parse_link("https://blog.naver.com/365ongyeol")
        self.assertEqual((blog.kind, blog.owner, blog.name), ("blog", "365ongyeol", ""))
        cafe = parse_link("https://cafe.naver.com/fncad (죽본맘)")
        self.assertEqual((cafe.kind, cafe.owner, cafe.name), ("cafe", "fncad", "죽본맘"))
        self.assertEqual(cafe.channel_id(), "fncad(죽본맘)")
        self.assertIsNone(parse_link("▼ 공용 채널 (위 모든 업체 화자/브랜드 공통 적용)"))
        self.assertIsNone(parse_link(""))

    def test_brand_split_is_or(self):
        self.assertEqual(split_brands("365온결, 온결치과"), ["365온결", "온결치과"])
        self.assertTrue(is_no_speaker("화자 없음"))
        self.assertTrue(is_placeholder("위의 화자 모두"))
        self.assertFalse(is_no_speaker("꼼꼼한 배원장"))


class ReadChannelsTest(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.fake = FakeSheets(MASTER_ROWS)
        self.channels = read_channels(self.fake, "master", "블로그/카페 목록", clients=CLIENTS)

    def test_banner_row_is_skipped(self):
        self.assertEqual(len(self.channels), 7)
        self.assertNotIn("", [c.owner for c in self.channels])
        self.assertEqual(self.fake.reads[0], "'블로그/카페 목록'!A1:F300")

    def test_only_link_rows_become_channels(self):
        modes = {c.owner: c.mode for c in self.channels}
        self.assertEqual(modes["365ongyeol"], "전용")
        self.assertEqual(modes["daptimex12"], "공용")
        self.assertEqual(modes["fncad"], "공용")

    def test_exclusive_channel_is_attributed_to_client(self):
        owners = {c.owner: c.client for c in self.channels if not c.is_shared}
        self.assertEqual(owners["365ongyeol"], "ongyeol")
        self.assertEqual(owners["drfenfox"], "ongyeol")
        self.assertEqual(owners["shinederma11"], "shinederma")
        # 화자만 보고 업체를 모르는 채널은 비워 둔다(다른 업체 글로만 다룬다).
        self.assertEqual(owners["nailchampion"], "")

    def test_own_and_shared_brands(self):
        picked = own_and_shared(self.channels, "ongyeol")
        ids = {c.owner for c in picked["channels"]}
        self.assertEqual(ids, {"365ongyeol", "drfenfox", "daptimex12", "fncad", "cjyeonsu"})
        self.assertEqual(picked["brands"], ["365온결", "온결치과", "꼼꼼한 배원장"])
        self.assertTrue(picked["no_speaker"])
        # 다른 업체 화자는 오탐을 막는 기준으로 쓴다.
        self.assertIn("샤인더마", picked["other_brands"])
        self.assertIn("민예은", picked["other_brands"])
        self.assertNotIn("365온결", picked["other_brands"])

    def test_media_config_reads_classes_and_cafe_names(self):
        config = media_config(self.channels, {})
        self.assertEqual(config["blog_types"]["365ongyeol"], "실명 블로그")
        self.assertEqual(config["cafe_names"]["fncad"], "죽본맘")
        self.assertEqual(config["cafe_names"]["cjyeonsu"], "충주시닷컴")
        # `실명/익명 혼합` 은 한쪽으로 정할 수 없어 구분을 넣지 않는다.
        self.assertNotIn("shinederma11", config["blog_types"])


class MasterChannelConfigTest(unittest.TestCase):
    def setUp(self):
        clear_cache()

    def test_client_gets_master_labels_and_rules(self):
        channels = read_channels(FakeSheets(MASTER_ROWS), "master", "블로그/카페 목록", clients=CLIENTS)
        client = CLIENTS[0]
        info = master_channel_config(channels, client, {"cafe_names": {"fncad": "죽본맘"}})
        self.assertTrue(info["master"])
        self.assertEqual(info["blog_ids"], {"365ongyeol", "drfenfox"})
        self.assertEqual(info["shared_blog_ids"], {"daptimex12"})
        self.assertEqual(info["shared_cafe_ids"], {"fncad", "cjyeonsu"})
        self.assertTrue(info["no_speaker"])
        self.assertEqual(info["core_keywords"], ["망포", "영등포"])


class DeclaredFallbackTest(unittest.TestCase):
    def test_declared_channels_become_channels(self):
        made = channels_from_declared([
            {"kind": "블로그", "id": "365ongyeol", "mode": "전용", "media": "실명 블로그",
             "brands": "365온결, 온결치과"},
            {"kind": "카페", "id": "fncad(죽본맘)", "mode": "공용", "media": "", "brands": ""},
        ])
        self.assertEqual([(c.kind, c.owner, c.mode) for c in made],
                         [("blog", "365ongyeol", "전용"), ("cafe", "fncad", "공용")])
        self.assertEqual(made[0].brands, ["365온결", "온결치과"])
        self.assertEqual(made[1].name, "죽본맘")


class AttributeTest(unittest.TestCase):
    def test_brand_list_attribute(self):
        channels = [Channel(owner="newblog", kind="blog", mode="전용", brands=["에시르"])]
        attribute(channels, [{"key": "aechir", "name": "에시르의원", "brands": ["에시르"]}])
        self.assertEqual(channels[0].client, "aechir")

    def test_confirmed_channel_ids_are_used(self):
        """화자만으로 업체를 알 수 없어 경욱 님이 알려 준 5개 채널 매핑."""
        import json
        from pathlib import Path

        config = json.loads((Path(__file__).resolve().parents[1]
                             / "unified_rank_tracker" / "clients.json").read_text(encoding="utf-8"))
        by_key = {client["key"]: client for client in config["clients"]}
        expected = {"nailchampion": "ibian", "777maim": "ibian",
                    "yulya_minayeva_94": "ibian", "saqina654": "raonnuri",
                    "hanisa_jysang": "riche"}
        for owner, key in expected.items():
            self.assertIn(owner, by_key[key]["channel_ids"], f"{owner} → {key}")
        channels = [Channel(owner=owner, kind="blog", mode="전용", brands=[])
                    for owner in expected]
        attribute(channels, config["clients"])
        self.assertEqual({channel.owner: channel.client for channel in channels}, expected)


if __name__ == "__main__":
    unittest.main()
