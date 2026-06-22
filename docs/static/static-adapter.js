(() => {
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
