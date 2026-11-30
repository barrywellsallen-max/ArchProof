# -*- coding: utf-8 -*-
"""D13《建筑设计防火规范》GB 50016-2014（2018 年版）入库的单元测试（11/05）。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_gb50016 -v
不调用任何网络接口。
"""
import unittest
from pathlib import Path
from unittest import mock

from retrieval.library import PENDING, get_library
from retrieval.qa.summary import deprecation_notices


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/GB50096-2011/校对库.txt").is_file(), "公开仓库不含规范全文")
class TestReplacementPending(unittest.TestCase):
    """替代对照的两种空状态：待项目开发者确认 / 确认无对应（11/05 决定第 6 条）。
    用一条已有的无直接对应条文（GB 50096-2011 第 6.2.1 条）临时改成"待项目开发者确认"来验证，不依赖 D13 数据。"""

    def setUp(self):
        self.lib = get_library()
        self.key = ("GB50096", "6.2.1")
        self.orig = self.lib.replacement[self.key]

    def tearDown(self):
        self.lib.replacement[self.key] = self.orig

    def std(self):
        return self.lib.resolve_standard("GB 50096-2011")[0]

    def test_confirmed_no_match_unchanged(self):
        self.assertEqual(self.lib.replacement_state(self.std(), "6.2.1"), "确认无对应")
        self.assertEqual(self.lib.replacements(self.std(), "6.2.1"),
                         ([], "该强制性条文已废止，新规范中未找到直接对应条文"))
        text = deprecation_notices([{"standard_code": "GB 50096-2011", "clause_id": "6.2.1"}], self.lib)[0]["text"]
        self.assertIn("新规范中未找到直接对应条文", text)

    def test_pending_no_conclusion(self):
        self.lib.replacement[self.key] = {**self.orig, "对应条文": [], "状态": PENDING}
        self.assertEqual(self.lib.replacement_state(self.std(), "6.2.1"), PENDING)
        self.assertEqual(self.lib.replacements(self.std(), "6.2.1"), ([], ""))
        n = deprecation_notices([{"standard_code": "GB 50096-2011", "clause_id": "6.2.1"}], self.lib)[0]
        self.assertEqual(n["text"], "住宅设计规范 GB 50096-2011 第 6.2.1 条已废止（依据 GB 55038-2025，自 2025-05-01 起）。")
        self.assertFalse(n["no_direct_match"])
        self.assertEqual(n["figures"], [])
        # 附图不按"无直接对应、仅供参考"标注
        info = self.lib.figure_info(self.std(), ["GB50096-2011/图表/D12.C.6.2.1_1.png"])
        self.assertFalse(info[0]["abolished_no_match"])

    def test_pending_get_clause_render(self):
        from agent.render import render_clause
        from retrieval.clause_tools import get_clause
        self.lib.replacement[self.key] = {**self.orig, "对应条文": [], "状态": PENDING}
        with mock.patch("retrieval.clause_tools.get_library", return_value=self.lib):
            r = get_clause("GB 50096-2011", "6.2.1")
        self.assertEqual(r["replacement_note"], "")
        text = render_clause(r)
        self.assertNotIn("未找到直接对应", text)
        self.assertNotIn("；。", text)
        self.assertIn("自 2025-05-01 起废止。", text)


