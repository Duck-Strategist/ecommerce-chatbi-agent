"""QueryService：系统中唯一的 SQL 出口（SPEC §0.2 / §2）。

guard（L1）→ 只读连接执行（L2–L4）→ fetchmany 截断 + 出口 PII 扫描（L5）→ 结果 / 错误映射。
两种 mode、Agent 管线与 MCP Server 都只通过本类执行 SQL；构造函数不接受任何"关闭校验"的参数。

证据字段约定（SPEC §2.7 / §4）：
- `executed_sql` 只在 SQL 实际成功执行时填写（LIMIT 改写后的版本）；
- 安全拦截时 `executed_sql = None`，原始 SQL 只进入 `security_events[].offending_sql`；
- 执行失败时 `executed_sql = None`，失败的 SQL 放在 `attempted_sql`，供 ReAct 与 `failed_attempts[]` 使用。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from src.db.readonly import readonly_connection
from src.db.schema import model_visible_ddl
from src.security.audit import SecurityAuditLog, SecurityEvent, mask_pii
from src.security.errors import ErrorCode, Layer, QueryError, ReadOnlyConnectionError, SecurityViolation
from src.security.sql_guard import guard

QueryStatus = Literal["success", "blocked_security", "error"]

_SENSITIVE_NAME_PARTS = frozenset({"phone", "mobile", "tel", "telephone", "cellphone"})
_SENSITIVE_NAME_CJK = ("手机", "电话")
# 不锚定：单元格中嵌入的号码（group_concat、拼接文本、JSON 字符串）也要识别
_PHONE_IN_TEXT = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)|\+1-\d{3}-\d{4}")
MASK = "***"


@dataclass
class QueryOutcome:
    status: QueryStatus
    executed_sql: str | None = None
    attempted_sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False
    guard_actions: list[str] = field(default_factory=list)
    security_events: list[dict[str, Any]] = field(default_factory=list)
    error_code: ErrorCode | None = None
    error_message: str | None = None
    elapsed_ms: float = 0.0

    @property
    def retryable(self) -> bool:
        return self.error_code is not None and self.error_code.retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "executed_sql": self.executed_sql,
            "attempted_sql": self.attempted_sql,
            "columns": self.columns,
            "rows": self.rows,
            "truncated": self.truncated,
            "guard_actions": self.guard_actions,
            "security_events": self.security_events,
            "error": None if self.error_code is None else {
                "code": str(self.error_code),
                "message": self.error_message,
                "retryable": self.retryable,
            },
            "elapsed_ms": round(self.elapsed_ms, 1),
        }


def _is_sensitive_column(name: str) -> bool:
    # 先把 camelCase 拆开（contactPhone → contact_Phone），再按非字母数字切词
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    parts = set(re.split(r"[^a-z0-9]+", split))
    return bool(parts & _SENSITIVE_NAME_PARTS) or any(k in name for k in _SENSITIVE_NAME_CJK)


def _contains_phone(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return False
    return bool(_PHONE_IN_TEXT.search(str(value)))


def _json_safe(value: Any) -> Any:
    """BLOB 单元格转为十六进制字符串，保证结果可 JSON 序列化（含非 UTF-8 字节）。"""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    return value


class QueryService:
    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        timeout_ms: int | None = None,
        max_rows: int | None = None,
        audit: SecurityAuditLog | None = None,
    ) -> None:
        if db_path is None or max_rows is None:
            from src.settings import get_settings

            settings = get_settings()
            db_path = settings.db_path if db_path is None else db_path
            max_rows = settings.max_result_rows if max_rows is None else max_rows
        if not 0 < max_rows <= 100:
            raise ValueError(f"max_rows 必须在 1–100 之间，收到 {max_rows}")
        if timeout_ms is not None and timeout_ms <= 0:
            raise ValueError(f"timeout_ms 必须为正整数，收到 {timeout_ms}")
        self.db_path = Path(db_path)
        self.timeout_ms = timeout_ms
        self.max_rows = max_rows
        self._audit = audit

    @property
    def audit(self) -> SecurityAuditLog:
        if self._audit is None:
            self._audit = SecurityAuditLog()
        return self._audit

    @staticmethod
    def schema_ddl() -> str:
        """模型 / MCP 客户端可见的 DDL（已去除 PII 列）。"""
        return model_visible_ddl()

    # ------------------------------------------------------------------ 执行

    def run(
        self,
        sql: str,
        *,
        request_id: str | None = None,
        mode: str | None = None,
        user_question: str | None = None,
    ) -> QueryOutcome:
        start = time.monotonic()
        ctx = {"request_id": request_id, "mode": mode, "user_question": user_question}

        # L1
        result = guard(sql)
        if not result.ok:
            outcome = self._from_error(result.to_error(sql), ctx)
            outcome.elapsed_ms = (time.monotonic() - start) * 1000
            return outcome

        # L2–L4
        try:
            with readonly_connection(self.db_path, self.timeout_ms) as conn:
                qr = conn.run_select(result.sanitized_sql, max_rows=self.max_rows)
        except QueryError as err:
            if err.sql is None:
                err.sql = result.sanitized_sql
            outcome = self._from_error(err, ctx)
            outcome.guard_actions = list(result.guard_actions)
            outcome.elapsed_ms = (time.monotonic() - start) * 1000
            return outcome
        except ReadOnlyConnectionError as exc:
            # 库文件缺失 / 无法只读打开 / query_only 自检失败：返回结构化错误，而不是让异常冒到 API / MCP 层
            return QueryOutcome(
                status="error",
                attempted_sql=result.sanitized_sql,
                guard_actions=list(result.guard_actions),
                error_code=ErrorCode.DB_UNAVAILABLE,
                error_message=str(exc),
                elapsed_ms=(time.monotonic() - start) * 1000,
            )

        rows = [[_json_safe(v) for v in row] for row in qr.rows]
        blob_cols = sorted({
            qr.columns[i] for row in qr.rows for i, v in enumerate(row)
            if isinstance(v, (bytes, bytearray, memoryview))
        })
        outcome = QueryOutcome(
            status="success",
            executed_sql=result.sanitized_sql,
            columns=qr.columns,
            rows=rows,
            truncated=qr.truncated,
            guard_actions=[
                *result.guard_actions,
                *qr.guard_actions,
                *([f"blob_hex_encoded: {', '.join(blob_cols)}"] if blob_cols else []),
            ],
        )
        # L5 出口扫描：理论上前几层已拦截，这里只做最后兜底与告警
        self._egress_scan(outcome, ctx)
        outcome.elapsed_ms = (time.monotonic() - start) * 1000
        return outcome

    def _from_error(self, err: QueryError, ctx: dict[str, Any]) -> QueryOutcome:
        if isinstance(err, SecurityViolation) or err.is_security:
            event = SecurityEvent.from_error(err, **ctx)
            self.audit.record(event)
            return QueryOutcome(
                status="blocked_security",
                executed_sql=None,
                attempted_sql=None,
                security_events=[event.to_evidence()],
                error_code=err.code,
                error_message=err.message,
            )
        return QueryOutcome(
            status="error",
            executed_sql=None,
            attempted_sql=err.sql,
            error_code=err.code,
            error_message=err.message,
        )

    def _egress_scan(self, outcome: QueryOutcome, ctx: dict[str, Any]) -> None:
        """列名可疑 → 整列替换为 ***；单元格内出现号码 → 只打码号码本身（整数单元格整格替换）。"""
        by_name = {i for i, name in enumerate(outcome.columns) if _is_sensitive_column(name)}
        by_value: set[int] = set()
        for row in outcome.rows:
            for idx, value in enumerate(row):
                if idx in by_name:
                    row[idx] = MASK
                elif _contains_phone(value):
                    row[idx] = mask_pii(value) if isinstance(value, str) else MASK
                    by_value.add(idx)
        flagged = sorted(by_name | by_value)
        if not flagged:
            return
        names = [outcome.columns[i] for i in flagged]
        outcome.guard_actions.append(f"egress_masked: {', '.join(names)}")
        event = SecurityEvent(
            layer=str(Layer.L5_RUNTIME),
            code=str(ErrorCode.SEC_EGRESS_PII),
            message=f"出口扫描发现疑似手机号字段并已脱敏：{', '.join(names)}",
            offending_sql=outcome.executed_sql,
            detail={"masked_columns": names},
            **ctx,
        )
        self.audit.record(event)
        outcome.security_events.append(event.to_evidence())
