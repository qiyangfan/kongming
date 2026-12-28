# 从仓库根目录构建，确保 packages/liannu 路径依赖位于构建上下文中。
# 构建:podman build -f infra/api.Dockerfile -t kongming-api:test .
# 基础镜像按 digest 固定(供应链);tag 仅作可读性,Dependabot docker 会同时更新两者。
# 解释器版本跟 dev/CI 一致(mise.toml 与 CI 均为 3.13),不跑未测试的 Python
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca AS deps
# liannu 路径依赖为 maturin 构建的 Rust 原生扩展(ADR-017):构建期需要 cargo 与 C 链接器;
# 产物是静态 .so,运行时镜像不带工具链
# hadolint ignore=DL3008
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       build-essential ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo
# rustup 安装脚本无版本化 URL,钉 toolchain 版本保证构建可复现;
# 升级需同步改 agent.Dockerfile(与本文件保持同版)。
# 1.98.1:liannu 3.0.2(PyPI sdist 源码构建)MSRV,1.85.0 编译失败(2026-12-28 CI 实证)
RUN curl -sSf https://sh.rustup.rs -o /tmp/rustup-init.sh \
    && sh /tmp/rustup-init.sh -y --no-modify-path --profile minimal --default-toolchain 1.98.1 \
    && rm -f /tmp/rustup-init.sh \
    && chmod -R a+w /usr/local/rustup /usr/local/cargo
ENV PATH="/usr/local/cargo/bin:${PATH}"
WORKDIR /app
# 路径依赖源(与 apps/api/pyproject.toml 的 ../../packages/liannu 对齐)
COPY packages/liannu/ packages/liannu/
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/
# --no-editable:path 依赖拷入 site-packages,运行时镜像不再需要源码树
WORKDIR /app/apps/api
RUN uv sync --frozen --no-dev --no-install-project --no-editable

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca
WORKDIR /app
# 基础镜像发布时的 Debian 包已有可修复漏洞(实测 7 CRITICAL/多项 HIGH),
# 构建期升到当前安全补丁;升级后的同构镜像 trivy 扫描为 0
# hadolint ignore=DL3005,DL3008
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       poppler-utils \
    && rm -rf /var/lib/apt/lists/*

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# 非 root 运行;审计归档默认写 var/,只给该目录授权
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid 10001 --home-dir /app app \
    && mkdir -p /app/apps/api/var && chown -R app:app /app/apps/api/var
USER 10001:10001
# 只取 .venv 与显式应用目录——不整目录 COPY apps/api,避开 var/ 与宿主机 .venv
COPY --from=deps /app/apps/api/.venv /app/apps/api/.venv
COPY apps/api/alembic apps/api/alembic
COPY apps/api/kongming apps/api/kongming
COPY apps/api/alembic.ini apps/api/pyproject.toml apps/api/
ENV PATH="/app/apps/api/.venv/bin:$PATH" \
    VIRTUAL_ENV="/app/apps/api/.venv"
WORKDIR /app/apps/api
EXPOSE 8000
# 反向代理部署时读取 X-Forwarded-For，使审计记录保留客户端地址；仅信任指定内网网段。
# --forwarded-allow-ips 的网段列表必须作为一个逗号分隔参数传入。
CMD ["uvicorn", "kongming.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16", "--ws-max-size", "262144"]
