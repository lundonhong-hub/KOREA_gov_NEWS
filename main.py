# -*- coding: utf-8 -*-
"""
한국 정부정책 실시간 투자영향 모니터
korea.kr 공식 RSS → 키워드 필터 → Gemini 투자영향 판정 → 텔레그램

실행:
  python main.py            # 정상 실행
  python main.py --check    # RSS 피드 생존 확인
  python main.py --dry-run  # AI 분석까지만, 텔레그램 발송 안 함
  python main.py --reset    # DB 초기화
"""
import os
import re
import sys
import json
import time
import html
import sqlite3
import hashlib
from pathlib import Path
from datetime import datetime, timezone, timedelta

import requests
import feedparser
from dotenv import load_dotenv

import config as C

load_dotenv()

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "state.db"
KST = timezone(timedelta(hours=9))

GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")

UA = {"User-Agent": "Mozilla/5.0 (compatible; KRPolicyMonitor/1.0)"}
TAG_RE = re.compile(r"<[^>]+>")

IMPACT_ICON = {"긍정": "🔵", "부정": "🔴", "영향없음": "⚪"}


# ══════════════════════════════════════════════════════════════
# DB
# ══════════════════════════════════════════════════════════════
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS seen (
            uid     TEXT PRIMARY KEY,
            title   TEXT,
            source  TEXT,
            impact  TEXT,
            seen_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def db_count(conn):
    return conn.execute("SELECT COUNT(*) FROM seen").fetchone()[0]


def make_uid(link, title):
    return hashlib.sha256(f"{link}|{title}".encode("utf-8")).hexdigest()[:32]


def is_new(conn, uid):
    return conn.execute("SELECT 1 FROM seen WHERE uid=?", (uid,)).fetchone() is None


def mark_seen(conn, uid, title, source, impact="-"):
    try:
        conn.execute(
            "INSERT OR IGNORE INTO seen (uid,title,source,impact) VALUES (?,?,?,?)",
            (uid, title[:300], source, impact),
        )
        conn.commit()
    except Exception as e:
        print(f"[db] mark_seen 실패: {e}")


def prune(conn, days):
    try:
        conn.execute(
            f"DELETE FROM seen WHERE seen_at < datetime('now','-{int(days)} days')"
        )
        conn.commit()
    except Exception as e:
        print(f"[db] prune 실패: {e}")


# ══════════════════════════════════════════════════════════════
# 수집
# ══════════════════════════════════════════════════════════════
def clean(text):
    t = TAG_RE.sub(" ", text or "")
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def fetch_feed(name, url, priority):
    """RSS 1건 파싱. 실패해도 전체 중단 없이 빈 리스트 반환."""
    try:
        r = requests.get(url, headers=UA, timeout=20)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
        items = [{
            "source": name,
            "title": clean(e.get("title", "")),
            "summary": clean(e.get("summary", e.get("description", "")))[:900],
            "link": e.get("link", ""),
            "pub": e.get("published", e.get("updated", "")),
            "priority": priority,
        } for e in parsed.entries]
        print(f"[collect] {name:20s} {len(items):3d}건")
        return items
    except Exception as e:
        print(f"[collect] {name:20s} SKIP ({e})")
        return []


def matched_keywords(item):
    blob = f"{item['title']} {item['summary']}"
    return [k for k in C.WATCH_KEYWORDS if k in blob]


def collect_all():
    raw = []
    for name, url in C.PRIORITY_FEEDS.items():
        raw += fetch_feed(name, url, True)
        time.sleep(0.3)
    for name, url in C.BROAD_FEEDS.items():
        raw += fetch_feed(name, url, False)
        time.sleep(0.3)

    passed = []
    for it in raw:
        if not it["link"]:
            continue
        kws = matched_keywords(it)
        if it["priority"] or kws:
            it["keywords"] = kws
            passed.append(it)
    print(f"[collect] 총 {len(raw)}건 → 필터통과 {len(passed)}건")
    return passed


def check_feeds():
    print("=== RSS 피드 상태 점검 ===")
    for group, feeds in (("PRIORITY", C.PRIORITY_FEEDS), ("BROAD", C.BROAD_FEEDS)):
        for name, url in feeds.items():
            try:
                r = requests.get(url, headers=UA, timeout=15)
                n = len(feedparser.parse(r.content).entries)
                mark = "OK " if (r.status_code == 200 and n > 0) else "WARN"
                print(f"[{mark}] {group:8s} {name:20s} HTTP {r.status_code} / {n}건")
            except Exception as e:
                print(f"[FAIL] {group:8s} {name:20s} {e}")


# ══════════════════════════════════════════════════════════════
# Gemini 분석 (REST 직접 호출 — SDK 버전 충돌 회피)
# ══════════════════════════════════════════════════════════════
SYSTEM_PROMPT = f"""너는 한국 주식·부동산 투자자를 위한 정부정책 애널리스트다.
정부 보도자료를 읽고 오직 투자 관점에서만 판단한다. 정치적 논평·가치판단은 하지 않는다.

[투자자 프로필]
{C.PORTFOLIO_CONTEXT}

[판정 기준]
- 긍정   : 이 투자자의 보유/관심 자산 가치에 상방 요인
- 부정   : 하방 요인 또는 리스크 증가
- 영향없음: 투자 판단에 실질적 영향 없음 (행사/인사/의례적 발표 등)

[작성 규칙]
- 시사점(implication)은 "무엇이 → 어떤 경로로 → 어떤 자산에 영향" 구조로 2문장 이내.
- 원문에 없는 수치를 지어내지 않는다. 불확실하면 confidence를 낮춘다.
- 수혜/피해 종목·섹터는 원문 근거가 있을 때만 적는다. 없으면 빈 배열.
- 모호한 홍보성 보도자료는 과감히 '영향없음'으로 처리한다.

반드시 아래 JSON 배열만 출력한다. 설명·마크다운 금지.
[
  {{
    "idx": 0,
    "impact": "긍정|부정|영향없음",
    "sectors": ["섹터명"],
    "implication": "투자 시사점 2문장 이내",
    "horizon": "즉시|단기|중기|장기",
    "confidence": 1
  }}
]
confidence는 1(낮음)~5(높음) 정수."""


def analyze_batch(items):
    """items 리스트를 한 번에 Gemini로 분석 → 결과 dict 리스트"""
    if not GEMINI_KEY:
        print("[ai] GEMINI_API_KEY 없음 → 전건 미분류 처리")
        return [_fallback(i) for i in range(len(items))]

    lines = []
    for i, it in enumerate(items):
        lines.append(
            f"--- idx: {i}\n부처: {it['source']}\n제목: {it['title']}\n"
            f"내용: {it['summary'][:600]}"
        )
    user_text = "다음 정부 보도자료를 분석하라.\n\n" + "\n\n".join(lines)

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "maxOutputTokens": 4096,
        },
    }

    for attempt in range(3):
        try:
            r = requests.post(url, params={"key": GEMINI_KEY},
                              json=payload, timeout=90)
            if r.status_code == 429:
                wait = 15 * (attempt + 1)
                print(f"[ai] 429 rate limit → {wait}s 대기")
                time.sleep(wait)
                continue
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            text = re.sub(r"^```(?:json)?|```$", "", text.strip(),
                          flags=re.MULTILINE).strip()
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                parsed = [parsed]

            out = [_fallback(i) for i in range(len(items))]
            for res in parsed:
                idx = int(res.get("idx", -1))
                if 0 <= idx < len(items):
                    out[idx] = _normalize(res)
            return out
        except Exception as e:
            print(f"[ai] 분석 실패 (시도 {attempt+1}/3): {e}")
            time.sleep(5)

    return [_fallback(i) for i in range(len(items))]


