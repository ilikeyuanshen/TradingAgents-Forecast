"""AKShare data vendor integration.

AKShare is primarily useful for China A-share data. This module keeps the
public function signatures aligned with the existing vendor router so agents
can call the same tools while configuration selects the data provider.
"""

from __future__ import annotations

import time
import re
import unicodedata
from contextlib import suppress
from datetime import datetime
from functools import lru_cache
from io import StringIO
from typing import Annotated

import pandas as pd
from dateutil.relativedelta import relativedelta

from .errors import NoMarketDataError, VendorNotConfiguredError
from .stockstats_utils import _assert_ohlcv_not_stale


def _ak():
    try:
        import akshare as ak  # type: ignore
    except ImportError as exc:
        raise VendorNotConfiguredError(
            "AKShare is not installed. Install it with `pip install akshare` "
            "or choose another data vendor."
        ) from exc
    return ak


def _is_a_share_symbol(symbol: str) -> bool:
    value = str(symbol or "").strip().upper()
    if value.endswith((".SZ", ".SS", ".SH")):
        value = value.split(".", 1)[0]
    return len(value) == 6 and value.isdigit()


def _contains_cjk(value: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(value or ""))


def is_a_share_symbol(symbol: str) -> bool:
    """Return whether ``symbol`` is a China A-share code AKShare can query."""
    if _is_a_share_symbol(symbol):
        return True
    if _contains_cjk(symbol):
        with suppress(Exception):
            return resolve_a_share_identity(symbol) is not None
    return False


def _a_share_suffix(code: str) -> str:
    return ".SS" if str(code).startswith(("5", "6", "9")) else ".SZ"


def canonical_a_share_symbol(symbol: str) -> str:
    code = _ak_symbol(symbol)
    return f"{code}{_a_share_suffix(code)}"


def _ak_symbol(symbol: str) -> str:
    value = str(symbol or "").strip().upper()
    if value.endswith((".SZ", ".SS", ".SH")):
        value = value.split(".", 1)[0]
    if _is_a_share_symbol(value):
        return value
    if _contains_cjk(value):
        with suppress(Exception):
            identity = resolve_a_share_identity(value)
            if identity and identity.get("code"):
                return str(identity["code"]).zfill(6)
    if not _is_a_share_symbol(value):
        raise NoMarketDataError(
            symbol,
            value,
            "AKShare vendor currently supports China A-share six-digit symbols",
        )
    return value


def _ak_em_symbol(symbol: str) -> str:
    code = _ak_symbol(symbol)
    return f"SH{code}" if code.startswith(("5", "6", "9")) else f"SZ{code}"


def _ak_prefixed_symbol(symbol: str) -> str:
    code = _ak_symbol(symbol)
    return f"sh{code}" if code.startswith(("5", "6", "9")) else f"sz{code}"


def _ak_date(value: str) -> str:
    return datetime.strptime(value, "%Y-%m-%d").strftime("%Y%m%d")


def _ak_call(func, *args, retries: int = 3, **kwargs):
    last_error = None
    for attempt in range(retries):
        try:
            return func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - AKShare endpoints can fail transiently
            last_error = exc
            if attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
    raise last_error


def _ak_call_without_pandas_string_inference(func, *args, **kwargs):
    """Call AKShare with pandas string inference disabled when available.

    AKShare 1.18.x can hit a pyarrow regex error under newer pandas when
    ``future.infer_string`` is enabled. Keeping this workaround local avoids
    changing global pandas behavior for the rest of the app.
    """
    original = None
    has_option = False
    with suppress(Exception):
        original = pd.get_option("future.infer_string")
        has_option = True
        pd.set_option("future.infer_string", False)
    try:
        return _ak_call(func, *args, **kwargs)
    finally:
        if has_option:
            with suppress(Exception):
                pd.set_option("future.infer_string", original)


def _normalize_lookup_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", normalized).strip().upper()


