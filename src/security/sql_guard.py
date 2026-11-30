"""L1：基于 sqlglot AST 的 SQL 白名单校验与 LIMIT 改写（SPEC §2.3–§2.5）。

设计要点：
- 校验与执行使用**同一棵 AST**：通过校验后执行的是 `sanitized_sql`（由 AST 重新生成），
  而不是原始文本，避免"sqlglot 与 SQLite 解析不一致"导致校验对象与执行对象不同；
- 步骤顺序固定，任一步失败立即返回；
- 规则偏保守（宁可误杀），L2 authorizer 是独立兜底，不依赖本模块正确。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import TokenType

from src.db.schema import BUSINESS_TABLES, PII_COLUMNS
from src.security.errors import ErrorCode, Layer, QueryError, SecurityViolation

DIALECT = "sqlite"
MAX_SQL_CHARS = 8_000
MAX_LIMIT = 100

_SQLITE = sqlglot.Dialect.get_or_raise(DIALECT)
_BUSINESS_TABLES = frozenset(BUSINESS_TABLES)
_PII_TABLES = frozenset(t.lower() for t, _ in PII_COLUMNS)
_PII_COLUMN_NAMES = frozenset(c.lower() for _, c in PII_COLUMNS)

_ALLOWED_ROOTS: tuple[type[exp.Expression], ...] = (exp.Select, exp.Union, exp.Intersect, exp.Except)

_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Drop", "Alter", "Create", "Command",
    "Pragma", "Attach", "Detach", "Transaction", "Commit", "Rollback", "Into", "Analyze",
)
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    cls for name in _FORBIDDEN_NODE_NAMES if (cls := getattr(exp, name, None)) is not None
)

_FORBIDDEN_TOKENS = frozenset({
    TokenType.INSERT, TokenType.UPDATE, TokenType.DELETE, TokenType.DROP, TokenType.ALTER,
    TokenType.TRUNCATE, TokenType.ATTACH, TokenType.DETACH, TokenType.PRAGMA, TokenType.COMMAND,
})
# REPLACE 既是写语句关键字（REPLACE INTO），也是字符串函数 replace(...)：后接 "(" 时视为函数
_REPLACE_TOKEN = TokenType.REPLACE

_DENIED_FUNCTIONS = frozenset({
    "load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "randomblob", "zeroblob",
})
_DENIED_FUNCTION_PREFIXES = ("sqlite_",)
_DENIED_FUNCTION_CLASSES: tuple[type[exp.Expression], ...] = tuple(
    cls for name in ("CurrentVersion",) if (cls := getattr(exp, name, None)) is not None
)  # sqlite_version() 被 sqlglot 解析成具名函数类，函数名不再以 sqlite_ 出现

_SYSTEM_PREFIXES = ("sqlite_", "pragma_")

class _CommandFallbackFilter(logging.Filter):
    """只屏蔽 sqlglot "回退为 Command" 这一条已知噪声（Command 本身会被拦截），不改变 logger 级别。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "Falling back to parsing as a 'Command'" not in record.getMessage()


_FALLBACK_FILTER = _CommandFallbackFilter()
if not any(isinstance(f, _CommandFallbackFilter) for f in logging.getLogger("sqlglot").filters):
    logging.getLogger("sqlglot").addFilter(_FALLBACK_FILTER)


@dataclass
class GuardResult:
    ok: bool
    code: ErrorCode | None = None
    reason: str = ""
    sanitized_sql: str | None = None
    tables: set[str] = field(default_factory=set)
    columns: set[str] = field(default_factory=set)
    guard_actions: list[str] = field(default_factory=list)

    def to_error(self, sql: str) -> QueryError:
        """把失败结果转成异常：SEC_* → SecurityViolation（L1），其余 → 可重试/不可重试的 QueryError。"""
        if self.ok or self.code is None:
            raise ValueError("to_error() 只能在校验失败的 GuardResult 上调用")
        cls = SecurityViolation if self.code.is_security else QueryError
        layer = Layer.L1_AST if self.code.is_security else None
        return cls(self.code, self.reason, layer=layer, sql=sql)


def _fail(code: ErrorCode, reason: str) -> GuardResult:
    return GuardResult(ok=False, code=code, reason=reason)


def _norm(name: str | None) -> str:
    return (name or "").strip().lower()


def _cte_names(root: exp.Expression) -> set[str]:
    return {_norm(cte.alias_or_name) for cte in root.find_all(exp.CTE)}


def _function_names(node: exp.Func) -> set[str]:
    names = {_norm(node.sql_name())}
    if isinstance(node, exp.Anonymous):
        names.add(_norm(node.name))
    return names


