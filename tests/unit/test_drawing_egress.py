# -*- coding: utf-8 -*-
"""V0.3 疏散规则：疏散模型接入（含超时与出错的降级）、单元口径、建筑高度来源与用户补充、R13–R16 各情形与误差带、推测空间的说明、定位图。

接入测试的夹具用 ezdxf 构造（tests/unit/drawing_fixtures/builder.py 的 apartment）；判定的边界用手工写的疏散模型结果。
运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_egress -v
"""
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from drawing import figures as F
from drawing.egress.model import _merge_components
from drawing.egress.paths import clearances, inner_walls
from drawing.rules import corrections, run_rules
from drawing.rules import r_egress as E
from drawing.rules.common import FAIL, NOT_APPLICABLE, PASS, UNKNOWN, Premise
from drawing.worker import judge
from tests.unit.drawing_fixtures.builder import apartment, rule, run


# ---------------------------------------------------------------- 手工疏散模型
def path(unit, length, door=None, status="已求出", guessed=(), clear=None):
    return {"unit": unit, "door": door or f"door-{unit}", "status": status, "exit_kind": "楼梯间门", "length_m": length if status == "已求出" else None,
            "points": [[0, 0], [length * 1000 if length else 0, 0]], "inferred_spaces": list(guessed), "clearances": clear or {}}


def view(units=(), paths=(), ante=(), swings=(), spaces=(), outdoor=(), ground=False, doors=None, title="标准层平面图", floors=(3,), stairs=None):
    hs = [h for u in units for h in u["households"]]
    return {"index": 1, "title": title, "floors": list(floors), "ground": ground, "spaces": list(spaces), "units": list(units), "paths": list(paths), "antechambers": list(ante),
            "door_swings": list(swings), "outdoor_doors": list(outdoor), "stairs": stairs if stairs is not None else [{"id": "S1", "doors": ["d"], "door_sides": ["R1"]}],
            "unit_doors": doors if doors is not None else [{"unit": h, "door": f"door-{h}", "status": "已识别", "x": 0, "y": 0} for h in hs], "unit_check": {"status": "按连通分组"}, "exits": [], "unrecognized": []}


def unit(hs=("U1", "U2"), exits=1, area=400.0, basis="外墙外轮廓", scissors=()):
    return {"id": "单元1", "households": list(hs), "stairs": ["S1"], "stair_count": exits, "exit_count": exits, "forms": ["封闭"], "floor_area_m2": area, "area_basis": basis, "maybe_scissors": list(scissors), "spaces": []}


def analysis(views, height=None, **extra):
    h = {"value_m": None, "source": None, "basis": "读不到"} if height is None else height
    return {"egress": {"status": "完成", "reason": "", "height": h, "views": views}, **extra}


def text_h(v):
    return {"value_m": v, "source": "文字", "basis": "图中文字"}


def est_h(v):
    return {"value_m": v, "source": "推算", "basis": "最高楼面标高"}


def r13(a, premise=None):
    return next(i for i in E.run_r13(a, premise or Premise(stair_type="公共"))["items"] if i["item"].startswith("单元"))


def one(dist, exits=1, height=None, area=400.0, basis="外墙外轮廓", **kw):
    return analysis([view([unit(exits=exits, area=area, basis=basis, **kw)], [path("U1", dist)])], height)


