from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.dataflows.stockstats_utils import yf_retry
from tradingagents.dataflows.symbol_utils import normalize_symbol
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.llm_clients import create_llm_client
from webapp import sector_service


STATIC_DIR = Path(__file__).resolve().parent / "static"
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def _error_payload(exc: Exception) -> dict:
    return {
        "status": "error",
        "message": str(exc),
        "error_type": type(exc).__name__,
        "traceback": traceback.format_exc(limit=8),
    }

SECTOR_ETFS = [
    {"symbol": "XLK", "name": "信息技术", "theme": "软件、硬件、半导体"},
    {"symbol": "XLC", "name": "通信服务", "theme": "互联网平台、媒体、通信"},
    {"symbol": "XLY", "name": "可选消费", "theme": "汽车、零售、休闲消费"},
    {"symbol": "XLP", "name": "必需消费", "theme": "食品、日用品、防御消费"},
    {"symbol": "XLE", "name": "能源", "theme": "油气、能源设备与服务"},
    {"symbol": "XLF", "name": "金融", "theme": "银行、保险、资本市场"},
    {"symbol": "XLV", "name": "医疗保健", "theme": "制药、医疗设备、服务"},
    {"symbol": "XLI", "name": "工业", "theme": "制造、运输、国防、工程"},
    {"symbol": "XLB", "name": "材料", "theme": "化工、金属、建材"},
    {"symbol": "XLRE", "name": "房地产", "theme": "REITs、地产服务"},
    {"symbol": "XLU", "name": "公用事业", "theme": "电力、燃气、水务"},
]


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    raw = handler.rfile.read(length).decode("utf-8")
    return json.loads(raw or "{}")


def _sanitize_config() -> dict:
    keys = [
        "llm_provider",
        "deep_think_llm",
        "quick_think_llm",
        "backend_url",
        "output_language",
        "results_dir",
        "memory_log_path",
        "reflection_preprocess_enabled",
        "reflection_preprocess_days",
        "reflection_error_threshold_pct",
    ]
    return {key: DEFAULT_CONFIG.get(key) for key in keys}


def _normalize_user_ticker(value: str, default: str = "") -> str:
    raw = str(value or "").strip()
    if not raw:
        raw = default
    if not raw:
        raise ValueError("Ticker 不能为空")
    canonical = normalize_symbol(raw).strip().upper()
    try:
        return safe_ticker_component(canonical)
    except ValueError as exc:
        raise ValueError(
            f"无法识别股票输入：{raw}。请使用证券代码（如 002050.SZ）"
            "或 AKShare 可识别的股票名称。"
        ) from exc


def _load_memory_entries(ticker: str | None = None, limit: int = 30) -> list[dict]:
    log = TradingMemoryLog(DEFAULT_CONFIG)
    entries = log.load_entries()
    if ticker:
        ticker = _normalize_user_ticker(ticker)
        entries = [entry for entry in entries if entry.get("ticker") == ticker]
    rows = []
    for entry in reversed(entries[-limit:]):
        entry_id = hashlib.sha1(
            "\0".join(
                [
                    str(entry.get("date", "")),
                    str(entry.get("ticker", "")),
                    str(entry.get("rating", "")),
                    str(entry.get("raw", "")),
                    str(entry.get("decision", ""))[:500],
                ]
            ).encode("utf-8", errors="ignore")
        ).hexdigest()[:16]
        rows.append(
            {
                "id": entry_id,
                "date": entry.get("date"),
                "ticker": entry.get("ticker"),
                "rating": entry.get("rating"),
                "pending": entry.get("pending"),
                "raw": entry.get("raw"),
                "alpha": entry.get("alpha"),
                "holding": entry.get("holding"),
                "decision": entry.get("decision", ""),
                "reflection": entry.get("reflection", ""),
                "price_forecasts": entry.get("price_forecasts", []),
            }
        )
    return rows


def _state_log_path(ticker: str, date: str) -> Path:
    safe_ticker = _normalize_user_ticker(ticker)
    return (
        Path(DEFAULT_CONFIG["results_dir"]).expanduser()
        / safe_ticker
        / "TradingAgentsStrategy_logs"
        / f"full_states_log_{date}.json"
    )


def _state_path_meta(path: Path) -> tuple[str, str]:
    ticker = path.parents[1].name
    date = path.stem.replace("full_states_log_", "")
    return ticker, date


