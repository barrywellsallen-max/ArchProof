# -*- coding: utf-8 -*-
"""阶段 2 任务 ①单元测试：账号与身份、密保、改密与重置、后台停用与临时密码、管理员改账号、注册上限、失败计数、旧邀请码退役。

全部使用临时 SQLite 数据库与替身，不调用任何真实模型。
"""
import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_accounts.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, auth, core, store  # noqa: E402
from agent.app import app  # noqa: E402


def fresh_db(tc):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    tc.addCleanup(tmp.cleanup)
    p = mock.patch.object(store, "DB_PATH", Path(tmp.name) / "accounts_test.db")
    p.start()
    tc.addCleanup(p.stop)
    store.init()
    auth.init()
    admin.init()
    auth.login_limiter._fails.clear()
    auth.register_limiter.clear()
    admin.limiter._fails.clear()


class TestAccountsAndAuth(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_register_rules_reserved_and_normalization(self):
        c = TestClient(app)
        # 用户名不合规：太短、太长、非法字符
        for bad_user in ("ab", "a" * 21, "lin-arch", "lin arch", "user@1", ""):
            r = c.post("/api/auth/register", json={"username": bad_user, "password": "valid-pass-123"})
            self.assertEqual((r.status_code, r.json()["code"]), (400, "invalid_input"), bad_user)
        # 保留名：local / admin（含大小写与全角 NFKC）
        for reserved in ("local", "LOCAL", "ＬＯＣＡＬ", "admin", "Admin", "ＡＤＭＩＮ"):
            r = c.post("/api/auth/register", json={"username": reserved, "password": "valid-pass-123"})
            self.assertEqual((r.status_code, r.json()["code"]), (400, "invalid_input"), reserved)
            self.assertIn("不可注册", r.json()["detail"])
        # 密码不合规（少于 8 位）；8 位密码可成功注册（与管理员至少 10 位区分）
        r = c.post("/api/auth/register", json={"username": "lin_arch", "password": "1234567"})
        self.assertEqual((r.status_code, r.json()["code"]), (400, "invalid_input"))
        self.assertIn("8", r.json()["detail"])
        r8 = c.post("/api/auth/register", json={"username": "user_8pw", "password": "12345678"})
        self.assertEqual((r8.status_code, r8.json()["created"]), (200, True))

        # 注册（阶段 5 起与登录分开）：允许字母、数字、下划线与中文；去首尾空格 + NFKC + 转小写后存储
        r = c.post("/api/auth/register", json={"username": "  Ｌｉｎ＿建筑０１  ", "password": "valid-pass-123"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["ok"], body["created"], body["need_secq"], body["must_change"]), (True, True, True, False))
        self.assertEqual(body["username"], "lin_建筑01")
        self.assertIn(auth.COOKIE_NAME, r.cookies)

        # 大小写与全角视为同名：用不同大小写但正确密码可登录同一账号（created=False）
        c2 = TestClient(app)
        r2 = c2.post("/api/auth/login", json={"username": "LIN_建筑01", "password": "valid-pass-123"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual((r2.json()["created"], r2.json()["uid"], r2.json()["username"]), (False, body["uid"], "lin_建筑01"))

    def test_wrong_password_exact_canvas_message(self):
        auth.create_user("lin_arch", "lin-arch-2026", secq="问题", secq_answer="答案")
        c = TestClient(app)
        r = c.post("/api/auth/login", json={"username": "LIN_ARCH", "password": "wrong-password"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json(), {
            "code": "wrong_credentials",
            "detail": "用户名或密码不正确",
        })

    def test_disabled_account_403_and_invalidates_token(self):
        inv = auth.create_user("lin_arch", "lin-arch-2026", secq="问题", secq_answer="答案")
        c = TestClient(app)
        self.assertEqual(c.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)
        self.assertEqual(c.get("/api/me").status_code, 200)

        # 停用账号：旧令牌立即失效（401），再次登录返回 403 account_disabled
        self.assertTrue(auth.set_disabled(inv["uid"], True))
        r_me = c.get("/api/me")
        self.assertEqual((r_me.status_code, r_me.json()["code"]), (401, "unauthorized"))
        r_login = TestClient(app).post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"})
        self.assertEqual(r_login.status_code, 403)
        self.assertEqual(r_login.json(), {"code": "account_disabled", "detail": "账号已停用，请联系管理员。"})

        # 恢复后可重新登录
        self.assertTrue(auth.set_disabled(inv["uid"], False))
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)

    def test_need_secq_428_gate_and_set_secq(self):
        c = TestClient(app)
        r = c.post("/api/auth/register", json={"username": "new_user", "password": "valid-pass-123"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["need_secq"])

        # 未设密保时：/api/me、/api/health、/api/auth/* 可访问；其余 /api/* 与 /figures/* 返回 428 need_secq
        self.assertEqual(c.get("/api/me").status_code, 200)
        self.assertTrue(c.get("/api/me").json()["need_secq"])
        for method, path in (("get", "/api/standards"), ("get", "/api/sessions"), ("post", "/api/chat"), ("get", "/figures/test.png")):
            resp = getattr(c, method)(path)
            self.assertEqual(resp.status_code, 428, path)
            self.assertEqual(resp.json(), {"code": "need_secq", "detail": "请先完成账号设置。"})

        # 密保问题与答案校验
        self.assertEqual(c.post("/api/auth/secq", json={"question": "", "answer": "华东院"}).status_code, 400)
        self.assertEqual(c.post("/api/auth/secq", json={"question": "问" * 51, "answer": "华东院"}).status_code, 400)
        self.assertEqual(c.post("/api/auth/secq", json={"question": "我的设计院？", "answer": "   "}).status_code, 400)

        # 设置密保成功后解锁
        r_secq = c.post("/api/auth/secq", json={"question": "你第一份工作所在的设计院叫什么？", "answer": "  华东Ａ院  "})
        self.assertEqual(r_secq.status_code, 200)
        self.assertFalse(c.get("/api/me").json()["need_secq"])
        self.assertEqual(c.get("/api/standards").status_code, 200)

    def test_get_secq_existing_and_nonexistent_stable_and_counts_fail(self):
        auth.create_user("lin_arch", "lin-arch-2026", secq="我的自定义密保问题是什么？", secq_answer="答案")
        c = TestClient(app)

        # 已存在且已设密保：返回真实问题，不计入失败
        r1 = c.get("/api/auth/secq", params={"username": "LIN_ARCH"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["question"], "我的自定义密保问题是什么？")
        self.assertEqual(auth.login_limiter.retry_after("testclient", "lin_arch"), 0)
        self.assertFalse(auth.login_limiter._fails)

        # 不存在的用户名：返回预设问题之一，且同一用户名（含大小写与全角）每次固定相同，并计入失败计数
        q_a = c.get("/api/auth/secq", params={"username": "ghost_user"}).json()["question"]
        q_b = c.get("/api/auth/secq", params={"username": "  ＧＨＯＳＴ＿ＵＳＥＲ  "}).json()["question"]
        self.assertIn(q_a, auth.PRESET_SECQS)
        self.assertEqual(q_a, q_b)
        self.assertEqual(len(auth.login_limiter._fails["user:ghost_user"]), 2)

        # 存在但尚未设密保的账号：同样返回固定预设问题并计入失败
        auth.create_user("no_secq_user", "lin-arch-2026")
        q_c = c.get("/api/auth/secq", params={"username": "no_secq_user"}).json()["question"]
        self.assertIn(q_c, auth.PRESET_SECQS)
        self.assertEqual(len(auth.login_limiter._fails["user:no_secq_user"]), 1)

    def test_reset_password_revokes_old_tokens_and_counts_failures(self):
        auth.create_user("lin_arch", "lin-arch-2026", secq="你第一份工作所在的设计院叫什么？", secq_answer="华东Design院")
        old_client = TestClient(app)
        self.assertEqual(old_client.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)

        c = TestClient(app)
        # 答错、空答案或用户名不存在：同一 401 文案并计入失败（不抛 500）
        r_bad1 = c.post("/api/auth/reset", json={"username": "lin_arch", "answer": "答错了", "new_password": "new-pass-2026"})
        r_bad2 = c.post("/api/auth/reset", json={"username": "no_such_user", "answer": "任意", "new_password": "new-pass-2026"})
        r_empty = c.post("/api/auth/reset", json={"username": "lin_arch", "answer": "   ", "new_password": "new-pass-2026"})
        for r_bad in (r_bad1, r_bad2, r_empty):
            self.assertEqual(r_bad.status_code, 401)
            self.assertEqual(r_bad.json(), {"code": "reset_failed", "detail": "用户名或答案不正确。"})
        self.assertEqual(len(auth.login_limiter._fails["user:lin_arch"]), 2)
        self.assertEqual(len(auth.login_limiter._fails["user:no_such_user"]), 1)

        # 答对（答案去首尾空格、NFKC、大小写不敏感）：改密、撤销旧令牌、发新令牌直接登录
        r_ok = c.post("/api/auth/reset", json={"username": "LIN_ARCH", "answer": "  华东ｄｅｓｉｇｎ院  ", "new_password": "new-pass-2026"})
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.json()["ok"])
        self.assertEqual(c.get("/api/me").status_code, 200)
        # 旧会话令牌已失效
        self.assertEqual(old_client.get("/api/me").status_code, 401)
        # 旧密码不再可用，新密码可登录
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 401)
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": "lin_arch", "password": "new-pass-2026"}).status_code, 200)

    def test_change_password_keeps_current_token_and_revokes_others(self):
        auth.create_user("lin_arch", "lin-arch-2026", secq="问题", secq_answer="答案")
        c1, c2 = TestClient(app), TestClient(app)
        self.assertEqual(c1.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)
        self.assertEqual(c2.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)

        # 旧密码错误 → 401
        r_wrong = c1.post("/api/auth/password", json={"old_password": "wrong", "new_password": "new-pass-2026"})
        self.assertEqual((r_wrong.status_code, r_wrong.json()["code"]), (401, "wrong_password"))
        # 新密码太短 → 400
        r_short = c1.post("/api/auth/password", json={"old_password": "lin-arch-2026", "new_password": "short"})
        self.assertEqual((r_short.status_code, r_short.json()["code"]), (400, "invalid_password"))

        # 改密成功：当前令牌 c1 保留，其他令牌 c2 失效
        r_ok = c1.post("/api/auth/password", json={"old_password": "lin-arch-2026", "new_password": "new-pass-2026"})
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(c1.get("/api/me").status_code, 200)
        self.assertEqual(c2.get("/api/me").status_code, 401)

    def test_temp_password_flow_clears_secq_and_revokes_tokens(self):
        admin.create_admin("boss", "admin-pass-123")
        adm = TestClient(app)
        self.assertEqual(adm.post("/api/admin/login", json={"username": "boss", "password": "admin-pass-123"}).status_code, 200)

        inv = auth.create_user("lin_arch", "lin-arch-2026", secq="原问题", secq_answer="原答案")
        uid = inv["uid"]
        old_client = TestClient(app)
        self.assertEqual(old_client.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)

        # 非 users 表账号（含不存在或旧邀请码用户）返回 404
        old_inv = auth.create_invite()
        self.assertEqual(adm.post(f"/api/admin/users/{old_inv['uid']}/temp-password").status_code, 404)
        self.assertEqual(adm.post("/api/admin/users/U999/temp-password").status_code, 404)

        # 生成临时密码：响应只返回一次 12 位临时密码，库里不存明文，密保已清空，旧令牌立即失效
        r_tmp = adm.post(f"/api/admin/users/{uid}/temp-password")
        self.assertEqual(r_tmp.status_code, 200)
        temp_pw = r_tmp.json()["temp_password"]
        self.assertEqual(len(temp_pw), 12)
        self.assertTrue(all(ch in auth.ALPHABET for ch in temp_pw))
        row = auth.get_user_by_uid(uid)
        self.assertNotIn(temp_pw, row["pw_hash"])
        self.assertEqual((row["must_change"], row["secq"], row["secq_hash"]), (1, None, None))
        self.assertEqual(old_client.get("/api/me").status_code, 401)

        # 用户用临时密码登录：返回 must_change=True, need_secq=True
        c = TestClient(app)
        r_login = c.post("/api/auth/login", json={"username": "lin_arch", "password": temp_pw})
        self.assertEqual(r_login.status_code, 200)
        self.assertEqual((r_login.json()["must_change"], r_login.json()["need_secq"]), (True, True))

        # must_change=1 时：其他接口返回 428 must_change（优先于 need_secq），且未改密前不能先设密保
        self.assertEqual(c.get("/api/standards").json()["code"], "must_change")
        r_secq_early = c.post("/api/auth/secq", json={"question": "新问题", "answer": "新答案"})
        self.assertEqual((r_secq_early.status_code, r_secq_early.json()["code"]), (428, "must_change"))

        # must_change=1 时改密码不需要旧密码；改完 must_change=0，但仍需重设密保（428 need_secq）
        r_pw = c.post("/api/auth/password", json={"old_password": "", "new_password": "brand-new-pass"})
        self.assertEqual(r_pw.status_code, 200)
        self.assertEqual((r_pw.json()["must_change"], r_pw.json()["need_secq"]), (False, True))
        self.assertEqual(c.get("/api/standards").json()["code"], "need_secq")

        # 重设密保后正常使用
        self.assertEqual(c.post("/api/auth/secq", json={"question": "新密保问题？", "answer": "新答案"}).status_code, 200)
        self.assertEqual(c.get("/api/standards").status_code, 200)

    def test_login_limiter_by_ip_and_by_username_independently(self):
        auth.create_user("user_a", "pass-123456", secq="问题", secq_answer="答案")
        auth.create_user("user_b", "pass-123456", secq="问题", secq_answer="答案")
        c = TestClient(app)
        with mock.patch.dict(os.environ, {"LOGIN_MAX_FAILS": "3"}):
            # 1) 按用户名计数：不同 IP 连续针对 user_a 输错 3 次 → user_a 在新 IP 上也被锁，但 user_b 在新 IP 上可正常登录
            for i in range(3):
                r = c.post("/api/auth/login", json={"username": "user_a", "password": "wrong"}, headers={"X-Real-IP": f"10.0.0.{i+1}"})
                self.assertEqual(r.status_code, 401)
            r_locked_user = c.post("/api/auth/login", json={"username": "user_a", "password": "pass-123456"}, headers={"X-Real-IP": "10.0.0.99"})
            self.assertEqual((r_locked_user.status_code, r_locked_user.json()["code"]), (429, "login_locked"))
            self.assertGreater(r_locked_user.json()["retry_after_s"], 0)
            r_other_user = c.post("/api/auth/login", json={"username": "user_b", "password": "pass-123456"}, headers={"X-Real-IP": "10.0.0.99"})
            self.assertEqual(r_other_user.status_code, 200)

            auth.login_limiter._fails.clear()
            # 2) 按 IP 计数：同一 IP 针对不同不存在用户名查询密保 3 次 → 该 IP 被锁，即使登录正常账号 user_b 也返回 429
            for i in range(3):
                r = c.get("/api/auth/secq", params={"username": f"nonexistent_{i}"}, headers={"X-Real-IP": "10.0.1.1"})
                self.assertEqual(r.status_code, 200)
            r_locked_ip = c.post("/api/auth/login", json={"username": "user_b", "password": "pass-123456"}, headers={"X-Real-IP": "10.0.1.1"})
            self.assertEqual((r_locked_ip.status_code, r_locked_ip.json()["code"]), (429, "login_locked"))

    def test_register_daily_limit_per_ip(self):
        c = TestClient(app)
        self.assertEqual(auth.register_daily_limit(), 10)
        with mock.patch.dict(os.environ, {"REGISTER_DAILY_LIMIT_PER_IP": "2"}):
            self.assertEqual(c.post("/api/auth/register", json={"username": "reg_user_1", "password": "valid-pass-123"}, headers={"X-Real-IP": "1.2.3.4"}).status_code, 200)
            self.assertEqual(c.post("/api/auth/register", json={"username": "reg_user_2", "password": "valid-pass-123"}, headers={"X-Real-IP": "1.2.3.4"}).status_code, 200)
            # 第 3 个新账号达到上限 → 429 register_limited
            r_lim = c.post("/api/auth/register", json={"username": "reg_user_3", "password": "valid-pass-123"}, headers={"X-Real-IP": "1.2.3.4"})
            self.assertEqual(r_lim.status_code, 429)
            self.assertEqual(r_lim.json(), {
                "code": "register_limited",
                "detail": "今天从这个网络注册的账号已达上限，请明天再试或使用已有账号。",
            })
            # 同一 IP 登录已有账号不受注册上限影响
            self.assertEqual(c.post("/api/auth/login", json={"username": "reg_user_1", "password": "valid-pass-123"}, headers={"X-Real-IP": "1.2.3.4"}).status_code, 200)
            # 另一个 IP 仍可正常注册
            self.assertEqual(c.post("/api/auth/register", json={"username": "reg_user_3", "password": "valid-pass-123"}, headers={"X-Real-IP": "1.2.3.5"}).status_code, 200)

    def test_admin_update_account_invalidates_admin_tokens(self):
        admin.create_admin("admin1", "old-admin-pass")
        admin.manage_admin("admin1", "add", "admin2", "old-admin-pass")
        c = TestClient(app)
        self.assertEqual(c.post("/api/admin/login", json={"username": "admin1", "password": "old-admin-pass"}).status_code, 200)

        # 旧密码不对 → 401
        self.assertEqual(c.post("/api/admin/account", json={"old_password": "wrong", "new_username": "admin1_new"}).status_code, 401)
        # 未给任何修改项、与其他管理员重名、或新密码不足 10 位（9 位） → 400
        self.assertEqual(c.post("/api/admin/account", json={"old_password": "old-admin-pass"}).status_code, 400)
        self.assertEqual(c.post("/api/admin/account", json={"old_password": "old-admin-pass", "new_username": "admin2"}).status_code, 400)
        r_9pw = c.post("/api/admin/account", json={"old_password": "old-admin-pass", "new_password": "123456789"})
        self.assertEqual((r_9pw.status_code, r_9pw.json()["code"]), (400, "invalid_account"))
        self.assertIn("10", r_9pw.json()["detail"])

        # 修改用户名与密码成功 → 所有 admin_tokens 失效，原客户端再调后台接口返回 401
        r = c.post("/api/admin/account", json={"old_password": "old-admin-pass", "new_username": "admin1_new", "new_password": "new-admin-pass"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "username": "admin1_new"})
        self.assertEqual(c.get("/api/admin/me").status_code, 401)

        # 用新用户名与新密码可重新登录
        self.assertEqual(c.post("/api/admin/login", json={"username": "admin1", "password": "old-admin-pass"}).status_code, 401)
        self.assertEqual(c.post("/api/admin/login", json={"username": "admin1_new", "password": "new-admin-pass"}).status_code, 200)
        self.assertEqual(c.get("/api/admin/me").json()["username"], "admin1_new")

    def test_old_invite_login_removed_and_old_tokens_rejected(self):
        # 已有邀请码用户 U001、U002
        inv1 = auth.create_invite("建筑")
        inv2 = auth.create_invite("结构")
        self.assertEqual((inv1["uid"], inv2["uid"]), ("U001", "U002"))

        # 新注册账号的 uid 从 U003 继续递增，不与已有邀请码用户重复
        user = auth.create_user("lin_arch", "lin-arch-2026", secq="问题", secq_answer="答案")
        self.assertEqual(user["uid"], "U003")

        c = TestClient(app)
        # POST /api/login 在线模式已删除，实际返回 404
        r_old_login = c.post("/api/login", json={"code": inv1["code"]})
        self.assertEqual(r_old_login.status_code, 404)

        # 旧邀请码在 login_tokens 表里的令牌，无论作为 session_token 还是 invite_token Cookie，一律不认
        old_tok = auth.issue_token(inv1["code"])
        c.cookies.set("invite_token", old_tok)
        self.assertEqual(c.get("/api/me").status_code, 401)
        c.cookies.set(auth.COOKIE_NAME, old_tok)
        self.assertEqual(c.get("/api/me").status_code, 401)

        # 即使是有效账号的令牌，放在旧 Cookie 名 invite_token 下也不被接受
        c_valid = TestClient(app)
        valid_tok = auth.issue_token(user["uid"])
        c_valid.cookies.set("invite_token", valid_tok)
        self.assertEqual(c_valid.get("/api/me").status_code, 401)

    def test_new_account_chat_writes_uid_to_sessions_turns_and_usage(self):
        user = auth.create_user("lin_arch", "lin-arch-2026", secq="问题", secq_answer="答案")
        uid = user["uid"]
        c = TestClient(app)
        self.assertEqual(c.post("/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}).status_code, 200)

        with mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(core.glm, "chat", return_value=({"content": "你好"}, {}, 1)):
            r = c.post("/api/chat", json={"session_id": "sid-acct-1", "message": "你好"})
        self.assertEqual(r.status_code, 200)
        with store._lock, store._conn() as conn:
            s_code = conn.execute("SELECT invite_code FROM sessions WHERE id='sid-acct-1'").fetchone()["invite_code"]
            t_code = conn.execute("SELECT invite_code FROM turns WHERE session_id='sid-acct-1'").fetchone()["invite_code"]
            u_cnt = conn.execute("SELECT count FROM usage_daily WHERE code=?", (uid,)).fetchone()["count"]
        self.assertEqual((s_code, t_code, u_cnt), (uid, uid, 1))

    def test_account_cli_script(self):
        from scripts import account
        user = auth.create_user("cli_user", "lin-arch-2026", secq="问题", secq_answer="答案")
        uid = user["uid"]

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(account.main(["list"]), 0)
            self.assertEqual(account.main(["disable", uid]), 0)
            self.assertEqual(account.main(["enable", uid]), 0)
            self.assertEqual(account.main(["temp-password", uid]), 0)
            self.assertEqual(account.main(["disable", "U999"]), 1)
        text = out.getvalue()
        self.assertIn("cli_user", text)
        self.assertNotIn("scrypt$", text)
        self.assertIn(f"已为 {uid} 生成临时密码", text)
        self.assertEqual(auth.get_user_by_uid(uid)["must_change"], 1)

        # 本地模式下只提示后退出 0
        out_local = io.StringIO()
        with mock.patch.dict(os.environ, {"APP_MODE": "local"}), contextlib.redirect_stdout(out_local):
            self.assertEqual(account.main(["list"]), 0)
        self.assertIn("本地模式没有管理员与账号", out_local.getvalue())


if __name__ == "__main__":
    unittest.main()
