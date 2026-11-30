# -*- coding: utf-8 -*-
"""V0.4 第二步：AI 通俗说明的代码校对（数字换算、条文号、规范名称、时效、需核对不给修改建议）、退回模板、缓存与超时。模型调用一律用替身。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_explain -v
"""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from drawing.revise import annotate, explain


def no_model(*a, **k):
    raise AssertionError("单元测试不得调用真实模型")


E_R8 = {"rule": "R8 房间使用面积", "status": "问题", "object": "卧室", "finding": "卧室使用面积：4.60 m² < 5 m²", "clause": "GB 55038 第 4.1.1 条",
        "value": "4.60 m²", "limit": "5.00 m²", "diff": "0.40 m²",
        "suggestion": [{"direction": "向走道一侧（向下）", "distance_mm": 200, "summary": "把与走道之间的墙向走道一侧移动 200 mm"}]}
E_CHECK = {"rule": "R4 门宽", "status": "需核对", "object": "卧室门", "finding": "门块宽 900 mm 与墙洞宽 800 mm 不一致，按两者中较小值判定"}


class TestVerify(unittest.TestCase):
    def test_ok_with_conversion(self):
        self.assertIsNone(explain.verify("这间卧室比规范要求小了约 0.4 平方米，可把与走道之间的墙向走道移动约 20 厘米", E_R8))
        self.assertIsNone(explain.verify("面积差 0.40 m²，墙向走道移 200 mm 或 0.2 米就够", E_R8))
        self.assertIsNone(explain.verify("可把墙移动二十厘米，达到 5 平方米", E_R8))

    def test_number_not_in_input(self):
        self.assertIn("数字", explain.verify("这间卧室小了约 0.7 平方米", E_R8))
        self.assertIn("数字", explain.verify("可把墙移动约 30 厘米", E_R8))
        self.assertIn("数字", explain.verify("可把墙移动三十厘米", E_R8))
        self.assertIn("数字", explain.verify("需要 6 平方米", E_R8))

    def test_unit_matters(self):
        # 200 mm 不能写成 200 米；5 m² 不能写成 5 米
        self.assertIsNotNone(explain.verify("移动 200 米", E_R8))
        self.assertIsNotNone(explain.verify("短边 5 米", E_R8))

    def test_integer_not_rounded(self):
        # 4.60 不能写成 5 以外的整数近似：整数必须精确
        self.assertIn("数字", explain.verify("当前约 4 平方米", E_R8))

    def test_clause_and_code(self):
        self.assertIsNone(explain.verify("依据 GB 55038 第 4.1.1 条，卧室面积不足", E_R8))
        self.assertIn("条文号", explain.verify("依据第 4.1.2 条，卧室面积不足", E_R8))
        self.assertIn("规范编号", explain.verify("依据 GB 50096，卧室面积不足", E_R8))

    def test_name_and_time(self):
        self.assertIn("规范名称", explain.verify("依据《住宅设计规范》，面积不足", E_R8))
        self.assertIn("规范名称", explain.verify("住宅项目规范要求面积更大", E_R8))
        self.assertIsNone(explain.verify("比规范要求小，按规范要求调整", E_R8))
        self.assertIn("时效", explain.verify("按现行要求调整", E_R8))
        self.assertIn("时效", explain.verify("2024 年修订后更严", E_R8))

    def test_need_check_no_fix(self):
        self.assertIsNone(explain.verify("门块比墙洞宽，系统拿不准实际门宽，请核对洞口尺寸", E_CHECK))
        self.assertIn("修改建议", explain.verify("请把门洞加宽", E_CHECK))

    def test_need_check_word_from_input_allowed(self):
        e = {**E_CHECK, "finding": "推测的一侧换成其他房间时可能不满足"}
        self.assertIsNone(explain.verify("门一侧房间是推测的，换成其他房间时结论可能不同，请核对", e))

    def test_compare_low_words(self):
        self.assertEqual(explain._compare("层高 2.90 m，低于 3.00 m"), {"value": "2.90 m", "limit": "3.00 m", "diff": "0.10 m"})
        self.assertEqual(explain._compare("梯段宽 700 mm（x），已小于 750 mm"), None)
        self.assertEqual(explain._compare("门 700 mm < 800 mm"), {"value": "700 mm", "limit": "800 mm", "diff": "100 mm"})

    def test_verdict_words(self):
        self.assertIn("结论", explain.verify("这样就合格了", E_R8))

    def test_length(self):
        self.assertIn("过长", explain.verify("很长" * 60, E_R8))
        self.assertEqual(explain.verify("", E_R8), "说明为空")


def result_with(items):
    res = {"rules": [{"id": "R8", "name": "房间使用面积", "items": items}]}
    annotate.attach_annotations(res)
    return res


