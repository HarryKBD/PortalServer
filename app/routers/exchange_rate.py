from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import sqlite3
import requests as req
from datetime import datetime, timedelta, date
from collections import defaultdict

router = APIRouter(prefix="/exchange_rate", tags=["exchange_rate"])
templates = Jinja2Templates(directory="app/templates")

DB_PATH = "app/data/stock_all.db"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def fmt_time(dt_str: str) -> str:
    """'2026-03-31 16:58:04' → '16:58'"""
    return dt_str[11:16] if dt_str else ""


def fmt_date(dt_str: str) -> str:
    """'2026-03-31 16:58:04' → '2026-03-31'"""
    return dt_str[:10] if dt_str else ""


def find_closest_16(records: list) -> dict | None:
    """Return the record whose query_time is closest to 16:00."""
    if not records:
        return None

    def diff(r):
        qt = r["query_time"]
        h = int(qt[11:13])
        m = int(qt[14:16])
        return abs(h * 60 + m - 960)  # 960 = 16 * 60

    return min(records, key=diff)


@router.get("/", response_class=HTMLResponse)
async def exchange_rate_page(request: Request):
    return templates.TemplateResponse(request, "exchange_rate/index.html")


@router.get("/api/data")
async def exchange_rate_data():
    conn = get_db()
    today = date.today()
    start_7  = today - timedelta(days=6)
    start_28 = today - timedelta(days=27)   # 4주 표시 범위
    start_60 = today - timedelta(days=59)   # 60일 표시 범위
    start_ma = today - timedelta(days=89)   # MA20 계산용 여분 포함 90일

    # ── Today's intraday data ────────────────────────────────────────────────
    today_rows = conn.execute(
        """
        SELECT query_time, price
        FROM exchange_history
        WHERE DATE(query_time) = ?
        ORDER BY query_time ASC
        """,
        (str(today),),
    ).fetchall()

    today_data = [{"time": r["query_time"], "price": r["price"]} for r in today_rows]

    today_high = today_low = today_high_time = today_low_time = None
    current_price = current_time_str = None

    if today_data:
        prices = [d["price"] for d in today_data]
        today_high = max(prices)
        today_low = min(prices)
        today_high_time = fmt_time(today_data[prices.index(today_high)]["time"])
        today_low_time = fmt_time(today_data[prices.index(today_low)]["time"])
        current_price = today_data[-1]["price"]
        current_time_str = fmt_time(today_data[-1]["time"])

    # ── 7-day stats (daily close ≈ 16:00) ───────────────────────────────────
    rows_7 = conn.execute(
        """
        SELECT DATE(query_time) as day, query_time, price
        FROM exchange_history
        WHERE DATE(query_time) BETWEEN ? AND ?
        ORDER BY query_time ASC
        """,
        (str(start_7), str(today)),
    ).fetchall()

    by_day_7: dict[str, list] = defaultdict(list)
    for r in rows_7:
        by_day_7[r["day"]].append(dict(r))

    daily_7 = [find_closest_16(recs) for recs in by_day_7.values() if recs]
    daily_7 = [d for d in daily_7 if d]  # drop None

    seven_avg = seven_high = seven_low = seven_high_date = seven_low_date = None
    if daily_7:
        prices_7 = [d["price"] for d in daily_7]
        seven_avg = round(sum(prices_7) / len(prices_7), 2)
        seven_high = max(prices_7)
        seven_low = min(prices_7)
        seven_high_date = daily_7[prices_7.index(seven_high)]["day"]
        seven_low_date = daily_7[prices_7.index(seven_low)]["day"]

    # ── Trend: 60-day fetch (MA20 needs history), display last 28 days ───────
    rows_trend = conn.execute(
        """
        SELECT DATE(query_time) as day, query_time, price
        FROM exchange_history
        WHERE DATE(query_time) BETWEEN ? AND ?
        ORDER BY query_time ASC
        """,
        (str(start_ma), str(today)),
    ).fetchall()

    by_day_trend: dict[str, list] = defaultdict(list)
    for r in rows_trend:
        by_day_trend[r["day"]].append(dict(r))

    daily_trend = sorted(
        [d for d in [find_closest_16(recs) for recs in by_day_trend.values() if recs] if d],
        key=lambda x: x["query_time"],
    )
    # Full history array (120 days); display boundaries sent separately
    trend_all = [{"date": d["day"], "price": d["price"]} for d in daily_trend]

    conn.close()

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": {
            "data": today_data,
            "high": today_high,
            "high_time": today_high_time,
            "low": today_low,
            "low_time": today_low_time,
            "current": current_price,
            "current_time": current_time_str,
            "date": str(today),
        },
        "stats": {
            "seven_day_avg": seven_avg,
            "seven_day_high": seven_high,
            "seven_day_high_date": seven_high_date,
            "seven_day_low": seven_low,
            "seven_day_low_date": seven_low_date,
            "date_range": f"{start_7} ~ {today}",
        },
        "trend_all": trend_all,
        "display_from": str(start_28),
        "display_from_60": str(start_60),
    }


_NAVER_EXCHANGE_API = (
    "https://api.stock.naver.com/marketindex/exchange"
    "?category=exchange&page=1&pageSize=100"
)
_NAVER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15"
    ),
    "Referer": "https://m.stock.naver.com/",
}


@router.get("/api/global")
def exchange_rate_global():
    """Fetch global exchange rates from Naver Finance API."""
    try:
        resp = req.get(_NAVER_EXCHANGE_API, headers=_NAVER_HEADERS, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except req.RequestException as e:
        return JSONResponse(status_code=502, content={"error": str(e)})

    items = []
    for item in data.get("normalList", []):
        ftype = (item.get("fluctuationsType") or {}).get("name", "UNCHANGED")
        items.append({
            "code": item.get("symbolCode", ""),
            "name": item.get("name", ""),
            "price": item.get("closePrice", ""),
            "change": item.get("fluctuations", ""),
            "change_ratio": item.get("fluctuationsRatio", ""),
            "direction": ftype,
        })

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "items": items,
    }
