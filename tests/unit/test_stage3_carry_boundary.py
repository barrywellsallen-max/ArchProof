# -*- coding: utf-8 -*-
"""单元测试：第 N 版沿用第 N−1 版的边界修改（规则文档 V0.7.4）。

全部用构造的读图明细与墙线（两间房 A / B，中间一道双线墙，一扇门），不读 DWG：
1. 第 N−1 版没有边界修改时，_compute_carried 的输出与原来逐字节相同（不出现 polygons / polygons_dropped）；
2. 调整 / 切分 / 合并各自沿用：轮廓按两版偏移量平移、换成第 N 版编号、类别与名称确认连带沿用、两侧涉及切分出房间的门换号沿用；
3. 对不上 / 面积超出误差带 / 类别变了 / 套到第 N 版上校验不通过（丢门）→ 不沿用，进 polygons_dropped，别处照常沿用；
4. 接口：任务详情 confirm.carried 计数、/layout 预填（boundary_edits 带 carried_from、房间已套用、polygons_dropped）、
   原样提交 → 标沿用、结论注明"（沿用第 N 版）"；用户改动过 / 取消沿用 → 按"你修改的"、version 0 不受影响；规则文本。
"""
import copy
import json
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from agent import drawing_api
from agent.app import app
from drawing.plan import boundary as B
from drawing.rules.r_rooms import edit_note
from drawing.worker import judge as worker_judge
from tests.unit.test_stage3_boundary import _login, _sq, _two_room_analysis
from tests.unit.test_stage3_confirm import _dwg, _fake_child_for, _wait


def _shift_analysis(a, dx, dy):
    """整份读图明细按 (dx, dy) 平移（轮廓、名称点、墙线、门位置与取样点）。"""
    a = copy.deepcopy(a)
    sh = lambda pts: [[p[0] + dx, p[1] + dy] for p in pts]       # noqa: E731
    for v in a["plan"]["views"]:
        for r in v["rooms"]:
            r["outline"] = sh(r["outline"])
            for q in r.get("name_points") or []:
                q["x"] += dx
                q["y"] += dy
        v["wall_segs"] = [[s[0] + dx, s[1] + dy, s[2] + dx, s[3] + dy] for s in v["wall_segs"]]
        for d in v["doors"]:
            d["x"] += dx
            d["y"] += dy
            d["side_pts"] = sh(d["side_pts"])
    return a


def _rebuild_for(analysis_factory):
    """替身重建：把确认里的边界修改套到读图明细上（与真实重建同一个 apply_edits），生成 analysis_v{n}.json 与结果。"""
    def _fake(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
        a = analysis_factory()
        v = a["plan"]["views"][0]
        pg = ((overrides.get("views") or {}).get("0") or {}).get("polygons")
        if pg:
            errs, _ = B.apply_edits(v, pg, None)
            assert not errs, errs
        for r in v["rooms"]:
            be = r.get("boundary_edit") or {}
            if be.get("category"):
                r["user_category"], r["category"], r["categories"], r["confidence"] = be["category"], be["category"], [be["category"]], "高"
        Path(analysis_out_path).write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
        res, _ = worker_judge(json.dumps(a, ensure_ascii=False), premise, merged)
        return {"ok": True, "result": res}
    return _fake


class CarryBase(unittest.TestCase):
    def setUp(self):
        from agent import auth
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)
        self.n = 0

    def _upload(self, factory, tag=b"cb"):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", files={"file": ("s.dwg", _dwg(tag))}, data={"stair_type": "公共"})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def _confirm(self, tid, body, analysis_factory=_two_room_analysis):
        with mock.patch("agent.drawing_api.run_rebuild_in_child", side_effect=_rebuild_for(analysis_factory)):
            r = self.c.post(f"/api/drawing/check/{tid}/confirm", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _parent(self, body, tag=b"p1"):
        """第 1 版：上传两间房的图并按 body 确认；返回 task_id。"""
        tid = self._upload(lambda _: _two_room_analysis(), tag=tag)["task_id"]
        self._confirm(tid, body)
        return tid

    def _carry(self, tid, cur, offset=None):
        return drawing_api._compute_carried(tid, cur, offset)

    def _revise(self, tid, factory, tag=b"r2"):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post(f"/api/drawing/check/{tid}/revise", files={"file": ("v2.dwg", _dwg(tag))})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])


