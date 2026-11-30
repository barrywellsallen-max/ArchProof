# -*- coding: utf-8 -*-
"""阶段 2 任务 ②单元测试：项目与窗口、左栏数据、移入项目、删除级联清除图纸结果、项目内窗口项目信息与本次输入优先、不在项目里逐字节一致。

全部使用临时 SQLite 数据库与替身，不调用任何真实模型。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_projects.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, auth, core, drawing_api, glm, memory, personal_api, project, projects, store, tools  # noqa: E402
from agent.app import app  # noqa: E402

core.PREFETCH = False
DWG_BYTES = b"AC1027" + b"\x00" * 100
GOLDEN_PATH = Path(__file__).with_name("stage2_out_of_project_golden.json")


def _strip_timing(obj):
    """递归去掉耗时类字段：键名为 timings / ms，或以 _ms 结尾（本用例里实际出现的是 tools[].ms 与 tools[].stages_ms）；其余字段一律保留。"""
    if isinstance(obj, dict):
        return {k: _strip_timing(v) for k, v in obj.items() if not (k in ("timings", "ms") or k.endswith("_ms"))}
    if isinstance(obj, list):
        return [_strip_timing(v) for v in obj]
    return obj


def _qa_res():
    return {
        "status": "ok",
        "answer_mode": "FULL",
        "route": "DIRECT_RETRIEVAL",
        "answer": "【简要回答】\n\n1. 楼梯梯段净宽不应小于 1.10 m。 [c1]\n\n【规范依据】\n\n[c1] 原文",
        "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
        "deprecation_notices": [],
        "outline": [],
        "folded_groups": [],
        "folded_items": [],
        "clarification": {},
        "trace": {"tokens": 12, "stages_ms": {}},
    }


def _tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _login_client(username):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"username": username, "password": "valid-pass-123"})
    assert r.status_code == 200, r.text
    r2 = c.post("/api/auth/secq", json={"question": "设计院名称？", "answer": "华东院"})
    assert r2.status_code == 200, r2.text
    return c, r.json()["uid"]


class TestProjectsAndWindows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (
            mock.patch.object(store, "DB_PATH", root / "projects_test.db"),
            mock.patch.dict(os.environ, {
                "DRAWING_UPLOAD_DIR": str(root / "drawing_uploads"),
                "PERSONAL_LIB_DIR": str(root / "personal_lib"),
                "DRAWING_PLAN_AI": "0",
                "DRAWING_EXPLAIN_AI": "0",
            }),
        ):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()
        self.a, self.uid_a = _login_client("proj_user_a")
        self.b, self.uid_b = _login_client("proj_user_b")

    def test_project_crud_validation_duplicate_and_isolation(self):
        # 名称与说明校验
        self.assertEqual(self.a.post("/api/projects", json={"name": "   "}).status_code, 400)
        self.assertEqual(self.a.post("/api/projects", json={"name": "x" * 41}).status_code, 400)
        self.assertEqual(self.a.post("/api/projects", json={"name": "正常项目", "description": "d" * 201}).status_code, 400)

        # 新建：去首尾空格、info 只收 6 字段并经 project.merge 规范化
        r = self.a.post("/api/projects", json={
            "name": "  滨江 3# 楼  ",
            "description": "  一类高层住宅  ",
            "info": {"建筑类型": "住宅", "建筑高度": "79.8m", "层数": "27层", "未知字段": "忽略", "清除": ["建筑类型"]},
        })
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        pid = p["id"]
        self.assertEqual(p["name"], "滨江 3# 楼")
        self.assertEqual(p["description"], "一类高层住宅")
        self.assertEqual(p["info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27})

        # 同用户未删除重名 -> 400 duplicate_name；不同用户可同名
        dup = self.a.post("/api/projects", json={"name": "滨江 3# 楼"})
        self.assertEqual((dup.status_code, dup.json()["code"]), (400, "duplicate_name"))
        other_same = self.b.post("/api/projects", json={"name": "滨江 3# 楼"})
        self.assertEqual(other_same.status_code, 200)

        # 他人项目一律 404
        self.assertEqual(self.b.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(self.b.patch(f"/api/projects/{pid}", json={"name": "改"}).status_code, 404)
        self.assertEqual(self.b.delete(f"/api/projects/{pid}").status_code, 404)

        # 项目首页详情
        det = self.a.get(f"/api/projects/{pid}").json()
        self.assertEqual((det["name"], det["windows"], det["drawings"], det["memories"]), ("滨江 3# 楼", [], [], []))

        # PATCH 整体替换 info（未传字段清除）并更新 updated_at
        time.sleep(0.02)
        pr = self.a.patch(f"/api/projects/{pid}", json={
            "name": "滨江 3# 楼改",
            "description": "新说明",
            "info": {"建筑类型": "住宅", "所在地区": "杭州"},
        })
        self.assertEqual(pr.status_code, 200)
        pj = pr.json()
        self.assertEqual(pj["name"], "滨江 3# 楼改")
        self.assertEqual(pj["description"], "新说明")
        self.assertEqual(pj["info"], {"建筑类型": "住宅", "所在地区": "杭州"})
        self.assertGreater(pj["updated_at"], p["updated_at"])

        # 删除后可用原名新建，原项目 404
        self.assertEqual(self.a.delete(f"/api/projects/{pid}").json(), {"ok": True, "deleted_windows": 0, "purged_drawings": 0})
        self.assertEqual(self.a.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(self.a.post("/api/projects", json={"name": "滨江 3# 楼改"}).status_code, 200)

    def test_sidebar_ordering_and_chat_with_project_id(self):
        p1 = self.a.post("/api/projects", json={"name": "项目一"}).json()["id"]
        time.sleep(0.02)
        p2 = self.a.post("/api/projects", json={"name": "项目二"}).json()["id"]

        # 新窗口带 project_id 创建（/api/chat 与 /api/chat/stream），无效/他人 project_id -> 404
        other_p = self.b.post("/api/projects", json={"name": "他人项目"}).json()["id"]
        self.assertEqual(self.a.post("/api/chat", json={"message": "你好", "project_id": other_p}).status_code, 404)
        self.assertEqual(self.a.post("/api/chat", json={"message": "你好", "project_id": "missing"}).status_code, 404)

        with mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "楼梯净宽"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(tools, "execute", return_value=_qa_res()):
            c1 = self.a.post("/api/chat", json={"message": "这是一个很长的问题" * 5, "project_id": p1}).json()
            time.sleep(0.02)
            # 流式接口首次创建带 project_id
            st = self.a.post("/api/chat/stream", json={"message": "流式问题", "project_id": p1})
            self.assertEqual(st.status_code, 200)
            # 未放入项目的窗口
            time.sleep(0.02)
            free = self.a.post("/api/chat", json={"message": "自由窗口问题"}).json()

        # 已存在的会话再传 project_id 时忽略
        with mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            self.assertEqual(self.a.post("/api/chat", json={"session_id": free["session_id"], "message": "继续", "project_id": p2}).status_code, 200)
        self.assertIsNone(store.get_session(free["session_id"], create=False)["project_id"])

        # 仅建了会话但没有轮次且 kind='qa' 的会话不进 sidebar
        store.get_session("empty-qa-sess", owner=self.uid_a, project_id=p2, kind="qa")

        sb = self.a.get("/api/sidebar").json()
        # p1 因为有新对话轮，updated_at 晚于 p2，排在前面
        self.assertEqual([x["id"] for x in sb["projects"]], [p1, p2])
        self.assertEqual(len(sb["projects"][0]["windows"]), 2)
        self.assertEqual(sb["projects"][0]["windows"][0]["title"], "流式问题")
        self.assertEqual(sb["projects"][0]["windows"][1]["title"], ("这是一个很长的问题" * 5)[:30])
        self.assertEqual(sb["projects"][1]["windows"], [])
        self.assertEqual([w["id"] for w in sb["windows"]], [free["session_id"]])
        self.assertEqual(sb["windows"][0]["kind"], "qa")
        self.assertFalse(sb["windows"][0]["info_mismatch"])

    def test_move_session_three_cases_and_already_in_project(self):
        proj_id = self.a.post("/api/projects", json={
            "name": "测试项目",
            "info": {"建筑类型": "住宅", "建筑高度": 79.8},
        }).json()["id"]

        # 1. 无不一致直接移入（窗口有相同字段，且缺少项目里的其他字段 -> 不算冲突）
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑类型": "住宅"}, None)):
            s_ok = self.a.post("/api/chat", json={"message": "我在做住宅"}).json()["session_id"]
        mv_ok = self.a.patch(f"/api/session/{s_ok}", json={"project_id": proj_id})
        self.assertEqual(mv_ok.status_code, 200)
        self.assertEqual(mv_ok.json(), {
            "ok": True, "session_id": s_ok, "project_id": proj_id,
            "info_mismatch": False, "memories_moved": 0, "memories_kept": 0,
        })

        # 已在项目里再移入 -> 409 already_in_project
        mv_dup = self.a.patch(f"/api/session/{s_ok}", json={"project_id": proj_id})
        self.assertEqual((mv_dup.status_code, mv_dup.json()["code"]), (409, "already_in_project"))

        # 他人窗口 / 他人项目 -> 404
        self.assertEqual(self.b.patch(f"/api/session/{s_ok}", json={"project_id": proj_id}).status_code, 404)
        other_p = self.b.post("/api/projects", json={"name": "别人的"}).json()["id"]
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑高度": 54, "层数": 18}, None)):
            s_diff1 = self.a.post("/api/chat", json={"message": "54m 18层"}).json()["session_id"]
            s_diff2 = self.a.post("/api/chat", json={"message": "54m 18层"}).json()["session_id"]
        self.assertEqual(self.a.patch(f"/api/session/{s_diff1}", json={"project_id": other_p}).status_code, 404)

        # 2. 有不一致且未给 info_choice -> 409 info_mismatch 带 diffs，什么都不改
        r409 = self.a.patch(f"/api/session/{s_diff1}", json={"project_id": proj_id})
        self.assertEqual(r409.status_code, 409)
        body409 = r409.json()
        self.assertEqual(body409["code"], "info_mismatch")
        self.assertEqual(body409["diffs"], [
            {"field": "建筑高度", "window_value": 54, "project_value": 79.8},
            {"field": "层数", "window_value": 18, "project_value": None},
        ])
        self.assertIsNone(store.get_session(s_diff1, create=False)["project_id"])

        # 3a. use_project -> info_mismatch=0，之后按项目信息回答
        r_use = self.a.patch(f"/api/session/{s_diff1}", json={"project_id": proj_id, "info_choice": "use_project"})
        self.assertEqual(r_use.status_code, 200)
        self.assertFalse(r_use.json()["info_mismatch"])
        self.assertEqual(self.a.get(f"/api/session/{s_diff1}/project").json()["project_info"], {"建筑类型": "住宅", "建筑高度": 79.8})

        # 3b. keep -> info_mismatch=1，之后仍用窗口自己的项目信息
        r_keep = self.a.patch(f"/api/session/{s_diff2}", json={"project_id": proj_id, "info_choice": "keep"})
        self.assertEqual(r_keep.status_code, 200)
        self.assertTrue(r_keep.json()["info_mismatch"])
        self.assertEqual(self.a.get(f"/api/session/{s_diff2}/project").json()["project_info"], {"建筑高度": 54, "层数": 18})
        with mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "电梯要求"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex:
            ans = self.a.post("/api/chat", json={"session_id": s_diff2, "message": "电梯要求"}).json()
        self.assertEqual(ex.call_args[0][2], {"建筑高度": 54, "层数": 18})
        self.assertEqual(ans["project_conflicts"], [])
        self.assertEqual(self.a.patch(f"/api/session/{s_diff2}/project", json={"层数": 20}).json()["project_info"], {"建筑高度": 54, "层数": 20})
        # 原项目信息未被 keep 窗口的 PATCH 改动
        self.assertEqual(self.a.get(f"/api/projects/{proj_id}").json()["info"], {"建筑类型": "住宅", "建筑高度": 79.8})

    def test_drawing_upload_revise_and_delete_cascade_and_running_block(self):
        proj_id = self.a.post("/api/projects", json={"name": "图纸项目"}).json()["id"]
        # 放一个 QA 窗口，稍后通过 session_id 转为图纸窗口
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 1}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            qa_sid = self.a.post("/api/chat", json={"message": "普通问题", "project_id": proj_id}).json()["session_id"]

        # 上传带 session_id：排队成功后 kind 变为 drawing，记录 drawing_series_id 与 title，返回 session_id
        with mock.patch.object(drawing_api.manager, "submit"):
            r_up1 = self.a.post(
                "/api/drawing/check",
                files={"file": ("一号楼施工图.dwg", DWG_BYTES)},
                data={"session_id": qa_sid},
            )
            self.assertEqual(r_up1.status_code, 200, r_up1.text)
            tid1 = r_up1.json()["task_id"]
            self.assertEqual(r_up1.json()["session_id"], qa_sid)

            # 不带 session_id / project_id -> 不返回 session_id
            r_plain = self.a.post("/api/drawing/check", files={"file": ("独立图.dwg", DWG_BYTES)})
            self.assertEqual(r_plain.status_code, 200)
            self.assertNotIn("session_id", r_plain.json())

            # 只带 project_id -> 新建图纸窗口放进该项目
            r_up2 = self.a.post(
                "/api/drawing/check",
                files={"file": ("二号楼_t3.dwg", DWG_BYTES)},
                data={"project_id": proj_id},
            )
            self.assertEqual(r_up2.status_code, 200, r_up2.text)
            tid2 = r_up2.json()["task_id"]
            win2_sid = r_up2.json()["session_id"]

            # 此时图纸还在 queued（检查中）：删除项目和删除图纸窗口都返回 409 drawing_running 且不删
            del_p_busy = self.a.delete(f"/api/projects/{proj_id}")
            self.assertEqual((del_p_busy.status_code, del_p_busy.json()["code"]), (409, "drawing_running"))
            self.assertIsNotNone(projects.get_project(proj_id, self.uid_a))

            del_w_busy = self.a.delete(f"/api/session/{qa_sid}")
            self.assertEqual((del_w_busy.status_code, del_w_busy.json()["code"]), (409, "drawing_running"))
            self.assertFalse(store.is_deleted(qa_sid))

        # 模拟两个任务完成，写入版本、反馈与几何缓存、文件
        now = time.time()
        with store._lock, store._conn() as c:
            for tid in (tid1, tid2):
                c.execute(
                    "UPDATE drawing_tasks SET status='done', finished_at=?, overall='问题', whole_status='正常', "
                    "digest_json='{\"v\":2}', result_json='{\"ok\":1}' WHERE task_id=?",
                    (now, tid),
                )
                c.execute(
                    "INSERT INTO drawing_versions(task_id, version, kind, created_at, overall, summary_json, result_json) "
                    "VALUES (?,0,'原始识别',?,'问题','{}','{\"ok\":1}')",
                    (tid, now),
                )
                c.execute(
                    "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at) "
                    "VALUES (?,'R1|a|1','resolved','',0,?)",
                    (tid, now),
                )
        drawing_api._geom_cache[tid1] = object()
        drawing_api._geom_cache[tid2] = object()

        # revise 上传第 2 版：同一窗口标题更新为"二号楼_t3 · 第 2 版"
        with mock.patch.object(drawing_api.manager, "submit"):
            r_rev = self.a.post(f"/api/drawing/check/{tid2}/revise", files={"file": ("二号楼_t3.dwg", DWG_BYTES)})
        self.assertEqual(r_rev.status_code, 200, r_rev.text)
        tid2_rev2 = r_rev.json()["task_id"]
        self.assertEqual(store.get_session(win2_sid, create=False)["title"], "二号楼_t3 · 第 2 版")

        # 第 2 版还在 queued -> 删除项目仍 409；完成后可正常删除
        self.assertEqual(self.a.delete(f"/api/projects/{proj_id}").status_code, 409)
        with store._lock, store._conn() as c:
            c.execute(
                "UPDATE drawing_tasks SET status='done', finished_at=?, overall='未发现问题', whole_status='正常', "
                "digest_json='{\"v\":2}', result_json='{\"ok\":2}' WHERE task_id=?",
                (now + 1, tid2_rev2),
            )
            c.execute(
                "INSERT INTO drawing_versions(task_id, version, kind, created_at, overall, summary_json, result_json) "
                "VALUES (?,0,'原始识别',?,'未发现问题','{}','{\"ok\":2}')",
                (tid2_rev2, now + 1),
            )

        # 项目详情里的 drawings 取各系列最新一版
        det = self.a.get(f"/api/projects/{proj_id}").json()
        by_series = {d["series_id"]: d for d in det["drawings"]}
        self.assertEqual(by_series[tid1]["revision"], 1)
        self.assertEqual(by_series[tid2]["revision"], 2)
        self.assertEqual(by_series[tid2]["task_id"], tid2_rev2)

        # 删除图纸窗口（qa_sid）：只清 tid1 系列，tid2 系列保留
        self.assertEqual(self.a.delete(f"/api/session/{qa_sid}").json(), {"ok": True})
        self.assertTrue(store.is_deleted(qa_sid))
        self.assertFalse(drawing_api._task_dir(tid1).exists())
        self.assertNotIn(tid1, drawing_api._geom_cache)
        with store._lock, store._conn() as c:
            t1_row = c.execute("SELECT purged, files_purged, result_json, digest_json FROM drawing_tasks WHERE task_id=?", (tid1,)).fetchone()
            v1_row = c.execute("SELECT result_json FROM drawing_versions WHERE task_id=?", (tid1,)).fetchone()
            fb1_n = c.execute("SELECT COUNT(*) FROM drawing_item_feedback WHERE task_id=?", (tid1,)).fetchone()[0]
        self.assertEqual((t1_row["purged"], t1_row["files_purged"], t1_row["result_json"], t1_row["digest_json"]), (1, 1, None, None))
        self.assertIsNone(v1_row["result_json"])
        self.assertEqual(fb1_n, 0)

        # 放一条个人规范库记录，确认删除项目不会影响个人库
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, status, deleted) VALUES (?,?,?,?,?,0)",
                ("abcdef012345", self.uid_a, self.uid_a, "个人规范.pdf", "ready"),
            )

        # 删除项目：级联删除剩余窗口（win2_sid）并清除 tid2 系列两版图纸结果
        del_res = self.a.delete(f"/api/projects/{proj_id}").json()
        self.assertEqual(del_res, {"ok": True, "deleted_windows": 1, "purged_drawings": 2})
        self.assertTrue(store.is_deleted(win2_sid))
        self.assertFalse(drawing_api._task_dir(tid2).exists())
        self.assertFalse(drawing_api._task_dir(tid2_rev2).exists())
        self.assertNotIn(tid2, drawing_api._geom_cache)
        with store._lock, store._conn() as c:
            p_row = c.execute("SELECT deleted FROM projects WHERE id=?", (proj_id,)).fetchone()
            t2_rows = c.execute("SELECT purged, files_purged, result_json FROM drawing_tasks WHERE series_id=?", (tid2,)).fetchall()
            pdoc = c.execute("SELECT deleted FROM personal_docs WHERE doc_id='abcdef012345'").fetchone()
        self.assertEqual(p_row["deleted"], 1)
        self.assertEqual([(r["purged"], r["files_purged"], r["result_json"]) for r in t2_rows], [(1, 1, None), (1, 1, None)])
        self.assertEqual(pdoc["deleted"], 0)

    def test_in_project_info_and_turn_override(self):
        pid = self.a.post("/api/projects", json={
            "name": "信息测试项目",
            "info": {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27},
        }).json()["id"]
        sid = store.new_session_id()

        # 1. 新字段写回项目、相同字段不提示
        with mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "消防电梯"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑类型": "住宅", "所在地区": "杭州"}, None)), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex:
            r1 = self.a.post("/api/chat", json={"session_id": sid, "project_id": pid, "message": "我们在杭州做住宅，消防电梯怎么设"}).json()
        self.assertEqual(r1["project_conflicts"], [])
        self.assertEqual(r1["project_updates"], [{"字段": "所在地区", "原值": None, "新值": "杭州"}])
        self.assertTrue(r1["answer"].startswith("已记入项目信息：所在地区 杭州\n\n"))
        self.assertEqual(r1["project_info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.assertEqual(ex.call_args[0][2], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.assertEqual(self.a.get(f"/api/projects/{pid}").json()["info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.assertEqual(store.get_session(sid, create=False)["project"], {})

        # 2. 与项目信息冲突（含多个字段 + 清除）：本轮优先回答、不改项目信息、返回 project_conflicts
        with mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "高度54m要几部消防电梯"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑高度": 54, "清除": ["层数"]}, None)), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex2:
            r2 = self.a.post("/api/chat", json={"session_id": sid, "message": "高度按54m算，不是27层了"}).json()
        self.assertEqual(ex2.call_args[0][2], {"建筑类型": "住宅", "建筑高度": 54, "所在地区": "杭州"})
        self.assertEqual(r2["project_info"], {"建筑类型": "住宅", "建筑高度": 54, "所在地区": "杭州"})
        self.assertEqual(r2["project_conflicts"], [
            {"field": "层数", "project_value": 27, "turn_value": None},
            {"field": "建筑高度", "project_value": 79.8, "turn_value": 54},
        ])
        self.assertTrue(r2["answer"].startswith("本轮按你这次说的层数 未提供回答（项目信息里是 27）；本轮按你这次说的建筑高度 54回答（项目信息里是 79.8）\n\n"))
        # 项目信息未被改动
        self.assertEqual(self.a.get(f"/api/projects/{pid}").json()["info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})

        # 3. 下一轮仍从项目信息开始；相同字段不提示
        captured_msgs = []

        def cap_glm(messages, **kw):
            captured_msgs.append(messages[-1]["content"])
            return _tool_msg("regulation_qa", {"question": "楼梯净宽"}), {"total_tokens": 5}, 1

        with mock.patch.object(glm, "chat", side_effect=cap_glm), \
                mock.patch.object(project, "extract", return_value=({"建筑类型": "住宅"}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex3:
            r3 = self.a.post("/api/chat", json={"session_id": sid, "message": "楼梯净宽"}).json()
        self.assertIn("建筑高度 79.8 m、27 层", captured_msgs[0])
        self.assertEqual(ex3.call_args[0][2], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.assertEqual(r3["project_conflicts"], [])
        self.assertFalse(r3["answer"].startswith("已"))
        self.assertFalse(r3["answer"].startswith("本轮"))

        # 4. GET/PATCH /api/session/{sid}/project 与 turns 在项目内读写项目 info_json
        self.assertEqual(self.a.get(f"/api/session/{sid}/project").json()["project_info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.assertEqual(self.a.get(f"/api/session/{sid}/turns").json()["project_info"], {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27, "所在地区": "杭州"})
        self.a.patch(f"/api/session/{sid}/project", json={"建筑高度": 54})
        self.assertEqual(self.a.get(f"/api/projects/{pid}").json()["info"]["建筑高度"], 54)
        self.assertEqual(store.get_session(sid, create=False)["project"], {})

        # 5. 只陈述项目信息（不调工具）：render_chat 走 CHAT_PROJECT 模板且提示"本轮按…"
        with mock.patch.object(glm, "chat", return_value=({"content": ""}, {"total_tokens": 1}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑高度": 60}, None)):
            r4 = self.a.post("/api/chat", json={"session_id": sid, "message": "高度改成60米"}).json()
        self.assertEqual(r4["answer_mode"], "CHAT")
        self.assertIn("后续问题会按这些项目条件检索", r4["answer"])
        self.assertTrue(r4["answer"].startswith("本轮按你这次说的建筑高度 60回答（项目信息里是 54）"))

    def test_drawing_upload_invalid_targets_and_local_mode(self):
        other_p = self.b.post("/api/projects", json={"name": "他人"}).json()["id"]
        self.assertEqual(self.a.post("/api/drawing/check", files={"file": ("a.dwg", DWG_BYTES)}, data={"project_id": other_p}).status_code, 404)
        self.assertEqual(self.a.post("/api/drawing/check", files={"file": ("a.dwg", DWG_BYTES)}, data={"session_id": "no-such"}).status_code, 404)

        with mock.patch.dict(os.environ, {"APP_MODE": "local"}):
            auth.init()
            lc = TestClient(app, client=("127.0.0.1", 12345))
            lp = lc.post("/api/projects", json={"name": "本地项目"}).json()
            self.assertEqual(lp["name"], "本地项目")
            sb = lc.get("/api/sidebar").json()
            self.assertEqual([x["id"] for x in sb["projects"]], [lp["id"]])
        auth.init()

    def test_out_of_project_byte_identical_to_unmodified_baseline(self):
        golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        script = [
            ("我在做一个18层住宅，公共楼梯梯段净宽最小是多少", {"建筑类型": "住宅", "层数": 18}, _tool_msg("regulation_qa", {"question": "18层住宅公共楼梯梯段净宽最小是多少"}), _qa_res()),
            ("改成9层，高度30米", {"层数": 9, "建筑高度": 30}, {"content": "好的，已更新。"}, None),
            ("楼梯梯段净宽是多少", {}, _tool_msg("regulation_qa", {"question": "9层高度30米住宅楼梯梯段净宽是多少"}), _qa_res()),
        ]
        # 独立临时库，保证 turn_id 从 1 起与黄金基线一致
        tmp_g = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp_g.cleanup)
        with mock.patch.object(store, "DB_PATH", Path(tmp_g.name) / "golden_verify.db"):
            store.init()
            auth.init()
            drawing_api.init()
            personal_api.init()
            for idx, ((msg, ext, reply, tres), exp) in enumerate(zip(script, golden)):
                glm_calls = []
                tool_calls = []

                def fake_glm(messages, **kw):
                    if messages and messages[0].get("role") == "system" and messages[0].get("content") == memory.SYSTEM:
                        return {"content": '{"items": []}'}, {"total_tokens": 1}, 1
                    glm_calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
                    return reply, {"total_tokens": 5}, 1

                def fake_tool(*a, **kw):
                    tool_calls.append({
                        "args": list(a[:3]),
                        "allow_outline": kw.get("allow_outline"),
                        "has_time_limit": kw.get("time_limit_s") is not None,
                        "extra_keys": sorted(k for k in kw if k not in ("allow_outline", "time_limit_s", "on_stage")),
                    })
                    return tres

                with mock.patch.object(glm, "chat", side_effect=fake_glm), \
                        mock.patch.object(project, "extract", return_value=(ext, {"ms": 1, "tokens": 2, "error": ""} if ext else None)), \
                        mock.patch.object(tools, "execute", side_effect=fake_tool):
                    out = core.chat("golden-sess", msg, invite_code="U001")
                self.assertEqual(out["project_conflicts"], [], f"turn {idx}")
                self.assertEqual(out["memory_updates"], [], f"turn {idx}")
                self.assertEqual(out["memory_notice"], "", f"turn {idx}")
                self.assertIn("memory_ms", out["timings"], f"turn {idx}")
                out_clean = {k: v for k, v in out.items() if k not in ("timings", "project_conflicts", "memory_updates", "memory_notice")}
                out_clean["timing_keys"] = sorted(k for k in out["timings"].keys() if k != "memory_ms")
                self.assertEqual(glm_calls, exp["glm_messages"], f"turn {idx} glm_messages")
                self.assertEqual(tool_calls, exp["tool_calls"], f"turn {idx} tool_calls")
                # 只去耗时类字段（tools[].ms、tools[].stages_ms；键名为 timings / ms 或以 _ms 结尾），其余字段仍逐字节比较：负载高时工具耗时会差 1 ms（偶发失败的原因，做法同 test_cancel）
                self.assertEqual(_strip_timing(out_clean), _strip_timing(exp["response"]), f"turn {idx} response")


class TestDrawingWindowFollowup(unittest.TestCase):
    """阶段 2 跟进：关联图纸的会话归为图纸窗口、同一系列只一个窗口、旧会话补齐。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (
            mock.patch.object(store, "DB_PATH", root / "drawing_windows_test.db"),
            mock.patch.dict(os.environ, {
                "DRAWING_UPLOAD_DIR": str(root / "drawing_uploads"),
                "PERSONAL_LIB_DIR": str(root / "personal_lib"),
                "DRAWING_PLAN_AI": "0",
                "DRAWING_EXPLAIN_AI": "0",
            }),
        ):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()
        self.a, self.uid_a = _login_client("dw_user_a")
        self.b, self.uid_b = _login_client("dw_user_b")

    def _make_done_task(self, client, file_name="住宅一层.dwg"):
        with mock.patch.object(drawing_api.manager, "submit"):
            r = client.post("/api/drawing/check", files={"file": (file_name, DWG_BYTES)})
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["task_id"]
        now = time.time()
        res = {
            "disclaimer": "BETA：结果仅供自查参考",
            "whole": {"status": "正常", "issues": []},
            "rules": [{"id": "R4", "name": "门宽", "status": "未发现问题", "items": []}],
            "issues": [],
        }
        with store._lock, store._conn() as c:
            c.execute(
                "UPDATE drawing_tasks SET status='done', finished_at=?, overall='未发现问题', whole_status='正常', "
                "digest_json='{\"v\":2}', result_json=? WHERE task_id=?",
                (now, json.dumps(res, ensure_ascii=False), tid),
            )
            c.execute(
                "INSERT INTO drawing_versions(task_id, version, kind, created_at, overall, summary_json, result_json) "
                "VALUES (?,0,'原始识别',?,'未发现问题','{}',?)",
                (tid, now, json.dumps(res, ensure_ascii=False)),
            )
        return tid

    def test_three_entries_mark_drawing_window_and_unlink_keeps_kind(self):
        proj_id = self.a.post("/api/projects", json={"name": "图纸窗口项目"}).json()["id"]
        # 同一图纸系列只一个窗口：每个入口各用一份图纸，才能各自建出自己的窗口
        tid = self._make_done_task(self.a, "住宅一层.dwg")
        tid_b = self._make_done_task(self.a, "住宅一层.dwg")
        tid_c = self._make_done_task(self.a, "住宅一层.dwg")
        tid_d = self._make_done_task(self.a, "住宅一层.dwg")
        tid_e = self._make_done_task(self.a, "住宅一层.dwg")

        # 1. POST /api/drawing/open（不带 session_id）
        r_open = self.a.post("/api/drawing/open", json={"drawing_task_id": tid})
        self.assertEqual(r_open.status_code, 200, r_open.text)
        sid_open = r_open.json()["session_id"]
        s_open = store.get_session(sid_open, create=False)
        self.assertEqual((s_open["kind"], s_open["drawing_series_id"], s_open["title"]), ("drawing", tid, "住宅一层 · 第 1 版"))

        # 1b. POST /api/drawing/open（带已有 QA session_id）
        with mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            qa_for_open = self.a.post("/api/chat", json={"message": "普通问答标题"}).json()["session_id"]
        self.assertEqual(store.get_session(qa_for_open, create=False)["kind"], "qa")
        r_open2 = self.a.post("/api/drawing/open", json={"drawing_task_id": tid_b, "session_id": qa_for_open})
        self.assertEqual(r_open2.status_code, 200, r_open2.text)
        s_open2 = store.get_session(qa_for_open, create=False)
        self.assertEqual((s_open2["kind"], s_open2["drawing_series_id"], s_open2["title"]), ("drawing", tid_b, "住宅一层 · 第 1 版"))

        # 2. PATCH /api/session/{sid}/drawing 关联与取消关联
        with mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            sid_patch = self.a.post("/api/chat", json={"message": "先问个规范", "project_id": proj_id}).json()["session_id"]
        r_link = self.a.patch(f"/api/session/{sid_patch}/drawing", json={"drawing_task_id": tid_c})
        self.assertEqual(r_link.status_code, 200, r_link.text)
        s_patch = store.get_session(sid_patch, create=False)
        self.assertEqual((s_patch["kind"], s_patch["drawing_series_id"], s_patch["title"]), ("drawing", tid_c, "住宅一层 · 第 1 版"))

        # 取消关联：drawing_task_id 清空，但 kind、drawing_series_id、title 保持不变
        r_unlink = self.a.patch(f"/api/session/{sid_patch}/drawing", json={"drawing_task_id": None})
        self.assertEqual(r_unlink.status_code, 200)
        self.assertIsNone(r_unlink.json()["drawing_task_id"])
        s_unlinked = store.get_session(sid_patch, create=False)
        self.assertEqual((s_unlinked["kind"], s_unlinked["drawing_series_id"], s_unlinked["title"]), ("drawing", tid_c, "住宅一层 · 第 1 版"))

        # 3a. POST /api/chat 带 drawing_task_id（新建会话，带 project_id）
        with mock.patch.object(glm, "chat", return_value=({"content": "好的"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            r_chat = self.a.post("/api/chat", json={"message": "看看这份图", "drawing_task_id": tid_d, "project_id": proj_id})
        self.assertEqual(r_chat.status_code, 200, r_chat.text)
        sid_chat = r_chat.json()["session_id"]
        s_chat = store.get_session(sid_chat, create=False)
        self.assertEqual((s_chat["kind"], s_chat["drawing_series_id"], s_chat["title"]), ("drawing", tid_d, "住宅一层 · 第 1 版"))

        # 3b. POST /api/chat/stream 带 drawing_task_id
        with mock.patch.object(glm, "chat", return_value=({"content": "好的"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            r_stream = self.a.post("/api/chat/stream", json={"message": "流式问图纸", "drawing_task_id": tid_e})
        self.assertEqual(r_stream.status_code, 200)
        sid_stream = None
        for ln in r_stream.text.splitlines():
            if ln.startswith("data: ") and '"session_id"' in ln:
                payload = json.loads(ln[6:])
                if "session_id" in payload:
                    sid_stream = payload["session_id"]
                    break
        self.assertIsNotNone(sid_stream)
        s_stream = store.get_session(sid_stream, create=False)
        self.assertEqual((s_stream["kind"], s_stream["drawing_series_id"], s_stream["title"]), ("drawing", tid_e, "住宅一层 · 第 1 版"))

        # 正常 QA 会话（未关联图纸）不受影响
        with mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            sid_qa = self.a.post("/api/chat", json={"message": "普通规范问题"}).json()["session_id"]
        s_qa = store.get_session(sid_qa, create=False)
        self.assertEqual((s_qa["kind"], s_qa["drawing_series_id"], s_qa["title"]), ("qa", None, "普通规范问题"))

        sb = self.a.get("/api/sidebar").json()
        proj_wins = {w["id"]: w for w in sb["projects"][0]["windows"]}
        free_wins = {w["id"]: w for w in sb["windows"]}
        self.assertEqual((proj_wins[sid_patch]["kind"], proj_wins[sid_patch]["title"]), ("drawing", "住宅一层 · 第 1 版"))
        self.assertEqual((proj_wins[sid_chat]["kind"], proj_wins[sid_chat]["title"]), ("drawing", "住宅一层 · 第 1 版"))
        self.assertEqual((free_wins[sid_open]["kind"], free_wins[sid_open]["title"]), ("drawing", "住宅一层 · 第 1 版"))
        self.assertEqual((free_wins[sid_stream]["kind"], free_wins[sid_stream]["title"]), ("drawing", "住宅一层 · 第 1 版"))
        self.assertEqual((free_wins[sid_qa]["kind"], free_wins[sid_qa]["title"]), ("qa", "普通规范问题"))

    def test_same_series_reuses_single_window_across_open_revise_and_check(self):
        tid1 = self._make_done_task(self.a, "一号楼.dwg")

        # 第一次 open 不带 session_id -> 新建窗口
        with mock.patch.object(glm, "chat") as g:
            r1 = self.a.post("/api/drawing/open", json={"drawing_task_id": tid1})
        self.assertFalse(g.called)
        self.assertEqual(r1.status_code, 200, r1.text)
        sid = r1.json()["session_id"]

        # 再次 open 同任务不带 session_id -> 复用同一窗口，左栏不重复
        r2 = self.a.post("/api/drawing/open", json={"drawing_task_id": tid1})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["session_id"], sid)
        self.assertEqual(r2.json()["turn_index"], 1)

        # 上传第 2 版 revise -> 原窗口标题更新为第 2 版；再 open 第 2 版仍复用同一窗口
        with mock.patch.object(drawing_api.manager, "submit"):
            r_rev = self.a.post(f"/api/drawing/check/{tid1}/revise", files={"file": ("一号楼_改.dwg", DWG_BYTES)})
        self.assertEqual(r_rev.status_code, 200, r_rev.text)
        tid2 = r_rev.json()["task_id"]
        self.assertEqual(store.get_session(sid, create=False)["title"], "一号楼_改 · 第 2 版")

        now = time.time()
        res2 = {
            "disclaimer": "BETA：结果仅供自查参考",
            "whole": {"status": "正常", "issues": []},
            "rules": [{"id": "R4", "name": "门宽", "status": "未发现问题", "items": []}],
            "issues": [],
        }
        with store._lock, store._conn() as c:
            c.execute(
                "UPDATE drawing_tasks SET status='done', finished_at=?, overall='未发现问题', whole_status='正常', "
                "digest_json='{\"v\":2}', result_json=? WHERE task_id=?",
                (now, json.dumps(res2, ensure_ascii=False), tid2),
            )
            c.execute(
                "INSERT INTO drawing_versions(task_id, version, kind, created_at, overall, summary_json, result_json) "
                "VALUES (?,0,'原始识别',?,'未发现问题','{}',?)",
                (tid2, now, json.dumps(res2, ensure_ascii=False)),
            )

        r3 = self.a.post("/api/drawing/open", json={"drawing_task_id": tid2})
        self.assertEqual(r3.status_code, 200, r3.text)
        self.assertEqual(r3.json()["session_id"], sid)
        s_now = store.get_session(sid, create=False)
        self.assertEqual((s_now["state"]["drawing_task_id"], s_now["drawing_series_id"], s_now["title"]), (tid2, tid1, "一号楼_改 · 第 2 版"))

        sb = self.a.get("/api/sidebar").json()
        self.assertEqual([w["id"] for w in sb["windows"]], [sid])

        # 他人同 series_id / 已删除窗口不复用；create_drawing_session 兜底复用同系列窗口
        proj_id = self.a.post("/api/projects", json={"name": "兜底项目"}).json()["id"]
        tid_b = self._make_done_task(self.b, "他人图.dwg")
        rb = self.b.post("/api/drawing/open", json={"drawing_task_id": tid_b})
        self.assertNotEqual(rb.json()["session_id"], sid)
        self.assertIsNone(projects.find_drawing_session(self.uid_a, tid_b))

        tid_fb = self._make_done_task(self.a, "兜底图.dwg")
        sid_pre = store.new_session_id()
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, project_id, kind, title, drawing_series_id) "
                "VALUES (?,?,?,?,?,0,?,'drawing','旧标题',?)",
                (sid_pre, now, now, json.dumps({"drawing_task_id": tid_fb}), self.uid_a, proj_id, tid_fb),
            )
        reused = projects.create_drawing_session(self.uid_a, proj_id, tid_fb, "兜底图.dwg")
        self.assertEqual(reused, sid_pre)

        # 删除后不再被 find_drawing_session 找到
        store.delete_session(sid_pre)
        self.assertIsNone(projects.find_drawing_session(self.uid_a, tid_fb))

    def test_store_init_backfills_legacy_drawing_sessions_idempotently(self):
        now = 1700000000.0
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, status, series_id, revision, purged) VALUES (?,?,?,?,?,?,?)",
                ("t-valid-2", self.uid_a, "旧住宅.dwg", "done", "t-series-1", 2, 0),
            )
            c.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, status, series_id, revision, purged) VALUES (?,?,?,?,?,?,?)",
                ("t-purged-1", self.uid_a, "已清除图.dwg", "done", "t-purged-1", 1, 1),
            )
            # 1. kind 为 NULL、有效任务（第 2 版）
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, project_json, state_json, invite_code, deleted, kind, title, drawing_series_id) "
                "VALUES (?,?,?,?,?,?,0,NULL,NULL,NULL)",
                ("s-valid", 1000.0, 1111.0, json.dumps({"层数": 12}, ensure_ascii=False), json.dumps({"drawing_task_id": "t-valid-2"}), self.uid_a),
            )
            # 2. kind='qa'、任务已清除
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, kind, title, drawing_series_id) "
                "VALUES (?,?,?,?,?,0,'qa','旧标题',NULL)",
                ("s-purged", 1000.0, 2222.0, json.dumps({"drawing_task_id": "t-purged-1"}), self.uid_a),
            )
            # 3. kind=''、任务不存在
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, kind) "
                "VALUES (?,?,?,?,?,0,'')",
                ("s-missing", 1000.0, 3333.0, json.dumps({"drawing_task_id": "t-nope"}), self.uid_a),
            )
            # 4. 普通 QA 会话 & drawing_task_id 为 null 的 QA 会话：不受影响
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, kind, title) "
                "VALUES (?,?,?,?,?,0,'qa','正常问答')",
                ("s-qa", 1000.0, 4444.0, "{}", self.uid_a),
            )
            c.execute(
                "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, kind, title) "
                "VALUES (?,?,?,?,?,0,'qa','曾取消关联')",
                ("s-null", 1000.0, 5555.0, json.dumps({"drawing_task_id": None}), self.uid_a),
            )
            for idx_s, sid in enumerate(("s-valid", "s-purged", "s-missing", "s-qa")):
                c.execute(
                    "INSERT INTO turns(session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code) "
                    "VALUES (?,0,?,?,?,?,?,?, '[]','[]','{}',0,'{}','{}',?)",
                    (sid, now + idx_s, f"首条消息-{sid}", "", "", "DRAWING", "答", self.uid_a),
                )

        # 第一次与第二次运行 store.init()
        # 旧会话补齐每个库文件在进程内只跑一次：setUp 的 init() 已经跑过，这里模拟"进程重启后打开带旧数据的老库"
        store._windows_backfilled.discard(str(store.DB_PATH))
        store.init()
        with store._lock, store._conn() as c:
            snap1 = {r["id"]: dict(r) for r in c.execute("SELECT id, kind, drawing_series_id, title, updated_at, project_json FROM sessions")}
        self.assertEqual((snap1["s-valid"]["kind"], snap1["s-valid"]["drawing_series_id"], snap1["s-valid"]["title"]), ("drawing", "t-series-1", "旧住宅 · 第 2 版"))
        self.assertEqual((snap1["s-valid"]["updated_at"], json.loads(snap1["s-valid"]["project_json"])), (1111.0, {"层数": 12}))
        self.assertEqual((snap1["s-purged"]["kind"], snap1["s-purged"]["drawing_series_id"], snap1["s-purged"]["title"], snap1["s-purged"]["updated_at"]), ("drawing", None, None, 2222.0))
        self.assertEqual((snap1["s-missing"]["kind"], snap1["s-missing"]["drawing_series_id"], snap1["s-missing"]["title"], snap1["s-missing"]["updated_at"]), ("drawing", None, None, 3333.0))
        self.assertEqual((snap1["s-qa"]["kind"], snap1["s-qa"]["title"]), ("qa", "正常问答"))
        self.assertEqual((snap1["s-null"]["kind"], snap1["s-null"]["title"]), ("qa", "曾取消关联"))

        store.init()
        with store._lock, store._conn() as c:
            snap2 = {r["id"]: dict(r) for r in c.execute("SELECT id, kind, drawing_series_id, title, updated_at, project_json FROM sessions")}
        self.assertEqual(snap1, snap2)

        # 左栏中三类补齐窗口均以 drawing 出现，普通 QA 仍为 qa
        sb_wins = {w["id"]: w for w in self.a.get("/api/sidebar").json()["windows"]}
        self.assertEqual((sb_wins["s-valid"]["kind"], sb_wins["s-valid"]["title"]), ("drawing", "旧住宅 · 第 2 版"))
        self.assertEqual(sb_wins["s-purged"]["kind"], "drawing")
        self.assertEqual(sb_wins["s-missing"]["kind"], "drawing")
        self.assertEqual((sb_wins["s-qa"]["kind"], sb_wins["s-qa"]["title"]), ("qa", "正常问答"))

        # 独立空库（尚未建 drawing_tasks 表）上调用 store.init() 不报错
        fresh_db = Path(self.tmp.name) / "fresh_no_dt.db"
        with mock.patch.object(store, "DB_PATH", fresh_db):
            store.init()
            with store._lock, store._conn() as c:
                c.execute(
                    "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, kind) VALUES (?,?,?,?,?,0,'qa')",
                    ("s-no-dt", 1.0, 1.0, json.dumps({"drawing_task_id": "x"}), "U1"),
                )
            store._windows_backfilled.discard(str(fresh_db))      # 同上：模拟重启后再次打开这个库
            store.init()
            s_fresh = store.get_session("s-no-dt", create=False)
            self.assertEqual((s_fresh["kind"], s_fresh["drawing_series_id"], s_fresh["title"]), ("drawing", None, ""))


if __name__ == "__main__":
    unittest.main()
