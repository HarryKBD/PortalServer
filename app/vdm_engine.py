"""변형 듀얼 모멘텀(VDM) ETF 엔진 — Portal 로컬 DB 기반.

데이터 소스: app/data/strategy.db
규칙:
- 절대 모멘텀: SPY 12개월 수익률 vs 현금(BIL/DTB3) 12개월 수익률
- 상승장(SPY > 현금): SPY/EFA 중 12개월 수익률이 높은 1종 100%
- 하락장(SPY <= 현금): 방어 8종 중 6개월 수익률 상위 3종 각 1/3,
  각 슬롯의 6개월 수익률이 현금보다 낮으면 현금(BIL)으로 대체
- 월말 신호 → 다음 거래일 시가 체결, 매월 리밸런싱
"""
from __future__ import annotations

import sqlite3
from math import sqrt
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "app" / "data" / "strategy.db"

OFFENSIVE = ("EFA", "SPY")
DEFENSIVE = ("BNDX", "EMB", "HYG", "IEF", "LQD", "SHY", "TIP", "TLT")
CASH_SYMBOL = "BIL"
SYMBOLS = list(dict.fromkeys([*OFFENSIVE, *DEFENSIVE, CASH_SYMBOL]))

ABS_SYMBOL = "SPY"
DATA_START = "2003-01-01"  # bmoment 원본과 동일한 백테스트 시작 기준
ABS_LOOKBACK = 12
DEF_LOOKBACK = 6
TOP_N = 3
COST_BPS = 0.0
EXECUTION_LAG = 1


