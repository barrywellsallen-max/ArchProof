# -*- coding: utf-8 -*-
"""用户账号、登录令牌、每日额度、全局并发闸门、登录失败限制与注册上限（阶段 2 任务 ①）。

- 用户账号存 SQLite（users 表，与会话日志同库，见 store.py）：用户编号（uid，U001 起，与旧 invites 表共用 meta.uid_seq，只增不减、不重复使用）、
  规范化用户名（3–20 位字母数字下划线与中文）、密码与密保答案 scrypt 哈希、是否须改密（临时密码登录后）、画像标签、是否停用；
- 旧 invites 表与旧数据原样保留归档，不再用于登录；
- 登录成功后发放随机令牌（httpOnly Cookie `session_token`），login_tokens.code 存 uid；账号停用后令牌立即失效；
- 每日额度：每个用户每天最多 INVITE_DAILY_LIMIT 条消息（默认 50），按北京时间零点重置；
- 注册上限：同一 IP 每天最多新注册 REGISTER_DAILY_LIMIT_PER_IP 个账号（默认 10），按北京时间零点重置；
- 全局并发：同时处理的问答请求不超过 MAX_CONCURRENT_CHATS（默认 3），超出时排队；
- 登录失败：按 IP 与用户名分别计数，在 LOGIN_FAIL_WINDOW_S 秒内失败 LOGIN_MAX_FAILS 次后暂时拒绝（内存计数，进程重启后清零）。
可配置项都从环境变量读取（部署时写在 .env，见 .env.example），读不到用默认值。
"""
import hashlib
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from retrieval import config

from . import store, mode

