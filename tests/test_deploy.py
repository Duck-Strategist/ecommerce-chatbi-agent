"""M9：Dockerfile / docker-compose.yml / .dockerignore 的静态校验（不需要 Docker 守护进程）。

真实的 `docker compose up --build` 验收见 SPEC §9 M9 的记录。
"""

from __future__ import annotations

import re

import pytest
import yaml

from src.settings import PROJECT_ROOT

DOCKERFILE = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
DOCKERIGNORE = [ln.strip() for ln in (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith("#")]
SERVICES = COMPOSE["services"]


def _instructions(name: str) -> list[str]:
    return [ln.split(None, 1)[1] for ln in DOCKERFILE.splitlines() if ln.startswith(name + " ")]


# --------------------------------------------------------------------------- Dockerfile


def test_base_images_are_pinned_to_exact_versions():
    base = _instructions("FROM")
    assert base == ["python:3.12.15-slim-bookworm"]
    copies_from = re.findall(r"--from=(\S+)", DOCKERFILE)
    assert copies_from == ["ghcr.io/astral-sh/uv:0.11.7"]
    for image in base + copies_from:
        assert ":" in image and not image.endswith((":latest", ":3.12-slim")), image


def test_dependencies_installed_from_lockfile_without_dev():
    (sync,) = [r for r in _instructions("RUN") if "uv sync" in r]
    assert "--frozen" in sync and "--no-dev" in sync


def test_runs_as_non_root():
    users = _instructions("USER")
    assert users and users[-1] not in ("root", "0")


def test_image_never_copies_secrets_or_database():
    copied = " ".join(_instructions("COPY"))
    assert ".env" not in copied and "data" not in copied.split() and "ecommerce.db" not in copied
    assert "COPY . " not in DOCKERFILE  # 不整目录拷贝，避免把本地状态带进镜像


def test_runtime_files_needed_by_services_are_copied():
    copied = " ".join(_instructions("COPY"))
    for path in ("src", "scripts", "config", "evals/seed_evals.csv", "pyproject.toml", "uv.lock"):
        assert path in copied, path
    assert (PROJECT_ROOT / "scripts" / "ground_truth_sql").is_dir()  # init 造数需要的标准 SQL 在 scripts 下


def test_streamlit_telemetry_disabled():
    assert "STREAMLIT_BROWSER_GATHER_USAGE_STATS=false" in DOCKERFILE


# --------------------------------------------------------------------------- .dockerignore


@pytest.mark.parametrize("pattern", [".env", "data/", "logs/", ".git", ".venv/", "tests/", "evals/results/"])
def test_dockerignore_excludes(pattern):
    assert pattern in DOCKERIGNORE


# --------------------------------------------------------------------------- compose


def _volumes(service: str) -> dict[str, str]:
    """容器路径 -> 挂载选项（rw / ro）。"""
    out = {}
    for v in SERVICES[service].get("volumes", []):
        parts = v.split(":")
        # ${CHATBI_DATA_DIR:-./data}:/app/data:ro —— 宿主路径里可能含冒号（变量默认值），从右往左取
        if parts[-1] in ("ro", "rw"):
            out[parts[-2]] = parts[-1]
        else:
            out[parts[-1]] = "rw"
    return out


def test_three_services_share_one_image():
    assert set(SERVICES) == {"init", "api", "ui"}
    assert {s["image"] for s in SERVICES.values()} == {"ecommerce-chatbi-agent:latest"}
    assert all(s["build"] == "." for s in SERVICES.values())


def test_init_generates_data_with_skip_if_exists_and_writable_data():
    init = SERVICES["init"]
    assert init["command"] == ["python", "scripts/generate_data.py", "--skip-if-exists"]
    assert _volumes("init") == {"/app/data": "rw"}
    assert init.get("restart") == "no"


def test_api_mounts_data_read_only_and_logs_writable():
    api = SERVICES["api"]
    assert _volumes("api") == {"/app/data": "ro", "/app/logs": "rw"}
    assert api["environment"]["CHATBI_DB_PATH"] == "/app/data/ecommerce.db"
    assert api["environment"]["CHATBI_LOG_DIR"] == "/app/logs"
    assert api["depends_on"] == {"init": {"condition": "service_completed_successfully"}}
    assert "--host" in api["command"] and "0.0.0.0" in api["command"]
    assert "/api/health" in " ".join(api["healthcheck"]["test"])


def test_api_reads_key_from_optional_env_file_only():
    api = SERVICES["api"]
    assert api["env_file"] == [{"path": ".env", "required": False}]
    assert not any("API_KEY" in k for k in api.get("environment", {}))
    for s in SERVICES.values():  # 其他服务拿不到 Key
        if s is not api:
            assert "env_file" not in s


def test_ui_talks_to_api_over_http_only():
    ui = SERVICES["ui"]
    assert ui["environment"] == {"API_BASE_URL": "http://api:8000"}
    assert "volumes" not in ui  # UI 不挂载数据库
    assert ui["depends_on"] == {"api": {"condition": "service_healthy"}}
    assert ui["command"][:3] == ["streamlit", "run", "src/ui/streamlit_app.py"]
    assert "0.0.0.0" in ui["command"]


def test_ports_published():
    assert SERVICES["api"]["ports"] == ["${CHATBI_API_PORT:-8000}:8000"]
    assert SERVICES["ui"]["ports"] == ["${CHATBI_UI_PORT:-8501}:8501"]


def test_services_run_as_configurable_non_root_user():
    for name, s in SERVICES.items():
        assert s["user"] == "${CHATBI_UID:-1000}:${CHATBI_GID:-1000}", name


def test_database_not_in_wal_mode_so_read_only_mount_works():
    """api 以只读卷挂载 data：WAL 模式需要写 -wal/-shm 文件，会导致打不开。"""
    src = (PROJECT_ROOT / "scripts" / "generate_data.py").read_text(encoding="utf-8")
    assert 'PRAGMA journal_mode = DELETE' in src
