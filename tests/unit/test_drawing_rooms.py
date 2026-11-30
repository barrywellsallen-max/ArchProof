# -*- coding: utf-8 -*-
"""V0.2 第一次交付（10/29）：平面模型接入读图流程（含超时与出错的降级）、R4 改用平面模型确定门的类别、
R8 房间使用面积（各限值、误差带、需核对情形、可信度上限）、R11 卫生间门的位置、图纸概况、房间的重新检查修正项。

夹具用 ezdxf 构造（tests/unit/drawing_fixtures/builder.py 的 apartment）：双线墙 200 mm，房间按墙中心线给出，
使用面积 = (宽 − 0.2 m) × (深 − 0.2 m)。
运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_rooms -v
"""
import os
import unittest
from unittest import mock

from drawing.plan import integrate
from drawing.rules import corrections, r_rooms
from drawing.rules.common import Premise
from tests.unit.drawing_fixtures.builder import apartment, run, rule

FULL = [("坐便器", 0, 0), ("淋浴器", 0, 0), ("洗脸盆", 0, 0)]


def fx(names, x, y):
    """在 (x, y) 附近放洁具块（块的插入点须在房间内）。"""
    return [(n, x + 250 + i * 150, y + 300) for i, n in enumerate(names)]


def living_with(targets, door_w=900, entry=True):
    """起居室 (0,0)–(4000,4000) + 右侧依次叠放的房间 targets=[(名称, 宽, 深)]；每间经 x=4000 的墙上一樘门与起居室相连。"""
    rooms = [("起居室", (0, 0, 4000, 4000))]
    doors = [(2000, 0, 1000, "h")] if entry else []
    y = 0
    for name, w, h in targets:
        rooms.append((name, (4000, y, 4000 + w, y + h)))
        doors.append((4000, y + h / 2, door_w, "v"))
        y += h
    return rooms, doors


def items(r, rid, st=None):
    return [i for i in rule(r, rid)["items"] if st is None or i["status"] == st]


def by_room(r, name):
    return next(i for i in items(r, "R8") if i["item"].startswith(name))


class TestPlanIntegration(unittest.TestCase):
    def test_plan_in_analysis(self):
        rooms, doors = living_with([("卧室", 3000, 3000)])
        a, r = run(apartment(rooms, doors))
        p = a["plan"]
        self.assertEqual(p["status"], "完成")
        self.assertFalse(p["ai"]["enabled"])                          # AI 默认关闭
        v = p["views"][0]
        self.assertEqual(v["status"], "可处理")
        self.assertEqual(sorted(x["name"] for x in v["rooms"]), ["卧室", "起居室"])
        self.assertTrue(all(x["confidence"] == "高" for x in v["rooms"]))
        self.assertTrue(v["units"][0]["reliable"])
        self.assertTrue(r_rooms.overview(a)["available"])

    def test_error_degrades(self):
        rooms, doors = living_with([("卧室", 3000, 3000)])
        d = apartment(rooms, doors)
        a0, r0 = run(d)
        with mock.patch("drawing.plan.integrate.build_plan", side_effect=RuntimeError("坏了")):
            a, r = run(d)
        self.assertEqual(a["plan"]["status"], "出错")
        for rid in ("R8", "R11"):
            self.assertEqual(rule(r, rid)["status"], "需核对")
            self.assertIn("平面模型不可用", rule(r, rid)["items"][0]["finding"])
        self.assertTrue(all("原方法" in i["finding"] for i in items(r, "R4")))        # R4 退回原方法
        self.assertEqual(rule(r, "R1"), rule(r0, "R1"))                              # 其余规则照常
        self.assertFalse(r_rooms.overview(a)["available"])

    def test_timeout_degrades(self):
        rooms, doors = living_with([("卧室", 3000, 3000)])
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_TIMEOUT_S": "0"}):
            a, r = run(apartment(rooms, doors))
        self.assertEqual(a["plan"]["status"], "超时")
        self.assertEqual(a["plan"]["views"], [])
        self.assertEqual(rule(r, "R8")["status"], "需核对")

    def test_confidence_mapping(self):
        self.assertEqual(integrate.confidence("确定")[0], "高")
        self.assertEqual(integrate.confidence("推测（可信度高）")[0], "高")
        self.assertEqual(integrate.confidence("AI 推测")[0], "中")
        self.assertEqual(integrate.confidence("推测")[0], "中")                       # AI 关闭时的规则推测
        self.assertEqual(integrate.confidence("需核对")[0], "低")                     # 规则与 AI 不一致
        self.assertEqual(integrate.confidence("未识别")[0], "低")