def _read_state_path(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _state_has_report_payload(state: dict) -> bool:
    if not isinstance(state, dict):
        return False
    return bool(
        state.get("final_trade_decision")
        or (state.get("risk_debate_state") or {}).get("judge_decision")
        or state.get("market_report")
    )


def _discover_runs(limit: int = 80) -> list[dict]:
    root = Path(DEFAULT_CONFIG["results_dir"]).expanduser()
    if not root.exists():
        return []
    runs = []
    paths = sorted(
        root.glob("*/TradingAgentsStrategy_logs/full_states_log_*.json"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )
    for path in paths:
        try:
            modified = path.stat().st_mtime
            state = _read_state_path(path)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not _state_has_report_payload(state):
            continue
        ticker, date = _state_path_meta(path)
        ticker = state.get("company_of_interest") or ticker
        date = state.get("trade_date") or date
        runs.append(
            {
                "ticker": ticker,
                "date": date,
                "path": str(path),
                "modified": modified,
                "modified_label": time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(modified)
                ),
            }
        )
        if len(runs) >= limit:
            break
    return runs


def _find_latest_state_path(ticker: str | None = None, date: str | None = None) -> Path | None:
    root = Path(DEFAULT_CONFIG["results_dir"]).expanduser()
    if not root.exists():
        return None
    paths = sorted(
        root.glob("*/TradingAgentsStrategy_logs/full_states_log_*.json"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )
    ticker_norm = _normalize_user_ticker(ticker).upper() if ticker else None
    for path in paths:
        path_ticker, path_date = _state_path_meta(path)
        if ticker_norm and path_ticker.upper() != safe_ticker_component(ticker_norm).upper():
            continue
        if date and path_date != date:
            continue
        try:
            state = _read_state_path(path)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if _state_has_report_payload(state):
            return path
    return None


def _load_state_from_disk(ticker: str = "", date: str = "") -> tuple[dict, str, str]:
    ticker = _normalize_user_ticker(ticker) if ticker else ""
    if ticker and date:
        path = _state_log_path(ticker, date)
    else:
        path = _find_latest_state_path(ticker or None, date or None)
        if path is None:
            raise FileNotFoundError("No saved report found")
    if not path.exists():
        raise FileNotFoundError(f"No saved run found for {ticker} on {date}")
    state = _read_state_path(path)
    resolved_ticker, resolved_date = _state_path_meta(path)
    resolved_ticker = state.get("company_of_interest") or ticker or resolved_ticker
    resolved_date = state.get("trade_date") or date or resolved_date
    return state, resolved_ticker, resolved_date


def _parse_forecast_float(value: str) -> float | None:
    cleaned = re.sub(r"[^0-9.+-]", "", str(value or "").replace(",", ""))
    if cleaned in {"", "+", "-", ".", "+.", "-."}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _extract_forecasts_from_markdown(final_decision: str) -> list[dict]:
    forecasts = []
    in_table = False
    for raw_line in str(final_decision or "").splitlines():
        line = raw_line.strip()
        if line.lower().startswith("**price forecasts**"):
            in_table = True
            continue
        if not in_table:
            continue
        if not line:
            continue
        if not line.startswith("|"):
            if forecasts:
                break
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        first = cells[0].lower()
        separator = first.replace("-", "").replace(":", "").strip()
        if first == "target date" or not separator:
            continue
        forecasts.append(
            {
                "target_date": cells[0],
                "low": _parse_forecast_float(cells[1]),
                "high": _parse_forecast_float(cells[2]),
                "confidence": cells[3].lower() or None,
                "rationale": cells[4],
            }
        )
    return forecasts


def _extract_forecasts(final_decision: str) -> list[dict]:
    extractor = getattr(TradingMemoryLog, "extract_price_forecasts", None)
    if callable(extractor):
        return extractor(final_decision or "")
    return _extract_forecasts_from_markdown(final_decision)


def _normalize_state(state: dict, ticker: str | None = None, date: str | None = None) -> dict:
    ticker = ticker or state.get("company_of_interest", "")
    date = date or state.get("trade_date", "")
    debate = state.get("investment_debate_state") or {}
    risk = state.get("risk_debate_state") or {}
    final_decision = state.get("final_trade_decision") or risk.get("judge_decision", "")
    return {
        "input": {
            "ticker": ticker,
            "date": date,
            "asset_type": state.get("asset_type", "stock"),
        },
        "reports": {
            "market": state.get("market_report", ""),
            "sentiment": state.get("sentiment_report", ""),
            "news": state.get("news_report", ""),
            "fundamentals": state.get("fundamentals_report", ""),
            "reflection": state.get("reflection_report", ""),
        },
        "research": {
            "bull": debate.get("bull_history", ""),
            "bear": debate.get("bear_history", ""),
            "manager": debate.get("judge_decision") or state.get("investment_plan", ""),
            "history": debate.get("history", ""),
        },
        "trader": state.get("trader_investment_plan", ""),
        "risk": {
            "aggressive": risk.get("aggressive_history", ""),
            "conservative": risk.get("conservative_history", ""),
            "neutral": risk.get("neutral_history", ""),
            "manager": risk.get("judge_decision", ""),
            "history": risk.get("history", ""),
        },
        "decision": final_decision,
        "forecasts": _extract_forecasts(final_decision),
        "raw_state": state,
    }


def _provider_kwargs(config: dict) -> dict:
    kwargs = {}
    provider = config.get("llm_provider", "").lower()
    if provider == "google" and config.get("google_thinking_level"):
        kwargs["thinking_level"] = config["google_thinking_level"]
    elif provider == "openai" and config.get("openai_reasoning_effort"):
        kwargs["reasoning_effort"] = config["openai_reasoning_effort"]
    elif provider == "anthropic" and config.get("anthropic_effort"):
        kwargs["effort"] = config["anthropic_effort"]
    temperature = config.get("temperature")
    if temperature is not None and temperature != "":
        kwargs["temperature"] = float(temperature)
    return kwargs


def _make_llm(kind: str = "quick"):
    config = DEFAULT_CONFIG.copy()
    model = config["deep_think_llm"] if kind == "deep" else config["quick_think_llm"]
    client = create_llm_client(
        provider=config["llm_provider"],
        model=model,
        base_url=config.get("backend_url"),
        **_provider_kwargs(config),
    )
    return client.get_llm()


def _message_text(response) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


def _is_retryable_llm_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "engine_overloaded",
            "overloaded",
            "rate limit",
            "ratelimit",
            "429",
            "temporarily unavailable",
            "timeout",
            "timed out",
        )
    )


