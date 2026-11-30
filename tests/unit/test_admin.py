# -*- coding: utf-8 -*-
"""5.1 步单元测试：管理员账号与登录（加盐慢哈希、锁定、独立 Cookie）、用户编号与画像标签、统计口径、日志筛选与导出、
问题解决确认接口与规定任务划分。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_admin -v
每个用例用独立的临时数据库；不调用任何网络接口。
"""
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_admin.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, admin_stats, auth, core, store  # noqa: E402
from agent.app import app  # noqa: E402

PASSWORD = "correct-horse-1"


def fresh_db(test):
    """给当前用例一个全新的临时数据库。"""
    db = Path(tempfile.mkdtemp()) / "t.db"
    p = mock.patch.object(store, "DB_PATH", db)
    p.start()
    test.addCleanup(p.stop)
    admin.init()
    admin.limiter._fails.clear()
    auth.login_limiter._fails.clear()


def add_turn(code, sid, message="问题", mode="FULL", feedback=None, reason="", total_ms=10000, result=None, tools=None, full=None, at=None):
    """写一轮问答（会话不存在时先建），可指定反馈、耗时、异常标记用的 result / tools、完整结果与时间。"""
    store.get_session(sid, owner=code)
    tid, _ = store.add_turn(sid, {"user_message": message, "rewritten": "", "route": "DIRECT_RETRIEVAL", "answer_mode": mode, "answer": "回答",
                                  "tools": tools or [], "citations": [{"standard_code": "GB 55037-2022", "clause_id": "2.2.8", "used": True}],
                                  "stages": {"total_ms": total_ms}, "tokens": 10, "project": {}, "result": result or {}, "invite_code": code})
    if feedback is not None:
        store.add_feedback(sid, tid, feedback, reason)
    if full is not None:
        store.save_full_result(tid, full)
    if at is not None:
        with store._lock, store._conn() as c:
            c.execute("UPDATE turns SET created_at=? WHERE id=?", (at, tid))
    return tid


