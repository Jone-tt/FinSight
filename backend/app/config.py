from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FI_", env_file=".env", extra="ignore")
    database: str = "sqlite+aiosqlite:///finsight.sqlite"
    redis_url: str = ""
    market: Literal["demo", "live"] = "demo"
    base_url: str = ""
    api_key: SecretStr = SecretStr("")
    models: list[str] = []
    role_models: dict[str, str] = {}
    # 每百万输入、输出 token 单价，按供应商实际币种填写。
    prices: dict[str, tuple[float, float]] = {}
    mcp_url: str = ""
    insight_root: str = ""
    mcp_token: SecretStr = SecretStr("")
    mcp_tool: str = "search_research_reports"
    max_model_calls: int = Field(30, ge=1)
    max_tool_calls: int = Field(40, ge=1)
    max_tokens: int = Field(100000, ge=1)
    max_cost: float | None = Field(None, gt=0)
    timeout: float = Field(300, gt=0)
    retries: int = Field(1, ge=0, le=3)
    concurrency: int = Field(2, ge=1)
    rounds: int = Field(2, ge=2, le=4)
    horizon: int = Field(5, ge=1, le=60)
    # 非空则所有普通接口需提供相同的 Authorization
    access_token: SecretStr = SecretStr("")

    @property
    def demo(self):
        return not self.models

    @property
    def has_reports(self):
        return bool(self.mcp_url or self.insight_root)