class TestR13(unittest.TestCase):
    def test_two_exits_pass_regardless(self):
        self.assertEqual(r13(one(40, exits=2))["status"], PASS)

    def test_low_rise_distance_thresholds(self):
        self.assertEqual(r13(one(15.21, height=text_h(20)))["status"], FAIL)
        self.assertEqual(r13(one(15.2, height=text_h(20)))["status"], UNKNOWN)        # 误差带内
        self.assertEqual(r13(one(14.8, height=text_h(20)))["status"], UNKNOWN)
        self.assertEqual(r13(one(14.79, height=text_h(20)))["status"], PASS)

    def test_mid_rise_distance_thresholds(self):
        self.assertEqual(r13(one(10.21, height=text_h(40)))["status"], FAIL)
        self.assertEqual(r13(one(10.0, height=text_h(40)))["status"], UNKNOWN)
        self.assertEqual(r13(one(9.79, height=text_h(40)))["status"], PASS)

    def test_high_rise_needs_two(self):
        self.assertEqual(r13(one(3, height=text_h(54.01)))["status"], FAIL)
        self.assertEqual(r13(one(3, height=text_h(54)))["status"], PASS)             # 54 m 属于"不大于 54 m"

    def test_area(self):
        self.assertEqual(r13(one(3, height=text_h(20), area=700))["status"], FAIL)
        self.assertEqual(r13(one(3, height=text_h(20), area=650))["status"], UNKNOWN)
        self.assertEqual(r13(one(3, height=text_h(20), area=630))["status"], PASS)

    def test_split_area_band_is_wider(self):
        split = "外墙外轮廓与其他 1 个单元相连，按房间外扩 300 mm 切分（近似）"
        self.assertEqual(r13(one(3, height=text_h(20), area=625, basis=split))["status"], UNKNOWN)      # ±5%
        self.assertEqual(r13(one(3, height=text_h(20), area=610, basis=split))["status"], PASS)
        self.assertEqual(r13(one(3, height=text_h(20), area=690, basis=split))["status"], FAIL)

    def test_height_unknown_consistent_bands_adopted(self):
        self.assertEqual(r13(one(16))["status"], FAIL)                               # 无论多高都须设 2 个
        self.assertEqual(r13(one(16, area=700))["status"], FAIL)

    def test_height_unknown_inconsistent_asks_user(self):
        it = r13(one(8))
        self.assertEqual(it["status"], UNKNOWN)
        self.assertIn("请补充建筑高度", it["finding"])

    def test_estimated_height_caps_only_when_dependent(self):
        a = r13(one(3, height=est_h(88)))
        self.assertEqual(a["status"], UNKNOWN)
        self.assertIn("由推算得出的结论最多为需核对", a["finding"])
        self.assertEqual(r13(one(3, height=est_h(10)))["status"], UNKNOWN)
        self.assertEqual(r13(one(3, exits=2, height=est_h(88)))["status"], PASS)       # 不依赖高度
        self.assertEqual(r13(one(16, height=est_h(10)))["status"], FAIL)               # 三档都须设，不依赖高度

    def test_unresolved_path(self):
        v = view([unit()], [path("U1", 5), path("U2", None, status="未识别")])
        it = r13(analysis([v], text_h(20)))
        self.assertEqual(it["status"], UNKNOWN)
        self.assertIn("未求出", it["finding"])
        # 已求出的路线已经超限：不受未求出的影响
        v = view([unit()], [path("U1", 16), path("U2", None, status="未识别")])
        self.assertEqual(r13(analysis([v], text_h(20)))["status"], FAIL)

    def test_scissors_hint(self):
        it = r13(one(16, height=text_h(20), scissors=["S1"]))
        self.assertEqual(it["status"], UNKNOWN)
        self.assertIn("可能为剪刀楼梯", it["finding"])

    def test_inferred_note_and_normal_verdict(self):
        v = view([unit()], [path("U1", 16, guessed=["G1"])])
        it = r13(analysis([v], text_h(20)))
        self.assertEqual(it["status"], FAIL)                                         # 推测空间按规则正常判定（第七节第 2 条）
        self.assertIn("路线经过系统补出的空间", it["finding"])

    def test_no_exit_is_unknown_not_fail(self):
        self.assertEqual(r13(one(3, exits=0, height=text_h(20)))["status"], UNKNOWN)

    def test_orphan_household(self):
        v = view([], [], doors=[{"unit": "U1", "door": None, "status": "未识别", "x": None, "y": None}], stairs=[{"id": "S1", "doors": ["d"], "door_sides": ["R1"]}])
        self.assertEqual(E.run_r13(analysis([v]), Premise(stair_type="公共"))["status"], UNKNOWN)


class TestHeightSource(unittest.TestCase):
    def test_order(self):
        a = analysis([], text_h(20))
        self.assertEqual(E.height_of(a)["source"], "文字")
        self.assertEqual(E.height_of(a, Premise(building_height_m=33))["value_m"], 33)
        a["user"] = {"building": {"building_height_m": 60}}
        h = E.height_of(a, Premise(building_height_m=33))
        self.assertEqual((h["value_m"], h["source"]), (60, "用户提供"))                 # 重新检查的修正优先于上传时填写

    def test_user_value_noted(self):
        a = one(8)
        it = r13(a, Premise(stair_type="公共", building_height_m=20))
        self.assertEqual(it["status"], PASS)
        self.assertTrue(it["user_provided"])
        self.assertIn("依据用户提供的信息", it["finding"])

    def test_recheck_correction_allowed(self):
        a = {**one(8), "levels": {}}
        new = corrections.validate({"building": {"building_height_m": 45}}, a)
        self.assertEqual(new["building"]["building_height_m"], 45)
        with self.assertRaises(corrections.CorrectionError):
            corrections.validate({"building": {"building_height_m": 900}}, a)
        chg = corrections.changes(a, corrections.merge({}, new), {"building_height_m": 30})
        self.assertIn("30.00 m → 45.00 m", chg[0]["text"])

    def test_judge_uses_premise_and_correction(self):
        text = json.dumps({**one(8), "whole": {"status": "正常", "issues": []}}, ensure_ascii=False)
        with mock.patch("drawing.worker.attach_figures", side_effect=lambda r, a: r, create=True):
            r0, _ = judge(text, {"stair_type": "公共"})
            r1, _ = judge(text, {"stair_type": "公共", "building_height_m": 20})
            r2, _ = judge(text, {"stair_type": "公共", "building_height_m": 20}, {"building": {"building_height_m": 60}})
        self.assertEqual(rule(r0, "R13")["status"], UNKNOWN)
        self.assertEqual(rule(r1, "R13")["status"], PASS)
        self.assertEqual(rule(r2, "R13")["status"], FAIL)
        self.assertEqual(r1["building_info"]["building_height_source"], "用户提供")

    def test_premise_range(self):
        with self.assertRaises(ValueError):
            Premise(building_height_m=0.5).validate()


