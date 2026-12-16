"""통화/음성 녹음 자동 요약 파이프라인 (GitHub Actions판).

기존 피클 워크스페이스의 `tools/call_summary_sync.py`를 GitHub Actions에서
그대로 돌 수 있게 옮긴 패키지다. 피클 내장 `gog`/`notion` CLI 대신 서비스 계정
(Google Drive)과 Notion REST API를 직접 호출한다.
"""
