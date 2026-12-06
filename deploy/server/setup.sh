#!/usr/bin/env bash
# 筑查 ArchProof 服务器一键部署脚本（支持重复运行，兼容 Ubuntu 22.04 / 24.04 与 Alibaba Cloud Linux 3）。
# 用法：在项目根目录或 deploy/server 目录下以 root 运行：bash deploy/server/setup.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$PROJECT_DIR"

BACKUP_DIR="${ARCHPROOF_BACKUP_DIR:-/root/archproof-backup}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-1200}"
GLM_DEFAULT_BASE_URL="https://open.bigmodel.cn/api/paas/v4"

step() {
  printf '\n==> %s\n' "$1"
}

info() {
  printf '    %s\n' "$1"
}

warn() {
  printf '  [警告] %s\n' "$1" >&2
}

fail() {
  printf '  [错误] %s\n' "$1" >&2
  exit 1
}

has_systemd() {
  [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1
}

is_container_env() {
  [[ -f /.dockerenv ]]
}

# 读取 .env 中的某个键（不执行文件，避免特殊字符被 shell 展开）
read_dotenv_value() {
  local key="$1"
  local file="${2:-$PROJECT_DIR/.env}"
  python3 - "$file" "$key" <<'PY'
import sys
from pathlib import Path

path, target = Path(sys.argv[1]), sys.argv[2]
if not path.is_file():
    sys.exit(0)
for line in path.read_text(encoding="utf-8-sig").splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    if k.strip() == target:
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        print(val, end="")
        sys.exit(0)
PY
}

# 安全写入或更新 .env 中的键值对（不打印值，不走 sed 转义）
set_dotenv_value() {
  local key="$1"
  local value="$2"
  local file="${3:-$PROJECT_DIR/.env}"
  ENV_UPDATE_KEY="$key" ENV_UPDATE_VAL="$value" python3 - "$file" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
key = os.environ["ENV_UPDATE_KEY"]
val = os.environ["ENV_UPDATE_VAL"]
lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
out = []
replaced = False
for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in stripped:
        k, _ = stripped.split("=", 1)
        if k.strip() == key:
            out.append(f"{key}={val}")
            replaced = True
            continue
    out.append(line)
if not replaced:
    out.append(f"{key}={val}")
path.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
}

ensure_base_tools() {
  local need=()
  command -v curl >/dev/null 2>&1 || need+=(curl)
  command -v python3 >/dev/null 2>&1 || need+=(python3)
  if (( ${#need[@]} == 0 )); then
    return 0
  fi
  info "正在补充基础工具：${need[*]}"
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq >/dev/null
    apt-get install -y -qq "${need[@]}" ca-certificates >/dev/null
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q "${need[@]}" ca-certificates >/dev/null
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q "${need[@]}" ca-certificates >/dev/null
  else
    fail "缺少必要命令（${need[*]}），且未找到 apt-get / dnf / yum。"
  fi
}

check_os() {
  [[ -r /etc/os-release ]] || fail "无法读取 /etc/os-release，无法识别操作系统。"
  local os_id="" version_id="" pretty=""
  # shellcheck disable=SC1091
  source /etc/os-release
  os_id="${ID:-}"
  version_id="${VERSION_ID:-}"
  pretty="${PRETTY_NAME:-$os_id $version_id}"
  case "$os_id" in
    ubuntu)
      if [[ "$version_id" != "22.04" && "$version_id" != "24.04" ]]; then
        fail "当前系统为 ${pretty}，仅支持 Ubuntu 22.04 / 24.04 或 Alibaba Cloud Linux 3。"
      fi
      ;;
    alinux)
      if [[ "$version_id" != 3* ]]; then
        fail "当前系统为 ${pretty}，仅支持 Ubuntu 22.04 / 24.04 或 Alibaba Cloud Linux 3。"
      fi
      ;;
    *)
      fail "当前系统为 ${pretty}，仅支持 Ubuntu 22.04 / 24.04 或 Alibaba Cloud Linux 3。"
      ;;
  esac
  info "[通过] 操作系统：${pretty}"
}

read_meminfo_kb() {
  local field="$1"
  local meminfo_file="${ARCHPROOF_MEMINFO_FILE:-/proc/meminfo}"
  local val=""
  val="$(awk -v key="$field" '$1 == (key ":") {print $2; exit}' "$meminfo_file" 2>/dev/null || true)"
  printf '%s' "${val:-0}"
}

is_swap_active() {
  local swap_file="$1"
  local swaps_file="${ARCHPROOF_SWAPS_FILE:-/proc/swaps}"
  [[ -r "$swaps_file" ]] || return 1
  awk -v f="$swap_file" 'NR > 1 && $1 == f {found=1; exit} END {exit !found}' "$swaps_file"
}

check_resources() {
  local mem_kb swap_kb disk_kb mem_gb swap_gb disk_gb
  mem_kb="$(read_meminfo_kb "MemTotal")"
  swap_kb="$(read_meminfo_kb "SwapTotal")"
  disk_kb="$(df -Pk "$PROJECT_DIR" | awk 'NR==2 {print $4}' 2>/dev/null || echo 0)"
  disk_kb="${disk_kb:-0}"
  mem_gb="$(awk -v k="$mem_kb" 'BEGIN {printf "%.1f", k / 1048576}')"
  swap_gb="$(awk -v k="$swap_kb" 'BEGIN {printf "%.1f", k / 1048576}')"
  disk_gb="$(awk -v k="$disk_kb" 'BEGIN {printf "%.1f", k / 1048576}')"

  if (( mem_kb > 0 && mem_kb < 3670016 )); then
    if (( swap_kb >= 1992294 )); then
      info "[通过] 物理内存约 ${mem_gb} GB，已有约 ${swap_gb} GB 虚拟内存（swap）"
    else
      info "[提示] 当前物理内存约 ${mem_gb} GB（低于 3.5 GB），接下来将引导添加虚拟内存（swap）以平稳完成构建与大图纸检查"
    fi
  else
    info "[通过] 内存：约 ${mem_gb} GB"
  fi

  if (( disk_kb > 0 && disk_kb < 15728640 )); then
    warn "当前磁盘可用空间约 ${disk_gb} GB（低于建议的 15 GB），构建镜像与运行后可能空间紧张。"
  else
    info "[通过] 磁盘可用空间：约 ${disk_gb} GB"
  fi
}

ensure_fstab_swap_entry() {
  local swap_file="$1"
  local fstab_file="${2:-/etc/fstab}"
  mkdir -p "$(dirname "$fstab_file")"
  [[ -f "$fstab_file" ]] || : > "$fstab_file"

  if awk -v f="$swap_file" '$1 == f && $1 !~ /^#/ {found=1; exit} END {exit !found}' "$fstab_file" 2>/dev/null; then
    info "[跳过] ${fstab_file} 已包含 ${swap_file} 挂载项，不重复写入"
    return 0
  fi

  if [[ -s "$fstab_file" ]] && [[ -n "$(tail -c 1 "$fstab_file" 2>/dev/null || true)" ]]; then
    printf '\n' >> "$fstab_file"
  fi
  printf '%s none swap sw 0 0\n' "$swap_file" >> "$fstab_file"
  info "[通过] 已将 ${swap_file} 写入 ${fstab_file}（开机自动启用）"
}

configure_swappiness() {
  local sysctl_file="${1:-/etc/sysctl.d/99-archproof-swap.conf}"
  mkdir -p "$(dirname "$sysctl_file")"
  cat > "$sysctl_file" <<'EOF'
# 筑查 ArchProof：优先保留物理内存中的常用数据，仅在内存高峰时使用虚拟内存
vm.swappiness=10
EOF
  if command -v sysctl >/dev/null 2>&1; then
    sysctl -w vm.swappiness=10 >/dev/null 2>&1 || sysctl -p "$sysctl_file" >/dev/null 2>&1 || true
  fi
  info "[通过] 已设置 vm.swappiness=10（${sysctl_file}）"
}

create_and_enable_swap() {
  local swap_file="${1:-${ARCHPROOF_SWAP_FILE:-/swapfile}}"
  local fstab_file="${2:-${ARCHPROOF_FSTAB_FILE:-/etc/fstab}}"
  local sysctl_file="${3:-${ARCHPROOF_SYSCTL_FILE:-/etc/sysctl.d/99-archproof-swap.conf}}"

  if is_swap_active "$swap_file"; then
    info "[跳过] ${swap_file} 已处于启用状态"
    ensure_fstab_swap_entry "$swap_file" "$fstab_file"
    configure_swappiness "$sysctl_file"
    return 0
  fi

  local swap_parent disk_kb disk_gb swap_gb
  swap_parent="$(dirname "$swap_file")"
  mkdir -p "$swap_parent"
  disk_kb="$(df -Pk "$swap_parent" | awk 'NR==2 {print $4}' 2>/dev/null || echo 0)"
  disk_kb="${disk_kb:-0}"
  disk_gb="$(awk -v k="$disk_kb" 'BEGIN {printf "%.1f", k / 1048576}')"

  if (( disk_kb > 0 && disk_kb < 3145728 )); then
    warn "当前磁盘可用空间仅约 ${disk_gb} GB（不足 3 GB），跳过创建虚拟内存以免占满磁盘。"
    return 1
  elif (( disk_kb > 0 && disk_kb < 10485760 )); then
    swap_gb=2
    info "当前磁盘可用空间约 ${disk_gb} GB（低于 10 GB），改为添加 2 GB 虚拟内存以预留足够磁盘空间。"
  else
    swap_gb=4
  fi

  if [[ -L "$swap_file" || -d "$swap_file" ]]; then
    warn "${swap_file} 不是普通文件，跳过创建虚拟内存。"
    return 1
  fi
  if [[ -f "$swap_file" ]]; then
    rm -f "$swap_file"
  fi

  info "正在创建 ${swap_gb} GB 虚拟内存文件 ${swap_file}..."
  local created_by=""
  if command -v fallocate >/dev/null 2>&1 && fallocate -l "${swap_gb}G" "$swap_file" 2>/dev/null; then
    created_by="fallocate"
  else
    rm -f "$swap_file"
    info "fallocate 不可用或当前文件系统不支持，改用 dd 创建 ${swap_gb} GB 虚拟内存文件（可能需要几十秒）..."
    if ! dd if=/dev/zero of="$swap_file" bs=1M count="$((swap_gb * 1024))" status=none; then
      rm -f "$swap_file"
      warn "创建 ${swap_file} 失败，请检查磁盘空间与权限。"
      return 1
    fi
    created_by="dd"
  fi

  chmod 600 "$swap_file"
  if ! mkswap "$swap_file" >/dev/null; then
    rm -f "$swap_file"
    warn "格式化虚拟内存文件 ${swap_file} 失败。"
    return 1
  fi

  if ! swapon "$swap_file" 2>/dev/null; then
    if [[ "$created_by" == "fallocate" ]]; then
      info "fallocate 创建的文件无法直接启用 swap，改用 dd 重新创建..."
      rm -f "$swap_file"
      if dd if=/dev/zero of="$swap_file" bs=1M count="$((swap_gb * 1024))" status=none \
        && chmod 600 "$swap_file" \
        && mkswap "$swap_file" >/dev/null \
        && swapon "$swap_file" 2>/dev/null; then
        :
      else
        rm -f "$swap_file"
        warn "启用虚拟内存失败（可能受容器或文件系统限制），已清理 ${swap_file}。"
        return 1
      fi
    else
      rm -f "$swap_file"
      warn "启用虚拟内存失败（可能受容器或文件系统限制），已清理 ${swap_file}。"
      return 1
    fi
  fi

  ensure_fstab_swap_entry "$swap_file" "$fstab_file"
  configure_swappiness "$sysctl_file"
  local new_swap_kb new_swap_gb
  new_swap_kb="$(read_meminfo_kb "SwapTotal")"
  new_swap_gb="$(awk -v k="$new_swap_kb" 'BEGIN {printf "%.1f", k / 1048576}')"
  info "[通过] 已启用虚拟内存 ${swap_file}（${swap_gb} GB，当前系统 swap 总量约 ${new_swap_gb} GB）"
}

ensure_swap() {
  local swap_file="${ARCHPROOF_SWAP_FILE:-/swapfile}"
  local fstab_file="${ARCHPROOF_FSTAB_FILE:-/etc/fstab}"
  local sysctl_file="${ARCHPROOF_SYSCTL_FILE:-/etc/sysctl.d/99-archproof-swap.conf}"
  local mem_kb swap_kb swap_gb
  mem_kb="$(read_meminfo_kb "MemTotal")"
  swap_kb="$(read_meminfo_kb "SwapTotal")"
  swap_gb="$(awk -v k="$swap_kb" 'BEGIN {printf "%.1f", k / 1048576}')"

  # 物理内存 >= 3.5 GB 时无需额外创建 swap
  if (( mem_kb == 0 || mem_kb >= 3670016 )); then
    return 0
  fi

  # 已有 >= 2 GB swap 时跳过（按 1.9 GiB 判定，兼容 2G swapfile 扣除页头后的 SwapTotal）
  if (( swap_kb >= 1992294 )); then
    info "[跳过] 当前已有约 ${swap_gb} GB 虚拟内存（swap），无需重复添加"
    return 0
  fi

  if is_swap_active "$swap_file"; then
    info "[跳过] ${swap_file} 已启用，跳过重建"
    ensure_fstab_swap_entry "$swap_file" "$fstab_file"
    configure_swappiness "$sysctl_file"
    return 0
  fi

  # 容器测试环境（无权限 / 无 systemd）跳过并说明
  if is_container_env || ! has_systemd; then
    info "[跳过] 当前为容器或无 systemd 环境（无权调整内核虚拟内存），跳过自动添加；实际阿里云服务器运行本脚本时会自动引导添加"
    return 0
  fi

  local ans=""
  read -r -p "服务器内存较小，是否自动添加 4 GB 虚拟内存（推荐，回车即添加）？[Y/n] " ans || true
  ans="$(printf '%s' "$ans" | xargs)"
  if [[ -n "$ans" && ! "$ans" =~ ^[Yy]$ ]]; then
    warn "已跳过添加虚拟内存；首次构建或检查大图纸时可能因内存不足失败，可随时重新运行本脚本添加。"
    return 0
  fi

  if ! create_and_enable_swap "$swap_file" "$fstab_file" "$sysctl_file"; then
    warn "自动添加虚拟内存未成功，将继续执行后续部署步骤；若构建时因内存不足退出，请排查权限或磁盘后重试。"
  fi
  return 0
}

check_library_bundle() {
  local reg_dir="$PROJECT_DIR/data/regulations"
  local missing=()
  [[ -f "$reg_dir/规范库/规范清单.json" ]] || missing+=("规范库/规范清单.json")
  [[ -f "$reg_dir/规范库/替代对照表.json" ]] || missing+=("规范库/替代对照表.json")
  [[ -f "$reg_dir/build/原文校对库_合并.txt" ]] || missing+=("build/原文校对库_合并.txt")
  [[ -f "$reg_dir/build/data/chunks.json" ]] || missing+=("build/data/chunks.json")
  if ! compgen -G "$reg_dir/build/data/child_vectors*.npy" >/dev/null 2>&1; then
    missing+=("build/data/child_vectors*.npy")
  fi
  if (( ${#missing[@]} > 0 )); then
    fail "部署包不完整：data/regulations/ 缺少 ${missing[*]}。请确认已将完整部署包解压到当前目录。"
  fi
  local books
  books="$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1], encoding="utf-8"))))' "$reg_dir/规范库/规范清单.json" 2>/dev/null || echo "?")"
  info "[通过] 规范库完整（共 ${books} 本规范与检索索引）"
}

install_demo_pack() {
  local src="$PROJECT_DIR/deploy/server/demo_pack"
  local dst="$PROJECT_DIR/data/demo_pack"
  if [[ ! -d "$src" ]]; then
    info "[跳过] 当前部署包未包含示例数据包"
    return 0
  fi
  if [[ ! -f "$src/manifest.json" || ! -f "$src/data.json" ]]; then
    fail "部署包中的示例数据包不完整：缺少 manifest.json 或 data.json"
  fi
  mkdir -p "$PROJECT_DIR/data"
  local tmp="$PROJECT_DIR/data/.demo_pack.tmp.$$"
  rm -rf "$tmp"
  cp -a "$src" "$tmp"
  rm -rf "$dst"
  mv "$tmp" "$dst"
  info "[通过] 已将示例数据包放置到 ${dst}（已存在时替换为包内版本，未改动用户数据库与图纸）"
}

is_port_in_use() {
  local port="$1"
  python3 - "$port" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("0.0.0.0", port))
except OSError:
    sys.exit(0)
finally:
    s.close()
sys.exit(1)
PY
}

is_our_web_using_port() {
  local port="$1"
  command -v docker >/dev/null 2>&1 || return 1
  local mapped=""
  mapped="$(docker compose port web 80 2>/dev/null || true)"
  [[ "$mapped" == *":${port}" ]]
}

check_port_available() {
  local port="$1"
  if is_port_in_use "$port"; then
    if is_our_web_using_port "$port"; then
      info "[通过] 端口 ${port} 正由当前服务使用，重建后将继续使用该端口"
      return 0
    fi
    return 1
  fi
  info "[通过] 端口 ${port} 可用"
  return 0
}

install_or_check_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    info "[跳过] 已安装 $(docker --version) 与 $(docker compose version)"
  else
    info "未检测到 Docker 或 Docker Compose，正在通过阿里云镜像源安装..."
    curl -fsSL https://get.docker.com | bash -s docker --mirror Aliyun
    if has_systemd; then
      systemctl enable --now docker
    fi
    command -v docker >/dev/null 2>&1 || fail "Docker 安装后仍不可用，请检查安装输出。"
    docker compose version >/dev/null 2>&1 || fail "Docker Compose 插件不可用，请检查 Docker 安装。"
    info "[通过] Docker 安装完成：$(docker --version)"
  fi

  if has_systemd && ! docker info >/dev/null 2>&1; then
    systemctl enable --now docker
  fi
  docker info >/dev/null 2>&1 || fail "无法连接 Docker 守护进程，请检查 Docker 服务状态（systemctl status docker）。"
}

configure_mirror() {
  local daemon_json="/etc/docker/daemon.json"
  local existing=""
  if [[ -f "$daemon_json" ]]; then
    existing="$(python3 - "$daemon_json" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    m = d.get("registry-mirrors") or []
    if isinstance(m, list) and m:
        print(", ".join(str(x) for x in m))
except Exception:
    pass
PY
)"
  fi

  local prompt_msg
  if [[ -n "$existing" ]]; then
    info "当前已配置 Docker 镜像加速器：${existing}"
    prompt_msg="如需更换请输入新的阿里云镜像加速器地址，直接回车保持不变："
  else
    prompt_msg="请输入阿里云镜像加速器地址（形如 https://xxxxxx.mirror.aliyuncs.com ，可直接回车跳过）："
  fi

  local mirror_url=""
  read -r -p "$prompt_msg" mirror_url || true
  mirror_url="$(printf '%s' "$mirror_url" | xargs)"
  if [[ -z "$mirror_url" ]]; then
    info "[跳过] 未修改 Docker 镜像加速器"
    return 0
  fi
  if [[ ! "$mirror_url" =~ ^https?://[^[:space:]]+$ ]]; then
    fail "镜像加速器地址格式无效（应以 http:// 或 https:// 开头且不含空格）：${mirror_url}"
  fi

  mkdir -p /etc/docker
  if [[ -f "$daemon_json" ]]; then
    local bak
    bak="${daemon_json}.bak.$(date +%Y%m%d_%H%M%S)"
    cp -f "$daemon_json" "$bak"
    info "已备份原有配置到 ${bak}"
  fi

  MIRROR_URL="$mirror_url" python3 - "$daemon_json" <<'PY'
import json, os, sys
from pathlib import Path

path = Path(sys.argv[1])
mirror = os.environ["MIRROR_URL"]
data = {}
if path.is_file():
    raw = path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise SystemExit("原有 /etc/docker/daemon.json 不是 JSON 对象，请手动检查后重试。")
mirrors = data.get("registry-mirrors")
if not isinstance(mirrors, list):
    mirrors = []
mirrors = [mirror] + [m for m in mirrors if m != mirror]
data["registry-mirrors"] = mirrors
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

  if has_systemd; then
    systemctl daemon-reload
    systemctl restart docker
    info "[通过] 已写入镜像加速器并重启 Docker"
  else
    info "[通过] 已写入 ${daemon_json}（当前为容器环境无 systemd，跳过重启 Docker 服务）"
  fi
}

prompt_secret_key() {
  local var_name="$1"
  local label="$2"
  local val=""
  while true; do
    read -r -s -p "请粘贴 ${label}（${var_name}，输入时不显示字符）：" val || true
    printf '\n'
    if [[ -z "$val" ]]; then
      warn "${var_name} 不能为空，请重新输入。"
      continue
    fi
    if [[ "$val" =~ [[:space:]] ]]; then
      warn "${var_name} 不能包含空格或制表符，请重新输入。"
      continue
    fi
    break
  done
  printf -v "$var_name" '%s' "$val"
}

validate_existing_env() {
  local env_file="$PROJECT_DIR/.env"
  chmod 600 "$env_file"

  local glm_key deepseek_key glm_url app_mode
  glm_key="$(read_dotenv_value "GLM_API_KEY" "$env_file")"
  deepseek_key="$(read_dotenv_value "DEEPSEEK_API_KEY" "$env_file")"
  glm_url="$(read_dotenv_value "GLM_BASE_URL" "$env_file")"
  app_mode="$(read_dotenv_value "APP_MODE" "$env_file")"

  [[ -n "$glm_key" && ! "$glm_key" =~ [[:space:]] ]] || fail ".env 中 GLM_API_KEY 未填写或包含空格，请补全后重新运行。"
  [[ -n "$deepseek_key" && ! "$deepseek_key" =~ [[:space:]] ]] || fail ".env 中 DEEPSEEK_API_KEY 未填写或包含空格，请补全后重新运行。"
  [[ -n "$glm_url" ]] || fail ".env 中 GLM_BASE_URL 为空（可填 ${GLM_DEFAULT_BASE_URL}），请补全后重新运行。"
  if [[ "$app_mode" == "local" ]]; then
    fail ".env 中 APP_MODE=local（本地模式），服务器部署请改为 APP_MODE=online。"
  fi

  local dev_switch val
  for dev_switch in DRAWING_DAILY_LIMIT DRAWING_REVISE_QUOTA DRAWING_RETENTION_HOURS DRAWING_RESULT_RETENTION_DAYS; do
    val="$(read_dotenv_value "$dev_switch" "$env_file")"
    if [[ -n "$val" ]]; then
      if [[ ! "$val" =~ ^[0-9]+$ ]] || (( val <= 0 )); then
        fail ".env 中开发期开关误设：${dev_switch}=${val}（正式上线必须大于 0 或删除该行使用上线默认值）。请修改 .env 后重新运行。"
      fi
    fi
  done
  info "[通过] 已有 .env 检查通过（保留原文件不覆盖，权限 600）"
}

configure_env() {
  local env_file="$PROJECT_DIR/.env"
  local example_file="$PROJECT_DIR/.env.example"
  local target_port=""

  if [[ -f "$env_file" ]]; then
    info "[跳过] 检测到已有 .env，不覆盖现有配置"
    validate_existing_env
    target_port="${WEB_PORT:-$(read_dotenv_value "WEB_PORT" "$env_file")}"
    target_port="${target_port:-8088}"
    if ! check_port_available "$target_port"; then
      fail "端口 ${target_port} 已被其他程序占用，请释放该端口或在 .env 中修改 WEB_PORT。"
    fi
    TARGET_PORT="$target_port"
    return 0
  fi

  [[ -f "$example_file" ]] || fail "缺少 .env.example，部署包不完整。"

  local default_port="${WEB_PORT:-8088}"
  local input_port=""
  while true; do
    read -r -p "请输入对外访问端口（直接回车使用默认 ${default_port}，阿里云未备案勿用 80/443/8080/8443）：" input_port || true
    input_port="$(printf '%s' "$input_port" | xargs)"
    target_port="${input_port:-$default_port}"
    if [[ ! "$target_port" =~ ^[0-9]+$ ]] || (( target_port < 1 || target_port > 65535 )); then
      warn "端口号必须是 1–65535 之间的数字。"
      continue
    fi
    if ! check_port_available "$target_port"; then
      warn "端口 ${target_port} 已被其他程序占用，请换一个端口。"
      continue
    fi
    break
  done

  local GLM_API_KEY="" DEEPSEEK_API_KEY=""
  prompt_secret_key "GLM_API_KEY" "智谱 GLM 的 API Key"
  prompt_secret_key "DEEPSEEK_API_KEY" "DeepSeek 的 API Key"

  cp "$example_file" "$env_file"
  chmod 600 "$env_file"
  set_dotenv_value "APP_MODE" "online" "$env_file"
  set_dotenv_value "WEB_PORT" "$target_port" "$env_file"
  set_dotenv_value "GLM_API_KEY" "$GLM_API_KEY" "$env_file"
  if [[ -z "$(read_dotenv_value "GLM_BASE_URL" "$env_file")" ]]; then
    set_dotenv_value "GLM_BASE_URL" "$GLM_DEFAULT_BASE_URL" "$env_file"
  fi
  set_dotenv_value "DEEPSEEK_API_KEY" "$DEEPSEEK_API_KEY" "$env_file"

  TARGET_PORT="$target_port"
  info "[通过] 已生成 .env（权限 600，对外端口 ${TARGET_PORT}）"
}

check_health_once() {
  local port="$1"
  local body=""
  if body="$(curl -fsS --max-time 5 "http://127.0.0.1:${port}/api/health" 2>/dev/null)"; then
    :
  elif is_container_env; then
    # 在挂载宿主 Docker socket 的模拟容器内，服务端口映射在宿主机上，改由容器内探测后端健康状态并确认 web 运行中
    local web_id=""
    web_id="$(docker compose ps --status running -q web 2>/dev/null || true)"
    [[ -n "$web_id" ]] || return 1
    body="$(docker compose exec -T app python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=5).read().decode())" 2>/dev/null || true)"
  fi
  [[ -n "$body" ]] || return 1
  python3 - "$body" <<'PY' >/dev/null 2>&1
import json, sys
d = json.loads(sys.argv[1])
assert d.get("status") == "ok"
PY
}

build_and_start() {
  mkdir -p "$PROJECT_DIR/logs" "$PROJECT_DIR/data"
  local setup_log
  setup_log="$PROJECT_DIR/logs/setup_$(date +%Y%m%d_%H%M%S).log"
  info "正在构建镜像并启动容器（首次约需 10–20 分钟，需要下载基础镜像、编译 LibreDWG 并构建前端）..."
  info "完整构建日志保存在：${setup_log}"

  # 若环境变量覆盖了端口，透传给 compose
  export WEB_PORT="$TARGET_PORT"
  docker compose up -d --build >"$setup_log" 2>&1 &
  local build_pid=$!
  local elapsed=0
  while kill -0 "$build_pid" 2>/dev/null; do
    sleep 10
    elapsed=$((elapsed + 10))
    if (( elapsed % 30 == 0 )); then
      info "仍在构建/启动中（已用时 ${elapsed} 秒）..."
    fi
  done
  local rc=0
  wait "$build_pid" || rc=$?
  if (( rc != 0 )); then
    warn "容器构建或启动失败（退出码 ${rc}），最后 30 行日志如下："
    tail -n 30 "$setup_log" >&2 || true
    fail "请查看完整日志 ${setup_log}，或运行 bash deploy/server/diagnose.sh 收集诊断包。"
  fi
  info "[通过] 容器已启动，正在等待后端服务就绪（最多等待 ${HEALTH_TIMEOUT_S} 秒）..."

  local waited=0
  while (( waited < HEALTH_TIMEOUT_S )); do
    if check_health_once "$TARGET_PORT"; then
      info "[通过] /api/health 健康检查正常"
      return 0
    fi
    sleep 5
    waited=$((waited + 5))
    if (( waited % 30 == 0 )); then
      info "等待服务就绪中（${waited}/${HEALTH_TIMEOUT_S} 秒）..."
    fi
  done

  warn "等待 /api/health 超时（${HEALTH_TIMEOUT_S} 秒）。"
  warn "请依次运行以下命令排查："
  warn "  1) docker compose ps"
  warn "  2) docker compose logs --tail 100 app web"
  warn "  3) bash deploy/server/diagnose.sh"
  exit 1
}

run_selfcheck() {
  info "正在运行部署自检（不调用外部模型、不产生费用）..."
  if docker compose exec -T app python scripts/selfcheck.py; then
    info "[通过] 部署自检全部通过"
  else
    fail "部署自检未通过，请查看上方失败项并运行 bash deploy/server/diagnose.sh 排查。"
  fi
}

setup_backup_cron() {
  local backup_script="$PROJECT_DIR/deploy/server/backup.sh"
  chmod +x "$backup_script" 2>/dev/null || true

  local existing_cron=""
  existing_cron="$(crontab -l 2>/dev/null || true)"
  if [[ "$existing_cron" == *"# archproof-daily-backup"* ]]; then
    info "[跳过] 已配置每日自动备份任务（备份目录：${BACKUP_DIR}）"
    return 0
  fi

  local ans=""
  read -r -p "是否安装每日自动备份（每天凌晨 3:00 备份数据库到 ${BACKUP_DIR}，保留最近 14 份）？[Y/n] " ans || true
  ans="$(printf '%s' "$ans" | xargs)"
  if [[ -n "$ans" && ! "$ans" =~ ^[Yy]$ ]]; then
    info "[跳过] 未安装自动备份（以后可随时再次运行本脚本开启）"
    return 0
  fi

  if ! command -v crontab >/dev/null 2>&1; then
    info "未检测到 crontab，正在安装 cron..."
    if command -v apt-get >/dev/null 2>&1; then
      DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null && apt-get install -y -qq cron >/dev/null
      if has_systemd; then systemctl enable --now cron >/dev/null 2>&1 || true; fi
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y -q cronie >/dev/null
      if has_systemd; then systemctl enable --now crond >/dev/null 2>&1 || true; fi
    elif command -v yum >/dev/null 2>&1; then
      yum install -y -q cronie >/dev/null
      if has_systemd; then systemctl enable --now crond >/dev/null 2>&1 || true; fi
    fi
  fi

  if ! command -v crontab >/dev/null 2>&1; then
    warn "未能安装 crontab，跳过自动备份安装；可手动执行 bash deploy/server/backup.sh 进行备份。"
    return 0
  fi

  mkdir -p "$BACKUP_DIR"
  local cron_line="0 3 * * * ARCHPROOF_BACKUP_DIR=${BACKUP_DIR} /bin/bash \"${backup_script}\" # archproof-daily-backup"
  {
    printf '%s\n' "$existing_cron" | grep -v '# archproof-daily-backup' || true
    printf '%s\n' "$cron_line"
  } | awk 'NF' | crontab -
  info "[通过] 已安装每日凌晨 3:00 自动备份（备份目录：${BACKUP_DIR}，保留最近 14 份）"
}

detect_public_ip() {
  local ip=""
  ip="$(curl -fsS --connect-timeout 2 --max-time 3 http://100.100.100.200/latest/meta-data/eipv4 2>/dev/null || true)"
  if [[ -z "$ip" ]]; then
    ip="$(curl -fsS --connect-timeout 2 --max-time 3 http://100.100.100.200/latest/meta-data/public-ipv4 2>/dev/null || true)"
  fi
  printf '%s' "$ip"
}

print_summary() {
  local public_ip display_ip
  public_ip="$(detect_public_ip)"
  if [[ -n "$public_ip" ]]; then
    display_ip="$public_ip"
  else
    display_ip="<服务器公网IP>"
  fi

  printf '\n==================================================\n'
  printf '筑查 ArchProof 部署完成！\n'
  printf '==================================================\n'
  if [[ -z "$public_ip" ]]; then
    printf '公网 IP 未能自动获取，请在阿里云轻量应用服务器控制台的实例卡片查看公网 IP（ECS 请在实例列表查看）。\n'
  fi
  printf '1. 访问地址：  http://%s:%s\n' "$display_ip" "$TARGET_PORT"
  printf '2. 管理后台：  http://%s:%s/admin\n' "$display_ip" "$TARGET_PORT"
  printf '3. 防火墙提醒：请确认已在阿里云轻量应用服务器「防火墙」放行 TCP 端口 %s（ECS 请在「安全组 -> 入方向」放行）\n' "$TARGET_PORT"
  printf '4. 创建主管理员（首次上线前必做）：\n'
  printf '     cd %s && bash create_admin.sh\n' "$PROJECT_DIR"
  printf '5. 如遇异常需要排查，收集诊断包命令：\n'
  printf '     cd %s && bash deploy/server/diagnose.sh\n' "$PROJECT_DIR"
  printf '==================================================\n'
}

main() {
  if [[ "$(id -u)" -ne 0 ]]; then
    fail "请使用 root 权限运行本脚本（例如：sudo bash deploy/server/setup.sh）。"
  fi

  TARGET_PORT=""
  step "1/7 检查操作系统与基础环境"
  check_os
  ensure_base_tools
  check_resources
  ensure_swap

  step "2/7 检查规范库部署文件"
  check_library_bundle
  install_demo_pack

  step "3/7 检查并安装 Docker"
  install_or_check_docker
  configure_mirror

  step "4/7 配置环境变量（.env）"
  configure_env

  step "5/7 构建并启动服务"
  build_and_start

  step "6/7 运行部署自检"
  run_selfcheck

  step "7/7 配置每日自动备份"
  setup_backup_cron

  print_summary
}

if [[ "${BASH_SOURCE[0]:-}" == "${0:-}" || -z "${BASH_SOURCE[0]:-}" ]]; then
  main "$@"
fi