# ---------------------------------------------------------------- R14
def ante(area, short, stair=True, elev=True, fire=True, rect=1.0, conf="高", cat="合用前室"):
    return {"id": "R1", "name": "合用前室", "category": cat, "area_m2": area, "short_side_m": short, "rect_ratio": rect, "confidence": conf, "x": 0, "y": 0, "object_id": "room-x",
            "outline": [[0, 0], [1000, 0], [1000, 1000]], "to_stair": stair, "to_elevator": elev, "fire_elevator": fire}


def j14(*a, **k):
    return E.judge_ante(ante(*a, **k))[0]


class TestR14(unittest.TestCase):
    def test_shared(self):
        self.assertEqual(j14(5.5, 3.0), FAIL)
        self.assertEqual(j14(6.0, 3.0), UNKNOWN)         # ±max(0.05, 1%)
        self.assertEqual(j14(6.1, 3.0), PASS)
        self.assertEqual(j14(11.0, 2.0), FAIL)           # 合用前室同样查短边 2.4 m（第七节第 3 条）
        self.assertEqual(j14(11.0, 2.4), UNKNOWN)        # ±20 mm
        self.assertEqual(j14(11.0, 2.43), PASS)

    def test_smoke_stair_only(self):
        self.assertEqual(j14(4.2, 1.5, elev=False, fire=None), FAIL)
        self.assertEqual(j14(4.5, 1.5, elev=False, fire=None), UNKNOWN)
        self.assertEqual(j14(4.6, 1.5, elev=False, fire=None), PASS)     # 防烟楼梯间前室不查短边

    def test_fire_elevator_only(self):
        self.assertEqual(j14(5.0, 3.0, stair=False), FAIL)
        self.assertEqual(j14(6.5, 2.0, stair=False), FAIL)
        self.assertEqual(E.judge_ante(ante(5.0, 3.0, stair=False))[2]["clause_id"], "2.2.8")

    def test_fire_unknown(self):
        self.assertEqual(j14(4.2, 3.0, fire=None), FAIL)                 # 只按防烟楼梯间前室判问题
        self.assertEqual(j14(5.0, 3.0, fire=None), UNKNOWN)              # 4.5–6.0 需核对
        self.assertEqual(j14(5.0, 2.0, fire=None), UNKNOWN)              # D6：5.00 m²、短边 2.0 m
        self.assertEqual(j14(6.25, 2.5, fire=None), PASS)                # D6：6.25 m²、短边 2.5 m
        self.assertEqual(j14(7.0, 2.0, fire=None), UNKNOWN)              # 短边不足只能需核对

    def test_non_rect(self):
        self.assertEqual(j14(7.73, 2.5, rect=0.85), UNKNOWN)             # D5
        self.assertEqual(j14(7.73, 2.0, rect=0.85), FAIL)                # 最小外接矩形都不足：明显不足

    def test_ordinary_elevator_lobby_not_checked(self):
        self.assertIsNone(E.judge_ante(ante(3.0, 1.0, stair=False, fire=False)))

    def test_guessed_name_caps_fail(self):
        a = analysis([view(ante=[ante(5.0, 3.0, conf="中")])])
        r = E.run_r14(a, Premise(stair_type="公共"))
        self.assertEqual(r["status"], UNKNOWN)
        self.assertIn("房间名称为推测", r["items"][0]["finding"])

    def test_guessed_name_with_doors_to_stair_and_elevator_below_smoke_limit(self):
        """G04：名称推测，但门通楼梯间与电梯，面积 < 4.5 m²：不管是否合用都不满足，判问题。"""
        r = E.run_r14(analysis([view(ante=[ante(3.75, 1.5, fire=None, conf="中")])]), Premise(stair_type="公共"))
        self.assertEqual(r["items"][0]["status"], FAIL)
        r = E.run_r14(analysis([view(ante=[ante(3.75, 1.5, elev=False, fire=None, conf="中")])]), Premise(stair_type="公共"))
        self.assertEqual(r["items"][0]["status"], UNKNOWN)                                                # 只通楼梯：还是推测

    def test_ask_fire_elevator_text(self):
        """第 65 条的说明。"""
        f = E.judge_ante(ante(5.0, 2.0, fire=None))[1]
        self.assertTrue(f.startswith("图上未标注是否为消防电梯，请核对；如是，面积与短边均不满足合用前室的要求"), f)
        self.assertIn("如是，面积不满足", E.judge_ante(ante(5.0, 3.0, fire=None))[1])
        self.assertIn("如是，短边不满足", E.judge_ante(ante(7.0, 2.0, fire=None))[1])

    def test_user_says_fire_elevator(self):
        """修正项：用户说明电梯是否为消防电梯（重新检查不重跑疏散模型，只改判定）。"""
        a = analysis([view(ante=[ante(5.0, 2.0, fire=None, conf="中")])])
        p = Premise(stair_type="公共")
        self.assertEqual(E.run_r14(a, p)["items"][0]["status"], UNKNOWN)
        a["user"] = {"objects": {"room-x": {"fire_elevator": True}}}
        it = E.run_r14(a, p)["items"][0]
        self.assertEqual(it["status"], FAIL)
        self.assertIn("依据用户提供的信息", it["finding"])
        self.assertTrue(it["user_provided"])
        a["user"] = {"objects": {"room-x": {"fire_elevator": False}}}
        it = E.run_r14(a, p)["items"][0]
        self.assertEqual(it["status"], PASS)                                                              # 防烟楼梯间前室 4.5 m²，不查短边
        self.assertIn("依据用户提供的信息", it["finding"])

    def test_correction_validate(self):
        from drawing.rules.corrections import CorrectionError, changes, validate
        room = {"id": "R1", "object_id": "room-x", "name": "电梯前室", "category": None, "outline": [[0, 0], [1, 0], [1, 1]]}
        other = {**room, "id": "R2", "object_id": "room-y", "name": "卧室"}
        a = {"plan": {"views": [{"title": "标准层", "rooms": [room, other], "units": []}]}, "egress": {"views": [{"antechambers": [{"object_id": "room-x", "fire_elevator": None}]}]}}
        out = validate({"objects": [{"object_id": "r14-room-x", "fire_elevator": True}]}, a)              # 检查项编号也能用
        self.assertEqual(out["objects"], {"room-x": {"fire_elevator": True}})
        self.assertIn("该电梯是否为消防电梯", changes(a, out, {})[0]["text"])
        self.assertIn("未识别 → 是", changes(a, out, {})[0]["text"])
        with self.assertRaises(CorrectionError):
            validate({"objects": [{"object_id": "room-y", "fire_elevator": True}]}, a)                    # 不是前室

    def test_no_antechamber(self):
        r = E.run_r14(analysis([view()]), Premise(stair_type="公共"))
        self.assertEqual(r["status"], PASS)
        self.assertIn("没有识别出前室", r["items"][0]["finding"])


