"""
flight_monitor2 router — 유연한 일정(기간 + 출발 가능 기간) 기반 항공권 모니터

페이지:
  GET /flight_monitor2/                      — 등록된 여정 목록 및 추가 폼
  GET /flight_monitor2/journey/{journey_id}  — 여정 상세 (날짜별 가격 비교 및 모니터링)

API:
  GET    /flight_monitor2/api/journeys
  POST   /flight_monitor2/api/journeys
  DELETE /flight_monitor2/api/journeys/{journey_id}
  GET    /flight_monitor2/api/journey/{journey_id}/dates
  POST   /flight_monitor2/api/journey/{journey_id}/scan
  POST   /flight_monitor2/api/scan_single
  GET    /flight_monitor2/api/journey/{journey_id}/scan_status
"""
from __future__ import annotations
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from app import config_manager2 as cfg2
from app import airport_data

router = APIRouter(prefix="/flight_monitor2", tags=["flight_monitor2"])
templates = Jinja2Templates(directory="app/templates")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = PROJECT_ROOT / "app" / "data" / "flights.db"
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "flight_watch2.py"

WEEKDAYS_KO = ["월", "화", "수", "목", "금", "토", "일"]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS journey_scans (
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
    cols = {r[1] for r in conn.execute("PRAGMA table_info(journey_scans)")}
    for col_name in ["best_price", "best_out_date", "best_return_date", "best_airline", "best_booking_url"]:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE journey_scans ADD COLUMN {col_name} TEXT")
    conn.commit()
    return conn


def is_date_expired(out_date_str: str) -> bool:
    """출발일이 오늘 기준 이미 지났거나 1일 전(내일/당일/과거)이면 True 반환."""
    try:
        from datetime import timedelta
        out_d = datetime.strptime(out_date_str, "%Y-%m-%d").date()
        today = datetime.now().date()
        return out_d <= (today + timedelta(days=1))
    except Exception:
        return False


def _run_batch_subprocess(journey_id: str):
    """별도 프로세스로 flight_watch2.py 실행 (브라우저 I/O 분리)."""
    cmd = [sys.executable, str(SCRIPT_PATH), "--journey-id", journey_id]
    try:
        subprocess.run(cmd, cwd=str(PROJECT_ROOT), timeout=1800, check=False)
    except Exception as e:
        print(f"[scan2-batch] journey {journey_id} crashed: {e}", file=sys.stderr)


def _run_single_subprocess(origin: str, dest: str, out_date: str, return_date: str,
                           direct_only: bool = False, note: str = ""):
    cmd = [sys.executable, str(SCRIPT_PATH), "--single", origin, dest, out_date, return_date]
    if direct_only:
        cmd.append("--direct-only")
    if note:
        cmd.extend(["--note", note])
    try:
        subprocess.run(cmd, cwd=str(PROJECT_ROOT), timeout=300, check=False)
    except Exception as e:
        print(f"[scan2-single] {origin}->{dest} {out_date}/{return_date} crashed: {e}", file=sys.stderr)


# ── 페이지 라우트 ──────────────────────────────────────────────────────
@router.get("/", response_class=HTMLResponse)
async def list_page(request: Request):
    return templates.TemplateResponse(
        request,
        "flight_monitor2/index.html",
        {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "airports": airport_data.AIRPORTS,
        },
    )


@router.get("/journey/{journey_id}", response_class=HTMLResponse)
async def detail_page(request: Request, journey_id: str):
    j = cfg2.find(journey_id)
    if not j:
        raise HTTPException(status_code=404, detail="여정을 찾을 수 없습니다.")
    return templates.TemplateResponse(
        request,
        "flight_monitor2/detail.html",
        {"journey_id": journey_id, "journey": j},
    )


# ── API — 여정 관리 (CRUD) ─────────────────────────────────────────────
class JourneyIn(BaseModel):
    origin: str = Field(..., min_length=3, max_length=4)
    dest: str = Field(..., min_length=3, max_length=4)
    start_date: str
    end_date: str
    duration_days: int = Field(..., ge=1, le=60)
    direct_only: bool = True
    note: str = ""

    @field_validator("origin", "dest")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper().strip()

    @field_validator("start_date", "end_date")
    @classmethod
    def _date(cls, v: str) -> str:
        import re
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("YYYY-MM-DD 형식이어야 합니다")
        return v


class SingleScanIn(BaseModel):
    origin: str
    dest: str
    out_date: str
    return_date: str
    direct_only: bool = True
    note: str = ""


@router.get("/api/journeys")
def api_list_journeys():
    items = cfg2.load()
    con = get_db()
    enriched = []

    for j in items:
        pairs = j.generate_date_pairs()
        total_pairs = len(pairs)
        observed_count = 0
        min_price = None

        if pairs:
            # 해당 여정의 날짜 조합들에 대해 최저가 및 관측 여부 조회
            # 관측 최저가는 각 조합의 '마지막 스캔' 가격 기준(현재 최저가) —
            # 과거에 한순간 나왔던 역대 바닥가가 아니라 최신 관측값들의 최소값
            for out_d, ret_d in pairs:
                row = con.execute(
                    "SELECT price_krw FROM observations "
                    "WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
                    "ORDER BY id DESC LIMIT 1",
                    (j.origin, j.dest, out_d, ret_d),
                ).fetchone()
                if row and row["price_krw"] is not None:
                    observed_count += 1
                    if min_price is None or row["price_krw"] < min_price:
                        min_price = row["price_krw"]

        # 최근 스캔 상태 확인
        last_scan = con.execute(
            "SELECT status, started_at, finished_at, completed, total "
            "FROM journey_scans WHERE journey_id=? ORDER BY id DESC LIMIT 1",
            (j.id,),
        ).fetchone()

        is_journey_exp = is_date_expired(j.end_date)
        valid_pairs_cnt = sum(1 for (out_d, _) in pairs if not is_date_expired(out_d))
        is_journey_exp = (valid_pairs_cnt == 0)  # 유효 출발일이 하나도 없으면 만료

        enriched.append({
            "id": j.id,
            "origin": j.origin,
            "dest": j.dest,
            "start_date": j.start_date,
            "end_date": j.end_date,
            "duration_days": j.duration_days,
            "direct_only": j.direct_only,
            "note": j.note,
            "created_at": j.created_at,
            "total_pairs": total_pairs,
            "valid_pairs": valid_pairs_cnt,
            "is_expired": is_journey_exp,
            "observed_pairs": observed_count,
            "min_price": min_price,
            "last_scan": dict(last_scan) if last_scan else None,
        })

    con.close()
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(enriched),
        "items": enriched,
    }