def _gc(*a, **k):
    from retrieval.clause_tools import get_clause
    return get_clause(*a, **k)


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/GB50016-2014/校对库.txt").is_file(), "公开仓库不含规范全文")
class TestD13Data(unittest.TestCase):
    """规范库中的 D13：记录、强制性与时效、附图、规范清单、替代对照（数据由 retrieval/v2tools/gb50016.py 生成）。"""

    @classmethod
    def setUpClass(cls):
        cls.lib = get_library()
        cls.std = cls.lib.resolve_standard("GB 50016-2014（2018年版）")[0]

    def test_catalog(self):
        s = self.std
        self.assertEqual((s["记录ID前缀"], s["目录"], s["状态"], s["是否参与问答检索"]), ("D13", "GB50016-2014", "现行有效", True))
        self.assertEqual(s["废止信息"]["被哪本规范废止"], "GB 55037-2022")
        self.assertEqual(s["废止信息"]["废止条款数"], 168)
        self.assertTrue(s["页码说明"])                                     # 非官方版本：界面不显示页码
        self.assertEqual(len(s["章节目录"]), 15)                            # 12 章 + 附录 A、B、C

    def test_no_explanation_no_watermark(self):
        recs = [r for k, r in self.lib.records.items() if k.startswith("D13.")]
        self.assertEqual(len(recs), 510)
        text = "".join(r["原文文字"] for r in recs)
        for w in ("1190119", "公众号", "图示", "本条为强制性条文", "本条规定了"):
            self.assertNotIn(w, text, w)

    def test_whole_abolished(self):
        r = _gc("GB 50016", "5.5.29")
        self.assertEqual(r["status"], "找到")
        self.assertEqual((r["deprecation"]["scope"], r["deprecation"]["basis"], r["deprecation"]["date"]),
                         ("全条", "GB 55037-2022", "2023-06-01"))
        # 11/07 项目开发者确认：5.5.29 新规范无直接对应
        self.assertEqual((r["replacements"], r["replacement_note"]), ([], "该强制性条文已废止，新规范中未找到直接对应条文"))
        self.assertEqual(r["figures"], ["GB50016-2014/图表/D13.C.5.5.29_1.png"])
        self.assertEqual(r["page"], "")

    def test_partial_abolished(self):
        r = _gc("GB 50016-2014", "3.3.6")
        self.assertEqual(r["deprecation"]["scope"], "第2款")
        self.assertIn("其余各款现行有效", r["deprecation"]["note"])
        from retrieval.build_kb import attributes
        self.assertEqual(dict(attributes(self.lib.records["D13.C.3.3.6"])),
                         {"时效": "第2款强制性条文已废止（依据GB 55037-2022，自2023-06-01起）；其余各款现行有效", "性质": "非强制"})

    def test_not_mandatory_bold_clauses(self):
        """4.3.4–4.3.7：原 PDF 为黑体，公告未列，以公告为准（11/05 决定第 1 条）。"""
        for cid in ("4.3.4", "4.3.5", "4.3.6", "4.3.7"):
            r = _gc("GB 50016", cid)
            self.assertFalse(r["deprecation"]["deprecated"], cid)
            self.assertEqual(r["mandatory"], "所附Word未将本条列为强制性条文")

    def test_fixes(self):
        self.assertIn("同一建筑内", _gc("GB 50016", "1.0.4")["text"])
        self.assertIn("\n1对于剧场", _gc("GB 50016", "5.5.16")["text"])        # 原 PDF 缺款号，按结构补
        self.assertEqual(self.lib.records["D13.C.5.5.16"]["文字差异待复核"], "0处")  # 项目开发者 11/07 已确认

    def test_suffix_clauses(self):
        for cid in ("5.1.3A", "5.1.3a", "第5.4.4B条"):
            r = _gc("GB 50016-2014（2018年版）", cid)
            self.assertEqual(r["status"], "找到", cid)
            self.assertEqual(r["clause_id"], cid.strip("第条").upper())
        self.assertEqual(self.lib.records["D13.C.5.1.3A"]["实施日期"], "2018-10-01")
        self.assertTrue(_gc("GB 50016", "5.1.3A")["deprecation"]["deprecated"])

    def test_code_aliases(self):
        for code in ("GB50016-2014", "GB 50016-2014（2018年版）", "GB 50016-2014(2018年版)", "GB50016-2018", "建筑设计防火规范"):
            self.assertEqual(self.lib.resolve_standard(code)[0]["记录ID前缀"], "D13", code)
        self.assertIsNone(self.lib.resolve_standard("GB 50016-2006")[0])

    def test_replacement_table(self):
        import json
        from retrieval.library import LIB_DIR
        table = json.loads((LIB_DIR / "替代对照表.json").read_text(encoding="utf-8"))
        mine = [x for x in table if x["原规范编号"] == "GB 50016-2014（2018年版）"]
        self.assertEqual(len(mine), 168)
        # 11/07 项目开发者审核写回：已确认 119（含部分对应 1）、确认无对应 49、待项目开发者确认 0
        from collections import Counter
        self.assertEqual(Counter(x["状态"] for x in mine), {"已确认": 119, "确认无对应": 49})
        self.assertEqual(sum(1 for x in mine if any(c.get("部分对应") for c in x["对应条文"])), 1)
        self.assertTrue(all(x["对应条文"] == [] for x in mine if x["状态"] == "确认无对应"))
        self.assertTrue(all("状态" not in x for x in table if x not in mine))  # 已有三组不受影响
        self.assertEqual(self.lib.records["D13.C.5.5.29"]["替代条文"], "无直接对应（新规范中无直接对应条文）")
        self.assertEqual(self.lib.records["D13.C.5.5.30"]["替代条文"], "GB 55037-2022 第7.1.4条")
        self.assertEqual(self.lib.records["D13.C.3.4.1"]["替代条文"], "GB 55037-2022 第3.1.3条（部分对应）")

    def test_partial_match_3_4_1(self):
        """3.4.1：项目开发者"整体无直接对应，但3.1.3有部分对应"→ 部分对应（11/07 决定）。"""
        r = _gc("GB 50016", "3.4.1")
        self.assertEqual([(x["clause_id"], x.get("partial")) for x in r["replacements"]], [("3.1.3", True)])
        from agent.render import render_clause
        text = render_clause(r)
        self.assertIn("现行条文为 GB 55037-2022 第 3.1.3 条（部分对应）", text)
        self.assertIn("第 3.1.3 条（部分对应）", text.split("现行条文：")[1])
        n = deprecation_notices([{"standard_code": "GB 50016-2014（2018年版）", "clause_id": "3.4.1"}], self.lib)[0]
        self.assertIn("现行条文为 GB 55037-2022 第 3.1.3 条（部分对应）", n["text"])

    def test_replacement_figures(self):
        """有附图的替代条文，附图随替代条文展示（11/07 通用规则；5.5.21 → GB 55037 第 7.4.7 条表格）。"""
        r = _gc("GB 50016", "5.5.21")
        self.assertEqual([(x["clause_id"], x["figures"]) for x in r["replacements"]],
                         [("7.4.7", ["GB55037-2022/图表/D03.C.7.4.7_1.png"])])
        from agent.render import render_clause
        self.assertIn("附图：GB55037-2022/图表/D03.C.7.4.7_1.png", render_clause(r).split("现行条文：")[1])
        # 废止提示：回答没有引用 7.4.7 时附图随替代条文给出；已引用时不重复
        cite = {"standard_code": "GB 50016-2014（2018年版）", "clause_id": "5.5.21"}
        n = deprecation_notices([cite], self.lib)[0]
        self.assertEqual(n["replacement_figures"], [{"standard_code": "GB 55037-2022", "clause_id": "7.4.7",
                                                     "figures": ["GB55037-2022/图表/D03.C.7.4.7_1.png"]}])
        n2 = deprecation_notices([cite, {"standard_code": "GB 55037-2022", "clause_id": "7.4.7"}], self.lib)
        self.assertEqual([x["replacement_figures"] for x in n2 if x["clause_ids"] == ["5.5.21"]], [[]])
        # 没有附图的替代条文不带
        self.assertEqual(deprecation_notices([{"standard_code": "GB 50016", "clause_id": "5.5.30"}], self.lib)[0]
                         ["replacement_figures"], [])

    def test_retrieval_children_resolve(self):
        """检索数据（build/data/chunks.json）中每个子块的规范编号都能解析到规范清单（11/07 发现：此前合入的 chunks.json
        中 D13 的编号被截成"GB 50016-2014（2018年版"，search_clauses 因解析不到规范而丢弃全部 D13 结果）。"""
        import json
        from retrieval import config
        chunks = json.loads((config.MIGRATION_DIR / "v2" / "build" / "data" / "chunks.json").read_text(encoding="utf-8"))
        kids = chunks["children"] if isinstance(chunks, dict) else chunks
        bad = {c["standard_code"] for c in kids if self.lib.resolve_standard(c["standard_code"])[0] is None}
        self.assertEqual(bad, set())
        self.assertIn("GB 50016-2014（2018年版）", {c["standard_code"] for c in kids})

    def test_retired_from_qa(self):
        """已被现行条文整条替代的废止条文退出问答检索（11/07 方案一）：103 条；确认无对应、部分对应（11/08）、部分款废止与现行条文保留；
        get_clause 精确查询与替代条文照常。"""
        import json
        from retrieval import build_kb, config
        from retrieval.v2tools import store
        retired = build_kb.retired_from_qa(store.load_catalog())
        self.assertEqual(len(retired), 103)
        self.assertTrue(all(r.startswith("D13.C.") for r in retired))         # 其余规范不受影响
        self.assertIn("D13.C.5.5.30", retired)                                 # 全条废止、已确认 → 退出
        self.assertNotIn("D13.C.3.4.1", retired)                               # 部分对应留在检索中
        for cid in ("5.5.29", "10.1.2", "6.4.3", "7.3.5", "5.5.32"):           # 确认无对应 / 部分款 / 现行 → 保留
            self.assertNotIn(f"D13.C.{cid}", retired)
        chunks = json.loads((config.MIGRATION_DIR / "v2" / "build" / "data" / "chunks.json").read_text(encoding="utf-8"))
        ids = {(c["standard_code"], c["clause_id"]) for c in chunks["children"]}
        code = "GB 50016-2014（2018年版）"
        self.assertNotIn((code, "5.5.30"), ids)
        self.assertIn((code, "5.5.29"), ids)
        self.assertIn((code, "3.4.1"), ids)
        self.assertIn((code, "6.4.3"), ids)
        self.assertEqual(sum(1 for x in chunks["children"] if x["standard_code"] == code), 445 - 103)  # 子块数
        r = _gc("GB 50016", "5.5.30")                                          # 精确查询照常
        self.assertEqual(r["status"], "找到")
        self.assertEqual([x["clause_id"] for x in r["replacements"]], ["7.1.4"])

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'retrieval/v2tools/gb50016_review.py').is_file(), '公开副本不含内部审核写回工具')
    def test_parse_answer(self):
        from retrieval.v2tools.gb50016_review import OVERRIDES, parse_answer, replacement_field
        self.assertEqual(parse_answer("7.1.8、6.4.3"), [("7.1.8", False), ("6.4.3", False)])
        self.assertEqual(parse_answer("3.1.3（部分对应）"), [("3.1.3", True)])
        self.assertEqual(parse_answer("3.1.3(部分对应)、7.1.4"), [("3.1.3", True), ("7.1.4", False)])
        self.assertIsNone(parse_answer("整体无直接对应，但3.1.3有部分对应"))
        self.assertEqual(parse_answer(OVERRIDES["3.4.1"][0]), [("3.1.3", True)])
        item = {"状态": "已确认", "对应条文": [{"规范编号": "GB 55037-2022", "条文号": "3.1.3", "部分对应": True},
                                             {"规范编号": "GB 55037-2022", "条文号": "7.1.4"}]}
        self.assertEqual(replacement_field(item), "GB 55037-2022 第3.1.3条（部分对应）；GB 55037-2022 第7.1.4条")