class TestR8(unittest.TestCase):
    def test_bedroom_kitchen_bath_fail(self):
        rooms, doors = living_with([("卧室", 2200, 2500), ("厨房", 1800, 2200), ("卫生间", 1200, 2500)])
        rooms_fx = fx(["坐便器", "淋浴器", "洗脸盆"], 4000, 4700)
        _, r = run(apartment(rooms, doors, fixtures=rooms_fx))
        self.assertEqual(by_room(r, "卧室")["status"], "问题")                          # 2.0×2.3 = 4.6 < 5
        self.assertEqual(by_room(r, "厨房")["status"], "问题")                          # 1.6×2.0 = 3.2 < 3.5
        bath = by_room(r, "卫生间")
        self.assertEqual(bath["status"], "问题")                                        # 三件集中 1.0×2.3 = 2.3 < 2.5
        self.assertEqual(bath["clause"]["clause_id"], "4.1.6")
        self.assertEqual(bath["fixtures"], ["便器", "洗浴器", "洗面器"])

    def test_bath_incomplete_fixtures(self):
        rooms, doors = living_with([("卫生间", 1200, 2500), ("卫生间", 1500, 2400)])
        _, r = run(apartment(rooms, doors, fixtures=fx(["坐便器"], 4000, 0)))
        small, big = sorted(items(r, "R8"), key=lambda i: i["area_m2"])[:2]
        self.assertEqual(small["status"], "需核对")                                     # 识别不全且 < 2.5
        self.assertIn("识别到：便器", small["finding"])
        self.assertEqual(big["status"], "未发现问题")                                   # 1.3×2.2 = 2.86 > 2.5 + 0.1

    def test_tolerance_band(self):
        rooms, doors = living_with([("卧室", 2200, 2700)])                               # 2.0×2.5 = 5.0
        _, r = run(apartment(rooms, doors))
        it = by_room(r, "卧室")
        self.assertEqual(it["status"], "需核对")
        self.assertIn("处在量取误差范围内", it["finding"])

    def test_living_and_kitchen_recommended(self):
        rooms = [("起居室", (0, 0, 3000, 3300)), ("卧室", (3000, 0, 6200, 3300)), ("厨房", (6200, 0, 8200, 2300))]
        doors = [(1500, 0, 1000, "h"), (3000, 1650, 900, "v"), (6200, 1150, 800, "v")]
        _, r = run(apartment(rooms, doors))
        self.assertEqual(by_room(r, "起居室")["status"], "建议")                        # 2.8×3.1 = 8.68 < 10
        self.assertEqual(by_room(r, "厨房")["status"], "建议")                          # 普通套型 1.8×2.1 = 3.78 < 4.0（推荐）

    def test_double_bed_only_when_bed(self):
        rooms, doors = living_with([("卧室", 3000, 3200)])                               # 2.8×3.0 = 8.4
        _, r = run(apartment(rooms, doors))
        self.assertEqual(by_room(r, "卧室")["status"], "未发现问题")                    # 没有床：只判 5 m²
        _, r = run(apartment(rooms, doors, labels=[("1800x2000", 5000, 1500)]))
        it = by_room(r, "卧室")
        self.assertEqual(it["status"], "建议")                                          # 双人床：< 9 m²（推荐）
        self.assertEqual(it["clause"]["standard_code"], "GB 50096")
        _, r = run(apartment(rooms, doors, labels=[("1200x2000", 5000, 1500)]))
        self.assertEqual(by_room(r, "卧室")["status"], "未发现问题")                    # 单人床：不判 9 m²

    def test_living_bedroom(self):
        # 只有一间卧室、没有起居室的户 → 兼起居的卧室须 ≥ 9 m²
        rooms = [("卧室", (0, 0, 3000, 3300)), ("厨房", (3000, 0, 5200, 2300)), ("卫生间", (3000, 2300, 5200, 3300))]
        doors = [(1500, 0, 1000, "h"), (3000, 1150, 800, "v"), (3000, 2800, 700, "v")]
        _, r = run(apartment(rooms, doors))
        it = by_room(r, "卧室")                                                          # 2.8×3.1 = 8.68
        self.assertEqual(it["status"], "问题")
        self.assertIn("兼起居", it["finding"])
        k = by_room(r, "厨房")                                                           # 最小套型：只判 3.5
        self.assertEqual(k["status"], "未发现问题")

    def test_living_bedroom_unreliable_unit(self):
        # 户内有一间没有名字、没有依据的房间 → 户归组不可靠 → 5–9 m² 的卧室判需核对，不能按宽松的 5 m² 放过
        rooms = [("卧室", (0, 0, 3000, 3300)), ("厨房", (3000, 0, 5200, 2300)), (None, (3000, 2300, 5200, 4300))]
        doors = [(1500, 0, 1000, "h"), (3000, 1150, 800, "v"), (3000, 2800, 700, "v")]
        _, r = run(apartment(rooms, doors))
        it = by_room(r, "卧室")
        self.assertEqual(it["status"], "需核对")
        self.assertIn("不能确定是否兼起居", it["finding"])
        unc = next(i for i in items(r, "R8") if i["item"] == "类别不确定的房间")     # 低可信度的房间不判，只汇总
        self.assertEqual(unc["status"], "需核对")
        self.assertEqual(unc["count"], 1)

    def test_guessed_category_capped(self):
        # 没有名字、有三件洁具 → 推测为卫生间（可信度中）：面积 2.3 < 2.5 原判问题，最多需核对
        rooms, doors = living_with([(None, 1200, 2500)])
        _, r = run(apartment(rooms, doors, fixtures=fx(["坐便器", "淋浴器", "洗脸盆"], 4000, 0)))
        it = next(i for i in items(r, "R8") if i.get("category") == "卫生间")
        self.assertEqual(it["confidence"], "中")
        self.assertEqual(it["status"], "需核对")
        self.assertIn("原判：问题", it["finding"])
        self.assertIn("房间类别为推测", it["finding"])

    def test_combined_space(self):
        rooms, doors = living_with([("卧室", 3000, 3000)])
        rooms[0] = ("客厅/餐厅", (0, 0, 4000, 4500))                                      # 开敞空间 3.8×4.3 = 16.34 ≥ 10×1.5
        _, r = run(apartment(rooms, doors))
        it = next(i for i in items(r, "R8") if i.get("category") == "起居室")
        self.assertEqual(it["status"], "未发现问题")
        self.assertIn("整个开敞空间", it["finding"])
        rooms[0] = ("客厅/餐厅", (0, 0, 4000, 4000))                                      # 14.44：≥ 10 但 < 15，量不出客厅自身面积
        _, r = run(apartment(rooms, doors))
        it = next(i for i in items(r, "R8") if i.get("category") == "起居室")
        self.assertEqual(it["status"], "需核对")


