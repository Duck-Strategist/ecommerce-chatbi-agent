"""前端唯一的后端访问通道：只通过 HTTP 调 FastAPI（SPEC §5.2 硬约束）。

不 import 任何后端模块，保证前端看到的与 Promptfoo 评测的是同一份 API JSON。
测试时可注入任意 `httpx.Client`（如 FastAPI `TestClient`），走真实 API 契约。
"""

from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://localhost:8000"
QUERY_TIMEOUT_S = 120.0  # semantic_v2 最坏情况：Router + 生成 + 2 次 ReAct + 总结
CONNECT_TIMEOUT_S = 5.0

_logger = logging.getLogger(__name__)


class ApiError(Exception):
    """后端不可达 / 返回非 200 / 响应不是 JSON / 地址配置错误。message 面向用户，不含堆栈。"""


def base_url_from_env() -> str:
    return os.environ.get("API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


@dataclass
class ApiClient:
    base_url: str = field(default_factory=base_url_from_env)
    http: httpx.Client | None = None
    _config_error: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.http is None:
            timeout = httpx.Timeout(QUERY_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
            try:
                self.http = httpx.Client(base_url=self.base_url, timeout=timeout)
            except httpx.InvalidURL:
                # 地址写错不应让页面崩溃：每次请求都返回可读的 ApiError
                self._config_error = f"后端地址无效：{self.base_url!r}（检查 API_BASE_URL）"

    def _request(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        if self._config_error or self.http is None:
            raise ApiError(self._config_error or "后端客户端未初始化")
        try:
            resp = self.http.request(method, path, **kw)
        except httpx.TimeoutException as exc:
            raise ApiError(f"请求后端超时（>{QUERY_TIMEOUT_S:.0f}s）") from exc
        except httpx.UnsupportedProtocol as exc:
            raise ApiError(f"后端地址无效：{self.base_url!r}（需以 http:// 或 https:// 开头）") from exc
        except httpx.InvalidURL as exc:  # 不是 HTTPError 的子类，需单独捕获
            raise ApiError(f"后端地址无效：{self.base_url!r}（检查 API_BASE_URL）") from exc
        except httpx.HTTPError as exc:
            raise ApiError(f"无法连接后端 {self.base_url}：{type(exc).__name__}") from exc
        if resp.status_code == 422:
            raise ApiError("请求参数不合法（问题过长、为空或上下文超限），请精简后重试")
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
            except Exception:  # 兜底：任何意外异常都不应让 Streamlit 页面崩溃
                _logger.exception("前端请求后端时发生未预期异常 mode=%s", mode)
                return client_error_response(mode, "请求后端时发生未预期错误")

        if len(modes) == 1:
            return {modes[0]: one(modes[0])}
        with ThreadPoolExecutor(max_workers=len(modes)) as pool:
            return dict(zip(modes, pool.map(one, modes), strict=True))

    def meta(self) -> dict[str, Any]:
        return self._request("GET", "/api/meta")

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/health")


_shared: dict[str, ApiClient] = {}
_shared_lock = threading.Lock()


def default_client() -> ApiClient:
    """进程内按 base_url 共享一个客户端（httpx.Client 线程安全），避免每个浏览器会话各开一个连接池且永不关闭。

    测试可 monkeypatch 此函数注入 FastAPI TestClient。
    """
    base_url = base_url_from_env()
    with _shared_lock:
        client = _shared.get(base_url)
        if client is None:
            client = _shared[base_url] = ApiClient(base_url=base_url)
        return client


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
