# -*- coding: utf-8 -*-
"""V0.2 第二次交付（10/30）：R9 卧室短边净宽、R10 套型、图纸一致性（R12 面积对账、门窗表核对）、表格识别与评测文件命名。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_batch2 -v
"""
from pathlib import Path
import unittest

from drawing.plan import integrate
from drawing.rules import r_batch2, r_rooms
from drawing.rules.common import Premise
from tests.unit.drawing_fixtures.builder import door, new_doc, run, text, title, wall2
from tests.unit.test_drawing_rooms import plan_of, sq


def items(res):
    return {i.get("room_id") or i.get("unit_id") or i["item"]: i for i in res["items"]}


class TestR9(unittest.TestCase):
    def r9(self, rooms):
        return items(r_batch2.run_r9(plan_of(rooms), Premise()))

    def test_rect(self):
        it = self.r9([{"id": "A", "name": "卧室", "area_m2": 6.8, "outline": sq(0, 0, 1700, 4000)},
                      {"id": "B", "name": "卧室", "area_m2": 7.2, "outline": sq(3000, 0, 1800, 4000)},
                      {"id": "C", "name": "卧室", "area_m2": 9.0, "outline": sq(6000, 0, 2500, 3600)}])
        self.assertEqual(it["A"]["status"], "问题")                                  # 1.70 < 1.80
        self.assertEqual(it["A"]["clause"]["clause_id"], "4.1.1")
        self.assertEqual(it["B"]["status"], "需核对")                                # 1.80 在 ±20 mm 内
        self.assertEqual(it["C"]["status"], "未发现问题")

    def test_non_rect_and_strip(self):
        shape_l = [[0, 0], [3000, 0], [3000, 1500], [1500, 1500], [1500, 4000], [0, 4000]]
        it = self.r9([{"id": "L", "name": "卧室", "area_m2": 8.25, "outline": shape_l},
                      {"id": "S", "name": "卧室", "area_m2": 8.0, "outline": sq(5000, 0, 2000, 4000),
                       "strip_outlines": [sq(5000, 0, 400, 4000)]}])
        self.assertEqual(it["L"]["status"], "需核对")                                # 非矩形：没有唯一量法
        self.assertIn("非矩形", it["L"]["finding"])
        self.assertEqual(it["S"]["status"], "问题")                                  # 扣除 0.4 m 窄条后 1.60 m
        self.assertIn("已扣除并入的外墙窄条", it["S"]["finding"])

    def test_guessed_cap(self):
        it = self.r9([{"id": "G", "name": "卧室", "name_status": "推测", "confidence": "中", "area_m2": 6.8,
                       "outline": sq(0, 0, 1700, 4000)}])
        self.assertEqual(it["G"]["status"], "需核对")


def unit(uid, rooms, reliable=True):
    return {"id": uid, "object_id": f"unit-{uid}", "rooms": rooms, "entry_doors": [{"door": "d", "to": "室外"}], "reliable": reliable,
            "reliable_basis": "测试"}


