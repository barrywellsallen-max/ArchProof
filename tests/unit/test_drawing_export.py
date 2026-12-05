# -*- coding: utf-8 -*-
"""V0.4 第三、四步：批注 DXF 的坐标与图层、PDF 与清单导出、接口（下载、到期 410、归属）、逐条反馈（最后一次为准、保留历史、重新检查后清空）、AI 开关与降级。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_export -v
"""
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_export.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

import ezdxf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from agent import auth, drawing_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.figures import GEOM_FILE, load_geometry  # noqa: E402
from drawing.revise import explain, export as X  # noqa: E402
from drawing.worker import judge, plan_ai_note  # noqa: E402
from tests.unit.drawing_fixtures.builder import apartment, fake_run_in_child, run  # noqa: E402

P = {"stair_type": "不确定", "project": "新建", "urban": True, "building_type": "住宅"}
ROOMS = [("起居室", (0, 0, 4000, 6000)), ("卧室", (4000, 0, 8000, 6000)), ("卧室", (0, 6000, 2000, 8400))]
DOORS = [(4000, 1500, 700, "v"), (2000, 0, 1000, "h"), (1000, 6000, 800, "h")]
DWG = b"AC1018" + b"\0" * 200


def doc():
    return apartment(ROOMS, DOORS)


def model_of():
    a, _ = run(doc())
    text = json.dumps(a, ensure_ascii=False, default=str)
    res = judge(text, P)[0]
    return res, json.loads(text), X.build_model(res, json.loads(text))


class TestModel(unittest.TestCase):
    def test_pages_and_rows(self):
        res, _, m = model_of()
        self.assertEqual(len(m["pages"]), 1)
        codes = [r["code"] for r in m["rows"]]
        self.assertEqual(len(codes), len(set(codes)))
        statuses = {r["status"] for r in m["rows"]}
        self.assertLessEqual(statuses, {"问题", "建议", "需核对"})
        n = sum(1 for r in res["rules"] for i in r["items"] if i["status"] in ("问题", "建议", "需核对"))
        self.assertEqual(len(m["rows"]), n + sum(1 for s in (res.get("consistency") or {}).get("sections", []) for i in s["items"] if i["status"] in ("问题", "建议", "需核对")))

    def test_cloud_contains_object(self):
        res, a, m = model_of()
        door = next(d for d in a["doors"]["doors"] if d["width_mm"] == 700)
        mk = next(x for x in m["pages"][0]["marks"] if x["rule_id"] == "R4" and x["status"] == "问题")
        b = mk["box"]
        self.assertTrue(b[0] <= door["frame"]["c"][0] <= b[2] and b[1] <= door["frame"]["c"][1] <= b[3])

    def test_no_pass_marks(self):
        _, _, m = model_of()
        self.assertTrue(all(x["status"] != "未发现问题" for p in m["pages"] for x in p["marks"]))

    def test_page_payload_paths(self):
        _, _, m = model_of()
        p = X.page_payload(m["pages"][0])
        self.assertGreater(p["width"], 0)
        self.assertTrue(p["marks"][0]["d"].startswith("M"))
        # 前端打磨 11/08：批注框是直线矩形（4 个角点闭合），不再是云线圆弧
        for mk in p["marks"]:
            self.assertNotIn("A", mk["d"])
            self.assertTrue(mk["d"].endswith("Z"))
            self.assertEqual(mk["d"].count("L"), 3)

    def test_frame_is_box(self):
        _, _, m = model_of()
        for pg in m["pages"]:
            for mk in pg["marks"]:
                x0, y0, x1, y1 = mk["box"]
                self.assertEqual(sorted(map(tuple, mk["frame"])), sorted([(x0, y0), (x0, y1), (x1, y1), (x1, y0)]))