# ---------------------------------------------------------------- R15
def swing(direction, kind="楼梯间门", to="楼梯间", want="楼梯间", lobby=False):
    return {"door": "door-1", "x": 0, "y": 0, "kind": kind, "door_kind": "单扇平开", "opens_to": "R", "opens_to_name": to, "direction": direction, "want": "R2", "want_name": want, "want_pt": [100, 0], "ground_lobby": lobby}


class TestR15(unittest.TestCase):
    def st(self, *a, **k):
        return E.run_r15(analysis([view(swings=[swing(*a, **k)])]), Premise(stair_type="公共"))["items"][0]

    def test_directions(self):
        self.assertEqual(self.st("朝疏散方向")["status"], PASS)
        it = self.st("与疏散方向相反", to="走道")
        self.assertEqual(it["status"], FAIL)
        self.assertIn("应开向楼梯间", it["finding"])
        self.assertEqual(it["clause"]["clause_id"], "7.1.6")

    def test_unreadable(self):
        self.assertEqual(self.st("未识别", to=None)["status"], UNKNOWN)

    def test_ground_lobby_opens_to_lobby(self):
        """第 63 条：首层楼梯间通门厅（或走道）的门，向门厅一侧开为正确，开向楼梯间判问题。"""
        self.assertEqual(self.st("朝疏散方向", to="门厅", lobby=True)["status"], PASS)
        it = self.st("与疏散方向相反", to="楼梯间", want="大堂", lobby=True)
        self.assertEqual(it["status"], FAIL)
        self.assertIn("应开向大堂", it["finding"])

    def _refuge(self, title, to="消防前室", cat="消防电梯前室", kind="楼梯间门（前室内）", direction="与疏散方向相反"):
        s = swing(direction, kind=kind, to=to, want="楼梯间")
        s["opens_to"] = "A1"
        sp = {"id": "A1", "name": to, "category": cat, "confidence": "高", "outline": [[0, 0], [1000, 0], [1000, 1000]]}
        v = view(swings=[s], spaces=[sp])
        v["title"] = title
        return E.run_r15(analysis([v]), Premise(stair_type="公共"))["items"][0]

    def test_refuge_floor_title(self):
        """第 70 条：图名含"避难"，楼梯间门开向（兼作避难间的）前室不判反向。"""
        it = self._refuge("十六层（避难间）平面图")
        self.assertEqual(it["status"], PASS)
        self.assertIn("避难层：门开向避难间", it["finding"])

    def test_refuge_room_name(self):
        """门的另一侧房间名含"避难"：图名不含也不判反向。"""
        self.assertEqual(self._refuge("标准层平面图", to="避难间", cat="未命名公共区域")["status"], PASS)

    def test_refuge_only_for_stair_door_to_antechamber(self):
        self.assertEqual(self._refuge("标准层平面图")["status"], FAIL)                                     # 普通楼层照判
        self.assertEqual(self._refuge("十六层（避难间）平面图", to="走道", cat="公共走道")["status"], FAIL)   # 避难层开向走道：不是避难间
        self.assertEqual(self._refuge("十六层（避难间）平面图", kind="前室入口门")["status"], FAIL)          # 前室入口门不在例外内
        self.assertEqual(self._refuge("十六层（避难间）平面图", kind="楼梯间通室外的门")["status"], FAIL)

    def test_refuge_exempt_helper(self):
        s = swing("与疏散方向相反", kind="楼梯间门（前室内）", to="消防前室", want="楼梯间")
        s["opens_to"] = "A1"
        v = {"title": "十六层（避难间）平面图", "spaces": [{"id": "A1", "category": "消防电梯前室"}]}
        self.assertTrue(E.refuge_exempt(v, s))
        v["title"] = "标准层平面图"
        self.assertFalse(E.refuge_exempt(v, s))

    def test_outdoor_door_must_open_out(self):
        self.assertEqual(self.st("与疏散方向相反", kind="楼梯间通室外的门", to="楼梯间", want="室外")["status"], FAIL)


