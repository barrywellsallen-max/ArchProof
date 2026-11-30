# -*- coding: utf-8 -*-
"""V0.11 助手按评论自主修改审查结果单元测试：
1. 工具暴露（只在带图上位置时暴露）与无位置/非修改轮次逐字节不变；
2. 4 种动作（waive / resolve / room_category / door_sides）× 单处/同类、多动作单事务只生 1 个版本；
3. 参数严格校验与拒绝（限值/条文/问题结论/无效编号/越权范围）+ 重试一次；
4. 涉及疏散对象的修改与撤销触发重建/退回；
5. 一键撤销恢复原结论、权限校验（作者与项目所有者 200，他人 403 owner_only，重复 409 already_undone）；
6. 共享项目 actor 归因、其他成员视角"已按 X 的要求处理"改写与 project_events 记录；
7. 超出 TURN_BUDGET_S 时先返回 processing 并在后台完成回写，整轮耗时不超 TURN_BUDGET_S + 2 秒。
"""
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_apply_change_"))
os.environ.setdefault("AGENT_DB", str(_TMP / "test.db"))
os.environ.setdefault("DRAWING_UPLOAD_DIR", str(_TMP / "uploads"))
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, core, drawing_api, drawing_tools, glm, memory, project, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


def _sample_analysis():
    rooms = [
        {"id": "V01-R001", "object_id": "room-liv", "kind": "房间", "name": "客厅", "names": ["客厅"],
         "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高", "name_status": "确定",
         "area_m2": 18.0, "unit": "U01", "outline": _sq(0, 0, 4500, 4000), "doors": ["D01"]},
        {"id": "V01-R002", "object_id": "room-bed-s", "kind": "房间", "name": "次卧", "names": ["次卧"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.0, "unit": "U01", "outline": _sq(4500, 0, 2000, 2000), "doors": ["D01", "D02"]},
        {"id": "V01-R003", "object_id": "room-kit", "kind": "房间", "name": "厨房", "names": ["厨房"],
         "category": "厨房", "categories": ["厨房"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.5, "unit": "U01", "outline": _sq(6500, 0, 2200, 2500), "doors": []},
        {"id": "V01-R004", "object_id": "room-bath", "kind": "房间", "name": "卫生间", "names": ["卫生间"],
         "category": "卫生间", "categories": ["卫生间"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.0, "unit": "U01", "outline": _sq(8700, 0, 2000, 2000), "doors": []},
        {"id": "V01-R005", "object_id": "room-unk", "kind": "房间", "name": None, "names": [],
         "category": None, "categories": [], "confidence": "低", "name_status": "未识别",
         "area_m2": 2.2, "unit": "U01", "outline": _sq(6500, 3000, 1100, 2000), "doors": []},
        {"id": "V01-R006", "object_id": "room-stair", "kind": "房间", "name": None, "names": [],
         "category": "楼梯间", "categories": ["楼梯间"], "confidence": "中", "name_status": "推测",
         "area_m2": 11.0, "unit": None, "outline": _sq(11000, 0, 3000, 3600), "doors": []},
    ]
    doors = [
        {"id": "D01", "x": 4500, "y": 1000, "width_mm": 650, "side_pts": [[4300, 1000], [4700, 1000]],
         "sides": [{"room": "V01-R001", "name": "客厅", "category": "起居室/客厅", "confidence": "高"},
                   {"room": "V01-R002", "name": "次卧", "category": "卧室", "confidence": "高"}]},
        {"id": "D02", "x": 5500, "y": 0, "width_mm": 750, "side_pts": [[5500, 200], [5500, -200]],
         "sides": [{"room": "V01-R002", "name": "次卧", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
    ]
    return {
        "file": "demo.dwg",
        "whole": {"status": "完成"},
        "drawing": {"source_format": "dwg", "ac_version": "AC1027", "units": "mm", "scale_ok": True,
                    "title_blocks": [], "views": [{"index": 0, "title": "标准层平面图", "floors": [1]}]},
        "layout": {
            "sheets": [{"idx": 0, "number": "JS-01", "name": "标准层", "sheet_no": "JS-01", "title": "标准层",
                        "box": [-500, -1000, 15000, 8000],
                        "views": [{"title": "标准层平面图", "floors": [1], "box": [-500, -1000, 15000, 8000]}]}],
            "views_without_sheet": [],
        },
        "plan": {
            "status": "完成",
            "views": [{
                "index": 0, "title": "标准层平面图", "floors": [1], "status": "可处理", "scale": "1:100",
                "box": [-500, -1000, 15000, 8000],
                "rooms": rooms, "doors": doors,
                "wall_segs": [], "cols": [], "window_quads": [],
                "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
                "units": [{"id": "U01", "object_id": "unit-0-u1", "rooms": ["V01-R001", "V01-R002", "V01-R003", "V01-R004", "V01-R005"], "reliable": True}],
            }],
        },
        "doors": {
            "doors": [
                {"object_id": "D01", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "客厅 ↔ 次卧", "text": "标准层平面图 / 客厅 ↔ 次卧", "x": 4500, "y": 1000}},
                {"object_id": "D02", "kind": "单扇平开", "width_mm": 750, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "次卧 ↔ 未识别", "text": "标准层平面图 / 次卧 ↔ 未识别", "x": 5500, "y": 0}},
            ],
            "stats": {},
        },
        "windows": {"windows": [{"id": "win-1", "room": "V01-R001", "x": 2000, "y": 4000, "width_mm": 1800, "exterior": True}], "stats": {}},
        "levels": {"levels": [], "storey_heights": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
        "rooms": {"rooms": []},
        "texts": [],
        "openings": [],
        "egress": {"status": "完成", "height": {"value_m": 24.0, "source": "文字", "basis": "图中文字"},
                   "views": [{"index": 0, "title": "标准层平面图", "floors": [1], "ground": True,
                              "units": [], "spaces": [], "stairs": [], "antechambers": [],
                              "paths": [], "exits": [], "unit_doors": [], "door_swings": [], "outdoor_doors": []}]},
    }


def _find_item(task_payload, rule_id, object_id):
    for r in (task_payload.get("result") or {}).get("rules") or []:
        if r.get("id") == rule_id:
            for it in r.get("items") or []:
                if it.get("object_id") == object_id:
                    return it
    return None


def _login(client, name_prefix="u"):
    u = f"{name_prefix}_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert client.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv["uid"], u


class ApplyChangeTests(unittest.TestCase):
    def setUp(self):
        self.db_file = _TMP / f"t_{secrets.token_hex(4)}.db"
        self.p_db = mock.patch.object(store, "DB_PATH", self.db_file)
        self.p_up = mock.patch.object(drawing_api, "upload_dir", return_value=_TMP / f"up_{secrets.token_hex(4)}")
        self.p_ai = mock.patch.object(drawing_api, "plan_ai_enabled", return_value=False)
        self.p_pf = mock.patch.object(core, "PREFETCH", False)
        for p in (self.p_db, self.p_up, self.p_ai, self.p_pf):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid, self.uname = _login(self.c, "owner")
        self.calls = []
        self.tool_seq = []

        def fake_glm(messages, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            self.calls.append((json.loads(json.dumps(messages, ensure_ascii=False)), kw.get("tools") or []))
            if self.tool_seq:
                return self.tool_seq.pop(0), {"total_tokens": 5}, 1
            return {"content": "好的。"}, {"total_tokens": 3}, 1

        def fake_child(dwg_path, prem, work, timeout, plan_ai=False):
            a = _sample_analysis()
            text = json.dumps(a, ensure_ascii=False, default=str)
            (Path(work) / "analysis.json").write_text(text, encoding="utf-8")
            res, _ = worker_judge(text, prem)
            return {"ok": True, "result": res, "whole_status": "正常", "seconds": 0.1}

        for p in (
            mock.patch.object(glm, "chat", side_effect=fake_glm),
            mock.patch.object(project, "extract", return_value=({}, None)),
            mock.patch.object(memory, "extract", return_value=([], None)),
            mock.patch.object(drawing_api, "run_in_child", side_effect=fake_child),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _upload(self, project_id=None, client=None):
        cl = client or self.c
        data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
        if project_id:
            data["project_id"] = project_id

        r = cl.post("/api/drawing/check", data=data, files={"file": ("demo.dwg", b"AC1027" + os.urandom(8))})
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["task_id"]
        last_status = None
        for _ in range(200):
            g = cl.get(f"/api/drawing/check/{tid}").json()
            last_status = g.get("status")
            if last_status == "done":
                self.assertEqual(cl.post(f"/api/drawing/check/{tid}/confirm/skip").status_code, 200)
                return cl.get(f"/api/drawing/check/{tid}").json()
            if last_status not in ("queued", "running"):
                self.fail(f"task did not finish cleanly (last status={last_status!r}, detail={g!r})")
            time.sleep(0.05)
        self.fail(f"task did not finish within 10s (last status={last_status!r})")

    def test_1_tool_visibility_and_no_anchor_byte_identical(self):
        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()
        # 1) 无位置轮次：tools 不含 drawing_apply_change
        r0 = self.c.post("/api/chat", json={"session_id": sid, "drawing_task_id": tid, "message": "请问这里层高怎么看"})
        self.assertEqual(r0.status_code, 200)
        tool_names_no_anchor = [tl["function"]["name"] for tl in self.calls[-1][1]]
        self.assertNotIn("drawing_apply_change", tool_names_no_anchor)
        self.assertEqual(tool_names_no_anchor, [
            *[tl["function"]["name"] for tl in core.tools.TOOLS],
            *[tl["function"]["name"] for tl in drawing_tools.TOOLS],
        ])

        # 2) 带位置轮次：tools 包含 drawing_apply_change；模型追问（含问号）时保留追问文本，不附 rule_proposal、不修改结论
        self.tool_seq.append({"content": "请问您是要将这间房改为什么具体类别，还是对这类小空间统一归类？"})
        r1 = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "把这间改一下",
            "anchor": {"view_id": "view-0", "x": 7000, "y": 4000, "kind": "point"},
        })
        self.assertEqual(r1.status_code, 200, r1.text)
        tool_names_anchor = [tl["function"]["name"] for tl in self.calls[-1][1]]
        self.assertIn("drawing_apply_change", tool_names_anchor)
        self.assertIn("请问", r1.json()["answer"])
        self.assertNotIn("rule_proposal", r1.json())
        self.assertNotIn("applied_change", r1.json())
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["version"], 0)

    def test_2_validation_rejection_and_retry(self):
        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()
        # 第1次调工具参数非法（尝试改限值 / 无效对象），第2次修正为合法 single waive 后成功
        self.tool_seq.extend([
            {"content": "", "tool_calls": [{"id": "bad1", "type": "function", "function": {
                "name": "drawing_apply_change",
                "arguments": json.dumps({"actions": [{"action": "waive", "scope": "single", "rule_id": "R8", "object_id": "no-such", "limit": 10}]}, ensure_ascii=False),
            }}]},
            {"content": "", "tool_calls": [{"id": "ok1", "type": "function", "function": {
                "name": "drawing_apply_change",
                "arguments": json.dumps({"actions": [{"action": "waive", "scope": "single", "rule_id": "R4", "object_id": "D01"}], "lead": "好的"}, ensure_ascii=False),
            }}]},
        ])
        r = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "这扇门宽度R4不用查了",
            "anchor": {"view_id": "view-0", "x": 4500, "y": 1000, "kind": "point"},
        })
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["applied_change"]["status"], "applied")
        self.assertIn("已按你的要求处理：", body["answer"])
        self.assertEqual(body["tools"][0]["status"], "invalid")
        self.assertEqual(body["tools"][1]["status"], "ok")
        self.assertEqual(_find_item(self.c.get(f"/api/drawing/check/{tid}").json(), "R4", "D01")["status"], "未发现问题")

    def test_3_four_actions_single_version_and_undo_restores_conclusions(self):
        proj = self.c.post("/api/projects", json={"name": "自主修改测试"}).json()
        t = self._upload(project_id=proj["id"])
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        before_r8_bed = _find_item(t, "R8", "room-bed-s")["status"]
        self.assertEqual(before_r8_bed, "问题")
        quota_before = auth.quota(self.uid)

        # 一次调用含多个动作：room_category(single) + door_sides(single) + waive(single R8) + resolve(R4 D01)
        self.tool_seq.append({"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [
                {"action": "room_category", "scope": "single", "object_id": "room-unk", "category": "储物间"},
                {"action": "door_sides", "scope": "single", "object_id": "D02", "category": "阳台/平台"},
                {"action": "waive", "scope": "single", "rule_id": "R8", "object_id": "room-bed-s"},
                {"action": "resolve", "scope": "single", "rule_id": "R4", "object_id": "D01"},
            ]}, ensure_ascii=False),
        }}]})
        r = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "把这里改成储物间、那扇门按阳台，R8不查，门宽标已解决",
            "anchor": {"view_id": "view-0", "x": 7000, "y": 4000, "kind": "point"},
        })
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        ac = res["applied_change"]
        self.assertEqual(ac["version"], 1)
        self.assertEqual(ac["version_kind"], "按评论处理（第 1 次）")
        self.assertEqual(len(ac["items"]), 4)
        self.assertTrue(ac["undo_allowed"])
        self.assertEqual(res["answer"].count("已按你的要求处理："), 1)
        self.assertNotIn(drawing_tools.EDIT_GUIDE_MARKER, res["answer"])

        # 只生成 1 个版本、不计 recheck_count、R8 变为未发现问题、R4 D01 反馈为 resolved
        after = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(after["version"], 1)
        self.assertEqual(after["recheck_count"], 0)
        self.assertEqual(_find_item(after, "R8", "room-bed-s")["status"], "未发现问题")
        annos = self.c.get(f"/api/drawing/check/{tid}/annotations").json()
        row_d01 = next(x for x in annos["rows"] if x["rule_id"] == "R4" and x["object_id"] == "D01")
        self.assertEqual(row_d01["feedback"]["value"], "resolved")
        self.assertEqual(auth.quota(self.uid)["used_today"], quota_before["used_today"] + 1)

        # layout 反映 room-unk 已修改
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        rm_unk = next(x for x in lay["rooms"] if x["object_id"] == "room-unk")
        self.assertEqual(rm_unk["category"], "储物间")

        # 一键撤销：恢复全部结论与反馈
        u = self.c.post(f"/api/drawing/check/{tid}/changes/{ac['change_id']}/undo")
        self.assertEqual(u.status_code, 200, u.text)
        uj = u.json()
        self.assertEqual(uj["version"], 2)
        self.assertEqual(uj["result"]["version_kind"], "撤销按评论处理（第 1 次）")
        self.assertEqual(_find_item(uj, "R8", "room-bed-s")["status"], "问题")
        annos2 = self.c.get(f"/api/drawing/check/{tid}/annotations").json()
        row_d01_2 = next(x for x in annos2["rows"] if x["rule_id"] == "R4" and x["object_id"] == "D01")
        self.assertIsNone(row_d01_2["feedback"])

        # 重复撤销返回 409
        u2 = self.c.post(f"/api/drawing/check/{tid}/changes/{ac['change_id']}/undo")
        self.assertEqual((u2.status_code, u2.json()["code"]), (409, "already_undone"))

        # comments 读取带 status='undone'
        cm = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertEqual(cm["result"]["applied_change"]["status"], "undone")
        self.assertFalse(cm["result"]["applied_change"]["undo_allowed"])

        # project_events 记有创建与撤销两条
        evs = self.c.get(f"/api/projects/{proj['id']}/events").json()["events"]
        kinds = [e["kind"] for e in evs]
        self.assertIn("comment_apply_change", kinds)
        self.assertIn("comment_undo_change", kinds)

    def test_4_similar_scopes_waive_room_door(self):
        proj = self.c.post("/api/projects", json={"name": "同类口径测试"}).json()
        t = self._upload(project_id=proj["id"])
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "s1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [
                {"action": "room_category", "scope": "similar", "object_id": "room-unk", "category": "设备/管井"},
                {"action": "door_sides", "scope": "similar", "object_id": "D02", "category": "阳台/平台"},
                {"action": "waive", "scope": "similar", "rule_id": "R8", "object_id": "room-bed-s"},
            ]}, ensure_ascii=False),
        }}]})
        r = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "这类都按对应口径处理",
            "anchor": {"view_id": "view-0", "x": 7000, "y": 4000, "kind": "point"},
        })
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        self.assertIn("同类共", res["answer"])
        rules_res = self.c.get(f"/api/projects/{proj['id']}/check-rules").json()["rules"]
        self.assertEqual(len(rules_res), 3)

        cid = res["applied_change"]["change_id"]
        u = self.c.post(f"/api/drawing/check/{tid}/changes/{cid}/undo")
        self.assertEqual(u.status_code, 200, u.text)
        self.assertEqual(self.c.get(f"/api/projects/{proj['id']}/check-rules").json()["total"], 0)
        self.assertEqual(_find_item(u.json(), "R8", "room-bed-s")["status"], "问题")

    def test_5_evacuation_rebuild_and_revert(self):
        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()
        rb_calls = []

        def fake_rebuild(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            rb_calls.append(overrides)
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "e1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [
                {"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"},
            ]}, ensure_ascii=False),
        }}]})
        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=fake_rebuild):
            r = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid, "message": "确认这间是楼梯间",
                "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
            })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(rb_calls), 1)
        cid = r.json()["applied_change"]["change_id"]
        u = self.c.post(f"/api/drawing/check/{tid}/changes/{cid}/undo")
        self.assertEqual(u.status_code, 200, u.text)

    def test_6_shared_project_permissions_and_voice_rewrite(self):
        proj = self.c.post("/api/projects", json={"name": "多人权限测试"}).json()
        pid = proj["id"]
        c_mem = TestClient(app)
        uid_b, name_b = _login(c_mem, "alice")
        c_other = TestClient(app)
        uid_c, name_c = _login(c_other, "bob")
        self.assertEqual(self.c.post(f"/api/projects/{pid}/members", json={"username": name_b}).status_code, 200)
        self.assertEqual(self.c.post(f"/api/projects/{pid}/members", json={"username": name_c}).status_code, 200)

        t = self._upload(project_id=pid)
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "m1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [{"action": "waive", "scope": "single", "rule_id": "R8", "object_id": "room-bed-s"}]}, ensure_ascii=False),
        }}]})
        r = c_mem.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "这条R8不查",
            "anchor": {"view_id": "view-0", "x": 5500, "y": 1000, "kind": "point"},
        })
        self.assertEqual(r.status_code, 200, r.text)
        cid = r.json()["applied_change"]["change_id"]

        cm_c = c_other.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertIn(f"已按 {name_b} 的要求处理", cm_c["answer"])
        self.assertFalse(cm_c["result"]["applied_change"]["undo_allowed"])
        u_c = c_other.post(f"/api/drawing/check/{tid}/changes/{cid}/undo")
        self.assertEqual((u_c.status_code, u_c.json()["code"]), (403, "owner_only"))

        cm_a = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertTrue(cm_a["result"]["applied_change"]["undo_allowed"])
        u_a = self.c.post(f"/api/drawing/check/{tid}/changes/{cid}/undo")
        self.assertEqual(u_a.status_code, 200, u_a.text)

    def test_7_turn_budget_timeout_returns_processing_and_completes_background(self):
        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()

        def slow_rebuild(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            time.sleep(1.3)
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "bg1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [{"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"}]}, ensure_ascii=False),
        }}]})
        t0 = time.time()
        with mock.patch.object(core, "TURN_BUDGET_S", 1.2), \
                mock.patch.object(core, "MIN_DISPATCH_S", 0), \
                mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=slow_rebuild):
            r = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid, "message": "这里是楼梯间",
                "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
            })
            elapsed = time.time() - t0
            self.assertEqual(r.status_code, 200, r.text)
            self.assertLessEqual(elapsed, 3.0)
            self.assertEqual(r.json()["applied_change"]["status"], "processing")
            self.assertIn("正在按你的要求处理", r.json()["answer"])

        done_turn = None
        for _ in range(200):
            th = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
            if th["result"]["applied_change"]["status"] == "applied":
                done_turn = th
                break
            time.sleep(0.05)
        self.assertIsNotNone(done_turn, "background completion should write applied result")
        self.assertIn("已按你的要求处理：", done_turn["answer"])
        self.assertTrue(done_turn["result"]["applied_change"]["undo_allowed"])
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["version"], 1)

    def test_8_dedupe_single_similar_and_single_opening(self):
        from agent import apply_change

        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()

        # 场景 A：同一次工具调用里同对象同时传 single + similar，且 lead 为"按你的说明修改房间类别："（与代码开头重复的冒号标题）
        self.tool_seq.append({"content": "", "tool_calls": [{"id": "d1", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({
                "lead": "按你的说明修改房间类别：",
                "actions": [
                    {"action": "room_category", "scope": "single", "object_id": "room-unk", "category": "设备/管井"},
                    {"action": "room_category", "scope": "similar", "object_id": "room-unk", "category": "设备/管井"},
                    {"action": "waive", "scope": "single", "rule_id": "R8", "object_id": "room-bed-s"},
                    {"action": "waive", "scope": "similar", "rule_id": "R8", "object_id": "room-bed-s"},
                ],
            }, ensure_ascii=False),
        }}]})
        r = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid, "message": "这类空间以后都按管井，这类房间R8都不查",
            "anchor": {"view_id": "view-0", "x": 7000, "y": 4000, "kind": "point"},
        })
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()
        ac = res["applied_change"]
        self.assertEqual(len(ac["items"]), 2)
        self.assertTrue(all(it["scope"] == "similar" for it in ac["items"]))
        self.assertIn("未识别 → 设备/管井（同类共 1 处，含这一处）", res["answer"])
        self.assertNotIn("设备/管井 → 设备/管井", res["answer"])
        self.assertNotIn("按你的说明修改房间类别：", res["answer"])
        self.assertEqual(res["answer"].count("已按你的要求处理："), 1)

        # 场景 B：模型在同轮并行拆出两个 drawing_apply_change（single + similar）并附非重复 lead，均只执行一次且不重复开头
        t2 = self._upload()
        tid2 = t2["task_id"]
        sid2 = store.new_session_id()
        self.tool_seq.append({"content": "", "tool_calls": [
            {"id": "p1", "type": "function", "function": {
                "name": "drawing_apply_change",
                "arguments": json.dumps({
                    "lead": "好的，后续如有需要也可撤销。",
                    "actions": [{"action": "room_category", "scope": "single", "object_id": "room-unk", "category": "设备/管井"}],
                }, ensure_ascii=False),
            }},
            {"id": "p2", "type": "function", "function": {
                "name": "drawing_apply_change",
                "arguments": json.dumps({
                    "lead": "好的，后续如有需要也可撤销。",
                    "actions": [{"action": "room_category", "scope": "similar", "object_id": "room-unk", "category": "设备/管井"}],
                }, ensure_ascii=False),
            }},
        ]})
        r2 = self.c.post("/api/chat", json={
            "session_id": sid2, "drawing_task_id": tid2, "message": "这类空间以后都按管井",
            "anchor": {"view_id": "view-0", "x": 7000, "y": 4000, "kind": "point"},
        })
        self.assertEqual(r2.status_code, 200, r2.text)
        res2 = r2.json()
        self.assertEqual(len(res2["applied_change"]["items"]), 1)
        self.assertEqual(res2["applied_change"]["items"][0]["scope"], "similar")
        self.assertIn("（同类共 1 处，含这一处）", res2["answer"])
        self.assertEqual(res2["answer"].count("好的，后续如有需要也可撤销。"), 1)
        self.assertEqual(res2["answer"].count("已按你的要求处理："), 1)
        self.assertEqual(apply_change.clean_apply_lead("已按你的要求处理："), "")
        self.assertEqual(apply_change.format_change_line("储物间", "储物间", "储物间", "single", 1), "储物间：确认为「储物间」")

    def test_9_background_completion_atomic_with_turn_answer(self):
        """回归验证：后台补出在 turns.answer 更新前不会提前将 applied_change 标为 applied。"""
        import threading
        from agent import apply_change

        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()
        entered_rejudge = threading.Event()
        allow_finish = threading.Event()
        orig_rejudge = apply_change.check_rules._rejudge_other_tasks
        proj = self.c.post("/api/projects", json={"name": "后台竞态测试"}).json()
        # 给 task 关联 project_id 以便触发执行后、返回前的中间窗口（或直接在 execute_prepared 返回前卡点）
        orig_exec = apply_change.execute_prepared

        def slow_commit_then_pause(*args, **kwargs):
            res = orig_exec(*args, **kwargs)
            entered_rejudge.set()
            assert allow_finish.wait(timeout=10)
            return res

        def slow_rebuild(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            time.sleep(1.3)
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "bg_race", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [{"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"}]}, ensure_ascii=False),
        }}]})
        with mock.patch.object(core, "TURN_BUDGET_S", 1.2), \
                mock.patch.object(core, "MIN_DISPATCH_S", 0), \
                mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=slow_rebuild), \
                mock.patch.object(apply_change, "execute_prepared", side_effect=slow_commit_then_pause):
            r = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid, "message": "这里是楼梯间",
                "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
            })
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["applied_change"]["status"], "processing")
            self.assertTrue(entered_rejudge.wait(timeout=10))
            # _commit_single_transaction 已提交版本与明细，但 _apply_done 尚未更新 turns.answer：
            # /comments 仍必须返回 status='processing'，绝不能让前端在旧文案时停掉轮询。
            mid_turn = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
            self.assertEqual(mid_turn["result"]["applied_change"]["status"], "processing")
            self.assertIn("正在按你的要求处理", mid_turn["answer"])
            allow_finish.set()

        done_turn = None
        for _ in range(200):
            th = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
            if th["result"]["applied_change"]["status"] == "applied":
                done_turn = th
                break
            time.sleep(0.05)
        self.assertIsNotNone(done_turn)
        self.assertIn("已按你的要求处理：", done_turn["answer"])
        self.assertTrue(done_turn["result"]["applied_change"]["undo_allowed"])
        self.assertIsNotNone(proj["id"])
        self.assertIsNotNone(orig_rejudge)

    def test_10_early_future_completion_before_turn_persist_never_marks_applied_early(self):
        """回归验证（可控屏障，不依赖 sleep）：Future 在 turns.full_json 落库前已完成时，不得提前将 status 置为 applied；save_full_result 落库后同步原子补写，且 /comments 快照不会撕裂。"""
        import concurrent.futures
        import threading
        from agent import apply_change

        t = self._upload()
        tid = t["task_id"]
        sid = store.new_session_id()
        s = store.get_session(sid, owner="U001", kind="drawing")
        prep = apply_change.prepare_change(
            tid, "U001",
            {"actions": [{"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"}]},
            anchor={"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
        )
        reserved = apply_change.reserve_processing_change(prep, actor="U001", session_id=sid)
        cid = reserved["change_id"]
        turn_id, idx = store.add_turn(s["id"], {
            "user_message": "这里是楼梯间", "rewritten": "这里是楼梯间", "route": "drawing",
            "answer_mode": "DRAWING", "answer": "正在按你的要求处理并重新检查图纸，稍后会在下方更新处理结果。",
            "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {},
            "invite_code": "U001", "drawing_task_id": tid, "uses_personal": False, "scope": "",
            "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
        })
        # 构造一个在 save_full_result 之前就已经完成的 Future，并先 attach_background_completion：
        # 此时 turns.full_json 仍为空，不得提前将 drawing_comment_changes.status 置为 applied。
        def instant_rebuild(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=instant_rebuild):
            done_res = apply_change.execute_prepared(prep, "U001", session_id=sid, existing_change_id=cid)
        fut = concurrent.futures.Future()
        fut.set_result(done_res)
        apply_change.attach_background_completion(cid, fut, turn_id, turn_id, lead="", note="")

        with store._lock, store._conn() as c:
            chg_row = c.execute("SELECT status FROM drawing_comment_changes WHERE change_id=?", (cid,)).fetchone()
            t_row = c.execute("SELECT answer, full_json FROM turns WHERE id=?", (turn_id,)).fetchone()
        self.assertEqual(chg_row["status"], "processing")
        self.assertIsNone(t_row["full_json"])
        self.assertIn("正在按你的要求处理", t_row["answer"])

        # save_full_result 写库时在同一个事务里补做原子回写：无需再次 attach 或轮询，answer 与 status='applied' 同步落库。
        store.save_full_result(turn_id, {
            "session_id": sid, "turn_id": turn_id, "turn_index": idx,
            "answer": "正在按你的要求处理并重新检查图纸，稍后会在下方更新处理结果。",
            "answer_mode": "DRAWING", "drawing": {"task_id": tid, "tool": "drawing_apply_change", "status": "processing", "version": None},
            "applied_change": reserved,
        })
        th = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertEqual(th["result"]["applied_change"]["status"], "applied")
        self.assertIn("已按你的要求处理：", th["answer"])
        self.assertTrue(th["result"]["applied_change"]["undo_allowed"])

        # 再验证全链路 /api/chat 场景（可控事件屏障，不依赖 sleep 时长）：
        # 1) 后台 execute_prepared 在 save_full_result 之前已完成，attach 时 fut.done() 立即同步回写；
        # 2) /comments 快照读取期间后台尝试提交，绝不出现 status=applied 且 answer=正在处理 的撕裂读。
        sid2 = store.new_session_id()
        tid2 = self._upload()["task_id"]
        allow_rebuild = threading.Event()
        bg_finished = threading.Event()
        snapshot_entered = threading.Event()
        release_snapshot = threading.Event()
        orig_exec = apply_change.execute_prepared
        orig_save_full = store.save_full_result
        orig_threads_conn = store._comment_threads_with_conn

        def barrier_rebuild(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            assert allow_rebuild.wait(timeout=10)
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        def tracked_exec(*args, **kwargs):
            try:
                return orig_exec(*args, **kwargs)
            finally:
                bg_finished.set()

        def save_after_bg_done(tid_arg, res_arg):
            allow_rebuild.set()
            assert bg_finished.wait(timeout=10)
            return orig_save_full(tid_arg, res_arg)

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "bg_done_first", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [{"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"}]}, ensure_ascii=False),
        }}]})
        with mock.patch.object(core, "TURN_BUDGET_S", 0.05), \
                mock.patch.object(core, "MIN_DISPATCH_S", 0), \
                mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=barrier_rebuild), \
                mock.patch.object(apply_change, "execute_prepared", side_effect=tracked_exec), \
                mock.patch.object(store, "save_full_result", side_effect=save_after_bg_done):
            r2 = self.c.post("/api/chat", json={
                "session_id": sid2, "drawing_task_id": tid2, "message": "这里是楼梯间",
                "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
            })
            self.assertEqual(r2.status_code, 200, r2.text)

        th2 = self.c.get(f"/api/session/{sid2}/comments").json()["threads"][0]["turns"][0]
        self.assertEqual(th2["result"]["applied_change"]["status"], "applied")
        self.assertIn("已按你的要求处理：", th2["answer"])

        # 3) 验证 /comments 读取线程刚读完 turns 准备读 drawing_comment_changes 时，不会释放锁让后台插队：
        sid3 = store.new_session_id()
        tid3 = self._upload()["task_id"]
        allow_rebuild3 = threading.Event()
        bg_entered_commit = threading.Event()

        def barrier_rebuild3(dwg_path, premise, overrides, merged, out_path, a_out_path, timeout, plan_ai=False):
            assert allow_rebuild3.wait(timeout=10)
            bg_entered_commit.set()
            a = _sample_analysis()
            Path(a_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            Path(out_path).write_text(json.dumps({"ok": True}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}

        def gated_threads_conn(c, s_arg):
            out = orig_threads_conn(c, s_arg)
            if s_arg == sid3:
                snapshot_entered.set()
                assert release_snapshot.wait(timeout=10)
            return out

        self.tool_seq.append({"content": "", "tool_calls": [{"id": "bg_snapshot", "type": "function", "function": {
            "name": "drawing_apply_change",
            "arguments": json.dumps({"actions": [{"action": "room_category", "scope": "single", "object_id": "room-stair", "category": "楼梯间"}]}, ensure_ascii=False),
        }}]})
        with mock.patch.object(core, "TURN_BUDGET_S", 0.05), \
                mock.patch.object(core, "MIN_DISPATCH_S", 0), \
                mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=barrier_rebuild3):
            r3 = self.c.post("/api/chat", json={
                "session_id": sid3, "drawing_task_id": tid3, "message": "这里是楼梯间",
                "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
            })
            self.assertEqual(r3.status_code, 200, r3.text)
            self.assertEqual(r3.json()["applied_change"]["status"], "processing")

            holder = {}

            def reader():
                holder["resp"] = self.c.get(f"/api/session/{sid3}/comments").json()

            with mock.patch.object(store, "_comment_threads_with_conn", side_effect=gated_threads_conn):
                t_read = threading.Thread(target=reader)
                t_read.start()
                self.assertTrue(snapshot_entered.wait(timeout=10))
                allow_rebuild3.set()
                self.assertTrue(bg_entered_commit.wait(timeout=10))
                release_snapshot.set()
                t_read.join(timeout=10)

            snap_turn = holder["resp"]["threads"][0]["turns"][0]
            self.assertEqual(snap_turn["result"]["applied_change"]["status"], "processing")
            self.assertIn("正在按你的要求处理", snap_turn["answer"])

            # 等后台线程结束后再断言一致的 applied + 新正文（仍在 run_rebuild_in_child mock 作用域内）
            done3 = None
            for _ in range(200):
                cur = self.c.get(f"/api/session/{sid3}/comments").json()["threads"][0]["turns"][0]
                if cur["result"]["applied_change"]["status"] == "applied":
                    done3 = cur
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done3)
            self.assertIn("已按你的要求处理：", done3["answer"])


if __name__ == "__main__":
    unittest.main()