class TestDxf(unittest.TestCase):
    def test_layers_and_coordinates(self):
        _, _, m = model_of()
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.dxf"
            f.write_text(X.to_dxf(m), encoding="utf-8")
            back = ezdxf.readfile(str(f))
        msp = list(back.modelspace())
        used = {e.dxf.layer for e in msp}
        self.assertLessEqual(used, set(X.LAYERS.values()) | {X.SUGGEST_LAYER})
        self.assertIn("AI审图批注_问题", used)
        self.assertIn(X.SUGGEST_LAYER, used)
        self.assertFalse([e for e in msp if e.dxftype() == "INSERT"])          # 只有批注与建议图元，不含原图内容
        mk = next(x for x in m["pages"][0]["marks"] if x["status"] == "问题" and x["rule_id"] == "R4")
        clouds = [e for e in msp if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == "AI审图批注_问题" and e.closed]
        found = False
        for c in clouds:
            pts = list(c.get_points("xy"))
            if abs(min(p[0] for p in pts) - mk["box"][0]) < 1 and abs(max(p[1] for p in pts) - mk["box"][3]) < 1:
                found = True
        self.assertTrue(found, "批注框坐标应与世界坐标一致")
        # 前端打磨 11/08：问题 / 建议 / 需核对三个图层一律实线（只靠颜色区分），虚线只留给修改建议；图层名与颜色不变
        for st, name in X.LAYERS.items():
            self.assertEqual(back.layers.get(name).dxf.linetype.upper(), "CONTINUOUS", name)
            self.assertEqual(back.layers.get(name).dxf.color, X.ACI[st], name)
        self.assertEqual(back.layers.get(X.SUGGEST_LAYER).dxf.linetype.upper(), "DASHED")
        self.assertEqual(back.layers.get("AI审图批注_问题").dxf.color, 1)
        # 批注框是 4 个顶点、没有凸度的闭合多段线，线型随图层
        frames = [e for e in msp if e.dxftype() == "LWPOLYLINE" and e.dxf.layer in X.LAYERS.values()]
        self.assertTrue(frames)
        for c in frames:
            self.assertTrue(c.closed)
            pts = list(c.get_points("xyb"))
            self.assertEqual(len(pts), 4)
            self.assertTrue(all(abs(p[2]) < 1e-9 for p in pts), "批注框不应有圆弧（凸度）")
            self.assertEqual(c.dxf.linetype.upper(), "BYLAYER")

    def test_suggestion_dim_text(self):
        _, _, m = model_of()
        text = X.to_dxf(m)
        self.assertIn("+100", text)