@lru_cache(maxsize=1)
def _stock_code_name_frame() -> pd.DataFrame:
    ak = _ak()
    stdout = StringIO()
    stderr = StringIO()
    with suppress(Exception):
        # AKShare may print a tqdm progress bar while building the code-name
        # table. Keep local web/CLI output clean.
        from contextlib import redirect_stderr, redirect_stdout

        with redirect_stdout(stdout), redirect_stderr(stderr):
            data = _ak_call_without_pandas_string_inference(ak.stock_info_a_code_name)
        return _prepare_code_name_frame(data)

    data = _ak_call_without_pandas_string_inference(ak.stock_info_a_code_name)
    return _prepare_code_name_frame(data)


def _prepare_code_name_frame(data: pd.DataFrame) -> pd.DataFrame:
    if data is None or data.empty:
        raise NoMarketDataError("", "", "AKShare returned no A-share code-name rows")
    frame = data.rename(columns={"code": "code", "name": "name"}).copy()
    if "code" not in frame.columns or "name" not in frame.columns:
        raise NoMarketDataError("", "", "AKShare code-name table missing code/name columns")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["name"] = frame["name"].astype(str).str.strip()
    frame["lookup_name"] = frame["name"].map(_normalize_lookup_text)
    return frame[["code", "name", "lookup_name"]].dropna()


@lru_cache(maxsize=512)
def resolve_a_share_identity(query: str) -> dict | None:
    """Resolve a user A-share code/name to canonical symbol metadata.

    Returns None when the query is not recognisable as a China A-share.
    """
    raw = str(query or "").strip()
    if not raw:
        return None

    if _is_a_share_symbol(raw):
        code = _ak_symbol(raw)
        name = ""
        with suppress(Exception):
            frame = _stock_code_name_frame()
            rows = frame[frame["code"] == code]
            if not rows.empty:
                name = str(rows.iloc[0]["name"]).strip()
        return {
            "symbol": canonical_a_share_symbol(code),
            "code": code,
            "company_name": name,
            "name": name,
            "exchange": "SSE" if _a_share_suffix(code) == ".SS" else "SZSE",
            "quote_type": "EQUITY",
            "market": "China A-share",
        }

    lookup = _normalize_lookup_text(raw)
    if not lookup or lookup.isascii():
        return None

    frame = _stock_code_name_frame()
    matches = frame[frame["lookup_name"] == lookup]
    if matches.empty:
        contains = frame[frame["lookup_name"].str.contains(re.escape(lookup), na=False)]
        if len(contains) == 1:
            matches = contains
    if matches.empty:
        return None

    row = matches.iloc[0]
    code = str(row["code"]).zfill(6)
    name = str(row["name"]).strip()
    return {
        "symbol": canonical_a_share_symbol(code),
        "code": code,
        "company_name": name,
        "name": name,
        "exchange": "SSE" if _a_share_suffix(code) == ".SS" else "SZSE",
        "quote_type": "EQUITY",
        "market": "China A-share",
    }


def _find_column(data: pd.DataFrame, *candidates: str) -> str | None:
    for name in candidates:
        if name in data.columns:
            return name
    return None


AK_OHLCV_COLUMNS = {
    "date": "Date",
    "open": "Open",
    "close": "Close",
    "high": "High",
    "low": "Low",
    "volume": "Volume",
    "amount": "Volume",
    "\u65e5\u671f": "Date",
    "\u5f00\u76d8": "Open",
    "\u6700\u9ad8": "High",
    "\u6700\u4f4e": "Low",
    "\u6536\u76d8": "Close",
    "\u6210\u4ea4\u91cf": "Volume",
    "\u6210\u4ea4\u989d": "Amount",
    "\u632f\u5e45": "Amplitude",
    "\u6da8\u8dcc\u5e45": "PctChange",
    "\u6da8\u8dcc\u989d": "Change",
    "\u6362\u624b\u7387": "Turnover",
}


