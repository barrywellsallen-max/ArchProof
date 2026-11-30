# -*- coding: utf-8 -*-
"""备份 SQLite 数据库（邀请码、会话、问答日志、反馈），只保留最近 14 天。

用 SQLite 自带的在线备份接口，服务运行中也能得到一致的副本。备份文件放在数据库同目录的 backups/ 下：
    agent_20261105_0300.db
用法（在 app 容器内执行；一般由 deploy/backup.sh 经 cron 每天调用，见 docs/部署说明.md）：
    python scripts/backup_db.py            备份并清理 14 天前的旧备份
    python scripts/backup_db.py --keep 30  改为保留 30 天
"""
import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import store  # noqa: E402


def backup(db_path: Path, keep_days: int = 14, now: float | None = None) -> Path:
    now = now or time.time()
    out_dir = db_path.parent / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"agent_{datetime.fromtimestamp(now):%Y%m%d_%H%M}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    for f in out_dir.glob("agent_*.db"):
        if f != dest and now - f.stat().st_mtime > keep_days * 86400:
            f.unlink()
    return dest


def main(argv=None):
    ap = argparse.ArgumentParser(description="备份数据库并清理旧备份")
    ap.add_argument("--keep", type=int, default=14, help="保留最近多少天的备份（默认 14）")
    a = ap.parse_args(argv)
    if not store.DB_PATH.exists():
        print(f"没有找到数据库：{store.DB_PATH}")
        return 1
    dest = backup(store.DB_PATH, a.keep)
    print(f"已备份到 {dest}（{dest.stat().st_size // 1024} KB），保留最近 {a.keep} 天")
    return 0


if __name__ == "__main__":
    sys.exit(main())
