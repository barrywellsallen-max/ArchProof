# -*- coding: utf-8 -*-
"""演示数据脚本的安全与隔离（5.1 步验收修复）：拒绝写入正式库、拒绝没有演示标记的已有库、没有默认账号密码、
演示标记与后台横幅（接口、导出）、不进部署镜像。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_seed_demo -v
seed_demo.py 都用子进程运行（它会改 AGENT_DB 与数据库路径，不能在测试进程里直接调用）；每个用例用独立的临时目录。
"""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_seed.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, auth, store  # noqa: E402
from agent.app import app  # noqa: E402

PW = "demo-test-pass-9"
NOTE = "演示数据：非真实使用记录"


def run_seed(*args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k != "AGENT_DB"}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra or {})
    if not (ROOT / 'docs/图纸自查接口示例/10_完成_四档齐全_D2.json').is_file():
        # 公开版只验证虚构问答演示与写库保护，不依赖真实规范库。
        from scripts.prepare_public_e2e_library import prepare
        env['REGULATION_DIR'] = str(prepare(ROOT / 'web/e2e/fixtures/regulations/规范清单.json'))
        env['RETRIEVAL_EMBED'] = 'qwen'
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "seed_demo.py"), *args], cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=180)


def counts(db):
    c = sqlite3.connect(db)
    try:
        out = {}
        for t in ("users", "invites", "sessions", "turns", "admin_users"):
            try:
                out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                out[t] = None
        try:
            row = c.execute("SELECT value FROM meta WHERE key='demo'").fetchone()
            out["demo"] = row[0] if row else None
        except sqlite3.Error:
            out["demo"] = None
        return out
    finally:
        c.close()


@unittest.skipUnless((ROOT / 'scripts/seed_demo.py').is_file(), '公开副本不含演示数据脚本')
class TestSeedRefusals(unittest.TestCase):
    def test_static_protocol_directory_without_drawing_results(self):
        from scripts import seed_demo
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / '01_规则列表_GET_rules.json').write_text('{}', encoding='utf-8')
            with mock.patch.object(seed_demo, 'EXAMPLES', directory):
                self.assertEqual(seed_demo.seed_drawing([], 0), 0)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_no_default_account_or_password(self):
        src = (ROOT / "scripts" / "seed_demo.py").read_text(encoding="utf-8")
        for needle in ("demo-admin", "default=\"demo\"", "e2e-admin-pass"):
            self.assertNotIn(needle, src)
        db = self.dir / "demo.db"
        for args in (["--db", str(db)], ["--db", str(db), "--admin-user", "boss"], ["--db", str(db), "--admin-password", PW]):
            r = run_seed(*args)
            self.assertEqual(r.returncode, 2, r.stderr)                       # argparse 缺少必填参数
            self.assertIn("required", r.stderr)
        self.assertFalse(db.exists())                                          # 什么都没写
        for f in (ROOT / "web" / "e2e").glob("**/*"):
            if f.suffix in (".ts", ".mjs") and f.is_file():
                self.assertNotIn("e2e-admin-pass-2026", f.read_text(encoding="utf-8"), f.name)   # 端到端测试里没有写死的密码

    def test_refuses_non_demo_filename(self):
        for name in ("agent.db", "agent_data.db", "prod.db", "mydemo.db", "demo.sqlite", "demo"):
            db = self.dir / name
            r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
            self.assertEqual(r.returncode, 2, name)
            self.assertIn("拒绝运行", r.stderr)
            self.assertIn("demo*.db", r.stderr)
            self.assertFalse(db.exists(), name)                                # 没有创建文件

    def test_refuses_existing_real_database_even_with_demo_filename(self):
        db = self.dir / "demo-real.db"
        c = sqlite3.connect(db)
        c.executescript("CREATE TABLE invites (code TEXT PRIMARY KEY, uid TEXT); INSERT INTO invites VALUES ('AAAA1111', 'U001');"
                        "CREATE TABLE sessions (id TEXT PRIMARY KEY); CREATE TABLE turns (id INTEGER PRIMARY KEY, user_message TEXT);"
                        "INSERT INTO turns(user_message) VALUES ('真实问题');")
        c.commit()
        c.close()
        before = counts(db)
        size = db.stat().st_size
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r.returncode, 2)
        self.assertIn("拒绝运行", r.stderr)
        self.assertIn("没有演示标记", r.stderr)
        self.assertIn("用户（邀请码） 1 条", r.stderr)                            # 说明原因：已有什么
        self.assertIn("问答记录 1 条", r.stderr)
        self.assertEqual(counts(db), before)                                   # 库没有被改动
        self.assertEqual(db.stat().st_size, size)

    def test_refuses_real_database_created_by_the_app(self):
        """用真正的应用代码建一个有账号的库（模拟线上库被改名成 demo*.db），同样拒绝。"""
        db = self.dir / "demo-live.db"
        with mock.patch.object(store, "DB_PATH", db):
            auth.create_user("live_user", "valid-pass-123", secq="问题", secq_answer="答案")
        before = counts(db)
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r.returncode, 2)
        self.assertIn("没有演示标记", r.stderr)
        self.assertIn("用户账号 1 条", r.stderr)
        self.assertEqual(counts(db), before)
        self.assertIsNone(before["demo"])

    def test_weak_password_writes_nothing(self):
        db = self.dir / "demo.db"
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", "short")
        self.assertEqual(r.returncode, 2)
        self.assertIn("密码至少", r.stderr)
        self.assertFalse(db.exists())