def admin_client(username="boss"):
    if admin.list_admins():
        owner = admin.owner_account()['username']
        temp = admin.manage_admin(owner, 'add', username, PASSWORD)
        admin.update_account(username, temp, new_password=PASSWORD)
    else:
        admin.create_admin(username, PASSWORD)
    c = TestClient(app)
    r = c.post("/api/admin/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


class TestPasswordHash(unittest.TestCase):
    def test_scrypt_salted_and_verifiable(self):
        h1, h2 = admin.hash_password(PASSWORD), admin.hash_password(PASSWORD)
        self.assertTrue(h1.startswith("scrypt$"))
        self.assertNotEqual(h1, h2)                        # 每次随机盐
        self.assertNotIn(PASSWORD, h1)
        self.assertTrue(admin.verify_password(PASSWORD, h1))
        self.assertFalse(admin.verify_password("wrong-password-1", h1))
        self.assertFalse(admin.verify_password(PASSWORD, "plaintext"))
        self.assertFalse(admin.verify_password(PASSWORD, "md5$1$2$3$aa$bb"))

    def test_strength_and_duplicates(self):
        fresh_db(self)
        with self.assertRaises(ValueError):
            admin.create_admin("a", "short")
        admin.create_admin("boss", PASSWORD)
        with self.assertRaises(ValueError):
            admin.create_admin("boss", PASSWORD)
        with store._lock, store._conn() as c:             # 库里只有哈希
            stored = c.execute("SELECT pw_hash FROM admin_users").fetchone()[0]
        self.assertNotIn(PASSWORD, stored)


class TestAdminLogin(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_all_admin_api_need_login(self):
        c = TestClient(app)
        for method, url in (("get", "/api/admin/me"), ("get", "/api/admin/overview"), ("get", "/api/admin/logs"), ("get", "/api/admin/logs/1"),
                            ("get", "/api/admin/logs/export"), ("get", "/api/admin/users"), ("post", "/api/admin/users"),
                            ("patch", "/api/admin/users/U001"), ("post", "/api/admin/users/U001/disable"), ("post", "/api/admin/users/U001/enable")):
            self.assertEqual(getattr(c, method)(url).status_code, 401, url)

    def test_login_logout_cookie(self):
        admin.create_admin("boss", PASSWORD)
        c = TestClient(app)
        self.assertEqual(c.post("/api/admin/login", json={"username": "boss", "password": "wrong-password-1"}).status_code, 401)
        self.assertEqual(c.post("/api/admin/login", json={"username": "nobody", "password": PASSWORD}).status_code, 401)
        r = c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD})
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("admin_token=", cookie)
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        self.assertIn(f"max-age={7 * 24 * 3600}", cookie)             # 有效期 7 天
        self.assertEqual(c.get("/api/admin/me").json()["username"], "boss")
        self.assertIsNotNone(next(a for a in admin.list_admins() if a["username"] == "boss")["last_login_at"])
        self.assertEqual(c.post("/api/admin/logout").status_code, 200)
        self.assertEqual(c.get("/api/admin/me").status_code, 401)

    def test_admin_and_user_cookies_are_separate(self):
        admin.create_admin("boss", PASSWORD)
        auth.create_user("user_sep", "test-pass-123", secq="问题", secq_answer="答案")
        user = TestClient(app)
        self.assertEqual(user.post("/api/auth/login", json={"username": "user_sep", "password": "test-pass-123"}).status_code, 200)
        self.assertEqual(user.get("/api/admin/overview").status_code, 401)        # 用户登录不能进后台
        adm = admin_client("boss2")
        self.assertEqual(adm.get("/api/me").status_code, 401)                      # 管理员登录也不能当用户用
        self.assertEqual(adm.get("/api/sessions").status_code, 401)

    def test_login_lock_by_ip(self):
        admin.create_admin("boss", PASSWORD)
        c = TestClient(app)
        with mock.patch.dict(os.environ, {"LOGIN_MAX_FAILS": "3"}):
            for _ in range(3):
                self.assertEqual(c.post("/api/admin/login", json={"username": "boss", "password": "wrong-password-1"}).status_code, 401)
            r = c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD})      # 锁定后即使密码正确也拒绝
            self.assertEqual((r.status_code, r.json()["code"]), (429, "login_locked"))
            ok = c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD}, headers={"X-Real-IP": "9.9.9.9"})
            self.assertEqual(ok.status_code, 200)                                  # 别的 IP 不受影响

    def test_disabled_account_and_password_change(self):
        c = admin_client("boss")
        self.assertEqual(c.get("/api/admin/me").status_code, 200)
        self.assertTrue(admin.set_password("boss", "another-pass-22"))             # 改密码：已登录的浏览器全部退出
        self.assertEqual(c.get("/api/admin/me").status_code, 401)
        self.assertEqual(TestClient(app).post("/api/admin/login", json={"username": "boss", "password": PASSWORD}).status_code, 401)
        c2 = TestClient(app)
        self.assertEqual(c2.post("/api/admin/login", json={"username": "boss", "password": "another-pass-22"}).status_code, 200)
        admin.set_disabled("boss", True)
        self.assertEqual(c2.get("/api/admin/me").status_code, 401)                  # 停用立即失效
        self.assertEqual(TestClient(app).post("/api/admin/login", json={"username": "boss", "password": "another-pass-22"}).status_code, 401)
        admin.set_disabled("boss", False)
        self.assertEqual(TestClient(app).post("/api/admin/login", json={"username": "boss", "password": "another-pass-22"}).status_code, 200)

    def test_allowed_ips(self):
        admin.create_admin("boss", PASSWORD)
        c = TestClient(app)
        with mock.patch.dict(os.environ, {"ADMIN_ALLOWED_IPS": "1.2.3.4, 5.6.7.8"}):
            r = c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD}, headers={"X-Real-IP": "9.9.9.9"})
            self.assertEqual((r.status_code, r.json()["code"]), (403, "ip_not_allowed"))
            self.assertEqual(c.post("/api/admin/login", json={"username": "boss", "password": PASSWORD}, headers={"X-Real-IP": "5.6.7.8"}).status_code, 200)
            self.assertEqual(c.get("/api/admin/me", headers={"X-Real-IP": "9.9.9.9"}).status_code, 403)
        self.assertEqual(c.get("/api/admin/me").status_code, 200)                   # 为空表示不限制

    def test_cli_creates_admin_without_echo(self):
        from scripts import admin as cli
        run = lambda args, **kw: cli.main(args, tty_checker=lambda: True, **kw)
        self.assertEqual(run(["create", "cli-boss"], password_reader=lambda: PASSWORD), 0)
        self.assertEqual(run(["create", "cli-boss"], password_reader=lambda: PASSWORD), 2)
        self.assertEqual(run(["create", "weak"], password_reader=lambda: "short"), 2)
        self.assertEqual(run(["passwd", "cli-boss"], password_reader=lambda: "brand-new-pass-3",
                             current_password_reader=lambda _: PASSWORD), 0)
        self.assertEqual(run(["passwd", "nobody"], password_reader=lambda: PASSWORD,
                             current_password_reader=lambda _: "brand-new-pass-3"), 2)
        self.assertEqual(run(["disable", "cli-boss"], current_password_reader=lambda _: "brand-new-pass-3"), 2)
        temp = admin.manage_admin('cli-boss', 'add', 'helper', 'brand-new-pass-3')
        self.assertEqual(run(["disable", "helper"], current_password_reader=lambda _: "brand-new-pass-3"), 0)
        self.assertEqual(run(["enable", "helper"], current_password_reader=lambda _: "brand-new-pass-3"), 0)
        self.assertEqual(run(["list"]), 0)
        self.assertIsNone(admin.login("cli-boss", PASSWORD))
        self.assertIsNotNone(admin.login("cli-boss", "brand-new-pass-3"))