BJ = timezone(timedelta(hours=8))
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # 去掉容易看错的 0 O 1 I
TOKEN_TTL_S = 30 * 24 * 3600
COOKIE_NAME = "session_token"
USER_MIN_PASSWORD_LEN = 8
USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{3,20}$")
RESERVED_USERNAMES = frozenset({"local", "admin"})
PRESET_SECQS = (
    "你第一份工作所在的设计院叫什么？",
    "你本科毕业设计的题目是什么？",
    "你小学班主任的姓氏是什么？",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY, note TEXT DEFAULT '', disabled INTEGER DEFAULT 0, created_at REAL
);
CREATE TABLE IF NOT EXISTS users (
  uid TEXT PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  secq TEXT,
  secq_hash TEXT,
  must_change INTEGER DEFAULT 0,
  tags_json TEXT DEFAULT '{}',
  disabled INTEGER DEFAULT 0,
  created_at REAL,
  last_login_at REAL,
  appearance_json TEXT,
  demo_seeded INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS login_tokens (
  token TEXT PRIMARY KEY, code TEXT, created_at REAL, expires_at REAL
);
CREATE TABLE IF NOT EXISTS usage_daily (
  code TEXT, day TEXT, count INTEGER DEFAULT 0, PRIMARY KEY (code, day)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# 画像标签的可选值（5.1 步）
MAJORS = ("建筑", "结构", "给排水", "暖通", "电气", "其他")
YEARS = ("3 年以下", "3–5 年", "5–10 年", "10 年以上")
ORGS = ("设计院", "施工", "咨询", "其他")
TAG_CHOICES = {"major": MAJORS, "years": YEARS, "org": ORGS}


_FILE_ENV = config.load_env()      # .env 文件（本机运行时）；Docker 部署时由 compose 注入环境变量，环境变量优先


def env_int(name, default):
    try:
        return int(os.environ.get(name, "") or _FILE_ENV.get(name, "") or default)
    except ValueError:
        return default


def daily_limit():
    if mode.is_local():
        return None
    return env_int("INVITE_DAILY_LIMIT", 50)


LOCAL_CODE = "LOCAL"   # 本地单用户模式的内置用户；在线模式不得作为邀请码使用


def init():
    store.init()
    with store._lock, store._conn() as c:
        c.executescript(SCHEMA)
        for table in ("users", "invites"):
            if "appearance_json" not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN appearance_json TEXT")
        if "demo_seeded" not in {r[1] for r in c.execute("PRAGMA table_info(users)")}:
            c.execute("ALTER TABLE users ADD COLUMN demo_seeded INTEGER DEFAULT 0")
        cols = {r[1] for r in c.execute("PRAGMA table_info(invites)")}
        for col in ("uid", "major", "years", "org"):          # 5.1 步前建的库：补列
            if col not in cols:
                c.execute(f"ALTER TABLE invites ADD COLUMN {col} TEXT DEFAULT ''")
        # 已有邀请码按创建顺序补用户编号
        missing = c.execute("SELECT code FROM invites WHERE COALESCE(uid, '') = '' ORDER BY created_at, rowid").fetchall()
        for r in missing:
            c.execute("UPDATE invites SET uid=? WHERE code=?", (_next_uid(c), r["code"]))
        if mode.is_local():
            if not c.execute("SELECT 1 FROM invites WHERE code='LOCAL'").fetchone():
                c.execute("INSERT INTO invites(code,uid,note,disabled,created_at) VALUES ('LOCAL',?,'',0,?)", (_next_uid(c), time.time()))
            else:
                c.execute("UPDATE invites SET note='', disabled=0 WHERE code='LOCAL'")
        else:
            # 在线模式：同一数据目录若以本地模式启动过，内置用户 LOCAL 必须停用，不能当邀请码登录（没有这条记录时什么都不做）
            c.execute("UPDATE invites SET disabled=1 WHERE code=?", (LOCAL_CODE,))


def is_demo():
    """库的 meta 表里有演示标记（demo = 1）：这是 scripts/seed_demo.py 造的演示库，里面是假数据，后台每个页面顶部会提示。"""
    try:
        with store._lock, store._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key='demo'").fetchone()
    except Exception:       # meta 表还没建（旧库、空库）
        return False
    return bool(row and row["value"] == "1")


def set_demo():
    init()
    with store._lock, store._conn() as c:
        c.execute("INSERT INTO meta(key, value) VALUES ('demo', '1') ON CONFLICT(key) DO UPDATE SET value='1'")


def _next_uid(c):
    """顺序分配用户编号；计数存在 meta 表里，只增不减，编号不会重复使用。"""
    row = c.execute("SELECT value FROM meta WHERE key='uid_seq'").fetchone()
    n = int(row["value"]) + 1 if row else 1
    inv_max = c.execute("SELECT MAX(CAST(SUBSTR(uid, 2) AS INTEGER)) FROM invites WHERE uid LIKE 'U%'").fetchone()[0] or 0
    usr_max = c.execute("SELECT MAX(CAST(SUBSTR(uid, 2) AS INTEGER)) FROM users WHERE uid LIKE 'U%'").fetchone()[0] or 0
    n = max(n, inv_max + 1, usr_max + 1)
    c.execute("INSERT INTO meta(key, value) VALUES ('uid_seq', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(n),))
    return f"U{n:03d}"


def check_tags(major="", years="", org=""):
    """画像标签只能取预设值（可以为空）；不合法时抛 ValueError。"""
    for name, val in (("major", major), ("years", years), ("org", org)):
        if val and val not in TAG_CHOICES[name]:
            raise ValueError(f"{name} 只能是：{'、'.join(TAG_CHOICES[name])}")


# ---------- 用户账号（阶段 2） ----------
def normalize_username(username):
    """去首尾空格后做 NFKC 规范化并转小写。"""
    return unicodedata.normalize("NFKC", (username or "").strip()).lower()


def check_username(username):
    u = normalize_username(username)
    if not u or not USERNAME_RE.match(u):
        raise ValueError("用户名需为 3–20 位字母、数字、下划线或中文")
    if u in RESERVED_USERNAMES:
        raise ValueError("该用户名不可注册，请换一个用户名")
    return u


def check_user_password(password):
    from . import admin
    admin.check_password_strength(password, USER_MIN_PASSWORD_LEN)


def check_secq_question(question):
    q = (question or "").strip()
    if not (1 <= len(q) <= 50):
        raise ValueError("密保问题需为 1–50 个字")
    return q


def normalize_secq_answer(answer):
    a = unicodedata.normalize("NFKC", (answer or "").strip()).lower()
    if not a:
        raise ValueError("密保答案不能为空")
    return a


def _user_identity(row):
    """users 表一行 → request.state.invite 身份字典（code 与 uid 均为 uid）。"""
    if not row:
        return None
    d = dict(row)
    uid = d["uid"]
    return {
        "code": uid,
        "uid": uid,
        "username": d["username"],
        "must_change": bool(d.get("must_change")),
        "need_secq": not bool(d.get("secq_hash")),
        "disabled": int(d.get("disabled") or 0),
        "created_at": d.get("created_at"),
        "last_login_at": d.get("last_login_at"),
    }


def get_user(username):
    u = normalize_username(username)
    if not u:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
    return dict(row) if row else None


def get_user_by_uid(uid):
    key = (uid or "").strip().upper()
    if not key:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM users WHERE uid=?", (key,)).fetchone()
    return dict(row) if row else None


def create_user(username, password, secq=None, secq_answer=None, must_change=0):
    """创建账号（校验用户名与密码规则），可选直接设好密保。返回身份字典。"""
    from . import admin
    u = check_username(username)
    check_user_password(password)
    q = check_secq_question(secq) if secq else None
    a_hash = admin.hash_password(normalize_secq_answer(secq_answer)) if (secq and secq_answer) else None
    pw_hash = admin.hash_password(password)
    now = time.time()
    init()
    with store._lock, store._conn() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
            raise ValueError("用户名已存在")
        uid = _next_uid(c)
        c.execute(
            "INSERT INTO users(uid, username, pw_hash, secq, secq_hash, must_change, tags_json, disabled, created_at, last_login_at) "
            "VALUES (?,?,?,?,?,?,'{}',0,?,?)",
            (uid, u, pw_hash, q, a_hash, 1 if must_change else 0, now, now),
        )
        row = c.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    return _user_identity(row)


def touch_user_login(uid):
    now = time.time()
    with store._lock, store._conn() as c:
        c.execute("UPDATE users SET last_login_at=? WHERE uid=?", (now, uid))


def set_user_secq(uid, question, answer):
    from . import admin
    q = check_secq_question(question)
    a = normalize_secq_answer(answer)
    a_hash = admin.hash_password(a)
    with store._lock, store._conn() as c:
        n = c.execute("UPDATE users SET secq=?, secq_hash=? WHERE uid=?", (q, a_hash, uid)).rowcount
    return bool(n)


def _secq_salt():
    with store._lock, store._conn() as c:
        row = c.execute("SELECT value FROM meta WHERE key='secq_salt'").fetchone()
        if row and row["value"]:
            return row["value"]
        salt = secrets.token_hex(16)
        c.execute("INSERT INTO meta(key, value) VALUES ('secq_salt', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (salt,))
        return salt


def fake_secq_for(username):
    u = normalize_username(username)
    salt = _secq_salt()
    digest = hashlib.sha256(f"{salt}:{u}".encode("utf-8")).digest()
    idx = int.from_bytes(digest[:4], "big") % len(PRESET_SECQS)
    return PRESET_SECQS[idx]


def get_user_secq(username):
    """返回 (question, exists_with_secq)。用户名不存在或未设密保时返回固定预设问题且 exists_with_secq=False。"""
    row = get_user(username)
    if row and row.get("secq") and row.get("secq_hash"):
        return row["secq"], True
    return fake_secq_for(username), False


def change_user_password(uid, old_password, new_password, keep_token=None, skip_old_check=False):
    """修改密码；must_change=1 或 skip_old_check=True 时不校验旧密码，改完置 must_change=0 并撤销该账号除 keep_token 外的其他令牌。"""
    from . import admin
    row = get_user_by_uid(uid)
    if not row:
        return None, "not_found", "账号不存在"
    if not skip_old_check and not row.get("must_change"):
        if not admin.verify_password(old_password or "", row["pw_hash"]):
            return None, "wrong_password", "当前密码不正确。"
    try:
        check_user_password(new_password)
    except ValueError as e:
        return None, "invalid_password", str(e)
    pw_hash = admin.hash_password(new_password)
    with store._lock, store._conn() as c:
        c.execute("UPDATE users SET pw_hash=?, must_change=0 WHERE uid=?", (pw_hash, row["uid"]))
        if keep_token:
            c.execute("DELETE FROM login_tokens WHERE code=? AND token != ?", (row["uid"], keep_token))
        else:
            c.execute("DELETE FROM login_tokens WHERE code=?", (row["uid"],))
        updated = c.execute("SELECT * FROM users WHERE uid=?", (row["uid"],)).fetchone()
    return _user_identity(updated), None, None


def issue_temp_password(uid):
    """为 users 表中的账号生成 12 位随机临时密码，置 must_change=1、清空密保、撤销全部令牌。找不到返回 None。"""
    from . import admin
    key = (uid or "").strip().upper()
    if not key:
        return None
    temp_pw = "".join(secrets.choice(ALPHABET) for _ in range(12))
    pw_hash = admin.hash_password(temp_pw)
    with store._lock, store._conn() as c:
        n = c.execute(
            "UPDATE users SET pw_hash=?, must_change=1, secq=NULL, secq_hash=NULL WHERE uid=?",
            (pw_hash, key),
        ).rowcount
        if not n:
            return None
        c.execute("DELETE FROM login_tokens WHERE code=?", (key,))
    return temp_pw


def set_user_disabled(uid, disabled=True):
    """在 users 表按 uid 停用 / 恢复账号；停用时同时删除该账号的全部令牌。返回是否找到该账号。"""
    key = (uid or "").strip().upper()
    if not key:
        return False
    with store._lock, store._conn() as c:
        n = c.execute("UPDATE users SET disabled=? WHERE uid=?", (1 if disabled else 0, key)).rowcount
        if n and disabled:
            c.execute("DELETE FROM login_tokens WHERE code=?", (key,))
    return bool(n)


def list_users():
    """列出 users 表全部账号（不含任何哈希）。"""
    init()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT uid, username, must_change, tags_json, disabled, created_at, last_login_at, "
            "CASE WHEN COALESCE(secq_hash, '') != '' THEN 1 ELSE 0 END AS has_secq "
            "FROM users ORDER BY created_at, rowid"
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- 旧邀请码（归档保留，不再用于登录） ----------
def normalize(code):
    """用户输入 → 库里的写法：去空格与连字符，转大写（K7M2-QX9P、k7m2qx9p 都可以）。"""
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def display(code):
    return f"{code[:4]}-{code[4:]}" if len(code) == 8 else code


def create_invite(major="", years="", org=""):
    """新建邀请码：随机码 + 顺序分配的用户编号 + 画像标签。返回 {"code", "uid", ...}。"""
    check_tags(major, years, org)
    init()
    with store._lock, store._conn() as c:
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(8))
            if not c.execute("SELECT 1 FROM invites WHERE code=?", (code,)).fetchone():
                break
        uid = _next_uid(c)
        c.execute("INSERT INTO invites(code, uid, major, years, org, disabled, created_at) VALUES (?,?,?,?,?,0,?)",
                  (code, uid, major, years, org, time.time()))
    return {"code": code, "uid": uid, "major": major, "years": years, "org": org}


def create_code(note="", major="", years="", org=""):
    """返回邀请码字符串。note 参数已取消（只为兼容旧调用，不再存储）。"""
    return create_invite(major, years, org)["code"]


def update_tags(uid, major="", years="", org=""):
    """编辑画像标签；返回是否找到该用户编号。"""
    check_tags(major, years, org)
    with store._lock, store._conn() as c:
        return c.execute("UPDATE invites SET major=?, years=?, org=? WHERE uid=?", (major, years, org, uid)).rowcount > 0


def get_invite(code):
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM invites WHERE code=?", (normalize(code),)).fetchone()
    return dict(row) if row else None


def list_invites():
    day = today()
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT i.*, COALESCE(u.count, 0) AS used_today FROM invites i "
                         "LEFT JOIN usage_daily u ON u.code = i.code AND u.day = ? ORDER BY i.created_at", (day,)).fetchall()
    return [dict(r) for r in rows]


def resolve_code(code_or_uid):
    """用户编号（U003）或邀请码 → 库里的邀请码；找不到返回 None。"""
    key = (code_or_uid or "").strip()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT code FROM invites WHERE uid=? OR code=?", (key.upper(), normalize(key))).fetchone()
    return row["code"] if row else None


def set_disabled(code, disabled=True):
    """先在 users 表按 uid 找，找到即停用 / 恢复账号（停用同时删除其令牌）；找不到再走旧邀请码逻辑。"""
    if set_user_disabled(code, disabled):
        return True
    code = resolve_code(code) or ""
    with store._lock, store._conn() as c:
        n = c.execute("UPDATE invites SET disabled=? WHERE code=?", (1 if disabled else 0, code)).rowcount
        if n and disabled:
            c.execute("DELETE FROM login_tokens WHERE code=?", (code,))
    return bool(n)


# ---------- 登录令牌 ----------
def issue_token(code):
    token = secrets.token_urlsafe(32)
    now = time.time()
    with store._lock, store._conn() as c:
        c.execute("DELETE FROM login_tokens WHERE expires_at < ?", (now,))
        c.execute("INSERT INTO login_tokens(token, code, created_at, expires_at) VALUES (?,?,?,?)", (token, code, now, now + TOKEN_TTL_S))
    return token


def revoke_user_tokens(uid, except_token=None):
    with store._lock, store._conn() as c:
        if except_token:
            c.execute("DELETE FROM login_tokens WHERE code=? AND token != ?", (uid, except_token))
        else:
            c.execute("DELETE FROM login_tokens WHERE code=?", (uid,))


def invite_for_token(token):
    """令牌有效且账号未停用 → 身份字典（code 与 uid 均为 uid）；只联 users 表，旧邀请码令牌一律不认。"""
    if not token:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT u.* FROM login_tokens t JOIN users u ON u.uid = t.code "
                        "WHERE t.token=? AND t.expires_at > ? AND u.disabled = 0", (token, time.time())).fetchone()
    return _user_identity(row) if row else None


def revoke_token(token):
    with store._lock, store._conn() as c:
        c.execute("DELETE FROM login_tokens WHERE token=?", (token,))


# ---------- 每日额度 ----------
def today():
    return datetime.now(BJ).strftime("%Y-%m-%d")


def reset_at():
    """下一次额度重置时间（北京时间次日零点），ISO 格式。"""
    t = datetime.now(BJ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return t.isoformat(timespec="seconds")


def used_today(code):
    with store._lock, store._conn() as c:
        row = c.execute("SELECT count FROM usage_daily WHERE code=? AND day=?", (code, today())).fetchone()
    return row["count"] if row else 0


def consume(code):
    """额度未用完则 +1 并返回 (True, 已用)；用完返回 (False, 已用)。检查与累加在同一把锁内，并发不会超额。"""
    limit, day = daily_limit(), today()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT count FROM usage_daily WHERE code=? AND day=?", (code, day)).fetchone()
        used = row["count"] if row else 0
        if limit is not None and used >= limit:
            return False, used
        c.execute("INSERT INTO usage_daily(code, day, count) VALUES (?,?,1) "
                  "ON CONFLICT(code, day) DO UPDATE SET count = count + 1", (code, day))
    return True, used + 1


def quota(code):
    used, limit = used_today(code), daily_limit()
    if mode.is_local():
        return {"daily_limit": None, "used_today": used, "remaining": None, "reset_at": None}
    return {"daily_limit": limit, "used_today": used, "remaining": max(0, limit - used), "reset_at": reset_at()}


# ---------- 注册上限（同一 IP 每天最多新注册 REGISTER_DAILY_LIMIT_PER_IP 个账号） ----------
def register_daily_limit():
    return env_int("REGISTER_DAILY_LIMIT_PER_IP", 10)


class RegisterLimiter:
    def __init__(self):
        self._counts = defaultdict(int)
        self._lock = threading.Lock()

    def _key(self, ip):
        return (str(store.DB_PATH), today(), ip or "unknown")

    def allow(self, ip):
        limit = register_daily_limit()
        with self._lock:
            return self._counts[self._key(ip)] < limit

    def record(self, ip):
        with self._lock:
            self._counts[self._key(ip)] += 1

    def clear(self):
        with self._lock:
            self._counts.clear()


register_limiter = RegisterLimiter()


# ---------- 登录失败限制（同时按 IP 与用户名计数） ----------
class LoginLimiter:
    def __init__(self):
        self._fails = defaultdict(deque)
        self._lock = threading.Lock()

    def _keys(self, ip, username=None):
        ks = []
        if ip:
            ks.append(ip)
        u = normalize_username(username) if username else ""
        if u:
            ks.append(f"user:{u}")
        return ks

    def _recent(self, key, now):
        q = self._fails[key]
        window = env_int("LOGIN_FAIL_WINDOW_S", 900)
        while q and now - q[0] > window:
            q.popleft()
        if not q:
            self._fails.pop(key, None)
        return q

    def retry_after(self, ip, username=None):
        """任一键（IP 或规范化用户名）被限制时返回需要等待的秒数，未被限制返回 0。"""
        now = time.time()
        max_fails = env_int("LOGIN_MAX_FAILS", 8)
        window = env_int("LOGIN_FAIL_WINDOW_S", 900)
        wait = 0
        with self._lock:
            for k in self._keys(ip, username):
                q = self._recent(k, now)
                if len(q) >= max_fails:
                    wait = max(wait, max(1, int(window - (now - q[0]))))
        return wait

    def fail(self, ip, username=None):
        now = time.time()
        with self._lock:
            for k in self._keys(ip, username):
                q = self._recent(k, now)
                q.append(now)
                self._fails[k] = q

    def success(self, ip, username=None):
        with self._lock:
            for k in self._keys(ip, username):
                self._fails.pop(k, None)


login_limiter = LoginLimiter()


# ---------- 全局并发闸门 ----------
class Gate:
    """同时处理的问答请求不超过 limit 个；超出的在 enter 中排队。"""

    def __init__(self, limit=None):
        self.limit = limit or env_int("MAX_CONCURRENT_CHATS", 3)
        self._sem = threading.BoundedSemaphore(self.limit)
        self._lock = threading.Lock()
        self.waiting = 0

    def enter(self, on_wait=None, timeout=None):
        """取得处理名额。没有空位时先调用 on_wait(排在第几位) 再排队；timeout 秒内排不上返回 False。"""
        if self._sem.acquire(blocking=False):
            return True
        with self._lock:
            self.waiting += 1
            position = self.waiting
        try:
            if on_wait:
                on_wait(position)
            return self._sem.acquire(timeout=timeout if timeout is not None else env_int("QUEUE_TIMEOUT_S", 120))
        finally:
            with self._lock:
                self.waiting -= 1

    def leave(self):
        self._sem.release()


gate = Gate()
