const PAGE_LABELS = {
  home: "首页",
  sector: "板块分析",
  etf: "ETF分析",
  stock: "个股分析",
  watchlist: "自选股分析",
};

const state = {
  page: document.body.dataset.page || "sector",
  report: null,
  sectorResult: null,
  etfResult: null,
  watchlistResult: null,
  memory: [],
  runs: [],
  sectorReports: [],
  etfReports: [],
  watchlists: [],
  watchlistReports: [],
  currentWatchlist: "",
  activeJob: null,
  hiddenMemoryIds: new Set(JSON.parse(localStorage.getItem("hiddenMemoryIds") || "[]")),
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function today() {
  return new Date().toISOString().slice(0, 10);
}

function appRoute(page, query = "") {
  const staticSite = document.body.dataset.staticSite === "true" || window.location.pathname.endsWith(".html");
  return `${staticSite ? `${page}.html` : `/${page}`}${query}`;
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function saveHiddenMemoryIds() {
  localStorage.setItem("hiddenMemoryIds", JSON.stringify([...state.hiddenMemoryIds]));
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
      const level = Math.min(heading[1].length, 4);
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

async function requestJson(url, options) {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || `HTTP ${response.status}`);
  }
  return payload;
}

function setText(selector, value) {
  const node = $(selector);
  if (node) node.textContent = value;
}

function setStatus(text, kind = "") {
  const el = $("#jobStatus");
  if (!el) return;
  el.textContent = text;
  el.title = text;
  el.className = kind;
}

function setStatusFromJob(job) {
  let text = formatJobStatus(job);
  if (job.status === "error") {
    const prefix = job.error_type ? `${job.error_type}: ` : "";
    text = `${prefix}${job.message || "任务失败"}`;
    if (job.traceback) text += `\n\n${job.traceback}`;
  }
  setStatus(text, job.status === "error" ? "error" : "");
}

function setMetric(subject = "-", date = "-") {
  setText("#activeMode", PAGE_LABELS[state.page] || "-");
  setText("#activeSubject", subject || "-");
  setText("#activeDate", date || "-");
}

function syncHeader() {
  if (state.page === "sector" && state.sectorResult) {
    setMetric(state.sectorResult.type_label || "板块分析", state.sectorResult.date);
  } else if (state.page === "etf" && state.etfResult) {
    setMetric(state.etfResult.keyword, state.etfResult.date);
  } else if (state.page === "stock" && state.report) {
    setMetric(state.report.input.ticker, state.report.input.date);
  } else if (state.page === "watchlist" && state.watchlistResult) {
    setMetric(state.watchlistResult.name, state.watchlistResult.date);
  } else {
    setMetric("-", "-");
  }
}

function setBusy(mode, busy) {
  const selectors = {
    sector: ["#sectorRunBtn", "#sectorLoadBtn"],
    etf: ["#etfRunBtn", "#etfLoadBtn"],
    stock: ["#runBtn", "#loadBtn"],
    watchlist: ["#watchlistRunBtn", "#watchlistLoadBtn"],
  }[mode] || [];
  selectors.forEach((selector) => {
    const node = $(selector);
    if (node) node.disabled = busy;
  });
}

function reportPanelTitle(panel) {
  const heading = $("h1, h2, h3, strong", panel);
  return heading?.textContent?.trim() || "分析报告";
}

function closeReportModal() {
  const modal = $("#reportModal");
  if (!modal) return;
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
  document.body.classList.remove("modal-open");
}

function ensureReportModal() {
  let modal = $("#reportModal");
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "reportModal";
  modal.className = "report-modal";
  modal.setAttribute("aria-hidden", "true");
  modal.innerHTML = `
    <div class="report-modal-backdrop" data-close-report-modal></div>
    <section class="report-modal-shell" role="dialog" aria-modal="true" aria-labelledby="reportModalTitle">
      <header class="report-modal-header">
        <div>
          <span>Expanded Report</span>
          <strong id="reportModalTitle">分析报告</strong>
        </div>
        <button class="report-modal-close" data-close-report-modal type="button" title="关闭" aria-label="关闭放大报告"></button>
      </header>
      <div class="report-modal-body"></div>
    </section>
  `;
  document.body.appendChild(modal);
  modal.addEventListener("click", (event) => {
    if (event.target.closest("[data-close-report-modal]")) closeReportModal();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && modal.classList.contains("open")) closeReportModal();
  });
  return modal;
}

