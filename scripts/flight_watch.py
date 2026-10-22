#!/usr/bin/env python3
"""
flight_watch.py — flights.yaml 기반 왕복 항공권 가격 모니터 (kr.trip.com 스냅샷)

- flights.yaml 의 enabled 검색들을 순회하며 trip.com을 호출
- 관측치는 SQLite observations 에 저장, 실행 이력은 scans 에 기록
- 목표가 이하 시 alerts 에 저장 (24h ±2% 중복 억제)

사용:
    .venv/bin/python flight_watch.py                        # YAML의 enabled 모두 스캔 (cron 모드)
    .venv/bin/python flight_watch.py --single ICN TPE 2026-11-25 2026-12-12 [--target 600000]
                                                           # UI "지금 스캔"에서 호출
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone

from playwright.async_api import async_playwright

# ── 상수 ────────────────────────────────────────────────────────────────
# scripts/ 아래에서 실행되므로 프로젝트 루트는 한 단계 위.
# `from app import ...` 는 파일 위치와 무관하게 루트 import 경로가 필요 — import 전에 경로 선행 설정.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app import config_manager as cfg
DB_PATH = os.path.join(PROJECT_ROOT, "app", "data", "flights.db")

PAGE_URL = ("https://kr.trip.com/flights/showfarefirst?dcity={o}&acity={d}"
            "&ddate={sd}&rdate={ed}&tripType=RT&class=y&quantity=1&searchboxarg=t")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36")

FALLBACK_AIRLINES = {
    "SC": "산동항공", "MF": "샤먼항공", "MU": "중국동방항공", "CZ": "중국남방항공",
    "CA": "중국국제항공", "HU": "하이난항공", "FM": "상하이항공", "QW": "칭다오항공",
    "GY": "다채항공", "KE": "대한항공", "OZ": "아시아나항공", "TW": "티웨이항공",
    "LJ": "진에어", "7C": "제주항공", "MM": "피치", "CI": "중화항공", "BR": "에바항공",
    "IT": "타이거항공 타이완", "JX": "스타룩스",
}

# ── 최저가 갱신 알림 ─────────────────────────────────────────────────────
# 신기록 판정 기준: 기존 관측 최저가 대비 이 비율 이상 하락했을 때만 "갱신"으로 봄
# (가격 소폭 요동으로 인한 3회/일 스팸 방지 — 기존 목표가 알림의 ±2% 관례와 동일)
RECORD_DROP_PCT = 0.02
DISCORD_WEBHOOK_FILE = os.path.join(PROJECT_ROOT, "discord_webhook.txt")


def _discord_webhook() -> str | None:
    """웹후크 URL: 환경변수 DISCORD_WEBHOOK_URL 우선, 없으면 프로젝트 루트
    discord_webhook.txt 파일에서 읽음. 둘 다 없으면 None."""
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if url:
        return url
    try:
        with open(DISCORD_WEBHOOK_FILE, encoding="utf-8") as f:
            url = f.read().strip()
        return url or None
    except OSError:
        return None


def notify_discord(message: str) -> bool:
    """Discord 웹후크로 메시지 발송. 웹후크 미설정/실패 시 False (스캔 자체는 계속)."""
    url = _discord_webhook()
    if not url:
        return False
    payload = json.dumps({"content": message[:1900]}).encode()
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        # Discord(Cloudflare)가 기본 python UA(Python-urllib)를 403:1010 으로 차단함
        "User-Agent": UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception as e:
        print(f"  [discord] 발송 실패: {e}", file=sys.stderr)
        return False


# ── DB ─────────────────────────────────────────────────────────────────
def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS observations (
        id INTEGER PRIMARY KEY,
        fetched_at TEXT, out_date TEXT, return_date TEXT,
        price_krw INTEGER, airline TEXT, stops INTEGER, seg_summary TEXT,
        n_offers INTEGER, source TEXT, booking_url TEXT,
        origin TEXT, dest TEXT, target_krw INTEGER, note TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY, ts TEXT, message TEXT,
        origin TEXT, dest TEXT, out_date TEXT, return_date TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS scans (
        id INTEGER PRIMARY KEY,
        origin TEXT, dest TEXT, out_date TEXT, return_date TEXT,
        started_at TEXT, finished_at TEXT,
        status TEXT, error TEXT,
        best_price INTEGER, best_airline TEXT,
        n_offers INTEGER, n_filtered INTEGER)""")
    # 마이그레이션: 기존 scans 테이블에 n_offers/n_filtered 없으면 추가
    cols = {r[1] for r in con.execute("PRAGMA table_info(scans)")}
    if "n_offers" not in cols:
        con.execute("ALTER TABLE scans ADD COLUMN n_offers INTEGER")
    if "n_filtered" not in cols:
        con.execute("ALTER TABLE scans ADD COLUMN n_filtered INTEGER")
    return con


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ── 파서 ───────────────────────────────────────────────────────────────
def parse_sse(body):
    itins, amap = [], {}
    for m in re.finditer(r"data:\s*(\{)", body):
        s = body[m.start() + 5:].lstrip()
        try:
            obj, _ = json.JSONDecoder().raw_decode(s)
        except Exception:
            continue
        itins.extend(obj.get("itineraryList") or [])
        for a in obj.get("airlineList") or []:
            if a.get("code") and a.get("name"):
                amap[a["code"]] = a["name"]
    return itins, amap


