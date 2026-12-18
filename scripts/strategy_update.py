#!/usr/bin/env python3
"""strategy.db 주기 업데이트 스크립트 (cron용).

- FinanceDataReader로 ETF 일별 OHLCV(수정주가 포함), FRED DTB3 금리, UNRATE 실업률을
  수집해 app/data/strategy.db 에 UPSERT 한다.
- 과거 수정주가 변경도 반영하기 위해 ETF 가격은 전체 기간을 다시 받아 갱신한다.
- 실행 결과는 collection_runs / collection_results 테이블에 기록된다.
- Portal 서버 코드는 이 스크립트를 import 하지 않으며, DB 파일만 공유한다.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "app" / "data" / "strategy.db"

PRICE_START = date(1900, 1, 1)
CASH_START = date(1954, 1, 1)
MACRO_START = date(1954, 1, 1)
DATA_SOURCE = "financedatareader"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _import_fdr():
    try:
        import FinanceDataReader as fdr
    except ImportError:
        print(
            "FinanceDataReader가 설치되지 않았습니다. `uv sync` 후 다시 실행하세요.",
            file=sys.stderr,
        )
        raise
    return fdr


def _chunks(records: list[dict], size: int = 90):
    for i in range(0, len(records), size):
        yield records[i : i + size]


def fetch_prices(fdr, symbol: str, start: date) -> pd.DataFrame:
    df = fdr.DataReader(symbol, start.isoformat(), None)
    if df is None or df.empty:
        raise ValueError("FinanceDataReader returned no rows")
    normalized = df.rename(
        columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Adj Close": "adj_close",
            "Volume": "volume",
        }
    ).copy()
    normalized.index = pd.to_datetime(normalized.index).date
    normalized.index.name = "trade_date"
    normalized = normalized.reset_index()
    if "close" not in normalized.columns:
        raise ValueError("Missing required column: close")
    is_adjusted = "adj_close" in normalized.columns
    if not is_adjusted:
        normalized["adj_close"] = normalized["close"]
    normalized["is_adjusted"] = is_adjusted
    for col in ["open", "high", "low", "close", "adj_close", "volume"]:
        if col not in normalized.columns:
            normalized[col] = None
        normalized[col] = pd.to_numeric(normalized[col], errors="coerce")
    normalized = normalized[
        [
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "adj_close",
            "is_adjusted",
            "volume",
        ]
    ]
    normalized = normalized.dropna(subset=["trade_date", "close", "adj_close"])
    normalized = normalized.drop_duplicates(subset=["trade_date"], keep="last")
    return normalized.sort_values("trade_date")


def update_prices(conn: sqlite3.Connection, symbols: list[str] | None) -> tuple[int, int, int]:
    fdr = _import_fdr()
    rows = conn.execute(
        "SELECT id, symbol FROM assets WHERE is_active = 1 ORDER BY symbol"
    ).fetchall()
    assets = [(r[0], r[1]) for r in rows]
    if symbols:
        wanted = {s.strip().upper() for s in symbols}
        assets = [a for a in assets if a[1].upper() in wanted]

    started = utc_now()
    cur = conn.execute(
        """INSERT INTO collection_runs
           (source, status, requested_start, requested_end, asset_count, row_count, started_at)
           VALUES (?, 'running', ?, NULL, ?, 0, ?)""",
        (DATA_SOURCE, PRICE_START.isoformat(), len(assets), started),
    )
    run_id = cur.lastrowid
    conn.commit()

    failed = 0
    total_rows = 0
    for asset_id, symbol in assets:
        try:
            df = fetch_prices(fdr, symbol, PRICE_START)
            now = utc_now()
            records = []
            for row in df.itertuples(index=False):
                records.append({
                    "asset_id": asset_id,
                    "trade_date": row.trade_date.isoformat(),
                    "open": None if pd.isna(row.open) else float(row.open),
                    "high": None if pd.isna(row.high) else float(row.high),
                    "low": None if pd.isna(row.low) else float(row.low),
                    "close": None if pd.isna(row.close) else float(row.close),
                    "adj_close": None if pd.isna(row.adj_close) else float(row.adj_close),
                    "is_adjusted": int(bool(row.is_adjusted)),
                    "volume": None if pd.isna(row.volume) else int(row.volume),
                    "source": DATA_SOURCE,
                    "ingested_at": now,
                })
            for chunk in _chunks(records):
                conn.executemany(
                    """INSERT INTO daily_prices
                       (asset_id, trade_date, open, high, low, close, adj_close,
                        is_adjusted, volume, source, ingested_at)
                       VALUES (:asset_id, :trade_date, :open, :high, :low, :close,
                               :adj_close, :is_adjusted, :volume, :source, :ingested_at)
                       ON CONFLICT(asset_id, trade_date) DO UPDATE SET
                        open=excluded.open, high=excluded.high, low=excluded.low,
                        close=excluded.close, adj_close=excluded.adj_close,
                        is_adjusted=excluded.is_adjusted, volume=excluded.volume,
                        source=excluded.source, ingested_at=excluded.ingested_at""",
                    chunk,
                )
            conn.execute(
                """INSERT INTO collection_results
                   (run_id, asset_id, status, start_date, end_date, row_count, fetched_at)
                   VALUES (?, ?, 'success', ?, ?, ?, ?)""",
                (
                    run_id, asset_id,
                    df["trade_date"].min().isoformat(),
                    df["trade_date"].max().isoformat(),
                    len(records), now,
                ),
            )
            conn.commit()
            total_rows += len(records)
            print(f"[prices] {symbol}: {len(records)} rows ({df['trade_date'].max()})")
        except Exception as exc:
            conn.rollback()
            failed += 1
            now = utc_now()
            conn.execute(
                """INSERT INTO collection_results
                   (run_id, asset_id, status, error_message, fetched_at)
                   VALUES (?, ?, 'failed', ?, ?)""",
                (run_id, asset_id, f"{type(exc).__name__}: {exc}", now),
            )
            conn.commit()
            print(f"[prices] {symbol}: FAILED {type(exc).__name__}: {exc}", file=sys.stderr)

    conn.execute(
        """UPDATE collection_runs
           SET status=?, row_count=?, finished_at=?, error_message=?
           WHERE id=?""",
        (
            "failed" if failed else "success",
            total_rows,
            utc_now(),
            f"{failed} asset(s) failed" if failed else None,
            run_id,
        ),
    )
    conn.commit()
    return len(assets) - failed, failed, total_rows


def update_cash_rates(conn: sqlite3.Connection) -> tuple[int, str | None]:
    fdr = _import_fdr()
    frame = fdr.DataReader("FRED:DTB3", CASH_START.isoformat(), None)
    if frame is None or frame.empty or "DTB3" not in frame:
        raise ValueError("FinanceDataReader returned no DTB3 observations")
    series = frame["DTB3"].dropna()
    now = utc_now()
    records = [
        {
            "rate_date": pd.Timestamp(d).date().isoformat(),
            "tenor": "3M",
            "rate_pct": float(v),
            "source": "FRED:DTB3",
            "ingested_at": now,
        }
        for d, v in series.items()
    ]
    started = now
    cur = conn.execute(
        """INSERT INTO collection_runs
           (source, status, requested_start, requested_end, asset_count, row_count, started_at)
           VALUES ('FRED:DTB3', 'running', ?, NULL, 1, 0, ?)""",
        (CASH_START.isoformat(), started),
    )
    run_id = cur.lastrowid
    conn.commit()
    for chunk in _chunks(records):
        conn.executemany(
            """INSERT INTO cash_rates (rate_date, tenor, rate_pct, source, ingested_at)
               VALUES (:rate_date, :tenor, :rate_pct, :source, :ingested_at)
               ON CONFLICT(rate_date, tenor) DO UPDATE SET
                rate_pct=excluded.rate_pct, source=excluded.source,
                ingested_at=excluded.ingested_at""",
            chunk,
        )
    conn.execute(
        """UPDATE collection_runs
           SET status='success', row_count=?, finished_at=? WHERE id=?""",
        (len(records), utc_now(), run_id),
    )
    conn.commit()
    print(f"[cash] DTB3: {len(records)} rows ({records[-1]['rate_date']})")
    return len(records), records[-1]["rate_date"]


def update_macro(conn: sqlite3.Connection) -> tuple[int, str | None]:
    fdr = _import_fdr()
    series_code = "UNRATE"
    frame = fdr.DataReader(
        f"FRED:{series_code}", MACRO_START.isoformat(), None
    )
    if frame is None or frame.empty or series_code not in frame:
        raise ValueError(f"FinanceDataReader returned no {series_code} observations")
    series = frame[series_code].dropna()
    now = utc_now()
    records = [
        {
            "series_code": series_code,
            "observation_date": pd.Timestamp(d).date().isoformat(),
            "value": float(v),
            "source": f"FRED:{series_code}",
            "ingested_at": now,
        }
        for d, v in series.items()
    ]
    started = now
    cur = conn.execute(
        """INSERT INTO collection_runs
           (source, status, requested_start, requested_end, asset_count, row_count, started_at)
           VALUES (?, 'running', ?, NULL, 1, 0, ?)""",
        (f"FRED:{series_code}", MACRO_START.isoformat(), started),
    )
    run_id = cur.lastrowid
    conn.commit()
    for chunk in _chunks(records):
        conn.executemany(
            """INSERT INTO macro_observations
               (series_code, observation_date, value, source, ingested_at)
               VALUES (:series_code, :observation_date, :value, :source, :ingested_at)
               ON CONFLICT(series_code, observation_date) DO UPDATE SET
                value=excluded.value, source=excluded.source,
                ingested_at=excluded.ingested_at""",
            chunk,
        )
    conn.execute(
        """UPDATE collection_runs
           SET status='success', row_count=?, finished_at=? WHERE id=?""",
        (len(records), utc_now(), run_id),
    )
    conn.commit()
    print(f"[macro] {series_code}: {len(records)} rows ({records[-1]['observation_date']})")
    return len(records), records[-1]["observation_date"]


def main() -> int:
    parser = argparse.ArgumentParser(description="strategy.db updater")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--symbols", nargs="*", default=None,
                        help="특정 종목만 가격 갱신 (예: SPY QQQ)")
    parser.add_argument("--only", choices=["prices", "cash", "macro"], default=None,
                        help="특정 섹션만 갱신")
    args = parser.parse_args()

    if not args.db.exists():
        print(f"DB not found: {args.db}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(args.db)
    try:
        ok = True
        if args.only in (None, "prices"):
            _, failed, rows = update_prices(conn, args.symbols)
            ok = ok and failed == 0
        if args.only in (None, "cash"):
            update_cash_rates(conn)
        if args.only in (None, "macro"):
            update_macro(conn)
    finally:
        conn.close()
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
