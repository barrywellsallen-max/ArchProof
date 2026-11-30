# -*- coding: utf-8 -*-
"""阶段 3 任务 ③ 单元测试：批注页的世界坐标（box / scale）、/layout 的功能分区汇总 zones、上传时建筑高度来源（项目信息）。
三处都只加字段：原有字段与行为不变（见原有单元测试）。"""
import json
import re
import unittest
from unittest import mock

import tests.unit  # noqa: F401
from tests.unit.test_stage3_confirm import _fake_child_for, _login, _sample_analysis, _wait, _dwg  # 复用任务 ① 的读图明细构造（导入时已把库与上传目录指到临时目录）

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api  # noqa: E402
from agent.app import app  # noqa: E402


def _parse_path(d):
    """批注框路径 "Mx yLx y...Z" → [(x, y), ...]（页面坐标）。"""
    return [(float(a), float(b)) for a, b in re.findall(r"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)", d)]


class _Base(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)

    def _upload(self, factory=None, tag=b"s3", name="sample.dwg", **data):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory or (lambda _: _sample_analysis()))):
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg(tag))}, data={"stair_type": "公共", **data})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])


class TestPageBox(_Base):
    def test_1_box_scale_roundtrip(self):
        """box 与页面坐标互换一致：批注框四角（页面坐标）按 box / scale 换回世界坐标，与页面模型里的世界坐标相等；页面宽高 = 世界范围 × scale。"""
        d = self._upload()
        tid = d["task_id"]
        ann = self.c.get(f"/api/drawing/check/{tid}/annotations").json()
        self.assertTrue(ann["pages"])
        _, _, _, model = drawing_api._export_ctx(tid, drawing_api._task(tid)["code"])
        n = 0
        for pg, mp in zip(ann["pages"], model["pages"]):
            self.assertEqual(pg["box"], list(mp["box"]))
            self.assertGreater(pg["scale"], 0)
            x0, y0, x1, y1 = pg["box"]
            tol = 0.06 / pg["scale"]                       # 页面坐标保留一位小数
            self.assertAlmostEqual(pg["width"], (x1 - x0) * pg["scale"], delta=0.06)
            self.assertAlmostEqual(pg["height"], (y1 - y0) * pg["scale"], delta=0.06)
            for mk, mm in zip(pg["marks"], mp["marks"]):
                pts = _parse_path(mk["d"])
                self.assertEqual(len(pts), len(mm["frame"]))
                for (px, py), (wx, wy) in zip(pts, mm["frame"]):           # 框的四角
                    self.assertAlmostEqual(x0 + px / pg["scale"], wx, delta=tol)
                    self.assertAlmostEqual(y1 - py / pg["scale"], wy, delta=tol)
                b = mm["box"]                                               # 右上角与中心
                self.assertAlmostEqual(x0 + mk["x"] / pg["scale"], b[2], delta=tol)
                self.assertAlmostEqual(y1 - mk["y"] / pg["scale"], b[3], delta=tol)
                self.assertAlmostEqual(x0 + mk["cx"] / pg["scale"], (b[0] + b[2]) / 2, delta=tol)
                self.assertAlmostEqual(y1 - mk["cy"] / pg["scale"], (b[1] + b[3]) / 2, delta=tol)
                n += 1
        self.assertGreater(n, 0)

    def test_2_box_in_layout_world(self):
        """页面 box 与 /layout 同一世界坐标系：页面范围包住它所在视图里的房间轮廓。"""
        d = self._upload()
        tid = d["task_id"]
        ann = self.c.get(f"/api/drawing/check/{tid}/annotations").json()
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        pg = ann["pages"][0]
        x0, y0, x1, y1 = pg["box"]
        for r in lay["rooms"]:
            for x, y in r["outline"]:
                self.assertTrue(x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1, (r["object_id"], x, y, pg["box"]))