def airline_names(codes, amap):
    parts = []
    for c in sorted(codes):
        name = amap.get(c) or FALLBACK_AIRLINES.get(c) or c
        parts.append(f"{name}({c})" if name != c else c)
    return ", ".join(parts)


def itin_summary(itin, amap):
    best = None
    for pol in itin.get("policies") or []:
        p = (pol.get("price") or {}).get("totalPrice")
        if p and (best is None or p < best[0]):
            best = (int(p), pol.get("seatCount", ""))
    if not best:
        return None
    price = best[0]
    codes, outbound_stops, segs, legs = set(), 0, [], []
    for j_no, journey in enumerate(itin.get("journeyList") or [], start=1):
        sections = journey.get("transSectionList") or []
        # stops는 가는 편(jno=1) 기준으로만 계산.
        # Trip.com 웹표시도 가는편 경유 수 기준이며, 오는편은 SSE 응답에서 누락되는 경우가 많아
        # 왕복 합산 시 부정확해짐.
        if j_no == 1:
            outbound_stops = max(0, len(sections) - 1)
        leg_flights, leg = [], {"jno": j_no}
        for k, sec in enumerate(sections):
            fi = sec.get("flightInfo") or {}
            fno = fi.get("flightNo", "")
            if fno:
                codes.add(fno[:2])
            dep_p = sec.get("departPoint") or {}
            arr_p = sec.get("arrivePoint") or {}
            if k == 0:
                leg["dep"] = sec.get("departDateTime", "") or ""
                leg["from"] = dep_p.get("airportCode", "")
            leg["arr"] = sec.get("arriveDateTime", "") or ""
            leg["to"] = arr_p.get("airportCode", "")
            leg_flights.append(fno)
            segs.append(f"{j_no}:{dep_p.get('airportCode', '')}"
                        f"({sec.get('departDateTime', '')[:16]})"
                        f"->{arr_p.get('airportCode', '')}"
                        f"({sec.get('arriveDateTime', '')[:16]}) {fno}")
        leg["flights"] = "+".join(f for f in leg_flights if f)
        legs.append(leg)
    return {"price": price,
            "airline_codes": sorted(codes),
            "airline": airline_names(codes, amap),
            "stops": outbound_stops,
            "legs": legs,
            "seg_summary": " | ".join(segs)[:500]}


# ── 단일 검색 스캔 ─────────────────────────────────────────────────────
async def _scan_async(origin: str, dest: str, out_date: str, return_date: str
                      ) -> tuple[list[dict], dict, str]:
    """trip.com 왕복 검색 1회 → (itinerary 목록, airline 코드→이름 맵, URL)"""
    url = PAGE_URL.format(o=origin.lower(), d=dest.lower(),
                          sd=out_date, ed=return_date)
    captured = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(user_agent=UA, locale="ko-KR")

        async def on_resp(resp):
            if "FlightListSearchSSE" not in resp.url:
                return
            try:
                captured.append(await resp.text())
            except Exception:
                pass

        page.on("response", on_resp)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"  [warn] goto: {e}", file=sys.stderr)
        for _ in range(6):
            await page.wait_for_timeout(10_000)
            await page.mouse.wheel(0, 2500)
            if captured and len(captured[-1]) > 100_000:
                break
        await browser.close()

    itins, seen_ids, amap = [], set(), {}
    for body in captured:
        its, am = parse_sse(body)
        amap.update(am)
        for it in its:
            uid = json.dumps(it.get("journeyList", []), sort_keys=True)[:200]
            if uid not in seen_ids:
                seen_ids.add(uid)
                itins.append(it)
    return itins, amap, url


