from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import yfinance as yf

from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.dataflows.stockstats_utils import yf_retry
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.llm_clients import create_llm_client


ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(__file__).resolve().parent / "static"
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()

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


def _load_memory_entries(ticker: str | None = None, limit: int = 30) -> list[dict]:
    log = TradingMemoryLog(DEFAULT_CONFIG)
    entries = log.load_entries()
    if ticker:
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
    safe_ticker = safe_ticker_component(ticker)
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
    ticker_norm = ticker.upper() if ticker else None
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


def _extract_forecasts(final_decision: str) -> list[dict]:
    return TradingMemoryLog.extract_price_forecasts(final_decision or "")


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


def _invoke_single_agent(prompt: str, kind: str = "quick") -> str:
    llm = _make_llm(kind)
    return _message_text(llm.invoke(prompt)).strip()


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


def _collect_sector_snapshot(trade_date: str, lookback_days: int = 120) -> list[dict]:
    analysis_dt = datetime.strptime(trade_date, "%Y-%m-%d").date()
    start_dt = analysis_dt - timedelta(days=max(lookback_days, 90) * 2)
    end_exclusive = analysis_dt + timedelta(days=1)
    rows = []
    for sector in SECTOR_ETFS:
        symbol = sector["symbol"]
        try:
            data = yf_retry(
                lambda s=symbol: yf.Ticker(s).history(
                    start=start_dt.strftime("%Y-%m-%d"),
                    end=end_exclusive.strftime("%Y-%m-%d"),
                    auto_adjust=False,
                )
            )
            data = data[data.index.date <= analysis_dt]
            if data.empty:
                raise ValueError("no historical rows returned")
            closes = data["Close"].dropna()
            volumes = data["Volume"].dropna()
            latest_close = float(closes.iloc[-1])
            sma20 = float(closes.tail(20).mean()) if len(closes) >= 20 else None
            sma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else None
            avg_volume = float(volumes.tail(20).mean()) if len(volumes) >= 20 else None
            latest_volume = float(volumes.iloc[-1]) if len(volumes) else None
            ret_1d = _return_from_close(closes, 1)
            ret_5d = _return_from_close(closes, 5)
            ret_20d = _return_from_close(closes, 20)
            ret_60d = _return_from_close(closes, 60)
            volume_ratio = (
                round(latest_volume / avg_volume, 2)
                if latest_volume is not None and avg_volume not in (None, 0)
                else None
            )
            score = 0.0
            for ret, weight in [(ret_5d, 0.25), (ret_20d, 0.35), (ret_60d, 0.25)]:
                if ret is not None:
                    score += ret * weight * 100
            if sma20 and latest_close > sma20:
                score += 0.6
            if sma60 and latest_close > sma60:
                score += 0.8
            if volume_ratio and volume_ratio > 1.15:
                score += 0.35
            rows.append(
                {
                    **sector,
                    "price_date": data.index[-1].strftime("%Y-%m-%d"),
                    "close": round(latest_close, 2),
                    "return_1d": _pct(ret_1d),
                    "return_5d": _pct(ret_5d),
                    "return_20d": _pct(ret_20d),
                    "return_60d": _pct(ret_60d),
                    "sma20": round(sma20, 2) if sma20 else None,
                    "sma60": round(sma60, 2) if sma60 else None,
                    "volume_ratio": volume_ratio,
                    "score": round(score, 2),
                    "error": "",
                }
            )
        except Exception as exc:  # noqa: BLE001 - sector screen should degrade by row
            rows.append({**sector, "score": None, "error": str(exc)})
    return sorted(
        rows,
        key=lambda item: item["score"] if item.get("score") is not None else -9999,
        reverse=True,
    )


def _sector_prompt(trade_date: str, rows: list[dict]) -> str:
    return f"""你是一个独立的板块分析 Agent。请只基于下面截至 {trade_date} 的历史板块 ETF 数据做分析，不要使用未来信息，也不要假装看到了未提供的数据。

任务：
1. 分析当前日期各板块强弱、资金偏好和风险。
2. 给出 3-5 个更有潜力的板块，并说明排序理由。
3. 给出需要回避或谨慎的板块。
4. 输出中文 Markdown，包含一个“潜力板块排序”表格，列为：排名、板块、代表ETF、核心理由、主要风险、观察触发条件。

历史数据快照 JSON：
```json
{json.dumps(rows, ensure_ascii=False, indent=2)}
```"""


def _save_sector_report(trade_date: str, result: dict) -> None:
    out_dir = _sector_report_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    _sector_report_path(trade_date).write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )


def _sector_report_dir() -> Path:
    return Path(DEFAULT_CONFIG["results_dir"]).expanduser() / "_sector"


def _sector_report_path(trade_date: str) -> Path:
    return _sector_report_dir() / f"sector_report_{trade_date}.json"


