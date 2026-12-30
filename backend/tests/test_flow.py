import json
from datetime import date

import httpx
import pytest

from app.config import Settings
from app.tools import Market, verify_direction
from app.workflow import Research


async def run(mode="PIPELINE", query="综合研究", **kwargs):
    settings = Settings(**kwargs)
    events = []

    async def send(kind, **payload):
        events.append((kind, payload))

    async with httpx.AsyncClient(trust_env=False) as http:
        r = Research(settings, Market(settings, http), send)
        out = await r.analyze("600519", query, mode, [], ["上一轮证据不足"])
    return out, events


async def test_parallel_pipeline():
    result, events = await run()
    assert set(result["agentOutputs"]) == {
        "RESEARCHER",
        "TECHNICAL_ANALYST",
        "SENTIMENT_ANALYST",
        "PORTFOLIO_MANAGER",
    }
    assert result["memoryUsed"] == 1
    assert result["evidence"]["quote"]["source"] == "demo"
    assert result["quality"] == "MATCHED"
    assert len([p for k, p in events if p.get("toolCalls")]) >= 3
    assert {p["toolCalls"]["status"] for k, p in events if p.get("toolCalls")} == {"calling", "done"}
    assert any(p.get("content") for k, p in events if k == "agent-message")
    assert result["usage"]["modelCalls"] > 0


async def test_dynamic():
    result, _ = await run("AUTO", "从技术面分析近期走势")
    assert result["plan"] == ["TECHNICAL_ANALYST"]
    assert "fundamentals" not in result["evidence"]


async def test_debate():
    result, _ = await run("DEBATE")
    assert len(result["debateHistory"]) == 2
    assert set(result["debateHistory"][1]) == {"DEBATER_1", "DEBATER_2"}
    assert result["debateHistory"][1] != result["debateHistory"][0]
    assert "看空方" in result["agentOutputs"]["PORTFOLIO_MANAGER"]["fullOutput"]


@pytest.mark.parametrize("limit", ["max_model_calls", "max_tool_calls", "max_tokens"])
async def test_budget(limit):
    with pytest.raises(RuntimeError, match="预算"):
        await run(**{limit: 1})


def test_verification_only_uses_closed_days():
    bars = [
        {"date": "2025-01-03", "close": 89},
        {"date": "2025-01-06", "close": 95},
        {"date": "2025-01-07", "close": 105},
    ]
    assert verify_direction("UP", 100, "2025-01-03", 2, bars, date(2025, 1, 7)) is None
    assert verify_direction("UP", 100, "2025-01-03", 2, bars, date(2025, 1, 8)) == {
        "matched": True,
        "referenceReturnPct": 5,
        "endDate": "2025-01-07",
        "close": 105,
    }


async def test_real_protocol_and_fallback():
    seen = []

    async def provider(request):
        data = json.loads(request.content)
        seen.append(data)
        if data["model"] == "broken":
            return httpx.Response(503)
        if data.get("tools") and data["messages"][-1]["role"] != "tool":
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "one",
                        "type": "function",
                        "function": {"name": "quote", "arguments": "{}"},
                    }
                ]
            }
        else:
            delta = {
                "content": json.dumps(
                    {"report": "观察", "price": 0.1, "direction": "UP", "sources": ["quote"]}
                )
            }
        chunk = {
            "choices": [{"delta": delta}],
            "usage": {"total_tokens": 20, "prompt_tokens": 12, "completion_tokens": 8},
        }
        return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        cfg = Settings(models=["broken", "beta"], base_url="https://model.invalid/v1", retries=0)

        async def send(*args, **kwargs):
            pass

        r = Research(cfg, Market(cfg, http), send)
        out = await r.analyze("600519", "基本面", "AUTO", [], [])
    assert {"broken", "beta"} == {s["model"] for s in seen}
    assert any(s["messages"][-1]["role"] == "tool" for s in seen)
    assert out["quality"] == "CONFLICT"
    assert out["direction"] is None
    assert out["usage"]["tokens"] >= 40