def _pick_best(itins: list[dict], amap: dict, direct_only: bool) -> dict | None:
    """itinerary 목록 → 직항 필터 적용 후 최저가 요약 dict."""
    best = None
    candidates = 0
    for it in itins:
        s = itin_summary(it, amap)
        if not s:
            continue
        if direct_only and s["stops"] > 0:
            continue
        candidates += 1
        if best is None or s["price"] < best["price"]:
            best = s
    return best, candidates


def scan_search(origin: str, dest: str, out_date: str, return_date: str,
                target_krw: int = 500_000, note: str = "",
                direct_only: bool = True) -> dict:
    """
    단일 검색을 실행하고 DB에 기록.
    direct_only=True 이면 직항(stops==0)만 후보로 본다.

    Returns: {"status": "ok|error|no_offers",
               "error": str|None,
               "best_price": int|None,
               "best_airline": str|None,
               "n_offers": int,        # 후보로 본 전체 itinerary 수
               "n_filtered": int,      # direct_only 필터 후 남은 수
               "alert": str|None,          # 목표가 도달 알림
               "record_alert": str|None}   # 최저가 갱신 알림 (Discord 발송)
    """
    con = db()
    started = now_iso()
    scan_id_row = con.execute(
        "INSERT INTO scans (origin,dest,out_date,return_date,started_at,status) "
        "VALUES (?,?,?,?,?,?)",
        (origin.upper(), dest.upper(), out_date, return_date, started, "running"),
    )
    scan_id = scan_id_row.lastrowid
    con.commit()

    result = {"status": "error", "error": None,
              "best_price": None, "best_airline": None,
              "n_offers": 0, "n_filtered": 0, "alert": None,
              "record_alert": None}

    try:
        itins, amap, url = asyncio.run(_scan_async(origin, dest, out_date, return_date))
    except Exception as e:
        result["error"] = str(e)
        result["status"] = "error"
        finished = now_iso()
        con.execute(
            "UPDATE scans SET finished_at=?, status=?, error=? WHERE id=?",
            (finished, "error", str(e), scan_id))
        con.commit()
        con.close()
        return result

    n_total = len(itins)
    best, n_kept = _pick_best(itins, amap, direct_only)
    result["n_offers"] = n_total
    result["n_filtered"] = n_kept

    if not best:
        result["status"] = "no_offers"
        finished = now_iso()
        con.execute(
            "UPDATE scans SET finished_at=?, status=?, n_offers=?, best_price=? WHERE id=?",
            (finished, "no_offers", n_total, None, scan_id))
        con.commit()
        con.close()
        return result

    now = now_iso()
    # 신기록 판정용: 이번 관측 *이전까지*의 최저가
    prev_min = con.execute(
        "SELECT MIN(price_krw) FROM observations "
        "WHERE origin=? AND dest=? AND out_date=? AND return_date=?",
        (origin.upper(), dest.upper(), out_date, return_date)).fetchone()[0]
    con.execute(
        "INSERT INTO observations (fetched_at,out_date,return_date,price_krw,"
        "airline,stops,seg_summary,n_offers,source,booking_url,"
        "origin,dest,target_krw,note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (now, out_date, return_date, best["price"], best["airline"], best["stops"],
         best["seg_summary"], n_kept, "kr.trip.com", url,
         origin.upper(), dest.upper(), target_krw, note))
    con.commit()

    result.update({"status": "ok", "best_price": best["price"],
                   "best_airline": best["airline"], "n_offers": n_kept})

    # 최저가 갱신 (기존 기록 대비 RECORD_DROP_PCT 이상 하락) → Discord 알림
    if prev_min is not None and best["price"] < prev_min * (1 - RECORD_DROP_PCT):
        drop = (1 - best["price"] / prev_min) * 100
        msg = (f"📉 신기록: {origin}->{dest} {out_date}~{return_date} 왕복 최저가 "
               f"{best['price']:,}원 (기존 기록 {prev_min:,}원, {drop:.0f}%↓) "
               f"{best['airline']} 경유 {best['stops']}회 | {url}")
        if notify_discord(msg):
            print(f"  [discord] 신기록 알림 발송: {best['price']:,}원")
        con.execute(
            "INSERT INTO alerts (ts,message,origin,dest,out_date,return_date) "
            "VALUES (?,?,?,?,?,?)",
            (now, msg, origin.upper(), dest.upper(), out_date, return_date))
        con.commit()
        result["record_alert"] = msg

    # 알림 (목표가 이하, 24h ±2% 중복 억제)
    if best["price"] <= target_krw:
        msg = (f"ALERT: {origin}->{dest} {out_date}~{return_date} 왕복 최저 "
               f"{best['price']:,}원 (목표 {target_krw:,}원 이하) "
               f"{best['airline']} 경유 {best['stops']}회 | 링크: {url}")
        last = con.execute(
            "SELECT ts,message FROM alerts "
            "WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
            "ORDER BY id DESC LIMIT 1",
            (origin.upper(), dest.upper(), out_date, return_date)).fetchone()
        dup = False
        if last:
            m = re.search(r"([\d,]+)원", last[1])
            if m and abs(int(m.group(1).replace(",", "")) - best["price"]) / best["price"] < 0.02:
                dt = (datetime.fromisoformat(now) - datetime.fromisoformat(last[0])).total_seconds()
                dup = dt < 86400
        if not dup:
            con.execute(
                "INSERT INTO alerts (ts,message,origin,dest,out_date,return_date) "
                "VALUES (?,?,?,?,?,?)",
                (now, msg, origin.upper(), dest.upper(), out_date, return_date))
            con.commit()
            result["alert"] = msg

    finished = now_iso()
    con.execute(
        "UPDATE scans SET finished_at=?, status=?, best_price=?, best_airline=?, "
        "n_offers=?, n_filtered=? WHERE id=?",
        (finished, "ok", best["price"], best["airline"], n_total, n_kept, scan_id))
    con.commit()
    con.close()
    return result