def _list_sector_reports(limit: int = 80) -> list[dict]:
    root = _sector_report_dir()
    if not root.exists():
        return []
    reports = []
    for path in sorted(
        root.glob("sector_report_*.json"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    ):
        try:
            modified = path.stat().st_mtime
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        date = str(data.get("date") or path.stem.replace("sector_report_", ""))
        reports.append(
            {
                "date": date,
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


def _load_sector_report(date: str = "") -> dict:
    if date:
        path = _sector_report_path(date)
        if not path.exists():
            raise FileNotFoundError(f"No saved sector report found for {date}")
    else:
        reports = _list_sector_reports(limit=1)
        if not reports:
            raise FileNotFoundError("No saved sector report found")
        path = Path(reports[0]["path"])
    return json.loads(path.read_text(encoding="utf-8"))


def _run_sector_job(job_id: str, payload: dict) -> None:
    date = str(payload.get("date") or "").strip()
    lookback_days = int(payload.get("lookback_days") or 120)
    with JOBS_LOCK:
        JOBS[job_id].update(
            {
                "status": "running",
                "mode": "sector",
                "message": "正在收集板块数据",
                "date": date,
            }
        )
    try:
        if not date:
            raise ValueError("板块分析需要日期")
        rows = _collect_sector_snapshot(date, lookback_days=lookback_days)
        with JOBS_LOCK:
            JOBS[job_id]["message"] = "正在调用板块分析 Agent"
        report = _invoke_single_agent(_sector_prompt(date, rows), kind="quick")
        result = {
            "mode": "sector",
            "date": date,
            "lookback_days": lookback_days,
            "sectors": rows,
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
            JOBS[job_id].update({"status": "error", "message": str(exc)})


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
        value = safe_ticker_component(str(ticker).strip().upper())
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
    return f"""你是自选股组合汇总 Agent。下面是组合“{name}”在 {date} 逐个运行 TradingAgents 个股分析后的报告摘要。

请输出中文 Markdown：
1. 组合总览：整体机会、共同风险、市场风格。
2. 个股排序表：排名、Ticker、建议动作、吸引力、主要理由、主要风险。
3. 未来几天需要重点跟踪的价格区间或触发条件。
4. 最后给出组合层面的仓位建议，避免只重复单个报告。

个股报告摘要 JSON：
```json
{json.dumps(compact, ensure_ascii=False, indent=2)}
```"""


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


def _run_stock_analysis(ticker: str, date: str, asset_type: str, analysts=None) -> tuple[dict, str]:
    selected = analysts or ["market", "social", "news", "fundamentals", "reflection"]
    config = DEFAULT_CONFIG.copy()
    graph = TradingAgentsGraph(
        selected_analysts=tuple(selected),
        debug=False,
        config=config,
    )
    final_state, signal = graph.propagate(ticker, date, asset_type=asset_type)
    result = _normalize_state(final_state, ticker=ticker, date=date)
    result["signal"] = signal
    return result, signal


def _run_analysis_job(job_id: str, payload: dict) -> None:
    ticker = str(payload.get("ticker") or "NVDA").strip().upper()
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
            JOBS[job_id].update(
                {
                    "status": "error",
                    "message": str(exc),
                }
            )


def _run_watchlist_job(job_id: str, payload: dict) -> None:
    name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
    date = str(payload.get("date") or "").strip()
    asset_type = str(payload.get("asset_type") or "stock").strip() or "stock"
    tickers = payload.get("tickers") or _load_watchlist_tickers(name)
    tickers = [safe_ticker_component(str(item).strip().upper()) for item in tickers]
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
                        "message": f"正在分析 {ticker}",
                        "progress": {
                            "current": index,
                            "done": index - 1,
                            "total": len(tickers),
                        },
                    }
                )
            try:
                report, signal = _run_stock_analysis(ticker, date, asset_type)
                reports.append({"ticker": ticker, "signal": signal, "report": report})
            except Exception as exc:  # noqa: BLE001 - keep the rest of the list moving
                errors.append({"ticker": ticker, "error": str(exc)})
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
        summary = _invoke_single_agent(
            _watchlist_summary_prompt(name, date, reports),
            kind="deep",
        )
        result = {
            "mode": "watchlist",
            "name": name,
            "date": date,
            "asset_type": asset_type,
            "tickers": tickers,
            "reports": reports,
            "errors": errors,
            "summary": summary,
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
            JOBS[job_id].update({"status": "error", "message": str(exc)})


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
        "watchlist": _run_watchlist_job,
    }[mode]
    worker = threading.Thread(target=target, args=(job_id, payload), daemon=True)
    worker.start()
    return JOBS[job_id]


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "TradingAgentsDashboard/0.2"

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
                self._send_json({"reports": _list_sector_reports(limit=limit)})
            elif path == "/api/sector/report":
                date = query.get("date", [""])[0]
                self._send_json({"report": _load_sector_report(date)})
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
            elif parsed.path == "/api/watchlist/analyze":
                job = _queue_job("watchlist", payload)
                self._send_json({"job_id": job["id"], "job": job}, status=202)
            elif parsed.path == "/api/watchlists":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                data = _save_watchlist_tickers(name, _load_watchlist_tickers(name))
                self._send_json({"watchlist": data})
            elif parsed.path == "/api/watchlists/add":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                ticker = safe_ticker_component(str(payload.get("ticker") or "").strip().upper())
                if not ticker:
                    raise ValueError("Ticker 不能为空")
                tickers = _load_watchlist_tickers(name)
                if ticker not in tickers:
                    tickers.append(ticker)
                data = _save_watchlist_tickers(name, tickers)
                self._send_json({"watchlist": data})
            elif parsed.path == "/api/watchlists/remove":
                name = _safe_watchlist_name(str(payload.get("name") or "默认自选"))
                ticker = safe_ticker_component(str(payload.get("ticker") or "").strip().upper())
                tickers = [item for item in _load_watchlist_tickers(name) if item != ticker]
                data = _save_watchlist_tickers(name, tickers)
                self._send_json({"watchlist": data})
            else:
                self.send_error(404)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, status=500)


def main() -> None:
    parser = argparse.ArgumentParser(description="TradingAgents local report dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"TradingAgents report dashboard: http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
