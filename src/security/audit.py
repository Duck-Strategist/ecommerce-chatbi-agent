"""安全告警审计日志（SPEC §2.7）：每次拦截追加一行 JSON 到 logs/security_audit.jsonl。

Docker 中 `./logs` 以可写卷挂载到 `/app/logs`，容器重建不丢失。

- 落盘前对用户问题、被拦截 SQL 等文本做手机号脱敏：审计日志本身不能成为 PII 泄露点；
- 写日志失败（目录只读、磁盘满）只降级到标准 logging，绝不改变安全拦截结果。
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.security.errors import QueryError

AUDIT_FILENAME = "security_audit.jsonl"

_logger = logging.getLogger(__name__)

_CN_MOBILE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_US_PHONE = re.compile(r"\+1-\d{3}-\d{4}")


def mask_pii(value: Any) -> Any:
    """递归脱敏字符串中的手机号：`13812345678` → `138****5678`，`+1-555-0123` → `+1-***-****`。"""
    if isinstance(value, str):
        return _US_PHONE.sub("+1-***-****", _CN_MOBILE.sub(r"\1****\2", value))
    if isinstance(value, dict):
        return {k: mask_pii(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_pii(v) for v in value]
    return value


@dataclass
class SecurityEvent:
    layer: str
    code: str
    message: str
    offending_sql: str | None = None
    user_question: str | None = None
    request_id: str | None = None
    mode: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="milliseconds"))

    @classmethod
    def from_error(
        cls,
        err: QueryError,
        *,
        user_question: str | None = None,
        request_id: str | None = None,
        mode: str | None = None,
    ) -> SecurityEvent:
        return cls(
            layer=str(err.layer) if err.layer is not None else "unknown",
            code=str(err.code),
            message=err.message,
            offending_sql=err.sql,
            user_question=user_question,
            request_id=request_id,
            mode=mode,
            detail=err.detail,
        )

    def to_evidence(self) -> dict[str, Any]:
        """写入 API 响应 `trust_evidence.security_events[]` 的精简结构（同样脱敏）。"""
        return mask_pii({
            "layer": self.layer,
            "code": self.code,
            "message": self.message,
            "offending_sql": self.offending_sql,
        })


class SecurityAuditLog:
    """线程安全的追加写 JSONL 日志。"""

    def __init__(self, log_dir: Path | str | None = None) -> None:
        if log_dir is None:
            from src.settings import get_settings

            log_dir = get_settings().log_dir
        self.path = Path(log_dir) / AUDIT_FILENAME
        self._lock = threading.Lock()

    def record(self, event: SecurityEvent) -> SecurityEvent:
        line = json.dumps(mask_pii(asdict(event)), ensure_ascii=False, default=str)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError as exc:
            _logger.error("安全审计日志写入失败（%s），事件降级输出：%s", exc, line)
        return event

    def check_writable(self) -> bool:
        """审计日志能否落盘（目录可建、文件可追加）。供 /api/health 与容器健康检查使用：
        record() 写失败只会降级到 stderr，若不主动暴露，审计记录可能在服务「健康」时悄悄丢失。"""
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8"):
                    pass
            return True
        except OSError as exc:
            _logger.error("安全审计日志不可写（%s）：%s", exc, self.path)
            return False

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
