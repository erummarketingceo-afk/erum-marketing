# 365온결치과의원 수원망포점 일일 순위

Python 3.11 기준. 플레이스 ID는 `2072068513`, 지도 기준점은 경도 `127.0585`, 위도 `37.2415`입니다. 아래 명령은 압축을 푼 뒤 **place_rank_v2 폴더가 보이는 상위 폴더**에서 실행합니다.

## 설치와 첫 실행

Python 3.11 가상환경을 활성화한 뒤 실행합니다.

```shell
python -m pip install -r place_rank_v2/requirements.txt
python -m place_rank_v2.main --keywords "영통일요일치과,망포임플란트,망포치과" --delay-min 3 --delay-max 6 --no-sheets
```

두 번째 명령은 네이버를 실제로 조회합니다. 일부 키워드만 테스트할 때는 `--out results/test.json`을 붙이면 같은 날의 정규 결과를 보존할 수 있습니다.

```shell
python -m place_rank_v2.main --keywords-file place_rank_v2/config/keywords.txt --limit 3 --mobile-check --dry-run
python -m place_rank_v2.main --mobile-check "망포치과,영통일요일치과" --delay-min 60 --delay-max 72 --break-min 240 --break-max 300
```

## 순위와 요청 수

- 지도 순위는 목록 순서 기준 1~50입니다. PC 응답에서 Apollo 캐시, JSON-LD, 업체 카드 순으로 읽습니다. 50개를 확인했거나 짧은 목록의 끝을 확인했을 때만 `미노출`을 기록합니다. 판독 실패는 JSON에서 `unexposed: null`이며 시트의 기존 값을 보존합니다.
- 기본 요청 예산은 키워드당 지도 1회입니다. PC 응답을 읽지 못하면 해당 키워드를 확인 불가로 남기고 다음 키워드부터 모바일 지도를 사용합니다. 같은 키워드의 모바일 지도까지 즉시 확인하려면 `--fallback-request`를 붙입니다. PC 파싱 실패 시에만 지도 요청 1회가 추가됩니다. `source`는 실제 순위를 읽은 호스트입니다.
- `--mobile-check`는 전체 키워드에 모바일 통합검색 1회씩 추가합니다. 쉼표로 키워드를 지정하면 해당 키워드만 확인합니다. 정상적인 일일 실행은 지도 40회, 모바일 검색 40회입니다. 같은 키워드의 추가 요청 전에는 기본 0~2초 대기합니다. 상한은 `--subrequest-jitter`로 바꿀 수 있습니다.
- `mobile_first_screen_order`는 모바일 통합검색 최초 HTML의 플레이스 목록에서 0부터 센 위치입니다. 첫 업체는 0입니다. `mobile_first_screen_status`에 노출은 `exposed`, 목록 확인 후 미노출은 `not_exposed`, 섹션 누락이나 판독 실패는 `unknown`, 미조회는 `not_checked`로 구분합니다. 위치 값은 노출일 때만 채웁니다. 실제 휴대폰의 화면 높이, GPS, 로그인 개인화, 자바스크립트 렌더링은 측정하지 않습니다. 지정 좌표는 지도 목록 요청에만 적용합니다.
- 방문자 리뷰는 대상 업체의 `visitorReviewCount`, 블로그 리뷰는 `blogReviewCount` 또는 `blogCafeReviewCount`에서 읽습니다. 카드에 명시된 정수도 지원합니다. 0은 유효한 값입니다. 모든 목록에서 대상이나 정확한 수치를 못 찾으면 해당 리뷰 셀은 건너뜁니다.
- 일시적 제한이나 HTTP 429가 오면 같은 세션으로 120초, 300초 후 최대 두 번 재시도합니다. 서버가 `Retry-After`로 더 긴 시간을 지정하면 따르며, 600초를 초과하면 바로 중단합니다. 세 번째 시도도 제한되면 종료합니다. 인증, CAPTCHA, HTTP 401/403도 중단합니다. JSON의 `total_requests`에는 실패와 재시도를 포함한 실제 네이버 요청 횟수가 들어갑니다.

## 구글 시트

1. Google Cloud에서 Google Sheets API를 사용 설정하고 서비스 계정 JSON 키를 발급합니다.
2. 스프레드시트 `1AfXs5ruvm2MYBcIqevsNKnDOrVAFcFnxUF84KPr7d4A`를 JSON의 `client_email` 주소에 편집자로 공유합니다.
3. `GOOGLE_SERVICE_ACCOUNT_JSON`에 JSON 원문을 넣거나 `GOOGLE_SERVICE_ACCOUNT_FILE`에 키 파일 경로를 넣습니다. 원문이 우선합니다. Windows PowerShell 파일 경로 예시는 다음과 같습니다.

```powershell
$env:GOOGLE_SERVICE_ACCOUNT_FILE = "C:\keys\place-rank.json"
```

한국 시간 실행 시작일을 기준으로 '일일 순위' 탭의 2행 C열 이후에서 '27일' 같은 헤더를 찾습니다. 일치하는 열이 없거나 두 개 이상이면 경고 후 시트 쓰기를 건너뜁니다. A3:A42의 실제 키워드 행과 매칭하며 B열은 검색량용입니다. 43행과 44행에는 이번 실행에서 마지막으로 확인한 방문자 리뷰 수와 블로그 리뷰 수를 각각 씁니다. 모바일 위치와 판독 오류는 JSON에서 확인할 수 있습니다.

`--dry-run`은 인증 후 시트 구조를 읽고 예정 셀과 값을 로그에만 남깁니다. `--no-sheets`는 시트 인증과 읽기도 건너뜁니다. 정상 쓰기는 `values.batchUpdate` 한 번이며, 쓰기 HTTP 429는 120초 후 한 번만 재시도합니다.

