# -*- coding: utf-8 -*-
"""V0.2.5：门块与墙洞宽度核对（R4）、读图明细与检查项的句柄与实例数。

DXF 夹具走"展开 → 提取 → 规则"全流程；D3-E3（CAD 改图实验 X1b）与句柄的真实图用例需要 LibreDWG，没有时跳过。
"""
import unittest
from pathlib import Path

from drawing.rules.r_doors import judge
from tests.unit.drawing_fixtures.builder import door, new_doc, rule, run, text, title, wall

ROOT = Path(__file__).resolve().parents[2]
D3E3 = ROOT / "tests" / "drawing" / "开发集埋错" / "11_t3_D3-E3.dwg"
D6 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D6"


def has_libredwg():
    from drawing import libredwg
    return bool(libredwg.available())


def hole_doc(block_w, hole_w, a="卧室", b="起居室", code=None, jamb=True, halves=(True, True)):
    """门块宽 block_w，墙洞宽 hole_w，墙厚 240，门在 x 方向、门中心在原点。"""
    d = new_doc()
    m = d.modelspace()
    title(m, "一层平面图 1:100", 0, -4000)
    door(m, 0, 0, block_w, code=code, thick=240)
    h = hole_w / 2
    if halves[0]:
        for y in (120, -120):
            wall(m, (-3000, y), (-h, y))
        if jamb:
            wall(m, (-h, 120), (-h, -120))
    if halves[1]:
        for y in (120, -120):
            wall(m, (h, y), (3000, y))
        if jamb:
            wall(m, (h, 120), (h, -120))
    text(m, a, 0, 1500)
    text(m, b, 0, -1500)
    return d


def r4_door(r):
    return next(i for i in rule(r, "R4")["items"] if str(i.get("object_id", "")).startswith("door-"))


class TestMeasure(unittest.TestCase):
    def test_same_width(self):
        a, r = run(hole_doc(900, 900))
        self.assertEqual(a["doors"]["doors"][0]["opening"], {"width_mm": 900, "status": "量得出", "bounds": [-450, 450]})
        self.assertEqual(rule(r, "R4")["status"], "未发现问题")

    def test_within_tolerance_keeps_block_width(self):
        _, r = run(hole_doc(900, 885))
        self.assertEqual(rule(r, "R4")["status"], "未发现问题")

    def test_no_jamb_uses_both_faces(self):
        a, _ = run(hole_doc(900, 800, jamb=False))
        self.assertEqual(a["doors"]["doors"][0]["opening"]["width_mm"], 800)

    def test_one_side_missing_is_unmeasured(self):
        a, r = run(hole_doc(900, 800, halves=(True, False)))
        self.assertIsNone(a["doors"]["doors"][0]["opening"]["width_mm"])
        self.assertIn("找不到洞口边界", a["doors"]["doors"][0]["opening"]["status"])
        self.assertEqual(rule(r, "R4")["status"], "未发现问题")     # 量不出：维持按门块宽度判定
        self.assertTrue(any("量不出墙洞" in n for n in rule(r, "R4")["notes"]))

    def test_wall_through_door_is_unmeasured(self):
        d = new_doc()
        m = d.modelspace()
        title(m, "一层平面图 1:100", 0, -4000)
        door(m, 0, 0, 900, thick=240)
        for y in (120, -120):
            wall(m, (-3000, y), (3000, y))
        text(m, "卧室", 0, 1500)
        text(m, "起居室", 0, -1500)
        a, _ = run(d)
        self.assertEqual(a["doors"]["doors"][0]["opening"]["status"], "墙线穿过门洞")


    def test_wall_cut_at_door_center_is_unmeasured(self):
        """墙线被切成多段、分段点正好在门中心：连起来仍是穿过门洞，不能量成 0。"""
        d = new_doc()
        m = d.modelspace()
        title(m, "一层平面图 1:100", 0, -4000)
        door(m, 0, 0, 900, thick=240)
        for y in (120, -120):
            wall(m, (-3000, y), (0, y))
            wall(m, (0, y), (3000, y))
        a, _ = run(d)
        self.assertEqual(a["doors"]["doors"][0]["opening"]["status"], "墙线穿过门洞")

    def test_too_narrow_is_unmeasured(self):
        a, _ = run(hole_doc(900, 100))
        self.assertIn("过窄", a["doors"]["doors"][0]["opening"]["status"])


