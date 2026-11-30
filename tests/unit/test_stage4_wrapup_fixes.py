# -*- coding: utf-8 -*-
"""阶段 4 收尾小修正单元测试：
1. 图纸窗口里带位置的评论走闲聊时，回答是代码给出的固定话；没有位置时（含图纸窗口里不带位置的提问）仍是原模板；
2. 同一图纸系列只一个窗口：已有窗口时其他会话关联同一系列返回 409 drawing_window_exists，不新建会话、不动口径的项目归属；
3. store.init() 的旧图纸窗口补齐每个库文件只跑一次；
4. 口径预览返回 in_project（第一条口径之前就有）；
5. memory.MemoryStoreError 不再与内置 MemoryError 同名。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_stage4_wrapup_"))
os.environ.setdefault("AGENT_DB", str(_TMP / "test.db"))
os.environ.setdefault("DRAWING_UPLOAD_DIR", str(_TMP / "uploads"))
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, core, drawing_api, drawing_tools, glm, memory, project, render, store  # noqa: E402
from agent.app import app  # noqa: E402
from tests.unit.test_stage4_comment_proposal import _dwg, _fake_child, _login, _wait  # noqa: E402

core.PREFETCH = False

ANCHOR_UNK = {"view_id": "view-0", "x": 9000, "y": 800, "kind": "point"}        # 未识别小房间 room-unk
ANCHOR_BLANK = {"view_id": "view-0", "x": 90000, "y": 90000, "kind": "point"}   # 空白处


class _Base(unittest.TestCase):
    db_name = "wrapup.db"

    def setUp(self):
        p_db = mock.patch.object(store, "DB_PATH", _TMP / self.db_name)
        p_up = mock.patch.object(drawing_api, "upload_dir", return_value=_TMP / f"uploads_{self.db_name}")
        p_db.start()
        p_up.start()
        self.addCleanup(p_db.stop)
        self.addCleanup(p_up.stop)
        store.init()
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)
        self.calls = []
        self.extract_ret = ({}, None)

        def fake_glm(messages, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            self.calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
            return {"content": "好的。"}, {"total_tokens": 3}, 1

        for p in (
            mock.patch.object(glm, "chat", side_effect=fake_glm),
            mock.patch.object(project, "extract", side_effect=lambda *a, **kw: self.extract_ret),
            mock.patch.object(memory, "extract", return_value=([], None)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _upload(self, project_id=None, session_id=None, name="demo.dwg", tag=b"t1"):
        data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
        if project_id:
            data["project_id"] = project_id
        if session_id:
            data["session_id"] = session_id
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child(None)):
            r = self.c.post("/api/drawing/check", data=data, files={"file": (name, _dwg(tag))})
            self.assertEqual(r.status_code, 200, r.text)
            d = _wait(self.c, r.json()["task_id"])
        d["session_id"] = r.json().get("session_id")
        self.assertEqual(self.c.post(f"/api/drawing/check/{d['task_id']}/confirm/skip").status_code, 200)
        return d

    def _chat(self, sid, tid, msg, anchor=None, **extra):
        body = {"session_id": sid, "message": msg, **extra}
        if tid:
            body["drawing_task_id"] = tid
        if anchor:
            body["anchor"] = anchor
        return self.c.post("/api/chat", json=body)

    def _session_count(self):
        with store._lock, store._conn() as c:
            return c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]


class TestAnchoredChatReply(_Base):
    db_name = "wrapup_chat.db"

    def test_constants_are_the_agreed_sentences(self):
        self.assertEqual(render.CHAT_ANCHOR_PROPOSAL, "已收到你在图上的说明。要让同类房间都按这个类别判定，请点下方卡片记为核对口径。")
        self.assertEqual(render.CHAT_ANCHOR, "已收到你在图上的说明。评论不会改变检查结论；要按你的判断重新检查，请点\"回到功能格局修改\"。")
        self.assertIn(drawing_tools.EDIT_GUIDE_MARKER, render.CHAT_ANCHOR)

    def test_anchor_with_proposal_uses_proposal_sentence(self):
        # V0.11：评论不再产生待确认的口径提议卡片，调度模型未调用工具时照常返回无提议卡片的回复
        tid = self._upload(tag=b"c1")["task_id"]
        res = self._chat(store.new_session_id(), tid, "这种小房间都是管井", ANCHOR_UNK).json()
        self.assertNotIn("rule_proposal", res)
        self.assertEqual(res["answer"], render.CHAT_ANCHOR)
        self.assertEqual(res["structured"], {"kind": "chat", "text": render.CHAT_ANCHOR})

    def test_anchor_without_proposal_uses_guide_sentence_once(self):
        tid = self._upload(tag=b"c2")["task_id"]
        sid = store.new_session_id()
        # 空白处 + 命中修改线索词：固定话已含引导，不再重复追加
        res = self._chat(sid, tid, "这里应该是卧室，改成卧室", ANCHOR_BLANK).json()
        self.assertNotIn("rule_proposal", res)
        self.assertEqual(res["answer"], render.CHAT_ANCHOR)
        self.assertEqual(res["structured"], {"kind": "chat", "text": render.CHAT_ANCHOR})
        self.assertEqual(res["answer"].count(drawing_tools.EDIT_GUIDE_MARKER), 1)
        self.assertNotIn(drawing_tools.EDIT_GUIDE_REPLY, res["answer"])
        # 没有线索词的评论同样是这句固定话
        res2 = self._chat(sid, tid, "这间面积怎么算", ANCHOR_BLANK).json()
        self.assertEqual(res2["answer"], render.CHAT_ANCHOR)
        # 写库的回答与返回一致
        with store._lock, store._conn() as c:
            rows = [r[0] for r in c.execute("SELECT answer FROM turns WHERE session_id=? ORDER BY id", (sid,))]
        self.assertEqual(rows, [render.CHAT_ANCHOR, render.CHAT_ANCHOR])

    def test_no_anchor_is_byte_identical_and_never_touches_new_code(self):
        tid = self._upload(tag=b"c3")["task_id"]
        sid_win = store.new_session_id()
        with mock.patch.object(render, "render_chat_anchor", side_effect=AssertionError("没有位置时不应走固定话")):
            # 图纸窗口里不带位置的提问：仍是规范检索的原模板
            r_draw = self._chat(sid_win, tid, "你好").json()
            self.assertEqual(r_draw["answer"], render.chat_intro())
            self.assertEqual(r_draw["structured"], {"kind": "chat", "text": render.chat_intro()})
            # 规范检索窗口
            r_qa = self._chat(store.new_session_id(), None, "你好").json()
            self.assertEqual(r_qa["answer"], render.chat_intro())
        # 修改线索词 + 无位置：不附引导（与改前相同）
        r_edit = self._chat(sid_win, None, "把类别改成卧室").json()
        self.assertNotIn(drawing_tools.EDIT_GUIDE_MARKER, r_edit["answer"])

    def test_project_note_template_unchanged_under_anchor(self):
        tid = self._upload(tag=b"c4")["task_id"]
        self.extract_ret = ({"建筑类型": "住宅", "层数": 18}, {"ms": 1, "tokens": 1, "error": ""})
        res = self._chat(store.new_session_id(), tid, "这是18层住宅", ANCHOR_BLANK).json()
        self.assertTrue(res["answer"].endswith(render.CHAT_PROJECT), res["answer"])
        self.assertNotIn(render.CHAT_ANCHOR, res["answer"])


class TestOneWindowPerSeries(_Base):
    db_name = "wrapup_window.db"

    def test_new_session_cannot_link_existing_series_window(self):
        proj = self.c.post("/api/projects", json={"name": "窗口测试"}).json()
        d = self._upload(project_id=proj["id"], tag=b"w1")
        tid, win = d["task_id"], d["session_id"]
        self.assertTrue(win)

        before = self._session_count()
        other = store.new_session_id()
        r = self._chat(other, tid, "这种小房间都是管井", ANCHOR_UNK)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json(), {"code": "drawing_window_exists", "detail": "这份图纸已有对话窗口", "session_id": win})
        self.assertIsNone(store.get_session(other, create=False))
        self.assertEqual(self._session_count(), before)
        # 流式接口同样 409（在开始推送之前拒绝）、不新建会话
        r_s = self.c.post("/api/chat/stream", json={"session_id": other, "message": "看看", "drawing_task_id": tid})
        self.assertEqual((r_s.status_code, r_s.json()["session_id"]), (409, win))
        self.assertIsNone(store.get_session(other, create=False))

        # 口径的项目归属不变：仍取项目里的窗口，"本项目"范围可保存
        cr = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={"object_id": "room-unk", "category": "设备/管井", "scope": "project"})
        self.assertEqual(cr.status_code, 200, cr.text)
        self.assertTrue(cr.json()["in_project"])

        # 同一窗口会话照常
        ok = self._chat(win, tid, "这间面积怎么算", ANCHOR_UNK)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["session_id"], win)
        self.assertEqual(self._session_count(), before)

    def test_patch_and_open_entries_reject_other_session(self):
        d = self._upload(tag=b"w2")
        tid = d["task_id"]
        win = self.c.post("/api/drawing/open", json={"drawing_task_id": tid}).json()["session_id"]
        # 另一个已有会话：PATCH 关联、open 带 session_id 都 409，且不改它
        other = self._chat(store.new_session_id(), None, "你好").json()["session_id"]
        r_p = self.c.patch(f"/api/session/{other}/drawing", json={"drawing_task_id": tid})
        self.assertEqual((r_p.status_code, r_p.json()["code"], r_p.json()["session_id"]), (409, "drawing_window_exists", win))
        r_o = self.c.post("/api/drawing/open", json={"drawing_task_id": tid, "session_id": other})
        self.assertEqual((r_o.status_code, r_o.json()["code"], r_o.json()["session_id"]), (409, "drawing_window_exists", win))
        s = store.get_session(other, create=False)
        self.assertEqual((s["kind"], s["state"].get("drawing_task_id")), ("qa", None))
        # 同一窗口再关联、不带 session_id 的 open 复用窗口：照旧
        self.assertEqual(self.c.patch(f"/api/session/{win}/drawing", json={"drawing_task_id": tid}).status_code, 200)
        self.assertEqual(self.c.post("/api/drawing/open", json={"drawing_task_id": tid}).json()["session_id"], win)
        self.assertEqual(self.c.post("/api/drawing/open", json={"drawing_task_id": tid, "session_id": win}).status_code, 200)

    def test_no_window_first_comment_creates_one(self):
        d = self._upload(tag=b"w3")             # 不带项目与会话：没有窗口
        tid = d["task_id"]
        self.assertIsNone(self.c.get(f"/api/drawing/window/{tid}").json()["session_id"])
        first = store.new_session_id()
        r = self._chat(first, tid, "这间面积怎么算", ANCHOR_UNK)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get(f"/api/drawing/window/{tid}").json()["session_id"], first)
        # 之后换一个会话号：409 并指向第一次建出的窗口
        r2 = self._chat(store.new_session_id(), tid, "再问一次", ANCHOR_UNK)
        self.assertEqual((r2.status_code, r2.json()["session_id"]), (409, first))

    def test_same_series_new_revision_and_deleted_window(self):
        d = self._upload(tag=b"w4")
        tid = d["task_id"]
        win = self.c.post("/api/drawing/open", json={"drawing_task_id": tid}).json()["session_id"]
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child(None)):
            rr = self.c.post(f"/api/drawing/check/{tid}/revise", files={"file": ("demo_改.dwg", _dwg(b"w5"))})
            self.assertEqual(rr.status_code, 200, rr.text)
            tid2 = rr.json()["task_id"]
            _wait(self.c, tid2)
        # 第 2 版任务属于同一系列：窗口会话照常，别的会话 409
        self.assertEqual(self._chat(win, tid2, "这版怎么样").status_code, 200)
        self.assertEqual(self._chat(store.new_session_id(), tid2, "这版怎么样").status_code, 409)
        # 窗口删除后，同系列可以再建
        self.assertEqual(self.c.delete(f"/api/session/{win}").status_code, 200)
        self.assertEqual(self._chat(store.new_session_id(), tid2, "重新开始").status_code, 200)


class TestStoreInitBackfillOnce(unittest.TestCase):
    def test_backfill_runs_once_per_db_file(self):
        calls = []
        real = store._backfill_drawing_windows

        def counting(c):
            calls.append(str(store.DB_PATH))
            return real(c)

        with mock.patch.object(store, "_backfill_drawing_windows", side_effect=counting):
            db1, db2 = _TMP / "once_1.db", _TMP / "once_2.db"
            with mock.patch.object(store, "DB_PATH", db1):
                store.init()
                self.assertEqual(calls, [str(db1)])
                store.init()
                store.init()
                self.assertEqual(calls, [str(db1)])          # 第二次、第三次不再补齐
            with mock.patch.object(store, "DB_PATH", db2):
                store.init()
                self.assertEqual(calls, [str(db1), str(db2)])  # 换库路径仍会执行一次
                store.init()
                self.assertEqual(len(calls), 2)


class TestPreviewInProject(_Base):
    db_name = "wrapup_preview.db"

    def test_preview_returns_in_project_before_first_rule(self):
        proj = self.c.post("/api/projects", json={"name": "预览测试"}).json()
        d_in = self._upload(project_id=proj["id"], name="inproj.dwg", tag=b"v1")
        d_solo = self._upload(name="solo.dwg", tag=b"v2")
        body = {"object_id": "room-unk", "category": "设备/管井"}
        # 任务详情在没有口径时没有 in_project（返回体不变）
        self.assertNotIn("in_project", self.c.get(f"/api/drawing/check/{d_in['task_id']}").json())
        p_in = self.c.post(f"/api/drawing/check/{d_in['task_id']}/check-rules/preview", json=body)
        self.assertEqual(p_in.status_code, 200, p_in.text)
        self.assertIs(p_in.json()["in_project"], True)
        self.assertEqual(p_in.json()["scope"], "project")
        p_solo = self.c.post(f"/api/drawing/check/{d_solo['task_id']}/check-rules/preview", json=body)
        self.assertEqual(p_solo.status_code, 200, p_solo.text)
        self.assertIs(p_solo.json()["in_project"], False)
        self.assertEqual(p_solo.json()["scope"], "series")
        # 不在项目里时指定"本项目"仍被拒绝（范围校验不变）
        self.assertEqual(self.c.post(f"/api/drawing/check/{d_solo['task_id']}/check-rules/preview", json={**body, "scope": "project"}).status_code, 422)
        self.assertNotIn("in_project", self.c.get(f"/api/drawing/check/{d_in['task_id']}").json())


class TestMemoryErrorRenamed(unittest.TestCase):
    def test_no_builtin_name_clash(self):
        self.assertFalse(hasattr(memory, "MemoryError"))
        self.assertTrue(issubclass(memory.MemoryStoreError, Exception))
        self.assertIsNot(memory.MemoryStoreError, MemoryError)


if __name__ == "__main__":
    unittest.main()
