# -*- coding: utf-8 -*-
"""前端打磨第二轮（11/08）后端部分：平面功能格局图接口（P5）、标题行建筑信息小表（P4）、问题清单的精简位置（P7）。

- GET /api/drawing/check/{task_id}/plan/{plan_id}.svg：按需生成并缓存；图幅与同名批注页一致；到期（图纸文件删除）410；不属于当前邀请码 404；
- annotations 载荷 plan_views[]：url、图例、尺寸；
- 任务载荷 result.header_info.rows：层数、建筑高度与来源、建筑类型、楼梯类型、AI 辅助识别；
- 修订清单行 place / item：占位图名不写、图框只在多图框时写、房间推测拆成 guess。
判定不变由图纸评测基线保证（见结论文档），这里只测新增的接口与字段。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_plan_layout -v
"""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_plan_layout.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.plan import layout as L  # noqa: E402
from drawing.revise.export import place_of  # noqa: E402
from tests.unit.drawing_fixtures.builder import apartment, fake_run_in_child  # noqa: E402

ROOMS = [("起居室", (0, 0, 4000, 6000)), ("卧室", (4000, 0, 8000, 6000)), ("卧室", (0, 6000, 2000, 8400))]
DOORS = [(4000, 1500, 700, "v"), (2000, 0, 1000, "h"), (1000, 6000, 800, "h")]
DWG = b"AC1018" + b"\0" * 200


def doc():
    return apartment(ROOMS, DOORS)


def login(c, name="测试"):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


class TestPlanApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        drawing_api.init()

    def setUp(self):
        self.client = TestClient(app)
        self.code = login(self.client)
        self.patch = mock.patch.object(drawing_api, "run_in_child", side_effect=lambda p, pr, w, t, plan_ai=False: fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc))
        self.patch.start()
        r = self.client.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")}, data={"stair_type": "公共"})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = r.json()["task_id"]
        for _ in range(200):
            if self.client.get(f"/api/drawing/check/{self.tid}").json()["status"] == "done":
                break
            time.sleep(0.05)

    def tearDown(self):
        self.patch.stop()

    def ann(self):
        r = self.client.get(f"/api/drawing/check/{self.tid}/annotations")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def plan(self):
        pv = [p for p in self.ann()["plan_views"] if p["url"]]
        self.assertTrue(pv, "样例应建出至少一张平面")
        return pv[0]

    def test_plan_views_payload(self):
        a = self.ann()
        p = self.plan()
        self.assertRegex(p["plan_id"], r"^v\d+$")
        self.assertIn(f"/api/drawing/check/{self.tid}/plan/{p['plan_id']}.svg?version=", p["url"])
        self.assertTrue(p["legend"])
        self.assertTrue(all(set(x) == {"color", "text"} for x in p["legend"]))
        self.assertIn("房间（确定）", [x["text"] for x in p["legend"]])
        # 前端打磨第三轮 Q3：房间名与面积随接口给出（页面坐标，在图幅内），前端按屏幕字号叠加
        self.assertTrue(p["labels"])
        self.assertIn("卧室", [x["name"] for x in p["labels"]])
        for x in p["labels"]:
            self.assertEqual(set(x), {"x", "y", "name", "tag", "area", "color"})
            self.assertTrue(0 <= x["x"] <= p["width"] and 0 <= x["y"] <= p["height"], x)
        page = next((g for g in a["pages"] if g["title"] == p["title"]), None)
        if page is not None:                     # 同名批注页：图幅一致（前端两张图共用缩放）
            self.assertEqual(p["page_id"], page["page_id"])
            self.assertEqual((p["width"], p["height"]), (page["width"], page["height"]))

    def test_plan_svg_generated_and_cached(self):
        p = self.plan()
        r = self.client.get(p["url"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["content-type"], "image/svg+xml")
        self.assertIn("default-src 'none'", r.headers["content-security-policy"])
        self.assertIn("<svg", r.text)
        self.assertNotIn("卧室", r.text)                # 前端打磨第三轮 Q3：房间名与面积不画进图里，由前端按 labels 叠加
        self.assertIn('fill-opacity="0.8"', r.text)      # 底色加深
        self.assertNotIn("房间（确定）", r.text)         # 图例由前端画，SVG 内不重复
        cached = list((drawing_api._task_dir(self.tid) / "figures").glob(f"plan3-{p['plan_id']}-*.svg"))
        self.assertEqual(len(cached), 1)
        with mock.patch.object(L, "render_view", side_effect=AssertionError("命中缓存时不应重新绘制")):
            r2 = self.client.get(p["url"])
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.text, r.text)

    def test_plan_errors(self):
        self.assertEqual(self.client.get(f"/api/drawing/check/{self.tid}/plan/v999.svg").status_code, 404)
        self.assertEqual(self.client.get(f"/api/drawing/check/{self.tid}/plan/..%2Fx.svg").status_code, 404)
        self.assertEqual(self.client.get(f"/api/drawing/check/{self.tid}/plan/v1.png").status_code, 404)
        other = TestClient(app)
        login(other, "别人")
        self.assertEqual(other.get(self.plan()["url"]).status_code, 404)

    def test_plan_expired_410(self):
        url = self.plan()["url"]
        shutil.rmtree(drawing_api._task_dir(self.tid))
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_admin_reader(self):
        p = self.plan()
        svg = drawing_api.plan_svg(self.tid, drawing_api.ADMIN, p["plan_id"])
        self.assertIn("<svg", svg)
        a = drawing_api.annotations_payload(self.tid, drawing_api.ADMIN)
        self.assertTrue(all(x["url"] is None or x["url"].startswith("/api/admin/drawing/check/") for x in a["plan_views"]))

    def test_header_info(self):
        r = self.client.get(f"/api/drawing/check/{self.tid}").json()["result"]["header_info"]["rows"]
        keys = [x["key"] for x in r]
        self.assertEqual(keys, ["storeys", "building_height_m", "building_type", "stair_type", "plan_ai"])
        by = {x["key"]: x for x in r}
        self.assertEqual(by["stair_type"]["value"], "公共楼梯")
        self.assertEqual(by["building_type"]["value"], "住宅")
        self.assertIn(by["plan_ai"]["value"], ("已使用", "未使用", "未完成"))
        self.assertIn(by["building_height_m"]["source"], ("用户提供", "图上读到", "推算", "未识别"))
        # 用户修正建筑高度后：来源为"用户提供"
        rr = self.client.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"building_height_m": 33}})
        self.assertEqual(rr.status_code, 200, rr.text)
        h = {x["key"]: x for x in rr.json()["result"]["header_info"]["rows"]}["building_height_m"]
        self.assertEqual((h["value"], h["source"], h["user"]), ("33.00 m", "用户提供", True))

    def test_rows_have_place_and_item(self):
        rows = self.ann()["rows"]
        self.assertTrue(rows)
        for r in rows:
            self.assertIn("item", r)
            self.assertEqual(set(r["place"]), {"view", "sheet", "floors", "rooms", "axis"})
            self.assertNotEqual(r["place"]["view"], "（全图，未识别视图图名）")