def _invoke_single_agent(prompt: str, kind: str = "quick", retries: int = 3) -> str:
    llm = _make_llm(kind)
    last_error: Exception | None = None
    for attempt in range(max(1, int(retries))):
        try:
            return _message_text(llm.invoke(prompt)).strip()
        except Exception as exc:  # noqa: BLE001 - provider SDKs use several exception classes
            last_error = exc
            if not _is_retryable_llm_error(exc) or attempt >= retries - 1:
                raise
            time.sleep(min(2 ** attempt, 8))
    raise last_error or RuntimeError("LLM call failed")


def _pct(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value * 100, 2)


def _return_from_close(closes, days: int) -> float | None:
    if len(closes) <= days:
        return None
    prev = float(closes.iloc[-days - 1])
    latest = float(closes.iloc[-1])
    if prev == 0:
        return None
    return (latest / prev) - 1


def _collect_sector_snapshot(
    trade_date: str,
    lookback_days: int = 120,
    sector_type: str = "market",
    max_candidates: int = 60,
) -> dict:
    return sector_service.collect_sector_snapshot(
        trade_date=trade_date,
        sector_type=sector_type,
        lookback_days=lookback_days,
        max_candidates=max_candidates,
    )


def _sector_prompt(snapshot: dict) -> str:
    return sector_service.sector_prompt(snapshot)


def _save_sector_report(trade_date: str, result: dict) -> None:
    sector_service.save_sector_report(result)


def _sector_report_dir() -> Path:
    return Path(DEFAULT_CONFIG["results_dir"]).expanduser() / "_sector"


def _sector_report_path(trade_date: str) -> Path:
    return _sector_report_dir() / f"sector_report_{trade_date}.json"


def _list_sector_reports(limit: int = 80, sector_type: str | None = None) -> list[dict]:
    return sector_service.list_sector_reports(sector_type=sector_type, limit=limit)


def _load_sector_report(date: str = "", sector_type: str = "market") -> dict:
    return sector_service.load_sector_report(date=date, sector_type=sector_type)