class TestPdfAndList(unittest.TestCase):
    def test_pdf_pages_and_disclaimer(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as d:
            gp = Path(d) / GEOM_FILE
            from drawing.dxfmodel import read_result_from_ezdxf
            from drawing.pipeline import analyze
            a = analyze(None, rr=read_result_from_ezdxf(doc()), geometry_out=str(gp))
            text = json.dumps(a, ensure_ascii=False, default=str)
            res = judge(text, P)[0]
            m = X.build_model(res, json.loads(text))
            data = X.to_pdf(m, load_geometry(gp), {"file_name": "样例.dwg", "checked_at": "2026-11-02 12:00"})
        with pymupdf.open("pdf", data) as pdf:
            self.assertEqual(pdf.page_count, len(m["pages"]))
            t = pdf[0].get_text()
        self.assertIn("AI 可能会犯错，结果仅供参考。", t)
        self.assertIn("样例.dwg", t)
        self.assertIn("V0.4", t)
        self.assertIn("问题", t)
        self.assertIn(m["pages"][0]["marks"][0]["code"], t)

    def test_pdf_line_styles(self):
        """前端打磨 11/08：批注框是实线矩形（三档按颜色区分），虚线只用于虚线修改建议（与图例同一颜色）。"""
        import pymupdf
        _, _, m = model_of()
        data = X.to_pdf(m, None, {"file_name": "样例.dwg"})
        mark_cols = {tuple(round(c, 2) for c in X.RGB[s]) for s in X.LAYERS}
        sug = tuple(round(c, 2) for c in X.RGB["建议线"])
        n_frames = n_sug = 0
        with pymupdf.open("pdf", data) as pdf:
            for d in pdf[0].get_drawings():
                col = tuple(round(c, 2) for c in (d.get("color") or ()))
                dashed = (d.get("dashes") or "[] 0").split("]")[0].strip("[ ") != ""
                if col in mark_cols:
                    self.assertFalse(dashed, f"批注框与图例应为实线：{d}")
                    if not any(it[0] == "c" for it in d["items"]) and d["rect"].width > 5:
                        n_frames += 1
                elif col == sug:
                    self.assertTrue(dashed, "虚线修改建议应为虚线")
                    n_sug += 1
        self.assertGreaterEqual(n_frames, sum(len(p["marks"]) for p in m["pages"]))
        self.assertGreater(n_sug, 0)

    def test_xlsx_columns_and_feedback(self):
        _, _, m = model_of()
        k = m["rows"][0]["key"]
        data = X.to_xlsx(m["rows"], {"file_name": "样例.dwg"}, {k: {"value": "disagree", "note": "我认为没问题"}})
        ws = load_workbook(io.BytesIO(data)).active
        self.assertEqual(ws["A2"].value, "AI 可能会犯错，结果仅供参考。")
        head = [c.value for c in ws[3]]
        self.assertEqual(head, ["编号", "图名 / 楼层 / 位置", "档位", "问题描述", "依据", "说明与修改建议", "虚线建议", "设计师反馈", "备注"])
        self.assertEqual(ws.cell(row=4, column=8).value, "不认同 ×")
        self.assertEqual(ws.cell(row=4, column=9).value, "我认为没问题")
        self.assertEqual(ws.cell(row=4, column=1).value, m["rows"][0]["code"])

    def test_list_pdf(self):
        import pymupdf
        _, _, m = model_of()
        data = X.list_pdf(m["rows"] * 30, {"file_name": "样例.dwg"})
        with pymupdf.open("pdf", data) as pdf:
            self.assertGreater(pdf.page_count, 1)
            self.assertIn("AI 可能会犯错", pdf[pdf.page_count - 1].get_text())

    def test_suggest_text(self):
        self.assertEqual(X._suggest_text({"available": False, "reason": "需调整布局，未给出图形建议"}), "无：需调整布局，未给出图形建议")
        self.assertEqual(X._suggest_text({"available": True, "schemes": [{"no": 1, "summary": "向左加宽 100 mm"}]}), "有：向左加宽 100 mm")


def login(c, name="批注"):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        drawing_api.init()

    def setUp(self):
        self.client = TestClient(app)
        self.code = login(self.client)
        self.patch = mock.patch.object(drawing_api, "run_in_child", side_effect=lambda p, pr, w, t, plan_ai=False: fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc))
        self.patch.start()
        r = self.client.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")}, data={"stair_type": "不确定"})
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

    def test_annotations_and_base(self):
        a = self.ann()
        self.assertEqual(a["disclaimer"], "AI 可能会犯错，结果仅供参考。")
        self.assertTrue(a["pages"])
        r = self.client.get(a["pages"][0]["base_url"])
        self.assertEqual(r.status_code, 200)
        self.assertIn("<svg", r.text)
        self.assertTrue(r.text.rstrip().endswith("</svg>"))

    def test_downloads(self):
        a = self.ann()
        for name, url in a["downloads"].items():
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, name)
            self.assertGreater(len(r.content), 100, name)
            self.assertIn("filename*=UTF-8", r.headers["content-disposition"])
        self.assertEqual(self.client.get(f"/api/drawing/check/{self.tid}/export/nope.exe").status_code, 404)

    def test_other_user_cannot_read(self):
        other = TestClient(app)
        login(other, "别人")
        self.assertEqual(other.get(f"/api/drawing/check/{self.tid}/annotations").status_code, 404)
        self.assertEqual(other.get(f"/api/drawing/check/{self.tid}/export/annotations.dxf").status_code, 404)
        self.assertEqual(other.post(f"/api/drawing/check/{self.tid}/items/x/feedback", json={"rule_id": "R4", "value": "resolved"}).status_code, 404)

    def test_expired_410(self):
        import shutil
        a = self.ann()
        shutil.rmtree(drawing_api._task_dir(self.tid))
        self.assertEqual(self.client.get(f"/api/drawing/check/{self.tid}/annotations").status_code, 410)
        self.assertEqual(self.client.get(a["downloads"]["annotations.pdf"]).status_code, 410)

    def _send(self, row, value, note=""):
        return self.client.post(f"/api/drawing/check/{self.tid}/items/{row['object_id']}/feedback", json={"rule_id": row["rule_id"], "nth": row["nth"], "value": value, "note": note})

    def test_feedback_last_wins_and_history(self):
        row = self.ann()["rows"][0]
        self.assertEqual(self._send(row, "resolved").status_code, 200)
        r = self._send(row, "disagree", "我认为没问题")
        self.assertEqual(r.status_code, 200, r.text)
        a = self.ann()
        got = next(x for x in a["rows"] if x["key"] == row["key"])
        self.assertEqual(got["feedback"]["value"], "disagree")
        self.assertEqual(got["feedback"]["note"], "我认为没问题")
        self.assertEqual(a["feedback_counts"], {"resolved": 0, "unresolved": 0, "disagree": 1, "noted": 0})
        with store._lock, store._conn() as c:
            n = c.execute("SELECT COUNT(*) n FROM drawing_item_feedback WHERE task_id=? AND item_key=?", (self.tid, row["key"])).fetchone()["n"]
        self.assertEqual(n, 2)

    def test_feedback_validation(self):
        row = self.ann()["rows"][0]
        self.assertEqual(self._send(row, "nonsense").status_code, 422)
        self.assertEqual(self.client.post(f"/api/drawing/check/{self.tid}/items/没有这个/feedback", json={"rule_id": "R4", "value": "resolved"}).status_code, 404)

    def test_export_contains_feedback(self):
        row = self.ann()["rows"][0]
        self._send(row, "unresolved")
        r = self.client.get(f"/api/drawing/check/{self.tid}/export/checklist.xlsx")
        ws = load_workbook(io.BytesIO(r.content)).active
        self.assertIn("未解决", [c.value for c in ws[4]])

    def test_feedback_stats_separate(self):
        from agent import admin_stats
        row = self.ann()["rows"][0]
        self._send(row, "disagree")
        d = admin_stats.drawing_overview(0)
        self.assertGreaterEqual(d["item_feedback"]["disagree"], 1)
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) n FROM resolutions WHERE session_id=?", (self.tid,)).fetchone()["n"], 0)

    def test_recheck_keeps_same_clears_changed(self):
        rows = self.ann()["rows"]
        same = next(r for r in rows if r["rule_id"] == "R4" and r["status"] == "问题")
        self._send(same, "resolved")
        fake = {"key": "R9|gone|1", "rule_id": "R9", "object_id": "gone", "nth": 1}
        with store._lock, store._conn() as c:
            c.execute("INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at) VALUES (?,?,?,?,?,?)", (self.tid, fake["key"], "disagree", "", 0, time.time()))
        r = self.client.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"building_height_m": 20}})
        self.assertEqual(r.status_code, 200, r.text)
        fb = drawing_api.feedback_map(self.tid)
        self.assertEqual(fb[same["key"]]["value"], "resolved")     # 结论未变：保留
        self.assertNotIn(fake["key"], fb)                          # 结论变化或消失：清空
        with store._lock, store._conn() as c:
            rows2 = c.execute("SELECT value FROM drawing_item_feedback WHERE task_id=? AND item_key=? ORDER BY id", (self.tid, fake["key"])).fetchall()
        self.assertEqual([x["value"] for x in rows2], ["disagree", None])   # 历史保留

    def test_cleanup_removes_feedback_keeps_counts(self):
        row = self.ann()["rows"][0]
        self._send(row, "disagree")
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 10 * 24 * 3600, self.tid))
        drawing_api.cleanup()
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) n FROM drawing_item_feedback WHERE task_id=?", (self.tid,)).fetchone()["n"], 0)
            self.assertIn('"disagree": 1', c.execute("SELECT feedback_counts_json j FROM drawing_tasks WHERE task_id=?", (self.tid,)).fetchone()["j"])


