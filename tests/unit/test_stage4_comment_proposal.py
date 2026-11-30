# -*- coding: utf-8 -*-
"""阶段 4 任务 ③单元测试：
1. 评论里提议记为核对口径：纯函数（线索词 × 类别词 × 常用说法对照表 × 房间条件）、疏散四类/确定/改边界/无位置不提议；
2. 没有提议时调度输入、/api/chat 返回体、写库内容逐字节相同（硬性规则第 2 条）；
3. 有提议时：返回体带 rule_proposal、不拼入回答正文、不附"回到功能格局修改"引导、不自动保存口径、评论串恢复带回；
4. 口径结果字段补齐（excluded_items、undo_text、in_project）只在有口径时出现，无口径时返回体逐字节不变。
"""
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_stage4_proposal_"))
os.environ.setdefault("AGENT_DB", str(_TMP / "test.db"))
os.environ.setdefault("DRAWING_UPLOAD_DIR", str(_TMP / "uploads"))
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, core, drawing_api, drawing_tools, glm, memory, project, render, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402

core.PREFETCH = False


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


def _login(c):
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


def _wait(c, tid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/drawing/check/{tid}").json()
        if d["status"] not in ("queued", "running"):
            return d
        time.sleep(0.05)
    raise AssertionError("任务超时")


def _dwg(tag=b"p4"):
    return b"AC1018" + tag[:2].ljust(2, b"0") + b"\0" * 100


def _room(rid, oid, x0, y0, w, h, *, name=None, name_status="推测", category=None, confidence="中",
          doors=None, windows=0, blocks=None, kind="房间", unit=None, boundary_edit=None):
    out = {
        "id": rid,
        "object_id": oid,
        "name": name,
        "names": [name] if name else [],
        "name_status": name_status,
        "basis": "相邻房间推测" if name_status == "推测" else "",
        "category": category,
        "categories": [category] if category else [],
        "confidence": confidence,
        "confidence_basis": "名称确定" if name_status == "确定" else "规则推测",
        "area_m2": round(w * h / 1e6, 2),
        "outline": _sq(x0, y0, w, h),
        "doors": doors or [],
        "windows": windows,
        "blocks": blocks or [],
        "shapes": [],
        "labels": [],
        "kind": kind,
        "unit": unit,
    }
    if boundary_edit:
        out["boundary_edit"] = boundary_edit
    return out


def _analysis_sample():
    """含：未识别小房间（room-unk）、推测卧室（room-guess）、AI推测房间（room-ai）、确定名称客厅（room-det）、楼梯间（room-evac）。"""
    r_elev = _room("V01-R001", "room-elev", 10000, 0, 2000, 2000, name="电梯井", name_status="确定", category="电梯井", confidence="高", kind="电梯井")
    r_unk = _room("V01-R002", "room-unk", 8000, 0, 2000, 1750, name=None, name_status="未识别", category=None, confidence="低")
    r_guess = _room("V01-R003", "room-guess", 12000, 0, 2000, 1900, name="卧室", name_status="推测", category="卧室", confidence="中")
    r_ai = _room("V01-R004", "room-ai", 14000, 0, 2000, 2000, name=None, name_status="AI 推测", category="储物间", confidence="中")
    r_det = _room("V01-R005", "room-det", 0, 0, 4500, 4000, name="客厅", name_status="确定", category="起居室/客厅", confidence="高", unit="U01")
    r_stair = _room("V01-R006", "room-evac", 16000, 0, 3000, 4000, name="楼梯间", name_status="确定", category="楼梯间", confidence="高", kind="楼梯间")
    return {
        "whole": {"status": "正常", "issues": []},
        "levels": {"top_floor": {"plan": 10, "table": None, "text": [10]}, "floors": {"1": {"elev": 0.0}},
                   "height_text": [{"value_m": 30.0}], "outdoor": {"outdoor_elev": -0.3}},
        "doors": {"doors": [], "stats": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "layout": {
            "sheets": [{"idx": 0, "number": "JS-01", "name": "标准层", "sheet_no": "JS-01", "title": "标准层", "box": [-1000, -1000, 20000, 5000],
                        "views": [{"title": "标准层平面", "floors": [3], "box": [-1000, -1000, 20000, 5000]}]}],
            "views_without_sheet": [],
        },
        "plan": {
            "status": "完成",
            "views": [{
                "index": 0, "title": "标准层平面", "floors": [3], "status": "可处理",
                "rooms": [r_elev, r_unk, r_guess, r_ai, r_det, r_stair],
                "doors": [], "units": [], "wall_segs": [], "cols": [], "window_quads": [],
            }],
        },
        "egress": {"status": "完成", "views": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
    }


def _fake_child(premise):
    def _run(dwg_path, prem, work, timeout, plan_ai=False):
        a = _analysis_sample()
        text = json.dumps(a, ensure_ascii=False, default=str)
        (Path(work) / "analysis.json").write_text(text, encoding="utf-8")
        res, _ = worker_judge(text, prem)
        return {"ok": True, "result": res, "whole_status": "正常", "seconds": 0.1}
    return _run


class TestProposalPureFunctions(unittest.TestCase):
    ROOM_ANCHOR = {"kind": "point", "x": 9000, "y": 800, "object": {"object_id": "room-unk", "kind": "房间", "label": "未识别房间", "rule_codes": []}}

    def test_cue_words_and_12_categories(self):
        # 12 类允许的类别均应提议
        for cat in check_rules.ALLOWED_CATEGORIES:
            for cue in ("都是", "这种", "这类", "这样的", "同类", "一律", "全部", "以后"):
                msg = f"{cue}小房间都是{cat}" if cue != "都是" else f"无名小房间{cue}{cat}"
                got = drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, msg)
                self.assertIsNotNone(got, (cat, cue, msg))
                self.assertEqual(got["category"], cat)
                self.assertEqual(got["object_id"], "room-unk")

    def test_category_aliases_mapping(self):
        cases = [
            ("这种小房间都是管井", "设备/管井"),
            ("这类无名小间一律按水井", "设备/管井"),
            ("以后这种都按风井", "设备/管井"),
            ("同类的外挑板全部按设备平台", "设备/管井"),
            ("这种小间都是储藏", "储物间"),
            ("这类空间一律是储藏间", "储物间"),
            ("这样的房间都是衣柜间", "衣帽间"),
            ("这种房间以后都算客厅", "起居室/客厅"),
            ("这类都是洗手间", "卫生间"),
            ("这种都是露台", "庭院/室外"),
            ("这里不是卧室，这种都是储物间", "储物间"),
            ("把这种卧室都改成储物间", "储物间"),
            ("和电梯井相邻的这种小房间都是管井", "设备/管井"),
        ]
        for msg, expected in cases:
            got = drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, msg)
            self.assertIsNotNone(got, msg)
            self.assertEqual(got["category"], expected, msg)

    def test_non_proposals_rejected(self):
        # 疏散四类（及其说法）不提议
        for evac in ("楼梯间", "电梯井", "电梯前室", "公共走道", "合用前室"):
            self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, f"这种小房间都是{evac}"), evac)
        # 拿不准的说法不收
        for unclear in ("这种小房间都是书房", "这种都是通道", "这种都是空调板", "其他房间都是这样"):
            self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, unclear), unclear)
        # 否定或两类歧义不提议
        self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, "这种不是管井"))
        self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, "这种小房间是储物间还是管井？"))
        # 缺推广线索词不提议
        self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, "这间是管井"))
        self.assertIsNone(drawing_tools.parse_rule_proposal(self.ROOM_ANCHOR, "把这里改成卧室"))
        # 位置不是房间 / 没有位置不提议
        self.assertIsNone(drawing_tools.parse_rule_proposal(None, "这种小房间都是管井"))
        for kind in ("批注", "门", "空白"):
            anc = {"kind": kind, "object": {"object_id": "x-1", "kind": kind, "label": "x", "rule_codes": []}}
            self.assertIsNone(drawing_tools.parse_rule_proposal(anc, "这种小房间都是管井"), kind)