def _run_sector_job(job_id: str, payload: dict) -> None:
    date = str(payload.get("date") or "").strip()
    sector_type = str(payload.get("type") or payload.get("sector_type") or "market").strip()
    lookback_days = int(payload.get("lookback_days") or 120)
    default_candidates = {"market": 8, "industry": 60, "concept": 80}.get(sector_type, 80)
    max_candidates = int(payload.get("max_candidates") or default_candidates)
    with JOBS_LOCK:
        JOBS[job_id].update(
            {
                "status": "running",
                "mode": "sector",
                "message": f"正在收集{sector_service.SECTOR_TYPES.get(sector_type, '板块')}数据",
                "date": date,
                "type": sector_type,
            }
        )
    try:
        if not date:
            raise ValueError("板块分析需要日期")
        snapshot = _collect_sector_snapshot(
            date,
            lookback_days=lookback_days,
            sector_type=sector_type,
            max_candidates=max_candidates,
        )
        with JOBS_LOCK:
            JOBS[job_id]["message"] = "正在调用板块分析 Agent"
        report = _invoke_single_agent(_sector_prompt(snapshot), kind="quick")
        result = {
            "mode": "sector",
            **snapshot,
            "date": date,
            "report": report,
        }
        _save_sector_report(date, result)
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "complete",
                    "message": "板块分析完成",
                    "result": result,
                }
            )
    except Exception as exc:  # noqa: BLE001
        with JOBS_LOCK:
            JOBS[job_id].update(_error_payload(exc))


def _run_etf_job(job_id: str, payload: dict) -> None:
    keyword = str(payload.get("keyword") or payload.get("sector") or "").strip()
    date = str(payload.get("date") or "").strip()
    with JOBS_LOCK:
        JOBS[job_id].update(
            {
                "status": "running",
                "mode": "etf",
                "message": "正在搜索相关 ETF 与持仓",
                "keyword": keyword,
                "date": date,
            }
        )
    try:
        if not keyword:
            raise ValueError("ETF 分析需要板块关键词")
        if not date:
            raise ValueError("ETF 分析需要日期")
        seed = sector_service.build_etf_analysis(keyword, date, persist=False)
        with JOBS_LOCK:
            JOBS[job_id]["message"] = "正在调用 ETF 分析 Agent"
        report = _invoke_single_agent(sector_service.etf_prompt(seed), kind="quick")
        result = sector_service.build_etf_analysis(keyword, date, report=report)
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "complete",
                    "message": "ETF 分析完成",
                    "result": result,
                }
            )
    except Exception as exc:  # noqa: BLE001
        with JOBS_LOCK:
            JOBS[job_id].update(_error_payload(exc))


def _safe_watchlist_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    cleaned = cleaned.strip(" ._")
    if not cleaned:
        raise ValueError("自选股组合名称不能为空")
    return cleaned[:80]


def _watchlist_root() -> Path:
    root = Path(DEFAULT_CONFIG["results_dir"]).expanduser().parent / "watchlists"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _watchlist_dir(name: str) -> Path:
    return _watchlist_root() / _safe_watchlist_name(name)


def _watchlist_file(name: str) -> Path:
    return _watchlist_dir(name) / "tickers.json"


def _load_watchlist_tickers(name: str) -> list[str]:
    path = _watchlist_file(name)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [str(item).upper() for item in data.get("tickers", []) if str(item).strip()]


