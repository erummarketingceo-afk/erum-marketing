"""플레이스 순위 파서 테스트.

실행: python -m tests.test_place_rank_parse  (저장소 루트에서)
네이버에 접속하지 않고, 실제 응답 구조를 축약한 HTML로만 확인한다.
"""

import json

from place_rank_v2.rank_collector import _rank, parse_pc

TARGET = "2072068513"


def _apollo_html(items, total, ref_builder):
    """pcmap 목록 응답의 __APOLLO_STATE__ 구조를 최소한으로 재현한다."""
    state = {"ROOT_QUERY": {
        "placeList({\"input\":{\"query\":\"수원공휴일치과\"}})": {"__ref": "PlaceList:1"},
    },
        "PlaceList:1": {"__typename": "PlaceList", "businesses": {"__ref": "Businesses:1"}},
        "Businesses:1": {"__typename": "PlaceListBusinesses", "total": total,
                         "items": [{"__ref": ref} for ref, _ in items]}}
    for ref, name in items:
        state[ref] = {"__typename": "PlaceListBusinessesItem",
                      "id": ref.split(":")[1], "name": name,
                      "visitorReviewCount": "167", "blogReviewCount": "22"}
    body = "window.__APOLLO_STATE__ = " + json.dumps(state, ensure_ascii=False) + ";"
    return f"<html><body><script>{body}</script></body></html>"


def test_holiday_label_with_space_is_read():
    """'새해 첫날'처럼 공백이 든 공휴일 라벨이 캐시 키에 붙어도 업체 ID를 읽는다."""
    items = [
        ("PlaceListBusinessesItem:2086378307:7;*_새해 첫날", "평생치과의원"),
        ("PlaceListBusinessesItem:12872860:7;*_성탄절", "서울이건치과의원 수원"),
        (f"PlaceListBusinessesItem:{TARGET}:7;*_새해 첫날", "365온결치과의원 수원망포본점"),
    ]
    rank, visitor, blog = parse_pc(_apollo_html(items, 57, None), TARGET)
    assert rank == 3, rank
    assert (visitor, blog) == (167, 22), (visitor, blog)


def test_plain_and_suffixed_refs_mixed():
    items = [("PlaceListBusinessesItem:111", "가"), ("PlaceListBusinessesItem:222:7;*_새해 첫날", "나"),
             (f"PlaceListBusinessesItem:{TARGET}", "365온결")]
    assert parse_pc(_apollo_html(items, 3, None), TARGET)[0] == 3


def test_rank_survives_unreadable_card():
    """대상 앞 카드의 ID를 못 읽어도 위치로 순위를 확정한다."""
    rows = [(None, {}), ("111", {}), (TARGET, {"visitorReviewCount": "167"})]
    assert _rank(rows, 3, False, TARGET) == (3, 167, None)


def test_unexposed_requires_all_ids():
    """대상이 없을 때는 모든 카드 ID를 읽었을 때만 미노출로 본다."""
    assert _rank([("111", {}), ("222", {})], 2, False, TARGET) == (None, None, None)
    try:
        _rank([(None, {}), ("222", {})], 2, False, TARGET)
    except ValueError as exc:
        assert "업체 ID" in str(exc), exc
    else:
        raise AssertionError("판독 불가 카드가 있는 목록을 미노출로 처리했습니다.")


def test_incomplete_list_is_not_unexposed():
    try:
        _rank([("111", {})], 40, False, TARGET)
    except ValueError as exc:
        assert "끝을 확인" in str(exc), exc
    else:
        raise AssertionError("목록 끝을 확인하지 않았는데 미노출로 처리했습니다.")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("모든 테스트 통과")
