# TA-Forecast

TA-Forecast 是一个本地多 Agent 证券分析工作台。它保留原有多分析师、研究辩论、风险评估和最终决策流程，并在此基础上加入 A 股 AKShare 数据、反思分析师、价格区间预测、报告记忆、板块分析、ETF 分析和可视化前端。

本项目用于课程和研究实验，不构成投资建议。

## 主要功能

- 个股分析：输入 ticker 或 A 股中文名称，例如 `002050.SZ`、`三花智控`，生成完整分析报告。
- 板块分析：支持交易市场板块、行业板块、概念板块三类候选池，缓存历史数据，展示走势、支撑位和压力位。
- ETF 分析：输入板块关键词，搜索相关 ETF，展示 ETF 重仓股和龙头候选，并可加入自选股组合。
- 自选股分析：维护多个自选股组合；已有个股报告会直接复用，只对缺失标的补充目标日分析，最后统一汇总。
- 报告可视化：本地网页会渲染 Markdown、表格、价格预测、记忆日志和历史报告；每个报告卡片右上角可放大阅读。
- 反思记忆：记录历史预测与真实结果偏差，为后续分析提供误差报告。
- 静态报告站：可把已有报告导出到 `docs/`，用于 GitHub Pages 公开浏览；静态站只读报告，不能运行新的分析任务。

## 启动本地网页

```powershell
cd <你的项目路径>\TradingAgents
D:\anaconda\python.exe -u webapp\server.py --host 127.0.0.1 --port 8765
```

然后打开：

```text
http://127.0.0.1:8765
```

首页进入工作台后可以选择：

- 板块分析
- 个股分析
- ETF 分析
- 自选股分析

## 常用命令

运行命令行入口：

```powershell
python main.py
```

运行关键轻量测试：

```powershell
D:\anaconda\python.exe -m pytest tests\test_webapp_llm_resilience.py tests\test_etf_analysis.py tests\test_sector_reports.py -q
```

检查前端脚本：

```powershell
node --check webapp\static\app.js
```

## 数据和缓存

默认数据、报告、记忆文件保存在用户目录下的 `.tradingagents`：

- 报告：`~\.tradingagents\logs`
- 数据缓存：`~\.tradingagents\cache`
- 记忆日志：`~\.tradingagents\memory\trading_memory.md`
- 自选股：`~\.tradingagents\watchlists`

板块和 ETF 数据会缓存到本地，避免每次重新搜索全部历史信息。A 股数据优先使用 AKShare，行业/概念板块会在 Eastmoney 和同花顺接口之间自动切换。

## 导出 GitHub Pages 静态报告站

生成或刷新 `docs/`：

```powershell
D:\anaconda\python.exe scripts\export_github_pages.py
```

导出的静态站会包含：

- 多页面前端：`index.html`、`sector.html`、`stock.html`、`etf.html`、`watchlist.html`
- 最新本地报告数据：`docs\data\site-data.json` 和 `docs\data\site-data.js`
- 前端脚本和样式：`docs\static`

推送到 GitHub 后，在仓库 Settings -> Pages 中选择 `main` 分支的 `/docs` 目录即可发布。

## 配置

常用环境变量：

```powershell
MOONSHOT_API_KEY=...
FRED_API_KEY=...
```

核心配置在 `tradingagents/default_config.py`。当前本地工作流默认面向中文报告输出，并使用 Kimi/Moonshot 作为大模型提供方。

## 注意

大模型输出具有不确定性，同一个日期和标的多次运行可能有差异。完整个股分析和自选股分析会消耗大模型 API 调用；调试前端或报告读取时优先使用已有报告。

费用提示：单独运行个股分析会保留反思分析师冷启动预处理；自选股补缺默认关闭这一步，只补目标日期，避免缺一只股票触发多日历史预处理造成 API 费用放大。
