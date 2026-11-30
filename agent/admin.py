# -*- coding: utf-8 -*-
"""管理员账号与登录（5.1 步：管理后台）。

- 只有一个角色：管理员；不开放注册，账号只能用命令行脚本 scripts/admin.py 创建；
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


def init():
    auth.init()
    with store._lock, store._conn() as c:
        c.executescript(SCHEMA)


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
    if not username or len(username) > 40:
        raise ValueError("用户名不能为空，且不超过 40 个字符")
    check_password_strength(password)
    init()
    with store._lock, store._conn() as c:
        if c.execute("SELECT 1 FROM admin_users WHERE username=?", (username,)).fetchone():
            raise ValueError("用户名已存在")
        c.execute("INSERT INTO admin_users(username, pw_hash, disabled, created_at) VALUES (?,?,0,?)",
                  (username, hash_password(password), time.time()))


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
    target_user = nu or row["username"]
    target_hash = hash_password(np) if np else row["pw_hash"]
    with store._lock, store._conn() as c:
        if target_user != row["username"]:
            if c.execute("SELECT 1 FROM admin_users WHERE username=?", (target_user,)).fetchone():
                raise ValueError("用户名已存在")
        c.execute("UPDATE admin_users SET username=?, pw_hash=? WHERE username=?", (target_user, target_hash, row["username"]))
        c.execute("DELETE FROM admin_tokens WHERE username IN (?, ?)", (row["username"], target_user))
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
        rows = c.execute("SELECT username, disabled, created_at, last_login_at FROM admin_users ORDER BY created_at").fetchall()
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
