# -*- coding: utf-8 -*-
"""平面模型原型（可行性验证第二阶段）：洞口封口、门两侧、推测规则、与现有方法对比、确定性。"""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from shapely.geometry import box

from drawing import libredwg
from drawing.plan import model as M

ROOT = Path(__file__).resolve().parents[2]
E1 = ROOT / "tests" / "测试图纸t3格式" / "260平住宅户型平面图_t3.dwg"


def ins(w=900.0, t=200.0, x=2000.0, y=100.0):
    """开口沿 X 轴、宽 w、块 Y 向尺寸 t、中心 (x, y) 的门窗块。"""
    return SimpleNamespace(m=(w, 0.0, 0.0, t, x, y), p=(x, y), name="$DorLib2D$00000001")


class TestOpening(unittest.TestCase):
    CFG = M.rules()

    def test_faces_and_closure(self):
        walls = [((0, 0), (1550, 0)), ((2450, 0), (5000, 0)), ((0, 200), (1550, 200)), ((2450, 200), (5000, 200))]
        idx = M.STRtree([M.LineString(s) for s in walls])
        fr = M._frame(ins())
        pos, neg = M.wall_faces(fr, idx, walls, self.CFG)
        self.assertEqual((round(pos), round(neg)), (100, -100))
        rect, p2, n2, note = M.closure(fr, (pos, neg), self.CFG)
        self.assertEqual(note, "")
        self.assertAlmostEqual(rect.bounds[1], 0, places=3)
        self.assertAlmostEqual(rect.bounds[3], 200, places=3)
        self.assertAlmostEqual(rect.bounds[2] - rect.bounds[0], 900 + 2 * self.CFG["opening"]["extend_mm"], places=3)

    def test_closure_without_walls_uses_block_thickness(self):
        fr = M._frame(ins(t=240.0))
        rect, pos, neg, note = M.closure(fr, (None, None), self.CFG)
        self.assertEqual((pos, neg), (120.0, -120.0))
        self.assertIn("按门窗块厚度封口", note)

    def test_one_side_mirrored(self):
        fr = M._frame(ins())
        _, pos, neg, note = M.closure(fr, (150.0, None), self.CFG)
        self.assertEqual((pos, neg), (150.0, -150.0))
        self.assertIn("对称", note)


class TestOpenSide(unittest.TestCase):
    CFG = M.rules()

    def test_name_nearby_guessed(self):
        mass = box(-100, -5000, 0, 5000)                       # 一道墙，取样点在墙右侧
        names = [{"name": "卧室", "x": 2000, "y": 0, "reason": "房间名落在未围合区域（房间没围严或被剔除的面）"}]
        sd = M._open_side((300, 0), (1, 0), names, mass, self.CFG)
        self.assertEqual((sd["status"], sd["name"]), (M.GUESSED, "卧室"))
        self.assertIn("中间不隔墙", sd["basis"])

    def test_name_behind_wall_not_used(self):
        mass = box(1000, -5000, 1100, 5000)
        names = [{"name": "卧室", "x": 2000, "y": 0, "reason": "房间名落在未围合区域（房间没围严或被剔除的面）"}]
        sd = M._open_side((300, 0), (1, 0), names, mass, self.CFG)
        self.assertEqual(sd["status"], M.UNKNOWN)               # 门外 0.7 m 有墙，又没有可用的房间名
        self.assertIn("没有围合", sd["reason"])

    def test_open_air_guessed_outside(self):
        mass = box(-100, -5000, 0, 5000)
        sd = M._open_side((300, 0), (1, 0), [], mass, self.CFG)
        self.assertEqual((sd["status"], sd["name"]), (M.GUESSED, "室外"))