def _normalize_ohlcv(data: pd.DataFrame, symbol: str) -> pd.DataFrame:
    code = _ak_symbol(symbol)
    if data is None or data.empty:
        raise NoMarketDataError(symbol, code, "AKShare returned no OHLCV rows")

    data = data.rename(columns={key: value for key, value in AK_OHLCV_COLUMNS.items() if key in data.columns})
    required = ["Date", "Open", "High", "Low", "Close", "Volume"]
    missing = [col for col in required if col not in data.columns]
    if missing:
        raise NoMarketDataError(symbol, code, f"missing AKShare columns: {missing}")

    data = data.copy()
    data["Date"] = pd.to_datetime(data["Date"], errors="coerce")
    for col in [c for c in data.columns if c != "Date"]:
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data = data.dropna(subset=["Date", "Close"])
    data = data.sort_values("Date")
    ordered = [
        "Date",
        "Open",
        "Close",
        "High",
        "Low",
        "Volume",
        "Amount",
        "Amplitude",
        "PctChange",
        "Change",
        "Turnover",
    ]
    return data[[col for col in ordered if col in data.columns]]


def _get_ohlcv(symbol: str, start_date: str, end_date: str, *, adjust: str = "qfq") -> pd.DataFrame:
    ak = _ak()
    code = _ak_symbol(symbol)
    try:
        data = _ak_call(
            ak.stock_zh_a_hist,
            symbol=code,
            period="daily",
            start_date=_ak_date(start_date),
            end_date=_ak_date(end_date),
            adjust=adjust,
        )
    except Exception:
        data = _ak_call(
            ak.stock_zh_a_hist_tx,
            symbol=_ak_prefixed_symbol(symbol),
            start_date=_ak_date(start_date),
            end_date=_ak_date(end_date),
            adjust=adjust,
        )
    frame = _normalize_ohlcv(data, symbol)
    frame = frame[(frame["Date"] >= pd.to_datetime(start_date)) & (frame["Date"] <= pd.to_datetime(end_date))]
    _assert_ohlcv_not_stale(frame, end_date, symbol, code)
    return frame


def get_stock(
    symbol: Annotated[str, "ticker symbol of the company"],
    start_date: Annotated[str, "Start date in yyyy-mm-dd format"],
    end_date: Annotated[str, "End date in yyyy-mm-dd format"],
) -> str:
    """Get China A-share OHLCV from AKShare."""
    data = _get_ohlcv(symbol, start_date, end_date)
    for col in ["Open", "High", "Low", "Close", "Amount", "Amplitude", "PctChange", "Change", "Turnover"]:
        if col in data.columns:
            data[col] = pd.to_numeric(data[col], errors="coerce").round(2)
    csv_string = data.to_csv(index=False)
    code = _ak_symbol(symbol)
    header = f"# AKShare stock data for {code} from {start_date} to {end_date}\n"
    header += f"# Total records: {len(data)}\n"
    header += f"# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + csv_string


AK_NEWS_COLUMNS = {
    "\u5173\u952e\u8bcd": "Keyword",
    "\u65b0\u95fb\u6807\u9898": "Title",
    "\u65b0\u95fb\u5185\u5bb9": "Content",
    "\u53d1\u5e03\u65f6\u95f4": "PublishedAt",
    "\u6587\u7ae0\u6765\u6e90": "Source",
    "\u65b0\u95fb\u94fe\u63a5": "URL",
}


