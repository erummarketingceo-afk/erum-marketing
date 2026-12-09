"""`실명/익명 혼합` 채널 글의 구분(실명/익명)을 화자 키워드로 정한다.

마스터 시트 C열 매체 구분이 `실명/익명 혼합`인 채널은 글마다 구분이 다르다.
그래서 채널 기본값만 적으면 실제와 어긋난다. 글의 제목·검색 스니펫·본문에서

- 그 업체의 실명 화자/병원명(`365온결`, `온결치과`, `배상원`, `배원장`, `송하림`,
  `민예은`, `샤인더마`, `에시르`, `루니아`, `라온누리`, `리체안`, `이비안` …)이 보이면 `실명`
- 익명 화자(`유쾌한 한의사`, `정직한 의사`)만 보이거나, 화자를 못 찾은 글은 `익명`

으로 본다. 글자를 하나도 읽지 못했으면(비공개 카페 등) 빈 값을 돌려주고, 부르는 쪽이
`블로그 / 아이디`, `카페 / 이름` 기본 표기를 쓴다.

실명/익명 화자 목록은 clients.json 의 업체별 `speakers.real` / `speakers.anon` 에 둔다.
`speakers` 가 없는 업체는 `brands` 중 익명 화자를 뺀 것을 실명 화자로 본다.
"""

import re

REAL = "실명"
ANON = "익명"

SPACE_RE = re.compile(r"\s+")


def _flat(text) -> str:
    return SPACE_RE.sub("", str(text or "")).lower()


def _phrases(values) -> list:
    result = []
    for value in values or ():
        phrase = str(value or "").strip()
        if len(_flat(phrase)) >= 2 and phrase not in result:
            result.append(phrase)
    return result


def speaker_phrases(client: dict | None) -> dict:
    """업체 설정에서 실명 화자 키워드와 익명 화자 키워드를 꺼낸다.

    `speakers` 를 적어 두면 그것을 쓰고, 없으면 `brands` 에서 익명 화자를 뺀 것을 실명 화자로 본다.
    """
    client = client or {}
    data = client.get("speakers") or {}
    anon = _phrases(data.get("anon"))
    real = _phrases(data.get("real"))
    if not real:
        anon_flat = {_flat(phrase) for phrase in anon}
        real = [phrase for phrase in _phrases(client.get("brands"))
                if _flat(phrase) not in anon_flat]
    return {"real": real, "anon": anon}


def found_speaker(text, phrases) -> str:
    """글자에 걸린 첫 화자 문구. 없으면 빈 문자열."""
    flat = _flat(text)
    if not flat:
        return ""
    for phrase in phrases or ():
        needle = _flat(phrase)
        if len(needle) >= 2 and needle in flat:
            return str(phrase)
    return ""


def speaker_class(text, real=(), anon=()) -> str:
    """글자(제목/스니펫/본문)로 `실명`/`익명`을 정한다. 읽은 글자가 없으면 빈 값.

    실명 화자/병원명이 하나라도 보이면 `실명`, 아니면 `익명`이다(익명 화자이거나 화자가 없는 글).
    """
    if not _flat(text):
        return ""
    if found_speaker(text, real):
        return REAL
    return ANON


def speaker_reason(text, real=(), anon=()) -> str:
    """왜 그 구분으로 정했는지 로그에 남길 한 줄."""
    hit = found_speaker(text, real)
    if hit:
        return f"실명 화자({hit})"
    hit = found_speaker(text, anon)
    if hit:
        return f"익명 화자({hit})"
    return "화자 없음" if _flat(text) else "글자 없음"


__all__ = ["REAL", "ANON", "speaker_phrases", "found_speaker", "speaker_class",
           "speaker_reason"]
