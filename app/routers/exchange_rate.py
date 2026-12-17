from fastapi import APIRouter, Request, Query
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import sqlite3
import os
import requests as req
from datetime import datetime, timedelta, date
from collections import defaultdict
from bisect import bisect_left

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


# ─────────────────────────────────────────────────────────────────────────────
# 20년 일별 캔들 + 이동평균선 (1년/2년/3년, 달력 기준) 차트
# ─────────────────────────────────────────────────────────────────────────────

_MA_WINDOWS_DAYS = {"ma1y": 365, "ma2y": 730, "ma3y": 1095}


def _to_ordinal(d_str: str) -> int:
    return date(int(d_str[:4]), int(d_str[5:7]), int(d_str[8:10])).toordinal()


def _compute_mas(bars: list) -> list:
    """각 봉에 대해 과거 1/2/3년(달력 기준) 구간 종가 평균을 계산해 붙인다."""
    n = len(bars)
    dates_ord = [_to_ordinal(b["time"]) for b in bars]
    closes = [b["close"] for b in bars]

    # prefix_sum[i] = closes[0..i-1] 의 합 (길이 n+1)
    prefix = [0.0] * (n + 1)
    for i, c in enumerate(closes):
        prefix[i + 1] = prefix[i] + c

    for i, b in enumerate(bars):
        d = dates_ord[i]
        for key, window in _MA_WINDOWS_DAYS.items():
            start_day = d - window
            # start_day 이상인 첫 인덱스
            j = bisect_left(dates_ord, start_day)
            if j > i:
                # 구간에 자기 자신도 못 들어오는 극초반 → 값 없음
                b[key] = None
            else:
                cnt = i - j + 1
                b[key] = round((prefix[i + 1] - prefix[j]) / cnt, 2)
    return bars


@router.get("/chart", response_class=HTMLResponse)
async def exchange_rate_chart(request: Request):
    return templates.TemplateResponse(request, "exchange_rate/chart.html")


def _normalize_ohlc(bars: dict) -> None:
    """OHLC 정합성 보정.

    Yahoo 일별 KRW=X 데이터는 open==close이거나 low가 종가보다 높은 등
    고저/시종이 어긋난 행이 섞여 있다(3년간 95건 확인). 그대로 두면 캔들이
    뒤집혀 그려지므로 high/low를 네 값의 최대/최소로 맞춘다.
    """
    for b in bars.values():
        prices = (b["open"], b["high"], b["low"], b["close"])
        b["high"] = max(prices)
        b["low"] = min(prices)


@router.get("/api/daily_chart")
async def exchange_rate_daily_chart(
    window: str = Query('all', pattern='^(6m|1y|3y|5y|all)$')
):
    """일별 캔들(OHLC) + MA 1년/2년/3년.

    - 과거: exchange_daily 테이블 (yfinance OHLC, fill_daily_ohlc.py로 갱신)
    - 오늘: exchange_history 장중 틱이 있으면 그걸로 실시간 봉 생성(덮어씀)
    - window: 응답 봉 수 절약. MA는 전체 히스토리로 계산 후 해당 구간만 잘라 보냄
      (모바일 초기 로딩 단축 — 3y ≈ 20KB gzip vs all ≈ 128KB)
    """
    conn = get_db()

    rows = conn.execute(
        "SELECT date, open, high, low, close FROM exchange_daily ORDER BY date ASC"
    ).fetchall()

    bars = {}
    for r in rows:
        bars[r["date"]] = {
            "time": r["date"],
            "open": r["open"],
            "high": r["high"],
            "low": r["low"],
            "close": r["close"],
        }

    # ── 오늘(및 exchange_daily 이후 날짜) 장중 틱으로 실시간 봉 생성 ──
    max_daily = rows[-1]["date"] if rows else None
    tick_rows = conn.execute(
        """
        SELECT substr(query_time,1,10) day, query_time, price
        FROM exchange_history
        WHERE (? IS NULL OR substr(query_time,1,10) > ?)
           OR substr(query_time,1,10) = ?
        ORDER BY query_time ASC
        """,
        (max_daily, max_daily, str(date.today())),
    ).fetchall()
    conn.close()

    for r in tick_rows:
        d = r["day"]
        if d not in bars:
            bars[d] = {"time": d, "open": r["price"], "high": r["price"],
                       "low": r["price"], "close": r["price"]}
        else:
            b = bars[d]
            b["high"] = max(b["high"], r["price"])
            b["low"] = min(b["low"], r["price"])
            b["close"] = r["price"]  # 마지막 틱이 종가

    result = [bars[k] for k in sorted(bars)]
    _normalize_ohlc(bars)                      # OHLC 불일치 보정 (Yahoo 데이터 퀴크)
    result = _compute_mas(result)

    # 요청한 기간 뒷부분만 잘라 응답 (MA는 이미 전체 히스토리 기준으로 계산됨)
    if window != 'all':
        rows_count = {'6m': 128, '1y': 260, '3y': 780, '5y': 1300}[window]
        result = result[-rows_count:]
    else:
        # 전체(20년)는 월봉으로 다운샘플링 — 일봉 5,187개는 화면 폭상 렌더 한계(minBarSpacing)
        # 를 넘어 fitContent가 실패/깨짐. 240봉이면 모바일~와이드까지 전부 표시 가능.
        result = _downsample_monthly(result)

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "window": window,
        "data": result,
    }


