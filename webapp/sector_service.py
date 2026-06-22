from __future__ import annotations

import json
import math
import re
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from tradingagents.default_config import DEFAULT_CONFIG


SECTOR_TYPES = {
    "market": "交易市场板块",
    "industry": "行业板块",
    "concept": "概念板块",
}

MARKET_INDEXES = [
    {"name": "上证指数", "code": "000001", "tx_code": "sh000001", "category": "market", "theme": "沪市主板综合表现"},
    {"name": "深证成指", "code": "399001", "tx_code": "sz399001", "category": "market", "theme": "深市大盘综合表现"},
    {"name": "创业板指", "code": "399006", "tx_code": "sz399006", "category": "market", "theme": "成长与创新创业企业"},
    {"name": "科创50", "code": "000688", "tx_code": "sh000688", "category": "market", "theme": "科创板核心龙头"},
    {"name": "北证50", "code": "899050", "tx_code": "bj899050", "category": "market", "theme": "北交所代表性股票"},
    {"name": "沪深300", "code": "000300", "tx_code": "sh000300", "category": "market", "theme": "A 股核心大盘"},
    {"name": "中证500", "code": "000905", "tx_code": "sh000905", "category": "market", "theme": "中盘成长与周期"},
    {"name": "中证1000", "code": "000852", "tx_code": "sh000852", "category": "market", "theme": "小盘风格扩散"},
]

FINANCE_KEYWORDS = ("银行", "证券", "保险", "多元金融", "金融服务", "互联网金融")

FALLBACK_INDUSTRY_BOARDS = [
    "银行",
    "证券",
    "保险",
    "多元金融",
    "房地产开发",
    "半导体",
    "消费电子",
    "软件开发",
    "互联网服务",
    "通信设备",
    "光学光电子",
    "电池",
    "电力设备",
    "汽车整车",
    "汽车零部件",
    "医药商业",
    "化学制药",
    "医疗器械",
    "中药",
    "煤炭行业",
    "石油行业",
    "有色金属",
    "贵金属",
    "钢铁行业",
    "化学原料",
    "工程机械",
    "通用设备",
    "专用设备",
    "航天航空",
    "国防军工",
    "电力行业",
    "光伏设备",
    "风电设备",
    "酿酒行业",
    "食品饮料",
    "家电行业",
    "农牧饲渔",
    "旅游酒店",
    "物流行业",
    "文化传媒",
]

FALLBACK_CONCEPT_BOARDS = [
    "人工智能",
    "机器人概念",
    "算力概念",
    "低空经济",
    "固态电池",
    "半导体概念",
    "消费电子概念",
    "数字经济",
    "信创",
    "数据要素",
    "云计算",
    "工业互联网",
    "新能源车",
    "充电桩",
    "储能",
    "光伏概念",
    "风能",
    "军工",
    "央企改革",
    "中特估",
    "一带一路",
    "华为概念",
    "无人驾驶",
    "芯片概念",
    "医药电商",
    "创新药",
    "中药概念",
    "黄金概念",
    "煤化工",
    "稀土永磁",
    "大金融",
    "互联金融",
]


def _cache_root() -> Path:
    root = Path(DEFAULT_CONFIG["data_cache_dir"]).expanduser() / "sector_analysis"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _reports_root() -> Path:
    root = Path(DEFAULT_CONFIG["results_dir"]).expanduser() / "_sector"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _etf_reports_root() -> Path:
    root = Path(DEFAULT_CONFIG["results_dir"]).expanduser() / "_etf"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _json_default(value: Any) -> str:
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _ak():
    import akshare as ak  # type: ignore

    return ak


def _ak_date(value: str) -> str:
    return datetime.strptime(value, "%Y-%m-%d").strftime("%Y%m%d")


def _read_cache(name: str, max_age_hours: int = 24) -> Any | None:
    path = _cache_root() / name
    if not path.exists():
        return None
    if max_age_hours > 0 and time.time() - path.stat().st_mtime > max_age_hours * 3600:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _write_cache(name: str, payload: Any) -> None:
    path = _cache_root() / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")