class TestCorridorAndCompare(unittest.TestCase):
    def test_corridor_joins_two_dwellings(self):
        rooms = [{"id": f"R{i}", "name": n, "name_status": M.CONFIRMED if n else M.UNKNOWN}
                 for i, n in enumerate(["卧室", "客厅", "厨房", "卧室", "客厅", "厨房", None])]
        doors = [{"sides": [{"room": a}, {"room": b}]} for a, b in
                 [("R0", "R1"), ("R1", "R2"), ("R3", "R4"), ("R4", "R5"), ("R1", "R6"), ("R4", "R6")]]
        M._infer_corridors(rooms, doors, M.rules())
        self.assertEqual((rooms[6]["name"], rooms[6]["name_status"]), ("公共走道", M.GUESSED))

    def test_hallway_inside_one_dwelling_not_corridor(self):
        rooms = [{"id": f"R{i}", "name": n, "name_status": M.CONFIRMED if n else M.UNKNOWN}
                 for i, n in enumerate(["卧室", "卧室", "卫生间", None])]
        doors = [{"sides": [{"room": a}, {"room": "R3"}]} for a in ("R0", "R1", "R2")]
        M._infer_corridors(rooms, doors, M.rules())
        self.assertEqual(rooms[3]["name_status"], M.UNKNOWN)

    def test_compare(self):
        rec = {"sides": [{"name": "客厅/餐厅", "names": ["客厅", "餐厅"], "status": M.CONFIRMED}, {"name": "厨房", "status": M.CONFIRMED}]}
        ex = {"sides": [{"room": "厨房"}, {"room": "餐厅"}]}
        self.assertEqual(M._compare(rec, ex)["result"], "一致")
        ex2 = {"sides": [{"room": "厨房"}, {"room": "卧室"}]}
        self.assertEqual(M._compare(rec, ex2)["result"], "不一致")
        ex3 = {"sides": [{"room": "厨房"}, {"room": None}]}
        self.assertEqual(M._compare(rec, ex3)["result"], "现有方法未识别")
        out = {"sides": [{"name": "室外", "status": M.GUESSED}, {"name": "厨房", "status": M.CONFIRMED}]}
        self.assertEqual(M._compare(out, {"sides": [{"room": "阳台"}, {"room": "厨房"}]})["result"], "一致")


class TestTextCenter(unittest.TestCase):
    def test_left_aligned_text(self):
        e = SimpleNamespace(kind="TEXT", text="卧室", height=300.0, p=(0.0, 0.0), p_align=None, halign=0, valign=0,
                            rotation=0.0, width_factor=1.0)
        self.assertEqual(M.text_center(e, (1, 0, 0, 1, 0, 0)), (300.0, 150.0))

    def test_mtext_middle_center(self):
        e = SimpleNamespace(kind="MTEXT", text="客厅", height=300.0, p=(1000.0, 1000.0), attach=5, rect_w=0.0, xdir_rot=0.0)
        self.assertEqual(M.text_center(e, (1, 0, 0, 1, 0, 0)), (1000.0, 1000.0))


@unittest.skipUnless(libredwg.available() and E1.exists(), "本机没有 LibreDWG 或 E1 图纸")
class TestE1(unittest.TestCase):
    """E1（260 平双拼住宅）：结构最简单的对照图，回归断言。"""

    @classmethod
    def setUpClass(cls):
        cls.m, _ = M.build_plan(E1, "E1")
        cls.m2, _ = M.build_plan(E1, "E1")

    def test_repeat_identical(self):
        a = {k: v for k, v in self.m.items() if k != "seconds"}
        b = {k: v for k, v in self.m2.items() if k != "seconds"}
        self.assertEqual(json.dumps(a, ensure_ascii=False, sort_keys=True), json.dumps(b, ensure_ascii=False, sort_keys=True))

    def test_all_plans_processable(self):
        s = self.m["stats"]
        self.assertEqual((s["floor_plans"], s["processable"]), (3, 3))

    def test_known_rooms_and_doors(self):
        first = next(v for v in self.m["views"] if "首层" in v["title"])
        names = sorted(r["name"] for r in first["rooms"] if r["name_status"] == M.CONFIRMED)
        self.assertEqual(names.count("卧室"), 4)
        self.assertEqual(names.count("卫生间"), 2)
        conn = [d["connects"] for d in first["doors"] if d["status"] == M.CONFIRMED]
        self.assertIn("卫生间 ↔ 客厅/餐厅", conn)
        self.assertEqual(len(first["units"]), 2)            # 双拼：每层两户

    def test_guesses_have_basis(self):
        for v in self.m["views"]:
            for r in v["rooms"]:
                if r["name_status"] == M.GUESSED:
                    self.assertTrue(r["basis"])
            for d in v["doors"]:
                for sd in d["sides"]:
                    if sd.get("status") == M.GUESSED:
                        self.assertTrue(sd.get("basis"))
                    if sd.get("status") == M.UNKNOWN:
                        self.assertTrue(sd.get("reason") or d.get("reason"))