@unittest.skipUnless((ROOT / 'scripts/seed_demo.py').is_file(), '公开副本不含演示数据脚本')
class TestSeedWrites(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_creates_demo_database_with_marker_and_is_repeatable(self):
        db = self.dir / "demo-example.db"
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        c1 = counts(db)
        self.assertEqual(c1["demo"], "1")                                      # 写入了演示标记
        self.assertEqual((c1["users"], c1["admin_users"]), (9, 1))
        self.assertIn("演示账号随机密码（只显示这一次）", r.stdout)
        self.assertGreater(c1["turns"], 30)
        # 已带演示标记的库可以再追加
        r2 = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(counts(db)["users"], 18)
        # 管理员密码是传入的这一个（不是任何默认值）
        with mock.patch.object(store, "DB_PATH", db):
            self.assertIsNotNone(admin.login("boss", PW))
            self.assertIsNone(admin.login("demo", "demo-admin-2026"))

    @unittest.skipUnless((ROOT / 'docs/图纸自查接口示例/10_完成_四档齐全_D2.json').is_file(), '依赖未公开图纸结果')
    def test_drawing_records(self):
        # 10/22：演示库带图纸记录——完成（含 1 次重新检查与图纸对话轮）、整图问题、失败、超时各一条
        db = self.dir / "demo-drawing.db"
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        from agent import admin_stats, drawing_api
        with mock.patch.object(store, "DB_PATH", db):
            items = admin_stats.logs({"module": "drawing"}, 1, 100)["items"]
            tasks = {i["task_id"]: i for i in items if i["record"] == "task"}
            self.assertEqual({t["drawing_status"] for t in tasks.values()}, {"done", "incomplete", "failed", "timeout"})
            done = tasks["demo-drawing-done"]
            self.assertEqual((done["recheck_count"], done["chat_turns"]), (1, 2))
            self.assertTrue(done["counts"] and sum(done["counts"].values()) > 0)
            self.assertEqual(len([i for i in items if i["record"] == "turn"]), 2)            # 开场回答不计
            p = drawing_api.task_payload("demo-drawing-done", drawing_api.ADMIN)
            self.assertEqual([v["kind"] for v in p["versions"]], ["原始识别", "重新检查"])
            # 演示记录没有图纸文件：定位图明确返回"演示数据无定位图"（10/23）
            fig = next(f for r in p["result"]["rules"] for it in r["items"] for f in it.get("figures") or [])
            with self.assertRaises(drawing_api.FigureRequestError) as cm:
                drawing_api.figure_svg("demo-drawing-done", drawing_api.ADMIN, fig["figure_id"])
            self.assertEqual((cm.exception.status, cm.exception.code, cm.exception.message), (404, "demo_no_figure", "演示数据无定位图"))
            self.assertEqual(admin_stats.overview("all")["drawing"]["uploads"], 4)
        r2 = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)     # 追加时不重复写图纸记录与对话
        self.assertEqual(r2.returncode, 0, r2.stderr)
        with mock.patch.object(store, "DB_PATH", db):
            self.assertEqual(admin_stats.overview("all")["drawing"]["chat_turns"], 2)

    def test_empty_existing_demo_file_is_allowed(self):
        db = self.dir / "demo.db"
        sqlite3.connect(db).close()                                            # 空文件
        r = run_seed("--db", str(db), "--admin-user", "boss", "--admin-password", PW)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(counts(db)["demo"], "1")


