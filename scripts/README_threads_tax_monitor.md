# 스레드 세무사 글 0토큰 모니터

1. 집 PC 1회 준비: `pip install playwright` 후 `python pc_threads_monitor.py --login` → 열린 Chrome에서 `@jeolsewang` 로그인하고 콘솔 Enter.
2. 텔레그램 받기: 스크립트 옆 `telegram.env`에 `TELEGRAM_BOT_TOKEN=...` 한 줄(없어도 `latest_threads_tax.json`은 갱신됨).
3. 수동 1회 실행: `python pc_threads_monitor.py` (처음엔 기준선만 저장, 새 글이 생기면 `7870055402`로 링크+첫 줄 전송).
4. 1시간마다 자동: 작업 스케줄러에 `python C:\경로\pc_threads_monitor.py` 등록(또는 `python pc_threads_monitor.py --loop --interval 3600`).
5. 결과 파일: `latest_threads_tax.json`(새 글 있을 때만 갱신) · `seen_threads_tax.json`(중복 방지) · `pc_threads_monitor.log`.
