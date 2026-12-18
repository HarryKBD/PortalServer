"""Keller HAA (13612U, TIP canary) engine — Portal 로컬 DB 기반.

데이터 소스: app/data/strategy.db
규칙:
- 매월 말 13612U 모멘텀(1/3/6/12개월 수익률 평균)으로 판단
- TIP 13612U <= 0 → 방어자산(BIL/IEF) 중 13612U가 높은 1종 100%
- TIP 13612U > 0 → 공격 8종 top4 각 25%, 점수가 음수인 슬롯은 방어자산 최고 1종으로 대체
- 월말 신호 → 다음 거래일 시가 체결, 매월 리밸런싱
"""
from __future__ import annotations

import sqlite3
from math import sqrt
from pathlib import Path
from typing import Any

import pandas as pd
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "app" / "data" / "strategy.db"

OFFENSIVE = ("DBC", "IEF", "IWM", "SPY", "TLT", "VEA", "VNQ", "VWO")
DEFENSIVE = ("BIL", "IEF")
CANARY = "TIP"
CASH_SYMBOL = "BIL"
TOP_N = 4
COST_BPS = 0.0
EXECUTION_LAG = 1
SYMBOLS = list(dict.fromkeys([*OFFENSIVE, *DEFENSIVE, CANARY, CASH_SYMBOL]))


def _load_prices(conn: sqlite3.Connection):
    placeholders = ",".join("?" for _ in SYMBOLS)
    rows = conn.execute(
        f"""
        SELECT a.symbol, p.trade_date, p.open, p.close, p.adj_close
        FROM daily_prices p
        JOIN assets a ON a.id = p.asset_id
        WHERE a.symbol IN ({placeholders})
        ORDER BY p.trade_date
        """,
        SYMBOLS,
    ).fetchall()
    if not rows:
        raise ValueError("No daily price data found in strategy.db")

    frame = pd.DataFrame(
        rows, columns=["symbol", "date", "open", "close", "adj_close"]
    )
    frame["date"] = pd.to_datetime(frame["date"])
    for col in ["open", "close", "adj_close"]:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")

    open_panel = frame.pivot(index="date", columns="symbol", values="open").sort_index()
    close_panel = frame.pivot(index="date", columns="symbol", values="close").sort_index()
    adj_close_panel = (
        frame.pivot(index="date", columns="symbol", values="adj_close").sort_index()
    )
    for sym in SYMBOLS:
        for panel in (open_panel, close_panel, adj_close_panel):
            if sym not in panel:
                panel[sym] = np.nan
    open_panel = open_panel[SYMBOLS]
    close_panel = close_panel[SYMBOLS]
    adj_close_panel = adj_close_panel[SYMBOLS]

    monthly = adj_close_panel.sort_index().resample("ME").last()[SYMBOLS]
    daily_close = adj_close_panel.sort_index().ffill()[SYMBOLS]

    adj_open = open_panel * (adj_close_panel / close_panel)
    adj_open = adj_open.where(adj_open > 0).sort_index().ffill()[SYMBOLS]

    return monthly, daily_close, adj_open


def _load_cash_monthly_returns(conn: sqlite3.Connection) -> pd.Series:
    """BIL 월별 수익률, BIL 이전/첫 달은 DTB3 금리로 대체."""
    rows = conn.execute(
        """
        SELECT p.trade_date, p.adj_close
        FROM daily_prices p JOIN assets a ON a.id = p.asset_id
        WHERE a.symbol = ? ORDER BY p.trade_date
        """,
        (CASH_SYMBOL,),
    ).fetchall()
    frame = pd.DataFrame(rows, columns=["date", "adj_close"])
    frame["date"] = pd.to_datetime(frame["date"])
    frame["adj_close"] = pd.to_numeric(frame["adj_close"], errors="coerce")
    bil = frame.set_index("date")["adj_close"].sort_index().resample("ME").last()
    bil_ret = bil.pct_change(fill_method=None)

    rate_rows = conn.execute(
        "SELECT rate_date, rate_pct FROM cash_rates WHERE tenor = '3M' ORDER BY rate_date"
    ).fetchall()
    rate_frame = pd.DataFrame(rate_rows, columns=["date", "rate_pct"])
    rate_frame["date"] = pd.to_datetime(rate_frame["date"])
    rate_frame["rate_pct"] = pd.to_numeric(rate_frame["rate_pct"], errors="coerce")
    rate = (
        rate_frame.set_index("date")["rate_pct"].sort_index().resample("ME").last()
    )
    dtb3_ret = (1.0 + rate / 100.0) ** (1.0 / 12.0) - 1.0

    index = bil_ret.index.union(dtb3_ret.index)
    returns = bil_ret.reindex(index)
    missing = returns.isna()
    returns = returns.where(~missing, dtb3_ret.reindex(index))
    return returns.dropna()


