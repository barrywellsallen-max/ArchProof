# -*- coding: utf-8 -*-
"""用户账号管理：列出 / 停用 / 恢复 / 生成一次性临时密码。管理后台接口也提供同样功能。

用法（项目根目录；Docker 部署时在 app 容器内执行，见 docs/部署说明.md）：
    python scripts/account.py list                         列出用户编号、用户名、注册时间、最近登录与状态（不显示任何哈希）
    python scripts/account.py disable U015                 停用账号（已登录的浏览器立即失效）
    python scripts/account.py enable U015                  恢复账号
    python scripts/account.py temp-password U015           生成 12 位一次性临时密码（只显示这一次，用户登录后须改密并重设密保）
数据库路径由环境变量 AGENT_DB 指定（默认 agent_data/agent.db）。
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import auth  # noqa: E402


def say(text=""):
    try:
        print(text)
    except UnicodeEncodeError:       # Windows 旧控制台
        print(text.encode("gbk", "replace").decode("gbk"))


def _fmt_ts(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def main(argv=None):
    from agent.mode import is_local
    if is_local():
        say("本地模式没有管理员与账号")
        return 0
    ap = argparse.ArgumentParser(description="用户账号管理", add_help=True)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list", help="列出账号")
    for name in ("disable", "enable", "temp-password"):
        sub.add_parser(name).add_argument("uid", help="用户编号（如 U015）")
    a = ap.parse_args(argv)
    if not a.cmd:
        say(__doc__)
        return 0
    auth.init()
    if a.cmd == "list":
        rows = auth.list_users()
        if not rows:
            say("还没有注册账号。")
            return 0
        say(f"{'编号':<8}{'用户名':<22}{'注册时间':<18}{'最近登录':<18}状态")
        for r in rows:
            status = "停用" if r["disabled"] else ("待改密" if r["must_change"] else "正常")
            say(f"{r['uid']:<10}{r['username']:<24}{_fmt_ts(r['created_at']):<20}{_fmt_ts(r['last_login_at']):<20}{status}")
        return 0
    uid = (a.uid or "").strip().upper()
    if a.cmd in ("disable", "enable"):
        if auth.set_user_disabled(uid, a.cmd == "disable"):
            say(("已停用 " if a.cmd == "disable" else "已恢复 ") + uid)
            return 0
        say("没有找到这个用户编号")
        return 1
    if a.cmd == "temp-password":
        pw = auth.issue_temp_password(uid)
        if pw is None:
            say("没有找到这个用户编号")
            return 1
        say(f"已为 {uid} 生成临时密码（只显示这一次，登录后须改密码并重设密保）：{pw}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
