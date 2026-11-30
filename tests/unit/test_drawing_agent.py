# -*- coding: utf-8 -*-
"""对话中的图纸自查工具（第 6 步，规则文档第八部分）单元测试：会话关联、drawing_result、drawing_recheck 的确认流程。

覆盖：未确认不得重新检查（确认由代码强制）、修正越权（改限值、改结论）被拒、他人任务不可关联、到期后重新检查返回已过期、
只有关联了图纸任务的会话才向模型提供图纸工具。GLM 用替身；读图用 ezdxf 样例图（tests/unit/drawing_fixtures）。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_drawing_agent.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads_agent")

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, core, drawing_api, drawing_tools, glm, memory, project, store  # noqa: E402
from agent.app import app  # noqa: E402
from tests.unit.drawing_fixtures.builder import fake_run_in_child  # noqa: E402

core.PREFETCH = False
DWG = b"AC1018" + b"\0" * 200


def tool_msg(name, args):
    return ({"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}, {}, 1)


def make_task(c):
    with mock.patch.object(drawing_api, "run_in_child", side_effect=fake_run_in_child):
        tid = c.post("/api/drawing/check", files={"file": ("a.dwg", DWG)}, data={"stair_type": "公共"}).json()["task_id"]
        t0 = time.time()
        while time.time() - t0 < 10:
            d = c.get(f"/api/drawing/check/{tid}").json()
            if d["status"] == "done":
                return tid, d
            time.sleep(0.05)
    raise AssertionError("任务没有完成")


def login(c):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv["uid"]


class TestDrawingAgent(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = login(self.c)
        self.tid, self.d = make_task(self.c)
        self.door = next(i["members"][0]["object_id"] for i in self.d["result"]["issues"] if i["rule_id"] == "R4")
        self.sid = store.new_session_id()

    def chat(self, message, model_reply=None, link=True):
        side = [model_reply] if model_reply else []
        with mock.patch.object(glm, "chat", side_effect=side) as g, \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)):
            out = core.chat(self.sid, message, self.code, drawing_task_id=self.tid if link else None)
        return out, g

    def versions(self):
        return [v["version"] for v in drawing_api.task_payload(self.tid, self.code)["versions"]]

    def test_tools_only_when_linked(self):
        _, g = self.chat("你好", ({"content": "你好"}, {}, 1), link=False)
        names = {t["function"]["name"] for t in g.call_args.kwargs["tools"]}
        self.assertNotIn("drawing_recheck", names)
        _, g = self.chat("你好", ({"content": "你好"}, {}, 1))
        names = {t["function"]["name"] for t in g.call_args.kwargs["tools"]}
        self.assertTrue({"drawing_result", "drawing_recheck"} <= names)
        system = g.call_args.args[0][0]["content"]
        self.assertIn("只有用户明确陈述了修正内容才调用 drawing_recheck", system)
        self.assertIn(self.door, g.call_args.args[0][1]["content"])          # 对话状态中列出可引用的对象编号

    def test_drawing_result_rendered_by_code(self):
        out, _ = self.chat("我的图纸有什么问题", tool_msg("drawing_result", {}))
        self.assertEqual(out["answer_mode"], "DRAWING")
        self.assertIn("问题清单", out["answer"])
        self.assertNotIn(self.door, out["answer"])                            # 10/22：用户可见文字不显示内部对象编号
        self.assertNotIn("编号", out["answer"])
        self.assertIn("AI 可能会犯错，结果仅供参考。", out["answer"])
        # 10/22 改版：页内对话只给摘要——四档问题数（按检查项）+ 问题清单每项一行，详细结果见左侧
        counts = drawing_api.item_counts(drawing_api.task_payload(self.tid, self.code)["result"])
        self.assertIn("检查项 " + "；".join(f"{k} {counts[k]}" for k in drawing_api.COUNT_KEYS), out["answer"])
        self.assertIn("见左侧结果", out["answer"])
        self.assertNotIn("识别出的建筑信息", out["answer"])
        self.assertNotIn("需核对的检查项", out["answer"])

    def test_summary_limits_issue_lines(self):
        res = {"rules": [{"id": "R4", "name": "门宽", "items": [{"item": f"门 {i}", "status": "问题", "finding": "x"} for i in range(15)]}],
               "issues": [{"rule_id": "R4", "status": "问题", "item": f"门 {i}", "finding": "宽度不足"} for i in range(15)]}
        text = drawing_tools.render_summary({"file_name": "a.dwg", "result": res})
        self.assertEqual(text.count("\n- [R4 问题]"), 10)
        self.assertIn("……另有 5 项，见左侧结果", text)
        self.assertIn("检查项 问题 15；建议 0；需核对 0；未发现问题 0", text)

    def test_recheck_requires_confirmation(self):
        corr = {"objects": [{"object_id": self.door, "category": "卫生间门"}]}
        out, _ = self.chat("这樘门是卫生间门", tool_msg("drawing_recheck", {"corrections": corr}))
        self.assertTrue(out["drawing"]["awaiting_confirmation"])
        self.assertIn("确认", out["answer"])
        self.assertIn("门类别（", out["answer"])
        self.assertIn("→ 卫生间门", out["answer"])
        self.assertNotIn(self.door, out["answer"])
        self.assertEqual(self.versions(), [0])                               # 未确认：没有重新检查
        out, g = self.chat("确认")
        self.assertFalse(g.called)                                           # 确认后由代码直接执行，不经过模型
        self.assertEqual(self.versions(), [0, 1])
        # 10/22 改版：只写本次修正项、新版本号、四档问题数变化、结论变化的检查项，指向左侧第 n 次修正
        ans = out["answer"]
        self.assertIn("生成第 1 版结果", ans)
        p1 = drawing_api.task_payload(self.tid, self.code)
        text = p1["result"]["corrections"][0]["text"]
        self.assertIn(f"- {text}", ans)                                     # 与 corrections[].text 完全一致
        self.assertTrue(text.startswith("门类别（") and text.endswith("→ 卫生间门"))
        self.assertIn("问题数变化：问题", ans)
        self.assertRegex(ans, r"- \[R4\] 门 700 mm[^\n]*：问题 → 未发现问题")
        self.assertIn("详细结果见左侧第 1 次修正。", ans)
        self.assertNotIn("识别出的建筑信息", ans)
        r4 = next(r for r in drawing_api.task_payload(self.tid, self.code)["result"]["rules"] if r["id"] == "R4")
        self.assertIn("依据用户提供的信息", r4["items"][0]["finding"])

    def test_model_cannot_skip_confirmation(self):
        corr = {"building": {"storeys": 3}}
        # 模型连续两轮直接调用 drawing_recheck，但用户第二轮并没有确认：仍然只是复述，不执行
        self.chat("层数是3层吗", tool_msg("drawing_recheck", {"corrections": corr}))
        out, _ = self.chat("我也不确定", tool_msg("drawing_recheck", {"corrections": corr}))
        self.assertTrue(out["drawing"]["awaiting_confirmation"])
        self.assertEqual(self.versions(), [0])

    def test_non_affirm_cancels_pending(self):
        corr = {"building": {"storeys": 3}}
        self.chat("其实是3层", tool_msg("drawing_recheck", {"corrections": corr}))
        self.chat("算了，先不改", ({"content": "好的"}, {}, 1))
        s = store.get_session(self.sid)
        self.assertNotIn("pending", s["state"])
        self.chat("确认", ({"content": "好的"}, {}, 1))                        # 待确认已作废：单独说"确认"不会执行
        self.assertEqual(self.versions(), [0])

    def test_confirmation_only_in_next_turn(self):
        # 10/21 答复第 26 条：确认必须出现在复述之后的下一轮，隔轮作废（即使中间一轮没有清掉待确认，也按轮次判定）
        corr = {"building": {"storeys": 3}}
        self.chat("其实是3层", tool_msg("drawing_recheck", {"corrections": corr}))
        s = store.get_session(self.sid)
        s["state"]["pending"]["turn_index"] -= 1          # 模拟复述之后又隔了一轮
        store.save_session(s)
        out, g = self.chat("确认", ({"content": "好的"}, {}, 1))
        self.assertTrue(g.called)                          # 不按确认处理，交给调度模型
        self.assertEqual(self.versions(), [0])
        self.assertNotIn("pending", store.get_session(self.sid)["state"])

    def test_forbidden_corrections_rejected(self):
        for corr in ({"limits": {"R4": 0.7}}, {"objects": [{"object_id": self.door, "status": "未发现问题"}]}):
            out, _ = self.chat("把这条改成通过", tool_msg("drawing_recheck", {"corrections": corr}))
            self.assertIn("不能按这样修正", out["answer"])
            self.assertIn("不能修改限值或直接改判结论", out["answer"])
            self.assertFalse(out["drawing"]["awaiting_confirmation"])
        self.assertEqual(self.versions(), [0])

    def test_expired(self):
        corr = {"building": {"storeys": 3}}
        self.chat("其实是3层", tool_msg("drawing_recheck", {"corrections": corr}))
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, self.tid))
            drawing_api.cleanup()
            out, _ = self.chat("确认")
            self.assertIn("未能重新检查", out["answer"])
            self.assertIn("超过保留时长", out["answer"])

    def test_cannot_link_others_task(self):
        other = TestClient(app)
        login(other)
        r = other.post("/api/chat", json={"message": "看看图纸", "drawing_task_id": self.tid})
        self.assertEqual((r.status_code, r.json()["code"]), (404, "task_not_found"))
        sid = store.new_session_id()
        r = other.patch(f"/api/session/{sid}/drawing", json={"drawing_task_id": self.tid})
        self.assertEqual(r.status_code, 404)
        r = self.c.patch(f"/api/session/{sid}/drawing", json={"drawing_task_id": self.tid})
        self.assertEqual(r.json()["drawing_task_id"], self.tid)
        self.assertEqual(self.c.get(f"/api/session/{sid}/drawing").json()["drawing_task_id"], self.tid)
        r = self.c.patch(f"/api/session/{sid}/drawing", json={"drawing_task_id": None})
        self.assertIsNone(r.json()["drawing_task_id"])

    def test_session_list_has_drawing_task_id(self):
        # 10/22 补充：GET /api/sessions 每项带 drawing_task_id，未关联为 null
        self.chat("我的图纸有什么问题", tool_msg("drawing_result", {}))
        linked = self.sid
        self.sid = store.new_session_id()
        self.chat("你好", ({"content": "你好"}, {}, 1), link=False)
        got = {s["id"]: s["drawing_task_id"] for s in self.c.get("/api/sessions").json()["sessions"]}
        self.assertEqual(got[linked], self.tid)
        self.assertIsNone(got[self.sid])
        self.c.patch(f"/api/session/{linked}/drawing", json={"drawing_task_id": None})
        got = {s["id"]: s["drawing_task_id"] for s in self.c.get("/api/sessions").json()["sessions"]}
        self.assertIsNone(got[linked])

    def test_open_drawing(self):
        # 10/22：开启图纸核对——新建会话 + 代码排版的开场回答；不调用模型、不计问答额度、写入历史、统计排除
        from agent import admin_stats
        used = auth.quota(self.code)["used_today"]
        with mock.patch.object(glm, "chat") as g:
            r = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertFalse(g.called)
        self.assertEqual(auth.quota(self.code)["used_today"], used)
        self.assertEqual(d["answer_mode"], "DRAWING")
        self.assertTrue(d["drawing"]["opening"])
        self.assertIn("问题清单", d["answer"])
        self.assertEqual(d["answer"], drawing_tools.render_summary(drawing_api.task_payload(self.tid, self.code)))
        sid = d["session_id"]
        got = {s["id"]: s for s in self.c.get("/api/sessions").json()["sessions"]}
        self.assertEqual(got[sid]["drawing_task_id"], self.tid)
        self.assertTrue(got[sid]["title"].startswith("图纸核对："))
        turns = self.c.get(f"/api/session/{sid}/turns").json()
        self.assertEqual(turns["turns"][0]["result"]["answer"], d["answer"])
        with store._lock, store._conn() as c:
            row = c.execute("SELECT seq, opening FROM turns WHERE id=?", (d["turn_id"],)).fetchone()
        self.assertEqual((row["seq"], row["opening"]), (0, 1))
        self.assertNotIn(d["turn_id"], [x.get("turn_id") for x in admin_stats.logs({})["items"]])
        # 之后的对话照常：复述后下一轮确认才重新检查
        self.sid = sid
        corr = {"building": {"storeys": 3}}
        self.chat("其实是3层", tool_msg("drawing_recheck", {"corrections": corr}), link=False)
        out, _ = self.chat("确认", link=False)
        self.assertEqual(self.versions(), [0, 1])

    def test_open_drawing_existing_session_and_errors(self):
        self.chat("你好", ({"content": "你好"}, {}, 1), link=False)
        r = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid, "session_id": self.sid})
        self.assertEqual(r.json()["session_id"], self.sid)
        self.assertEqual(r.json()["turn_index"], 1)
        self.assertEqual(self.c.get(f"/api/session/{self.sid}/drawing").json()["drawing_task_id"], self.tid)
        other = TestClient(app)
        login(other)
        r = other.post("/api/drawing/open", json={"drawing_task_id": self.tid})
        self.assertEqual((r.status_code, r.json()["code"]), (404, "task_not_found"))
        r = other.post("/api/drawing/open", json={"drawing_task_id": "x", "session_id": self.sid})
        self.assertEqual(r.status_code, 403)
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, self.tid))
            drawing_api.cleanup()
            r = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid})   # V0.5：图纸文件已删，检查结果保留 7 天，仍可打开对话
            self.assertEqual(r.status_code, 200)
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 8 * 86400, self.tid))
        drawing_api.cleanup()
        r = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid})
        self.assertEqual((r.status_code, r.json()["code"]), (410, "expired"))

    def test_render_changes_format(self):
        # 10/22：修正项复述带对象与单位，数值两位小数
        chg = [{"section": "building", "field": "storey_heights", "label": "层高", "object_id": None,
                "original": {"2": 2.9}, "corrected": {"2": 3.0}},
               {"section": "objects", "field": "category", "label": "门的类别", "object_id": "door-1", "object": "x",
                "location": {"sheet_no": "JZ-102", "view": "二层平面图", "rooms": "厨房 ↔ 起居室"}, "original": "厨房门", "corrected": "卫生间门"},
               {"section": "premise", "field": "stair_type", "label": "楼梯类型", "object_id": None, "original": "不确定", "corrected": "公共"},
               {"section": "building", "field": "building_height_m", "label": "建筑高度", "object_id": None, "original": None, "corrected": 24},
               {"section": "premise", "field": "urban", "label": "是否城镇住宅", "object_id": None, "original": True, "corrected": False},
               {"section": "building", "field": "storeys", "label": "地上层数", "object_id": None, "original": 30, "corrected": 3}]
        self.assertEqual(drawing_tools.render_changes(chg).split("\n"), [
            "- 2 层层高：2.90 m → 3.00 m",
            "- 门类别（JZ-102 二层平面图 / 厨房 ↔ 起居室）：厨房门 → 卫生间门",
            "- 楼梯类型：不确定 → 公共",
            "- 建筑高度：未识别 → 24.00 m",
            "- 是否城镇住宅：是 → 否",
            "- 地上层数：30 层 → 3 层"])

    def test_unknown_summary_limited(self):
        # 10/22：需核对按规则汇总条数，每条规则最多 3 个例子
        res = {"rules": [{"id": "R4", "name": "门宽", "status": "需核对", "items": [
            {"item": f"门 {i}", "status": "需核对", "finding": f"原因 {i % 5}", "object_id": f"door-{i}", "location": {"text": "一层"}}
            for i in range(10)]}], "issues": [], "building_info": {}}
        text = drawing_tools.render_result({"file_name": "a.dwg", "result": res})
        self.assertIn("- R4 门宽：10 项，例如：", text)
        self.assertEqual(text.count("  · "), 3)
        self.assertNotIn("door-", text)

    # /api/chat 与 POST /api/drawing/open 的返回字段类型（10/22：两个接口用同一份类型检查）
    RESPONSE_TYPES = {
        "session_id": str, "turn_id": int, "turn_index": int, "original_question": str, "rewritten_question": str, "tools": list,
        "project_info": dict, "project_updates": list, "timings": dict, "tokens": dict, "answer": str, "answer_mode": str, "route": str,
        "citations": list, "deprecation_notices": list, "outline": list, "folded_groups": list, "folded_items": list,
        "clause": (dict, type(None)), "search": (dict, type(None)), "removed_items": list, "structured": (dict, type(None)),
        "lead": str, "notice": str, "fallback_from": str, "fallback_error": str, "drawing": (dict, type(None)), "degraded": list,
        "prefetch": (str, type(None)), "project_notice": str}
    TIMING_KEYS = {"agent_ms", "project_ms", "tool_ms", "render_ms", "summary_ms", "total_ms"}

    def check_types(self, d, where):
        for k, t in self.RESPONSE_TYPES.items():
            self.assertIn(k, d, f"{where} 缺少 {k}")
            self.assertIsInstance(d[k], t, f"{where}.{k} 类型为 {type(d[k]).__name__}")
        self.assertTrue(self.TIMING_KEYS <= set(d["timings"]), where)
        self.assertEqual(set(d["tokens"]), {"agent", "tool", "project"}, where)

    def test_open_and_chat_field_types(self):
        opened = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid}).json()
        call = tool_msg("drawing_result", {})
        with mock.patch.object(glm, "chat", side_effect=[call]), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)):
            chat_d = self.c.post("/api/chat", json={"message": "结果怎么样", "session_id": opened["session_id"]}).json()
        with mock.patch.object(glm, "chat", side_effect=[({"content": "你好"}, {}, 1)]), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            chat_q = self.c.post("/api/chat", json={"message": "你好"}).json()
        for d, where in ((opened, "/api/drawing/open"), (chat_d, "/api/chat（图纸）"), (chat_q, "/api/chat（普通）")):
            self.check_types(d, where)
        self.assertEqual(set(opened), set(chat_d))                       # 两个接口的字段集合相同
        self.assertEqual((opened["project_updates"], opened["degraded"]), ([], []))

    def test_turns_record_drawing_task(self):
        # 10/22：关联图纸的会话中，DRAWING 回答与普通问题都记录所属图纸任务（管理后台日志归入图纸自查模块）；开场回答不计入日志
        from agent import admin_stats
        opened = self.c.post("/api/drawing/open", json={"drawing_task_id": self.tid}).json()
        self.sid = opened["session_id"]
        a, _ = self.chat("我的图纸有什么问题", tool_msg("drawing_result", {}), link=False)
        b, _ = self.chat("你好", ({"content": "你好"}, {}, 1), link=False)
        other = store.new_session_id()
        self.sid = other
        c_, _ = self.chat("普通问题", ({"content": "你好"}, {}, 1), link=False)
        with store._lock, store._conn() as c:
            got = {r["id"]: r["drawing_task_id"] for r in c.execute("SELECT id, drawing_task_id FROM turns")}
        self.assertEqual((got[opened["turn_id"]], got[a["turn_id"]], got[b["turn_id"]], got[c_["turn_id"]]),
                         (self.tid, self.tid, self.tid, ""))
        items = admin_stats.logs({"module": "drawing"}, 1, 100)["items"]
        turn_ids = [i["turn_id"] for i in items if i["record"] == "turn"]
        self.assertIn(a["turn_id"], turn_ids)
        self.assertIn(b["turn_id"], turn_ids)
        self.assertNotIn(opened["turn_id"], turn_ids)
        task = next(i for i in items if i["record"] == "task" and i["task_id"] == self.tid)
        self.assertEqual((task["filename"], task["chat_turns"]), ("a.dwg", 2))
        self.assertEqual(sum(task["counts"].values()), sum(1 for r in self.d["result"]["rules"] for i in r["items"]
                                                           if i["status"] in ("问题", "建议", "需核对", "未发现问题")))

    def test_affirm_pattern(self):
        for ok in ("确认", "是的", "对", "好的，重新检查", "没问题。", "确认执行"):
            self.assertTrue(drawing_tools.AFFIRM.match(ok), ok)
        for no in ("确认一下二层层高是多少", "不对", "是不是3层", "对吗？", "算了"):
            self.assertFalse(drawing_tools.AFFIRM.match(no), no)


if __name__ == "__main__":
    unittest.main()
