# -*- coding: utf-8 -*-
"""V0.9 门的核对口径单元测试：条件生成、硬排除、户型匹配、冲突、柜体门宽、优先级、无口径逐字节不变、疏散相关门按高可信度、共享协作与模拟评测。"""
import copy
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_door_rules_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, drawing_api, members, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402
if (Path(__file__).resolve().parents[2] / 'eval/drawing_door_rules_eval.py').is_file():
    from eval.drawing_door_rules_eval import build_door_rules_from_labels, match_applied_doors_to_labels  # noqa: E402
else:
    build_door_rules_from_labels = match_applied_doors_to_labels = None
from tests.unit.test_stage4_check_rules import _dwg, _fake_child_for, _sq, _wait  # noqa: E402


def _login_user(c, username=None):
    u = username or f"du_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"], u


def _door_analysis():
    """构造含以下场景的图纸：
    - 户 U01（1室1厅1厨1卫）：
      - 确定卧室 room-u1-bed，门 d-u1-out 连接 room-u1-bed 与 None（no_room），宽 900 mm；
      - 同一户型 U02（1室1厅1厨1卫）：确定卧室 room-u2-bed，门 d-u2-out 连接 room-u2-bed 与 None（no_room），宽 950 mm；
      - 不同户型 U03（2室1厅1厨1卫）：确定卧室 room-u3-bed，门 d-u3-out 连接 room-u3-bed 与 None（no_room），宽 900 mm；
      - U01 门 d-u1-cab 连接 room-u1-bed 与 None（no_room），宽 700 mm（用于柜体宽度测试）；
      - U01 门 d-u1-wide 连接 room-u1-bed 与 None（no_room），宽 1200 mm（大于柜体源门宽 700 mm）；
      - 两侧均确定门 d-u1-sure（room-u1-bed ↔ 室外）；
      - 低可信度房间门：U01 门 d-u1-low 连接 room-u1-liv 与 room-u1-stor（卧室，可信度低）；U02 同条件门 d-u2-low；
      - 未识别房间门（公共区域，不在户里）：走道 room-pub-cor（公共走道，高）↔ room-pub-unk（未识别，低）d-pub-unk；
      - 疏散门（不在户里）：楼梯间 room-pub-stair（高）↔ None d-evac-out（750 mm）。
    """
    rooms = [
        # U01（1室1厅1厨1卫）
        {"id": "V01-R001", "object_id": "room-u1-bed", "kind": "房间", "name": "卧室", "names": ["卧室"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 10.5, "unit": "U01", "outline": _sq(0, 0, 3500, 3000), "doors": ["d-u1-out", "d-u1-cab", "d-u1-wide", "d-u1-sure"]},
        {"id": "V01-R002", "object_id": "room-u1-liv", "kind": "房间", "name": "客厅", "names": ["客厅"],
         "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高", "name_status": "确定",
         "area_m2": 18.0, "unit": "U01", "outline": _sq(3500, 0, 4500, 4000), "doors": ["d-u1-low"]},
        {"id": "V01-R003", "object_id": "room-u1-kit", "kind": "房间", "name": "厨房", "names": ["厨房"],
         "category": "厨房", "categories": ["厨房"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.5, "unit": "U01", "outline": _sq(8000, 0, 2200, 2500), "doors": []},
        {"id": "V01-R004", "object_id": "room-u1-bath", "kind": "房间", "name": "卫生间", "names": ["卫生间"],
         "category": "卫生间", "categories": ["卫生间"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.0, "unit": "U01", "outline": _sq(10200, 0, 2000, 2000), "doors": []},
        {"id": "V01-R005", "object_id": "room-u1-stor", "kind": "房间", "name": "衣帽间", "names": ["衣帽间"],
         "category": "储物间", "categories": ["储物间"], "confidence": "低", "name_status": "需核对",
         "area_m2": 3.5, "unit": "U01", "outline": _sq(3500, 4000, 2000, 1750), "doors": ["d-u1-low"]},
        # U02（与 U01 同户型：1室1厅1厨1卫1储）
        {"id": "V01-R011", "object_id": "room-u2-bed", "kind": "房间", "name": "卧室", "names": ["卧室"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 10.8, "unit": "U02", "outline": _sq(20000, 0, 3600, 3000), "doors": ["d-u2-out"]},
        {"id": "V01-R012", "object_id": "room-u2-liv", "kind": "房间", "name": "起居室", "names": ["起居室"],
         "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高", "name_status": "确定",
         "area_m2": 19.0, "unit": "U02", "outline": _sq(23600, 0, 4500, 4200), "doors": ["d-u2-low"]},
        {"id": "V01-R013", "object_id": "room-u2-kit", "kind": "房间", "name": "厨房", "names": ["厨房"],
         "category": "厨房", "categories": ["厨房"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.5, "unit": "U02", "outline": _sq(28100, 0, 2200, 2500), "doors": []},
        {"id": "V01-R014", "object_id": "room-u2-bath", "kind": "房间", "name": "卫生间", "names": ["卫生间"],
         "category": "卫生间", "categories": ["卫生间"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.2, "unit": "U02", "outline": _sq(30300, 0, 2000, 2100), "doors": []},
        {"id": "V01-R015", "object_id": "room-u2-stor", "kind": "房间", "name": "储藏", "names": ["储藏"],
         "category": "储物间", "categories": ["储物间"], "confidence": "低", "name_status": "需核对",
         "area_m2": 3.2, "unit": "U02", "outline": _sq(23600, 4200, 2000, 1600), "doors": ["d-u2-low"]},
        # U03（不同户型：2室1厅1厨1卫）
        {"id": "V01-R021", "object_id": "room-u3-bed", "kind": "房间", "name": "主卧", "names": ["主卧"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 12.0, "unit": "U03", "outline": _sq(40000, 0, 4000, 3000), "doors": ["d-u3-out"]},
        {"id": "V01-R022", "object_id": "room-u3-bed2", "kind": "房间", "name": "次卧", "names": ["次卧"],
         "category": "卧室", "categories": ["卧室"], "confidence": "高", "name_status": "确定",
         "area_m2": 9.5, "unit": "U03", "outline": _sq(44000, 0, 3000, 3167), "doors": []},
        {"id": "V01-R023", "object_id": "room-u3-liv", "kind": "房间", "name": "客厅", "names": ["客厅"],
         "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高", "name_status": "确定",
         "area_m2": 20.0, "unit": "U03", "outline": _sq(47000, 0, 5000, 4000), "doors": []},
        {"id": "V01-R024", "object_id": "room-u3-kit", "kind": "房间", "name": "厨房", "names": ["厨房"],
         "category": "厨房", "categories": ["厨房"], "confidence": "高", "name_status": "确定",
         "area_m2": 5.5, "unit": "U03", "outline": _sq(52000, 0, 2200, 2500), "doors": []},
        {"id": "V01-R025", "object_id": "room-u3-bath", "kind": "房间", "name": "卫生间", "names": ["卫生间"],
         "category": "卫生间", "categories": ["卫生间"], "confidence": "高", "name_status": "确定",
         "area_m2": 4.2, "unit": "U03", "outline": _sq(54200, 0, 2000, 2100), "doors": []},
        # 公共部分（不在户里）
        {"id": "V01-R030", "object_id": "room-pub-cor", "kind": "房间", "name": "公共走道", "names": ["公共走道"],
         "category": "公共走道", "categories": ["公共走道"], "confidence": "高", "name_status": "确定",
         "area_m2": 14.0, "unit": None, "outline": _sq(0, 8000, 7000, 2000), "doors": ["d-pub-unk", "d-evac-out"]},
        {"id": "V01-R031", "object_id": "room-pub-unk", "kind": "房间", "name": None, "names": [],
         "category": None, "categories": [], "confidence": "低", "name_status": "未识别",
         "area_m2": 1.2, "unit": None, "outline": _sq(7000, 8000, 1200, 1000), "doors": ["d-pub-unk"]},
        {"id": "V01-R032", "object_id": "room-pub-stair", "kind": "楼梯间", "name": "楼梯间", "names": ["楼梯间"],
         "category": "楼梯间", "categories": ["楼梯间"], "confidence": "高", "name_status": "确定",
         "area_m2": 12.0, "unit": None, "outline": _sq(0, 10500, 4000, 3000), "doors": ["d-evac-out"]},
    ]
    p_doors = [
        {"id": "d-u1-out", "x": 1500, "y": 0, "width_mm": 900, "side_pts": [[1500, 200], [1500, -200]],
         "sides": [{"room": "V01-R001", "name": "卧室", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-u1-cab", "x": 2500, "y": 0, "width_mm": 700, "side_pts": [[2500, 200], [2500, -200]],
         "sides": [{"room": "V01-R001", "name": "卧室", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-u1-wide", "x": 3000, "y": 0, "width_mm": 1200, "side_pts": [[3000, 200], [3000, -200]],
         "sides": [{"room": "V01-R001", "name": "卧室", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-u1-sure", "x": 500, "y": 0, "width_mm": 900, "side_pts": [[500, 200], [500, -200]],
         "sides": [{"room": "V01-R001", "name": "卧室", "category": "卧室", "confidence": "高"},
                   {"room": "室外", "name": "室外", "category": "室外", "confidence": "高"}]},
        {"id": "d-u1-low", "x": 4500, "y": 4000, "width_mm": 800, "side_pts": [[4500, 3800], [4500, 4200]],
         "sides": [{"room": "V01-R002", "name": "客厅", "category": "起居室/客厅", "confidence": "高"},
                   {"room": "V01-R005", "name": "衣帽间", "category": "储物间", "confidence": "低"}]},
        {"id": "d-u2-out", "x": 21500, "y": 0, "width_mm": 950, "side_pts": [[21500, 200], [21500, -200]],
         "sides": [{"room": "V01-R011", "name": "卧室", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-u2-low", "x": 24500, "y": 4200, "width_mm": 800, "side_pts": [[24500, 4000], [24500, 4400]],
         "sides": [{"room": "V01-R012", "name": "起居室", "category": "起居室/客厅", "confidence": "高"},
                   {"room": "V01-R015", "name": "储藏", "category": "储物间", "confidence": "低"}]},
        {"id": "d-u3-out", "x": 41500, "y": 0, "width_mm": 900, "side_pts": [[41500, 200], [41500, -200]],
         "sides": [{"room": "V01-R021", "name": "主卧", "category": "卧室", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-pub-unk", "x": 7000, "y": 8500, "width_mm": 750, "side_pts": [[6800, 8500], [7200, 8500]],
         "sides": [{"room": "V01-R030", "name": "公共走道", "category": "公共走道", "confidence": "高"},
                   {"room": "V01-R031", "name": None, "category": None, "confidence": "低"}]},
        {"id": "d-evac-out", "x": 2000, "y": 13500, "width_mm": 750, "side_pts": [[2000, 13300], [2000, 13700]],
         "sides": [{"room": "V01-R032", "name": "楼梯间", "category": "楼梯间", "confidence": "高"},
                   {"room": None, "name": None, "category": None, "confidence": "低"}]},
    ]
    raw_doors = []
    for pd in p_doors:
        raw_doors.append({
            "object_id": pd["id"], "kind": "单扇平开", "width_mm": pd["width_mm"], "code": None, "notes": [],
            "location": {"view": "标准层平面图", "floors": [1], "rooms": pd["id"], "text": f"标准层平面图 / {pd['id']}", "x": pd["x"], "y": pd["y"]},
        })
    units = [
        {"id": "U01", "object_id": "unit-0-u1", "rooms": ["V01-R001", "V01-R002", "V01-R003", "V01-R004", "V01-R005"], "reliable": False, "reliable_basis": "有门一侧未识别", "entry_doors": [{"to": "公共走道"}]},
        {"id": "U02", "object_id": "unit-0-u2", "rooms": ["V01-R011", "V01-R012", "V01-R013", "V01-R014", "V01-R015"], "reliable": False, "reliable_basis": "有门一侧未识别", "entry_doors": [{"to": "公共走道"}]},
        {"id": "U03", "object_id": "unit-0-u3", "rooms": ["V01-R021", "V01-R022", "V01-R023", "V01-R024", "V01-R025"], "reliable": False, "reliable_basis": "有门一侧未识别", "entry_doors": [{"to": "公共走道"}]},
    ]
    return {
        "whole": {"status": "完成"},
        "plan": {"status": "完成", "views": [{"index": 0, "title": "标准层平面图", "floors": [1], "status": "可处理", "box": [0, -2000, 60000, 16000],
                                              "rooms": rooms, "doors": p_doors, "units": units, "cabinets": [], "area_outlines": []}]},
        "doors": {"doors": raw_doors, "stats": {}},
        "windows": {"windows": [], "stats": {}},
        "levels": {"levels": [], "storey_heights": {}},
        "tables": {"door_window": [], "area": []},
        "egress": {"status": "完成", "height": {"value_m": 24.0, "source": "文字", "basis": "图中文字"},
                   "views": [{
                       "index": 0, "title": "标准层平面图", "floors": [1], "ground": True,
                       "units": [], "spaces": [{"id": "V01-R030", "category": "公共走道", "name": "公共走道", "confidence": "高", "outline": _sq(0, 8000, 7000, 2000)},
                                               {"id": "V01-R032", "category": "楼梯间", "name": "楼梯间", "confidence": "高", "outline": _sq(0, 10500, 4000, 3000)}],
                       "stairs": [{"id": "V01-R032", "doors": ["d-evac-out"]}],
                       "antechambers": [], "paths": [], "exits": [], "unit_doors": [],
                       "door_swings": [{"door": "d-evac-out", "kind": "楼梯间门", "direction": "朝疏散方向", "opens_to": "室外", "opens_to_name": "室外", "want": "室外", "want_name": "室外", "x": 2000, "y": 13500}],
                       "outdoor_doors": [{"door": "d-evac-out", "room": "V01-R032", "via": "楼梯间", "room_name": "楼梯间", "width_mm": 750, "x": 2000, "y": 13500}],
                   }]},
    }


def _other_drawing_analysis():
    """第二份图纸：只有 U01（1室1厅1厨1卫1储）的一扇门 d-other-out，验证跨图纸推广与公共门不误套。"""
    a = copy.deepcopy(_door_analysis())
    v = a["plan"]["views"][0]
    v["rooms"] = [r for r in v["rooms"] if r.get("unit") in ("U01", None)]
    for d in v["doors"]:
        if d["id"] == "d-u1-out":
            d["id"] = "d-other-out"
    v["doors"] = [d for d in v["doors"] if d["id"] in ("d-other-out", "d-pub-unk")]
    a["doors"]["doors"] = [
        {"object_id": "d-other-out", "kind": "单扇平开", "width_mm": 900, "code": None, "notes": [],
         "location": {"view": "标准层平面图", "floors": [1], "rooms": "d-other-out", "text": "标准层平面图 / d-other-out", "x": 1500, "y": 0}},
        {"object_id": "d-pub-unk", "kind": "单扇平开", "width_mm": 750, "code": None, "notes": [],
         "location": {"view": "标准层平面图", "floors": [1], "rooms": "d-pub-unk", "text": "标准层平面图 / d-pub-unk", "x": 7000, "y": 8500}},
    ]
    v["units"] = [v["units"][0]]
    return a


class TestDoorCheckRules(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.uid, self.uname = _login_user(self.c)

    def _upload(self, factory, project_id=None, name="door.dwg", tag=b"dr", client=None):
        cl = client or self.c
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            data = {"premise_json": json.dumps({"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}, ensure_ascii=False)}
            if project_id:
                data["project_id"] = project_id
            r = cl.post("/api/drawing/check", files={"file": (name, _dwg(tag))}, data=data)
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(cl, r.json()["task_id"])

    def test_1_conditions_opens_to_excluded_and_validation_422(self):
        """1. 条件生成（不含 opens_to）、各类 422 校验（具体房间 / 两侧确定 / 改边界 / 结果页 Ⓔ 禁止 / 确认 422 不写库）。"""
        proj = self.c.post("/api/projects", json={"name": "门口径校验"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _door_analysis(), project_id=pid, name="1号楼.dwg", tag=b"d1")
        tid = d1["task_id"]

        # 1) 预览（含 opens_to）：条件不含开向、含确定侧类别/不确定方式/户型
        pv = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "door", "object_id": "d-u1-out", "sides": ["room-u1-bed", "室外"], "scope": "project",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["kind"], "door")
        self.assertEqual(pvd["target"], "室外")
        self.assertEqual(pvd["conditions"]["determined_category"], "卧室")
        self.assertEqual(pvd["conditions"]["uncertain_mode"], "no_room")
        self.assertTrue(pvd["conditions"]["in_unit"])
        self.assertNotIn("opens_to", pvd["conditions"])
        # 同户型 U02 卧室门（d-u2-out）、d-u1-cab、d-u1-wide 均同条件命中；U03 不同户型不命中
        applied_ids = {x["door_object_id"] for x in pvd["applied"]}
        self.assertIn("d-u2-out", applied_ids)
        self.assertNotIn("d-u3-out", applied_ids)
        na_reasons = {x["door_object_id"]: x["reason"] for x in pvd["not_applied"]}
        self.assertIn("不在同一户型", na_reasons["d-u3-out"])
        self.assertIn("已确定", na_reasons["d-u1-sure"])

        # 2) 不能把具体其他房间记为门口径（即使候选里有）
        bad_spec = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "door", "object_id": "d-u1-out", "sides": ["room-u1-bed", "room-u1-liv"],
        })
        self.assertEqual(bad_spec.status_code, 422)

        # 3) 两侧都已确定的门（d-u1-sure）不能记为口径
        bad_det = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "door", "object_id": "d-u1-sure", "sides": ["room-u1-bed", "室外"],
        })
        self.assertEqual(bad_det.status_code, 422)

        # 4) 结果页 Ⓔ 单条接口不允许建门口径
        bad_e = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "door", "object_id": "d-u1-out", "category": "室外",
        })
        self.assertEqual(bad_e.status_code, 422)

        # 5) 确认页连带 422 错误提交（另一扇门两侧无效）时，门口径不入库
        r_fail = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [],
            "doors": [
                {"object_id": "d-u1-out", "sides": ["room-u1-bed", "室外"], "opens_to": "room-u1-bed"},
                {"object_id": "d-u2-out", "sides": ["室外", "室外"]},
            ],
            "rules": [{"kind": "door", "object_id": "d-u1-out", "scope": "project"}],
        })
        self.assertEqual(r_fail.status_code, 422)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/check-rules").json()["total"], 0)

    def test_2_matching_cabinet_width_uncertain_modes_and_recognized_room(self):
        """2. 柜体门宽上限、三种不确定方式区分、"识别房间"高可信度判定（R4 & R11）。"""
        proj = self.c.post("/api/projects", json={"name": "门口径条件"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _door_analysis(), project_id=pid, name="1号楼.dwg", tag=b"d2")
        tid = d1["task_id"]

        # 保存两条口径：
        # (a) d-u1-cab (700 mm) → 柜体（要求 <= 700 mm：d-u1-out 900mm 与 d-u1-wide 1200mm 不应套用）
        # (b) d-u1-low (客厅 ↔ 衣帽间[低]) → 识别房间（同户型 d-u2-low 起居室 ↔ 储藏[低] 也应命中）
        r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [],
            "doors": [
                {"object_id": "d-u1-cab", "sides": ["room-u1-bed", "柜体"]},
                {"object_id": "d-u1-low", "sides": ["room-u1-liv", "room-u1-stor"]},
            ],
            "rules": [
                {"kind": "door", "object_id": "d-u1-cab", "scope": "project"},
                {"kind": "door", "object_id": "d-u1-low", "scope": "project"},
            ],
        })
        self.assertEqual(r.status_code, 200, r.text)
        res = r.json()["result"]
        cr = res["check_rules"]
        applied_by_oid = {x["door_object_id"]: x for x in cr["applied_items"]}
        self.assertNotIn("d-u1-wide", applied_by_oid)
        self.assertNotIn("d-u1-out", applied_by_oid)
        self.assertIn("d-u2-low", applied_by_oid)
        self.assertEqual(applied_by_oid["d-u2-low"]["category"], "识别房间")
        na_by_oid = {(x["rule_id"], x["door_object_id"]): x["reason"] for x in cr["not_applied_items"]}
        cab_rid = next(x["rule_id"] for x in cr["rules"] if x["category"] == "柜体")
        self.assertIn("超出上限", na_by_oid[(cab_rid, "d-u1-wide")])

        # R4 对 d-u2-low 应高可信度正常判定（门宽 800mm -> 户内门：卧室/储藏 ≥ 700/800mm -> PASS 且注明口径）
        r4_u2_low = next(it for ru in res["rules"] if ru["id"] == "R4" for it in ru["items"] if it.get("object_id") == "d-u2-low")
        self.assertEqual(r4_u2_low["user_basis"], "核对口径")
        self.assertIn("门两侧按你在「", r4_u2_low["finding"])
        self.assertNotIn("门一侧房间为推测", r4_u2_low["finding"])

        # 确认 d-pub-unk（不在户里，unrecognized_room -> 识别房间，因连接公共走道需 mock rebuild）不套到户内门
        def _rb_pub(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            a_new = _door_analysis()
            Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "result": worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)[0]}
        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=_rb_pub):
            r_pub = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [],
                "doors": [{"object_id": "d-pub-unk", "sides": ["room-pub-cor", "room-pub-unk"]}],
                "rules": [{"kind": "door", "object_id": "d-pub-unk", "scope": "project"}],
            })
        self.assertEqual(r_pub.status_code, 200, r_pub.text)
        pub_rule = r_pub.json()["saved_rules"][0]
        pub_rid = pub_rule["rule_id"]
        places_pub = self.c.get(f"/api/drawing/check-rules/{pub_rid}/places").json()
        self.assertEqual(places_pub["applied"], [])  # 源门已逐个确认，优先按你的确认
        na_pub = {x["door_object_id"]: x["reason"] for x in places_pub["not_applied"]}
        self.assertIn("不符合口径条件", na_pub["d-u1-out"])
        # 公共部分门不套用到户内同条件门（即使确定侧与不确定方式都相同）
        a_in = _door_analysis()
        a_in["plan"]["views"][0]["rooms"].append(
            {"id": "V01-R039", "object_id": "room-u1-cor", "kind": "房间", "name": "公共走道", "names": ["公共走道"],
             "category": "公共走道", "categories": ["公共走道"], "confidence": "高", "name_status": "确定",
             "area_m2": 5.0, "unit": "U01", "outline": _sq(0, 4000, 2000, 2500), "doors": ["d-u1-publike"]}
        )
        a_in["plan"]["views"][0]["units"][0]["rooms"].append("V01-R039")
        a_in["plan"]["views"][0]["doors"].append(
            {"id": "d-u1-publike", "x": 2000, "y": 4000, "width_mm": 800, "side_pts": [[1800, 4000], [2200, 4000]],
             "sides": [{"room": "V01-R039", "name": "公共走道", "category": "公共走道", "confidence": "高"},
                       {"room": "V01-R031", "name": None, "category": None, "confidence": "低"}]}
        )
        ev_unit = check_rules.evaluate_rules_for_analysis([pub_rule], {}, a_in, a_in, "s_unit")
        self.assertNotIn("d-u1-publike", ev_unit.get("door_applied_map") or {})
        self.assertIn("在户内", {x["door_object_id"]: x["reason"] for x in ev_unit["not_applied_items"]}["d-u1-publike"])
        # 同条件未确认的公共未识别房间门 d-pub-unk 在未逐个确认的同条件图纸上应命中口径
        d_pub_other = self._upload(lambda _: _other_drawing_analysis(), project_id=pid, name="公区楼.dwg", tag=b"pb")
        places_pub2 = self.c.get(f"/api/drawing/check-rules/{pub_rid}/places").json()
        self.assertEqual([x["door_object_id"] for x in places_pub2["applied"]], ["d-pub-unk"])

        # 改过边界的房间相邻门不套用（硬排除）
        a_bedit = _door_analysis()
        a_bedit["plan"]["views"][0]["rooms"][5]["boundary_edit"] = {"kind": "adjust", "orig_area_m2": 10.8, "area_m2": 11.2}
        ev_edit = check_rules.evaluate_rules_for_analysis([r_pub.json()["saved_rules"][0]], {}, a_bedit, a_bedit, "s_ed")
        self.assertNotIn("d-u2-out", ev_edit.get("door_applied_map") or {})

    def test_3_hard_exclusions_conflict_and_priority(self):
        """3. 硬排除（用户逐个确认优先、冲突不套用、改边界、单处排除）与优先顺序。"""
        proj = self.c.post("/api/projects", json={"name": "门口径排除与冲突"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _door_analysis(), project_id=pid, name="1号楼.dwg", tag=b"d3")
        tid1 = d1["task_id"]

        # 1) 在 d1 上给出 d-u1-out → 室外
        c1 = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [],
            "doors": [{"object_id": "d-u1-out", "sides": ["room-u1-bed", "室外"]}],
            "rules": [{"kind": "door", "object_id": "d-u1-out", "scope": "project"}],
        })
        self.assertEqual(c1.status_code, 200)
        rid_out = c1.json()["saved_rules"][0]["rule_id"]

        # 2) 再在 d-u1-cab 上给出冲突口径 → 阳台/平台（同一户型、同一确定侧卧室、同一 no_room）
        c2 = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [],
            "doors": [{"object_id": "d-u1-cab", "sides": ["room-u1-bed", "阳台/平台"]}],
            "rules": [{"kind": "door", "object_id": "d-u1-cab", "scope": "project"}],
        })
        self.assertEqual(c2.status_code, 200)
        cr2 = c2.json()["result"]["check_rules"]
        # d-u2-out 同时命中 室外 与 阳台/平台 → 冲突，不套用
        self.assertEqual(len(cr2["conflicts"]), 3)  # d-u1-wide, d-u2-out 等均冲突（d-u1-out/cab 已被用户逐个确认）
        self.assertIn("d-u2-out", {x["door_object_id"] for x in cr2["conflicts"]})
        self.assertNotIn("d-u2-out", {x["door_object_id"] for x in cr2["applied_items"]})

        # 停用第 2 条（阳台/平台）后，d-u2-out 恢复套用 室外
        rid_bal = c2.json()["saved_rules"][0]["rule_id"]
        self.c.patch(f"/api/drawing/check-rules/{rid_bal}", json={"status": "paused"})

        # 上传第 2 份图纸 d2：待确认时 /layout 标出 d-other-out 命中门口径
        d2 = self._upload(lambda _: _other_drawing_analysis(), project_id=pid, name="2号楼.dwg", tag=b"d4")
        tid2 = d2["task_id"]
        lay2 = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        dm2 = next(d for d in lay2["doors"] if d["object_id"] == "d-other-out")
        self.assertEqual(dm2["check_rule"]["rule_id"], rid_out)
        self.assertFalse(dm2["uncertain"])
        self.assertTrue(dm2["recognized_uncertain"])

        # 跳过确认：version 0 保留为原始识别，另生成 核对口径（第 1 次）
        sk = self.c.post(f"/api/drawing/check/{tid2}/confirm/skip")
        self.assertEqual(sk.status_code, 200)
        d2_v0 = self.c.get(f"/api/drawing/check/{tid2}?version=0").json()
        d2_v1 = self.c.get(f"/api/drawing/check/{tid2}").json()
        self.assertEqual(d2_v0["result"]["version_kind"], "原始识别")
        self.assertNotIn("check_rules", d2_v0["result"])
        self.assertEqual(d2_v1["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(d2_v1["result"]["check_rules"]["applied_count"], 1)

        # 单处排除 → 不套用；取消排除 → 恢复
        ex = self.c.post(f"/api/drawing/check-rules/{rid_out}/exclude", json={"task_id": tid2, "object_id": "d-other-out"})
        self.assertEqual(ex.status_code, 200)
        self.assertEqual(ex.json()["task"]["result"]["check_rules"]["applied_count"], 0)
        unex = self.c.post(f"/api/drawing/check-rules/{rid_out}/unexclude", json={"task_id": tid2, "object_id": "d-other-out"})
        self.assertEqual(unex.status_code, 200)
        self.assertEqual(unex.json()["task"]["result"]["check_rules"]["applied_count"], 1)

        # 用户逐个确认覆盖口径（优先级 用户逐个确认 > 门口径）
        cf_ov = self.c.post(f"/api/drawing/check/{tid2}/confirm", json={
            "rooms": [], "doors": [{"object_id": "d-other-out", "sides": ["room-u1-bed", "阳台/平台"]}],
        })
        self.assertEqual(cf_ov.status_code, 200)
        r4_ov = next(it for ru in cf_ov.json()["result"]["rules"] if ru["id"] == "R4" for it in ru["items"] if it.get("object_id") == "d-other-out")
        self.assertEqual(r4_ov["user_basis"], "门的两侧")
        self.assertIn("阳台门", r4_ov["finding"])

    def test_4_evacuation_doors_high_confidence_and_collab(self):
        """4. 疏散相关门（V0.9 第四节）按高可信度判定（R4 / R15 / R16）、共享项目权限与人称改写。"""
        proj = self.c.post("/api/projects", json={"name": "疏散门与协作"}).json()
        pid = proj["id"]
        uid_b, uname_b = _login_user(TestClient(app), "member_b")
        c_b = TestClient(app)
        c_b.post("/api/auth/login", json={"username": uname_b, "password": "test-pass-123"})
        self.c.post(f"/api/projects/{pid}/members", json={"username": uname_b})

        # 由 A 上传 d1，确认疏散门 d-evac-out（楼梯间 ↔ 室外，750 mm）并记为口径
        d1 = self._upload(lambda _: _door_analysis(), project_id=pid, name="A楼.dwg", tag=b"e1")
        tid1 = d1["task_id"]
        with mock.patch.object(drawing_api, "run_rebuild_in_child", return_value={"ok": True, "result": worker_judge(json.dumps(_door_analysis(), ensure_ascii=False), {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"})[0]}) as _:
            # 先写 analysis_v1 供 rebuild 使用
            def _rb(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
                a_new = _door_analysis()
                Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
                return {"ok": True, "result": worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)[0]}
            with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=_rb):
                c_res = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
                    "rooms": [],
                    "doors": [{"object_id": "d-evac-out", "sides": ["room-pub-stair", "室外"]}],
                    "rules": [{"kind": "door", "object_id": "d-evac-out", "scope": "project"}],
                })
        self.assertEqual(c_res.status_code, 200, c_res.text)
        rid_evac = c_res.json()["saved_rules"][0]["rule_id"]

        # 上传同构图纸 d2，跳过确认让口径直接套用到疏散门 d-evac-out：应触发与 /confirm 相同的子进程重建并保存 analysis_v1.json（不计 recheck_count）
        d2 = self._upload(lambda _: _door_analysis(), project_id=pid, name="B楼.dwg", tag=b"e2", client=c_b)
        tid2 = d2["task_id"]
        rb_calls = []

        def _rb_skip(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            rb_calls.append({"dwg_path": str(dwg_path), "overrides": overrides})
            a_new = _door_analysis()
            # 模拟重建后平面模型已按 overrides 写入楼梯间 <-> 室外，且疏散门在门两侧基础上完成重算
            for vw in a_new["plan"]["views"]:
                for dd in vw["doors"]:
                    if dd["id"] == "d-evac-out":
                        dd["sides"] = [
                            {"room": "V01-R032", "name": "楼梯间", "category": "楼梯间", "confidence": "高"},
                            {"room": "室外", "name": "室外", "category": "室外", "confidence": "高"},
                        ]
            Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "result": worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)[0]}

        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=_rb_skip):
            sk2 = c_b.post(f"/api/drawing/check/{tid2}/confirm/skip")
        self.assertEqual(sk2.status_code, 200, sk2.text)
        self.assertEqual(len(rb_calls), 1)
        self.assertIn("d-evac-out", rb_calls[0]["overrides"]["views"]["0"]["doors"])
        self.assertEqual(rb_calls[0]["overrides"]["views"]["0"]["doors"]["d-evac-out"]["sides"], ["V01-R032", "室外"])
        self.assertTrue((drawing_api._task_dir(tid2) / "analysis_v1.json").exists())
        d2_task = c_b.get(f"/api/drawing/check/{tid2}").json()
        self.assertEqual(d2_task.get("recheck_count", 0), 0)
        res_b = d2_task["result"]

        # R4 疏散门（750 < 1100 公共出入口外门）直接按高可信度判问题且注明 A 给出
        r4_ev = next(it for ru in res_b["rules"] if ru["id"] == "R4" for it in ru["items"] if it.get("object_id") == "d-evac-out")
        self.assertEqual(r4_ev["status"], "问题")
        self.assertEqual(r4_ev["user_basis"], "核对口径")
        self.assertIn(f"门两侧按 {self.uname} 在「", r4_ev["finding"])

        # R16 首层疏散外门（750 < 1100）同样带门口径注明
        r16_ev = next(it for ru in res_b["rules"] if ru["id"] == "R16" for it in ru["items"] if it.get("object_id") == "r16-d-evac-out")
        self.assertEqual(r16_ev["status"], "问题")
        self.assertEqual(r16_ev["user_basis"], "核对口径")
        self.assertIn("门两侧按", r16_ev["finding"])

        # 共享项目权限：B 可以查看，但不能撤销 A 给的口径（403）
        plist_b = c_b.get(f"/api/projects/{pid}/check-rules").json()
        self.assertEqual(plist_b["total"], 1)
        self.assertEqual(plist_b["rules"][0]["given_by"]["uid"], self.uid)
        self.assertEqual(c_b.delete(f"/api/drawing/check-rules/{rid_evac}").status_code, 403)
        # A 撤销后疏散门口径恢复原识别，不触发子进程重建且生成回到原判定的新版本
        with mock.patch.object(drawing_api, "run_rebuild_in_child") as rb_del:
            self.assertEqual(self.c.delete(f"/api/drawing/check-rules/{rid_evac}").status_code, 200)
            rb_del.assert_not_called()
        d2_after_del = c_b.get(f"/api/drawing/check/{tid2}").json()
        self.assertFalse((drawing_api._task_dir(tid2) / f"analysis_v{d2_after_del['latest_version']}.json").exists())
        self.assertEqual(d2_after_del.get("recheck_count", 0), 0)

    def test_7_evac_door_rule_triggers_rebuild_while_nonevac_uses_fast_path(self):
        """7. 疏散相关门口径在重判 / 单处排除 / confirm_submit 命中时触发重建，非疏散门口径走快速路径不重建。"""
        proj = self.c.post("/api/projects", json={"name": "疏散门重建快速路径对照"}).json()
        pid = proj["id"]
        d1 = self._upload(lambda _: _door_analysis(), project_id=pid, name="1号.dwg", tag=b"rb1")
        d2 = self._upload(lambda _: _door_analysis(), project_id=pid, name="2号.dwg", tag=b"rb2")
        tid1, tid2 = d1["task_id"], d2["task_id"]

        # d2 先跳过确认（此时尚无口径）
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid2}/confirm/skip").status_code, 200)

        # 1) 非疏散门口径（d-u1-out -> 室外）：confirm_submit 与联动重判 d2 均不触发 run_rebuild_in_child
        with mock.patch.object(drawing_api, "run_rebuild_in_child") as rb_nonevac:
            c_non = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
                "rooms": [],
                "doors": [{"object_id": "d-u1-out", "sides": ["room-u1-bed", "室外"]}],
                "rules": [{"kind": "door", "object_id": "d-u1-out", "scope": "project"}],
            })
            self.assertEqual(c_non.status_code, 200, c_non.text)
            rb_nonevac.assert_not_called()
        self.assertFalse((drawing_api._task_dir(tid2) / "analysis_v1.json").exists())

        # 2) d1 仅确认非疏散门并保存疏散门口径（在 d1 上命中 d-evac-out，也在 d2 联动命中 d-evac-out）：
        #    confirm_submit 时即使用户仅确认了非疏散门 d-u1-cab，因 saved rule 或现有疏散门命中 d-evac-out 也须触发重建；
        #    单处排除 d2 上的 d-evac-out 退回 version 0，取消排除再次触发重建，均不计 recheck_count。
        rb_calls = []

        def _rb(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            rb_calls.append({"dwg_path": str(dwg_path), "overrides": overrides})
            a_new = _door_analysis()
            Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "result": worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)[0]}

        d3 = self._upload(lambda _: _door_analysis(), project_id=pid, name="3号.dwg", tag=b"rb3")
        tid3 = d3["task_id"]
        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=_rb):
            c_evac = self.c.post(f"/api/drawing/check/{tid3}/confirm", json={
                "rooms": [],
                "doors": [{"object_id": "d-evac-out", "sides": ["room-pub-stair", "室外"]}],
                "rules": [{"kind": "door", "object_id": "d-evac-out", "scope": "project"}],
            })
        self.assertEqual(c_evac.status_code, 200, c_evac.text)
        rid_ev = c_evac.json()["saved_rules"][0]["rule_id"]
        # d3 自身重建 1 次 + d1（已 confirmed）联动重建 1 次 + d2（已 skipped）联动重建 1 次
        self.assertGreaterEqual(len(rb_calls), 3)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid2}").json().get("recheck_count", 0), 0)

        # 单处排除 d2 的 d-evac-out：恢复未确认疏散门，不重启子进程，不写该版 analysis_v{n}.json
        with mock.patch.object(drawing_api, "run_rebuild_in_child") as rb_ex:
            ex = self.c.post(f"/api/drawing/check-rules/{rid_ev}/exclude", json={"task_id": tid2, "object_id": "d-evac-out"})
            self.assertEqual(ex.status_code, 200, ex.text)
            rb_ex.assert_not_called()
        v_ex = ex.json()["task"]["latest_version"]
        self.assertFalse((drawing_api._task_dir(tid2) / f"analysis_v{v_ex}.json").exists())

        # 取消排除 d2 的 d-evac-out：再次命中疏散门，触发子进程重建并生成该版 analysis_v{n}.json（不计 recheck_count）
        rb_calls.clear()
        with mock.patch.object(drawing_api, "run_rebuild_in_child", side_effect=_rb):
            unex = self.c.post(f"/api/drawing/check-rules/{rid_ev}/unexclude", json={"task_id": tid2, "object_id": "d-evac-out"})
            self.assertEqual(unex.status_code, 200, unex.text)
        self.assertEqual(len(rb_calls), 1)
        v_unex = unex.json()["task"]["latest_version"]
        self.assertTrue((drawing_api._task_dir(tid2) / f"analysis_v{v_unex}.json").exists())
        self.assertEqual(unex.json()["task"].get("recheck_count", 0), 0)

    def test_5_byte_identical_when_no_door_rules(self):
        """5. 没有门口径时：judge、/layout、confirm_submit 返回与不传门口径完全逐字节一致。"""
        a = _door_analysis()
        a_text = json.dumps(a, ensure_ascii=False, default=str)
        prem = {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}
        j1, _ = worker_judge(a_text, prem)
        j2, _ = worker_judge(a_text, prem, {"premise": {}, "building": {}, "objects": {}})
        self.assertEqual(json.dumps(j1, sort_keys=True, ensure_ascii=False),
                         json.dumps(j2, sort_keys=True, ensure_ascii=False))
        for ru in j1["rules"]:
            for it in ru["items"]:
                self.assertNotIn("check_rule_id", it)

    @unittest.skipIf(build_door_rules_from_labels is None, '公开副本不含图纸评测脚本')
    def test_6_simulated_door_eval_helpers(self):
        """6. 模拟门口径评测辅助函数：生成与真值核对（0 误套 & 错误通过校验）。"""
        orig_a = _door_analysis()
        label_index = {
            "door_rows": [{
                "编号": "D001", "原图": "D1", "识别的两侧": "卧室（V01-R001） ↔ 未识别",
                "连接的房间1": "卧室（V01-R001）", "连接的房间2": "室外",
                "object_id": "d-u1-out", "候选 object_id 对照": json.dumps({"卧室（V01-R001）": "room-u1-bed", "室外": "室外"}, ensure_ascii=False),
            }],
            "doors_by_key": {
                ("D1", "d-u1-out"): {"编号": "D001", "原图": "D1", "连接的房间1": "卧室（V01-R001）", "连接的房间2": "室外", "object_id": "d-u1-out", "候选 object_id 对照": json.dumps({"卧室（V01-R001）": "room-u1-bed", "室外": "室外"}, ensure_ascii=False)},
                ("D1", "d-u2-out"): {"编号": "D002", "原图": "D1", "连接的房间1": "卧室（V01-R011）", "连接的房间2": "室外", "object_id": "d-u2-out", "候选 object_id 对照": json.dumps({"卧室（V01-R011）": "room-u2-bed", "室外": "室外"}, ensure_ascii=False)},
                ("D1", "d-u1-cab"): {"编号": "D003", "原图": "D1", "连接的房间1": "卧室（V01-R001）", "连接的房间2": "柜体", "object_id": "d-u1-cab", "候选 object_id 对照": json.dumps({"卧室（V01-R001）": "room-u1-bed", "柜体": "柜体"}, ensure_ascii=False)},
                ("D1", "d-u1-wide"): {"编号": "D004", "原图": "D1", "连接的房间1": "卧室（V01-R001）", "连接的房间2": "室外", "object_id": "d-u1-wide", "候选 object_id 对照": json.dumps({"卧室（V01-R001）": "room-u1-bed", "室外": "室外"}, ensure_ascii=False)},
            },
        }
        rules, skipped = build_door_rules_from_labels(label_index, {"D1": orig_a})
        self.assertEqual(len(rules), 1)
        self.assertEqual(len(skipped), 0)
        ev = check_rules.evaluate_rules_for_analysis(rules, {}, orig_a, orig_a, "D1_ORIG")
        recs = match_applied_doors_to_labels(ev, orig_a, orig_a, "D1", "D1", "D1.dwg", label_index, {})
        verdicts = {r["door_object_id"]: r["verdict"] for r in recs}
        self.assertEqual(verdicts["d-u1-out"], "一致")
        self.assertEqual(verdicts["d-u2-out"], "一致")
        self.assertEqual(verdicts["d-u1-cab"], "误套")

        # 多视图同名门 ID 时，按 confirmed_sides 中的房间 object_id 优先匹配对应视图
        dup_a = copy.deepcopy(_door_analysis())
        v2 = copy.deepcopy(dup_a["plan"]["views"][0])
        v2["index"], v2["title"] = 1, "一层平面图副本"
        v2["rooms"][0]["object_id"] = "room-u1-bed-v2"
        dup_a["plan"]["views"].append(v2)
        vw_hit, _, _, _, _, _, _ = check_rules._lookup_door_in_analysis(
            dup_a, dup_a, "d-u1-out", confirmed_sides=["room-u1-bed-v2", "室外"],
        )
        self.assertEqual(vw_hit["title"], "一层平面图副本")


if __name__ == "__main__":
    unittest.main()
