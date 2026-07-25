# 한국 정부정책 투자영향 모니터

korea.kr 공식 RSS → 키워드 필터 → Gemini 투자영향 판정(긍정/부정/영향없음) → 텔레그램

## 파일

| 파일 | 역할 |
|---|---|
| `config.py` | **평소 수정하는 곳.** 피드/키워드/포트폴리오 컨텍스트/발송정책 |
| `main.py` | 전체 로직 (수집·중복차단·AI분석·발송) |
| `.github/workflows/monitor.yml` | 평일 KST 08~20시, 20분 간격 자동 실행 |
| `state.db` | 중복 방지 SQLite (자동 생성, 자동 커밋) |

## 로컬 세팅

```bash
python -m venv venv
venv\Scripts\activate          # Windows
pip install -r requirements.txt

copy .env.example .env         # 키 3개 채우기

python main.py --check         # 1) RSS 피드 생존 확인
python main.py --dry-run       # 2) 발송 없이 분석 결과만 확인
python main.py                 # 3) 실제 운영
```

- `--check` : 정부조직 개편으로 죽은 부처 피드 확인 (WARN/FAIL 뜨면 config.py에서 해당 줄 삭제)
- `--reset` : state.db 초기화 (다음 실행이 다시 "최초 실행"이 됨)

## GitHub Actions 배포

1. **Private** 리포 생성 후 push
2. Settings → Secrets and variables → Actions → New repository secret
   - `GEMINI_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `GEMINI_MODEL` (선택, 기본 `gemini-2.5-flash`)
3. Actions 탭 → Run workflow 로 수동 1회 실행 → 첫 실행은 기준선 등록 메시지만 옴
4. 이후 자동

## 동작 원리

- **PRIORITY_FEEDS** (기재부·산업부·금융위 등 9개 부처): 키워드 무관 전건 AI 분석
- **BROAD_FEEDS** (보도자료 전체·부처브리핑·국무회의·대통령실): `WATCH_KEYWORDS` 매칭분만 분석
- `SEND_NEUTRAL=False` + `MIN_CONFIDENCE=2` 로 노이즈 차단 → 알림 피로도 관리
- Gemini는 REST 직접 호출 (SDK 버전 충돌 회피), 배치 6건씩 묶어 쿼터 절약

## 튜닝 포인트

| 증상 | 조치 (config.py) |
|---|---|
| 알림이 너무 많다 | `MIN_CONFIDENCE`를 3~4로 올림 / `WATCH_KEYWORDS` 축소 |
| 중요한 걸 놓친다 | `WATCH_KEYWORDS`에 키워드 추가 / `PRIORITY_FEEDS`에 부처 추가 |
| 시사점이 뻔하다 | `PORTFOLIO_CONTEXT`를 더 구체적으로 (보유 종목·비중까지) |
| 쿼터 초과 | `MAX_ITEMS_PER_RUN` 축소 / cron 간격 `*/30`으로 |
