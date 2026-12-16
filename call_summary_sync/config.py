"""설정값. 기존 tools/call_summary_sync.py와 같은 값을 쓴다."""
import os

SOURCES = [
    {
        "kind": "call",
        "folder_id": "1nxmb7nSrU3bk7ARxCMh-Ixu3hrIuoTBc",
        "notion_parent_id": "4292ca3f-154a-810e-b952-c31a57418004",
        "notion_list_after_id": "42d2ca3f-154a-816d-811b-d2d0a3faa10f",
        "min_modified_utc": "2026-11-30T15:00:00Z",
    },
    {
        "kind": "voice",
        "folder_id": "1cTiQ-mPK4iBkyNY4-Uto4QAeB4aoqS9M",
        "notion_parent_id": "42c2ca3f-154a-8184-b139-d6e2b60a7984",
        "notion_list_after_id": "42d2ca3f-154a-8149-82b7-fd214a85e9f7",
        "min_modified_utc": "2026-12-04T15:10:00Z",
    },
]

AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".amr", ".3gp", ".ogg", ".flac", ".aac", ".webm"}

# 진행 중 업체 목록이 있는 `진행o` 컬럼
CLIENTS_PARENT_COLUMN_ID = "71bffc24-d9dc-4e34-bce7-eb9b6fe0261c"
EXCLUDED_CLIENT_TITLES = {"이룸마케팅", "업체 정보 [템플릿]", "명함 퍼널", "영업 내용", "진행x"}
CLIENT_HINTS = {
    "365온결치과": "배상원 원장님, 온결치과, 온결",
    "한송택스앤컴퍼니": "송하림 세무사님, 한송택스, 한송",
    "이비안한의원": "이비안",
    "샤인더마의원": "샤인더마",
    "에시르의원": "에시르",
    "루니아의원 경산점": "루니아",
    "365라온누리치과": "라온누리",
    "리체안한의원 분당": "리체안",
}

OWNER_NAME = "노경욱"

# `컴케` 칸(column)을 페이지 부모로 바로 쓸 수 있으면 그렇게 만든다(브라우저 마무리 불필요).
# API가 거절하면 업체 페이지 아래 임시 페이지 + 멘션으로 들어간다.
COMKE_IN_COLUMN = (os.environ.get("CALL_SYNC_COMKE_IN_COLUMN", "1") or "1").strip() not in {"0", "false"}

# 64kbps mp3 기준 약 2.4MB. 600초 청크는 STT가 300초를 넘겨 실행이 죽었으므로 300초를 쓴다.
CHUNK_SECONDS = int(os.environ.get("CALL_SYNC_CHUNK_SECONDS", "300"))
# 이 크기 이하는 자르지 않고 한 번에 보낸다.
MAX_SINGLE_BYTES = 5 * 1024 * 1024
# 이번 실행에 쓸 시간(초). Actions 작업 제한(350분)보다 짧게 잡아 스스로 멈춘다.
BUDGET_SECONDS = int(os.environ.get("CALL_SYNC_BUDGET_SECONDS", str(330 * 60)))

# 64MB 제한을 넘겨 예전 파이프라인이 GitHub Actions로 압축을 부탁하며 만든 파일 이름 접미사.
COMPACT_SUFFIX = "__compact"
MIN_FILLED_BYTES = 1024 * 1024

TRANSCRIBE_MODEL = os.environ.get("CALL_SYNC_STT_MODEL", "gpt-4o-transcribe-diarize")
SUMMARY_MODEL = os.environ.get("CALL_SYNC_SUMMARY_MODEL", "gpt-5.6-sol")
# heading_4까지 받아들이고(2024년 추가) `after` 파라미터도 아직 유효한 버전.
# 2026-03-11부터는 after 대신 position을 써야 하므로 그보다 앞 버전을 고정한다.
NOTION_VERSION = os.environ.get("NOTION_VERSION", "2025-09-03")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "7870055402").strip()

DRY_RUN = (os.environ.get("CALL_SYNC_DRY_RUN", "") or "").strip().lower() in {"1", "true", "yes"}
MAX_FILES = int(os.environ.get("CALL_SYNC_MAX_FILES", "0") or 0)  # 0이면 제한 없음
