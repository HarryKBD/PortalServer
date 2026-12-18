from datetime import date
from functools import lru_cache

import pandas as pd
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.haa_engine import run_haa
from app.laa_engine import DB_PATH, run_laa
from app.vdm_engine import run_vdm

router = APIRouter(prefix="/strategy", tags=["strategy"])
templates = Jinja2Templates(directory="app/templates")

RECENT_MONTHS = 3
HISTORY_MONTHS = 24
RETURN_WINDOWS = (("1m", "1개월", 1), ("6m", "6개월", 6), ("12m", "12개월", 12))


def _parse_target(target: str) -> list[dict]:
    """'VTV 25%, GLD 25%, IEF 25%, CASH 25%' → [{symbol, label, weight}]"""
    holdings = []
    for part in target.split(","):
        part = part.strip()
        if not part:
            continue
        symbol, _, pct = part.rpartition(" ")
        try:
            weight = float(pct.rstrip("%"))
        except ValueError:
            continue
        holdings.append({
            "symbol": symbol,
            "label": "현금(DTB3)" if symbol == "CASH" else symbol,
            "weight": weight,
            "score": None,
            "score_label": None,
        })
    return holdings


@lru_cache(maxsize=4)
def _run_laa_cached(mtime_ns: int) -> dict:
    # mtime을 캐시 키에 포함해 DB가 갱신되면 자동 재계산
    return run_laa(DB_PATH)