def get_news(
    ticker: Annotated[str, "ticker symbol"],
    start_date: Annotated[str, "Start date in yyyy-mm-dd format"],
    end_date: Annotated[str, "End date in yyyy-mm-dd format"],
) -> str:
    """Get China A-share company news from AKShare."""
    ak = _ak()
    code = _ak_symbol(ticker)
    data = _ak_call_without_pandas_string_inference(ak.stock_news_em, symbol=code)
    if data is None or data.empty:
        return f"No AKShare news found for {code} between {start_date} and {end_date}"

    frame = data.rename(columns={key: value for key, value in AK_NEWS_COLUMNS.items() if key in data.columns}).copy()
    if "PublishedAt" in frame.columns:
        frame["PublishedAt"] = pd.to_datetime(frame["PublishedAt"], errors="coerce")
        start = pd.to_datetime(start_date)
        end = pd.to_datetime(end_date) + pd.Timedelta(days=1)
        frame = frame[(frame["PublishedAt"].isna()) | ((frame["PublishedAt"] >= start) & (frame["PublishedAt"] < end))]
        frame = frame.sort_values("PublishedAt", ascending=False, na_position="last")

    if frame.empty:
        return f"No AKShare news found for {code} between {start_date} and {end_date}"

    max_rows = 20
    lines = [f"## AKShare News for {code}, from {start_date} to {end_date}:", ""]
    for _, row in frame.head(max_rows).iterrows():
        title = str(row.get("Title") or "Untitled").strip()
        source = str(row.get("Source") or "Unknown").strip()
        published = row.get("PublishedAt")
        published_text = ""
        if isinstance(published, pd.Timestamp) and not pd.isna(published):
            published_text = published.strftime("%Y-%m-%d %H:%M")
        content = str(row.get("Content") or "").strip()
        url = str(row.get("URL") or "").strip()

        suffix_parts = [part for part in (source, published_text) if part]
        suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
        lines.append(f"### {title}{suffix}")
        if content:
            lines.append(content[:800])
        if url:
            lines.append(f"Link: {url}")
        lines.append("")
    return "\n".join(lines).strip()


INDICATOR_DESCRIPTIONS = {
    "close_50_sma": "50 SMA: A medium-term trend indicator.",
    "close_200_sma": "200 SMA: A long-term trend benchmark.",
    "close_10_ema": "10 EMA: A responsive short-term average.",
    "macd": "MACD: Computes momentum via differences of EMAs.",
    "macds": "MACD Signal: EMA smoothing of the MACD line.",
    "macdh": "MACD Histogram: Gap between MACD and signal.",
    "rsi": "RSI: Measures momentum to flag overbought/oversold conditions.",
    "boll": "Bollinger Middle: A 20 SMA serving as the basis for Bollinger Bands.",
    "boll_ub": "Bollinger Upper Band.",
    "boll_lb": "Bollinger Lower Band.",
    "atr": "ATR: Averages true range to measure volatility.",
    "vwma": "VWMA: A moving average weighted by volume.",
    "mfi": "MFI: Momentum indicator using price and volume.",
}