def fail_item(oid, area="4.60", name="卧室"):
    return {"item": f"{name} {area} m²", "status": "问题", "finding": f"卧室使用面积：{area} m² < 5 m²", "clause": {"standard_code": "GB 55038", "clause_id": "4.1.1"},
            "location": {"rooms": name}, "object_id": oid, "category": "卧室", "area_m2": float(area)}


class TestAttach(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_CACHE": self.tmp, "DRAWING_EXPLAIN_AI": "1", "DRAWING_EXPLAIN_TIMEOUT_S": "2"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ai_and_same_content_once(self):
        calls = []

        def fake(batch, timeout):
            calls.append(len(batch))
            return {k: "卧室比规范要求小 0.4 平方米，请扩大面积" for k, _ in batch}
        res = result_with([fail_item("a"), fail_item("b")])
        explain.attach(res, "dwg1", caller=fake)
        self.assertEqual(calls, [1])                  # 内容相同只生成一次
        for it in res["rules"][0]["items"]:
            self.assertEqual(it["anno"]["line2_source"], "AI")
            self.assertEqual(it["anno"]["line2"], "卧室比规范要求小 0.4 平方米，请扩大面积")
            self.assertEqual(it["status"], "问题")
        self.assertEqual(res["explain"]["ai"], 2)

    def test_verify_fail_falls_back_and_is_cached(self):
        calls = []

        def fake(batch, timeout):
            calls.append(1)
            return {k: "小了 0.9 平方米" for k, _ in batch}
        res = result_with([fail_item("a")])
        explain.attach(res, "dwg1", caller=fake)
        a = res["rules"][0]["items"][0]["anno"]
        self.assertEqual(a["line2_source"], "模板")
        self.assertIn("尚差 0.40 m²", a["line2"])
        self.assertIn("校对不通过", a["line2_reason"])
        res2 = result_with([fail_item("a")])
        explain.attach(res2, "dwg1", caller=fake)
        self.assertEqual(len(calls), 1)               # 同一内容不再调用
        self.assertEqual(res2["rules"][0]["items"][0]["anno"]["line2"], a["line2"])

    def test_error_falls_back_not_cached(self):
        calls = []

        def fake(batch, timeout):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("网络错误")
            return {k: "卧室比规范要求小 0.4 平方米" for k, _ in batch}
        res = result_with([fail_item("a")])
        explain.attach(res, "dwg1", caller=fake)
        self.assertEqual(res["rules"][0]["items"][0]["anno"]["line2_source"], "模板")
        self.assertIn("调用出错", res["rules"][0]["items"][0]["anno"]["line2_reason"])
        res2 = result_with([fail_item("a")])
        explain.attach(res2, "dwg1", caller=fake)
        self.assertEqual(res2["rules"][0]["items"][0]["anno"]["line2_source"], "AI")

    def test_batches_parallel_partial_kept(self):
        def fake(batch, timeout):
            if batch[0][1]["value"].startswith("4.00"):
                time.sleep(4)               # 第一批卡住，整体超时；其他批的结果保留
                return {}
            return {k: "卧室面积不足" for k, _ in batch}
        items = [fail_item(f"a{i}", f"4.{i:02d}") for i in range(explain.BATCH_SIZE * 2)]
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_TIMEOUT_S": "1.5"}):
            res = result_with(items)
            explain.attach(res, "dwg1", caller=fake)
        src = [i["anno"]["line2_source"] for i in res["rules"][0]["items"]]
        self.assertEqual(src.count("AI"), explain.BATCH_SIZE)
        self.assertEqual(src.count("模板"), explain.BATCH_SIZE)

    def test_missing_entry_cached(self):
        calls = []

        def fake(batch, timeout):
            calls.append(1)
            return {}
        explain.attach(result_with([fail_item("a")]), "dwg1", caller=fake)
        res = result_with([fail_item("a")])
        explain.attach(res, "dwg1", caller=fake)
        self.assertEqual(len(calls), 1)
        self.assertEqual(res["rules"][0]["items"][0]["anno"]["line2_reason"], "模型没有返回这一条")

    def test_total_timeout_all_template(self):
        def slow(batch, timeout):
            time.sleep(6)
            return {}
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_TIMEOUT_S": "0.5"}):
            res = result_with([fail_item("a")])
            t0 = time.time()
            explain.attach(res, "dwg1", caller=slow)
        self.assertLess(time.time() - t0, 3)
        a = res["rules"][0]["items"][0]["anno"]
        self.assertEqual((a["line2_source"], a["line2_reason"]), ("模板", "超时"))
        self.assertEqual((res["explain"]["status"], res["explain"]["detail"]), ("已退回模板", "全部退回模板"))

    def test_disabled(self):
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_AI": "0"}):
            res = result_with([fail_item("a")])
            explain.attach(res, "dwg1", caller=no_model)
        self.assertEqual(res["rules"][0]["items"][0]["anno"]["line2_source"], "模板")
        self.assertFalse(res["explain"]["enabled"])

    def test_only_changed_regenerated(self):
        seen = []

        def fake(batch, timeout):
            seen.extend(e["value"] for _, e in batch)
            return {k: "卧室面积不足，请扩大" for k, _ in batch}
        explain.attach(result_with([fail_item("a"), fail_item("b", "4.20")]), "dwg1", caller=fake)
        seen.clear()
        explain.attach(result_with([fail_item("a"), fail_item("b", "4.30")]), "dwg1", caller=fake)
        self.assertEqual(seen, ["4.30 m²"])

    def test_drawing_id_separates_cache(self):
        n = []

        def fake(batch, timeout):
            n.append(1)
            return {k: "卧室面积不足" for k, _ in batch}
        explain.attach(result_with([fail_item("a")]), "dwg1", caller=fake)
        explain.attach(result_with([fail_item("a")]), "dwg2", caller=fake)
        self.assertEqual(len(n), 2)


class TestTemplates(unittest.TestCase):
    def _t(self, rid, **kw):
        return annotate.template(rid, {"status": "问题", "finding": "", **kw})

    def test_table(self):
        s = {"available": True, "type": "door_widen", "schemes": [{"direction": "向左", "distance_mm": 100, "summary": "向左加宽 100 mm"}]}
        self.assertEqual(self._t("R4", finding="类别：卧室门；卧室门 700 mm < 800 mm。", category="卧室门", suggestion=s), "将卧室门净宽增加至不小于 0.80 m（当前 0.70 m）；可向左加宽 100 mm，见虚线")
        self.assertIn("尚差 0.40 m²", self._t("R8", finding="卧室使用面积：4.60 m² < 5 m²", location={"rooms": "卧室"}))
        self.assertEqual(self._t("R9", short_m=1.5), "将卧室短边净宽增加至不小于 1.80 m（当前 1.50 m）")
        self.assertIn("需调整套型布局", self._t("R10", finding="普通套型套内使用面积 28.00 m² < 30 m²"))
        self.assertEqual(self._t("R11", finding="布置便器的卫生间的门直接开在厨房内"), "卫生间门不应直接开向厨房，建议改为经过道或前室进入")
        self.assertIn("不少于 2 个安全出口（当前 1 个）", self._t("R13", exit_count=1, finding="须设 2 个"))
        self.assertIn("使用面积增加至不小于 6 m²", self._t("R14", finding="合用前室使用面积 5.00 m² < 6 m²；短边 2.00 m < 2.4 m", area_m2=5.0, short_m=2.0))
        self.assertEqual(self._t("R15", should_open_to="楼梯间"), "将该门改为向楼梯间开启")
        self.assertIn("走道最窄处净宽增加至不小于 1.10 m（当前 1.00 m）", self._t("R16", width_m=1.0))
        self.assertEqual(annotate.template("R4", {"status": "需核对", "finding": "门块宽读不到。其他"}), "请核对：门块宽读不到")
        self.assertEqual(annotate.line_one({"status": "需核对", "item": "门 900 mm", "finding": "门块宽读不到。其他"}), "需核对｜门 900 mm")

    def test_line_one(self):
        it = {"status": "问题", "finding": "卧室使用面积：4.60 m² < 5 m²（面内有多个房间名）", "clause": {"standard_code": "GB 50096", "clause_id": "5.2.1"}}
        self.assertEqual(annotate.line_one(it), "问题｜卧室使用面积：4.60 m² < 5 m²｜GB 50096 第 5.2.1 条")
        it = {"status": "问题", "finding": "类别：卧室门；卧室门 700 mm < 800 mm。按门块宽度判定", "clause": {"standard_code": "GB 55038", "clause_id": "4.1.14"}}
        self.assertEqual(annotate.line_one(it), "问题｜卧室门 700 mm < 800 mm｜GB 55038 第 4.1.14 条")

    def test_numbering(self):
        res = {"rules": [{"id": "R4", "name": "门宽", "items": [
            {"item": "门 a", "status": "问题", "finding": "卧室门 700 mm < 800 mm", "object_id": "door-a", "clause": {"standard_code": "GB 55038", "clause_id": "4.1.14"}},
            {"item": "门 b", "status": "问题", "finding": "卧室门 700 mm < 800 mm", "object_id": "door-b", "clause": {"standard_code": "GB 55038", "clause_id": "4.1.14"}},
            {"item": "门 c", "status": "建议", "finding": "卧室门 850 mm < 900 mm（推荐值）", "object_id": "door-c", "clause": {"standard_code": "GB 50096", "clause_id": "5.8.7"}},
            {"item": "门 d", "status": "未发现问题", "finding": "ok", "object_id": "door-d"}]}]}
        annotate.attach_annotations(res)
        codes = [i.get("anno", {}).get("code") for i in res["rules"][0]["items"]]
        self.assertEqual(codes, ["R4-01-1", "R4-01-2", "R4-02", None])


if __name__ == "__main__":
    unittest.main()