def _save_watchlist_tickers(name: str, tickers: list[str]) -> dict:
    folder = _watchlist_dir(name)
    folder.mkdir(parents=True, exist_ok=True)
    unique = []
    for ticker in tickers:
        value = _normalize_user_ticker(str(ticker))
        if value and value not in unique:
            unique.append(value)
    data = {
        "name": _safe_watchlist_name(name),
        "tickers": unique,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _watchlist_file(name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return data


def _list_watchlists() -> list[dict]:
    rows = []
    for folder in sorted(_watchlist_root().iterdir(), key=lambda p: p.name.lower()):
        if not folder.is_dir():
            continue
        file_path = folder / "tickers.json"
        if not file_path.exists():
            continue
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        rows.append(
            {
                "name": data.get("name") or folder.name,
                "tickers": data.get("tickers", []),
                "updated_at": data.get("updated_at", ""),
            }
        )
    return rows


def _compact_stock_report(report: dict) -> dict:
    return {
        "ticker": report.get("input", {}).get("ticker"),
        "date": report.get("input", {}).get("date"),
        "decision": str(report.get("decision", ""))[:4500],
        "market_report": str((report.get("reports") or {}).get("market", ""))[:2200],
        "reflection_report": str((report.get("reports") or {}).get("reflection", ""))[:1400],
        "forecasts": report.get("forecasts", []),
    }


def _watchlist_summary_prompt(name: str, date: str, reports: list[dict]) -> str:
    compact = [_compact_stock_report(item["report"]) for item in reports]
    return f"""你是自选股组合汇总 Agent。下面是组合“{name}”在 {date} 逐个运行 TA-Forecast 个股分析后的报告摘要。

请输出中文 Markdown：
1. 组合总览：整体机会、共同风险、市场风格。
2. 个股排序表：排名、Ticker、建议动作、吸引力、主要理由、主要风险。
3. 未来几天需要重点跟踪的价格区间或触发条件。
4. 最后给出组合层面的仓位建议，避免只重复单个报告。

个股报告摘要 JSON：
```json
{json.dumps(compact, ensure_ascii=False, indent=2)}
```"""


def _rating_from_decision(text: str) -> str:
    value = str(text or "")
    explicit = (
        re.search(r"\*\*Rating\*\*\s*:\s*([A-Za-z]+)", value, re.IGNORECASE)
        or re.search(r"Rating\s*:\s*\**([A-Za-z]+)", value, re.IGNORECASE)
        or re.search(r"评级\s*[:：]\s*([^\n]+)", value)
    )
    if explicit:
        return explicit.group(1).replace("*", "").strip()
    lowered = value.lower()
    if "strong buy" in lowered:
        return "Strong Buy"
    if "buy" in lowered or "买入" in value:
        return "Buy"
    if "sell" in lowered or "卖出" in value:
        return "Sell"
    if "hold" in lowered or "持有" in value:
        return "Hold"
    return "-"


def _local_watchlist_summary(name: str, date: str, reports: list[dict], errors: list[dict], reason: Exception | None = None) -> str:
    rows = []
    for item in reports:
        report = item.get("report") or {}
        ticker = item.get("ticker") or report.get("input", {}).get("ticker") or "-"
        decision = str(report.get("decision") or "")
        forecasts = report.get("forecasts") or []
        first_forecast = forecasts[0] if forecasts else {}
        price_range = "-"
        if first_forecast:
            price_range = f"{first_forecast.get('target_date', '-')}: {first_forecast.get('low', '-')} - {first_forecast.get('high', '-')}"
        reason_text = re.sub(r"\s+", " ", decision).strip()[:160] or "详见个股报告"
        rows.append(
            {
                "ticker": ticker,
                "signal": item.get("signal") or _rating_from_decision(decision),
                "rating": _rating_from_decision(decision),
                "price_range": price_range,
                "reason": reason_text,
            }
        )
    buy_count = sum(1 for row in rows if str(row["rating"]).lower() in {"buy", "strong buy", "overweight"})
    sell_count = sum(1 for row in rows if "sell" in str(row["rating"]).lower())
    hold_count = max(0, len(rows) - buy_count - sell_count)
    reason_line = f"\n\n> 自选股汇总 Agent 调用失败，已使用本地规则生成降级汇总。错误：{reason}" if reason else ""
    lines = [
        f"## {name} 自选股汇总（{date}）",
        reason_line.strip(),
        "",
        "### 组合总览",
        "",
        f"- 已完成 {len(rows)} 只标的分析；买入倾向 {buy_count} 只，持有/观望 {hold_count} 只，卖出/减仓倾向 {sell_count} 只。",
        f"- 个股分析失败 {len(errors)} 只，失败标的不会纳入排序。",
        "- 这是本地降级汇总，保留已有个股报告结论，不额外编造新的宏观或行业判断。",
        "",
        "### 个股排序表",
        "",
        "| 排名 | Ticker | 建议动作 | 价格区间/触发 | 主要理由 |",
        "|---:|---|---|---|---|",
    ]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"| {index} | {row['ticker']} | {row['rating'] or row['signal']} | {row['price_range']} | {row['reason']} |"
        )
    if errors:
        lines.extend(["", "### 失败标的", ""])
        for error in errors:
            lines.append(f"- {error.get('ticker', '-')}: {error.get('message', '未知错误')}")
    lines.extend(
        [
            "",
            "### 仓位建议",
            "",
            "- 在模型服务恢复前，组合层面先按个股最终报告执行，不因为汇总失败而放大仓位。",
            "- 优先跟踪已有价格预测区间、风险员结论和最终决策中的触发条件。",
        ]
    )
    return "\n".join(line for line in lines if line is not None)


def _save_watchlist_summary(name: str, date: str, result: dict) -> None:
    out_dir = _watchlist_reports_dir(name)
    out_dir.mkdir(parents=True, exist_ok=True)
    _watchlist_report_path(name, date).write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )


