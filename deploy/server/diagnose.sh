#!/usr/bin/env bash
# 筑查 ArchProof 诊断包收集脚本：收集系统环境、容器状态、最近日志、健康检查、自检输出与 .env 变量列表，
# 自动使用 .env 中非空值对全部文件脱敏后打包为 diagnose_<时间>.tar.gz。
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$PROJECT_DIR"

STAMP="$(date +%Y%m%d_%H%M%S)"
ARCHIVE_NAME="diagnose_${STAMP}.tar.gz"
ARCHIVE_PATH="${PROJECT_DIR}/${ARCHIVE_NAME}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
STAGE="${TMP_DIR}/diagnose_${STAMP}"
mkdir -p "$STAGE"

read_port() {
  local port="${WEB_PORT:-}"
  if [[ -z "$port" && -f "$PROJECT_DIR/.env" ]]; then
    port="$(python3 - "$PROJECT_DIR/.env" <<'PY' 2>/dev/null || true
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines():
    s = line.strip()
    if s and not s.startswith("#") and "=" in s:
        k, v = s.split("=", 1)
        if k.strip() == "WEB_PORT":
            print(v.strip().strip('"').strip("'"), end="")
            break
PY
)"
  fi
  printf '%s' "${port:-8088}"
}

PORT="$(read_port)"

echo "正在收集系统与容器诊断信息..."

# 1. 系统信息、内存、磁盘、Docker 版本
{
  echo "=== 时间 ==="
  date '+%F %T %Z'
  echo ""
  echo "=== 系统版本 ==="
  uname -a
  if [[ -r /etc/os-release ]]; then
    cat /etc/os-release
  fi
  echo ""
  echo "=== 内存 ==="
  free -h 2>/dev/null || head -n 5 /proc/meminfo
  echo ""
  echo "=== 磁盘 ==="
  df -h
  echo ""
  echo "=== Docker 版本 ==="
  docker --version 2>&1 || true
  docker compose version 2>&1 || true
} > "${STAGE}/system_info.txt"

# 2. docker compose ps
{
  echo "=== docker compose ps -a ==="
  docker compose ps -a 2>&1 || true
} > "${STAGE}/compose_ps.txt"

# 3. docker compose logs --tail 300 app web
{
  echo "=== docker compose logs --tail 300 app web ==="
  docker compose logs --tail 300 app web 2>&1 || true
} > "${STAGE}/compose_logs.txt"

# 4. /api/health
{
  echo "=== /api/health (port=${PORT}) ==="
  if curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/api/health" 2>/dev/null; then
    echo ""
  else
    echo "宿主机 127.0.0.1:${PORT} 不可达，尝试容器内检查："
    docker compose exec -T app python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=5).read().decode())" 2>&1 || true
  fi
} > "${STAGE}/health.txt"

# 5. selfcheck.py
{
  echo "=== scripts/selfcheck.py ==="
  docker compose exec -T app python scripts/selfcheck.py 2>&1 || true
} > "${STAGE}/selfcheck.txt"

# 6. .env 变量名列表（只收变量名，值一律不收；Key 类变量只记 已填/未填）
{
  echo "=== .env 变量名列表（已脱敏，不含任何值） ==="
  if [[ -f "$PROJECT_DIR/.env" ]]; then
    python3 - "$PROJECT_DIR/.env" <<'PY'
import re, sys
from pathlib import Path

key_re = re.compile(r"(?:KEY|TOKEN|SECRET|PASS|PWD)", re.I)
for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    k = k.strip()
    v = v.strip().strip('"').strip("'")
    if key_re.search(k):
        state = "已填" if v else "未填"
        print(f"{k}: {state}")
    else:
        print(k)
PY
  else
    echo ".env 文件不存在"
  fi
} > "${STAGE}/env_summary.txt"

# 7. 若有 setup 日志，附带最后 200 行便于定位构建失败
latest_setup_log="$(find "$PROJECT_DIR/logs" -maxdepth 1 -type f -name 'setup_*.log' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2- || true)"
if [[ -n "$latest_setup_log" && -f "$latest_setup_log" ]]; then
  {
    echo "=== $(basename "$latest_setup_log")（最后 200 行）==="
    tail -n 200 "$latest_setup_log"
  } > "${STAGE}/setup_log_tail.txt"
fi

# 8. 脱敏处理：用 .env 中全部非空敏感值与自定义非空值做替换脱敏，避免日志或输出中意外泄漏
python3 - "$PROJECT_DIR/.env" "$STAGE" <<'PY'
import re
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
stage_dir = Path(sys.argv[2])

# 常见无敏感性的标准配置值（避免把短数字 "1"、"5"、"8088" 或公开默认 URL 替换导致日志不可读）
SAFE_DEFAULTS = {
    "online", "local", "deepseek", "glm", "qwen",
    "deepseek-flash", "glm-5.3-flash", "qwen3.8-flash",
    "mirrors.aliyun.com", "deb.debian.org",
    "https://api.deepseek.com",
    "https://open.bigmodel.cn/api/paas/v4",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://registry.npmmirror.com",
    "https://www.mohurd.gov.cn/gongkai/fdzdgknr/bzgg/index.html",
    "python:3.12-slim", "node:22-alpine", "nginx:1.27-alpine",
    "Asia/Shanghai",
}
SECRET_NAME_RE = re.compile(r"(?:KEY|TOKEN|SECRET|PASS|PWD)", re.I)

secrets = set()
if env_path.is_file():
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1]
        if not v:
            continue
        if SECRET_NAME_RE.search(k):
            secrets.add(v)
        elif len(v) >= 6 and not v.isdigit() and v not in SAFE_DEFAULTS:
            secrets.add(v)

ordered_secrets = sorted(secrets, key=len, reverse=True)
token_patterns = [
    re.compile(r"\b(?:sk|dataset)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~-]{8,}"),
]

for file in stage_dir.rglob("*.txt"):
    text = file.read_text(encoding="utf-8", errors="replace")
    for sec in ordered_secrets:
        text = text.replace(sec, "[REDACTED]")
    for pat in token_patterns:
        text = pat.sub("[REDACTED]", text)
    file.write_text(text, encoding="utf-8")
PY

tar -czf "$ARCHIVE_PATH" -C "$TMP_DIR" "diagnose_${STAMP}"
chmod 600 "$ARCHIVE_PATH" 2>/dev/null || true

echo "诊断包已生成：${ARCHIVE_PATH}"
echo "已使用 .env 中的敏感值完成脱敏处理。"
echo "可以把这个文件发给项目开发者。"