# ── Cron 모드 ──────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--single", nargs=4, metavar=("ORIGIN", "DEST", "OUT", "RET"),
                        help="UI 호출용 단일 검색 모드")
    parser.add_argument("--target", type=int, help="--single과 함께 사용. 목표가(KRW)")
    parser.add_argument("--note", default="", help="--single과 함께 사용. 메모")
    parser.add_argument("--direct-only", dest="direct_only", action="store_true", default=None,
                        help="직항만 후보로 (--single과 함께)")
    parser.add_argument("--all-stops", dest="direct_only", action="store_false",
                        help="경유 포함 전부 (--single과 함께)")
    parser.add_argument("--quiet", action="store_true", help="사람용 출력 최소화")
    args = parser.parse_args()

    if args.single:
        origin, dest, out_date, return_date = [s.upper() if i < 2 else s for i, s in enumerate(args.single)]
        # --direct-only / --all-stops 플래그가 없으면 경유 포함(False) 이 default.
        # 직항만 강제하려면 --direct-only, 경유 포함은 --all-stops (혹은 플래그 없이 호출)
        result = scan_search(origin, dest, out_date, return_date,
                             target_krw=args.target or 500_000,
                             note=args.note,
                             direct_only=args.direct_only if args.direct_only is not None else False)
        if not args.quiet:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if result["status"] == "ok" else 1)

    # cron 모드: YAML의 모든 enabled 검색
    items = cfg.load_enabled()
    if not items:
        print("YAML에 enabled 검색이 없습니다.")
        return

    print(f"[{now_iso()}] {len(items)}개 검색 스캔 시작")
    summary = []
    for i, s in enumerate(items):
        if i > 0:
            time.sleep(random.uniform(3, 8))  # 요청 간 지터
        direct_tag = "직항" if s.direct_only else "전체"
        print(f"[{now_iso()}] -> {s.origin}->{s.dest} out={s.out_date} back={s.return_date} ({direct_tag}, 목표 {s.target_krw:,}원)")
        try:
            r = scan_search(s.origin, s.dest, s.out_date, s.return_date,
                            target_krw=s.target_krw, note=s.note,
                            direct_only=s.direct_only)
        except Exception as e:
            print(f"  [error] {e}", file=sys.stderr)
            continue
        if r["status"] == "ok":
            kept = r.get("n_offers", 0)
            print(f"  ✓ {r['best_price']:,}원 {r['best_airline']} (후보 {kept}건)")
            if r.get("record_alert"):
                print(f"  📉 {r['record_alert']}")
            if r["alert"]:
                print(f"  🚨 {r['alert']}")
        elif r["status"] == "no_offers":
            print(f"  ⚠ no_offers (전체 {r.get('n_offers', 0)}, 직항 {r.get('n_filtered', 0)})")
        else:
            print(f"  ✗ error: {r['error']}")
        summary.append((s, r))

    ok = sum(1 for _, r in summary if r["status"] == "ok")
    print(f"\n완료: {ok}/{len(summary)} 성공")


if __name__ == "__main__":
    main()