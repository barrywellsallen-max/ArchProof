# -*- coding: utf-8 -*-
"""阶段 3 任务 ⑤b 单元测试：边界调整 / 切分 / 合并（全部用构造的读图明细与墙线，不读 DWG）。

1. 吸附校正：画到墙中线、画出墙外 ≤ 250 mm、往里留缝 ≤ 250 mm 贴到墙内侧；> 250 mm 不吸附并注明；没改过的边不动；
2. 校验：自相交 / 面积为 0 / 不足 1 m²、与相邻房间重叠 > 0.5 m²、丢门返回错误；切分必须选类别；合并要相邻；
3. 跨墙合并（第 43 条 A）：两块轮廓、面积为两块之和、洁具与块合并；贴在一起的合并成一块；
4. 规则层：R8 面积随边界变化并注明"依据你修改的边界"、R9 跨墙合并判需核对、没有边界修改时逐字节相同；
5. 确认校验与接口：validate_confirm 规范化 polygons、needs_rebuild、confirm_to_overrides、422 invalid_boundary、
   analysis_v{n}.json 隔离、layout 返回 outlines / boundary_edit / boundary_edits、/walls。
"""
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from agent import auth, drawing_api
from agent.app import app
from drawing.plan import boundary as B
from drawing.plan import integrate as plan_int
from drawing.rules.common import Premise
from drawing.rules.corrections import (CorrectionError, confirm_to_overrides, has_polygons, needs_rebuild, split_part_oid, validate_confirm)
from drawing.rules.r_batch2 import run_r9, run_r10
from drawing.rules.r_rooms import edit_note, run_r8
from drawing.worker import judge as worker_judge
from tests.unit.test_stage3_confirm import _dwg, _login, _sample_analysis, _wait, _fake_child_for


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


def _wall_lines():
    """两间房 A [0..4000 × 0..4000]、B [4200..8000 × 0..4000]，中间一道 200 厚的双线墙，四周双线外墙（外墙厚 200）。"""
    h = lambda y, x0, x1: [x0, y, x1, y]          # noqa: E731
    v = lambda x, y0, y1: [x, y0, x, y1]          # noqa: E731
    segs = []
    for y in (0, -200, 4000, 4200):                # 上下外墙各两根线
        segs.append(h(y, -200, 8200))
    for x in (-200, 0, 4000, 4200, 8000, 8200):    # 左外墙、隔墙、右外墙各两根线
        segs.append(v(x, -200, 4200))
    return segs


def _two_room_view(extra_door=True):
    def room(rid, oid, name, cat, outline, area, **kw):
        return {"id": rid, "object_id": oid, "name": name, "names": [name], "name_status": "确定", "basis": "", "category": cat,
                "categories": [cat], "confidence": "高", "confidence_basis": "名称确定（面内房间名）", "area_m2": area, "outline": outline,
                "doors": [], "windows": 0, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": None,
                "name_points": [{"name": name, "x": outline[0][0] + 500, "y": 500}], "midline_outline": None, **kw}
    ra = room("V01-R001", "room-a", "卧室", "卧室", _sq(0, 0, 4000, 4000), 16.0)
    rb = room("V01-R002", "room-b", "卫生间", "卫生间", _sq(4200, 0, 3800, 4000), 15.2,
              blocks=[["MATONG01", 400, 700]], labels=["700*390"])
    door = {"id": "door-ab", "x": 4100, "y": 2000, "width_mm": 800, "kind": "单扇平开",
            "sides": [{"room": "V01-R001", "name": "卧室", "category": "卧室", "categories": ["卧室"], "confidence": "高"},
                      {"room": "V01-R002", "name": "卫生间", "category": "卫生间", "categories": ["卫生间"], "confidence": "高"}],
            "side_pts": [[3900, 2000], [4300, 2000]]}
    return {"index": 1, "title": "标准层平面图", "floors": [2], "status": "可处理", "reason": "", "rooms": [ra, rb],
            "doors": [door] if extra_door else [], "units": [], "cores": [], "wall_segs": _wall_lines(), "window_quads": []}


