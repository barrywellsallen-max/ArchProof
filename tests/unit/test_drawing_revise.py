# -*- coding: utf-8 -*-
"""V0.4 第一步：虚线修改建议各档（直接画、有条件画、不画）、隔壁检查、墙段不足、取整；不改动判定结果。

夹具用 ezdxf 构造（tests/unit/drawing_fixtures/builder.py 的 apartment）：双线墙 200 mm，房间按墙中心线给出。
运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_revise -v
"""
import json
import unittest

from drawing.revise import suggest
from drawing.rules import run_rules
from drawing.rules.common import Premise
from drawing.worker import judge
from tests.unit.drawing_fixtures.builder import apartment, run

P = {"stair_type": "不确定", "project": "新建", "urban": True, "building_type": "住宅"}


def result_of(doc, premise=None):
    a, _ = run(doc)
    return judge(json.dumps(a, ensure_ascii=False, default=str), premise or P)[0], a


def items(res, rid):
    return next(r for r in res["rules"] if r["id"] == rid)["items"]


class TestRounding(unittest.TestCase):
    def test_ceil(self):
        self.assertEqual(suggest.ceil_mm(91), 100)
        self.assertEqual(suggest.ceil_mm(100), 100)
        self.assertEqual(suggest.ceil_mm(100.4), 110)
        self.assertEqual(suggest.ceil_mm(0.2), 10)


class TestNoChangeToVerdicts(unittest.TestCase):
    def test_statuses_same_as_rules(self):
        rooms = [("起居室", (0, 0, 4000, 4000)), ("卧室", (4000, 0, 6500, 2000))]
        doc = apartment(rooms, [(4000, 1000, 700, "v"), (2000, 0, 1000, "h")])
        res, a = result_of(doc)
        plain = run_rules(json.loads(json.dumps(a, default=str)), Premise(**P))
        for r0, r1 in zip(plain["rules"], res["rules"]):
            self.assertEqual([i["status"] for i in r0["items"]], [i["status"] for i in r1["items"]], r0["id"])
            self.assertEqual([i["finding"] for i in r0["items"]], [i["finding"] for i in r1["items"]], r0["id"])


class TestR4Door(unittest.TestCase):
    def _r4(self, res, st="问题"):
        return next(i for i in items(res, "R4") if i["status"] == st)

    def test_widen_one_side_prefers_longer(self):
        # 起居室右墙 x=4000 长 4 m；700 宽卧室门偏下，上方墙段更长，应向上加宽（V0.4.1：写"向门轴一侧"，不写上下左右）
        rooms = [("起居室", (0, 0, 4000, 6000)), ("卧室", (4000, 0, 8000, 6000))]
        res, _ = result_of(apartment(rooms, [(4000, 1500, 700, "v"), (2000, 0, 1000, "h")]))
        it = self._r4(res)
        s = it["suggestion"]
        self.assertTrue(s["available"], s)
        self.assertEqual(s["type"], "door_widen")
        sc = s["schemes"][0]
        self.assertEqual(sc["distance_mm"], 100)
        self.assertEqual(sc["direction"], "向门轴一侧")
        kinds = [e["kind"] for e in sc["entities"]]
        self.assertIn("dim", kinds)
        self.assertEqual(next(e for e in sc["entities"] if e["kind"] == "dim")["text"], "+100")

    def test_corner_blocks_one_side(self):
        # 门紧贴下面的墙角：只能向上（门轴在上侧）
        rooms = [("起居室", (0, 0, 4000, 4000)), ("卧室", (4000, 0, 8000, 4000))]
        res, _ = result_of(apartment(rooms, [(4000, 460, 700, "v"), (2000, 0, 1000, "h")]))
        sc = self._r4(res)["suggestion"]["schemes"][0]
        self.assertEqual(sc["direction"], "向门轴一侧")

    def test_both_sides_short(self):
        # 2 m 宽的卧室隔墙上一樘 700 门，上下都紧贴墙角：不画
        rooms = [("起居室", (0, 0, 4000, 1100)), ("卧室", (4000, 0, 8000, 1100))]
        res, _ = result_of(apartment(rooms, [(4000, 550, 700, "v")]))
        it = self._r4(res)
        s = it["suggestion"]
        self.assertFalse(s["available"])
        self.assertEqual(s["reason"], "两侧墙段不足，需调整墙体或门的位置")
        self.assertEqual(s["schemes"], [])

    def test_neighbour_door_blocks(self):
        # 门上方紧邻另一樘门：向下加宽（门把手一侧）
        rooms = [("起居室", (0, 0, 4000, 6000)), ("卧室", (4000, 0, 8000, 3000)), ("卧室", (4000, 3000, 8000, 6000))]
        res, _ = result_of(apartment(rooms, [(4000, 2500, 700, "v"), (4000, 3500, 900, "v")]))
        it = next(i for i in items(res, "R4") if i["status"] == "问题")
        self.assertEqual(it["suggestion"]["schemes"][0]["direction"], "向门把手一侧")

    def test_need_check_not_drawn(self):
        rooms = [("起居室", (0, 0, 4000, 4000)), (None, (4000, 0, 8000, 4000))]
        res, _ = result_of(apartment(rooms, [(4000, 2000, 700, "v")]))
        for i in items(res, "R4"):
            if i["status"] == "需核对":
                self.assertEqual(i["suggestion"]["tier"], "不画")
                self.assertFalse(i["suggestion"]["available"])


