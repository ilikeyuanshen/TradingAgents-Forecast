const state = {
  mode: "sector",
  report: null,
  sectorResult: null,
  watchlistResult: null,
  memory: [],
  runs: [],
  sectorReports: [],
  watchlists: [],
  watchlistReports: [],
  currentWatchlist: "",
  activeJob: null,
  hiddenMemoryIds: new Set(JSON.parse(localStorage.getItem("hiddenMemoryIds") || "[]")),
};

const MODE_LABELS = {
  sector: "板块分析",
  stock: "个股分析",
  watchlist: "自选股分析",
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function today() {
  return new Date().toISOString().slice(0, 10);
}

function saveHiddenMemoryIds() {
  localStorage.setItem("hiddenMemoryIds", JSON.stringify([...state.hiddenMemoryIds]));
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function renderInline(text) {
  let value = escapeHtml(text);
  value = value.replace(/`([^`]+)`/g, "<code>$1</code>");
  value = value.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  value = value.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  value = value.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  return value;
}

function splitTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

function isTableSeparator(line) {
  const cells = splitTableRow(line);
  return cells.length > 1 && cells.every((cell) => /^:?-{3,}:?$/.test(cell.trim()));
}

function flushParagraph(blocks, paragraph) {
  if (!paragraph.length) return;
  blocks.push(`<p>${renderInline(paragraph.join(" "))}</p>`);
  paragraph.length = 0;
}

function markdownToHtml(markdown) {
  const value = String(markdown ?? "").trim();
  if (!value) return '<div class="markdown empty">暂无内容</div>';

  const lines = value.split(/\r?\n/);
  const blocks = [];
  const paragraph = [];

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i].trim();

    if (!line) {
      flushParagraph(blocks, paragraph);
      continue;
    }

    if (line.startsWith("```")) {
      flushParagraph(blocks, paragraph);
      const code = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        code.push(lines[i]);
        i += 1;
      }
      blocks.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`);
      continue;
    }

    if (line.startsWith("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      flushParagraph(blocks, paragraph);
      const header = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      i -= 1;
      blocks.push(`
        <div class="table-scroll">
          <table class="md-table">
            <thead><tr>${header.map((cell) => `<th>${renderInline(cell)}</th>`).join("")}</tr></thead>
            <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${renderInline(cell)}</td>`).join("")}</tr>`).join("")}</tbody>
          </table>
        </div>
      `);
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (heading) {
      flushParagraph(blocks, paragraph);
      const level = heading[1].length;
      blocks.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
      continue;
    }

    if (/^[-*]\s+/.test(line)) {
      flushParagraph(blocks, paragraph);
      const items = [];
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*]\s+/, ""));
        i += 1;
      }
      i -= 1;
      blocks.push(`<ul>${items.map((item) => `<li>${renderInline(item)}</li>`).join("")}</ul>`);
      continue;
    }

    if (/^\d+\.\s+/.test(line)) {
      flushParagraph(blocks, paragraph);
      const items = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      i -= 1;
      blocks.push(`<ol>${items.map((item) => `<li>${renderInline(item)}</li>`).join("")}</ol>`);
      continue;
    }

    if (line.startsWith(">")) {
      flushParagraph(blocks, paragraph);
      blocks.push(`<blockquote>${renderInline(line.replace(/^>\s?/, ""))}</blockquote>`);
      continue;
    }

    paragraph.push(line);
  }

  flushParagraph(blocks, paragraph);
  return `<div class="markdown">${blocks.join("\n")}</div>`;
}

function setStatus(text, kind = "") {
  const el = $("#jobStatus");
  el.textContent = text;
  el.className = kind;
}

function setMetric(subject = "-", date = "-") {
  $("#activeMode").textContent = MODE_LABELS[state.mode] || "-";
  $("#activeSubject").textContent = subject || "-";
  $("#activeDate").textContent = date || "-";
}

function syncHeader() {
  if (state.mode === "sector" && state.sectorResult) {
    setMetric("全市场板块", state.sectorResult.date);
  } else if (state.mode === "stock" && state.report) {
    setMetric(state.report.input.ticker, state.report.input.date);
  } else if (state.mode === "watchlist" && state.watchlistResult) {
    setMetric(state.watchlistResult.name, state.watchlistResult.date);
  } else {
    setMetric("-", "-");
  }
}

async function requestJson(url, options) {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || `HTTP ${response.status}`);
  }
  return payload;
}

function setMode(mode) {
  state.mode = mode;
  $$(".mode-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.mode === mode);
  });
  $$(".mode-pane").forEach((pane) => pane.classList.remove("active"));
  $(`#${mode}Pane`).classList.add("active");
  syncHeader();
}