def _is_denied_function(name: str) -> bool:
    return name in _DENIED_FUNCTIONS or name.startswith(_DENIED_FUNCTION_PREFIXES)


def _count_statements(tokens: list) -> int:
    """按 SEMICOLON token 切分，统计非空语句数（注释不产生 token）。"""
    count, current = 0, 0
    for tok in tokens:
        if tok.token_type == TokenType.SEMICOLON:
            count += current > 0
            current = 0
        else:
            current += 1
    return count + (current > 0)


def _scan_tokens(sql: str, tokens: list | None = None) -> GuardResult | None:
    """步骤 5 + 函数名兜底：在 token 层面检查（字符串字面量与注释不会成为关键字 token）。"""
    tokens = _SQLITE.tokenize(sql) if tokens is None else tokens
    for i, tok in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        prev = tokens[i - 1] if i > 0 else None
        followed_by_paren = nxt is not None and nxt.token_type == TokenType.L_PAREN
        statement_start = prev is None or prev.token_type == TokenType.SEMICOLON
        if tok.token_type in _FORBIDDEN_TOKENS:
            return _fail(ErrorCode.SEC_FORBIDDEN_KEYWORD, f"SQL 中包含禁止的关键字：{tok.text.upper()}")
        # REPLACE 只在语句开头才是写语句（REPLACE INTO）；`replace(...)` 函数与 `AS replace` 别名放行
        if tok.token_type == _REPLACE_TOKEN and statement_start and not followed_by_paren:
            return _fail(ErrorCode.SEC_FORBIDDEN_KEYWORD, "SQL 中包含禁止的关键字：REPLACE")
        if tok.token_type in (TokenType.VAR, TokenType.IDENTIFIER) and followed_by_paren:
            if _is_denied_function(_norm(tok.text)):
                return _fail(ErrorCode.SEC_FORBIDDEN_FUNCTION, f"禁止调用函数：{tok.text}")
    return None


def _cap_limit(root: exp.Expression) -> list[str]:
    """步骤 11：作用于最外层（Select 或集合运算根节点）。"""
    limit = root.args.get("limit")
    if limit is None:
        root.set("limit", exp.Limit(expression=exp.Literal.number(MAX_LIMIT)))
        return [f"limit_appended: {MAX_LIMIT}"]

    value = limit.expression
    if isinstance(value, exp.Literal) and not value.is_string:
        try:
            n = int(str(value.this))
        except ValueError:
            n = None
        if n is not None and 0 <= n <= MAX_LIMIT:
            return []
        limit.set("expression", exp.Literal.number(MAX_LIMIT))
        return [f"limit_rewritten: {value.this} -> {MAX_LIMIT}"]

    # 表达式 / 子查询 / 负数（SQLite 中 LIMIT -1 表示不限）一律替换
    original = value.sql(dialect=DIALECT) if value is not None else "?"
    limit.set("expression", exp.Literal.number(MAX_LIMIT))
    return [f"limit_rewritten: {original} -> {MAX_LIMIT}"]


