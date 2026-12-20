# threads_watch — 365온결치과 스레드 댓글 알림

`@tooth_bae`(365온결치과) Threads 계정의 모든 글을 매일 한 번 Meta 공식 Threads API로 훑어
**미답변 원댓글**과 **내 답글 밑 추가 대댓글**을 찾아 `threads_watch/latest_report.json`과
`threads_watch/latest_report.md`에 저장한다. 텔레그램 발송은 기본으로 하지 않는다.

- 워크플로: `.github/workflows/threads-comment-watch.yml`
  - 정기 실행: 매일 KST 10:32 (밀림 대비 11:02, 11:32 추가, 이미 오늘 보고했으면 건너뜀)
  - 수동 실행(`workflow_dispatch`) 입력: `dry_run`, `full_report`, `telegram`(기본 false)
  - 정기 실행(cron)에서는 텔레그램으로 절대 보내지 않는다. `telegram=true` 로 수동 실행한 경우에만 발송한다.
- 스크립트: `threads_watch/main.py` (외부 패키지 없이 표준 라이브러리 + `openssl` CLI만 사용)
- 최신 보고: `threads_watch/latest_report.json`, `threads_watch/latest_report.md`
  - 실행할 때마다 오늘 날짜 보고로 덮어쓴다. 새 항목이 없으면 `report_date`만 오늘 날짜로 갱신하고
    `has_new: false`, `unanswered_count: 0`, `followup_count: 0`, `posts: []` 로 기록한다.
  - 외부 스크립트는 `report_date`가 오늘인지와 `has_new`를 보고 오늘 신규 댓글 유무를 바로 판별한다.
  - `has_new: true` 이면 `posts[]`에 게시글별로 `unanswered[]`(미답변 원댓글), `followups[]`(내 답글 밑 추가 대댓글)가
    들어 있고 각 항목에 작성자, 원문 전체, 작성 시각(KST), 댓글 링크가 있다. 추가 대댓글에는 `my_reply`(내 답글 원문·링크)가 붙는다.
- 기록: `threads_watch/state.json` — 이미 보고한 댓글 id(`reported`)와 마지막 보고 정보.
  워크플로가 실행 뒤 자동으로 커밋한다.
- 토큰: `threads_watch/token.json` — 장기 액세스 토큰을 AES-256-CBC + HMAC-SHA256으로 암호화해 보관.
  암호화 키는 저장소 시크릿 `TELEGRAM_BOT_TOKEN`에서 파생한다(`main.get_key_hex`).
  30일이 지나면 실행 때 `th_refresh_token`으로 자동 갱신하고 `token.json`을 다시 커밋한다.

## latest_report.json 구조

```json
{
  "version": 1,
  "report_date": "2026-12-20",
  "generated_at": "2026-12-20T13:20:00+09:00",
  "has_new": true,
  "unanswered_count": 2,
  "followup_count": 1,
  "total_unanswered": 5,
  "total_followup": 1,
  "posts_scanned": 11,
  "conversations_checked": 11,
  "errors": [],
  "posts": [
    {
      "post": {"id": "…", "username": "tooth_bae", "text": "게시글 원문 전체", "media_type": "TEXT_POST",
               "created_at": "2026-12-19T09:00:00+09:00", "link": "https://www.threads.com/@tooth_bae/post/…"},
      "unanswered": [
        {"id": "…", "author": "user_a", "text": "댓글 원문 전체", "media_type": "TEXT_POST",
         "created_at": "2026-12-20T10:00:00+09:00", "link": "https://www.threads.com/@user_a/post/…"}
      ],
      "followups": [
        {"id": "…", "author": "user_b", "text": "대댓글 원문 전체", "media_type": "TEXT_POST",
         "created_at": "2026-12-20T10:05:00+09:00", "link": "https://www.threads.com/@user_b/post/…",
         "my_reply": {"id": "…", "text": "내 답글 원문 전체", "media_type": "TEXT_POST",
                      "created_at": "2026-12-20T09:30:00+09:00", "link": "https://www.threads.com/@tooth_bae/post/…"}}
      ]
    }
  ]
}
```

## 점검 방식

- `GET /{user-id}/threads` → 게시글 목록
- 게시글이 답글이 있으면 `GET /{thread-id}/conversation` → 모든 댓글·대댓글(평탄화)
- 미답변 원댓글: 다른 사람이 단 원댓글 중 그 아래에 @tooth_bae 답글(어느 깊이든)이 없는 것
- 추가 대댓글: 우리 답글에 직접 달린 상대 댓글 중 그 아래에 @tooth_bae 답글이 다시 없는 것
- 숨김(`HIDDEN`, `BLOCKED`) 처리된 댓글은 제외
- 이미 보고한 댓글 id는 다시 보고하지 않는다

## 환경 변수 / 시크릿

| 이름 | 위치 | 용도 |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | 저장소 시크릿 | 토큰 암호화 키 파생, `--telegram` 수동 실행 시 텔레그램 발송 |
| `TELEGRAM_CHAT_ID` | 워크플로에서 `--telegram` 실행 때만 `7870055402` 설정 | 개인 텔레그램 방(수동 발송용) |
| `THREADS_ACCESS_TOKEN` | 볼트(named secret) | 초기 토큰 발급·점검용(워크플로는 token.json을 복호화해 사용) |
| `THREADS_APP_SECRET` | 볼트(named secret) | 앱 대시보드 관리용(워크플로에서는 사용하지 않음) |

## 한계

- Threads API(`threads_read_replies`)는 다른 사람 글이나 그 글에 단 우리 답글 밑의 대댓글을
  조회하지 못한다(`/{reply-id}/replies`가 빈 응답). 그래서 이 알림은 @tooth_bae가 직접 게시한 글의
  댓글만 본다.
- Meta 앱: `365온결치과 스레드 댓글 알림` (Facebook 앱 ID `2370806887043695`, Threads 앱 ID `2747968309370383`).
  개발 모드 + Threads 테스터 `@tooth_bae`로만 동작한다.
- 토큰이 완전히 만료·폐기되면 Meta 앱 대시보드 '사용자 토큰 생성기'에서 `@tooth_bae` 토큰을 다시 발급해
  `token.json`을 새로 만들어야 한다.
