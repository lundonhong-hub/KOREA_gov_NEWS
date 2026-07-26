# 인수인계 문서 — 한국 정부정책 투자영향 모니터 v2

이 파일 하나로 전체 맥락·현재상태·검증현황·다음할일이 파악되도록 작성했습니다.
다른 AI에게 통째로 주고 이어서 작업하면 됩니다.

---

## 1. 목적

한국 정부 정책을 감지해 투자 관점으로 채점하고 텔레그램으로 보내는 자동화 시스템.
사용자는 국내 ETF 중심 중기 스윙(3~12개월) 투자자이며, 본업이 동관(구리 튜브)
제조업이라 구리·비철금속 및 건설·공조·자동차 전방산업 규제에 특히 민감함.

기존 운영 중인 인도 eGazette 모니터, DART/KOSPI 공시 모니터와 동일 패턴
(GitHub Actions + Python + 상태파일 + Telegram)을 따름.

## 2. v1 → v2 설계 변경 (중요 — 되돌리지 말 것)

v1은 korea.kr 보도자료만 수집하고 "긍정/부정/영향없음"으로 판정했습니다.
검토 결과 구조적 결함 2개가 확인되어 재설계했습니다.

**결함 1 — "뉴스보다 빠르게"가 불가능**
보도자료는 엠바고로 기자단에 선배포되므로 korea.kr RSS 게시 시점엔 통신사가 이미
송고한 경우가 많음. 여기에 20분 폴링 + GitHub Actions 무료티어 큐 지연이 붙으면
실지연 20분~수시간. 속도 경쟁은 포기하고 **선행성**으로 방향 전환.
→ 법제처 입법예고(40일 전 예고)·입법현황(심사단계) 추가 = Layer 1

**결함 2 — 긍정 편향**
정부 발표문은 홍보 문체("지원·육성·확대·혁신")라 LLM에 방향만 물으면 거의 다
긍정이 나옴. 판정축을 교체.
→ **신규성 × 구체성 × 규모** 3축 게이트를 먼저 통과시키고 방향은 그 다음
→ 특히 novelty(재탕 여부)가 핵심. 이미 발표된 정책은 이미 가격에 반영됨.

**부수 변경**
- `state.db`(SQLite 바이너리) → `state.json` — git diff 정상화, 커밋 충돌 감소,
  주간 다이제스트 큐를 같은 파일에 보관
- 주간 다이제스트 추가 (`digest.yml`, 금 18:00 KST)
- `--models` 커맨드 추가 — Gemini 모델명이 자주 바뀌므로 실제 사용가능 목록 조회

**의도적으로 뺀 것**
- 국회 의안 API(열린국회정보): 의원입법은 대부분 폐기되어 노이즈가 크고, 실제
  시행되는 규제 대부분은 정부입법(시행령·시행규칙)이라 법제처 2개로 커버됨.
  추후 필요하면 `sources.py`에 어댑터 추가하는 구조로 되어 있음.
- 보도자료 본문 fetch: korea.kr이 robots.txt로 자동접근을 막고 있고 실패모드가
  늘어남. RSS 요약 + 법제처 API의 제안이유 필드로 충분하다고 판단.

## 3. 파일 구조

```
kr-policy-monitor/
├─ .github/workflows/monitor.yml   평일 KST 08~20시, 20분 간격
├─ .github/workflows/digest.yml    금요일 KST 18:00 주간 브리핑
├─ config.py    설정 (키워드/포트폴리오/게이트 기준) — 사용자가 평소 만지는 곳
├─ sources.py   소스 어댑터. 법제처 XML 방어적 매핑 로직이 여기 있음
├─ main.py      채점(Gemini)·게이트·텔레그램·다이제스트
├─ state.json   {seen: {uid: 시각}, digest: [주간큐]} — 자동 생성/커밋
├─ requirements.txt / .env.example / .gitignore / README.md
```

## 4. 데이터 흐름

```
Layer1 법제처 ogLmPp(입법예고) + govLmSts(입법현황)  ─┐
Layer2 korea.kr RSS (부처 9개 전건 + 통합 4개 키워드) ─┤
                                                      ↓
                          키워드 필터 (법제처는 전 부처가 오므로 필수)
                                                      ↓
                    state.json seen 조회 → 신규만  (uid=sha256(link+title)[:24])
                                                      ↓
              Gemini REST 배치 6건 → {novelty, specificity, magnitude, direction,
                                      sectors, implication, horizon}
                                                      ↓
                    게이트: 3축 모두 기준 통과? (선행신호는 구체성 기준 완화)
                                                      ↓
                    텔레그램 발송 + state.json digest 큐에 적재
                                                      ↓
                        금요일 digest.yml이 큐를 읽어 주간 브리핑 생성 후 큐 비움
```

