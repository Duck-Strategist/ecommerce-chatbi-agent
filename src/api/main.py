"""FastAPI 入口（SPEC §4）。

启动：`uvicorn src.api.main:app --port 8000`
- POST /api/query  —— 前端与 Promptfoo 共用的唯一问数接口
- GET  /api/health —— 只读库自检 + LLM 是否已配置
- GET  /api/meta   —— 模式、数据范围、维度枚举、示例问题
"""

from __future__ import annotations

import csv
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from src.agent.llm.base import LLMError
from src.agent.llm.client import build_default_client
from src.agent.modes import PROFILES
from src.agent.pipeline import Pipeline
from src.api.schemas import QueryRequest, QueryResponse
from src.db.readonly import readonly_connection
from src.db.schema import CATEGORIES, CHANNELS
from src.mcp_server.query_service import QueryService
from src.security.errors import QueryError, ReadOnlyConnectionError
from src.semantic.loader import get_semantic_layer
from src.settings import PROJECT_ROOT, get_settings

SEED_EVALS = PROJECT_ROOT / "evals" / "seed_evals.csv"
LLM_RETRY_INTERVAL_S = 30.0

_logger = logging.getLogger(__name__)


def _default_pipeline() -> Pipeline:
    settings = get_settings()
    qs = QueryService()
    try:
        llm = build_default_client()
    except LLMError as exc:
        return Pipeline(None, qs, llm_unavailable_reason=str(exc), default_model_name=settings.llm_model)
    return Pipeline(llm, qs)


def _example_questions(path: Path = SEED_EVALS) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        return [{"id": r["id"], "category": r["category"], "question": r["question"]} for r in csv.DictReader(fh)]


def create_app(
    pipeline: Pipeline | None = None,
    *,
    pipeline_factory: Callable[[], Pipeline] = _default_pipeline,
    llm_retry_interval_s: float = LLM_RETRY_INTERVAL_S,
) -> FastAPI:
    """`pipeline` 显式注入时原样使用（测试）；否则按需用 `pipeline_factory` 构建，
    且当 LLM 不可用时每隔 `llm_retry_interval_s` 秒重试一次（补配 Key 后无需重启）。"""
    app = FastAPI(title="电商多渠道可信智能问数 Agent", version="0.1.0")
    lock = threading.Lock()
    state: dict[str, Any] = {"pipeline": pipeline, "injected": pipeline is not None, "last_build": 0.0}

    def get_pipeline() -> Pipeline:
        with lock:
            p: Pipeline | None = state["pipeline"]
            stale = (
                p is not None and p.llm is None and not state["injected"]
                and time.monotonic() - state["last_build"] >= llm_retry_interval_s
            )
            if p is None or stale:
                state["pipeline"] = pipeline_factory()
                state["last_build"] = time.monotonic()
            return state["pipeline"]

    @app.post("/api/query", response_model=QueryResponse)
    def query(req: QueryRequest) -> QueryResponse:
        mode = req.mode or get_settings().default_mode
        p = get_pipeline()
        try:
            return p.run(req, default_mode=mode)
        except Exception:
            # 任何未预期异常都返回契约结构的 error，而不是裸 500
            _logger.exception("管线内部异常 question=%r mode=%s", req.question[:100], mode)
            return p.internal_error_response(req.question, mode)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        """只返回布尔值 / 计数；路径与错误细节只写服务端日志，不暴露给调用方。"""
        p = get_pipeline()
        db: dict[str, Any] = {"ok": False}
        try:
            with readonly_connection(p.qs.db_path) as conn:
                db["query_only_verified"] = conn.query_only_verified
                db["orders"] = conn.run_select("SELECT COUNT(*) FROM orders").rows[0][0]
                db["ok"] = True
        except (ReadOnlyConnectionError, QueryError):
            _logger.warning("健康检查：数据库不可用", exc_info=True)
        llm_ok = p.llm is not None
        if not llm_ok:
            _logger.warning("健康检查：LLM 不可用：%s", p.llm_unavailable_reason)
        audit_ok = p.qs.audit.check_writable()
        return {
            "status": "ok" if db["ok"] and llm_ok and audit_ok else "degraded",
            "db": db,
            "audit_log": {"writable": audit_ok},
            "llm": {"configured": llm_ok, "model": p.default_model_name},
            "default_mode": get_settings().default_mode,
        }

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        layer = get_semantic_layer()
        return {
            "modes": list(PROFILES),
            "default_mode": get_settings().default_mode,
            "data_coverage": layer.data_coverage.model_dump(),
            "categories": list(CATEGORIES),
            "channels": list(CHANNELS),
            "metrics": [{"key": m.key, "name": m.name} for m in layer.metrics.values()],
            "example_questions": _example_questions(),
        }

    return app


app = create_app()
