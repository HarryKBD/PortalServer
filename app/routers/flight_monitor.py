"""
flight_monitor router

페이지:
  GET /flight_monitor/                      — 등록된 검색 카드 목록
  GET /flight_monitor/manage                — 검색 추가/수정/삭제 UI
  GET /flight_monitor/search/<origin>/<dest>/<out>/<ret>
                                            — 단일 검색 상세 (차트 + 관측 이력)

API:
  GET    /flight_monitor/api/searches
  GET    /flight_monitor/api/searches/{origin|dest|out|ret}
  POST   /flight_monitor/api/searches
  PUT    /flight_monitor/api/searches/{origin|dest|out|ret}
  DELETE /flight_monitor/api/searches/{origin|dest|out|ret}
  PUT    /flight_monitor/api/searches/reorder     — 카드 순서 변경 (드래그&드롭)
  POST   /flight_monitor/api/searches/{origin|dest|out|ret}/scan
  POST   /flight_monitor/api/scan_all
  GET    /flight_monitor/api/yaml           — 원본 YAML (디버그)
"""
from __future__ import annotations
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from app import config_manager as cfg

router = APIRouter(prefix="/flight_monitor", tags=["flight_monitor"])
templates = Jinja2Templates(directory="app/templates")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = PROJECT_ROOT / "app" / "data" / "flights.db"
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "flight_watch.py"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ── 표기 헬퍼 ──────────────────────────────────────────────────────────
def fmt_dt(s: str) -> str:
    if not s:
        return ""
    return s[:16].replace("T", " ")


def fmt_price(n) -> str:
    return f"{n:,}원" if n else "—"


def fmt_short_seg(seg: str) -> str:
    """seg_summary → 'ICN 11/25 00:30 → TPE 11/25 02:15 (IT603)'.

    seg_summary 포맷: 'jno:DEP_AIRPORT(DEP_DATETIME)->ARR_AIRPORT(ARR_DATETIME) [FLIGHTS]'
    구간들은 '|' 로 구분. 같은 jno 안의 첫 구간만 '가는편',
    jno==1 의 마지막 구간은 '경유' (multi-leg 환승), jno==2 이후는 '오는편'.
    """
    import re as _re
    pieces = [p for p in (seg or "").split("|") if p.strip()]
    if not pieces:
        return ""
    by_jno: dict[str, list[tuple]] = {}
    order: list[str] = []
    for piece in pieces:
        m = _re.match(
            r"\s*(\d+):([A-Z]{3,4})\((\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)"
            r"->([A-Z]{3,4})\((\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)\s*(.*)$",
            piece,
        )
        if not m:
            continue
        jno, dep_ap, dep_dt, arr_ap, arr_dt, tail = m.groups()
        flight = tail.strip().split()[0] if tail.strip() else ""
        by_jno.setdefault(jno, []).append((dep_ap, dep_dt, arr_ap, arr_dt, flight))
        if jno not in order:
            order.append(jno)
    out = []
    for jno in order:
        legs = by_jno[jno]
        total = len(legs)
        for i, (dep_ap, dep_dt, arr_ap, arr_dt, flight) in enumerate(legs):
            dep_short = f"{dep_dt[5:10].replace('-', '/')} {dep_dt[11:16]}"
            arr_short = f"{arr_dt[5:10].replace('-', '/')} {arr_dt[11:16]}"
            if jno == "1":
                # outbound journey: 첫 leg는 "가는편", 나머지는 전부 "경유"
                label = "가는편" if i == 0 else "경유"
            else:
                # inbound journey (jno >= 2): 첫 leg는 "오는편", 나머지는 "경유"
                label = "오는편" if i == 0 else "경유"
            out.append(f"{label} {dep_ap} {dep_short} → {arr_ap} {arr_short}"
                       + (f" ({flight})" if flight else ""))
    # journey 가 1개(jno==1)뿐이면 오는편 정보가 누락된 것 → 사용자에게 알림
    if "2" not in by_jno and "1" in by_jno:
        out.append("(오는편 구간 정보 누락)")
    return "  ·  ".join(out)


def slug(s: cfg.Search) -> str:
    return f"{s.origin}/{s.dest}/{s.out_date}/{s.return_date}"