if __name__ == "__main__":
    unittest.main()


# ---------------- 第二轮的规则 ----------------
from shapely.geometry import Polygon  # noqa: E402

D6 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D6"
D1 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D1"


class TestRound2Helpers(unittest.TestCase):
    CFG = M.rules()

    def test_size_label(self):
        bed = {"long": [1900, 2250], "short": [1200, 2000]}
        self.assertTrue(M._size_match("1600x2150", bed))
        self.assertTrue(M._size_match("2150*1600", bed))
        self.assertFalse(M._size_match("700*390", bed))
        self.assertFalse(M._size_match("D=550", bed))

    def test_elevator_symbol(self):
        rule = next(r for r in self.CFG["inference"]["rules"] if r.get("symbol") == "elevator")
        f = box(0, 0, 2100, 2100)
        x = [((100, 100), (2000, 2000)), ((100, 2000), (2000, 100))]
        idx = M.STRtree([M.LineString(s) for s in x])
        self.assertIn("轿厢符号", M._elevator_symbol(f, f.buffer(-25), x, idx, rule))
        one = [x[0]]
        self.assertIsNone(M._elevator_symbol(f, f.buffer(-25), one, M.STRtree([M.LineString(s) for s in one]), rule))
        long_ = box(0, 0, 5000, 1200)                                       # 长条：不是电梯井
        self.assertIsNone(M._elevator_symbol(long_, long_.buffer(-25), x, idx, rule))

    def _room(self, rid, name, status, area):
        return {"id": rid, "name": name, "name_status": status, "area_m2": area, "outline": [], "fixtures": []}

    def _ctx(self, outside, walls=(), texts=()):
        walls = list(walls)
        return {"outside": outside, "sill_texts": list(texts), "wall_lines": walls,
                "wall_idx": M.STRtree([M.LineString(s) for s in walls]) if walls else None}

    # 第三轮：卧室 0–3000 见方，北侧 3000 处一条窗台线，窗台线以北是外墙窄条，再往北 3700 以外是建筑外部
    OUTSIDE = box(-5000, 3700, 8000, 9000)

    def test_outer_strip_merged_into_room(self):
        bed = box(0, 0, 3000, 3000)
        strip = box(500, 3000, 2500, 3600)                                  # 进深 0.6 m，只隔一条线贴着卧室，外侧为建筑外部
        rooms = [self._room("V01-R001", "卧室", M.CONFIRMED, 9.0), self._room("V01-R002", None, M.UNKNOWN, 1.2)]
        faces = [bed, strip]
        bays, strips = M._attach_strips(0, rooms, faces, {}, [], self._ctx(self.OUTSIDE), self.CFG)
        self.assertEqual(bays, [])
        self.assertEqual([(x["id"], x["room"], x["source"]) for x in strips], [("V01-R002", "V01-R001", "闭合面")])
        self.assertEqual(rooms[0]["area_m2"], 10.2)                         # 面积计入房间
        self.assertEqual(rooms[0]["area_before_strips_m2"], 9.0)
        self.assertIn("按落地计入房间面积", strips[0]["basis"])

    def test_outer_strip_with_sill_note_is_bay(self):
        bed = box(0, 0, 3000, 3000)
        strip = box(500, 3000, 2500, 3600)
        rooms = [self._room("V01-R001", "卧室", M.CONFIRMED, 9.0), self._room("V01-R002", None, M.UNKNOWN, 1.2)]
        bays, strips = M._attach_strips(0, rooms, [bed, strip], {}, [], self._ctx(self.OUTSIDE, texts=[((1500, 3300), "飘窗", "PUB_TEXT")]), self.CFG)
        self.assertEqual(strips, [])
        self.assertEqual([(b["id"], b["room"]) for b in bays], [("V01-R002", "V01-R001")])
        self.assertIn("“飘窗”", bays[0]["basis"])
        self.assertEqual((rooms[0]["area_m2"], rooms[0]["area_with_bay_m2"]), (9.0, 10.2))   # 使用面积不含飘窗

    def test_room_behind_wall_not_strip(self):
        bed = box(0, 0, 3000, 3000)
        strip = box(500, 3200, 2500, 3800)                                  # 隔着 200 mm 的墙
        rooms = [self._room("V01-R001", "卧室", M.CONFIRMED, 9.0), self._room("V01-R002", None, M.UNKNOWN, 1.2)]
        self.assertEqual(M._attach_strips(0, rooms, [bed, strip], {}, [], self._ctx(self.OUTSIDE), self.CFG), ([], []))

    def test_narrow_gap_outside_window_rescued(self):
        """原按夹缝剔除的窄空隙（进深 300，窗台线与窗块之间）：不是成对墙线，并入卧室。"""
        bed = box(0, 0, 3000, 3000)
        gap = box(500, 3050, 2500, 3350)
        rooms = [self._room("V01-R001", "卧室", M.CONFIRMED, 9.0)]
        bays, strips = M._attach_strips(0, rooms, [bed], {}, [gap], self._ctx(box(-5000, 3500, 8000, 9000)), self.CFG)
        self.assertEqual([(x["id"], x["source"]) for x in strips], [("V01-G001", "窄空隙")])
        self.assertGreater(rooms[0]["area_m2"], 9.6)

    def test_wall_cavity_still_dropped(self):
        """两条长边都是墙图层线的空隙（双线墙夹缝），或进深不到 250 mm 的空隙，照旧剔除。"""
        bed = box(0, 0, 3000, 3000)
        gap = box(500, 3050, 2500, 3350)
        walls = [((0, 3025), (3000, 3025)), ((0, 3375), (3000, 3375))]
        rooms = [self._room("V01-R001", "卧室", M.CONFIRMED, 9.0)]
        ctx = self._ctx(box(-5000, 3500, 8000, 9000), walls=walls)
        self.assertEqual(M._attach_strips(0, rooms, [bed], {}, [gap], ctx, self.CFG), ([], []))
        self.assertIn("墙图层线覆盖", ctx["rejected"][0]["reason"])
        thin = box(500, 3050, 2500, 3200)
        ctx = self._ctx(box(-5000, 3350, 8000, 9000))
        self.assertEqual(M._attach_strips(0, rooms, [bed], {}, [thin], ctx, self.CFG), ([], []))
        self.assertIn("进深", ctx["rejected"][0]["reason"])
        self.assertEqual(rooms[0]["area_m2"], 9.0)

    def test_lobby_storage_hub(self):
        rooms = [self._room("S", "电梯井", M.GUESSED, 4.4), self._room("C", "公共走道", M.GUESSED, 9.0),
                 self._room("L", None, M.UNKNOWN, 5.0), self._room("K", None, M.UNKNOWN, 1.5),
                 self._room("H", None, M.UNKNOWN, 30.0), self._room("B1", "卧室", M.CONFIRMED, 10),
                 self._room("B2", "卫生间", M.CONFIRMED, 4), self._room("B3", "厨房", M.CONFIRMED, 6)]
        faces = [box(i * 10000, 0, i * 10000 + 2000, 2000) for i in range(len(rooms))]
        doors = [{"sides": [{"room": a}, {"room": b}]} for a, b in
                 [("S", "L"), ("L", "C"), ("K", "C"), ("H", "B1"), ("H", "B2"), ("H", "B3"), ("H", "C")]]
        door_faces = {2: ["d"] * 2, 3: ["d"], 4: ["d"] * 4}
        M._infer_lobby_storage(rooms, faces, doors, door_faces, {}, self.CFG)
        got = {r["id"]: r["name"] for r in rooms}
        self.assertEqual((got["L"], got["K"], got["H"]), ("电梯前室", "储物间", "客厅"))


