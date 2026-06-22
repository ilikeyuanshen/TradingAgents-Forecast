from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)


def create_reflection_analyst(llm):
    def reflection_analyst_node(state) -> dict:
        trade_date = state["trade_date"]
        instrument_context = get_instrument_context_from_state(state)
        audit_context = state.get("past_prediction_context", "")

        prompt = f"""You are the Reflection Analyst for this trading workflow.

Your job is to audit prior forecasts that targeted the current analysis date, compare them with the realized result supplied below, and produce an error report for the next research layer.

{instrument_context}

Analysis date: {trade_date}

Prior forecast audit context:
{audit_context}

Write a concise but useful error report with these sections:
- Forecast calibration: summarize prior forecasts for this date and whether realized price landed inside or outside the predicted range.
- Bias source: when a large miss is provided, inspect the prior analyst reports, bull/bear debate, risk discussion, trader plan, and final decision to identify where the reasoning diverged from the realized outcome.
- Lessons for today: actionable adjustments the bull/bear researchers and risk team should account for in the current run.
- Missing evidence: explicitly say when there is not enough prior forecast history or actual price data to score deviation.

Use only the supplied audit context for realized results. Do not fetch or infer later market data beyond what is provided here.{get_language_instruction()}"""

        response = llm.invoke(prompt)
        report = response.content

        return {
            "messages": [response],
            "reflection_report": report,
        }

    return reflection_analyst_node