class TestSnap(unittest.TestCase):
    def setUp(self):
        self.walls = B.WallIndex(_wall_lines())
        self.ref = B.polygon_of(_sq(0, 0, 4000, 4000))[0]

    def _snap(self, outline):
        poly, why = B.polygon_of(outline)
        self.assertIsNone(why)
        return B.snap_polygon(poly, self.walls, self.ref)

    def test_edge_in_wall_middle_snaps_to_inner_face(self):
        """上边画到墙中线（y=4100）→ 贴到墙内侧 y=4000，不会吸到外侧线 y=4200。"""
        poly, info = self._snap([[0, 0], [4000, 0], [4000, 4100], [0, 4100]])
        self.assertAlmostEqual(poly.bounds[3], 4000, delta=1)
        self.assertEqual(info["snapped"], 1)

    def test_edge_outside_wall_within_250_snaps(self):
        """画出墙外 150 mm（y=4350）→ 收回墙内侧。"""
        poly, _ = self._snap([[0, 0], [4000, 0], [4000, 4350], [0, 4350]])
        self.assertAlmostEqual(poly.bounds[3], 4000, delta=1)

    def test_gap_inside_within_250_snaps_out(self):
        """往里留缝 200 mm（y=3800）→ 拉回墙内侧 y=4000。"""
        poly, info = self._snap([[0, 0], [4000, 0], [4000, 3800], [0, 3800]])
        self.assertAlmostEqual(poly.bounds[3], 4000, delta=1)
        self.assertGreater(info["moved_mm"], 150)

    def test_over_250_not_snapped_and_noted(self):
        """离墙 400 mm（y=3600）、画出墙外 300 mm 以上（y=4500）都不吸附，info.free 记下"附近没有墙线"。"""
        for y in (3600, 4500):
            poly, info = self._snap([[0, 0], [4000, 0], [4000, y], [0, y]])
            self.assertAlmostEqual(poly.bounds[3], y, delta=1)
            self.assertEqual(info["snapped"], 0)
            self.assertEqual(info["free"], 1)

    def test_unchanged_edges_not_moved(self):
        """没改的边（与原识别边界重合）不动，整个多边形原样返回。"""
        poly, info = self._snap(_sq(0, 0, 4000, 4000))
        self.assertEqual(round(poly.area), 16_000_000)
        self.assertEqual((info["snapped"], info["free"]), (0, 0))

    def test_no_walls_leaves_polygon(self):
        poly, why = B.polygon_of(_sq(0, 0, 3000, 3000))
        out, info = B.snap_polygon(poly, B.WallIndex([]), None)
        self.assertEqual(out.area, poly.area)
        self.assertEqual(info["snapped"], 0)


class TestPolygonChecks(unittest.TestCase):
    def test_bowtie_zero_area_and_too_few_points(self):
        self.assertIn("自相交", B.polygon_of([[0, 0], [1000, 1000], [1000, 0], [0, 1000]])[1])
        self.assertIn("面积为 0", B.polygon_of([[0, 0], [1000, 0], [2000, 0]])[1])
        self.assertIn("少于 3 个", B.polygon_of([[0, 0], [1000, 0]])[1])
        self.assertIn("有效数字", B.polygon_of([[0, 0], [float("nan"), 0], [1, 1]])[1])
        self.assertIsNone(B.polygon_of(_sq(0, 0, 1000, 1000))[1])


