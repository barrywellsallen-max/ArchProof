# -*- coding: utf-8 -*-
"""平面模型可行性验证第一阶段：图层归类规则与普查几何小函数（不调用 LibreDWG）。"""
import unittest
from collections import Counter
from types import SimpleNamespace

from drawing.plan import layers as L
from drawing.plan.census import _Grid, opening_state, point_in_poly, poly_area, wall_pairs


class TestByName(unittest.TestCase):
    def check(self, name, big, small):
        r = L.classify(name, Counter())
        self.assertEqual((r[0], r[1]), (big, small), f"{name} → {r}")

    def test_tangent_standard_layers(self):
        for name, big, small in [("WALL", "几何层", "墙"), ("PUB_WALL", "几何层", "墙"), ("COLUMN", "几何层", "柱"),
                                 ("WINDOW", "几何层", "门窗"), ("WINDOW_TEXT", "标注层", "门窗编号"),
                                 ("STAIR", "几何层", "楼梯"), ("HANDRAIL", "几何层", "楼梯"), ("EVTR", "几何层", "电梯"),
                                 ("BALCONY", "几何层", "阳台"), ("AXIS", "参考层", "轴线"), ("DOTE", "参考层", "轴线"),
                                 ("AXIS_TEXT", "参考层", "轴号"), ("PUB_DIM", "标注层", "尺寸"), ("DIM_ELEV", "标注层", "标高"),
                                 ("SPACE", "标注层", "房间名"), ("PUB_TEXT", "标注层", "说明文字"), ("DIM_LEAD", "标注层", "说明文字"),
                                 ("DIM_SYMB", "杂项", "索引"), ("PUB_HATCH", "杂项", "填充"), ("PUB_TITLE", "杂项", "图框"),
                                 ("PUB_TAB", "杂项", "图例"), ("LVTRY", "杂项", "洁具")]:
            self.check(name, big, small)

    def test_variants(self):
        for name, big, small in [("A-墙体", "几何层", "墙"), ("0A-S-WALL", "几何层", "墙"), ("A-Wall-Patt", "几何层", "墙"),
                                 ("A-柱子", "几何层", "柱"), ("柱填充", "几何层", "柱"), ("建筑-门窗", "几何层", "门窗"),
                                 ("A-Wind", "几何层", "门窗"), ("0A-B-D&W", "几何层", "门窗"), ("A-门窗-编号", "标注层", "门窗编号"),
                                 ("A-Strs", "几何层", "楼梯"), ("A-轴标", "参考层", "轴号"), ("A-公用-尺寸", "标注层", "尺寸"),
                                 ("A-公用-标高", "标注层", "标高"), ("0A-A-SYMB-ELEV", "标注层", "标高"),
                                 ("0A-A-SYMB-NAME", "标注层", "房间名"), ("JJ-02-活动家具", "杂项", "家具"),
                                 ("SPACE_HATCH", "杂项", "填充"), ("A-房间填充", "杂项", "填充"), ("F-辅助线", "杂项", "辅助线")]:
            self.check(name, big, small)

    def test_elevation_section_prefixes(self):
        for name in ("E_WINDOW", "S_STAIR", "S_WINDOW", "TMP_E_WALL", "AE-ELVE-3", "WINELEV"):
            self.check(name, "杂项", "立剖面")
        self.check("S_CONCWALL", "几何层", "墙")     # S_ 前缀中的结构墙不当作剖面

    def test_xref_prefix(self):
        self.assertEqual(L.split_xref("商品房-一层核心筒-底图参照$0$PUB_TEXT"), ("商品房-一层核心筒-底图参照", "PUB_TEXT"))
        r = L.classify("商品房-一层核心筒-底图参照$0$PUB_TEXT", Counter())
        self.assertEqual(r[:2], ("标注层", "说明文字"))
        self.assertIn("绑定外部参照", r[2])
        self.assertEqual(L.classify("T6户型剖面（15F）$0$0A-B-D&W", Counter())[:2], ("杂项", "立剖面"))

    def test_meaningless_names_go_to_content(self):
        self.assertIsNone(L.by_name("0"))
        self.assertIsNone(L.by_name("10207"))
        self.assertEqual(L.classify("7", Counter({"LINE": 50}))[:2], L.UNCLASSIFIED)


