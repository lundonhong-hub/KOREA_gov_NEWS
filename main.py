# -*- coding: utf-8 -*-
"""
한국 정부정책 투자영향 모니터 v2

  Layer 1 (선행) 법제처 입법예고·입법현황  → 수 주~수 개월 선행
  Layer 2 (확정) korea.kr 부처 보도자료
  판정      신규성 × 구체성 × 규모 → 방향
  출력      실시간 텔레그램 + 주간 다이제스트

실행:
  python main.py --check    RSS/API 생존 점검 (제일 먼저)
  python main.py --raw      법제처 XML 실제 필드명 덤프 (매핑 수정용)
  python main.py --models   내 키로 쓸 수 있는 Gemini 모델 목록
  python main.py --dry-run  발송 없이 판정 결과만 출력
  python main.py            실시간 모니터
  python main.py --digest   주간 다이제스트 발송
  python main.py --reset    state.json 초기화
"""
import os
import re
import sys
import json
import time
import html
import hashlib
from pathlib import Path
from datetime import datetime, timezone, timedelta

import requests
from dotenv import load_dotenv

import config as C
import sources as S

load_dotenv()

BASE = Path(__file__).parent
STATE_PATH = BASE / "state.json"
KST = timezone(timedelta(hours=9))

GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "").strip()

DIR_ICON = {"긍정": "🔵", "부정": "🔴", "중립": "⚪"}
LAYER_ICON = {"선행": "🔭", "확정": "📰"}


# ══════════════════════════════════════════════════════════
# state.json  (SQLite 대신 — git diff가 정상 동작하고 충돌이 적음)
# ══════════════════════════════════════════════════════════
def load_state():
    if not STATE_PATH.exists():
        return {"seen": {}, "digest": [], "created": now_kst()}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[state] 손상 → 새로 시작: {e}")
        return {"seen": {}, "digest": [], "created": now_kst()}


def save_state(st):
    # seen이 너무 커지면 오래된 것부터 버림
    seen = st.get("seen", {})
    if len(seen) > C.SEEN_CAP:
        keep = sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[: C.SEEN_CAP]
        st["seen"] = dict(keep)
    st["digest"] = st.get("digest", [])[-C.DIGEST_CAP:]
    STATE_PATH.write_text(
        json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8",
    )


def now_kst():
    return datetime.now(KST).isoformat(timespec="seconds")


def uid_of(item):
    key = f"{item.get('link','')}|{item.get('title','')}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


# ══════════════════════════════════════════════════════════
# Gemini
# ══════════════════════════════════════════════════════════
GEN_URL = "https://generativelanguage.googleapis.com/v1beta/models"

SYSTEM_PROMPT = f"""너는 한국 주식·부동산 투자자를 위한 정책 애널리스트다.
정치적 논평이나 가치판단은 하지 않는다. 투자 판단에 필요한 것만 본다.

[투자자 프로필]
{C.PORTFOLIO_CONTEXT}

[가장 중요한 원칙]
정부 발표문은 홍보 문체로 쓰여 있다. "지원·육성·확대·혁신·활성화" 같은
단어는 그 자체로 아무 신호가 아니다. 이 단어들에 절대 현혹되지 마라.
대부분의 보도자료는 투자 관점에서 가치가 없다. 냉정하게 낮은 점수를 줘라.

[3축 채점 — 각 1~5점 정수]

novelty(신규성): 이 정보가 처음 나온 것인가?
  1 = 이미 여러 번 발표된 정책의 재탕, 행사·인사·홍보
  2 = 기존 정책의 사소한 후속·부연
  3 = 기존 방향이지만 새 내용이 일부 포함
  4 = 새로운 정책·규제·수치가 처음 공개됨
  5 = 시장이 예상하지 못한 방향 전환

specificity(구체성): 실행 가능한 수준으로 확정됐는가?
  1 = "검토·추진·노력하겠다" 수준, 숫자 없음
  2 = 방향만 있고 규모·시기 미정
  3 = 일부 수치나 일정이 명시됨
  4 = 대상·금액·시행일이 명확
  5 = 확정 시행 + 세부기준까지 공개

magnitude(규모): 시장이 반응할 크기인가?
  1 = 개별 사업장·지엽적
  2 = 소규모 업종 일부
  3 = 하나의 산업 섹터에 유의미
  4 = 복수 섹터 또는 대형 산업 전반
  5 = 거시·지수 레벨

[선행신호 취급]
source가 '입법예고' 또는 '입법현황'이면 아직 확정 전 단계다.
구체성이 낮은 게 정상이므로 구체성 점수에 과도한 페널티를 주지 말고,
대신 "언제 시행되는가"를 horizon에 반영하라. 규제 방향 자체가 새로우면
novelty를 높게 줘라. 이 단계에서 잡는 것이 이 시스템의 목적이다.

[direction]
긍정 = 투자자 자산에 상방 / 부정 = 하방·리스크 / 중립 = 방향 불명확

[implication 작성법]
"무엇이 → 어떤 경로로 → 어떤 자산에" 구조로 2문장 이내.
원문에 없는 수치를 지어내지 마라. 근거 없으면 sectors는 빈 배열.

반드시 아래 JSON 배열만 출력. 마크다운·설명 금지.
[{{"idx":0,"novelty":1,"specificity":1,"magnitude":1,"direction":"중립",
"sectors":[],"implication":"","horizon":"즉시|단기|중기|장기"}}]"""