def _normalize(res):
    impact = str(res.get("impact", "영향없음")).strip()
    if impact not in IMPACT_ICON:
        impact = "영향없음"
    try:
        conf = int(res.get("confidence", 1))
    except Exception:
        conf = 1
    return {
        "impact": impact,
        "sectors": [str(s) for s in (res.get("sectors") or [])][:5],
        "implication": str(res.get("implication", "")).strip()[:400],
        "horizon": str(res.get("horizon", "-")).strip(),
        "confidence": max(1, min(5, conf)),
    }


def _fallback(i):
    return {"impact": "영향없음", "sectors": [], "implication": "(AI 분석 실패)",
            "horizon": "-", "confidence": 1}


# ══════════════════════════════════════════════════════════════
# 텔레그램
# ══════════════════════════════════════════════════════════════
def tg_send(text):
    if not (TG_TOKEN and TG_CHAT):
        print("[tg] 토큰/챗ID 없음 → 콘솔 출력\n" + text + "\n" + "-" * 50)
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text,
                  "parse_mode": "HTML", "disable_web_page_preview": False},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"[tg] 실패 {r.status_code}: {r.text[:200]}")
            return False
        return True
    except Exception as e:
        print(f"[tg] 예외: {e}")
        return False


def build_message(item, a):
    esc = html.escape
    icon = IMPACT_ICON.get(a["impact"], "⚪")
    stars = "★" * a["confidence"] + "☆" * (5 - a["confidence"])
    sectors = ", ".join(a["sectors"]) if a["sectors"] else "-"
    now = datetime.now(KST).strftime("%m-%d %H:%M")

    return (
        f"{icon} <b>[{esc(a['impact'])}]</b> {esc(item['source'])}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"📌 <b>{esc(item['title'])}</b>\n\n"
        f"💡 {esc(a['implication'])}\n\n"
        f"🏷 섹터: {esc(sectors)}\n"
        f"⏳ 시계: {esc(a['horizon'])}   확신도: {stars}\n"
        f"🔗 <a href=\"{esc(item['link'])}\">원문 보기</a>\n"
        f"🕐 {now} KST"
    )