# ---------------------------------------------------------------- R16
def corridor(width, inferred=False, conf="高", name="走道"):
    sp = {"id": "C1", "name": name, "category": "公共走道", "confidence": conf, "outline": [[0, 0], [1000, 0], [1000, 1000]]}
    if inferred:
        sp["inferred"] = True
    p = path("U1", 5, clear={"C1": {"width_m": width, "at": [0, 0], "seg": [[0, 0], [0, 1000]]}})
    return analysis([view([unit(("U1",))], [p, path("U1", 6, door="d2", clear={"C1": {"width_m": width + 0.5, "at": [1, 0], "seg": [[1, 0], [1, 1000]]}})], spaces=[sp])])


class TestR16(unittest.TestCase):
    def st(self, a):
        return E.run_r16(a, Premise(stair_type="公共"))["items"][0]

    def test_corridor_band(self):
        self.assertEqual(self.st(corridor(1.0))["status"], FAIL)
        self.assertEqual(self.st(corridor(1.09))["status"], UNKNOWN)
        self.assertEqual(self.st(corridor(1.12))["status"], UNKNOWN)
        self.assertEqual(self.st(corridor(1.15))["status"], PASS)

    def test_takes_narrowest_across_routes(self):
        self.assertEqual(self.st(corridor(1.15))["width_m"], 1.15)

    def test_inferred_normal_verdict_with_note(self):
        it = self.st(corridor(1.0, inferred=True, conf="推测"))
        self.assertEqual(it["status"], FAIL)
        self.assertIn("路线经过系统补出的空间", it["finding"])

    def test_unnamed_low_confidence_capped(self):
        self.assertEqual(self.st(corridor(1.0, conf="低", name=None))["status"], UNKNOWN)

    def door_item(self, block, opening=None):
        d = {"object_id": "door-9", "width_mm": block, "opening": {"width_mm": opening, "status": "量得出"} if opening else {}}
        v = view(outdoor=[{"door": "door-9", "x": 0, "y": 0, "width_mm": block, "room": "L", "room_name": "门厅", "via": "门厅", "component": 0, "stair": None}], ground=True, title="一层平面图", floors=[1])
        return E.run_r16(analysis([v], doors={"doors": [d]}), Premise(stair_type="公共"))["items"][0]

    def test_outdoor_door(self):
        self.assertEqual(self.door_item(1000)["status"], FAIL)
        self.assertEqual(self.door_item(1100)["status"], UNKNOWN)
        self.assertEqual(self.door_item(1500)["status"], PASS)

    def test_outdoor_door_block_vs_opening(self):
        self.assertEqual(self.door_item(1500, 1000)["status"], FAIL)      # 较小值不足：判问题
        self.assertEqual(self.door_item(1500, 1300)["status"], UNKNOWN)   # 不一致但都够：需核对
        self.assertEqual(self.door_item(1500, 1490)["status"], PASS)      # 容差内