class TestR10(unittest.TestCase):
    def r10(self, rooms, units, outlines=()):
        a = plan_of(rooms, units=units)
        a["plan"]["views"][0]["area_outlines"] = list(outlines)
        return items(r_batch2.run_r10(a, Premise()))

    def rooms(self, kitchen=True, living=True, extra=0.0):
        rs = [{"id": "B", "name": "卧室", "area_m2": 12.0 + extra, "outline": sq(0, 0, 3000, 4000), "unit": "U01"},
              {"id": "T", "name": "卫生间", "area_m2": 4.0, "outline": sq(3000, 0, 2000, 2000), "unit": "U01"},
              {"id": "Y", "name": "阳台", "area_m2": 5.0, "outline": sq(0, 4000, 3000, 1500), "unit": "U01"}]
        if kitchen:
            rs.append({"id": "K", "name": "厨房", "area_m2": 5.0, "outline": sq(3000, 2000, 2000, 2000), "unit": "U01"})
        if living:
            rs.append({"id": "L", "name": "起居室", "area_m2": 10.0, "outline": sq(5000, 0, 3000, 4000), "unit": "U01"})
        return rs

    def test_missing_kitchen(self):
        rs = self.rooms(kitchen=False)
        it = self.r10(rs, [unit("U01", [r["id"] for r in rs])])
        self.assertEqual(it["U01"]["status"], "问题")
        self.assertIn("没有厨房", it["U01"]["finding"])

    def test_area(self):
        rs = self.rooms()                                                            # 12 + 4 + 5 + 10 = 31（阳台不计）
        it = self.r10(rs, [unit("U01", [r["id"] for r in rs])])
        self.assertEqual(it["U01"]["status"], "未发现问题")
        self.assertEqual(it["U01"]["area_m2"], 31.0)
        rs = self.rooms(extra=-3.0)                                                   # 28 < 30
        self.assertEqual(self.r10(rs, [unit("U01", [r["id"] for r in rs])])["U01"]["status"], "建议")
        rs = self.rooms(living=False)                                                 # 最小套型 21 < 22；没有起居室不判问题
        it = self.r10(rs, [unit("U01", [r["id"] for r in rs])])
        self.assertEqual(it["U01"]["status"], "建议")
        self.assertIn("最小套型", it["U01"]["finding"])

    def test_unreliable_and_area_line(self):
        rs = self.rooms()
        it = self.r10(rs, [unit("U01", [r["id"] for r in rs], reliable=False)])
        self.assertEqual(it["户归组不可靠的套型"]["status"], "需核对")
        self.assertNotIn("U01", it)
        it = self.r10(rs, [unit("U01", [r["id"] for r in rs])],
                      outlines=[{"layer": "01-面积线", "area_m2": 20, "outline": sq(0, 0, 5000, 4000)}])
        self.assertEqual(it["U01"]["status"], "需核对")                              # 起居室、阳台不在面积线内
        self.assertIn("套型面积线", it["U01"]["finding"])


class TestConsistency(unittest.TestCase):
    def test_area_text(self):
        a = plan_of([{"id": "B", "name": "卧室", "area_m2": 12.0, "outline": sq(0, 0, 3000, 4000)}])
        a["tables"] = {"area_texts": [{"text": "13.20㎡", "value_m2": 13.2, "x": 1500, "y": 2000, "layer": "PUB_TEXT"}]}
        r = r_batch2.run_r12(a)
        self.assertEqual(r["status"], "需核对")
        self.assertIn("相差 -1.20 m²", r["items"][0]["finding"])
        a["tables"]["area_texts"][0]["value_m2"] = 12.03
        self.assertEqual(r_batch2.run_r12(a)["status"], "未发现问题")
        a["tables"] = {}
        self.assertEqual(r_batch2.run_r12(a)["status"], "不适用")

    def test_area_table(self):
        rs = [{"id": "B", "name": "卧室", "area_m2": 12.0, "outline": sq(0, 0, 3000, 4000), "unit": "U01"},
              {"id": "T", "name": "卫生间", "area_m2": 4.0, "outline": sq(3000, 0, 2000, 2000), "unit": "U01"}]
        a = plan_of(rs, units=[unit("U01", ["B", "T"])])
        a["tables"] = {"area": [{"x": 0, "y": 0, "status": "读出", "note": "",
                                 "rows": [{"type": "A1", "use_m2": 18.0, "build_m2": None, "count": None}]}],
                       "type_labels": [{"type": "A1", "x": 1500, "y": 1000, "layer": "PUB_TEXT"}]}
        r = r_batch2.run_r12(a)
        self.assertEqual(r["status"], "需核对")
        self.assertIn("面积表 A1 套内使用面积 18.00 m²", r["items"][0]["finding"])

    def test_door_window_table_fixture(self):
        d = new_doc()
        m = d.modelspace()
        title(m, "一层平面图 1:100", 0, -4000)
        done = set()
        for p0, p1 in (((-3000, -2000), (3000, -2000)), ((3000, -2000), (3000, 2000)), ((3000, 2000), (-3000, 2000)),
                       ((-3000, 2000), (-3000, -2000))):
            wall2(m, p0, p1, done)
        door(m, 0, -2000, 900, code="M0921")
        door(m, 0, 2000, 900, code="M0921")
        door(m, 3000, 0, 800, code="M0821", angle=90.0)
        tx, ty = 50000, 0
        for s_, dx in (("类型", -1100), ("设计编号", 0), ("洞口尺寸", 1600), ("数量", 3700)):
            text(m, s_, tx + dx, ty, h=290, layer="PUB_TAB")
        text(m, "门窗表", tx + 800, ty + 650, h=400, layer="PUB_TAB")
        for i, (code, size, n) in enumerate((("M0921", "900X2100", "3"), ("M1021", "1000X2100", "1"))):
            y = ty - 500 * (i + 1)
            text(m, code, tx + 50, y, h=290, layer="PUB_TAB")
            text(m, size, tx + 1800, y, h=290, layer="PUB_TAB")
            text(m, n, tx + 3800, y, h=290, layer="PUB_TAB")
        a, _ = run(d)
        tb = a["tables"]["door_window"]
        self.assertEqual([r["code"] for r in tb[0]["rows"]], ["M0921", "M1021"])
        self.assertEqual((tb[0]["rows"][0]["width_mm"], tb[0]["rows"][0]["qty"]), (900, 3))
        r = r_batch2.run_dw(a)
        self.assertEqual(r["status"], "需核对")
        got = {i["item"]: i["finding"] for i in r["items"]}
        self.assertIn("数量：门窗表 3 樘，图上 2 樘", got["M0921"])
        self.assertIn("M1021（表中有、图上没有）", got)
        self.assertIn("M0821（图上有、表中没有）", got)

    def test_no_table(self):
        a = plan_of([])
        a["tables"] = {"door_window": []}
        self.assertEqual(r_batch2.run_dw(a)["status"], "不适用")


