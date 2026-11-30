# -*- coding: utf-8 -*-
"""节点 14 新增"替代条文""附图"字段后的回归测试。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_n14_fields -v
1. 旧格式记录（无新字段）的解析结果与 Dify 原件逐字段一致——用现有原文校对库全部 2,052 条记录比对；
2. 新格式记录：新字段被单独解析，不再并入"强制性标注"；
3. 引用校对结果不受新字段影响：同一条文、同一组引文，新旧格式与原件的 verify_citation 结果完全一致。
"""
import importlib.util
import unittest
from pathlib import Path

from retrieval.qa.dify_nodes import n14_verify_citation as n14

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL = ROOT / "retrieval_migration" / "dify_export" / "14_单条引用校对_代码执行_.py"
SOURCE = ROOT / "retrieval_migration" / "原文校对库.txt"


def load_original():
    spec = importlib.util.spec_from_file_location("n14_original", ORIGINAL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


OLD = """记录ID：D04.C.13.1.2
规范名称：数据中心设计规范
规范编号：GB 50174-2017
资料类型：规范条文
条文号：13.1.2
PDF文件页码：40
分段：1/1
文字差异待复核：0处
表格或公式版面：普通文字
源文件状态：现行有效
状态来源：用户确认及所附Word
实施日期：2018-01-01
强制性标注：所附Word未将本条列为强制性条文
原文文字：
13.1.2A级数据中心的主机房宜设置气体灭火系统，也可设置
细水雾灭火系统。"""

NEW = OLD.replace("强制性标注：所附Word未将本条列为强制性条文\n",
                  "强制性标注：所附Word未将本条列为强制性条文\n替代条文：GB 55037-2022 第8.1.8条\n"
                  "附图：图表/D04.C.13.1.2_1.png\n")

CITATION = {"citation_id": "c1", "standard_name": "数据中心设计规范", "standard_code": "GB 50174-2017",
            "clause_id": "13.1.2"}
QUOTES = ["13.1.2A级数据中心的主机房宜设置气体灭火系统", "也可设置细水雾灭火系统。", "也可设置细雾灭火系统",
          "主机房应设置气体灭火系统"]


@unittest.skipUnless(ORIGINAL.is_file() and SOURCE.is_file(), "公开仓库不含规范全文及 Dify 原件")
class TestN14Fields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orig = load_original()

    def test_new_fields_registered(self):
        self.assertIn("替代条文", n14.FIELDS)
        self.assertIn("附图", n14.FIELDS)
        self.assertEqual([f for f in n14.FIELDS if f not in ("替代条文", "附图")], self.orig.FIELDS)

    def test_old_format_parse_identical_on_all_records(self):
        text = SOURCE.read_text(encoding="utf-8")
        sections = text.split("<<<CLAUSE>>>")
        self.assertEqual(len([s for s in sections if s.strip()]), 2052)
        for s in sections:
            self.assertEqual(n14.parse(s), self.orig.parse(s))

    def test_new_format_fields_separated(self):
        row = n14.parse(NEW)
        self.assertEqual(row["强制性标注"], "所附Word未将本条列为强制性条文")
        self.assertEqual(row["替代条文"], "GB 55037-2022 第8.1.8条")
        self.assertEqual(row["附图"], "图表/D04.C.13.1.2_1.png")
        old = n14.parse(OLD)
        for k, v in old.items():
            self.assertEqual(row[k], v, k)
        # 对照：原件会把新字段并入"强制性标注"
        self.assertIn("替代条文", self.orig.parse(NEW)["强制性标注"])

    def test_verify_citation_unchanged(self):
        for q in QUOTES:
            c = {**CITATION, "quote": q}
            expect = self.orig.verify_citation(c, [{"content": OLD}])["result"]
            self.assertEqual(n14.verify_citation(c, [{"content": OLD}])["result"], expect, q)
            self.assertEqual(n14.verify_citation(c, [{"content": NEW}])["result"], expect, q)
        self.assertTrue(n14.verify_citation({**CITATION, "quote": QUOTES[1]}, [{"content": NEW}])["result"]["passed"])
        self.assertFalse(n14.verify_citation({**CITATION, "quote": QUOTES[3]}, [{"content": NEW}])["result"]["passed"])


@unittest.skipUnless((ROOT / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单")
class TestN13StandardIds(unittest.TestCase):
    def test_n13_ids_match_catalog(self):
        """节点 13 的规范编号 → 记录 ID 前缀映射须覆盖规范清单中的全部规范（含新增的 D11、D12、D13）。
        11/05：D13 的规范编号带版次"（2018年版）"，映射表另有几种常见写法（别名），都指向 D13；不允许指向清单外的前缀。"""
        import json
        import re
        from retrieval.qa.dify_nodes import n13_record_id as n13
        catalog = json.loads((ROOT / "retrieval_migration" / "v2" / "规范库" / "规范清单.json").read_text(encoding="utf-8"))
        official = {re.sub(r"\s+", "", c["规范编号"].translate(n13.WIDTH)): c["记录ID前缀"] for c in catalog}
        self.assertEqual({k: n13.STANDARD_IDS.get(k) for k in official}, official)
        aliases = {k: v for k, v in n13.STANDARD_IDS.items() if k not in official}
        self.assertEqual(set(aliases.values()), {"D13"})
        self.assertEqual(n13.main({"standard_code": "GB 55038-2025", "clause_id": "4.2.4"})["record_id"], "D11.C.4.2.4")


if __name__ == "__main__":
    unittest.main()