def _load_prices(conn: sqlite3.Connection):
    placeholders = ",".join("?" for _ in SYMBOLS)
    rows = conn.execute(
        f"""
        SELECT a.symbol, p.trade_date, p.open, p.close, p.adj_close
        FROM daily_prices p
        JOIN assets a ON a.id = p.asset_id
        WHERE a.symbol IN ({placeholders}) AND p.trade_date >= ?
        ORDER BY p.trade_date
        """,
        (*SYMBOLS, DATA_START),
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
    rate = rate_frame.set_index("date")["rate_pct"].sort_index().resample("ME").last()
    dtb3_ret = (1.0 + rate / 100.0) ** (1.0 / 12.0) - 1.0

    index = bil_ret.index.union(dtb3_ret.index)
    returns = bil_ret.reindex(index)
    missing = returns.isna()
    returns = returns.where(~missing, dtb3_ret.reindex(index))
    return returns.dropna()


def _compound_trailing(returns: pd.Series, months: int) -> pd.Series:
    return (1.0 + returns).rolling(months).apply(np.prod, raw=True) - 1.0


def _fill_next_returns(
    weights: pd.DataFrame,
    daily: pd.DataFrame,
    fill_prices: pd.DataFrame,
    months: pd.DatetimeIndex,
    cash_ret: pd.Series,
    cash_symbol: str,
) -> pd.Series:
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
        holdings = (portfolio_at_open * target) / open_prices
        for date in group.index:
            close_prices = daily_close.loc[date]
            points.append((date, float((holdings * close_prices).sum())))
    return pd.Series(
        [v for _, v in points], index=[d for d, _ in points]
    ).sort_index()


def _summarize(monthly: pd.Series, cash_ret: pd.Series) -> dict[str, Any]:
    months = len(monthly)
    if months == 0:
        return {}
    years = months / 12.0
    equity = (1.0 + monthly).cumprod()
    total = float(equity.iloc[-1] - 1.0)
    cagr = float(equity.iloc[-1] ** (1.0 / years) - 1.0)
    drawdown = equity / equity.cummax() - 1.0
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


def run_vdm(db_path: Path = DB_PATH) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    try:
        panel, daily_close, adj_open = _load_prices(conn)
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

    abs_signal = panel / panel.shift(ABS_LOOKBACK) - 1.0
    def_signal = panel / panel.shift(DEF_LOOKBACK) - 1.0
    cash_trailing_abs = _compound_trailing(cash_ret, ABS_LOOKBACK).reindex(panel.index)
    cash_trailing_def = _compound_trailing(cash_ret, DEF_LOOKBACK).reindex(panel.index)

    index = panel.index
    weights = pd.DataFrame(0.0, index=index, columns=SYMBOLS)
    regimes = pd.Series("warmup", index=index, dtype=object)
    rows: list[dict[str, Any]] = []

    for i in range(ABS_LOOKBACK, len(index) - EXECUTION_LAG):
        decision = index[i]
        hold = index[i + EXECUTION_LAG]
        spy = abs_signal.at[decision, ABS_SYMBOL]
        cash12 = cash_trailing_abs.at[decision]
        if pd.isna(spy) or pd.isna(cash12):
            continue

        if spy > cash12:
            ranked_offense = sorted(
                (s for s in OFFENSIVE if not pd.isna(abs_signal.at[decision, s])),
                key=lambda s: abs_signal.at[decision, s],
                reverse=True,
            )
            pick = ranked_offense[0] if ranked_offense else ABS_SYMBOL
            weights.loc[hold, pick] = 1.0
            regimes.at[hold] = "bull"
            rows.append({
                "hold_month": hold,
                "decision_month": decision,
                "regime": "bull",
                "abs_symbol": ABS_SYMBOL,
                "abs_score": float(spy),
                "cash_score": float(cash12),
                "pick": pick,
                "detail": (
                    f"SPY 12M {spy:+.2%} vs cash {cash12:+.2%}; "
                    f"{pick} 12M {abs_signal.at[decision, pick]:+.2%}"
                ),
            })
        else:
            candidates = [
                s for s in DEFENSIVE if not pd.isna(def_signal.at[decision, s])
            ]
            ranked = sorted(
                candidates, key=lambda s: def_signal.at[decision, s], reverse=True
            )
            picks = ranked[:TOP_N]
            slot = 1.0 / TOP_N
            cash6 = cash_trailing_def.at[decision]
            held, cash_slots = [], 0
            for symbol in picks:
                r6 = def_signal.at[decision, symbol]
                if pd.isna(cash6) or r6 > cash6:
                    weights.loc[hold, symbol] += slot
                    held.append(f"{symbol}{slot:.3f}")
                else:
                    weights.loc[hold, CASH_SYMBOL] += slot
                    cash_slots += 1
                    held.append(f"CASH{slot:.3f}")
            regimes.at[hold] = "bear"
            rows.append({
                "hold_month": hold,
                "decision_month": decision,
                "regime": "bear",
                "abs_symbol": ABS_SYMBOL,
                "abs_score": float(spy),
                "cash_score": float(cash12),
                "def_cash_score": None if pd.isna(cash6) else float(cash6),
                "pick": ",".join(held),
                "detail": (
                    f"SPY 12M {spy:+.2%} <= cash {cash12:+.2%}; top{TOP_N} "
                    f"6M: {', '.join(f'{s} {def_signal.at[decision, s]:+.2%}' for s in picks)}"
                    + (f"; {cash_slots} slot(s) to cash" if cash_slots else "")
                ),
            })

    for row in rows:
        own = weights.loc[row["hold_month"]]
        row["weights"] = {s: float(own[s]) for s in SYMBOLS if own[s] > 0}
        decision = row["decision_month"]
        holding_scores: dict[str, float | None] = {}
        for sym in row["weights"]:
            if row["regime"] == "bull":
                value = abs_signal.at[decision, sym]
            elif sym == CASH_SYMBOL:
                value = cash_trailing_def.at[decision]
            else:
                value = def_signal.at[decision, sym]
            holding_scores[sym] = None if pd.isna(value) else float(value)
        row["holding_scores"] = holding_scores

    ret = panel.pct_change()
    ret[CASH_SYMBOL] = cash_ret.reindex(index)
    invested = weights.sum(axis=1) > 0
    gross = _fill_next_returns(
        weights, daily_close, adj_open, index, cash_ret, CASH_SYMBOL
    )
    monthly = gross[invested].dropna()
    equity_daily = _simulate_daily_equity(
        weights, daily_close, adj_open, monthly.index
    )
    stats = _summarize(monthly, cash_ret)
    signals_frame = pd.DataFrame(rows).set_index("hold_month")

    return {
        "meta": {
            "strategy": "VDM",
            "first_month": monthly.index.min().strftime("%Y-%m"),
            "last_month": monthly.index.max().strftime("%Y-%m"),
            "months": int(len(monthly)),
            "cost_bps": COST_BPS,
            "abs_symbol": ABS_SYMBOL,
            "abs_lookback": ABS_LOOKBACK,
            "def_lookback": DEF_LOOKBACK,
            "top_n": TOP_N,
            "cash": CASH_SYMBOL,
            "offensive": list(OFFENSIVE),
            "defensive": list(DEFENSIVE),
            "fill": "next_open",
            "data_through": data_through,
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