ADJ_A = {"object_id": "room-a", "outline": _sq(0, 0, 4000, 3000)}                       # A 的上边收到 y=3000（附近没有墙线）
SPLIT_A = {"object_id": "room-a", "split": [_sq(0, 0, 2000, 4000), _sq(2000, 0, 2000, 4000)], "categories": ["卧室", "卫生间"]}
MERGE_AB = {"object_ids": ["room-a", "room-b"], "category": "卫生间"}


class TestNoBoundaryByteIdentical(CarryBase):
    def test_parent_without_polygons_output_unchanged(self):
        """第 N−1 版确认里没有边界修改：返回值只有 4 个老键，不出现 polygons / polygons_dropped，内容与原来一致。"""
        tid = self._parent({"rooms": [{"object_id": "room-a", "confirm": True, "category": "卧室"}],
                            "doors": [{"object_id": "door-ab", "sides": ["room-a", "room-b"], "opens_to": "room-a"}]})
        out = self._carry(tid, _two_room_analysis())
        self.assertEqual(json.dumps(out, sort_keys=True, ensure_ascii=False), json.dumps({
            "from_revision": 1, "from_task_id": tid,
            "rooms": {"room-a": {"confirm": True, "category": "卧室", "carried": True, "carried_from": 1}},
            "doors": {"door-ab": {"sides": ["room-a", "room-b"], "carried": True, "carried_from": 1, "opens_to": "room-a"}},
        }, sort_keys=True, ensure_ascii=False))
        self.assertNotIn("polygons", out)
        self.assertNotIn("polygons_dropped", out)

    def test_parent_with_empty_confirm_returns_none(self):
        tid = self._parent({"rooms": [], "doors": []})
        self.assertIsNone(self._carry(tid, _two_room_analysis()))

    def test_confirm_payload_without_polygons_has_no_new_keys(self):
        tid = self._parent({"rooms": [{"object_id": "room-a", "confirm": True, "category": "卧室"}], "doors": []})
        d2 = self._revise(tid, lambda _: _two_room_analysis())
        self.assertEqual(d2["confirm"]["carried"], {"from_revision": 1, "rooms": 1, "doors": 0})


class TestCarryEach(CarryBase):
    def test_adjust_carried_with_offset_and_category(self):
        """调整边界：轮廓按偏移量平移、换号（同编号）；调整过的房间的类别确认随之沿用（不查面积误差带）。"""
        tid = self._parent({"rooms": [{"object_id": "room-a", "confirm": True, "category": "卧室"}], "doors": [], "polygons": {"adjust": [ADJ_A]}})
        cur = _shift_analysis(_two_room_analysis(), 100, 50)
        out = self._carry(tid, cur, {"dx_mm": 100, "dy_mm": 50})
        self.assertEqual(out["polygons"]["adjust"], [{"object_id": "room-a", "outline": [[100, 50], [4100, 50], [4100, 3050], [100, 3050]],
                                                      "carried": True, "carried_from": 1}])
        self.assertEqual(out["rooms"]["room-a"], {"confirm": True, "category": "卧室", "carried": True, "carried_from": 1})
        self.assertNotIn("polygons_dropped", out)

    def test_split_carried_with_categories_names_and_door_sides(self):
        """切分：切出的新房间（原编号-s序号）的类别随修改沿用、名称确认换号沿用；门两侧涉及切出的房间时按"套用修改之后"的房间判断并换号。"""
        s2 = B.split_part_oid("room-a", 2)
        tid = self._parent({"rooms": [{"object_id": B.split_part_oid("room-a", 1), "confirm": True, "category": "卧室", "name": "主卧"}],
                            "doors": [{"object_id": "door-ab", "sides": [s2, "room-b"], "opens_to": s2}],
                            "polygons": {"split": [SPLIT_A]}})
        out = self._carry(tid, _two_room_analysis())
        self.assertEqual(out["polygons"]["split"][0]["categories"], ["卧室", "卫生间"])
        self.assertTrue(out["polygons"]["split"][0]["carried"])
        self.assertEqual(out["rooms"][B.split_part_oid("room-a", 1)]["name"], "主卧")
        self.assertEqual(out["doors"]["door-ab"]["sides"], [s2, "room-b"])
        self.assertEqual(out["doors"]["door-ab"]["opens_to"], s2)
        self.assertNotIn("room-a", out["rooms"])

    def test_merge_carried(self):
        tid = self._parent({"rooms": [], "doors": [], "polygons": {"merge": [MERGE_AB]}})
        out = self._carry(tid, _two_room_analysis())
        self.assertEqual(out["polygons"]["merge"], [{"object_ids": ["room-a", "room-b"], "category": "卫生间", "carried": True, "carried_from": 1}])

    def test_merge_with_adjusted_outlines_shifted(self):
        pg = {"merge": [{"object_ids": ["room-a", "room-b"], "category": "卫生间", "outlines": [_sq(0, 0, 4000, 3500), _sq(4200, 0, 3800, 4000)]}]}
        tid = self._parent({"rooms": [], "doors": [], "polygons": pg})
        out = self._carry(tid, _shift_analysis(_two_room_analysis(), 200, 0), {"dx_mm": 200, "dy_mm": 0})
        self.assertEqual(out["polygons"]["merge"][0]["outlines"][0], [[200, 0], [4200, 0], [4200, 3500], [200, 3500]])
        self.assertEqual(out["polygons"]["merge"][0]["object_ids"], ["room-a", "room-b"])

    def test_door_not_carried_when_door_missing_in_new_version(self):
        """修改沿用了，但第 N 版里这扇门对应不上（被删了）→ 门的确认不沿用，修改与别处照常沿用。"""
        tid = self._parent({"rooms": [], "doors": [{"object_id": "door-ab", "sides": [B.split_part_oid("room-a", 2), "room-b"]}],
                            "polygons": {"split": [SPLIT_A]}})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["doors"] = []
        out = self._carry(tid, cur)
        self.assertIn("polygons", out)
        self.assertEqual(out["doors"], {})