@unittest.skipUnless(libredwg.available() and D6.exists() and D1.exists() and E1.exists(), "本机没有 LibreDWG 或开发集图纸")
class TestRound2Drawings(unittest.TestCase):
    """第二轮按项目开发者核对结果改进的回归：D6 电梯、前室、储物间、厨房、飘窗；E1 地下庭院不再推测为卧室；D1 家具标注降级。"""

    @classmethod
    def setUpClass(cls):
        cls.d6, _ = M.build_plan(D6, "D6")
        cls.e1, _ = M.build_plan(E1, "E1")
        cls.d1, _ = M.build_plan(D1, "D1")

    def test_d6(self):
        v = self.d6["views"][0]
        names = [r["name"] for r in v["rooms"]]
        self.assertEqual(names.count("电梯井"), 4)
        self.assertEqual(names.count("电梯前室"), 2)
        self.assertEqual(names.count("储物间"), 4)
        kitchens = [r for r in v["rooms"] if r["name"] == "厨房"]
        self.assertEqual(len(kitchens), 8)
        self.assertTrue(all(r["name_status"] == M.CONFIRMED for r in kitchens))
        # 厨房内的"单门储物"在动态块的隐藏可见性状态中（10/26 起读图时过滤），不再作为附属标注出现
        self.assertFalse([r for r in kitchens if any("单门储物" in x for x in r.get("dropped_names", []) + r.get("names_in_face", []))])
        self.assertEqual(len(v["bay_windows"]), 8)                         # 第三轮：窄条内有“飘窗”标注，仍单列为飘窗
        self.assertTrue(all("“飘窗”" in b["basis"] for b in v["bay_windows"]))
        self.assertEqual(v["merged_strips"], [])
        by_id = {r["id"]: r for r in v["rooms"]}
        self.assertTrue(all(by_id[b["room"]]["name"] == "卧室" for b in v["bay_windows"]))
        self.assertFalse([r for r in v["rooms"] if r["name_status"] == M.UNKNOWN])

    def test_e1_courtyard_not_bedroom(self):
        b1 = next(v for v in self.e1["views"] if "负一层" in v["title"])
        r = next(x for x in b1["rooms"] if x["id"] == "V02-R001")
        self.assertEqual(r["name_status"], M.UNKNOWN)
        self.assertIn("不推测", r["basis"])

    def test_d1_furniture_label_dropped(self):
        r = next(x for v in self.d1["views"] for x in v["rooms"] if x.get("dropped_names"))
        self.assertEqual(r["name"], "洗衣房")
        self.assertIn("洗衣机", r["dropped_names"][0])


