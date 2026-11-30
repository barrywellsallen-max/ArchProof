#!/usr/bin/env bash
# 云端开发环境初始化脚本（Linux）。说明见 docs/云端开发环境.md。
#
# 做四件事，可重复运行（已完成的步骤会跳过）：
#   1. Python 依赖：在项目根目录建 .venv，安装 requirements.txt；
#   2. 前端依赖：web/ 下 npm ci（不下载 Playwright 浏览器）；
#   3. LibreDWG：从 deploy/vendor/libredwg-0.13.3.tar.xz 编译（校验 sha256），设置 LIBREDWG_DIR；
#   4. Playwright：查找环境自带的 Chromium，写入 PLAYWRIGHT_CHROMIUM_PATH（找不到只提示，不下载）。
#
# 环境变量写入 ~/.bashrc 中的标记段；如果设置了 CLAUDE_ENV_FILE，同时写入该文件。
# 另在 tools/libredwg 建软链接指向编译结果（代码在未设 LIBREDWG_DIR 时的默认位置，tools/ 不入库）。
#
# 可选环境变量：
#   PYTHON            指定 Python 解释器（默认依次找 python3.12、python3）
#   LIBREDWG_PREFIX   LibreDWG 安装位置（默认 /opt/libredwg，不可写时用 ~/.local/libredwg）
#   PIP_INDEX_URL     pip 源（默认用环境自身的设置）
#   SKIP_WEB=1        跳过前端依赖；SKIP_LIBREDWG=1 跳过 LibreDWG 编译
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

LIBREDWG_VERSION=0.13.3
LIBREDWG_SHA256=83f1f6e78a744777a481ff4520e4cef3f8ac4b2c1c25671077ca12fe81e8816e   # 与 deploy/Dockerfile.app 一致
LIBREDWG_TARBALL="deploy/vendor/libredwg-${LIBREDWG_VERSION}.tar.xz"

say()  { printf '\n==> %s\n' "$*"; }
warn() { printf '[提示] %s\n' "$*" >&2; }
die()  { printf '[错误] %s\n' "$*" >&2; exit 1; }

SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi

apt_install() {   # 缺少系统包时才安装；没有 apt 或没有权限时给出提示后退出
  command -v apt-get >/dev/null 2>&1 || die "缺少 $*，且当前系统没有 apt-get，请手动安装"
  if [ "$(id -u)" -ne 0 ] && [ -z "$SUDO" ]; then die "缺少 $*，需要 root 或 sudo 才能安装"; fi
  echo "安装系统包：$*"
  $SUDO apt-get update -qq
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq --no-install-recommends "$@" >/dev/null
}