class TestCarryDropped(CarryBase):
    def test_area_out_of_band_dropped_with_reason(self):
        tid = self._parent({"rooms": [], "doors": [], "polygons": {"adjust": [ADJ_A]}})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["rooms"][0]["area_m2"] = 16.5       # 原识别 16.0 → 16.5，超出 ±max(0.10, 2%)
        out = self._carry(tid, cur)
        self.assertNotIn("polygons", out)
        self.assertEqual(len(out["polygons_dropped"]), 1)
        d = out["polygons_dropped"][0]
        self.assertEqual((d["kind"], d["object_ids"]), ("adjust", ["room-a"]))
        self.assertIn("误差带", d["reason"])

    def test_area_within_band_carried(self):
        tid = self._parent({"rooms": [], "doors": [], "polygons": {"adjust": [ADJ_A]}})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["rooms"][0]["area_m2"] = 16.2       # 差 0.2 ≤ 2% × 16 = 0.32
        out = self._carry(tid, cur)
        self.assertEqual(len(out["polygons"]["adjust"]), 1)

    def test_room_missing_or_category_changed_dropped(self):
        tid = self._parent({"rooms": [], "doors": [], "polygons": {"adjust": [ADJ_A]}})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["rooms"][0]["outline"] = _sq(20000, 20000, 4000, 4000)     # 位置对不上
        out = self._carry(tid, cur)
        self.assertIn("没有位置对得上", out["polygons_dropped"][0]["reason"])
        cur2 = _two_room_analysis()
        cur2["plan"]["views"][0]["rooms"][0]["category"] = "厨房"
        out2 = self._carry(tid, cur2)
        self.assertIn("识别成了厨房", out2["polygons_dropped"][0]["reason"])

    def test_validation_failure_on_new_version_dropped_others_kept(self):
        """套到第 N 版上丢门 → 这处不沿用并写明原因；另一处照常沿用（逐处剔除）。"""
        pg = {"adjust": [ADJ_A, {"object_id": "room-b", "outline": _sq(4200, 0, 3800, 3800)}]}
        tid = self._parent({"rooms": [], "doors": [], "polygons": pg})
        cur = _two_room_analysis()
        d = cur["plan"]["views"][0]["doors"][0]
        d["y"], d["side_pts"] = 3600, [[3900, 3600], [4300, 3600]]       # 门挪到 y=3600：A 收到 y=3000 后门口落在 A 之外；B 的上边 3800 仍把它圈住
        out = self._carry(tid, cur)
        self.assertEqual([x["object_id"] for x in out["polygons"]["adjust"]], ["room-b"])
        self.assertEqual([x["object_ids"] for x in out["polygons_dropped"]], [["room-a"]])
        self.assertIn("校验没通过", out["polygons_dropped"][0]["reason"])
        self.assertIn("门", out["polygons_dropped"][0]["reason"])

    def test_one_dropped_one_kept(self):
        pg = {"adjust": [ADJ_A, {"object_id": "room-b", "outline": _sq(4200, 0, 3800, 3500)}]}
        tid = self._parent({"rooms": [], "doors": [], "polygons": pg})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["rooms"][1]["area_m2"] = 18.0          # B 的原识别面积变了 → B 这处不沿用
        out = self._carry(tid, cur)
        self.assertEqual([x["object_id"] for x in out["polygons"]["adjust"]], ["room-a"])
        self.assertEqual([x["object_ids"] for x in out["polygons_dropped"]], [["room-b"]])

    def test_unexpected_error_never_breaks_carry(self):
        """沿用边界修改时出任何意外：这几处不沿用并写明，房间 / 门的沿用照常，上传完成不受影响。"""
        tid = self._parent({"rooms": [{"object_id": "room-b", "confirm": True, "category": "卫生间"}], "doors": [], "polygons": {"adjust": [ADJ_A]}})
        with mock.patch.object(drawing_api, "_carry_boundary_edits", side_effect=RuntimeError("boom")):
            out = self._carry(tid, _two_room_analysis())
        self.assertNotIn("polygons", out)
        self.assertEqual(out["polygons_dropped"][0]["object_ids"], ["room-a"])
        self.assertIn("room-b", out["rooms"])

    def test_merge_all_or_nothing(self):
        """合并涉及的任何一个房间对不上，整处合并不沿用。"""
        tid = self._parent({"rooms": [], "doors": [], "polygons": {"merge": [MERGE_AB]}})
        cur = _two_room_analysis()
        cur["plan"]["views"][0]["rooms"][1]["area_m2"] = 20.0
        out = self._carry(tid, cur)
        self.assertNotIn("polygons", out)
        self.assertEqual(out["polygons_dropped"][0]["kind"], "merge")