class TestApplyEdits(unittest.TestCase):
    def _run(self, pg, view=None):
        v = view or _two_room_view()
        errs, aff = B.apply_edits(v, pg)
        return v, errs, aff

    def test_adjust_snaps_updates_area_and_keeps_object_id(self):
        v, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": [[0, 0], [4000, 0], [4000, 4100], [0, 4100]]}]})
        self.assertEqual(errs, [])
        a = next(r for r in v["rooms"] if r["id"] == "V01-R001")
        self.assertEqual(a["object_id"], "room-a")                       # 调整边界保留原编号（再次提交相对原识别）
        self.assertEqual(a["area_m2"], 16.0)                              # 4000×4000：吸附到墙内侧
        self.assertEqual(a["boundary_edit"]["kind"], "adjust")
        self.assertEqual(a["boundary_edit"]["orig_area_m2"], 16.0)
        self.assertFalse(a["boundary_edit"]["no_wall"])

    def test_adjust_far_from_wall_notes_no_wall_and_area_follows_user(self):
        v, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4000, 3500)}]})
        self.assertEqual(errs, [])
        a = v["rooms"][0]
        self.assertEqual(a["area_m2"], 14.0)
        self.assertTrue(a["boundary_edit"]["no_wall"])

    def test_invalid_polygon_errors(self):
        _, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": [[0, 0], [4000, 4000], [4000, 0], [0, 4000]]}]})
        self.assertEqual([e["code"] for e in errs], ["invalid_polygon"])
        self.assertEqual(errs[0]["object_id"], "room-a")
        _, errs, _ = self._run({"adjust": [{"object_id": "nope", "outline": _sq(0, 0, 100, 100)}]})
        self.assertEqual(errs[0]["code"], "unknown_room")

    def test_too_small_error(self):
        _, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 900, 900)}]})
        self.assertIn("too_small", [e["code"] for e in errs])

    def test_overlap_over_half_m2_rejected(self):
        """A 向右伸过墙进入 B（x=4800）：与 B 重叠 2.4 m² > 0.5 m²。"""
        _, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4800, 4000)}]})
        ov = [e for e in errs if e["code"] == "overlap"]
        self.assertEqual(len(ov), 1)
        self.assertEqual(ov[0]["object_id"], "room-a")
        self.assertEqual(ov[0]["other"], "room-b")
        self.assertIn("point", ov[0])

    def test_small_overlap_allowed(self):
        """伸进 B 一点点（x=4300 贴到墙内侧 4000 后没有重叠）。"""
        v, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4300, 4000)}]})
        self.assertEqual(errs, [])

    def test_lost_door_rejected(self):
        """A 的右边缩到 x=3600（离墙 400 mm，不吸附）：门口取样点 (3900, 2000) 落到房间外 → 丢门。"""
        _, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 3600, 4000)}]})
        lost = [e for e in errs if e["code"] == "lost_door"]
        self.assertEqual(len(lost), 1)
        self.assertEqual(lost[0]["door"], "door-ab")
        self.assertEqual(lost[0]["object_id"], "room-a")

    def test_gap_that_snaps_does_not_lose_door(self):
        """缩到 x=3800（留缝 200 mm）会被贴回墙内侧 4000，门不丢。"""
        v, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 3800, 4000)}]})
        self.assertEqual(errs, [])
        self.assertEqual(v["rooms"][0]["area_m2"], 16.0)

    def test_split_needs_categories_and_creates_two_rooms(self):
        pg = {"split": [{"object_id": "room-a", "split": [_sq(0, 0, 2000, 4000), _sq(2000, 0, 2000, 4000)], "categories": ["卧室", "卫生间"]}]}
        v, errs, aff = self._run(pg)
        self.assertEqual(errs, [])
        ids = [r["id"] for r in v["rooms"]]
        self.assertEqual(ids, ["V01-R001-S1", "V01-R001-S2", "V01-R002"])
        s1, s2 = v["rooms"][0], v["rooms"][1]
        self.assertEqual((s1["area_m2"], s2["area_m2"]), (8.0, 8.0))
        self.assertEqual(s1["boundary_edit"]["category"], "卧室")
        self.assertEqual(s2["name"], "卫生间")
        self.assertEqual(s2["object_id"], split_part_oid("room-a", 2))
        self.assertFalse(s1["boundary_edit"]["no_wall"])                   # 切线在房间中间没有墙线，但切分线不计入"附近没有墙线"（V0.7.4）；外边没动
        self.assertFalse(s2["boundary_edit"]["no_wall"])
        self.assertIsNone(aff["V01-R001"])
        # 门 door-ab 的 A 侧取样点 (3900, 2000) 落在右半（卫生间）里
        d = v["doors"][0]
        self.assertEqual(d["sides"][0]["room"], "V01-R001-S2")
        self.assertEqual(d["sides"][1]["room"], "V01-R002")

    def test_split_cut_line_not_counted_as_free_but_outer_free_edge_is(self):
        """V0.7.4：只切分、外边没动 → 不注明"附近没有墙线"；切分时外边也画到离墙 > 250 mm 处 → 照旧注明。"""
        v, errs, _ = self._run({"split": [{"object_id": "room-a", "split": [_sq(0, 0, 2000, 4000), _sq(2000, 0, 2000, 4000)], "categories": ["卧室", "卫生间"]}]})
        self.assertEqual(errs, [])
        self.assertNotIn("附近没有墙线", edit_note(*v["rooms"][:2]))
        # 外边（上边画到 y=3500，离墙 500 mm，吸不到）也动了：两块各自的这条边是用户画的，照旧计入
        v2, errs2, _ = self._run({"split": [{"object_id": "room-a", "split": [_sq(0, 0, 2000, 3500), _sq(2000, 0, 2000, 3500)], "categories": ["卧室", "卫生间"]}]})
        self.assertTrue(v2["rooms"][0]["boundary_edit"]["no_wall"])
        self.assertIn("附近没有墙线", edit_note(v2["rooms"][0]))

    def test_adjust_and_merge_free_edges_still_noted(self):
        """调整边界与合并时用户画的边照旧计入"附近没有墙线"。"""
        v, _, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4000, 3500)}]})
        self.assertTrue(v["rooms"][0]["boundary_edit"]["no_wall"])

    def test_split_without_category_rejected(self):
        _, errs, _ = self._run({"split": [{"object_id": "room-a", "split": [_sq(0, 0, 2000, 4000), _sq(2000, 0, 2000, 4000)], "categories": ["卧室", ""]}]})
        self.assertEqual(errs[0]["code"], "split_category")

    def test_split_parts_overlapping_rejected(self):
        _, errs, _ = self._run({"split": [{"object_id": "room-a", "split": [_sq(0, 0, 3000, 4000), _sq(1000, 0, 3000, 4000)], "categories": ["卧室", "卫生间"]}]})
        self.assertIn("overlap", [e["code"] for e in errs])

    def test_merge_across_wall_keeps_two_pieces_and_sums_area(self):
        """第 43 条 A：隔墙合并后算一个房间，两块轮廓，面积为两块之和（16.0 + 15.2），隔墙不计。"""
        v, errs, aff = self._run({"merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间"}]})
        self.assertEqual(errs, [])
        self.assertEqual(len(v["rooms"]), 1)
        m = v["rooms"][0]
        self.assertEqual(m["id"], "V01-R001")
        self.assertEqual(m["object_id"], "room-a")
        self.assertEqual(m["area_m2"], 31.2)
        self.assertEqual(len(m["outlines"]), 2)
        self.assertEqual(m["boundary_edit"]["kind"], "merge")
        self.assertTrue(m["boundary_edit"]["across_wall"])
        self.assertEqual(m["name"], "卫生间")
        self.assertEqual(m["blocks"], [["MATONG01", 400, 700]])           # 块合并
        self.assertEqual(m["labels"], ["700*390"])
        self.assertEqual(aff, {"V01-R001": "V01-R001", "V01-R002": "V01-R001"})
        # 门在两块之间：两侧都变成合并后的房间
        self.assertEqual([sd["room"] for sd in v["doors"][0]["sides"]], ["V01-R001", "V01-R001"])

    def test_merge_touching_rooms_becomes_single_polygon(self):
        v = _two_room_view()
        v["rooms"][1]["outline"] = _sq(4000, 0, 4000, 4000)
        v["rooms"][1]["area_m2"] = 16.0
        errs, _ = B.apply_edits(v, {"merge": [{"object_ids": ["room-a", "room-b"], "category": "起居室/客厅"}]})
        self.assertEqual(errs, [])
        m = v["rooms"][0]
        self.assertNotIn("outlines", m)
        self.assertEqual(m["area_m2"], 32.0)

    def test_merge_not_adjacent_and_missing_category(self):
        v = _two_room_view()
        v["rooms"][1]["outline"] = _sq(6000, 0, 2000, 4000)
        errs, _ = B.apply_edits(v, {"merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间"}]})
        self.assertEqual(errs[0]["code"], "not_adjacent")
        _, errs, _ = self._run({"merge": [{"object_ids": ["room-a", "room-b"], "category": ""}]})
        self.assertEqual(errs[0]["code"], "merge_category")

    def test_room_in_two_edits_rejected(self):
        _, errs, _ = self._run({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4000, 4000)}],
                                "merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间"}]})
        self.assertIn("duplicate", [e["code"] for e in errs])


