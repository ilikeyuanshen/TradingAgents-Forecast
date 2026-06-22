"""Fundamental data should not leak current snapshots into historical runs."""

from unittest import mock

import pytest

from tradingagents.agents.utils import fundamental_data_tools as tools
from tradingagents.dataflows import alpha_vantage_fundamentals as av_fundamentals
from tradingagents.dataflows import y_finance


@pytest.mark.unit
def test_yfinance_overview_blocks_historical_snapshot(monkeypatch):
    ticker_mock = mock.Mock()
    monkeypatch.setattr(y_finance.yf, "Ticker", ticker_mock)

    out = y_finance.get_fundamentals("NVDA", "2024-05-10")

    assert "LOOKAHEAD_BLOCKED" in out
    assert "historical analysis date 2024-05-10" in out
    ticker_mock.assert_not_called()


@pytest.mark.unit
def test_alpha_vantage_overview_blocks_historical_snapshot(monkeypatch):
    request_mock = mock.Mock(return_value={"Symbol": "NVDA"})
    monkeypatch.setattr(av_fundamentals, "_make_api_request", request_mock)

    out = av_fundamentals.get_fundamentals("NVDA", "2024-05-10")

    assert "LOOKAHEAD_BLOCKED" in out
    assert "historical analysis date 2024-05-10" in out
    request_mock.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "tool_obj",
    [tools.get_balance_sheet, tools.get_cashflow, tools.get_income_statement],
)
def test_statement_tools_require_curr_date(tool_obj):
    schema = tool_obj.args_schema.model_json_schema()
    assert "curr_date" in schema["required"]
