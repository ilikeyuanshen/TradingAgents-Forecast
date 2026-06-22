"""Portfolio Manager: synthesises the risk-analyst debate into the final decision.

Uses LangChain's ``with_structured_output`` so the LLM produces a typed
``PortfolioDecision`` directly, in a single call.  The result is rendered
back to markdown for storage in ``final_trade_decision`` so memory log,
CLI display, and saved reports continue to consume the same shape they do
today.  When a provider does not expose structured output, the agent falls
back gracefully to free-text generation.
"""

from __future__ import annotations

import re

from tradingagents.agents.schemas import PortfolioDecision, render_pm_decision
from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)
from tradingagents.agents.utils.structured import (
    bind_structured,
    invoke_structured_or_freetext,
)

FORECAST_REPAIR_ATTEMPTS = 4


def _parse_float(value: str) -> float | None:
    cleaned = re.sub(r"[^0-9.+-]", "", value.replace(",", ""))
    if cleaned in {"", "+", "-", ".", "+.", "-."}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _has_missing_price_forecast_bounds(decision_text: str) -> bool:
    """Whether the PM output lacks concrete numeric Low/High forecast values."""
    in_table = False
    data_rows = 0
    for raw_line in decision_text.splitlines():
        line = raw_line.strip()
        if line.lower().startswith("**price forecasts**"):
            in_table = True
            continue
        if not in_table:
            continue
        if not line:
            continue
        if not line.startswith("|"):
            if data_rows:
                break
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not cells:
            continue
        first = cells[0].lower()
        is_separator = set(first.replace("-", "").replace(":", "")) <= {" "}
        if first == "target date" or is_separator:
            continue
        if len(cells) < 5:
            return True
        data_rows += 1
        if _parse_float(cells[1]) is None or _parse_float(cells[2]) is None:
            return True
    return data_rows < 5


def create_portfolio_manager(llm):
    structured_llm = bind_structured(llm, PortfolioDecision, "Portfolio Manager")

    def portfolio_manager_node(state) -> dict:
        instrument_context = get_instrument_context_from_state(state)

        trade_date = state.get("trade_date", "the analysis date")
        history = state["risk_debate_state"]["history"]
        risk_debate_state = state["risk_debate_state"]
        research_plan = state["investment_plan"]
        trader_plan = state["trader_investment_plan"]
        market_report = state.get("market_report", "")

        past_context = state.get("past_context", "")
        lessons_line = (
            f"- Lessons from prior decisions and outcomes:\n{past_context}\n"
            if past_context
            else ""
        )

        prompt = f"""As the Portfolio Manager, synthesize the risk analysts' debate and deliver the final trading decision.

{instrument_context}

---

**Rating Scale** (use exactly one):
- **Buy**: Strong conviction to enter or add to position
- **Overweight**: Favorable outlook, gradually increase exposure
- **Hold**: Maintain current position, no action needed
- **Underweight**: Reduce exposure, take partial profits
- **Sell**: Exit position or avoid entry

**Context:**
- Analysis date: **{trade_date}**
- Research Manager's investment plan: **{research_plan}**
- Trader's transaction proposal: **{trader_plan}**
{lessons_line}
**Market Analyst Report (source for exact recent price levels):**
{market_report}

**Risk Analysts Debate History:**
{history}

---

Be decisive and ground every conclusion in specific evidence from the analysts.

Also provide daily price-range forecasts for at least the next five trading days after {trade_date} when enough evidence exists. If the exact exchange calendar is uncertain, use the next five calendar dates and note the uncertainty in the rationale. For each target date, provide:
- target date in YYYY-MM-DD format
- expected low and high price range as concrete numeric price levels in the instrument's quote currency
- confidence as low, medium, or high
- concise rationale tied to the current analysis

The Low and High values are required. Never leave them blank, never output null/N/A, and never replace them with prose. Use your own Portfolio Manager judgment to create concrete price levels from the Market Analyst's price evidence, ATR/Bollinger/indicator context, trader plan, and risk debate. If uncertainty is high, provide a wider numeric range and set confidence to low.

If the provider falls back to plain text rather than structured output, include these forecasts in a Markdown table headed **Price Forecasts** with columns: Target Date, Low, High, Confidence, Rationale. The Low and High columns must contain numbers on every row.

These forecasts will be audited by a future Reflection Analyst against realized prices, so avoid vague ranges and do not omit confidence.{get_language_instruction()}"""

        final_trade_decision = invoke_structured_or_freetext(
            structured_llm,
            llm,
            prompt,
            render_pm_decision,
            "Portfolio Manager",
        )

        for attempt in range(FORECAST_REPAIR_ATTEMPTS):
            if not _has_missing_price_forecast_bounds(final_trade_decision):
                break
            repair_prompt = f"""{prompt}

---

Your previous Portfolio Manager output is invalid because the **Price Forecasts** table is missing concrete numeric Low/High values or has fewer than five forecast rows.

Previous output:
{final_trade_decision}

Revise the full final trading decision as the Portfolio Manager. Keep the same role and evidence standard, but make the **Price Forecasts** table valid:
- include at least five future rows
- every Low and High cell must be a concrete number
- High must be greater than or equal to Low
- do not use blanks, null, N/A, or prose in Low/High
- do not copy the invalid blank table
- if evidence is uncertain, still provide your best numeric interval and lower the confidence
- do not explain this correction; return only the revised final decision{get_language_instruction()}"""
            final_trade_decision = invoke_structured_or_freetext(
                structured_llm,
                llm,
                repair_prompt,
                render_pm_decision,
                f"Portfolio Manager forecast revision {attempt + 1}",
            )

        if _has_missing_price_forecast_bounds(final_trade_decision):
            raise ValueError(
                "Portfolio Manager did not provide concrete numeric Low/High "
                "price forecasts after revision attempts; refusing to save an "
                "invalid final decision."
            )

        new_risk_debate_state = {
            "judge_decision": final_trade_decision,
            "history": risk_debate_state["history"],
            "aggressive_history": risk_debate_state["aggressive_history"],
            "conservative_history": risk_debate_state["conservative_history"],
            "neutral_history": risk_debate_state["neutral_history"],
            "latest_speaker": "Judge",
            "current_aggressive_response": risk_debate_state["current_aggressive_response"],
            "current_conservative_response": risk_debate_state["current_conservative_response"],
            "current_neutral_response": risk_debate_state["current_neutral_response"],
            "count": risk_debate_state["count"],
        }

        return {
            "risk_debate_state": new_risk_debate_state,
            "final_trade_decision": final_trade_decision,
        }

    return portfolio_manager_node
