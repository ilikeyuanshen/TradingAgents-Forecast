"""Tests for Kimi/Moonshot provider defaults and thinking-mode quirks."""

import os

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

from tradingagents.llm_clients.factory import create_llm_client
from tradingagents.llm_clients.openai_client import KimiChatOpenAI


def _secret_value(value):
    return value.get_secret_value() if hasattr(value, "get_secret_value") else value


@pytest.mark.unit
def test_kimi_provider_uses_moonshot_cn_endpoint_and_key(monkeypatch):
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-kimi-test")
    llm = create_llm_client(provider="kimi", model="kimi-k2.7-code").get_llm()

    assert type(llm).__name__ == "KimiChatOpenAI"
    assert str(llm.openai_api_base) == "https://api.moonshot.cn/v1"
    assert _secret_value(llm.openai_api_key) == "sk-kimi-test"


@pytest.mark.unit
class TestKimiReasoningContent:
    def _client(self):
        os.environ.setdefault("MOONSHOT_API_KEY", "placeholder")
        return KimiChatOpenAI(
            model="kimi-k2.7-code",
            api_key="placeholder",
            base_url="https://api.moonshot.cn/v1",
        )

    def test_capture_on_receive(self):
        client = self._client()
        result = client._create_chat_result(
            {
                "model": "kimi-k2.7-code",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Plan: hold.",
                            "reasoning_content": "Checked trend and risk first.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        )

        ai = result.generations[0].message
        assert ai.additional_kwargs["reasoning_content"] == "Checked trend and risk first."

    def test_propagate_on_send(self):
        client = self._client()
        prior = AIMessage(
            content="Plan",
            additional_kwargs={"reasoning_content": "weighed macro risk"},
        )
        payload = client._get_request_payload([prior, HumanMessage(content="Refine.")])

        assistant_dicts = [m for m in payload["messages"] if m.get("role") == "assistant"]
        assert assistant_dicts[0]["reasoning_content"] == "weighed macro risk"


@pytest.mark.unit
class TestKimiStructuredOutputDispatch:
    class _Pick(BaseModel):
        action: str

    def test_k2_7_code_suppresses_tool_choice(self):
        bound = KimiChatOpenAI(
            model="kimi-k2.7-code",
            api_key="placeholder",
            base_url="https://api.moonshot.cn/v1",
        ).with_structured_output(self._Pick)

        first = bound.steps[0] if hasattr(bound, "steps") else bound
        kwargs = getattr(first, "kwargs", {})
        assert kwargs.get("tool_choice") is None or "tool_choice" not in kwargs
