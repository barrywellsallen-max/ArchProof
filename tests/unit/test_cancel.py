# -*- coding: utf-8 -*-
"""阶段 2 第 12 节单元测试：停止生成做实、重新生成、导出全部项目记忆。

全部使用临时 SQLite 数据库与替身，不调用任何真实模型。
"""
import io
import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from urllib.parse import quote

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_cancel.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, admin_stats, auth, cancel, core, drawing_api, glm, memory, personal_api, project, projects, render, store, tools  # noqa: E402
from agent.app import app  # noqa: E402

core.PREFETCH = False


def _qa_res(text="楼梯梯段净宽不应小于 1.10 m。"):
    return {
        "status": "ok",
        "answer_mode": "FULL",
        "route": "DIRECT_RETRIEVAL",
        "answer": f"【简要回答】\n\n1. {text} [c1]\n\n【规范依据】\n\n[c1] 原文",
        "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
        "deprecation_notices": [],
        "outline": [],
        "folded_groups": [],
        "folded_items": [],
        "clarification": {},
        "trace": {"tokens": 12, "stages_ms": {}},
    }


def _search_res():
    return {
        "query": "楼梯",
        "results": [{"standard_name": "建筑设计防火规范", "standard_code": "GB 50016-2014", "clause_id": "5.5.1",
                     "text": "楼梯间要求", "standard_status": "现行", "mandatory": "否",
                     "deprecation": {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""},
                     "page": "10", "figures": []}],
        "filtered": [],
    }


