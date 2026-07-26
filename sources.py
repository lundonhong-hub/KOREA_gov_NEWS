# -*- coding: utf-8 -*-
"""
소스 어댑터 — 모든 소스는 아래 공통 형태의 dict를 반환합니다.

    {
      "layer":  "선행" | "확정",
      "source": "표시할 출처명",
      "title":  "제목",
      "body":   "본문/요약",
      "link":   "원문 URL",
      "extra":  "추가 메타(예고기간, 진행단계 등)",
    }

법제처 API는 실측 검증을 못한 상태라 XML 필드명을 '후보 목록'으로 방어적으로
매핑합니다. 필드명이 다르면 `python main.py --raw` 로 실제 응답을 덤프해서
아래 CANDIDATES에 이름만 추가하면 됩니다.
"""
import os
import re
import html
import time
import xml.etree.ElementTree as ET

import requests
import feedparser

import config as C

UA = {"User-Agent": "Mozilla/5.0 (compatible; KRPolicyMonitor/2.0)"}
TAG_RE = re.compile(r"<[^>]+>")


def clean(text):
    t = TAG_RE.sub(" ", text or "")
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def has_keyword(text):
    return [k for k in C.WATCH_KEYWORDS if k in text]


# ════════════════════════════════════════════════════════════
# Layer 2 : korea.kr RSS
# ════════════════════════════════════════════════════════════
def _fetch_rss(name, url, priority):
    try:
        r = requests.get(url, headers=UA, timeout=20)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
        out = []
        for e in parsed.entries:
            link = e.get("link", "")
            if not link:
                continue
            out.append({
                "layer": "확정",
                "source": name,
                "title": clean(e.get("title", "")),
                "body": clean(e.get("summary", e.get("description", "")))[:1200],
                "link": link,
                "extra": "",
                "_priority": priority,
            })
        print(f"  [RSS] {name:20s} {len(out):3d}건")
        return out
    except Exception as e:
        print(f"  [RSS] {name:20s} SKIP ({type(e).__name__}: {e})")
        return []


def collect_rss():
    items = []
    for name, url in C.PRIORITY_FEEDS.items():
        items += _fetch_rss(name, url, True)
        time.sleep(0.25)
    for name, url in C.BROAD_FEEDS.items():
        items += _fetch_rss(name, url, False)
        time.sleep(0.25)

    kept = []
    for it in items:
        kws = has_keyword(f"{it['title']} {it['body']}")
        if it.pop("_priority") or kws:
            it["keywords"] = kws
            kept.append(it)
    return kept


# ════════════════════════════════════════════════════════════
# Layer 1 : 법제처 (입법예고 / 입법현황)
# ════════════════════════════════════════════════════════════
# XML 필드명 후보. 실제 응답에 맞는 이름이 하나라도 있으면 매핑됩니다.
CANDIDATES = {
    "title": ["입법예고명", "법령명", "법령명한글", "안건명", "의안명",
              "lsNm", "lsNmKo", "제목", "title"],
    "org":   ["소관부처명", "부처명", "소관부처", "cptOfiOrgNm",
              "기관명", "org", "부처"],
    "link":  ["입법예고상세링크", "상세링크", "링크", "detailLink",
              "법령상세링크", "url", "link"],
    "body":  ["제안이유", "주요내용", "제안이유및주요내용", "내용",
              "입법예고내용", "요약", "content", "body"],
    "period": ["입법예고기간", "예고기간", "의견제출기간", "종료일",
               "예고종료일", "endDt"],
    "stage": ["진행단계", "처리상태", "단계", "심사단계",
              "lbPrcStsNm", "상태"],
    "kind":  ["법령종류", "법령구분", "lsKndNm", "lsClsNm", "구분"],
}


def _pick(row, key):
    """CANDIDATES 후보 중 값이 있는 첫 필드를 반환"""
    for name in CANDIDATES.get(key, []):
        v = row.get(name)
        if v:
            return clean(v)
    return ""


def _xml_rows(content):
    """
    XML 구조를 모르는 상태에서 '반복되는 레코드 엘리먼트'를 자동 탐지.
    가장 많이 반복되면서 자식을 가진 태그를 레코드로 간주합니다.
    """
    root = ET.fromstring(content)
    best = []
    for parent in root.iter():
        counts = {}
        for ch in list(parent):
            counts[ch.tag] = counts.get(ch.tag, 0) + 1
        for tag, cnt in counts.items():
            if cnt <= len(best):
                continue
            cand = [e for e in parent if e.tag == tag and len(list(e)) > 0]
            if len(cand) == cnt:
                best = cand
    return [{ch.tag: (ch.text or "") for ch in row} for row in best]