class TestZones(_Base):
    def _zones(self, tid, version=None):
        q = "" if version is None else f"?version={version}"
        r = self.c.get(f"/api/drawing/check/{tid}/layout{q}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_1_zones_equal_sum_of_rooms(self):
        d = self._upload()
        lay = self._zones(d["task_id"])
        self.assertEqual(len(lay["zones"]), 1)
        z = lay["zones"][0]
        self.assertEqual(z["view_id"], lay["views"][0]["view_id"])
        self.assertEqual(z["title"], lay["views"][0]["title"])
        self.assertEqual(z["rooms"], len(lay["rooms"]))
        self.assertGreaterEqual(z["units"], 1)
        # 数量与面积 = 逐个房间相加（两位小数）；来源合计 = 数量
        by = {}
        for r in lay["rooms"]:
            row = by.setdefault(r["category"] or "未识别类别", {"n": 0, "a": 0.0})
            row["n"] += 1
            row["a"] += r["area_m2"] or 0.0
        self.assertEqual({x["category"] for x in z["rows"]}, set(by))
        for row in z["rows"]:
            self.assertEqual(row["count"], by[row["category"]]["n"], row["category"])
            self.assertEqual(row["area_m2"], round(by[row["category"]]["a"], 2), row["category"])
            self.assertEqual(sum(row["source"].values()), row["count"])
            self.assertEqual(set(row["source"]), {"识别", "你确认", "推测", "AI推测", "未识别"})
        self.assertEqual(sum(x["count"] for x in z["rows"]), z["rooms"])
        # 类别顺序按 categories；没有类别的房间在最后一行
        cats = lay["categories"]
        idx = [cats.index(x["category"]) if x["category"] in cats else 999 for x in z["rows"]]
        self.assertEqual(idx, sorted(idx))
        self.assertEqual(z["rows"][-1]["category"], "未识别类别")
        self.assertEqual(z["rows"][-1]["source"]["未识别"], 1)

    def test_2_zones_follow_confirmed_categories_and_version(self):
        d = self._upload()
        tid = d["task_id"]
        before = {x["category"]: x for x in self._zones(tid)["zones"][0]["rows"]}
        self.assertEqual(before["卧室"]["count"], 1)
        self.assertEqual(before["卧室"]["source"]["推测"], 1)
        self.assertNotIn("储物间", before)
        # 确认：推测卧室改为储物间、未识别房间选卧室
        body = {"rooms": [{"object_id": "room-0-bed-guess", "confirm": True, "category": "储物间"},
                          {"object_id": "room-0-unk", "confirm": True, "category": "卧室"}], "doors": []}
        r = self.c.post(f"/api/drawing/check/{tid}/confirm", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        latest = r.json()["version"]
        now = {x["category"]: x for x in self._zones(tid)["zones"][0]["rows"]}
        self.assertEqual(now["储物间"]["count"], 1)
        self.assertEqual(now["储物间"]["source"], {"识别": 0, "你确认": 1, "推测": 0, "AI推测": 0, "未识别": 0})
        self.assertEqual(now["卧室"]["count"], 1)
        self.assertEqual(now["卧室"]["area_m2"], 4.2)            # 原未识别房间的面积
        self.assertEqual(now["卧室"]["source"]["你确认"], 1)
        self.assertNotIn("未识别类别", now)
        # 按判定版本：version=0（原始识别）仍按识别结果；确认后的版本按确认
        v0 = {x["category"]: x for x in self._zones(tid, 0)["zones"][0]["rows"]}
        self.assertEqual(v0, before)
        vn = {x["category"]: x for x in self._zones(tid, latest)["zones"][0]["rows"]}
        self.assertEqual(vn, now)
        # 再做一次"第 n 次修正"（重新检查）：仍按确认后的类别
        rr = self.c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"building_height_m": 40}})
        self.assertEqual(rr.status_code, 200, rr.text)
        later = {x["category"]: x for x in self._zones(tid, rr.json()["version"])["zones"][0]["rows"]}
        self.assertEqual(later, now)

    def test_3_view_without_plan_has_no_zone(self):
        d = self._upload(lambda _: _sample_analysis(plan_ok=False))
        self.assertEqual(d["status"], "done")
        lay = self._zones(d["task_id"])
        self.assertEqual((len(lay["views"]), lay["rooms"], lay["zones"]), (1, [], []))          # 视图在、没有平面模型：没有功能分区


class TestHeightSource(_Base):
    def test_1_three_cases(self):
        """带"项目信息"、带"用户填写"、不带：info_used.building_height_source 分别为 项目信息 / 用户提供 / 用户提供。"""
        a = self._upload(building_height_m="54", building_height_source="项目信息")
        self.assertEqual(a["info_used"]["building_height_m"], 54.0)
        self.assertEqual(a["info_used"]["building_height_source"], "项目信息")
        self.assertEqual(a["premise"]["building_height_m"], 54.0)
        self.assertNotIn("building_height_source", a["premise"])          # 不进上传前提（Premise 不认识这个字段）
        b = self._upload(tag=b"s4", building_height_m="54", building_height_source="用户填写")
        self.assertEqual(b["info_used"]["building_height_source"], "用户提供")
        c = self._upload(tag=b"s5", building_height_m="54")
        self.assertEqual(c["info_used"]["building_height_source"], "用户提供")
        # 没填建筑高度时来源无意义：仍按图上读到的
        e = self._upload(tag=b"s6", building_height_source="项目信息")
        self.assertNotEqual(e["info_used"]["building_height_source"], "项目信息")

    def test_2_overridden_by_later_correction(self):
        """被后续修正（重新检查改建筑高度）覆盖后不再写"项目信息"；确认后的版本（没改高度）仍写。"""
        a = self._upload(building_height_m="54", building_height_source="项目信息")
        tid = a["task_id"]
        r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["info_used"]["building_height_source"], "项目信息")
        r2 = self.c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"building_height_m": 60}})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["info_used"]["building_height_m"], 60.0)
        self.assertEqual(r2.json()["info_used"]["building_height_source"], "用户提供")
        # 回到原始识别版本：仍是上传时的值与来源
        v0 = self.c.get(f"/api/drawing/check/{tid}?version=0").json()
        self.assertEqual(v0["info_used"]["building_height_source"], "项目信息")

    def test_3_bad_value_and_revise_inherits(self):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _sample_analysis())):
            r = self.c.post("/api/drawing/check", files={"file": ("x.dwg", _dwg())}, data={"stair_type": "公共", "building_height_m": "54", "building_height_source": "随便"})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(r.json()["code"], "bad_premise")
        a = self._upload(building_height_m="54", building_height_source="项目信息")
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _sample_analysis())):
            rv = self.c.post(f"/api/drawing/check/{a['task_id']}/revise", files={"file": ("y.dwg", _dwg(b"s9"))}, data={})
            self.assertEqual(rv.status_code, 200, rv.text)
            nt = _wait(self.c, rv.json()["task_id"])
        self.assertEqual(nt["info_used"]["building_height_source"], "项目信息")          # 复查上传没改建筑高度：沿用来源


if __name__ == "__main__":
    unittest.main()
