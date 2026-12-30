import json
from datetime import date, timedelta

import httpx
import pytest
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis
from mcp.server.fastmcp import FastMCP

from app.config import Settings
from app.models import BudgetError, Calls
from app.store import Store
from app.tools import Market
from app.workflow import Research


async def quiet(*args, **kwargs):
    pass


async def test_mcp_roundtrip():
    server = FastMCP("research", stateless_http=True, json_response=True)
    seen = []

    @server.tool()
    def search_research_reports(stock_code: str, query: str, top_k: int) -> str:
        seen.append((stock_code, query, top_k))
        return "年报第 42 页"

    app = server.streamable_http_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http,
    ):
        cfg = Settings(mcp_url="http://127.0.0.1:9123/mcp")
        market = Market(cfg, http)
        market.mcp_http = http
        out = await Research(cfg, market, quiet).analyze("600519", "检索研报", "AUTO", [], [])
        assert "42" in out["evidence"]["reports"]["text"]
        assert seen == [("600519", "检索研报", 5)]


async def test_redis_replay_and_degradation():
    server = FakeServer()
    redis = FakeRedis(server=server, decode_responses=True)
    store = Store("sqlite+aiosqlite:///:memory:", redis)
    await store.setup()
    try:
        sid, token = await store.create({"code": "600519"})
        await store.consume(sid, token, None)
        await store.publish(sid, "agent-message", {"content": "first"})
        await store.publish(sid, "session-complete", {}, status="COMPLETED")
        assert await redis.xlen("fi:events:" + sid) == 2
        assert (await store.replay(sid, 1))[0][0] == "session-complete"
        await redis.xdel("fi:events:" + sid, "1-0")
        assert len(await store.replay(sid, 0)) == 2
        server.connected = False
        assert len(await store.replay(sid, 0)) == 2
        market = Market(Settings(), None, redis)
        assert (await market.fetch("quote", "600519"))["price"] > 0
    finally:
        await store.db.dispose()
        await redis.aclose()


async def test_no_retry_after_first_delta():
    used = []

    async def handler(request):
        used.append(request)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"abc"}}]}\n\n')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        calls = Calls(Settings(models=["a", "b"], base_url="http://localhost"), http, quiet)
        with pytest.raises(RuntimeError, match="中断"):
            await calls.complete("RESEARCHER", [])
    assert len(used) == 1
    assert calls.usage["cost"] is None


async def test_cost_limit_and_role_routing():
    used = []

    async def handler(request):
        used.append(json.loads(request.content)["model"])
        result = {
            "choices": [{"delta": {"content": "ok"}}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
        }
        return httpx.Response(200, text="data: " + json.dumps(result) + "\n\ndata: [DONE]\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        cfg = Settings(
            models=["a", "b"],
            base_url="http://localhost",
            prices={"a": (1, 2), "b": (1, 2)},
            max_cost=0.00001,
        )
        calls = Calls(cfg, http, quiet)
        with pytest.raises(BudgetError, match="费用"):
            await calls.complete("DEBATER_2", [])
            await calls.complete("DEBATER_1", [])
        assert used == ["b"]
        assert calls.usage["cost"] == pytest.approx(0.000011)


async def test_live_graph_verification_end_to_end(tmp_path, monkeypatch):
    from app.main import create_app

    cfg = Settings(
        models=["a", "b"],
        base_url="http://localhost",
        market="live",
        horizon=2,
        database="sqlite+aiosqlite:///" + (tmp_path / "verify.sqlite").as_posix(),
    )
    app = create_app(cfg)
    seen = []

    async def provider(request):
        body = json.loads(request.content)
        seen.append(body)
        if body.get("response_format"):
            text = json.dumps(
                {"report": "测试报告", "price": 101.9, "direction": "UP", "sources": ["quote"]}
            )
        else:
            text = "研究记录"
        chunk = {"choices": [{"delta": {"content": text}}], "usage": {"total_tokens": 10}}
        return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n")

    async def fake_live(self, name, code):
        return self.sample(name, code)

    async def bars(code):
        return [
            {"date": (date.today() - timedelta(days=i)).isoformat(), "close": 120}
            for i in range(12, 0, -1)
        ]

    monkeypatch.setattr(Market, "live", fake_live)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http,
    ):
        svc = app.state.service
        svc.market.http = http
        svc.market.daily = bars
        sid, ticket = await svc.initiate("600519", "综合分析", "DEBATE", [])
        await svc.open(sid, ticket, None)
        await svc.tasks[sid]
        row = await svc.store.get(sid)
        assert {"quote", "news", "fundamentals", "technical"} <= row.outputs["evidence"].keys()
        assert row.verification["status"] == "PENDING"
        assert (await svc.verify(row))["status"] == "PENDING"
        row.verification["start"] = (date.today() - timedelta(days=10)).isoformat()
        result = await svc.verify(row)
        assert result["status"] == "VERIFIED" and result["matched"]
        assert (await svc.store.get(sid)).verification == result
        assert {b["model"] for b in seen} == {"a", "b"}
        assert any("研究记录" in str(b["messages"]) for b in seen if b["model"] == "b")


def test_insight_uses_public_reports_only():
    from app.reports import insight_args, normalize_insight

    assert insight_args("600519", "年报") == {
        "query": "600519 年报",
        "top_k": 5,
        "corpus_scope": "public_report",
    }
    hit = {
        "chunk_id": 3,
        "doc_id": "issuer",
        "doc_title": "年报",
        "page_no": 7,
        "corpus_scope": "public_report",
        "content_raw": "原文",
    }
    data = normalize_insight(
        {"results": [hit, {**hit, "corpus_scope": "internal", "content_raw": "私有"}]}
    )
    assert len(data["results"]) == 1 and data["results"][0]["page_no"] == 7
    assert "私有" not in str(data)
    with pytest.raises(ValueError):
        normalize_insight({"results": []})