def _downsample_monthly(daily: list) -> list:
    """일봉+일별 MA를 월봉으로 집계. time은 그 달의 마지막 날, MA도 그 날 값을 사용."""
    monthly = {}
    for b in daily:
        ym = b["time"][:7]
        m = monthly.get(ym)
        if m is None:
            m = dict(b)
            monthly[ym] = m
        else:
            m["high"] = max(m["high"], b["high"], b["open"], b["close"])
            m["low"] = min(m["low"], b["low"], b["open"], b["close"])
            m["close"] = b["close"]
            m["time"] = b["time"]
        m["ma1y"] = b["ma1y"]
        m["ma2y"] = b["ma2y"]
        m["ma3y"] = b["ma3y"]
        m["gap_pct"] = b.get("gap_pct")
    return list(monthly.values())


# ─────────────────────────────────────────────────────────────────────────────
# 급등·급락 감지 (fx_spike_core.py — /Users/keybd/work/exchange)
#   가격축 bp / 시간축 10분 롤링 창 / 고정 30bp (또는 적응형 max(20, 4σ))
# ─────────────────────────────────────────────────────────────────────────────

_EXCHANGE_DIR = "/Users/keybd/work/exchange"
_DB_ABS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "stock_all.db",
)


def _run_spike_detect(**kwargs):
    """코어 모듈을 지연 import — 파일이 없어도 서버 기동 자체는 유지."""
    import sys
    if _EXCHANGE_DIR not in sys.path:
        sys.path.insert(0, _EXCHANGE_DIR)
    from fx_spike_core import detect
    return detect(db_path=_DB_ABS, **kwargs)