class TestPlaceOf(unittest.TestCase):
    def test_placeholder_and_guess(self):
        p = place_of("（全图，未识别视图图名）", {"sheet": "图框1", "rooms": "室外? ↔ 公共走道?", "floors": [3, 4, 5]}, "门", False)
        self.assertEqual(p["view"], "")
        self.assertEqual(p["sheet"], "")                     # 只有一个图框：不写
        self.assertEqual(p["floors"], "3–5 层")
        self.assertEqual(p["rooms"], [{"text": "室外", "guess": True}, {"sep": "↔"}, {"text": "公共走道", "guess": True}])

    def test_sheet_only_when_multi(self):
        loc = {"sheet": "图框2", "view": "", "rooms": "卫生间", "axis": "3/4 轴"}
        self.assertEqual(place_of("二层平面图", loc, "门", True)["sheet"], "图框2")
        self.assertEqual(place_of("二层平面图", loc, "门", False)["sheet"], "")
        same = {"sheet": "二层平面图", "view": "二层平面图"}
        self.assertEqual(place_of("二层平面图", same, "门", True)["sheet"], "")

    def test_short_item(self):
        from drawing.revise.export import short_item
        self.assertEqual(short_item("门 1100 mm（电梯井? ↔ 公共走道?）", "电梯井? ↔ 公共走道?"), "门 1100 mm")
        self.assertEqual(short_item("门 1100 mm（M1021）", "电梯井"), "门 1100 mm（M1021）")      # 括号内容不是位置的房间：原样
        self.assertEqual(short_item("整体", ""), "整体")

    def test_fallback_object(self):
        self.assertEqual(place_of("其他图面", {}, "门窗表", True)["rooms"], [{"text": "门窗表", "guess": False}])


class TestLayoutHelpers(unittest.TestCase):
    def test_door_status(self):
        by = {"a": {"name_status": "确定"}, "b": {"name_status": "推测"}, "c": {"name_status": "推测（可信度高）"}, "d": {"name_status": "AI 推测"}}
        S = lambda *sides: L.door_status({"sides": list(sides)}, by)          # noqa: E731
        self.assertEqual(S({"room": "a"}, {"room": "c"}), "确定")
        self.assertEqual(S({"room": "a"}, {"room": "b"}), "推测")
        self.assertEqual(S({"room": "a"}, {"room": "d"}), "推测")
        self.assertEqual(S({"room": "a"}, {"room": None}), "未识别")
        self.assertEqual(S({"room": "a"}, {"room": "室外", "confidence": "高"}), "确定")
        self.assertEqual(S({"room": "a"}), "未识别")

    def test_frame_follows_page(self):
        v = {"index": 1, "title": "二层平面图", "rooms": [{"outline": [[0, 0], [1000, 0], [1000, 1000]]}]}
        box, pg = L.frame_of(v, [{"title": "二层平面图", "page_id": "p1", "box": [-10, -10, 2000, 1500]}])
        self.assertEqual((box, pg["page_id"]), ([-10, -10, 2000, 1500], "p1"))
        box2, pg2 = L.frame_of(v, [])
        self.assertIsNone(pg2)
        self.assertLess(box2[0], 0)                          # 外扩 3%
        self.assertNotEqual(L.box_key(box), L.box_key(box2))

    def test_svg_legend_default_unchanged(self):
        """svg.render 默认仍画图例（面积抽查表等评测脚本的输出不变），legend=False 时不画"""
        from shapely.geometry import box as sbox
        from drawing.plan.svg import render
        d = {"title": "T", "bounds": (0, 0, 1000, 1000), "bg": [], "rooms": [(sbox(0, 0, 500, 500), {"id": "R001", "name": "卧室", "name_status": "确定", "area_m2": 0.25})],
             "doors": [], "names_outside": []}
        out = Path(_tmp) / "t.svg"
        render(d, {}, out)
        self.assertIn("房间（确定）", out.read_text(encoding="utf-8"))
        self.assertIn("未归属的房间名", out.read_text(encoding="utf-8"))
        render(d, {}, out, legend=False)
        self.assertNotIn("房间（确定）", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