class TestIntegrateOverrides(unittest.TestCase):
    def _plan(self):
        return {"status": "完成", "reason": "", "views": [_two_room_view()]}

    def test_no_polygons_byte_identical(self):
        p = self._plan()
        before = json.dumps(p, ensure_ascii=False, sort_keys=True)
        plan_int.apply_plan_overrides(p, [], {"views": {"1": {"rooms": {}, "doors": {}, "polygons": {}}}})
        self.assertEqual(json.dumps(p, ensure_ascii=False, sort_keys=True), before)

    def test_polygon_override_applies_category_and_regroups(self):
        p = self._plan()
        pg = {"split": [{"object_id": "room-a", "split": [_sq(0, 0, 2000, 4000), _sq(2000, 0, 2000, 4000)], "categories": ["卧室", "卫生间"]}]}
        plan_int.apply_plan_overrides(p, [], {"views": {"1": {"rooms": {}, "doors": {}, "polygons": pg}}})
        self.assertNotIn("boundary_errors", p)
        rooms = {r["id"]: r for r in p["views"][0]["rooms"]}
        self.assertEqual(rooms["V01-R001-S1"]["user_category"], "卧室")
        self.assertEqual(rooms["V01-R001-S2"]["confidence"], "高")
        self.assertEqual(rooms["V01-R001-S2"]["doors"], ["door-ab"])

    def test_invalid_goes_to_boundary_errors(self):
        p = self._plan()
        pg = {"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4800, 4000)}]}
        plan_int.apply_plan_overrides(p, [], {"views": {"1": {"rooms": {}, "doors": {}, "polygons": pg}}})
        self.assertEqual(p["boundary_errors"][0]["code"], "overlap")
        self.assertEqual(p["boundary_errors"][0]["view"], 1)


def _analysis_with(view):
    a = _sample_analysis()
    a["plan"]["views"] = [view]
    a["egress"] = {"status": "未建模", "reason": "", "views": []}
    a["doors"]["doors"] = []
    return a


class TestRules(unittest.TestCase):
    P = Premise(stair_type="公共", building_type="住宅", building_height_m=30.0)

    def _edited(self, pg):
        p = {"status": "完成", "reason": "", "views": [_two_room_view(extra_door=False)]}
        plan_int.apply_plan_overrides(p, [], {"views": {"1": {"rooms": {}, "doors": {}, "polygons": pg}}})
        self.assertNotIn("boundary_errors", p)
        a = _sample_analysis()
        a["plan"] = p
        a["egress"] = {"status": "未建模", "reason": "", "views": []}
        a["doors"]["doors"] = []
        return a

    def test_r8_area_changes_and_notes_edit(self):
        """A 改成 4000×1800（卧室 7.2 m² ≥ 5 → 不变）；改成 4000×1000 = 4.0 m² < 5 m² → 问题，注明原识别 → 你修改后。"""
        a = self._edited({"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4000, 1000)}]})
        a["plan"]["views"][0]["rooms"][0]["category"] = "卧室"
        item = next(i for i in run_r8(a, self.P)["items"] if i.get("room_id") == "V01-R001")
        self.assertEqual(item["status"], "问题")
        self.assertIn("原识别 16.00 m² → 你修改后 4.00 m²", item["finding"])
        self.assertIn("（依据你修改的边界）", item["finding"])
        self.assertIn("按你画的边界计算，附近没有墙线", item["finding"])
        self.assertTrue(item["user_provided"])

    def test_r8_unedited_identical(self):
        a = _sample_analysis()
        txt0 = json.dumps(run_r8(a, self.P), ensure_ascii=False, sort_keys=True)
        a2 = copy.deepcopy(a)
        for v in a2["plan"]["views"]:
            for r in v["rooms"]:
                self.assertNotIn("boundary_edit", r)
        self.assertEqual(json.dumps(run_r8(a2, self.P), ensure_ascii=False, sort_keys=True), txt0)

    def test_r8_merged_toilet_uses_summed_area_and_merged_fixtures(self):
        """跨墙合并成卫生间：面积 = 两块之和，洁具（便器块）合并，R8 按合并后的类别与面积判。"""
        a = self._edited({"merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间"}]})
        item = next(i for i in run_r8(a, self.P)["items"] if i.get("room_id") == "V01-R001")
        self.assertEqual(item["area_m2"], 31.2)
        self.assertEqual(item["category"], "卫生间")
        self.assertIn("依据你修改的边界", item["finding"])
        self.assertIn("两块之间的隔墙不计", item["finding"])

    def test_r9_cross_wall_merged_bedroom_is_unknown(self):
        a = self._edited({"merge": [{"object_ids": ["room-a", "room-b"], "category": "卧室"}]})
        items = [i for i in run_r9(a, self.P)["items"] if i.get("room_id") == "V01-R001"]
        self.assertEqual(items[0]["status"], "需核对")
        self.assertIn("短边净宽没有唯一量法", items[0]["finding"])


class TestValidateConfirm(unittest.TestCase):
    def setUp(self):
        self.a = _sample_analysis()

    def test_no_polygons_output_unchanged(self):
        out = validate_confirm({"rooms": [{"object_id": "room-0-bed-guess", "category": "卧室"}], "doors": []}, self.a)
        self.assertNotIn("polygons", out)
        self.assertFalse(has_polygons(out))

    def test_polygons_normalized_and_triggers_rebuild(self):
        pg = {"adjust": [{"object_id": "room-0-liv", "outline": _sq(4500, 0, 4500, 3900)}],
              "split": [{"object_id": "room-0-kit", "split": [_sq(2000, 1500, 1250, 2000), _sq(3250, 1500, 1250, 2000)], "categories": ["厨房", "餐厅"]}]}
        out = validate_confirm({"rooms": [], "doors": [], "polygons": pg}, self.a)
        self.assertEqual([x["object_id"] for x in out["polygons"]["adjust"]], ["room-0-liv"])
        self.assertEqual(out["polygons"]["split"][0]["categories"], ["厨房", "餐厅"])
        self.assertTrue(needs_rebuild(self.a, out))
        ov = confirm_to_overrides(self.a, out)
        self.assertEqual(ov["views"]["0"]["polygons"]["adjust"][0]["object_id"], "room-0-liv")

    def test_structural_errors_are_boundary_errors(self):
        with self.assertRaises(B.BoundaryError) as cm:
            validate_confirm({"polygons": {"adjust": [{"object_id": "room-0-liv", "outline": [[0, 0], [10, 10], [10, 0], [0, 10]]}]}}, self.a)
        self.assertEqual(cm.exception.errors[0]["code"], "invalid_polygon")
        with self.assertRaises(B.BoundaryError) as cm:
            validate_confirm({"polygons": {"split": [{"object_id": "room-0-kit", "split": [_sq(2000, 1500, 1250, 2000), _sq(3250, 1500, 1250, 2000)], "categories": ["厨房"]}]}}, self.a)
        self.assertEqual(cm.exception.errors[0]["code"], "split_category")
        with self.assertRaises(B.BoundaryError) as cm:
            validate_confirm({"polygons": {"merge": [{"object_ids": ["room-0-kit", "room-0-stair"], "category": "厨房"}]}}, self.a)
        self.assertEqual(cm.exception.errors[0]["code"], "not_adjacent")
        with self.assertRaises(CorrectionError):
            validate_confirm({"polygons": {"foo": []}}, self.a)

    def test_split_part_can_be_confirmed_and_used_in_door_sides(self):
        pg = {"split": [{"object_id": "room-0-liv", "split": [_sq(4500, 0, 2250, 4000), _sq(6750, 0, 2250, 4000)], "categories": ["起居室/客厅", "餐厅"]}]}
        p2 = split_part_oid("room-0-liv", 2)
        out = validate_confirm({"rooms": [{"object_id": p2, "category": "餐厅"}],
                                "doors": [{"object_id": "door-entry", "sides": [p2, "room-0-corr"]}], "polygons": pg}, self.a)
        self.assertIn(p2, out["rooms"])
        self.assertEqual(out["doors"]["door-entry"]["sides"], [p2, "room-0-corr"])
        # 被切分的原房间不能再单独确认
        with self.assertRaises(CorrectionError):
            validate_confirm({"rooms": [{"object_id": "room-0-liv", "category": "餐厅"}], "polygons": pg}, self.a)
        ov = confirm_to_overrides(self.a, out)
        self.assertIn(p2, ov["views"]["0"]["rooms"])

    def test_merge_second_room_aliases_to_first_in_door_sides(self):
        pg = {"merge": [{"object_ids": ["room-0-bath", "room-0-kit"], "category": "厨房"}]}
        out = validate_confirm({"doors": [{"object_id": "door-1", "sides": ["room-0-bed-guess", "room-0-kit"]}], "polygons": pg}, self.a)
        ov = confirm_to_overrides(self.a, out)
        self.assertEqual(ov["views"]["0"]["doors"]["door-1"]["sides"], ["V01-R001", "V01-R002"])


class TestPreflightAndAPI(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)
        self.up = drawing_api.upload_dir()

    def _upload(self, factory, tag=b"bd"):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", files={"file": (f"s{tag.decode()}.dwg", _dwg(tag))}, data={"stair_type": "公共"})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    @staticmethod
    def _analysis():
        a = _two_room_analysis()
        return a

    def test_preflight_rejects_without_rebuild_and_does_not_spend_quota(self):
        d = self._upload(lambda _: _two_room_analysis())
        tid = d["task_id"]
        with mock.patch("agent.drawing_api.run_rebuild_in_child") as m_rb:
            r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [], "doors": [], "polygons": {"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 3600, 4000)}]}})
        self.assertEqual(r.status_code, 422, r.text)
        body = r.json()
        self.assertEqual(body["code"], "invalid_boundary")
        self.assertEqual(body["errors"][0]["code"], "lost_door")
        self.assertEqual(body["errors"][0]["object_id"], "room-a")
        m_rb.assert_not_called()
        self.assertEqual(drawing_api._task(tid)["recheck_count"] or 0, 0)

    def test_child_boundary_errors_become_422(self):
        d = self._upload(lambda _: _two_room_analysis(), tag=b"bc")
        tid = d["task_id"]
        err = [{"object_id": "room-a", "code": "overlap", "message": "与卫生间重叠"}]
        with mock.patch("agent.drawing_api.run_rebuild_in_child", return_value={"ok": False, "invalid_boundary": err}):
            r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
                "rooms": [], "doors": [], "polygons": {"adjust": [{"object_id": "room-a", "outline": _sq(0, 0, 4000, 3800)}]}})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["errors"], err)

    def test_confirm_rebuilds_and_layout_shows_edits(self):
        d = self._upload(lambda _: _two_room_analysis(), tag=b"bl")
        tid = d["task_id"]
        calls = []

        def _fake_rebuild(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            calls.append(overrides)
            a = _two_room_analysis()
            v = a["plan"]["views"][0]
            errs, _ = B.apply_edits(v, overrides["views"]["0"]["polygons"])
            assert not errs, errs
            for r in v["rooms"]:
                be = r.get("boundary_edit") or {}
                if be.get("category"):
                    r["user_category"], r["category"], r["categories"], r["confidence"] = be["category"], be["category"], [be["category"]], "高"
            Path(analysis_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
            res, _ = worker_judge(json.dumps(a, ensure_ascii=False), premise, merged)
            return {"ok": True, "result": res}

        pg = {"merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间"}]}
        with mock.patch("agent.drawing_api.run_rebuild_in_child", side_effect=_fake_rebuild):
            r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": [], "polygons": pg})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.up / tid / "analysis_v1.json").exists())
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        self.assertEqual(lay["boundary_edits"]["merge"][0]["object_ids"], ["room-a", "room-b"])
        m = next(x for x in lay["rooms"] if x["object_id"] == "room-a")
        self.assertEqual(len(m["outlines"]), 2)
        self.assertEqual(m["boundary_edit"]["kind"], "merge")
        self.assertEqual(m["boundary_edit"]["orig_area_m2"], 31.2)
        self.assertEqual(m["state"], "你已确认")
        self.assertEqual(m["category"], "卫生间")
        # 原识别（version 0）不受影响
        l0 = self.c.get(f"/api/drawing/check/{tid}/layout?version=0").json()
        self.assertEqual(len(l0["rooms"]), 2)
        self.assertNotIn("boundary_edits", l0)
        self.assertEqual(sorted(o["object_id"] for o in lay["origin_rooms"]), ["room-a", "room-b"])        # 被合并掉的原房间，前端还原边界用

    def test_walls_endpoint(self):
        d = self._upload(lambda _: _two_room_analysis(), tag=b"bw")
        tid = d["task_id"]
        r = self.c.get(f"/api/drawing/check/{tid}/walls?view_id=view-0")
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual(j["snap_mm"], 250)
        self.assertEqual(len(j["walls"]), len(_wall_lines()))
        self.assertEqual(j["doors"], [[4100, 2000]])
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/walls?view_id=bad").status_code, 404)


