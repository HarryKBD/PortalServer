"""LAA (Lethargic Asset Allocation) engine — Portal 로컬 DB 기반.

데이터 소스: app/data/strategy.db (Portal 전략 공용 SQLite DB)
규칙:
- VTV/GLD/IEF 각 25% 고정, 나머지 25%는 QQQ ↔ 현금(DTB3 합성) 전환
- Risk-on: 실업률(전월 발표값)이 12개월 평균 이하이거나 SPY > 10개월 SMA
- 월말 신호 → 다음 거래일 시가 체결 → 매월 목표 비중 리밸런싱
"""
from __future__ import annotations

from math import sqrt
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import sqlite3

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "app" / "data" / "strategy.db"

START_YEAR = 2005
COST_BPS = 10.0
SPY_SMA_MONTHS = 10
UNRATE_AVERAGE_MONTHS = 12
CORE_SYMBOLS = ("VTV", "GLD", "IEF")
TACTICAL_SYMBOL = "QQQ"
SIGNAL_SYMBOL = "SPY"
CASH = "CASH"


def _load_daily_prices(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, pd.DataFrame]:
    placeholders = ",".join("?" for _ in symbols)
    rows = conn.execute(
        f"""
        SELECT a.symbol, p.trade_date, p.open, p.close, p.adj_close
        FROM daily_prices p
        JOIN assets a ON a.id = p.asset_id
        WHERE a.symbol IN ({placeholders}) AND p.adj_close IS NOT NULL
        ORDER BY p.trade_date
        """,
        symbols,
    ).fetchall()
    if not rows:
        raise ValueError("No daily price data found in strategy.db")

    frame = pd.DataFrame(rows, columns=["symbol", "date", "open", "close", "adj_close"])
    frame["date"] = pd.to_datetime(frame["date"])
    for col in ["open", "close", "adj_close"]:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")

    open_panel = frame.pivot(index="date", columns="symbol", values="open").sort_index()
    close_panel = frame.pivot(index="date", columns="symbol", values="close").sort_index()
    adj_close_panel = frame.pivot(index="date", columns="symbol", values="adj_close").sort_index()

    index = adj_close_panel.index
    open_panel = open_panel.reindex(index).ffill()
    close_panel = close_panel.reindex(index).ffill()
    adj_close_panel = adj_close_panel.ffill()

    for sym in symbols:
        if sym not in adj_close_panel:
            adj_close_panel[sym] = np.nan
            open_panel[sym] = np.nan
            close_panel[sym] = np.nan

    adjustment = adj_close_panel / close_panel
    adjusted_open = open_panel * adjustment
    return {
        "open": adjusted_open[symbols],
        "close": adj_close_panel[symbols],
    }


def _load_unrate_monthly(conn: sqlite3.Connection) -> pd.Series:
    rows = conn.execute(
        """
        SELECT observation_date, value FROM macro_observations
        WHERE series_code = 'UNRATE'
        ORDER BY observation_date
        """
    ).fetchall()
    if not rows:
        raise ValueError("No UNRATE observations found")
    frame = pd.DataFrame(rows, columns=["date", "value"])
    frame["date"] = pd.to_datetime(frame["date"])
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    return frame.set_index("date")["value"].sort_index().resample("ME").last()


def _load_dtb3_monthly_returns(conn: sqlite3.Connection) -> pd.Series:
    rows = conn.execute(
        """
        SELECT rate_date, rate_pct FROM cash_rates
        WHERE tenor = '3M'
        ORDER BY rate_date
        """
    ).fetchall()
    if not rows:
        raise ValueError("No DTB3 cash rates found")
    frame = pd.DataFrame(rows, columns=["date", "rate_pct"])
    frame["date"] = pd.to_datetime(frame["date"])
    frame["rate_pct"] = pd.to_numeric(frame["rate_pct"], errors="coerce")
    rate = frame.set_index("date")["rate_pct"].sort_index().resample("ME").last()
    return (1.0 + rate / 100.0) ** (1.0 / 12.0) - 1.0


