"""两种显式接入方式。只允许检索，不把 MCP Server 的其他工具暴露给模型。"""

import asyncio
import json
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


def insight_args(code, query):
    # InsightAgent 的 SearchDocsInput 没有股票字段，须将股票代码放进 query。
    return {"query": f"{code} {query}", "corpus_scope": "public_report", "top_k": 5}


def normalize_insight(payload):
    results = []
    for row in payload["results"][:5]:
        if row.get("corpus_scope") != "public_report":
            continue
        results.append(
            {k: row[k] for k in ("doc_id", "doc_title", "page_no", "chunk_id")}
            | {"text": row["content_raw"][:1000]}
        )
    if not results:
        raise ValueError("没有可用的公开报告")
    return {
        "source": "InsightAgent",
        "tool": "search_docs",
        "results": results,
        "rerankUsed": payload.get("rerank_used"),
    }


@asynccontextmanager
async def insight_session(root):
    root = Path(root).resolve()
    python = root / (".venv/Scripts/python.exe" if sys.platform == "win32" else ".venv/bin/python")
    if not python.is_file() or not (root / "packages/mcp_servers/doc_knowledge.py").is_file():
        raise ValueError("未找到 InsightAgent 文档服务及虚拟环境")
    params = StdioServerParameters(
        command=str(python),
        cwd=str(root),
        args=["-B", "-X", "utf8", "-m", "packages.mcp_servers.doc_knowledge"],
    )
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as client:
        await client.initialize()
        yield client


async def invoke(client, name, args):
    if not any(t.name == name for t in (await client.list_tools()).tools):
        raise ValueError("未发现配置的研报工具")
    reply = await client.call_tool(name, args)
    if reply.isError:
        raise ValueError("研报检索失败")
    return reply


async def search(cfg, code, query, http=None):
    async with asyncio.timeout(35):
        if cfg.insight_root:
            async with insight_session(cfg.insight_root) as client:
                reply = await invoke(client, "search_docs", insight_args(code, query))
                return normalize_insight(reply.structuredContent or json.loads(reply.content[0].text))
        if not cfg.mcp_url:
            raise ValueError("未配置研报服务")
        headers = {}
        if key := cfg.mcp_token.get_secret_value():
            headers["Authorization"] = "Bearer " + key

        async with AsyncExitStack() as stack:
            if http is None:
                http = await stack.enter_async_context(httpx.AsyncClient(headers=headers))
            rd, wr, _ = await stack.enter_async_context(
                streamable_http_client(cfg.mcp_url, http_client=http)
            )
            client = await stack.enter_async_context(ClientSession(rd, wr))
            await client.initialize()
            reply = await invoke(client, cfg.mcp_tool, {"stock_code": code, "query": query, "top_k": 5})
            text = "\n".join(c.text for c in reply.content if c.type == "text")
            if not text:
                raise ValueError("研报结果为空")
            return {"source": "MCP", "tool": cfg.mcp_tool, "text": text[:6000]}
