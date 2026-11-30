"""前端唯一的后端访问通道：只通过 HTTP 调 FastAPI（SPEC §5.2 硬约束）。

不 import 任何后端模块，保证前端看到的与 Promptfoo 评测的是同一份 API JSON。
测试时可注入任意 `httpx.Client`（如 FastAPI `TestClient`），走真实 API 契约。
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://localhost:8000"
QUERY_TIMEOUT_S = 120.0  # semantic_v2 最坏情况：Router + 生成 + 2 次 ReAct + 总结
CONNECT_TIMEOUT_S = 5.0


class ApiError(Exception):
    """后端不可达 / 返回非 200 / 响应不是 JSON。message 面向用户，不含堆栈。"""


def base_url_from_env() -> str:
    return os.environ.get("API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


@dataclass
class ApiClient:
    base_url: str = field(default_factory=base_url_from_env)
    http: httpx.Client | None = None

    def __post_init__(self) -> None:
        if self.http is None:
            timeout = httpx.Timeout(QUERY_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
            self.http = httpx.Client(base_url=self.base_url, timeout=timeout)

    def _request(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        assert self.http is not None
        try:
            resp = self.http.request(method, path, **kw)
        except httpx.TimeoutException as exc:
            raise ApiError(f"请求后端超时（>{QUERY_TIMEOUT_S:.0f}s）") from exc
        except httpx.HTTPError as exc:
            raise ApiError(f"无法连接后端 {self.base_url}：{type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise ApiError(f"后端返回 HTTP {resp.status_code}：{resp.text[:200]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ApiError("后端响应不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ApiError("后端响应结构异常")
        return data

    def query(self, question: str, mode: str, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"question": question, "mode": mode, "history": history or []}
        return self._request("POST", "/api/query", json=body)

    def query_modes(
        self, question: str, modes: list[str], history: list[dict[str, str]] | None = None
    ) -> dict[str, dict[str, Any]]:
        """多个 mode 并发请求（A/B 对比）。单个 mode 失败不影响其他 mode：失败项为 `client_error` 占位。"""

        def one(mode: str) -> dict[str, Any]:
            try:
                return self.query(question, mode, history)
            except ApiError as exc:
                return client_error_response(mode, str(exc))

        if len(modes) == 1:
            return {modes[0]: one(modes[0])}
        with ThreadPoolExecutor(max_workers=len(modes)) as pool:
            return dict(zip(modes, pool.map(one, modes), strict=True))

    def meta(self) -> dict[str, Any]:
        return self._request("GET", "/api/meta")

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/health")


def default_client() -> ApiClient:
    """Streamlit 每个会话调用一次；测试可 monkeypatch 此函数注入 FastAPI TestClient。"""
    return ApiClient()


def client_error_response(mode: str, message: str) -> dict[str, Any]:
    """后端不可达时的本地占位结果：结构与 API 契约一致，便于同一套渲染逻辑展示。"""
    return {
        "request_id": None,
        "mode": mode,
        "status": "error",
        "answer": message,
        "clarification": None,
        "chart_spec": {"type": "table", "x": None, "y": [], "columns": [], "rows": [], "truncated": False},
        "trust_evidence": {
            "matched_metrics": [], "executed_sql": None, "retry_count": 0, "rewritten_question": None,
            "caveats": [], "guard_actions": [], "security_events": [],
            "failed_attempts": [{"sql": None, "error_code": "UI_API_UNREACHABLE", "error_message": message}],
        },
        "observability": None,
        "client_error": True,
    }