class TestR11(unittest.TestCase):
    def kitchen_bath(self, toilet):
        rooms = [("起居室", (0, 0, 4000, 4000)), ("厨房", (4000, 0, 6500, 2400)), ("卫生间", (4000, 2400, 6500, 4000))]
        doors = [(2000, 0, 1000, "h"), (4000, 1200, 800, "v"), (5250, 2400, 700, "h")]
        return apartment(rooms, doors, fixtures=fx(["坐便器"], 4000, 2400) if toilet else ())

    def test_bath_door_into_kitchen(self):
        _, r = run(self.kitchen_bath(True))
        it = next(i for i in items(r, "R11") if "厨房" in i["item"])
        self.assertEqual(it["status"], "问题")
        self.assertEqual(it["clause"]["clause_id"], "4.1.6")
        _, r = run(self.kitchen_bath(False))
        it = next(i for i in items(r, "R11") if "厨房" in i["item"])
        self.assertEqual(it["status"], "需核对")                                         # 未识别到便器

    def test_bath_door_into_living(self):
        rooms, doors = living_with([("卫生间", 2000, 2500)])
        _, r = run(apartment(rooms, doors))
        it = items(r, "R11")[0]
        self.assertEqual(it["status"], "建议")
        self.assertEqual(it["clause"]["clause_id"], "5.4.3")
        self.assertTrue(it["object_id"].startswith("r11-door-"))

    def test_bath_door_via_corridor(self):
        rooms = [("起居室", (0, 0, 4000, 4000)), ("过道", (4000, 0, 5200, 4000)), ("卫生间", (5200, 0, 7200, 2500))]
        doors = [(2000, 0, 1000, "h"), (4000, 2000, 900, "v"), (5200, 1250, 700, "v")]
        _, r = run(apartment(rooms, doors))
        self.assertEqual(items(r, "R11")[0]["status"], "未发现问题")                    # 经过道进入的不算