# ---------------------------------------------------------------- 不可用、不适用、单元
class TestGuards(unittest.TestCase):
    def test_no_egress(self):
        for fn in (E.run_r13, E.run_r14, E.run_r15, E.run_r16):
            r = fn({}, Premise(stair_type="公共"))
            self.assertEqual(r["status"], UNKNOWN)
            self.assertIn("疏散模型不可用", r["items"][0]["finding"])

    def test_timeout_status(self):
        r = E.run_r13({"egress": {"status": "超时", "reason": "疏散模型超过 30 秒上限，结果作废", "views": []}}, Premise())
        self.assertIn("超过 30 秒", r["items"][0]["finding"])

    def test_skipped_views_not_silent(self):
        a = analysis([view([unit()], [path("U1", 5)]), {"index": 2, "title": "顶层平面图", "skipped": "墙线不足"}], text_h(20))
        items = E.run_r13(a, Premise(stair_type="公共"))["items"]
        self.assertTrue(any(i["item"] == "未建出平面模型的平面" and i["status"] == UNKNOWN for i in items))

    def low_rise(self, **kw):
        return analysis([view(doors=[{"unit": "U1", "door": None, "status": "未识别"}], stairs=[], **kw)], text_h(14))

    def test_not_applicable(self):
        self.assertEqual(E.run_r13(self.low_rise(), Premise(stair_type="套内"))["status"], NOT_APPLICABLE)
        self.assertEqual(E.run_r13(self.low_rise(), Premise(stair_type="不确定"))["status"], NOT_APPLICABLE)
        self.assertIn("不适用：套内楼梯", E.run_r13(self.low_rise(), Premise(stair_type="套内"))["items"][0]["finding"])

    def test_public_premise_never_not_applicable(self):
        self.assertEqual(E.run_r13(self.low_rise(), Premise(stair_type="公共"))["status"], UNKNOWN)

    def test_tall_or_unknown_height_not_auto_not_applicable(self):
        a = analysis([view(doors=[{"unit": "U1", "door": None, "status": "未识别"}], stairs=[])], text_h(60))
        self.assertEqual(E.run_r13(a, Premise(stair_type="不确定"))["status"], UNKNOWN)
        a = analysis([view(doors=[{"unit": "U1", "door": None, "status": "未识别"}], stairs=[])])
        self.assertEqual(E.run_r13(a, Premise(stair_type="不确定"))["status"], UNKNOWN)

    def test_public_space_blocks_not_applicable(self):
        a = self.low_rise(spaces=[{"id": "C", "name": "走道", "category": "公共走道", "outline": []}])
        self.assertEqual(E.run_r13(a, Premise(stair_type="不确定"))["status"], UNKNOWN)


class TestUnitMerge(unittest.TestCase):
    def test_shared_stair_merges(self):
        self.assertEqual(_merge_components([["a"], ["b"]], [{"components": [0, 1]}]), [[0, 1]])          # D5 两翼
        self.assertEqual(_merge_components([["a"], ["b"], ["c"]], [{"components": [0, 1]}, {"components": [0, 2]}]), [[0, 1, 2]])    # D2 避难层
        self.assertEqual(_merge_components([["a"], ["b"]], [{"components": [0]}, {"components": [1]}]), [[0], [1]])


# ---------------------------------------------------------------- 接入流程（ezdxf）
def public_plan(stair_left=True, title="标准层平面图 1:100", corridor_h=1600):
    """走道两侧各一户，走道一端是楼梯间。门块的开启弧线朝 -x（竖向门）：stair_left=True 时朝向楼梯间。"""
    sx = (-3000, 0) if stair_left else (12000, 15000)
    door_x = 0 if stair_left else 12000
    rooms = [("走道", (0, 0, 12000, corridor_h)), ("楼梯间", (sx[0], 0, sx[1], 4000)),
             ("起居室", (0, corridor_h, 4000, corridor_h + 4000)), ("卧室", (4000, corridor_h, 7000, corridor_h + 4000)),
             ("起居室", (0, -4000, 4000, 0)), ("卧室", (4000, -4000, 7000, 0))]
    doors = [(door_x, corridor_h / 2, 1000, "v"), (2000, corridor_h, 1000, "h"), (4000, corridor_h + 2000, 900, "v"), (2000, 0, 1000, "h"), (4000, -2000, 900, "v")]
    return apartment(rooms, doors, title_text=title, door_thick=1000)      # 门块 Y 缩放 = 门宽，开启弧线才看得出方向（与天正门块一致）


