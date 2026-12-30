"""单进程启动，兼容 Windows 下 psycopg 的事件循环要求。"""

import asyncio

import uvicorn

from .main import app

if __name__ == "__main__":
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8787, access_log=False))
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
