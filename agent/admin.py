# -*- coding: utf-8 -*-
"""管理员账号与登录（5.1 步：管理后台）。

- 全库唯一主管理员 owner 与普通管理员 admin；首次通过 scripts/admin.py 注册，其他管理员由主管理员添加；
- 密码用 hashlib.scrypt 加盐慢哈希（每个账号独立随机盐），库里只存 "scrypt$n$r$p$盐$哈希"，不存明文，比较用恒定时间；
- 登录成功发放独立的登录令牌（httpOnly Cookie `admin_token`，有效期 7 天，可退出），与用户端的邀请码登录互不相通；
- 登录失败按 IP 锁定（复用 auth.LoginLimiter，次数与窗口同 LOGIN_MAX_FAILS / LOGIN_FAIL_WINDOW_S）；
- 可选：.env 中 ADMIN_ALLOWED_IPS（逗号分隔；为空表示不限制），限制能访问 /api/admin/* 的来源 IP。
"""
import hashlib
import hmac
import os
import secrets
import time

from . import auth, store

COOKIE_NAME = "admin_token"
TOKEN_TTL_S = 7 * 24 * 3600
MIN_PASSWORD_LEN = 10
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_users (
  username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, disabled INTEGER DEFAULT 0, created_at REAL, last_login_at REAL
);
CREATE TABLE IF NOT EXISTS admin_tokens (
  token TEXT PRIMARY KEY, username TEXT, created_at REAL, expires_at REAL
);
"""

limiter = auth.LoginLimiter()


class AdminError(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def _audit(c, actor, action, target, detail=''):
    c.execute('INSERT INTO admin_audit(created_at,actor,action,target,detail) VALUES (?,?,?,?,?)',
              (time.time(), actor, action, target, detail))


def account_info(username):
    with store._lock, store._conn() as c:
        row = c.execute('SELECT role, must_change_password, disabled FROM admin_users WHERE username=?', (username,)).fetchone()
        owner = c.execute("SELECT owner_reset_at FROM admin_users WHERE role='owner'").fetchone()
    if row is None or row['disabled']:
        return None
    reset = owner['owner_reset_at'] if owner else None
    return {**dict(row), 'has_owner': owner is not None,
            'owner_reset_at': reset if reset and reset > time.time() - TOKEN_TTL_S else None}


def owner_account():
    return next((r for r in list_admins() if r['role'] == 'owner'), None)


def check_owner_password(username, password):
    with store._lock, store._conn() as c:
        row = c.execute("SELECT pw_hash FROM admin_users WHERE username=? AND role='owner' AND disabled=0", (username,)).fetchone()
    return bool(row and verify_password(password, row['pw_hash']))


def manage_admin(actor, action, username, owner_password=None, *, command_line=False, password=None):
    """管理写入统一事务；网页敏感操作在事务内再次验密，避免检查后身份变化。"""
    init()
    username = (username or '').strip()
    if not username or len(username) > 40 or any(ord(ch) < 32 or ord(ch) == 127 for ch in username):
        raise AdminError(400, 'invalid_account', '用户名不能为空、含控制字符或超过 40 字符')
    with store._lock, store._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        owner = c.execute("SELECT * FROM admin_users WHERE username=? AND role='owner' AND disabled=0", (actor,)).fetchone()
        if not owner:
            raise AdminError(403, 'owner_only', '仅主管理员可操作')
        if (action in ('add', 'reset-password', 'delete') or command_line) and not verify_password(owner_password or '', owner['pw_hash']):
            raise AdminError(401, 'invalid_credentials', '当前密码不正确')
        target = c.execute('SELECT * FROM admin_users WHERE username=?', (username,)).fetchone()
        if action == 'add':
            if target:
                raise AdminError(409, 'username_taken', '用户名已存在')
        else:
            if not target:
                raise AdminError(404, 'not_found', '没有这个账号')
            if target['role'] == 'owner' and not (command_line and action == 'passwd'):
                raise AdminError(409, 'cannot_modify_owner', '不能操作主管理员自己')
        temp = None
        if action in ('add', 'reset-password', 'passwd'):
            temp = secrets.token_urlsafe(15) if action != 'passwd' else password
            check_password_strength(temp)
            if action == 'add':
                c.execute("INSERT INTO admin_users(username,pw_hash,created_at,role,must_change_password) VALUES (?,?,?,'admin',1)",
                          (username, hash_password(temp), time.time()))
            else:
                c.execute('UPDATE admin_users SET pw_hash=?, must_change_password=? WHERE username=?',
                          (hash_password(temp), int(action != 'passwd'), username))
        elif action in ('disable', 'enable'):
            c.execute('UPDATE admin_users SET disabled=? WHERE username=?', (int(action == 'disable'), username))
        elif action == 'delete':
            c.execute('DELETE FROM admin_users WHERE username=?', (username,))
        else:
            raise ValueError('未知管理操作')
        c.execute('DELETE FROM admin_tokens WHERE username=?', (username,))
        _audit(c, '命令行' if command_line else actor, action, username)
    return temp


def designate_owner(username, password, *, recovery=False):
    """旧库明确指定主管理员；恢复须由命令行交互确认后调用。"""
    init()
    with store._lock, store._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        owner = c.execute("SELECT username FROM admin_users WHERE role='owner'").fetchone()
        if owner and (not recovery or owner['username'] != username):
            raise ValueError('已有主管理员，请让主管理员在后台“管理员账号”页添加')
        row = c.execute('SELECT * FROM admin_users WHERE username=?', (username,)).fetchone()
        if not row or row['disabled']:
            raise ValueError('账号不存在或已停用')
        if recovery:
            check_password_strength(password)
            c.execute("UPDATE admin_users SET role='owner',pw_hash=?,must_change_password=0,owner_reset_at=? WHERE username=?",
                      (hash_password(password), time.time(), username))
        else:
            if not verify_password(password, row['pw_hash']):
                raise ValueError('当前密码不正确')
            c.execute("UPDATE admin_users SET role='owner' WHERE username=?", (username,))
        c.execute('DELETE FROM admin_tokens WHERE username=?', (username,))
        _audit(c, '命令行', 'reset_owner' if recovery else 'designate_owner', username)


def audit_log(limit=50):
    with store._lock, store._conn() as c:
        return [dict(r) for r in c.execute('SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?', (max(1, min(limit, 200)),))]


def init():
    auth.init()
    with store._lock, store._conn() as c:
        c.executescript(SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        cols = {r[1] for r in c.execute('PRAGMA table_info(admin_users)')}
        for name, spec in (("role", "TEXT NOT NULL DEFAULT 'admin'"),
                           ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                           ("owner_reset_at", "REAL")):
            if name not in cols:
                c.execute(f'ALTER TABLE admin_users ADD COLUMN {name} {spec}')
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS admin_one_owner ON admin_users(role) WHERE role='owner'")
        c.execute('CREATE TABLE IF NOT EXISTS admin_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, actor TEXT, action TEXT, target TEXT, detail TEXT)')
        rows = c.execute('SELECT username, disabled FROM admin_users').fetchall()
        if len(rows) == 1 and not rows[0]['disabled'] and not c.execute("SELECT 1 FROM admin_users WHERE role='owner'").fetchone():
            c.execute("UPDATE admin_users SET role='owner' WHERE username=?", (rows[0]['username'],))
            _audit(c, '命令行', 'auto_owner', rows[0]['username'])


# ---------- 密码 ----------
def hash_password(password, salt=None, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)
    return f"scrypt${n}${r}${p}${salt.hex()}${h.hex()}"


def verify_password(password, stored):
    try:
        scheme, n, r, p, salt, h = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32,
                              maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash():
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password("not-a-real-password")
    return _DUMMY


def check_password_strength(password, min_len=MIN_PASSWORD_LEN):
    if len(password or "") < min_len:
        raise ValueError(f"密码至少 {min_len} 位")


# ---------- 账号 ----------
def create_admin(username, password):
    username = (username or "").strip()
    if not username or len(username) > 40 or any(ord(ch) < 32 or ord(ch) == 127 for ch in username):
        raise ValueError("用户名不能为空，且不超过 40 个字符")
    check_password_strength(password)
    init()
    with store._lock, store._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM admin_users").fetchone():
            raise ValueError("已有管理员，请让主管理员在后台‘管理员账号’页添加；旧库无主管理员时先运行 setup")
        c.execute("INSERT INTO admin_users(username, pw_hash, disabled, created_at, role) VALUES (?,?,0,?,'owner')",
                  (username, hash_password(password), time.time()))
        _audit(c, '命令行', 'create_owner', username)


def update_account(current_username, old_password, new_username=None, new_password=None):
    """当前管理员修改自己的用户名或密码（至少给一项）；旧密码不对返回 None；改完所有 admin_tokens 失效。"""
    init()
    cur = (current_username or "").strip()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM admin_users WHERE username=?", (cur,)).fetchone()
    ok = verify_password(old_password or "", row["pw_hash"] if row else _dummy_hash())
    if not row or not ok or row["disabled"]:
        return None
    nu = (new_username or "").strip() if new_username is not None else ""
    np = new_password if new_password is not None else ""
    if new_username is not None and not nu and not np:
        raise ValueError("用户名不能为空，且不超过 40 个字符")
    if not nu and not np:
        raise ValueError("请至少提供新用户名或新密码")
    if nu and len(nu) > 40:
        raise ValueError("用户名不能为空，且不超过 40 个字符")
    if np:
        check_password_strength(np)
        if row['must_change_password'] and verify_password(np, row['pw_hash']):
            raise ValueError('新密码不得与临时密码相同')
    target_user = nu or row["username"]
    target_hash = hash_password(np) if np else row["pw_hash"]
    with store._lock, store._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        current = c.execute('SELECT pw_hash, disabled FROM admin_users WHERE username=?', (cur,)).fetchone()
        if not current or current['disabled'] or current['pw_hash'] != row['pw_hash']:
            return None
        if target_user != row["username"]:
            if c.execute("SELECT 1 FROM admin_users WHERE username=?", (target_user,)).fetchone():
                raise ValueError("用户名已存在")
        c.execute("UPDATE admin_users SET username=?, pw_hash=? WHERE username=?", (target_user, target_hash, row["username"]))
        if np:
            c.execute('UPDATE admin_users SET must_change_password=0 WHERE username=?', (target_user,))
        c.execute("DELETE FROM admin_tokens WHERE username IN (?, ?)", (row["username"], target_user))
        if target_user != row['username']:
            _audit(c, row['username'], 'rename_account', target_user, f"{row['username']} → {target_user}")
        if np:
            _audit(c, row['username'], 'change_password', target_user)
    return target_user


def set_password(username, password):
    """修改密码；同时让该账号已发放的登录令牌全部失效。返回是否找到账号。"""
    check_password_strength(password)
    init()
    with store._lock, store._conn() as c:
        n = c.execute("UPDATE admin_users SET pw_hash=? WHERE username=?", (hash_password(password), username)).rowcount
        if n:
            c.execute("DELETE FROM admin_tokens WHERE username=?", (username,))
    return bool(n)


def set_disabled(username, disabled=True):
    init()
    with store._lock, store._conn() as c:
        n = c.execute("UPDATE admin_users SET disabled=? WHERE username=?", (1 if disabled else 0, username)).rowcount
        if n and disabled:
            c.execute("DELETE FROM admin_tokens WHERE username=?", (username,))
    return bool(n)


def list_admins():
    init()
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT username, role, disabled, created_at, last_login_at, must_change_password FROM admin_users ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


# ---------- 登录令牌 ----------
def login(username, password):
    """用户名 + 密码正确且账号未停用 → 发放令牌；否则返回 None。账号不存在时也做一次哈希，避免靠响应时间判断用户名是否存在。"""
    init()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM admin_users WHERE username=?", ((username or "").strip(),)).fetchone()
    ok = verify_password(password or "", row["pw_hash"] if row else _dummy_hash())
    if not row or not ok or row["disabled"]:
        return None
    now = time.time()
    token = secrets.token_urlsafe(32)
    with store._lock, store._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        current = c.execute('SELECT pw_hash, disabled FROM admin_users WHERE username=?', (row['username'],)).fetchone()
        if not current or current['disabled'] or current['pw_hash'] != row['pw_hash']:
            return None
        c.execute("DELETE FROM admin_tokens WHERE expires_at < ?", (now,))
        c.execute("INSERT INTO admin_tokens(token, username, created_at, expires_at) VALUES (?,?,?,?)", (token, row["username"], now, now + TOKEN_TTL_S))
        c.execute("UPDATE admin_users SET last_login_at=? WHERE username=?", (now, row["username"]))
    return token


def admin_for_token(token):
    """令牌有效且账号未停用 → 管理员用户名；否则 None。"""
    if not token:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT u.username FROM admin_tokens t JOIN admin_users u ON u.username = t.username "
                        "WHERE t.token=? AND t.expires_at > ? AND u.disabled = 0", (token, time.time())).fetchone()
    return row["username"] if row else None


def revoke_token(token):
    with store._lock, store._conn() as c:
        c.execute("DELETE FROM admin_tokens WHERE token=?", (token,))


# ---------- 来源 IP 限制 ----------
def allowed_ips():
    raw = os.environ.get("ADMIN_ALLOWED_IPS") or auth._FILE_ENV.get("ADMIN_ALLOWED_IPS", "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def ip_allowed(ip):
    allowed = allowed_ips()
    return not allowed or ip in allowed
