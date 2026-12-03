# -*- coding: utf-8 -*-
"""V0.10.1（规则第七节）：R10（套型）的「检查不适用」口径单元测试。

覆盖：
1. 两类原因（无卧室类 / 缺项类）各自可记与不可记（户归组不可靠、套型面积线不一致、跨层、推测 / AI 类别、只因面积不足）；
2. 同类匹配只看户内房间类别集合（"起居室/客厅"按"起居室"计；不同面积、不同房间数、不同楼层的同组成户命中，组成不同或所缺项集合不同的不命中）；
3. 无卧室类套用后只免掉无卧室疑问、套内面积照查：满足最小套型限值 → 未发现问题；低于 22 m² → 仍为建议；接近 22 m² → 仍为需核对，绝不得变为未发现问题；
4. 缺项类套用后不再因缺项判问题、面积按现有限值核对（满足 → 未发现问题，不足 → 建议）；原结论为"问题"须 confirm_fail 二次确认；
5. 单处排除 / 取消排除、暂停 / 恢复、撤销恢复原判定、用户逐个确认优先；
6. 评论助手 drawing_apply_change（scope="similar"）对 R10 生效、准确计数与套用后结论、一键撤销回到原判定，以及不可记 R10 传 scope="similar" 被严格拒绝；
7. 共享项目按看的人改写"你"（其他成员看到"按 X 在「…」的核对口径：…"，本人看到"按你在「…」的核对口径：…"）；
8. 无 R10 口径时判定与接口返回逐字节一致。
"""
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_r10_waive_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, core, drawing_api, glm, memory, project, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402
from tests.unit.test_stage4_check_rules import _dwg, _fake_child_for, _sq, _wait  # noqa: E402

core.PREFETCH = False


def _login_user(c, username=None):
    u = username or f"r10w_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"], u


def _rm(rid, oid, name, cat, area_m2, unit_id, x0, y0, *, conf="高", ns="确定", doors=()):
    return {
        "id": rid,
        "object_id": oid,
        "kind": "房间",
        "name": name,
        "names": [name] if name else [],
        "category": cat,
        "categories": [cat] if cat else [],
        "confidence": conf,
        "name_status": ns,
        "area_m2": area_m2,
        "unit": unit_id,
        "windows": 1,
        "outline": _sq(x0, y0, 3000, 3000),
        "doors": list(doors),
    }


def _wrap_plan(views, file_name="r10_waive.dwg"):
    return {
        "file": file_name,
        "whole": {"status": "完成"},
        "plan": {"status": "完成", "views": views},
        "doors": {"doors": [], "stats": {}},
        "windows": {"windows": [], "stats": {}},
        "levels": {"levels": [], "storey_heights": {}},
        "tables": {"door_window": [], "area": []},
        "rooms": {"rooms": []},
        "texts": [],
        "openings": [],
        "egress": {
            "status": "完成",
            "height": {"value_m": 24.0, "source": "文字", "basis": "图中文字"},
            "views": [
                {
                    "index": v["index"], "title": v["title"], "floors": v.get("floors") or [1], "ground": (v["index"] == 0),
                    "units": [], "spaces": [], "stairs": [], "antechambers": [],
                    "paths": [], "exits": [], "unit_doors": [], "door_swings": [], "outdoor_doors": [],
                }
                for v in views
            ],
        },
    }


def _find_item(task, rule_id, object_id):
    for ru in (task.get("result") or {}).get("rules") or []:
        if ru.get("id") != rule_id:
            continue
        for it in ru.get("items") or []:
            if it.get("object_id") == object_id:
                return it
    return None


