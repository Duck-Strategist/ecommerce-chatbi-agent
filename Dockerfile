# 电商多渠道可信智能问数 Agent —— 单镜像，三种启动命令（init / api / ui，见 docker-compose.yml）
#
# 安全约定（SPEC §7 / CLAUDE.md §4）：
# - 镜像内不含数据库与 .env，数据库只由 init 服务（scripts/generate_data.py）写入挂载卷；
# - api 服务以只读方式挂载 data，查询连接本身也是 mode=ro + query_only；
# - 以非 root 用户运行。
FROM python:3.12.15-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true

WORKDIR /app

# 先只装依赖（锁文件不变时复用这一层），不装开发依赖
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY config ./config
COPY scripts ./scripts
COPY src ./src
COPY evals/seed_evals.csv ./evals/seed_evals.csv

# 非 root 用户；data / logs 由 compose 挂载，这里只建空目录占位
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data /app/logs \
    && chown app:app /app/data /app/logs
USER app

EXPOSE 8000 8501

# 默认启动 API；init / ui 由 compose 覆盖 command
CMD ["uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