function openReportModal(panel) {
  const modal = ensureReportModal();
  const title = reportPanelTitle(panel);
  const clone = panel.cloneNode(true);
  clone.querySelectorAll(".expand-report-btn").forEach((button) => button.remove());
  clone.removeAttribute("data-expand-ready");
  clone.classList.add("expanded-report-clone");
  $(".report-modal-header strong", modal).textContent = title;
  const body = $(".report-modal-body", modal);
  body.innerHTML = "";
  body.appendChild(clone);
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  document.body.classList.add("modal-open");
}

function enhanceExpandableReports(root = document) {
  $$(".report-card, .decision-box, .forecast-box", root).forEach((panel) => {
    if (panel.closest(".report-modal") || panel.dataset.expandReady === "true") return;
    panel.dataset.expandReady = "true";
    panel.classList.add("expandable-report");
    const button = document.createElement("button");
    button.className = "expand-report-btn";
    button.type = "button";
    button.title = "放大查看";
    button.setAttribute("aria-label", `放大查看 ${reportPanelTitle(panel)}`);
    button.innerHTML = '<span class="expand-glyph" aria-hidden="true"></span>';
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      openReportModal(panel);
    });
    panel.appendChild(button);
  });
}

function reportCard(title, label, content) {
  return `
    <article class="report-card">
      <header>
        <h3>${escapeHtml(title)}</h3>
        <span>${escapeHtml(label)}</span>
      </header>
      ${markdownToHtml(content)}
    </article>
  `;
}

