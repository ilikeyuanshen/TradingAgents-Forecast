"""Deterministic market-data verification snapshot.

The market analyst is an LLM that can confabulate exact numbers. This module
computes a ground-truth snapshot (latest OHLCV row on or before the analysis
date, common indicators, recent closes) the analyst is told to treat as the
source of truth for exact numeric claims. Deterministic, no LLM involved.
"""

from __future__ import annotations

from collections.abc import Iterable
from io import StringIO

import pandas as pd
from stockstats import wrap

from tradingagents.dataflows.interface import route_to_vendor

# A fixed, common indicator set so the snapshot is the same shape every run.
DEFAULT_SNAPSHOT_INDICATORS: tuple[str, ...] = (
    "close_10_ema", "close_50_sma", "close_200_sma",
    "rsi", "boll", "boll_ub", "boll_lb",
    "macd", "macds", "macdh", "atr",
)


def _strip_vendor_header(text: str) -> str:
    """Return just the CSV payload from a vendor response string."""
    if not text or text.startswith("NO_DATA_AVAILABLE"):
        raise ValueError(text or "No market data returned by the configured vendor chain.")
    rows = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not rows:
        raise ValueError("Configured vendor returned no parseable CSV rows.")
    return "\n".join(rows)


def _ensure_date_column(data: pd.DataFrame) -> pd.DataFrame:
    """Normalize vendor CSV date columns to ``Date``."""
    if "Date" in data.columns:
        return data
    for candidate in ("date", "Datetime", "datetime", "index"):
        if candidate in data.columns:
            return data.rename(columns={candidate: "Date"})
    if len(data.columns) > 0:
        first = data.columns[0]
        parsed = pd.to_datetime(data[first], errors="coerce")
        if parsed.notna().sum() >= max(1, len(data) // 2):
            return data.rename(columns={first: "Date"})
    return data


def load_configured_ohlcv_range(symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
    """Load normalized OHLCV through the configured vendor chain for a date range."""
    start = pd.to_datetime(start_date, errors="coerce")
    end = pd.to_datetime(end_date, errors="coerce")
    if pd.isna(start) or pd.isna(end):
        raise ValueError(f"Invalid OHLCV date range: {start_date!r} to {end_date!r}")
    start = start.normalize()
    end = end.normalize()

    raw = route_to_vendor(
        "get_stock_data",
        symbol,
        start.strftime("%Y-%m-%d"),
        end.strftime("%Y-%m-%d"),
    )
    data = pd.read_csv(StringIO(_strip_vendor_header(raw)))
    data = _ensure_date_column(data)
    if "Date" not in data.columns:
        raise ValueError("Configured vendor OHLCV data has no date column.")

    data["Date"] = pd.to_datetime(data["Date"], errors="coerce")
    data = data.dropna(subset=["Date"])
    price_cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in data.columns]
    data[price_cols] = data[price_cols].apply(pd.to_numeric, errors="coerce")
    data = data.dropna(subset=["Close"])
    data[price_cols] = data[price_cols].ffill().bfill()
    data = data[(data["Date"] >= start) & (data["Date"] <= end)].sort_values("Date")
    return data


def _load_configured_ohlcv(symbol: str, curr_date: str) -> pd.DataFrame:
    """Load five years of OHLCV through the configured vendor chain."""
    cutoff = pd.to_datetime(curr_date, errors="coerce")
    if pd.isna(cutoff):
        raise ValueError(f"Invalid analysis date: {curr_date!r}")
    cutoff = cutoff.normalize()
    start = (cutoff - pd.DateOffset(years=5)).strftime("%Y-%m-%d")
    return load_configured_ohlcv_range(symbol, start, cutoff.strftime("%Y-%m-%d"))


def _verified_rows(symbol: str, curr_date: str) -> pd.DataFrame:
    """OHLCV on or before curr_date, date-sorted. Raises if nothing usable.

    The configured vendor chain receives ``curr_date`` as the request end date,
    but we re-apply the cutoff defensively. This is a verification path, so it
    must not trust its input to be pre-filtered.
    """
    data = _load_configured_ohlcv(symbol, curr_date)
    if data is None or data.empty:
        raise ValueError(f"No OHLCV data available for {symbol}.")

    df = data.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"])
    df = df[df["Date"] <= pd.to_datetime(curr_date)].sort_values("Date")
    if df.empty:
        raise ValueError(f"No OHLCV rows on or before {curr_date} for {symbol}.")
    return df


def _fmt(value) -> str:
    if value is None or pd.isna(value):
        return "N/A"
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def build_verified_market_snapshot(
    symbol: str,
    curr_date: str,
    look_back_days: int = 30,
    indicators: Iterable[str] | None = None,
) -> str:
    """Render a ground-truth snapshot: latest OHLCV row, indicators, recent closes."""
    # `df` keeps the original capitalized OHLCV columns. stockstats `wrap()`
    # lowercases columns and adds indicator columns, so read raw prices from
    # `df` and indicators from `stock_df`.
    df = _verified_rows(symbol, curr_date)
    stock_df = wrap(df.copy())

    selected = tuple(indicators or DEFAULT_SNAPSHOT_INDICATORS)
    indicator_values: dict[str, str] = {}
    for name in selected:
        try:
            stock_df[name]  # triggers stockstats calculation
            indicator_values[name] = _fmt(stock_df.iloc[-1][name])
        except Exception as exc:  # noqa: BLE001 - one bad indicator should not sink the snapshot
            indicator_values[name] = f"N/A ({type(exc).__name__})"

    latest = df.iloc[-1]
    latest_date = _fmt(latest["Date"])
    window = max(1, min(int(look_back_days), 30))
    recent = df.tail(window)

    lines = [
        f"## Verified market data snapshot for {symbol.upper()}",
        "",
        f"- Requested analysis date: {curr_date}",
        f"- Latest trading row used: {latest_date}",
        "- Rows after the requested analysis date are excluded before verification.",
        "",
        "### Latest verified OHLCV row",
        "",
        "| Field | Value |",
        "|---|---:|",
    ]
    for field in ("Open", "High", "Low", "Close", "Volume"):
        lines.append(f"| {field} | {_fmt(latest.get(field))} |")

    lines += ["", "### Verified technical indicators (latest row)", "",
              "| Indicator | Value |", "|---|---:|"]
    for name, value in indicator_values.items():
        lines.append(f"| {name} | {value} |")

    lines += ["", f"### Recent verified closes (last {len(recent)} rows)", "",
              "| Date | Close |", "|---|---:|"]
    for _, row in recent.iterrows():
        lines.append(f"| {_fmt(row['Date'])} | {_fmt(row.get('Close'))} |")

    lines += [
        "",
        "Use this snapshot as the source of truth for exact OHLCV, price-level, "
        "and indicator-value claims. If another tool output conflicts with it, "
        "flag the discrepancy rather than inventing a reconciled number. Do not "
        "claim historical validation, support/resistance bounces, or exact "
        "percentage moves unless directly supported by tool output with concrete "
        "dates and prices.",
    ]
    return "\n".join(lines)