class TestDemoMarkerAndBanner(unittest.TestCase):
    def setUp(self):
        self.db = Path(tempfile.mkdtemp()) / "demo.db"
        p = mock.patch.object(store, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        admin.init()
        admin.limiter._fails.clear()

    def login(self):
        admin.create_admin("boss", "correct-horse-1")
        c = TestClient(app)
        self.assertEqual(c.post("/api/admin/login", json={"username": "boss", "password": "correct-horse-1"}).status_code, 200)
        return c

    def test_marker_helpers(self):
        self.assertFalse(auth.is_demo())
        auth.set_demo()
        self.assertTrue(auth.is_demo())
        auth.set_demo()                                                        # 幂等
        self.assertTrue(auth.is_demo())
        # 旧库 / 空库（没有 meta 表）按非演示处理
        old = Path(tempfile.mkdtemp()) / "old.db"
        sqlite3.connect(old).close()
        with mock.patch.object(store, "DB_PATH", old):
            self.assertFalse(auth.is_demo())

    def test_status_and_me_report_demo_flag(self):
        c = self.login()
        public = TestClient(app)
        self.assertEqual(public.get("/api/admin/status").json(), {"demo": False})      # 登录页也要能知道，所以不需要登录
        self.assertFalse(c.get("/api/admin/me").json()["demo"])
        auth.set_demo()
        self.assertEqual(public.get("/api/admin/status").json(), {"demo": True})
        self.assertTrue(c.get("/api/admin/me").json()["demo"])
        self.assertEqual(public.get("/api/admin/overview").status_code, 401)              # 其余接口仍然要登录
        with mock.patch.dict(os.environ, {"ADMIN_ALLOWED_IPS": "1.2.3.4"}):
            self.assertEqual(public.get("/api/admin/status", headers={"X-Real-IP": "9.9.9.9"}).status_code, 403)   # IP 限制同样适用

    def test_export_first_row_notes_demo_only_for_demo_libraries(self):
        from openpyxl import load_workbook
        from agent import admin_stats
        u = auth.create_user("export_demo_u", "test-pass-123", secq="问题", secq_answer="答案")
        code = u["uid"]
        admin_stats.update_user_tags(code, "建筑")
        store.get_session("exp-1", owner=code)
        store.add_turn("exp-1", {"user_message": "问", "rewritten": "", "route": "", "answer_mode": "FULL", "answer": "a", "tools": [],
                                 "citations": [], "stages": {"total_ms": 1000}, "tokens": 1, "project": {}, "result": {}, "invite_code": code})
        c = self.login()
        wb = load_workbook(io.BytesIO(c.get("/api/admin/logs/export").content))
        for sheet in wb:                                                       # 正式库：第一行就是表头，没有演示说明
            self.assertNotEqual(sheet["A1"].value, NOTE)
        self.assertEqual(wb["问答日志"]["A1"].value, "时间")
        auth.set_demo()
        wb = load_workbook(io.BytesIO(c.get("/api/admin/logs/export").content))
        for sheet in wb:                                                       # 演示库：每张表第一行注明，表头顺延到第 2 行
            self.assertEqual(sheet["A1"].value, NOTE)
        self.assertEqual(wb["问答日志"]["A2"].value, "时间")
        self.assertEqual(wb["汇总"]["A2"].value, "用户编号")
        rows = list(wb["问答日志"].iter_rows(min_row=3, values_only=True))
        q = [x.value for x in wb["问答日志"][2]].index("问题")           # 10/22 起多了"模块"列，按表头取列
        self.assertEqual([r[q] for r in rows], ["问"])
        # 命令行导出同样注明
        from scripts import report
        out = Path(tempfile.mkdtemp()) / "r.xlsx"
        report.main(["--out", str(out)])
        self.assertEqual(load_workbook(out)["问答日志"]["A1"].value, NOTE)

    def test_frontend_banner_is_wired_on_every_admin_page(self):
        src = (ROOT / "web" / "src" / "admin" / "AdminApp.tsx").read_text(encoding="utf-8")
        self.assertIn(NOTE, src)
        self.assertEqual(src.count("<DemoBanner"), 2)                           # 登录页 + 登录后所有页面共用的外壳
        self.assertIn("/api/admin/status", (ROOT / "web" / "src" / "admin" / "api.ts").read_text(encoding="utf-8"))


class TestNotInDeploymentImage(unittest.TestCase):
    def test_excluded_from_docker_image(self):
        ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("scripts/seed_demo.py", [x.strip() for x in ignore])
        dockerfile = (ROOT / "deploy" / "Dockerfile.app").read_text(encoding="utf-8")
        self.assertIn("rm -f /app/scripts/seed_demo.py", dockerfile)
        self.assertLess(dockerfile.index("COPY scripts scripts"), dockerfile.index("rm -f /app/scripts/seed_demo.py"))
        self.assertNotIn("seed_demo", (ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    @unittest.skipUnless((ROOT / 'scripts/seed_demo.py').is_file(), '公开副本不介绍已排除的演示脚本')
    def test_deploy_doc_says_local_only(self):
        doc = (ROOT / "docs" / "部署说明.md").read_text(encoding="utf-8")
        for needle in ("只在本机", "demo*.db", "演示数据：非真实使用记录", "--admin-password"):
            self.assertIn(needle, doc)
        self.assertNotIn("demo-admin-2026", doc)


if __name__ == "__main__":
    unittest.main()