def _only_living_analysis():
    """构造多户「无卧室类」与对照户（覆盖同类匹配、面积低于/接近最小限值、组成不同、不可记情形）。"""
    v0_rooms = [
        # U01（源户）：起居室/客厅 + 厨房 + 卫生间 + 阳台，套内 26.0 m²（≥22 且 ≤30 → 需核对，可记）
        _rm("V0-R1", "r-u1-liv", "客厅", "起居室/客厅", 17.0, "U01", 0, 0),
        _rm("V0-R2", "r-u1-kit", "厨房", "厨房", 5.0, "U01", 3000, 0),
        _rm("V0-R3", "r-u1-bath", "卫生间", "卫生间", 4.0, "U01", 6000, 0),
        _rm("V0-R4", "r-u1-bal", "阳台", "阳台", 4.5, "U01", 0, 3000),
        # U02（同类命中，房间数更多：2 个卫生间，面积 28.0 m²）：类别集合仍为 {起居室, 厨房, 卫生间, 阳台} → 套用后 未发现问题
        _rm("V0-R5", "r-u2-liv", "起居室", "起居室/客厅", 16.0, "U02", 15000, 0),
        _rm("V0-R6", "r-u2-kit", "厨房", "厨房", 5.0, "U02", 18000, 0),
        _rm("V0-R7", "r-u2-bath1", "卫生间", "卫生间", 3.5, "U02", 21000, 0),
        _rm("V0-R8", "r-u2-bath2", "客卫", "卫生间", 3.5, "U02", 24000, 0),
        _rm("V0-R9", "r-u2-bal", "生活阳台", "阳台", 5.0, "U02", 15000, 3000),
        # U03（同类命中，但面积 19.0 m² < 22 m²）：套用后仍为 建议，不得变为未发现问题
        _rm("V0-R10", "r-u3-liv", "起居室", "起居室/客厅", 11.0, "U03", 30000, 0),
        _rm("V0-R11", "r-u3-kit", "厨房", "厨房", 4.5, "U03", 33000, 0),
        _rm("V0-R12", "r-u3-bath", "卫生间", "卫生间", 3.5, "U03", 36000, 0),
        _rm("V0-R13", "r-u3-bal", "阳台", "阳台", 4.0, "U03", 30000, 3000),
        # U04（同类命中，面积 22.05 m² 接近 22 m² 误差带）：套用后仍为 需核对，不得变为未发现问题
        _rm("V0-R14", "r-u4-liv", "起居室", "起居室/客厅", 14.05, "U04", 45000, 0),
        _rm("V0-R15", "r-u4-kit", "厨房", "厨房", 4.5, "U04", 48000, 0),
        _rm("V0-R16", "r-u4-bath", "卫生间", "卫生间", 3.5, "U04", 51000, 0),
        _rm("V0-R17", "r-u4-bal", "阳台", "阳台", 3.5, "U04", 45000, 3000),
        # U05（组成不同：没有阳台，仅 {起居室, 厨房, 卫生间}，面积 26.0 m²）：不应命中 U01 口径
        _rm("V0-R18", "r-u5-liv", "起居室", "起居室/客厅", 17.0, "U05", 60000, 0),
        _rm("V0-R19", "r-u5-kit", "厨房", "厨房", 5.0, "U05", 63000, 0),
        _rm("V0-R20", "r-u5-bath", "卫生间", "卫生间", 4.0, "U05", 66000, 0),
        # U06（只因面积不足：普通套型有卧室与起居室，面积 25.0 m² < 30 m²）：不可记
        _rm("V0-R21", "r-u6-bed", "卧室", "卧室", 9.0, "U06", 75000, 0),
        _rm("V0-R22", "r-u6-liv", "起居室", "起居室/客厅", 9.0, "U06", 78000, 0),
        _rm("V0-R23", "r-u6-kit", "厨房", "厨房", 4.0, "U06", 81000, 0),
        _rm("V0-R24", "r-u6-bath", "卫生间", "卫生间", 3.0, "U06", 84000, 0),
        # U07（套内有推测房间）：不可记、不可套用
        _rm("V0-R25", "r-u7-liv", "起居室", "起居室/客厅", 17.0, "U07", 90000, 0),
        _rm("V0-R26", "r-u7-kit", "厨房", "厨房", 5.0, "U07", 93000, 0, conf="中", ns="推测"),
        _rm("V0-R27", "r-u7-bath", "卫生间", "卫生间", 4.0, "U07", 96000, 0),
        _rm("V0-R28", "r-u7-bal", "阳台", "阳台", 4.0, "U07", 90000, 3000),
        # U08（套内有仅 AI 判断的房间）：不可记、不可套用
        _rm("V0-R29", "r-u8-liv", "起居室", "起居室/客厅", 17.0, "U08", 105000, 0),
        _rm("V0-R30", "r-u8-kit", None, "厨房", 5.0, "U08", 108000, 0, conf="中", ns="AI 推测"),
        _rm("V0-R31", "r-u8-bath", "卫生间", "卫生间", 4.0, "U08", 111000, 0),
        _rm("V0-R32", "r-u8-bal", "阳台", "阳台", 4.0, "U08", 105000, 3000),
        # U09（户可能跨层：户门通向楼梯）：不可记、不可套用
        _rm("V0-R33", "r-u9-liv", "起居室", "起居室/客厅", 17.0, "U09", 120000, 0),
        _rm("V0-R34", "r-u9-kit", "厨房", "厨房", 5.0, "U09", 123000, 0),
        _rm("V0-R35", "r-u9-bath", "卫生间", "卫生间", 4.0, "U09", 126000, 0),
        _rm("V0-R36", "r-u9-bal", "阳台", "阳台", 4.0, "U09", 120000, 3000),
        # U10（户归组不可靠）：汇总到 R10-unreliable，不可记
        _rm("V0-R37", "r-u10-liv", "起居室", "起居室/客厅", 17.0, "U10", 135000, 0),
        _rm("V0-R38", "r-u10-kit", "厨房", "厨房", 5.0, "U10", 138000, 0),
        _rm("V0-R39", "r-u10-bath", "卫生间", "卫生间", 4.0, "U10", 141000, 0),
        _rm("V0-R40", "r-u10-bal", "阳台", "阳台", 4.0, "U10", 135000, 3000),
    ]
    v0_units = [
        {"id": "U01", "object_id": "unit-0-U01", "rooms": ["V0-R1", "V0-R2", "V0-R3", "V0-R4"], "reliable": True, "entry_doors": [{"door": "d1", "to": "走道"}]},
        {"id": "U02", "object_id": "unit-0-U02", "rooms": ["V0-R5", "V0-R6", "V0-R7", "V0-R8", "V0-R9"], "reliable": True, "entry_doors": [{"door": "d2", "to": "走道"}]},
        {"id": "U03", "object_id": "unit-0-U03", "rooms": ["V0-R10", "V0-R11", "V0-R12", "V0-R13"], "reliable": True, "entry_doors": [{"door": "d3", "to": "走道"}]},
        {"id": "U04", "object_id": "unit-0-U04", "rooms": ["V0-R14", "V0-R15", "V0-R16", "V0-R17"], "reliable": True, "entry_doors": [{"door": "d4", "to": "走道"}]},
        {"id": "U05", "object_id": "unit-0-U05", "rooms": ["V0-R18", "V0-R19", "V0-R20"], "reliable": True, "entry_doors": [{"door": "d5", "to": "走道"}]},
        {"id": "U06", "object_id": "unit-0-U06", "rooms": ["V0-R21", "V0-R22", "V0-R23", "V0-R24"], "reliable": True, "entry_doors": [{"door": "d6", "to": "走道"}]},
        {"id": "U07", "object_id": "unit-0-U07", "rooms": ["V0-R25", "V0-R26", "V0-R27", "V0-R28"], "reliable": True, "entry_doors": [{"door": "d7", "to": "走道"}]},
        {"id": "U08", "object_id": "unit-0-U08", "rooms": ["V0-R29", "V0-R30", "V0-R31", "V0-R32"], "reliable": True, "entry_doors": [{"door": "d8", "to": "走道"}]},
        {"id": "U09", "object_id": "unit-0-U09", "rooms": ["V0-R33", "V0-R34", "V0-R35", "V0-R36"], "reliable": True, "entry_doors": [{"door": "d9", "to": "楼梯间"}]},
        {"id": "U10", "object_id": "unit-0-U10", "rooms": ["V0-R37", "V0-R38", "V0-R39", "V0-R40"], "reliable": False, "reliable_basis": "没有找到户门", "entry_doors": []},
    ]
    # 另一楼层视图（验证跨楼层同样命中）
    v1_rooms = [
        _rm("V1-R1", "r-v1-u1-liv", "起居室", "起居室/客厅", 20.0, "U11", 0, 20000),
        _rm("V1-R2", "r-v1-u1-kit", "厨房", "厨房", 5.0, "U11", 3000, 20000),
        _rm("V1-R3", "r-v1-u1-bath", "卫生间", "卫生间", 4.0, "U11", 6000, 20000),
        _rm("V1-R4", "r-v1-u1-bal", "阳台", "阳台", 3.5, "U11", 0, 23000),
    ]
    v1_units = [
        {"id": "U11", "object_id": "unit-1-U11", "rooms": ["V1-R1", "V1-R2", "V1-R3", "V1-R4"], "reliable": True, "entry_doors": [{"door": "d11", "to": "走道"}]},
    ]
    views = [
        {
            "index": 0, "title": "标准层平面图", "floors": [2, 3], "status": "可处理", "scale": "1:100",
            "box": [0, -1000, 150000, 10000],
            "rooms": v0_rooms, "doors": [], "units": v0_units,
            "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
        },
        {
            "index": 1, "title": "顶层平面图", "floors": [18], "status": "可处理", "scale": "1:100",
            "box": [0, 19000, 30000, 30000],
            "rooms": v1_rooms, "doors": [], "units": v1_units,
            "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
        },
    ]
    return _wrap_plan(views, file_name="only_living.dwg")


