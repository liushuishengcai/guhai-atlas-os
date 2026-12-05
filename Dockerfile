# 股海星图开源版（Guhai Atlas OS）多阶段 Docker 镜像（支持 linux/amd64 与 linux/arm64）

# 1. 构建前端（现代浏览器包 + Chromium 81 兼容包）
FROM node:20-slim AS web-builder
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# 2. 安装 Python 3.12 依赖与工作区包
FROM python:3.12-slim AS py-builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
COPY packages/ ./packages/
RUN uv sync --frozen --no-dev --no-editable

# 3. 运行镜像
FROM python:3.12-slim AS runtime
WORKDIR /app

ENV TZ=Asia/Shanghai \
    PYTHONUTF8=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPENBLAS_NUM_THREADS=1 \
    ATLAS_OS_HOME=/data \
    ATLAS_OS_WEB_DIST=/app/web \
    ATLAS_OS_TRUST_LOCAL_NETS=172.16.0.0/12,192.168.65.0/24

COPY --from=py-builder /app/.venv /app/.venv
COPY --from=web-builder /src/web/dist /app/web
COPY LICENSE LICENSE-EXCEPTION.md ./

RUN mkdir -p /data

VOLUME ["/data"]
EXPOSE 17800

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:17800/api/v1/ping', timeout=3)"]

ENTRYPOINT ["/app/.venv/bin/python", "-m", "atlas_os"]
CMD ["run"]