def _build_cash_panel(
    calendar: pd.DatetimeIndex, cash_monthly: pd.Series, anchor_date: pd.Timestamp
) -> dict[str, pd.DataFrame]:
    close_values: list[float] = []
    current = 1.0
    for _, group in pd.Series(index=calendar, data=1.0).groupby(calendar.to_period("M")):
        month_end = group.index[-1].to_period("M").end_time.normalize()
        monthly_return = float(cash_monthly.get(month_end, 0.0))
        daily_factor = (1.0 + monthly_return) ** (1.0 / len(group))
        for _ in group.index:
            current *= daily_factor
            close_values.append(current)

    close = pd.Series(close_values, index=calendar, name=CASH)
    close = close / close.loc[anchor_date]
    open_ = close.shift(1)
    open_.iloc[0] = 1.0
    return {
        "open": open_.to_frame(),
        "close": close.to_frame(),
    }


def _build_signals(
    spy_close: pd.Series, unrate_monthly: pd.Series
) -> pd.DataFrame:
    spy_monthly = spy_close.resample("ME").last()
    sma = spy_monthly.rolling(SPY_SMA_MONTHS).mean()
    unrate_avg = unrate_monthly.rolling(UNRATE_AVERAGE_MONTHS).mean()

    rows = []
    for month_end in spy_monthly.index:
        if month_end.year < START_YEAR - 1:
            continue
        previous_month_end = (month_end.to_period("M") - 1).end_time.normalize()
        available_unrate = unrate_monthly.loc[:previous_month_end]
        available_avg = unrate_avg.loc[:previous_month_end]
        if available_unrate.empty or available_avg.empty:
            continue
        latest_unrate = float(available_unrate.iloc[-1])
        average_unrate = float(available_avg.iloc[-1])
        if pd.isna(latest_unrate) or pd.isna(average_unrate):
            continue
        spy_value = float(spy_monthly.loc[month_end])
        sma_value = float(sma.loc[month_end])
        if pd.isna(sma_value):
            continue
        recession = latest_unrate > average_unrate
        risk_on = (not recession) or (spy_value > sma_value)
        rows.append({
            "decision_month": month_end,
            "spy_close": spy_value,
            "spy_sma": sma_value,
            "unrate": latest_unrate,
            "unrate_avg": average_unrate,
            "recession": bool(recession),
            "risk_on": bool(risk_on),
            "regime": "risk_on" if risk_on else "risk_off",
        })
    return pd.DataFrame(rows).set_index("decision_month")


def _summarize(monthly: pd.Series, cash_returns: pd.Series, equity: pd.Series) -> dict[str, Any]:
    years = len(monthly) / 12.0
    total_return = float((1.0 + monthly).prod() - 1.0)
    cagr = float((1.0 + total_return) ** (1.0 / years) - 1.0) if years > 0 else 0.0
    drawdown = equity / equity.cummax() - 1.0
    excess = monthly - cash_returns.reindex(monthly.index).fillna(0.0)
    vol = float(monthly.std(ddof=1) * sqrt(12))
    excess_vol = float(excess.std(ddof=1))
    sharpe = float(excess.mean() / excess_vol * sqrt(12)) if excess_vol else 0.0
    return {
        "months": int(len(monthly)),
        "years": years,
        "total_return": total_return,
        "cagr": cagr,
        "mdd": float(drawdown.min()),
        "vol": vol,
        "sharpe": sharpe,
    }


