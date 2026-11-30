# -*- coding: utf-8 -*-
"""部署自检 scripts/selfcheck.py 的"规范数据"一项（2026-11-11）：规范数以规范清单为准，不再写死 12。"""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from retrieval.library import LIB_DIR, get_library
from scripts import selfcheck


class TestLibraryCounts(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/GB50016-2014/校对库.txt").is_file(), "公开仓库不含规范全文")
    def test_real_library_matches_catalog(self):
        """当前规范库：清单中的每本规范在校对库里都有记录；数量与规范清单.json 一致（GB 50016 入库后为 13 本）。"""
        catalog = json.loads((LIB_DIR / "规范清单.json").read_text(encoding="utf-8"))
        n, n_qa, missing = selfcheck.library_counts(get_library())
        self.assertEqual(n, len(catalog))
        self.assertEqual(n, 13)
        self.assertEqual(n_qa, sum(1 for c in catalog if c.get("是否参与问答检索")))
        self.assertEqual(missing, [])
        self.assertIn("13 本规范", selfcheck.library())

    def test_missing_records_reported(self):
        """清单里有、校对库里没有记录的规范要报出来（数据不在位时自检失败）。"""
        lib = SimpleNamespace(
            catalog=[{"记录ID前缀": "D01", "是否参与问答检索": True}, {"记录ID前缀": "D02", "是否参与问答检索": False}],
            records={"D01.C.1.0.1": {}})
        self.assertEqual(selfcheck.library_counts(lib), (2, 1, ["D02"]))

    def test_import_does_not_run(self):
        """导入模块不执行自检、不退出进程（自检只在直接运行脚本时执行）。"""
        self.assertEqual(selfcheck.fails, [])
        self.assertTrue(callable(selfcheck.main))


if __name__ == "__main__":
    unittest.main()