class TestIntegration(unittest.TestCase):
    def test_in_analysis_and_rules(self):
        a, r = run(public_plan(), stair_type="公共")
        e = a["egress"]
        self.assertEqual(e["status"], "完成")
        self.assertIn("seconds", e)
        v = e["views"][0]
        self.assertEqual([s["form"] for s in v["stairs"]], ["封闭"])
        self.assertEqual(len(v["units"]), 1)
        self.assertEqual(len(v["units"][0]["households"]), 2)
        self.assertTrue(all(p["status"] == "已求出" for p in v["paths"]))
        self.assertEqual(rule(r, "R13")["items"][0]["status"], UNKNOWN)                 # 读不到高度，1 个出口
        self.assertEqual(rule(r, "R15")["status"], PASS)
        self.assertEqual(rule(r, "R16")["status"], PASS)
        json.dumps(e, ensure_ascii=False)                                             # 能写进读图明细

    def test_user_height_changes_only_r13(self):
        a, r0 = run(public_plan(), stair_type="公共")
        r1 = run_rules(a, Premise(stair_type="公共", building_height_m=20))
        self.assertEqual(rule(r1, "R13")["status"], PASS)
        self.assertEqual(rule(r1, "R16"), rule(r0, "R16"))

    def test_reverse_door_fails(self):
        _, r = run(public_plan(stair_left=False), stair_type="公共")
        self.assertEqual(rule(r, "R15")["status"], FAIL)

    def test_narrow_corridor_fails(self):
        _, r = run(public_plan(corridor_h=1100), stair_type="公共")
        it = next(i for i in rule(r, "R16")["items"] if "走道" in i["item"])
        self.assertEqual(it["status"], FAIL)
        self.assertEqual(it["width_m"], 0.9)

    def test_inner_wall_counts_for_clearance(self):
        """G06：墙端留缺口，墙线落在走道轮廓内，净宽量到这条墙线（路线上）；路线与面积不受影响。"""
        from shapely.geometry import Polygon
        poly = Polygon([(0, 0), (6000, 0), (6000, 1500), (0, 1500)])
        lines = [((500, 1000), (5500, 1000)), ((0, 0), (6000, 0)), ((3000, 1200), (3100, 1200))]
        inner = inner_walls(poly, lines, 300, 30)
        self.assertAlmostEqual(inner.length, 5000)                                                      # 边界上的线、过短的线都不算
        got = clearances([(100, 300), (5900, 300)], [("C", poly)], 300, 300, inner={"C": inner})["C"]
        self.assertAlmostEqual(got["width_mm"], 1000)
        self.assertTrue(got["inner_wall"])
        got = clearances([(100, 300), (5900, 300)], [("C", poly)], 300, 300)["C"]
        self.assertAlmostEqual(got["width_mm"], 1500)
        self.assertFalse(got["inner_wall"])
        self.assertIsNone(inner_walls(poly, lines[1:2], 300, 30))

    def test_timeout_degrades(self):
        d = public_plan()
        a0, r0 = run(d, stair_type="公共")
        with mock.patch.dict(os.environ, {"DRAWING_EGRESS_TIMEOUT_S": "0"}), mock.patch("drawing.egress.integrate.time.time", side_effect=iter(range(0, 100000, 10)).__next__):
            a, r = run(d, stair_type="公共")
        self.assertEqual(a["egress"]["status"], "超时")
        self.assertEqual(a["egress"]["views"], [])
        for rid in ("R13", "R14", "R15", "R16"):
            self.assertEqual(rule(r, rid)["status"], UNKNOWN)
        self.assertEqual(rule(r, "R8"), rule(r0, "R8"))                                # 其余规则不受影响
        self.assertEqual(rule(r, "R4"), rule(r0, "R4"))

    def test_error_degrades(self):
        d = public_plan()
        _, r0 = run(d, stair_type="公共")
        with mock.patch("drawing.egress.integrate.build", side_effect=RuntimeError("坏了")):
            a, r = run(d, stair_type="公共")
        self.assertEqual(a["egress"]["status"], "出错")
        self.assertEqual(rule(r, "R15")["status"], UNKNOWN)
        self.assertEqual(rule(r, "R8"), rule(r0, "R8"))

    def test_plan_failure_propagates(self):
        with mock.patch("drawing.plan.integrate.build_plan", side_effect=RuntimeError("坏了")):
            a, r = run(public_plan(), stair_type="公共")
        self.assertEqual(a["egress"]["status"], "未建模")
        self.assertEqual(rule(r, "R13")["status"], UNKNOWN)

    def test_deterministic(self):
        a1, r1 = run(public_plan(), stair_type="公共")
        a2, r2 = run(public_plan(), stair_type="公共")
        strip = lambda e: {k: v for k, v in e.items() if k != "seconds"}  # noqa: E731
        self.assertEqual(json.dumps(strip(a1["egress"]), sort_keys=True, ensure_ascii=False), json.dumps(strip(a2["egress"]), sort_keys=True, ensure_ascii=False))
        self.assertEqual(rule(r1, "R13"), rule(r2, "R13"))

    def test_figures_and_handles(self):
        a, r = run(public_plan(stair_left=False), stair_type="公共")
        loc = F.Locator(a)
        it = next(i for i in rule(r, "R15")["items"] if i["status"] == FAIL)
        self.assertTrue(it["object_id"].startswith("r15-"))
        self.assertTrue(it.get("handle"))
        spec = loc.spec(it)
        self.assertTrue(any("arrow" in m for m in spec["detail"]["marks"]))
        r13_it = next(i for i in rule(r, "R13")["items"] if i["item"].startswith("单元"))
        marks = loc.spec(r13_it)["detail"]["marks"]
        self.assertTrue(any("route" in m and m["label"].endswith(" m") for m in marks))
        r16_it = next(i for i in rule(r, "R16")["items"] if "走道" in i["item"])
        self.assertTrue(any("route" in m for m in loc.spec(r16_it)["detail"]["marks"]))

    def test_figure_svg_escapes_label(self):
        svg = F._marks_svg([{"route": [[0, 0], [10, 0]], "label": "<script>", "at": [0, 0]}, {"arrow": [[0, 0], [10, 0]], "label": "a&b", "at": [1, 1]}], lambda x: x, lambda y: y, 1.0)
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)

    def test_overview(self):
        a, r = run(public_plan(), stair_type="公共")
        ov = E.egress_overview(a, {"stair_type": "公共"})
        self.assertTrue(ov["available"])
        u = ov["units"][0]
        self.assertEqual((u["households"], u["stairs"], u["exits"], u["must_two"]), (2, 1, 1, "待定"))
        self.assertIsNotNone(u["farthest_m"])
        ov = E.egress_overview(a, {"stair_type": "公共", "building_height_m": 20})
        self.assertEqual(ov["units"][0]["must_two"], "否")
        self.assertEqual(E.egress_overview(a, {"stair_type": "套内"})["reason"], "不适用：套内楼梯")


