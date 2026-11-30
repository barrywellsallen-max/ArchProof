# -*- coding: utf-8 -*-
"""疏散可行性原型（drawing/egress）：路径算法、空间分类、出口与门开启方向、未识别标记、结果确定性。
运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_egress -v
"""
import json
import unittest

from shapely.geometry import Polygon

from drawing.egress.model import build_view, building_height, categorize, swing_side
from drawing.egress.paths import Graph, add_room, narrowest, reflex_vertices


def sq(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def room(rid, name, outline, area=10.0, doors=(), conf="高"):
    return {"id": rid, "name": name, "outline": outline, "area_m2": area, "confidence": conf, "kind": "房间", "doors": list(doors)}


def door(did, a, b, x, y, pa, pb):
    return {"id": did, "x": x, "y": y, "width_mm": 1000, "sides": [{"room": a}, {"room": b}], "side_pts": [pa, pb]}


def tower():
    """走道 (0,0)–(10000,1500)；左端上方前室，前室上方楼梯间；右端上方一户。"""
    rooms = [room("C", "走道", sq(0, 0, 10000, 1500), 15.0, ["d1", "d3"]), room("A", "合用前室", sq(0, 1700, 2500, 2500), 6.25, ["d1", "d2"]),
             room("S", "楼梯间", sq(0, 4400, 2500, 5000), 12.0, ["d2"]), room("H", "起居室", sq(8000, 1700, 2000, 4000), 8.0, ["d3"])]
    doors = [door("d1", "C", "A", 1000, 1600, [1000, 1400], [1000, 1800]), door("d2", "A", "S", 1000, 4300, [1000, 4100], [1000, 4500]),
             door("d3", "C", "H", 9000, 1600, [9000, 1400], [9000, 1800])]
    return {"index": 1, "title": "标准层", "floors": [], "rooms": rooms, "doors": doors,
            "units": [{"id": "U01", "rooms": ["H"], "entry_doors": [{"door": "d3", "to": "走道"}]}]}


ANALYSIS = {"doors": {"doors": [{"object_id": "d2", "kind": "单扇平开", "quad": [[500, 4300], [1500, 4300], [1500, 5300], [500, 5300]]},
                                {"object_id": "d1", "kind": "单扇平开", "quad": [[500, 1600], [1500, 1600], [1500, 600], [500, 600]]}]}}


class TestPaths(unittest.TestCase):
    def test_goes_around_corner(self):
        poly = Polygon([(0, 0), (4000, 0), (4000, 1000), (1000, 1000), (1000, 4000), (0, 4000)])     # L 形
        self.assertEqual(reflex_vertices(poly), [(1000.0, 1000.0)])
        g = Graph()
        a, b = (3500.0, 500.0), (500.0, 3500.0)
        add_room(g, poly, [a, b])
        _, pts, length = g.shortest(a, [b])
        self.assertEqual(pts, [a, (1000.0, 1000.0), b])                       # 绕过墙角，不是直线
        self.assertAlmostEqual(length, 2 * (2500 ** 2 + 500 ** 2) ** 0.5, places=3)

    def test_no_route(self):
        g = Graph()
        g.add_edge((0.0, 0.0), (1.0, 0.0))
        g.add_edge((5.0, 0.0), (6.0, 0.0))
        self.assertIsNone(g.shortest((0.0, 0.0), [(6.0, 0.0)]))

    def test_narrowest(self):
        poly = Polygon(sq(0, 0, 10000, 1500))
        w, _ = narrowest([(0, 750), (10000, 750)], [poly], 300, 300)
        self.assertAlmostEqual(w, 1500)


class TestClearance(unittest.TestCase):
    def test_diagonal_path_not_fooled_by_corner(self):
        """D4：7.4 m × 2.4 m 的厅，斜线路径沿法线会量到墙角；净宽应是 2.4 m。"""
        poly = Polygon(sq(0, 0, 7400, 2400))
        w, _ = narrowest([(300, 100), (2500, 2300)], [poly], 300, 300)
        self.assertAlmostEqual(w, 2400)


class TestGroundDoor(unittest.TestCase):
    def test_ground_stair_door_opens_outward(self):
        rooms = [room("H", "门厅", sq(0, 0, 3000, 3000), 9.0, ["d"]), room("S", "楼梯间", sq(0, 3200, 3000, 5000), 15.0, ["d"])]
        doors = [door("d", "H", "S", 1000, 3100, [1000, 2900], [1000, 3300])]
        a = {"doors": {"doors": [{"object_id": "d", "kind": "单扇平开", "quad": [[500, 3100], [1500, 3100], [1500, 2100], [500, 2100]]}]}}
        v = build_view({"index": 1, "title": "一层平面图", "floors": [1], "rooms": rooms, "doors": doors, "units": []}, a, None)
        self.assertEqual(v["door_swings"][0]["direction"], "朝疏散方向")


class TestModel(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(categorize("消防电梯"), "电梯井")
        self.assertEqual(categorize("消防前室"), "消防电梯前室")
        self.assertEqual(categorize("合用前室"), "合用前室")
        self.assertEqual(categorize("公共走道"), "公共走道")
        self.assertIsNone(categorize("起居室"))

    def test_smoke_tower(self):
        v = build_view(tower(), ANALYSIS, None)
        self.assertEqual(v["stairs"][0]["form"], "防烟")
        kinds = {e["kind"] for e in v["exits"]}
        self.assertEqual(kinds, {"前室入口门", "楼梯间门（前室内）"})
        p = v["paths"][0]
        self.assertEqual(p["status"], "已求出")
        self.assertEqual(p["exit"], "d1")                                    # 防烟楼梯间量到前室入口门
        self.assertAlmostEqual(p["length_m"], 8.4, places=1)                # 水平 8 m + 门洞中心到两侧取样点各 0.2 m
        self.assertEqual(p["corridor_min_width_m"], 1.5)
        self.assertEqual(v["antechambers"][0]["short_side_m"], 2.5)
        by_door = {s["door"]: s["direction"] for s in v["door_swings"]}
        self.assertEqual(by_door["d2"], "朝疏散方向")                          # 楼梯间门朝楼梯间开
        self.assertEqual(by_door["d1"], "与疏散方向相反")                      # 前室入口门朝走道开

    def test_household_into_antechamber(self):
        t = tower()
        t["doors"][2] = door("d3", "A", "H", 2600, 3000, [2400, 3000], [8100, 3000])
        v = build_view(t, ANALYSIS, None)
        self.assertEqual(v["unit_doors"][0]["to_category"], "合用前室")
        self.assertIn("直接开向前室", v["paths"][0].get("note", ""))

    def test_unrecognized_not_guessed(self):
        t = tower()
        t["doors"] = [t["doors"][2]]                                         # 楼梯间、前室都没有门
        v = build_view(t, ANALYSIS, None)
        self.assertIsNone(v["stairs"][0]["form"])
        self.assertEqual(v["paths"][0]["status"], "未识别")
        types = {u["type"] for u in v["unrecognized"]}
        self.assertIn("楼梯间", types)
        self.assertIn("路径", types)

    def test_dead_end_unnamed_is_not_public(self):
        t = tower()
        t["rooms"].append(room("X", None, sq(3000, 1700, 1500, 1500), 2.25, ["d9"], "低"))
        t["doors"].append(door("d9", "C", "X", 3500, 1600, [3500, 1400], [3500, 1800]))
        v = build_view(t, ANALYSIS, None)
        self.assertNotIn("X", [s["id"] for s in v["spaces"]])

    def test_swing_unknown_without_arc(self):
        d = door("d", "A", "B", 0, 0, [0, -200], [0, 200])
        self.assertIsNone(swing_side(d, [[-500, 0], [500, 0], [500, 50], [-500, 50]], "单扇平开"))    # 偏移不足 100 mm
        self.assertIsNone(swing_side(d, [[-500, 0], [500, 0], [500, 900], [-500, 900]], "无开启弧线（推拉门 / 门洞等）"))
        self.assertEqual(swing_side(d, [[-500, 0], [500, 0], [500, 900], [-500, 900]], "单扇平开"), "B")

    def test_height_source(self):
        self.assertEqual(building_height({"levels": {"height_text": [{"value_m": 14.15, "text": "建筑高度"}]}})["source"], "文字")
        self.assertEqual(building_height({"levels": {"roof_elev_table": [88.1]}})["source"], "推算")
        self.assertIsNone(building_height({"levels": {"floors": {"1": {"elev": 0.0}}}})["value_m"])

    def test_deterministic(self):
        a = json.dumps(build_view(tower(), ANALYSIS, None), ensure_ascii=False, sort_keys=True)
        b = json.dumps(build_view(tower(), ANALYSIS, None), ensure_ascii=False, sort_keys=True)
        self.assertEqual(a, b)


class TestGallery(unittest.TestCase):
    def view(self):
        """走道 A 的门（x=6000）与走道 B 的门（x=14000）相对，门外都判为室外；B 通楼梯间。"""
        rooms = [room("A", "公共走道", sq(0, 0, 6000, 1500), 9.0), room("B", "公共走道", sq(14000, 0, 6000, 1500), 9.0),
                 room("S", "楼梯间", sq(20200, 0, 3000, 1500), 4.5), room("H", "起居室", sq(0, -4000, 3000, 3900), 11.7)]
        doors = [door("d1", "A", "室外", 6000, 750, [5800, 750], [6200, 750]), door("d2", "室外", "B", 14000, 750, [13800, 750], [14200, 750]),
                 door("d3", "B", "S", 20100, 750, [19900, 750], [20300, 750]), door("dh", "H", "A", 1500, -50, [1500, -150], [1500, 150])]
        return {"index": 1, "title": "标准层", "floors": [], "rooms": rooms, "doors": doors, "units": [{"id": "U01", "rooms": ["H"], "entry_doors": []}]}

    def drawing(self, top=True):
        bg = [((5000.0, 0.0), (15000.0, 0.0))] + ([((5000.0, 1500.0), (15000.0, 1500.0))] if top else [])
        return {"mass": Polygon(sq(-9000, -9000, 100, 100)), "bg": bg, "bounds": (-5000, -8000, 30000, 8000), "names_outside": []}

    def test_opposite_doors_make_gallery(self):
        v = build_view(self.view(), {"doors": {"doors": []}}, self.drawing())
        g = [s for s in v["spaces"] if s.get("inferred")]
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["category"], "连廊（推测）")
        self.assertEqual(g[0]["confidence"], "推测")
        p = v["paths"][0]
        self.assertEqual(p["status"], "已求出")
        self.assertEqual(p["exit_kind"], "楼梯间门")
        self.assertGreater(p["length_m"], 18)

    def test_no_rail_line_means_no_gallery(self):
        """没有另一侧的边界：不猜，门外仍是室外，路径未识别。"""
        v = build_view(self.view(), {"doors": {"doors": []}}, self.drawing(top=False))
        self.assertFalse([s for s in v["spaces"] if s.get("inferred")])
        self.assertEqual(v["paths"][0]["status"], "未识别")

    def test_thick_wall_blocks_gallery(self):
        d = self.drawing()
        d["mass"] = Polygon(sq(9000, -500, 200, 3000))
        v = build_view(self.view(), {"doors": {"doors": []}}, d)
        self.assertFalse([s for s in v["spaces"] if s.get("inferred")])

    def test_opening_into_public_room(self):
        """D5：一端是楼梯间门，另一端是合用前室的开口（只有一条单线）。"""
        rooms = [room("P", "合用前室", sq(0, 0, 3000, 1500), 4.5), room("S", "楼梯间", sq(9000, 0, 2500, 1500), 3.75), room("E", "消防电梯", sq(0, 1700, 2000, 2000), 4.0),
                 room("H", "起居室", sq(0, -4000, 3000, 3900), 11.7)]
        doors = [door("d1", "室外", "S", 8900, 750, [8700, 750], [9100, 750]), door("de", "P", "E", 1000, 1600, [1000, 1400], [1000, 1800]), door("dh", "H", "P", 1500, -50, [1500, -150], [1500, 150])]
        t = {"index": 1, "title": "标准层", "floors": [], "rooms": rooms, "doors": doors, "units": [{"id": "U01", "rooms": ["H"], "entry_doors": []}]}
        dr = {"mass": Polygon(sq(2975, 0, 50, 1500)), "bg": [((2000.0, 0.0), (10000.0, 0.0)), ((2000.0, 1500.0), (10000.0, 1500.0))], "bounds": (-5000, -8000, 30000, 8000), "names_outside": []}
        v = build_view(t, {"doors": {"doors": []}}, dr)
        p = v["paths"][0]
        self.assertEqual(p["status"], "已求出")
        self.assertEqual(p["exit_kind"], "楼梯间门")                          # 户门开向前室，经连廊量到楼梯间门
        self.assertIn("直接开向前室", p["note"])
        self.assertEqual(v["antechambers"][0]["category"], "合用前室")         # 通电梯，不算走道

    def test_named_lobby_closed_by_small_gap(self):
        """D4 南入户：名称在未围合区域，墙体有小缺口，闭运算后围成门厅；入户层住户走向直通室外的门，楼梯不算。"""
        from shapely.geometry import box
        walls = box(-300, -300, 10300, 0).union(box(-300, 8000, 10300, 8300)).union(box(-300, -300, 0, 8300)).union(box(10000, -300, 10300, 3900)).union(box(10000, 4300, 10300, 8300))
        rooms = [room("H", "起居室", sq(10300, 4000, 4000, 4000), 16.0), room("S", "楼梯间", sq(0, 8300, 3000, 3000), 9.0)]
        doors = [door("dh", "H", "室外", 10150, 7000, [10350, 7000], [9950, 7000]), door("ds", "室外", "S", 1500, 8150, [1500, 7950], [1500, 8350]),
                 door("dx", "室外", "室外x", 5000, -150, [5000, -350], [5000, 50])]
        doors[2]["sides"] = [{"room": "室外"}, {"room": None}]
        t = {"index": 3, "title": "南入户平面图", "floors": [], "rooms": rooms, "doors": doors, "units": [{"id": "U01", "rooms": ["H"], "entry_doors": []}]}
        dr = {"mass": walls, "bg": [], "bounds": (-3000, -3000, 16000, 13000), "names_outside": [{"name": "大堂", "x": 5000, "y": 4000}]}
        v = build_view(t, {"doors": {"doors": []}}, dr)
        self.assertTrue(v["ground"])
        self.assertIn("南入户", v["ground_basis"])
        lobby = next(s for s in v["spaces"] if s.get("inferred"))
        self.assertEqual((lobby["name"], lobby["category"]), ("大堂", "门厅"))
        self.assertEqual(v["paths"][0]["exit_kind"], "首层直通室外的门")
        self.assertEqual(v["units"][0]["exit_count"], 1)


class TestSecondRound(unittest.TestCase):
    def test_antechamber_with_stair_and_elevator_is_shared(self):
        """D6 黄色：门同时开向楼梯间与电梯，名称写"电梯前室"也是合用前室。"""
        rooms = [room("A", "电梯前室", sq(0, 0, 2500, 2500), 6.25), room("S", "楼梯间", sq(2700, 0, 2500, 2500), 6.25), room("E", "电梯井", sq(0, 2700, 2000, 2000), 4.0),
                 room("C", "公共走道", sq(0, -2700, 5000, 2500), 12.5)]
        doors = [door("a", "A", "S", 2600, 1200, [2400, 1200], [2800, 1200]), door("b", "A", "E", 1000, 2600, [1000, 2400], [1000, 2800]), door("c", "A", "C", 1000, -100, [1000, 100], [1000, -300])]
        v = build_view({"index": 1, "title": "标准层", "floors": [], "rooms": rooms, "doors": doors, "units": []}, {"doors": {"doors": []}}, None)
        self.assertEqual(v["antechambers"][0]["category"], "合用前室")

    def test_space_without_stair_or_elevator_is_corridor(self):
        rooms = [room("A", "前室", sq(0, 0, 2500, 2500), 6.25), room("C", "公共走道", sq(0, -2700, 5000, 2500), 12.5)]
        doors = [door("c", "A", "C", 1000, -100, [1000, 100], [1000, -300])]
        v = build_view({"index": 1, "title": "标准层", "floors": [], "rooms": rooms, "doors": doors, "units": []}, {"doors": {"doors": []}}, None)
        self.assertEqual(v["antechambers"], [])
        self.assertEqual(next(s for s in v["spaces"] if s["id"] == "A")["category"], "公共走道")

    def test_elevator_group_no_longer_unrecognized(self):
        a = {**ANALYSIS, "elevators": {"by_view": [{"view": "标准层", "groups": [1, 2, 3]}], "units": []}}
        v = build_view(tower(), a, None)
        self.assertEqual(v["unit_check"]["status"], "按连通分组")
        self.assertEqual(v["unit_check"]["elevator_groups"], 3)
        self.assertNotIn("单元", {u["type"] for u in v["unrecognized"]})

    def test_unit_text_mismatch_is_unrecognized(self):
        a = {**ANALYSIS, "elevators": {"by_view": [], "units": ["一单元", "二单元"]}}
        v = build_view(tower(), a, None)
        self.assertEqual(v["unit_check"]["status"], "未识别")

    def test_ground_without_outdoor_door_does_not_use_stair(self):
        t = tower()
        t["title"] = "一层平面图"
        v = build_view(t, ANALYSIS, None)
        self.assertTrue(v["ground"])
        self.assertEqual(v["paths"][0]["status"], "未识别")
        self.assertIn("直通室外", v["paths"][0]["reason"])

    def test_overlay_low_rise_box(self):
        from drawing.egress.overlay import view_box
        b = view_box({"spaces": [], "unit_doors": [], "rooms_box": [0, 0, 1000, 1000]}, None)
        self.assertEqual(b, (-2500, -2500, 3500, 3500))


if __name__ == "__main__":
    unittest.main()
