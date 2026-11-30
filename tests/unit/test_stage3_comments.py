# -*- coding: utf-8 -*-
"""阶段 3 任务 ④单元测试：评论标注与画笔标注——位置 → 检查对象（locate）、调度上下文多一行（只在带位置的轮次）、
没有位置时调度输入逐字节不变、anchor / thread_id 校验、评论串接口、删除窗口、后台日志的评论位置。

全部使用临时数据库与替身，不调用任何真实模型。读图用 ezdxf 样例图（tests/unit/drawing_fixtures）。
"""
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_stage3_comments.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads_comments")

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin_stats, apply_change, auth, cancel, core, drawing_api, drawing_tools, glm, memory, project, store  # noqa: E402
from agent.app import app  # noqa: E402
from tests.unit.test_drawing_agent import make_task  # noqa: E402

core.PREFETCH = False
GUIDE = drawing_tools.GUIDE_EDIT


def sq(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# 纯函数 locate_in 用的合成数据：一页批注（两处批注，其中一处是合成批注）、两个房间（一个套在另一个里）、两扇门
LAYOUT = {
    "views": [{"view_id": "view-0", "title": "标准层平面图"}, {"view_id": "view-1", "title": "屋顶层平面图"}],
    "rooms": [
        {"object_id": "room-big", "view_id": "view-0", "outline": sq(0, 0, 10000, 6000), "name": "客厅", "category": "起居室/客厅", "state": "确定", "unit": "U01"},
        {"object_id": "room-small", "view_id": "view-0", "outline": sq(1000, 1000, 3000, 3000), "name": None, "category": "卧室", "state": "推测", "unit": "U01"},
    ],
    "doors": [
        {"object_id": "door-a", "view_id": "view-0", "x": 12000, "y": 3000, "width_mm": 900,
         "sides": [{"room": "room-big", "category": "起居室/客厅"}, {"room": None, "category": None}]},
        {"object_id": "door-b", "view_id": "view-0", "x": 12000, "y": 8000, "width_mm": 750, "sides": []},
    ],
}
MODEL = {
    "pages": [{"page_id": "p1", "title": "标准层平面图", "marks": [
        {"code": "R4-01", "box": [5000, 2000, 5500, 2500], "frame": sq(4900, 1900, 5600, 2600), "label": "R4-01"},
        {"code": "R1-01", "box": [20000, 0, 23000, 3000], "frame": sq(20000, 0, 23000, 3000), "label": "R1-01 共 3 处",
         "members": [{"code": f"R1-01-{i}", "box": [20000 + i * 1000, 0, 20900 + i * 1000, 900]} for i in range(1, 8)]},
    ]}],
    "rows": [
        {"code": "R4-01", "object_id": "door-b", "rule_id": "R4",
         "place": {"view": "标准层平面图", "sheet": "", "floors": "2 层", "rooms": [{"text": "卧室", "guess": True}, {"sep": "↔"}, {"text": "卫生间", "guess": False}], "axis": "③-④轴"}},
        {"code": "R9-01", "object_id": "room-big", "rule_id": "R9", "place": None},
        {"code": "R9-02", "object_id": "room-big", "rule_id": "R9", "place": None},
    ] + [{"code": f"R11-0{i}", "object_id": "door-a", "rule_id": "R11", "place": None} for i in range(1, 8)],
}


class TestLocateIn(unittest.TestCase):
    def loc(self, **a):
        return drawing_tools.locate_in({"kind": "point", **a}, LAYOUT, MODEL)

    def test_mark_first_even_when_inside_a_room(self):
        o = self.loc(x=5200, y=2200, view_id="view-0")           # 在批注框里，也在客厅里：先看批注
        self.assertEqual((o["kind"], o["object_id"], o["rule_codes"]), ("批注", "R4-01", ["R4-01"]))
        self.assertEqual(o["label"], "批注 R4-01（2 层 · 卧室（推测） ↔ 卫生间 · ③-④轴）")
        self.assertEqual(o["view_title"], "标准层平面图")

    def test_merged_mark_member_and_whole(self):
        whole = self.loc(x=20000 + 950, y=2500)                  # 在合成批注框里、不在任何一处里
        self.assertEqual((whole["kind"], whole["object_id"]), ("批注", "R1-01"))
        self.assertEqual(whole["label"], "批注 R1-01 共 3 处")
        self.assertEqual(whole["rule_codes"], [f"R1-01-{i}" for i in range(1, 6)])     # 最多 5 个
        one = self.loc(x=20000 + 2 * 1000 + 100, y=100)           # 在第 2 处里
        self.assertEqual((one["object_id"], one["rule_codes"]), ("R1-01-2", ["R1-01-2"]))

    def test_room_smallest_and_rule_codes_capped(self):
        o = self.loc(x=2000, y=2000, view_id="view-0")           # 套着的两个房间都包含：取面积小的
        self.assertEqual((o["kind"], o["object_id"], o["label"]), ("房间", "room-small", "U01 卧室（推测）"))
        big = self.loc(x=8000, y=5000, view_id="view-0")
        self.assertEqual((big["object_id"], big["label"], big["rule_codes"]), ("room-big", "U01 客厅", ["R9-01", "R9-02"]))

    def test_nearest_door_within_one_metre(self):
        o = self.loc(x=12000 + 700, y=3000 + 600)               # 距门 a ≈ 922 mm，不在任何房间里
        self.assertEqual((o["kind"], o["object_id"]), ("门", "door-a"))
        self.assertEqual(o["label"], "门 900 mm（起居室/客厅 ↔ 未识别）")
        self.assertEqual(o["rule_codes"], [f"R11-0{i}" for i in range(1, 6)])
        far = self.loc(x=12000 + 900, y=3000 + 600)              # ≈ 1082 mm：超过 1 m
        self.assertEqual(far["kind"], "空白")

    def test_blank_and_view_title(self):
        o = self.loc(x=-50000, y=-50000)
        self.assertEqual((o["kind"], o["object_id"], o["label"], o["rule_codes"]), ("空白", "", "", []))
        v = self.loc(x=-50000, y=-50000, view_id="view-1")
        self.assertEqual((v["kind"], v["view_title"]), ("空白", "屋顶层平面图"))

    def test_view_id_filters_rooms(self):
        o = self.loc(x=8000, y=5000, view_id="view-1")           # 声明在屋顶层视图：不会命中标准层的房间
        self.assertEqual(o["kind"], "空白")

    def test_stroke_uses_bbox(self):
        # 画笔圈住批注框（与框重叠）：批注；圈在客厅里一块没有批注的地方：房间（包围盒中心在客厅）
        s1 = drawing_tools.locate_in({"kind": "stroke", "x": 5000, "y": 2000, "stroke": [[4800, 1800], [5700, 1800], [5700, 2700], [4800, 2700]]}, LAYOUT, MODEL)
        self.assertEqual((s1["kind"], s1["object_id"]), ("批注", "R4-01"))
        s2 = drawing_tools.locate_in({"kind": "stroke", "x": 7000, "y": 4000, "stroke": [[6500, 3500], [7500, 3500], [7500, 4500], [6500, 4500]]}, LAYOUT, MODEL)
        self.assertEqual((s2["kind"], s2["object_id"]), ("房间", "room-big"))


class TestAnchorLine(unittest.TestCase):
    def test_three_forms_verbatim(self):
        obj = {"object_id": "R4-01", "kind": "批注", "label": "批注 R4-01（2 层）", "rule_codes": ["R4-01", "R4-02"]}
        a = {"kind": "point", "x": 1, "y": 2, "view_title": "标准层平面图", "object": obj}
        line = drawing_tools.anchor_line(a)
        self.assertEqual(line, "本轮是用户在图上标准层平面图的评论（位置：批注 R4-01（2 层）；相关检查项：R4-01、R4-02）。" + GUIDE)
        none = drawing_tools.anchor_line({**a, "object": {**obj, "rule_codes": []}})
        self.assertIn("相关检查项：无）", none)
        blank = drawing_tools.anchor_line({"kind": "point", "x": 1, "y": 2, "object": {"object_id": "", "kind": "空白", "label": "", "rule_codes": []}})
        self.assertEqual(blank, "本轮是用户在图上空白处的评论，没有对应的检查对象，按整份图纸的检查结果回答。" + GUIDE)
        pen = drawing_tools.anchor_line({**a, "kind": "stroke"})
        self.assertIn("的评论（画笔圈出的范围）（位置：", pen)
        pen_blank = drawing_tools.anchor_line({"kind": "stroke", "x": 1, "y": 2, "object": {"kind": "空白"}})
        self.assertTrue(pen_blank.startswith("本轮是用户在图上空白处的评论（画笔圈出的范围），没有对应的检查对象"))
        self.assertIn("（全图，未识别视图图名）", drawing_tools.anchor_line({**a, "view_title": ""}))


def _login(c):
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv["uid"]


class _Base(unittest.TestCase):
    def setUp(self):
        store.init()
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = _login(self.c)
        self.tid, _ = make_task(self.c)
        self.calls = []
        self.replies = []

        def fake_glm(messages, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            self.calls.append(messages)
            return ({"content": "好的。"} if not self.replies else self.replies.pop(0)), {"total_tokens": 3}, 1

        p = mock.patch.object(glm, "chat", side_effect=fake_glm)
        p.start()
        self.addCleanup(p.stop)
        for pp in (mock.patch.object(project, "extract", return_value=({}, None)), mock.patch.object(memory, "extract", return_value=([], None))):
            pp.start()
            self.addCleanup(pp.stop)

    def post(self, message="这里为什么是问题？", anchor=None, sid=None, client=None, **extra):
        body = {"session_id": sid or self.sid, "message": message, "drawing_task_id": self.tid, **extra}
        if anchor is not None:
            body["anchor"] = anchor
        return (client or self.c).post("/api/chat", json=body)

    sid = ""


PT_MARK = {"view_id": None, "x": 0, "y": 0, "kind": "point"}            # 假任务里 R4-01 的批注框 [-554, -302, 550, 498] 内
PT_BLANK = {"view_id": "view-0", "x": 900000, "y": 900000, "kind": "point"}


class TestLocateReal(_Base):
    def test_locate_on_real_task(self):
        o = drawing_tools.locate(self.tid, self.code, PT_MARK)
        self.assertEqual((o["kind"], o["object_id"]), ("批注", "R4-01"))
        self.assertEqual(o["view_title"], "一层平面图")
        b = drawing_tools.locate(self.tid, self.code, PT_BLANK)
        self.assertEqual((b["kind"], b["view_title"]), ("空白", "一层平面图"))
        with self.assertRaises(drawing_api.FigureRequestError) as cm:
            drawing_tools.locate(self.tid, self.code, {**PT_BLANK, "view_id": "view-nope"})
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(drawing_api.FigureRequestError) as cm:
            drawing_tools.locate(self.tid, "someone-else", PT_BLANK)
        self.assertEqual(cm.exception.status, 404)


class TestContextAndStore(_Base):
    def setUp(self):
        super().setUp()
        self.sid = store.new_session_id()

    def test_no_anchor_is_byte_identical(self):
        """没有 anchor 时调度 messages 与本分支之前逐字节相同：按改动前 _context 的写法在测试里独立拼一份对照。"""
        core.chat(self.sid, "先问一句", self.code, drawing_task_id=self.tid)
        s = store.get_session(self.sid)
        dline = drawing_tools.context_line(s, self.code)
        self.assertTrue(dline)
        recent = store.turns(s["id"], s["summarized_turns"])[-core.KEEP_TURNS:]
        old_ctx = "\n".join([dline, "最近的对话（从早到晚）：\n" + "\n".join(core._turn_line(i, t) for i, t in enumerate(recent, 1))])
        old = [{"role": "system", "content": core.SYSTEM + core.SYSTEM_DRAWING},
               {"role": "user", "content": f"【对话状态】\n{old_ctx}\n\n【用户本轮消息】\n再问一句"}]
        self.assertEqual(core._messages(s, "再问一句"), old)
        self.assertEqual(core._messages(s, "再问一句", anchor=None), old)
        # 整轮：实际发给调度模型的 messages 与上面相同，写库的 anchor_json 为空，返回体没有多出字段
        self.calls.clear()
        out = core.chat(self.sid, "再问一句", self.code, drawing_task_id=self.tid)
        self.assertEqual(self.calls[0], old)
        with store._lock, store._conn() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT anchor_json FROM turns WHERE session_id=?", (self.sid,))], [None, None])
        self.assertNotIn("anchor", out)

    def test_anchor_adds_only_one_line(self):
        core.chat(self.sid, "先问一句", self.code, drawing_task_id=self.tid)
        s = store.get_session(self.sid)
        base = core._messages(s, "为什么")
        for kind, obj, key in (("point", {"object_id": "R4-01", "kind": "批注", "label": "批注 R4-01", "rule_codes": ["R4-01"]}, "批注"),
                               ("stroke", {"object_id": "room-1", "kind": "房间", "label": "U01 卧室", "rule_codes": []}, "房间"),
                               ("point", {"object_id": "", "kind": "空白", "label": "", "rule_codes": []}, "空白")):
            a = {"kind": kind, "x": 1, "y": 2, "view_id": None, "view_title": "一层平面图", "object": obj}
            line = drawing_tools.anchor_line(a, apply_change.anchor_context_for_prompt(self.tid, self.code, a))
            got = core._messages(s, "为什么", anchor=a)
            self.assertEqual(got[0], base[0])
            dline = drawing_tools.context_line(s, self.code)
            self.assertEqual(got[1]["content"], base[1]["content"].replace(dline + "\n", dline + "\n" + line + "\n", 1), key)
            self.assertEqual(got[1]["content"].count(line), 1)

    def test_chat_with_anchor_stores_and_calls_model_with_line(self):
        anchor = {"view_id": None, "x": 0, "y": 0, "kind": "point", "view_title": "一层平面图",
                  "object": {"object_id": "R4-01", "kind": "批注", "label": "批注 R4-01", "rule_codes": ["R4-01"]}}
        out = core.chat(self.sid, "这里为什么是问题？", self.code, drawing_task_id=self.tid, anchor=anchor)
        self.assertIn(drawing_tools.anchor_line(anchor, apply_change.anchor_context_for_prompt(self.tid, self.code, anchor)), self.calls[0][1]["content"])
        with store._lock, store._conn() as c:
            row = c.execute("SELECT anchor_json, drawing_task_id FROM turns WHERE id=?", (out["turn_id"],)).fetchone()
        self.assertEqual(json.loads(row["anchor_json"]), anchor)
        self.assertEqual(row["drawing_task_id"], self.tid)       # 仍归图纸对话轮：不占规范检索序号

    def test_edit_guide_appended_when_anchored_and_cue_matched(self):
        anchor = {"view_id": None, "x": 0, "y": 0, "kind": "point", "view_title": "一层平面图",
                  "object": {"object_id": "room-1", "kind": "房间", "label": "U01 客厅", "rule_codes": []}}
        # 1) 不调用工具（CHAT）：带位置的评论走闲聊时回答是固定话 render.CHAT_ANCHOR，
        #    它本身已含"回到功能格局修改"引导，所以不再追加第二遍；answer 与 structured.text 一致并落库
        from agent import render
        out_chat = core.chat(self.sid, "把这个房间改成卧室", self.code, drawing_task_id=self.tid, anchor=anchor)
        self.assertEqual(out_chat["answer"], render.CHAT_ANCHOR)
        self.assertEqual(out_chat["structured"]["text"], render.CHAT_ANCHOR)
        self.assertEqual(out_chat["answer"].count(drawing_tools.EDIT_GUIDE_MARKER), 1)
        with store._lock, store._conn() as c:
            row = c.execute("SELECT answer, full_json FROM turns WHERE id=?", (out_chat["turn_id"],)).fetchone()
        self.assertEqual(row["answer"], out_chat["answer"])
        self.assertEqual(json.loads(row["full_json"])["answer"], out_chat["answer"])
        # 2) 调用 drawing_result（DRAWING）：工具正文末尾同样附上固定引导
        self.replies = [{"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                         "function": {"name": "drawing_result", "arguments": "{}"}}]}]
        out_draw = core.chat(self.sid, "这里不是卧室是卫生间", self.code, drawing_task_id=self.tid, anchor=anchor)
        self.assertEqual(out_draw["answer_mode"], "DRAWING")
        self.assertTrue(out_draw["answer"].endswith(drawing_tools.EDIT_GUIDE_REPLY))
        self.assertTrue(out_draw["structured"]["text"].endswith(drawing_tools.EDIT_GUIDE_REPLY))

    def test_edit_guide_not_duplicated_if_already_present(self):
        anchor = {"view_id": None, "x": 0, "y": 0, "kind": "point", "view_title": "一层平面图",
                  "object": {"object_id": "room-1", "kind": "房间", "label": "U01 客厅", "rule_codes": []}}
        self.replies = [{"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                         "function": {"name": "drawing_result", "arguments": "{}"}}]}]
        orig_render = drawing_tools.render_summary
        with mock.patch.object(drawing_tools, "render_summary", side_effect=lambda *a, **kw: orig_render(*a, **kw) + "\n\n请点回到功能格局修改。"):
            out = core.chat(self.sid, "把这个房间改成卧室", self.code, drawing_task_id=self.tid, anchor=anchor)
        self.assertEqual(out["answer"].count(drawing_tools.EDIT_GUIDE_MARKER), 1)
        self.assertNotIn(drawing_tools.EDIT_GUIDE_REPLY, out["answer"])

    def test_edit_guide_not_appended_without_cue_or_without_anchor(self):
        anchor = {"view_id": None, "x": 0, "y": 0, "kind": "point", "view_title": "一层平面图",
                  "object": {"object_id": "R4-01", "kind": "批注", "label": "批注 R4-01", "rule_codes": ["R4-01"]}}
        # 带位置但未命中线索词：不附引导（走闲聊时回答是固定话 render.CHAT_ANCHOR，引导是这句话自带的，不是追加的）
        from agent import render
        out_no_cue = core.chat(self.sid, "这里为什么是问题？", self.code, drawing_task_id=self.tid, anchor=anchor)
        self.assertEqual(out_no_cue["answer"], render.CHAT_ANCHOR)
        self.assertNotIn(drawing_tools.EDIT_GUIDE_REPLY, out_no_cue["answer"])
        # 没有位置（即使命中线索词）：回答正文与写库内容逐字节相同（与 render.render_chat 一致）
        out_no_anchor = core.chat(self.sid, "把这个房间改成卧室", self.code, drawing_task_id=self.tid, anchor=None)
        expected_body = render.render_chat("")
        self.assertEqual(out_no_anchor["answer"], expected_body)
        self.assertEqual(out_no_anchor["structured"], {"kind": "chat", "text": expected_body})
        with store._lock, store._conn() as c:
            row = c.execute("SELECT answer, anchor_json, full_json FROM turns WHERE id=?", (out_no_anchor["turn_id"],)).fetchone()
        self.assertEqual(row["answer"], expected_body)
        self.assertIsNone(row["anchor_json"])
        self.assertEqual(json.loads(row["full_json"])["answer"], expected_body)


class TestApi(_Base):
    def test_anchor_requires_drawing_window(self):
        r = self.c.post("/api/chat", json={"session_id": store.new_session_id(), "message": "你好", "anchor": PT_MARK})
        self.assertEqual((r.status_code, r.json()["code"]), (400, "anchor_not_allowed"))
        # 已有的、没有关联图纸的窗口：同样 400，且不扣额度
        sid = store.new_session_id()
        self.assertEqual(self.c.post("/api/chat", json={"session_id": sid, "message": "你好"}).status_code, 200)
        q0 = auth.quota(self.code)
        r = self.c.post("/api/chat", json={"session_id": sid, "message": "这里", "anchor": PT_MARK})
        self.assertEqual((r.status_code, r.json()["code"]), (400, "anchor_not_allowed"))
        self.assertEqual(auth.quota(self.code), q0)

    def test_new_thread_stores_object_and_comments_endpoint(self):
        sid = store.new_session_id()
        r = self.post(anchor=PT_MARK, sid=sid)
        self.assertEqual(r.status_code, 200, r.text)
        turn = r.json()["turn_id"]
        self.assertEqual(r.json()["anchor"]["object"]["object_id"], "R4-01")      # 位置（含后端找到的检查对象）随回答返回
        # 调度模型看到的上下文里有位置行，且对象是后端按位置找的（客户端不能自带）
        self.assertIn("本轮是用户在图上一层平面图的评论（位置：批注 R4-01", self.calls[0][1]["content"])
        th = self.c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual([t["thread_id"] for t in th], [turn])
        a = th[0]["anchor"]
        self.assertEqual((a["object"]["kind"], a["object"]["object_id"], a["view_title"]), ("批注", "R4-01", "一层平面图"))
        self.assertNotIn("thread_id", a)
        self.assertEqual(len(th[0]["turns"]), 1)
        t0 = th[0]["turns"][0]
        self.assertEqual((t0["turn_id"], t0["user_message"]), (turn, "这里为什么是问题？"))
        self.assertIn("result", t0)
        self.assertTrue(t0["answer"])
        # 在这条评论下回复：沿用评论的位置，不重新按客户端给的坐标找对象
        r2 = self.post("再解释一下", anchor={"x": 999999, "y": 999999, "thread_id": turn}, sid=sid)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertIn("位置：批注 R4-01", self.calls[1][1]["content"])
        th2 = self.c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual(len(th2), 1)
        self.assertEqual([t["user_message"] for t in th2[0]["turns"]], ["这里为什么是问题？", "再解释一下"])
        # 另起一条评论（画在空白处）
        r3 = self.post("这里是什么", anchor=PT_BLANK, sid=sid)
        self.assertEqual(r3.status_code, 200, r3.text)
        self.assertIn("本轮是用户在图上空白处的评论", self.calls[2][1]["content"])
        th3 = self.c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual(len(th3), 2)
        self.assertEqual(th3[1]["anchor"]["object"]["kind"], "空白")

    def test_stroke_comment(self):
        sid = store.new_session_id()
        stroke = [[-400, -200], [400, -200], [400, 400], [-400, 400], [-400, -200]]
        r = self.post(anchor={"view_id": "view-0", "x": -400, "y": -200, "kind": "stroke", "stroke": stroke}, sid=sid)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("的评论（画笔圈出的范围）（位置：批注 R4-01", self.calls[0][1]["content"])
        a = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["anchor"]
        self.assertEqual((a["kind"], a["stroke"]), ("stroke", stroke))

    def test_validation(self):
        sid = store.new_session_id()
        for bad, why in (({"view_id": "view-nope", "x": 0, "y": 0}, "视图不存在"),
                         ({"x": 0, "y": 0, "kind": "stroke"}, "画笔没有线条"),
                         ({"x": 0, "y": 0, "kind": "stroke", "stroke": [[0, 0]]}, "画笔只有一个点"),
                         ({"x": 0, "y": 0, "kind": "point", "stroke": [[0, 0], [1, 1]]}, "点不带线条"),
                         ({"x": 0, "y": 0, "thread_id": 999999}, "评论不存在")):
            r = self.post(anchor=bad, sid=sid)
            self.assertEqual(r.status_code, 400, (why, r.text))
        too_many = [[i, i] for i in range(501)]
        r = self.post(anchor={"x": 0, "y": 0, "kind": "stroke", "stroke": too_many}, sid=sid)
        self.assertIn(r.status_code, (400, 422))
        self.assertEqual(self.post(anchor={"x": 0, "y": 0, "kind": "stroke", "stroke": too_many[:500]}, sid=sid).status_code, 200)
        r = self.post(anchor={"x": "abc", "y": 0}, sid=sid)
        self.assertIn(r.status_code, (400, 422))

    def test_thread_must_belong_to_this_window(self):
        sid_a, sid_b = store.new_session_id(), store.new_session_id()
        turn_a = self.post(anchor=PT_MARK, sid=sid_a).json()["turn_id"]
        tid_b, _ = make_task(self.c)       # 同一图纸系列只一个窗口：另一个窗口要用另一份图纸
        self.assertEqual(self.post(anchor=PT_MARK, sid=sid_b, drawing_task_id=tid_b).status_code, 200)
        r = self.post(anchor={"x": 0, "y": 0, "thread_id": turn_a}, sid=sid_b, drawing_task_id=tid_b)
        self.assertEqual((r.status_code, r.json()["code"]), (400, "bad_thread"))
        # 回复的 thread_id 必须是评论的第一轮：用某条回复的 turn_id 当 thread_id 也不行
        reply = self.post("追问", anchor={"x": 0, "y": 0, "thread_id": turn_a}, sid=sid_a).json()["turn_id"]
        r = self.post(anchor={"x": 0, "y": 0, "thread_id": reply}, sid=sid_a)
        self.assertEqual((r.status_code, r.json()["code"]), (400, "bad_thread"))
        # 没有位置的普通轮次也不是评论
        plain = self.post("没有位置的一轮", sid=sid_a).json()["turn_id"]
        self.assertEqual(self.post(anchor={"x": 0, "y": 0, "thread_id": plain}, sid=sid_a).status_code, 400)

    def test_comments_only_mine_and_not_cancelled(self):
        sid = store.new_session_id()
        self.assertEqual(self.post(anchor=PT_MARK, sid=sid).status_code, 200)
        # 被停止的轮次只进 cancelled_turns，不出现在评论串里
        rid = "cancelled-req-0001"
        self.assertTrue(cancel.register(rid, self.code, sid, "被停止的评论"))
        cancel.cancel(rid, self.code)
        anchor = {"view_id": None, "x": 1, "y": 1, "kind": "point", "view_title": "", "object": {"object_id": "", "kind": "空白", "label": "", "rule_codes": []}}
        out = core.chat(sid, "被停止的评论", self.code, drawing_task_id=self.tid, request_id=rid, anchor=anchor)
        self.assertTrue(out["cancelled"])
        self.assertIsNone(out["turn_id"])
        th = self.c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual([[t["user_message"] for t in x["turns"]] for x in th], [["这里为什么是问题？"]])
        # 别人看不到：403；不存在 404
        other = TestClient(app)
        _login(other)
        self.assertEqual(other.get(f"/api/session/{sid}/comments").status_code, 403)
        self.assertEqual(self.c.get("/api/session/no-such-session/comments").status_code, 404)
        # 没有位置的普通轮次不进评论串
        self.assertEqual(self.post("没有位置的一轮", sid=sid).status_code, 200)
        th = self.c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual(sum(len(x["turns"]) for x in th), 1)

    def test_delete_window_removes_comments(self):
        sid = store.new_session_id()
        self.assertEqual(self.post(anchor=PT_MARK, sid=sid).status_code, 200)
        self.assertEqual(len(self.c.get(f"/api/session/{sid}/comments").json()["threads"]), 1)
        # 图纸窗口删除：按系列清除图纸，会话软删除，评论随之不可读
        self.assertEqual(self.c.delete(f"/api/session/{sid}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/session/{sid}/comments").status_code, 404)

    def test_drawing_window_lookup(self):
        sid = store.new_session_id()
        r = self.c.get(f"/api/drawing/window/{self.tid}")
        self.assertEqual(r.json()["session_id"], None)            # 假任务是直接上传的，还没有窗口
        self.assertEqual(self.post(anchor=PT_MARK, sid=sid).status_code, 200)
        self.assertEqual(self.c.get(f"/api/drawing/window/{self.tid}").json()["session_id"], sid)
        self.assertEqual(self.c.get("/api/drawing/window/not-a-task").status_code, 404)

    def test_stream_endpoint_also_accepts_anchor(self):
        sid = store.new_session_id()
        r = self.c.post("/api/chat/stream", json={"session_id": sid, "message": "流式评论", "drawing_task_id": self.tid, "anchor": PT_MARK})
        self.assertEqual(r.status_code, 200)
        self.assertIn("event: result", r.text)
        self.assertIn('"anchor"', r.text)
        self.assertEqual(len(self.c.get(f"/api/session/{sid}/comments").json()["threads"]), 1)
        bad = self.c.post("/api/chat/stream", json={"session_id": store.new_session_id(), "message": "x", "anchor": PT_MARK})
        self.assertEqual(bad.status_code, 400)

    def test_old_endpoints_unchanged_for_plain_chat(self):
        sid = store.new_session_id()
        out = self.post("没有位置", sid=sid).json()
        self.assertNotIn("anchor", out)
        turns = self.c.get(f"/api/session/{sid}/turns").json()["turns"]
        self.assertEqual(len(turns), 1)
        self.assertEqual(set(turns[0]), {"turn_id", "turn_index", "created_at", "user_message", "answer", "answer_mode", "result", "legacy", "feedback"})


class TestAdminLog(_Base):
    def test_admin_log_shows_comment_position_without_coordinates(self):
        sid = store.new_session_id()
        self.assertEqual(self.post(anchor=PT_MARK, sid=sid).status_code, 200)
        self.assertEqual(self.post("没有位置", sid=sid).status_code, 200)
        items = admin_stats.logs({"module": "drawing"})["items"]
        turns = [i for i in items if i.get("record") == "turn"]
        with_c = [i for i in turns if i.get("comment")]
        self.assertEqual(len(with_c), 1)
        self.assertTrue(with_c[0]["comment"].startswith("图上评论：一层平面图 · 批注 R4-01（"), with_c[0]["comment"])
        self.assertEqual(sum(1 for i in turns if "comment" not in i), len(turns) - 1)
        detail = admin_stats.log_detail(with_c[0]["turn_id"])
        self.assertEqual(detail["comment"], with_c[0]["comment"])
        self.assertNotRegex(detail["comment"], r"\d{3,}")          # 只写图名与可读位置，不显示坐标


if __name__ == "__main__":
    unittest.main()