class TestByContent(unittest.TestCase):
    def test_door_window_blocks(self):
        r = L.classify("0", Counter({"INSERT": 30, "LINE": 10}), n_door_win=25)
        self.assertEqual(r[:2], ("几何层", "门窗"))

    def test_dimension_hatch_text(self):
        self.assertEqual(L.classify("XX1", Counter({"DIMENSION": 95, "LINE": 5}))[:2], ("标注层", "尺寸"))
        self.assertEqual(L.classify("XX2", Counter({"HATCH": 50, "SOLID": 50}))[:2], ("杂项", "填充"))
        self.assertEqual(L.classify("XX3", Counter({"TEXT": 40}), n_room_texts=20)[:2], ("标注层", "房间名"))
        self.assertEqual(L.classify("XX4", Counter({"TEXT": 40}), n_room_texts=2)[:2], ("标注层", "说明文字"))

    def test_small_layer_not_judged(self):
        self.assertEqual(L.classify("XX5", Counter({"DIMENSION": 5}))[:2], L.UNCLASSIFIED)


class TestTexts(unittest.TestCase):
    def test_room_names(self):
        for s in ("卧室", "主卧", "卫生间", "客 厅", "前室", "宿舍", "楼梯间"):
            self.assertTrue(L.is_room_name(s), s)
        for s in ("卫生间详图", "见大样", "楼梯间做法详见", "KJZ-1", "1200"):
            self.assertFalse(L.is_room_name(s), s)

    def test_area_text(self):
        self.assertEqual(L.area_value("12.50㎡"), 12.5)
        self.assertEqual(L.area_value("面积：8.6m2"), 8.6)
        self.assertEqual(L.area_value("97.55 m²"), 97.55)
        self.assertIsNone(L.area_value("2.80"))           # 不带单位的数字与尺寸、标高无法区分
        self.assertIsNone(L.area_value("250X166.67"))


class TestGeometry(unittest.TestCase):
    CFG = L.config()["walls"]

    def test_wall_pairs_thickness(self):
        segs = [((0, 0), (5000, 0)), ((0, 240), (5000, 240)), ((0, 3000), (5000, 3000)), ((0, 3120), (4000, 3120)),
                ((8000, 0), (8000, 4000))]                                       # 最后一条单线
        share, n_paired, n_total, thick = wall_pairs(segs, self.CFG)
        self.assertEqual((n_paired, n_total), (4, 5))
        self.assertEqual(thick, Counter({240: 2, 120: 2}))
        self.assertAlmostEqual(share, 19000 / 23000, places=4)

    def test_opening_state(self):
        ins = SimpleNamespace(m=(900.0, 0.0, 0.0, 900.0, 2000.0, 120.0))         # 900 宽的门，开口中心 (2000, 120)
        broken = [((0, 0), (1550, 0)), ((2450, 0), (5000, 0)), ((0, 240), (1550, 240)), ((2450, 240), (5000, 240))]
        g = _Grid(broken)
        self.assertEqual(opening_state(ins, g, broken, self.CFG), "断开")
        through = [((0, 0), (5000, 0)), ((0, 240), (5000, 240))]
        self.assertEqual(opening_state(ins, _Grid(through), through, self.CFG), "未断开")
        far = [((0, 2000), (5000, 2000))]
        self.assertEqual(opening_state(ins, _Grid(far), far, self.CFG), "附近无平行墙线")

    def test_polygon_helpers(self):
        sq = [(0, 0), (3000, 0), (3000, 4000), (0, 4000)]
        self.assertEqual(poly_area(sq), 12e6)
        self.assertTrue(point_in_poly((1500, 2000), sq))
        self.assertFalse(point_in_poly((3500, 2000), sq))


if __name__ == "__main__":
    unittest.main()