# ---------- 环境变量持久化 ----------
ENV_LINES=()
persist_env() {   # persist_env 名称 值
  export "$1=$2"
  ENV_LINES+=("export $1=\"$2\"")
}
write_env() {
  [ ${#ENV_LINES[@]} -eq 0 ] && return
  local begin="# >>> 建筑Agent cloud_setup >>>" end="# <<< 建筑Agent cloud_setup <<<"
  local rc="$HOME/.bashrc"
  touch "$rc"
  # 删除旧的标记段后重写，保证可重复运行
  sed -i "/^${begin}\$/,/^${end}\$/d" "$rc"
  { echo "$begin"; printf '%s\n' "${ENV_LINES[@]}"; echo "$end"; } >> "$rc"
  if [ -n "${CLAUDE_ENV_FILE:-}" ]; then printf '%s\n' "${ENV_LINES[@]}" >> "$CLAUDE_ENV_FILE"; fi
}

# ---------- 1. Python 依赖 ----------
say "1/4 Python 依赖"
if [ -z "${PYTHON:-}" ]; then
  for c in python3.12 python3; do
    if command -v "$c" >/dev/null 2>&1; then PYTHON="$c"; break; fi
  done
fi
[ -n "${PYTHON:-}" ] || die "找不到 Python 3（需要 3.12）"
PYVER="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
echo "使用 $PYTHON（$PYVER）"
[ "$PYVER" = "3.12" ] || warn "项目在 Python 3.12 上开发与部署，当前为 $PYVER，如安装失败请改用 3.12（PYTHON=python3.12）"
if [ ! -x .venv/bin/python ]; then
  "$PYTHON" -m venv .venv 2>/dev/null || { apt_install "python${PYVER}-venv"; "$PYTHON" -m venv .venv; }
fi
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python -c "import fastapi, ezdxf, numpy, fitz; print('Python 依赖就绪')"

# ---------- 2. 前端依赖 ----------
say "2/4 前端依赖（web/ npm ci）"
if [ "${SKIP_WEB:-0}" = "1" ]; then
  warn "SKIP_WEB=1，跳过"
else
  command -v node >/dev/null 2>&1 || die "找不到 Node.js（需要 20.19 以上，建议 22）"
  NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
  [ "$NODE_MAJOR" -ge 20 ] || die "Node.js 版本过低（$(node -v)），需要 20.19 以上"
  echo "Node.js $(node -v)，npm $(npm -v)"
  # 不下载 Playwright 浏览器：使用环境自带的 Chromium（见第 4 部分）
  (cd web && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --no-audit --no-fund)
fi

# ---------- 3. LibreDWG ----------
say "3/4 LibreDWG ${LIBREDWG_VERSION}"
if [ "${SKIP_LIBREDWG:-0}" = "1" ]; then
  warn "SKIP_LIBREDWG=1，跳过"
else
  PREFIX="${LIBREDWG_PREFIX:-/opt/libredwg}"
  if ! mkdir -p "$PREFIX" 2>/dev/null || [ ! -w "$PREFIX" ]; then PREFIX="$HOME/.local/libredwg"; mkdir -p "$PREFIX"; fi
  if [ -x "$PREFIX/bin/dwgread" ] && "$PREFIX/bin/dwgread" --version 2>&1 | grep -q "$LIBREDWG_VERSION"; then
    echo "已安装：$PREFIX（跳过编译）"
  else
    [ -f "$LIBREDWG_TARBALL" ] || die "找不到 $LIBREDWG_TARBALL"
    command -v cc >/dev/null 2>&1 && command -v make >/dev/null 2>&1 && command -v xz >/dev/null 2>&1 \
      || apt_install build-essential xz-utils
    echo "${LIBREDWG_SHA256}  ${LIBREDWG_TARBALL}" | sha256sum -c - || die "源码包 sha256 不符"
    BUILD="$(mktemp -d)"
    tar -xJf "$LIBREDWG_TARBALL" -C "$BUILD" --strip-components=1
    # 编译参数同 deploy/Dockerfile.app，另加 --disable-shared：命令行工具静态链接 libredwg，
    # 不依赖 LD_LIBRARY_PATH（云端会话不一定继承本脚本设置的环境变量）
    (cd "$BUILD" \
      && ./configure --prefix="$PREFIX" --disable-shared --disable-bindings --disable-python --disable-werror >/dev/null \
      && make -j"$(nproc)" -C src >/dev/null && make -j"$(nproc)" -C programs >/dev/null \
      && make -C src install >/dev/null && make -C programs install >/dev/null)
    rm -rf "$BUILD"
  fi
  persist_env LIBREDWG_DIR "$PREFIX/bin"
  # 代码默认位置（drawing/config.py：tools/libredwg），即使会话里没有带上环境变量也能找到
  mkdir -p tools
  if [ -d tools/libredwg ] && [ ! -L tools/libredwg ]; then
    warn "tools/libredwg 已是普通目录，不建软链接（以 LIBREDWG_DIR 为准）"
  else
    ln -sfn "$PREFIX/bin" tools/libredwg
  fi
  "$PREFIX/bin/dwgread" --version | head -1
  .venv/bin/python -c "from drawing import libredwg; assert libredwg.available(), 'LibreDWG 不可用'; print('drawing.libredwg 可用')"
fi

# ---------- 4. Playwright 使用环境自带的 Chromium ----------
say "4/4 Playwright 浏览器（不下载）"
CHROME="${PLAYWRIGHT_CHROMIUM_PATH:-}"
if [ -z "$CHROME" ]; then
  for c in chromium chromium-browser google-chrome-stable google-chrome; do
    if command -v "$c" >/dev/null 2>&1; then CHROME="$(command -v "$c")"; break; fi
  done
fi
if [ -z "$CHROME" ]; then   # 环境预装的 Playwright 浏览器缓存
  for d in "${PLAYWRIGHT_BROWSERS_PATH:-}" "$HOME/.cache/ms-playwright" /ms-playwright /opt/ms-playwright; do
    [ -n "$d" ] && [ -d "$d" ] || continue
    CHROME="$(ls -d "$d"/chromium-*/chrome-linux*/chrome 2>/dev/null | sort -V | tail -1 || true)"
    [ -n "$CHROME" ] && break
  done
fi
if [ -n "$CHROME" ] && [ -x "$CHROME" ]; then
  persist_env PLAYWRIGHT_CHROMIUM_PATH "$CHROME"
  echo "Chromium：$CHROME（$("$CHROME" --version 2>/dev/null || echo 版本未知)）"
else
  warn "没有找到环境自带的 Chromium：前端 e2e 暂不可用。安装系统 chromium 后重跑本脚本，或设置 PLAYWRIGHT_CHROMIUM_PATH"
fi

write_env
say "完成。新开的终端会自动带上环境变量；当前终端请执行：source ~/.bashrc"
echo "单元测试：.venv/bin/python -m unittest discover -s tests/unit -t ."
echo "前端 e2e：cd web && npm run test:e2e"