def _missing_analysis():
    """构造「缺项类」多户：缺厨房且面积足 / 缺厨房且面积不足 / 缺厨房+卫生间（缺项集合不同）/ 面积线不一致。"""
    rooms = [
        # M01（源户）：缺厨房，{卧室, 起居室, 卫生间, 阳台}，面积 34.0 m² ≥ 30 m² → 套用后 未发现问题
        _rm("M-R1", "rm-m1-bed", "主卧", "卧室", 15.0, "M01", 0, 0),
        _rm("M-R2", "rm-m1-liv", "起居室", "起居室/客厅", 15.0, "M01", 3000, 0),
        _rm("M-R3", "rm-m1-bath", "卫生间", "卫生间", 4.0, "M01", 6000, 0),
        _rm("M-R4", "rm-m1-bal", "阳台", "阳台", 4.0, "M01", 0, 3000),
        # M02（同类命中：同样缺厨房、同样类别集合 {卧室, 起居室, 卫生间, 阳台}，但面积 25.0 m² < 30 m² → 套用后 建议）
        _rm("M-R5", "rm-m2-bed", "卧室", "卧室", 10.0, "M02", 20000, 0),
        _rm("M-R6", "rm-m2-liv", "客厅", "起居室/客厅", 11.0, "M02", 23000, 0),
        _rm("M-R7", "rm-m2-bath", "卫生间", "卫生间", 4.0, "M02", 26000, 0),
        _rm("M-R8", "rm-m2-bal", "阳台", "阳台", 3.5, "M02", 20000, 3000),
        # M03（缺厨房+卫生间，缺项集合不同）：不应命中 M01 口径
        _rm("M-R9", "rm-m3-bed", "卧室", "卧室", 16.0, "M03", 40000, 0),
        _rm("M-R10", "rm-m3-liv", "起居室", "起居室/客厅", 18.0, "M03", 43000, 0),
        _rm("M-R11", "rm-m3-bal", "阳台", "阳台", 4.0, "M03", 40000, 3000),
    ]
    units = [
        {"id": "M01", "object_id": "unit-0-M01", "rooms": ["M-R1", "M-R2", "M-R3", "M-R4"], "reliable": True, "entry_doors": [{"door": "dm1", "to": "走道"}]},
        {"id": "M02", "object_id": "unit-0-M02", "rooms": ["M-R5", "M-R6", "M-R7", "M-R8"], "reliable": True, "entry_doors": [{"door": "dm2", "to": "走道"}]},
        {"id": "M03", "object_id": "unit-0-M03", "rooms": ["M-R9", "M-R10", "M-R11"], "reliable": True, "entry_doors": [{"door": "dm3", "to": "走道"}]},
    ]
    views = [{
        "index": 0, "title": "标准层平面图", "floors": [2], "status": "可处理", "scale": "1:100",
        "box": [0, -1000, 60000, 10000],
        "rooms": rooms, "doors": [], "units": units,
        "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
    }]
    return _wrap_plan(views, file_name="missing_kitchen.dwg")