def _watchlist_reports_dir(name: str) -> Path:
    return _watchlist_dir(name) / "reports"


def _watchlist_report_path(name: str, date: str) -> Path:
    return _watchlist_reports_dir(name) / f"watchlist_report_{date}.json"


def _list_watchlist_reports(name: str, limit: int = 80) -> list[dict]:
    root = _watchlist_reports_dir(name)
    if not root.exists():
        return []
    reports = []
    for path in sorted(
        root.glob("watchlist_report_*.json"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    ):
        try:
            modified = path.stat().st_mtime
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        date = str(data.get("date") or path.stem.replace("watchlist_report_", ""))
        reports.append(
            {
                "name": data.get("name") or _safe_watchlist_name(name),
                "date": date,
                "tickers": data.get("tickers", []),
                "path": str(path),
                "modified": modified,
                "modified_label": time.strftime(
                    "%Y-%m-%d %H:%M:%S", time.localtime(modified)
                ),
            }
        )
        if len(reports) >= limit:
            break
    return reports


def _load_watchlist_report(name: str, date: str = "") -> dict:
    if date:
        path = _watchlist_report_path(name, date)
        if not path.exists():
            raise FileNotFoundError(
                f"No saved watchlist report found for {name} on {date}"
            )
    else:
        reports = _list_watchlist_reports(name, limit=1)
        if not reports:
            raise FileNotFoundError(f"No saved watchlist report found for {name}")
        path = Path(reports[0]["path"])
    return json.loads(path.read_text(encoding="utf-8"))


def _run_stock_analysis(
    ticker: str,
    date: str,
    asset_type: str,
    analysts=None,
    config_overrides: dict | None = None,
) -> tuple[dict, str]:
    ticker = _normalize_user_ticker(ticker)
    selected = analysts or ["market", "social", "news", "fundamentals", "reflection"]
    config = DEFAULT_CONFIG.copy()
    if config_overrides:
        config.update(config_overrides)
    graph = TradingAgentsGraph(
        selected_analysts=tuple(selected),
        debug=False,
        config=config,
    )
    final_state, signal = graph.propagate(ticker, date, asset_type=asset_type)
    result = _normalize_state(final_state, ticker=ticker, date=date)
    result["signal"] = signal
    return result, signal


def _load_existing_stock_report(ticker: str, date: str) -> tuple[dict, str]:
    try:
        state, resolved_ticker, resolved_date = _load_state_from_disk(ticker, date)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise FileNotFoundError(f"Saved report for {ticker} on {date} is not readable") from exc
    if not _state_has_report_payload(state):
        raise FileNotFoundError(f"Saved report for {ticker} on {date} is incomplete")
    report = _normalize_state(state, ticker=resolved_ticker, date=resolved_date)
    signal = str(state.get("signal") or _rating_from_decision(report.get("decision", "")) or "").strip()
    report["signal"] = signal
    return report, signal


def _run_analysis_job(job_id: str, payload: dict) -> None:
    ticker = _normalize_user_ticker(str(payload.get("ticker") or ""), default="NVDA")
    date = str(payload.get("date") or "").strip()
    asset_type = str(payload.get("asset_type") or "stock").strip() or "stock"
    analysts = payload.get("analysts") or [
        "market",
        "social",
        "news",
        "fundamentals",
        "reflection",
    ]
    with JOBS_LOCK:
        JOBS[job_id].update(
            {
                "status": "running",
                "mode": "stock",
                "message": "正在运行个股分析",
                "ticker": ticker,
                "date": date,
            }
        )
    try:
        result, signal = _run_stock_analysis(ticker, date, asset_type, analysts=analysts)
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "complete",
                    "message": "个股分析完成",
                    "result": result,
                    "signal": signal,
                }
            )
    except Exception as exc:  # noqa: BLE001 - surface errors to the local UI
        with JOBS_LOCK:
            JOBS[job_id].update(_error_payload(exc))