class TestUsersAndTags(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_uid_sequential_and_never_reused(self):
        codes = [auth.create_invite() for _ in range(3)]
        self.assertEqual([c["uid"] for c in codes], ["U001", "U002", "U003"])
        self.assertEqual(len({c["code"] for c in codes}), 3)
        self.assertFalse(any(c["uid"][1:] in c["code"] for c in codes))             # 邀请码是随机的，与编号无关
        auth.set_disabled("U002", True)                                              # 停用的编号不会被回收
        self.assertEqual(auth.create_invite()["uid"], "U004")
        with store._lock, store._conn() as c:                                        # 即使最后一条被物理删除，编号也不重复使用
            c.execute("DELETE FROM invites WHERE uid='U004'")
        self.assertEqual(auth.create_invite()["uid"], "U005")

    def test_existing_invites_get_uids_in_creation_order(self):
        with store._lock, store._conn() as c:                                        # 模拟 5.1 步之前的库：没有 uid / 标签列的邀请码表
            c.execute("DROP TABLE invites")
            c.execute("CREATE TABLE invites (code TEXT PRIMARY KEY, note TEXT DEFAULT '', disabled INTEGER DEFAULT 0, created_at REAL)")
            for i, code in enumerate(("AAAA1111", "BBBB2222", "CCCC3333")):
                c.execute("INSERT INTO invites(code, note, created_at) VALUES (?,?,?)", (code, f"旧备注{i}", 1000 + i))
            c.execute("DELETE FROM meta")
        auth.init()
        rows = {r["code"]: r for r in auth.list_invites()}
        self.assertEqual([rows[c]["uid"] for c in ("AAAA1111", "BBBB2222", "CCCC3333")], ["U001", "U002", "U003"])
        self.assertEqual(auth.create_invite()["uid"], "U004")
        self.assertEqual(admin_stats.users(), [])                                    # 旧邀请码数据归档，后台用户列表不显示
        auth.create_user("acct_after_invite", "test-pass-123", secq="问题", secq_answer="答案")
        shown = [k for r in admin_stats.users() for k in r]
        self.assertNotIn("note", shown)                                              # 不含备注

    def test_tags_validation_create_and_edit(self):
        r = auth.create_invite("结构", "3–5 年", "设计院")
        inv = auth.get_invite(r["code"])
        self.assertEqual((inv["major"], inv["years"], inv["org"]), ("结构", "3–5 年", "设计院"))
        for bad in ({"major": "法务"}, {"years": "20 年"}, {"org": "政府"}):
            with self.assertRaises(ValueError):
                auth.create_invite(**bad)
        self.assertTrue(auth.update_tags(r["uid"], "暖通", "10 年以上", ""))         # 整体替换，没写的清空
        inv = auth.get_invite(r["code"])
        self.assertEqual((inv["major"], inv["years"], inv["org"]), ("暖通", "10 年以上", ""))
        with self.assertRaises(ValueError):
            auth.update_tags(r["uid"], "不存在的专业")
        self.assertFalse(auth.update_tags("U999", "建筑"))
        self.assertEqual(auth.create_invite()["uid"], "U002")                         # 标签选填

    def test_admin_api_create_edit_disable_enable(self):
        c = admin_client()
        # 阶段 2 任务 ⑥：POST /api/admin/users 已退役，返回 410 invites_retired
        r410 = c.post("/api/admin/users", json={"major": "电气", "years": "5–10 年", "org": "咨询"})
        self.assertEqual((r410.status_code, r410.json()["code"]), (410, "invites_retired"))

        acct = auth.create_user("user_adm_1", "test-pass-123", secq="问题", secq_answer="答案")
        uid = acct["uid"]
        self.assertEqual(c.patch(f"/api/admin/users/{uid}", json={"major": "电气", "years": "5–10 年", "org": "咨询"}).status_code, 200)
        listing = c.get("/api/admin/users").json()["users"]
        self.assertEqual(len(listing), 1)
        u = listing[0]
        self.assertNotIn("pw_hash", json.dumps(listing))
        self.assertEqual((u["username"], u["major"], u["years"], u["org"], u["disabled"], u["turns"], u["used_today"]),
                         ("user_adm_1", "电气", "5–10 年", "咨询", False, 0, 0))
        self.assertEqual(c.patch(f"/api/admin/users/{uid}", json={"major": "法务"}).status_code, 422)
        self.assertEqual(c.patch(f"/api/admin/users/{uid}", json={"major": "建筑", "years": "3 年以下", "org": "施工"}).status_code, 200)
        self.assertEqual(c.get("/api/admin/users").json()["users"][0]["major"], "建筑")
        self.assertEqual(c.patch("/api/admin/users/U999", json={"major": "建筑"}).status_code, 404)
        # 停用后账号立即失效，恢复后可再次登录；旧邀请码返回 404
        old_inv = auth.create_invite("建筑")
        self.assertEqual(c.post(f"/api/admin/users/{old_inv['uid']}/disable").status_code, 404)
        user = TestClient(app)
        self.assertEqual(user.post("/api/auth/login", json={"username": "user_adm_1", "password": "test-pass-123"}).status_code, 200)
        self.assertEqual(user.get("/api/me").status_code, 200)
        self.assertEqual(c.post(f"/api/admin/users/{uid}/disable").status_code, 200)
        self.assertTrue(c.get("/api/admin/users").json()["users"][0]["disabled"])
        self.assertEqual(user.get("/api/me").status_code, 401)
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": "user_adm_1", "password": "test-pass-123"}).status_code, 403)
        self.assertEqual(c.post(f"/api/admin/users/{uid}/enable").status_code, 200)
        self.assertFalse(c.get("/api/admin/users").json()["users"][0]["disabled"])
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": "user_adm_1", "password": "test-pass-123"}).status_code, 200)
        self.assertEqual(c.post("/api/admin/users/U404/disable").status_code, 404)

    def test_invite_cli_tags_and_uid(self):
        with self.subTest("旧邀请码脚本"):
            if not (Path(__file__).resolve().parents[2] / "scripts/invite.py").is_file():
                self.skipTest("公开副本不含旧邀请码命令；以下用户标签断言仍执行")
            from scripts import invite
            # 阶段 2 任务 ① 起在线模式下 invite.py 已停用并以非零退出；旧数据函数保留
            self.assertEqual(invite.main(["create", "--major", "建筑", "--years", "3–5 年", "--org", "设计院"]), 1)
        r = auth.create_invite("建筑", "3–5 年", "设计院")
        self.assertEqual(r["uid"], "U001")
        self.assertTrue(auth.update_tags("U001", "结构"))
        self.assertEqual(auth.get_invite(auth.resolve_code("U001"))["major"], "结构")
        self.assertTrue(auth.set_disabled("U001", True))
        self.assertEqual(auth.get_invite(auth.resolve_code("U001"))["disabled"], 1)
        self.assertTrue(auth.set_disabled("U001", False))

    def test_login_response_has_uid_not_note(self):
        inv = auth.create_user("user_uid_1", "test-pass-123", secq="问题", secq_answer="答案")
        c = TestClient(app)
        body = c.post("/api/auth/login", json={"username": "user_uid_1", "password": "test-pass-123"}).json()
        self.assertEqual(body["uid"], inv["uid"])
        self.assertNotIn("note", body)


class TestResolution(unittest.TestCase):
    """问题解决确认接口：归属校验、取值、历史保留、以最后一次为准。"""

    def setUp(self):
        fresh_db(self)
        ua = auth.create_user("user_res_a", "test-pass-123", secq="问题", secq_answer="答案")
        ub = auth.create_user("user_res_b", "test-pass-123", secq="问题", secq_answer="答案")
        self.ca, self.cb = ua["uid"], ub["uid"]
        self.a, self.b = TestClient(app), TestClient(app)
        self.a.post("/api/auth/login", json={"username": "user_res_a", "password": "test-pass-123"})
        self.b.post("/api/auth/login", json={"username": "user_res_b", "password": "test-pass-123"})
        add_turn(self.ca, "res-1")

    def test_confirm_change_and_history(self):
        r = self.a.post("/api/session/res-1/resolution", json={"value": "partial"})
        self.assertEqual((r.status_code, r.json()["resolution"]), (200, "partial"))
        self.assertGreater(r.json()["resolution_at"], 0)
        time.sleep(0.01)
        self.assertEqual(self.a.post("/api/session/res-1/resolution", json={"value": "resolved"}).status_code, 200)
        self.assertEqual(store.get_resolution("res-1")[0], "resolved")               # 以最后一次为准
        with store._lock, store._conn() as c:
            hist = [r["value"] for r in c.execute("SELECT value FROM resolutions WHERE session_id='res-1' ORDER BY id")]
        self.assertEqual(hist, ["partial", "resolved"])                                # 修改时保留历史
        self.assertEqual(self.a.get("/api/sessions").json()["sessions"][0]["resolution"], "resolved")
        self.assertEqual(self.a.get("/api/session/res-1/turns").json()["resolution"], "resolved")

    def test_values_and_ownership(self):
        for v in ("resolved", "partial", "unresolved", "skipped"):
            self.assertEqual(self.a.post("/api/session/res-1/resolution", json={"value": v}).status_code, 200)
        self.assertEqual(self.a.post("/api/session/res-1/resolution", json={"value": "maybe"}).status_code, 422)
        self.assertEqual(self.b.post("/api/session/res-1/resolution", json={"value": "resolved"}).status_code, 403)      # 他人的会话
        self.assertEqual(self.a.post("/api/session/nope-x/resolution", json={"value": "resolved"}).status_code, 404)
        self.assertEqual(TestClient(app).post("/api/session/res-1/resolution", json={"value": "resolved"}).status_code, 401)
        store.get_session("res-empty", owner=self.ca)                                    # 还没有回答的对话无需确认
        self.assertEqual(self.a.post("/api/session/res-empty/resolution", json={"value": "resolved"}).status_code, 409)
        self.a.delete("/api/session/res-1")
        self.assertEqual(self.a.post("/api/session/res-1/resolution", json={"value": "resolved"}).status_code, 404)

    def test_unconfirmed_by_default(self):
        self.assertIsNone(self.a.get("/api/sessions").json()["sessions"][0]["resolution"])
        self.assertIsNone(self.a.get("/api/session/res-1/turns").json()["resolution"])


class Seeded(unittest.TestCase):
    """造一批数据：3 个用户（专业不同）、多个对话、反馈、异常、不同时间。"""

    def setUp(self):
        fresh_db(self)
        env = mock.patch.dict(os.environ, {"TASK_QUESTION_COUNT": "2"})
        env.start()
        self.addCleanup(env.stop)
        self.u1 = auth.create_user("seed_u1", "test-pass-123", secq="问题", secq_answer="答案")
        self.u2 = auth.create_user("seed_u2", "test-pass-123", secq="问题", secq_answer="答案")
        self.u3 = auth.create_user("seed_u3", "test-pass-123", secq="问题", secq_answer="答案")
        admin_stats.update_user_tags(self.u1["uid"], "建筑")
        admin_stats.update_user_tags(self.u2["uid"], "结构")
        self.now = time.time()
        c1, c2 = self.u1["uid"], self.u2["uid"]
        # U001：4 条提问（前 2 条规定任务，后 2 条自主）；评价：👍、👎→改成👍（最新评价为准）、👎、未评价
        self.t1 = add_turn(c1, "s-a", "q1", "FULL", 1, total_ms=10000)
        self.t2 = add_turn(c1, "s-a", "q2", "LIMITED", -1, "引用不准确", total_ms=20000)
        store.add_feedback("s-a", self.t2, 1, "")                                      # 改主意：最新评价为 👍
        self.t3 = add_turn(c1, "s-b", "q3", "FULL", -1, "答非所问", total_ms=30000)
        self.t4 = add_turn(c1, "s-b", "q4", "CLARIFY", None, total_ms=40000)
        # U002：整轮超时失败、改用条文列表、调度降级各一条
        self.t5 = add_turn(c2, "s-c", "q5", "FALLBACK", None, total_ms=61000, result={"degraded": ["整轮超出时间预算，停止调度"]},
                           tools=[{"name": "regulation_qa", "error": "超时：x"}])
        self.t6 = add_turn(c2, "s-c", "q6", "SEARCH", None, total_ms=50000, result={"fallback_from": "regulation_qa", "fallback_error": "超时",
                                                                                      "degraded": ["regulation_qa 超时，已由代码改用条文列表"]})
        self.t7 = add_turn(c2, "s-d", "q7", "FULL", 1, total_ms=15000, result={"degraded": ["调度模型调用失败，按规则选择工具：x"]})
        store.set_resolution("s-a", "resolved")
        store.set_resolution("s-b", "partial")
        store.set_resolution("s-c", "unresolved")
        store.set_resolution("s-d", "skipped")
        # U003 昨天问过一条（用来测时间范围）
        self.t8 = add_turn(self.u3["uid"], "s-e", "q8", "CHAT", None, total_ms=3000, at=self.now - 3 * 86400)
        # 没有邀请码的旧数据不进统计
        store.get_session("s-old")
        store.add_turn("s-old", {"user_message": "旧", "rewritten": "", "route": "", "answer_mode": "FULL", "answer": "a", "tools": [], "citations": [],
                                 "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": ""})


class TestOverviewMetrics(Seeded):
    def test_counts_and_good_rate_use_latest_feedback(self):
        o = admin_stats.overview("all")
        self.assertEqual((o["turns"], o["answers"], o["participants"], o["sessions"]), (8, 8, 3, 5))
        self.assertEqual((o["up"], o["down"], o["unrated"]), (3, 1, 4))               # q1 👍；q2 最新 👍；q3 👎；q7 👍
        self.assertEqual(o["good_rate"]["num"], 3)
        self.assertEqual(o["good_rate"]["den"], 4)
        self.assertAlmostEqual(o["good_rate"]["rate"], 0.75)
        self.assertEqual((o["feedback_coverage"]["num"], o["feedback_coverage"]["den"]), (4, 8))

    def test_small_sample_flag(self):
        o = admin_stats.overview("all")
        self.assertTrue(o["good_rate"]["small"])                                        # 分母 4 < 20
        self.assertTrue(admin_stats.ratio(5, 19)["small"])
        self.assertFalse(admin_stats.ratio(5, 20)["small"])
        self.assertIsNone(admin_stats.ratio(0, 0)["rate"])

    def test_resolution_rate_excludes_skipped(self):
        o = admin_stats.overview("all")
        r = o["resolution"]
        self.assertEqual((r["resolved"], r["partial"], r["unresolved"], r["skipped"], r["confirmed"]), (1, 1, 1, 1, 3))
        self.assertEqual((r["rate"]["num"], r["rate"]["den"]), (1, 3))                  # 已解决 ÷ 已确认（不含跳过）
        self.assertEqual((o["confirm_rate"]["num"], o["confirm_rate"]["den"]), (3, 5))   # 已确认对话 ÷ 有回答的对话
        self.assertEqual(r["unconfirmed"], 1)                                            # s-e 没有确认

    def test_willingness_task_vs_self(self):
        o = admin_stats.overview("all")
        w = o["willingness"]
        # TASK_QUESTION_COUNT = 2：U001 的 q3、q4 为自主；U002 的 q7 为自主；U003 只有 1 条
        self.assertEqual((w["avg_self_turns"]["num"], w["avg_self_turns"]["den"]), (3, 3))
        self.assertEqual((w["task_done"]["num"], w["task_done"]["den"]), (2, 3))        # U001、U002 完成规定任务
        self.assertEqual(w["avg_active_days"]["den"], 3)
        self.assertEqual(w["avg_active_days"]["num"], 3)                                  # 三个用户各有 1 个活跃日
        self.assertEqual(o["task_question_count"], 2)

    def test_modes_abnormal_latency(self):
        o = admin_stats.overview("all")
        self.assertEqual(o["modes"]["FULL"], 3)
        self.assertEqual((o["modes"]["LIMITED"], o["modes"]["FALLBACK"], o["modes"]["SEARCH"], o["modes"]["CLARIFY"], o["modes"]["CHAT"]), (1, 1, 1, 1, 1))
        self.assertEqual(o["abnormal"], {"timeout": 1, "fallback": 1, "degraded": 3})
        lat = o["latency"]                                                               # 3、10、15、20、30、40、50、61 秒
        self.assertEqual((lat["p50"], lat["p90"], lat["max"], lat["n"]), (20.0, 61.0, 61.0, 8))
        self.assertEqual(admin_stats.percentile([1, 2, 3, 4], 50), 2)
        self.assertIsNone(admin_stats.percentile([], 50))

    def test_ranges(self):
        self.assertEqual(admin_stats.overview("today")["turns"], 7)                      # 今天 7 条（U003 的 3 天前不算）
        self.assertEqual(admin_stats.overview("7d")["turns"], 8)
        far = add_turn(self.u3["uid"], "s-f", "老", "FULL", None, at=self.now - 30 * 86400)
        self.assertEqual(admin_stats.overview("7d")["turns"], 8)
        self.assertEqual(admin_stats.overview("all")["turns"], 9)
        del far

    def test_trend_and_major(self):
        o = admin_stats.overview("all")
        today = admin_stats.bj_day(self.now)
        by_day = {d["day"]: d for d in o["trend"]}
        self.assertEqual(by_day[today]["turns"], 7)
        self.assertEqual((by_day[today]["good_rate"]["num"], by_day[today]["good_rate"]["den"]), (3, 4))
        self.assertEqual(len(o["trend"]), 2)
        majors = {m["major"]: m for m in o["by_major"]}
        self.assertEqual(majors["建筑"]["turns"], 4)
        self.assertEqual((majors["建筑"]["good_rate"]["num"], majors["建筑"]["good_rate"]["den"]), (2, 3))
        self.assertEqual(majors["结构"]["turns"], 3)
        self.assertEqual(majors["未填写"]["turns"], 1)                                  # 没填专业的用户

    def test_users_list_stats(self):
        users = {u["uid"]: u for u in admin_stats.users()}
        self.assertEqual((users["U001"]["turns"], users["U001"]["up"], users["U001"]["down"]), (4, 2, 1))
        self.assertEqual(users["U001"]["used_today"], 0)
        self.assertEqual(users["U003"]["turns"], 1)
        self.assertEqual((users["U001"]["username"], users["U001"]["status"]), ("seed_u1", "正常"))

    def test_overview_api(self):
        c = admin_client()
        o = c.get("/api/admin/overview?range=all").json()
        self.assertEqual(o["turns"], 8)
        self.assertEqual(c.get("/api/admin/overview?range=bad").status_code, 422)
        raw = json.dumps(o)
        for u in (self.u1, self.u2, self.u3):
            self.assertNotIn(u["username"], raw)


class TestLogs(Seeded):
    def ids(self, **f):
        return sorted(i["turn_id"] for i in admin_stats.logs(f, 1, 100)["items"])

    def test_filters(self):
        self.assertEqual(len(self.ids()), 8)                                              # 没有邀请码的旧数据不出现
        self.assertEqual(self.ids(uid="U001"), sorted([self.t1, self.t2, self.t3, self.t4]))
        self.assertEqual(self.ids(uid="u002"), sorted([self.t5, self.t6, self.t7]))
        self.assertEqual(self.ids(major="结构"), sorted([self.t5, self.t6, self.t7]))
        self.assertEqual(self.ids(major="未填写"), [self.t8])
        self.assertEqual(self.ids(mode="FULL"), sorted([self.t1, self.t3, self.t7]))
        self.assertEqual(self.ids(feedback="up"), sorted([self.t1, self.t2, self.t7]))
        self.assertEqual(self.ids(feedback="down"), [self.t3])
        self.assertEqual(self.ids(feedback="none"), sorted([self.t4, self.t5, self.t6, self.t8]))
        self.assertEqual(self.ids(abnormal=True), sorted([self.t5, self.t6, self.t7]))
        self.assertEqual(self.ids(resolution="resolved"), sorted([self.t1, self.t2]))
        self.assertEqual(self.ids(resolution="none"), [self.t8])
        self.assertEqual(self.ids(kind="task"), sorted([self.t1, self.t2, self.t5, self.t6, self.t8]))
        self.assertEqual(self.ids(kind="self"), sorted([self.t3, self.t4, self.t7]))
        today = admin_stats.bj_day(self.now)
        self.assertEqual(len(self.ids(date_from=today)), 7)
        self.assertEqual(self.ids(date_to=admin_stats.bj_day(self.now - 2 * 86400)), [self.t8])
        self.assertEqual(self.ids(uid="U001", feedback="down", kind="self"), [self.t3])  # 组合条件

    def test_paging_and_cap(self):
        d = admin_stats.logs({}, 1, 3)
        self.assertEqual((d["total"], d["page"], d["page_size"], len(d["items"])), (8, 1, 3, 3))
        d3 = admin_stats.logs({}, 3, 3)
        self.assertEqual(len(d3["items"]), 2)
        first, last = admin_stats.logs({}, 1, 3)["items"][0], d3["items"][-1]
        self.assertGreaterEqual(first["created_at"], last["created_at"])                 # 按时间倒序
        self.assertEqual(admin_stats.logs({}, 1, 5000)["page_size"], admin_stats.MAX_PAGE_SIZE)   # 单次返回条数受限
        c = admin_client()
        self.assertEqual(c.get("/api/admin/logs?page_size=9999").json()["page_size"], 100)

    def test_list_item_fields(self):
        item = next(i for i in admin_stats.logs({"uid": "U002"}, 1, 10)["items"] if i["turn_id"] == self.t5)
        self.assertEqual((item["uid"], item["major"], item["question"], item["mode"], item["feedback"]), ("U002", "结构", "q5", "FALLBACK", None))
        self.assertEqual((item["total_s"], item["abnormal"], item["resolution"], item["kind"]), (61.0, True, "unresolved", "task"))
        self.assertTrue(item["flags"]["timeout"])
        down = admin_stats.logs({"feedback": "down"}, 1, 10)["items"][0]
        self.assertEqual(down["feedback_reason"], "答非所问")
        self.assertNotIn("invite_code", down)

    def test_detail_with_full_result_and_legacy(self):
        full = {"answer_mode": "FULL", "answer": "回答", "structured": {"kind": "qa", "points": []}}
        t = add_turn(self.u1["uid"], "s-full", "有完整结果", "FULL", full=full)
        d = admin_stats.log_detail(t)
        self.assertFalse(d["legacy"])
        self.assertEqual(d["result"], full)
        legacy = admin_stats.log_detail(self.t1)
        self.assertTrue(legacy["legacy"])
        self.assertIsNone(legacy["result"])
        self.assertEqual((legacy["answer"], legacy["uid"], legacy["tools"], legacy["stages"]["total_ms"]), ("回答", "U001", [], 10000))
        self.assertIsNone(admin_stats.log_detail(999999))
        self.assertIsNone(admin_stats.log_detail(self.t8 + 1000))
        c = admin_client()
        self.assertEqual(c.get(f"/api/admin/logs/{t}").json()["result"], full)
        self.assertEqual(c.get("/api/admin/logs/999999").status_code, 404)

    def test_export_xlsx_respects_filters_and_hides_codes(self):
        from openpyxl import load_workbook
        c = admin_client()
        r = c.get("/api/admin/logs/export?uid=U002&abnormal=true")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.headers["content-type"])
        wb = load_workbook(io.BytesIO(r.content))
        header = [x.value for x in wb["问答日志"][1]]
        rows = [dict(zip(header, [x.value for x in row])) for row in wb["问答日志"].iter_rows(min_row=2)]
        self.assertEqual(sorted(x["问题"] for x in rows), ["q5", "q6", "q7"])
        self.assertTrue(all(x["用户编号"] == "U002" and x["专业"] == "结构" for x in rows))
        self.assertEqual({x["对话解决状态"] for x in rows}, {"未解决", "跳过"})
        self.assertIn("整轮超时失败", next(x["异常"] for x in rows if x["问题"] == "q5"))
        flat = json.dumps([[str(v) for v in row] for ws in wb for row in ws.iter_rows(values_only=True)], ensure_ascii=False)
        for u in (self.u1, self.u2, self.u3):
            self.assertNotIn(u["username"], flat)                                         # 导出里没有用户名
        self.assertEqual(TestClient(app).get("/api/admin/logs/export").status_code, 401)