def _safe_cache_name(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", str(value)).strip("._")[:80] or "item"


def _board_lookup_key(value: str) -> str:
    text = str(value or "").lower()
    text = re.sub(r"[\s\-_/·・（）()【】\[\]]+", "", text)
    for suffix in ("概念", "行业", "板块", "指数"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def _frame_from_records(records: Any) -> pd.DataFrame:
    if not isinstance(records, list):
        return pd.DataFrame()
    return pd.DataFrame(records)


def _frame_to_records(frame: pd.DataFrame) -> list[dict]:
    if frame is None or frame.empty:
        return []
    return json.loads(frame.to_json(orient="records", force_ascii=False, date_format="iso"))


def _normalize_history_columns(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return frame
    rename = {
        "收盘价": "收盘",
        "最高价": "最高",
        "最低价": "最低",
        "开盘价": "开盘",
        "成交额": "成交额",
    }
    return frame.rename(columns={key: value for key, value in rename.items() if key in frame.columns})


def _clean_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        parsed = float(str(value).replace("%", "").replace(",", ""))
        if math.isnan(parsed):
            return None
        return parsed
    except (TypeError, ValueError):
        return None


def _clean_pct(value: Any) -> float | None:
    parsed = _clean_float(value)
    return round(parsed, 2) if parsed is not None else None


def _sector_flow_maps(category: str) -> dict[str, dict]:
    if category not in {"industry", "concept"}:
        return {}
    cache_name = f"{category}_flow_maps.json"
    cached = _read_cache(cache_name, max_age_hours=2)
    if cached:
        for name, value in list(cached.items()):
            lookup_key = _board_lookup_key(name)
            if lookup_key and lookup_key not in cached:
                cached[lookup_key] = value
        return cached
    stale_cached = _read_cache(cache_name, max_age_hours=0) or {}
    ak = _ak()
    try:
        if category == "industry":
            instant = ak.stock_fund_flow_industry(symbol="即时")
            five_day = ak.stock_fund_flow_industry(symbol="5日排行")
        else:
            instant = ak.stock_fund_flow_concept(symbol="即时")
            five_day = ak.stock_fund_flow_concept(symbol="5日排行")
    except Exception:
        return stale_cached
    maps: dict[str, dict] = {}
    for _, row in instant.iterrows():
        name = str(row.get("行业") or row.get("概念") or row.get("板块") or "").strip()
        if not name:
            continue
        maps[name] = {
            "rank": _clean_float(row.get("序号")),
            "index": _clean_float(row.get("行业指数")),
            "change_pct": _clean_pct(row.get("行业-涨跌幅")),
            "inflow": _clean_float(row.get("流入资金")),
            "outflow": _clean_float(row.get("流出资金")),
            "net_amount": _clean_float(row.get("净额")),
            "company_count": _clean_float(row.get("公司家数")),
            "leader": str(row.get("领涨股") or "").strip(),
            "leader_change_pct": _clean_pct(row.get("领涨股-涨跌幅")),
        }
        lookup_key = _board_lookup_key(name)
        if lookup_key:
            maps[lookup_key] = maps[name]
    for _, row in five_day.iterrows():
        name = str(row.get("行业") or row.get("概念") or row.get("板块") or "").strip()
        if not name:
            continue
        maps.setdefault(name, {})
        maps[name].update(
            {
                "five_day_rank": _clean_float(row.get("序号")),
                "five_day_change_pct": _clean_pct(row.get("阶段涨跌幅")),
                "five_day_inflow": _clean_float(row.get("流入资金")),
                "five_day_outflow": _clean_float(row.get("流出资金")),
                "five_day_net_amount": _clean_float(row.get("净额")),
            }
        )
        lookup_key = _board_lookup_key(name)
        if lookup_key:
            maps.setdefault(lookup_key, maps[name])
            maps[lookup_key].update(maps[name])
    _write_cache(cache_name, maps)
    return maps


def _pct_from_closes(closes: pd.Series, days: int) -> float | None:
    if len(closes) <= days:
        return None
    prev = float(closes.iloc[-days - 1])
    latest = float(closes.iloc[-1])
    if prev == 0:
        return None
    return round((latest / prev - 1) * 100, 2)


def _score_from_history(history: pd.DataFrame) -> dict:
    if history is None or history.empty:
        return {}
    frame = history.copy()
    date_col = _first_col(frame, "日期", "date", "Date")
    close_col = _first_col(frame, "收盘", "close", "Close")
    high_col = _first_col(frame, "最高", "high", "High")
    low_col = _first_col(frame, "最低", "low", "Low")
    volume_col = _first_col(frame, "成交量", "volume", "Volume")
    if not date_col or not close_col:
        return {}
    frame[date_col] = pd.to_datetime(frame[date_col], errors="coerce")
    frame[close_col] = pd.to_numeric(frame[close_col], errors="coerce")
    if high_col:
        frame[high_col] = pd.to_numeric(frame[high_col], errors="coerce")
    if low_col:
        frame[low_col] = pd.to_numeric(frame[low_col], errors="coerce")
    if volume_col:
        frame[volume_col] = pd.to_numeric(frame[volume_col], errors="coerce")
    frame = frame.dropna(subset=[date_col, close_col]).sort_values(date_col)
    if frame.empty:
        return {}
    closes = frame[close_col].dropna()
    latest_close = float(closes.iloc[-1])
    sma20 = float(closes.tail(20).mean()) if len(closes) >= 20 else None
    sma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else None
    resistance = float(frame[high_col].tail(60).max()) if high_col else None
    support = float(frame[low_col].tail(60).min()) if low_col else None
    volume_ratio = None
    if volume_col and len(frame[volume_col].dropna()) >= 20:
        avg = float(frame[volume_col].tail(20).mean())
        latest_volume = float(frame[volume_col].iloc[-1])
        if avg:
            volume_ratio = round(latest_volume / avg, 2)
    ret5 = _pct_from_closes(closes, 5)
    ret20 = _pct_from_closes(closes, 20)
    ret60 = _pct_from_closes(closes, 60)
    score = 0.0
    for ret, weight in ((ret5, 0.25), (ret20, 0.4), (ret60, 0.25)):
        if ret is not None:
            score += ret * weight
    if sma20 and latest_close > sma20:
        score += 0.8
    if sma60 and latest_close > sma60:
        score += 1.0
    if volume_ratio and volume_ratio > 1.15:
        score += 0.5
    chart = []
    for _, row in frame.tail(90).iterrows():
        item = {
            "date": pd.to_datetime(row[date_col]).strftime("%Y-%m-%d"),
            "close": round(float(row[close_col]), 2),
        }
        if high_col:
            item["high"] = round(float(row[high_col]), 2)
        if low_col:
            item["low"] = round(float(row[low_col]), 2)
        chart.append(item)
    return {
        "price_date": pd.to_datetime(frame[date_col].iloc[-1]).strftime("%Y-%m-%d"),
        "close": round(latest_close, 2),
        "return_5d": ret5,
        "return_20d": ret20,
        "return_60d": ret60,
        "sma20": round(sma20, 2) if sma20 else None,
        "sma60": round(sma60, 2) if sma60 else None,
        "support": round(support, 2) if support else None,
        "resistance": round(resistance, 2) if resistance else None,
        "volume_ratio": volume_ratio,
        "score": round(score, 2),
        "chart": chart,
    }


def _first_col(frame: pd.DataFrame, *names: str) -> str | None:
    for name in names:
        if name in frame.columns:
            return name
    return None


def _filter_history_dates(data: pd.DataFrame, start_date: str, end_date: str) -> pd.DataFrame:
    if data is None or data.empty:
        return data
    frame = data.copy()
    date_col = _first_col(frame, "日期", "date", "Date")
    if not date_col:
        return frame
    frame[date_col] = pd.to_datetime(frame[date_col], errors="coerce")
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    return frame[(frame[date_col] >= start) & (frame[date_col] <= end)]


def _fetch_market_history(code: str, tx_code: str, start_date: str, end_date: str) -> pd.DataFrame:
    ak = _ak()
    try:
        data = ak.index_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=_ak_date(start_date),
            end_date=_ak_date(end_date),
        )
    except Exception:
        data = ak.stock_zh_index_daily(symbol=tx_code)
    return _filter_history_dates(data, start_date, end_date)


def _fetch_board_history(category: str, name: str, start_date: str, end_date: str) -> pd.DataFrame:
    cache_name = f"history_{category}_{_safe_cache_name(name)}_{start_date}_{end_date}.json"
    cached = _frame_from_records(_read_cache(cache_name, max_age_hours=24 * 7))
    if not cached.empty:
        return cached
    stale_cached = _frame_from_records(_read_cache(cache_name, max_age_hours=0))
    ak = _ak()
    errors = []
    try:
        if category == "industry":
            data = ak.stock_board_industry_hist_em(
                symbol=name,
                start_date=_ak_date(start_date),
                end_date=_ak_date(end_date),
                period="日k",
                adjust="",
            )
        else:
            data = ak.stock_board_concept_hist_em(
                symbol=name,
                start_date=_ak_date(start_date),
                end_date=_ak_date(end_date),
                period="daily",
                adjust="",
            )
        data = _normalize_history_columns(_filter_history_dates(data, start_date, end_date))
        if data is not None and not data.empty:
            _write_cache(cache_name, _frame_to_records(data))
            return data
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Eastmoney: {exc}")
    try:
        if category == "industry":
            data = ak.stock_board_industry_index_ths(
                symbol=name,
                start_date=_ak_date(start_date),
                end_date=_ak_date(end_date),
            )
        else:
            data = ak.stock_board_concept_index_ths(
                symbol=name,
                start_date=_ak_date(start_date),
                end_date=_ak_date(end_date),
            )
        data = _normalize_history_columns(_filter_history_dates(data, start_date, end_date))
        if data is not None and not data.empty:
            _write_cache(cache_name, _frame_to_records(data))
            return data
    except Exception as exc:  # noqa: BLE001
        errors.append(f"THS: {exc}")
    if not stale_cached.empty:
        return stale_cached
    raise RuntimeError("; ".join(errors) or f"无法获取 {name} 板块历史行情")


def _board_pool_from_ak(category: str) -> list[dict]:
    cache_name = f"{category}_pool.json"
    cached = _read_cache(cache_name, max_age_hours=24)
    if cached:
        return cached
    stale_cached = _read_cache(cache_name, max_age_hours=0)
    if category not in {"industry", "concept"}:
        return MARKET_INDEXES
    try:
        ak = _ak()
        if category == "industry":
            data = ak.stock_board_industry_name_em()
        else:
            data = ak.stock_board_concept_name_em()
    except Exception:
        try:
            ak = _ak()
            if category == "industry":
                data = ak.stock_board_industry_name_ths()
            else:
                data = ak.stock_board_concept_name_ths()
        except Exception:
            return stale_cached or _fallback_board_pool(category)
    rows = []
    for _, row in data.iterrows():
        name = row.get("板块名称") or row.get("name") or row.get("名称")
        if not name and len(row) > 1:
            name = row.iloc[1]
        name = str(name or "").strip()
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "code": str(row.get("板块代码") or row.get("code") or ""),
                "category": category,
                "theme": _industry_theme(name) if category == "industry" else "概念题材与资金偏好",
            }
        )
    if not rows:
        return stale_cached or _fallback_board_pool(category)
    _write_cache(cache_name, rows)
    return rows