# ══════════════════════════════════════════════════════════════
# 메인
# ══════════════════════════════════════════════════════════════
def run(dry_run=False):
    conn = init_db()
    first_run = db_count(conn) == 0

    items = collect_all()
    new_items = []
    for it in items:
        uid = make_uid(it["link"], it["title"])
        if is_new(conn, uid):
            it["uid"] = uid
            new_items.append(it)

    print(f"[main] 신규 {len(new_items)}건")

    # 최초 실행: 폭탄 방지 — 전건 seen 처리하고 안내만 발송
    if first_run:
        for it in new_items:
            mark_seen(conn, it["uid"], it["title"], it["source"], "seed")
        tg_send(
            "✅ <b>한국 정책 모니터 가동</b>\n"
            f"기존 {len(new_items)}건은 기준선으로 등록했습니다.\n"
            "지금부터 신규 발표만 분석해서 보내드립니다."
        )
        prune(conn, C.PRUNE_DAYS)
        conn.close()
        return

    if not new_items:
        prune(conn, C.PRUNE_DAYS)
        conn.close()
        print("[main] 신규 없음. 종료")
        return

    new_items = new_items[: C.MAX_ITEMS_PER_RUN]

    sent = 0
    for s in range(0, len(new_items), C.BATCH_SIZE):
        batch = new_items[s: s + C.BATCH_SIZE]
        results = analyze_batch(batch)

        for it, a in zip(batch, results):
            keep = (a["impact"] != "영향없음" or C.SEND_NEUTRAL) \
                   and a["confidence"] >= C.MIN_CONFIDENCE
            print(f"  {IMPACT_ICON.get(a['impact'])} [{a['impact']}] "
                  f"conf={a['confidence']} {it['title'][:45]}")
            if keep and not dry_run:
                if tg_send(build_message(it, a)):
                    sent += 1
                time.sleep(1.2)  # 텔레그램 rate limit
            elif keep and dry_run:
                print(build_message(it, a))
                sent += 1
            mark_seen(conn, it["uid"], it["title"], it["source"], a["impact"])
        time.sleep(2)

    prune(conn, C.PRUNE_DAYS)
    conn.close()
    print(f"[main] 완료 — 분석 {len(new_items)}건 / 발송 {sent}건")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--check" in args:
        check_feeds()
    elif "--reset" in args:
        DB_PATH.unlink(missing_ok=True)
        print("state.db 삭제 완료")
    else:
        run(dry_run="--dry-run" in args)
