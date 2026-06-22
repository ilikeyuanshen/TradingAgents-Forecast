from datetime import datetime

from .alpha_vantage_common import _make_api_request


def _historical_snapshot_warning(provider: str, curr_date: str | None) -> str | None:
    """Return a look-ahead warning when a current snapshot would taint a backtest."""
    if not curr_date:
        return None
    try:
        analysis_date = datetime.strptime(curr_date, "%Y-%m-%d").date()
    except ValueError:
        return None
    today = datetime.now().date()
    if analysis_date >= today:
        return None
    return (
        "LOOKAHEAD_BLOCKED: "
        f"{provider} company overview data is a current snapshot as of {today}, "
        f"so it was not used for historical analysis date {curr_date}. "
        "Use date-filtered balance sheet, cash flow, and income statement data "
        "for point-in-time fundamental analysis."
    )


def _filter_reports_by_date(result, curr_date: str):
    """Filter annualReports/quarterlyReports to exclude entries after curr_date.

    Prevents look-ahead bias by removing fiscal periods that end after
    the simulation's current date.
    """
    if not curr_date or not isinstance(result, dict):
        return result
    for key in ("annualReports", "quarterlyReports"):
        if key in result:
            result[key] = [
                r for r in result[key]
                if r.get("fiscalDateEnding", "") <= curr_date
            ]
    return result


def get_fundamentals(ticker: str, curr_date: str = None) -> str:
    """
    Retrieve comprehensive fundamental data for a given ticker symbol using Alpha Vantage.

    Args:
        ticker (str): Ticker symbol of the company
        curr_date (str): Current date you are trading at, yyyy-mm-dd

    Returns:
        str: Company overview data including financial ratios and key metrics
    """
    if warning := _historical_snapshot_warning("Alpha Vantage", curr_date):
        return warning

    params = {
        "symbol": ticker,
    }

    return _make_api_request("OVERVIEW", params)


def get_balance_sheet(ticker: str, freq: str = "quarterly", curr_date: str = None):
    """Retrieve balance sheet data for a given ticker symbol using Alpha Vantage."""
    result = _make_api_request("BALANCE_SHEET", {"symbol": ticker})
    return _filter_reports_by_date(result, curr_date)


def get_cashflow(ticker: str, freq: str = "quarterly", curr_date: str = None):
    """Retrieve cash flow statement data for a given ticker symbol using Alpha Vantage."""
    result = _make_api_request("CASH_FLOW", {"symbol": ticker})
    return _filter_reports_by_date(result, curr_date)


def get_income_statement(ticker: str, freq: str = "quarterly", curr_date: str = None):
    """Retrieve income statement data for a given ticker symbol using Alpha Vantage."""
    result = _make_api_request("INCOME_STATEMENT", {"symbol": ticker})
    return _filter_reports_by_date(result, curr_date)

