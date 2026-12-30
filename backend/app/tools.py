"""只读工具。模型只能在当前股票、当前角色的白名单内调用。"""

import asyncio
import json
import math
from datetime import date, timedelta
from statistics import mean
from time import monotonic

from redis.exceptions import RedisError

from .reports import search


def verify_direction(direction, price, day, horizon, bars, today):
    if direction not in {"UP", "DOWN"} or not price or price <= 0:
        return None
    later = {
        b["date"]: b["close"] for b in bars if day < b["date"] < today.isoformat() and b["close"] > 0
    }
    if len(later) < horizon:
        return None
    end = sorted(later)[horizon - 1]
    close = later[end]
    return {
        "endDate": end,
        "close": close,
        "referenceReturnPct": round((close / price - 1) * 100, 4),
        "matched": close > price if direction == "UP" else close < price,
    }


def indicators(bars):
    closes = [p["close"] for p in bars]
    if len(closes) < 20:
        raise ValueError("历史行情不足")
    return {
        "ma5": round(mean(closes[-5:]), 2),
        "ma20": round(mean(closes[-20:]), 2),
        "lastDate": bars[-1]["date"],
        "lastClose": closes[-1],
        "bars": bars[-30:],
    }


class Market:
    def __init__(self, cfg, http, redis=None):
        self.cfg, self.http, self.redis = cfg, http, redis
        self.mcp_http = None
        self.cache = {}
        self.locks = [asyncio.Lock() for _ in range(64)]

    async def fetch(self, name, code, query=""):
        if name == "reports":
            return await search(self.cfg, code, query, self.mcp_http)
        key = f"fi:market:{self.cfg.market}:{code}:{name}"
        async with self.locks[hash(key) % 64]:
            now = monotonic()
            if key in self.cache and self.cache[key][0] > now:
                return self.cache[key][1]
            if self.redis:
                try:
                    cached = await self.redis.get(key)
                    if cached:
                        return json.loads(cached)
                except (RedisError, ValueError):
                    pass
            async with asyncio.timeout(18):
                data = (
                    await self.live(name, code) if self.cfg.market == "live" else self.sample(name, code)
                )
            ttl = 15 if name == "quote" else 180
            if len(self.cache) >= 512:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = (now + ttl, data)
            if self.redis:
                try:
                    await self.redis.set(key, json.dumps(data), ex=ttl)
                except RedisError:
                    pass
            return data

    @staticmethod
    def sample(name, code):
        price = 100 + int(code[-2:]) / 10
        if name == "quote":
            return {"source": "demo", "stockCode": code, "price": price, "date": "2025-01-03"}
        if name == "fundamentals":
            return {"source": "demo", "pe": 18.5, "pb": 2.1}
        if name == "news":
            return {
                "source": "demo",
                "titles": ["演示公司发布季度经营情况说明", "行业竞争加剧，需求仍待观察"],
            }
        if name == "technical":
            bars = []
            day = date(2025, 1, 3)
            while len(bars) < 40:
                if day.weekday() < 5:
                    i = len(bars)
                    bars.append(
                        {
                            "date": day.isoformat(),
                            "close": round(
                                price - i * 0.13 + math.sin(i * 0.8) + 0.5 * math.sin(i * 1.8), 2
                            ),
                        }
                    )
                day -= timedelta(days=1)
            return {"source": "demo", **indicators(bars[::-1])}
        raise ValueError(name)

    async def daily(self, code):
        symbol = ("sh" if code[0] == "6" else "sz") + code
        res = await self.http.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": symbol + ",day,,,640,"},
        )
        res.raise_for_status()
        rows = res.json()["data"][symbol]["day"]
        return [
            {
                "date": r[0],
                "open": float(r[1]),
                "close": float(r[2]),
                "high": float(r[3]),
                "low": float(r[4]),
                "volume": float(r[5]),
            }
            for r in rows
        ]

    async def live(self, name, code):
        if name == "technical":
            return {"source": "腾讯日线", **indicators(await self.daily(code))}
        if name == "news":
            res = await self.http.get(
                "https://np-anotice-stock.eastmoney.com/api/security/ann",
                params={"stock_list": code, "page_index": 1, "page_size": 8, "ann_type": "A", "sr": -1},
            )
            res.raise_for_status()
            items = res.json()["data"]["list"]
            if not items:
                raise ValueError("无公告")
            return {
                "source": "东方财富公告（非市场情绪抽样）",
                "titles": [r["notice_date"][:10] + " " + r["title"][:150] for r in items],
            }
        symbol = ("sh" if code[0] == "6" else "sz") + code
        res = await self.http.get("https://qt.gtimg.cn/q=" + symbol)
        res.raise_for_status()
        row = res.content.decode("gb18030").split("~")
        if row[2] != code or float(row[3]) <= 0:
            raise ValueError("行情无效")
        day = date.fromisoformat(row[30][:8]).isoformat()
        if name == "fundamentals":
            return {"source": "腾讯估值", "date": day, "pe": row[39] or None, "pb": row[46] or None}
        if name != "quote":
            raise ValueError(name)
        return {
            "source": "腾讯行情",
            "stockCode": code,
            "stockName": row[1],
            "price": float(row[3]),
            "date": day,
        }