class TestR4Plan(unittest.TestCase):
    def test_source_and_guessed_cap(self):
        # 无名房间有洁具 → 推测为卫生间（可信度中）；门 600 < 卫生间门 700 原判问题，最多需核对
        rooms, doors = living_with([(None, 2000, 2500)], door_w=600)
        _, r = run(apartment(rooms, doors, fixtures=fx(["坐便器", "洗脸盆"], 4000, 0)))
        it = next(i for i in items(r, "R4") if "600" in i["item"])
        self.assertEqual(it["status"], "需核对")
        self.assertIn("门一侧房间为推测", it["finding"])
        self.assertIn("门类别来源：平面模型", it["finding"])

    def test_plan_resolves_unread_side(self):
        # 原方法：门的一侧 9 m 内没有房间名时类别不确定；平面模型围出房间后两侧都确定
        rooms, doors = living_with([("卧室", 3000, 3000)])
        _, r = run(apartment(rooms, doors))
        it = next(i for i in items(r, "R4") if "卧室" in i["item"])
        self.assertEqual(it["status"], "未发现问题")
        self.assertEqual(it["category"], "卧室门")


class TestCorrections(unittest.TestCase):
    def test_room_corrections(self):
        rooms, doors = living_with([("卫生间", 1200, 2500), (None, 3000, 3000)])
        a, r = run(apartment(rooms, doors))
        bath = by_room(r, "卫生间")
        self.assertEqual(bath["status"], "需核对")                                       # 没有识别到洁具
        unknown = next(x for x in a["plan"]["views"][0]["rooms"] if not x["name"])
        merged = corrections.validate({"objects": [{"object_id": bath["object_id"], "fixtures": ["便器", "洗浴器", "洗面器"]},
                                                   {"object_id": unknown["object_id"], "category": "卧室"}]}, a)
        from drawing.rules import run_rules
        r2 = run_rules(corrections.apply(a, merged), Premise())
        b2 = next(i for i in rule(r2, "R8")["items"] if i.get("object_id") == bath["object_id"])
        self.assertEqual(b2["status"], "问题")                                           # 三件集中 2.3 < 2.5
        self.assertTrue(b2["user_provided"])
        u2 = next(i for i in rule(r2, "R8")["items"] if i.get("object_id") == unknown["object_id"])
        self.assertEqual(u2["category"], "卧室")
        texts = [c["text"] for c in corrections.changes(a, merged, {})]
        self.assertTrue(any(t.startswith("卫生间洁具配置") and "便器、洗浴器、洗面器" in t for t in texts), texts)
        self.assertTrue(any(t.startswith("房间类别") for t in texts), texts)

    def test_area_and_limits_not_correctable(self):
        rooms, doors = living_with([("卫生间", 1200, 2500)])
        a, r = run(apartment(rooms, doors))
        oid = by_room(r, "卫生间")["object_id"]
        for bad in ({"object_id": oid, "area_m2": 3.0}, {"object_id": oid, "category": "储藏室"},
                    {"object_id": oid, "fixtures": ["马桶圈"]}, {"object_id": oid, "unit": "U99"}):
            with self.assertRaises(corrections.CorrectionError):
                corrections.validate({"objects": [bad]}, a)