def gemini_call(payload, retries=3):
    url = f"{GEN_URL}/{GEMINI_MODEL}:generateContent"
    for i in range(retries):
        try:
            r = requests.post(url, params={"key": GEMINI_KEY},
                              json=payload, timeout=120)
            if r.status_code == 429:
                wait = 20 * (i + 1)
                print(f"  [ai] 429 → {wait}s 대기")
                time.sleep(wait)
                continue
            if r.status_code == 404:
                print(f"  [ai] 모델 '{GEMINI_MODEL}' 없음. "
                      f"`python main.py --models` 로 확인하세요.")
                return None
            r.raise_for_status()
            return r.json()["candidates"][0]["content"]["parts"][0]["text"]
        except Exception as e:
            print(f"  [ai] 실패 {i+1}/{retries}: {type(e).__name__}: {e}")
            time.sleep(5)
    return None


def analyze(items):
    if not GEMINI_KEY:
        print("  [ai] GEMINI_API_KEY 없음 → 전건 스킵 처리")
        return [_blank() for _ in items]

    blocks = []
    for i, it in enumerate(items):
        blocks.append(
            f"--- idx: {i}\nlayer: {it['layer']}\nsource: {it['source']}\n"
            f"title: {it['title']}\n"
            f"meta: {it.get('extra','')}\n"
            f"body: {it['body'][:700]}"
        )
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user",
                      "parts": [{"text": "다음을 채점하라.\n\n" + "\n\n".join(blocks)}]}],
        "generationConfig": {"temperature": 0.15,
                             "responseMimeType": "application/json",
                             "maxOutputTokens": 6000},
    }
    text = gemini_call(payload)
    if not text:
        return [_blank() for _ in items]

    try:
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            parsed = [parsed]
    except Exception as e:
        print(f"  [ai] JSON 파싱 실패: {e}")
        return [_blank() for _ in items]

    out = [_blank() for _ in items]
    for res in parsed:
        try:
            idx = int(res.get("idx", -1))
        except Exception:
            continue
        if 0 <= idx < len(items):
            out[idx] = _normalize(res)
    return out


def _clamp(v):
    try:
        return max(1, min(5, int(v)))
    except Exception:
        return 1


def _normalize(r):
    d = str(r.get("direction", "중립")).strip()
    return {
        "novelty": _clamp(r.get("novelty")),
        "specificity": _clamp(r.get("specificity")),
        "magnitude": _clamp(r.get("magnitude")),
        "direction": d if d in DIR_ICON else "중립",
        "sectors": [str(s) for s in (r.get("sectors") or [])][:5],
        "implication": str(r.get("implication", "")).strip()[:400],
        "horizon": str(r.get("horizon", "-")).strip()[:10],
    }


def _blank():
    return {"novelty": 1, "specificity": 1, "magnitude": 1, "direction": "중립",
            "sectors": [], "implication": "(분석 실패)", "horizon": "-"}


