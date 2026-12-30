"""OpenAI 兼容流。仅在还没有输出文字时允许切换模型。"""

import asyncio
import json
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    report: str = Field(min_length=1, max_length=12000)
    price: float = Field(gt=0)
    direction: Literal["UP", "DOWN", "UNCERTAIN"]
    sources: list[str] = Field(min_length=1)


class BudgetError(RuntimeError):
    pass


class Calls:
    def __init__(self, cfg, http, send):
        self.cfg, self.http, self.send = cfg, http, send
        self.usage = {
            "modelCalls": 0,
            "toolCalls": 0,
            "tokens": 0,
            "cost": 0.0,
            "traces": [],
            "usageComplete": True,
        }

    def reserve(self, key, limit):
        # 同一 asyncio 事件循环内检查和预占之间无 await。
        if self.usage[key] >= limit:
            raise BudgetError(key + " 预算耗尽")
        self.usage[key] += 1

    def route(self, role):
        pool = self.cfg.models
        if not pool:
            return ["offline"]
        idx = 1 if role == "DEBATER_2" and len(pool) > 1 else 0
        primary = self.cfg.role_models.get(role, pool[idx])
        return list(dict.fromkeys([primary, *pool]))

    async def complete(self, role, messages, tools=(), structured=False):
        cfg = self.cfg
        for model in self.route(role):
            for retry in range(cfg.retries + 1):
                if (
                    cfg.max_cost is not None
                    and not cfg.demo
                    and (
                        model not in cfg.prices
                        or self.usage["cost"] is None
                        or self.usage["cost"] >= cfg.max_cost
                    )
                ):
                    raise BudgetError("费用预算耗尽或成本未知")
                self.reserve("modelCalls", cfg.max_model_calls)
                remaining = cfg.max_tokens - self.usage["tokens"]
                if remaining <= 0:
                    raise BudgetError("Token 预算耗尽")
                trace = {"role": role, "model": model, "retry": retry, "status": "failed"}
                self.usage["traces"].append(trace)
                start = monotonic()
                try:
                    if cfg.demo:
                        trace["status"] = "offline"
                        # 离线每个角色消耗一个模拟单位，仅用于演示共享预算。
                        self.usage["tokens"] += 1
                        self.usage["simulated"] = True
                        return "", []
                    result = await self._stream(
                        role, model, messages, tools, structured, trace, remaining
                    )
                    trace["status"] = "ok"
                    return result
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
                    self.usage.update(usageComplete=False, cost=None)
                    trace["error"] = type(e).__name__
                    if trace.get("started"):
                        raise RuntimeError("模型输出中断，未重放已发送内容") from e
                    if retry < cfg.retries:
                        await asyncio.sleep(0.25 * 2**retry)
                finally:
                    trace["ms"] = round((monotonic() - start) * 1000)
        raise RuntimeError("模型服务不可用")

    async def _stream(self, role, model, messages, tools, structured, trace, remaining):
        body = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": min(2048, remaining),
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": desc,
                        "parameters": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    },
                }
                for name, desc in tools.items()
            ]
        if structured:
            body["response_format"] = {"type": "json_object"}
        text = ""
        calls = {}
        usage = None
        done = False
        headers = {}
        if key := self.cfg.api_key.get_secret_value():
            headers["Authorization"] = "Bearer " + key
        async with self.http.stream(
            "POST", self.cfg.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers
        ) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    done = True
                    break
                chunk = json.loads(raw)
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta") or {}
                    if part := delta.get("content"):
                        text += part
                        if not structured:
                            trace["started"] = True
                            await self.send("agent-message", role=role, content=part)
                    for item in delta.get("tool_calls", []):
                        call = calls.setdefault(
                            item["index"],
                            {"type": "function", "id": "", "function": {"name": "", "arguments": ""}},
                        )
                        if item.get("id"):
                            call["id"] = item["id"]
                        for k in ("name", "arguments"):
                            call["function"][k] += item.get("function", {}).get(k) or ""
        if not done or not (text.strip() or calls):
            raise ValueError("流未完成")
        if usage and "total_tokens" in usage:
            trace["tokens"] = usage["total_tokens"]
            self.usage["tokens"] += trace["tokens"]
            if (
                model in self.cfg.prices
                and self.usage["cost"] is not None
                and {"prompt_tokens", "completion_tokens"} <= usage.keys()
            ):
                a, b = self.cfg.prices[model]
                self.usage["cost"] += (a * usage["prompt_tokens"] + b * usage["completion_tokens"]) / 1e6
            else:
                self.usage["cost"] = None
        else:
            self.usage.update(usageComplete=False, cost=None)
            # 没有用量时保守估算，绝不把估算当成供应商账单。
            self.usage["tokens"] += len(json.dumps([messages, text, calls], ensure_ascii=False).encode())
        if self.usage["tokens"] > self.cfg.max_tokens:
            raise BudgetError("Token 预算耗尽")
        if self.cfg.max_cost is not None and (
            self.usage["cost"] is None or self.usage["cost"] > self.cfg.max_cost
        ):
            raise BudgetError("费用预算超限或成本未知")
        return text, list(calls.values())
