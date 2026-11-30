# -*- coding: utf-8 -*-
"""阶段 2 任务 ⑥单元测试：管理后台改为账号制、旧邀请码数据归档不显示、
用户管理接口（410 退役新建邀请码、标签编辑、停用/恢复/临时密码不回退邀请码）、report.py 与 seed_demo.py。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_admin_accounts -v
"""
import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_admin_accounts.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, admin_stats, auth, drawing_api, personal_api, projects, store  # noqa: E402
from agent.app import app  # noqa: E402
from scripts import report  # noqa: E402
from tests.unit.test_admin import PASSWORD, add_turn, admin_client, fresh_db  # noqa: E402
from tests.unit.test_admin_drawing_logs import add_task, drawing_turn  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _seed_clean_accounts(base_now):
    """在当前库里写入 2 个新账号、项目、规范检索轮次、图纸任务与图纸对话轮。"""
    u1 = auth.create_user("lin_arch", "lin-arch-2026", secq="问题一？", secq_answer="答案一")
    u2 = auth.create_user("chen_jz", "chen-jz-2026", secq="问题二？", secq_answer="答案二")
    admin_stats.update_user_tags(u1["uid"], "建筑", "3–5 年", "设计院")
    admin_stats.update_user_tags(u2["uid"], "结构", "5–10 年", "咨询")
    # 2 个项目（其中 1 个已删除，项目数只算未删除）
    p1 = projects.create_project(u1["uid"], "滨江住宅", "")
    p2 = projects.create_project(u1["uid"], "旧项目", "")
    with store._lock, store._conn() as c:
        c.execute("UPDATE projects SET deleted=1 WHERE id=?", (p2["id"],))
        c.execute("UPDATE users SET last_login_at=? WHERE uid=?", (base_now + 50, u1["uid"]))
        c.execute("UPDATE users SET last_login_at=? WHERE uid=?", (base_now - 200, u2["uid"]))
    auth.consume(u1["uid"])
    # 规范检索轮次
    t1 = add_turn(u1["uid"], "acc-s1", "新账号问题1", "FULL", 1, total_ms=10000, at=base_now - 30)
    t2 = add_turn(u1["uid"], "acc-s1", "新账号问题2", "LIMITED", -1, "引用不准确", total_ms=20000, at=base_now - 20)
    t3 = add_turn(u2["uid"], "acc-s2", "新账号问题3", "FULL", 1, total_ms=15000, at=base_now - 10)
    store.set_resolution("acc-s1", "resolved")
    store.set_resolution("acc-s2", "unresolved")
    # 图纸任务与图纸对话轮
    add_task(u1["uid"], "acc-draw-1", base_now - 25, counts={"问题": 2, "建议": 1, "需核对": 3, "未发现问题": 4}, file_name="新账号图.dwg")
    drawing_turn(u1["uid"], "acc-ds1", "acc-draw-1", "图纸核对：新账号图.dwg", at=base_now - 24, opening=True)
    dt1 = drawing_turn(u1["uid"], "acc-ds1", "acc-draw-1", "门宽是多少", at=base_now - 23)
    store.add_feedback("acc-ds1", dt1, 1, "")
    return u1, u2, p1, [t1, t2, t3, dt1]


def _seed_legacy_invites(base_now):
    """在当前库里追加旧邀请码数据（invites、turns、drawing_tasks、personal_docs），用于检验归档不显示。"""
    inv = auth.create_invite("暖通", "10 年以上", "施工")
    code = inv["code"]
    lt1 = add_turn(code, "old-s1", "旧邀请码问题1", "FULL", -1, "答非所问", total_ms=30000, at=base_now - 100)
    lt2 = add_turn(code, "old-s1", "旧邀请码问题2", "FALLBACK", None, total_ms=61000, result={"degraded": ["超时"]}, at=base_now - 90)
    store.set_resolution("old-s1", "partial")
    add_task(code, "old-draw-1", base_now - 80, file_name="旧邀请码图.dwg")
    drawing_turn(code, "old-ds1", "old-draw-1", "旧图纸问题", at=base_now - 70)
    with store._lock, store._conn() as c:
        personal_api.ensure_schema(c)
        c.execute(
            "INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, size, pages, status, created_at, ocr_pages) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("old-doc-1", inv["uid"], code, "旧个人规范.pdf", 1000, 10, "ready", base_now - 60, 2),
        )
    return inv, [lt1, lt2], "old-draw-1"