class TestWallMove(unittest.TestCase):
    def _r8(self, res, name="卧室"):
        return next(i for i in items(res, "R8") if i["item"].startswith(name))

    def test_conditional_picks_smallest_two(self):
        # 小卧室四周：下为外墙；左、上为大起居室，移墙后不出问题
        rooms = [("卧室", (0, 0, 2000, 2400)), ("起居室", (2000, 0, 7000, 5000)), ("书房", (0, 2400, 2000, 5000))]
        res, _ = result_of(apartment(rooms, [(2000, 1200, 900, "v"), (4000, 0, 1000, "h"), (2000, 3500, 900, "v")]))
        it = self._r8(res)
        self.assertEqual(it["status"], "问题", it["finding"])
        s = it["suggestion"]
        self.assertEqual(s["tier"], "有条件画")
        self.assertTrue(s["available"], s)
        self.assertLessEqual(len(s["schemes"]), 2)
        dist = [x["distance_mm"] for x in s["schemes"]]
        self.assertEqual(dist, sorted(dist))
        for x in dist:
            self.assertEqual(x % 10, 0)
        self.assertEqual(s["schemes"][0]["no"], 1)

    def test_neighbor_new_problem_excluded(self):
        # 小卧室的右墙隔壁是刚好 5 m² 多一点的卧室：移墙会让隔壁不足 5 m²，这面墙被排除
        rooms = [("卧室", (0, 0, 2000, 2400)), ("卧室", (2000, 0, 4400, 2400))]
        res, _ = result_of(apartment(rooms, [(2000, 1200, 900, "v"), (3200, 0, 1000, "h")]))
        it = next(i for i in items(res, "R8") if i["status"] == "问题" and "V01-R" in i["item"])
        s = it["suggestion"]
        self.assertFalse(s["available"], s)
        self.assertEqual(s["reason"], "需调整布局，未给出图形建议")
        self.assertTrue(any("隔壁新出问题" in x["why"] for x in s.get("excluded", [])), s)

    def test_outer_wall_not_moved(self):
        rooms = [("卧室", (0, 0, 2000, 2400)), ("起居室", (2000, 0, 7000, 5000))]
        res, _ = result_of(apartment(rooms, [(2000, 1200, 900, "v"), (4000, 0, 1000, "h")]))
        s = self._r8(res)["suggestion"]
        self.assertTrue(any("外墙" in x["why"] for x in s["excluded"]), s)
        self.assertFalse(any("左" in x["direction"] or "下" in x["direction"] for x in s["schemes"]), s)

    def test_stair_wall_not_moved(self):
        rooms = [("卧室", (0, 0, 2000, 2400)), ("楼梯间", (2000, 0, 5000, 5000))]
        res, _ = result_of(apartment(rooms, [(2000, 1200, 900, "v")]))
        s = self._r8(res)["suggestion"]
        self.assertTrue(any("楼梯间" in x["why"] for x in s.get("excluded", [])), s)
        self.assertFalse(any("楼梯间" in x.get("neighbor", "") for x in s["schemes"]))

    def test_r9_short_side_moves_long_walls_only(self):
        # 短边 1.40 m、长 5 m 的卧室：只有垂直于短边的墙能解决
        rooms = [("卧室", (0, 0, 1600, 5200)), ("起居室", (1600, 0, 7000, 5200))]
        res, _ = result_of(apartment(rooms, [(1600, 2600, 900, "v"), (4000, 0, 1000, "h")]))
        it = next(i for i in items(res, "R9") if i["status"] == "问题")
        s = it["suggestion"]
        self.assertEqual(s["tier"], "直接画")
        self.assertTrue(s["available"], s)
        self.assertEqual(s["schemes"][0]["distance_mm"], 430)     # 1.80 − 1.40 + 误差带 20 mm + 1 mm，向上取整（V0.4.1）
        self.assertIn("起居室", s["schemes"][0]["neighbor"])


