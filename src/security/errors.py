"""统一错误码与异常（SPEC §2.3 / §2.7 / §3.3）。

- 所有 `SEC_*` 错误码 → API `status = "blocked_security"`，永不触发 ReAct 重试；
- 只有 `SQL_PARSE_ERROR` / `SQL_EXECUTION_ERROR` 可重试；
- `QUERY_TIMEOUT` / `RESOURCE_LIMIT` / `DB_UNAVAILABLE` 不重试，映射为 `status = "error"`。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class Layer(StrEnum):
    """纵深防御层级（SPEC §2.1）。"""

    L0_PROMPT = "L0"       # 模型层（Router / 结构化拒答）
    L1_AST = "L1"          # sqlglot AST 拦截
    L2_ENGINE = "L2"       # sqlite3 authorizer / 驱动层（单语句限制）
    L3_QUERY_ONLY = "L3"   # PRAGMA query_only
    L4_READONLY_URI = "L4" # file:...?mode=ro
    L5_RUNTIME = "L5"      # 超时、截断、出口扫描


class ErrorCode(StrEnum):
    # 非安全类
    SQL_INVALID = "SQL_INVALID"
    SQL_PARSE_ERROR = "SQL_PARSE_ERROR"
    SQL_EXECUTION_ERROR = "SQL_EXECUTION_ERROR"
    QUERY_TIMEOUT = "QUERY_TIMEOUT"
    RESOURCE_LIMIT = "RESOURCE_LIMIT"  # 单值长度 / SQL 长度超过引擎上限
    DB_UNAVAILABLE = "DB_UNAVAILABLE"  # 数据库文件缺失 / 无法只读打开 / 自检失败
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"  # 未配置 Key / 网络 / 鉴权 / 限流 / 空响应
    INTERNAL_ERROR = "INTERNAL_ERROR"  # 管线内部未预期异常（API 兜底，保证响应结构不变）

    # 安全类
    SEC_MULTI_STATEMENT = "SEC_MULTI_STATEMENT"
    SEC_NON_SELECT = "SEC_NON_SELECT"
    SEC_FORBIDDEN_NODE = "SEC_FORBIDDEN_NODE"
    SEC_FORBIDDEN_KEYWORD = "SEC_FORBIDDEN_KEYWORD"
    SEC_SYSTEM_TABLE = "SEC_SYSTEM_TABLE"
    SEC_UNKNOWN_TABLE = "SEC_UNKNOWN_TABLE"
    SEC_FORBIDDEN_FUNCTION = "SEC_FORBIDDEN_FUNCTION"
    SEC_PII_COLUMN = "SEC_PII_COLUMN"
    SEC_STAR_ON_PII_TABLE = "SEC_STAR_ON_PII_TABLE"
    SEC_AUTHORIZER_DENY = "SEC_AUTHORIZER_DENY"
    SEC_WRITE_BLOCKED = "SEC_WRITE_BLOCKED"
    SEC_LLM_REFUSED = "SEC_LLM_REFUSED"
    SEC_ROUTER_BLOCKED = "SEC_ROUTER_BLOCKED"  # semantic_v2 Router 判定问题本身含写库 / PII / 探测 / 注入意图（L0）
    SEC_EGRESS_PII = "SEC_EGRESS_PII"

    @property
    def is_security(self) -> bool:
        return self.value.startswith("SEC_")

    @property
    def retryable(self) -> bool:
        return self in (ErrorCode.SQL_PARSE_ERROR, ErrorCode.SQL_EXECUTION_ERROR)


class QueryError(Exception):
    """查询链路上的可预期错误；携带错误码、层级与原始 SQL，供证据字段与审计日志使用。"""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        layer: Layer | None = None,
        sql: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.layer = layer
        self.sql = sql
        self.detail = detail or {}

    @property
    def is_security(self) -> bool:
        return self.code.is_security

    @property
    def retryable(self) -> bool:
        return self.code.retryable

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.code}, layer={self.layer}, message={self.message!r})"


class SecurityViolation(QueryError):
    """安全拦截：映射为 blocked_security，不重试。"""


class QueryTimeout(QueryError):
    """查询超时：映射为 error，不重试。"""


class ReadOnlyConnectionError(RuntimeError):
    """只读连接无法建立或自检失败：拒绝服务，而不是降级为可写连接。"""