def _line_mismatch_analysis():
    """构造户归组与套型面积线不一致的户（应不可记）。"""
    rooms = [
        _rm("L-R1", "rm-l1-liv", "起居室", "起居室/客厅", 17.0, "L01", 0, 0),
        _rm("L-R2", "rm-l1-kit", "厨房", "厨房", 5.0, "L01", 3000, 0),
        _rm("L-R3", "rm-l1-bath", "卫生间", "卫生间", 4.0, "L01", 10000, 0),
    ]
    views = [{
        "index": 0, "title": "标准层平面图", "floors": [2], "status": "可处理", "scale": "1:100",
        "box": [0, -1000, 20000, 10000],
        "rooms": rooms, "doors": [],
        "units": [{"id": "L01", "object_id": "unit-0-L01", "rooms": ["L-R1", "L-R2", "L-R3"], "reliable": True, "entry_doors": [{"door": "dl1", "to": "走道"}]}],
        "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [],
        "area_outlines": [{"layer": "01-面积线", "area_m2": 22.0, "outline": _sq(-500, -500, 7000, 4000)}],
    }]
    return _wrap_plan(views, file_name="line_mismatch.dwg")


class TestR10WaiveRules(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.uid, self.uname = _login_user(self.c)

    def _upload(self, factory, project_id=None, name="r10.dwg", tag=b"r10", client=None):
        cl = client or self.c
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            data = {"premise_json": json.dumps({"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}, ensure_ascii=False)}
            if project_id:
                data["project_id"] = project_id
            r = cl.post("/api/drawing/check", files={"file": (name, _dwg(tag))}, data=data)
            self.assertEqual(r.status_code, 200, r.text)
            done = _wait(cl, r.json()["task_id"])
            if (done.get("confirm") or {}).get("status") == "pending":
                sk = cl.post(f"/api/drawing/check/{done['task_id']}/confirm/skip")
                self.assertEqual(sk.status_code, 200, sk.text)
                done = cl.get(f"/api/drawing/check/{done['task_id']}").json()
            return done

    def test_1_only_living_eligibility_and_ineligible_cases(self):
        """1. 无卧室类可记与不可记（户归组不可靠、跨层、推测/AI、只面积不足、面积线不一致）。"""
        proj = self.c.post("/api/projects", json={"name": "R10资格测试"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _only_living_analysis(), project_id=pid, name="1号楼.dwg", tag=b"r10_1")
        tid = t1["task_id"]

        # U01（无卧室类，面积 26 m²）可预览，对象特征与条件符合第七节第 2 条
        pv = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-U01", "scope": "project",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["kind"], "waive")
        self.assertEqual(pvd["rule_id"], "R10")
        self.assertEqual(pvd["conditions"]["target_type"], "unit")
        self.assertEqual(pvd["conditions"]["reason_type"], "only_living")
        self.assertEqual(pvd["conditions"]["unit_categories"], ["起居室", "厨房", "卫生间", "阳台"])
        self.assertEqual(pvd["target_desc"], "有起居室、没有卧室，户内为「起居室、厨房、卫生间、阳台」的户")
        self.assertEqual(pvd["fail_count"], 0)
        # 命中 U01 / U02(2卫28m²) / U03(19m²) / U04(22.05m²) / U11(18层29m²)，不命中 U05(缺阳台) / U06 / U07 / U08 / U09 / U10
        hit_oids = {x["object_id"] for x in pvd["applied"]}
        self.assertEqual(hit_oids, {"unit-0-U01", "unit-0-U02", "unit-0-U03", "unit-0-U04", "unit-1-U11"})
        # 预览中即体现各户实际套用后结论：U03 仍为建议、U04 仍为需核对
        after_by_oid = {x["object_id"]: x["after_status"] for x in pvd["applied"]}
        self.assertEqual(after_by_oid["unit-0-U01"], "未发现问题")
        self.assertEqual(after_by_oid["unit-0-U02"], "未发现问题")
        self.assertEqual(after_by_oid["unit-0-U03"], "建议")
        self.assertEqual(after_by_oid["unit-0-U04"], "需核对")
        self.assertEqual(after_by_oid["unit-1-U11"], "未发现问题")

        # 不可记情形逐一返回 422
        for bad_oid, kw in (
            ("unit-0-U06", "面积不足"),
            ("unit-0-U07", "推测"),
            ("unit-0-U08", "AI"),
            ("unit-0-U09", "跨层"),
            ("R10-unreliable", "不可靠"),
            ("unit-0-U03", "面积"),
        ):
            r_bad = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
                "kind": "waive", "rule_id": "R10", "object_id": bad_oid,
            })
            self.assertEqual(r_bad.status_code, 422, f"{bad_oid}: {r_bad.text}")
            self.assertIn(kw, r_bad.json()["detail"], f"{bad_oid}: {r_bad.text}")

        # 面积线不一致的户同样不可记（422）
        t_lm = self._upload(lambda _: _line_mismatch_analysis(), project_id=pid, name="面积线.dwg", tag=b"r10_lm")
        r_lm = self.c.post(f"/api/drawing/check/{t_lm['task_id']}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-L01",
        })
        self.assertEqual(r_lm.status_code, 422, r_lm.text)
        self.assertIn("面积线", r_lm.json()["detail"])

    def test_2_only_living_apply_area_checked_and_lifecycle(self):
        """2. 无卧室类套用后：面积足 → 未发现问题；低于/接近最小限值 → 仍为建议/需核对；排除/暂停/撤销/逐个确认优先。"""
        proj = self.c.post("/api/projects", json={"name": "R10无卧室全生命周期"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _only_living_analysis(), project_id=pid, name="2号楼.dwg", tag=b"r10_2")
        tid = t1["task_id"]

        # 保存无卧室类口径（原结论为需核对，无需 confirm_fail）
        cr = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-U01", "scope": "project",
        })
        self.assertEqual(cr.status_code, 200, cr.text)
        data = cr.json()
        rule_id = data["rule"]["rule_id"]

        # U01(26m²)、U02(2卫28m²)、U11(18层29m²) → 未发现问题，带注明
        for oid in ("unit-0-U01", "unit-0-U02", "unit-1-U11"):
            it = _find_item(data, "R10", oid)
            self.assertEqual(it["status"], "未发现问题", oid)
            self.assertEqual(it["check_rule_id"], rule_id)
            self.assertEqual(it["check_rule_kind"], "waive")
            self.assertIn("按你在「标准层平面图 · U01」的核对口径：有起居室、没有卧室，户内为「起居室、厨房、卫生间、阳台」的户", it["finding"])

        # 核心红线：U03(19m² < 22m²) 套用后仍为「建议」，U04(22.05m² 接近 22m²) 套用后仍为「需核对」，绝不得变为未发现问题
        it_u3 = _find_item(data, "R10", "unit-0-U03")
        self.assertEqual(it_u3["status"], "建议")
        self.assertEqual(it_u3["check_rule_id"], rule_id)
        self.assertIn("核对口径：", it_u3["finding"])

        it_u4 = _find_item(data, "R10", "unit-0-U04")
        self.assertEqual(it_u4["status"], "需核对")
        self.assertEqual(it_u4["check_rule_id"], rule_id)

        # 组成不同（U05 无阳台）未命中，保持原结论 需核对且无口径标记
        it_u5 = _find_item(data, "R10", "unit-0-U05")
        self.assertEqual(it_u5["status"], "需核对")
        self.assertNotIn("check_rule_id", it_u5)

        # 单处排除 U02 → U02 回到原结论「需核对」，U01 保持「未发现问题」
        ex = self.c.post(f"/api/drawing/check-rules/{rule_id}/exclude", json={
            "task_id": tid, "object_id": "unit-0-U02", "base_version": data["result"]["version"],
        })
        self.assertEqual(ex.status_code, 200, ex.text)
        self.assertEqual(_find_item(ex.json()["task"], "R10", "unit-0-U02")["status"], "需核对")
        self.assertEqual(_find_item(ex.json()["task"], "R10", "unit-0-U01")["status"], "未发现问题")

        # 取消排除 U02 → 再次变为「未发现问题」
        unex = self.c.post(f"/api/drawing/check-rules/{rule_id}/unexclude", json={
            "task_id": tid, "object_id": "unit-0-U02", "base_version": ex.json()["task"]["result"]["version"],
        })
        self.assertEqual(unex.status_code, 200, unex.text)
        self.assertEqual(_find_item(unex.json()["task"], "R10", "unit-0-U02")["status"], "未发现问题")

        # 暂停口径 → U01 / U02 / U11 均回到原结论「需核对」
        p = self.c.patch(f"/api/drawing/check-rules/{rule_id}", json={"status": "paused"})
        self.assertEqual(p.status_code, 200, p.text)
        after_pause = self.c.get(f"/api/drawing/check/{tid}").json()
        for oid in ("unit-0-U01", "unit-0-U02", "unit-1-U11"):
            self.assertEqual(_find_item(after_pause, "R10", oid)["status"], "需核对")

        # 恢复口径 → 再次生效
        res_r = self.c.patch(f"/api/drawing/check-rules/{rule_id}", json={"status": "active"})
        self.assertEqual(res_r.status_code, 200, res_r.text)
        self.assertEqual(_find_item(self.c.get(f"/api/drawing/check/{tid}").json(), "R10", "unit-0-U01")["status"], "未发现问题")

        # 用户逐个确认优先（recheck objects 指定房间所属户 unit）→ U02 不再套用该口径，恢复原判定
        rc = self.c.post(f"/api/drawing/check/{tid}/recheck", json={
            "objects": [{"object_id": "r-u2-liv", "unit": "U02"}],
        })
        self.assertEqual(rc.status_code, 200, rc.text)
        self.assertEqual(_find_item(rc.json(), "R10", "unit-0-U02")["status"], "需核对")
        self.assertEqual(_find_item(rc.json(), "R10", "unit-0-U01")["status"], "未发现问题")

        # 撤销口径 → 全部回到原判定
        d = self.c.delete(f"/api/drawing/check-rules/{rule_id}")
        self.assertEqual(d.status_code, 200, d.text)
        after_del = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(_find_item(after_del, "R10", "unit-0-U01")["status"], "需核对")
        self.assertEqual(_find_item(after_del, "R10", "unit-1-U11")["status"], "需核对")

    def test_3_missing_class_confirm_fail_and_area_verdict(self):
        """3. 缺项类：原结论问题须 confirm_fail；套用后按面积给结论（足→未发现问题，不足→建议）；缺项集合不同不命中。"""
        proj = self.c.post("/api/projects", json={"name": "R10缺项类"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _missing_analysis(), project_id=pid, name="3号楼.dwg", tag=b"r10_3")
        tid = t1["task_id"]

        self.assertEqual(_find_item(t1, "R10", "unit-0-M01")["status"], "问题")
        self.assertEqual(_find_item(t1, "R10", "unit-0-M02")["status"], "问题")
        self.assertEqual(_find_item(t1, "R10", "unit-0-M03")["status"], "问题")

        # 预览：fail_count = 2（M01 + M02），M03 缺项集合不同（缺厨房、卫生间）不命中
        pv = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-M01", "scope": "project",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["conditions"]["reason_type"], "missing")
        self.assertEqual(pvd["conditions"]["missing"], ["厨房"])
        self.assertEqual(pvd["target_desc"], "套内没有厨房，户内为「卧室、起居室、卫生间、阳台」的户")
        self.assertEqual(pvd["fail_count"], 2)
        self.assertIn("强制性条文问题", pvd["fail_warning"])
        self.assertEqual({x["object_id"] for x in pvd["applied"]}, {"unit-0-M01", "unit-0-M02"})

        # 未传 confirm_fail → 422 confirm_fail_required
        r_no = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-M01", "scope": "project",
        })
        self.assertEqual(r_no.status_code, 422)
        self.assertEqual(r_no.json()["code"], "confirm_fail_required")

        # 传 confirm_fail=True → 200：M01(34m²)→未发现问题；M02(25m² < 30m²)→建议；M03(缺厨房+卫生间)→仍为问题
        r_ok = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-M01", "scope": "project", "confirm_fail": True,
        })
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        res = r_ok.json()
        it_m1 = _find_item(res, "R10", "unit-0-M01")
        it_m2 = _find_item(res, "R10", "unit-0-M02")
        it_m3 = _find_item(res, "R10", "unit-0-M03")
        self.assertEqual(it_m1["status"], "未发现问题")
        self.assertIn("按你在「标准层平面图 · M01」的核对口径：套内没有厨房，户内为「卧室、起居室、卫生间、阳台」的户", it_m1["finding"])
        self.assertEqual(it_m2["status"], "建议")
        self.assertIn("25.00 m² < 30 m²", it_m2["finding"])
        self.assertEqual(it_m3["status"], "问题")
        self.assertNotIn("check_rule_id", it_m3)

    def test_4_comment_apply_change_similar_and_undo(self):
        """4. 评论按同类处理（drawing_apply_change waive scope='similar'）对 R10 生效、准确计数与一键撤销。"""
        proj = self.c.post("/api/projects", json={"name": "R10评论同类"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _only_living_analysis(), project_id=pid, name="4号楼.dwg", tag=b"r10_4")
        tid = t1["task_id"]
        win = self.c.get(f"/api/drawing/window/{tid}")
        self.assertEqual(win.status_code, 200, win.text)
        sid = win.json()["session_id"]

        tool_seq = [
            {
                "content": "",
                "tool_calls": [{
                    "id": "call_r10_sim",
                    "type": "function",
                    "function": {
                        "name": "drawing_apply_change",
                        "arguments": json.dumps({
                            "actions": [{
                                "action": "waive",
                                "scope": "similar",
                                "rule_id": "R10",
                                "object_id": "unit-0-U01",
                            }],
                            "lead": "",
                        }, ensure_ascii=False),
                    },
                }],
            },
        ]

        def _fake_chat(messages, tools=None, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            msg = tool_seq.pop(0) if tool_seq else {"content": "已完成", "tool_calls": []}
            return msg, {"total_tokens": 10}, 5

        with mock.patch.object(glm, "chat", side_effect=_fake_chat), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)):
            r = self.c.post("/api/chat", json={
                "session_id": sid,
                "drawing_task_id": tid,
                "message": "这类起居室兼卧室的一房户型以后都按兼起居最小套型算",
                "anchor": {"view_id": "view-0", "x": 1500, "y": 1500, "kind": "point"},
            })
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        ac = body.get("applied_change")
        self.assertIsNotNone(ac)
        self.assertEqual(ac["status"], "applied")
        self.assertEqual(ac["items"][0]["count"], 5)
        self.assertIn("同类共 5 处", body["answer"])

        # 核对重判结果：U01 / U02 / U11 变为未发现问题，U03 仍为建议，U04 仍为需核对，U05 未受影响
        after = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(_find_item(after, "R10", "unit-0-U01")["status"], "未发现问题")
        self.assertEqual(_find_item(after, "R10", "unit-0-U02")["status"], "未发现问题")
        self.assertEqual(_find_item(after, "R10", "unit-1-U11")["status"], "未发现问题")
        self.assertEqual(_find_item(after, "R10", "unit-0-U03")["status"], "建议")
        self.assertEqual(_find_item(after, "R10", "unit-0-U04")["status"], "需核对")
        self.assertEqual(_find_item(after, "R10", "unit-0-U05")["status"], "需核对")

        # 一键撤销 → 全部回到修改前结论
        u_r = self.c.post(f"/api/drawing/check/{tid}/changes/{ac['change_id']}/undo")
        self.assertEqual(u_r.status_code, 200, u_r.text)
        undone = u_r.json()
        self.assertEqual(_find_item(undone, "R10", "unit-0-U01")["status"], "需核对")
        self.assertEqual(_find_item(undone, "R10", "unit-0-U02")["status"], "需核对")
        self.assertEqual(_find_item(undone, "R10", "unit-1-U11")["status"], "需核对")

        # 不可记户（U06 只面积不足）走 scope="similar" 时参数校验拒绝（不建口径）
        from agent import apply_change
        with self.assertRaises(apply_change.ApplyChangeError) as ctx_err:
            apply_change.prepare_change(
                tid, self.uid,
                {"actions": [{"action": "waive", "scope": "similar", "rule_id": "R10", "object_id": "unit-0-U06"}]},
                anchor={"x": 76000, "y": 1500, "kind": "point", "object": {"kind": "房间", "object_id": "r-u6-bed"}},
            )
        self.assertEqual(ctx_err.exception.status, 422)

    def test_5_shared_project_voice_rewrite_and_no_rule_byte_identical(self):
        """5. 共享项目"你"改写照旧；没有 R10 口径时判定逐字节一致。"""
        c_owner = self.c
        c_mem = TestClient(app)
        _uid_m, uname_m = _login_user(c_mem)

        proj = c_owner.post("/api/projects", json={"name": "R10共享改写"}).json()
        pid = proj["id"]
        add_r = c_owner.post(f"/api/projects/{pid}/members", json={"username": uname_m})
        self.assertEqual(add_r.status_code, 200, add_r.text)

        t1 = self._upload(lambda _: _only_living_analysis(), project_id=pid, name="5号楼.dwg", tag=b"r10_5", client=c_owner)
        tid = t1["task_id"]

        # 所有者创建 R10 无卧室类口径
        cr = c_owner.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-U01", "scope": "project",
        })
        self.assertEqual(cr.status_code, 200, cr.text)

        # 本人看：保持"按你在「…」的核对口径"
        owner_view = c_owner.get(f"/api/drawing/check/{tid}").json()
        self.assertIn("按你在「标准层平面图 · U01」的核对口径：", _find_item(owner_view, "R10", "unit-0-U01")["finding"])

        # 另一成员看：改写成"按 {uname} 在「…」的核对口径"
        mem_view = c_mem.get(f"/api/drawing/check/{tid}").json()
        mem_finding = _find_item(mem_view, "R10", "unit-0-U01")["finding"]
        self.assertIn(f"按 {self.uname} 在「标准层平面图 · U01」的核对口径：", mem_finding)
        self.assertNotIn("按你在", mem_finding)

        # 无口径时 worker_judge 与空 waive_check_rules 逐字节一致
        txt = json.dumps(_only_living_analysis(), ensure_ascii=False)
        prem = {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}
        r1, _ = worker_judge(txt, prem)
        r2, _ = worker_judge(txt, prem, merged={"waive_check_rules": {}})
        self.assertEqual(r1, r2)

    def test_6_confirmed_room_enables_r10_waive_and_comment_missing_after_status(self):
        """6. 推测房间经确认后所在户可记 R10 口径；评论按同类处理缺项类且面积不足时回复如实写「问题 → 建议」。"""
        proj = self.c.post("/api/projects", json={"name": "R10确认与缺项评论"}).json()
        pid = proj["id"]
        # 1) U07 原本厨房为推测（不可记），逐项确认厨房类别后可记无卧室类口径
        t1 = self._upload(lambda _: _only_living_analysis(), project_id=pid, name="6号楼.dwg", tag=b"r10_6")
        tid1 = t1["task_id"]
        r_before = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-U07",
        })
        self.assertEqual(r_before.status_code, 422)
        cfm = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [{"object_id": "r-u7-kit", "category": "厨房"}],
        })
        self.assertEqual(cfm.status_code, 200, cfm.text)
        r_after = self.c.post(f"/api/drawing/check/{tid1}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R10", "object_id": "unit-0-U07",
        })
        self.assertEqual(r_after.status_code, 200, r_after.text)
        self.assertEqual(r_after.json()["conditions"]["reason_type"], "only_living")

        # 2) 缺项类在面积不足户（M02，25m² < 30m²）上用评论 scope="similar" 处理：回复应写「问题 → 建议」且同类共 2 处
        t2 = self._upload(lambda _: _missing_analysis(), project_id=pid, name="7号楼.dwg", tag=b"r10_7")
        tid2 = t2["task_id"]
        sid2 = self.c.get(f"/api/drawing/window/{tid2}").json()["session_id"]
        tool_seq = [{
            "content": "",
            "tool_calls": [{
                "id": "call_r10_miss",
                "type": "function",
                "function": {
                    "name": "drawing_apply_change",
                    "arguments": json.dumps({
                        "actions": [{"action": "waive", "scope": "similar", "rule_id": "R10", "object_id": "unit-0-M02"}],
                        "lead": "",
                    }, ensure_ascii=False),
                },
            }],
        }]

        def _fake_chat2(messages, tools=None, **kw):
            if messages and messages[0]["content"] in (memory.SYSTEM, project.SYSTEM):
                return {"content": "{}"}, {}, 1
            msg = tool_seq.pop(0) if tool_seq else {"content": "已完成", "tool_calls": []}
            return msg, {"total_tokens": 10}, 5

        with mock.patch.object(glm, "chat", side_effect=_fake_chat2), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)):
            r = self.c.post("/api/chat", json={
                "session_id": sid2,
                "drawing_task_id": tid2,
                "message": "这类无厨房公寓以后都不按缺厨房判问题",
                "anchor": {"view_id": "view-0", "x": 21000, "y": 1500, "kind": "point"},
            })
        self.assertEqual(r.status_code, 200, r.text)
        ac = r.json()["applied_change"]
        self.assertEqual(ac["items"][0]["before"], "问题")
        self.assertEqual(ac["items"][0]["after"], "建议")
        self.assertEqual(ac["items"][0]["count"], 2)
        self.assertIn("问题 → 建议（同类共 2 处，含这一处）", r.json()["answer"])
        after2 = self.c.get(f"/api/drawing/check/{tid2}").json()
        self.assertEqual(_find_item(after2, "R10", "unit-0-M01")["status"], "未发现问题")
        self.assertEqual(_find_item(after2, "R10", "unit-0-M02")["status"], "建议")
        self.assertEqual(_find_item(after2, "R10", "unit-0-M03")["status"], "问题")


if __name__ == "__main__":
    unittest.main()
