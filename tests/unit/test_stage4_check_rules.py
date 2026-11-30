# -*- coding: utf-8 -*-
"""阶段 4 任务 ① 单元测试：核对口径的数据与接口、同类条件生成与匹配、硬排除、套用与判定、逐字节不变。"""
import copy
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_stage4_rules_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, drawing_api, memory, projects, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.rules import attach_clauses  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402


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


def _dwg(tag=b"s4"):
    return b"AC1018" + tag[:2].ljust(2, b"0") + b"\0" * 100


def _fake_child_for(factory):
    def _run(dwg_path, premise, work, timeout, plan_ai=False):
        a = factory(premise)
        text = json.dumps(a, ensure_ascii=False, default=str)
        (Path(work) / "analysis.json").write_text(text, encoding="utf-8")
        res, _ = worker_judge(text, premise)
        return {"ok": True, "result": res, "whole_status": (a.get("whole") or {}).get("status"), "seconds": 0.1}
    return _run


def _make_view(index, title, floors, rooms, doors=None, units=None):
    return {
        "index": index,
        "title": title,
        "floors": floors,
        "status": "可处理",
        "rooms": rooms,
        "doors": doors or [],
        "units": units or [],
        "wall_segs": [],
        "cols": [],
        "window_quads": [],
    }


def _room(rid, oid, x0, y0, w, h, *, name=None, name_status="推测", category=None, confidence="中",
          doors=None, windows=0, blocks=None, labels=None, kind="房间", unit=None, boundary_edit=None):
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
        "labels": labels or [],
        "kind": kind,
        "unit": unit,
    }
    if boundary_edit:
        out["boundary_edit"] = boundary_edit
    return out