function miniChart(points = [], support = null, resistance = null) {
  const data = (points || []).filter((p) => Number.isFinite(Number(p.close))).slice(-60);
  if (data.length < 2) return '<div class="mini-chart empty">暂无图表数据</div>';
  const w = 360;
  const h = 150;
  const closes = data.map((p) => Number(p.close));
  const highs = data.map((p) => Number(p.high)).filter(Number.isFinite);
  const lows = data.map((p) => Number(p.low)).filter(Number.isFinite);
  const extras = [support, resistance].filter((v) => Number.isFinite(Number(v))).map(Number);
  const min = Math.min(...closes, ...highs, ...lows, ...extras);
  const max = Math.max(...closes, ...highs, ...lows, ...extras);
  const span = max - min || 1;
  const mapX = (i) => (i / (data.length - 1)) * w;
  const mapY = (value) => h - ((Number(value) - min) / span) * h;
  const xy = data.map((p, i) => {
    const x = mapX(i);
    const y = mapY(p.close);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const candleLines = data.map((p, i) => {
    const x = mapX(i);
    const high = Number.isFinite(Number(p.high)) ? Number(p.high) : Number(p.close);
    const low = Number.isFinite(Number(p.low)) ? Number(p.low) : Number(p.close);
    const close = Number(p.close);
    const top = mapY(high);
    const bottom = mapY(low);
    const yClose = mapY(close);
    const previous = i > 0 ? Number(data[i - 1].close) : close;
    const klass = close >= previous ? "candle up" : "candle down";
    return `<g class="${klass}"><line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${top.toFixed(1)}" y2="${bottom.toFixed(1)}" /><line x1="${Math.max(0, x - 2).toFixed(1)}" x2="${Math.min(w, x + 2).toFixed(1)}" y1="${yClose.toFixed(1)}" y2="${yClose.toFixed(1)}" /></g>`;
  }).join("");
  const volumeBars = data.map((p, i) => {
    const x = mapX(i);
    const high = Number.isFinite(Number(p.high)) ? Number(p.high) : Number(p.close);
    const low = Number.isFinite(Number(p.low)) ? Number(p.low) : Number(p.close);
    const top = mapY(high);
    const bottom = mapY(low);
    return `<rect x="${Math.max(0, x - 1.2).toFixed(1)}" y="${top.toFixed(1)}" width="2.4" height="${Math.max(1, bottom - top).toFixed(1)}" class="range-fill" />`;
  }).join("");
  const labelY = (value) => mapY(value).toFixed(1);
  const lineY = (value) => h - ((Number(value) - min) / span) * h;
  const supportLine = Number.isFinite(Number(support))
    ? `<line x1="0" x2="${w}" y1="${lineY(support).toFixed(1)}" y2="${lineY(support).toFixed(1)}" class="support-line" />`
    : "";
  const resistanceLine = Number.isFinite(Number(resistance))
    ? `<line x1="0" x2="${w}" y1="${lineY(resistance).toFixed(1)}" y2="${lineY(resistance).toFixed(1)}" class="resistance-line" />`
    : "";
  return `
    <svg class="mini-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="走势折线图">
      <defs>
        <linearGradient id="chartGlow" x1="0" x2="1" y1="0" y2="0">
          <stop stop-color="#8af4ff" />
          <stop offset="1" stop-color="#ff8de3" />
        </linearGradient>
      </defs>
      ${volumeBars}
      ${supportLine}
      ${resistanceLine}
      ${candleLines}
      <polyline points="${xy}" fill="none" stroke="url(#chartGlow)" stroke-width="3" />
      <text x="4" y="${labelY(max)}" class="chart-label">${max.toFixed(2)}</text>
      <text x="4" y="${Math.max(12, Number(labelY(min)) - 2).toFixed(1)}" class="chart-label">${min.toFixed(2)}</text>
    </svg>
  `;
}

function ratingFromDecision(text) {
  const value = String(text ?? "");
  const explicit = value.match(/\*\*Rating\*\*\s*:\s*([A-Za-z]+)/i)
    || value.match(/Rating\s*:\s*\**([A-Za-z]+)/i)
    || value.match(/评级\s*[:：]\s*([^\n]+)/);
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
      <div class="table-scroll">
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
    </div>
  `;
}

function renderOverview(report) {
  const overview = $("#overview");
  if (!overview) return;
  const sections = [
    ["输入", `${report.input.ticker} / ${report.input.date}`],
    ["分析师", "市场、情绪、新闻、基本面、反思"],
    ["研究", "牛方 / 熊方 / 研究经理"],
    ["交易", "交易员计划"],
    ["风险", "激进 / 保守 / 中立 / 组合经理"],
  ];
  overview.innerHTML = `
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
  enhanceExpandableReports(overview);
}

function renderAnalysts(report) {
  const target = $("#analysts");
  if (!target) return;
  const reports = report.reports || {};
  target.innerHTML = `
    <div class="grid two">
      ${reportCard("市场分析师", "Market", reports.market)}
      ${reportCard("情绪分析师", "Sentiment", reports.sentiment)}
      ${reportCard("新闻分析师", "News", reports.news)}
      ${reportCard("基本面分析师", "Fundamentals", reports.fundamentals)}
      ${reportCard("反思分析师", "Reflection", reports.reflection)}
    </div>
  `;
  enhanceExpandableReports(target);
}

function renderDebate(report) {
  const target = $("#debate");
  if (!target) return;
  const research = report.research || {};
  const risk = report.risk || {};
  target.innerHTML = `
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
  enhanceExpandableReports(target);
}

function renderDecision(report) {
  const target = $("#decision");
  if (!target) return;
  target.innerHTML = `
    <div class="grid">
      <div class="decision-box">
        <h2>组合经理最终决策</h2>
        ${markdownToHtml(report.decision)}
      </div>
      ${renderForecastTable(report.forecasts)}
    </div>
  `;
  enhanceExpandableReports(target);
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
  const target = $("#memory");
  if (!target) return;
  const activeTicker = report?.input?.ticker || $("#tickerInput")?.value.trim().toUpperCase();
  const rows = visibleMemoryRows(activeTicker).slice(0, 20);
  target.innerHTML = `
    <div class="grid">
      ${renderForecastTable(report?.forecasts || [])}
      <div class="forecast-box">
        <h2>历史记忆与反思</h2>
        ${rows.length ? `
          <div class="table-scroll">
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
          </div>
        ` : '<p class="message">暂无该标的的可见记忆日志。</p>'}
      </div>
    </div>
  `;
  $$("#memory .memory-delete").forEach((button) => {
    button.addEventListener("click", () => hideMemoryEntry(button.dataset.id));
  });
  enhanceExpandableReports(target);
}

function renderReport(report) {
  state.report = report;
  const empty = $("#emptyState");
  if (empty) empty.style.display = "none";
  if ($("#tickerInput")) $("#tickerInput").value = report.input.ticker || $("#tickerInput").value;
  if ($("#dateInput")) $("#dateInput").value = report.input.date || $("#dateInput").value;
  renderOverview(report);
  renderAnalysts(report);
  renderDebate(report);
  renderDecision(report);
  renderMemory(report);
  syncHeader();
}

function renderSectorResult(result) {
  state.sectorResult = result;
  const empty = $("#sectorEmpty");
  if (empty) empty.style.display = "none";
  const target = $("#sectorResult");
  if (!target) return;
  const rows = result.sectors || [];
  const topRows = rows.slice(0, 8);
  target.innerHTML = `
    <div class="grid">
      <div class="decision-box large-report">
        <h2>${escapeHtml(result.type_label || "板块")} Agent 报告</h2>
        ${markdownToHtml(result.report)}
      </div>
      <div class="grid two">
        ${topRows.slice(0, 4).map((row) => `
          <article class="chart-card">
            <header>
              <strong>${escapeHtml(row.name)}</strong>
              <button class="ghost small sector-etf-link" data-keyword="${escapeHtml(row.name)}" type="button">ETF分析</button>
            </header>
            ${miniChart(row.chart, row.support, row.resistance)}
            <div class="chart-meta">
              <span>支撑 ${escapeHtml(row.support ?? "-")}</span>
              <span>压力 ${escapeHtml(row.resistance ?? "-")}</span>
              <span>20日 ${escapeHtml(row.return_20d ?? "-")}%</span>
            </div>
          </article>
        `).join("")}
      </div>
      <div class="forecast-box">
        <h2>候选池快照（${escapeHtml(result.pool_size || rows.length)}）</h2>
        <div class="table-scroll">
          <table class="forecast-table sector-table">
            <thead>
              <tr>
                <th>板块</th>
                <th>代码/指数</th>
                <th>价格日</th>
                <th>收盘</th>
                <th>5日</th>
                <th>20日</th>
                <th>60日</th>
                <th>支撑</th>
                <th>压力</th>
                <th>量能</th>
                <th>资金净额</th>
                <th>5日净额</th>
                <th>领涨股</th>
                <th>评分</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((row) => `
                <tr>
                  <td>${escapeHtml(row.name)}</td>
                  <td>${escapeHtml(row.code || row.symbol || "-")}</td>
                  <td>${escapeHtml(row.price_date || "-")}</td>
                  <td>${escapeHtml(row.close ?? "-")}</td>
                  <td>${escapeHtml(row.return_5d ?? "-")}%</td>
                  <td>${escapeHtml(row.return_20d ?? "-")}%</td>
                  <td>${escapeHtml(row.return_60d ?? "-")}%</td>
                  <td>${escapeHtml(row.support ?? "-")}</td>
                  <td>${escapeHtml(row.resistance ?? "-")}</td>
                  <td>${escapeHtml(row.volume_ratio ?? "-")}</td>
                  <td>${escapeHtml(row.flow?.net_amount ?? "-")}</td>
                  <td>${escapeHtml(row.flow?.five_day_net_amount ?? "-")}</td>
                  <td>${escapeHtml(row.flow?.leader || "-")}</td>
                  <td><strong>${escapeHtml(row.score ?? "n/a")}</strong></td>
                  <td><button class="link-button sector-etf-link" data-keyword="${escapeHtml(row.name)}" type="button">ETF分析</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
  $$("#sectorResult .sector-etf-link").forEach((button) => {
    button.addEventListener("click", () => {
      const keyword = button.dataset.keyword || "";
      const date = result.date || $("#sectorDateInput")?.value || today();
      window.location.href = appRoute("etf", `?keyword=${encodeURIComponent(keyword)}&date=${encodeURIComponent(date)}`);
    });
  });
  enhanceExpandableReports(target);
  syncHeader();
}

function renderSectorReportsList() {
  const target = $("#sectorReportsList");
  if (!target) return;
  const reports = state.sectorReports || [];
  target.innerHTML = reports.length ? reports.map((report, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-type="${escapeHtml(report.type || "market")}" data-date="${escapeHtml(report.date)}" type="button">
      <strong>${escapeHtml(report.type_label || report.type || "板块报告")} / ${escapeHtml(report.date)}</strong>
      <span>${index === 0 ? "最新报告 / " : ""}${escapeHtml(report.modified_label)}</span>
    </button>
  `).join("") : '<div class="message">暂无保存的板块报告。</div>';
  $$("#sectorReportsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      if ($("#sectorTypeInput")) {
        $("#sectorTypeInput").value = button.dataset.type || "market";
        syncSectorCandidateDefault();
      }
      $("#sectorDateInput").value = button.dataset.date;
      loadSectorReport(button.dataset.date, { type: button.dataset.type }).catch((error) => setStatus(error.message, "error"));
    });
  });
}