def _fetch_lawmaking(label, url, extra_params, layer_note):
    oc = os.getenv("LAWMAKING_OC", "test").strip() or "test"
    params = {"OC": oc}
    params.update(extra_params)
    try:
        r = requests.get(url, params=params, headers=UA, timeout=25)
        r.raise_for_status()
        rows = _xml_rows(r.content)
        out = []
        for row in rows:
            title = _pick(row, "title")
            if not title:
                # 제목 필드를 못 찾으면 가장 긴 텍스트를 제목으로 사용
                vals = [clean(v) for v in row.values() if v and len(clean(v)) > 4]
                title = max(vals, key=len)[:200] if vals else ""
            if not title:
                continue

            body = _pick(row, "body")
            period = _pick(row, "period")
            stage = _pick(row, "stage")
            kind = _pick(row, "kind")
            org = _pick(row, "org")
            link = _pick(row, "link")
            if link and not link.startswith("http"):
                link = "https://www.lawmaking.go.kr" + link

            meta = " / ".join(x for x in [kind, stage, period] if x)
            out.append({
                "layer": "선행",
                "source": f"{label}{(' · ' + org) if org else ''}",
                "title": title,
                "body": (body or f"{layer_note} {meta}")[:1200],
                "link": link or "https://opinion.lawmaking.go.kr/",
                "extra": meta,
            })
        print(f"  [법제처] {label:14s} {len(out):3d}건 (OC={oc})")
        return out
    except Exception as e:
        print(f"  [법제처] {label:14s} SKIP ({type(e).__name__}: {e})")
        return []


def collect_lawmaking():
    if not C.LAWMAKING_ENABLED:
        return []
    items = []
    items += _fetch_lawmaking("입법예고", C.LAWMAKING_NOTICE_URL,
                              C.LAWMAKING_NOTICE_PARAMS,
                              "입법예고 진행중.")
    time.sleep(0.4)
    items += _fetch_lawmaking("입법현황", C.LAWMAKING_STATUS_URL,
                              C.LAWMAKING_STATUS_PARAMS,
                              "정부입법 진행중.")

    # 법제처는 전 부처 건이 다 들어오므로 키워드로 좁힘
    kept = []
    for it in items:
        kws = has_keyword(f"{it['title']} {it['body']}")
        if kws:
            it["keywords"] = kws
            kept.append(it)
    print(f"  [법제처] 키워드 통과 {len(kept)}건 / 전체 {len(items)}건")
    return kept


# ════════════════════════════════════════════════════════════
# 진단
# ════════════════════════════════════════════════════════════
def check_all():
    print("=== RSS 피드 점검 ===")
    for group, feeds in (("PRIORITY", C.PRIORITY_FEEDS), ("BROAD", C.BROAD_FEEDS)):
        for name, url in feeds.items():
            try:
                r = requests.get(url, headers=UA, timeout=15)
                n = len(feedparser.parse(r.content).entries)
                mark = "OK  " if (r.status_code == 200 and n > 0) else "WARN"
                print(f"[{mark}] {group:8s} {name:20s} HTTP {r.status_code} / {n}건")
            except Exception as e:
                print(f"[FAIL] {group:8s} {name:20s} {type(e).__name__}: {e}")

    print("\n=== 법제처 API 점검 ===")
    oc = os.getenv("LAWMAKING_OC", "test").strip() or "test"
    for label, url, prm in (
        ("입법예고", C.LAWMAKING_NOTICE_URL, C.LAWMAKING_NOTICE_PARAMS),
        ("입법현황", C.LAWMAKING_STATUS_URL, C.LAWMAKING_STATUS_PARAMS),
    ):
        p = {"OC": oc}; p.update(prm)
        try:
            r = requests.get(url, params=p, headers=UA, timeout=25)
            rows = _xml_rows(r.content) if r.status_code == 200 else []
            print(f"[{'OK  ' if rows else 'WARN'}] {label} HTTP {r.status_code} / {len(rows)}행")
            if rows:
                mapped = {k: _pick(rows[0], k) for k in CANDIDATES}
                miss = [k for k, v in mapped.items() if not v]
                print(f"       매핑성공: {[k for k,v in mapped.items() if v]}")
                if miss:
                    print(f"       매핑실패: {miss}  ← --raw 로 실제 필드명 확인 필요")
        except Exception as e:
            print(f"[FAIL] {label} {type(e).__name__}: {e}")


def dump_raw():
    """법제처 응답의 실제 XML 필드명을 확인 — 매핑 수정용"""
    oc = os.getenv("LAWMAKING_OC", "test").strip() or "test"
    for label, url, prm in (
        ("입법예고", C.LAWMAKING_NOTICE_URL, C.LAWMAKING_NOTICE_PARAMS),
        ("입법현황", C.LAWMAKING_STATUS_URL, C.LAWMAKING_STATUS_PARAMS),
    ):
        p = {"OC": oc}; p.update(prm)
        print(f"\n{'='*60}\n{label}  {url}\n{'='*60}")
        try:
            r = requests.get(url, params=p, headers=UA, timeout=25)
            print(f"HTTP {r.status_code}")
            rows = _xml_rows(r.content)
            if not rows:
                print(r.text[:2500])
                continue
            print(f"레코드 {len(rows)}건. 첫 건의 실제 필드명 →")
            for k, v in rows[0].items():
                print(f"   {k:28s} = {clean(v)[:70]}")
        except Exception as e:
            print(f"FAIL {type(e).__name__}: {e}")


def collect_all():
    print("[수집 시작]")
    items = collect_lawmaking() + collect_rss()
    print(f"[수집 완료] 분석 후보 {len(items)}건")
    return items