## 5. API 검증 현황 ← **다음 세션에서 제일 먼저 볼 것**

컨테이너 네트워크 제약으로 실제 호출 검증을 못 했습니다. 상태를 정직하게 구분합니다.

| 항목 | 상태 | 비고 |
|---|---|---|
| 법제처 입법예고 엔드포인트 | **문서로 확인** | `https://www.lawmaking.go.kr/rest/ogLmPp.xml?OC={id}&lsClsCd=AA0103&diff=0` — 공식 가이드 예제에서 확인. `diff=0`=진행중 |
| 법제처 입법현황 엔드포인트 | **문서로 확인** | `http://www.lawmaking.go.kr/rest/govLmSts.xml?OC={id}&lsKndCd=AA0102&cptOfiOrgCd=1741000&lbPrcStsCdGrp=EA02` — `EA02`=심사단계 |
| 법제처 **XML 응답 필드명** | **미확인 (추정)** | `sources.py`의 `CANDIDATES`가 후보명 리스트로 방어. `--raw`로 실제 필드명 확인 후 보강 필요 |
| korea.kr `dept_fsc.xml` | 검색결과로 확인 | 금융위 |
| korea.kr 나머지 `dept_*.xml` 8개 | **미확인 (추정)** | `--check`로 확인. FAIL이면 config.py에서 제거 |
| korea.kr 통합 피드 4종 | 검색결과로 확인 | pressrelease/ebriefing/cabinet/president |
| Gemini 모델명 기본값 | **불확실** | `gemini-2.5-flash`로 설정했으나 2026년 들어 Gemini 3 Flash가 무료티어 권장 모델로 바뀌었다는 보도 있음. `--models`로 실제 확인 후 `.env` 수정 |

**알려진 파라미터 코드값(문서 확인분)**
- `lsClsCd`/`lsKndCd`: `AA0102`=대통령령, `AA0103`=총리령
- `cptOfiOrgCd`(소관부처): `1613000`=국토교통부, `1741000`=행정안전부
- `lbPrcStsCdGrp`: `EA02`=심사단계
- 그 외 부처 코드는 미확인 → 현재 config에서 부처 필터를 쓰지 않고 키워드로 거름

**주의**: 2025년 9월 국가정보자원관리원 화재로 법제처 서비스가 중단된 이력이 있음.
현재는 복구된 것으로 보이나 `--check`에서 실패하면 이 이슈일 수 있음.

## 6. 다음 할 일 (우선순위)

1. `python main.py --check` → 죽은 RSS 피드 제거, 법제처 응답 여부 확인
2. `python main.py --raw` → 법제처 XML 실제 필드명 덤프 →
   `sources.py`의 `CANDIDATES` 딕셔너리에 실제 이름 추가
   (특히 `title`, `body`, `link`가 매핑돼야 알림이 쓸모 있음)
3. `python main.py --models` → 실제 사용가능 모델 확인 → `.env`의 `GEMINI_MODEL` 수정
4. `.env` 채우고 `python main.py --dry-run` → **채점 품질 육안 검증**
   - 여기서 봐야 할 것: 홍보성 보도자료가 novelty 1~2로 제대로 깎이는가?
   - 통과 건수가 하루 5~15건 수준이면 적정. 30건 넘으면 `*_MIN` 상향
5. 법제처 OC 키 발급 (open.law.go.kr / opinion.lawmaking.go.kr 정보공개 신청)
6. 텔레그램 봇 **신규 발급** — 사용자가 과거 다른 프로젝트에서 봇 토큰을 채팅에
   노출한 이력이 있어 재사용 금지
7. GitHub Secrets 등록 → `workflow_dispatch` 수동 1회 → 첫 실행은 기준선 등록만 되고
   알림 없음(정상)
8. 1주 운영 후 `--digest` 결과 보고 게이트 재조정

## 7. 추후 확장 아이디어

- 열린국회정보 API로 의원입법 상임위 통과 추적 (통과 시점에 실현확률 급등)
- 전자관보(gwanbo.go.kr) 연동 — 최종 공포 확인용
- 채점 이력을 state.json에 누적해 "예측 vs 실제 주가" 사후검증 루프
- 섹터별 알림 채널 분리 (텔레그램 토픽 기능)

## 8. 사용자(Roy) 작업 스타일

- Windows, 사용자명 `cwhong`, 루트 `C:\develop_apps\` (한글 경로 회피)
- Python 3.11.2, 앱마다 독립 venv (복사 금지 — pip 절대경로 문제)
- **완성된 파일 통짜 전달 선호**, 여러 파일이면 zip
- 단계별 확인 게이트 선호 (한 단계 되는 것 확인 후 다음)
- 장황한 개념 설명보다 코드 우선, 안 되는 이유보다 대안 제시를 원함
- 민감정보는 `.env` + `.gitignore` 필수