def _two_room_analysis():
    a = _sample_analysis()
    v = _two_room_view()
    v["index"] = 0
    a["plan"] = {"status": "完成", "reason": "", "seconds": 0.1, "views": [v]}
    a["egress"] = {"status": "未建模", "reason": "", "views": []}
    a["doors"]["doors"] = []
    box = [-500, -500, 9000, 5000]
    a["extent"] = box
    a["layout"]["sheets"][0]["box"] = box
    a["layout"]["sheets"][0]["views"][0]["box"] = box
    return a


if __name__ == "__main__":
    unittest.main()


class TestConfirmEvalHook(unittest.TestCase):
    """eval/drawing_confirm_eval.py --include-evacuation：涉及疏散的确认走重建入口；与确定的房间名冲突的标注不提交；不加时不重建。"""

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_confirm_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_rebuild_only_with_include_evacuation(self):
        from eval import drawing_confirm_eval as E
        a = _sample_analysis()
        payload = {"rooms": [{"object_id": "room-0-corr", "confirm": True, "category": "楼梯间"}], "doors": []}
        calls = []

        def fake_analyze(path, **kw):
            calls.append(kw.get("overrides"))
            return copy.deepcopy(a)
        with mock.patch("drawing.pipeline.analyze", side_effect=fake_analyze):
            rb = []
            E.validate_and_apply_confirm(a, payload, {}, include_evacuation=True, dwg_path="x.dwg", rebuilds=rb)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["views"]["0"]["rooms"]["V01-R006"]["category"], "楼梯间")
            self.assertEqual(len(rb), 1)
            E.validate_and_apply_confirm(a, payload, {}, include_evacuation=False, dwg_path="x.dwg")
            self.assertEqual(len(calls), 1)                      # 不加 include_evacuation：不重建

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_confirm_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_label_conflicting_with_definite_name_is_skipped(self):
        from eval import drawing_confirm_eval as E
        self.assertTrue(E._conflicts_with_definite_name({"name_status": "确定", "category": "储物间"}, "楼梯间"))
        self.assertFalse(E._conflicts_with_definite_name({"name_status": "确定", "category": "起居室/客厅"}, "起居室"))
        self.assertFalse(E._conflicts_with_definite_name({"name_status": "推测", "category": "储物间"}, "楼梯间"))