class TestArchiveAndStatsEquivalence(unittest.TestCase):
    """同一库里同时有旧邀请码数据与新账号数据时：后台只含新账号，且数字与只有新账号的库完全一致。"""

    def test_mixed_db_matches_clean_accounts_db(self):
        base_now = time.time()
        # 1) 干净库（只有新账号数据；预置 uid_seq=1 使账号编号与混合库保持一致）
        fresh_db(self)
        with store._lock, store._conn() as c:
            c.execute("INSERT INTO meta(key, value) VALUES ('uid_seq', '1') ON CONFLICT(key) DO UPDATE SET value='1'")
        _seed_clean_accounts(base_now)
        clean_ov = admin_stats.overview("all")
        clean_logs = admin_stats.logs({}, 1, 100)
        clean_users = admin_stats.users()
        clean_dstats = admin_stats.drawing_stats()
        clean_rep = report.stats(report.load(store.DB_PATH))

        # 2) 混合库（先有旧邀请码数据占去 U001，再有同样的新账号数据 U002/U003）
        fresh_db(self)
        inv, old_turns, old_task = _seed_legacy_invites(base_now)
        u1, u2, _, new_turns = _seed_clean_accounts(base_now)

        mixed_ov = admin_stats.overview("all")
        mixed_logs = admin_stats.logs({}, 1, 100)
        mixed_users = admin_stats.users()
        mixed_dstats = admin_stats.drawing_stats()
        mixed_rep = report.stats(report.load(store.DB_PATH))

        # 概览、用户、图纸汇总、report.py 逐字段完全相等
        self.assertEqual(mixed_ov, clean_ov)
        self.assertEqual(mixed_dstats, clean_dstats)
        self.assertEqual(mixed_rep, clean_rep)
        self.assertEqual(mixed_logs["total"], clean_logs["total"])
        self.assertEqual([x.get("question") or x.get("filename") for x in mixed_logs["items"]],
                         [x.get("question") or x.get("filename") for x in clean_logs["items"]])
        self.assertEqual([(u["username"], u["major"], u["projects_count"], u["turns"], u["used_today"], u["status"]) for u in mixed_users],
                         [(u["username"], u["major"], u["projects_count"], u["turns"], u["used_today"], u["status"]) for u in clean_users])

        # 确认混合库里旧数据原样保留在库中（未删除），但后台所有接口都不可见
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM invites").fetchone()[0], 1)
            self.assertGreater(c.execute("SELECT COUNT(*) FROM turns WHERE invite_code=?", (inv["code"],)).fetchone()[0], 0)
        c = admin_client()
        self.assertEqual([u["uid"] for u in c.get("/api/admin/users").json()["users"]], [u1["uid"], u2["uid"]])
        for old_tid in old_turns:
            self.assertIsNone(admin_stats.log_detail(old_tid))
            self.assertEqual(c.get(f"/api/admin/logs/{old_tid}").status_code, 404)
        self.assertEqual(c.get(f"/api/admin/drawing/check/{old_task}").status_code, 404)
        self.assertEqual(c.get(f"/api/admin/drawing/check/{old_task}/annotations").status_code, 404)
        self.assertEqual(c.get("/api/admin/drawing/stats").json(), clean_dstats)
        self.assertEqual(c.get("/api/admin/logs/{}".format(new_turns[0])).status_code, 200)

        # 导出 xlsx 只含新账号且不含旧邀请码、不含用户名与哈希
        from openpyxl import load_workbook
        r_exp = c.get("/api/admin/logs/export")
        self.assertEqual(r_exp.status_code, 200)
        wb = load_workbook(io.BytesIO(r_exp.content))
        flat = json.dumps([[str(v) for v in row] for ws in wb for row in ws.iter_rows(values_only=True)], ensure_ascii=False)
        self.assertNotIn("旧邀请码", flat)
        self.assertNotIn(inv["code"], flat)
        self.assertNotIn("lin_arch", flat)
        self.assertNotIn("chen_jz", flat)
        self.assertIn(u1["uid"], flat)

        # report.py CLI 输出与导出也不含旧数据与用户名
        out_xlsx = Path(tempfile.mkdtemp()) / "report_accounts.xlsx"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = report.main(["--out", str(out_xlsx)])
        self.assertEqual(rc, 0)
        self.assertNotIn("lin_arch", buf.getvalue())
        self.assertNotIn(inv["uid"], buf.getvalue())
        wb_rep = load_workbook(out_xlsx)
        rep_flat = json.dumps([[str(v) for v in row] for ws in wb_rep for row in ws.iter_rows(values_only=True)], ensure_ascii=False)
        self.assertNotIn("旧邀请码", rep_flat)
        self.assertNotIn("lin_arch", rep_flat)
        self.assertIn("新账号问题1", rep_flat)


