"""运行期配置（环境变量 / .env），所有相对路径都以项目根目录为基准，而不是当前工作目录。

所有环境变量统一带 `CHATBI_` 前缀（如 `CHATBI_DB_PATH`），避免与宿主机上 `LOG_DIR` 之类的通用变量冲突。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]

Mode = Literal["baseline_v1", "semantic_v2"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHATBI_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_path: Path = Field(default=PROJECT_ROOT / "data" / "ecommerce.db")
    query_timeout_ms: int = Field(default=5_000, gt=0, le=60_000)
    max_result_rows: int = Field(default=100, gt=0, le=100)  # CLAUDE.md §4：结果最多 100 行
    log_dir: Path = Field(default=PROJECT_ROOT / "logs")
    default_mode: Mode = "semantic_v2"

    # LLM（SPEC §3.5 / D1）：OpenAI 兼容接口；Key 只从环境变量 / .env 读取
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: SecretStr | None = None
    llm_model: str = "deepseek-flash"
    llm_timeout_s: float = Field(default=60.0, gt=0, le=300)
    llm_max_tokens: int = Field(default=2_048, gt=0, le=8_192)
    llm_thinking: bool = False  # 默认关闭思考模式：SQL 生成 / 总结不需要长推理
    models_config_path: Path = Field(default=PROJECT_ROOT / "config" / "models.yaml")

    @field_validator("db_path", "log_dir", "models_config_path")
    @classmethod
    def _resolve_against_root(cls, value: Path) -> Path:
        return value if value.is_absolute() else (PROJECT_ROOT / value).resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
