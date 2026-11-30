#!/bin/sh
# 每日备份：在项目目录执行（cron 示例见 docs/部署说明.md）。备份文件在 ./data/backups/，保留最近 14 天。
cd "$(dirname "$0")/.." || exit 1
docker compose exec -T app python scripts/backup_db.py >> logs/backup.log 2>&1