function renderEtfResult(result) {
  state.etfResult = result;
  const empty = $("#etfEmpty");
  if (empty) empty.style.display = "none";
  const target = $("#etfResult");
  if (!target) return;
  const etfs = result.etfs || [];
  target.innerHTML = `
    <div class="grid">
      <div class="decision-box large-report">
        <h2>${escapeHtml(result.keyword)} ETF Agent 报告</h2>
        ${markdownToHtml(result.report)}
      </div>
      <div class="grid two">
        ${etfs.map((etf) => `
          <article class="report-card">
            <header>
              <h3>${escapeHtml(etf.name)}</h3>
              <span>${escapeHtml(etf.code)}</span>
            </header>
            <div class="etf-body">
              <div class="chart-meta">
                <span>价格 ${escapeHtml(etf.price ?? "-")}</span>
                <span>涨跌 ${escapeHtml(etf.change_pct ?? "-")}%</span>
                <span>成交额 ${escapeHtml(etf.amount ?? "-")}</span>
              </div>
              <div class="table-scroll">
                <table class="forecast-table">
                  <thead>
                    <tr>
                      <th>重仓股</th>
                      <th>代码</th>
                      <th>占比</th>
                      <th>龙头分</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${(etf.leaders || []).map((stock) => `
                      <tr>
                        <td>${escapeHtml(stock.name || "-")}</td>
                        <td>${escapeHtml(stock.code || "-")}</td>
                        <td>${escapeHtml(stock.ratio ?? "-")}</td>
                        <td>${escapeHtml(stock.leader_score ?? "-")}</td>
                        <td><button class="link-button add-leader" data-code="${escapeHtml(stock.code || "")}" type="button">加入自选</button></td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            </div>
          </article>
        `).join("")}
      </div>
    </div>
  `;
  $$("#etfResult .add-leader").forEach((button) => {
    button.addEventListener("click", () => addLeaderToWatchlist(button.dataset.code));
  });
  enhanceExpandableReports(target);
  syncHeader();
}

function renderEtfReportsList() {
  const target = $("#etfReportsList");
  if (!target) return;
  const reports = state.etfReports || [];
  target.innerHTML = reports.length ? reports.map((report, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-keyword="${escapeHtml(report.keyword)}" data-date="${escapeHtml(report.date)}" type="button">
      <strong>${escapeHtml(report.keyword)} / ${escapeHtml(report.date)}</strong>
      <span>${index === 0 ? "最新报告 / " : ""}${escapeHtml(report.modified_label)}</span>
    </button>
  `).join("") : '<div class="message">暂无保存的 ETF 报告。</div>';
  $$("#etfReportsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      $("#etfKeywordInput").value = button.dataset.keyword;
      $("#etfDateInput").value = button.dataset.date;
      loadEtfReport(button.dataset.keyword, button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

async function addLeaderToWatchlist(code) {
  const typedName = $("#etfWatchlistNameInput")?.value.trim() || "";
  const selectedName = $("#etfWatchlistSelect")?.value || "";
  const name = typedName || selectedName || "默认自选";
  if (!code) {
    setStatus("重仓股代码为空，不能加入自选", "error");
    return;
  }
  await requestJson("/api/watchlists/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, ticker: code }),
  });
  if ($("#etfWatchlistNameInput")) $("#etfWatchlistNameInput").value = "";
  await loadEtfWatchlists();
  if ($("#etfWatchlistSelect")) $("#etfWatchlistSelect").value = name;
  setStatus(`已加入 ${name}：${code}`);
}

async function runEtfAnalysis(event) {
  event.preventDefault();
  const keyword = $("#etfKeywordInput").value.trim();
  const date = $("#etfDateInput").value;
  if (!keyword || !date) {
    setStatus("ETF 分析需要板块关键词和日期", "error");
    return;
  }
  setBusy("etf", true);
  setStatus("ETF 分析排队中");
  try {
    const payload = await requestJson("/api/etf/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keyword, date }),
    });
    state.activeJob = payload.job_id;
    pollJob(payload.job_id);
  } catch (error) {
    setStatus(error.message, "error");
    setBusy("etf", false);
  }
}