def _laa_result() -> dict:
    return _run_laa_cached(DB_PATH.stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _run_haa_cached(mtime_ns: int) -> dict:
    return run_haa(DB_PATH)


def _haa_result() -> dict:
    return _run_haa_cached(DB_PATH.stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _run_vdm_cached(mtime_ns: int) -> dict:
    return run_vdm(DB_PATH)


def _vdm_result() -> dict:
    return _run_vdm_cached(DB_PATH.stat().st_mtime_ns)


LAA_METHODOLOGY = [
    {
        "title": "유니버스 및 기본 배분",
        "items": [
            "고정 코어: VTV(미국 대형 가치주) 25%, GLD(금) 25%, IEF(미국 7~10년 국채) 25%",
            "전술 슬롯 25%: Risk-on이면 QQQ, Risk-off이면 현금(DTB3 3개월 금리 합성) 보유",
        ],
    },
    {
        "title": "신호 계산 (매월 말 종가 기준)",
        "items": [
            "실업률(UNRATE, 전월 발표값) > 최근 12개월 평균이면 경기침체 신호로 판단",
            "SPY 월말 종가 > SPY 10개월 이동평균(SMA10)이면 상승 추세로 판단",
            "Risk-on: 경기침체 신호가 없거나 SPY > SMA10 중 하나 이상 충족",
            "둘 다 아니면(실업률 > 12개월 평균 AND SPY <= SMA10) Risk-off",
        ],
    },
    {
        "title": "매매 및 리밸런싱",
        "items": [
            "월말 신호를 계산하고 다음 거래일 시가에 체결",
            "매월 목표 비중으로 리밸런싱(가격 변동으로 생긴 비중 드리프트도 포함)",
            "거래비용: 회전율에 편도 10bp 적용",
            "가격은 배당·분할을 반영한 수정주가(adj close) 기준",
        ],
    },
    {
        "title": "수익률 및 최저 수익률 기준",
        "items": [
            "최근 1/6/12개월 수익률: 접속일이 속한 달까지 월별 수익률 복리",
            "연도별 수익률: 매년 1월 1일(전년도 마지막 종가) 대비 그해 마지막 거래일 종가",
            "최저 수익률: 그해 1월 1일 기준 누적 수익률이 가장 낮았던 시점의 수익률",
            "백테스트 기간: 2005-01부터 최신 데이터까지",
        ],
    },
]

HAA_METHODOLOGY = [
    {
        "title": "유니버스",
        "items": [
            "공격 8종: DBC, IEF, IWM, SPY, TLT, VEA, VNQ, VWO",
            "방어 2종: BIL, IEF (IEF는 공격·방어 양쪽에 사용)",
            "카나리(선행 지표): TIP",
        ],
    },
    {
        "title": "모멘텀 및 종목 선택 (매월 말 종가 기준)",
        "items": [
            "13612U 모멘텀 = (1개월 + 3개월 + 6개월 + 12개월 수익률) ÷ 4",
            "TIP 13612U <= 0 → Defensive: 방어자산 BIL/IEF 중 13612U가 높은 1종을 100% 보유",
            "TIP 13612U > 0 → Offensive: 공격 8종 중 13612U 상위 4종을 각 25% 보유",
            "상위 4종 중 13612U가 0 이하인 종목의 슬롯은 방어자산 BIL/IEF 중 13612U가 높은 종목으로 대체",
            "동점이면 종목 코드 알파벳 순으로 선택",
        ],
    },
    {
        "title": "매매 및 리밸런싱",
        "items": [
            "월말 신호를 계산하고 다음 거래일 시가에 체결",
            "매월 목표 비중으로 리밸런싱",
            "거래비용: 0bp (원본 bmoment HAA 설정과 동일)",
            "가격은 배당·분할을 반영한 수정주가(adj close) 기준",
            "공격 8종·방어 2종·TIP 모두 12개월 이력이 필요해 백테스트는 2008-08부터 시작",
        ],
    },
    {
        "title": "수익률 및 최저 수익률 기준",
        "items": [
            "최근 1/6/12개월 수익률: 접속일이 속한 달까지 월별 수익률 복리",
            "연도별 수익률: 매년 1월 1일(전년도 마지막 종가) 대비 그해 마지막 거래일 종가",
            "최저 수익률: 그해 1월 1일 기준 누적 수익률이 가장 낮았던 시점의 수익률",
        ],
    },
]


VDM_METHODOLOGY = [
    {
        "title": "유니버스",
        "items": [
            "공격 2종: EFA, SPY",
            "방어 8종: BNDX, EMB, HYG, IEF, LQD, SHY, TIP, TLT",
            "현금: BIL (2007-05 이전은 DTB3 3개월 금리 합성 수익률로 대체)",
        ],
    },
    {
        "title": "신호 계산 및 종목 선택 (매월 말 종가 기준)",
        "items": [
            "절대 모멘텀: SPY 12개월 수익률이 현금 12개월 수익률보다 높으면 상승장(Bull), 아니면 하락장(Bear)",
            "상승장: 공격 2종(SPY, EFA) 중 12개월 수익률이 높은 1종을 100% 보유",
            "하락장: 방어 8종 중 6개월 수익률 상위 3종을 각 1/3씩 보유",
            "하락장 각 슬롯의 6개월 수익률이 현금 6개월 수익률 이하이면 해당 슬롯은 현금(BIL)으로 대체",
            "동점이면 종목 코드 알파벳 순으로 선택",
        ],
    },
    {
        "title": "매매 및 리밸런싱",
        "items": [
            "월말 신호를 계산하고 다음 거래일 시가에 체결",
            "매월 목표 비중으로 리밸런싱",
            "거래비용: 0bp (원본 bmoment VDM 설정과 동일)",
            "가격은 배당·분할을 반영한 수정주가(adj close) 기준",
            "백테스트 기간: 2004-02부터 최신 데이터까지",
        ],
    },
    {
        "title": "수익률 및 최저 수익률 기준",
        "items": [
            "최근 1/6/12개월 수익률: 접속일이 속한 달까지 월별 수익률 복리",
            "연도별 수익률: 매년 1월 1일(전년도 마지막 종가) 대비 그해 마지막 거래일 종가",
            "최저 수익률: 그해 1월 1일 기준 누적 수익률이 가장 낮았던 시점의 수익률",
        ],
    },
]


def _laa_row(hold_month, row) -> dict:
    spy, sma = float(row["spy_close"]), float(row["spy_sma"])
    unrate, unrate_avg = float(row["unrate"]), float(row["unrate_avg"])
    return {
        "month": hold_month.strftime("%Y-%m"),
        "decision_month": row["decision_month"].strftime("%Y-%m"),
        "regime": "Risk-on" if bool(row["risk_on"]) else "Risk-off",
        "risk_on": bool(row["risk_on"]),
        "holdings": _parse_target(row["target"]),
        "signals": [
            {
                "label": "SPY / SMA10",
                "value": f"{spy:.2f} / {sma:.2f}",
                "arrow": "▲" if spy > sma else "▼",
                "cls": "up" if spy > sma else "down",
            },
            {
                "label": "실업률 / 12M 평균",
                "value": f"{unrate:.1f}% / {unrate_avg:.2f}%",
                "arrow": "▲" if unrate > unrate_avg else "▼",
                "cls": "down" if unrate > unrate_avg else "up",
            },
        ],
    }


def _haa_row(hold_month, row) -> dict:
    weights = row["weights"]
    scores = row.get("holding_scores", {})
    holdings = []
    for sym, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0])):
        score = scores.get(sym)
        holdings.append({
            "symbol": sym,
            "label": sym,
            "weight": float(w) * 100.0,
            "score": None if score is None else float(score),
            "score_label": "13612U",
        })

    canary = float(row["canary_score"])
    held_syms = list(weights)
    best_sym = max(
        held_syms,
        key=lambda s: (scores.get(s) if scores.get(s) is not None else -1e9, s),
    ) if held_syms else ""
    best_score = float(scores.get(best_sym) or 0.0)
    return {
        "month": hold_month.strftime("%Y-%m"),
        "decision_month": row["decision_month"].strftime("%Y-%m"),
        "regime": "Offensive" if row["regime"] == "offensive" else "Defensive",
        "risk_on": row["regime"] == "offensive",
        "holdings": holdings,
        "signals": [
            {
                "label": "TIP 13612U",
                "value": f"{canary * 100:+.2f}%",
                "arrow": "▲" if canary > 0 else "▼",
                "cls": "up" if canary > 0 else "down",
            },
            {
                "label": "선택 13612U",
                "value": f"{best_sym} {best_score * 100:+.2f}%",
                "arrow": "▲" if best_score > 0 else "▼",
                "cls": "up" if best_score > 0 else "down",
            },
        ],
    }


