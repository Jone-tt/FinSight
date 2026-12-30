import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import HTTPException
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from redis.asyncio import Redis
from sqlalchemy import delete, select, update

from .models import BudgetError
from .store import Store, sessions, terminal, tickets, view
from .tools import Market, verify_direction
from .workflow import PM, Research

log = logging.getLogger(__name__)


class Service:
    """单进程执行器，SQL 是任务与事件的权威记录。关闭时保留 RUNNING 以供下次启动恢复。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.tasks = {}
        self.slots = asyncio.Semaphore(cfg.concurrency)

    async def start(self, stack: AsyncExitStack):
        cfg = self.cfg
        redis = None
        if cfg.redis_url:
            redis = Redis.from_url(
                cfg.redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2
            )
            stack.push_async_callback(redis.aclose)
        self.store = Store(cfg.database, redis)
        stack.push_async_callback(self.store.db.dispose)
        await self.store.setup()
        url = self.store.db.url
        if url.get_backend_name() == "sqlite":
            self.saver = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(url.database))
        else:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            uri = url.set(drivername="postgresql").render_as_string(hide_password=False)
            self.saver = await stack.enter_async_context(AsyncPostgresSaver.from_conn_string(uri))
        await self.saver.setup()
        http = await stack.enter_async_context(httpx.AsyncClient(timeout=45))
        self.market = Market(cfg, http, redis)
        for row in await self.store.history(status="RUNNING"):
            self.spawn(row.id)
        self.maintenance = asyncio.create_task(self.maintain())
        stack.push_async_callback(self.stop)

    async def stop(self):
        tasks = [self.maintenance, *self.tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def maintain(self):
        next_check = 0
        while True:
            try:
                async with self.store.db.begin() as tx:
                    await tx.execute(delete(tickets).where(tickets.c.expires < time.time()))
                    await tx.execute(
                        update(sessions)
                        .where(sessions.c.status == "CREATED", sessions.c.created < time.time() - 60)
                        .values(status="FAILED", outputs={"errorMessage": "未及时连接，任务过期"})
                    )
                if time.time() > next_check and self.cfg.market == "live":
                    next_check = time.time() + 3600
                    async with self.store.db.connect() as tx:
                        pending = (
                            await tx.execute(
                                select(sessions).where(
                                    sessions.c.status == "COMPLETED",
                                    sessions.c.verification["status"].as_string() == "PENDING",
                                )
                            )
                        ).all()
                    for row in pending:
                        try:
                            await self.verify(row)
                        except (
                            httpx.HTTPError,
                            ValueError,
                            TypeError,
                            KeyError,
                            IndexError,
                            TimeoutError,
                        ):
                            log.warning("历史验证暂不可用 %s", row.id)
            except Exception:
                log.exception("维护任务异常")
            await asyncio.sleep(15)

    async def verify(self, row):
        v = row.verification
        if not v or v["status"] != "PENDING":
            return v
        today = datetime.now(timezone(timedelta(hours=8))).date()
        bars = await self.market.daily(row.stock)
        if not bars or min(b["date"] for b in bars) > v["start"]:
            return v
        result = verify_direction(v["direction"], v["price"], v["start"], v["horizon"], bars, today)
        if not result:
            return v
        v = {**v, **result, "status": "VERIFIED"}
        async with self.store.db.begin() as tx:
            await tx.execute(update(sessions).where(sessions.c.id == row.id).values(verification=v))
        return v

    async def initiate(self, code, query, mode, targets):
        memory = []
        for row in await self.store.history(code, "COMPLETED", limit=20):
            if (
                row.outputs.get("quality") == "MATCHED"
                and row.request["market"] == self.cfg.market
                and row.request["demo"] == self.cfg.demo
            ):
                memory.append(row.outputs["agentOutputs"][PM]["fullOutput"][:500])
                if len(memory) == 3:
                    break
        return await self.store.create(
            {
                "code": code,
                "query": query,
                "mode": mode,
                "targets": targets,
                "memory": memory,
                "demo": self.cfg.demo,
                "market": self.cfg.market,
            }
        )

    async def open(self, sid, ticket, after):
        await self.store.consume(sid, ticket, after)
        if after is None:
            self.spawn(sid)

    def spawn(self, sid):
        task = asyncio.create_task(self.execute(sid))
        self.tasks[sid] = task
        task.add_done_callback(lambda _: self.tasks.pop(sid, None))

    async def execute(self, sid):
        # LangGraph 并行步骤可能仅部分分支完成。分支事件与证据、用量同事务保存。
        event_lock = asyncio.Lock()

        async def emit(kind, **payload):
            async with event_lock:
                progress = None
                if kind != "agent-message" or payload.get("toolCalls") or payload.get("contentOverride"):
                    progress = {
                        **research.snapshot(),
                        "agentOutputs": dict(research.partial),
                        "market": self.cfg.market,
                        "demo": self.cfg.demo,
                    }
                if not await self.store.publish(sid, kind, payload, outputs=progress):
                    raise asyncio.CancelledError()

        research = Research(self.cfg, self.market, emit)
        try:
            async with self.slots:
                row = await self.store.get(sid)
                if row.status != "RUNNING":
                    return
                args = dict(row.request)
                if args.pop("market") != self.cfg.market or args.pop("demo") != self.cfg.demo:
                    raise RuntimeError("运行配置改变，请重新发起分析")
                state = await research.analyze(
                    **args, session=sid, checkpointer=self.saver, progress=row.outputs
                )
                out = {
                    key: value
                    for key, value in state.items()
                    if key not in {"query", "memory", "decision"}
                }
                out.update(demo=self.cfg.demo, market=self.cfg.market)
                verification = None
                if (
                    self.cfg.market == "live"
                    and not self.cfg.demo
                    and state.get("direction") in ("UP", "DOWN")
                ):
                    q = state["evidence"]["quote"]
                    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                    verification = {
                        "status": "PENDING",
                        "start": max(q["date"], today),
                        "price": q["price"],
                        "direction": state["direction"],
                        "horizon": self.cfg.horizon,
                    }
                await self.store.publish(
                    sid,
                    "session-complete",
                    {},
                    status="COMPLETED",
                    outputs=out,
                    verification=verification,
                )
        except Exception as exc:  # noqa: BLE001 -- worker 边界，任何未处理的执行错误都要收敛到终态
            message = (
                str(exc)
                if isinstance(exc, BudgetError)
                else "执行超时"
                if isinstance(exc, TimeoutError)
                else "分析失败，请检查行情、模型配置或角色输出"
            )
            log.warning("分析任务 %s 失败 %s", sid, type(exc).__name__)
            await self.store.publish(
                sid,
                "session-error",
                {"content": message},
                status="FAILED",
                outputs={
                    "errorMessage": message,
                    **research.snapshot(),
                    "agentOutputs": research.partial,
                    "market": self.cfg.market,
                    "demo": self.cfg.demo,
                },
            )

    async def cancel(self, sid):
        await self.store.get(sid)
        if await self.store.publish(sid, "session-cancelled", {}, status="CANCELLED") and (
            task := self.tasks.get(sid)
        ):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return view(await self.store.get(sid))

    async def resume(self, sid, after):
        row = await self.store.get(sid)
        if after > row.seq:
            raise HTTPException(400, "事件游标超出范围")
        result = view(row)
        if row.status == "RUNNING":
            async with self.store.db.begin() as tx:
                result["ticket"] = await self.store.issue(tx, sid, after)
        return result

    async def stream(self, sid, after):
        beat = time.monotonic()
        while True:
            batch = await self.store.replay(sid, after)
            for kind, payload in batch:
                after = payload["sequence"]
                yield f"id: {after}\nevent: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if kind in terminal.values():
                    return
            if not batch:
                if time.monotonic() - beat > 10:
                    yield ": heartbeat\n\n"
                    beat = time.monotonic()
                await asyncio.sleep(0.1)
