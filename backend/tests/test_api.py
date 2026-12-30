import asyncio
from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app
from app.tools import Market

BASE = "/api/analysis"
BODY = {"stockCode": "600519", "query": "综合分析", "strategyId": 2}


async def test_stock_preview_independent_of_analysis(tmp_path, monkeypatch):
    async with server(tmp_path) as (c, app):
        url = "/api/market/preview/600519"
        preview = (await c.get(url)).json()["data"]
        assert preview["quote"]["stockCode"] == "600519"
        assert len(preview["bars"]) == 30
        assert (await c.get("/api/market/preview/abc")).status_code == 422

        async def delayed_bars(name, code):
            if name == "technical":
                raise TimeoutError
            return Market.sample(name, code)

        monkeypatch.setattr(app.state.service.market, "fetch", delayed_bars)
        partial = (await c.get(url)).json()["data"]
        assert partial["quote"]["price"] > 0 and partial["bars"] == []
        assert (await c.get(BASE + "/history")).json()["data"]["list"] == []


@asynccontextmanager
async def server(tmp_path, **settings):
    app = create_app(
        Settings(database="sqlite+aiosqlite:///" + (tmp_path / "test.sqlite").as_posix(), **settings)
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as c,
    ):
        yield c, app


async def start(c, body=BODY):
    resp = await c.post(BASE + "/initiate", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    return data["meetingId"], data["ticket"]


async def test_vue_stream_and_memory(tmp_path):
    async with server(tmp_path) as (c, _app):
        sid, ticket = await start(c)
        url = BASE + "/stream/" + sid + "?ticket=" + ticket
        assert (await c.get(url + "bogus")).status_code == 401
        res = await c.get(url)
        assert res.status_code == 200
        assert "event: session-complete" in res.text
        ids = [int(line[4:]) for line in res.text.splitlines() if line.startswith("id: ")]
        assert ids == list(range(1, len(ids) + 1))
        assert (await c.get(url)).status_code == 401
        row = (await c.get(BASE + "/history")).json()["data"]["list"][0]
        assert row["sessionStatus"] == "COMPLETED"
        assert row["analysisMode"] == "DEBATE"
        assert row["outputs"]["memoryUsed"] == 0
        assert (await c.get(BASE + "/session/" + sid + "/evidence")).json()["data"]["quote"][
            "source"
        ] == "demo"
        assert "离线演示" in (await c.get(BASE + "/report/" + sid + "/markdown")).text
        assert (await c.post(BASE + "/session/" + sid + "/resume")).json()["data"][
            "status"
        ] == "COMPLETED"
    async with server(tmp_path) as (c, _app):
        sid, ticket = await start(c)
        await c.get(BASE + "/stream/" + sid + "?ticket=" + ticket)
        assert (await c.get(BASE + "/session/" + sid)).json()["data"]["outputs"]["memoryUsed"] == 1
        assert (await c.delete(BASE + "/history/600519")).json()["data"] == 2


async def test_cancel_resume_and_recovery(tmp_path, monkeypatch):
    reached = asyncio.Event()
    freeze = asyncio.Event()
    orig = Market.fetch

    async def slow(self, name, *args):
        if name == "technical":
            reached.set()
            await freeze.wait()
        return await orig(self, name, *args)

    monkeypatch.setattr(Market, "fetch", slow)
    async with server(tmp_path) as (c, app):
        sid, ticket = await start(c)
        await app.state.service.open(sid, ticket, None)
        await asyncio.wait_for(reached.wait(), 5)
        resume = BASE + "/session/" + sid + "/resume"
        token = (await c.post(resume + "?after=1")).json()["data"]["ticket"]
        url = BASE + "/stream/" + sid + "/resume?ticket=" + token
        assert (await c.get(url + "&after=0")).status_code == 401
        cancelled = await c.post(BASE + "/session/" + sid + "/cancel")
        assert cancelled.json()["data"]["status"] == "CANCELLED"
        replay = (await c.get(url + "&after=1")).text
        assert "event: session-cancelled" in replay
        assert "id: 1\n" not in replay and "id: 2\n" in replay
        assert (await c.get(url + "&after=1")).status_code == 401
        reached.clear()
        sid, ticket = await start(c)
        await app.state.service.open(sid, ticket, None)
        await asyncio.wait_for(reached.wait(), 5)
        async with asyncio.timeout(6):
            while True:
                events = await app.state.service.store.replay(sid, 0)
                if (
                    len(
                        [
                            p
                            for kind, p in events
                            if kind == "agent-status" and p["status"] == "COMPLETED"
                        ]
                    )
                    == 2
                ):
                    break
                await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
    freeze.set()
    async with server(tmp_path) as (c, app):
        async with asyncio.timeout(10):
            while (row := (await c.get(BASE + "/session/" + sid)).json()["data"])["status"] == "RUNNING":
                await asyncio.sleep(0.05)
        assert row["status"] == "COMPLETED", row
        assert len(row["outputs"]["debateHistory"]) == 2
        assert set(row["outputs"]["evidence"]) == {"quote", "fundamentals", "technical", "news"}
        assert row["outputs"]["usage"]["modelCalls"] >= 8
        events = await app.state.service.store.replay(sid, 0)
        assert len([p for k, p in events if p.get("toolCalls", {}).get("name") == "quote"]) == 2


async def test_auth_validation_and_targeted_role(tmp_path):
    async with server(tmp_path, access_token="a") as (c, _app):
        assert (await c.get(BASE + "/history")).status_code == 401
        c.headers["Authorization"] = "a"
        for body in [
            dict(BODY, stockCode="abc"),
            dict(BODY, targetRoles=["HACK"]),
            dict(BODY, targetRoles=["RESEARCHER"]),
        ]:
            assert (await c.post(BASE + "/initiate", json=body)).status_code == 422
        sid, ticket = await start(c, dict(BODY, strategyId=1, targetRoles=["TECHNICAL_ANALYST"]))
        c.headers.clear()
        await c.get(BASE + "/stream/" + sid + "?ticket=" + ticket)
        c.headers["Authorization"] = "a"
        out = (await c.get(BASE + "/session/" + sid)).json()["data"]["outputs"]
        assert list(out["agentOutputs"]) == ["TECHNICAL_ANALYST"]
        sid, ticket = await start(c)
        await c.post(BASE + "/session/" + sid + "/cancel")
        assert (await c.get(BASE + "/stream/" + sid + "?ticket=" + ticket)).status_code >= 400


async def test_single_origin_ui(tmp_path, monkeypatch):
    assets = tmp_path / "web"
    assets.mkdir()
    (assets / "index.html").write_text("<title>FinSight</title>")
    monkeypatch.setattr("app.main.UI", assets)
    async with server(tmp_path, access_token="test") as (c, _):
        assert "FinSight" in (await c.get("/")).text
        assert (await c.get("/api/runtime")).status_code == 401


async def test_failed_role_preserves_provenance(tmp_path, monkeypatch):
    orig = Market.fetch

    async def broken(self, name, *args):
        if name == "news":
            raise ValueError("no source")
        return await orig(self, name, *args)

    monkeypatch.setattr(Market, "fetch", broken)
    async with server(tmp_path) as (c, _):
        sid, ticket = await start(c)
        stream = await c.get(BASE + "/stream/" + sid + "?ticket=" + ticket)
        assert "agent-role-error" in stream.text
        row = (await c.get(BASE + "/session/" + sid)).json()["data"]
        assert row["outputs"]["quality"] == "PARTIAL" and row["outputs"]["direction"] is None
        assert row["outputs"]["missingTools"] == ["news"]
        sid, ticket = await start(c)
        await c.get(BASE + "/stream/" + sid + "?ticket=" + ticket)
        assert (await c.get(BASE + "/session/" + sid)).json()["data"]["outputs"]["memoryUsed"] == 0