def _vdm_row(hold_month, row) -> dict:
    weights = row["weights"]
    scores = row.get("holding_scores", {})
    bull = row["regime"] == "bull"
    score_label = "12M" if bull else "6M"
    holdings = []
    for sym, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0])):
        score = scores.get(sym)
        holdings.append({
            "symbol": sym,
            "label": sym,
            "weight": float(w) * 100.0,
            "score": None if score is None else float(score),
            "score_label": score_label,
        })

    abs_score = float(row["abs_score"])
    cash_score = float(row["cash_score"])
    if bull:
        chosen = row["pick"]
        chosen_score = float(scores.get(chosen) or 0.0)
        second_label = "선택 12M"
    else:
        held_syms = list(weights)
        chosen = max(
            held_syms,
            key=lambda s: (scores.get(s) if scores.get(s) is not None else -1e9, s),
        ) if held_syms else "BIL"
        chosen_score = float(scores.get(chosen) or 0.0)
        second_label = "선택 6M"
    return {
        "month": hold_month.strftime("%Y-%m"),
        "decision_month": row["decision_month"].strftime("%Y-%m"),
        "regime": "Bull" if bull else "Bear",
        "risk_on": bull,
        "holdings": holdings,
        "signals": [
            {
                "label": "SPY / 현금 12M",
                "value": f"{abs_score * 100:+.2f}% / {cash_score * 100:+.2f}%",
                "arrow": "▲" if abs_score > cash_score else "▼",
                "cls": "up" if abs_score > cash_score else "down",
            },
            {
                "label": second_label,
                "value": f"{chosen} {chosen_score * 100:+.2f}%",
                "arrow": "▲" if chosen_score > 0 else "▼",
                "cls": "up" if chosen_score > 0 else "down",
            },
        ],
    }


def _min_return_in_year(series: pd.Series, year: int, today_ts) -> tuple[float, str] | None:
    values = series[(series.index.year == year) & (series.index <= today_ts)]
    if values.empty:
        return None
    prior = series[series.index < f"{year}-01-01"]
    if prior.empty:
        return None
    base = float(prior.iloc[-1])
    if base == 0:
        return None
    return float(values.min()) / base - 1.0, values.idxmin().strftime("%Y-%m-%d")


def _benchmark_year(series: pd.Series, year: int, today_ts) -> dict | None:
    values = series[(series.index.year == year) & (series.index <= today_ts)].dropna()
    if values.empty:
        return None
    prior = series[series.index < f"{year}-01-01"].dropna()
    if prior.empty:
        return None
    base = float(prior.iloc[-1])
    return {
        "return": float(values.iloc[-1]) / base - 1.0,
        "min_return": float(values.min()) / base - 1.0,
        "min_date": values.idxmin().strftime("%Y-%m-%d"),
    }