@router.get("/api/spikes")
def exchange_rate_spikes(
    days: int = Query(7, ge=1, le=730),
    window: int = Query(10, ge=2, le=120),
    threshold: float = Query(30.0, gt=0),
    adaptive: bool = Query(False),
    limit: int = Query(50, ge=1, le=500),
):
    """USD/KRW 장중 2분 틱에서 급등·급락 이벤트 감지 결과.

    - days: 스캔할 최근 일수 (기본 7일)
    - window: 롤링 창 분 (기본 10)
    - threshold: 고정 임계 bp (기본 30 = 0.30%)
    - adaptive: true면 max(20bp, 4 x 최근 20일 σ) 로 임계를 자동 조절
    """
    try:
        result = _run_spike_detect(
            days=days, window_min=window,
            threshold_bp=threshold, adaptive=adaptive,
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

    result["events"] = result["events"][:limit]
    return result

# ─────────────────────────────────────────────────────────────────────────────
# 3통화 갭 차트 (원/달러 · 원/100엔 · 원/위안)
#   오른쪽 축: 환율(캔들/종가 라인 + MA 1/2/3년)
#   왼쪽 축  : 3년 평균 대비 갭 % (히스토그램, 0선 기준)
# ─────────────────────────────────────────────────────────────────────────────

_FX_META = {
    "USD": {"label": "원/달러",  "unit": "원/달러",  "ticker": "KRW=X"},
    "JPY": {"label": "원/100엔", "unit": "원/100엔", "ticker": "JPYKRW=X"},
    "CNY": {"label": "원/위안",  "unit": "원/위안",  "ticker": "KRWCNY=X"},
}


def _load_series(code: str) -> dict:
    """통화별 일별 봉. USD는 exchange_daily + 당일 장중 틱 실시간 봉,
    JPY/CNY는 exchange_daily_fx 의 close 만 있으므로 OHLC를 close로 채운다."""
    conn = get_db()
    if code == "USD":
        rows = conn.execute(
            "SELECT date, open, high, low, close FROM exchange_daily ORDER BY date ASC"
        ).fetchall()
        bars = {
            r["date"]: {"time": r["date"], "open": r["open"], "high": r["high"],
                        "low": r["low"], "close": r["close"]}
            for r in rows
        }
        max_daily = rows[-1]["date"] if rows else None
        ticks = conn.execute(
            """
            SELECT substr(query_time,1,10) day, price
            FROM exchange_history
            WHERE (? IS NULL OR substr(query_time,1,10) > ?)
               OR substr(query_time,1,10) = ?
            ORDER BY query_time ASC
            """,
            (max_daily, max_daily, str(date.today())),
        ).fetchall()
        conn.close()
        for r in ticks:
            d, p = r["day"], r["price"]
            if d not in bars:
                bars[d] = {"time": d, "open": p, "high": p, "low": p, "close": p}
            else:
                b = bars[d]
                b["high"] = max(b["high"], p)
                b["low"] = min(b["low"], p)
                b["close"] = p   # 마지막 틱 = 종가
    else:
        rows = conn.execute(
            "SELECT date, close FROM exchange_daily_fx WHERE code=? AND close IS NOT NULL ORDER BY date ASC",
            (code,),
        ).fetchall()
        conn.close()
        bars = {
            r["date"]: {"time": r["date"], "open": r["close"], "high": r["close"],
                        "low": r["close"], "close": r["close"]}
            for r in rows
        }
    return bars


@router.get("/api/gap_chart")
def exchange_rate_gap_chart(
    code: str = Query("USD", pattern="^(USD|JPY|CNY)$"),
    window: str = Query("3y", pattern="^(6m|1y|3y|5y|all)$"),
):
    """3통화 공통 시계열 + 3년 평균 대비 갭 %.

    MA는 달력 기준(365/730/1095일) 전체 히스토리로 계산한 뒤 요청 window만 잘라
    응답하므로 window와 무관하게 MA/갭 값이 동일하다(기존 /api/daily_chart 검증됨).
    """
    bars = _load_series(code)
    if not bars:
        return JSONResponse(status_code=500, content={"error": f"no series for {code}"})

    series = [bars[k] for k in sorted(bars)]
    _normalize_ohlc(bars)
    series = _compute_mas(series)
    for b in series:
        ma3 = b.get("ma3y")
        b["gap_pct"] = round((b["close"] - ma3) / ma3 * 100, 3) if ma3 else None

    latest = series[-1]          # 전체 기준 현재값 (window 자르기 전에 확보)
    current = {
        "date": latest["time"],
        "close": latest["close"],
        "ma3y": latest.get("ma3y"),
        "gap_pct": latest.get("gap_pct"),
    }

    if window != "all":
        n = {"6m": 128, "1y": 260, "3y": 780, "5y": 1300}[window]
        series = series[-n:]
    else:
        series = _downsample_monthly(series)   # 일봉 5,187개는 렌더 한계 → 월봉

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "code": code,
        "label": _FX_META[code]["label"],
        "unit": _FX_META[code]["unit"],
        "ticker": _FX_META[code]["ticker"],
        "has_ohlc": code == "USD",
        "window": window,
        "source": "exchange_daily + exchange_history(장중)" if code == "USD"
                  else "exchange_daily_fx (fill_fx_multi.py)",
        "current": current,
        "data": series,
    }

