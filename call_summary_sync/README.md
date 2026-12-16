# 통화/음성 녹음 자동 요약 (GitHub Actions)

휴대폰 FolderSync가 구글 드라이브 두 폴더에 올린 통화·음성 녹음을 자동으로 전사·요약해
노션에 쌓는 파이프라인. 원래 피클 앱 안에서 5분마다 돌던 것을 GitHub Actions로 옮겨
**실행마다 피클 사용량(토큰)을 쓰지 않는다.**

워크플로: `.github/workflows/call-summary-sync.yml` (10분마다 + 수동 실행)

## 처리 흐름

1. 드라이브 `📞통화 자동 수집_Foldersync`, `🔊음성녹음_Foldersync`에서 기준 시각 이후 오디오를 찾는다.
2. 노션 상위 페이지의 하위 페이지 제목과 견줘 이미 등록된 파일은 건너뛴다(중복 방지, 별도 상태 파일 없음).
3. 내려받아 `gpt-4o-transcribe-diarize`로 화자 분리 전사 → `gpt-5.6-sol`(추론 high)로 요약.
4. 노션 `📞 통화 녹음 자동 요약` / `🔊 음성 녹음 자동 요약` 아래에 페이지 생성 후
   `최신 순 목록` 맨 위에 링크를 붙인다. 본문 아래 접이식 `전체 녹취록` 토글 포함.
5. 전화 통화가 `진행o` 업체와의 통화면 그 업체 `컴케` 칸에 `M/D - 주제` 페이지를 만들고
   텔레그램으로 알린다(카톡 공유 문구 포함).

64MiB 런타임 제한이 없으므로 예전의 `__compact.mp3` 압축 위임 없이 원본을 바로 내려받는다.
남아 있는 압축본은 일반 파일처럼 처리하고, 끝나면 휴지통으로 보낸다.

## 필요한 시크릿

| 이름 | 용도 |
| --- | --- |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 두 드라이브 폴더에 writer로 공유된 서비스 계정 키 (이미 사용 중) |
| `NOTION_TOKEN` | 노션 통합 토큰. `📞 통화 녹음 자동 요약`, `🔊 음성 녹음 자동 요약`, `진행o` 컬럼(과 하위 업체 페이지)에 연결되어 있어야 한다 |
| `OPENAI_API_KEY` | 전사·요약·업체 판별 |
| `TELEGRAM_BOT_TOKEN` | 업체 통화 알림, 실패 알림 (이미 사용 중) |
| `TELEGRAM_CHAT_ID` | 받는 사람 (기본 7870055402) |
| `OWNER_VOICE_REF_B64` | (선택) 경욱 님 목소리 샘플 mp3의 base64. 없으면 화자 A/B로만 나뉜다 |

`NOTION_TOKEN`·`OPENAI_API_KEY`가 없으면 로그에 `skipped: missing secrets`만 남기고 아무것도 하지 않는다
(실패로 처리하지 않으므로 알림 폭주 없음).

## 직접 실행

```
gh workflow run call-summary-sync.yml -R erummarketingceo-afk/erum-marketing
gh workflow run call-summary-sync.yml -R erummarketingceo-afk/erum-marketing -f dry_run=true      # 노션에 쓰지 않음
gh workflow run call-summary-sync.yml -R erummarketingceo-afk/erum-marketing -f max_files=1        # 한 건만
gh run list -R erummarketingceo-afk/erum-marketing --workflow call-summary-sync.yml --limit 5
```

## 로그와 개인정보

저장소가 공개이므로 로그에는 파일 이름, 업체명, 페이지 제목을 남기지 않는다.
알림은 텔레그램으로만 나간다.

`컴케` 칸에 API로 페이지를 만들지 못한 경우(임시 페이지 + 멘션 경로)에는 로그에
`{"comke_pending": true, "page_id": ..., "client_page_id": ..., "comke_column_id": ...}` 한 줄이 남는다.
이때는 브라우저로 컴케 칸에 독립 페이지를 만들어 옮기는 마무리가 필요하다.

## 코드 구조

| 파일 | 역할 |
| --- | --- |
| `pipeline.py` | 전체 흐름, 중복 방지, 노션 등록, 컴케·알림 |
| `drive_api.py` | 서비스 계정으로 드라이브 목록/다운로드/휴지통 |
| `notion_api.py` | 노션 REST(2022-06-28): 페이지 생성, 블록 추가(`position: after`), 하위 제목 조회 |
| `md2blocks.py` | 요약 마크다운 → 노션 블록 JSON (제목/목록/표/토글/콜아웃/인라인 서식) |
| `openai_api.py` | 화자 분리 전사, 요약, 업체 판별 |
| `config.py` | 폴더·페이지 ID, 모델, 청크/시간 예산 |

`md2blocks.py`는 `notion pages create --file`이 만들던 블록 구조와 같은 결과를 내도록
실제 페이지(116개 블록, 하위 항목 포함)와 대조해 검증했다.