def run_laa(db_path: Path = DB_PATH) -> dict[str, Any]:
    """LAA 시뮬레이션 실행 후 시그널/월별 수익률 반환."""
    conn = sqlite3.connect(db_path)
    try:
        symbols = [SIGNAL_SYMBOL, *CORE_SYMBOLS, TACTICAL_SYMBOL]
        daily = _load_daily_prices(conn, symbols)
        calendar = daily["close"][SIGNAL_SYMBOL].dropna().index
        calendar = calendar[calendar >= pd.Timestamp(START_YEAR - 1, 12, 1)]

        unrate_monthly = _load_unrate_monthly(conn)
        signals = _build_signals(daily["close"][SIGNAL_SYMBOL].dropna(), unrate_monthly)
        cash_monthly = _load_dtb3_monthly_returns(conn)
        data_through = calendar[-1].strftime("%Y-%m-%d")
    finally:
        conn.close()

    first_hold_month = pd.Timestamp(START_YEAR, 1, 1)
    anchor_date = calendar[calendar < first_hold_month][-1]

    cash_panel = _build_cash_panel(calendar, cash_monthly, anchor_date)

    for key in ("open", "close"):
        daily[key] = daily[key].reindex(calendar).ffill()
        daily[key] = daily[key].join(cash_panel[key], how="left")

    all_symbols = [*symbols, CASH]
    holdings = pd.Series(0.0, index=all_symbols)
    holdings[CASH] = 1.0
    previous_month_end_value = 1.0

    monthly_values: dict[pd.Timestamp, float] = {}
    equity_points: list[tuple[pd.Timestamp, float]] = []
    weight_rows: list[dict[str, Any]] = []

    for period, group in pd.Series(index=calendar, data=1.0).groupby(calendar.to_period("M")):
        if period.end_time.normalize() < first_hold_month:
            continue
        first = group.index[0]
        last = group.index[-1]
        decision_month = (period - 1).end_time.normalize()
        if decision_month not in signals.index:
            continue
        signal = signals.loc[decision_month]

        target = pd.Series(0.0, index=all_symbols)
        for sym in CORE_SYMBOLS:
            target[sym] = 0.25
        target[TACTICAL_SYMBOL if signal["risk_on"] else CASH] = 0.25

        open_prices = daily["open"].loc[first].reindex(all_symbols)
        current_values = holdings * open_prices
        portfolio_at_open = float(current_values.sum())
        if portfolio_at_open <= 0:
            raise ValueError("Portfolio value became non-positive")

        target_values_before_cost = portfolio_at_open * target
        turnover = float(
            (target_values_before_cost - current_values).abs().sum() / portfolio_at_open
        )
        cost = turnover * (COST_BPS / 10_000.0)
        portfolio_after_cost = portfolio_at_open - cost
        target_values = portfolio_after_cost * target
        new_holdings = target_values / open_prices

        for date in group.index:
            close_prices = daily["close"].loc[date].reindex(all_symbols)
            value = float((new_holdings * close_prices).sum())
            equity_points.append((date, value))
        month_end_value = equity_points[-1][1]
        monthly_return = month_end_value / previous_month_end_value - 1.0
        monthly_values[last] = monthly_return

        row = signal.to_dict()
        row["decision_month"] = decision_month
        row["hold_month"] = last
        row["target"] = ", ".join(
            f"{sym} {weight:.0%}" for sym, weight in target.items() if weight > 0
        )
        row["turnover"] = turnover
        weight_rows.append(row)

        holdings = new_holdings
        previous_month_end_value = month_end_value

    monthly = pd.Series(monthly_values).sort_index()
    equity = pd.Series(
        [v for _, v in equity_points],
        index=[d for d, _ in equity_points],
    ).sort_index()
    signals_frame = pd.DataFrame(weight_rows).set_index("hold_month")
    stats = _summarize(monthly, cash_monthly, equity)
    benchmark_closes = daily["close"][[SIGNAL_SYMBOL, TACTICAL_SYMBOL]].copy()

    return {
        "meta": {
            "strategy": "LAA",
            "first_month": monthly.index.min().strftime("%Y-%m"),
            "last_month": monthly.index.max().strftime("%Y-%m"),
            "months": int(len(monthly)),
            "start_year": START_YEAR,
            "cost_bps": COST_BPS,
            "cash": "DTB3 synthetic cash",
            "core_symbols": list(CORE_SYMBOLS),
            "tactical_symbol": TACTICAL_SYMBOL,
            "signal_symbol": SIGNAL_SYMBOL,
            "spy_sma_months": SPY_SMA_MONTHS,
            "unrate_average_months": UNRATE_AVERAGE_MONTHS,
            "rebalance": "monthly target-weight reset including drift",
            "execution": "next trading day open",
            "data_through": str(data_through) if data_through else None,
        },
        "stats": stats,
        "signals": signals_frame,
        "monthly": monthly,
        "equity_daily": equity,
        "benchmarks": benchmark_closes,
    }