@router.post("/api/journeys", status_code=201)
def api_create_journey(body: JourneyIn):
    if body.start_date > body.end_date:
        raise HTTPException(400, "시작일이 종료일보다 늦을 수 없습니다.")

    j = cfg2.Journey(
        id="",
        origin=body.origin,
        dest=body.dest,
        start_date=body.start_date,
        end_date=body.end_date,
        duration_days=body.duration_days,
        direct_only=body.direct_only,
        note=body.note,
    )
    saved = cfg2.add(j)
    return saved.__dict__


@router.delete("/api/journeys/{journey_id}")
def api_delete_journey(journey_id: str):
    success = cfg2.delete(journey_id)
    if not success:
        raise HTTPException(404, "여정을 찾을 수 없습니다.")
    return {"deleted": True, "id": journey_id}


# ── API — 날짜별 비교 데이터 & 스캔 ──────────────────────────────────
@router.get("/api/journey/{journey_id}/dates")
def api_journey_dates(journey_id: str):
    j = cfg2.find(journey_id)
    if not j:
        raise HTTPException(404, "여정을 찾을 수 없습니다.")

    pairs = j.generate_date_pairs()
    con = get_db()

    dates_data = []
    min_price = None
    best_pair = None

    for out_d, ret_d in pairs:
        obs_rows = con.execute(
            "SELECT price_krw, airline, stops, seg_summary, fetched_at, booking_url "
            "FROM observations WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
            "ORDER BY fetched_at DESC LIMIT 2",
            (j.origin, j.dest, out_d, ret_d),
        ).fetchall()

        out_dt = datetime.strptime(out_d, "%Y-%m-%d")
        ret_dt = datetime.strptime(ret_d, "%Y-%m-%d")

        latest = obs_rows[0] if obs_rows else None
        prev = obs_rows[1] if len(obs_rows) > 1 else None

        price_krw = latest["price_krw"] if latest else None
        prev_price_krw = prev["price_krw"] if prev else None
        diff_krw = (price_krw - prev_price_krw) if (price_krw is not None and prev_price_krw is not None) else None

        last_scan = con.execute(
            "SELECT status, error, finished_at FROM scans "
            "WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
            "ORDER BY id DESC LIMIT 1",
            (j.origin, j.dest, out_d, ret_d),
        ).fetchone()

        item = {
            "out_date": out_d,
            "return_date": ret_d,
            "out_day_name": WEEKDAYS_KO[out_dt.weekday()],
            "return_day_name": WEEKDAYS_KO[ret_dt.weekday()],
            "price_krw": price_krw,
            "prev_price_krw": prev_price_krw,
            "diff_krw": diff_krw,
            "is_expired": is_date_expired(out_d),
            "last_scan_status": last_scan["status"] if last_scan else None,
            "last_scan_error": last_scan["error"] if last_scan else None,
            "airline": latest["airline"] if latest else None,
            "stops": latest["stops"] if latest else None,
            "seg_summary": latest["seg_summary"] if latest else None,
            "fetched_at": latest["fetched_at"] if latest else None,
            "booking_url": latest["booking_url"] if latest else None,
            "is_best": False,
        }

        if price_krw is not None:
            if min_price is None or price_krw < min_price:
                min_price = price_krw
                best_pair = (out_d, ret_d)

        dates_data.append(item)

    con.close()

    if min_price is not None:
        for it in dates_data:
            if it["price_krw"] == min_price:
                it["is_best"] = True

    valid_pairs_cnt = sum(1 for it in dates_data if not it["is_expired"])
    is_exp = is_date_expired(j.end_date)

    return {
        "journey": j.__dict__,
        "total_pairs": len(pairs),
        "valid_pairs": valid_pairs_cnt,
        "is_journey_expired": is_exp,
        "best_price": min_price,
        "best_pair": best_pair,
        "items": dates_data,
    }