def passes_gate(item, a):
    if item["layer"] == "선행":
        return (a["novelty"] >= C.LEADING_NOVELTY_MIN
                and a["specificity"] >= C.LEADING_SPECIFICITY_MIN
                and a["magnitude"] >= C.LEADING_MAGNITUDE_MIN)
    return (a["novelty"] >= C.NOVELTY_MIN
            and a["specificity"] >= C.SPECIFICITY_MIN
            and a["magnitude"] >= C.MAGNITUDE_MIN)


def score(a):
    return a["novelty"] * a["specificity"] * a["magnitude"]


# ══════════════════════════════════════════════════════════
# 텔레그램
# ══════════════════════════════════════════════════════════
def tg_send(text):
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [text]
    ok = True
    for ch in chunks:
        if not (TG_TOKEN and TG_CHAT):
            print("[tg 미설정 · 콘솔출력]\n" + ch + "\n" + "-" * 55)
            continue
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT, "text": ch, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=25)
            if r.status_code != 200:
                print(f"[tg] 실패 {r.status_code}: {r.text[:180]}")
                ok = False
            time.sleep(1.1)
        except Exception as e:
            print(f"[tg] 예외: {e}")
            ok = False
    return ok


def build_msg(item, a):
    e = html.escape
    head = f"{LAYER_ICON.get(item['layer'],'')}{DIR_ICON.get(a['direction'],'⚪')}"
    bars = lambda n: "▮" * n + "▯" * (5 - n)
    sectors = ", ".join(a["sectors"]) if a["sectors"] else "-"
    meta = f"\n📎 {e(item['extra'])}" if item.get("extra") else ""
    return (
        f"{head} <b>[{e(item['layer'])}·{e(a['direction'])}]</b> {e(item['source'])}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📌 <b>{e(item['title'])}</b>{meta}\n\n"
        f"💡 {e(a['implication'])}\n\n"
        f"신규 {bars(a['novelty'])}  구체 {bars(a['specificity'])}  "
        f"규모 {bars(a['magnitude'])}\n"
        f"🏷 {e(sectors)}   ⏳ {e(a['horizon'])}\n"
        f"🔗 <a href=\"{e(item['link'])}\">원문</a>  "
        f"🕐 {datetime.now(KST).strftime('%m-%d %H:%M')}"
    )


# ══════════════════════════════════════════════════════════
# 실시간 모니터
# ══════════════════════════════════════════════════════════
def run(dry=False):
    st = load_state()
    seen = st.setdefault("seen", {})
    first = len(seen) == 0

    items = S.collect_all()
    fresh = []
    for it in items:
        u = uid_of(it)
        if u not in seen:
            it["_uid"] = u
            fresh.append(it)
    print(f"[main] 신규 {len(fresh)}건")

    if first:
        for it in fresh:
            seen[it["_uid"]] = now_kst()
        save_state(st)
        tg_send("✅ <b>정책 모니터 v2 가동</b>\n"
                f"기존 {len(fresh)}건을 기준선으로 등록했습니다.\n"
                "지금부터 신규 발표만 채점해서 보냅니다.\n"
                "🔭 선행신호(입법예고) · 📰 확정신호(보도자료)")
        return

    if not fresh:
        save_state(st)
        print("[main] 신규 없음")
        return

    # 선행신호 우선 분석
    fresh.sort(key=lambda x: 0 if x["layer"] == "선행" else 1)
    fresh = fresh[: C.MAX_ITEMS_PER_RUN]

    sent = 0
    for s in range(0, len(fresh), C.BATCH_SIZE):
        batch = fresh[s:s + C.BATCH_SIZE]
        results = analyze(batch)
        for it, a in zip(batch, results):
            ok = passes_gate(it, a)
            print(f"  {'PASS' if ok else 'skip'} "
                  f"N{a['novelty']}S{a['specificity']}M{a['magnitude']} "
                  f"[{it['layer']}] {it['title'][:42]}")
            if ok:
                msg = build_msg(it, a)
                if dry:
                    print(msg)
                else:
                    tg_send(msg)
                sent += 1
                st.setdefault("digest", []).append({
                    "t": now_kst(), "layer": it["layer"], "source": it["source"],
                    "title": it["title"], "link": it["link"],
                    "dir": a["direction"], "sectors": a["sectors"],
                    "imp": a["implication"], "score": score(a),
                })
            seen[it["_uid"]] = now_kst()
        save_state(st)
        time.sleep(2)

    save_state(st)
    print(f"[main] 분석 {len(fresh)}건 / 통과·발송 {sent}건")