async function loadEtfReports({ autoLoadLatest = false } = {}) {
  if (!$("#etfReportsList")) return;
  const keyword = $("#etfKeywordInput")?.value.trim() || "";
  const query = new URLSearchParams();
  if (keyword) query.set("keyword", keyword);
  query.set("limit", "80");
  const payload = await requestJson(`/api/etf/reports?${query.toString()}`);
  state.etfReports = payload.reports || [];
  renderEtfReportsList();
  if (autoLoadLatest && !state.etfResult && state.etfReports.length) {
    const latest = state.etfReports[0];
    await loadEtfReport(latest.keyword, latest.date, { silent: true });
  }
}

async function loadEtfReport(keyword = "", date = "", options = {}) {
  if (!options.silent) setStatus("读取 ETF 报告中");
  const resolvedKeyword = keyword || $("#etfKeywordInput")?.value.trim() || "";
  const resolvedDate = date || $("#etfDateInput")?.value || "";
  const query = new URLSearchParams();
  if (resolvedKeyword) query.set("keyword", resolvedKeyword);
  if (resolvedDate) query.set("date", resolvedDate);
  const payload = await requestJson(`/api/etf/report?${query.toString()}`);
  renderEtfResult(payload.report);
  if ($("#etfKeywordInput")) $("#etfKeywordInput").value = payload.report.keyword || resolvedKeyword;
  if ($("#etfDateInput")) $("#etfDateInput").value = payload.report.date || resolvedDate;
  if (!options.silent) setStatus("空闲");
}