def _fallback_board_pool(category: str) -> list[dict]:
    names = FALLBACK_INDUSTRY_BOARDS if category == "industry" else FALLBACK_CONCEPT_BOARDS
    return [
        {
            "name": name,
            "code": "",
            "category": category,
            "theme": _industry_theme(name) if category == "industry" else "概念题材与资金偏好",
        }
        for name in names
    ]


def _industry_theme(name: str) -> str:
    if any(key in name for key in FINANCE_KEYWORDS):
        return "大金融细分板块"
    if "半导体" in name or "电子" in name:
        return "科技硬件与先进制造"
    if "医药" in name or "医疗" in name:
        return "医药医疗"
    if "电池" in name or "汽车" in name or "电力设备" in name:
        return "新能源与高端制造"
    if "煤炭" in name or "石油" in name or "有色" in name or "钢铁" in name:
        return "周期资源"
    return "行业板块"


def collect_sector_snapshot(
    trade_date: str,
    sector_type: str = "market",
    lookback_days: int = 120,
    max_candidates: int = 60,
) -> dict:
    if sector_type not in SECTOR_TYPES:
        raise ValueError(f"未知板块类型: {sector_type}")
    end = datetime.strptime(trade_date, "%Y-%m-%d")
    start = end - timedelta(days=max(int(lookback_days) * 2, 180))
    start_date = start.strftime("%Y-%m-%d")
    pool = MARKET_INDEXES if sector_type == "market" else _board_pool_from_ak(sector_type)
    if max_candidates <= 0:
        max_candidates = len(pool)
    pool = pool[: max(1, min(len(pool), int(max_candidates)))]
    flow_maps = _sector_flow_maps(sector_type)
    rows = []
    for item in pool:
        try:
            if sector_type == "market":
                history = _fetch_market_history(item["code"], item.get("tx_code", ""), start_date, trade_date)
            else:
                history = _fetch_board_history(sector_type, item["name"], start_date, trade_date)
            metrics = _score_from_history(history)
            flow = flow_maps.get(item["name"]) or flow_maps.get(_board_lookup_key(item["name"])) or {}
            if flow and metrics.get("score") is not None:
                flow_boost = 0.0
                if flow.get("net_amount") is not None:
                    flow_boost += max(-1.0, min(1.0, float(flow["net_amount"]) / 20.0))
                if flow.get("five_day_net_amount") is not None:
                    flow_boost += max(-1.0, min(1.0, float(flow["five_day_net_amount"]) / 50.0))
                metrics["score"] = round(float(metrics["score"]) + flow_boost, 2)
            rows.append({**item, **metrics, "flow": flow, "error": ""})
        except Exception as exc:  # noqa: BLE001
            flow = flow_maps.get(item["name"]) or flow_maps.get(_board_lookup_key(item["name"])) or {}
            rows.append({**item, "flow": flow, "error": str(exc), "score": None})
    rows.sort(key=lambda x: x.get("score") if x.get("score") is not None else -9999, reverse=True)
    return {
        "type": sector_type,
        "type_label": SECTOR_TYPES[sector_type],
        "date": trade_date,
        "lookback_days": lookback_days,
        "pool_size": len(pool),
        "sectors": rows,
    }