def _trailing_returns(monthly: pd.Series, cutoff: str) -> list[dict]:
    monthly_period = monthly.index.to_period("M").strftime("%Y-%m")
    available = monthly[monthly_period <= cutoff]
    out = []
    for key, label, months in RETURN_WINDOWS:
        window = available.tail(months)
        value = float((1.0 + window).prod() - 1.0) if len(window) == months else None
        out.append({"key": key, "label": label, "value": value})
    return out


def _annual_table(monthly: pd.Series, equity_daily: pd.Series,
                  benchmarks: pd.DataFrame, today: date) -> list[dict]:
    today_ts = pd.Timestamp(today)
    cutoff = today.strftime("%Y-%m")
    monthly_period = monthly.index.to_period("M").strftime("%Y-%m")
    available = monthly[monthly_period <= cutoff]
    annual_returns = (1.0 + available).groupby(available.index.year).prod() - 1.0
    years = sorted(annual_returns.index, reverse=True)[:10]

    annual = []
    for raw_year in years:
        year = int(raw_year)
        min_info = _min_return_in_year(equity_daily, year, today_ts)
        strategy_stats = {
            "return": float(annual_returns.loc[raw_year]),
            "min_return": min_info[0] if min_info else None,
            "min_date": min_info[1] if min_info else None,
        }
        annual.append({
            "year": year,
            "is_current": year == today.year,
            "strategy": strategy_stats,
            "spy": _benchmark_year(benchmarks["SPY"], year, today_ts),
            "qqq": _benchmark_year(benchmarks["QQQ"], year, today_ts),
        })
    return annual


def load_laa_data() -> dict:
    result = _laa_result()
    signals = result["signals"]
    monthly = result["monthly"]
    meta = result["meta"]
    today = date.today()

    ordered = list(signals.index)[::-1]
    rows = {dt: _laa_row(dt, signals.loc[dt]) for dt in ordered[:HISTORY_MONTHS]}
    recent = [rows[dt] for dt in ordered[:RECENT_MONTHS]]
    history = [rows[dt] for dt in ordered[:HISTORY_MONTHS]]

    return {
        "id": "laa",
        "name": "LAA",
        "full_name": "Lethargic Asset Allocation",
        "description": (
            "VTV·GLD·IEF를 각 25% 고정 보유하고, 나머지 25%를 "
            "QQQ와 현금 사이에서 전환하는 동적 자산배분 전략"
        ),
        "meta": meta,
        "stats": result["stats"],
        "recent": recent,
        "history": history,
        "history_columns": ["SPY / SMA10", "실업률 / 12M 평균"],
        "methodology": LAA_METHODOLOGY,
        "returns": _trailing_returns(monthly, today.strftime("%Y-%m")),
        "annual": _annual_table(
            monthly, result["equity_daily"], result["benchmarks"], today
        ),
        "as_of": today.strftime("%Y-%m-%d"),
        "data_through": meta.get("data_through") or meta.get("last_month", ""),
        "source_updated": meta.get("last_month", ""),
    }


def load_haa_data() -> dict:
    result = _haa_result()
    signals = result["signals"]
    monthly = result["monthly"]
    meta = result["meta"]
    today = date.today()

    ordered = list(signals.index)[::-1]
    rows = {dt: _haa_row(dt, signals.loc[dt]) for dt in ordered[:HISTORY_MONTHS]}
    recent = [rows[dt] for dt in ordered[:RECENT_MONTHS]]
    history = [rows[dt] for dt in ordered[:HISTORY_MONTHS]]

    return {
        "id": "haa",
        "name": "HAA",
        "full_name": "Keller HAA",
        "description": (
            "13612U 모멘텀으로 공격 8종 중 top4를 매월 보유하고, "
            "TIP 카나리 ≤ 0이면 방어자산(BIL/IEF)으로 전환하는 전략"
        ),
        "meta": meta,
        "stats": result["stats"],
        "recent": recent,
        "history": history,
        "history_columns": ["TIP 13612U", "선택 13612U"],
        "methodology": HAA_METHODOLOGY,
        "returns": _trailing_returns(monthly, today.strftime("%Y-%m")),
        "annual": _annual_table(
            monthly, result["equity_daily"], result["benchmarks"], today
        ),
        "as_of": today.strftime("%Y-%m-%d"),
        "data_through": meta.get("data_through") or meta.get("last_month", ""),
        "source_updated": meta.get("last_month", ""),
    }