class TestSuffixAndEditionParsing(unittest.TestCase):
    """字母后缀条文号与带版次的规范编号：迁移节点 n10 / n13 / n14 / n18、kb、audit、summary、Agent 规则兜底。"""

    HEAD = ("【规范】建筑设计防火规范（GB 50016-2014（2018年版））｜【层级】5 民用建筑 > 5.1 建筑分类和耐火等级｜【条文】5.1.3A｜"
            "【属性】时效=有效｜性质=非强制｜页=128｜【正文】除木结构建筑外，老年人照料设施的耐火等级不应低于三级。")

    def test_kb_n10(self):
        from retrieval import kb
        from retrieval.qa.dify_nodes import n10_evidence_summary as n10
        for p in (kb.parse_child(self.HEAD), n10.parse_child_content(self.HEAD)):
            self.assertEqual((p["standard_code"], p["clause_id"]), ("GB 50016-2014（2018年版）", "5.1.3A"))
        old = "【规范】住宅设计规范（GB 50096-2011）｜【层级】x｜【条文】6.3.1｜【正文】y"
        self.assertEqual(kb.parse_child(old)["standard_code"], "GB 50096-2011")

    def _catalog(self, content):
        import json
        from retrieval.qa.dify_nodes import n18_build_evidence as n18
        cat = n18.main([{"content": content, "metadata": {}}])["evidence_catalog"]
        return cat if isinstance(cat, dict) else json.loads(cat)

    def test_n18(self):
        cat = self._catalog(self.HEAD)
        e = list(cat["entries"].values())
        self.assertEqual(len(e), 1, cat.get("errors"))
        self.assertEqual((e[0]["standard_code"], e[0]["clause_id"]), ("GB 50016-2014（2018年版）", "5.1.3A"))
        bad = self.HEAD.replace("GB 50016-2014（2018年版）", "GB 50016（2018年版）")  # 仍须有含年份的完整编号
        self.assertEqual(self._catalog(bad)["entries"], {})

    def test_n13_n14(self):
        from retrieval.qa.dify_nodes import n13_record_id as n13, n14_verify_citation as n14
        for code in ("GB 50016-2014（2018年版）", "GB 50016-2014", "GB50016-2018", "ＧＢ５００１６－２０１４（２０１８年版）"):
            self.assertEqual(n13.main({"standard_code": code, "clause_id": "5.1.3a"}),
                             {"record_id": "D13.C.5.1.3A", "lookup_error": ""}, code)
        self.assertTrue(n13.main({"standard_code": "GB 50016-2014", "clause_id": "5.1"})["lookup_error"])
        cit = {"citation_id": "c1", "standard_name": "x", "standard_code": "x", "clause_id": "5.1.3A", "quote": "q"}
        self.assertEqual(n14.main(cit, "", 404, "D13.C.5.1.3A", "")["result"]["reason_code"], "SOURCE_HTTP_ERROR")
        self.assertEqual(n14.main(cit, "", 200, "D13.C.5.1", "")["result"]["reason_code"], "INVALID_RECORD_ID")

    def test_audit_summary_core(self):
        import json
        from agent import core
        from retrieval.qa import audit
        from retrieval.qa.summary import numbers
        sec = "记录ID：D13.C.5.1.3A\n条文号：5.1.3A\n原文文字：\n5.1.3A除木结构建筑外，老年人照料设施的耐火等级不应低于三级。"
        self.assertTrue(audit.strip_clause_prefix(sec).endswith("原文文字：除木结构建筑外，老年人照料设施的耐火等级不应低于三级。"))
        self.assertEqual(numbers("按第5.1.3A条，建筑面积不应大于200m²"), {"200"})
        call = core._rule_based_call({"state": {}}, "查一下 GB 50016 第5.4.4B条")["tool_calls"][0]["function"]
        self.assertEqual(json.loads(call["arguments"])["clause_id"], "5.4.4B")


if __name__ == "__main__":
    unittest.main()