async function loadSectorReports({ autoLoadLatest = false } = {}) {
  if (!$("#sectorReportsList")) return;
  const payload = await requestJson("/api/sector/reports?limit=80");
  state.sectorReports = payload.reports || [];
  renderSectorReportsList();
  if (autoLoadLatest && !state.sectorResult && state.sectorReports.length) {
    const latest = state.sectorReports[0];
    await loadSectorReport(latest.date, { silent: true, type: latest.type });
  }
}

async function loadSectorReport(date = "", options = {}) {
  if (!options.silent) setStatus("读取板块报告中");
  const query = new URLSearchParams();
  query.set("type", options.type || $("#sectorTypeInput")?.value || "market");
  if (date) query.set("date", date);
  const payload = await requestJson(`/api/sector/report?${query.toString()}`);
  renderSectorResult(payload.report);
  if ($("#sectorTypeInput")) {
    $("#sectorTypeInput").value = payload.report.type || options.type || $("#sectorTypeInput").value;
    syncSectorCandidateDefault();
  }
  if ($("#sectorDateInput")) $("#sectorDateInput").value = payload.report.date || $("#sectorDateInput").value;
  if (!options.silent) setStatus("空闲");
}

function renderMemoryList() {
  const target = $("#memoryList");
  if (!target) return;
  const ticker = $("#tickerInput")?.value.trim().toUpperCase() || "";
  const rows = visibleMemoryRows(ticker).slice(0, 12);
  target.innerHTML = rows.length ? rows.map((entry) => `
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
  const target = $("#runsList");
  if (!target) return;
  const runs = state.runs || [];
  target.innerHTML = runs.length ? runs.map((run, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-ticker="${escapeHtml(run.ticker)}" data-date="${escapeHtml(run.date)}" type="button">
      <strong>${escapeHtml(run.ticker)} / ${escapeHtml(run.date)}</strong>
      <span>${index === 0 ? "最新有效报告 / " : ""}${escapeHtml(run.modified_label)}</span>
    </button>
  `).join("") : '<div class="message">暂无保存的有效个股报告。</div>';
  $$("#runsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      $("#tickerInput").value = button.dataset.ticker;
      $("#dateInput").value = button.dataset.date;
      loadReport(button.dataset.ticker, button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

async function loadRuns({ autoLoadLatest = false } = {}) {
  if (!$("#runsList")) return;
  const payload = await requestJson("/api/runs");
  state.runs = payload.runs || [];
  renderRunsList();
  if (autoLoadLatest && !state.report && state.runs.length) {
    const latest = state.runs[0];
    await loadReport(latest.ticker, latest.date, { silent: true });
  }
}

async function loadMemory() {
  if (!$("#memoryList") && !$("#memory")) return;
  const ticker = $("#tickerInput")?.value.trim().toUpperCase() || "";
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

function renderWatchlists() {
  const select = $("#watchlistSelect");
  if (!select) return;
  const lists = state.watchlists || [];
  if (!lists.length) {
    select.innerHTML = '<option value="">暂无组合</option>';
    if ($("#watchlistTickers")) $("#watchlistTickers").innerHTML = '<p class="message">先创建一个自选股组合。</p>';
    state.currentWatchlist = "";
    return;
  }
  if (!state.currentWatchlist || !lists.some((item) => item.name === state.currentWatchlist)) {
    state.currentWatchlist = lists[0].name;
  }
  select.innerHTML = lists.map((item) => `
    <option value="${escapeHtml(item.name)}" ${item.name === state.currentWatchlist ? "selected" : ""}>
      ${escapeHtml(item.name)} (${(item.tickers || []).length})
    </option>
  `).join("");
  renderWatchlistTickers();
}

function renderEtfWatchlistOptions() {
  const select = $("#etfWatchlistSelect");
  if (!select) return;
  const lists = state.watchlists || [];
  if (!lists.length) {
    select.innerHTML = '<option value="默认自选">默认自选（自动创建）</option>';
    return;
  }
  select.innerHTML = lists.map((item) => `
    <option value="${escapeHtml(item.name)}">${escapeHtml(item.name)} (${(item.tickers || []).length})</option>
  `).join("");
}

async function loadEtfWatchlists() {
  if (!$("#etfWatchlistSelect")) return;
  const payload = await requestJson("/api/watchlists");
  state.watchlists = payload.watchlists || [];
  renderEtfWatchlistOptions();
}

function currentWatchlist() {
  return (state.watchlists || []).find((item) => item.name === state.currentWatchlist);
}

function renderWatchlistTickers() {
  const target = $("#watchlistTickers");
  if (!target) return;
  const list = currentWatchlist();
  const tickers = list?.tickers || [];
  target.innerHTML = tickers.length ? tickers.map((ticker) => `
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
  const empty = $("#watchlistEmpty");
  if (empty) empty.style.display = "none";
  const target = $("#watchlistResult");
  if (!target) return;
  const reports = result.reports || [];
  const errors = result.errors || [];
  target.innerHTML = `
    <div class="grid">
      <div class="decision-box large-report">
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
  enhanceExpandableReports(target);
  syncHeader();
}

function renderWatchlistReportsList() {
  const target = $("#watchlistReportsList");
  if (!target) return;
  const reports = state.watchlistReports || [];
  target.innerHTML = reports.length ? reports.map((report, index) => `
    <button class="run-item ${index === 0 ? "latest" : ""}" data-date="${escapeHtml(report.date)}" type="button">
      <strong>${escapeHtml(report.name)} / ${escapeHtml(report.date)}</strong>
      <span>${index === 0 ? "最新报告 / " : ""}${escapeHtml(report.modified_label)} / ${(report.tickers || []).length} 个标的</span>
    </button>
  `).join("") : '<div class="message">暂无保存的自选股报告。</div>';
  $$("#watchlistReportsList .run-item").forEach((button) => {
    button.addEventListener("click", () => {
      $("#watchlistDateInput").value = button.dataset.date;
      loadWatchlistReport(button.dataset.date).catch((error) => setStatus(error.message, "error"));
    });
  });
}

async function loadWatchlistReports({ autoLoadLatest = false } = {}) {
  if (!$("#watchlistReportsList")) return;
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
  if ($("#watchlistDateInput")) $("#watchlistDateInput").value = payload.report.date || $("#watchlistDateInput").value;
  if (!options.silent) setStatus("空闲");
}

async function loadWatchlists({ autoLoadLatest = false } = {}) {
  if (!$("#watchlistSelect")) return;
  const payload = await requestJson("/api/watchlists");
  state.watchlists = payload.watchlists || [];
  renderWatchlists();
  await loadWatchlistReports({ autoLoadLatest });
}

async function loadConfig() {
  const target = $("#configLine");
  if (!target) return;
  const payload = await requestJson("/api/config");
  const cfg = payload.config || {};
  target.textContent = [
    cfg.llm_provider,
    cfg.deep_think_llm,
    cfg.output_language,
  ].filter(Boolean).join(" / ");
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
  const type = $("#sectorTypeInput").value;
  const lookbackDays = Number($("#sectorLookbackInput").value || 120);
  const maxCandidates = Number($("#sectorCandidateInput").value || 40);
  if (!date) {
    setStatus("板块分析需要日期", "error");
    return;
  }
  setBusy("sector", true);
  setStatus("板块分析排队中");
  try {
    const payload = await requestJson("/api/sector/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date, type, lookback_days: lookbackDays, max_candidates: maxCandidates }),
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
    return `${message} (${progress.current}/${progress.total})`;
  }
  if (progress.done && progress.total) {
    return `${message} (${progress.done}/${progress.total})`;
  }
  return message;
}

async function pollJob(jobId) {
  try {
    const payload = await requestJson(`/api/job?id=${encodeURIComponent(jobId)}`);
    const job = payload.job;
    setStatusFromJob(job);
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
      } else if (job.mode === "etf") {
        renderEtfResult(job.result);
        await loadEtfReports();
        setBusy("etf", false);
      } else if (job.mode === "watchlist") {
        renderWatchlistResult(job.result);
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
    setBusy(state.page, false);
  }
}

function setupTabs() {
  $$(".tab").forEach((button) => {
    button.addEventListener("click", () => {
      $$(".tab").forEach((tab) => tab.classList.remove("active"));
      $$(".tab-panel").forEach((panel) => panel.classList.remove("active"));
      button.classList.add("active");
      $(`#${button.dataset.tab}`)?.classList.add("active");
    });
  });
}

function syncSectorCandidateDefault() {
  const input = $("#sectorCandidateInput");
  const type = $("#sectorTypeInput")?.value || "market";
  if (!input) return;
  const defaults = { market: 8, industry: 60, concept: 80 };
  input.value = defaults[type] || 80;
}

function setupSectorPage() {
  $("#sectorDateInput").value = today();
  syncSectorCandidateDefault();
  $("#sectorForm").addEventListener("submit", runSectorAnalysis);
  $("#sectorTypeInput").addEventListener("change", () => {
    syncSectorCandidateDefault();
  });
  $("#sectorLoadBtn").addEventListener("click", () => {
    loadSectorReport($("#sectorDateInput").value).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshSectorReportsBtn").addEventListener("click", () => {
    loadSectorReports().catch((error) => setStatus(error.message, "error"));
  });
  loadSectorReports({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
}

function setupStockPage() {
  $("#dateInput").value = today();
  setupTabs();
  $("#stockForm").addEventListener("submit", runStockAnalysis);
  $("#loadBtn").addEventListener("click", () => {
    const ticker = $("#tickerInput").value.trim().toUpperCase();
    const date = $("#dateInput").value;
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
  loadRuns({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
  loadMemory().catch((error) => setStatus(error.message, "error"));
}

function setupEtfPage() {
  const params = new URLSearchParams(window.location.search);
  const paramDate = params.get("date") || "";
  const paramKeyword = params.get("keyword") || "";
  $("#etfDateInput").value = paramDate || today();
  $("#etfKeywordInput").value = paramKeyword;
  $("#etfForm").addEventListener("submit", runEtfAnalysis);
  $("#etfLoadBtn").addEventListener("click", () => {
    loadEtfReport($("#etfKeywordInput").value.trim(), $("#etfDateInput").value).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshEtfReportsBtn").addEventListener("click", () => {
    loadEtfReports({ autoLoadLatest: false }).catch((error) => setStatus(error.message, "error"));
  });
  $("#etfKeywordInput").addEventListener("change", () => {
    loadEtfReports({ autoLoadLatest: false }).catch((error) => setStatus(error.message, "error"));
  });
  loadEtfWatchlists().catch((error) => setStatus(error.message, "error"));
  if (paramKeyword && paramDate) {
    loadEtfReport(paramKeyword, paramDate, { silent: true })
      .catch(() => loadEtfReports({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error")));
  } else {
    loadEtfReports({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
  }
}

function setupWatchlistPage() {
  $("#watchlistDateInput").value = today();
  $("#watchlistCreateForm").addEventListener("submit", (event) => {
    createWatchlist(event).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistAddForm").addEventListener("submit", (event) => {
    addWatchlistTicker(event).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistSelect").addEventListener("change", () => {
    state.currentWatchlist = $("#watchlistSelect").value;
    renderWatchlistTickers();
    loadWatchlistReports({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistLoadBtn").addEventListener("click", () => {
    loadWatchlistReport($("#watchlistDateInput").value).catch((error) => setStatus(error.message, "error"));
  });
  $("#refreshWatchlistReportsBtn").addEventListener("click", () => {
    loadWatchlistReports({ autoLoadLatest: false }).catch((error) => setStatus(error.message, "error"));
  });
  $("#watchlistRunForm").addEventListener("submit", runWatchlistAnalysis);
  loadWatchlists({ autoLoadLatest: true }).catch((error) => setStatus(error.message, "error"));
}

async function boot() {
  document.documentElement.dataset.page = state.page;
  $$(".rail-link").forEach((link) => {
    const active = link.dataset.page === state.page;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
  });
  syncHeader();
  await loadConfig().catch((error) => setStatus(error.message, "error"));
  if (state.page === "sector") setupSectorPage();
  if (state.page === "etf") setupEtfPage();
  if (state.page === "stock") setupStockPage();
  if (state.page === "watchlist") setupWatchlistPage();
}

boot();
