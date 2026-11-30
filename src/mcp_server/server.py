"""轻量只读 MCP Server（SPEC §0.3 / M4）：基于官方 Python SDK 2.x 的 `MCPServer`（即 1.x 的 FastMCP）。

只暴露两个工具，且内部只调用 QueryService，不另开数据库连接：
- `list_schema`：去除 PII 列后的 DDL + 语义层指标清单；
- `run_readonly_sql`：经 L1–L5 全部护栏执行单条只读 SQL，返回结构化结果。

启动（stdio）：`python -m src.mcp_server.server`
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from src.mcp_server.query_service import QueryService
from src.semantic.loader import get_semantic_layer

SERVER_NAME = "ecommerce-chatbi-readonly"

INSTRUCTIONS = (
    "电商多渠道经营分析只读数据库（2026-05-01 至 2026-10-31）。"
    "只允许单条 SELECT / WITH ... SELECT；结果最多 100 行；手机号等敏感字段不可查询；"
    "涉及 orders 表时请显式列出字段，不要使用 SELECT *。指标口径以 list_schema 返回的语义层为准。"
)


def list_schema_payload() -> dict[str, Any]:
    layer = get_semantic_layer()
    return {
        "ddl": QueryService.schema_ddl(),
        "data_coverage": layer.data_coverage.model_dump(),
        "metrics": [
            {"key": m.key, "name": m.name, "formula": m.formula, "filter": m.filter}
            for m in layer.metrics.values()
        ],
        "sql_guardrails": list(layer.sql_guardrails),
    }


def run_readonly_sql_payload(service: QueryService, sql: str) -> dict[str, Any]:
    outcome = service.run(sql, mode="mcp")
    return outcome.to_dict()


def create_server(service: QueryService | None = None) -> MCPServer:
    svc = service or QueryService()
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    @server.tool()
    def list_schema() -> dict[str, Any]:
        """返回可查询的表结构（已隐藏敏感字段）与语义层指标口径。"""
        return list_schema_payload()

    @server.tool()
    def run_readonly_sql(sql: str) -> dict[str, Any]:
        """执行单条只读 SQL（SELECT / WITH ... SELECT）。返回 status、executed_sql、columns、rows、
        truncated、guard_actions、security_events 与 error；被安全拦截时 status 为 blocked_security。"""
        return run_readonly_sql_payload(svc, sql)

    return server


def main() -> None:
    create_server().run("stdio")


if __name__ == "__main__":
    main()