class TestEvalHandleMatch(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_prefers_handle(self):
        from eval.drawing_eval import handles_of, seeded_item_check
        self.assertEqual(handles_of("1342c、1342F, 13432"), {"1342C", "1342F", "13432"})
        loc = {"view": "标准层平面图", "rooms": "卧室", "text": "标准层平面图 / 卧室"}
        rule_ = {"id": "R4", "items": [{"item": "门 900 mm", "finding": "", "status": "未发现问题", "location": loc, "handle": "A"},
                                       {"item": "门 900 mm", "finding": "", "status": "需核对", "location": loc, "handle": "B"}]}
        self.assertEqual(seeded_item_check(rule_, "未发现问题", "标准层平面 卧室门", "")["判定"], "检出")     # 不按句柄：对到旁边的门
        res = seeded_item_check(rule_, "未发现问题", "标准层平面 卧室门", "", {"B"})
        self.assertEqual(res["判定"], "漏检")
        self.assertEqual(seeded_item_check(rule_, "需核对", "标准层平面 卧室门", "", {"B"})["判定"], "检出")

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_stricter_result_is_not_a_miss(self):
        from eval.drawing_eval import seeded_item_check
        rule_ = {"id": "R4", "items": [{"item": "门", "finding": "", "status": "建议", "location": {}, "handle": "A"}, {"item": "门", "finding": "", "status": "需核对", "location": {}, "handle": "B"}]}
        self.assertEqual(seeded_item_check(rule_, "建议", "", "", {"A", "B"})["判定"], "检出")
        rule_["items"][0]["status"] = "未发现问题"
        res = seeded_item_check(rule_, "建议", "", "", {"A", "B"})
        self.assertEqual(res["判定"], "漏检")


if __name__ == "__main__":
    unittest.main()
