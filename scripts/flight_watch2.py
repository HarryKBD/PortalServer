#!/usr/bin/env python3
"""
flight_watch2.py — Flight Monitor 2용 배치 & 단일 크롤러 (kr.trip.com)

- 한 번 브라우저를 띄워 여정의 날짜 조합들을 순차적으로 스캔
- 요청 간 2.5~4.5초의 랜덤 지연을 두어 봇 탐지 방지 (안정성 최우선)
- 진행 상황을 SQLite `journey_scans` 테이블에 기록하여 웹 UI에서 실시간 확인 가능
- 관측 결과는 기존 `observations` 및 `scans` 테이블에 저장

사용:
    .venv/bin/python scripts/flight_watch2.py --journey-id <JOURNEY_ID>
    .venv/bin/python scripts/flight_watch2.py --single ICN KWE 2027-02-01 2027-02-06 [--direct-only]
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
import random
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# scripts/ 아래에서 실행되므로 프로젝트 루트 선행 설정
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests
import pathlib
from playwright.async_api import async_playwright

# Load Discord webhook URL (if present)
WEBHOOK_URL = None
try:
    webhook_path = pathlib.Path(__file__).resolve().parents[1] / "discord_webhook.txt"
    if webhook_path.is_file():
        WEBHOOK_URL = webhook_path.read_text().strip()
except Exception:
    WEBHOOK_URL = None

# 주요 공항코드 → 도시명 (한글). 없는 코드는 코드 그대로 표시.
AIRPORT_CITY = {
    "ICN": "인천", "GMP": "김포", "PUS": "부산", "CJU": "제주",
    "YNT": "연태", "KWE": "구이양", "HRB": "할빈", "TAO": "청도",
    "DLC": "대련", "SHE": "선양", "PEK": "베이징", "PKX": "베이징(대흥)",
    "PVG": "상하이(푸동)", "SHA": "상하이(훙차오)", "CAN": "광저우",
    "SZX": "선전", "CTU": "청두", "TFU": "청두", "XIY": "시안",
    "CGO": "정저우", "WUH": "우한", "CSX": "창사", "NKG": "난징",
    "HGH": "항저우", "NGB": "닝보", "XMN": "샤먼", "FOC": "푸저우",
    "KWL": "계림", "KMG": "쿤밍", "LJG": "리장", "SYX": "산야",
    "HAK": "하이커우", "CKG": "충칭", "URC": "우루무치",
    "NRT": "도쿄(나리타)", "HND": "도쿄(하네다)", "KIX": "오사카",
    "CTS": "삿포로", "FUK": "후쿠오카", "OKA": "오키나와",
    "HAN": "하노이", "SGN": "호치민", "DAD": "다낭", "CXR": "나트랑",
    "BKK": "방콕", "HKT": "푸껫", "HKG": "홍콩", "MFM": "마카오",
    "TPE": "타이베이", "MNL": "마닐라", "CEB": "세부",
    "SIN": "싱가포르", "KUL": "쿠알라룸푸르", "VVO": "블라디보스토크",
}


def _city(code: str) -> str:
    return AIRPORT_CITY.get(code.upper(), code)


def _date_range_short(out_date: str, return_date: str) -> str:
    """YYYY-MM-DD 두 개를 '12/01~12/07' 처럼 짧게. 연도가 다르면 연도 포함."""
    try:
        if len(out_date) == 10 and len(return_date) == 10:
            o_s = out_date[5:].replace("-", "/")
            r_s = return_date[5:].replace("-", "/")
            if out_date[:4] == return_date[:4]:
                return f"{o_s}~{r_s}"
            return f"{out_date[:4]}/{o_s}~{r_s}"
    except Exception:
        pass
    return f"{out_date}~{return_date}"


def build_discord_message(origin: str, dest: str, price: int, out_date: str,
                          return_date: str, airline: str | None,
                          booking_url: str | None):
    """Discord 메시지 본문(embed)을 만든다. 전송은 하지 않음 — 테스트 가능."""
    route = f"{_city(origin)}({origin}) → {_city(dest)}({dest})"
    embed = {
        "title": f"{route} 새로운 최저가 {price:,}원",
        "description": f"🗓 {_date_range_short(out_date, return_date)} · ✈ {airline or '?'}"
                       f"\n제목 클릭 → 예약 페이지",
        "color": 0x2563eb,
    }
    if booking_url:
        embed["url"] = booking_url
    return embed


def send_discord_notification(origin: str, dest: str, price: int, out_date: str,
                              return_date: str, airline: str | None,
                              booking_url: str | None):
    """Send a Discord webhook message about a new best price."""
    if not WEBHOOK_URL:
        return
    embed = build_discord_message(origin, dest, price, out_date, return_date, airline, booking_url)
    payload = {"embeds": [embed]}
    try:
        requests.post(WEBHOOK_URL, json=payload, timeout=5)
    except Exception:
        pass


from app import config_manager2 as cfg2
from scripts.flight_watch import (
    FALLBACK_AIRLINES,
    PAGE_URL,
    UA,
    _pick_best,
    db,
    now_iso,
    parse_sse,
)

DB_PATH = PROJECT_ROOT / "app" / "data" / "flights.db"


def init_db(con: sqlite3.Connection):
    """journey_scans 테이블 초기화 및 컬럼 마이그레이션"""
    con.execute("""CREATE TABLE IF NOT EXISTS journey_scans (
        id INTEGER PRIMARY KEY,
        journey_id TEXT,
        started_at TEXT,
        finished_at TEXT,
        status TEXT,
        total INTEGER,
        completed INTEGER,
        current_item TEXT,
        error TEXT,
        best_price INTEGER,
        best_out_date TEXT,
        best_return_date TEXT,
        best_airline TEXT,
        best_booking_url TEXT
    )""")
    cols = {r[1] for r in con.execute("PRAGMA table_info(journey_scans)")}
    for col_name in ["best_price", "best_out_date", "best_return_date", "best_airline", "best_booking_url"]:
        if col_name not in cols:
            con.execute(f"ALTER TABLE journey_scans ADD COLUMN {col_name} TEXT")
    con.commit()


async def scan_single_date(browser, origin: str, dest: str, out_date: str, return_date: str,
                           direct_only: bool, note: str, con: sqlite3.Connection) -> dict:
    """단일 날짜 조합을 브라우저 페이지를 열어 스캔 후 DB에 기록."""
    url = PAGE_URL.format(o=origin.lower(), d=dest.lower(), sd=out_date, ed=return_date)
    captured = []
    started_at = now_iso()

    scan_id_row = con.execute(
        "INSERT INTO scans (origin,dest,out_date,return_date,started_at,status) "
        "VALUES (?,?,?,?,?,?)",
        (origin.upper(), dest.upper(), out_date, return_date, started_at, "running"),
    )
    scan_id = scan_id_row.lastrowid
    con.commit()

    page = None
    goto_err = None
    is_blocked = False

    try:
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
            goto_err = str(e)
            print(f"  [warn] goto ({out_date}~{return_date}): {e}", file=sys.stderr)

        # 응답 수신 대기 (2초 간격 체크, 100KB 초과 시 조기 종료)
        for _ in range(15):
            await page.wait_for_timeout(2_000)
            try:
                await page.mouse.wheel(0, 2000)
            except Exception:
                pass
            if captured and len(captured[-1]) > 100_000:
                break

        # 차단 / 캡차 감지 검사 (SSE 응답이 없을 때 페이지 내용 확인)
        if not captured:
            try:
                content = await page.content()
                title = await page.title()
                check_str = (title + " " + content).lower()
                if any(k in check_str for k in ["access denied", "security verification", "보안 확인", "로봇", "captcha", "cf-browser-verification", "403 forbidden"]):
                    is_blocked = True
            except Exception:
                pass

    except Exception as e:
        goto_err = str(e)
    finally:
        if page:
            try:
                await page.close()
            except Exception:
                pass

    itins, seen_ids, amap = [], set(), {}
    for body in captured:
        its, am = parse_sse(body)
        amap.update(am)
        for it in its:
            uid = json.dumps(it.get("journeyList", []), sort_keys=True)[:200]
            if uid not in seen_ids:
                seen_ids.add(uid)
                itins.append(it)

    n_total = len(itins)
    best, n_kept = _pick_best(itins, amap, direct_only)
    finished_at = now_iso()

    # 1. 봇 차단 / 캡차 감지 시
    if is_blocked:
        err_msg = "Trip.com 봇 탐지/보안 확인(Captcha) 차단 감지"
        con.execute(
            "UPDATE scans SET finished_at=?, status='blocked', error=?, n_offers=0 WHERE id=?",
            (finished_at, err_msg, scan_id),
        )
        con.commit()
        return {"status": "blocked", "error": err_msg, "best_price": None, "best_airline": None}

    # 2. 네트워크 / 페이지 로딩 에러 시
    if goto_err and not captured:
        con.execute(
            "UPDATE scans SET finished_at=?, status='error', error=?, n_offers=0 WHERE id=?",
            (finished_at, goto_err, scan_id),
        )
        con.commit()
        return {"status": "error", "error": goto_err, "best_price": None, "best_airline": None}

    # 3. 정상 접속했으나 운임이 없는 경우
    if not best:
        con.execute(
            "UPDATE scans SET finished_at=?, status=?, n_offers=?, best_price=? WHERE id=?",
            (finished_at, "no_offers", n_total, None, scan_id),
        )
        con.commit()
        return {"status": "no_offers", "best_price": None, "best_airline": None}

    # 4. 성공
    con.execute(
        "INSERT INTO observations (fetched_at,out_date,return_date,price_krw,"
        "airline,stops,seg_summary,n_offers,source,booking_url,"
        "origin,dest,target_krw,note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (finished_at, out_date, return_date, best["price"], best["airline"], best["stops"],
         best["seg_summary"], n_kept, "kr.trip.com", url,
         origin.upper(), dest.upper(), 0, note),
    )
    con.execute(
        "UPDATE scans SET finished_at=?, status=?, best_price=?, best_airline=?, n_offers=?, n_filtered=? WHERE id=?",
        (finished_at, "ok", best["price"], best["airline"], n_total, n_kept, scan_id),
    )
    con.commit()
    return {"status": "ok", "best_price": best["price"], "best_airline": best["airline"], "booking_url": url}


def is_date_expired(out_date_str: str) -> bool:
    """출발일이 오늘 기준 이미 지났거나 1일 전(내일/당일/과거)이면 True 반환."""
    try:
        from datetime import timedelta
        out_d = datetime.strptime(out_date_str, "%Y-%m-%d").date()
        today = datetime.now().date()
        # 오늘이 10/19라면: 10/18(과거), 10/19(당일), 10/20(1일전/내일)까지 만료 처리
        return out_d <= (today + timedelta(days=1))
    except Exception:
        return False


async def run_journey_batch(journey_id: str):
    """여정 ID에 해당하는 모든 날짜 조합을 브라우저 1개로 순차 스캔."""
    j = cfg2.find(journey_id)
    if not j:
        print(f"[error] journey not found: {journey_id}", file=sys.stderr)
        return

    pairs = j.generate_date_pairs()
    if not pairs:
        print(f"[error] no date pairs for journey: {journey_id}", file=sys.stderr)
        return

    con = db()
    init_db(con)

    started_at = now_iso()

    # 출발일 1일 전 / 당일 / 경과 날짜 필터링
    valid_pairs = []
    for out_date, return_date in pairs:
        if is_date_expired(out_date):
            print(f"  [스킵] {out_date} ~ {return_date} : 출발 1일 전 또는 이미 지난 날짜 (기한 만료)")
            continue
        valid_pairs.append((out_date, return_date))

    row = con.execute(
        "INSERT INTO journey_scans (journey_id, started_at, status, total, completed, current_item) "
        "VALUES (?, ?, 'running', ?, 0, '브라우저 기동 중...')",
        (journey_id, started_at, len(valid_pairs)),
    )
    j_scan_id = row.lastrowid
    con.commit()

    if not valid_pairs:
        print(f"[{started_at}] 여정 {journey_id}: 모든 출발일이 기한 만료되었습니다. 스캔을 건너뜁니다.")
        con.execute(
            "UPDATE journey_scans SET finished_at=?, status='completed', completed=0, current_item='모든 출발일 기한 만료 (스캔 스킵)' WHERE id=?",
            (now_iso(), j_scan_id),
        )
        con.commit()
        con.close()
        return

    print(f"[{started_at}] 여정 {journey_id} 스캔 시작 (유효 조합 {len(valid_pairs)}개 / 전체 {len(pairs)}개)")

    best_overall = {
        "price": None,
        "out_date": None,
        "return_date": None,
        "airline": None,
        "booking_url": None,
    }

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)

            for idx, (out_date, return_date) in enumerate(valid_pairs):
                item_label = f"{out_date} ~ {return_date}"
                con.execute(
                    "UPDATE journey_scans SET completed=?, current_item=? WHERE id=?",
                    (idx, item_label, j_scan_id),
                )
                con.commit()
                print(f"  [{idx + 1}/{len(valid_pairs)}] 스캔 진행: {item_label} (직항: {j.direct_only})")

                res = await scan_single_date(
                    browser, j.origin, j.dest, out_date, return_date,
                    j.direct_only, j.note, con
                )
                price = res.get("best_price")
                print(f"    -> 결과: {res.get('status')}, 최저가: {price}")

                if res.get("status") == "ok" and price is not None:
                    if best_overall["price"] is None or price < best_overall["price"]:
                        # New overall best price found – notify Discord
                        best_overall["price"] = price
                        best_overall["out_date"] = out_date
                        best_overall["return_date"] = return_date
                        best_overall["airline"] = res.get("best_airline")
                        best_overall["booking_url"] = res.get("booking_url")
                        # Send notification
                        send_discord_notification(j.origin, j.dest, price, out_date, return_date, res.get("best_airline"), res.get("booking_url"))


                # 다음 스캔 전 안전 딜레이 (차단 방지)
                if idx < len(valid_pairs) - 1:
                    delay = round(random.uniform(2.5, 4.5), 2)
                    con.execute(
                        "UPDATE journey_scans SET current_item=? WHERE id=?",
                        (f"{item_label} 완료 (대기 {delay}초)", j_scan_id),
                    )
                    con.commit()
                    await asyncio.sleep(delay)

            await browser.close()

        finished_at = now_iso()
        con.execute(
            "UPDATE journey_scans SET finished_at=?, status='completed', completed=?, current_item='스캔 완료', "
            "best_price=?, best_out_date=?, best_return_date=?, best_airline=?, best_booking_url=? WHERE id=?",
            (finished_at, len(valid_pairs), best_overall["price"], best_overall["out_date"],
             best_overall["return_date"], best_overall["airline"], best_overall["booking_url"], j_scan_id),
        )
        con.commit()
        print(f"[{finished_at}] 여정 {journey_id} 모든 스캔 완료. (이번 스캔 최저가: {best_overall['price']:,}원)")

    except Exception as e:
        finished_at = now_iso()
        con.execute(
            "UPDATE journey_scans SET finished_at=?, status='error', error=?, current_item='에러 발생' WHERE id=?",
            (finished_at, str(e), j_scan_id),
        )
        con.commit()
        print(f"[error] 여정 스캔 중단: {e}", file=sys.stderr)
    finally:
        con.close()


async def run_single_date(origin: str, dest: str, out_date: str, return_date: str,
                          direct_only: bool = True, note: str = ""):
    if is_date_expired(out_date):
        print(f"  [스킵] {out_date} : 출발일 1일 전 또는 이미 지난 날짜이므로 스캔할 수 없습니다.")
        return
    con = db()
    init_db(con)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        res = await scan_single_date(browser, origin, dest, out_date, return_date, direct_only, note, con)
        await browser.close()
    con.close()
    print(f"단일 스캔 완료: {res}")


async def run_all_journeys():
    """flights2.yaml 에 등록되어 현재 유지 중인 모든 여정을 순차적으로 스캔."""
    journeys = cfg2.load()
    if not journeys:
        print(f"[{now_iso()}] [flight_watch2] 등록된 여정이 없습니다.")
        return

    print(f"[{now_iso()}] 총 {len(journeys)}개 활성 여정 일괄 스캔 시작")
    for i, j in enumerate(journeys):
        print(f"\n==================================================")
        print(f"[{i+1}/{len(journeys)}] 여정 스캔 시작: {j.origin}->{j.dest} ({j.duration_days}일, {j.start_date}~{j.end_date})")
        print(f"==================================================")
        await run_journey_batch(j.id)
        if i < len(journeys) - 1:
            print("여정 간 5초 대기...")
            await asyncio.sleep(5)
    print(f"\n[{now_iso()}] 등록된 모든 여정 스캔 완료.")


def main():
    parser = argparse.ArgumentParser(description="Flight Monitor 2 크롤러")
    parser.add_argument("--journey-id", help="스캔할 여정 ID")
    parser.add_argument("--all", action="store_true", help="등록된 모든 여정 일괄 스캔")
    parser.add_argument("--single", nargs=4, metavar=("ORIGIN", "DEST", "OUT_DATE", "RETURN_DATE"),
                        help="단일 날짜 조합 스캔")
    parser.add_argument("--direct-only", action="store_true", default=False, help="직항만")
    parser.add_argument("--note", default="", help="메모")

    args = parser.parse_args()

    if args.journey_id:
        asyncio.run(run_journey_batch(args.journey_id))
    elif args.single:
        o, d, sd, ed = args.single
        asyncio.run(run_single_date(o, d, sd, ed, direct_only=args.direct_only, note=args.note))
    else:
        # --all 옵션이거나 인자 없이 호출 시 등록된 모든 여정 순차 스캔 (cron용)
        asyncio.run(run_all_journeys())


if __name__ == "__main__":
    main()
