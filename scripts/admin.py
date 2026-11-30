# -*- coding: utf-8 -*-
"""在线版管理员账号管理，密码交互输入、不回显。

python scripts/admin.py setup            首次创建或指定旧库主管理员
python scripts/admin.py create 用户名    仅空库可用，创建主管理员
python scripts/admin.py passwd 用户名    核对主管理员密码后修改密码
python scripts/admin.py disable 用户名   核对主管理员密码后停用账号
python scripts/admin.py enable 用户名    核对主管理员密码后恢复账号
python scripts/admin.py reset-owner      忘记密码时确认并重设主管理员密码
python scripts/admin.py list             列出账号、角色、状态和时间
Docker 用法：docker compose exec app python scripts/admin.py setup（不要加 -T）。
能登录服务器的人不在防护范围内，可直接修改数据库。
"""
import argparse
import getpass
import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import admin


def say(text=''):
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode('gbk', 'replace').decode('gbk'))


def ask_password():
    p = getpass.getpass('新密码（至少 10 位，输入时不显示）：')
    if p != getpass.getpass('再输入一次：'):
        raise ValueError('两次输入的密码不一致')
    admin.check_password_strength(p)
    return p


def main(argv, password_reader=ask_password, input_reader=input,
         current_password_reader=getpass.getpass, tty_checker=None):
    from agent.mode import is_local
    if is_local():
        say('本地模式没有管理员与邀请码')
        return 0
    ap = argparse.ArgumentParser(description='管理后台账号管理')
    sub = ap.add_subparsers(dest='cmd')
    for name in ('create', 'passwd', 'disable', 'enable'):
        sub.add_parser(name).add_argument('username')
    for name in ('setup', 'reset-owner', 'list'):
        sub.add_parser(name)
    a = ap.parse_args(argv)
    if not a.cmd:
        say(__doc__)
        return 0
    admin.init()
    rows = admin.list_admins()
    owner = next((r for r in rows if r['role'] == 'owner'), None)
    if a.cmd == 'list':
        say('用户名\t角色\t状态\t创建时间\t最近登录')
        for r in rows:
            created = datetime.fromtimestamp(r['created_at']).strftime('%Y-%m-%d %H:%M') if r['created_at'] is not None else '—'
            last_login = datetime.fromtimestamp(r['last_login_at']).strftime('%Y-%m-%d %H:%M') if r['last_login_at'] is not None else '—'
            role = '主管理员' if r['role'] == 'owner' else '普通管理员'
            say(f"{r['username']}\t{role}\t{'停用' if r['disabled'] else '可用'}\t{created}\t{last_login}")
        return 0
    if a.cmd in ('setup', 'create') and (owner or (rows and a.cmd == 'create')):
        say('已有主管理员，请让主管理员在后台“管理员账号”页添加' if owner else '已有管理员，请先运行 setup 指定主管理员')
        return 2
    if a.cmd in ('passwd', 'disable', 'enable') and not owner:
        say('没有主管理员，请先运行 setup')
        return 2
    if a.cmd == 'reset-owner' and not rows:
        say('没有管理员，请先运行 setup')
        return 2
    if not (tty_checker or sys.stdin.isatty)():
        say('需要交互终端，请在终端运行；Docker 用 docker compose exec app（不要加 -T）')
        return 2
    try:
        if a.cmd == 'reset-owner':
            if input_reader('请逐字输入“重设主管理员密码”确认：') != '重设主管理员密码':
                say('确认文字不符，未修改')
                return 2
            if not owner:
                for r in rows:
                    say(f"{r['username']}（{'停用' if r['disabled'] else '可用'}）")
            name = owner['username'] if owner else input_reader('选择主管理员用户名：').strip()
            admin.designate_owner(name, password_reader(), recovery=True)
            say('已重设主管理员密码，该账号已登录的浏览器都已退出')
        elif a.cmd in ('setup', 'create'):
            if rows:
                for r in rows:
                    say(f"{r['username']}（{'停用' if r['disabled'] else '可用'}）")
            for attempt in range(5):
                try:
                    name = a.username if a.cmd == 'create' else input_reader('用户名：').strip()
                    if rows:
                        admin.designate_owner(name, current_password_reader('该账号当前密码（输入时不显示）：'))
                        say(f'已将 {name} 设为主管理员')
                    else:
                        admin.create_admin(name, password_reader())
                        say(f'已创建主管理员 {name.strip()}')
                    break
                except ValueError as e:
                    say(str(e))
                    if attempt == 4 or a.cmd == 'create':
                        return 2
        else:
            pw = current_password_reader('主管理员当前密码（输入时不显示）：')
            if not admin.check_owner_password(owner['username'], pw):
                raise ValueError('当前密码不正确')
            admin.manage_admin(owner['username'], 'passwd' if a.cmd == 'passwd' else a.cmd,
                               a.username, pw, command_line=True,
                               password=password_reader() if a.cmd == 'passwd' else None)
            if a.cmd == 'passwd':
                say(f'已修改 {a.username} 的密码，该账号已登录的浏览器都已退出')
            else:
                say(f"{'已停用' if a.cmd == 'disable' else '已恢复'} {a.username}")
        if a.cmd in ('setup', 'create', 'reset-owner'):
            say('浏览器打开 网站地址/admin')
        return 0
    except (ValueError, EOFError, KeyboardInterrupt) as e:
        say(str(e) if isinstance(e, ValueError) else '输入中断，未完成操作')
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
