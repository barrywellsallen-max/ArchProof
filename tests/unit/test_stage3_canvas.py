# -*- coding: utf-8 -*-
"""阶段 3 任务 ② 单元测试：整套图画布范围与分块底图、门两侧候选房间、等待页五步。"""
import json
import time
import unittest
from pathlib import Path
from unittest import mock

import tests.unit  # noqa: F401
from tests.unit.test_stage3_confirm import _dwg, _login, _sample_analysis, _wait  # 复用任务 ① 的读图明细构造（导入时已把库与上传目录指到临时目录）

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api  # noqa: E402
from agent.app import app  # noqa: E402
from drawing import figures as F  # noqa: E402
from drawing.rules.corrections import CorrectionError, validate_confirm  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402

FAR = 2_000_000                       # 远离图框的孤立图元坐标（mm）


def _geom_with_far(a, path):
    """房间轮廓 + 一条远离整套图的孤立线（图外的离散图元：不得把画布范围撑大）。"""
    lines = []
    for v in (a.get("plan") or {}).get("views", []):
        for r in v.get("rooms", []):
            pts = r.get("outline") or []
            if len(pts) >= 2:
                lines.append([0] + [c for p in (pts + [pts[0]]) for c in p])
    lines.append([0, FAR, FAR, FAR + 500, FAR + 500])
    F.save_geometry({"lines": lines}, path)


def _fake_child(analysis_factory):
    def _run(dwg_path, premise, work, timeout, plan_ai=False):
        a = analysis_factory()
        work = Path(work)
        text = json.dumps(a, ensure_ascii=False, default=str)
        (work / "analysis.json").write_text(text, encoding="utf-8")
        _geom_with_far(a, work / F.GEOM_FILE)
        res, _ = worker_judge(text, premise)
        return {"ok": True, "whole_status": "正常", "seconds": 0.1, "result": res}
    return _run


class TestCanvasBox(unittest.TestCase):
    def test_discrete_far_element_does_not_stretch(self):
        """图框与平面视图的并集外扩 2%；整图外包（含远处孤立图元）只在没有图框与平面视图时才用。"""
        a = _sample_analysis()
        box = F.canvas_box(a, (0, 0, FAR + 500, FAR + 500))
        self.assertLess(box[2], 20000)                       # 没有被 FAR 撑大
        self.assertLess(box[3], 20000)
        x0, y0, x1, y1 = a["layout"]["sheets"][0]["box"]
        self.assertLess(box[0], x0)                          # 外扩
        self.assertGreater(box[2], x1)
        pad = max(x1 - x0, y1 - y0) * 0.02
        self.assertEqual(box, [round(x0 - pad), round(y0 - pad), round(x1 + pad), round(y1 + pad)])

    def test_fallbacks(self):
        self.assertEqual(F.canvas_box({"extent": [0, 0, 100000, 50000]}), [-2000, -2000, 102000, 52000])
        self.assertEqual(F.canvas_box({}, (0, 0, 1000, 1000)), [-20, -20, 1020, 1020])
        self.assertIsNone(F.canvas_box({}))

    def test_zoom_levels_and_grid(self):
        self.assertEqual(F.canvas_max_zoom([0, 0, 400_000, 100]), 5)
        self.assertEqual(F.canvas_max_zoom([0, 0, 500_001, 100]), 6)
        box = [0, 0, 8000, 4000]
        self.assertEqual(F.tile_grid(box, 0), (8000.0, 1, 1))
        self.assertEqual(F.tile_grid(box, 1), (4000.0, 2, 1))             # 短边方向按比例取整
        self.assertEqual(F.tile_grid(box, 3), (1000.0, 8, 4))
        self.assertEqual(F.tile_box(box, 1, 1, 0), (4000.0, 0.0, 8000.0, 4000.0))
        self.assertEqual(F.tile_box(box, 3, 0, 0), (0.0, 3000.0, 1000.0, 4000.0))        # y 自上向下计数
        self.assertEqual(F.tile_box(box, 3, 0, 3), (0.0, 0.0, 1000.0, 1000.0))
        for bad in ((1, 2, 0), (1, 0, 1), (6, 0, 0), (-1, 0, 0), (3, 8, 0), (3, 0, 4)):
            self.assertIsNone(F.tile_box(box, *bad), bad)
        self.assertEqual([F.tile_filters(z) for z in (0, 3, 4, 5, 6)], [(0.6, 2.5), (0.6, 2.5), (0.4, 1.5), (0.0, 0.5), (0.0, 0.5)])


