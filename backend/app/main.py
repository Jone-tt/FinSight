import asyncio
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .config import Settings
from .service import Service
from .store import terminal, view

MODES = {1: "PIPELINE", 2: "DEBATE", 3: "AUTO"}
CODE = r"^[036][0-9]{5}$"
PREFIX = "/api/analysis"
UI = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class Form(BaseModel):
    stockCode: str = Field(pattern=CODE)
    query: str = Field(default="综合研究", min_length=1, max_length=1500)
    strategyId: Literal[1, 2, 3] | None = None
    targetRoles: list[
        Literal["RESEARCHER", "SENTIMENT_ANALYST", "TECHNICAL_ANALYST", "PORTFOLIO_MANAGER"]
    ] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def valid(self):
        if self.strategyId == 2 and self.targetRoles:
            raise ValueError("辩论模式不支持定向角色")
        return self


def ok(data):
    return {"code": 200, "message": "ok", "data": data}


def create_app(cfg):
    service = Service(cfg)

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            await service.start(stack)
            yield

    app = FastAPI(title="FinSight 研究 API", lifespan=lifespan)
    app.state.service = service

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        key = cfg.access_token.get_secret_value()
        if (
            key
            and request.url.path.startswith("/api/")
            and not request.url.path.startswith(PREFIX + "/stream/")
            and not secrets.compare_digest(
                key.encode(), request.headers.get("authorization", "").encode()
            )
        ):
            return JSONResponse({"message": "需要访问凭证"}, 401)
        return await call_next(request)

    @app.get("/api/runtime")
    async def runtime():
        return ok({"demo": cfg.demo, "market": cfg.market, "models": cfg.models, "mcp": cfg.has_reports})

    @app.get("/api/market/preview/{code}")
    async def preview(code: Annotated[str, PathParam(pattern=CODE)]):
        """选择股票时仅请求报价和日线，不创建会话、不调用模型。"""
        quote, technical = await asyncio.gather(
            service.market.fetch("quote", code),
            service.market.fetch("technical", code),
            return_exceptions=True,
        )
        return ok(
            {
                "quote": quote if isinstance(quote, dict) else None,
                "bars": technical["bars"] if isinstance(technical, dict) else [],
            }
        )

    @app.post(PREFIX + "/initiate")
    async def initiate(form: Form):
        mode = MODES[form.strategyId or 1]
        sid, token = await service.initiate(form.stockCode, form.query, mode, form.targetRoles)
        return ok(
            {
                "meetingId": sid,
                "ticket": token,
                "analysisMode": mode,
                "debaterLabels": {"DEBATER_1": "看多方", "DEBATER_2": "看空方"}
                if mode == "DEBATE"
                else {},
            }
        )

    async def connect(sid, token, cursor):
        await service.open(sid, token, cursor)
        return StreamingResponse(
            service.stream(sid, cursor or 0),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get(PREFIX + "/stream/{sid}")
    async def stream(sid: str, ticket: str):
        return await connect(sid, ticket, None)

    @app.get(PREFIX + "/stream/{sid}/resume")
    async def reconnect(sid: str, ticket: str, after: Annotated[int, Query(ge=0)] = 0):
        return await connect(sid, ticket, after)

    @app.post(PREFIX + "/session/{sid}/resume")
    async def resume(sid: str, after: Annotated[int, Query(ge=0)] = 0):
        return ok(await service.resume(sid, after))

    @app.post(PREFIX + "/session/{sid}/cancel")
    async def cancel(sid: str):
        return ok(await service.cancel(sid))

    @app.get(PREFIX + "/session/{sid}")
    async def get(sid: str):
        return ok(view(await service.store.get(sid)))

    @app.get(PREFIX + "/session/{sid}/evidence")
    async def evidence(sid: str):
        return ok(((await service.store.get(sid)).outputs or {}).get("evidence", {}))

    @app.get(PREFIX + "/history")
    async def history(
        stockCode: str | None = None,
        pageNum: int = Query(1, ge=1),
        pageSize: int = Query(10, ge=1, le=100),
    ):
        rows = await service.store.history(stockCode, limit=pageSize, offset=(pageNum - 1) * pageSize)
        return ok({"list": [view(row) for row in rows], "pageNum": pageNum})

    @app.get(PREFIX + "/report/{sid}/markdown")
    async def report(sid: str):
        row = await service.store.get(sid)
        roles = (row.outputs or {}).get("agentOutputs", {})
        return ok("\n\n".join(f"## {k}\n\n{v['fullOutput']}" for k, v in roles.items()))

    @app.delete(PREFIX + "/history/{code}")
    async def remove(code: str):
        rows = await service.store.history(code)
        if any(r.status not in terminal for r in rows):
            raise HTTPException(409, "请先结束该股的分析")
        for row in rows:
            await service.saver.adelete_thread(row.id)
        await service.store.remove([r.id for r in rows])
        return ok(len(rows))

    @app.post(PREFIX + "/verification/session/{sid}/retry")
    async def verify(sid: str):
        return ok(await service.verify(await service.store.get(sid)))

    @app.get(PREFIX + "/verification/review/{code}")
    async def review(code: str):
        items = [
            {"id": r.id, **r.verification} for r in await service.store.history(code) if r.verification
        ]
        return ok(items)

    if (UI / "index.html").is_file():
        app.mount("/", StaticFiles(directory=UI, html=True), name="workspace")
    return app


app = create_app(Settings())
