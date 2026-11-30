"""项目开发者 11/17 决定：替代规范缺本时保留旧条文，完整内部库不变。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from retrieval import build_kb
from retrieval.v2tools import store


class TestReplacementAvailability(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lib = Path(self.temp.name)
        self.catalog = [{"规范编号": "GB 99901-2020", "记录ID前缀": "T01"},
                        {"规范编号": "GB 99902-2021", "记录ID前缀": "T02"},
                        {"规范编号": "GB 99903-2022", "记录ID前缀": "T03"}]
        self.item = {"状态": "已确认", "废止范围": "全条", "原规范编号": "GB 99901-2020", "原条文号": "1.0.1",
                     "对应条文": [{"规范编号": "GB 99902-2021", "条文号": "2.0.1"}]}

    def retired(self, catalog=None, item=None):
        (self.lib / "替代对照表.json").write_text(json.dumps([item or self.item], ensure_ascii=False), encoding="utf-8")
        return build_kb.retired_from_qa(self.catalog if catalog is None else catalog, self.lib)

    def test_replacement_not_generated_keeps_old_clause(self):
        catalog = deepcopy(self.catalog)
        catalog[1]["本地已生成"] = False
        self.assertEqual(self.retired(catalog), set())

    def test_replacement_missing_from_catalog_keeps_old_clause(self):
        self.assertEqual(self.retired([self.catalog[0], self.catalog[2]]), set())

    def test_all_replacement_books_must_be_ready(self):
        item = deepcopy(self.item)
        item["对应条文"].append({"规范编号": "GB 99903-2022", "条文号": "3.0.1"})
        self.assertEqual(self.retired(item=item), {"T01.C.1.0.1"})
        for missing, not_generated in ((True, False), (False, True)):
            with self.subTest(missing=missing, not_generated=not_generated):
                catalog = deepcopy(self.catalog)
                if missing:
                    catalog.pop()
                else:
                    catalog[-1]["本地已生成"] = False
                self.assertEqual(self.retired(catalog, item), set())

    def test_whitespace_and_edition_notation_preserve_number_year(self):
        catalog = deepcopy(self.catalog)
        catalog[0]["规范编号"] += "（2021年版）"
        catalog[1]["规范编号"] += "（2022年版）"
        item = deepcopy(self.item)
        item["原规范编号"] = "GB99901-2020"
        item["对应条文"][0]["规范编号"] = "GB\t99902 - 2021"
        self.assertEqual(self.retired(catalog, item), {"T01.C.1.0.1"})
        item["对应条文"][0]["规范编号"] = "GB99902-2019"
        self.assertEqual(self.retired(catalog, item), set())

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/GB50016-2014/校对库.txt").is_file(),
                         "公开仓库不含规范全文；示例库不能替代完整内部库")
    def test_complete_internal_catalog_still_retires_103(self):
        retired = build_kb.retired_from_qa(store.load_catalog(store.LIB), store.LIB)
        self.assertEqual(len(retired), 103)
        self.assertTrue(all(rid.startswith("D13.C.") for rid in retired))


if __name__ == "__main__":
    unittest.main()