class TestR4Opening(unittest.TestCase):
    def test_block_enlarged_is_unknown_not_pass(self):
        """X1b：门块 900、墙洞 800，卧室门按 800 只到推荐值以下，结论最多需核对，不能判未发现问题。"""
        _, r = run(hole_doc(900, 800))
        it = r4_door(r)
        self.assertEqual(it["status"], "需核对")
        self.assertIn("门块宽 900 mm 与墙洞宽 800 mm 不一致", it["finding"])
        self.assertIn("按两者中较小值判定为建议", it["finding"])
        self.assertIn("请核对", it["finding"])
        self.assertEqual(it["opening_mm"], 800)

    def test_kitchen_650_enlarged_to_700_is_fail(self):
        """需求背景的例子：墙洞 650 的厨房门，门块放大到 700：按 650 判问题，不是未发现问题。"""
        _, r = run(hole_doc(700, 650, a="厨房"))
        it = r4_door(r)
        self.assertEqual(it["status"], "问题")
        self.assertIn("按两者中较小值判定为问题", it["finding"])
        self.assertNotIn("请核对", it["finding"])

    def test_hole_wider_than_block_is_unknown(self):
        _, r = run(hole_doc(900, 1000))
        self.assertEqual(r4_door(r)["status"], "需核对")

    def test_not_checked_door_stays_not_checked(self):
        _, r = run(hole_doc(2000, 1950, a="阳台", b="储藏"))
        self.assertEqual(r4_door(r)["status"], "不检查")

    def test_code_mismatch_fail_by_small_value(self):
        _, r = run(hole_doc(800, 650, code="M0921"))
        self.assertEqual(r4_door(r)["status"], "问题")

    def test_judge_unchanged(self):
        self.assertEqual(judge("卧室门", {"width_mm": 800}, "新建")[0], "建议")


class TestRefs(unittest.TestCase):
    def test_door_and_code_refs(self):
        a, r = run(hole_doc(900, 900, code="M0921"))
        d = a["doors"]["doors"][0]
        self.assertTrue(d["handle"])
        self.assertEqual(d["instances"], 1)
        self.assertTrue(d["code_handle"])
        it = r4_door(r)
        self.assertEqual((it["handle"], it["instances"]), (d["handle"], 1))

    def test_item_without_object_has_null_handle(self):
        _, r = run(hole_doc(900, 900))
        rest = [i for i in rule(r, "R1")["items"]]
        self.assertTrue(all(i["handle"] is None and i["instances"] is None for i in rest))

    def test_issue_members_carry_refs(self):
        _, r = run(hole_doc(700, 700))
        m = next(x for x in r["issues"] if x["rule_id"] == "R4")["members"][0]
        self.assertTrue(m["handle"])
        self.assertEqual(m["instances"], 1)

    def test_block_nested_door_instances(self):
        d = new_doc()
        b = d.blocks.new("单元")
        b.add_blockref("$DorLib2D$00000001", (0, 0), dxfattribs={"xscale": 900, "yscale": 240, "layer": "WINDOW"})
        m = d.modelspace()
        title(m, "一层平面图 1:100", 0, -4000)
        for x in (0, 5000, 10000):
            m.add_blockref("单元", (x, 0))
        a, _ = run(d)
        doors = a["doors"]["doors"]
        self.assertEqual(len(doors), 3)
        self.assertEqual({x["instances"] for x in doors}, {3})
        self.assertEqual(len({x["handle"] for x in doors}), 1)


@unittest.skipUnless(has_libredwg() and D3E3.exists(), "需要 LibreDWG 与开发集图纸")
class TestRealDrawings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from drawing.pipeline import analyze
        cls.a = analyze(D3E3, plan=False)
        cls.a6 = analyze(D6, plan=False)

    def test_x1b_door(self):
        d = next(x for x in self.a["doors"]["doors"] if x.get("handle") == "4884")     # 实验记录的句柄
        self.assertEqual(d["width_mm"], 900)
        self.assertEqual(d["opening"]["width_mm"], 800)
        self.assertEqual(d["instances"], 1)

    def test_d6_block_door_six_instances(self):
        ds = [x for x in self.a6["doors"]["doors"] if x.get("handle") == "15C7"]        # 实验 X2：一个句柄对应 6 樘门
        self.assertEqual(len(ds), 6)
        self.assertEqual({x["instances"] for x in ds}, {6})


if __name__ == "__main__":
    unittest.main()