@router.get("/api/journey/{journey_id}/history")
def api_journey_history(journey_id: str):
    """여정의 완료된 스캔 회차 목록 및 각 스캔 회차별 최저가 트렌드 데이터 반환"""
    con = get_db()
    rows = con.execute(
        "SELECT id, started_at, finished_at, status, total, completed, "
        "       best_price, best_out_date, best_return_date, best_airline, best_booking_url "
        "FROM journey_scans "
        "WHERE journey_id=? AND status='completed' AND best_price IS NOT NULL "
        "ORDER BY id ASC",
        (journey_id,),
    ).fetchall()
    con.close()

    items = []
    for r in rows:
        d = dict(r)
        # 시간 라벨 생성 (예: 10/19 22:26)
        ft = d.get("finished_at") or d.get("started_at") or ""
        d["label"] = ft[5:16].replace("T", " ") if ft else f"스캔 #{d['id']}"
        items.append(d)

    return {"journey_id": journey_id, "count": len(items), "items": items}


@router.get("/api/journey/{journey_id}/date_history")
def api_date_history(journey_id: str, out_date: str, return_date: str):
    """특정 날짜 조합의 전체 관측 히스토리 (시각별 가격 변동)"""
    j = cfg2.find(journey_id)
    if not j:
        raise HTTPException(404, "여정을 찾을 수 없습니다.")
    con = get_db()
    rows = con.execute(
        "SELECT fetched_at, price_krw, airline, stops, seg_summary, booking_url "
        "FROM observations WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
        "ORDER BY fetched_at ASC",
        (j.origin, j.dest, out_date, return_date),
    ).fetchall()
    con.close()
    return {
        "origin": j.origin,
        "dest": j.dest,
        "out_date": out_date,
        "return_date": return_date,
        "items": [dict(r) for r in rows],
    }


@router.post("/api/journey/{journey_id}/scan")
def api_scan_journey(background: BackgroundTasks, journey_id: str):
    j = cfg2.find(journey_id)
    if not j:
        raise HTTPException(404, "여정을 찾을 수 없습니다.")
    if is_date_expired(j.end_date):
        raise HTTPException(400, "이 여정의 모든 출발일이 기한 만료(1일 전 포함)되어 스캔할 수 없습니다.")
    background.add_task(_run_batch_subprocess, journey_id)
    return {"started": True, "journey_id": journey_id}


@router.post("/api/scan_single")
def api_scan_single(background: BackgroundTasks, body: SingleScanIn):
    if is_date_expired(body.out_date):
        raise HTTPException(400, "출발일 1일 전 또는 이미 지난 날짜는 스캔할 수 없습니다.")
    background.add_task(
        _run_single_subprocess,
        body.origin.upper(),
        body.dest.upper(),
        body.out_date,
        body.return_date,
        body.direct_only,
        body.note,
    )
    return {"started": True}


@router.get("/api/journey/{journey_id}/scan_status")
def api_journey_scan_status(journey_id: str):
    con = get_db()
    row = con.execute(
        "SELECT id, started_at, finished_at, status, total, completed, current_item, error "
        "FROM journey_scans WHERE journey_id=? ORDER BY id DESC LIMIT 1",
        (journey_id,),
    ).fetchone()
    con.close()
    if not row:
        return {"status": "idle", "completed": 0, "total": 0, "current_item": ""}
    return dict(row)