class TestTaskVsSelf(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_seq_per_invite_and_default_count(self):
        a = auth.create_user("seq_a", "test-pass-123", secq="问题", secq_answer="答案")["uid"]
        b = auth.create_user("seq_b", "test-pass-123", secq="问题", secq_answer="答案")["uid"]
        ids = [add_turn(a, f"sa{i}", f"a{i}") for i in range(7)] + [add_turn(b, "sb", "b0")]
        with store._lock, store._conn() as c:
            seqs = {r["id"]: r["seq"] for r in c.execute("SELECT id, seq FROM turns")}
        self.assertEqual([seqs[i] for i in ids], [1, 2, 3, 4, 5, 6, 7, 1])               # 每个邀请码各自计数
        self.assertEqual(admin_stats.task_count(), 5)                                     # 默认前 5 条是规定任务
        res = admin_stats.logs({"uid": "U001"}, 1, 100)["items"]
        self.assertEqual(sorted(i["kind"] for i in res).count("task"), 5)
        self.assertEqual(sorted(i["kind"] for i in res).count("self"), 2)
        with mock.patch.dict(os.environ, {"TASK_QUESTION_COUNT": "3"}):                  # 数量可配置
            res = admin_stats.logs({"uid": "U001"}, 1, 100)["items"]
            self.assertEqual(sorted(i["kind"] for i in res).count("task"), 3)
            self.assertEqual(len(admin_stats.logs({"kind": "self"}, 1, 100)["items"]), 4)

    def test_backfill_for_old_database(self):
        code = auth.create_code()
        for i in range(3):
            add_turn(code, "old", f"q{i}", total_ms=1000 * (i + 1), result={"degraded": ["调度模型调用失败"]} if i == 1 else {})
        with store._lock, store._conn() as c:                                               # 模拟旧库：这些列还没有值
            c.execute("UPDATE turns SET seq=NULL, total_ms=NULL, is_timeout=0, is_fallback=0, is_degraded=0")
        store.init()
        with store._lock, store._conn() as c:
            rows = c.execute("SELECT seq, total_ms, is_degraded FROM turns ORDER BY id").fetchall()
        self.assertEqual([(r["seq"], r["total_ms"], r["is_degraded"]) for r in rows], [(1, 1000, 0), (2, 2000, 1), (3, 3000, 0)])

    def test_turn_flags(self):
        f = store.turn_flags({"answer_mode": "FALLBACK", "tools": [{"name": "regulation_qa", "error": "超时：x"}], "result": {}, "stages": {"total_ms": 5}})
        self.assertEqual((f["is_timeout"], f["is_fallback"], f["is_degraded"], f["total_ms"]), (1, 0, 0, 5))
        f = store.turn_flags({"answer_mode": "FALLBACK", "tools": [], "result": {"degraded": ["整轮超出时间预算，停止调度"]}})
        self.assertEqual((f["is_timeout"], f["is_degraded"]), (1, 1))
        f = store.turn_flags({"answer_mode": "FALLBACK", "tools": [], "result": {}})              # 依据不足的 FALLBACK 不算超时
        self.assertEqual(f["is_timeout"], 0)
        f = store.turn_flags({"answer_mode": "SEARCH", "tools": [], "result": {"fallback_from": "regulation_qa"}})
        self.assertEqual((f["is_timeout"], f["is_fallback"]), (0, 1))

    def test_chat_core_records_flags_and_seq(self):
        from agent import glm, project, tools
        code = auth.create_code()
        with mock.patch.object(core, "PREFETCH", False), mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), mock.patch.object(tools, "execute"):
            core.chat("flag-1", "你好", invite_code=code)
            core.chat("flag-1", "你好", invite_code=code)
        with store._lock, store._conn() as c:
            rows = c.execute("SELECT seq, total_ms FROM turns ORDER BY id").fetchall()
        self.assertEqual([r["seq"] for r in rows], [1, 2])
        self.assertTrue(all(r["total_ms"] >= 0 for r in rows))


class TestDocsAndConfig(unittest.TestCase):
    def test_new_settings_documented(self):
        root = Path(__file__).resolve().parents[2]
        for f in (".env.example", "docker-compose.yml", "docs/部署说明.md"):
            text = (root / f).read_text(encoding="utf-8")
            for name in ("TASK_QUESTION_COUNT", "ADMIN_ALLOWED_IPS"):
                self.assertIn(name, text, f"{f} 缺少 {name}")
        doc = (root / "docs/部署说明.md").read_text(encoding="utf-8")
        for needle in ("scripts/admin.py create", "/admin", "HTTP", "不要与其他任何账号共用", "显示这一次"):
            self.assertIn(needle, doc)

    def test_no_admin_entry_in_user_frontend(self):
        root = Path(__file__).resolve().parents[2] / "web" / "src"
        for f in [root / "App.tsx"] + list((root / "pages").glob("*.tsx")) + list((root / "components").glob("*.tsx")):
            self.assertNotIn("/admin", f.read_text(encoding="utf-8"), f"{f.name} 里出现了后台入口")


if __name__ == "__main__":
    unittest.main()
