# 后端服务（FastAPI + uvicorn）。构建上下文是项目根目录：docker compose build 会自动使用。
ARG PYTHON_IMAGE=python:3.12-slim

# ---------- 第一阶段：从源码编译 LibreDWG 0.13.3（图纸自查读 DWG 用，第 6 步） ----------
# 源码包随仓库提供（deploy/vendor/，sha256 与官方 dist.sha256 一致），国内服务器不必访问 GitHub。
FROM ${PYTHON_IMAGE} AS libredwg
ARG APT_MIRROR=mirrors.aliyun.com
ARG LIBREDWG_VERSION=0.13.3
ARG LIBREDWG_SHA256=83f1f6e78a744777a481ff4520e4cef3f8ac4b2c1c25671077ca12fe81e8816e
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; fi \
 && apt-get update && apt-get install -y --no-install-recommends build-essential xz-utils \
 && rm -rf /var/lib/apt/lists/*
COPY deploy/vendor/libredwg-${LIBREDWG_VERSION}.tar.xz /tmp/libredwg.tar.xz
RUN echo "${LIBREDWG_SHA256}  /tmp/libredwg.tar.xz" | sha256sum -c - \
 && mkdir /tmp/src && tar -xJf /tmp/libredwg.tar.xz -C /tmp/src --strip-components=1 \
 && cd /tmp/src \
 && ./configure --prefix=/opt/libredwg --disable-bindings --disable-python --disable-werror \
 && make -j"$(nproc)" -C src && make -j"$(nproc)" -C programs \
 && make -C src install && make -C programs install \
 && /opt/libredwg/bin/dwgread --version

# ---------- 第二阶段：运行镜像 ----------
FROM ${PYTHON_IMAGE}
# 国内服务器默认用阿里云 pip 源；海外环境可在 .env 里把 PIP_INDEX_URL 改回 https://pypi.org/simple/
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
ENV PIP_INDEX_URL=${PIP_INDEX_URL} PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Shanghai
COPY --from=libredwg /opt/libredwg /opt/libredwg
ENV LIBREDWG_DIR=/opt/libredwg/bin LD_LIBRARY_PATH=/opt/libredwg/lib
WORKDIR /app
COPY requirements-app.txt .
RUN pip install --no-cache-dir -r requirements-app.txt
COPY agent agent
COPY retrieval retrieval
COPY drawing drawing
COPY scripts scripts
# 演示数据脚本只在本机使用，不放进部署镜像（.dockerignore 已排除，这里再删一次以防被绕过）
RUN rm -f /app/scripts/seed_demo.py
# 只包含清单和配方；用户生成的规范库位于挂载的数据卷。
COPY regulations regulations
COPY eval eval
COPY tests/devset/devset_v2.2.json tests/devset/devset_v2.2.json
ENV AGENT_DB=/data/agent.db DRAWING_UPLOAD_DIR=/data/drawing_uploads
VOLUME ["/data"]
EXPOSE 8000
# 必须单进程：每日额度闸门、并发限制、登录失败计数都在进程内（图纸处理另起子进程，不影响这一点）
CMD ["uvicorn", "agent.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
