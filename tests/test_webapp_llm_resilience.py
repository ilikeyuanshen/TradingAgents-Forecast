from webapp import server


def test_invoke_single_agent_retries_engine_overload(monkeypatch):
    class DummyLLM:
        def __init__(self):
            self.calls = 0

        def invoke(self, prompt):
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("Error code: 429 - engine_overloaded_error")
            return "ok after retry"

    llm = DummyLLM()
    monkeypatch.setattr(server, "_make_llm", lambda kind="quick": llm)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)

    assert server._invoke_single_agent("prompt", retries=3) == "ok after retry"
    assert llm.calls == 3


def test_local_watchlist_summary_preserves_completed_reports():
    summary = server._local_watchlist_summary(
        "测试组合",
        "2026-06-22",
        [
            {
                "ticker": "002050.SZ",
                "signal": "Buy",
                "report": {
                    "input": {"ticker": "002050.SZ"},
                    "decision": "**Rating**: Buy\n理由：趋势较强。",
                    "forecasts": [{"target_date": "2026-06-23", "low": 20, "high": 22}],
                },
            }
        ],
        [],
        RuntimeError("429 engine_overloaded_error"),
    )

    assert "本地规则生成降级汇总" in summary
    assert "002050.SZ" in summary
    assert "2026-06-23: 20 - 22" in summary


def test_watchlist_job_reuses_existing_reports_and_generates_missing(monkeypatch, tmp_path):
    monkeypatch.setitem(server.DEFAULT_CONFIG, "results_dir", str(tmp_path))
    monkeypatch.setattr(server, "_invoke_single_agent", lambda prompt, kind="quick", retries=3: "组合汇总")
    monkeypatch.setattr(server, "_load_watchlist_tickers", lambda name: ["AAA", "BBB"])

    existing = tmp_path / "AAA" / "TradingAgentsStrategy_logs"
    existing.mkdir(parents=True)
    (existing / "full_states_log_2026-06-22.json").write_text(
        """
        {
          "company_of_interest": "AAA",
          "trade_date": "2026-06-22",
          "final_trade_decision": "**Rating**: Hold\\n已有报告",
          "market_report": "已有市场报告"
        }
        """,
        encoding="utf-8",
    )

    generated = []

    def fake_run_stock_analysis(ticker, date, asset_type, analysts=None, config_overrides=None):
        generated.append((ticker, config_overrides))
        return (
            {
                "input": {"ticker": ticker, "date": date, "asset_type": asset_type},
                "reports": {"market": "补充市场报告", "reflection": ""},
                "decision": "**Rating**: Buy\n补充报告",
                "forecasts": [],
            },
            "Buy",
        )

    monkeypatch.setattr(server, "_run_stock_analysis", fake_run_stock_analysis)

    job_id = "job-watchlist-cache"
    server.JOBS[job_id] = {"id": job_id, "mode": "watchlist", "status": "queued"}
    server._run_watchlist_job(
        job_id,
        {
            "name": "缓存组合",
            "date": "2026-06-22",
            "asset_type": "stock",
            "tickers": ["AAA", "BBB"],
        },
    )

    job = server.JOBS[job_id]
    assert job["status"] == "complete"
    assert generated == [("BBB", {"reflection_preprocess_enabled": False})]
    assert [item["source"] for item in job["result"]["reports"]] == ["cached", "generated"]