def load_vdm_data() -> dict:
    result = _vdm_result()
    signals = result["signals"]
    monthly = result["monthly"]
    meta = result["meta"]
    today = date.today()

    ordered = list(signals.index)[::-1]
    rows = {dt: _vdm_row(dt, signals.loc[dt]) for dt in ordered[:HISTORY_MONTHS]}
    recent = [rows[dt] for dt in ordered[:RECENT_MONTHS]]
    history = [rows[dt] for dt in ordered[:HISTORY_MONTHS]]

    return {
        "id": "vdm",
        "name": "VDM",
        "full_name": "변형 듀얼 모멘텀 (VDM) ETF",
        "description": (
            "SPY 12개월 수익률 vs 현금으로 상승장에는 SPY/EFA 1종을 100% 보유하고, "
            "하락장에는 방어 8종 top3를 각 1/3씩 보유하는 전략"
        ),
        "meta": meta,
        "stats": result["stats"],
        "recent": recent,
        "history": history,
        "history_columns": ["SPY / 현금 12M", "선택 모멘텀"],
        "methodology": VDM_METHODOLOGY,
        "returns": _trailing_returns(monthly, today.strftime("%Y-%m")),
        "annual": _annual_table(
            monthly, result["equity_daily"], result["benchmarks"], today
        ),
        "as_of": today.strftime("%Y-%m-%d"),
        "data_through": meta.get("data_through") or meta.get("last_month", ""),
        "source_updated": meta.get("last_month", ""),
    }


# 전략 레지스트리 — 새 전략을 추가하려면 여기에 등록
STRATEGIES = {
    "laa": {
        "name": "LAA",
        "full_name": "Lethargic Asset Allocation",
        "description": "VTV·GLD·IEF 25% 고정 + QQQ/현금 전환",
        "loader": load_laa_data,
    },
    "haa": {
        "name": "HAA",
        "full_name": "Keller HAA",
        "description": "공격 8종 top4 · TIP 카나리 · 방어 BIL/IEF",
        "loader": load_haa_data,
    },
    "vdm": {
        "name": "VDM",
        "full_name": "변형 듀얼 모멘텀",
        "description": "SPY/EFA 1종 100% ↔ 방어 8종 top3 (현금 대체 포함)",
        "loader": load_vdm_data,
    },
}


def _card_data(strategy_id: str, entry: dict) -> dict:
    """전략 목록 카드에 필요한 최소 정보."""
    data = entry["loader"]()
    latest = data["recent"][0] if data.get("recent") else None
    months = list(reversed(data.get("recent", [])))  # 오래된 월 → 최신 월
    return {
        "id": strategy_id,
        "name": data.get("name", entry["name"]),
        "full_name": data.get("full_name", entry["full_name"]),
        "description": entry["description"],
        "latest_month": latest["month"] if latest else None,
        "regime": latest["regime"] if latest else None,
        "risk_on": latest["risk_on"] if latest else None,
        "months": months,
    }


@router.get("/", response_class=HTMLResponse)
async def strategy_list(request: Request):
    cards = []
    for sid, entry in STRATEGIES.items():
        try:
            cards.append(_card_data(sid, entry))
        except Exception as e:
            cards.append({
                "id": sid,
                "name": entry["name"],
                "full_name": entry["full_name"],
                "description": entry["description"],
                "latest_month": None,
                "regime": None,
                "risk_on": None,
                "months": [],
                "error": str(e),
            })
    return templates.TemplateResponse(
        request, "strategy/index.html", {"cards": cards}
    )


@router.get("/{strategy_id}", response_class=HTMLResponse)
async def strategy_detail(request: Request, strategy_id: str):
    entry = STRATEGIES.get(strategy_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown strategy")
    try:
        data = entry["loader"]()
        error = None
    except Exception as e:
        data = None
        error = f"전략 데이터를 불러오지 못했습니다: {e}"
    return templates.TemplateResponse(
        request, "strategy/detail.html", {"data": data, "error": error}
    )
