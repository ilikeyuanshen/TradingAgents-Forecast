"""Export the local TradingAgents dashboard as a GitHub Pages static site.

The exported site lives in ``docs/`` so GitHub Pages can publish it directly
from the repository. It keeps the same frontend look and report interactions,
but serves prebuilt JSON instead of calling the local Python API.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from webapp.server import (
    ROOT,
    STATIC_DIR,
    _discover_runs,
    _list_sector_reports,
    _list_watchlist_reports,
    _list_watchlists,
    _load_memory_entries,
    _load_sector_report,
    _load_state_from_disk,
    _load_watchlist_report,
    _normalize_state,
    _sanitize_config,
)
from webapp import sector_service


DOCS_DIR = ROOT / "docs"
DOCS_STATIC_DIR = DOCS_DIR / "static"
DOCS_DATA_DIR = DOCS_DIR / "data"


STATIC_ADAPTER = r'''(() => {
  const originalFetch = window.fetch.bind(window);
  const siteDataUrl = new URL("data/site-data.json", document.baseURI).href;
  let dataPromise = null;

  function jsonResponse(payload, status = 200) {
    return Promise.resolve(new Response(JSON.stringify(payload), {
      status,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
      },
    }));
  }

  function loadSiteData() {
    if (window.TRADINGAGENTS_STATIC_DATA) {
      return Promise.resolve(window.TRADINGAGENTS_STATIC_DATA);
    }
    if (!dataPromise) {
      dataPromise = originalFetch(siteDataUrl, { cache: "no-store" }).then((response) => {
        if (!response.ok) throw new Error(`无法读取静态报告数据：HTTP ${response.status}`);
        return response.json();
      });
    }
    return dataPromise;
  }

  function reportKey(ticker, date) {
    return `${String(ticker || "").toUpperCase()}|${String(date || "")}`;
  }

  function watchlistKey(name, date) {
    return `${String(name || "")}|${String(date || "")}`;
  }

  function readLocalWatchlists(data) {
    const raw = localStorage.getItem("staticWatchlists");
    if (!raw) return structuredClone(data.watchlists || []);
    try {
      return JSON.parse(raw);
    } catch {
      return structuredClone(data.watchlists || []);
    }
  }

  function writeLocalWatchlists(watchlists) {
    localStorage.setItem("staticWatchlists", JSON.stringify(watchlists));
  }

  function ensureWatchlist(watchlists, name) {
    let item = watchlists.find((row) => row.name === name);
    if (!item) {
      item = { name, tickers: [], updated_at: new Date().toISOString().slice(0, 19).replace("T", " ") };
      watchlists.push(item);
    }
    return item;
  }

  function apiPathFrom(url) {
    const raw = typeof url === "string" ? url : String(url?.url || url || "");
    if (raw.startsWith("/api/")) {
      return raw.split("?")[0];
    }
    const parsed = new URL(raw, window.location.href);
    const marker = "/api/";
    const index = parsed.pathname.indexOf(marker);
    return index >= 0 ? parsed.pathname.slice(index) : "";
  }

  async function handleApi(url, options = {}, apiPath = "") {
    const data = await loadSiteData();
    const parsed = new URL(url, window.location.href);
    const path = apiPath || apiPathFrom(url);
    const method = String(options.method || "GET").toUpperCase();

    if (method === "POST" && ["/api/analyze", "/api/sector/analyze", "/api/etf/analyze", "/api/watchlist/analyze"].includes(path)) {
      return jsonResponse({ error: "静态报告站不能运行分析；请在本地或后台生成报告后重新导出。" }, 403);
    }

    if (method === "POST" && path.startsWith("/api/watchlists")) {
      const body = JSON.parse(options.body || "{}");
      const name = String(body.name || "默认自选").trim() || "默认自选";
      const watchlists = readLocalWatchlists(data);
      const item = ensureWatchlist(watchlists, name);
      if (path === "/api/watchlists/add") {
        const ticker = String(body.ticker || "").trim().toUpperCase();
        if (!ticker) return jsonResponse({ error: "Ticker 不能为空" }, 400);
        if (!item.tickers.includes(ticker)) item.tickers.push(ticker);
      } else if (path === "/api/watchlists/remove") {
        const ticker = String(body.ticker || "").trim().toUpperCase();
        item.tickers = item.tickers.filter((value) => value !== ticker);
      }
      item.updated_at = new Date().toISOString().slice(0, 19).replace("T", " ");
      writeLocalWatchlists(watchlists);
      return jsonResponse({ watchlist: item });
    }

    if (method !== "GET") {
      return jsonResponse({ error: "静态报告站不支持这个操作" }, 405);
    }

    if (path === "/api/config") {
      return jsonResponse({ config: data.config || {} });
    }
    if (path === "/api/runs") {
      return jsonResponse({ runs: data.runs || [] });
    }
    if (path === "/api/report") {
      const ticker = parsed.searchParams.get("ticker");
      const date = parsed.searchParams.get("date");
      const run = ticker || date
        ? { ticker, date }
        : (data.runs || [])[0];
      const report = run ? data.reports?.[reportKey(run.ticker, run.date)] : null;
      return report ? jsonResponse({ report }) : jsonResponse({ error: "没有找到对应个股报告" }, 404);
    }
    if (path === "/api/memory") {
      const ticker = String(parsed.searchParams.get("ticker") || "").toUpperCase();
      const limit = Number(parsed.searchParams.get("limit") || 80);
      let entries = data.memory || [];
      if (ticker) entries = entries.filter((entry) => String(entry.ticker || "").toUpperCase() === ticker);
      return jsonResponse({ entries: entries.slice(0, limit) });
    }
    if (path === "/api/sector/reports") {
      const type = parsed.searchParams.get("type");
      let reports = data.sectorReports || [];
      if (type) reports = reports.filter((report) => report.type === type);
      return jsonResponse({ reports });
    }
    if (path === "/api/sector/report") {
      const date = parsed.searchParams.get("date") || data.sectorReports?.[0]?.date;
      const type = parsed.searchParams.get("type") || data.sectorReports?.[0]?.type || "market";
      const report = date ? data.sectorReportDetails?.[`${type}|${date}`] : null;
      return report ? jsonResponse({ report }) : jsonResponse({ error: "没有找到对应板块报告" }, 404);
    }
    if (path === "/api/etf/reports") {
      const keyword = String(parsed.searchParams.get("keyword") || "");
      let reports = data.etfReports || [];
      if (keyword) reports = reports.filter((report) => String(report.keyword || "") === keyword);
      return jsonResponse({ reports });
    }
    if (path === "/api/etf/report") {
      const keyword = parsed.searchParams.get("keyword") || data.etfReports?.[0]?.keyword || "";
      const date = parsed.searchParams.get("date") || data.etfReports?.find((report) => report.keyword === keyword)?.date;
      const report = keyword && date ? data.etfReportDetails?.[`${keyword}|${date}`] : null;
      return report ? jsonResponse({ report }) : jsonResponse({ error: "没有找到对应 ETF 报告" }, 404);
    }
    if (path === "/api/watchlists") {
      return jsonResponse({ watchlists: readLocalWatchlists(data) });
    }
    if (path === "/api/watchlist/reports") {
      const name = parsed.searchParams.get("name") || "";
      return jsonResponse({ reports: data.watchlistReports?.[name] || [] });
    }
    if (path === "/api/watchlist/report") {
      const name = parsed.searchParams.get("name") || "";
      const date = parsed.searchParams.get("date") || data.watchlistReports?.[name]?.[0]?.date;
      const report = date ? data.watchlistReportDetails?.[watchlistKey(name, date)] : null;
      return report ? jsonResponse({ report }) : jsonResponse({ error: "没有找到对应自选股报告" }, 404);
    }
    if (path === "/api/job") {
      return jsonResponse({ error: "静态报告站没有后台任务" }, 404);
    }

    return jsonResponse({ error: `未知静态接口：${path}` }, 404);
  }

  window.fetch = (url, options) => {
    const apiPath = apiPathFrom(url);
    if (apiPath) {
      return handleApi(url, options, apiPath);
    }
    return originalFetch(url, options);
  };

  window.addEventListener("DOMContentLoaded", () => {
    document.body.dataset.staticSite = "true";
    for (const selector of ["#sectorRunBtn", "#runBtn", "#etfRunBtn", "#watchlistRunBtn"]) {
      const button = document.querySelector(selector);
      if (!button) continue;
      button.disabled = true;
      button.title = "静态报告站不能运行分析";
    }
  });
})();
'''


def _static_html(text: str) -> str:
    replacements = {
        'href="/static/styles.css"': 'href="static/styles.css"',
        'src="/static/app.js"': 'src="static/app.js"',
        'href="/"': 'href="index.html"',
        'href="/sector"': 'href="sector.html"',
        'href="/stock"': 'href="stock.html"',
        'href="/etf"': 'href="etf.html"',
        'href="/watchlist"': 'href="watchlist.html"',
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = text.replace("<body", '<body data-static-site="true"', 1)
    text = text.replace(
        '<script src="static/app.js"></script>',
        '<script src="data/site-data.js"></script>\n    '
        '<script src="static/static-adapter.js"></script>\n    '
        '<script src="static/app.js"></script>',
    )
    return text


def _copy_frontend(data: dict) -> None:
    if DOCS_DIR.exists():
        shutil.rmtree(DOCS_DIR)
    DOCS_STATIC_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DATA_DIR.mkdir(parents=True, exist_ok=True)

    for name in ("index.html", "sector.html", "stock.html", "etf.html", "watchlist.html"):
        html = _static_html((STATIC_DIR / name).read_text(encoding="utf-8"))
        (DOCS_DIR / name).write_text(html, encoding="utf-8")
    shutil.copy2(STATIC_DIR / "styles.css", DOCS_STATIC_DIR / "styles.css")
    shutil.copy2(STATIC_DIR / "app.js", DOCS_STATIC_DIR / "app.js")
    (DOCS_STATIC_DIR / "static-adapter.js").write_text(STATIC_ADAPTER, encoding="utf-8")
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")


def _json_for_script(data: dict) -> str:
    """Serialize JSON safely for inline/script-file JavaScript assignment."""
    return (
        json.dumps(data, ensure_ascii=False, default=str)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _load_stock_reports(runs: list[dict]) -> dict[str, dict]:
    reports: dict[str, dict] = {}
    for run in runs:
        ticker = str(run.get("ticker") or "")
        date = str(run.get("date") or "")
        if not ticker or not date:
            continue
        try:
            state, resolved_ticker, resolved_date = _load_state_from_disk(ticker, date)
            reports[f"{resolved_ticker.upper()}|{resolved_date}"] = _normalize_state(
                state,
                resolved_ticker,
                resolved_date,
            )
        except Exception as exc:  # noqa: BLE001 - one broken report should not block export
            print(f"skip stock report {ticker} {date}: {exc}")
    return reports


def _public_report_rows(rows: list[dict]) -> list[dict]:
    public = []
    for row in rows:
        cleaned = dict(row)
        cleaned.pop("path", None)
        public.append(cleaned)
    return public


def _public_config() -> dict:
    config = _sanitize_config()
    for key in ("results_dir", "memory_log_path"):
        config.pop(key, None)
    return config


def _load_sector_report_details(reports: list[dict]) -> dict[str, dict]:
    details = {}
    for row in reports:
        date = str(row.get("date") or "")
        sector_type = str(row.get("type") or "market")
        if not date:
            continue
        try:
            details[f"{sector_type}|{date}"] = _load_sector_report(date, sector_type)
        except Exception as exc:  # noqa: BLE001
            print(f"skip sector report {sector_type} {date}: {exc}")
    return details


def _load_etf_report_data() -> tuple[list[dict], dict[str, dict]]:
    reports = sector_service.list_etf_reports(limit=500)
    details: dict[str, dict] = {}
    for row in reports:
        keyword = str(row.get("keyword") or "")
        date = str(row.get("date") or "")
        if not keyword or not date:
            continue
        try:
            details[f"{keyword}|{date}"] = sector_service.load_etf_report(keyword=keyword, date=date)
        except Exception as exc:  # noqa: BLE001
            print(f"skip ETF report {keyword} {date}: {exc}")
    return reports, details


def _load_watchlist_report_data(watchlists: list[dict]) -> tuple[dict[str, list], dict[str, dict]]:
    report_lists: dict[str, list] = {}
    details: dict[str, dict] = {}
    for item in watchlists:
        name = str(item.get("name") or "")
        if not name:
            continue
        rows = _list_watchlist_reports(name)
        report_lists[name] = rows
        for row in rows:
            date = str(row.get("date") or "")
            if not date:
                continue
            try:
                details[f"{name}|{date}"] = _load_watchlist_report(name, date)
            except Exception as exc:  # noqa: BLE001
                print(f"skip watchlist report {name} {date}: {exc}")
    return report_lists, details


def export() -> dict:
    runs = _discover_runs(limit=500)
    sector_reports = _list_sector_reports(limit=500)
    watchlists = _list_watchlists()
    watchlist_reports, watchlist_report_details = _load_watchlist_report_data(watchlists)
    etf_reports, etf_report_details = _load_etf_report_data()

    data = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": {
            **_public_config(),
            "static_site": True,
            "site_mode": "GitHub Pages static report site",
        },
        "runs": _public_report_rows(runs),
        "reports": _load_stock_reports(runs),
        "memory": _load_memory_entries(limit=10000),
        "sectorReports": _public_report_rows(sector_reports),
        "sectorReportDetails": _load_sector_report_details(sector_reports),
        "etfReports": _public_report_rows(etf_reports),
        "etfReportDetails": etf_report_details,
        "watchlists": watchlists,
        "watchlistReports": {
            name: _public_report_rows(rows)
            for name, rows in watchlist_reports.items()
        },
        "watchlistReportDetails": watchlist_report_details,
    }
    _copy_frontend(data)
    (DOCS_DATA_DIR / "site-data.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    (DOCS_DATA_DIR / "site-data.js").write_text(
        "window.TRADINGAGENTS_STATIC_DATA = "
        + _json_for_script(data)
        + ";\n",
        encoding="utf-8",
    )
    return data


def main() -> None:
    data = export()
    print(f"Exported GitHub Pages site to: {DOCS_DIR}")
    print(f"Stock reports: {len(data['runs'])}")
    print(f"Sector reports: {len(data['sectorReports'])}")
    print(f"ETF reports: {len(data['etfReports'])}")
    print(
        "Watchlist reports: "
        f"{sum(len(rows) for rows in data['watchlistReports'].values())}"
    )


if __name__ == "__main__":
    main()
