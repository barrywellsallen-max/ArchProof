# -*- coding: utf-8 -*-
"""管理后台账号管理：创建 / 修改密码 / 停用 / 恢复 / 列出。后台不开放注册，管理员账号只能用这个脚本创建。

用法（项目根目录；Docker 部署时在 app 容器内执行，见 docs/部署说明.md 的"管理后台"一节）：
    python scripts/admin.py create 用户名           创建账号（密码交互输入两次，不回显）
    python scripts/admin.py passwd 用户名           修改密码（同时让该账号已登录的浏览器全部退出）
    python scripts/admin.py disable 用户名          停用
    python scripts/admin.py enable 用户名           恢复
    python scripts/admin.py list                    列出账号、状态、最近登录时间
密码至少 10 位，用 scrypt 加盐慢哈希存库，不存明文。服务器是 HTTP 访问，管理员密码不要与其他账号共用。
Docker 容器里需要加 -it 才能交互输入：docker compose exec -it app python scripts/admin.py create 用户名
"""
import argparse
import getpass
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import admin  # noqa: E402


def say(text=""):
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("gbk", "replace").decode("gbk"))


def ask_password(prompt_new="新密码"):
    p1 = getpass.getpass(f"{prompt_new}（至少 {admin.MIN_PASSWORD_LEN} 位，输入时不显示）：")
    p2 = getpass.getpass("再输入一次：")
    if p1 != p2:
        raise ValueError("两次输入的密码不一致")
    return p1


def main(argv, password_reader=ask_password):
    from agent.mode import is_local
    if is_local():
        say("本地模式没有管理员与邀请码")
        return 0
    ap = argparse.ArgumentParser(description="管理后台账号管理")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("create", "passwd", "disable", "enable"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    if not a.cmd:
        say(__doc__)
        return 0
    admin.init()
    try:
        if a.cmd == "create":
            admin.create_admin(a.username, password_reader())
            say(f"已创建管理员账号 {a.username}。登录地址：http://服务器地址/admin")
            return 0
        if a.cmd == "passwd":
            if admin.set_password(a.username, password_reader()):
                say(f"已修改 {a.username} 的密码，该账号已登录的浏览器都已退出")
                return 0
            say("没有找到这个账号")
            return 1
        if a.cmd in ("disable", "enable"):
            if admin.set_disabled(a.username, a.cmd == "disable"):
                say(("已停用 " if a.cmd == "disable" else "已恢复 ") + a.username)
                return 0
            say("没有找到这个账号")
            return 1
        if a.cmd == "list":
            rows = admin.list_admins()
            if not rows:
                say("还没有管理员账号。用 create 创建。")
                return 0
            say(f"{'用户名':<16}{'状态':<6}{'创建时间':<18}最近登录")
            for r in rows:
                f = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "—"   # noqa: E731
                say(f"{r['username']:<18}{'停用' if r['disabled'] else '可用':<6}{f(r['created_at']):<18}{f(r['last_login_at'])}")
            return 0
    except ValueError as e:
        say(f"出错：{e}")
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