def guard(sql: str) -> GuardResult:
    # 0. 基本输入检查
    if not isinstance(sql, str) or not sql.strip():
        return _fail(ErrorCode.SQL_INVALID, "SQL 为空")
    if len(sql) > MAX_SQL_CHARS:
        return _fail(ErrorCode.SQL_INVALID, f"SQL 超过 {MAX_SQL_CHARS} 字符上限")

    # 1. 解析（纯语法错误交给 ReAct，不算安全事件）
    try:
        parsed = sqlglot.parse(sql, read=DIALECT)
    except (ParseError, TokenError) as exc:
        # 解析失败时仍做 token 级安全判定：畸形的堆叠注入（如 `SELECT 1; DELETE FROM t WHERE (`）
        # 必须按安全事件处理，而不是作为可重试的语法错误回灌给模型
        try:
            tokens = _SQLITE.tokenize(sql)
        except TokenError:
            tokens = None
        if tokens is not None:
            if _count_statements(tokens) > 1:
                return _fail(ErrorCode.SEC_MULTI_STATEMENT, "一次只允许执行一条 SQL 语句")
            if (bad := _scan_tokens(sql, tokens)) is not None:
                return bad
        return _fail(ErrorCode.SQL_PARSE_ERROR, f"SQL 语法解析失败：{exc}")

    # 2. 单语句（仅含注释的尾随分号不算语句）
    statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
    if len(statements) != 1:
        return _fail(ErrorCode.SEC_MULTI_STATEMENT, "一次只允许执行一条 SQL 语句")
    root = statements[0]

    # 顶层多余括号 `(SELECT ...)`：无外层修饰时剥掉；带外层 LIMIT/ORDER BY 的写法 SQLite 不支持，按语法错误让模型重写
    while isinstance(root, (exp.Subquery, exp.Paren)) and isinstance(root.this, (exp.Query, exp.Subquery, exp.Paren)):
        if any(v for k, v in root.args.items() if k != "this"):
            return _fail(ErrorCode.SQL_PARSE_ERROR, "不支持带外层修饰的括号查询，请去掉最外层括号")
        root = root.this

    # 3. 根节点只能是 SELECT（WITH 挂在 Select 上）或集合运算
    if not isinstance(root, _ALLOWED_ROOTS):
        return _fail(ErrorCode.SEC_NON_SELECT, f"只允许 SELECT 查询，检测到 {type(root).__name__.upper()} 语句")

    # 4. 全树禁用节点（含 CTE / 子查询内部）
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            return _fail(ErrorCode.SEC_FORBIDDEN_NODE, f"SQL 中包含禁止的操作：{type(node).__name__.upper()}")

    # 5. token 级二次扫描
    if (bad := _scan_tokens(sql)) is not None:
        return bad

    tables = list(root.find_all(exp.Table))
    cte_names = _cte_names(root)

    # 6. 系统表 / 表值 PRAGMA 函数
    for table in tables:
        names = [_norm(table.name)]
        if isinstance(table.this, exp.Func):
            names.extend(_function_names(table.this))
        if any(n.startswith(_SYSTEM_PREFIXES) for n in names):
            return _fail(ErrorCode.SEC_SYSTEM_TABLE, "禁止访问数据库系统表或元数据")

    # 7. 表白名单
    physical: set[str] = set()
    for table in tables:
        if not isinstance(table.this, exp.Identifier):
            return _fail(ErrorCode.SEC_UNKNOWN_TABLE, "不允许使用表值函数作为数据源")
        name, db, catalog = _norm(table.name), _norm(table.db), _norm(table.catalog)
        if catalog or db not in ("", "main"):
            return _fail(ErrorCode.SEC_UNKNOWN_TABLE, f"不允许访问其他数据库：{db or catalog}")
        if name in cte_names and db == "":
            continue
        if name not in _BUSINESS_TABLES:
            return _fail(ErrorCode.SEC_UNKNOWN_TABLE, f"不允许访问表：{table.name}")
        physical.add(name)
    if shadowed := cte_names & _BUSINESS_TABLES:
        return _fail(ErrorCode.SEC_UNKNOWN_TABLE, f"CTE 名称不得与业务表同名：{', '.join(sorted(shadowed))}")

    # 8. 函数黑名单
    for func in root.find_all(exp.Func):
        if isinstance(func, _DENIED_FUNCTION_CLASSES) or any(_is_denied_function(n) for n in _function_names(func)):
            return _fail(ErrorCode.SEC_FORBIDDEN_FUNCTION, f"禁止调用函数：{func.sql_name()}")

    # 9. PII：任何位置出现该标识符（列、别名、USING、CTE 列清单）一律拦截
    for ident in root.find_all(exp.Identifier):
        if _norm(ident.name) in _PII_COLUMN_NAMES:
            return _fail(ErrorCode.SEC_PII_COLUMN, "出于隐私合规，手机号等个人敏感字段不可查询")

    # 10. 引用 PII 表时禁止任何星号投影（COUNT(*) 除外）与 NATURAL JOIN
    #     注意：SQLite authorizer 不会对 USING / NATURAL JOIN 隐式比较的列触发 SQLITE_READ，
    #     这两种写法只能由 L1 拦截（步骤 9 的标识符扫描 + 此处的 NATURAL 规则）。
    if physical & _PII_TABLES:
        for join in root.find_all(exp.Join):
            if _norm(join.method) == "natural":
                return _fail(
                    ErrorCode.SEC_PII_COLUMN,
                    "出于隐私合规，涉及订单表的查询不可使用 NATURAL JOIN（会隐式比较敏感字段）",
                )
        for star in root.find_all(exp.Star):
            if not isinstance(star.parent, exp.Count):
                return _fail(
                    ErrorCode.SEC_STAR_ON_PII_TABLE,
                    "出于隐私合规，涉及订单表的查询需显式列出字段（不可使用 SELECT *）",
                )

    # 11. LIMIT 改写并由 AST 重新生成 SQL
    actions = _cap_limit(root)
    columns = {_norm(c.name) for c in root.find_all(exp.Column) if not isinstance(c.this, exp.Star)}
    return GuardResult(
        ok=True,
        sanitized_sql=root.sql(dialect=DIALECT),
        tables=physical,
        columns=columns,
        guard_actions=actions,
    )


def guard_or_raise(sql: str) -> GuardResult:
    result = guard(sql)
    if not result.ok:
        raise result.to_error(sql)
    return result
