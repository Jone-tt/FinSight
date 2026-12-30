"""禁止单元测试继承开发环境的付费模型、外部数据库和 MCP 配置。"""

import os

import pytest


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch, tmp_path):
    for name in os.environ.copy():
        if name.startswith("FI_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