# ══════════════════════════════════════════════════════════
# 주간 다이제스트
# ══════════════════════════════════════════════════════════
DIGEST_PROMPT = f"""너는 아래 투자자의 주간 정책 브리핑을 작성한다.

[투자자 프로필]
{C.PORTFOLIO_CONTEXT}

이번 주 게이트를 통과한 정책 항목들을 받는다. 다음 형식의 한국어 브리핑을 써라.
텔레그램 HTML만 사용한다 (<b>, <i>만 허용. 다른 태그 금지).

1) <b>한 줄 요약</b> — 이번 주 정책 흐름을 한 문장으로
2) <b>주목할 3건</b> — 가장 중요한 3건. 각 항목은 제목 + 왜 중요한지 1문장
3) <b>섹터별 정리</b> — 섹터명: 방향과 근거 1문장 (해당 섹터 항목이 있을 때만)
4) <b>다음 주 관찰 포인트</b> — 후속 확인이 필요한 것 1~2개

전체 1800자 이내. 항목을 그냥 나열하지 말고 연결해서 해석하라.
없는 사실을 만들지 마라."""


def run_digest():
    st = load_state()
    rows = st.get("digest", [])
    week_ago = datetime.now(KST) - timedelta(days=7)
    recent = []
    for r in rows:
        try:
            if datetime.fromisoformat(r["t"]) >= week_ago:
                recent.append(r)
        except Exception:
            continue

    if not recent:
        tg_send("📋 <b>주간 정책 브리핑</b>\n이번 주 게이트를 통과한 항목이 없습니다.")
        st["digest"] = []
        save_state(st)
        return

    recent.sort(key=lambda r: r.get("score", 0), reverse=True)
    lines = [
        f"[{r['layer']}/{r['dir']}] {r['title']} "
        f"(섹터:{','.join(r.get('sectors') or []) or '-'}) {r.get('imp','')}"
        for r in recent[:40]
    ]
    payload = {
        "systemInstruction": {"parts": [{"text": DIGEST_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": "\n".join(lines)}]}],
        "generationConfig": {"temperature": 0.35, "maxOutputTokens": 3000},
    }
    body = gemini_call(payload) if GEMINI_KEY else None

    if not body:
        body = "\n".join(f"· [{r['dir']}] {r['title']}" for r in recent[:15])

    period = f"{week_ago.strftime('%m/%d')} ~ {datetime.now(KST).strftime('%m/%d')}"
    tg_send(f"📋 <b>주간 정책 브리핑</b>  {period}\n"
            f"통과 {len(recent)}건 (선행 "
            f"{sum(1 for r in recent if r['layer']=='선행')}건)\n"
            f"━━━━━━━━━━━━━━\n{body}")

    st["digest"] = []
    save_state(st)
    print(f"[digest] {len(recent)}건 요약 발송")


# ══════════════════════════════════════════════════════════
def list_models():
    if not GEMINI_KEY:
        print("GEMINI_API_KEY 가 없습니다.")
        return
    try:
        r = requests.get(GEN_URL, params={"key": GEMINI_KEY}, timeout=30)
        r.raise_for_status()
        print("이 키로 사용 가능한 모델 (generateContent 지원):")
        for m in r.json().get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                print(f"  {m['name'].replace('models/','')}")
        print(f"\n현재 설정: GEMINI_MODEL={GEMINI_MODEL}")
    except Exception as e:
        print(f"조회 실패: {e}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--check" in a:
        S.check_all()
    elif "--raw" in a:
        S.dump_raw()
    elif "--models" in a:
        list_models()
    elif "--digest" in a:
        run_digest()
    elif "--reset" in a:
        STATE_PATH.unlink(missing_ok=True)
        print("state.json 삭제")
    else:
        run(dry="--dry-run" in a)