def sector_prompt(snapshot: dict) -> str:
    rows = snapshot.get("sectors", [])
    chart_notes = [
        {
            "name": row.get("name"),
            "close": row.get("close"),
            "support": row.get("support"),
            "resistance": row.get("resistance"),
            "return_20d": row.get("return_20d"),
            "score": row.get("score"),
            "flow": row.get("flow", {}),
        }
        for row in rows[:20]
    ]
    return f"""你是 TA-Forecast 的板块分析 Agent。请只基于下面截至 {snapshot['date']} 的历史数据分析，不要使用未来信息。

当前任务类型：{snapshot['type_label']}。

要求：
1. 从候选池中筛出 3-5 个最值得跟踪的潜力板块。
2. 分析强弱、量能、趋势、资金流、领涨股、支撑位、压力位、风险和触发条件。
3. 如果是行业板块，必须把大金融拆细看待，例如银行、证券、保险、多元金融等，不要一句“大金融”带过。
4. 输出中文 Markdown，包含“潜力板块排序”表格，列为：排名、板块、代码/指数、核心理由、支撑位、压力位、主要风险、观察触发条件。
5. 在表格中给每个潜力板块一个“ETF分析关键词”，直接使用板块名称即可。

候选池数量：{snapshot['pool_size']}

候选池摘要 JSON：
```json
{json.dumps(chart_notes, ensure_ascii=False, indent=2)}
```"""


def sector_report_path(sector_type: str, trade_date: str) -> Path:
    return _reports_root() / sector_type / f"sector_report_{trade_date}.json"


