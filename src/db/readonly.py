"""只读查询连接工厂（SPEC §2.2，纵深防御 L2–L5）。

建立顺序固定：
  1. `file:<abs>?mode=ro` URI 只读打开（L4，文件不存在时不会被创建）；
  2. `PRAGMA query_only = ON` 并回读自检，失败即拒绝服务（L3）；
  3. 设置 authorizer：按 SQLite 实际解析出的动作与列逐一回调，只放行
     SELECT / READ / FUNCTION / RECURSIVE，拒绝系统表、非业务表与 PII 列（L2）；
  4. 资源上限（单值长度、SQL 文本长度）与 progress handler 超时（L5）。

authorizer 在 `SELECT *` 被引擎展开之后对每一列触发 SQLITE_READ，因此即使 AST 层
被未知写法绕过，读取 `orders.customer_phone` 仍会在这里被拒绝。

`GuardedConnection` 只暴露 `run_select()` 一个执行入口；继承自 sqlite3.Connection 的
execute / cursor / backup 等会绕过超时与错误翻译的方法一律禁用。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

from src.db.schema import BUSINESS_TABLES, PII_COLUMNS
from src.security.errors import (
    ErrorCode,
    Layer,
    QueryError,
    QueryTimeout,
    ReadOnlyConnectionError,
    SecurityViolation,
)

PROGRESS_HANDLER_OPS = 1_000   # 每执行这么多条 VM 指令检查一次截止时间
MAX_VALUE_BYTES = 100_000      # 单个字符串/BLOB 值上限：阻断 randomblob/printf 等一步分配巨量内存
MAX_SQL_BYTES = 100_000        # 单条 SQL 文本上限

_ALLOWED_TABLES = frozenset(BUSINESS_TABLES)
_PII = frozenset((t.lower(), c.lower()) for t, c in PII_COLUMNS)
_DENIED_FUNCTIONS = frozenset({
    "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer",
    "randomblob", "zeroblob",  # 无业务用途，只会被用来制造大对象
})
_DENIED_FUNCTION_PREFIXES = ("sqlite_",)

_SQLITE_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", 33)
# 主错误码（扩展错误码取低 8 位）
_SQLITE_READONLY = getattr(sqlite3, "SQLITE_READONLY", 8)
_SQLITE_INTERRUPT = getattr(sqlite3, "SQLITE_INTERRUPT", 9)
_SQLITE_TOOBIG = getattr(sqlite3, "SQLITE_TOOBIG", 18)
_SQLITE_AUTH = getattr(sqlite3, "SQLITE_AUTH", 23)

_ACTION_NAMES: dict[int, str] = {
    code: name
    for name in (
        "CREATE_INDEX", "CREATE_TABLE", "CREATE_TEMP_INDEX", "CREATE_TEMP_TABLE",
        "CREATE_TEMP_TRIGGER", "CREATE_TEMP_VIEW", "CREATE_TRIGGER", "CREATE_VIEW",
        "DELETE", "DROP_INDEX", "DROP_TABLE", "DROP_TEMP_INDEX", "DROP_TEMP_TABLE",
        "DROP_TEMP_TRIGGER", "DROP_TEMP_VIEW", "DROP_TRIGGER", "DROP_VIEW", "INSERT",
        "PRAGMA", "READ", "SELECT", "TRANSACTION", "UPDATE", "ATTACH", "DETACH",
        "ALTER_TABLE", "REINDEX", "ANALYZE", "CREATE_VTABLE", "DROP_VTABLE",
        "FUNCTION", "SAVEPOINT", "RECURSIVE",
    )
    if (code := getattr(sqlite3, f"SQLITE_{name}", None)) is not None
}


@dataclass(frozen=True)
class DenyEvent:
    """authorizer 的一次拒绝记录，用于错误映射与安全审计。"""

    action: str
    arg1: str | None
    arg2: str | None
    db_name: str | None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "arg1": self.arg1,
            "arg2": self.arg2,
            "db_name": self.db_name,
            "reason": self.reason,
        }


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False
    elapsed_ms: float = 0.0
    guard_actions: list[str] = field(default_factory=list)


def _primary_code(exc: sqlite3.Error) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    return None if code is None else code & 0xFF


def _raw_execute(conn: sqlite3.Connection, sql: str) -> sqlite3.Cursor:
    """绕开 GuardedConnection 的方法屏蔽，仅供本模块内部建连 / 自检使用。"""
    cursor = sqlite3.Connection.cursor(conn)
    cursor.execute(sql)
    return cursor


class GuardedConnection(sqlite3.Connection):
    """带 authorizer、超时与错误翻译的只读连接。只能通过 `open_readonly()` 创建。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.deny_events: list[DenyEvent] = []
        self.timeout_ms: int = 5_000
        self.query_only_verified = False
        self._deadline: float | None = None
        self._timed_out = False

    # ---- 禁用绕过守卫的继承方法 -------------------------------------------

    def _unguarded(self, name: str) -> NoReturn:
        raise RuntimeError(f"GuardedConnection.{name}() 已禁用：只允许通过 run_select() 执行查询")

    def execute(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("execute")

    def executemany(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("executemany")

    def executescript(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("executescript")

    def cursor(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("cursor")

    def backup(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("backup")  # 页级复制不经过 authorizer，会带出 PII

    def blobopen(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("blobopen")

    def iterdump(self, *args: Any, **kwargs: Any) -> NoReturn:  # type: ignore[override]
        self._unguarded("iterdump")

    # ---- L2：authorizer --------------------------------------------------

    def _deny(self, action: int, arg1: str | None, arg2: str | None, db_name: str | None, reason: str) -> int:
        self.deny_events.append(
            DenyEvent(_ACTION_NAMES.get(action, str(action)), arg1, arg2, db_name, reason)
        )
        return sqlite3.SQLITE_DENY

    def _authorize(
        self, action: int, arg1: str | None, arg2: str | None, db_name: str | None, trigger: str | None
    ) -> int:
        if action == sqlite3.SQLITE_SELECT or action == _SQLITE_RECURSIVE:
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_READ:
            table = (arg1 or "").lower()
            column = (arg2 or "").lower()
            if table.startswith("sqlite_"):
                return self._deny(action, arg1, arg2, db_name, "system_table")
            if db_name is None and column == "":
                # 对 CTE / 子查询做 COUNT(*) 时，SQLite 以 db_name=None、空列名回调；
                # 它不是 schema 对象，CTE 内部对真实表的读取仍会以 db_name='main' 单独校验。
                return sqlite3.SQLITE_OK
            if (db_name or "").lower() != "main":
                return self._deny(action, arg1, arg2, db_name, "non_main_database")
            if table not in _ALLOWED_TABLES:
                return self._deny(action, arg1, arg2, db_name, "table_not_allowed")
            if (table, column) in _PII:
                return self._deny(action, arg1, arg2, db_name, "pii_column")
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_FUNCTION:
            name = (arg2 or "").lower()
            if name in _DENIED_FUNCTIONS or name.startswith(_DENIED_FUNCTION_PREFIXES):
                return self._deny(action, arg1, arg2, db_name, "function_not_allowed")
            return sqlite3.SQLITE_OK

        return self._deny(action, arg1, arg2, db_name, "action_not_allowed")

    # ---- L5：超时 --------------------------------------------------------

    def _progress(self) -> int:
        if self._deadline is not None and time.monotonic() > self._deadline:
            self._timed_out = True
            return 1  # 非零 → SQLite 中断当前语句
        return 0

    # ---- 执行 ------------------------------------------------------------

    def run_select(self, sql: str, max_rows: int | None = None) -> QueryResult:
        """执行单条只读查询；`max_rows` 生效时多取 1 行用于判断是否截断。

        所有 sqlite3 异常都被翻译成 QueryError 家族，不向上抛裸异常。
        注意：本方法不做 AST 校验，生产链路必须先经过 SQLGuard（M3/M4）。
        """
        self.deny_events.clear()
        self._timed_out = False
        start = time.monotonic()
        self._deadline = start + self.timeout_ms / 1000
        cursor = None
        try:
            cursor = sqlite3.Connection.cursor(self)
            cursor.execute(sql)
            columns = [d[0] for d in cursor.description] if cursor.description else []
            rows = cursor.fetchmany(max_rows + 1) if max_rows is not None else cursor.fetchall()
        except sqlite3.Error as exc:
            raise self._translate(exc, sql) from exc
        finally:
            self._deadline = None
            if cursor is not None:
                cursor.close()

        truncated = max_rows is not None and len(rows) > max_rows
        if truncated:
            rows = rows[:max_rows]
        return QueryResult(
            columns=columns,
            rows=[list(r) for r in rows],
            truncated=truncated,
            elapsed_ms=(time.monotonic() - start) * 1000,
            guard_actions=[f"rows_truncated: {max_rows}"] if truncated else [],
        )

    def _translate(self, exc: sqlite3.Error, sql: str) -> QueryError:
        """按 SQLite 错误码分类，不匹配错误消息文本（消息里会回显用户写的标识符）。"""
        message = str(exc)
        code = _primary_code(exc)

        if self.deny_events or code == _SQLITE_AUTH:
            events = [e.as_dict() for e in self.deny_events]
            reasons = ", ".join(sorted({e.reason for e in self.deny_events})) or "not_authorized"
            return SecurityViolation(
                ErrorCode.SEC_AUTHORIZER_DENY,
                f"查询被数据库引擎层拦截（{reasons}）",
                layer=Layer.L2_ENGINE,
                sql=sql,
                detail={"events": events, "sqlite_error": message},
            )
        if self._timed_out or code == _SQLITE_INTERRUPT:
            return QueryTimeout(
                ErrorCode.QUERY_TIMEOUT,
                f"查询超过 {self.timeout_ms} ms 被中断",
                layer=Layer.L5_RUNTIME,
                sql=sql,
            )
        if code == _SQLITE_TOOBIG:
            return QueryError(
                ErrorCode.RESOURCE_LIMIT,
                f"查询结果中的单个值或 SQL 文本超过上限（{MAX_VALUE_BYTES} 字节）",
                layer=Layer.L5_RUNTIME,
                sql=sql,
                detail={"sqlite_error": message},
            )
        # 以下两条是驱动层（CPython sqlite3）自身的固定提示：没有 SQLite 错误码，也不含用户输入
        if code is None and isinstance(exc, sqlite3.DataError) and message == "query string is too large":
            return QueryError(
                ErrorCode.RESOURCE_LIMIT,
                f"SQL 文本超过上限（{MAX_SQL_BYTES} 字节）",
                layer=Layer.L5_RUNTIME,
                sql=sql,
            )
        if code is None and isinstance(exc, sqlite3.ProgrammingError) and "one statement at a time" in message:
            return SecurityViolation(
                ErrorCode.SEC_MULTI_STATEMENT,
                "一次只允许执行一条 SQL 语句",
                layer=Layer.L2_ENGINE,
                sql=sql,
            )
        if code == _SQLITE_READONLY:
            # 两层都返回 SQLITE_READONLY，无法从错误本身区分；按连接已知状态归因
            layer = Layer.L3_QUERY_ONLY if self.query_only_verified else Layer.L4_READONLY_URI
            return SecurityViolation(
                ErrorCode.SEC_WRITE_BLOCKED,
                "数据库为只读，写操作被拒绝",
                layer=layer,
                sql=sql,
                detail={"sqlite_error": message},
            )
        return QueryError(ErrorCode.SQL_EXECUTION_ERROR, message, sql=sql)


def readonly_uri(db_path: Path) -> str:
    """`Path.as_uri()` 会对空格、中文等字符做百分号编码，比手拼 `file:` 更稳。"""
    return db_path.resolve().as_uri() + "?mode=ro"


def assert_query_only(conn: sqlite3.Connection) -> bool:
    value = _raw_execute(conn, "PRAGMA query_only").fetchone()[0]
    if value != 1:
        raise ReadOnlyConnectionError(f"PRAGMA query_only 自检失败（当前值 {value}），拒绝提供查询连接")
    return True


def open_readonly(db_path: Path | str | None = None, timeout_ms: int | None = None) -> GuardedConnection:
    if timeout_ms is not None and timeout_ms <= 0:
        raise ValueError(f"timeout_ms 必须为正整数，收到 {timeout_ms}")
    if db_path is None or timeout_ms is None:
        from src.settings import get_settings  # 仅在缺省值需要时才读取配置

        settings = get_settings()
        db_path = settings.db_path if db_path is None else db_path
        timeout_ms = settings.query_timeout_ms if timeout_ms is None else timeout_ms

    path = Path(db_path)
    if not path.is_file():
        raise ReadOnlyConnectionError(f"数据库文件不存在：{path}（请先运行 scripts/generate_data.py）")

    try:
        conn = sqlite3.connect(readonly_uri(path), uri=True, factory=GuardedConnection)
    except sqlite3.Error as exc:
        raise ReadOnlyConnectionError(f"只读打开数据库失败：{exc}") from exc

    try:
        _raw_execute(conn, "PRAGMA query_only = ON").close()
        conn.query_only_verified = assert_query_only(conn)
        if hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(False)
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_BYTES)
        conn.timeout_ms = timeout_ms
        # authorizer 必须在 PRAGMA 之后设置：设置后连 PRAGMA 也会被拒绝
        conn.set_authorizer(conn._authorize)
        conn.set_progress_handler(conn._progress, PROGRESS_HANDLER_OPS)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def readonly_connection(
    db_path: Path | str | None = None, timeout_ms: int | None = None
) -> Iterator[GuardedConnection]:
    """每个请求新建、用完即关（SPEC §2.2 连接策略）。"""
    conn = open_readonly(db_path, timeout_ms)
    try:
        yield conn
    finally:
        conn.close()