def _momentum_13612u(panel: pd.DataFrame) -> pd.DataFrame:
    parts = [panel / panel.shift(n) - 1.0 for n in (1, 3, 6, 12)]
    return sum(parts) / 4.0


def _fill_next_returns(
    weights: pd.DataFrame,
    daily: pd.DataFrame,
    fill_prices: pd.DataFrame,
    months: pd.DatetimeIndex,
    cash_ret: pd.Series,
    cash_symbol: str,
) -> pd.Series:
    """bmoment HAA의 익월 첫 거래일 시가 체결 월수익률 공식."""
    first: dict = {}
    last: dict = {}
    for period, group in daily.groupby(daily.index.to_period("M")):
        first[period] = group.index[0]
        last[period] = group.index[-1]

    columns = weights.columns
    zero = pd.Series(0.0, index=columns)
    out: dict[pd.Timestamp, float] = {}
    prev_weights = zero.copy()
    prev_period = months[0].to_period("M")
    for month in months:
        period = month.to_period("M")
        new_weights = weights.loc[month]
        if prev_weights.sum() > 0 and prev_period in last and period in first:
            t0, f, e = last[prev_period], first[period], last[period]
            gap = (fill_prices.loc[f] / daily.loc[t0] - 1.0).reindex(columns).fillna(0.0)
            intra = (daily.loc[e] / fill_prices.loc[f] - 1.0).reindex(columns).fillna(0.0)
            gap_cash = cash_ret.get(month, 0.0) / 21.0
            gap[cash_symbol] = gap[cash_symbol] if gap[cash_symbol] else gap_cash
            out[month] = float((prev_weights * gap).sum() + (new_weights * intra).sum())
        else:
            intra = (
                daily.loc[last[period]] / fill_prices.loc[first[period]] - 1.0
            ).reindex(columns).fillna(0.0)
            out[month] = float((new_weights * intra).sum())
        prev_weights = new_weights
        prev_period = period
    return pd.Series(out).reindex(months)


def _simulate_daily_equity(
    weights: pd.DataFrame,
    daily_close: pd.DataFrame,
    adj_open: pd.DataFrame,
    months: pd.DatetimeIndex,
) -> pd.Series:
    """실제 보유수량 일별 평가(참고: 일별 최저 수익률 계산용)."""
    valid_months = set(pd.DatetimeIndex(months).to_period("M"))
    holdings = pd.Series(0.0, index=SYMBOLS)
    started = False
    points: list[tuple[pd.Timestamp, float]] = []
    for period, group in daily_close.groupby(daily_close.index.to_period("M")):
        if period not in valid_months:
            continue
        hold_month = months[months.to_period("M") == period]
        if hold_month.empty:
            continue
        target = weights.loc[hold_month[0]]
        first = group.index[0]
        open_prices = adj_open.loc[first]
        if not started:
            portfolio_at_open = 1.0
            started = True
        else:
            portfolio_at_open = float((holdings * open_prices).sum())
        new_holdings = (portfolio_at_open * target) / open_prices
        holdings = new_holdings
        for date in group.index:
            close_prices = daily_close.loc[date]
            points.append((date, float((holdings * close_prices).sum())))
    return pd.Series(
        [v for _, v in points], index=[d for d, _ in points]
    ).sort_index()


def _summarize(monthly: pd.Series, cash_ret: pd.Series, equity_monthly: pd.Series) -> dict[str, Any]:
    months = len(monthly)
    if months == 0:
        return {}
    years = months / 12.0
    total = float(equity_monthly.iloc[-1] - 1.0)
    cagr = float(equity_monthly.iloc[-1] ** (1.0 / years) - 1.0)
    drawdown = equity_monthly / equity_monthly.cummax() - 1.0
    excess = monthly - cash_ret.reindex(monthly.index).fillna(0.0)
    vol = float(monthly.std(ddof=1) * sqrt(12))
    sharpe = (
        float(excess.mean() / excess.std(ddof=1) * sqrt(12))
        if excess.std(ddof=1)
        else 0.0
    )
    annual = (1.0 + monthly).groupby(monthly.index.year).prod() - 1.0
    return {
        "months": months,
        "total_return": total,
        "cagr": cagr,
        "mdd": float(drawdown.min()),
        "vol": vol,
        "sharpe": sharpe,
        "best_year": [int(annual.idxmax()), float(annual.loc[annual.idxmax()])],
        "worst_year": [int(annual.idxmin()), float(annual.loc[annual.idxmin()])],
        "positive_years": int((annual > 0).sum()),
        "years": int(len(annual)),
        "mdd_date": drawdown.idxmin().strftime("%Y-%m"),
    }


