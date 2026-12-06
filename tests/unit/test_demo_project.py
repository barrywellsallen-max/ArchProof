# -*- coding: utf-8 -*-
"""示例项目与窗口重命名单元测试（合成数据，不依赖私有快照、不调用模型）。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import admin, admin_stats, auth, check_rules, core, demo, drawing_api, members, mode, personal_api, projects, store
from agent.app import app
from scripts import export_demo_pack as edp, report as report_script

PW = "valid-pass-123"


def _register(username: str) -> tuple[TestClient, str]:
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    assert c.post("/api/auth/secq", json={"question": "设计院名称？", "answer": "华东院"}).status_code == 200
    return c, r.json()["uid"]


def _build_synthetic_source(root: Path) -> tuple[Path, Path, str]:
    """构造一个最小但覆盖全表的合成源库与图纸目录，返回 (db_path, uploads_dir, project_id)。"""
    src_db = root / "src_agent.db"
    src_up = root / "src_uploads"
    src_up.mkdir(parents=True, exist_ok=True)
    with mock.patch.object(store, "DB_PATH", src_db), mock.patch.dict(os.environ, {"DRAWING_UPLOAD_DIR": str(src_up)}):
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        pid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        sid_draw = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        sid_qa = "cccccccccccccccccccccccccccccccc"
        tid = "dddddddddddddddddddddddd"
        rid = "cr_111122223333"
        mid = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
        cid = "chg_444455556666"
        now = time.time() - 10 * 86400  # 10 天前，同时验证保留期豁免
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO users(uid, username, pw_hash, created_at) VALUES (?,?,?,?)",
                ("U090", "src_owner_user", "hash1", now),
            )
            c.execute(
                "INSERT INTO users(uid, username, pw_hash, created_at) VALUES (?,?,?,?)",
                ("U091", "src_member_user", "hash2", now),
            )
            c.execute(
                "INSERT INTO projects(id, owner, name, description, info_json, created_at, updated_at, deleted) "
                "VALUES (?,?,?,?,?,?,?,0)",
                (pid, "U090", "源项目", "旧说明", json.dumps({"建筑类型": "住宅"}, ensure_ascii=False), now, now),
            )
            c.execute(
                "INSERT INTO project_members(project_id, uid, role, added_by, created_at) VALUES (?,?,?,?,?)",
                (pid, "U091", "member", "U090", now),
            )
            c.execute(
                "INSERT INTO project_events(project_id, uid, kind, series_id, target_json, summary, created_at) VALUES (?,?,?,?,?,?,?)",
                (pid, "U090", "drawing_upload", tid, "{}", "上传", now),
            )
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, project_json, state_json, invite_code, deleted, project_id, kind, title, drawing_series_id) "
                "VALUES (?,?,?,?,?,?,0,?,?,?,?)",
                (sid_draw, now, now + 10, "{}", json.dumps({"drawing_task_id": tid}), "U090", pid, "drawing", "样例图 · 第 1 版", tid),
            )
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, project_json, state_json, invite_code, deleted, project_id, kind, title) "
                "VALUES (?,?,?,?,?,?,0,?,?,?)",
                (sid_qa, now, now + 5, "{}", "{}", "U090", pid, "qa", "楼梯净宽最小是多少"),
            )
            # 图纸评论第一轮（id=101）和回复（id=102，anchor_json.thread_id=101）
            c.execute(
                "INSERT INTO turns(id, session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, "
                "tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code, seq, drawing_task_id, anchor_json, full_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    101, sid_draw, 0, now + 1, "把这条标为已解决", "", "DRAWING", "DRAWING", "已处理",
                    "[]", "[]", "{}", 10, "{}", "{}", "U090", 0, tid,
                    json.dumps({"view_id": "view-0", "x": 100.0, "y": 200.0, "kind": "point", "object": {"object_id": "R1-1", "kind": "room", "label": "卧室", "rule_codes": ["R8"]}}, ensure_ascii=False),
                    json.dumps({"session_id": sid_draw, "turn_id": 101, "drawing": {"task_id": tid}, "applied_change": {"change_id": cid, "task_id": tid, "actor": "U090", "status": "applied"}}, ensure_ascii=False),
                ),
            )
            c.execute(
                "INSERT INTO turns(id, session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, "
                "tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code, seq, drawing_task_id, anchor_json, full_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    102, sid_draw, 1, now + 2, "好的", "", "DRAWING", "DRAWING", "明白",
                    "[]", "[]", "{}", 5, "{}", "{}", "U091", 0, tid,
                    json.dumps({"view_id": "view-0", "x": 100.0, "y": 200.0, "kind": "point", "thread_id": 101}, ensure_ascii=False),
                    json.dumps({"session_id": sid_draw, "turn_id": 102, "drawing": {"task_id": tid}}, ensure_ascii=False),
                ),
            )
            # 规范检索轮次（id=103）
            c.execute(
                "INSERT INTO turns(id, session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, "
                "tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code, seq, drawing_task_id, full_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    103, sid_qa, 0, now + 3, "楼梯净宽最小是多少", "", "QA", "FULL", "1.10 m",
                    "[]", "[]", "{}", 20, "{}", "{}", "U090", 1, "",
                    json.dumps({"session_id": sid_qa, "turn_id": 103, "answer": "1.10 m"}, ensure_ascii=False),
                ),
            )
            c.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, started_at, finished_at, seconds, "
                "whole_status, overall, summary_json, result_json, counted, purged, files_purged, day, series_id, revision, confirm_status, confirm_version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0,0,?,?,1,'confirmed',1)",
                (
                    tid, "U090", "样例图.dwg", 100, json.dumps({"建筑类型": "住宅"}, ensure_ascii=False),
                    "done", "完成", now, now, now + 5, 5.0, "正常", "未发现问题",
                    json.dumps({"未发现问题": 1}, ensure_ascii=False),
                    json.dumps({"rules": [], "issues": [], "summary": {"未发现问题": 1}}, ensure_ascii=False),
                    "2026-11-20", tid,
                ),
            )
            corr = {"confirm": {"rooms": {"room-1": "卧室"}}, "confirm_by": {"rooms": {"room-1": "U091"}}, "check_rules": {"room-2": {"rule_id": rid}}}
            res_v1 = {"rules": [], "issues": [], "summary": {"未发现问题": 1}, "check_rules": {"rules": [{"rule_id": rid}], "applied_items": [{"rule_id": rid, "task_id": tid, "series_id": tid}]}}
            c.execute(
                "INSERT INTO drawing_versions(task_id, version, kind, created_at, corrections_json, changes_json, overall, summary_json, result_json, project_info_json, actor) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tid, 0, "原始识别", now + 5, "{}", "[]", "未发现问题", "{}", json.dumps({"rules": [], "issues": []}), "{}", "U090"),
            )
            c.execute(
                "INSERT INTO drawing_versions(task_id, version, kind, created_at, corrections_json, changes_json, overall, summary_json, result_json, project_info_json, actor) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tid, 1, "依据你的确认（第 1 次）", now + 6, json.dumps(corr, ensure_ascii=False), "[]", "未发现问题", "{}", json.dumps(res_v1, ensure_ascii=False), "{}", "U091"),
            )
            c.execute(
                "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source) VALUES (?,?,?,?,?,?,?)",
                (tid, "R8|room-1|1", "resolved", "已核对", 1, now + 7, "comment"),
            )
            c.execute(
                "INSERT INTO drawing_comment_changes(change_id, task_id, session_id, thread_id, turn_id, actor, version, status, actions_json, items_json, created_rules_json, prev_confirm_json, new_confirm_json, prev_feedbacks_json, new_feedbacks_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, tid, sid_draw, "101", 101, "U090", 1, "applied", "[]", "[]", json.dumps([rid]), "{}", "{}", "{}", "[]", now + 7),
            )
            c.execute(
                "INSERT INTO check_rules(rule_id, code, project_id, source_series_id, kind, category, text, conditions_json, scope, source_json, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, "U090", pid, tid, "room", "卧室", "示例口径", "{}", "project", json.dumps({"series_id": tid, "task_id": tid}, ensure_ascii=False), "active", now + 6, now + 6),
            )
            c.execute(
                "INSERT INTO memories(id, owner, project_id, session_id, category, text, origin, source_json, uses, created_at, updated_at, forgotten_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, "U090", pid, sid_draw, "检查范围", "保留示例记忆", "auto", json.dumps({"session_id": sid_draw, "turn_id": 101, "window_title": "样例图 · 第 1 版"}, ensure_ascii=False), 1, now + 8, now + 8, None),
            )
        tdir = src_up / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "input.dwg").write_bytes(b"AC1027-synthetic-dwg")
        (tdir / "analysis.json").write_text('{"plan": {"views": []}}', encoding="utf-8")
        (tdir / "analysis_v1.json").write_text('{"plan": {"views": [{"id": "v1"}]}}', encoding="utf-8")
        (tdir / "analysis_v2.json").write_text('{"plan": {"views": [{"id": "v1"}]}}', encoding="utf-8")  # 与 v1 相同内容，测试去重
        (tdir / "progress.txt").write_text("done", encoding="utf-8")
        (tdir / "exports").mkdir(exist_ok=True)
        (tdir / "exports" / "cached.pdf").write_bytes(b"pdf")
        return src_db, src_up, pid


class DemoProjectSyntheticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "app.db"
        self.uploads_dir = self.root / "uploads"
        self.pack_dir = self.root / "demo_pack"
        demo.clear_cache()
        self.patches = [
            mock.patch.object(store, "DB_PATH", self.db_path),
            mock.patch.dict(os.environ, {
                "DRAWING_UPLOAD_DIR": str(self.uploads_dir),
                "PERSONAL_LIB_DIR": str(self.root / "plib"),
                "DEMO_PACK_DIR": str(self.pack_dir),
                "DRAWING_PLAN_AI": "0",
                "DRAWING_EXPLAIN_AI": "0",
                "DRAWING_RETENTION_HOURS": "24",
                "DRAWING_RESULT_RETENTION_DAYS": "7",
                "APP_MODE": "online",
            }),
            mock.patch.object(core, "PREFETCH", False),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()

    def _export_pack(self) -> dict:
        src_db, src_up, pid = _build_synthetic_source(self.root / "src")
        manifest = edp.export_demo_pack(src_db, src_up, pid, self.pack_dir, force=True)
        demo.clear_cache()
        return manifest

    def test_export_dedup_anonymize_and_leak_selfcheck(self):
        manifest = self._export_pack()
        self.assertEqual(manifest["table_counts"]["projects"], 1)
        self.assertEqual(manifest["table_counts"]["sessions"], 2)
        self.assertEqual(manifest["table_counts"]["turns"], 3)
        # 4 个有效文件（跳过 exports/ 和 progress.txt），其中 v1 与 v2 去重为 3 份存储
        self.assertEqual(len(manifest["files"]), 4)
        self.assertEqual(len(manifest["storage_files"]), 3)
        raw_data = (self.pack_dir / "data.json").read_text(encoding="utf-8")
        for forbidden in ("U090", "U091", "src_owner_user", "src_member_user"):
            self.assertNotIn(forbidden, raw_data)

        # 若记忆文本意外包含源用户名，导出自检必须报错退出
        src_db = self.root / "src" / "src_agent.db"
        c = sqlite3.connect(src_db)
        c.execute("UPDATE memories SET text='来自 src_owner_user 的记录'")
        c.commit()
        c.close()
        with self.assertRaisesRegex(ValueError, "导出自检失败"):
            edp.export_demo_pack(src_db, self.root / "src" / "src_uploads", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", self.root / "bad_pack", force=True)

    def test_no_pack_byte_for_byte_regression(self):
        # 没有示例数据包时：注册、登录、左栏、普通项目详情均无 demo 字段，users.demo_seeded 仍为 0
        c, uid = _register("nopack_u1")
        sb = c.get("/api/sidebar").json()
        self.assertEqual(sb, {"projects": [], "windows": []})
        p = c.post("/api/projects", json={"name": "普通项目"}).json()
        self.assertNotIn("demo", p)
        detail = c.get(f"/api/projects/{p['id']}").json()
        self.assertNotIn("demo", detail)
        sb2 = c.get("/api/sidebar").json()
        self.assertEqual(len(sb2["projects"]), 1)
        self.assertNotIn("demo", sb2["projects"][0])
        with store._lock, store._conn() as conn:
            seeded = conn.execute("SELECT demo_seeded FROM users WHERE uid=?", (uid,)).fetchone()["demo_seeded"]
        self.assertEqual(seeded, 0)

    def test_seed_remap_isolation_member_403_retention_and_stats(self):
        self._export_pack()
        c1, uid1 = _register("demo_u1")
        c2, uid2 = _register("demo_u2")

        # 两个账号均自动生成各自独立的示例项目，且 quota 均为 0
        self.assertEqual(auth.quota(uid1)["used_today"], 0)
        self.assertEqual(drawing_api.quota(uid1)["used_today"], 0)
        sb1 = c1.get("/api/sidebar").json()
        sb2 = c2.get("/api/sidebar").json()
        self.assertEqual(len(sb1["projects"]), 1)
        self.assertEqual(len(sb2["projects"]), 1)
        p1, p2 = sb1["projects"][0], sb2["projects"][0]
        self.assertTrue(p1.get("demo"))
        self.assertEqual(p1["name"], "示例项目")
        self.assertNotEqual(p1["id"], p2["id"])
        self.assertNotEqual(p1["id"], "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")

        d1 = c1.get(f"/api/projects/{p1['id']}").json()
        self.assertTrue(d1.get("demo"))
        self.assertEqual(d1["description"], edp.DEMO_PROJECT_DESC)
        draw_win = next(w for w in d1["windows"] if w["kind"] == "drawing")
        qa_win = next(w for w in d1["windows"] if w["kind"] == "qa")
        self.assertEqual(draw_win["title"], "测试图纸")
        self.assertTrue(draw_win.get("custom"))
        self.assertEqual(qa_win["title"], "楼梯净宽最小是多少")
        self.assertNotIn("custom", qa_win)
        sb_proj = next(p for p in sb1["projects"] if p["id"] == p1["id"])
        sb_draw = next(w for w in sb_proj["windows"] if w["kind"] == "drawing")
        sb_qa = next(w for w in sb_proj["windows"] if w["kind"] == "qa")
        self.assertTrue(sb_draw.get("custom"))
        self.assertNotIn("custom", sb_qa)

        # 评论串 thread_id / turn_id / applied_change 均指向新 ID
        comm = c1.get(f"/api/session/{draw_win['id']}/comments").json()
        self.assertEqual(len(comm["threads"]), 1)
        th = comm["threads"][0]
        self.assertEqual(len(th["turns"]), 2)
        self.assertNotEqual(th["thread_id"], 101)
        self.assertEqual(th["turns"][0]["turn_id"], th["thread_id"])
        ac = th["turns"][0]["result"]["applied_change"]
        self.assertNotEqual(ac["change_id"], "chg_444455556666")
        self.assertEqual(ac["actor"], uid1)

        # 图纸任务详情、核对口径、记忆均不含旧 ID，且所有文件（含去重恢复的 analysis_v2.json）存在
        tid1 = d1["drawings"][0]["task_id"]
        self.assertNotEqual(tid1, "dddddddddddddddddddddddd")
        self.assertTrue((drawing_api._task_dir(tid1) / "analysis_v2.json").is_file())
        rules1 = c1.get(f"/api/projects/{p1['id']}/check-rules").json()["rules"]
        self.assertEqual(len(rules1), 1)
        self.assertNotEqual(rules1[0]["rule_id"], "cr_111122223333")
        mems1 = c1.get(f"/api/projects/{p1['id']}/memories").json()["memories"]
        self.assertEqual(len(mems1), 1)
        self.assertEqual(mems1[0]["source"]["session_id"], draw_win["id"])
        self.assertEqual(mems1[0]["source"]["window_title"], "测试图纸")

        # 示例项目禁止添加成员：所有者 403 demo_project，非成员 404
        r_mem = c1.post(f"/api/projects/{p1['id']}/members", json={"username": "demo_u2"})
        self.assertEqual(r_mem.status_code, 403)
        self.assertEqual(r_mem.json()["code"], "demo_project")
        r_mem_other = c2.post(f"/api/projects/{p1['id']}/members", json={"username": "demo_u1"})
        self.assertEqual(r_mem_other.status_code, 404)

        # 保留期清理豁免：示例图纸完成时间是 10 天前，cleanup() 后仍完好且在 list_tasks 中可见
        n_dir, n_res = drawing_api.cleanup()
        self.assertEqual((n_dir, n_res), (0, 0))
        self.assertTrue((drawing_api._task_dir(tid1) / "analysis.json").is_file())
        tasks_list = drawing_api.list_tasks(uid1)
        self.assertEqual(len(tasks_list), 1)
        self.assertEqual(tasks_list[0]["task_id"], tid1)
        self.assertIsNone(tasks_list[0]["expires_at"])
        self.assertIsNone(tasks_list[0]["files_expire_at"])

        # 插入非示例旧任务之前：管理后台统计、日志与报表里图纸上传与对话数均为 0（示例导入全被排除）
        ov0 = admin_stats.overview("all")
        self.assertEqual(ov0["turns"], 0)
        self.assertEqual(ov0["drawing"]["uploads"], 0)
        self.assertEqual(ov0["drawing"]["chat_turns"], 0)
        self.assertEqual(admin_stats.drawing_stats()["total"], 0)

        # 非示例旧任务（模拟在示例里上传的新版）照常受保留期清理
        old_ts = time.time() - 10 * 86400
        with store._lock, store._conn() as conn:
            conn.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, status, created_at, finished_at, purged, files_purged, series_id, revision, is_demo) "
                "VALUES (?,?,?,?,?,?,0,0,?,2,0)",
                ("rev2_non_demo_task", uid1, "v2.dwg", "done", old_ts, old_ts, tid1),
            )
        (drawing_api._task_dir("rev2_non_demo_task")).mkdir(parents=True, exist_ok=True)
        (drawing_api._task_dir("rev2_non_demo_task") / "analysis.json").write_text("{}", encoding="utf-8")
        n_dir2, n_res2 = drawing_api.cleanup()
        self.assertEqual(n_res2, 1)
        self.assertFalse((drawing_api._task_dir("rev2_non_demo_task")).exists())
        self.assertTrue((drawing_api._task_dir(tid1) / "analysis.json").is_file())

        # 管理后台统计、日志、用户统计与 scripts/report.py 均排除导入的示例轮次与图纸（仅计入非示例 rev2_non_demo_task）
        ov = admin_stats.overview("all")
        self.assertEqual(ov["turns"], 0)
        self.assertEqual(ov["drawing"]["uploads"], 1)
        self.assertEqual(ov["drawing"]["chat_turns"], 0)
        self.assertEqual(admin_stats.drawing_stats()["total"], 1)  # 仅刚才插入的 rev2_non_demo_task（非示例）
        self.assertFalse(admin_stats.has_user_drawing_task(tid1))
        self.assertEqual(admin_stats.logs({"module": "qa"})["total"], 0)
        self.assertEqual(len(report_script.load(self.db_path)), 0)
        for u in admin_stats.users():
            self.assertEqual(u["turns"], 0)
            self.assertEqual(u["drawing_turns"], 0)

        # 用户在示例窗口里新产生的提问照常计入统计，且 seq 从 1 开始
        new_turn_id, _ = store.add_turn(qa_win["id"], {
            "user_message": "新提问", "rewritten": "", "route": "QA", "answer_mode": "FULL",
            "answer": "新回答", "tools": [], "citations": [], "stages": {"total_ms": 100},
            "tokens": 10, "project": {}, "result": {}, "invite_code": uid1,
        })
        self.assertEqual(admin_stats.overview("all")["turns"], 1)
        self.assertEqual(len(report_script.load(self.db_path)), 1)
        with store._lock, store._conn() as conn:
            seq = conn.execute("SELECT seq FROM turns WHERE id=?", (new_turn_id,)).fetchone()["seq"]
        self.assertEqual(seq, 1)

    def test_reset_errors_atomicity_and_delete_no_reseed(self):
        self._export_pack()
        c1, uid1 = _register("reset_u1")
        c2, _ = _register("reset_u2")
        p1 = c1.get("/api/sidebar").json()["projects"][0]
        pid1 = p1["id"]
        old_tid = c1.get(f"/api/projects/{pid1}").json()["drawings"][0]["task_id"]
        normal_pid = c1.post("/api/projects", json={"name": "非示例"}).json()["id"]

        # 各种错误码
        self.assertEqual(c1.post(f"/api/projects/{pid1}/demo/reset", json={}).status_code, 400)
        self.assertEqual(c1.post(f"/api/projects/{pid1}/demo/reset", json={"confirm": False}).json()["code"], "confirm_required")
        self.assertEqual(c1.post(f"/api/projects/{normal_pid}/demo/reset", json={"confirm": True}).status_code, 404)
        self.assertEqual(c1.post(f"/api/projects/{normal_pid}/demo/reset", json={"confirm": True}).json()["code"], "not_found")
        self.assertEqual(c2.post(f"/api/projects/{pid1}/demo/reset", json={"confirm": True}).status_code, 404)

        # 图纸运行中 → 409 drawing_running
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE drawing_tasks SET status='running' WHERE task_id=?", (old_tid,))
        r_run = c1.post(f"/api/projects/{pid1}/demo/reset", json={"confirm": True})
        self.assertEqual(r_run.status_code, 409)
        self.assertEqual(r_run.json()["code"], "drawing_running")
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE drawing_tasks SET status='done' WHERE task_id=?", (old_tid,))

        # 事务中途失败：旧项目与旧图纸目录必须保持完好，仍可再次重置
        with mock.patch.object(demo, "_insert_demo_in_conn", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                demo.reset_demo_project(pid1, uid1, confirm=True)
        self.assertEqual(c1.get(f"/api/projects/{pid1}").status_code, 200)
        self.assertTrue((drawing_api._task_dir(old_tid) / "analysis.json").is_file())

        # 无示例包 → 409 demo_unavailable
        with mock.patch.dict(os.environ, {"DEMO_PACK_DIR": str(self.root / "missing_pack")}):
            demo.clear_cache()
            r_unavail = c1.post(f"/api/projects/{pid1}/demo/reset", json={"confirm": True})
            self.assertEqual(r_unavail.status_code, 409)
            self.assertEqual(r_unavail.json()["code"], "demo_unavailable")
        demo.clear_cache()

        # 正常重置：返回新 project_id，旧图纸目录已删，新项目恢复初始
        r_ok = c1.post(f"/api/projects/{pid1}/demo/reset", json={"confirm": True})
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        new_pid = r_ok.json()["project_id"]
        self.assertNotEqual(new_pid, pid1)
        self.assertFalse(drawing_api._task_dir(old_tid).exists())
        self.assertEqual(c1.get(f"/api/projects/{pid1}").status_code, 404)
        new_d = c1.get(f"/api/projects/{new_pid}").json()
        self.assertTrue(new_d.get("demo"))
        self.assertEqual(len(new_d["windows"]), 2)

        # 删除示例项目后不再自动生成
        self.assertEqual(c1.delete(f"/api/projects/{new_pid}").status_code, 200)
        c1.post("/api/auth/login", json={"username": "reset_u1", "password": PW})
        sb_after = c1.get("/api/sidebar").json()
        self.assertFalse(any(p.get("demo") for p in sb_after["projects"]))

    def test_concurrent_seeding_creates_only_one(self):
        # 先无包注册账号，再放上包并发请求 /api/sidebar，只生成一份
        c_u, uid = _register("conc_u1")
        self._export_pack()

        def _hit():
            return demo.ensure_seeded(uid)

        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(lambda _: _hit(), range(6)))
        created = [r for r in results if r is not None]
        self.assertEqual(len(created), 1)
        sb = c_u.get("/api/sidebar").json()
        self.assertEqual(len([p for p in sb["projects"] if p.get("demo")]), 1)

    def test_window_rename_permissions_and_revise_preserves_custom_title(self):
        c_owner, uid_owner = _register("ren_owner")
        c_up, uid_up = _register("ren_uploader")
        c_mem, uid_mem = _register("ren_member")
        c_out, _ = _register("ren_outsider")

        pid = c_owner.post("/api/projects", json={"name": "共享项目"}).json()["id"]
        self.assertEqual(c_owner.post(f"/api/projects/{pid}/members", json={"username": "ren_uploader"}).status_code, 200)
        self.assertEqual(c_owner.post(f"/api/projects/{pid}/members", json={"username": "ren_member"}).status_code, 200)

        # 规范检索窗口
        qa_sid = store.new_session_id()
        store.get_session(qa_sid, owner=uid_owner, project_id=pid, kind="qa")
        store.add_turn(qa_sid, {
            "user_message": "原规范问题标题", "rewritten": "", "route": "", "answer_mode": "FULL",
            "answer": "答", "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": uid_owner,
        })
        # 本人重命名
        r = c_owner.patch(f"/api/session/{qa_sid}/title", json={"title": "  自定义问答名  "})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"id": qa_sid, "title": "自定义问答名", "custom": True})
        # 超长 400 title_too_long
        r_long = c_owner.patch(f"/api/session/{qa_sid}/title", json={"title": "长" * 41})
        self.assertEqual(r_long.status_code, 400)
        self.assertEqual(r_long.json()["code"], "title_too_long")
        # 成员不可看他人规范窗口 → 404 not_found
        self.assertEqual(c_mem.patch(f"/api/session/{qa_sid}/title", json={"title": "改"}).status_code, 404)
        self.assertEqual(c_mem.patch(f"/api/session/{qa_sid}/title", json={"title": "改"}).json()["code"], "not_found")
        # 左栏、项目详情与 /api/sessions 返回自定义标题；sidebar 与 project_detail 仅重命名窗口带 custom: True
        sb_win = c_owner.get("/api/sidebar").json()["projects"][0]["windows"][0]
        self.assertEqual(sb_win["title"], "自定义问答名")
        self.assertTrue(sb_win.get("custom"))
        det_win = c_owner.get(f"/api/projects/{pid}").json()["windows"][0]
        self.assertEqual(det_win["title"], "自定义问答名")
        self.assertTrue(det_win.get("custom"))
        self.assertEqual(c_owner.get("/api/sessions").json()["sessions"][0]["title"], "自定义问答名")
        # 空串恢复自动标题后 custom 消失
        r_rst = c_owner.patch(f"/api/session/{qa_sid}/title", json={"title": "   "})
        self.assertEqual(r_rst.status_code, 200)
        self.assertEqual(r_rst.json(), {"id": qa_sid, "title": "原规范问题标题", "custom": False})
        self.assertNotIn("custom", c_owner.get("/api/sidebar").json()["projects"][0]["windows"][0])
        self.assertNotIn("custom", c_owner.get(f"/api/projects/{pid}").json()["windows"][0])

        # 未放入项目的窗口：未重命名不带 custom，重命名后带 custom，恢复后消失
        loose_sid = store.new_session_id()
        store.get_session(loose_sid, owner=uid_owner, kind="qa")
        store.add_turn(loose_sid, {
            "user_message": "未分组窗口问题", "rewritten": "", "route": "", "answer_mode": "FULL",
            "answer": "答", "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": uid_owner,
        })
        self.assertNotIn("custom", c_owner.get("/api/sidebar").json()["windows"][0])
        c_owner.patch(f"/api/session/{loose_sid}/title", json={"title": "未分组自定义"})
        loose_sb = c_owner.get("/api/sidebar").json()["windows"][0]
        self.assertEqual(loose_sb["title"], "未分组自定义")
        self.assertTrue(loose_sb.get("custom"))
        c_owner.patch(f"/api/session/{loose_sid}/title", json={"title": ""})
        self.assertNotIn("custom", c_owner.get("/api/sidebar").json()["windows"][0])

        # 共享图纸窗口：ren_uploader 上传第 1 版
        tid = "task_shared_draw_01"
        with store._lock, store._conn() as conn:
            conn.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, status, created_at, series_id, revision, purged, files_purged) "
                "VALUES (?,?,?,?,?,?,1,0,0)",
                (tid, uid_up, "住宅平面.dwg", "done", time.time(), tid),
            )
        draw_sid = projects.create_drawing_session(uid_up, pid, tid, "住宅平面.dwg")

        # 非成员 404 not_found
        r_out = c_out.patch(f"/api/session/{draw_sid}/title", json={"title": "越权"})
        self.assertEqual(r_out.status_code, 404)
        self.assertEqual(r_out.json()["code"], "not_found")
        # 其他成员（非所有者、非第 1 版上传人）403 owner_only
        r_mem = c_mem.patch(f"/api/session/{draw_sid}/title", json={"title": "成员改"})
        self.assertEqual(r_mem.status_code, 403)
        self.assertEqual(r_mem.json()["code"], "owner_only")
        # 未重命名的图纸窗口不带 custom 字段
        self.assertNotIn("custom", next(w for w in c_owner.get("/api/sidebar").json()["projects"][0]["windows"] if w["id"] == draw_sid))
        self.assertNotIn("custom", next(w for w in c_owner.get(f"/api/projects/{pid}").json()["windows"] if w["id"] == draw_sid))
        # 第 1 版上传人可改
        r_up = c_up.patch(f"/api/session/{draw_sid}/title", json={"title": "上传人命名"})
        self.assertEqual(r_up.status_code, 200)
        self.assertEqual(r_up.json()["title"], "上传人命名")
        # 共享项目成员在 /api/sidebar 与 GET /api/projects/{pid} 均看到 custom: True
        for cl in (c_owner, c_up, c_mem):
            sb_d = next(w for w in cl.get("/api/sidebar").json()["projects"][0]["windows"] if w["id"] == draw_sid)
            det_d = next(w for w in cl.get(f"/api/projects/{pid}").json()["windows"] if w["id"] == draw_sid)
            self.assertEqual(sb_d["title"], "上传人命名")
            self.assertTrue(sb_d.get("custom"))
            self.assertEqual(det_d["title"], "上传人命名")
            self.assertTrue(det_d.get("custom"))
        # 项目所有者可改
        r_own = c_owner.patch(f"/api/session/{draw_sid}/title", json={"title": "所有者命名"})
        self.assertEqual(r_own.status_code, 200)
        self.assertEqual(r_own.json()["title"], "所有者命名")

        # 上传第 2 版不覆盖自定义标题；清空自定义标题后显露“第 2 版”自动标题，且 custom 消失
        projects.on_drawing_revised(tid, uid_mem, "住宅平面_改.dwg", 2)
        wins = c_owner.get(f"/api/projects/{pid}").json()["windows"]
        dwin = next(w for w in wins if w["id"] == draw_sid)
        self.assertEqual(dwin["title"], "所有者命名")
        self.assertTrue(dwin.get("custom"))
        r_clr = c_owner.patch(f"/api/session/{draw_sid}/title", json={"title": ""})
        self.assertEqual(r_clr.status_code, 200)
        self.assertEqual(r_clr.json(), {"id": draw_sid, "title": "住宅平面_改 · 第 2 版", "custom": False})
        for cl in (c_owner, c_up, c_mem):
            sb_d = next(w for w in cl.get("/api/sidebar").json()["projects"][0]["windows"] if w["id"] == draw_sid)
            det_d = next(w for w in cl.get(f"/api/projects/{pid}").json()["windows"] if w["id"] == draw_sid)
            self.assertEqual(sb_d["title"], "住宅平面_改 · 第 2 版")
            self.assertNotIn("custom", sb_d)
            self.assertEqual(det_d["title"], "住宅平面_改 · 第 2 版")
            self.assertNotIn("custom", det_d)

    def test_local_mode_no_demo_but_rename_works(self):
        self._export_pack()
        with mock.patch.dict(os.environ, {"APP_MODE": "local", "LOCAL_TRUST_PROXY": "1"}):
            auth.init()
            c = TestClient(app)
            sb = c.get("/api/sidebar").json()
            self.assertEqual(sb, {"projects": [], "windows": []})
            r_rst = c.post("/api/projects/any-id/demo/reset", json={"confirm": True})
            self.assertEqual(r_rst.status_code, 404)
            self.assertEqual(r_rst.json()["code"], "not_available")

            # 本地模式窗口重命名照常可用
            sid = store.new_session_id()
            store.get_session(sid, owner="LOCAL", kind="qa")
            store.add_turn(sid, {
                "user_message": "本地问题", "rewritten": "", "route": "", "answer_mode": "FULL",
                "answer": "答", "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": "LOCAL",
            })
            r_ren = c.patch(f"/api/session/{sid}/title", json={"title": "本地自定义标题"})
            self.assertEqual(r_ren.status_code, 200)
            self.assertEqual(r_ren.json(), {"id": sid, "title": "本地自定义标题", "custom": True})


if __name__ == "__main__":
    unittest.main()