def save_sector_report(result: dict) -> None:
    path = sector_report_path(result["type"], result["date"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")


def list_sector_reports(sector_type: str | None = None, limit: int = 80) -> list[dict]:
    root = _reports_root()
    if sector_type:
        paths = list(root.glob(f"{sector_type}/sector_report_*.json"))
        if sector_type == "market":
            paths.extend(root.glob("sector_report_*.json"))
    else:
        paths = list(root.glob("*/sector_report_*.json"))
        paths.extend(root.glob("sector_report_*.json"))
    reports = []
    for path in sorted(set(paths), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        saved_type = data.get("type")
        parent_type = path.parent.name if path.parent.name in SECTOR_TYPES else ""
        report_type = saved_type if saved_type in SECTOR_TYPES else parent_type or "market"
        reports.append(
            {
                "type": report_type,
                "type_label": data.get("type_label") or SECTOR_TYPES.get(report_type, report_type),
                "date": data.get("date") or path.stem.replace("sector_report_", ""),
                "path": str(path),
                "modified": path.stat().st_mtime,
                "modified_label": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime)),
            }
        )
        if len(reports) >= limit:
            break
    return reports


def load_sector_report(date: str = "", sector_type: str = "market") -> dict:
    if date:
        path = sector_report_path(sector_type, date)
        if not path.exists():
            legacy_path = _reports_root() / f"sector_report_{date}.json"
            if sector_type == "market" and legacy_path.exists():
                path = legacy_path
            else:
                raise FileNotFoundError(f"No saved {SECTOR_TYPES.get(sector_type, sector_type)} report found for {date}")
    else:
        reports = list_sector_reports(sector_type=sector_type, limit=1)
        if not reports:
            raise FileNotFoundError("No saved sector report found")
        path = Path(reports[0]["path"])
    return json.loads(path.read_text(encoding="utf-8"))


def _normalize_etf_name(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").lower())


ETF_KEYWORD_ALIASES = {
    "证券": ("券商", "证券公司"),
    "券商": ("证券", "证券公司"),
    "保险": ("保险主题",),
    "银行": ("银行业",),
    "半导体": ("芯片", "集成电路"),
    "芯片": ("半导体", "集成电路"),
    "共封装光学(CPO)": ("CPO概念", "CPO", "共封装光学", "光模块", "光通信", "通信", "5G", "数据中心", "算力", "人工智能"),
    "共封装光学（CPO）": ("CPO概念", "CPO", "共封装光学", "光模块", "光通信", "通信", "5G", "数据中心", "算力", "人工智能"),
    "共封装光学": ("CPO概念", "CPO", "光模块", "光通信", "通信", "5G", "数据中心", "算力", "人工智能"),
    "CPO": ("CPO概念", "共封装光学", "光模块", "光通信", "通信", "5G", "数据中心", "算力", "人工智能"),
    "cpo": ("CPO概念", "共封装光学", "光模块", "光通信", "通信", "5G", "数据中心", "算力", "人工智能"),
    "光模块": ("CPO概念", "共封装光学", "光通信", "通信", "5G", "数据中心", "算力"),
    "光通信": ("CPO概念", "光模块", "通信", "5G", "数据中心"),
    "人工智能": ("ai", "aigc"),
    "机器人": ("机器人概念",),
    "新能源车": ("新能源汽车", "智能汽车"),
    "光伏": ("光伏设备", "太阳能"),
    "军工": ("国防军工", "航天军工"),
    "央企改革": ("央企", "国企改革"),
}


def _keyword_variants(keyword: str) -> list[str]:
    raw = str(keyword or "").strip()
    compact = re.sub(r"\s+", "", raw)
    bases: list[str] = []

    def add_base(value: str) -> None:
        value = str(value or "").strip()
        if value and value not in bases:
            bases.append(value)

    add_base(raw)
    add_base(compact)
    paren = re.match(r"^(.+?)[（(]([^()（）]+)[）)]$", compact)
    if paren:
        add_base(paren.group(1))
        add_base(paren.group(2))
    for suffix in ("概念", "行业", "板块", "指数"):
        if compact.endswith(suffix):
            add_base(compact[: -len(suffix)])
    variants: list[str] = []
    seen: set[str] = set()

    def add_variant(value: str) -> None:
        value = str(value or "").strip()
        if not value:
            return
        key = _normalize_etf_name(value)
        if key in seen:
            return
        seen.add(key)
        variants.append(value)

    for base in bases:
        add_variant(base)
        aliases = (
            ETF_KEYWORD_ALIASES.get(base)
            or ETF_KEYWORD_ALIASES.get(base.lower())
            or ETF_KEYWORD_ALIASES.get(_board_lookup_key(base))
            or ()
        )
        for alias in aliases:
            add_variant(alias)
    return variants


def _etf_theme_name(name: str) -> str:
    normalized = _normalize_etf_name(name)
    for marker in ("etf", "lof"):
        marker_pos = normalized.find(marker)
        if marker_pos > 0:
            return normalized[:marker_pos]
    return normalized


def _etf_match_score(keyword: str, name: str) -> int:
    normalized = _normalize_etf_name(name)
    theme = _etf_theme_name(name)
    best = 0
    for variant in _keyword_variants(keyword):
        lookup = _normalize_etf_name(variant)
        if not lookup:
            continue
        if theme == lookup:
            best = max(best, 100)
        elif theme.startswith(lookup):
            best = max(best, 90)
        elif lookup in theme:
            best = max(best, 80)
        elif normalized.startswith(lookup):
            best = max(best, 70)
        elif f"{lookup}etf" in normalized:
            best = max(best, 65)
        elif "etf" not in normalized and lookup in normalized:
            best = max(best, 40)
    return best


def _etf_spot_frame() -> pd.DataFrame:
    cached = _frame_from_records(_read_cache("etf_spot_em.json", max_age_hours=6))
    if not cached.empty:
        return cached
    stale_cached = _frame_from_records(_read_cache("etf_spot_em.json", max_age_hours=0))
    try:
        data = _ak().fund_etf_spot_em()
    except Exception:
        if not stale_cached.empty:
            return stale_cached
        raise
    if data is not None and not data.empty:
        _write_cache("etf_spot_em.json", _frame_to_records(data))
    return data


def _stock_code_key(value: Any) -> str:
    text = str(value or "").strip()
    return re.sub(r"\D", "", text).zfill(6)[-6:] if re.search(r"\d", text) else ""


def _board_constituents(keyword: str, limit: int = 80) -> list[dict]:
    variants = _keyword_variants(keyword)
    ak = _ak()
    frames: list[pd.DataFrame] = []
    errors: list[str] = []
    for variant in variants:
        for candidate in (variant, f"{variant}概念"):
            cache_name = f"constituents_concept_{_safe_cache_name(candidate)}.json"
            cached = _frame_from_records(_read_cache(cache_name, max_age_hours=6))
            if not cached.empty:
                frames.append(cached)
                break
            try:
                data = ak.stock_board_concept_cons_em(symbol=candidate)
                if data is not None and not data.empty:
                    _write_cache(cache_name, _frame_to_records(data))
                    frames.append(data)
                    break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{candidate}: {exc}")
        if frames:
            break
    if not frames:
        return []
    seen: set[str] = set()
    rows: list[dict] = []
    for _, row in pd.concat(frames, ignore_index=True).iterrows():
        code = _stock_code_key(row.get("代码") or row.get("股票代码"))
        name = str(row.get("名称") or row.get("股票名称") or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        rows.append(
            {
                "code": code,
                "name": name,
                "price": _clean_float(row.get("最新价")),
                "change_pct": _clean_pct(row.get("涨跌幅")),
                "amount": _clean_float(row.get("成交额")),
            }
        )
        if len(rows) >= limit:
            break
    return rows


def _etf_structural_candidates(keyword: str, limit: int = 12, year: str | None = None) -> list[dict]:
    constituents = _board_constituents(keyword)
    if not constituents:
        return []
    constituent_codes = {item["code"] for item in constituents if item.get("code")}
    if not constituent_codes:
        return []
    name_candidates = _find_related_etfs_by_name("通信", limit=8) + _find_related_etfs_by_name("5G", limit=4) + _find_related_etfs_by_name("人工智能", limit=4)
    candidates: dict[str, dict] = {item["code"]: item for item in name_candidates}
    data = _etf_spot_frame()
    variants = [_normalize_etf_name(item) for item in _keyword_variants(keyword) + ["通信", "5g", "人工智能", "信息技术"]]
    for _, row in data.iterrows():
        code = str(row.get("代码") or row.get("基金代码") or "").strip()
        name = str(row.get("名称") or row.get("基金简称") or "").strip()
        if not code or not name:
            continue
        normalized = _normalize_etf_name(name)
        if code not in candidates and not any(variant and variant in normalized for variant in variants):
            continue
        candidates.setdefault(
            code,
            {
                "code": code,
                "name": name,
                "match_score": 0,
                "price": _clean_float(row.get("最新价")),
                "change_pct": _clean_float(row.get("涨跌幅")),
                "volume": _clean_float(row.get("成交量")),
                "amount": _clean_float(row.get("成交额")),
            },
        )
    holdings_year = year or str(datetime.now().year)
    scored: list[dict] = []
    for item in candidates.values():
        holdings: list[dict] = []
        with suppress(Exception):
            holdings = _fund_holdings(item["code"], holdings_year)
        if not holdings:
            continue
        overlap = [holding for holding in holdings if _stock_code_key(holding.get("code")) in constituent_codes]
        if not overlap:
            continue
        overlap_ratio = round(sum(float(holding.get("ratio") or 0) for holding in overlap), 2)
        score = max(int(item.get("match_score") or 0), 55 + min(35, int(overlap_ratio * 2)) + min(10, len(overlap)))
        scored.append(
            {
                **item,
                "match_score": score,
                "match_method": "持仓与概念成分股重合",
                "overlap_count": len(overlap),
                "overlap_ratio": overlap_ratio,
                "matched_constituents": overlap[:8],
            }
        )
    scored.sort(key=lambda item: (item.get("match_score") or 0, item.get("overlap_ratio") or 0, item.get("amount") or 0), reverse=True)
    return scored[: max(1, int(limit))]


def _find_related_etfs_by_name(keyword: str, limit: int = 12) -> list[dict]:
    data = _etf_spot_frame()
    rows = []
    for _, row in data.iterrows():
        code = str(row.get("代码") or row.get("基金代码") or "").strip()
        name = str(row.get("名称") or row.get("基金简称") or "").strip()
        if not code or not name:
            continue
        score = _etf_match_score(keyword, name)
        if score <= 0:
            continue
        rows.append(
            {
                "code": code,
                "name": name,
                "match_score": score,
                "price": _clean_float(row.get("最新价")),
                "change_pct": _clean_float(row.get("涨跌幅")),
                "volume": _clean_float(row.get("成交量")),
                "amount": _clean_float(row.get("成交额")),
            }
        )
    rows.sort(key=lambda item: (item.get("match_score") or 0, item.get("amount") or 0), reverse=True)
    return rows[: max(1, int(limit))]


def find_related_etfs(keyword: str, limit: int = 12, trade_date: str | None = None) -> list[dict]:
    year = str(datetime.strptime(trade_date, "%Y-%m-%d").year) if trade_date else None
    rows = _find_related_etfs_by_name(keyword, limit=limit)
    structural = _etf_structural_candidates(keyword, limit=limit, year=year)
    if not rows:
        return structural
    merged: dict[str, dict] = {item["code"]: item for item in rows}
    for item in structural:
        if item["code"] in merged:
            merged[item["code"]].update(
                {
                    "match_score": max(merged[item["code"]].get("match_score") or 0, item.get("match_score") or 0),
                    "match_method": item.get("match_method"),
                    "overlap_count": item.get("overlap_count"),
                    "overlap_ratio": item.get("overlap_ratio"),
                    "matched_constituents": item.get("matched_constituents", []),
                }
            )
        else:
            merged[item["code"]] = item
    rows = list(merged.values())
    rows.sort(key=lambda item: (item.get("match_score") or 0, item.get("overlap_ratio") or 0, item.get("amount") or 0), reverse=True)
    return rows[: max(1, int(limit))]


def _fund_holdings(code: str, year: str) -> list[dict]:
    cache_name = f"fund_holdings_{_safe_cache_name(code)}_{year}.json"
    cached = _read_cache(cache_name, max_age_hours=24 * 7)
    if isinstance(cached, list):
        return cached
    ak = _ak()
    data = ak.fund_portfolio_hold_em(symbol=code, date=year)
    if data is None or data.empty:
        return []
    rows = []
    for _, row in data.head(20).iterrows():
        stock_code = str(row.get("股票代码") or row.get("代码") or "").strip()
        stock_name = str(row.get("股票名称") or row.get("名称") or "").strip()
        ratio = _clean_float(row.get("占净值比例") or row.get("持仓占比"))
        market_value = _clean_float(row.get("持股市值") or row.get("市值"))
        rows.append(
            {
                "code": stock_code,
                "name": stock_name,
                "ratio": ratio,
                "market_value": market_value,
                "leader_score": round((ratio or 0) * 0.7 + math.log10((market_value or 1)) * 0.3, 2),
            }
        )
    rows.sort(key=lambda item: item.get("leader_score") or 0, reverse=True)
    _write_cache(cache_name, rows)
    return rows


def _looks_like_placeholder_etf_report(report: str) -> bool:
    text = str(report or "")
    markers = (
        "空的 JSON 数组",
        "假设数据",
        "假设我们有",
        "ETF1",
        "ETF2",
        "公司A",
        "公司B",
        "如果您能提供具体",
    )
    return any(marker in text for marker in markers)


def _etf_match_reason(item: dict) -> str:
    method = item.get("match_method") or "ETF名称/主题匹配"
    if method == "持仓与概念成分股重合":
        ratio = item.get("overlap_ratio")
        count = item.get("overlap_count")
        if ratio is not None and count is not None:
            return f"重仓股与概念成分股有 {count} 只重合，重合持仓占比约 {ratio}%"
        return "重仓股与概念成分股存在重合"
    return "ETF名称或主题与关键词直接匹配"


def _rule_based_etf_report(result: dict) -> str:
    keyword = result.get("keyword") or "板块"
    etfs = result.get("etfs") or []
    constituents = result.get("constituents") or []
    if not etfs:
        examples = "、".join(item.get("name") or item.get("code") or "" for item in constituents[:8] if item)
        detail = f"已找到的概念成分股包括：{examples}。" if examples else "也没有拿到可验证的概念成分股。"
        return (
            f"## ETF 匹配结果\n\n"
            f"没有找到可以验证为匹配 `{keyword}` 的 ETF 候选。{detail}\n\n"
            "因此本报告不构造假设 ETF，也不输出虚构重仓股。建议换用更宽的关键词重新分析，"
            "例如通信、5G、人工智能、光模块，或等待 AKShare 数据源恢复后再运行。"
        )

    lines = [
        "## ETF 匹配结果",
        "",
        f"本次围绕 `{keyword}` 找到 {len(etfs)} 只可验证 ETF 候选。若匹配方式为“持仓与概念成分股重合”，表示该 ETF 并非严格跟踪该概念，而是通过重仓股与概念成分股交集推断出的近似暴露。",
        "",
        "## 重点 ETF",
        "",
        "| ETF代码 | ETF名称 | 匹配理由 | 重仓龙头 | 关注理由 |",
        "|---|---|---|---|---|",
    ]
    for item in etfs[:8]:
        leaders = item.get("leaders") or item.get("matched_constituents") or []
        leader_names = "、".join((leader.get("name") or leader.get("code") or "-") for leader in leaders[:3]) or "-"
        reason = _etf_match_reason(item)
        focus = f"成交额 {item.get('amount') if item.get('amount') is not None else '-'}，涨跌幅 {item.get('change_pct') if item.get('change_pct') is not None else '-'}%。"
        lines.append(
            f"| {item.get('code') or '-'} | {item.get('name') or '-'} | {reason} | {leader_names} | {focus} |"
        )
    lines.extend(
        [
            "",
            "## 重仓股观察",
            "",
        ]
    )
    first = etfs[0]
    leaders = first.get("leaders") or []
    if leaders:
        leader_lines = [
            f"- {leader.get('name') or leader.get('code')}（{leader.get('code') or '-'}）：持仓占比 {leader.get('ratio') if leader.get('ratio') is not None else '-'}%，龙头分 {leader.get('leader_score') if leader.get('leader_score') is not None else '-'}。"
            for leader in leaders[:8]
        ]
        lines.extend(leader_lines)
    else:
        lines.append("- 当前 ETF 持仓接口未返回可用重仓股，需关注数据源更新。")
    lines.extend(
        [
            "",
            "## 风险提醒",
            "",
            "- 通过持仓重合推断的 ETF 只能代表近似主题暴露，可能存在跟踪误差。",
            "- CPO、光模块、通信链条弹性较高，短期受 AI 算力资本开支、订单节奏、估值波动影响明显。",
            "- 流动性优先看成交额和换手，成交额偏低的 ETF 不适合大额快速进出。",
        ]
    )
    return "\n".join(lines)


def etf_report_path(keyword: str, trade_date: str) -> Path:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", keyword).strip("._")[:80] or "etf"
    return _etf_reports_root() / safe / f"etf_report_{trade_date}.json"


def build_etf_analysis(keyword: str, trade_date: str, report: str = "", persist: bool = True) -> dict:
    etfs = find_related_etfs(keyword, trade_date=trade_date)
    constituents = _board_constituents(keyword, limit=40)
    year = str(datetime.strptime(trade_date, "%Y-%m-%d").year)
    enriched = []
    for etf in etfs[:8]:
        holdings = []
        with suppress(Exception):
            holdings = _fund_holdings(etf["code"], year)
        enriched.append({**etf, "holdings": holdings, "leaders": holdings[:5]})
    result = {
            "mode": "etf",
            "keyword": keyword,
            "date": trade_date,
            "constituents": constituents,
            "etfs": enriched,
            "report": report,
        }
    if not str(result.get("report") or "").strip() or _looks_like_placeholder_etf_report(result.get("report", "")):
        result["report"] = _rule_based_etf_report(result)
    if persist:
        path = etf_report_path(keyword, trade_date)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
    return result


def list_etf_reports(keyword: str = "", limit: int = 80) -> list[dict]:
    root = _etf_reports_root()
    reports = []
    expected_dir = _safe_cache_name(keyword) if keyword else ""
    for path in sorted(root.glob("*/etf_report_*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
        if expected_dir and path.parent.name != expected_dir:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        reports.append(
            {
                "keyword": data.get("keyword") or path.parent.name,
                "date": data.get("date") or path.stem.replace("etf_report_", ""),
                "path": str(path),
                "modified": path.stat().st_mtime,
                "modified_label": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime)),
            }
        )
        if len(reports) >= limit:
            break
    return reports


def load_etf_report(keyword: str = "", date: str = "") -> dict:
    if keyword and date:
        path = etf_report_path(keyword, date)
        if not path.exists():
            raise FileNotFoundError(f"No saved ETF report found for {keyword} on {date}")
    else:
        reports = list_etf_reports(keyword=keyword, limit=200)
        if date:
            reports = [report for report in reports if report.get("date") == date]
        if not reports:
            raise FileNotFoundError("No saved ETF report found")
        path = Path(reports[0]["path"])
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not data.get("etfs")) or _looks_like_placeholder_etf_report(data.get("report", "")):
        with suppress(Exception):
            return build_etf_analysis(
                data.get("keyword") or keyword or path.parent.name,
                data.get("date") or date,
                report=data.get("report") or "",
                persist=True,
            )
    return data


def etf_prompt(result: dict) -> str:
    compact = [
        {
            "code": item.get("code"),
            "name": item.get("name"),
            "match_score": item.get("match_score"),
            "match_method": item.get("match_method") or "ETF名称/主题匹配",
            "overlap_count": item.get("overlap_count"),
            "overlap_ratio": item.get("overlap_ratio"),
            "matched_constituents": item.get("matched_constituents", [])[:8],
            "change_pct": item.get("change_pct"),
            "leaders": item.get("leaders", [])[:5],
        }
        for item in result.get("etfs", [])
    ]
    constituents = result.get("constituents", [])[:20]
    return f"""你是 TA-Forecast 的 ETF 分析 Agent。用户输入的板块关键词是：{result['keyword']}，分析日期是 {result['date']}。

请基于下面 ETF 与重仓股数据输出中文 Markdown：
1. 哪些 ETF 最匹配该板块；
2. 基金重仓股有哪些；
3. 从重仓股里识别龙头股与备选观察对象；
4. 给出风险、流动性和跟踪误差提醒；
5. 输出表格：ETF代码、ETF名称、匹配理由、重仓龙头、关注理由。

硬性规则：
- 只能使用下方 JSON 中真实出现的 ETF、持仓和概念成分股，不得编造 ETF1、公司A、假设数据或示例表格。
- 如果 ETF 数组为空，请直接说明没有找到可验证的 ETF 候选，并基于概念成分股给出“无法匹配 ETF”的原因，不要假设任何 ETF。
- 如果 match_method 为“持仓与概念成分股重合”，请在匹配理由里说明这是通过 ETF 重仓股与概念成分股交集推断出的近似跟踪关系，不要说它是完全跟踪该概念。

概念成分股 JSON：
```json
{json.dumps(constituents, ensure_ascii=False, indent=2)}
```

ETF 与持仓 JSON：
```json
{json.dumps(compact, ensure_ascii=False, indent=2)}
```"""