def run_haa(db_path: Path = DB_PATH) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    try:
        monthly_panel, daily_close, adj_open = _load_prices(conn)
        cash_ret = _load_cash_monthly_returns(conn)
        qqq_rows = conn.execute(
            """
            SELECT p.trade_date, p.adj_close
            FROM daily_prices p JOIN assets a ON a.id = p.asset_id
            WHERE a.symbol = 'QQQ' ORDER BY p.trade_date
            """
        ).fetchall()
        data_through = daily_close.index[-1].strftime("%Y-%m-%d")
    finally:
        conn.close()

    qqq = pd.Series(
        [float(r[1]) for r in qqq_rows if r[1] is not None],
        index=pd.to_datetime([r[0] for r in qqq_rows if r[1] is not None]),
    ).sort_index().reindex(daily_close.index).ffill()

    momentum = _momentum_13612u(monthly_panel)
    index = monthly_panel.index
    weights = pd.DataFrame(0.0, index=index, columns=SYMBOLS)
    regimes = pd.Series("warmup", index=index, dtype=object)
    rows: list[dict[str, Any]] = []

    for i in range(12, len(index) - EXECUTION_LAG):
        decision = index[i]
        hold = index[i + EXECUTION_LAG]
        scores = momentum.loc[decision]
        if scores[[*OFFENSIVE, *DEFENSIVE, CANARY]].isna().any():
            continue  # 전체 유니버스 12개월 이력 필요

        canary_score = float(scores[CANARY])
        ranked_defense = sorted(
            (s for s in DEFENSIVE if not pd.isna(scores[s])),
            key=lambda s: (-float(scores[s]), s),
        )
        defense_pick = ranked_defense[0] if ranked_defense else CASH_SYMBOL
        defense_score = float(scores[defense_pick])

        if canary_score <= 0:
            weights.loc[hold, defense_pick] = 1.0
            regimes.at[hold] = "defensive"
            rows.append({
                "hold_month": hold,
                "decision_month": decision,
                "regime": "defensive",
                "canary_score": canary_score,
                "defense_pick": defense_pick,
                "defense_score": defense_score,
                "pick": defense_pick,
                "detail": (
                    f"TIP 13612U {canary_score:+.2%} <= 0; "
                    f"defense {defense_pick} {defense_score:+.2%}"
                ),
            })
            continue

        ranked = sorted(OFFENSIVE, key=lambda s: (-float(scores[s]), s))
        picks = ranked[:TOP_N]
        slot = 1.0 / TOP_N
        held, cash_slots = [], 0
        for symbol in picks:
            if float(scores[symbol]) > 0:
                weights.loc[hold, symbol] += slot
                held.append(symbol)
            else:
                weights.loc[hold, defense_pick] += slot
                cash_slots += 1
                held.append(f"CASH({defense_pick})")
        missing = TOP_N - len(picks)
        if missing > 0:
            weights.loc[hold, defense_pick] += missing * slot
            cash_slots += missing
        regimes.at[hold] = "offensive"
        rows.append({
            "hold_month": hold,
            "decision_month": decision,
            "regime": "offensive",
            "canary_score": canary_score,
            "defense_pick": defense_pick,
            "defense_score": defense_score,
            "pick": ",".join(held),
            "detail": (
                f"TIP 13612U {canary_score:+.2%} > 0; top{TOP_N} "
                + ", ".join(f"{s} {float(scores[s]):+.2%}" for s in picks)
                + (f"; {cash_slots} slot(s) to {defense_pick}" if cash_slots else "")
            ),
        })

    for row in rows:
        own = weights.loc[row["hold_month"]]
        row["weights"] = {s: float(own[s]) for s in SYMBOLS if own[s] > 0}
        decision_scores = momentum.loc[row["decision_month"]]
        row["holding_scores"] = {
            s: (None if pd.isna(decision_scores[s]) else float(decision_scores[s]))
            for s in row["weights"]
        }

    invested = weights.sum(axis=1) > 0
    gross = _fill_next_returns(
        weights, daily_close, adj_open, index, cash_ret, CASH_SYMBOL
    )
    monthly = gross[invested].dropna()
    equity_monthly = (1.0 + monthly).cumprod()
    equity_daily = _simulate_daily_equity(
        weights, daily_close, adj_open, monthly.index
    )
    stats = _summarize(monthly, cash_ret, equity_monthly)
    signals_frame = pd.DataFrame(rows).set_index("hold_month")
    # scores 딕셔너리는 보유 종목별 점수 추출에만 사용
    return {
        "meta": {
            "strategy": "HAA",
            "first_month": monthly.index.min().strftime("%Y-%m"),
            "last_month": monthly.index.max().strftime("%Y-%m"),
            "months": int(len(monthly)),
            "cost_bps": COST_BPS,
            "top_n": TOP_N,
            "momentum": "13612U",
            "canary": CANARY,
            "defensive": list(DEFENSIVE),
            "offensive": list(OFFENSIVE),
            "fill": "next_open",
            "data_through": str(data_through) if data_through else None,
        },
        "stats": stats,
        "signals": signals_frame,
        "monthly": monthly,
        "equity_daily": equity_daily,
        "benchmarks": pd.DataFrame({
            "SPY": daily_close["SPY"],
            "QQQ": qqq,
        }),
    }