D4 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D4"


@unittest.skipUnless(libredwg.available() and D4.exists() and D1.exists() and E1.exists(), "本机没有 LibreDWG 或开发集图纸")
class TestRound3OuterStrips(unittest.TestCase):
    """第三轮：外墙窄条无标高差按落地计入房间面积。"""

    @classmethod
    def setUpClass(cls):
        cls.d4, _ = M.build_plan(D4, "D4")

    def test_d4_strips_merged(self):
        std, south = self.d4["views"][0], self.d4["views"][2]
        got = {(x["id"], x["room"]) for x in std["merged_strips"]}
        for pair in [("V01-R026", "V01-R018"), ("V01-R028", "V01-R019"), ("V01-R029", "V01-R024"), ("V01-G002", "V01-R020")]:
            self.assertIn(pair, got)
        got = {(x["id"], x["room"]) for x in south["merged_strips"]}
        for pair in [("V03-R022", "V03-R017"), ("V03-R023", "V03-R018"), ("V03-R024", "V03-R021"), ("V03-G002", "V03-R019")]:
            self.assertIn(pair, got)
        self.assertEqual(std["bay_windows"] + south["bay_windows"], [])
        by_id = {r["id"]: r for r in std["rooms"]}
        self.assertEqual((by_id["V01-R020"]["area_before_strips_m2"], by_id["V01-R020"]["area_m2"]), (18.36, 19.5))
        self.assertNotIn("V01-R026", by_id)

    def test_other_drawings_unchanged(self):
        for path, code in ((D1, "D1"), (E1, "E1")):
            m, _ = M.build_plan(path, code)
            self.assertEqual(sum(len(v["merged_strips"]) + len(v["bay_windows"]) for v in m["views"]), 0, code)



D5 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D5"
S2 = ROOT / "tests" / "drawing" / "整图问题样本" / "示例图纸 S2"


