import unittest
from unittest.mock import patch

import pytest

from cli.utils import is_valid_ticker_input, normalize_ticker_symbol
from tradingagents.agents.utils.agent_utils import build_instrument_context


@pytest.mark.unit
class TickerSymbolHandlingTests(unittest.TestCase):
    def test_normalize_ticker_symbol_preserves_exchange_suffix(self):
        self.assertEqual(normalize_ticker_symbol(" cnc.to "), "CNC.TO")

    def test_normalize_a_share_code_adds_exchange_suffix(self):
        self.assertEqual(normalize_ticker_symbol("002050"), "002050.SZ")
        self.assertEqual(normalize_ticker_symbol("600519.SH"), "600519.SS")

    def test_normalize_a_share_name_uses_akshare_resolution(self):
        with patch(
            "tradingagents.dataflows.akshare.resolve_a_share_identity",
            return_value={"symbol": "002050.SZ", "name": "三花智控"},
        ):
            self.assertEqual(normalize_ticker_symbol("三花智控"), "002050.SZ")

    def test_ticker_input_accepts_chinese_stock_name(self):
        self.assertTrue(is_valid_ticker_input("三花智控"))

    def test_build_instrument_context_mentions_exact_symbol(self):
        context = build_instrument_context("7203.T")
        self.assertIn("7203.T", context)
        self.assertIn("exchange suffix", context)

    def test_single_get_ticker_no_shadow(self):
        # Regression: cli/main.py had a duplicate get_ticker with an empty
        # questionary prompt (rendered as a bare "?") that shadowed the
        # descriptive one in cli/utils. Keep a single canonical definition.
        import cli.main
        import cli.utils
        self.assertIs(cli.main.get_ticker, cli.utils.get_ticker)


if __name__ == "__main__":
    unittest.main()