class TestProposalAndFieldsApi(unittest.TestCase):
    def setUp(self):
        p_db = mock.patch.object(store, "DB_PATH", _TMP / "proposal_api.db")
        p_up = mock.patch.object(drawing_api, "upload_dir", return_value=_TMP / "uploads_api")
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

        def fake_glm(messages, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            self.calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
            return {"content": "好的。"}, {"total_tokens": 3}, 1

        for p in (
            mock.patch.object(glm, "chat", side_effect=fake_glm),
            mock.patch.object(project, "extract", return_value=({}, None)),
            mock.patch.object(memory, "extract", return_value=([], None)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _upload(self, project_id=None, name="demo.dwg", tag=b"t1"):
        data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
        if project_id:
            data["project_id"] = project_id
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child(None)):
            r = self.c.post("/api/drawing/check", data=data, files={"file": (name, _dwg(tag))})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_proposal_lifecycle_and_byte_identical_when_none(self):
        proj = self.c.post("/api/projects", json={"name": "提议测试"}).json()
        d = self._upload(project_id=proj["id"], tag=b"p1")
        tid = d["task_id"]
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid}/confirm/skip").status_code, 200)
        # 放进项目上传时已建好图纸窗口（同一图纸系列只一个窗口，评论一律用它的会话）
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]
        self.assertTrue(sid)

        # 1) V0.11 起：评论里不再生成待确认的 rule_proposal 卡片；调度模型未调工具时不返回 rule_proposal、不自动保存口径
        r1 = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid,
            "message": "这种小房间都是管井",
            "anchor": {"view_id": "view-0", "x": 9000, "y": 800, "kind": "point"},
        })
        self.assertEqual(r1.status_code, 200, r1.text)
        res1 = r1.json()
        self.assertNotIn("rule_proposal", res1)
        self.assertEqual(self.c.get(f"/api/projects/{proj['id']}/check-rules").json()["total"], 0)

        # 2) 评论串读回也不带 rule_proposal
        cm = self.c.get(f"/api/session/{sid}/comments")
        self.assertEqual(cm.status_code, 200)
        t0 = cm.json()["threads"][0]["turns"][0]
        self.assertNotIn("rule_proposal", t0["result"])

        # 3) 确定名称房间（room-det 0..4500, 0..4000）：不提议
        r_det = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid,
            "message": "这种房间都是卧室",
            "anchor": {"view_id": "view-0", "x": 2000, "y": 2000, "kind": "point"},
        })
        self.assertEqual(r_det.status_code, 200)
        self.assertNotIn("rule_proposal", r_det.json())

        # 4) 改过边界的房间（在 analysis 上标记 boundary_edit）：不提议
        a_path = drawing_api._task_dir(tid) / "analysis.json"
        a_cur = json.loads(a_path.read_text(encoding="utf-8"))
        a_cur["plan"]["views"][0]["rooms"][1]["boundary_edit"] = {"kind": "adjust", "orig_area_m2": 3.5, "area_m2": 3.5}
        a_path.write_text(json.dumps(a_cur, ensure_ascii=False), encoding="utf-8")
        r_be = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid,
            "message": "这种小房间都是管井",
            "anchor": {"view_id": "view-0", "x": 9000, "y": 800, "kind": "point"},
        })
        self.assertEqual(r_be.status_code, 200)
        self.assertNotIn("rule_proposal", r_be.json())

        # 5) 硬性规则第 2 条：没有提议时（无位置 / 不在房间上 / 无线索词 / 房间不满足），调度输入、返回体与写库逐字节相同
        # 比较：有提议逻辑开关下与完全关闭 detect_rule_proposal 时，上述四类情况完全一致
        # 同一图纸系列只一个窗口：对照的两次各用一份图纸与一个窗口，比较前把第二份的任务号换成第一份的
        tid_a = self._upload(project_id=None, name="demo.dwg", tag=b"p2")["task_id"]
        tid_b = self._upload(project_id=None, name="demo.dwg", tag=b"p3")["task_id"]
        self.c.post(f"/api/drawing/check/{tid_a}/confirm/skip")
        self.c.post(f"/api/drawing/check/{tid_b}/confirm/skip")
        s_a = store.new_session_id()
        s_b = store.new_session_id()
        for label, anc, msg in (
            ("无位置", None, "这种小房间都是管井"),
            ("空白处", {"view_id": "view-0", "x": 90000, "y": 90000, "kind": "point"}, "这种小房间都是管井"),
            ("无线索词", {"view_id": "view-0", "x": 13000, "y": 900, "kind": "point"}, "这间面积怎么算"),
            ("确定房间", {"view_id": "view-0", "x": 2000, "y": 2000, "kind": "point"}, "这种房间都是卧室"),
        ):
            self.calls.clear()
            out_a = self.c.post("/api/chat", json={"session_id": s_a, "drawing_task_id": tid_a, "message": msg, **({"anchor": anc} if anc else {})}).json()
            glm_a = list(self.calls)
            self.calls.clear()
            with mock.patch.object(drawing_tools, "detect_rule_proposal", return_value=None):
                out_b = self.c.post("/api/chat", json={"session_id": s_b, "drawing_task_id": tid_b, "message": msg, **({"anchor": anc} if anc else {})}).json()
            glm_b = json.loads(json.dumps(self.calls, ensure_ascii=False).replace(tid_b, tid_a))
            out_b = json.loads(json.dumps(out_b, ensure_ascii=False).replace(tid_b, tid_a))
            self.assertEqual(glm_a, glm_b, label)
            self.assertNotIn("rule_proposal", out_a, label)
            # 去掉自增 id/时间戳/session_id 后其余全部逐字节相等
            for k in ("session_id", "turn_id", "timings"):
                out_a.pop(k, None)
                out_b.pop(k, None)
            self.assertEqual(json.dumps(out_a, sort_keys=True, ensure_ascii=False),
                             json.dumps(out_b, sort_keys=True, ensure_ascii=False), label)
            with store._lock, store._conn() as c:
                ra = dict(c.execute("SELECT user_message, answer, answer_mode, anchor_json FROM turns WHERE session_id=? ORDER BY idx DESC LIMIT 1", (s_a,)).fetchone())
                rb = dict(c.execute("SELECT user_message, answer, answer_mode, anchor_json FROM turns WHERE session_id=? ORDER BY idx DESC LIMIT 1", (s_b,)).fetchone())
            self.assertEqual(ra, rb, label)

    def test_step2_fields_only_when_rules_exist(self):
        proj = self.c.post("/api/projects", json={"name": "字段补齐"}).json()
        d_proj = self._upload(project_id=proj["id"], name="inproj.dwg", tag=b"f1")
        d_solo = self._upload(project_id=None, name="solo.dwg", tag=b"f2")
        tp, ts = d_proj["task_id"], d_solo["task_id"]
        self.c.post(f"/api/drawing/check/{tp}/confirm/skip")
        self.c.post(f"/api/drawing/check/{ts}/confirm/skip")

        # 1) 没有口径时：in_project 不出现，result.check_rules 不出现
        gp0 = self.c.get(f"/api/drawing/check/{tp}").json()
        gs0 = self.c.get(f"/api/drawing/check/{ts}").json()
        self.assertNotIn("in_project", gp0)
        self.assertNotIn("in_project", gs0)
        self.assertNotIn("check_rules", gp0["result"])
        self.assertNotIn("check_rules", gs0["result"])

        # 2) 项目里建一条口径，并排除一处 → in_project: true, undo_text, excluded_items 齐全
        cr = self.c.post(f"/api/drawing/check/{tp}/check-rules", json={
            "object_id": "room-unk", "category": "设备/管井", "scope": "project",
        }).json()
        rid = cr["rule"]["rule_id"]
        self.assertTrue(cr["in_project"])
        rm = cr["result"]["check_rules"]["rules"][0]
        self.assertEqual(rm["undo_text"], cr["rule"]["stats"]["undo_text"])
        self.assertEqual(cr["result"]["check_rules"]["excluded_items"], [])

        ex = self.c.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": tp, "object_id": "room-unk"}).json()
        ex_items = ex["task"]["result"]["check_rules"]["excluded_items"]
        self.assertEqual(len(ex_items), 1)
        self.assertEqual(ex_items[0]["rule_id"], rid)
        self.assertEqual(ex_items[0]["room_object_id"], "room-unk")
        self.assertTrue(ex_items[0]["view_id"])
        self.assertTrue(ex_items[0]["place"])

        # 3) 独立窗口建一条口径 → in_project: false
        cs = self.c.post(f"/api/drawing/check/{ts}/check-rules", json={
            "object_id": "room-unk", "category": "设备/管井", "scope": "series",
        }).json()
        self.assertIs(cs["in_project"], False)
        self.assertEqual(cs["result"]["check_rules"]["rules"][0]["undo_text"], cs["rule"]["stats"]["undo_text"])


if __name__ == "__main__":
    unittest.main()