class TestApiFlow(CarryBase):
    def _v1_body(self):
        s2 = B.split_part_oid("room-a", 2)
        return {"rooms": [], "doors": [{"object_id": "door-ab", "sides": [s2, "room-b"]}], "polygons": {"split": [SPLIT_A]}}

    def test_pending_layout_prefilled_and_submit_marks_carried(self):
        tid1 = self._parent(self._v1_body())
        d2 = self._revise(tid1, lambda _: _two_room_analysis())
        tid2 = d2["task_id"]
        self.assertEqual(d2["confirm"]["status"], "pending")
        self.assertEqual(d2["confirm"]["carried"], {"from_revision": 1, "rooms": 0, "doors": 1, "polygons": 1})
        lay = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        self.assertEqual(lay["boundary_edits"]["split"][0]["carried_from"], 1)
        ids = sorted(r["object_id"] for r in lay["rooms"])
        self.assertEqual(ids, sorted(["room-b", B.split_part_oid("room-a", 1), B.split_part_oid("room-a", 2)]))
        s1 = next(r for r in lay["rooms"] if r["object_id"] == B.split_part_oid("room-a", 1))
        self.assertEqual((s1["boundary_edit"]["kind"], s1["boundary_edit"]["carried_from"]), ("split", 1))
        self.assertEqual(sorted(o["object_id"] for o in lay["origin_rooms"]), ["room-a"])
        self.assertNotIn("polygons_dropped", lay)
        # version 0 不受影响：原识别仍是两个房间、没有边界修改
        l0 = self.c.get(f"/api/drawing/check/{tid2}/layout?version=0").json()
        self.assertEqual(sorted(r["object_id"] for r in l0["rooms"]), ["room-a", "room-b"])
        self.assertNotIn("boundary_edits", l0)
        d_door = next(x for x in lay["doors"] if x["object_id"] == "door-ab")
        self.assertTrue(d_door["carried"])
        self.assertEqual([s["room"] for s in d_door["sides"]], [B.split_part_oid("room-a", 2), "room-b"])

        # 原样提交（前端不带 carried 标记，由后端按内容认）→ confirm_json 里标沿用
        body = {"rooms": [], "doors": [{"object_id": "door-ab", "sides": [B.split_part_oid("room-a", 2), "room-b"]}],
                "polygons": {"split": [{k: v for k, v in lay["boundary_edits"]["split"][0].items() if k not in ("carried", "carried_from")}]}}
        out = self._confirm(tid2, body)
        cj = json.loads(drawing_api._task(tid2)["confirm_json"])
        self.assertEqual((cj["polygons"]["split"][0]["carried"], cj["polygons"]["split"][0]["carried_from"]), (True, 1))
        self.assertTrue(cj["doors"]["door-ab"]["carried"])
        r8 = {i["object_id"]: i for i in next(r for r in out["result"]["rules"] if r["id"] == "R8")["items"]}
        self.assertIn("（依据你修改的边界）（沿用第 1 版）", r8[B.split_part_oid("room-a", 1)]["finding"])

    def test_user_changed_or_cancelled_is_not_carried(self):
        tid1 = self._parent(self._v1_body())
        tid2 = self._revise(tid1, lambda _: _two_room_analysis())["task_id"]
        lay = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        sp = {k: v for k, v in lay["boundary_edits"]["split"][0].items() if k not in ("carried", "carried_from")}
        sp["categories"] = ["卧室", "厨房"]                                       # 用户改了其中一块的类别 → 按"你修改的"
        self._confirm(tid2, {"rooms": [], "doors": [], "polygons": {"split": [sp]}})
        cj = json.loads(drawing_api._task(tid2)["confirm_json"])
        self.assertNotIn("carried", cj["polygons"]["split"][0])

        tid1b = self._parent(self._v1_body(), tag=b"p9")
        tid3 = self._revise(tid1b, lambda _: _two_room_analysis(), tag=b"r3")["task_id"]
        self._confirm(tid3, {"rooms": [], "doors": []})                             # 取消沿用：不带 polygons 提交
        cj3 = json.loads(drawing_api._task(tid3)["confirm_json"])
        self.assertNotIn("polygons", cj3)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid3}/layout?version=0").json()["confirm_status"], "confirmed")

    def test_dropped_shown_in_layout_and_detail(self):
        tid1 = self._parent({"rooms": [], "doors": [], "polygons": {"adjust": [ADJ_A]}})

        def cur(_):
            a = _two_room_analysis()
            a["plan"]["views"][0]["rooms"][0]["area_m2"] = 18.0
            return a
        d2 = self._revise(tid1, cur)
        self.assertEqual(d2["confirm"]["carried"], {"from_revision": 1, "rooms": 0, "doors": 0, "polygons_dropped": 1})
        lay = self.c.get(f"/api/drawing/check/{d2['task_id']}/layout").json()
        self.assertNotIn("boundary_edits", lay)
        self.assertEqual(lay["polygons_dropped"][0]["object_ids"], ["room-a"])
        self.assertIn("误差带", lay["polygons_dropped"][0]["reason"])

    def test_skip_not_affected(self):
        """跳过确认：不用沿用项，version 0 与结果不变。"""
        tid1 = self._parent(self._v1_body())
        tid2 = self._revise(tid1, lambda _: _two_room_analysis())["task_id"]
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid2}/confirm/skip").status_code, 200)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid2}/layout?version=0").json()["confirm_status"], "skipped")
        self.assertIsNone(drawing_api._task(tid2)["confirm_json"])

    def test_chain_to_third_version(self):
        """第 2 版提交确认（沿用标记保留）后，第 3 版继续沿用，from_revision 为 2。"""
        tid1 = self._parent(self._v1_body())
        tid2 = self._revise(tid1, lambda _: _two_room_analysis())["task_id"]
        lay2 = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        sp = {k: v for k, v in lay2["boundary_edits"]["split"][0].items() if k not in ("carried", "carried_from")}
        self._confirm(tid2, {"rooms": [], "doors": [], "polygons": {"split": [sp]}})
        d3 = self._revise(tid2, lambda _: _two_room_analysis(), tag=b"r3")
        self.assertEqual(d3["confirm"]["carried"]["polygons"], 1)
        self.assertEqual(d3["confirm"]["carried"]["from_revision"], 2)


class TestEditNote(unittest.TestCase):
    def _room(self, cf):
        be = {"kind": "adjust", "orig_area_m2": 16.0, "area_m2": 12.0, "no_wall": False}
        if cf is not None:
            be["carried_from"] = cf
        return {"boundary_edit": be}

    def test_carried_suffix_only_when_all_carried(self):
        self.assertTrue(edit_note(self._room(None)).endswith("（依据你修改的边界）"))
        self.assertTrue(edit_note(self._room(1)).endswith("（依据你修改的边界）（沿用第 1 版）"))
        self.assertTrue(edit_note(self._room(1), self._room(1)).endswith("（沿用第 1 版）"))
        self.assertTrue(edit_note(self._room(1), self._room(None)).endswith("（依据你修改的边界）"))
        self.assertEqual(edit_note({}), "")


if __name__ == "__main__":
    unittest.main()
