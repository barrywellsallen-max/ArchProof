# -*- coding: utf-8 -*-
"""平面模型 AI 辅助识别实验模块：类别映射、回答解析、依据核对、组合规则、缓存与费用保护（不调用模型）。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from drawing.plan.ai import client as C
from drawing.plan.ai.categories import category_of, config
from drawing.plan.ai.prompt import parse, system_prompt, text_messages
from drawing.plan.ai.verify import check, references
if (Path(__file__).resolve().parents[2] / 'eval/plan_ai_experiment.py').is_file():
    from eval.plan_ai_experiment import combine
else:
    combine = None


class TestCategories(unittest.TestCase):
    def test_mapping(self):
        cases = {"主卧/衣帽间": "卧室", "客厅/玄关/餐厅": "起居室/客厅", "多功能厅/客厅/玄关/西厨/餐厅": "起居室/客厅",
                 "公卫": "卫生间", "电梯": "电梯井", "电梯前室": "电梯前室", "储藏": "储物间", "地下庭院": "庭院/室外",
                 "洗衣房/洗衣机": "其他", "书房": "其他", "过道": "套内过道", "公共走道": "公共走道", "管井": "设备/管井"}
        for name, cat in cases.items():
            self.assertEqual(category_of(name), cat, name)
        self.assertIsNone(category_of(None))

    def test_prompt_lists_all_categories(self):
        sp = system_prompt()
        for c in config()["categories"] + [config()["uncertain"]]:
            self.assertIn(c, sp)
        msgs = text_messages({"面积_m2": 5})
        self.assertEqual(msgs[0]["content"], sp)


class TestParse(unittest.TestCase):
    def test_ok_and_errors(self):
        p = parse('```json\n{"category": "卫生间", "confidence": "高", "basis": "有 700*390 坐便器"}\n```')
        self.assertEqual((p["category"], p["confidence"], p["format_error"]), ("卫生间", "高", None))
        self.assertEqual(parse('{"category": "起居室 / 客厅", "confidence": "中", "basis": ""}')["category"], "起居室/客厅")
        self.assertIn("类别越界", parse('{"category": "书房", "confidence": "高", "basis": ""}')["format_error"])
        self.assertIn("置信度越界", parse('{"category": "卧室", "confidence": "0.9", "basis": ""}')["format_error"])
        self.assertEqual(parse("我认为是卧室")["format_error"], "没有 JSON")
        self.assertEqual(parse('{"category": "不确定", "confidence": "低", "basis": "证据不足"}')["category"], "不确定")


class TestVerify(unittest.TestCase):
    EV = {"texts": ["1600x2150", "上"], "blocks": ["SOFA-01"], "dims": [], "layers": ["EVTR", "长厦安基标准家具"],
          "classes": {"家具": 20, "电梯": 4}}

    def test_references_skip_negation(self):
        refs = references("面内有 1600x2150 的床，没有坐便器，图层 EVTR")
        self.assertIn(("尺寸", "1600x2150"), refs)
        self.assertIn(("物件", "床"), refs)
        self.assertNotIn(("物件", "坐便"), refs)
        self.assertIn(("名称", "EVTR"), refs)

    def test_hallucination(self):
        refs, missing, fab = check("有 1600x2150 的床和 SOFA-01 沙发", self.EV)
        self.assertEqual(missing, [])
        refs, missing, fab = check("有 1800x2000 的床和坐便器 700*390、块 BATHTUB", self.EV)
        self.assertEqual(fab, missing)                  # 文字模型：不在本房间即编造
        self.assertIn(("尺寸", "1800x2000"), missing)
        self.assertIn(("尺寸", "700x390"), missing)
        self.assertIn(("名称", "BATHTUB"), missing)
        self.assertNotIn(("物件", "坐便"), missing)       # 房间内有家具图层图元，可支持坐便器（D4 的洁具画在家具图层上）
        refs, missing, fab = check("有淋浴和踏步", {**self.EV, "classes": {"电梯": 4}})
        self.assertEqual(set(missing), {("物件", "淋浴"), ("物件", "踏步")})
        refs, missing, fab = check("2150x1600 的床", self.EV)  # 尺寸两个方向都算
        self.assertEqual(missing, [])

    def test_neighbor_and_crop(self):
        refs = references("红框内为电梯轿厢，紧邻上方为带上下箭头的楼梯；紫色为楼梯与电梯的颜色。Water Closet")
        self.assertIn(("物件", "电梯"), refs)
        self.assertNotIn(("物件", "楼梯"), refs)       # 说的是相邻房间、图例颜色
        self.assertFalse([r for r in refs if r[0] == "名称"])
        crop = {**self.EV, "texts": self.EV["texts"] + ["700*390"]}
        refs, missing, fab = check("床 1600x2150，旁边卫生间的坐便器 700*390；另有 1500x2000", self.EV, ev_crop=crop)
        self.assertEqual(set(missing), {("尺寸", "700x390"), ("尺寸", "1500x2000")})
        self.assertEqual(fab, [("尺寸", "1500x2000")])  # 700*390 在局部图中有，只是引用错位


@unittest.skipIf(combine is None, '公开副本不含实验评测脚本')
class TestCombine(unittest.TestCase):
    def rec(self, cat, conf="高", status="正常"):
        return {"category": cat, "confidence": conf, "status": status}

    def test_rules(self):
        self.assertEqual(combine("推测", "卧室", self.rec("卧室"), self.rec("卧室"))[0], "推测（可信度高）")
        self.assertEqual(combine("推测", "卧室", self.rec("卧室"), self.rec("卫生间"))[0], "需核对")
        self.assertEqual(combine("推测", "卧室", self.rec("不确定"), self.rec("卧室"))[0], "需核对")
        st, cat, _ = combine("未识别", None, self.rec("厨房"), self.rec("厨房"))
        self.assertEqual((st, cat), ("AI 推测", "厨房"))
        st, cat, note = combine("未识别", None, self.rec("厨房"), self.rec("阳台"))
        self.assertEqual((st, cat), ("未识别", None))
        self.assertIn("厨房", note)
        self.assertIn("阳台", note)
        failed = {"category": None, "status": "调用失败"}
        self.assertEqual(combine("推测", "卧室", failed, failed)[:2], ("推测", "卧室"))       # AI 失败退回只用规则
        self.assertEqual(combine("未识别", None, failed, failed)[:2], ("未识别", None))


class TestClientCacheAndBudget(unittest.TestCase):
    def test_cache_and_retry_and_budget(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"QWEN_BASE_URL": "https://example.invalid/v1", "QWEN_API_KEY": "k"}):
            meter = C.Meter({"calls": 2, "tokens": 1000}, 1.5)
            cl = C.Client(d, meter=meter, retries=2)
            calls = []

            def fake(url, key, body):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("HTTP 500")
                return {"content": '{"category":"卧室","confidence":"高","basis":"x"}', "reasoning": "", "usage": {"total_tokens": 100}}
            with mock.patch.object(cl, "_post", side_effect=fake), mock.patch.object(C.time, "sleep"):
                r1 = cl.chat("qwen", "m", [{"role": "user", "content": "a"}], {"temperature": 0})
                r2 = cl.chat("qwen", "m", [{"role": "user", "content": "a"}], {"temperature": 0})
            self.assertEqual((r1["cached"], r1["attempts"], r2["cached"]), (False, 2, True))
            self.assertEqual(len(calls), 2)                 # 第二次读缓存
            cached = list(Path(d).rglob("*.json"))
            self.assertEqual(len(cached), 1)
            self.assertNotIn('"k"', cached[0].read_text(encoding="utf-8"))   # 缓存中没有 Key
            self.assertEqual(meter.snapshot()["calls"], 1)
            meter.calls, meter.tokens = 3, 0                 # 超过预估 2 次的 1.5 倍
            with mock.patch.object(cl, "_post", return_value={"content": "", "usage": {"total_tokens": 1}}):
                with self.assertRaises(C.BudgetExceeded):
                    cl.chat("qwen", "m", [{"role": "user", "content": "b"}], {"temperature": 0})

    def test_failed_after_retries(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"GLM_BASE_URL": "https://example.invalid/v1", "GLM_API_KEY": "k"}):
            cl = C.Client(d, retries=2)
            with mock.patch.object(cl, "_post", side_effect=RuntimeError("HTTP 429")), mock.patch.object(C.time, "sleep"):
                r = cl.chat("glm", "m", [{"role": "user", "content": "a"}])
            self.assertEqual(r["attempts"], 3)
            self.assertIn("429", r["error"])
            self.assertEqual(cl.meter.failed, 1)


if __name__ == "__main__":
    unittest.main()


class TestRound4(unittest.TestCase):
    def rec(self, cat, conf="高", status="正常"):
        return {"category": cat, "confidence": conf, "status": status}

    def test_groups(self):
        from drawing.plan.ai.categories import group_of, same
        self.assertTrue(same("储物间", "设备/管井"))
        self.assertEqual(group_of("设备/管井"), "储藏/管井")
        self.assertEqual(category_of("衣帽间"), "衣帽间")
        self.assertEqual(category_of("主卧/衣帽间"), "卧室")

    @unittest.skipIf(combine is None, '公开副本不含实验评测脚本')
    def test_combine_b(self):
        from eval.plan_ai_experiment import combine_b
        self.assertEqual(combine_b("推测", "储物间", self.rec("设备/管井", "中"))[0], "推测（可信度高）")   # 同组即一致
        self.assertEqual(combine_b("推测", "储物间", self.rec("卫生间"))[0], "需核对")
        self.assertEqual(combine_b("未识别", None, self.rec("卫生间", "高"))[:2], ("AI 推测", "卫生间"))
        st, cat, note = combine_b("未识别", None, self.rec("卫生间", "中"))
        self.assertEqual((st, cat), ("未识别", None))
        self.assertIn("卫生间", note)                                        # 附 B 的候选
        self.assertEqual(combine_b("推测", "卧室", {"status": "调用失败"})[:2], ("推测", "卧室"))