def _analysis_multi():
    """构造含标准层 + 二层两张平面的读图明细：
    - 标准层平面（view 0）：
      - 电梯井（确定，10000..12000, 0..2000）
      - 源无名小房间（推测为储物间，3.50 m²，2000x1750，紧邻电梯井 x=8000..10000，无门无窗）
      - 同类无名小房间（未识别，3.80 m²，2000x1900，紧邻电梯井 x=12000..14000，无门无窗）
      - 带外窗无名小房间（未识别，3.50 m²，紧邻电梯井，windows=1 → 应被硬排除）
      - 带坐便器无名小房间（未识别，3.50 m²，紧邻电梯井，blocks=[['MATONG01',400,700]] → 应被硬排除）
      - 带床无名小房间（未识别，3.50 m²，紧邻电梯井，blocks=[['双人床',1800,2000]] → 应被硬排除）
      - 带灶台无名小房间（未识别，3.50 m²，紧邻电梯井，blocks=[['灶台',700,450]] → 应被硬排除）
      - 面积过大无名房间（未识别，6.00 m²，紧邻电梯井 → 超出上限 4.0 m²，应被硬排除）
      - 确定名称房间（确定，3.50 m²，name="设备间"，紧邻电梯井 → 名称确定，不套用）
      - 推测卧室（推测，4.00 m²，name="卧室"，1 门，带邻近卫生间，可测试有门+有名称规则）
      - 户 U01：客厅（确定 18m²）+ 厨房（确定 5m²）+ 卫生间（确定 3m²，带便器）+ 卧室（推测 4m²）+ 门口门
    - 二层平面（view 1）：
      - 电梯井（确定，10000..12000, 0..2000）
      - 二层同类无名小房间（未识别，3.60 m²，紧邻电梯井，无门无窗）
    """
    r_elev = _room("V01-R001", "room-0-elev", 10000, 0, 2000, 2000, name="电梯井", name_status="确定", category="电梯井", confidence="高", kind="电梯井")
    r_src = _room("V01-R002", "room-0-src", 8000, 0, 2000, 1750, name=None, name_status="推测", category="储物间", confidence="中")  # 3.50 m²
    r_same = _room("V01-R003", "room-0-same", 12000, 0, 2000, 1900, name=None, name_status="未识别", category=None, confidence="低")  # 3.80 m²
    r_win = _room("V01-R004", "room-0-win", 10000, 2000, 2000, 1750, name=None, name_status="未识别", category=None, confidence="低", windows=1)
    r_wc = _room("V01-R005", "room-0-wc", 10000, -1750, 2000, 1750, name=None, name_status="未识别", category=None, confidence="低", blocks=[["MATONG01", 400, 700]])
    r_det = _room("V01-R009", "room-0-det", 8000, -1750, 2000, 1750, name="配电", name_status="确定", category="设备/管井", confidence="高")

    # 户 U01（在左侧 x=0..6000）
    r_liv = _room("V01-R010", "room-0-liv", 0, 0, 4500, 4000, name="客厅", name_status="确定", category="起居室/客厅", confidence="高", doors=["d-entry"], unit="U01")
    r_kit = _room("V01-R011", "room-0-kit", 0, 4000, 2500, 2000, name="厨房", name_status="确定", category="厨房", confidence="高", doors=["d-bath"], windows=1, unit="U01")
    r_bath = _room("V01-R012", "room-0-bath", 2500, 4000, 2000, 1500, name="卫生间", name_status="确定", category="卫生间", confidence="高", doors=["d-bath"], blocks=[["MATONG01", 400, 700]], unit="U01")
    r_gbed = _room("V01-R013", "room-0-gbed", 4500, 0, 2000, 2000, name="卧室", name_status="推测", category="卧室", confidence="中", doors=["d-bed"], unit="U01")
    r_gbath = _room("V01-R014", "room-0-gbath", 4500, 2000, 1500, 1800, name="卫生间", name_status="推测", category="卫生间", confidence="中", doors=["d-gbath"], unit="U01")

    doors_v0 = [
        {"id": "d-entry", "x": 0, "y": 2000, "width_mm": 900, "kind": "单扇平开",
         "sides": [{"room": "V01-R010", "name": "客厅", "names": ["客厅"], "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高"},
                   {"room": "室外", "name": None, "names": [], "category": None, "categories": [], "confidence": "高"}],
         "side_pts": [[200, 2000], [-200, 2000]]},
        {"id": "d-bath", "x": 2500, "y": 4700, "width_mm": 750, "kind": "单扇平开",
         "sides": [{"room": "V01-R012", "name": "卫生间", "names": ["卫生间"], "category": "卫生间", "categories": ["卫生间"], "confidence": "高"},
                   {"room": "V01-R011", "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"], "confidence": "高"}],
         "side_pts": [[2700, 4700], [2300, 4700]]},
        {"id": "d-bed", "x": 4500, "y": 1000, "width_mm": 850, "kind": "单扇平开",
         "sides": [{"room": "V01-R013", "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"], "confidence": "中"},
                   {"room": "V01-R010", "name": "客厅", "names": ["客厅"], "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高"}],
         "side_pts": [[4700, 1000], [4300, 1000]]},
        {"id": "d-gbath", "x": 4500, "y": 2800, "width_mm": 750, "kind": "单扇平开",
         "sides": [{"room": "V01-R014", "name": "卫生间", "names": ["卫生间"], "category": "卫生间", "categories": ["卫生间"], "confidence": "中"},
                   {"room": "V01-R010", "name": "客厅", "names": ["客厅"], "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高"}],
         "side_pts": [[4700, 2800], [4300, 2800]]},
    ]
    units_v0 = [{"id": "U01", "object_id": "unit-0-U01", "rooms": ["V01-R010", "V01-R011", "V01-R012", "V01-R013", "V01-R014"],
                 "entry_doors": [{"door": "d-entry", "to": "室外"}], "reliable": True, "reliable_basis": "找到户门"}]

    v1_elev = _room("V02-R001", "room-1-elev", 10000, 0, 2000, 2000, name="电梯井", name_status="确定", category="电梯井", confidence="高", kind="电梯井")
    v1_same = _room("V02-R002", "room-1-same", 8000, 0, 2000, 1800, name=None, name_status="未识别", category=None, confidence="低")  # 3.60 m²
    r_bed = _room("V02-R003", "room-0-bed", 12000, 0, 2000, 1750, name=None, name_status="未识别", category=None, confidence="低", blocks=[["双人床", 1800, 2000]])
    r_stove = _room("V02-R004", "room-0-stove", 10000, 2000, 2000, 1750, name=None, name_status="未识别", category=None, confidence="低", blocks=[["STOVE", 700, 450]])
    r_big = _room("V02-R005", "room-0-big", 10000, -3000, 2000, 3000, name=None, name_status="未识别", category=None, confidence="低")  # 6.00 m²

    raw_doors = [
        {"object_id": d["id"], "id": d["id"], "width_mm": d["width_mm"], "kind": d["kind"],
         "x": d["x"], "y": d["y"], "quad": _sq(d["x"] - 200, d["y"] - 200, 400, 400),
         "frame": {"c": [d["x"], d["y"]], "u": [1.0, 0.0]},
         "code": None, "code_form": "无尺寸", "code_check": "无编号",
         "notes": [], "opening": {"width_mm": d["width_mm"], "status": "一致"},
         "sides": [{"room": s.get("name"), "category": (s.get("category") or "未知"),
                    "uncertain": s.get("confidence") != "高"} for s in d["sides"]],
         "location": {"view": "标准层平面", "floors": [3, 4], "rooms": f"{d['sides'][0]['name']} ↔ {d['sides'][1]['name']}",
                      "x": d["x"], "y": d["y"], "text": f"标准层平面 / {d['id']}"}}
        for d in doors_v0
    ]

    return {
        "whole": {"status": "正常", "issues": []},
        "levels": {"top_floor": {"plan": 10, "table": None, "text": [10]}, "floors": {"1": {"elev": 0.0}},
                   "height_text": [{"value_m": 30.0}], "outdoor": {"outdoor_elev": -0.3}},
        "doors": {"doors": raw_doors, "stats": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "layout": {
            "sheets": [
                {"idx": 0, "number": "JS-01", "name": "标准层", "sheet_no": "JS-01", "title": "标准层", "box": [-1000, -4000, 16000, 7000],
                 "views": [{"title": "标准层平面", "floors": [3, 4], "box": [-1000, -4000, 16000, 7000]}]},
                {"idx": 1, "number": "JS-02", "name": "二层", "sheet_no": "JS-02", "title": "二层", "box": [7000, -1000, 13000, 3000],
                 "views": [{"title": "二层平面", "floors": [2], "box": [7000, -1000, 13000, 3000]}]},
            ],
            "views_without_sheet": [],
        },
        "plan": {
            "status": "完成",
            "views": [
                _make_view(0, "标准层平面", [3, 4],
                           [r_elev, r_src, r_same, r_win, r_wc, r_det, r_liv, r_kit, r_bath, r_gbed, r_gbath],
                           doors=doors_v0, units=units_v0),
                _make_view(1, "二层平面", [2], [v1_elev, v1_same, r_bed, r_stove, r_big]),
            ],
        },
        "egress": {"status": "完成", "views": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
    }


def _analysis_other_drawing():
    """同项目内另一份图纸（含同类小房间）。"""
    r_elev = _room("V01-R001", "room-o-elev", 10000, 0, 2000, 2000, name="电梯井", name_status="确定", category="电梯井", confidence="高", kind="电梯井")
    r_same = _room("V01-R002", "room-o-same", 8000, 0, 2000, 1850, name=None, name_status="推测", category="储物间", confidence="中")  # 3.70 m²
    r_liv = _room("V01-R003", "room-o-liv", 0, 0, 4500, 4000, name="客厅", name_status="确定", category="起居室/客厅", confidence="高", unit="U01")
    return {
        "whole": {"status": "正常", "issues": []},
        "levels": {"top_floor": {"plan": 10, "table": None, "text": [10]}, "floors": {"1": {"elev": 0.0}},
                   "height_text": [{"value_m": 30.0}], "outdoor": {"outdoor_elev": -0.3}},
        "doors": {"doors": [], "stats": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "layout": {
            "sheets": [{"idx": 0, "number": "JS-01", "name": "标准层", "sheet_no": "JS-01", "title": "标准层", "box": [-1000, -1000, 13000, 5000],
                        "views": [{"title": "标准层平面", "floors": [3], "box": [-1000, -1000, 13000, 5000]}]}],
            "views_without_sheet": [],
        },
        "plan": {
            "status": "完成",
            "views": [_make_view(0, "标准层平面", [3], [r_elev, r_same, r_liv], units=[{"id": "U01", "object_id": "unit-o-U01", "rooms": ["V01-R003"], "entry_doors": [], "reliable": False}])],
        },
        "egress": {"status": "完成", "views": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
    }


class TestStage4CheckRules(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.uid = _login(self.c)

    def _upload(self, factory, *, project_id=None, session_id=None, name="a.dwg", tag=b"s4"):
        data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
        if project_id:
            data["project_id"] = project_id
        if session_id:
            data["session_id"] = session_id
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", data=data, files={"file": (name, _dwg(tag))})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_window_bathroom_source_rule_or_extra_confirm(self):
        """带窗源房间有洁具按口径、无洁具按用户确认；检查真实重判输入及结果。"""
        for block in ("MATONG01", "SHOWER", "BASIN", None):
            with self.subTest(block=block):
                def factory(_):
                    a = _analysis_multi()
                    room = a["plan"]["views"][0]["rooms"][1]
                    room["category"] = "卫生间"
                    room["windows"] = 1
                    room["blocks"] = [[block, 400, 700]] if block else []
                    return a

                d = self._upload(factory)
                tid = d["task_id"]
                self.assertEqual(self.c.post(f"/api/drawing/check/{tid}/confirm/skip").status_code, 200)
                with mock.patch.object(check_rules, "_rejudge_single_task", wraps=check_rules._rejudge_single_task) as judge:
                    response = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
                        "object_id": "room-0-src", "category": "卫生间", "scope": "series"})
                self.assertEqual(response.status_code, 200, response.text)
                expected = None if block else {"room-0-src": {"confirm": True, "category": "卫生间"}}
                self.assertEqual(judge.call_args.kwargs["extra_confirm_rooms"], expected)
                items = [it for rule in response.json()["result"]["rules"] for it in rule["items"]
                         if it.get("object_id") == "room-0-src"]
                self.assertTrue(items)
                self.assertTrue(all(it.get("user_basis") == ("核对口径" if block else "功能分区") for it in items))

    def test_1_condition_generation_and_hard_exclusions(self):
        """1. 同类条件生成（名称/门/面积上限取整/相邻）+ 预览 + 每条硬排除 + 冲突 + 确认优先。"""
        proj = self.c.post("/api/projects", json={"name": "口径测试项目"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="1号楼.dwg", tag=b"d1")
        tid1 = d1["task_id"]
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid1}/confirm/skip").status_code, 200)

        # 面积上限取整函数核对
        self.assertEqual(check_rules._ceil_half_m2(3.50), 4.0)
        self.assertEqual(check_rules._ceil_half_m2(3.51), 4.5)
        self.assertEqual(check_rules._ceil_half_m2(3.00), 3.5)

        # 预览无名小房间（3.50 m²，无门，邻电梯井）
        pv = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={
            "object_id": "room-0-src",
            "category": "设备/管井",
            "scope": "project",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["conditions"]["name"], {"type": "no_name"})
        self.assertEqual(pvd["conditions"]["max_doors"], 0)
        self.assertEqual(pvd["conditions"]["max_area_m2"], 4.0)
        self.assertEqual(pvd["conditions"]["adjacent_categories"], ["电梯井"])
        self.assertEqual(pvd["condition_texts"], ["没有房间名称", "没有门", "面积 ≤ 4.0 m²", "与电梯井相邻"])
        self.assertEqual(pvd["text"], "无名小房间是设备/管井")

        # 应命中：room-0-src（这处）、room-0-same（标准层）、room-1-same（二层）
        applied_oids = {x["room_object_id"] for x in pvd["applied"]}
        self.assertEqual(applied_oids, {"room-0-src", "room-0-same", "room-1-same"})

        # 硬排除逐条检查：窗 / 便器 / 床 / 灶台 / 面积超限；确定名称房间不进入 applied 或直接跳过
        na_by_oid = {x["room_object_id"]: x["reason"] for x in pvd["not_applied"]}
        self.assertIn("外窗", na_by_oid["room-0-win"])
        self.assertIn("便器", na_by_oid["room-0-wc"])
        self.assertIn("床", na_by_oid["room-0-bed"])
        self.assertIn("灶台或水池", na_by_oid["room-0-stove"])
        self.assertIn("超出上限", na_by_oid["room-0-big"])
        self.assertNotIn("room-0-det", applied_oids)
        self.assertNotIn("room-0-det", na_by_oid)

        # 422 校验：疏散四类、确定名称房间、改过边界房间
        for bad_cat in ("楼梯间", "电梯井", "电梯前室", "公共走道"):
            r_bad = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={"object_id": "room-0-src", "category": bad_cat})
            self.assertEqual(r_bad.status_code, 422, bad_cat)
        r_det = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={"object_id": "room-0-det", "category": "设备/管井"})
        self.assertEqual(r_det.status_code, 422)
        r_bad_ver = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={"object_id": "room-0-src", "category": "设备/管井", "version": "bad"})
        self.assertEqual(r_bad_ver.status_code, 422)
        # 改过边界的房间不能记为核对口径（422）
        r_be = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [], "doors": [],
            "rules": [{"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}],
            "polygons": {"adjust": [{"object_id": "room-0-src", "outline": _sq(8000, 0, 2000, 1750)}]},
        })
        self.assertEqual(r_be.status_code, 422)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/check-rules").json()["total"], 0)
        a_be = _analysis_multi()
        a_be["plan"]["views"][0]["rooms"][1]["boundary_edit"] = {"kind": "adjust", "orig_area_m2": 3.5, "area_m2": 3.5}
        with self.assertRaises(check_rules.CheckRuleError) as ctx_be:
            check_rules._lookup_room_in_analysis(a_be, a_be, "room-0-src")
        self.assertEqual(ctx_be.exception.status, 422)

        # 保存口径（带范围 project）并立即套用，不计 recheck_count 与额度
        used_before = drawing_api.used_today(self.uid)
        r_save = self.c.post(f"/api/drawing/check/{tid1}/check-rules", json={
            "object_id": "room-0-src",
            "category": "设备/管井",
            "scope": "project",
        })
        self.assertEqual(r_save.status_code, 200, r_save.text)
        sd = r_save.json()
        self.assertEqual(sd["recheck_count"], 0)
        self.assertEqual(drawing_api.used_today(self.uid), used_before)
        self.assertEqual(sd["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(sd["result"]["check_rules"]["applied_count"], 3)
        self.assertEqual(sd["result"]["check_rules"]["not_applied_count"], 5)

        # 再用有名称且有门的房间（room-0-gbath：卫生间 推测，1 门）测试名称+门条件
        pv_named = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={
            "object_id": "room-0-gbath",
            "category": "储物间",
            "scope": "view",
        }).json()
        self.assertEqual(pv_named["conditions"]["name"], {"type": "exact_name", "name": "卫生间"})
        self.assertEqual(pv_named["conditions"]["max_doors"], 1)
        self.assertIn("房间名为「卫生间」", pv_named["condition_texts"])
        self.assertIn("门数 ≤ 1", pv_named["condition_texts"])

        # 非平面视图（如楼层标高表）在总视图列表前面或带有同序号时，_unique_plan_views 不能把平面挂到表上
        a_dup = _analysis_multi()
        a_dup["layout"]["sheets"][0]["views"].insert(0, {"title": "楼层标高表", "type": "表", "floors": [], "box": [-1000, -4000, 16000, 7000]})
        a_dup["plan"]["views"][0]["index"] = 1
        a_dup["plan"]["views"][1]["index"] = 2
        uv = check_rules._unique_plan_views(a_dup)
        self.assertEqual([v["title"] for v in uv], ["标准层平面", "二层平面"])
        self.assertEqual([v["view_id"] for v in uv], ["view-1", "view-2"])

    def test_2_priority_conflict_and_scopes(self):
        """2. 用户确认优先于口径；冲突（不同类别）都不套用；同类别取最早一条；三种范围 project / series / view。"""
        proj = self.c.post("/api/projects", json={"name": "范围与冲突"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="1号楼.dwg", tag=b"c1")
        d2 = self._upload(lambda _: _analysis_other_drawing(), project_id=pid, name="2号楼.dwg", tag=b"c2")
        tid1, tid2 = d1["task_id"], d2["task_id"]

        # d1 提交确认：逐个确认 room-0-same 为储物间；d2 跳过确认
        self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [{"object_id": "room-0-same", "confirm": True, "category": "储物间"}],
            "doors": [],
        })
        self.c.post(f"/api/drawing/check/{tid2}/confirm/skip")

        # 1) view 范围：只影响标准层平面，不影响 d1 二层平面、不影响 d2
        r_view = self.c.post(f"/api/drawing/check/{tid1}/check-rules", json={
            "object_id": "room-0-src",
            "category": "设备/管井",
            "scope": "view",
        }).json()
        # room-0-same 已被用户逐个确认，优先按用户确认，因此本图口径只套到 room-0-src（1 处）
        self.assertEqual(r_view["result"]["check_rules"]["applied_count"], 1)
        self.assertEqual(r_view["affected_tasks"], [])
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid2}").json()["latest_version"], 0)
        rid_view = r_view["rule"]["rule_id"]

        # 2) series 范围：影响 d1 的二层平面（room-1-same），仍不影响 d2
        r_ser = self.c.post(f"/api/drawing/check/{tid1}/check-rules", json={
            "object_id": "room-0-src",
            "category": "设备/管井",
            "scope": "series",
        }).json()
        self.assertEqual(r_ser["result"]["check_rules"]["applied_count"], 2)  # room-0-src + room-1-same
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid2}").json()["latest_version"], 0)
        rid_ser = r_ser["rule"]["rule_id"]

        # 同一房间命中多条同类别口径时，取最早一条（rid_view）
        app_src = next(x for x in r_ser["result"]["check_rules"]["applied_items"] if x["room_object_id"] == "room-0-src")
        self.assertEqual(app_src["rule_id"], rid_view)

        # 3) 再建一条类别不同的口径（其他，project 范围）→ 产生冲突：d1 的 room-0-src/room-1-same 都不套用！
        r_conf = self.c.post(f"/api/drawing/check/{tid1}/check-rules", json={
            "object_id": "room-0-src",
            "category": "其他",
            "scope": "project",
        }).json()
        self.assertEqual(r_conf["result"]["check_rules"]["applied_count"], 0)
        self.assertGreaterEqual(r_conf["result"]["check_rules"]["conflict_count"], 1)
        # 2号楼（d2）只命中这一条 project 口径（前两条是 view / series），因此正常套用
        d2_after = self.c.get(f"/api/drawing/check/{tid2}").json()
        self.assertEqual(d2_after["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(d2_after["result"]["check_rules"]["applied_count"], 1)

        # 撤销冲突的那条口径 → d1 恢复同类别套用、d2 回到原判定
        rid_conf = r_conf["rule"]["rule_id"]
        self.assertEqual(self.c.delete(f"/api/drawing/check-rules/{rid_conf}").status_code, 200)
        d2_back = self.c.get(f"/api/drawing/check/{tid2}").json()
        self.assertNotIn("check_rules", d2_back["result"])
        # 清理 rid_ser
        self.assertEqual(self.c.delete(f"/api/drawing/check-rules/{rid_ser}").status_code, 200)

    def test_3_rule_wording_on_rules_and_lifecycle_revert(self):
        """3. 规则层注明（R8/R9/R11/R4/issues）、修改措辞、暂停/恢复、单处排除/取消排除、撤销后回到原样。"""
        proj = self.c.post("/api/projects", json={"name": "规则注明与生命周期"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="1号楼.dwg", tag=b"l1")
        tid1 = d1["task_id"]
        self.c.post(f"/api/drawing/check/{tid1}/confirm/skip")

        # 1) 对 room-0-gbath（推测卫生间，门开向客厅）给口径“卧室”（测试 R8 / R9 / R11 / R4 注明）
        r_bed = self.c.post(f"/api/drawing/check/{tid1}/check-rules", json={
            "object_id": "room-0-gbath",
            "category": "卧室",
            "scope": "project",
            "text": "小房间按卧室检查",
        }).json()
        rid_bed = r_bed["rule"]["rule_id"]
        res = r_bed["result"]

        # R8 应判“问题”（卧室 2.70 m² < 5.0 m²），且注明口径来源 + user_basis="核对口径"
        r8_item = next(it for r in res["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_item["status"], "问题")
        self.assertEqual(r8_item["user_basis"], "核对口径")
        self.assertEqual(r8_item["check_rule_id"], rid_bed)
        self.assertIn("（按你在「标准层平面 · U01 卫生间（V01-R014）」的核对口径：小房间按卧室检查）", r8_item["finding"])

        # R9 卧室短边（1.50 m < 1.80 m）同样判“问题”并带口径注明
        r9_item = next(it for r in res["rules"] if r["id"] == "R9" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r9_item["status"], "问题")
        self.assertEqual(r9_item["user_basis"], "核对口径")
        self.assertIn("核对口径：小房间按卧室检查", r9_item["finding"])

        # issues[] 与 confirm_diff 中也区分“核对口径”
        iss_bed = next(x for x in res["issues"] if x.get("object_id") == "room-0-gbath" and x["rule_id"] == "R8")
        self.assertEqual(iss_bed["user_basis"], "核对口径")
        self.assertEqual(iss_bed["check_rule_id"], rid_bed)
        cdiff_bed = next(x for x in res["confirm_diff"]["items"] if x["rule"] == "R8" and "V01-R014" in x["object"])
        self.assertEqual(cdiff_bed["basis"], "核对口径")

        # 2) R4 门（d-gbath 连接 room-0-gbath 与 客厅）也带口径注明
        r4_item = next(it for r in res["rules"] if r["id"] == "R4" for it in r["items"] if it.get("object_id") == "d-gbath")
        self.assertEqual(r4_item["user_basis"], "核对口径")
        self.assertIn("核对口径：小房间按卧室检查", r4_item["finding"])

        # 3) 修改措辞（只改 text）→ 重新判定后 finding 更新
        p_txt = self.c.patch(f"/api/drawing/check-rules/{rid_bed}", json={"text": "改成新措辞"})
        self.assertEqual(p_txt.status_code, 200)
        d1_txt = self.c.get(f"/api/drawing/check/{tid1}").json()
        r8_txt = next(it for r in d1_txt["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertIn("核对口径：改成新措辞", r8_txt["finding"])

        # 4) 单处排除 → 该处回到原判定（卫生间 需核对）；取消排除 → 回到口径判定
        ex = self.c.post(f"/api/drawing/check-rules/{rid_bed}/exclude", json={"task_id": tid1, "object_id": "room-0-gbath"})
        self.assertEqual(ex.status_code, 200)
        self.assertEqual(ex.json()["rule"]["stats"]["excluded_count"], 1)
        r8_ex = next(it for r in ex.json()["task"]["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_ex["status"], "需核对")
        self.assertNotIn("核对口径", r8_ex["finding"])

        unex = self.c.post(f"/api/drawing/check-rules/{rid_bed}/unexclude", json={"task_id": tid1, "object_id": "room-0-gbath"})
        self.assertEqual(unex.status_code, 200)
        self.assertEqual(unex.json()["rule"]["stats"]["excluded_count"], 0)
        r8_unex = next(it for r in unex.json()["task"]["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_unex["status"], "问题")

        # 5) 暂停 → 回到原判定；恢复 → 再次生效；撤销 → 彻底删除并回到原判定
        self.assertEqual(self.c.patch(f"/api/drawing/check-rules/{rid_bed}", json={"status": "paused"}).status_code, 200)
        d1_paused = self.c.get(f"/api/drawing/check/{tid1}").json()
        r8_paused = next(it for r in d1_paused["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_paused["status"], "需核对")
        self.assertEqual(self.c.patch(f"/api/drawing/check-rules/{rid_bed}", json={"status": "active"}).status_code, 200)
        d1_resumed = self.c.get(f"/api/drawing/check/{tid1}").json()
        r8_resumed = next(it for r in d1_resumed["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_resumed["status"], "问题")

        self.assertEqual(self.c.delete(f"/api/drawing/check-rules/{rid_bed}").status_code, 200)
        d1_del = self.c.get(f"/api/drawing/check/{tid1}").json()
        r8_del = next(it for r in d1_del["result"]["rules"] if r["id"] == "R8" for it in r["items"] if it.get("object_id") == "room-0-gbath")
        self.assertEqual(r8_del["status"], "需核对")
        self.assertEqual(d1_del["recheck_count"], 0)

    def test_4_confirm_save_and_skip_apply_and_revise_carry(self):
        """4. 确认页随提交保存（422 时不保存，第 48 条 B）；新图待确认 /layout 预填；跳过确认照样套用（第 45 条 A）；新版沿用单处排除。"""
        proj = self.c.post("/api/projects", json={"name": "确认页与跳过确认"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="1号楼.dwg", tag=b"k1")
        tid1 = d1["task_id"]

        # 确认 422（无效门两侧）时，rules 绝不能保存
        r_bad = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [{"object_id": "room-0-src", "confirm": True, "category": "设备/管井"}],
            "doors": [{"object_id": "d-bath", "sides": ["室外", "室外"]}],
            "rules": [{"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}],
        })
        self.assertEqual(r_bad.status_code, 422)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/check-rules").json()["total"], 0)

        # 合法提交确认 + rules（第 48 条 B）：版本仍是“依据你的确认（第 1 次）”
        r_ok = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [{"object_id": "room-0-src", "confirm": True, "category": "设备/管井"}],
            "doors": [],
            "rules": [{"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}],
        })
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        okd = r_ok.json()
        self.assertEqual(okd["result"]["version_kind"], "依据你的确认（第 1 次）")
        self.assertEqual(len(okd["saved_rules"]), 1)
        rid = okd["saved_rules"][0]["rule_id"]
        # 同图 room-0-same 与 room-1-same 被该口径套用；源房间自身已确认且同类别，不列入 not_applied
        self.assertEqual(okd["result"]["check_rules"]["applied_count"], 2)
        self.assertNotIn("room-0-src", {x["room_object_id"] for x in okd["result"]["check_rules"]["not_applied_items"]})

        # 项目列出口径与位置详情
        plist = self.c.get(f"/api/projects/{pid}/check-rules").json()
        self.assertEqual(plist["total"], 1)
        self.assertIn("套用 2 处", plist["rules"][0]["stats"]["usage_text"])
        places = self.c.get(f"/api/drawing/check-rules/{rid}/places").json()
        self.assertEqual(len(places["applied"]), 2)

        # 以后上传新图 d2：待确认时 /layout 把命中口径的房间标出
        d2 = self._upload(lambda _: _analysis_other_drawing(), project_id=pid, name="2号楼.dwg", tag=b"k2")
        tid2 = d2["task_id"]
        lay2 = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        same2 = next(r for r in lay2["rooms"] if r["object_id"] == "room-o-same")
        self.assertEqual(same2["state"], "你已确认")
        self.assertEqual(same2["category"], "设备/管井")
        self.assertEqual(same2["check_rule"]["rule_id"], rid)
        self.assertEqual(same2["recognized_state"], "推测")

        # 跳过确认（第 45 条 A）：version 0 仍为原始识别，另生成“核对口径（第 1 次）”
        sk = self.c.post(f"/api/drawing/check/{tid2}/confirm/skip")
        self.assertEqual(sk.status_code, 200)
        self.assertTrue(sk.json().get("applied_check_rules"))
        d2_v0 = self.c.get(f"/api/drawing/check/{tid2}?version=0").json()
        d2_v1 = self.c.get(f"/api/drawing/check/{tid2}").json()
        self.assertEqual(d2_v0["result"]["version_kind"], "原始识别")
        self.assertNotIn("check_rules", d2_v0["result"])
        self.assertEqual(d2_v1["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(d2_v1["result"]["check_rules"]["applied_count"], 1)

        # 单处排除 d2 的 room-o-same 后上传第 2 版 → 排除记录沿用
        self.c.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": tid2, "object_id": "room-o-same"})
        def rev_other(_):
            a = _analysis_other_drawing()
            # 改一下 room_object_id 测试几何沿用排除
            a["plan"]["views"][0]["rooms"][1]["object_id"] = "room-o-same-v2"
            return a
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(rev_other)):
            r_rev = self.c.post(f"/api/drawing/check/{tid2}/revise", files={"file": ("2号楼_v2.dwg", _dwg(b"rv"))})
            self.assertEqual(r_rev.status_code, 200)
            d2_r2 = _wait(self.c, r_rev.json()["task_id"])
        self.c.post(f"/api/drawing/check/{d2_r2['task_id']}/confirm/skip")
        d2_r2_after = self.c.get(f"/api/drawing/check/{d2_r2['task_id']}").json()
        self.assertEqual(d2_r2_after["result"]["check_rules"]["applied_count"], 0)
        self.assertEqual(d2_r2_after["result"]["check_rules"]["excluded_count"], 1)

        # 测试确认页 exclude_rules：再上传第 3 版，在确认页用 exclude_rules 取消预填的口径并提交
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _analysis_other_drawing())):
            r_rev3 = self.c.post(f"/api/drawing/check/{d2_r2['task_id']}/revise", files={"file": ("2号楼_v3.dwg", _dwg(b"rv3"))})
            self.assertEqual(r_rev3.status_code, 200)
            d2_r3 = _wait(self.c, r_rev3.json()["task_id"])
        # 先从另一个未排除的第 3 版新任务演示 exclude_rules：用 d3 新任务
        d3 = self._upload(lambda _: _analysis_other_drawing(), project_id=pid, name="3号楼.dwg", tag=b"k3")
        tid3 = d3["task_id"]
        lay3 = self.c.get(f"/api/drawing/check/{tid3}/layout").json()
        self.assertEqual(next(r for r in lay3["rooms"] if r["object_id"] == "room-o-same")["check_rule"]["rule_id"], rid)
        cfm3 = self.c.post(f"/api/drawing/check/{tid3}/confirm", json={
            "rooms": [], "doors": [],
            "exclude_rules": [{"rule_id": rid, "object_id": "room-o-same"}],
        })
        self.assertEqual(cfm3.status_code, 200, cfm3.text)
        self.assertEqual(cfm3.json()["result"]["check_rules"]["applied_count"], 0)
        self.assertEqual(cfm3.json()["result"]["check_rules"]["excluded_count"], 1)

    def test_5_non_project_move_cascade_and_limits(self):
        """5. 不在项目里的窗口（46A）、移入项目（不自动放宽）、排队跳过、上限 50 条、删窗/删项目级联、不进 memories 表。"""
        # 独立图纸窗口
        d_solo = self._upload(lambda _: _analysis_multi(), name="solo.dwg", tag=b"so")
        tid_solo = d_solo["task_id"]
        self.c.post(f"/api/drawing/check/{tid_solo}/confirm/skip")
        win_res = self.c.get(f"/api/drawing/window/{tid_solo}")
        # 先用 /api/drawing/open 建一个图纸窗口
        op = self.c.post("/api/drawing/open", json={"drawing_task_id": tid_solo})
        self.assertEqual(op.status_code, 200)
        sid_solo = op.json()["session_id"]

        # 不在项目里不能给 project 范围口径
        r_422 = self.c.post(f"/api/drawing/check/{tid_solo}/check-rules", json={
            "object_id": "room-0-src", "category": "设备/管井", "scope": "project",
        })
        self.assertEqual(r_422.status_code, 422)

        # 不在项目里可以给 series 范围口径
        r_ser = self.c.post(f"/api/drawing/check/{tid_solo}/check-rules", json={
            "object_id": "room-0-src", "category": "设备/管井", "scope": "series",
        })
        self.assertEqual(r_ser.status_code, 200)
        rid_solo = r_ser.json()["rule"]["rule_id"]

        # 口径不进 memories 表，项目记忆导出也不含口径
        proj = self.c.post("/api/projects", json={"name": "移入测试项目"}).json()
        pid = proj["id"]
        mv = self.c.patch(f"/api/session/{sid_solo}", json={"project_id": pid, "info_choice": "use_project"})
        self.assertEqual(mv.status_code, 200)
        plist = self.c.get(f"/api/projects/{pid}/check-rules").json()
        self.assertEqual(plist["total"], 1)
        self.assertEqual(plist["rules"][0]["scope"], "series")  # 范围不自动放宽
        self.assertEqual(self.c.get(f"/api/projects/{pid}/memories").json()["memories"], [])

        # 正在排队/检查中的其他图纸跳过并列出
        with store._lock, store._conn() as c:
            c.execute(
                "INSERT INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, day, series_id, revision) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                ("running_t", self.uid, "在跑.dwg", 100, "{}", "running", "读图", time.time(), auth.today(), "running_t"),
            )
            c.execute(
                "INSERT INTO sessions(id, invite_code, kind, project_id, drawing_series_id, title, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("s_run", self.uid, "drawing", pid, "running_t", "在跑.dwg", time.time(), time.time()),
            )
        r_proj_rule = self.c.post(f"/api/drawing/check/{tid_solo}/check-rules", json={
            "object_id": "room-0-gbath", "category": "储物间", "scope": "project",
        })
        self.assertEqual(r_proj_rule.status_code, 200)
        self.assertTrue(any(x["task_id"] == "running_t" for x in r_proj_rule.json()["skipped_tasks"]))

        # 删除图纸窗口清除只限该图纸的口径（series），保留 project 口径
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET status='done' WHERE task_id='running_t'")
        self.assertEqual(self.c.delete(f"/api/session/{sid_solo}").status_code, 200)
        plist2 = self.c.get(f"/api/projects/{pid}/check-rules").json()
        self.assertEqual([r["rule_id"] for r in plist2["rules"]], [r_proj_rule.json()["rule"]["rule_id"]])
        self.assertNotIn(rid_solo, [r["rule_id"] for r in plist2["rules"]])

        # 删除项目物理清除所有口径与排除记录
        self.assertEqual(self.c.delete(f"/api/projects/{pid}").status_code, 200)
        with store._lock, store._conn() as c:
            cnt = c.execute("SELECT COUNT(*) AS n FROM check_rules WHERE project_id=?", (pid,)).fetchone()["n"]
            self.assertEqual(cnt, 0)

        # 上限 50 条（409 rule_limit）
        proj2 = self.c.post("/api/projects", json={"name": "上限测试"}).json()
        pid2 = proj2["id"]
        d_lim = self._upload(lambda _: _analysis_multi(), project_id=pid2, name="lim.dwg", tag=b"lm")
        tid_lim = d_lim["task_id"]
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid_lim}/confirm/skip").status_code, 200)
        with store._lock, store._conn() as c:
            for i in range(50):
                c.execute(
                    "INSERT INTO check_rules(rule_id, code, project_id, source_series_id, category, text, conditions_json, scope, source_json, status, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"cr_lim_{i}", self.uid, pid2, tid_lim, "设备/管井", f"r{i}", "{}", "project", "{}", "active", time.time(), time.time()),
                )
        r_over = self.c.post(f"/api/drawing/check/{tid_lim}/check-rules", json={
            "object_id": "room-0-src", "category": "设备/管井", "scope": "project",
        })
        self.assertEqual(r_over.status_code, 409)
        self.assertEqual(r_over.json()["code"], "rule_limit")

    def test_6_byte_identical_when_no_check_rules(self):
        """6. 硬性规则第 2 条：没有口径时，judge 结果、/layout、任务详情、skip_confirm、confirm_submit 返回与写库内容逐字节相同。"""
        a = _analysis_multi()
        a_text = json.dumps(a, ensure_ascii=False, default=str)
        prem = {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}

        # 1) judge() 无口径对比
        j1, _ = worker_judge(a_text, prem)
        j2, _ = worker_judge(a_text, prem, {})
        self.assertEqual(json.dumps(j1, sort_keys=True, ensure_ascii=False),
                         json.dumps(j2, sort_keys=True, ensure_ascii=False))
        self.assertNotIn("check_rules", j1)
        for iss in j1["issues"]:
            self.assertNotIn("check_rule_id", iss)
            self.assertNotIn("user_basis", iss)

        # 2) 接口端：同一项目下无口径 vs 新建口径再撤销后，/layout、task_payload、confirm_submit 逐字节一致
        proj = self.c.post("/api/projects", json={"name": "逐字节对照"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="byte1.dwg", tag=b"b1")
        d2 = self._upload(lambda _: _analysis_multi(), project_id=pid, name="byte2.dwg", tag=b"b2")
        t1, t2 = d1["task_id"], d2["task_id"]

        lay1 = self.c.get(f"/api/drawing/check/{t1}/layout").json()
        lay2 = self.c.get(f"/api/drawing/check/{t2}/layout").json()
        self.assertEqual(
            json.dumps({k: v for k, v in lay1.items() if k != "task_id"}, sort_keys=True, ensure_ascii=False),
            json.dumps({k: v for k, v in lay2.items() if k != "task_id"}, sort_keys=True, ensure_ascii=False),
        )
        for rm in lay1["rooms"]:
            self.assertNotIn("check_rule", rm)

        # skip_confirm 无口径时不新增版本，确认状态为 skipped，task_payload 与 version 0 写库一致
        sk1 = self.c.post(f"/api/drawing/check/{t1}/confirm/skip").json()
        self.assertEqual(set(sk1.keys()), {"ok", "confirm"})
        tp1_after_skip = self.c.get(f"/api/drawing/check/{t1}").json()
        self.assertEqual(tp1_after_skip["latest_version"], 0)
        self.assertNotIn("check_rules", tp1_after_skip["result"])

        # confirm_submit 无口径时与不含 check_rules 完全一致
        cfm_payload = {"rooms": [{"object_id": "room-0-src", "confirm": True, "category": "设备/管井"}], "doors": []}
        c2 = self.c.post(f"/api/drawing/check/{t2}/confirm", json=cfm_payload).json()
        self.assertNotIn("saved_rules", c2)
        self.assertNotIn("check_rules", c2["result"])
        # 一键确认（空确认）在无口径时与 version 0 逐条一致
        self.c.post(f"/api/drawing/check/{t2}/confirm", json={"rooms": [], "doors": []})
        t2_v0 = self.c.get(f"/api/drawing/check/{t2}?version=0").json()
        t2_v2 = self.c.get(f"/api/drawing/check/{t2}?version=2").json()
        self.assertEqual(t2_v2["confirm_diff"]["items"] if "confirm_diff" in t2_v2 else t2_v2["result"]["confirm_diff"]["items"], [])
        self.assertEqual(
            json.dumps(t2_v0["result"]["rules"], sort_keys=True, ensure_ascii=False),
            json.dumps(t2_v2["result"]["rules"], sort_keys=True, ensure_ascii=False),
        )
        with store._lock, store._conn() as c:
            vr = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=1", (t2,)).fetchone()
            corr = json.loads(vr["corrections_json"])
            self.assertNotIn("check_rules", corr)


if __name__ == "__main__":
    unittest.main()