function setBusy(mode, busy) {
  const selectors = {
    sector: ["#sectorRunBtn", "#sectorLoadBtn"],
    stock: ["#runBtn", "#loadBtn"],
    watchlist: ["#watchlistRunBtn", "#watchlistLoadBtn"],
  }[mode] || [];
  selectors.forEach((selector) => {
    const node = $(selector);
    if (node) node.disabled = busy;
  });
}

function reportCard(title, label, content) {
  const template = $("#reportTemplate");
  const node = template.content.firstElementChild.cloneNode(true);
  node.querySelector("h3").textContent = title;
  node.querySelector("span").textContent = label;
  const body = node.querySelector(".markdown");
  body.replaceWith(document.createRange().createContextualFragment(markdownToHtml(content)));
  return node.outerHTML;
}

function ratingFromDecision(text) {
  const value = String(text ?? "");
  const explicit = value.match(/\*\*Rating\*\*\s*:\s*([A-Za-z]+)/i)
    || value.match(/Rating\s*:\s*\**([A-Za-z]+)/i)
    || value.match(/评级\s*[：:]\s*([^\n]+)/);
  return explicit ? explicit[1].replace(/\*/g, "").trim() : "-";
}

function renderForecastTable(forecasts) {
  if (!forecasts || !forecasts.length) {
    return '<div class="forecast-box"><h2>未来价格预测</h2><p class="message">暂无可解析的价格预测表。</p></div>';
  }
  const rows = forecasts.map((row) => `
    <tr>
      <td>${escapeHtml(row.target_date || "")}</td>
      <td class="${row.low == null ? "missing" : ""}">${escapeHtml(row.low ?? "缺失")}</td>
      <td class="${row.high == null ? "missing" : ""}">${escapeHtml(row.high ?? "缺失")}</td>
      <td><span class="badge">${escapeHtml(row.confidence || "n/a")}</span></td>
      <td>${escapeHtml(row.rationale || "")}</td>
    </tr>
  `).join("");
  return `
    <div class="forecast-box">
      <h2>未来价格预测</h2>
      <table class="forecast-table">
        <thead>
          <tr>
            <th>目标日期</th>
            <th>区间低点</th>
            <th>区间高点</th>
            <th>置信度</th>
            <th>理由</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

function renderOverview(report) {
  const sections = [
    ["输入", `${report.input.ticker} / ${report.input.date}`],
    ["分析师", "市场、情绪、新闻、基本面、反思"],
    ["研究", "牛方 / 熊方 / 研究经理"],
    ["交易", "交易员计划"],
    ["风险", "激进 / 保守 / 中立 / 组合经理"],
  ];
  $("#overview").innerHTML = `
    <div class="flow">
      ${sections.map(([label, value]) => `
        <div class="flow-step">
          <span>${escapeHtml(label)}</span>
          <strong>${escapeHtml(value)}</strong>
        </div>
      `).join("")}
    </div>
    <div class="grid two">
      <div class="decision-box">
        <h2>最终决策</h2>
        ${markdownToHtml(report.decision)}
      </div>
      ${renderForecastTable(report.forecasts)}
    </div>
  `;
}

function renderAnalysts(report) {
  const reports = report.reports || {};
  $("#analysts").innerHTML = `
    <div class="grid two">
      ${reportCard("市场分析师", "Market", reports.market)}
      ${reportCard("情绪分析师", "Sentiment", reports.sentiment)}
      ${reportCard("新闻分析师", "News", reports.news)}
      ${reportCard("基本面分析师", "Fundamentals", reports.fundamentals)}
      ${reportCard("反思分析师", "Reflection", reports.reflection)}
    </div>
  `;
}

function renderDebate(report) {
  const research = report.research || {};
  const risk = report.risk || {};
  $("#debate").innerHTML = `
    <div class="grid two">
      ${reportCard("牛方研究员", "Bull", research.bull)}
      ${reportCard("熊方研究员", "Bear", research.bear)}
      ${reportCard("研究经理", "Research Manager", research.manager)}
      ${reportCard("交易员", "Trader", report.trader)}
      ${reportCard("激进风险员", "Aggressive", risk.aggressive)}
      ${reportCard("保守风险员", "Conservative", risk.conservative)}
      ${reportCard("中立风险员", "Neutral", risk.neutral)}
      ${reportCard("风险最终意见", "Risk Manager", risk.manager)}
    </div>
  `;
}

function renderDecision(report) {
  $("#decision").innerHTML = `
    <div class="grid">
      <div class="decision-box">
        <h2>组合经理最终决策</h2>
        ${markdownToHtml(report.decision)}
      </div>
      ${renderForecastTable(report.forecasts)}
    </div>
  `;
}

function visibleMemoryRows(activeTicker) {
  return state.memory
    .filter((entry) => !state.hiddenMemoryIds.has(entry.id))
    .filter((entry) => !activeTicker || entry.ticker === activeTicker);
}

function hideMemoryEntry(id) {
  state.hiddenMemoryIds.add(id);
  saveHiddenMemoryIds();
  renderMemory(state.report);
  renderMemoryList();
}

function renderMemory(report) {
  const activeTicker = report?.input?.ticker || $("#tickerInput").value.trim().toUpperCase();
  const rows = visibleMemoryRows(activeTicker).slice(0, 20);
  $("#memory").innerHTML = `
    <div class="grid">
      ${renderForecastTable(report?.forecasts || [])}
      <div class="forecast-box">
        <h2>历史记忆与反思</h2>
        ${rows.length ? `
          <table class="forecast-table">
            <thead>
              <tr>
                <th>日期</th>
                <th>标的</th>
                <th>评级</th>
                <th>收益</th>
                <th>预测数</th>
                <th>反思</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((entry) => `
                <tr>
                  <td>${escapeHtml(entry.date)}</td>
                  <td>${escapeHtml(entry.ticker)}</td>
                  <td><span class="badge ${entry.pending ? "pending" : ""}">${escapeHtml(entry.rating)}</span></td>
                  <td>${escapeHtml(entry.pending ? "pending" : (entry.raw || "n/a"))}</td>
                  <td>${escapeHtml((entry.price_forecasts || []).length)}</td>
                  <td>${escapeHtml((entry.reflection || "").slice(0, 220))}</td>
                  <td><button class="link-button memory-delete" data-id="${escapeHtml(entry.id)}" type="button">隐藏</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        ` : '<p class="message">暂无该标的的可见记忆日志。</p>'}
      </div>
    </div>
  `;
  $$("#memory .memory-delete").forEach((button) => {
    button.addEventListener("click", () => hideMemoryEntry(button.dataset.id));
  });
}

function renderReport(report) {
  state.report = report;
  $("#emptyState").style.display = "none";
  $("#tickerInput").value = report.input.ticker || $("#tickerInput").value;
  $("#dateInput").value = report.input.date || $("#dateInput").value;
  renderOverview(report);
  renderAnalysts(report);
  renderDebate(report);
  renderDecision(report);
  renderMemory(report);
  syncHeader();
}

function renderSectorResult(result) {
  state.sectorResult = result;
  $("#sectorEmpty").style.display = "none";
  const rows = result.sectors || [];
  $("#sectorResult").innerHTML = `
    <div class="grid">
      <div class="decision-box">
        <h2>板块 Agent 报告</h2>
        ${markdownToHtml(result.report)}
      </div>
      <div class="forecast-box">
        <h2>板块数据快照</h2>
        <table class="forecast-table sector-table">
          <thead>
            <tr>
              <th>板块</th>
              <th>ETF</th>
              <th>价格日</th>
              <th>收盘</th>
              <th>5日</th>
              <th>20日</th>
              <th>60日</th>
              <th>量能</th>
              <th>评分</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((row) => `
              <tr>
                <td>${escapeHtml(row.name)}</td>
                <td>${escapeHtml(row.symbol)}</td>
                <td>${escapeHtml(row.price_date || "-")}</td>
                <td>${escapeHtml(row.close ?? "-")}</td>
                <td>${escapeHtml(row.return_5d ?? "-")}%</td>
                <td>${escapeHtml(row.return_20d ?? "-")}%</td>
                <td>${escapeHtml(row.return_60d ?? "-")}%</td>
                <td>${escapeHtml(row.volume_ratio ?? "-")}</td>
                <td><strong>${escapeHtml(row.score ?? "n/a")}</strong></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;
  syncHeader();
}

function renderSectorReportsList() {
  const reports = state.sectorReports || [];
  $("#sectorReportsList").innerHTML = reports.length ? reports.map((report, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-date="${escapeHtml(report.date)}" type="button">
      <strong>板块报告 / ${escapeHtml(report.date)}</strong>
      <span>${index === 0 ? "最新报告 / " : ""}${escapeHtml(report.modified_label)}</span>
    </button>
  `).join("") : '<div class="message">暂无保存的板块报告。</div>';
  $$("#sectorReportsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      setMode("sector");
      $("#sectorDateInput").value = button.dataset.date;
      loadSectorReport(button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

async function loadSectorReports({ autoLoadLatest = false } = {}) {
  const payload = await requestJson("/api/sector/reports?limit=80");
  state.sectorReports = payload.reports || [];
  renderSectorReportsList();
  if (autoLoadLatest && !state.sectorResult && state.sectorReports.length) {
    await loadSectorReport(state.sectorReports[0].date, { silent: true });
  }
}

async function loadSectorReport(date = "", options = {}) {
  if (!options.silent) setStatus("读取板块报告中");
  const query = new URLSearchParams();
  if (date) query.set("date", date);
  const payload = await requestJson(`/api/sector/report?${query.toString()}`);
  renderSectorResult(payload.report);
  $("#sectorDateInput").value = payload.report.date || $("#sectorDateInput").value;
  if (!options.silent) setStatus("空闲");
}

function renderMemoryList() {
  const rows = visibleMemoryRows($("#tickerInput").value.trim().toUpperCase()).slice(0, 12);
  $("#memoryList").innerHTML = rows.length ? rows.map((entry) => `
    <div class="memory-item-row">
      <button class="memory-item" data-ticker="${escapeHtml(entry.ticker)}" data-date="${escapeHtml(entry.date)}" type="button">
        <strong>${escapeHtml(entry.ticker)} / ${escapeHtml(entry.date)}</strong>
        <span>${escapeHtml(entry.rating)} / ${entry.pending ? "pending" : escapeHtml(entry.raw || "resolved")}</span>
      </button>
      <button class="icon-delete" data-id="${escapeHtml(entry.id)}" title="仅在网页中隐藏这条记忆" type="button">隐藏</button>
    </div>
  `).join("") : '<div class="message">暂无可见记忆日志。</div>';

  $$("#memoryList .memory-item").forEach((button) => {
    button.addEventListener("click", () => {
      setMode("stock");
      $("#tickerInput").value = button.dataset.ticker;
      $("#dateInput").value = button.dataset.date;
      loadReport(button.dataset.ticker, button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
  $$("#memoryList .icon-delete").forEach((button) => {
    button.addEventListener("click", () => hideMemoryEntry(button.dataset.id));
  });
}

function renderRunsList() {
  const runs = state.runs || [];
  $("#runsList").innerHTML = runs.length ? runs.map((run, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-ticker="${escapeHtml(run.ticker)}" data-date="${escapeHtml(run.date)}" type="button">
      <strong>${escapeHtml(run.ticker)} / ${escapeHtml(run.date)}</strong>
      <span>${index === 0 ? "最新有效报告 / " : ""}${escapeHtml(run.modified_label)}</span>
    </button>
  `).join("") : '<div class="message">暂无保存的有效个股报告。</div>';
  $$("#runsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      setMode("stock");
      $("#tickerInput").value = button.dataset.ticker;
      $("#dateInput").value = button.dataset.date;
      loadReport(button.dataset.ticker, button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

function renderWatchlists() {
  const lists = state.watchlists || [];
  if (!lists.length) {
    $("#watchlistSelect").innerHTML = '<option value="">暂无组合</option>';
    $("#watchlistTickers").innerHTML = '<p class="message">先创建一个自选股组合。</p>';
    state.currentWatchlist = "";
    return;
  }
  if (!state.currentWatchlist || !lists.some((item) => item.name === state.currentWatchlist)) {
    state.currentWatchlist = lists[0].name;
  }
  $("#watchlistSelect").innerHTML = lists.map((item) => `
    <option value="${escapeHtml(item.name)}" ${item.name === state.currentWatchlist ? "selected" : ""}>
      ${escapeHtml(item.name)} (${(item.tickers || []).length})
    </option>
  `).join("");
  renderWatchlistTickers();
}

function currentWatchlist() {
  return (state.watchlists || []).find((item) => item.name === state.currentWatchlist);
}

function renderWatchlistTickers() {
  const list = currentWatchlist();
  const tickers = list?.tickers || [];
  $("#watchlistTickers").innerHTML = tickers.length ? tickers.map((ticker) => `
    <span class="ticker-chip">
      ${escapeHtml(ticker)}
      <button data-ticker="${escapeHtml(ticker)}" type="button" title="从组合移除">×</button>
    </span>
  `).join("") : '<p class="message">这个组合里还没有股票。</p>';
  $$("#watchlistTickers button").forEach((button) => {
    button.addEventListener("click", () => removeWatchlistTicker(button.dataset.ticker));
  });
}

function renderWatchlistResult(result) {
  state.watchlistResult = result;
  $("#watchlistEmpty").style.display = "none";
  const reports = result.reports || [];
  const errors = result.errors || [];
  $("#watchlistResult").innerHTML = `
    <div class="grid">
      <div class="decision-box">
        <h2>自选股汇总 Agent 报告</h2>
        ${markdownToHtml(result.summary)}
      </div>
      ${errors.length ? `
        <div class="message error-message">
          ${errors.map((item) => `${escapeHtml(item.ticker)}：${escapeHtml(item.error)}`).join("<br>")}
        </div>
      ` : ""}
      <div class="grid two">
        ${reports.map((item) => reportCard(
          `${item.ticker} 个股报告`,
          ratingFromDecision(item.report?.decision),
          item.report?.decision || ""
        )).join("")}
      </div>
    </div>
  `;
  syncHeader();
}

function renderWatchlistReportsList() {
  const reports = state.watchlistReports || [];
  $("#watchlistReportsList").innerHTML = reports.length ? reports.map((report, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-date="${escapeHtml(report.date)}" type="button">
      <strong>${escapeHtml(report.name)} / ${escapeHtml(report.date)}</strong>
      <span>${index === 0 ? "最新报告 / " : ""}${escapeHtml(report.modified_label)} / ${(report.tickers || []).length} 个标的</span>
    </button>
  `).join("") : '<div class="message">暂无保存的自选股报告。</div>';
  $$("#watchlistReportsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      setMode("watchlist");
      $("#watchlistDateInput").value = button.dataset.date;
      loadWatchlistReport(button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

async function loadWatchlistReports({ autoLoadLatest = false } = {}) {
  if (!state.currentWatchlist) {
    state.watchlistReports = [];
    renderWatchlistReportsList();
    return;
  }
  const query = new URLSearchParams({ name: state.currentWatchlist, limit: "80" });
  const payload = await requestJson(`/api/watchlist/reports?${query.toString()}`);
  state.watchlistReports = payload.reports || [];
  renderWatchlistReportsList();
  if (autoLoadLatest && !state.watchlistResult && state.watchlistReports.length) {
    await loadWatchlistReport(state.watchlistReports[0].date, { silent: true });
  }
}

async function loadWatchlistReport(date = "", options = {}) {
  if (!state.currentWatchlist) {
    throw new Error("请先选择自选股组合");
  }
  if (!options.silent) setStatus("读取自选股报告中");
  const query = new URLSearchParams({ name: state.currentWatchlist });
  if (date) query.set("date", date);
  const payload = await requestJson(`/api/watchlist/report?${query.toString()}`);
  renderWatchlistResult(payload.report);
  $("#watchlistDateInput").value = payload.report.date || $("#watchlistDateInput").value;
  if (!options.silent) setStatus("空闲");
}

async function loadConfig() {
  const payload = await requestJson("/api/config");
  const cfg = payload.config || {};
  $("#configLine").textContent = [
    cfg.llm_provider,
    cfg.deep_think_llm,
    cfg.output_language,
  ].filter(Boolean).join(" / ");
}

async function loadRuns({ autoLoadLatest = false } = {}) {
  const payload = await requestJson("/api/runs");
  state.runs = payload.runs || [];
  renderRunsList();
  if (autoLoadLatest && !state.report && state.runs.length) {
    const latest = state.runs[0];
    await loadReport(latest.ticker, latest.date, { silent: true });
  }
}

async function loadMemory() {
  const ticker = $("#tickerInput").value.trim().toUpperCase();
  const payload = await requestJson(`/api/memory?ticker=${encodeURIComponent(ticker)}&limit=80`);
  state.memory = payload.entries || [];
  renderMemoryList();
  if (state.report) renderMemory(state.report);
}

async function loadReport(ticker = "", date = "", options = {}) {
  if (!options.silent) setStatus("读取中");
  const query = new URLSearchParams();
  if (ticker) query.set("ticker", ticker);
  if (date) query.set("date", date);
  const payload = await requestJson(`/api/report?${query.toString()}`);
  renderReport(payload.report);
  await loadMemory();
  if (!options.silent) setStatus("空闲");
}

async function loadWatchlists() {
  const payload = await requestJson("/api/watchlists");
  state.watchlists = payload.watchlists || [];
  renderWatchlists();
  await loadWatchlistReports();
}

async function createWatchlist(event) {
  event.preventDefault();
  const name = $("#watchlistNameInput").value.trim();
  if (!name) {
    setStatus("组合名称不能为空", "error");
    return;
  }
  const payload = await requestJson("/api/watchlists", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  state.currentWatchlist = payload.watchlist.name;
  await loadWatchlists();
  setStatus("组合已准备好");
}

async function addWatchlistTicker(event) {
  event.preventDefault();
  const name = state.currentWatchlist || $("#watchlistNameInput").value.trim();
  const ticker = $("#watchlistTickerInput").value.trim().toUpperCase();
  if (!name || !ticker) {
    setStatus("组合和 Ticker 都不能为空", "error");
    return;
  }
  const payload = await requestJson("/api/watchlists/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, ticker }),
  });
  state.currentWatchlist = payload.watchlist.name;
  $("#watchlistTickerInput").value = "";
  await loadWatchlists();
  setStatus("已加入组合");
}

async function removeWatchlistTicker(ticker) {
  if (!state.currentWatchlist || !ticker) return;
  const payload = await requestJson("/api/watchlists/remove", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: state.currentWatchlist, ticker }),
  });
  state.currentWatchlist = payload.watchlist.name;
  await loadWatchlists();
  setStatus("已从网页组合中移除");
}

async function runSectorAnalysis(event) {
  event.preventDefault();
  const date = $("#sectorDateInput").value;
  const lookbackDays = Number($("#sectorLookbackInput").value || 120);
  if (!date) {
    setStatus("板块分析需要日期", "error");
    return;
  }
  setMode("sector");
  setBusy("sector", true);
  setStatus("板块分析排队中");
  try {
    const payload = await requestJson("/api/sector/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date, lookback_days: lookbackDays }),
    });
    state.activeJob = payload.job_id;
    pollJob(payload.job_id);
  } catch (error) {
    setStatus(error.message, "error");
    setBusy("sector", false);
  }
}

async function runStockAnalysis(event) {
  event.preventDefault();
  const ticker = $("#tickerInput").value.trim().toUpperCase();
  const date = $("#dateInput").value;
  const assetType = $("#assetInput").value;
  if (!ticker || !date) {
    setStatus("个股分析需要 Ticker 和日期", "error");
    return;
  }
  setMode("stock");
  setBusy("stock", true);
  setStatus("个股分析排队中");
  try {
    const payload = await requestJson("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticker, date, asset_type: assetType }),
    });
    state.activeJob = payload.job_id;
    pollJob(payload.job_id);
  } catch (error) {
    setStatus(error.message, "error");
    setBusy("stock", false);
  }
}

async function runWatchlistAnalysis(event) {
  event.preventDefault();
  const list = currentWatchlist();
  const date = $("#watchlistDateInput").value;
  const assetType = $("#watchlistAssetInput").value;
  if (!list || !(list.tickers || []).length) {
    setStatus("自选股组合里还没有股票", "error");
    return;
  }
  if (!date) {
    setStatus("自选股分析需要日期", "error");
    return;
  }
  setMode("watchlist");
  setBusy("watchlist", true);
  setStatus("自选股分析排队中");
  try {
    const payload = await requestJson("/api/watchlist/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: list.name,
        tickers: list.tickers,
        date,
        asset_type: assetType,
      }),
    });
    state.activeJob = payload.job_id;
    pollJob(payload.job_id);
  } catch (error) {
    setStatus(error.message, "error");
    setBusy("watchlist", false);
  }
}

function formatJobStatus(job) {
  const message = job.message || job.status || "";
  const progress = job.progress || {};
  if (progress.current && progress.total) {
    return `${message}（${progress.current}/${progress.total}）`;
  }
  return message;
}

async function pollJob(jobId) {
  try {
    const payload = await requestJson(`/api/job?id=${encodeURIComponent(jobId)}`);
    const job = payload.job;
    setStatus(formatJobStatus(job), job.status === "error" ? "error" : "");
    if (job.status === "complete") {
      if (job.mode === "sector") {
        renderSectorResult(job.result);
        await loadSectorReports();
        setBusy("sector", false);
      } else if (job.mode === "stock") {
        renderReport(job.result);
        await loadRuns();
        await loadMemory();
        setBusy("stock", false);
      } else if (job.mode === "watchlist") {
        renderWatchlistResult(job.result);
        await loadRuns();
        await loadMemory();
        await loadWatchlists();
        await loadWatchlistReports();
        setBusy("watchlist", false);
      }
      setStatus("空闲");
      return;
    }
    if (job.status === "error") {
      setBusy(job.mode, false);
      return;
    }
    setTimeout(() => pollJob(jobId), 1800);
  } catch (error) {
    setStatus(error.message, "error");
    setBusy(state.mode, false);
  }
}

function setupTabs() {
  $$(".tab").forEach((button) => {
    button.addEventListener("click", () => {
      $$(".tab").forEach((tab) => tab.classList.remove("active"));
      $$(".tab-panel").forEach((panel) => panel.classList.remove("active"));
      button.classList.add("active");
      $(`#${button.dataset.tab}`).classList.add("active");
    });
  });
}

function setupEvents() {
  $$(".mode-button").forEach((button) => {
    button.addEventListener("click", () => setMode(button.dataset.mode));
  });
  $("#sectorForm").addEventListener("submit", runSectorAnalysis);
  $("#sectorLoadBtn").addEventListener("click", () => {
    const date = $("#sectorDateInput").value;
    setMode("sector");
    loadSectorReport(date).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshSectorReportsBtn").addEventListener("click", () => {
    loadSectorReports().catch((error) => setStatus(error.message, "error"));
  });
  $("#stockForm").addEventListener("submit", runStockAnalysis);
  $("#loadBtn").addEventListener("click", () => {
    const ticker = $("#tickerInput").value.trim().toUpperCase();
    const date = $("#dateInput").value;
    setMode("stock");
    loadReport(ticker, date).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshRunsBtn").addEventListener("click", () => loadRuns());
  $("#refreshMemoryBtn").addEventListener("click", loadMemory);
  $("#restoreMemoryBtn").addEventListener("click", () => {
    state.hiddenMemoryIds.clear();
    saveHiddenMemoryIds();
    renderMemoryList();
    if (state.report) renderMemory(state.report);
  });
  $("#tickerInput").addEventListener("change", loadMemory);
  $("#watchlistCreateForm").addEventListener("submit", (event) => {
    createWatchlist(event).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistAddForm").addEventListener("submit", (event) => {
    addWatchlistTicker(event).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistSelect").addEventListener("change", () => {
    state.currentWatchlist = $("#watchlistSelect").value;
    renderWatchlistTickers();
    loadWatchlistReports().catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistLoadBtn").addEventListener("click", () => {
    setMode("watchlist");
    loadWatchlistReport($("#watchlistDateInput").value).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshWatchlistReportsBtn").addEventListener("click", () => {
    loadWatchlistReports().catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistRunForm").addEventListener("submit", runWatchlistAnalysis);
}

async function boot() {
  const date = today();
  $("#sectorDateInput").value = date;
  $("#dateInput").value = date;
  $("#watchlistDateInput").value = date;
  setupTabs();
  setupEvents();
  setMode("sector");
  await loadConfig().catch((error) => setStatus(error.message, "error"));
  await loadSectorReports({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
  await loadRuns({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
  await loadMemory().catch((error) => setStatus(error.message, "error"));
  await loadWatchlists().catch((error) => setStatus(error.message, "error"));
  syncHeader();
}

boot();