def _tool_msg(name, args, call_id="c1"):
    return {"content": "", "tool_calls": [{"id": call_id, "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _login_client(username):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"username": username, "password": "valid-pass-123"})
    assert r.status_code == 200, r.text
    r2 = c.post("/api/auth/secq", json={"question": "设计院名称？", "answer": "华东院"})
    assert r2.status_code == 200, r2.text
    return c, r.json()["uid"]


class TestCancelRegenerateAndExportAll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (
            mock.patch.object(store, "DB_PATH", root / "cancel_test.db"),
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
        cancel.clear()
        self.addCleanup(cancel.clear)
        self.a, self.uid_a = _login_client("cancel_user_a")
        self.b, self.uid_b = _login_client("cancel_user_b")

    def _seed_rich_session(self, in_project=False, proj_name="停止测试项目"):
        """构造已有历史轮次（> KEEP_TURNS 触发摘要）、项目信息、记忆、待衔接状态的会话，用于严格验证停止不留任何副作用。"""
        pid = None
        if in_project:
            pid = self.a.post("/api/projects", json={"name": proj_name, "info": {"建筑类型": "住宅"}}).json()["id"]
            self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "原有项目记忆条目"})
        sid = store.new_session_id()
        s = store.get_session(sid, owner=self.uid_a, project_id=pid, kind="qa")
        if not in_project:
            s["project"] = {"建筑类型": "住宅"}
            self.a.post(f"/api/session/{sid}/memories", json={"category": "项目事实", "text": "原有窗口记忆条目"})
        s["summary"] = "旧摘要内容"
        s["summarized_turns"] = 1
        s["state"] = {"pending": {"type": "CLARIFY", "question": "前室面积", "ask": "请补充前室类型"}}
        store.save_session(s)
        with store._lock, store._conn() as c:
            for idx in range(core.KEEP_TURNS + 1):
                c.execute(
                    "INSERT INTO turns(session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, "
                    "tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code, seq) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, idx, time.time() - 10 + idx, f"历史问题{idx}", f"历史问题{idx}", "DIRECT", "FULL", "答",
                     "[]", "[]", "{}", 1, "{}", "{}", self.uid_a, idx + 1),
                )
        return sid, pid

    def _snapshot(self, sid, pid):
        with store._lock, store._conn() as c:
            turns_n = c.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (sid,)).fetchone()[0]
            cancelled_rows = [dict(r) for r in c.execute("SELECT * FROM cancelled_turns WHERE session_id=?", (sid,)).fetchall()]
            s_row = dict(c.execute("SELECT project_json, summary, summarized_turns, state_json FROM sessions WHERE id=?", (sid,)).fetchone())
            mem_rows = [dict(r) for r in c.execute("SELECT id, project_id, session_id, text, forgotten_at FROM memories ORDER BY id").fetchall()]
            proj_info = None
            if pid:
                proj_info = c.execute("SELECT info_json FROM projects WHERE id=?", (pid,)).fetchone()["info_json"]
        return {
            "turns_n": turns_n,
            "cancelled_rows": cancelled_rows,
            "s_row": s_row,
            "mem_rows": mem_rows,
            "proj_info": proj_info,
        }

    def test_stop_before_dispatch_between_tools_and_before_write_in_and_out_of_project(self):
        # 1. 停止发生在调度前（项目内）：不调用 glm.chat / tools.execute，不写项目 info、不写记忆、不改状态/摘要、不写 turns、额度不退
        sid1, pid1 = self._seed_rich_session(in_project=True)
        snap1_before = self._snapshot(sid1, pid1)
        rid1 = "req_before_dispatch_01"
        msg = "我们标准层是一梯四户，设两部剪刀楼梯，建筑高度54米"

        def fake_glm_fail(*_a, **_kw):
            raise AssertionError("停止发生在调度前时不应调用调度模型")

        orig_get_session = store.get_session

        def cancel_on_get_session(*args, **kwargs):
            row = orig_get_session(*args, **kwargs)
            cancel.cancel(rid1, self.uid_a)
            return row

        with mock.patch.object(store, "get_session", side_effect=cancel_on_get_session), \
                mock.patch.object(glm, "chat", side_effect=fake_glm_fail), \
                mock.patch.object(tools, "execute", side_effect=AssertionError("不应调用工具")):
            r1 = self.a.post("/api/chat", json={"session_id": sid1, "message": msg, "request_id": rid1})
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertTrue(r1.json()["cancelled"])
        snap1_after = self._snapshot(sid1, pid1)
        self.assertEqual(snap1_after["turns_n"], snap1_before["turns_n"])
        self.assertEqual(snap1_after["proj_info"], snap1_before["proj_info"])
        self.assertEqual(snap1_after["s_row"], snap1_before["s_row"])
        self.assertEqual(snap1_after["mem_rows"], snap1_before["mem_rows"])
        self.assertEqual(len(snap1_after["cancelled_rows"]), 1)
        ct1 = snap1_after["cancelled_rows"][0]
        self.assertEqual((ct1["request_id"], ct1["session_id"], ct1["owner"], ct1["user_message"]), (rid1, sid1, self.uid_a, msg))
        self.assertTrue(json.loads(ct1["record_json"])["result"]["cancelled"])
        self.assertEqual(self.a.get("/api/me").json()["used_today"], 1)

        # 2. 停止发生在工具调用之间（项目外）：第 1 个工具返回时触发停止，第 2 次调度/工具不再执行，跳过全部写入
        sid2, _ = self._seed_rich_session(in_project=False)
        snap2_before = self._snapshot(sid2, None)
        rid2 = "req_between_tools_02"
        call_counts = {"scheduler": 0, "tool": 0}

        def fake_glm_2(messages, **kw):
            sys_txt = messages[0]["content"]
            if sys_txt == project.SYSTEM:
                return {"content": json.dumps({"层数": 18, "建筑高度": 54}, ensure_ascii=False)}, {"total_tokens": 2}, 1
            if sys_txt == memory.SYSTEM:
                return {"content": json.dumps({"items": [{"category": "项目事实", "text": "阳台均为封闭阳台"}]}, ensure_ascii=False)}, {"total_tokens": 2}, 1
            call_counts["scheduler"] += 1
            if call_counts["scheduler"] > 1:
                raise AssertionError("停止后不应发起第二次调度")
            return {
                "content": "",
                "tool_calls": [
                    {"id": "t1", "type": "function", "function": {"name": "search_clauses", "arguments": '{"query": "楼梯"}'}},
                    {"id": "t2", "type": "function", "function": {"name": "regulation_qa", "arguments": '{"question": "18层楼梯"}'}},
                ],
            }, {"total_tokens": 5}, 1

        def fake_tool_2(name, args, *a, **kw):
            call_counts["tool"] += 1
            if call_counts["tool"] > 1:
                raise AssertionError("停止后不应执行第二个工具")
            # 第 1 个工具执行期间收到停止请求
            self.assertEqual(self.a.post("/api/chat/cancel", json={"request_id": rid2}).status_code, 200)
            return _search_res()

        with mock.patch.object(glm, "chat", side_effect=fake_glm_2), \
                mock.patch.object(tools, "execute", side_effect=fake_tool_2):
            r2 = self.a.post("/api/chat", json={"session_id": sid2, "message": msg, "request_id": rid2})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json()["cancelled"])
        self.assertEqual(call_counts, {"scheduler": 1, "tool": 1})
        snap2_after = self._snapshot(sid2, None)
        self.assertEqual(snap2_after["turns_n"], snap2_before["turns_n"])
        self.assertEqual(snap2_after["s_row"], snap2_before["s_row"])
        self.assertEqual(snap2_after["mem_rows"], snap2_before["mem_rows"])
        self.assertEqual(len(snap2_after["cancelled_rows"]), 1)
        rec2 = json.loads(snap2_after["cancelled_rows"][0]["record_json"])
        self.assertEqual(rec2["user_message"], msg)
        self.assertEqual(len(rec2["tools"]), 1)
        self.assertEqual(self.a.get("/api/me").json()["used_today"], 2)

        # 3. 停止发生在写库前（项目内：工具已完成、render.compose 时触发停止）：不写 add_project_fields、不写记忆、不写 turns、不改状态/摘要
        sid3, pid3 = self._seed_rich_session(in_project=True, proj_name="停止测试项目2")
        snap3_before = self._snapshot(sid3, pid3)
        rid3 = "req_before_write_03"
        orig_compose = render.compose

        def fake_glm_3(messages, **kw):
            sys_txt = messages[0]["content"]
            if sys_txt == project.SYSTEM:
                return {"content": json.dumps({"层数": 27, "所在地区": "上海"}, ensure_ascii=False)}, {"total_tokens": 2}, 1
            if sys_txt == memory.SYSTEM:
                return {"content": json.dumps({"items": [{"category": "检查范围", "text": "暂不考虑地下室人防"}]}, ensure_ascii=False)}, {"total_tokens": 2}, 1
            return _tool_msg("regulation_qa", {"question": msg}), {"total_tokens": 5}, 1

        def cancel_on_compose(*args, **kwargs):
            self.assertEqual(self.a.post("/api/chat/cancel", json={"request_id": rid3}).status_code, 200)
            return orig_compose(*args, **kwargs)

        with mock.patch.object(glm, "chat", side_effect=fake_glm_3), \
                mock.patch.object(tools, "execute", return_value=_qa_res()), \
                mock.patch.object(render, "compose", side_effect=cancel_on_compose):
            r3 = self.a.post("/api/chat", json={"session_id": sid3, "message": msg, "request_id": rid3})
        self.assertEqual(r3.status_code, 200, r3.text)
        self.assertTrue(r3.json()["cancelled"])
        snap3_after = self._snapshot(sid3, pid3)
        self.assertEqual(snap3_after["turns_n"], snap3_before["turns_n"])
        self.assertEqual(snap3_after["proj_info"], snap3_before["proj_info"])
        self.assertEqual(snap3_after["s_row"], snap3_before["s_row"])
        self.assertEqual(snap3_after["mem_rows"], snap3_before["mem_rows"])
        self.assertEqual(len(snap3_after["cancelled_rows"]), 1)
        self.assertEqual(self.a.get("/api/me").json()["used_today"], 3)

    def test_cancelled_turns_excluded_from_turns_sidebar_sessions_and_admin_stats(self):
        sid = store.new_session_id()
        rid = "req_hidden_turn_01"

        def cancel_during_glm(messages, **kw):
            cancel.cancel(rid, self.uid_a)
            return {"content": "不会被写入"}, {"total_tokens": 1}, 1

        with mock.patch.object(glm, "chat", side_effect=cancel_during_glm), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            res = self.a.post("/api/chat", json={"session_id": sid, "message": "被停止的新窗口提问", "request_id": rid})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["cancelled"])

        # /api/session/{sid}/turns、/api/sessions、/api/sidebar 均不包含被停止的轮次与空窗口
        self.assertEqual(self.a.get(f"/api/session/{sid}/turns").json()["turns"], [])
        self.assertEqual(self.a.get("/api/sessions").json()["sessions"], [])
        sb = self.a.get("/api/sidebar").json()
        self.assertEqual(sb["windows"], [])

        # 管理后台统计与日志不包含 cancelled_turns
        ov = admin_stats.overview("all")
        self.assertEqual(ov["turns"], 0)
        logs = admin_stats.logs({"module": "all"})
        self.assertEqual(logs["total"], 0)

    def test_cancel_responses_validation_and_duplicate_request(self):
        # request_id 格式校验
        self.assertEqual(self.a.post("/api/chat", json={"message": "hi", "request_id": "short"}).json()["code"], "invalid_request_id")
        self.assertEqual(self.a.post("/api/chat", json={"message": "hi", "request_id": "bad id!"}).json()["code"], "invalid_request_id")
        self.assertEqual(self.a.post("/api/chat", json={"message": "hi", "request_id": "a" * 65}).json()["code"], "invalid_request_id")

        # cancel 404：不存在
        r404 = self.a.post("/api/chat/cancel", json={"request_id": "nonexistent_req_1"})
        self.assertEqual(r404.status_code, 404)

        # 进行中的请求：cancel 返回 200；别人的 cancel 返回 404；重复提交同一 request_id 返回 409 duplicate_request 且不扣额度
        rid_live = "req_live_cancel_01"
        started = threading.Event()
        proceed = threading.Event()

        def slow_glm(messages, **kw):
            started.set()
            proceed.wait(timeout=5)
            return {"content": "完成"}, {"total_tokens": 2}, 1

        holder = {}

        def run_chat():
            with mock.patch.object(glm, "chat", side_effect=slow_glm), \
                    mock.patch.object(project, "extract", return_value=({}, None)):
                holder["resp"] = self.a.post("/api/chat", json={"message": "慢问题", "request_id": rid_live})

        th = threading.Thread(target=run_chat)
        th.start()
        self.assertTrue(started.wait(timeout=5))
        try:
            # 重复提交进行中 request_id -> 409 duplicate_request
            dup = self.a.post("/api/chat", json={"message": "慢问题", "request_id": rid_live})
            self.assertEqual((dup.status_code, dup.json()["code"]), (409, "duplicate_request"))
            # 别人的 request_id -> 404
            self.assertEqual(self.b.post("/api/chat/cancel", json={"request_id": rid_live}).status_code, 404)
            # 本人未结束 -> 200
            ok = self.a.post("/api/chat/cancel", json={"request_id": rid_live})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["ok"])
        finally:
            proceed.set()
            th.join(timeout=5)
        self.assertTrue(holder["resp"].json()["cancelled"])

        # 已结束的请求：cancel 返回 409 already_done；重复提交仍返回 409 duplicate_request
        rid_done = "req_done_already_01"
        with mock.patch.object(glm, "chat", return_value=({"content": "好了"}, {"total_tokens": 2}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            r_done = self.a.post("/api/chat", json={"message": "快问题", "request_id": rid_done})
        self.assertEqual(r_done.status_code, 200)
        self.assertNotIn("cancelled", r_done.json())
        r409 = self.a.post("/api/chat/cancel", json={"request_id": rid_done})
        self.assertEqual((r409.status_code, r409.json()["code"]), (409, "already_done"))
        dup_after = self.a.post("/api/chat", json={"message": "快问题", "request_id": rid_done})
        self.assertEqual((dup_after.status_code, dup_after.json()["code"]), (409, "duplicate_request"))
        # 只扣了 2 次（rid_live + rid_done），duplicate_request 未扣
        self.assertEqual(self.a.get("/api/me").json()["used_today"], 2)

    def test_regenerate_free_once_and_all_fallback_conditions(self):
        sid = store.new_session_id()
        rid1 = "req_cancel_regen_01"

        def cancel_immediately(messages, **kw):
            cancel.cancel(rid1, self.uid_a)
            return {"content": "中断"}, {"total_tokens": 1}, 1

        # 设每日上限为 1，测试即使 remaining == 0 时重新生成仍免扣成功
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "1"}):
            with mock.patch.object(glm, "chat", side_effect=cancel_immediately), \
                    mock.patch.object(project, "extract", return_value=({}, None)):
                r1 = self.a.post("/api/chat", json={"session_id": sid, "message": "消防电梯前室", "request_id": rid1})
            self.assertTrue(r1.json()["cancelled"])
            self.assertEqual(self.a.get("/api/me").json()["remaining"], 0)

            # 条件不满足时不免扣（不报错，走普通扣额度流程 -> 因上限 1 被 429 拦截）：
            # 1) 别人的 regenerate_of -> 按普通扣
            self.assertEqual(self.b.post("/api/chat", json={"session_id": sid, "message": "消防电梯前室", "regenerate_of": rid1}).status_code, 403)
            sid_b = store.new_session_id()
            with mock.patch.object(glm, "chat", return_value=({"content": "答"}, {"total_tokens": 1}, 1)), \
                    mock.patch.object(project, "extract", return_value=({}, None)):
                self.b.post("/api/chat", json={"session_id": sid_b, "message": "消防电梯前室", "regenerate_of": rid1})
            self.assertEqual(self.b.get("/api/me").json()["used_today"], 1)

            # 2) 不同窗口 -> 不免扣
            other_sid = store.new_session_id()
            r_diff_win = self.a.post("/api/chat", json={"session_id": other_sid, "message": "消防电梯前室", "regenerate_of": rid1})
            self.assertEqual(r_diff_win.status_code, 429)

            # 3) 问题文字不同 -> 不免扣
            r_diff_msg = self.a.post("/api/chat", json={"session_id": sid, "message": "消防电梯", "regenerate_of": rid1})
            self.assertEqual(r_diff_msg.status_code, 429)

            # 4) 满足全部条件：同一用户、同一窗口、问题相同、确已停止、尚未使用 -> 免扣一次！
            with mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "消防电梯前室"}), {"total_tokens": 5}, 1)), \
                    mock.patch.object(project, "extract", return_value=({}, None)), \
                    mock.patch.object(tools, "execute", return_value=_qa_res()):
                r_ok = self.a.post("/api/chat", json={
                    "session_id": sid,
                    "message": "消防电梯前室",
                    "request_id": "req_regen_ok_02",
                    "regenerate_of": rid1,
                })
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            self.assertNotIn("cancelled", r_ok.json())
            self.assertEqual(self.a.get("/api/me").json()["used_today"], 1)
            self.assertEqual(len(self.a.get(f"/api/session/{sid}/turns").json()["turns"]), 1)

            # 5) 只能免扣一次：再用同一 regenerate_of -> 按普通提问扣额度（429）
            r_twice = self.a.post("/api/chat", json={"session_id": sid, "message": "消防电梯前室", "regenerate_of": rid1})
            self.assertEqual(r_twice.status_code, 429)

            # 6) 进程登记丢失（重启）-> 按普通提问扣额度，不报错
            cancel.clear()
            r_lost = self.a.post("/api/chat", json={"session_id": sid, "message": "消防电梯前室", "regenerate_of": rid1})
            self.assertEqual(r_lost.status_code, 429)

    def test_stream_cancel_emits_cancelled_event_and_skips_turns(self):
        sid = store.new_session_id()
        rid = "req_stream_cancel_01"

        def cancel_in_stream(messages, **kw):
            cancel.cancel(rid, self.uid_a)
            return _tool_msg("regulation_qa", {"question": "楼梯"}), {"total_tokens": 2}, 1

        with mock.patch.object(glm, "chat", side_effect=cancel_in_stream), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(tools, "execute", side_effect=AssertionError("流式停止后不应调用工具")):
            r = self.a.post("/api/chat/stream", json={"session_id": sid, "message": "流式停止测试", "request_id": rid})
        self.assertEqual(r.status_code, 200)
        self.assertIn("event: cancelled", r.text)
        self.assertNotIn("event: result", r.text)
        self.assertEqual(self.a.get(f"/api/session/{sid}/turns").json()["turns"], [])

    def test_export_all_memories_zip_empty_multiple_collision_and_importable(self):
        # 1. 没有任何项目记忆（仅有窗口记忆与已忘记的项目记忆）-> 404 no_memories
        p_empty = self.a.post("/api/projects", json={"name": "空项目"}).json()["id"]
        fg = self.a.post(f"/api/projects/{p_empty}/memories", json={"category": "项目事实", "text": "将被忘记的记忆"}).json()
        self.a.delete(f"/api/memories/{fg['id']}")
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 1}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            free_sid = self.a.post("/api/chat", json={"message": "自由窗口"}).json()["session_id"]
        self.a.post(f"/api/session/{free_sid}/memories", json={"category": "回答偏好", "text": "窗口记忆不导出"})

        r404 = self.a.get("/api/memories/export-all")
        self.assertEqual((r404.status_code, r404.json()["code"]), (404, "no_memories"))

        # 2. 多个有记忆项目 + 清洗后重名项目（如 滨江/3#楼 与 滨江:3#楼）
        p1 = self.a.post("/api/projects", json={"name": "滨江/3#楼"}).json()["id"]
        time.sleep(0.01)
        p2 = self.a.post("/api/projects", json={"name": "滨江:3#楼"}).json()["id"]
        time.sleep(0.01)
        p3 = self.a.post("/api/projects", json={"name": "独立住宅项目"}).json()["id"]
        self.a.post(f"/api/projects/{p1}/memories", json={"category": "项目事实", "text": "标准层为一梯四户"})
        self.a.post(f"/api/projects/{p2}/memories", json={"category": "检查范围", "text": "暂不考虑地下人防"})
        self.a.post(f"/api/projects/{p3}/memories", json={"category": "回答偏好", "text": "先给结论再列条文"})

        # 他人项目记忆不应混入
        pb = self.b.post("/api/projects", json={"name": "他人项目"}).json()["id"]
        self.b.post(f"/api/projects/{pb}/memories", json={"category": "项目事实", "text": "他人的记忆"})

        r_zip = self.a.get("/api/memories/export-all")
        self.assertEqual(r_zip.status_code, 200, r_zip.text)
        self.assertEqual(r_zip.headers["content-type"], "application/zip")
        disp = r_zip.headers["content-disposition"]
        self.assertIn("filename*=UTF-8''" + quote("全部项目记忆_"), disp)

        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 3)
            # 两个清洗后同为 滨江_3#楼_项目记忆_YYYYMMDD.md 的文件自动加序号避免覆盖
            self.assertEqual(len(set(names)), 3)
            self.assertTrue(any(n.endswith("_2.md") for n in names))
            contents = {n: zf.read(n).decode("utf-8") for n in names}

        # 每份文件内容与单项目导出逐字相同，且可被导入预览接口接受
        single_texts = {
            self.a.get(f"/api/projects/{pid}/memories/export").text
            for pid in (p1, p2, p3)
        }
        self.assertEqual(set(contents.values()), single_texts)
        for fname, md_text in contents.items():
            self.assertNotIn("窗口记忆不导出", md_text)
            self.assertNotIn("将被忘记的记忆", md_text)
            self.assertNotIn("他人的记忆", md_text)
            imp = self.a.post("/api/memories/import", files={"file": (fname, md_text.encode("utf-8"), "text/markdown")})
            self.assertEqual(imp.status_code, 200, imp.text)
            self.assertEqual(len(imp.json()["items"]), 1)

    @staticmethod
    def _strip_timing(obj):
        """递归去掉耗时类字段：键名为 timings / ms，或以 _ms 结尾（tools[].ms、prefetch_wait_ms、stages_ms、timings 等）。
        其余字段一律保留逐字节比较。负载高时两次运行的耗时会差 1 ms，是这条用例偶发失败的原因。"""
        if isinstance(obj, dict):
            return {k: TestCancelRegenerateAndExportAll._strip_timing(v) for k, v in obj.items()
                    if not (k in ("timings", "ms") or k.endswith("_ms"))}
        if isinstance(obj, list):
            return [TestCancelRegenerateAndExportAll._strip_timing(v) for v in obj]
        return obj

    def test_with_request_id_not_cancelled_byte_identical_to_without_request_id(self):
        # 硬性规则第 2 条：带 request_id 但未停止时，调度消息、工具参数、返回体、写库与不带时完全相同
        def run_once(with_req_id):
            tmp_sub = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            self.addCleanup(tmp_sub.cleanup)
            with mock.patch.object(store, "DB_PATH", Path(tmp_sub.name) / "cmp.db"):
                store.init()
                auth.init()
                drawing_api.init()
                personal_api.init()
                cancel.clear()
                glm_msgs, tool_calls = [], []

                def fake_glm(messages, **kw):
                    if messages[0]["content"] == memory.SYSTEM:
                        return {"content": '{"items": []}'}, {"total_tokens": 1}, 1
                    glm_msgs.append(json.loads(json.dumps(messages, ensure_ascii=False)))
                    return _tool_msg("regulation_qa", {"question": "楼梯净宽"}), {"total_tokens": 5}, 1

                def fake_tool(*a, **kw):
                    tool_calls.append({"args": list(a[:3]), "allow_outline": kw.get("allow_outline")})
                    return _qa_res()

                sid = "same_session_id_01"
                rid = "req_unstopped_01" if with_req_id else None
                if rid:
                    cancel.register(rid, "U001", sid, "18层住宅楼梯净宽是多少")
                with mock.patch.object(glm, "chat", side_effect=fake_glm), \
                        mock.patch.object(project, "extract", return_value=({"建筑类型": "住宅", "层数": 18}, {"ms": 1, "tokens": 2, "error": ""})), \
                        mock.patch.object(tools, "execute", side_effect=fake_tool):
                    out = core.chat(sid, "18层住宅楼梯净宽是多少", invite_code="U001", request_id=rid)
                if rid:
                    cancel.mark_done(rid)
                with store._lock, store._conn() as c:
                    trow = dict(c.execute("SELECT session_id, idx, user_message, rewritten, route, answer_mode, answer, tools_json, citations_json, tokens, project_json, result_json, invite_code, seq, uses_personal, scope, full_json FROM turns").fetchone())
                    srow = dict(c.execute("SELECT id, project_json, summary, summarized_turns, state_json, invite_code, kind, title FROM sessions").fetchone())
                    ct_n = c.execute("SELECT COUNT(*) FROM cancelled_turns").fetchone()[0]
                out_cmp = self._strip_timing(out)
                return glm_msgs, tool_calls, out_cmp, trow, srow, ct_n

        a = run_once(False)
        b = run_once(True)
        self.assertEqual(a[0], b[0])  # glm_messages
        self.assertEqual(a[1], b[1])  # tool_calls
        self.assertEqual(a[2], b[2])  # response dict (no extra request_id field)
        # 比较写库：库里存成 JSON 文本的列先解析、去掉耗时类字段（只去耗时，其余字段仍逐字节比较），其余列原样比较
        def norm_row(r):
            return {k: (self._strip_timing(json.loads(v)) if k in ("tools_json", "result_json", "full_json") and v else v)
                    for k, v in r.items()}
        self.assertEqual(norm_row(a[3]), norm_row(b[3]))
        self.assertEqual(a[4], b[4])  # sessions row
        self.assertEqual(b[5], 0)     # cancelled_turns 为空


if __name__ == "__main__":
    unittest.main()