class TestEvalNaming(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_variants(self):
        from eval.drawing_eval import norm_rule, variant_name
        self.assertEqual(variant_name("D4-E2"), "示例图纸 D4")
        self.assertEqual(variant_name("D5-L"), "示例图纸 D5")
        self.assertEqual(variant_name("D5-LE"), "示例图纸 D5")
        self.assertEqual(variant_name("D4-E"), "示例图纸 D4")
        self.assertEqual((norm_rule("门窗表核对"), norm_rule("r12"), norm_rule("R9")), ("DW", "R12", "R9"))


class TestV022(unittest.TestCase):
    """V0.2.2：阳台门、便器合并、门窗表降噪、面积表普遍差值、R10 约束、评测定位。"""

    @staticmethod
    def rect(x, y, w, h):
        return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]

    def test_toilet_pair(self):
        r = {"shapes": [[279, 430], [441, 500]], "shape_rects": [self.rect(0, 0, 309, 460), self.rect(309, -20, 471, 530)]}
        got = r_rooms.detect_fixtures(r)
        self.assertIn("便器", got)
        self.assertNotIn("洗面器", got)                           # 水箱不再单独算洗面器
        far = {"shapes": r["shapes"], "shape_rects": [self.rect(0, 0, 309, 460), self.rect(900, -20, 471, 530)]}
        self.assertNotIn("便器", r_rooms.detect_fixtures(far))     # 相距超过 50 mm 不合并
        self.assertIn("洗面器", r_rooms.detect_fixtures(far))

    def test_balcony_door(self):
        cfg = integrate._unit_cfg()
        self.assertTrue(cfg["allow_balcony_guess"])
        inside = {"name": "起居室", "area_m2": 15}
        door = {"sides": [{"room": "A"}, {"room": None, "guess_name": "阳台"}], "side_pts": [[0, -100], [0, 100]]}
        self.assertIn("阳台门", integrate._door_ignorable(door, inside, cfg, []))
        corridor = {"name": "走道", "outline": self.rect(-2000, 500, 4000, 1500)}
        self.assertIsNone(integrate._door_ignorable(door, inside, cfg, [corridor]))        # 门外先碰到公共走道：不按阳台门
        other = {"sides": [{"room": "A"}, {"room": None, "guess_name": "门厅"}], "side_pts": [[0, -100], [0, 100]]}
        self.assertIsNone(integrate._door_ignorable(other, inside, cfg, []))

    def _dw(self, rows, codes, totals=None, levels=None):
        tb = {"title": "门窗表", "status": "读出", "x": 0, "y": 0, "rows": rows, "note": "", "has_qty": True, "has_size": True}
        return r_batch2.run_dw({"tables": {"door_window": [tb], "plan_codes": codes, "plan_totals": totals or {}}, "levels": levels or {}})

    @staticmethod
    def blk(code, x, floor, view, w=900):
        return {"kind": "门", "code": code, "width_mm": w, "view": view, "floors": [floor], "x": x, "y": 0, "object_id": f"{code}-{x}-{floor}"}

    def test_cross_floor_counts_once(self):
        lv = {"storey_heights_by_elev": [{"floor": 1, "height_m": 4.0}]}
        same = [self.blk(c, x + d, f, v, 2800 if c == "C1" else 900) for c, x in (("C1", 0), ("M1", 3000), ("M2", 6000), ("M3", 9000))
                for d, f, v in ((0, 1, "一层"), (50000, 2, "二层"))]
        rows = [{"code": "C1", "width_mm": 2800, "height_mm": 6200, "qty": 1, "y": 1}] + \
               [{"code": c, "width_mm": 900, "height_mm": 2100, "qty": 2, "y": 2} for c in ("M1", "M2", "M3")]
        r = self._dw(rows, same, levels=lv)
        self.assertEqual(r["items"][0]["status"], "未发现问题")
        self.assertIn("跨层门窗按一樘计", r["items"][0]["finding"])
        low = [{**rows[0], "height_mm": 2100}] + rows[1:]              # 高度不超过层高：两层各算一樘
        self.assertTrue(any(i["item"] == "C1" for i in self._dw(low, same, levels=lv)["items"]))

    def test_low_code_read(self):
        rows = [{"code": "M1", "width_mm": 900, "height_mm": 2100, "qty": 50, "y": 1}, {"code": "M2", "width_mm": 800, "height_mm": 2100, "qty": 50, "y": 2},
                {"code": "M3", "width_mm": 800, "height_mm": 2100, "qty": None, "y": 3}]
        r = self._dw(rows, [self.blk("M1", 0, 1, "一层", 1200), self.blk("X9", 10, 1, "一层")], {"blocks": 10, "coded": 2})
        names = [i["item"] for i in r["items"]]
        self.assertIn("图上门窗编号读不全", names)
        self.assertIn("门窗表中读不出的格子", names)
        self.assertIn("M1", names)                                   # 宽度不符照常
        self.assertIn("X9（图上有、表中没有）", names)                 # 表中缺失照常
        self.assertFalse(any("表中有、图上没有" in n for n in names))

    def test_common_diffs(self):
        def d(tp, x, use):
            return {"type": tp, "diff": x, "rel": x / use, "item": r_rooms.item(f"{tp}", "需核对", "f", None, {"text": tp}, object_id=f"{tp}{x}")}
        diffs = [d("A", -3, 26), d("A", -3, 26), d("B", -3.5, 33), d("B", -2.5, 33), d("C", -2.2, 32), d("X", 6, 30)]
        out = r_batch2._merge_common_diffs(diffs)
        self.assertEqual(len(out), 2)
        self.assertIn("共 5 户", out[0]["finding"])
        self.assertEqual(out[1]["item"], "X")
        self.assertEqual(len(r_batch2._merge_common_diffs(diffs[:3])), 3)   # 户数不足不合并