class TestAiSwitch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        drawing_api.init()

    def _upload(self, client, env, **data):
        seen = {}

        def child(p, pr, w, t, plan_ai=False):
            seen["plan_ai"] = plan_ai
            seen["timeout"] = t
            return fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc)
        with mock.patch.dict(os.environ, env), mock.patch.object(drawing_api, "run_in_child", side_effect=child), \
                mock.patch("drawing.revise.explain.call_model", side_effect=AssertionError("不得调用模型")) as cm:
            r = client.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")}, data=data)
            self.assertEqual(r.status_code, 200, r.text)
            tid = r.json()["task_id"]
            for _ in range(200):
                t = client.get(f"/api/drawing/check/{tid}").json()
                if t["status"] == "done":
                    break
                time.sleep(0.05)
        return t, seen, cm

    def test_user_off_sends_nothing(self):
        c = TestClient(app)
        login(c, "关AI")
        t, seen, cm = self._upload(c, {"DRAWING_PLAN_AI": "1", "DRAWING_EXPLAIN_AI": "1"}, plan_ai="0")
        self.assertFalse(seen["plan_ai"])
        self.assertFalse(t["plan_ai"])
        cm.assert_not_called()
        self.assertFalse(t["result"]["explain"]["enabled"])
        self.assertEqual(t["result"]["rules"][3]["id"], "R4")

    def test_user_on(self):
        c = TestClient(app)
        login(c, "开AI")
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fake_call(batch, timeout):
                calls.append(len(batch))
                return {k: "说明文字" for k, _ in batch}
            with mock.patch("drawing.revise.explain._cache_dir", return_value=Path(tmp)), mock.patch.object(explain, "call_model", side_effect=fake_call):
                seen = {}

                def child(p, pr, w, t, plan_ai=False):
                    seen.update(plan_ai=plan_ai, timeout=t)
                    return fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc)
                with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "1", "DRAWING_EXPLAIN_AI": "1", "DRAWING_TIMEOUT_S": "100", "DRAWING_PLAN_AI_TIMEOUT_S": "50"}), mock.patch.object(drawing_api, "run_in_child", side_effect=child):
                    r = c.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")})
                    tid = r.json()["task_id"]
                    for _ in range(400):          # V0.4.1：先出结果，通俗说明在后台补出，等到不是"生成中"
                        t = c.get(f"/api/drawing/check/{tid}").json()
                        if t["status"] == "done" and t["result"]["explain"]["status"] != "生成中":
                            break
                        time.sleep(0.05)
        self.assertTrue(seen["plan_ai"])
        self.assertEqual(seen["timeout"], 150)
        self.assertTrue(calls)
        self.assertTrue(t["plan_ai"])
        lines = [i["anno"]["line2_source"] for ru in t["result"]["rules"] for i in ru["items"] if i.get("anno")]
        self.assertIn("AI", lines)

    def test_server_off_hides_switch(self):
        c = TestClient(app)
        login(c, "服务器关")
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "0"}):
            r = c.get("/api/drawing/rules").json()
            self.assertFalse(r["plan_ai"]["available"])
            self.assertIn("不发送给第三方", r["privacy"])
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "1"}):
            os.environ.pop("DRAWING_EXPLAIN_LLM", None)          # 默认：通俗说明用 DeepSeek（11/14）
            r = c.get("/api/drawing/rules").json()
            self.assertTrue(r["plan_ai"]["available"])
            self.assertEqual(r["plan_ai"]["help"], "开启后会把房间局部截图发送给智谱 GLM 识别房间类别，并把房间名称、尺寸等检查信息发送给 DeepSeek 生成说明")
            self.assertIn("局部截图发送给智谱 GLM", r["privacy"])
            self.assertIn("发送给 DeepSeek 生成通俗说明", r["privacy"])
            self.assertNotIn("不发送给第三方", r["privacy"])
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "1", "DRAWING_EXPLAIN_LLM": "glm"}):
            r = c.get("/api/drawing/rules").json()      # 说明改回 GLM 时，文字与改动前逐字相同
            self.assertEqual(r["plan_ai"]["help"], "开启后会把房间局部截图，以及房间名称、尺寸等检查信息发送给智谱 GLM，用于识别房间类别和生成说明")
            self.assertIn("发送给智谱 GLM 生成通俗说明", r["privacy"])