class TestHelpers(unittest.TestCase):
    def test_compare(self):
        self.assertEqual(r_rooms.compare(4.6, 5)[0], "below")
        self.assertEqual(r_rooms.compare(4.96, 5)[0], "near")
        self.assertEqual(r_rooms.compare(5.2, 5)[0], "ok")
        self.assertEqual(r_rooms.compare(10.08, 10)[0], "near")                          # V0.2.1：1%×10 = 0.1 > 0.05
        self.assertEqual(r_rooms.compare(10.15, 10)[0], "ok")
        self.assertEqual(r_rooms.compare(4.93, 5)[0], "below")                           # ±0.05
        self.assertEqual(r_rooms.compare(13, 10, combined=True)[0], "combined")
        self.assertEqual(r_rooms.compare(16, 10, combined=True)[0], "ok")

    def test_fixture_labels(self):
        room = {"blocks": [["*U12", 900, 1100], ["MATONG01", 400, 700]], "labels": ["700*390", "600*370", "1600x2150", "洗衣机"]}
        got = r_rooms.detect_fixtures(room)
        self.assertEqual(sorted(got), ["便器", "洗衣机", "洗面器"])
        self.assertEqual(len(got["便器"]), 2)                                            # 块名 + 尺寸标注
        beds = r_rooms.detect_beds(room)
        self.assertEqual([w for _, w in beds], [1600])


if __name__ == "__main__":
    unittest.main()


class TestDrawingTools(unittest.TestCase):
    def test_rule_id_and_overview_lines(self):
        from agent import drawing_tools
        self.assertEqual(drawing_tools.validate("drawing_result", {"rule_id": "R8"}), [])
        self.assertEqual(drawing_tools.validate("drawing_result", {"rule_id": "R11"}), [])
        self.assertEqual(drawing_tools.validate("drawing_result", {"rule_id": "R10"}), [])
        self.assertTrue(drawing_tools.validate("drawing_result", {"rule_id": "R12"}))
        rooms, doors = living_with([("卧室", 3000, 3000), ("卫生间", 2000, 1000)])       # 叠放的房间不超出起居室的 4 m 深度
        a, _ = run(apartment(rooms, doors))
        lines = drawing_tools.overview_lines(r_rooms.overview(a))
        self.assertEqual(lines[0], "图纸概况（只汇总识别结果，不作判定）：")
        self.assertIn("1 户（1室1厅0厨1卫，户型为推测）", lines[1])
        self.assertEqual(drawing_tools.overview_lines({"available": False, "reason": "平面模型超时：x"}), ["图纸概况：平面模型超时：x。"])