def get_indicator(
    symbol: Annotated[str, "ticker symbol of the company"],
    indicator: Annotated[str, "technical indicator to get the analysis and report of"],
    curr_date: Annotated[str, "The current trading date you are trading on, YYYY-mm-dd"],
    look_back_days: Annotated[int, "how many days to look back"],
) -> str:
    """Calculate stockstats indicators using AKShare OHLCV."""
    from stockstats import wrap

    indicator = str(indicator or "").strip().lower()
    if indicator not in INDICATOR_DESCRIPTIONS:
        raise ValueError(
            f"Indicator {indicator} is not supported. Please choose from: {list(INDICATOR_DESCRIPTIONS)}"
        )

    curr_date_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start_dt = curr_date_dt - relativedelta(days=max(int(look_back_days), 30) + 260)
    data = _get_ohlcv(symbol, start_dt.strftime("%Y-%m-%d"), curr_date)
    stats = wrap(data[["Date", "Open", "High", "Low", "Close", "Volume"]].copy())
    stats["Date"] = pd.to_datetime(stats["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    stats[indicator]

    before = curr_date_dt - relativedelta(days=int(look_back_days))
    date_values = []
    current = curr_date_dt
    while current >= before:
        date_str = current.strftime("%Y-%m-%d")
        rows = stats[stats["Date"] == date_str]
        if rows.empty:
            value = "N/A: Not a trading day (weekend or holiday)"
        else:
            raw_value = rows[indicator].iloc[-1]
            value = "N/A" if pd.isna(raw_value) else str(raw_value)
        date_values.append((date_str, value))
        current = current - relativedelta(days=1)

    ind_string = "".join(f"{date_str}: {value}\n" for date_str, value in date_values)
    return (
        f"## AKShare {indicator} values from {before.strftime('%Y-%m-%d')} to {curr_date}:\n\n"
        + ind_string
        + "\n\n"
        + INDICATOR_DESCRIPTIONS[indicator]
    )


def _latest_before(data: pd.DataFrame, date_col: str, curr_date: str | None) -> pd.DataFrame:
    if data is None or data.empty or not curr_date or date_col not in data.columns:
        return data
    frame = data.copy()
    frame[date_col] = pd.to_datetime(frame[date_col], errors="coerce")
    cutoff = pd.to_datetime(curr_date)
    frame = frame[frame[date_col] <= cutoff]
    return frame


def _frame_to_report(title: str, data: pd.DataFrame, symbol: str, curr_date: str | None = None) -> str:
    if data is None or data.empty:
        raise NoMarketDataError(symbol, _ak_symbol(symbol), f"no {title} data")
    header = f"# AKShare {title} for {_ak_symbol(symbol)}"
    if curr_date:
        header += f" as of {curr_date}"
    header += f"\n# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + data.to_csv(index=False)


def get_fundamentals(
    ticker: Annotated[str, "ticker symbol"],
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    """Get A-share profile and financial indicators from AKShare."""
    ak = _ak()
    code = _ak_symbol(ticker)
    sections = []

    try:
        spot = ak.stock_individual_info_em(symbol=code)
        if spot is not None and not spot.empty:
            sections.append("## Company profile\n" + spot.to_csv(index=False))
    except Exception as exc:  # noqa: BLE001 - another AKShare endpoint may still work
        sections.append(f"## Company profile\nUnavailable from AKShare: {exc}")

    try:
        year = pd.to_datetime(curr_date).year if curr_date else datetime.now().year
        indicators = ak.stock_financial_analysis_indicator(
            symbol=code,
            start_year=str(max(1990, year - 5)),
        )
        if indicators is not None and not indicators.empty:
            date_col = _find_column(indicators, "\u65e5\u671f") or indicators.columns[0]
            indicators = _latest_before(indicators, date_col, curr_date)
            sections.append("## Financial analysis indicators\n" + indicators.head(20).to_csv(index=False))
    except Exception as exc:  # noqa: BLE001
        sections.append(f"## Financial analysis indicators\nUnavailable from AKShare: {exc}")

    if not sections:
        raise NoMarketDataError(ticker, code, "no AKShare fundamentals data")

    header = f"# AKShare fundamentals for {code}"
    if curr_date:
        header += f" as of {curr_date}"
    header += f"\n# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + "\n\n".join(sections)


def _statement(symbol: str, curr_date: str | None, title: str, *endpoint_names: str) -> str:
    ak = _ak()
    code = _ak_em_symbol(symbol)
    last_error = None
    for endpoint_name in endpoint_names:
        endpoint = getattr(ak, endpoint_name, None)
        if endpoint is None:
            continue
        try:
            data = endpoint(symbol=code)
            if data is None or data.empty:
                continue
            date_col = _find_column(
                data,
                "REPORT_DATE",
                "REPORT_DATE_NAME",
                "\u62a5\u544a\u65e5",
                "\u62a5\u544a\u671f",
                "\u65e5\u671f",
            ) or data.columns[0]
            data = _latest_before(data, date_col, curr_date)
            return _frame_to_report(title, data.head(12), symbol, curr_date)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
    detail = f"last AKShare error: {last_error}" if last_error else "no supported AKShare endpoint found"
    raise NoMarketDataError(symbol, code, f"no {title} data ({detail})")


def get_balance_sheet(
    ticker: Annotated[str, "ticker symbol"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    return _statement(
        ticker,
        curr_date,
        f"balance sheet ({freq})",
        "stock_balance_sheet_by_report_em",
        "stock_balance_sheet_by_yearly_em",
    )


def get_cashflow(
    ticker: Annotated[str, "ticker symbol"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    return _statement(
        ticker,
        curr_date,
        f"cash flow ({freq})",
        "stock_cash_flow_sheet_by_report_em",
        "stock_cash_flow_sheet_by_yearly_em",
    )


def get_income_statement(
    ticker: Annotated[str, "ticker symbol"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    return _statement(
        ticker,
        curr_date,
        f"income statement ({freq})",
        "stock_profit_sheet_by_report_em",
        "stock_profit_sheet_by_yearly_em",
    )