class TestCanvasApi(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)

    def _upload(self, factory=None, name="sample.dwg"):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child(factory or _sample_analysis)):
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg())}, data={"stair_type": "公共"})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_1_canvas_payload(self):
        d = self._upload()
        tid = d["task_id"]
        r = self.c.get(f"/api/drawing/check/{tid}/canvas")
        self.assertEqual(r.status_code, 200, r.text)
        cv = r.json()
        self.assertEqual(cv["tile_px"], 512)
        self.assertEqual(cv["max_zoom"], 5)
        self.assertLess(cv["canvas_box"][2], 20000)           # 远处孤立图元（几何文件里确有）没有撑大画布
        self.assertEqual(len(cv["views"]), 1)
        self.assertEqual(set(cv["views"][0]), {"view_id", "title", "box"})
        self.assertEqual(cv["views"][0]["title"], "标准层平面图")
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        self.assertEqual(cv["views"][0]["view_id"], lay["views"][0]["view_id"])      # 与 /layout 的视图编号一致
        # 他人访问 404
        c2 = TestClient(app)
        _login(c2)
        self.assertEqual(c2.get(f"/api/drawing/check/{tid}/canvas").status_code, 404)

    def test_2_tiles_status_codes(self):
        d = self._upload()
        tid = d["task_id"]
        base = f"/api/drawing/check/{tid}/tiles"
        r = self.c.get(f"{base}/0/0/0.svg")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.headers["content-type"].startswith("image/svg+xml"))
        self.assertIn("script-src 'none'", r.headers["content-security-policy"])
        self.assertIn("private", r.headers["cache-control"])
        self.assertIn('width="512"', r.text)
        # 越界、非法写法一律 404
        cv = self.c.get(f"/api/drawing/check/{tid}/canvas").json()
        for bad in ("0/1/0.svg", "0/0/1.svg", "6/0/0.svg", "9/0/0.svg", "3/8/0.svg", "3/0/9.svg", "a/0/0.svg", "0/0/0.png", "0/0/-1.svg"):
            self.assertEqual(self.c.get(f"{base}/{bad}").status_code, 404, bad)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/tiles/0/0/0.svg").status_code, 200)
        # 缩放到 z=3：有的块有图元（200），远离房间的块为空（204、无正文）
        codes = {}
        for x in range(8):
            for y in range(8):
                r = self.c.get(f"{base}/3/{x}/{y}.svg")
                if r.status_code == 404:
                    continue
                codes[(x, y)] = r.status_code
                if r.status_code == 204:
                    self.assertEqual(r.content, b"")
                    self.assertIn("private", r.headers["cache-control"])
        self.assertIn(200, codes.values())
        self.assertIn(204, codes.values())
        self.assertTrue(cv["canvas_box"])

    def test_3_tiles_render_by_world_coordinates(self):
        """块里的图元位置按世界坐标 → 块内像素换算（x 向右、y 向下翻转）。"""
        d = self._upload()
        tid = d["task_id"]
        cv = self.c.get(f"/api/drawing/check/{tid}/canvas").json()
        box = cv["canvas_box"]
        g = drawing_api._geometry(tid)
        svg = F.render_tile(g, box, 0, 0, 0)
        tb = F.tile_box(box, 0, 0, 0)
        s = 512 / (tb[2] - tb[0])
        # 卧室轮廓左下角 (0, 0) 应出现在 ((0 - x0) * s, (y1 - 0) * s)
        want = f"{(0 - tb[0]) * s:.1f}".rstrip("0").rstrip(".")
        self.assertIn(want, svg)

    def test_4_expired_410(self):
        d = self._upload()
        tid = d["task_id"]
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/canvas").status_code, 200)
        drawing_api._canvas_cache.pop(tid, None)
        drawing_api._update(tid, files_purged=1)
        (drawing_api._task_dir(tid) / "analysis.json").unlink()
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/canvas").status_code, 410)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}/tiles/0/0/0.svg").status_code, 410)

    def test_5_not_done_and_missing(self):
        self.assertEqual(self.c.get("/api/drawing/check/notask/canvas").status_code, 404)
        self.assertEqual(self.c.get("/api/drawing/check/notask/tiles/0/0/0.svg").status_code, 404)

    def test_6_side_candidates_pass_confirm_validation(self):
        """门两侧下拉里的每一项（任意两项的组合）都能通过提交确认的校验；不可编辑的门不给候选。"""
        d = self._upload()
        tid = d["task_id"]
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        analysis = json.loads((drawing_api._task_dir(tid) / "analysis.json").read_text(encoding="utf-8"))
        n_doors = 0
        for door in lay["doors"]:
            if not door["editable"]:
                self.assertNotIn("side_candidates", door)
                continue
            cands = door["side_candidates"]
            self.assertGreaterEqual(len(cands), 2, door["object_id"])
            room_ids = {r["object_id"] for r in lay["rooms"]}
            for c in cands:
                self.assertTrue(c in room_ids or c in ("室外", "阳台/平台", "柜体"), c)
            for i, a in enumerate(cands):
                for b in cands[i + 1:]:
                    if a == b and a != "阳台/平台":
                        continue
                    try:
                        validate_confirm({"rooms": [], "doors": [{"object_id": door["object_id"], "sides": [a, b]}]}, analysis)
                    except CorrectionError as e:       # noqa: PERF203
                        self.fail(f"{door['object_id']} 的候选 {a} / {b} 校验不通过：{e.errors}")
            n_doors += 1
        self.assertGreaterEqual(n_doors, 2)
        # 原识别的两侧一定在候选里
        for door in lay["doors"]:
            if door["editable"]:
                for sd in door["sides"]:
                    if sd["room"]:
                        self.assertIn(sd["room"], door["side_candidates"], door["object_id"])

    def test_7_five_steps_three_states(self):
        # pending：前两步完成、等你确认为当前步；完成后仍不给 progress（原有约定），五步放在顶层 stage3_steps
        d = self._upload()
        tid = d["task_id"]
        self.assertEqual(d["confirm"]["status"], "pending")
        self.assertNotIn("progress", d)
        steps = d["stage3_steps"]
        self.assertEqual([s["label"] for s in steps], ["读图", "识别功能格局", "等你确认", "规则判定", "生成说明"])
        self.assertEqual([s["key"] for s in steps], ["read", "plan", "confirm", "rules", "explain"])
        self.assertEqual([s["status"] for s in steps], ["done", "done", "now", "todo", "todo"])
        # skipped：五步全部完成
        r = self.c.post(f"/api/drawing/check/{tid}/confirm/skip")
        self.assertEqual(r.status_code, 200)
        d = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual([s["status"] for s in d["stage3_steps"]], ["done"] * 5)
        # confirmed：五步全部完成
        d2 = self._upload(name="b.dwg")
        r = self.c.post(f"/api/drawing/check/{d2['task_id']}/confirm", json={"rooms": [], "doors": []})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([s["status"] for s in r.json()["stage3_steps"]], ["done"] * 5)

    def test_8_five_steps_running_and_queued(self):
        """子进程运行中：read → 读图进行中；plan / rules / annotate → 识别功能格局进行中；排队中全部 todo。旧字段 steps 不变。"""
        row = {"task_id": "不存在的任务", "status": "running", "plan_ai": 0}
        for key, want in (("read", ["now", "todo", "todo", "todo", "todo"]), ("", ["now", "todo", "todo", "todo", "todo"]),
                          ("plan", ["done", "now", "todo", "todo", "todo"]), ("rules", ["done", "now", "todo", "todo", "todo"]),
                          ("annotate", ["done", "now", "todo", "todo", "todo"]), ("done", ["done", "now", "todo", "todo", "todo"]),
                          ("规则判定", ["done", "now", "todo", "todo", "todo"])):
            with mock.patch.object(drawing_api, "progress_of", return_value=key):
                pg = drawing_api.progress_payload(row)
                self.assertEqual([s["status"] for s in pg["stage3_steps"]], want, key)
                self.assertEqual(len(pg["steps"]), 4)                               # 旧四步不变
        q = drawing_api.progress_payload({"task_id": "x", "status": "queued", "plan_ai": 0})
        self.assertEqual([s["status"] for s in q["stage3_steps"]], ["todo"] * 5)


if __name__ == "__main__":
    unittest.main()