def _run_watchlist_job(job_id: str, payload: dict) -> None:
    name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
    date = str(payload.get("date") or "").strip()
    asset_type = str(payload.get("asset_type") or "stock").strip() or "stock"
    tickers = payload.get("tickers") or _load_watchlist_tickers(name)
    tickers = [_normalize_user_ticker(str(item)) for item in tickers]
    tickers = [item for item in dict.fromkeys(tickers) if item]
    with JOBS_LOCK:
        JOBS[job_id].update(
            {
                "status": "running",
                "mode": "watchlist",
                "message": "正在准备自选股分析",
                "watchlist": name,
                "date": date,
                "progress": {"done": 0, "total": len(tickers)},
            }
        )
    try:
        if not date:
            raise ValueError("自选股分析需要日期")
        if not tickers:
            raise ValueError("自选股组合里还没有股票")

        reports = []
        errors = []
        for index, ticker in enumerate(tickers, start=1):
            with JOBS_LOCK:
                JOBS[job_id].update(
                    {
                        "message": f"正在检查 {ticker} 已有报告",
                        "progress": {
                            "current": index,
                            "done": index - 1,
                            "total": len(tickers),
                        },
                    }
                )
            try:
                try:
                    report, signal = _load_existing_stock_report(ticker, date)
                    source = "cached"
                except FileNotFoundError:
                    with JOBS_LOCK:
                        JOBS[job_id]["message"] = f"缺少 {ticker} 报告，正在补充目标日分析"
                    report, signal = _run_stock_analysis(
                        ticker,
                        date,
                        asset_type,
                        config_overrides={"reflection_preprocess_enabled": False},
                    )
                    source = "generated"
                reports.append({"ticker": ticker, "signal": signal, "report": report, "source": source})
            except Exception as exc:  # noqa: BLE001 - keep the rest of the list moving
                errors.append({"ticker": ticker, **_error_payload(exc)})
            with JOBS_LOCK:
                JOBS[job_id]["progress"] = {"done": index, "total": len(tickers)}

        if not reports:
            raise RuntimeError("自选股内所有个股分析都失败了")

        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "message": "正在调用自选股汇总 Agent",
                    "progress": {"done": len(tickers), "total": len(tickers)},
                }
            )
        summary_error = None
        try:
            summary = _invoke_single_agent(
                _watchlist_summary_prompt(name, date, reports),
                kind="deep",
                retries=3,
            )
        except Exception as exc:  # noqa: BLE001 - keep completed stock reports usable
            summary_error = _error_payload(exc)
            summary = _local_watchlist_summary(name, date, reports, errors, reason=exc)
        result = {
            "mode": "watchlist",
            "name": name,
            "date": date,
            "asset_type": asset_type,
            "tickers": tickers,
            "reports": reports,
            "errors": errors,
            "summary": summary,
            "summary_error": summary_error,
        }
        _save_watchlist_summary(name, date, result)
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "complete",
                    "message": "自选股分析完成",
                    "result": result,
                }
            )
    except Exception as exc:  # noqa: BLE001
        with JOBS_LOCK:
            JOBS[job_id].update(_error_payload(exc))