class TestEvalMeasure(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_by_measure(self):
        from eval.drawing_eval import _by_measure, seeded_item_check
        items = [{"item": "卧室A", "status": "未发现问题", "finding": "", "area_m2": 11.4}, {"item": "卧室B", "status": "问题", "finding": "", "area_m2": 3.26}]
        self.assertEqual([i["item"] for i in _by_measure(items, "R8", "卧室缩至 3.25 m²")], ["卧室B"])
        got = seeded_item_check({"id": "R8", "items": items}, "问题", "平面 / 卧室", "卧室缩至 3.25 m²")
        self.assertEqual(got["判定"], "检出")

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_known_gap_not_miss(self):
        from eval.drawing_eval import seeded_item_check
        it = {"item": "卫生间X", "status": "需核对", "finding": "洁具识别不全", "location": {"rooms": "卫生间", "text": "卫生间"}}
        got = seeded_item_check({"id": "R8", "items": [it]}, "问题", "户型 / 卫生间", "缩小")
        self.assertEqual(got["判定"], "需核对（识别不全）")
        self.assertEqual(got["错误通过"], 0)


class TestV023(unittest.TestCase):
    """V0.2.3：两侧有墙的过道、墙中线轮廓与面积表对账、R10 窄条保护。"""

    @staticmethod
    def door(room="R"):
        return {"sides": [{"room": "B"}, {"room": room}], "side_pts": [[1000, 100], [1000, -100]]}

    def test_walled_corridor(self):
        # 门外（y < 0 方向）净宽 1.8 m、长 3 m 的过道，尽头接大厅
        hall = {"outline": [[100, 0], [1900, 0], [1900, -3000], [8000, -3000], [8000, -9000], [-6000, -9000], [-6000, -3000], [100, -3000]]}
        self.assertEqual(r_rooms.walled_corridor(self.door(), hall, "R"), 1.8)
        # 过道只有 0.8 m 长：第二站已在大厅内，不算过道
        short = {"outline": [[100, 0], [1900, 0], [1900, -800], [8000, -800], [8000, -9000], [-6000, -9000], [-6000, -800], [100, -800]]}
        self.assertIsNone(r_rooms.walled_corridor(self.door(), short, "R"))
        # 直接开向宽 5.9 m 的客厅（D4-E2 删去过道后）
        wide = {"outline": [[-1950, 0], [3950, 0], [3950, -6000], [-1950, -6000]]}
        self.assertIsNone(r_rooms.walled_corridor(self.door(), wide, "R"))

    def test_midline_outline(self):
        from shapely.geometry import LineString, Polygon
        from shapely.ops import unary_union
        from drawing.plan.model import _midline_outline
        cfg = {"snap_mm": 25, "midline": {"sample_mm": 100, "max_wall_mm": 320, "max_gap_mm": 280, "closing_mm": 60}}
        lines = []
        for d in (0, 200):                 # 4 m × 3 m 房间，四周 200 mm 双线墙
            lines.append([(-d, -d), (4000 + d, -d), (4000 + d, 3000 + d), (-d, 3000 + d), (-d, -d)])
        mass = unary_union([LineString(x).buffer(25, join_style="mitre") for x in lines])
        out = _midline_outline(Polygon([(0, 0), (4000, 0), (4000, 3000), (0, 3000)]), None, mass, cfg)
        self.assertAlmostEqual(Polygon(out).area / 1e6, 4.2 * 3.2, delta=0.03)   # 外扩 100 mm

    def _units(self, pairs):
        v = {"title": "标准层", "index": 0}
        return [{"type": "A", "area": a, "use": u, "mid": m, "unit": {"id": f"U{i}", "object_id": f"o{i}", "reliable": True}, "view": v, "x": 0, "y": 0}
                for i, (a, u, m) in enumerate(pairs)]

    def test_midline_mode(self):
        notes = []
        out = r_batch2._table_items(self._units([(30.2, 33.67, 33.57)] * 5 + [(30.2, 33.67, 31.0)]), notes)
        self.assertEqual(len(out), 1)                                    # 吻合的不列，只列超出误差带的一户
        self.assertIn("墙中线面积 31.00", out[0]["finding"])
        self.assertIn("净面积 30.20", out[0]["finding"])
        self.assertTrue(any("墙中线口径" in n for n in notes))

    def test_unknown_basis_falls_back(self):
        out = r_batch2._table_items(self._units([(30.0, 33.0, 31.0)] * 6), [])        # 净面积、墙中线都对不上：合并
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["item"], "面积表与图上合计普遍相差")
        out = r_batch2._table_items(self._units([(30.0, 33.0, None)] * 6), [])       # 改版前的任务没有墙中线轮廓
        self.assertEqual(out[0]["item"], "面积表与图上合计普遍相差")

    def test_r10_strip_guard(self):
        rooms = [{"id": "A", "name": "卧室", "area_m2": 12.0, "strips_m2": 1.22, "outline": sq(0, 0, 3000, 4000)},
                 {"id": "B", "name": "起居室", "area_m2": 12.0, "outline": sq(3000, 0, 3000, 4000)},
                 {"id": "C", "name": "厨房", "area_m2": 4.0, "outline": sq(6000, 0, 2000, 2000)},
                 {"id": "D", "name": "卫生间", "area_m2": 2.6, "outline": sq(6000, 2000, 2000, 1300)}]
        a = plan_of(rooms)
        v = a["plan"]["views"][0]
        v["units"] = [{"id": "U01", "rooms": ["A", "B", "C", "D"], "reliable": True, "entry_doors": [{"door": "e", "to": "走道"}]}]
        for r in v["rooms"]:
            r["unit"] = "U01"
        it = r_batch2.run_r10(a, Premise())["items"][0]
        self.assertEqual(it["status"], "需核对")
        self.assertIn("外墙窄条", it["finding"])