class TestRound4Openings(unittest.TestCase):
    """第四轮：没有门扇的洞口线不作为房间分隔；窗、推拉门、飘窗窗台线照旧封口。"""
    CFG = M.rules()

    def win(self, x, y, w=1500.0, t=200.0):
        return SimpleNamespace(m=(w, 0.0, 0.0, t, x, y), p=(x, y), name="$WINLIB2D$00000001")

    def test_single_line_is_hole(self):
        seg = ((0.0, 0.0), (900.0, 0.0))
        jambs = [((0.0, 0.0), (0.0, -100.0)), ((900.0, 0.0), (900.0, -100.0))]
        keep, holes = M._plain_openings([seg] + jambs, [], [], self.CFG)
        self.assertEqual(holes, [seg])
        self.assertEqual(keep, jambs)                                       # 短的墙垛线照旧并入墙体

    def test_window_lines_and_sill_kept(self):
        seg = ((0.0, 0.0), (1500.0, 0.0))
        partner = ((0.0, 100.0), (1500.0, 100.0))                           # 墙厚内的平行线：窗 / 推拉门
        self.assertEqual(M._plain_openings([seg, partner], [], [], self.CFG)[1], [])
        far = ((0.0, 700.0), (1500.0, 700.0))                               # 0.7 m 外的平行线：普通线条画的飘窗玻璃线（D2）
        self.assertEqual(M._plain_openings([seg, far], [], [], self.CFG)[1], [])
        w = self.win(750.0, 500.0)                                          # 0.5 m 外有平行窗块：窗台线（D4、D6 的外墙窄条与飘窗）
        self.assertEqual(M._plain_openings([seg], [w], [w], self.CFG)[1], [])
        door = SimpleNamespace(m=(900.0, 0.0, 0.0, 200.0, 450.0, 0.0), p=(450.0, 0.0), name="$DorLib2D$00000001")
        self.assertEqual(M._plain_openings([seg], [door], [], self.CFG)[1], [])   # 线上有门块：按门处理

    def test_between_spaces(self):
        mass = box(-100, -100, 1000, 0)
        outer = box(-5000, -5000, 5000, -2000)
        self.assertTrue(M._between_spaces(((0.0, 0.0), (900.0, 0.0)), box(-200, -20, 1100, 20).difference(box(0, -20, 900, 20)), outer))
        self.assertFalse(M._between_spaces(((0.0, -1990.0), (900.0, -1990.0)), mass, outer))    # 一侧在建筑外部：外墙上的洞口，照旧封口


@unittest.skipUnless(libredwg.available() and D5.exists() and S2.exists(), "本机没有 LibreDWG 或开发集图纸")
class TestRound4Drawings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d5, _ = M.build_plan(D5, "D5")
        cls.s2, _ = M.build_plan(S2, "S2")

    def test_d5_open_spaces_merged(self):
        v = self.d5["views"][0]
        merged = [r for r in v["rooms"] if r.get("merged_spaces")]
        self.assertEqual(sorted(r["name"] for r in merged), ["主卧/衣帽间", "主卧/衣帽间", "客厅/玄关/餐厅", "客厅/玄关/餐厅"])
        living = [r for r in merged if r["name"].startswith("客厅")]
        self.assertTrue(all(any(x.startswith("公卫（位于无门洞口另一侧") for x in r["dropped_names"]) for r in living))
        self.assertEqual(sum(1 for r in v["rooms"] if r.get("name") == "合用前室"), 2)      # 外墙上的洞口照旧封口，前室不丢
        self.assertFalse([r for r in v["rooms"] if r.get("name") == "公卫" and r["area_m2"] < 2])   # 原先被切出的 1.76 m² "公卫"（客厅的一部分）

    def test_d5_cabinet_doors(self):
        v = self.d5["views"][0]
        cab = {d["id"] for d in v["doors"] if d.get("kind") == "柜门 / 检修门（推测）"}
        self.assertIn("door-372e484d", cab)                                 # 厨房角柜体前的折叠门
        self.assertIn("door-a5df59e8", cab)

    def test_s2_cross_view_lines(self):
        v4 = next(v for v in self.s2["views"] if v["title"] == "四层平面图")
        self.assertGreaterEqual(v4["cross_view_lines"], 4)                  # 连接四层平面与屋顶平面的 PUB_WALL 斜线
        self.assertGreaterEqual(sum(1 for x in v4["non_room_faces"] if "长条" in x["reason"]), 3)
        names = [r.get("name") for r in v4["rooms"]]
        self.assertNotIn("卫生间排气道出屋面", names)
