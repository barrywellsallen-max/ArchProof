# -*- coding: utf-8 -*-
"""V0.10 评论与问题清单备注 -> 口径建议单元测试（全替身，不调用真实模型）。"""
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

_TMP = Path(tempfile.mkdtemp(prefix="jz_note_prop_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, core, drawing_api, glm, memory, note_proposals, project, store  # noqa: E402
from agent.app import app  # noqa: E402
from tests.unit.test_stage4_check_rules import _dwg, _fake_child_for, _sq, _wait  # noqa: E402


def _login_user(c, username=None):
    u = username or f"np_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"], u


def _rich_analysis():
    """包含：
    - 确定名称门：d-elev（消防电梯[电梯井] ↔ 入户门厅[公共走道]，800mm，R4 问题）
    - 不确定一侧门：d-bed-unc（主卧[卧室, 高] ↔ None[低]，750mm）
    - 不确定房间：room-unk（无名小房，低，2.5m2，0..2000 x 0..1250）
    - 确定房间（原名与归类不同）：room-bed-m（主卧[卧室, 高]，无外窗 -> R8 问题，2000..5000 x 0..3000）
    - 低可信度门：d-low（主卧[卧室, 高] ↔ room-unk[未识别, 低]，800mm，R4 需核对）
    """
    rooms = [
        {"id": "V01-R001", "object_id": "room-elev", "kind": "电梯井", "name": "消防电梯", "names": ["消防电梯"],
         "category": "电梯井", "categories": ["电梯井"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.0, "unit": None, "outline": _sq(0, 0, 2500, 2000), "doors": ["d-elev"]},
        {"id": "V01-R002", "object_id": "room-hall", "kind": "公共走道", "name": "入户门厅", "names": ["入户门厅"],
         "category": "公共走道", "categories": ["公共走道"], "confidence": "高", "name_status": "确定",
         "area_m2": 10.0, "unit": None, "outline": _sq(2500, 0, 4000, 2500), "doors": ["d-elev"]},
        {"id": "V01-R003", "object_id": "room-bed-m", "kind": "房间", "name": "主卧", "names": ["主卧"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.0, "unit": "U01", "outline": _sq(10000, 0, 4000, 2500), "doors": ["d-bed-unc", "d-low"]},
        {"id": "V01-R004", "object_id": "room-liv", "kind": "房间", "name": "客厅", "names": ["客厅"],
         "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高", "name_status": "确定",
         "area_m2": 18.0, "unit": "U01", "outline": _sq(14000, 0, 4500, 4000), "doors": []},
        {"id": "V01-R005", "object_id": "room-kit", "kind": "房间", "name": "厨房", "names": ["厨房"],
         "category": "厨房", "categories": ["厨房"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.5, "unit": "U01", "outline": _sq(18500, 0, 2200, 2500), "doors": []},
        {"id": "V01-R006", "object_id": "room-bath", "kind": "房间", "name": "卫生间", "names": ["卫生间"],
         "category": "卫生间", "categories": ["卫生间"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.0, "unit": "U01", "outline": _sq(20700, 0, 2000, 2000), "doors": []},
        {"id": "V01-R007", "object_id": "room-unk", "kind": "房间", "name": None, "names": [],
         "category": None, "categories": [], "confidence": "低", "name_status": "未识别",
         "area_m2": 2.2, "unit": "U01", "outline": _sq(10000, 5000, 1100, 2000), "doors": ["d-low"]},
    ]
    doors = [
        {"id": "d-elev", "x": 2500, "y": 1000, "width_mm": 800, "side_pts": [[2300, 1000], [2700, 1000]],
         "sides": [{"room": "V01-R001", "name": "消防电梯", "category": "电梯井", "confidence": "高"},
                   {"room": "V01-R002", "name": "入户门厅", "category": "公共走道", "confidence": "高"}]},
        {"id": "d-bed-unc", "x": 11000, "y": 0, "width_mm": 750, "side_pts": [[11000, 200], [11000, -200]],
         "sides": [{"room": "V01-R003", "name": "主卧", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-low", "x": 10500, "y": 4800, "width_mm": 800, "side_pts": [[10500, 2500], [10500, 5000]],
         "sides": [{"room": "V01-R003", "name": "主卧", "category": "卧室", "confidence": "高"},
                   {"room": "V01-R007", "name": None, "category": None, "confidence": "低"}]},
    ]
    return {
        "file": "np.dwg",
        "whole": {"status": "完成"},
        "drawing": {"source_format": "dwg", "ac_version": "AC1027", "units": "mm", "scale_ok": True,
                    "title_blocks": [], "views": [{"index": 0, "title": "标准层平面图", "floors": [1]}]},
        "plan": {
            "status": "完成",
            "views": [{
                "index": 0, "title": "标准层平面图", "floors": [1], "status": "可处理", "scale": "1:100",
                "box": [0, -1000, 25000, 10000],
                "rooms": rooms, "doors": doors,
                "wall_segs": [], "cols": [], "window_quads": [],
                "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
                "units": [{"id": "U01", "object_id": "unit-0-u1", "rooms": ["V01-R003", "V01-R004", "V01-R005", "V01-R006", "V01-R007"],
                           "reliable": True}],
            }],
        },
        "doors": {
            "doors": [
                {"object_id": "d-elev", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "消防电梯 ↔ 入户门厅",
                              "text": "标准层平面图 / 消防电梯 ↔ 入户门厅", "x": 2500, "y": 1000}},
                {"object_id": "d-bed-unc", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "主卧 ↔ 未识别",
                              "text": "标准层平面图 / 主卧 ↔ 未识别", "x": 11000, "y": 0}},
                {"object_id": "d-low", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "主卧 ↔ 未识别",
                              "text": "标准层平面图 / 主卧 ↔ 未识别", "x": 10500, "y": 4800}},
            ],
            "stats": {},
        },
        "windows": {"windows": [{"id": "win-1", "room": "V01-R004", "x": 16000, "y": 4000, "width_mm": 1800, "exterior": True}], "stats": {}},
        "levels": {"levels": [], "storey_heights": {}},
        "tables": {"door_window": [], "area": []},
        "rooms": {"rooms": []},
        "texts": [],
        "openings": [],
        "egress": {"status": "完成", "height": {"value_m": 24.0, "source": "文字", "basis": "图中文字"},
                   "views": [{"index": 0, "title": "标准层平面图", "floors": [1], "ground": True,
                              "units": [], "spaces": [], "stairs": [], "antechambers": [],
                              "paths": [], "exits": [], "unit_doors": [], "door_swings": [], "outdoor_doors": []}]},
    }


def _find_item(task, rule_id, object_id):
    for ru in (task.get("result") or {}).get("rules") or []:
        if ru.get("id") != rule_id:
            continue
        for it in ru.get("items") or []:
            if it.get("object_id") == object_id:
                return it
    return None


class NoteProposalsTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.uid, self.uname = _login_user(self.c)
        self.glm_patch = mock.patch.object(
            glm, "chat", return_value=({"content": "好的。"}, {"total_tokens": 2}, 1)
        )
        self.proj_patch = mock.patch.object(project, "extract", return_value=({}, None))
        self.mem_patch = mock.patch.object(memory, "extract", return_value=([], None))
        self.glm_patch.start()
        self.proj_patch.start()
        self.mem_patch.start()
        self.addCleanup(self.glm_patch.stop)
        self.addCleanup(self.proj_patch.stop)
        self.addCleanup(self.mem_patch.stop)

    def _upload(self, project_id=None, name="np.dwg", tag=b"np", skip_confirm=True):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _rich_analysis())):
            data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
            if project_id:
                data["project_id"] = project_id
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg(tag))}, data=data)
            self.assertEqual(r.status_code, 200, r.text)
            done = _wait(self.c, r.json()["task_id"])
            self.assertEqual(done["status"], "done", done)
            if skip_confirm and (done.get("confirm") or {}).get("status") == "pending":
                self.assertEqual(self.c.post(f"/api/drawing/check/{done['task_id']}/confirm/skip").status_code, 200)
                done = self.c.get(f"/api/drawing/check/{done['task_id']}").json()
            return done

    def test_1_cue_gating_byte_identical_and_keyword_fallback(self):
        """1. 无线索词评论与备注不调用模型、逐字节与原行为一致；原关键词房间提议照旧走原路径。"""
        proj = self.c.post("/api/projects", json={"name": "门控测试"}).json()
        t = self._upload(project_id=proj["id"], tag=b"np1")
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        with mock.patch.object(note_proposals, "call_model") as m_call:
            # 1) 无线索词评论
            r_c = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid,
                "message": "这扇门宽度够不够？",
                "anchor": {"view_id": "view-0", "x": 2500, "y": 1000, "kind": "point"},
            })
            self.assertEqual(r_c.status_code, 200, r_c.text)
            self.assertNotIn("rule_proposal", r_c.json())
            m_call.assert_not_called()

            # 2) V0.11 起：评论不再产生待确认 rule_proposal 卡片，也不调用 note_proposals 模型
            r_kw = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid,
                "message": "这种小房间都是管井",
                "anchor": {"view_id": "view-0", "x": 10500, "y": 6000, "kind": "point"},
            })
            self.assertEqual(r_kw.status_code, 200, r_kw.text)
            self.assertNotIn("rule_proposal", r_kw.json())
            m_call.assert_not_called()

            # 3) 无线索词备注：不调用模型、响应仅原 5 个字段、库里 proposal_json 为 NULL
            r_fb = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "现场已经复核尺寸没问题",
            })
            self.assertEqual(r_fb.status_code, 200, r_fb.text)
            fb_body = r_fb.json()
            self.assertEqual(set(fb_body.keys()), {"key", "value", "note", "at", "counts"})
            m_call.assert_not_called()
            with store._lock, store._conn() as conn:
                pj = conn.execute(
                    "SELECT proposal_json FROM drawing_item_feedback WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,)
                ).fetchone()["proposal_json"]
                self.assertIsNone(pj)

    def test_2_object_orig_name_and_category_display(self):
        """2. 不适用对象同时给出原名与归类（如“消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）”）。"""
        proj = self.c.post("/api/projects", json={"name": "原名与归类"}).json()
        t = self._upload(project_id=proj["id"], tag=b"np2")
        tid = t["task_id"]

        pv = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-elev",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["target_desc"], "消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）")
        self.assertIn("消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）", pvd["source"]["location_text"])

        pv_rm = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R8", "object_id": "room-bed-m",
        })
        self.assertEqual(pv_rm.status_code, 200, pv_rm.text)
        self.assertEqual(pv_rm.json()["target_desc"], "主卧（按卧室归类）")

        # 保存不适用口径后，口径管理列表的 source.target_desc / location_text 同样带有原名与归类
        cr = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-elev", "confirm_fail": True,
        })
        self.assertEqual(cr.status_code, 200, cr.text)
        rules_list = self.c.get(f"/api/projects/{proj['id']}/check-rules").json()["rules"]
        self.assertEqual(len(rules_list), 1)
        self.assertIn("消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）", rules_list[0]["source"]["location_text"])

    def test_3_three_types_validation_retry_timeout_and_precondition(self):
        """3. 模型输出校验（三种类型/none/重试1次/超限与不存在对象丢弃/超时失败处理/前置不通过给出原因）。"""
        proj = self.c.post("/api/projects", json={"name": "模型校验测试"}).json()
        t = self._upload(project_id=proj["id"], tag=b"np3")
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        # 3a) 结构不合格重绘重试 1 次成功（通过问题清单备注路径验证重试 1 次 + waive 整理）
        seq = iter([
            "not json!",
            json.dumps({"type": "waive", "object_id": "d-elev", "category": "", "door_target": "", "rule_id": "R4"}),
        ])
        with mock.patch.object(note_proposals, "call_model", side_effect=lambda *a, **k: next(seq)):
            r1 = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "消防电梯的门块按不检查处理",
            })
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["proposal_status"], "understood")
        rp1 = r1.json().get("proposal")
        self.assertIsNotNone(rp1)
        self.assertEqual(rp1["kind"], "waive")
        self.assertEqual(rp1["rule_id"], "R4")
        self.assertEqual(rp1["source"], "model")
        self.assertIn("消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）", rp1["understood_text"])

        # 3b) 2 次都返回不存在的对象 / 不支持不适用的规则 R1 / 非法类别 -> 丢弃、不出建议
        for bad in (
            {"type": "waive", "object_id": "no-such-door", "rule_id": "R4"},
            {"type": "waive", "object_id": "room-bed-m", "rule_id": "R1"},
            {"type": "room_category", "object_id": "room-unk", "category": "火星基地"},
            {"type": "door_sides", "object_id": "d-bed-unc", "door_target": "外太空"},
            {"type": "none"},
        ):
            with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(bad, ensure_ascii=False)):
                r_bad = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                    "rule_id": "R4", "nth": 1, "value": "disagree", "note": "这处按不检查处理",
                })
                self.assertEqual(r_fb_status := r_bad.status_code, 200)
                self.assertEqual(r_bad.json()["proposal_status"], "none")
                self.assertEqual(r_bad.json()["proposal_message"], "没有识别出口径")

        # 3c) 评论超时 / 报错不影响回答、不出建议
        with mock.patch.object(note_proposals, "call_model", side_effect=TimeoutError("timeout")):
            r_to = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid,
                "message": "这个门其实通向柜体，按柜体算",
                "anchor": {"view_id": "view-0", "x": 11000, "y": 0, "kind": "point"},
            })
            self.assertEqual(r_to.status_code, 200)
            self.assertNotIn("rule_proposal", r_to.json())
            # 备注超时返回"没有识别出口径"，备注原文照常保存
            r_fb_to = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "按不检查处理",
            })
            self.assertEqual(r_fb_to.status_code, 200)
            self.assertEqual(r_fb_to.json()["proposal_status"], "none")
            self.assertEqual(r_fb_to.json()["note"], "按不检查处理")

        # 3d) 前置校验不通过（低可信度门 d-low 记 R4 不适用）：保留建议但标 can_apply=False 与具体原因，可忽略
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "waive", "object_id": "d-low", "rule_id": "R4"}
        )):
            r_low = self.c.post(f"/api/drawing/check/{tid}/items/d-low/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "这扇门不用查R4",
            })
            self.assertEqual(r_low.status_code, 200)
            self.assertEqual(r_low.json()["proposal_status"], "understood")
            self.assertFalse(r_low.json()["proposal"]["can_apply"])
            self.assertIn("可信度", r_low.json()["proposal"]["reason"])

        pend = self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]
        low_item = next(p for p in pend if p["object_id"] == "d-low")
        self.assertFalse(low_item["can_apply"])
        self.assertEqual(low_item["source_type"], "feedback")
        self.assertEqual(low_item["source_label"], "问题清单备注")
        dis = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/{low_item['id']}/dismiss")
        self.assertEqual(dis.status_code, 200)
        pend2 = self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]
        self.assertFalse(any(p["id"] == low_item["id"] for p in pend2))

    def test_4_merge_three_sources_apply_waive_door_room_and_delete_comment(self):
        """4. 三种来源（原关键词房间评论 + 模型门评论 + 模型不适用备注）合并列出、一次生效一版本、问题二次确认、删评论移除提议。"""
        proj = self.c.post("/api/projects", json={"name": "综合合并测试"}).json()
        t = self._upload(project_id=proj["id"], tag=b"np4")
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]

        # 来源1：历史遗留的评论房间提议（V0.11 前入库的旧评论卡片仍可通过 pending-proposals 汇总生效）
        r_room = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid,
            "message": "这种小房间都是管井",
            "anchor": {"view_id": "view-0", "x": 10500, "y": 6000, "kind": "point"},
        })
        self.assertEqual(r_room.status_code, 200)
        self.assertNotIn("rule_proposal", r_room.json())
        with store._lock, store._conn() as conn:
            for tid_turn, rp_val in (
                (r_room.json()["turn_id"], {"task_id": tid, "object_id": "room-unk", "category": "设备/管井", "label": "U01 未识别房间"}),
            ):
                fj = json.loads(conn.execute("SELECT full_json FROM turns WHERE id=?", (tid_turn,)).fetchone()["full_json"])
                fj["rule_proposal"] = rp_val
                conn.execute("UPDATE turns SET full_json=? WHERE id=?", (json.dumps(fj, ensure_ascii=False), tid_turn))

        # 来源2：问题清单备注0（门口径 d-bed-unc -> 柜体）
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "door_sides", "object_id": "d-bed-unc", "door_target": "柜体"}
        )):
            r_door_fb = self.c.post(f"/api/drawing/check/{tid}/items/d-bed-unc/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "这扇小门其实是衣柜门，按柜体算",
            })
        self.assertEqual(r_door_fb.status_code, 200)
        self.assertEqual(r_door_fb.json()["proposal"]["kind"], "door")
        self.assertEqual(r_door_fb.json()["proposal"]["category"], "柜体")

        # 另一条历史评论提议 + 删除评论应移除提议
        r_del_cm = self.c.post("/api/chat", json={
            "session_id": sid, "drawing_task_id": tid,
            "message": "主卧这个R8以后不用查了",
            "anchor": {"view_id": "view-0", "x": 12000, "y": 1500, "kind": "point"},
        })
        self.assertEqual(r_del_cm.status_code, 200)
        del_turn_id = str(r_del_cm.json()["turn_id"])
        with store._lock, store._conn() as conn:
            fj = json.loads(conn.execute("SELECT full_json FROM turns WHERE id=?", (int(del_turn_id),)).fetchone()["full_json"])
            fj["rule_proposal"] = {"kind": "waive", "task_id": tid, "object_id": "room-bed-m", "rule_id": "R8", "category": "R8"}
            conn.execute("UPDATE turns SET full_json=? WHERE id=?", (json.dumps(fj, ensure_ascii=False), int(del_turn_id)))

        # 记录备注整理与重新审查前的问答额度（两者均不扣额度）
        quota_before = auth.quota(self.uid)

        # 来源3：问题清单备注1（R4 对 d-elev 不适用，原结论为"需核对"，无需二次确认）
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "waive", "object_id": "d-elev", "rule_id": "R4"}
        )):
            r_fb = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "消防电梯的门块按不检查处理",
            })
        self.assertEqual(r_fb.status_code, 200)
        self.assertEqual(r_fb.json()["proposal_status"], "understood")

        # 来源3b：问题清单备注2（R8 对 room-bed-m 主卧面积 < 5m²，原结论为"问题"，触发标红二次确认）
        self.assertEqual(_find_item(t, "R8", "room-bed-m")["status"], "问题")
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "waive", "object_id": "room-bed-m", "rule_id": "R8"}
        )):
            r_fb2 = self.c.post(f"/api/drawing/check/{tid}/items/room-bed-m/feedback", json={
                "rule_id": "R8", "nth": 1, "value": "disagree", "note": "主卧这个按不适用R8忽略",
            })
        self.assertEqual(r_fb2.status_code, 200)
        self.assertEqual(r_fb2.json()["proposal_status"], "understood")

        # 删掉 r_del_cm 后，它的提议应从 pending-proposals 中移除
        self.assertEqual(self.c.delete(f"/api/session/{sid}/comments/{del_turn_id}").status_code, 200)

        pend = self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]
        self.assertEqual(len(pend), 4)
        by_key = {(p["source_type"], p.get("kind") or "room", p["object_id"]): p for p in pend}
        p_room = by_key[("comment", "room", "room-unk")]
        p_door = by_key[("feedback", "door", "d-bed-unc")]
        p_elev = by_key[("feedback", "waive", "d-elev")]
        p_r8 = by_key[("feedback", "waive", "room-bed-m")]
        self.assertEqual(p_elev["original_status"], "需核对")
        self.assertIn("消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）", p_elev["understood_text"])
        self.assertEqual(p_r8["original_status"], "问题")
        self.assertGreaterEqual(p_r8["fail_count"], 1)
        self.assertIn("主卧（按卧室归类）", p_r8["understood_text"])

        # annotations 读回也带 feedback.proposal
        annos = self.c.get(f"/api/drawing/check/{tid}/annotations").json()
        row_elev = next(x for x in annos["rows"] if x["rule_id"] == "R4" and x["object_id"] == "d-elev")
        self.assertEqual(row_elev["feedback"]["proposal"]["rule_id"], "R4")

        # 勾选四条一次生效，未给 confirm_fail_ids 时应返回 422 confirm_fail_required
        all_ids = [p_room["id"], p_door["id"], p_elev["id"], p_r8["id"]]
        ap_422 = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": all_ids, "base_version": t["result"]["version"],
        })
        self.assertEqual(ap_422.status_code, 422)
        self.assertEqual(ap_422.json()["code"], "confirm_fail_required")

        # 传入 confirm_fail_ids 后一次性生成单个判定版本，且不扣用户额度
        ap_ok = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": all_ids,
            "confirm_fail_ids": [p_r8["id"]],
            "base_version": t["result"]["version"],
        })
        self.assertEqual(ap_ok.status_code, 200, ap_ok.text)
        res = ap_ok.json()
        self.assertEqual(len(res["applied_proposals"]), 4)
        self.assertEqual(res["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(res["recheck_count"], 0)
        self.assertEqual(auth.quota(self.uid), quota_before)

        # 验证生效结果：d-elev R4 / room-bed-m R8 变为未发现问题；d-bed-unc R4（柜体门）变为不检查；已采纳的不再出现于 pending
        self.assertEqual(_find_item(res, "R4", "d-elev")["status"], "未发现问题")
        self.assertEqual(_find_item(res, "R4", "d-elev")["check_rule_kind"], "waive")
        self.assertEqual(_find_item(res, "R8", "room-bed-m")["status"], "未发现问题")
        self.assertEqual(_find_item(res, "R8", "room-bed-m")["check_rule_kind"], "waive")
        self.assertEqual(_find_item(res, "R4", "d-bed-unc")["status"], "不检查")
        self.assertEqual(_find_item(res, "R4", "d-bed-unc")["user_basis"], "核对口径")
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"], [])

        # 新保存一条仅含无线索词的反馈应覆盖旧反馈建议（仍在问题清单里的 d-low 先写一条有口径备注再覆盖成无口径备注）
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "waive", "object_id": "d-low", "rule_id": "R4"}
        )):
            r_prev = self.c.post(f"/api/drawing/check/{tid}/items/d-low/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "门先按不检查处理",
            })
            self.assertEqual(r_prev.status_code, 200)
            self.assertEqual(r_prev.json()["proposal_status"], "understood")
        self.assertEqual(len(self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]), 1)
        r_clear = self.c.post(f"/api/drawing/check/{tid}/items/d-low/feedback", json={
            "rule_id": "R4", "nth": 1, "value": "resolved", "note": "仅记录备注",
        })
        self.assertEqual(r_clear.status_code, 200)
        self.assertNotIn("proposal_status", r_clear.json())
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"], [])

    def test_5_feedback_room_category_and_door_sides(self):
        """5. 从问题清单备注整理出 room_category（如 R14 低可信房间）与 door_sides 口径并应用。"""
        proj = self.c.post("/api/projects", json={"name": "备注三类型"}).json()
        # 在 _rich_analysis 基础上把 room-unk 改成 name="杂物小间", name_status="推测", category="储物间" 以便触发 R14 单独条目
        a = _rich_analysis()
        r_unk = next(r for r in a["plan"]["views"][0]["rooms"] if r["object_id"] == "room-unk")
        r_unk["name"] = "小密室"
        r_unk["names"] = ["小密室"]
        r_unk["category"] = "卧室"
        r_unk["categories"] = ["卧室"]
        r_unk["name_status"] = "推测"
        r_unk["confidence"] = "中"
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: a)):
            r = self.c.post("/api/drawing/check", files={"file": ("np5.dwg", _dwg(b"np5"))}, data={
                "stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0", "project_id": proj["id"],
            })
            t = _wait(self.c, r.json()["task_id"])
            self.c.post(f"/api/drawing/check/{t['task_id']}/confirm/skip")
            t = self.c.get(f"/api/drawing/check/{t['task_id']}").json()
        tid = t["task_id"]

        # 5a) 从 R8 检查项备注整理出 room_category
        r8_u = _find_item(t, "R8", "room-unk")
        self.assertIsNotNone(r8_u)
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "room_category", "object_id": "room-unk", "category": "储物间"}
        )):
            r_fb_rm = self.c.post(f"/api/drawing/check/{tid}/items/room-unk/feedback", json={
                "rule_id": "R8", "nth": 1, "value": "disagree", "note": "这间小密室其实是储物间，以后按储物间算",
            })
        self.assertEqual(r_fb_rm.status_code, 200, r_fb_rm.text)
        self.assertEqual(r_fb_rm.json()["proposal_status"], "understood")
        self.assertEqual(r_fb_rm.json()["proposal"]["kind"], "room")
        self.assertEqual(r_fb_rm.json()["proposal"]["category"], "储物间")

        # 5b) 从 R4 检查项 d-bed-unc 备注整理出 door_sides
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps(
            {"type": "door_sides", "object_id": "d-bed-unc", "door_target": "室外"}
        )):
            r_fb_dr = self.c.post(f"/api/drawing/check/{tid}/items/d-bed-unc/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": "这扇门外面是室外",
            })
        self.assertEqual(r_fb_dr.status_code, 200, r_fb_dr.text)
        self.assertEqual(r_fb_dr.json()["proposal_status"], "understood")
        self.assertEqual(r_fb_dr.json()["proposal"]["kind"], "door")
        self.assertEqual(r_fb_dr.json()["proposal"]["category"], "室外")

        pend = self.c.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]
        self.assertEqual(len(pend), 2)
        ap = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": [p["id"] for p in pend], "base_version": t["result"]["version"],
        })
        self.assertEqual(ap.status_code, 200, ap.text)
        self.assertEqual(len(ap.json()["applied_proposals"]), 2)
        self.assertIsNone(_find_item(ap.json(), "R14", "r14-room-unk"))

    def test_6_comment_proposal_turn_budget(self):
        """6. V0.11 起评论不再调用 extract_comment_proposal；备注整理（extract_feedback_proposal）超时也不影响反馈保存。"""
        proj = self.c.post("/api/projects", json={"name": "整轮预算测试"}).json()
        t = self._upload(project_id=proj["id"], tag=b"np6")
        tid = t["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]
        anchor = {"view_id": "view-0", "x": 2500, "y": 1000, "kind": "point"}
        msg = "消防电梯的门块按不检查处理"

        with mock.patch.object(note_proposals, "extract_comment_proposal") as m_ext, \
                mock.patch.object(note_proposals, "call_model") as m_call:
            r_ok = self.c.post("/api/chat", json={
                "session_id": sid, "drawing_task_id": tid, "message": msg, "anchor": anchor,
            })
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        m_ext.assert_not_called()
        m_call.assert_not_called()
        self.assertNotIn("rule_proposal", r_ok.json())

        # 问题清单备注模型调用超时：不影响反馈本身保存，proposal_status=none
        with mock.patch.object(note_proposals, "call_model", side_effect=requests.Timeout("read timed out")):
            r_to = self.c.post(f"/api/drawing/check/{tid}/items/d-elev/feedback", json={
                "rule_id": "R4", "nth": 1, "value": "disagree", "note": msg,
            })
        self.assertEqual(r_to.status_code, 200, r_to.text)
        self.assertEqual(r_to.json()["proposal_status"], "none")
        self.assertEqual(r_to.json()["value"], "disagree")


if __name__ == "__main__":
    unittest.main()