def _queue_job(mode: str, payload: dict) -> dict:
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "mode": mode,
            "status": "queued",
            "message": "已进入队列",
            "created_at": time.time(),
        }
    target = {
        "stock": _run_analysis_job,
        "sector": _run_sector_job,
        "etf": _run_etf_job,
        "watchlist": _run_watchlist_job,
    }[mode]
    worker = threading.Thread(target=target, args=(job_id, payload), daemon=True)
    worker.start()
    return JOBS[job_id]


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "TAForecastDashboard/0.2"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send_json(self, payload: dict | list, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(404)
            return
        content = path.read_bytes()
        mime, _ = mimetypes.guess_type(str(path))
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            if path in {"/", "/index.html"}:
                self._send_file(STATIC_DIR / "index.html")
            elif path == "/sector":
                self._send_file(STATIC_DIR / "sector.html")
            elif path == "/stock":
                self._send_file(STATIC_DIR / "stock.html")
            elif path == "/etf":
                self._send_file(STATIC_DIR / "etf.html")
            elif path == "/watchlist":
                self._send_file(STATIC_DIR / "watchlist.html")
            elif path.startswith("/static/"):
                rel = path.removeprefix("/static/").lstrip("/")
                self._send_file(STATIC_DIR / rel)
            elif path == "/api/config":
                self._send_json({"config": _sanitize_config()})
            elif path == "/api/runs":
                self._send_json({"runs": _discover_runs()})
            elif path == "/api/report":
                ticker = query.get("ticker", [""])[0]
                date = query.get("date", [""])[0]
                state, resolved_ticker, resolved_date = _load_state_from_disk(ticker, date)
                self._send_json(
                    {"report": _normalize_state(state, resolved_ticker, resolved_date)}
                )
            elif path == "/api/sector/reports":
                limit = int(query.get("limit", ["80"])[0])
                sector_type = query.get("type", [None])[0] or None
                self._send_json({"reports": _list_sector_reports(limit=limit, sector_type=sector_type)})
            elif path == "/api/sector/report":
                date = query.get("date", [""])[0]
                sector_type = query.get("type", ["market"])[0]
                self._send_json({"report": _load_sector_report(date, sector_type)})
            elif path == "/api/etf/reports":
                keyword = query.get("keyword", [""])[0]
                limit = int(query.get("limit", ["80"])[0])
                self._send_json({"reports": sector_service.list_etf_reports(keyword=keyword, limit=limit)})
            elif path == "/api/etf/report":
                keyword = query.get("keyword", [""])[0]
                date = query.get("date", [""])[0]
                self._send_json({"report": sector_service.load_etf_report(keyword=keyword, date=date)})
            elif path == "/api/memory":
                ticker = query.get("ticker", [None])[0]
                limit = int(query.get("limit", ["30"])[0])
                self._send_json({"entries": _load_memory_entries(ticker=ticker, limit=limit)})
            elif path == "/api/watchlists":
                self._send_json({"watchlists": _list_watchlists()})
            elif path == "/api/watchlist/reports":
                name = query.get("name", [""])[0]
                if not name:
                    raise ValueError("watchlist name is required")
                limit = int(query.get("limit", ["80"])[0])
                self._send_json({"reports": _list_watchlist_reports(name, limit=limit)})
            elif path == "/api/watchlist/report":
                name = query.get("name", [""])[0]
                if not name:
                    raise ValueError("watchlist name is required")
                date = query.get("date", [""])[0]
                self._send_json({"report": _load_watchlist_report(name, date)})
            elif path == "/api/job":
                job_id = query.get("id", [""])[0]
                with JOBS_LOCK:
                    job = JOBS.get(job_id)
                self._send_json(
                    {"job": job} if job else {"error": "job not found"},
                    200 if job else 404,
                )
            else:
                self.send_error(404)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, status=500)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            payload = _read_json_body(self)
            if parsed.path == "/api/analyze":
                job = _queue_job("stock", payload)
                self._send_json({"job_id": job["id"], "job": job}, status=202)
            elif parsed.path == "/api/sector/analyze":
                job = _queue_job("sector", payload)
                self._send_json({"job_id": job["id"], "job": job}, status=202)
            elif parsed.path == "/api/etf/analyze":
                job = _queue_job("etf", payload)
                self._send_json({"job_id": job["id"], "job": job}, status=202)
            elif parsed.path == "/api/watchlist/analyze":
                job = _queue_job("watchlist", payload)
                self._send_json({"job_id": job["id"], "job": job}, status=202)
            elif parsed.path == "/api/watchlists":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                data = _save_watchlist_tickers(name, _load_watchlist_tickers(name))
                self._send_json({"watchlist": data})
            elif parsed.path == "/api/watchlists/add":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                ticker = _normalize_user_ticker(str(payload.get("ticker") or ""))
                if not ticker:
                    raise ValueError("Ticker 不能为空")
                tickers = _load_watchlist_tickers(name)
                if ticker not in tickers:
                    tickers.append(ticker)
                data = _save_watchlist_tickers(name, tickers)
                self._send_json({"watchlist": data})
            elif parsed.path == "/api/watchlists/remove":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                ticker = _normalize_user_ticker(str(payload.get("ticker") or ""))
                tickers = [item for item in _load_watchlist_tickers(name) if item != ticker]
                data = _save_watchlist_tickers(name, tickers)
                self._send_json({"watchlist": data})
            else:
                self.send_error(404)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, status=500)


def main() -> None:
    parser = argparse.ArgumentParser(description="TA-Forecast local report dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"TA-Forecast report dashboard: http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