# ── 페이지 ─────────────────────────────────────────────────────────────
@router.get("/", response_class=HTMLResponse)
async def list_page(request: Request):
    return templates.TemplateResponse(request, "flight_monitor/index.html",
                                    {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


@router.get("/manage", response_class=HTMLResponse)
async def manage_page(request: Request):
    return templates.TemplateResponse(request, "flight_monitor/manage.html")


@router.get("/search/{origin}/{dest}/{out_date}/{return_date}", response_class=HTMLResponse)
async def detail_page(request: Request, origin: str, dest: str, out_date: str, return_date: str):
    return templates.TemplateResponse(
        request, "flight_monitor/detail.html",
        {"origin": origin.upper(), "dest": dest.upper(),
         "out_date": out_date, "return_date": return_date},
    )


# ── API — 검색 CRUD ────────────────────────────────────────────────────
class SearchIn(BaseModel):
    origin: str = Field(..., min_length=3, max_length=4)
    dest: str = Field(..., min_length=3, max_length=4)
    out_date: str
    return_date: str
    target_krw: int = 500_000
    note: str = ""
    enabled: bool = True
    direct_only: bool = True

    @field_validator("origin", "dest")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper().strip()

    @field_validator("out_date", "return_date")
    @classmethod
    def _date(cls, v: str) -> str:
        import re
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("YYYY-MM-DD 형식이어야 합니다")
        return v


class ReorderIn(BaseModel):
    keys: list[str] = Field(..., min_length=1)


def _serialize(s: cfg.Search) -> dict:
    return {**s.__dict__, "key": "|".join(s.key), "slug": slug(s)}


@router.get("/api/searches")
def api_list_searches():
    items = cfg.load()
    # 각 검색의 마지막 스캔/관측 통계를 같이 줘서 목록 페이지가 한 번에 그림
    con = get_db()
    enriched = []
    for s in items:
        row = con.execute(
            """
            SELECT MIN(fetched_at) AS first_at, MAX(fetched_at) AS last_at,
                   COUNT(*) AS n_obs, MIN(price_krw) AS min_price, MAX(price_krw) AS max_price
              FROM observations
             WHERE origin=? AND dest=? AND out_date=? AND return_date=?
            """,
            s.key,
        ).fetchone()
        last_scan = con.execute(
            "SELECT finished_at, status, best_price, best_airline "
            "FROM scans WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
            "ORDER BY id DESC LIMIT 1",
            s.key,
        ).fetchone()
        enriched.append({
            **_serialize(s),
            "stats": {
                "n_obs": row["n_obs"] or 0,
                "min_price": row["min_price"],
                "max_price": row["max_price"],
                "first_at": row["first_at"],
                "last_at": row["last_at"],
            },
            "last_scan": dict(last_scan) if last_scan else None,
        })
    con.close()
    return {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(enriched), "items": enriched}


@router.get("/api/searches/{origin}/{dest}/{out_date}/{return_date}")
def api_get_search(origin: str, dest: str, out_date: str, return_date: str):
    s = cfg.find(origin, dest, out_date, return_date)
    if not s:
        raise HTTPException(404, "search not found")
    return _serialize(s)


@router.post("/api/searches", status_code=201)
def api_create_search(body: SearchIn):
    try:
        s = cfg.add(cfg.Search(**body.model_dump()))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return _serialize(s)


@router.put("/api/searches/{origin}/{dest}/{out_date}/{return_date}")
def api_update_search(origin: str, dest: str, out_date: str, return_date: str,
                      body: SearchIn):
    # URL 키와 본문 키가 일치해야 함 (부분 갱신 아님)
    new = cfg.Search(**body.model_dump())
    if (origin.upper(), dest.upper()) != (new.origin, new.dest):
        raise HTTPException(400, "URL의 origin/dest 와 본문이 일치하지 않습니다")
    try:
        s = cfg.update(new)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return _serialize(s)


@router.delete("/api/searches/{origin}/{dest}/{out_date}/{return_date}")
def api_delete_search(origin: str, dest: str, out_date: str, return_date: str,
                      cascade: bool = True):
    """cascade=True (기본)면 observations/scans 도 함께 삭제."""
    key = (origin.upper(), dest.upper(), out_date, return_date)
    if not cfg.find(*key):
        raise HTTPException(404, "search not found")
    if cascade:
        con = get_db()
        con.execute(
            "DELETE FROM observations WHERE origin=? AND dest=? AND out_date=? AND return_date=?",
            key)
        con.execute(
            "DELETE FROM scans WHERE origin=? AND dest=? AND out_date=? AND return_date=?",
            key)
        con.execute(
            "DELETE FROM alerts WHERE origin=? AND dest=? AND out_date=? AND return_date=?",
            key)
        con.commit()
        con.close()
    cfg.delete(*key)
    return {"deleted": True, "key": list(key)}


@router.put("/api/searches/reorder")
def api_reorder_searches(body: ReorderIn):
    """카드 표시 순서를 변경. body: {"keys": ["ICN|TPE|2026-01-01|2026-01-05", ...]}"""
    keys: list[tuple[str, str, str, str]] = []
    for k in body.keys:
        parts = tuple(p.strip().upper() for p in k.split("|"))
        if len(parts) != 4:
            raise HTTPException(400, f"잘못된 key 형식: {k}")
        keys.append(parts)  # type: ignore[arg-type]
    try:
        items = cfg.reorder(keys)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"reordered": True, "count": len(items),
            "keys": ["|".join(s.key) for s in items]}


@router.post("/api/searches/{origin}/{dest}/{out_date}/{return_date}/toggle")
def api_toggle(origin: str, dest: str, out_date: str, return_date: str):
    s = cfg.toggle(origin, dest, out_date, return_date)
    if not s:
        raise HTTPException(404, "search not found")
    return _serialize(s)


# ── API — 스캔 ─────────────────────────────────────────────────────────
# 스캔은 시간이 오래 걸리므로(검색당 ~1분) BackgroundTasks + subprocess 로 분리.
# UI는 폴링으로 /api/scans/{key} 결과를 본다.
def _run_scan_subprocess(origin: str, dest: str, out_date: str, return_date: str,
                         target_krw: int, note: str, direct_only: bool = False):
    """별도 프로세스로 flight_watch.py 실행 (Playwright 헤비 I/O 분리).
    search.direct_only 를 플래그로 전달해 검색 설정이 스캔에 그대로 반영되게 함."""
    cmd = [sys.executable, str(SCRIPT_PATH), "--single",
           origin, dest, out_date, return_date,
           "--target", str(target_krw), "--note", note, "--quiet"]
    cmd.append("--direct-only" if direct_only else "--all-stops")
    try:
        subprocess.run(cmd, cwd=str(PROJECT_ROOT), timeout=600, check=False)
    except Exception as e:
        # 스캔 자체의 try/except 이중 보호 (실패는 scans.error 에 들어감)
        print(f"[scan-subprocess] {origin}->{dest} {out_date}/{return_date} crashed: {e}",
              file=sys.stderr)


@router.post("/api/searches/{origin}/{dest}/{out_date}/{return_date}/scan")
def api_scan_one(background: BackgroundTasks,
                 origin: str, dest: str, out_date: str, return_date: str):
    s = cfg.find(origin, dest, out_date, return_date)
    if not s:
        raise HTTPException(404, "search not found")
    background.add_task(_run_scan_subprocess,
                       s.origin, s.dest, s.out_date, s.return_date,
                       s.target_krw, s.note, s.direct_only)
    return {"started": True, "key": list(s.key)}


@router.post("/api/scan_all")
def api_scan_all(background: BackgroundTasks):
    items = cfg.load_enabled()
    if not items:
        return {"started": False, "count": 0, "msg": "no enabled searches"}
    for s in items:
        background.add_task(_run_scan_subprocess,
                           s.origin, s.dest, s.out_date, s.return_date,
                           s.target_krw, s.note, s.direct_only)
    return {"started": True, "count": len(items)}


# ── API — 관측 / 스캔 이력 (상세 페이지용) ─────────────────────────────
@router.get("/api/observations")
def api_observations(origin: str, dest: str, out_date: str, return_date: str,
                     since: str | None = None):
    con = get_db()
    q = ("SELECT fetched_at, price_krw, airline, stops, seg_summary, n_offers, booking_url, note "
         "FROM observations WHERE origin=? AND dest=? AND out_date=? AND return_date=?")
    params: list = [origin.upper(), dest.upper(), out_date, return_date]
    if since:
        q += " AND fetched_at >= ?"
        params.append(since)
    q += " ORDER BY fetched_at ASC"
    rows = con.execute(q, params).fetchall()
    con.close()
    return {
        "key": [origin.upper(), dest.upper(), out_date, return_date],
        "count": len(rows),
        "points": [{
            "fetched_at": r["fetched_at"],
            "label": fmt_dt(r["fetched_at"]),
            "price_krw": r["price_krw"],
            "airline": r["airline"],
            "stops": r["stops"],
            "n_offers": r["n_offers"],
            "seg_summary": r["seg_summary"],
            "seg_summary_short": fmt_short_seg(r["seg_summary"] or ""),
            "booking_url": r["booking_url"],
            "note": r["note"],
        } for r in rows],
    }


@router.get("/api/scans")
def api_scans(origin: str, dest: str, out_date: str, return_date: str, limit: int = 20):
    con = get_db()
    rows = con.execute(
        "SELECT id, started_at, finished_at, status, error, best_price, best_airline "
        "FROM scans WHERE origin=? AND dest=? AND out_date=? AND return_date=? "
        "ORDER BY id DESC LIMIT ?",
        [origin.upper(), dest.upper(), out_date, return_date, limit],
    ).fetchall()
    con.close()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/yaml", response_class=PlainTextResponse)
def api_yaml():
    p = cfg.DEFAULT_PATH
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8")