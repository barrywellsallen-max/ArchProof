#!/usr/bin/env bash
# 每日自动备份：复用容器内 scripts/backup_db.py（SQLite 在线备份），并将副本保存到项目目录外，保留最近 14 份。
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKUP_DIR="${ARCHPROOF_BACKUP_DIR:-/root/archproof-backup}"
KEEP_COUNT="${ARCHPROOF_BACKUP_KEEP:-14}"

mkdir -p "$BACKUP_DIR" "$PROJECT_DIR/logs"
cd "$PROJECT_DIR"

docker compose exec -T app python scripts/backup_db.py --keep "$KEEP_COUNT" >> "$PROJECT_DIR/logs/backup.log" 2>&1

latest=""
if [[ -d "$PROJECT_DIR/data/backups" ]]; then
  latest="$(find "$PROJECT_DIR/data/backups" -maxdepth 1 -type f -name 'agent_*.db' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2- || true)"
fi

if [[ -n "$latest" && -f "$latest" ]]; then
  cp -f "$latest" "$BACKUP_DIR/$(basename "$latest")"
  # 仅保留最近 KEEP_COUNT 份备份
  idx=0
  while IFS= read -r old_file; do
    idx=$((idx + 1))
    if (( idx > KEEP_COUNT )); then
      rm -f "$old_file"
    fi
  done < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'agent_*.db' -printf '%T@ %p\n' 2>/dev/null | sort -rn | cut -d' ' -f2- || true)
  echo "[$(date '+%F %T')] 已备份至 $BACKUP_DIR/$(basename "$latest")" >> "$PROJECT_DIR/logs/backup.log"
else
  echo "[$(date '+%F %T')] 未在 data/backups/ 找到新生成的备份文件" >> "$PROJECT_DIR/logs/backup.log"
  exit 1
fi
