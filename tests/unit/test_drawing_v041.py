# -*- coding: utf-8 -*-
"""V0.4.1：只有 AI 判断的房间按可能类别集合判定、公共交通空间不送 AI、通俗说明后台补出（含超时与导出时未完成）、
修改建议的移动距离加误差带（照建议修改后重新判定为"未发现问题"）、批注第一行写不满足的项、说明中的坐标方向词校对。

模型调用一律用替身：AI 辅助识别的结果直接写进读图明细（与 drawing/plan/integrate.py 合成后的字段相同），通俗说明用 caller / call_model 替身。
运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_v041 -v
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
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_v041.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.plan.ai import assist  # noqa: E402
from drawing.revise import annotate, explain, export as X, suggest  # noqa: E402
from drawing.rules import r_rooms, run_rules  # noqa: E402
from drawing.rules.common import Premise  # noqa: E402
from drawing.worker import judge  # noqa: E402
from tests.unit.drawing_fixtures.builder import apartment, fake_run_in_child, run  # noqa: E402

P = {"stair_type": "不确定", "project": "新建", "urban": True, "building_type": "住宅"}
DWG = b"AC1018" + b"\0" * 200


def items(res, rid):
    return next(r for r in res["rules"] if r["id"] == rid)["items"]


def ai_room(a, pick, category, cands=None):
    """把读图明细中的一间房改成"只有 AI 判断"（与 AI 合成后的字段一致）：pick(room) 选中，category 为 AI 类别，cands 为规则候选。"""
    for v in a["plan"]["views"]:
        for r in v["rooms"]:
            if pick(r):
                r.update(name=None, names=[], name_status="AI 推测", category=category, categories=[], confidence="中",
                         confidence_basis="只有 AI 判断", rule_candidates=list(cands or []))
                for d in v["doors"]:
                    for sd in d["sides"]:
                        if sd.get("room") == r["id"]:
                            sd.update(name=None, names=[], category=category, categories=[], confidence="中")
                return r
    raise AssertionError("没有选中房间")


def judged(a):
    return run_rules(json.loads(json.dumps(a, default=str)), Premise(**P))


def at(x, y):
    """选中轮廓包含点 (x, y) 的房间。"""
    from shapely.geometry import Point, Polygon
    return lambda r: Polygon(r["outline"]).contains(Point(x, y))


# ---------------------------------------------------------------- 第一步
class TestCandidates(unittest.TestCase):
    def test_set(self):
        self.assertEqual(r_rooms.candidates({"category": "卫生间"}), ["卫生间", None])
        self.assertEqual(r_rooms.candidates({"category": "卧室", "rule_candidates": ["卧室", "起居室/客厅"]}), ["卧室", "起居室"])
        self.assertEqual(r_rooms.candidates({"category": "储物间", "rule_candidates": ["卧室"]}), ["其他", "卧室"])

    def test_over_candidates(self):
        self.assertEqual(r_rooms.over_candidates(["卧室", "起居室"], lambda c: "未发现问题")[0], "未发现问题")
        self.assertEqual(r_rooms.over_candidates(["卧室", "其他"], lambda c: None if c == "其他" else "未发现问题")[0], "未发现问题")
        self.assertEqual(r_rooms.over_candidates(["卧室", None], lambda c: "未发现问题")[0], "需核对")
        self.assertEqual(r_rooms.over_candidates(["卧室", "起居室"], lambda c: "建议" if c == "起居室" else "未发现问题")[0], "需核对")


class TestAiOnlyRules(unittest.TestCase):
    """起居室 (0,0)–(4000,4000) 右侧叠放房间；右侧的房间改为只有 AI 判断。"""

    def _plan(self, w, h, name="卧室"):
        rooms = [("起居室", (0, 0, 4000, 4000)), (name, (4000, 0, 4000 + w, h))]
        a, _ = run(apartment(rooms, [(2000, 0, 1000, "h"), (4000, h / 2, 900, "v")]))
        return a

    def test_r8_unknown_in_set(self):
        # AI 判为卫生间，规则没有候选：原来 5.04 m² ≥ 2.5 m² 判未发现问题，现在含"未知"判需核对
        a = self._plan(2000, 3000, "卫生间")
        ai_room(a, at(5000, 1500), "卫生间")
        it = next(i for i in items(judged(a), "R8") if i.get("ai_only"))
        self.assertEqual(it["status"], "需核对", it["finding"])
        self.assertIn("规则没有候选类别", it["finding"])
        self.assertEqual(it["candidates"], [["卫生间", "未知"]])

    def test_r8_all_agree(self):
        # AI 卧室、规则候选卧室 / 起居室：14.44 m² 两类都满足 → 未发现问题，注明按可能的类别分别判断
        a = self._plan(4000, 4000)
        ai_room(a, at(6000, 2000), "卧室", ["卧室", "起居室/客厅"])
        it = next(i for i in items(judged(a), "R8") if i.get("ai_only"))
        self.assertEqual(it["status"], "未发现问题", it["finding"])
        self.assertIn(r_rooms.AI_ONLY_OK, it["finding"])

    def test_r8_disagree(self):
        # 7.84 m²：按卧室满足，按起居室低于推荐值 10 m² → 需核对
        a = self._plan(3000, 3000)
        ai_room(a, at(5500, 1500), "卧室", ["卧室", "起居室/客厅"])
        it = next(i for i in items(judged(a), "R8") if i.get("ai_only"))
        self.assertEqual(it["status"], "需核对", it["finding"])
        self.assertIn("起居室 → 建议", it["finding"])

    def test_r9_and_r10(self):
        a = self._plan(4000, 4000)
        ai_room(a, at(6000, 2000), "卧室")
        res = judged(a)
        r9 = next(i for i in items(res, "R9") if i.get("ai_only"))
        self.assertEqual(r9["status"], "需核对", r9["finding"])
        for it in items(res, "R10"):
            if it.get("ai_only"):
                self.assertNotEqual(it["status"], "未发现问题", it["finding"])

    def test_r11_unknown_side(self):
        # 卫生间门开向一间只有 AI 判断的"卧室"：原来判未发现问题（门不开向厨房或起居室），对方可能是起居室，现在需核对
        rooms = [("卫生间", (0, 0, 2000, 2000)), ("卧室", (2000, 0, 6000, 4000)), ("起居室", (6000, 0, 10000, 4000))]
        a, _ = run(apartment(rooms, [(2000, 1000, 800, "v"), (6000, 2000, 900, "v"), (8000, 0, 1000, "h")]))
        ai_room(a, at(4000, 2000), "卧室")
        its = [i for i in items(judged(a), "R11") if i.get("ai_only")]
        self.assertTrue(its)
        self.assertEqual(its[0]["status"], "需核对", its[0]["finding"])

    def test_high_confidence_unchanged(self):
        # 名称确定的房间不受影响
        a = self._plan(4000, 4000)
        res = judged(a)
        self.assertFalse(any(i.get("ai_only") for r in res["rules"] for i in r["items"]))


class TestAiEvidence(unittest.TestCase):
    """V0.4.1 修订（第 88 条）：只有 AI 判断的房间，图上有与类别对应的佐证时可信度高、正常判定，说明注明"房间类别为 AI 推断"。"""

    def _plan(self, w, h, name):
        rooms = [("起居室", (0, 0, 4000, 4000)), (name, (4000, 0, 4000 + w, h))]
        a, _ = run(apartment(rooms, [(2000, 0, 1000, "h"), (4000, h / 2, 900, "v")]))
        return a

    def test_bathroom_with_toilet(self):
        a = self._plan(2000, 3000, "卫生间")
        r = ai_room(a, at(5000, 1500), "卫生间")
        r["blocks"] = [["坐便器", 400, 700]]
        res = judged(a)
        it = next(i for i in items(res, "R8") if i.get("ai_inferred"))
        self.assertEqual(it["status"], "未发现问题", it["finding"])
        self.assertIn("房间类别为 AI 推断", it["finding"])
        self.assertEqual(it["confidence"], "高")
        self.assertFalse(it.get("ai_only"))
        r11 = [i for i in items(res, "R11") if i.get("ai_inferred")]
        self.assertTrue(r11 and all("房间类别为 AI 推断" in i["finding"] for i in r11))

    def test_bedroom_with_bed(self):
        a = self._plan(4000, 4000, "卧室")
        r = ai_room(a, at(6000, 2000), "卧室")
        r["blocks"] = [["双人床", 1500, 2000]]
        res = judged(a)
        for rid in ("R8", "R9"):
            it = next(i for i in items(res, rid) if i.get("ai_inferred"))
            self.assertEqual(it["status"], "未发现问题", it["finding"])
            self.assertIn("佐证：床块 双人床", it["finding"])

    def test_kitchen_with_sink_label(self):
        a = self._plan(2000, 3000, "厨房")
        r = ai_room(a, at(5000, 1500), "厨房")
        r["labels"] = ["水池"]
        it = next(i for i in items(judged(a), "R8") if i.get("ai_inferred"))
        self.assertEqual(it["status"], "未发现问题", it["finding"])
        self.assertEqual(it["ai_evidence"], [["标注 水池"]])

    def test_evidence_must_match_category(self):
        # AI 判卧室但图上只有便器：不算佐证，维持按可能类别集合（需核对）
        a = self._plan(4000, 4000, "卧室")
        r = ai_room(a, at(6000, 2000), "卧室")
        r["blocks"] = [["坐便器", 400, 700]]
        it = next(i for i in items(judged(a), "R8") if i.get("ai_only"))
        self.assertEqual(it["status"], "需核对", it["finding"])
        self.assertFalse(it.get("ai_inferred"))

    def test_fail_not_capped(self):
        # 有佐证时可信度高：卧室 3.92 m² < 5 m² 判问题（不再封顶为需核对）
        a = self._plan(2000, 2000, "卧室")
        r = ai_room(a, at(5000, 1000), "卧室")
        r["labels"] = ["2000×1500"]
        it = next(i for i in items(judged(a), "R8") if i.get("ai_inferred"))
        self.assertEqual(it["status"], "问题", it["finding"])


# ---------------------------------------------------------------- 第二步
class TestPublicOneWay(unittest.TestCase):
    """V0.4.1 修订（第 87 条）：公共交通空间送 AI，但只单向使用。"""

    def test_combine_public(self):
        ok = {"status": "正常", "category": "公共走道", "confidence": "高"}
        self.assertEqual(assist.combine_public("推测", "公共走道", ok)[0], "推测（可信度高）")
        self.assertIsNone(assist.combine_public("推测", "公共走道", {"status": "正常", "category": "套内过道", "confidence": "高"}))
        self.assertIsNone(assist.combine_public("未识别", None, ok))
        self.assertIsNone(assist.combine_public("推测", "公共走道", {"status": "调用失败"}))
        self.assertIsNone(assist.combine_public("推测", "公共走道", {"status": "正常", "category": "不确定"}))


class TestPublicNotSent(unittest.TestCase):
    def test_public_rooms(self):
        view = {"rooms": [{"id": "A", "name": "公共走道", "name_status": "推测", "area_m2": 12, "doors": ["d1", "d2"]},
                          {"id": "B", "name": None, "name_status": "未识别", "area_m2": 8, "doors": ["d1"]},
                          {"id": "C", "name": "前室", "name_status": "推测", "area_m2": 6, "doors": []}],
                "units": [{"id": "U01", "rooms": ["B"]}], "doors": [{"id": "d1", "sides": [{"room": "A"}, {"room": "B"}]}]}
        self.assertEqual(assist.public_rooms(view), {"A", "C"})

    def test_classify_sends_public(self):
        model = {"views": [{"status": "可处理", "units": [{"id": "U01", "rooms": ["B"]}], "doors": [],
                            "rooms": [{"id": "A", "name": "公共走道", "name_status": "推测", "area_m2": 12, "doors": []},
                                      {"id": "B", "name": None, "name_status": "未识别", "area_m2": 8, "doors": []}]}]}
        with mock.patch("drawing.plan.ai.scene.Scene", side_effect=RuntimeError("不渲染")):
            out, info = assist.classify("x.dwg", model)
        self.assertEqual(out, {})
        self.assertEqual((info["rooms"], info["public_rooms"]), (2, 1))


# ---------------------------------------------------------------- 第三步
def result_with(its):
    res = {"rules": [{"id": "R8", "name": "房间使用面积", "items": its}]}
    annotate.attach_annotations(res)
    return res


def fail_item(oid, area="4.60"):
    return {"item": f"卧室 {area} m²", "status": "问题", "finding": f"卧室使用面积：{area} m² < 5 m²", "clause": {"standard_code": "GB 55038", "clause_id": "4.1.1"},
            "location": {"rooms": "卧室"}, "object_id": oid, "category": "卧室", "area_m2": float(area)}


class TestExplainLater(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_CACHE": self.tmp, "DRAWING_EXPLAIN_AI": "1", "DRAWING_EXPLAIN_TIMEOUT_S": "2"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cached_only_then_generate(self):
        def no_call(batch, timeout):
            raise AssertionError("先出结果时不得调用模型")
        res = result_with([fail_item("a")])
        explain.attach(res, "dwg1", caller=no_call, cached_only=True)
        a = res["rules"][0]["items"][0]["anno"]
        self.assertEqual((res["explain"]["status"], res["explain"]["pending"]), ("生成中", 1))
        self.assertEqual(a["line2_source"], "模板")
        explain.attach(res, "dwg1", caller=lambda b, t: {k: "卧室比规范要求小 0.4 平方米" for k, _ in b})
        self.assertEqual(res["explain"]["status"], "已完成")
        self.assertEqual(res["rules"][0]["items"][0]["anno"]["line2_source"], "AI")
        res2 = result_with([fail_item("a")])                        # 同一内容第二次：缓存命中，直接完成
        explain.attach(res2, "dwg1", caller=no_call, cached_only=True)
        self.assertEqual(res2["explain"]["status"], "已完成")

    def test_cached_text_reverified(self):
        # V0.4 时缓存过、含"向下"的说明：按新校对规则不通过，退回模板
        res = result_with([fail_item("a")])
        explain.attach(res, "dwg1", caller=lambda b, t: {k: "卧室比规范要求小 0.4 平方米" for k, _ in b})
        k = next(iter(explain._cache_dir().glob("*/*.json"))).stem
        explain._cache_put(k, {"text": "卧室小了 0.4 平方米，把墙向下移动", "reason": ""})
        res2 = result_with([fail_item("a")])
        explain.attach(res2, "dwg1", caller=lambda b, t: self.fail("不应再调用"), cached_only=True)
        a = res2["rules"][0]["items"][0]["anno"]
        self.assertEqual(a["line2_source"], "模板")
        self.assertIn("坐标方向词", a["line2_reason"])

    def test_timeout_fallback(self):
        def slow(batch, timeout):
            time.sleep(5)
            return {}
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_TIMEOUT_S": "0.5"}):
            res = result_with([fail_item("a")])
            explain.attach(res, "dwg1", caller=slow)
        self.assertEqual(res["explain"]["status"], "已退回模板")


def login(c, name):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


def doc():
    return apartment([("起居室", (0, 0, 4000, 6000)), ("卧室", (4000, 0, 8000, 6000))], [(4000, 1500, 700, "v"), (2000, 0, 1000, "h")])


class TestExplainApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        drawing_api.init()

    def _upload(self, c, caller, extra_env=None):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {"DRAWING_PLAN_AI": "1", "DRAWING_EXPLAIN_AI": "1", "DRAWING_EXPLAIN_CACHE": tmp, **(extra_env or {})}
        patches = [mock.patch.dict(os.environ, env), mock.patch.object(explain, "call_model", side_effect=caller),
                   mock.patch.object(drawing_api, "run_in_child", side_effect=lambda p, pr, w, t, plan_ai=False: fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        r = c.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["task_id"]

    def _wait(self, c, tid, until):
        for _ in range(400):
            t = c.get(f"/api/drawing/check/{tid}").json()
            if until(t):
                return t
            time.sleep(0.05)
        self.fail(f"等待超时：{t.get('status')} {((t.get('result') or {}).get('explain') or {}).get('status')}")

    def test_result_first_then_explain(self):
        c = TestClient(app)
        login(c, "后补说明")
        gate = __import__("threading").Event()

        def caller(batch, timeout):
            gate.wait(5)                              # 说明生成被挡住时，结果已经可以读到
            return {k: "门比规范要求窄，请加宽" for k, _ in batch}
        tid = self._upload(c, caller)
        t = self._wait(c, tid, lambda t: t["status"] == "done")
        self.assertEqual(t["result"]["explain"]["status"], "生成中")
        lines = {i["anno"]["line2_source"] for r in t["result"]["rules"] for i in r["items"] if i.get("anno")}
        self.assertEqual(lines, {"模板"})
        # 导出：说明未完成时注明部分说明为模板文字
        xl = c.get(f"/api/drawing/check/{tid}/export/checklist.xlsx")
        self.assertEqual(xl.status_code, 200)
        from io import BytesIO

        from openpyxl import load_workbook
        self.assertIn(X.PARTIAL_NOTE, load_workbook(BytesIO(xl.content)).active["A2"].value)
        dxf = c.get(f"/api/drawing/check/{tid}/export/annotations.dxf")
        self.assertIn(X.PARTIAL_NOTE, dxf.content.decode("utf-8"))
        ann = c.get(f"/api/drawing/check/{tid}/annotations").json()
        self.assertEqual(ann["explain"]["status"], "生成中")
        gate.set()
        t = self._wait(c, tid, lambda t: t["result"]["explain"]["status"] != "生成中")
        self.assertEqual(t["result"]["explain"]["status"], "已完成")
        self.assertIn("AI", {i["anno"]["line2_source"] for r in t["result"]["rules"] for i in r["items"] if i.get("anno")})
        dxf = c.get(f"/api/drawing/check/{tid}/export/annotations.dxf")
        self.assertNotIn(X.PARTIAL_NOTE, dxf.content.decode("utf-8"))

    def test_timeout_falls_back(self):
        c = TestClient(app)
        login(c, "说明超时")

        def slow(batch, timeout):
            time.sleep(3)
            return {}
        tid = self._upload(c, slow, {"DRAWING_EXPLAIN_TIMEOUT_S": "0.3"})
        t = self._wait(c, tid, lambda t: t["status"] == "done" and t["result"]["explain"]["status"] != "生成中")
        self.assertEqual(t["result"]["explain"]["status"], "已退回模板")

    def test_interrupted_settles(self):
        # 服务重启后（后台没有在生成），读取时"生成中"改为已退回模板，前端不会一直等
        res = {"explain": {"status": "生成中", "pending": 3}}
        with mock.patch.object(drawing_api, "_write_version_result") as w:
            out = drawing_api._explain_settle("不存在的任务", 0, res)
        self.assertEqual(out["explain"]["status"], "已退回模板")
        self.assertEqual(out["explain"]["detail"], drawing_api.EXPLAIN_INTERRUPTED)
        w.assert_called_once()


# ---------------------------------------------------------------- 第四步
def result_of(d):
    a, _ = run(d)
    return judge(json.dumps(a, ensure_ascii=False, default=str), P)[0]


class TestToleranceInMove(unittest.TestCase):
    def test_r9_after_move_passes(self):
        # 卧室短边 1.40 m：建议 1.80 − 1.40 + 0.02 → 430 mm；照建议把与起居室之间的墙移动后，R9 为未发现问题
        rooms = [("卧室", (0, 0, 1600, 5200)), ("起居室", (1600, 0, 7000, 5200))]
        doors = [(1600, 2600, 900, "v"), (4000, 0, 1000, "h")]
        res = result_of(apartment(rooms, doors))
        it = next(i for i in items(res, "R9") if i["status"] == "问题")
        mv = it["suggestion"]["schemes"][0]["distance_mm"]
        self.assertEqual(mv, 430)
        x = 1600 + mv
        res2 = result_of(apartment([("卧室", (0, 0, x, 5200)), ("起居室", (x, 0, 7000, 5200))], [(x, 2600, 900, "v"), (4000, 0, 1000, "h")]))
        self.assertEqual(next(i for i in items(res2, "R9") if i["item"].startswith("卧室"))["status"], "未发现问题")

    def test_r8_after_move_passes(self):
        # 卧室 1.8 × 2.2 = 3.96 m²：只能移与起居室之间的墙；照建议移动后 R8 为未发现问题（面积越过误差带）
        rooms = [("卧室", (0, 0, 2000, 2400)), ("起居室", (2000, 0, 9000, 2400))]
        doors = [(2000, 1200, 900, "v"), (4000, 0, 1000, "h")]
        res = result_of(apartment(rooms, doors))
        it = next(i for i in items(res, "R8") if i["item"].startswith("卧室") and i["status"] == "问题")
        s = it["suggestion"]
        self.assertTrue(s["available"], s)
        mv = s["schemes"][0]["distance_mm"]
        self.assertGreaterEqual(mv, suggest.ceil_mm((5 + r_rooms.tol(5) - 3.96) / 2.2 * 1000))
        x = 2000 + mv
        res2 = result_of(apartment([("卧室", (0, 0, x, 2400)), ("起居室", (x, 0, 9000, 2400))], [(x, 1200, 900, "v"), (4000, 0, 1000, "h")]))
        self.assertEqual(next(i for i in items(res2, "R8") if i["item"].startswith("卧室"))["status"], "未发现问题")

    def test_tol_len(self):
        self.assertEqual(suggest.ceil_mm(suggest.tol_len_mm(100, 20)), 130)
        self.assertEqual(suggest.ceil_mm(suggest.tol_len_mm(95, 20)), 120)

    def test_pier_default(self):
        self.assertEqual(suggest.CFG["door"]["min_pier_mm"], 100)


class TestLineOne(unittest.TestCase):
    def test_unmet_item(self):
        it = {"status": "问题", "finding": "合用前室使用面积 11.00 m² ≥ 6 m²；短边 2.00 m < 2.4 m", "item": "合用前室"}
        self.assertEqual(annotate.core_text(it), "短边 2.00 m < 2.4 m")

    def test_two_unmet(self):
        it = {"status": "问题", "finding": "合用前室使用面积 5.00 m² < 6 m²；短边 2.00 m < 2.4 m", "item": "合用前室"}
        self.assertEqual(annotate.core_text(it), "合用前室使用面积 5.00 m² < 6 m²；短边 2.00 m < 2.4 m")

    def test_fallback_first(self):
        it = {"status": "建议", "finding": "卧室门 760 mm < 900 mm（推荐值）", "item": "门"}
        self.assertEqual(annotate.core_text(it), "卧室门 760 mm < 900 mm（推荐值）")


class TestDirectionWords(unittest.TestCase):
    E = {"rule": "R4 门宽", "status": "问题", "object": "卧室门", "finding": "卧室门 700 mm < 800 mm", "value": "700 mm", "limit": "800 mm", "diff": "100 mm",
         "suggestion": [{"direction": "向门轴一侧", "distance_mm": 100, "summary": "向门轴一侧加宽 100 mm"}]}

    def test_rejected(self):
        for t in ("建议向下方向加宽 100 毫米", "向右加宽 100 毫米", "把左侧墙垛加宽 100 毫米", "门上方加宽 100 毫米"):
            self.assertIn("坐标方向词", explain.verify(t, self.E) or "", t)

    def test_allowed(self):
        for t in ("卧室门比规范要求窄 100 毫米，建议向门轴一侧加宽 100 毫米", "门宽应在 800 毫米以上", "按以下方式调整：向卧室一侧加宽 100 毫米"):
            self.assertIsNone(explain.verify(t, self.E), t)

    def test_suggestions_have_no_coordinate_words(self):
        rooms = [("卧室", (0, 0, 2000, 2400)), ("起居室", (2000, 0, 7000, 2400))]
        res = result_of(apartment(rooms, [(2000, 1200, 700, "v"), (4000, 0, 1000, "h")]))
        for r in res["rules"]:
            for i in r["items"]:
                for sc in (i.get("suggestion") or {}).get("schemes") or []:
                    for k in ("direction", "summary"):
                        self.assertIsNone(explain._COORD_DIR.search(sc[k]), sc[k])
                if i.get("anno"):
                    self.assertIsNone(explain._COORD_DIR.search(i["anno"]["line2_template"]), i["anno"]["line2_template"])


if __name__ == "__main__":
    unittest.main()
