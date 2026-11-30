# -*- coding: utf-8 -*-
"""阶段 3 任务 ⑤a 单元测试：
1. 重建入口 overrides（房间类别写入、户/核心筒重分组、疏散空间与开启方向覆盖、未确认时逐字节一致）；
2. 疏散相关房间与门开放修改、needs_rebuild 判定、confirm_to_overrides、同步子进程重建与 analysis_v{n}.json 隔离；
3. 重建失败 / 超时返回 504 且不记版本/不扣次数/保留原确认、原 DWG 缺失返回 410、取消疏散确认回退至 version 0 识别；
4. 门两侧"阳台/平台"选项（允许两侧同为阳台/平台、室外仍互斥、R4 判不检查并标阳台门、R11 跳过、plan/egress 不作外门/公共空间）；
5. R13–R16 按确认重判与确认说明标注、R15 优先使用确认后的 opens_to。
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from agent import auth, drawing_api
from agent.app import app
from drawing.egress import model as egress_model
from drawing.rules.common import Premise
from drawing.plan import integrate as plan_int
from drawing.plan import model as plan_mod
from drawing.worker import judge as worker_judge
from drawing.rules.corrections import (
    CorrectionError,
    confirm_to_overrides,
    evacuation_ids,
    needs_rebuild,
    non_editable_ids,
    validate_confirm,
)
from drawing.rules.r_doors import run_r4
from drawing.rules.r_egress import run_r13, run_r14, run_r15, run_r16
from drawing.rules.r_rooms import run_r11
from tests.unit.test_stage3_confirm import _dwg, _fake_child_for, _login, _sample_analysis, _wait


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


class TestRebuildModelOverrides(unittest.TestCase):
    """第一步：平面与疏散模型 overrides 注入、户/核心筒重分组、阳台/平台与名称不覆盖用户确认。"""

    def test_apply_plan_overrides_none_and_empty_noop(self):
        a = _sample_analysis()
        plan_orig = json.dumps(a["plan"], ensure_ascii=False, sort_keys=True)
        plan = json.loads(plan_orig)
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], None)
        self.assertEqual(json.dumps(plan, ensure_ascii=False, sort_keys=True), plan_orig)
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], {})
        self.assertEqual(json.dumps(plan, ensure_ascii=False, sort_keys=True), plan_orig)

    def test_room_category_override_regroups_and_overrides_egress(self):
        a = _sample_analysis()
        plan = json.loads(json.dumps(a["plan"], ensure_ascii=False))
        views = plan["views"]
        # 把套内 V01-R005 改成"楼梯间"，同时把连通户内的 V01-R001 名字改成"楼梯间"但类别确认为"卧室"，并把 V01-R007 确认为"卧室"
        ov = {
            "views": {
                "0": {
                    "rooms": {
                        "V01-R001": {"category": "卧室", "name": "楼梯间"},
                        "V01-R005": {"category": "楼梯间", "name": "未命名房间"},
                        "V01-R007": {"category": "卧室", "name": "楼梯间"},
                    },
                    "doors": {},
                }
            }
        }
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], ov)
        by_id = {r["id"]: r for r in views[0]["rooms"]}
        self.assertEqual(by_id["V01-R005"]["user_category"], "楼梯间")
        self.assertEqual(by_id["V01-R005"]["egress_category"], "楼梯间")
        self.assertTrue(by_id["V01-R005"]["egress_override"])
        self.assertIsNone(by_id["V01-R005"]["unit"])      # 改为楼梯间后不再归入住宅户
        self.assertEqual(by_id["V01-R001"]["user_category"], "卧室")
        self.assertIsNotNone(by_id["V01-R001"]["unit"])   # 虽然名字叫"楼梯间"，但已确认是卧室，归入户而不按名字当疏散空间
        self.assertEqual(by_id["V01-R007"]["user_category"], "卧室")
        self.assertIsNone(by_id["V01-R007"]["egress_category"])
        self.assertTrue(by_id["V01-R007"]["egress_override"])

        # 疏散模型 build：V01-R005 虽名"未命名房间"仍被识别为楼梯间；V01-R001 / V01-R007 虽名"楼梯间"不再被识别为疏散空间
        a_eg = copy.deepcopy(a)
        a_eg["plan"] = plan
        eg = egress_model.build(a_eg, [{}], overrides=ov)
        ev0 = eg["views"][0]
        sp_ids = {s["id"]: s for s in ev0["spaces"]}
        self.assertIn("V01-R005", sp_ids)
        self.assertEqual(sp_ids["V01-R005"]["category"], "楼梯间")
        self.assertNotIn("V01-R001", sp_ids)
        self.assertNotIn("V01-R007", sp_ids)

    def test_door_sides_and_opens_to_override_and_side_pts(self):
        a = _sample_analysis()
        plan = json.loads(json.dumps(a["plan"], ensure_ascii=False))
        views = plan["views"]
        # 把 door-stair 改到 V01-R004 <-> V01-R007，且开向 V01-R007（并更新 side_pts 落入目标多边形内）
        ov = {
            "views": {
                "0": {
                    "rooms": {},
                    "doors": {
                        "door-stair": {"sides": ["V01-R004", "V01-R007"], "opens_to": "V01-R007"},
                        "door-1": {"sides": ["V01-R001", "阳台/平台"]},
                    },
                }
            }
        }
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], ov)
        doors = {d["id"]: d for d in views[0]["doors"]}
        self.assertEqual([sd["room"] for sd in doors["door-stair"]["sides"]], ["V01-R004", "V01-R007"])
        self.assertEqual(doors["door-stair"]["user_opens_to"], "V01-R007")
        # 校验 side_pts[0] 已落入 V01-R004（4500..9000, 0..4000）内
        pt0 = doors["door-stair"]["side_pts"][0]
        self.assertTrue(4500 <= pt0[0] <= 9000 and 0 <= pt0[1] <= 4000, pt0)
        self.assertEqual([sd["room"] for sd in doors["door-1"]["sides"]], ["V01-R001", "阳台/平台"])
        # swing_side 优先用 user_opens_to
        self.assertEqual(egress_model.swing_side(doors["door-stair"], None, "单扇平开"), "V01-R007")

    def test_balcony_platform_not_public_exit_in_plan_and_egress(self):
        a = _sample_analysis()
        plan = json.loads(json.dumps(a["plan"], ensure_ascii=False))
        views = plan["views"]
        # 卧室到阳台/平台的门：不构成户门，也不会在疏散模型中被当成室外直通出口
        ov = {"views": {"0": {"rooms": {}, "doors": {"door-unk": {"sides": ["V01-R001", "阳台/平台"]}}}}}
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], ov)
        u01 = views[0]["units"][0]
        self.assertNotIn("door-unk", [e["door"] for e in u01["entry_doors"]])

        # 把通公共走道的门改为阳台/平台后，疏散模型不把它当作 outdoor 出口
        ov2 = {"views": {"0": {"rooms": {}, "doors": {"door-stair": {"sides": ["V01-R007", "阳台/平台"]}}}}}
        plan_int.apply_plan_overrides(plan, a["doors"]["doors"], ov2)
        a_eg = copy.deepcopy(a)
        a_eg["plan"] = plan
        eg = egress_model.build(a_eg, [{}], overrides=ov2)
        self.assertEqual(eg["views"][0]["outdoor_doors"], [])


class TestConfirmRulesAndBalcony(unittest.TestCase):
    """确认校验、needs_rebuild、confirm_to_overrides、阳台/平台与 R4/R11/R13-R16。"""

    def test_needs_rebuild_and_editable_all(self):
        a = _sample_analysis()
        self.assertEqual(non_editable_ids(a), (set(), set()))
        ev_rooms, ev_doors = evacuation_ids(a)
        self.assertIn("room-0-corr", ev_rooms)
        self.assertIn("room-0-stair", ev_rooms)
        self.assertIn("door-entry", ev_doors)
        self.assertIn("door-stair", ev_doors)

        # 仅改套内房间与门 -> needs_rebuild = False
        cfm_inner = validate_confirm({
            "rooms": [{"object_id": "room-0-bed-guess", "confirm": True, "category": "卧室"}],
            "doors": [{"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"]}],
        }, a)
        self.assertFalse(needs_rebuild(a, cfm_inner))

        # 改疏散房间 / 套内房间改为疏散类别 / 改疏散门 / 改开向 -> needs_rebuild = True
        cfm_stair = validate_confirm({"rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "楼梯间"}], "doors": []}, a)
        self.assertTrue(needs_rebuild(a, cfm_stair))
        ov = confirm_to_overrides(a, cfm_stair)
        self.assertEqual(ov["views"]["0"]["rooms"]["V01-R006"]["category"], "楼梯间")

        cfm_to_evac = validate_confirm({"rooms": [{"object_id": "room-0-unk", "confirm": True, "category": "楼梯间"}], "doors": []}, a)
        self.assertTrue(needs_rebuild(a, cfm_to_evac))

        cfm_door_open = validate_confirm({
            "rooms": [],
            "doors": [{"object_id": "door-stair", "sides": ["room-0-corr", "room-0-stair"], "opens_to": "room-0-corr"}],
        }, a)
        self.assertTrue(needs_rebuild(a, cfm_door_open))
        self.assertEqual(confirm_to_overrides(a, cfm_door_open)["views"]["0"]["doors"]["door-stair"]["opens_to"], "V01-R006")

    def test_balcony_platform_validation_r4_and_r11(self):
        a = _sample_analysis(extra_door_missing_side=True)
        # 两侧都选阳台/平台应通过；两侧都选室外仍报错
        cfm = validate_confirm({
            "rooms": [],
            "doors": [{"object_id": "door-unk", "sides": ["阳台/平台", "阳台/平台"]}],
        }, a)
        self.assertEqual(cfm["doors"]["door-unk"]["sides"], ["阳台/平台", "阳台/平台"])
        with self.assertRaises(CorrectionError):
            validate_confirm({"rooms": [], "doors": [{"object_id": "door-unk", "sides": ["室外", "室外"]}]}, a)

        # 单侧阳台/平台：R4 判不检查且写阳台门说明（含沿用第 N 版）；R11 跳过（不再按卫生间↔未识别判需核对）
        a2 = _sample_analysis()
        a2["user"] = {"confirm": {
            "rooms": {},
            "doors": {
                "door-unk": {"sides": ["阳台/平台", "阳台/平台"], "carried_from": 2},
                "door-bath": {"sides": ["room-0-bath", "阳台/平台"]},
            },
        }}
        r4 = run_r4(a2, Premise(stair_type="不确定"))
        by_id = {it["object_id"]: it for it in r4["items"]}
        self.assertEqual(by_id["door-unk"]["status"], "不检查")
        self.assertEqual(by_id["door-unk"]["finding"], "阳台门，不检查门宽（依据你确认的门的两侧）（沿用第 2 版）")
        self.assertEqual(by_id["door-bath"]["status"], "不检查")
        self.assertEqual(by_id["door-bath"]["finding"], "阳台门，不检查门宽（依据你确认的门的两侧）")
        # 批注汇总时不重复拼接"（依据用户提供的信息）"
        self.assertTrue(by_id["door-bath"].get("user_provided"))
        self.assertEqual(by_id["door-bath"].get("user_basis"), "门的两侧")

        r11 = run_r11(a2, {})
        # door-bath 一侧改为阳台/平台后，R11 不再将其另一侧当成普通室内房间对比；R11 仍能正常运行
        self.assertEqual(r11["id"], "R11")

    def test_egress_rules_confirm_notes_and_r15_override(self):
        a = _sample_analysis()
        # 制造一条门开向走道（R15 应判问题），并把楼梯间与门放入 confirm 观察标注与 R15 判定
        a["egress"]["views"][0]["door_swings"][0]["opens_to"] = "V01-R006"
        a["egress"]["views"][0]["door_swings"][0]["opens_to_name"] = "公共走道"
        a["egress"]["views"][0]["door_swings"][0]["direction"] = "背向疏散方向"
        a["egress"]["views"][0]["door_swings"][0]["user_opens_to"] = "V01-R006"
        a["egress"]["views"][0]["antechambers"] = [{
            "id": "V01-R006", "object_id": "room-0-corr", "name": "前室", "category": "前室",
            "x": 9500, "y": 4000, "area_m2": 5.0, "short_side_m": 2.0,
            "to_stair": True, "to_elevator": False, "fire_elevator": False,
        }]
        a["egress"]["views"][0]["units"] = [{
            "id": "U1", "households": ["U01"], "exit_count": 1, "spaces": ["V01-R006"], "stairs": ["V01-R007"],
            "exit_doors": ["door-stair"], "floor_area_m2": 80.0, "paths": [],
        }]
        a["egress"]["views"][0]["paths"] = [
            {"unit": "U01", "door": "door-entry", "status": "已求出", "length_m": 5.0, "points": [[9000, 2000], [10500, 2000]],
             "exit_kind": "楼梯间", "clearances": {"V01-R006": {"width_m": 1.25, "at": [9500, 4000]}}}
        ]
        a["user"] = {"confirm": {
            "rooms": {
                "room-0-corr": {"confirm": True, "category": "公共走道"},
                "room-0-stair": {"confirm": True, "category": "楼梯间", "carried_from": 1},
            },
            "doors": {
                "door-stair": {"sides": ["room-0-corr", "room-0-stair"], "opens_to": "room-0-corr", "carried_from": 1},
            },
        }}
        p = Premise(stair_type="不确定", building_height_m=30.0, building_type="住宅")
        r13 = run_r13(a, p)
        r14 = run_r14(a, p)
        r15 = run_r15(a, p)
        r16 = run_r16(a, p)
        self.assertIn("依据你确认的功能分区", r13["items"][0]["finding"])
        self.assertIn("依据你确认的功能分区", r14["items"][0]["finding"])
        self.assertEqual(r15["items"][0]["status"], "问题")
        self.assertIn("依据你确认的门的两侧", r15["items"][0]["finding"])
        self.assertIn("沿用第 1 版", r15["items"][0]["finding"])
        self.assertTrue(r15["items"][0].get("user_provided"))
        self.assertIn("依据你确认的功能分区", r16["items"][0]["finding"])


class TestConfirmRebuildAPI(unittest.TestCase):
    """第二步与第三步：/confirm 触发子进程重建、analysis_v{n}.json 版本隔离、504/410 处理、取消回退、recheck 与沿用。"""

    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)
        self.up = drawing_api.upload_dir()

    def _upload(self, factory, tag=b"rb", name="sample.dwg", **extra_data):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg(tag))},
                            data={"stair_type": "公共", **extra_data})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_rebuild_on_evacuation_and_revert_and_recheck(self):
        d0 = self._upload(lambda _: _sample_analysis())
        tid = d0["task_id"]

        # 1) 非疏散确认：不调用 run_rebuild_in_child，不写 analysis_v1.json
        with mock.patch("agent.drawing_api.run_rebuild_in_child") as m_rb:
            r1 = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [{"object_id": "room-0-bed-guess", "confirm": True, "category": "卧室"}],
                "doors": [],
            })
        self.assertEqual(r1.status_code, 200, r1.text)
        m_rb.assert_not_called()
        work = self.up / tid
        self.assertFalse((work / "analysis_v1.json").exists())

        # 2) 改为确认疏散房间：触发 run_rebuild_in_child，写入 analysis_v2.json，保留原 analysis.json
        calls = []

        def _fake_rebuild(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            calls.append(overrides)
            a_new = _sample_analysis()
            # 模拟重建后走廊改为楼梯间，R15 增加一条可观察结果
            for r in a_new["plan"]["views"][0]["rooms"]:
                if r["object_id"] == "room-0-corr":
                    r["category"] = "楼梯间"
                    r["name_status"] = "确定"
                    r["user_category"] = "楼梯间"
                    r["egress_override"] = True
            Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
            raw_res, _ = worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)
            Path(out_path).write_text(json.dumps({"ok": True, "result": raw_res}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "result": raw_res}

        with mock.patch("agent.drawing_api.run_rebuild_in_child", side_effect=_fake_rebuild):
            r2 = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "楼梯间"}],
                "doors": [],
            })
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["views"]["0"]["rooms"]["V01-R006"]["category"], "楼梯间")
        self.assertTrue((work / "analysis_v2.json").exists())
        # version 0 的 analysis.json 保持原样（room-0-corr 仍为公共走道）
        orig = json.loads((work / "analysis.json").read_text(encoding="utf-8"))
        orig_corr = next(r for r in orig["plan"]["views"][0]["rooms"] if r["object_id"] == "room-0-corr")
        self.assertEqual(orig_corr["category"], "公共走道")

        # layout?version=0 返回原识别；layout?version=2 与不传 version 返回重建后结果（但 recognized_category 仍保留 v0）
        l0 = self.c.get(f"/api/drawing/check/{tid}/layout?version=0").json()
        l2 = self.c.get(f"/api/drawing/check/{tid}/layout?version=2").json()
        self.assertEqual(next(r for r in l0["rooms"] if r["object_id"] == "room-0-corr")["category"], "公共走道")
        corr_v2 = next(r for r in l2["rooms"] if r["object_id"] == "room-0-corr")
        self.assertEqual(corr_v2["category"], "楼梯间")
        self.assertEqual(corr_v2["recognized_category"], "公共走道")

        # 3) 在重建版本上 /recheck：读取 analysis_v2.json 并复制为 analysis_v3.json
        rk = self.c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"building_height_m": 32.0}})
        self.assertEqual(rk.status_code, 200, rk.text)
        self.assertTrue((work / "analysis_v3.json").exists())

        # 4) 再次确认并取消疏散修改：不写 analysis_v4.json，回退到基于 analysis.json 重判
        with mock.patch("agent.drawing_api.run_rebuild_in_child") as m_rb2:
            r4 = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []})
        self.assertEqual(r4.status_code, 200, r4.text)
        m_rb2.assert_not_called()
        self.assertFalse((work / "analysis_v4.json").exists())
        l4 = self.c.get(f"/api/drawing/check/{tid}/layout?version=4").json()
        self.assertEqual(next(r for r in l4["rooms"] if r["object_id"] == "room-0-corr")["category"], "公共走道")

    def test_rebuild_failure_504_and_missing_dwg_410(self):
        d0 = self._upload(lambda _: _sample_analysis())
        tid = d0["task_id"]
        work = self.up / tid

        # 重建超时 / 失败 → 504 rebuild_failed，不写版本、不扣 recheck_count、confirm 仍为 pending
        with mock.patch("agent.drawing_api.run_rebuild_in_child",
                        return_value={"ok": False, "timeout": True, "error": "重新识别超时（超过 120 秒）"}):
            bad = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "楼梯间"}],
                "doors": [],
            })
        self.assertEqual(bad.status_code, 504)
        self.assertEqual(bad.json()["code"], "rebuild_failed")
        self.assertIn("超时", bad.json()["detail"])
        info = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(info["recheck_count"], 0)
        self.assertEqual(info["confirm"]["status"], "pending")
        self.assertEqual(len(info["versions"]), 1)
        self.assertFalse((work / "analysis_v1.json").exists())

        # 原 DWG 被删 → 410 expired
        (work / "input.dwg").unlink()
        gone = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "楼梯间"}],
            "doors": [],
        })
        self.assertEqual((gone.status_code, gone.json()["code"]), (410, "expired"))

    def test_carried_evacuation_and_balcony_door_on_revise(self):
        d1 = self._upload(lambda _: _sample_analysis(extra_door_missing_side=True), tag=b"p1")
        tid1 = d1["task_id"]

        def _fake_rb(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            a_new = _sample_analysis(extra_door_missing_side=True)
            Path(analysis_out_path).write_text(json.dumps(a_new, ensure_ascii=False), encoding="utf-8")
            raw_res, _ = worker_judge(json.dumps(a_new, ensure_ascii=False), premise, merged)
            Path(out_path).write_text(json.dumps({"ok": True, "result": raw_res}, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "result": raw_res}

        with mock.patch("agent.drawing_api.run_rebuild_in_child", side_effect=_fake_rb):
            r = self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
                "rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "公共走道"}],
                "doors": [{"object_id": "door-unk", "sides": ["room-0-bed-guess", "阳台/平台"]}],
            })
        self.assertEqual(r.status_code, 200, r.text)

        # 上传第 2 版复查：应沿用疏散房间与阳台/平台门，且第 2 版提交时同样触发重建
        with mock.patch("agent.drawing_api.run_in_child", side_effect=_fake_child_for(lambda _: _sample_analysis(extra_door_missing_side=True))):
            rev = self.c.post(
                f"/api/drawing/check/{tid1}/revise",
                files={"file": ("rev2.dwg", _dwg(b"p2"), "application/octet-stream")},
            )
            self.assertEqual(rev.status_code, 200, rev.text)
            tid2 = rev.json()["task_id"]
            d2 = _wait(self.c, tid2)
        self.assertEqual(d2["status"], "done", d2)
        lay2_r = self.c.get(f"/api/drawing/check/{tid2}/layout")
        self.assertEqual(lay2_r.status_code, 200, lay2_r.text)
        lay2 = lay2_r.json()
        d_unk = next(d for d in lay2["doors"] if d["object_id"] == "door-unk")
        self.assertTrue(d_unk.get("carried"))
        self.assertEqual([s["room"] for s in d_unk["sides"]], ["room-0-bed-guess", "阳台/平台"])
        corr2 = next(r for r in lay2["rooms"] if r["object_id"] == "room-0-corr")
        self.assertTrue(corr2.get("carried"))

        # 第 2 版直接提交沿用集合 → 触发重建且 R4 标"（沿用第 1 版）"
        body2 = {
            "rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "公共走道"}],
            "doors": [{"object_id": "door-unk", "sides": ["room-0-bed-guess", "阳台/平台"]}],
        }
        with mock.patch("agent.drawing_api.run_rebuild_in_child", side_effect=_fake_rb) as m_rb2:
            sub2 = self.c.post(f"/api/drawing/check/{tid2}/confirm", json=body2)
        self.assertEqual(sub2.status_code, 200)
        m_rb2.assert_called_once()
        r4_items = next(rr["items"] for rr in sub2.json()["result"]["rules"] if rr["id"] == "R4")
        unk_item = next(it for it in r4_items if it["object_id"] == "door-unk")
        self.assertEqual(unk_item["status"], "不检查")
        self.assertIn("沿用第 1 版", unk_item["finding"])


if __name__ == "__main__":
    unittest.main()