# ---------------- V0.2.1 修订（10/30）----------------
def plan_of(rooms, doors=(), units=()):
    """构造只含平面模型结果的读图明细（规则层单元测试用）。rooms：房间字典（字段同 drawing/plan/integrate.compact）。"""
    base = {"object_id": None, "names": [], "name_points": [], "name_status": "确定", "basis": "", "categories": [],
            "confidence": "高", "confidence_basis": "名称确定（面内房间名）", "doors": [], "windows": 0, "blocks": [],
            "shapes": [], "labels": [], "kind": "房间", "unit": None}
    rs = []
    for i, r in enumerate(rooms):
        x = {**base, **r}
        x["object_id"] = x["object_id"] or f"room-{i}"
        x["names"] = x["names"] or [x["name"]]
        from drawing.plan.ai.categories import category_of
        x["category"] = x.get("category") or category_of(x["name"])
        x["categories"] = x["categories"] or [category_of(n) for n in x["names"]]
        rs.append(x)
    return {"plan": {"status": "完成", "views": [{"index": 1, "title": "标准层平面图", "floors": [], "status": "可处理",
                                                  "rooms": rs, "doors": list(doors), "units": list(units)}]}}


def sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


class TestV021(unittest.TestCase):
    def r8(self, a):
        return {i.get("room_id"): i for i in r_rooms.run_r8(a, Premise())["items"]}

    def test_guessed_needs_5m2(self):
        a = plan_of([{"id": "R1", "name": "卫生间", "name_status": "推测", "confidence": "中", "confidence_basis": "规则推测", "area_m2": 3.2,
                      "outline": sq(0, 0, 2000, 1600)},
                     {"id": "R2", "name": "卧室", "name_status": "推测", "confidence": "中", "confidence_basis": "规则推测", "area_m2": 10.0,
                      "outline": sq(3000, 0, 2000, 4000)}])
        it = self.r8(a)
        self.assertEqual(it["R1"]["status"], "需核对")                                  # 3.2 ≥ 2.5 但 < 5：推测不能单独支撑未发现问题
        self.assertIn("不据推测判未发现问题", it["R1"]["finding"])
        self.assertEqual(it["R2"]["status"], "未发现问题")                              # ≥ 5 m²

    def test_bay_window_note(self):
        a = plan_of([{"id": "R1", "name": "主卫", "area_m2": 3.0, "bay_windows_m2": 0.6, "outline": sq(0, 0, 2000, 1500)}])
        self.assertIn("另有飘窗 0.60 m² 未计入", self.r8(a)["R1"]["finding"])

    def xichu(self, reliable, other_kitchen):
        rooms = [{"id": "R1", "name": "客厅/西厨", "names": ["客厅", "西厨"], "area_m2": 30.0, "outline": sq(0, 0, 6000, 5000), "unit": "U01"}]
        if other_kitchen:
            rooms.append({"id": "R2", "name": "厨房", "area_m2": 6.0, "outline": sq(6000, 0, 2000, 3000), "unit": "U01"})
        units = [{"id": "U01", "rooms": [r["id"] for r in rooms], "entry_doors": [{"door": "d", "to": "室外"}], "reliable": reliable,
                  "reliable_basis": "测试"}]
        return self.r8(plan_of(rooms, units=units))

    def test_xichu(self):
        it = self.xichu(True, True)
        self.assertEqual(it["R1"]["category"], "起居室")                                 # 户内另有厨房：西厨不按厨房检查
        self.assertIn("“西厨”不按厨房检查", it["R1"]["finding"])
        self.assertNotIn("R1", self.xichu(True, False))                                 # 户内没有其他厨房：起居室 + 厨房两类，可信度低不判
        self.assertNotIn("R1", self.xichu(False, True))                                 # 户归组不可靠：维持原样

    def test_dining_counts_as_living(self):
        rooms = [{"id": "B", "name": "卫生间", "area_m2": 3.0, "outline": sq(0, 0, 1500, 2000)},
                 {"id": "L", "name": "客厅/餐厅", "names": ["客厅", "餐厅"], "area_m2": 30.0, "outline": sq(1500, 0, 6000, 5000),
                  "name_points": [{"name": "餐厅", "x": 2500, "y": 1000}, {"name": "客厅", "x": 6000, "y": 4000}]}]
        door = {"id": "door-1", "x": 1500, "y": 1000, "width_mm": 700,
                "sides": [{"room": "B", "confidence": "高"}, {"room": "L", "confidence": "高"}], "side_pts": [[1300, 1000], [1700, 1000]]}
        it = r_rooms.run_r11(plan_of(rooms, [door]), Premise())["items"][0]
        self.assertEqual(it["status"], "建议")                                          # 最靠近"餐厅"视同起居室（厅）
        self.assertIn("门最靠近“餐厅”", it["finding"])

    def test_corridor_zone(self):
        # 起居室为 L 形：卫生间门开在 1.2 m 宽的过道式区域里
        living = [[1500, 0], [2700, 0], [2700, 3000], [8000, 3000], [8000, 8000], [1500, 8000]]
        rooms = [{"id": "B", "name": "卫生间", "area_m2": 3.0, "outline": sq(0, 0, 1500, 2000)},
                 {"id": "L", "name": "起居室", "area_m2": 40.0, "outline": living}]
        door = {"id": "door-1", "x": 1500, "y": 1000, "width_mm": 700,
                "sides": [{"room": "B", "confidence": "高"}, {"room": "L", "confidence": "高"}], "side_pts": [[1300, 1000], [1700, 1000]]}
        it = r_rooms.run_r11(plan_of(rooms, [door]), Premise())["items"][0]
        self.assertEqual(it["status"], "需核对")
        self.assertIn("过道式区域", it["finding"])
        rooms[1]["outline"] = sq(1500, 0, 6000, 6000)                                     # 门外是开阔的起居室：仍判建议
        it = r_rooms.run_r11(plan_of(rooms, [door]), Premise())["items"][0]
        self.assertEqual(it["status"], "建议")

    def test_unit_reliability_relaxed(self):
        from drawing.plan.integrate import _units
        rooms = [{"id": "K", "name": "厨房", "area_m2": 6, "confidence": "高"}, {"id": "S", "name": "储物间", "area_m2": 1.5, "confidence": "高"},
                 {"id": "B", "name": "卧室", "area_m2": 10, "confidence": "高"}]
        v = {"units": [{"id": "U01", "rooms": ["K", "S", "B"], "entry_doors": [{"door": "e", "to": "室外"}]}],
             "doors": [{"id": "d1", "kind": None, "sides": [{"room": "S"}, {"room": None}]}]}
        self.assertTrue(_units(v, rooms)[0]["reliable"])                                  # 一侧未识别的门在储物间：不影响
        v["doors"].append({"id": "d2", "kind": "柜门 / 检修门（推测）", "sides": [{"room": "K"}, {"room": None}]})
        self.assertTrue(_units(v, rooms)[0]["reliable"])                                  # 柜门 / 检修门：不影响
        v["doors"].append({"id": "d3", "kind": None, "sides": [{"room": "B"}, {"room": None, "guess_name": "阳台"}]})
        u = _units(v, rooms)[0]
        self.assertTrue(u["reliable"])                                                    # 卧室的阳台门（门外未围合）：V0.2.2 起不影响，依据写进说明
        self.assertIn("阳台门", u["reliable_basis"])
        v["doors"].append({"id": "d4", "kind": None, "sides": [{"room": "B"}, {"room": None, "guess_name": "门厅"}]})
        u = _units(v, rooms)[0]
        self.assertFalse(u["reliable"])                                                   # 门外不是阳台：仍不可靠
        self.assertIn("1 樘门的一侧未识别", u["reliable_basis"])

    def test_fixture_shapes(self):
        got = r_rooms.detect_fixtures({"shapes": [[870, 1540], [441, 500], [400, 700], [280, 380]]})
        self.assertEqual(sorted(got), ["便器", "洗浴器", "洗面器"])                       # 浴缸、洗面器、坐便器；280×380 不认
        self.assertEqual(got["洗浴器"], ["图形 1540×870 mm"])
        got = r_rooms.detect_fixtures({"blocks": [["8877776655WC-立管", 200, 200]]})
        self.assertNotIn("便器", got)                                                    # "WC-立管"是排水立管，不是便器