class TestEdges(unittest.TestCase):
    def test_short_side_one_scheme_per_side(self):
        # 卧室右墙折成两段（右上角凸出一小块）：按短边试算时右侧只算一个方案
        res = {"outline": [[0, 0], [1600, 0], [1600, 3000], [1700, 3000], [1700, 5000], [0, 5000]]}
        from shapely.geometry import Polygon
        edges = suggest.room_edges(Polygon(res["outline"]), 800)
        right = [e for e in edges if e["n"][0] > 0.9]
        self.assertEqual(len(right), 2)
        self.assertGreater(right[0]["len"], right[1]["len"] - 1001)


class TestNotDrawn(unittest.TestCase):
    def test_r10_r11_only_text(self):
        rooms = [("起居室", (0, 0, 4000, 4000)), ("卫生间", (4000, 0, 6500, 2000))]
        res, _ = result_of(apartment(rooms, [(4000, 1000, 900, "v"), (2000, 0, 1000, "h")]))
        for it in items(res, "R11") + items(res, "R10"):
            if it["status"] in ("问题", "建议"):
                self.assertEqual(it["suggestion"]["tier"], "不画")
                self.assertTrue(it["suggestion"]["reason"])

    def test_pass_has_no_suggestion(self):
        rooms = [("起居室", (0, 0, 4000, 4000)), ("卧室", (4000, 0, 8000, 4000))]
        res, _ = result_of(apartment(rooms, [(4000, 2000, 900, "v"), (2000, 0, 1000, "h")]))
        for r in res["rules"]:
            for it in r["items"]:
                if it["status"] == "未发现问题":
                    self.assertNotIn("suggestion", it)


class TestSwing(unittest.TestCase):
    def test_mirror(self):
        d = {"frame": {"c": [0, 0], "u": [1, 0]}, "swing_arcs": [{"hinge": [-450, 0], "pts": [[-450, 900], [0, 700], [450, 0]]}]}
        s = suggest.door_swing(d, "楼梯间")
        self.assertTrue(s["available"])
        poly = next(e for e in s["schemes"][0]["entities"] if e["kind"] == "polyline")
        self.assertEqual(poly["pts"][0], [-450, -900])         # 沿门洞中线翻到另一侧
        leaf = next(e for e in s["schemes"][0]["entities"] if e["kind"] == "line")
        self.assertEqual(leaf["pts"], [[-450, 0], [-450, -900]])
        self.assertIn("楼梯间", s["schemes"][0]["summary"])

    def test_no_arc(self):
        self.assertFalse(suggest.door_swing({"frame": {"c": [0, 0], "u": [1, 0]}, "swing_arcs": []}, "楼梯间")["available"])


class TestFailSafe(unittest.TestCase):
    def test_exception_keeps_result(self):
        res = {"premise": P, "rules": [{"id": "R4", "name": "门宽", "items": [{"item": "门", "status": "问题", "finding": "x", "object_id": "door-x", "category": "卧室门"}]}]}
        from unittest import mock
        with mock.patch.object(suggest, "_r4", side_effect=ValueError("boom")):
            suggest.attach_suggestions(res, {})
        it = res["rules"][0]["items"][0]
        self.assertEqual(it["status"], "问题")
        self.assertFalse(it["suggestion"]["available"])


if __name__ == "__main__":
    unittest.main()