class TestAdminUsersEndpoints(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_users_list_fields_no_hashes_and_last_active(self):
        t0 = time.time() - 500
        u1 = auth.create_user("user_one", "pass-123456", secq="密保？", secq_answer="密保答案")
        u2 = auth.create_user("user_two", "pass-123456", secq="密保？", secq_answer="密保答案")
        projects.create_project(u1["uid"], "项目A", "")
        add_turn(u1["uid"], "s1", "q1", at=t0 + 300)
        with store._lock, store._conn() as c:
            c.execute("UPDATE users SET last_login_at=? WHERE uid=?", (t0 + 100, u1["uid"]))
            c.execute("UPDATE users SET last_login_at=? WHERE uid=?", (t0 + 400, u2["uid"]))
        add_turn(u2["uid"], "s2", "q2", at=t0 + 100)
        auth.issue_temp_password(u2["uid"])

        c = admin_client()
        r = c.get("/api/admin/users")
        self.assertEqual(r.status_code, 200)
        raw = r.text
        for secret in ("pw_hash", "secq_hash", "secq", "scrypt$", "密保答案"):
            self.assertNotIn(secret, raw)
        rows = {x["uid"]: x for x in r.json()["users"]}
        self.assertEqual(rows[u1["uid"]]["username"], "user_one")
        self.assertEqual(rows[u1["uid"]]["projects_count"], 1)
        self.assertEqual(rows[u1["uid"]]["status"], "正常")
        self.assertAlmostEqual(rows[u1["uid"]]["last_active"], t0 + 300, places=2)
        self.assertEqual(rows[u2["uid"]]["status"], "待改密")
        self.assertAlmostEqual(rows[u2["uid"]]["last_active"], t0 + 400, places=2)

    def test_post_users_410_and_no_invite_fallback(self):
        inv = auth.create_invite("建筑")
        u = auth.create_user("acct_user", "pass-123456", secq="问题", secq_answer="答案")
        c = admin_client()

        # POST /api/admin/users 返回 410 invites_retired
        r_post = c.post("/api/admin/users", json={"major": "建筑"})
        self.assertEqual((r_post.status_code, r_post.json()["code"]), (410, "invites_retired"))
        self.assertIn("账号制", r_post.json()["detail"])

        # 对旧邀请码 uid 一律返回 404（不再回退到 invites 表）
        self.assertEqual(c.patch(f"/api/admin/users/{inv['uid']}", json={"major": "结构"}).status_code, 404)
        self.assertEqual(c.post(f"/api/admin/users/{inv['uid']}/disable").status_code, 404)
        self.assertEqual(c.post(f"/api/admin/users/{inv['uid']}/enable").status_code, 404)
        self.assertEqual(c.post(f"/api/admin/users/{inv['uid']}/temp-password").status_code, 404)
        self.assertEqual(auth.get_invite(inv["code"])["disabled"], 0)

        # 对账号生效
        self.assertEqual(c.patch(f"/api/admin/users/{u['uid']}", json={"major": "结构", "years": "3–5 年", "org": "设计院"}).status_code, 200)
        self.assertEqual(c.post(f"/api/admin/users/{u['uid']}/disable").status_code, 200)
        self.assertEqual(c.get("/api/admin/users").json()["users"][0]["status"], "已停用")
        self.assertEqual(c.post(f"/api/admin/users/{u['uid']}/enable").status_code, 200)
        r_tmp = c.post(f"/api/admin/users/{u['uid']}/temp-password")
        self.assertEqual(r_tmp.status_code, 200)
        self.assertEqual(len(r_tmp.json()["temp_password"]), 12)
        self.assertEqual(c.get("/api/admin/users").json()["users"][0]["status"], "待改密")


@unittest.skipUnless((ROOT / 'scripts/seed_demo.py').is_file(), '公开副本不含演示数据脚本')
class TestSeedDemoAccounts(unittest.TestCase):
    def test_seeded_demo_accounts_can_login(self):
        d = Path(tempfile.mkdtemp())
        db = d / "demo-acct.db"
        env = {k: v for k, v in os.environ.items() if k != "AGENT_DB"}
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "seed_demo.py"), "--db", str(db), "--admin-user", "boss", "--admin-password", PASSWORD],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        m = re.search(r"demo_01\(U001\)=([A-Z2-9]{12})", proc.stdout)
        self.assertIsNotNone(m, proc.stdout)
        pw = m.group(1)

        with mock.patch.object(store, "DB_PATH", db):
            c = TestClient(app)
            r = c.post("/api/auth/login", json={"username": "demo_01", "password": pw})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse(r.json()["created"])
            self.assertEqual(c.get("/api/me").status_code, 200)
            self.assertEqual(len(admin_stats.users()), 9)
            self.assertGreater(len(report.load(db)), 30)


if __name__ == "__main__":
    unittest.main()