class TestAiDegrade(unittest.TestCase):
    def _model(self):
        return {"views": [{"status": "可处理", "rooms": [{"id": "V01-R001", "name": None, "name_status": "未识别", "outline": [[0, 0], [1000, 0], [1000, 1000], [0, 1000]]}]}]}

    def test_render_failure_falls_back(self):
        from drawing.plan.ai import assist
        sc = mock.MagicMock()
        sc.polys = {"P-V01-R001": object()}
        sc.render_svg.return_value = {"mm_per_px": 15}
        with mock.patch("drawing.plan.ai.scene.Scene", return_value=sc), mock.patch("drawing.plan.ai.scene.svg_to_png", side_effect=RuntimeError("坏了")):
            res, info = assist.classify("x.dwg", self._model(), rr=object(), drawings=[])
        self.assertEqual(res, {})
        self.assertIn("渲染失败", info["status"])

    def test_exception_falls_back(self):
        from drawing.plan.ai import assist
        with mock.patch("drawing.plan.ai.scene.Scene", side_effect=ValueError("坏了")):
            res, info = assist.classify("x.dwg", self._model())
        self.assertEqual(res, {})
        self.assertIn("退回只用规则", info["status"])

    def test_timeout_falls_back(self):
        from drawing.plan.ai import assist
        sc = mock.MagicMock()
        sc.polys = {"P-V01-R001": object()}
        sc.render_svg.return_value = {"mm_per_px": 15}

        def fake_png(pairs):
            for _, b in pairs:
                Path(b).write_bytes(b"x")
        with mock.patch("drawing.plan.ai.scene.Scene", return_value=sc), mock.patch("drawing.plan.ai.scene.svg_to_png", side_effect=fake_png):
            res, info = assist.classify("x.dwg", self._model(), deadline=time.time() - 1)
        self.assertEqual(res, {})
        self.assertIn("超时", info["status"])

    def test_note(self):
        self.assertFalse(plan_ai_note({"plan": {"ai": {"enabled": False, "status": "关闭"}}})["used"])
        self.assertTrue(plan_ai_note({"plan": {"ai": {"enabled": True, "status": "完成", "rooms": 3}}})["used"])
        n = plan_ai_note({"plan": {"ai": {"enabled": True, "status": "超时（超过 120 秒），退回只用规则"}}})
        self.assertFalse(n["used"])
        self.assertIn("只用规则", n["note"])

    def test_svg_to_png_no_browser(self):
        from drawing.plan.ai.scene import svg_to_png
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.svg", Path(d) / "a.png"
            a.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64"><rect width="64" height="64" fill="#fff"/><text x="4" y="30" font-size="12">卧室</text></svg>', encoding="utf-8")
            svg_to_png([(a, b)])
            self.assertTrue(b.read_bytes().startswith(b"\x89PNG"))

    def test_scene_reuses_read(self):
        from drawing.dxfmodel import read_result_from_ezdxf
        from drawing.plan.ai.scene import Scene
        from drawing.plan.model import build_plan
        rr = read_result_from_ezdxf(doc())
        m, dr = build_plan(None, "P", rr=rr)
        with mock.patch("drawing.plan.ai.scene.read_dwg", side_effect=AssertionError("不应重复读图")), mock.patch("drawing.plan.ai.scene.build_plan", side_effect=AssertionError("不应重建平面模型")):
            sc = Scene(None, "P", rr=rr, model=m, drawings=dr)
        self.assertTrue(sc.polys)


if __name__ == "__main__":
    unittest.main()