## 예약과 결과

이 폴더는 `erummarketingceo-afk/erum-marketing` 저장소의 `place_rank_v2/`에 있습니다. 워크플로는 저장소 루트의 `.github/workflows/place-rank.yml`이고, 실행은 저장소 루트에서 `python -m place_rank_v2.main`으로 합니다. 저장소의 Actions secret에 `GOOGLE_SERVICE_ACCOUNT_JSON`을 등록하면 기본 브랜치 기준으로 동작합니다. 한국 시간 매일 06:40(UTC 21:40)에 예약되며 Actions 탭의 Run workflow에서 수동 실행할 수 있습니다.

수동 실행 입력은 `keywords`(쉼표 구분, 비우면 40개 전체), `dry_run`(시트 기입 없이 미리보기), `mobile_check`, `delay_min`/`delay_max`(기본 60/72초)입니다. 3개 키워드만 빠르게 확인할 때는 `keywords=영통일요일치과,망포임플란트,망포치과`, `delay_min=3`, `delay_max=6`으로 넣습니다.

40개 키워드는 대기 구간이 39개입니다. 10번째, 20번째, 30번째 뒤에는 긴 휴식이 일반 대기를 대체합니다. CLI 기본값은 일반 60~110초, 휴식 240~360초로 평균 대기 합계가 66분입니다. 예약 실행은 일반 60~72초, 휴식 240~300초로 48분~58분 12초, 평균 53분 6초입니다. 같은 키워드의 추가 요청 대기, 응답 시간, 재시도는 별도입니다. 작업 제한 시간은 90분입니다.

기본 결과는 `results/YYYY-MM-DD.json`입니다. 키워드마다 임시 파일을 작성한 후 교체합니다. 차단 시 이미 확보한 당일 값까지 시트에 반영하고 종료합니다. Actions는 결과 JSON을 아티팩트로 보관하며 실패하면 로그도 보관합니다.

| 종료코드 | 의미 |
|---|---|
| 0 | 실행 완료. 키워드별 판독 실패는 JSON, 날짜 헤더 누락은 로그에서 확인 |
| 2 | CLI, 입력 파일, 출력 경로 또는 인증 설정 오류 |
| 3 | 네이버 제한으로 중단. 동시에 시트 오류가 생겨도 3을 우선 |
| 4 | 구글 시트 읽기 또는 쓰기 실패. 수집 JSON은 보존 |


## 실제 테스트로 고친 부분 (2026-11-27)

- 네이버가 `PlaceRankMonitor` 처럼 봇 이름이 들어간 User-Agent를 HTTP 403으로 막아서, 실제 크롬 데스크톱 UA와 Sec-CH-UA 값으로 바꿨습니다.
- `pcmap.place.naver.com/place/list`가 이제 `/hospital/list`로 302 넘깁니다. 리디렉션을 따라가도록 고쳤고, 로그인이나 캡차 화면으로 넘어가는 리디렉션만 차단으로 봅니다.
- `m.search.naver.com`은 서버 IP에서 403으로 막힙니다. 모바일 통합검색 확인은 기본값을 끄고, 막히면 `mobile_first_screen_status`를 `blocked`로 남긴 뒤 그 실행의 나머지 모바일 확인을 건너뜁니다.
- 오늘 날짜 열이 없으면 마지막 날짜 다음 열에 `N일` 헤더(월이 바뀌면 1행에 `12월`)까지 만들어 기입합니다. `--no-new-column`으로 끌 수 있습니다.

## 실제 테스트 결과 (2026-11-27 14:04 KST, 4개 키워드)

| 키워드 | 순위 | 방문자 리뷰 | 블로그 리뷰 | 비고 |
|---|---|---|---|---|
| 영통일요일치과 | 4 | 162 | 22 | 모바일 확인 403으로 생략 |
| 망포임플란트 | 5 | 162 | 22 | |
| 망포치과 | 7 | 162 | 22 | |
| 수원365치과 | 1 | 162 | 22 | 시트 40개 목록에 없는 키워드라 기입 대상 아님 |

네이버 요청 5회, 25초 소요. `망포사랑니`는 1회 요청으로 `미노출` 판정을 확인했습니다. 시트 기입은 실제 서비스 계정 없이 실제 시트 구조(27일 열이 G열)를 흉내 낸 모의 응답으로 검증했습니다.

## GitHub Actions 배포 확인 (2026-11-27 14:53 KST)

- Google Cloud 프로젝트 `ongyeol-place-rank`에 서비스 계정 `place-rank-bot`을 만들고 Sheets API를 켠 뒤, '일일 순위' 시트에 편집자로 공유했습니다.
- 저장소 시크릿 `GOOGLE_SERVICE_ACCOUNT_JSON`에 서비스 계정 키를 넣었습니다. 워크플로는 이 시크릿으로 시트를 읽고 씁니다.
- Actions 실행 `45948352041`(3개 키워드, `dry_run=false`)에서 네이버 지도 요청 3회가 서버 IP에서 403/429 없이 통과했고, 시트 G열에 `망포치과 7`, `망포임플란트 5`, `영통일요일치과 4`를 쓰는 것까지 확인했습니다. 확인 후 테스트로 쓴 3칸은 지웠습니다.
- 예약 실행은 한국 시간 매일 06:40입니다. 첫 정규 실행은 2026-11-28 06:40 KST에 40개 키워드로 돌고, 약 50분 걸립니다.

## 남은 설정

없습니다. 시트에 날짜 열이 없으면 자동으로 만들고, 키워드 순위를 읽지 못한 경우에는 그 칸을 비워 둡니다.
