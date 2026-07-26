# 한국 정부정책 투자영향 모니터 v2

법제처 입법예고(선행) + korea.kr 보도자료(확정) → 3축 채점 → 텔레그램 + 주간 브리핑

## 왜 v2인가

v1은 보도자료만 봤고 "긍정/부정"으로 판정했습니다. 문제가 둘이었습니다.

1. **보도자료는 정책의 결과** — 언론과 동시이거나 늦습니다. 속도로는 못 이깁니다.
   → 입법예고(40일 전 예고)·입법현황(심사단계)을 추가해 **수 주~수 개월 선행**을 확보
2. **정부 발표는 전부 "지원·육성·확대"** — LLM에 방향만 물으면 거의 다 긍정이 나옵니다.
   → **신규성 × 구체성 × 규모** 3축을 먼저 통과시키고 방향은 그 다음

## 파일

| 파일 | 역할 |
|---|---|
| `config.py` | **평소 수정하는 곳.** 키워드, 포트폴리오, 게이트 기준 |
| `sources.py` | 소스 어댑터 (RSS + 법제처 XML) |
| `main.py` | 채점·발송·다이제스트 |
| `state.json` | 중복방지 + 다이제스트 큐 (자동 생성/커밋) |

## 세팅 순서

```bash
pip install -r requirements.txt
copy .env.example .env

python main.py --check      # 1) RSS·API 생존 확인 (제일 먼저)
python main.py --raw        # 2) 법제처 XML 실제 필드명 확인
python main.py --models     # 3) 내 키로 쓸 수 있는 Gemini 모델 확인
python main.py --dry-run    # 4) 발송 없이 채점 결과만
python main.py              # 5) 운영
python main.py --digest     # 주간 브리핑 수동 발송
python main.py --reset      # state.json 초기화
```

`LAWMAKING_OC`를 비워두면 자동으로 `test` 계정으로 붙습니다. **키 발급 전에
`--check`, `--raw`부터 돌려서 코드가 도는지 먼저 확인하세요.**

## 3축 채점

| 축 | 묻는 것 | 1점 | 5점 |
|---|---|---|---|
| 신규성 | 처음 나온 정보인가 | 재탕·행사·인사 | 예상 못한 방향 전환 |
| 구체성 | 실행 확정됐나 | "검토하겠다" | 시행일+세부기준 공개 |
| 규모 | 시장이 반응할 크기인가 | 개별 사업장 | 거시·지수 레벨 |

셋 다 기준(`config.py`의 `*_MIN`)을 넘어야 알림이 갑니다.
선행신호는 아직 확정 전이라 구체성 기준을 낮춰 잡았습니다(`LEADING_SPECIFICITY_MIN=2`).

## 튜닝

| 증상 | 조치 (config.py) |
|---|---|
| 알림 과다 | `NOVELTY_MIN` 4로 / `MAGNITUDE_MIN` 4로 |
| 중요한 걸 놓침 | `WATCH_KEYWORDS` 추가 / `*_MIN` 하향 |
| 시사점이 뻔함 | `PORTFOLIO_CONTEXT`에 보유 ETF 티커·비중 명시 |
| 법제처 건이 안 옴 | `--raw`로 필드명 확인 → `sources.py`의 `CANDIDATES`에 추가 |

## GitHub Actions

Secrets에 `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
`LAWMAKING_OC`, (선택) `GEMINI_MODEL` 등록.

- `monitor.yml` — 평일 KST 08~20시, 20분 간격
- `digest.yml` — 금요일 KST 18:00 주간 브리핑