class TestV024(unittest.TestCase):
    """V0.2.4：空调符号、柜体认定、R11 柜体算边界。"""

    def test_ac_marks(self):
        from drawing.plan.model import _ac_letter_marks, _ac_note, rules
        from shapely.geometry import box
        cfg = rules()
        got = _ac_letter_marks([((0, 0), "A"), ((363, 0), "C"), ((5000, 0), "C")], cfg)
        self.assertEqual([m[0] for m in got], [(181.5, 0.0)])          # 相距过远的 C 不配对
        self.assertTrue(cfg["_ac_text"].search("AC"))
        self.assertTrue(cfg["_ac_text"].search("空调板"))
        self.assertFalse(cfg["_ac_text"].search("空调板大样详见9/404"))
        bw = cfg["outer_strip"]
        self.assertEqual(_ac_note(box(0, 0, 1800, 680), {"ac_marks": got}, bw), ["A C"])
        self.assertEqual(_ac_note(box(0, 2000, 1800, 2680), {"ac_marks": got}, bw), [])

    def test_cabinets(self):
        from drawing.plan.model import _cabinets, rules
        cfg = rules()
        box_ = [((0, 0), (350, 0)), ((350, 0), (350, 1000)), ((350, 1000), (0, 1000)), ((0, 1000), (0, 0))]
        self.assertEqual(_cabinets(box_ + [((0, 0), (350, 1000))], cfg), [[0, 0, 350, 1000]])
        self.assertEqual(_cabinets(box_, cfg), [])                       # 没有对角线：不是柜体
        self.assertEqual(_cabinets([((0, 0), (350, 1000))], cfg), [])    # 只有一条斜线：不是柜体

    def test_corridor_bounded_by_cabinets(self):
        door = {"sides": [{"room": "B"}, {"room": "R"}], "side_pts": [[0, 100], [0, -100]]}
        # 门外 1.1 m 处两侧才有墙；再往外是大厅，大厅入口两侧是柜体（净宽 1.1 m）
        hall = {"outline": [[-900, 0], [900, 0], [900, -1000], [8000, -1000], [8000, -9000], [-8000, -9000], [-8000, -1000], [-900, -1000]]}
        self.assertIsNone(r_rooms.walled_corridor(door, hall, "R"))
        cabs = [[-2000, -1800, -550, -1000], [550, -1800, 2000, -1000]]
        self.assertEqual(r_rooms.walled_corridor(door, hall, "R", cabs), 1.8)


if __name__ == "__main__":
    unittest.main()
