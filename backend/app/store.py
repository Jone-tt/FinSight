"""事务边界：会话终态和最后一个 SSE 事件一起提交。Redis 仅加速回放。"""

import json
import secrets
import time
from datetime import UTC, datetime

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import (
    JSON,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import create_async_engine

meta = MetaData()
sessions = Table(
    "fi_session",
    meta,
    Column("id", String, primary_key=True),
    Column("stock", String, index=True),
    Column("status", String, index=True),
    Column("created", Float),
    Column("request", JSON),
    Column("outputs", JSON),
    Column("seq", Integer),
    Column("verification", JSON),
)
tickets = Table(
    "fi_ticket",
    meta,
    Column("token", String, primary_key=True),
    Column("sid", String),
    Column("cursor", Integer),
    Column("expires", Float),
)
events = Table(
    "fi_event",
    meta,
    Column("sid", String, primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("kind", String),
    Column("payload", JSON),
)
terminal = {"COMPLETED": "session-complete", "FAILED": "session-error", "CANCELLED": "session-cancelled"}


def view(row):
    return {
        "id": row.id,
        "sessionId": row.id,
        "stockCode": row.stock,
        "userQuery": row.request["query"],
        "analysisMode": row.request["mode"],
        "targetRoles": row.request["targets"],
        "createdAt": datetime.fromtimestamp(row.created, UTC).isoformat(),
        "status": row.status,
        "sessionStatus": row.status,
        "outputs": row.outputs,
        "verification": row.verification,
    }


class Store:
    def __init__(self, db, redis):
        self.db = create_async_engine(db)
        self.redis = redis

    async def setup(self):
        async with self.db.begin() as tx:
            await tx.run_sync(meta.create_all)

    async def get(self, sid):
        async with self.db.connect() as tx:
            row = (await tx.execute(select(sessions).where(sessions.c.id == sid))).first()
        if not row:
            raise HTTPException(404, "会话不存在")
        return row

    async def history(self, code=None, status=None, limit=None, offset=0):
        stmt = select(sessions).order_by(sessions.c.created.desc())
        if code:
            stmt = stmt.where(sessions.c.stock == code)
        if status:
            stmt = stmt.where(sessions.c.status == status)
        async with self.db.connect() as tx:
            return (await tx.execute(stmt.limit(limit).offset(offset))).all()

    async def issue(self, tx, sid, after):
        token = secrets.token_urlsafe(32)
        await tx.execute(
            insert(tickets).values(token=token, sid=sid, cursor=after, expires=time.time() + 30)
        )
        return token

    async def create(self, request):
        sid = secrets.token_hex(16)
        async with self.db.begin() as tx:
            await tx.execute(
                insert(sessions).values(
                    id=sid,
                    stock=request["code"],
                    status="CREATED",
                    created=time.time(),
                    request=request,
                    seq=0,
                )
            )
            return sid, await self.issue(tx, sid, -1)

    async def consume(self, sid, token, after):
        async with self.db.begin() as tx:
            claim = await tx.execute(
                delete(tickets).where(
                    tickets.c.sid == sid,
                    tickets.c.token == token,
                    tickets.c.cursor == (-1 if after is None else after),
                    tickets.c.expires > time.time(),
                )
            )
            if claim.rowcount != 1:
                raise HTTPException(401, "凭证过期、已使用或游标错误")
            if after is None:
                result = await tx.execute(
                    update(sessions)
                    .where(sessions.c.id == sid, sessions.c.status == "CREATED")
                    .values(status="RUNNING")
                )
                if result.rowcount != 1:
                    raise HTTPException(409, "任务状态已变化")

    async def publish(self, sid, kind, payload, *, status=None, outputs=None, verification=None):
        values = {"seq": sessions.c.seq + 1}
        if outputs is not None:
            values["outputs"] = outputs
        if status:
            values.update(status=status, verification=verification)
        allowed = ["RUNNING", "CREATED"] if status in ("FAILED", "CANCELLED") else ["RUNNING"]
        async with self.db.begin() as tx:
            seq = (
                await tx.execute(
                    update(sessions)
                    .where(sessions.c.id == sid, sessions.c.status.in_(allowed))
                    .values(**values)
                    .returning(sessions.c.seq)
                )
            ).scalar()
            if seq is None:
                return False
            data = {**payload, "sequence": seq}
            await tx.execute(insert(events).values(sid=sid, seq=seq, kind=kind, payload=data))
        if self.redis:
            try:
                key = "fi:events:" + sid
                await self.redis.xadd(
                    key, {"event": kind, "data": json.dumps(data)}, id=f"{seq}-0", maxlen=2048
                )
                await self.redis.expire(key, 3600)
            except RedisError:
                pass
        return True

    async def replay(self, sid, after):
        if self.redis:
            try:
                rows = await self.redis.xrange("fi:events:" + sid, min=f"{after + 1}-0", count=100)
                if rows and all(k == f"{after + i}-0" for i, (k, _) in enumerate(rows, 1)):
                    return [(v["event"], json.loads(v["data"])) for _, v in rows]
            except RedisError:
                pass
        async with self.db.connect() as tx:
            return (
                await tx.execute(
                    select(events.c.kind, events.c.payload)
                    .where(events.c.sid == sid, events.c.seq > after)
                    .order_by(events.c.seq)
                    .limit(100)
                )
            ).all()

    async def remove(self, ids):
        async with self.db.begin() as tx:
            for table in (events, tickets):
                await tx.execute(delete(table).where(table.c.sid.in_(ids)))
            await tx.execute(delete(sessions).where(sessions.c.id.in_(ids)))
        if self.redis and ids:
            try:
                await self.redis.delete(*["fi:events:" + sid for sid in ids])
            except RedisError:
                pass  # 事件副本有 TTL，SQL 中已不能签发会话凭证。
