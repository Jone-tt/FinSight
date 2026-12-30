"""构建前端后在 backend 运行 uv run --frozen --with playwright python tests/browser.py。"""

import asyncio
import os
import socket
import sys
import tempfile
import time
from contextlib import chdir
from pathlib import Path
from threading import Thread

import uvicorn
from playwright.sync_api import expect, sync_playwright

root = Path(__file__).resolve().parents[2]


def exercise(url):
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        failures, jobs = [], []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("request", lambda req: jobs.append(req) if req.url.endswith("/initiate") else None)
        page.goto(url)
        expect(page.get_by_text("离线演示", exact=True)).to_be_visible()
        expect(page.locator(".quote polyline")).to_be_visible()
        cards = page.locator(".topics button")
        expect(cards).to_have_count(6)
        if "--screenshots" in sys.argv:
            page.screenshot(path=root / "assets/workspace.png", full_page=True)
        for width in (1440, 960, 390, 320):
            page.set_viewport_size({"width": width, "height": 860})
            assert page.evaluate("document.body.scrollWidth <= innerWidth")
        graph = page.locator(".quote svg").bounding_box()
        unit = page.locator(".price small").bounding_box()
        assert unit["x"] + unit["width"] < graph["x"]
        page.set_viewport_size({"width": 1440, "height": 900})
        text = page.get_by_label("研究问题")
        cards.first.click()
        expect(text).to_be_focused()
        before = text.input_value()
        page.get_by_text("换一组", exact=False).click()
        cards.first.click()
        assert before != text.input_value() and not jobs
        page.get_by_label("研究策略").select_option("2")
        cards.last.click()
        page.get_by_text("开始分析", exact=False).click()
        expect(page.locator(".round")).to_have_count(2, timeout=15000)
        expect(page.locator(".lead")).to_contain_text("参考价")
        page.reload()
        expect(page.locator(".round")).to_have_count(2)
        if "--screenshots" in sys.argv:
            page.screenshot(path=root / "assets/debate.png", full_page=True)
        page.get_by_text("工具证据", exact=False).click()
        expect(page.locator("details[open]")).to_contain_text("报价")
        page.get_by_text("新研究", exact=False).click()
        page.get_by_label("研究策略").select_option("1")
        text.fill("@技术分析师 近期走势如何？")
        text.press("Control+Enter")
        expect(page.locator("article .meta")).to_contain_text("已完成")
        expect(page.locator(".note")).to_have_count(1)
        assert jobs[-1].post_data_json["targetRoles"] == ["TECHNICAL_ANALYST"]
        page.get_by_label("沪深股票代码").fill("000001")
        page.get_by_text("切换", exact=False).click()
        expect(cards).to_have_count(6)
        expect(page.locator(".list button")).to_have_count(0)
        cards.first.click()
        page.get_by_text("开始分析", exact=False).click()
        expect(page.locator("article .meta")).to_contain_text("正在收集")
        page.reload()
        expect(page.locator("article .meta")).to_contain_text("正在收集")
        page.get_by_text("停止分析").click()
        expect(page.locator("article .meta")).to_contain_text("已取消")
        assert len(jobs) == 3 and not failures, failures
        browser.close()


def run():
    assert (root / "frontend/dist/index.html").exists(), "请先构建前端"
    for name in list(os.environ):
        if name.startswith("FI_"):
            del os.environ[name]
    sys.path.insert(0, str(root / "backend"))
    with tempfile.TemporaryDirectory() as work, chdir(work), socket.socket() as sock:
        from app.main import app
        from app.tools import Market

        fetch = Market.fetch

        async def delay_second_stock(self, name, code, *args, **kwargs):
            if code == "000001" and name == "fundamentals":
                await asyncio.sleep(15)
            return await fetch(self, name, code, *args, **kwargs)

        Market.fetch = delay_second_stock
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                if not worker.is_alive():
                    raise RuntimeError("演示服务启动失败")
                time.sleep(0.1)
            else:
                raise TimeoutError("等待演示服务超时")
            exercise(f"http://127.0.0.1:{sock.getsockname()[1]}")
        finally:
            server.should_exit = True
            worker.join(10)
            Market.fetch = fetch
            assert not worker.is_alive()


if __name__ == "__main__":
    run()
    print("FinSight browser checks passed")
