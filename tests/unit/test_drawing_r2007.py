# -*- coding: utf-8 -*-
"""R2007 及以后版本 DWG 的中文文字读取（10/24 修复 Linux 版 LibreDWG 转存 R2000 时中文被截断）。

用开发集中两份 R2007+ 图纸（D2 AC1021、E2 AC1027）断言中文文字与图层名的数量；D2-E 是同一份图的 R2004 格式副本，
视图图名、图纸名应与 D2 完全相同。AC1032 样本是开发集 D1 经 AutoCAD 另存（未做修改），文字应与 AC1018 相同。
本机没有 LibreDWG 或图纸时跳过。
"""
import re
import unittest
from pathlib import Path

from drawing import config, libredwg
from drawing.model import TEXT_KINDS
from drawing.reader import read_dwg

ROOT = Path(__file__).resolve().parents[2]
D2 = ROOT / "tests" / "drawing" / "开发集原图" / "示例图纸 D2"
D2E = ROOT / "tests" / "drawing" / "开发集埋错" / D2.name
E2 = ROOT / "tests" / "测试图纸t3格式" / "示例住宅__t3.dwg"
CJK = re.compile(r"[一-鿿]")


def cjk_texts(rr):
    return sum(1 for e in rr.doc.all_ents()
               if (e.kind in TEXT_KINDS or e.kind.startswith("DIMENSION")) and e.text and CJK.search(e.text))


def cjk_layers(rr):
    return sum(1 for v in rr.doc.layers.values() if v and CJK.search(v))


@unittest.skipUnless(libredwg.available() and D2.exists() and D2E.exists() and E2.exists(), "本机没有 LibreDWG 或开发集图纸")
class TestR2007Text(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d2, cls.d2e, cls.e2 = read_dwg(D2), read_dwg(D2E), read_dwg(E2)

    def check(self, rr, version, min_cjk_texts, min_cjk_layers):
        self.assertEqual(rr.version, version)
        self.assertFalse(rr.incomplete, rr.issues)
        ts = rr.text_stats
        self.assertLess(ts["fail"] / sum(ts.values()), config.MAX_TEXT_FAIL_RATIO)
        self.assertGreaterEqual(cjk_texts(rr), min_cjk_texts)
        self.assertGreaterEqual(cjk_layers(rr), min_cjk_layers)
        self.assertFalse(any("名称可能不全" in v for v in rr.doc.layers.values() if v))

    def test_d2_ac1021(self):
        # Linux 上 D2 原图 JSON 路径共 1350 条中文文字（验收侧复现值），图层名中文 59 个
        self.check(self.d2, "AC1021", 1340, 55)

    def test_e2_ac1027(self):
        self.check(self.e2, "AC1027", 1700, 60)

    def test_d2_matches_r2004_copy(self):
        from drawing.sheets import build_layout
        from drawing.world import build_world
        la, lb = build_layout(build_world(self.d2.doc)), build_layout(build_world(self.d2e.doc))
        self.assertEqual(sorted(v.title for v in la.views), sorted(v.title for v in lb.views))
        self.assertEqual(sorted(s.name for s in la.sheets), sorted(s.name for s in lb.sheets))
        self.assertEqual(sorted(s.number for s in la.sheets), sorted(s.number for s in lb.sheets))


D1 = ROOT / "tests" / "drawing" / "开发集埋错" / "示例图纸 D1"
D1_AC1032 = ROOT / "tests" / "drawing" / "AC1032样本" / "示例图纸 D1"


def text_map(rr):
    out = {}
    for e in rr.doc.all_ents():
        if e.kind in TEXT_KINDS or e.kind.startswith("DIMENSION"):
            out.setdefault(e.key, []).append(e.text)
    return {k: sorted(map(str, v)) for k, v in out.items()}


@unittest.skipUnless(libredwg.available() and D1.exists() and D1_AC1032.exists(), "本机没有 LibreDWG 或样本图纸")
class TestAC1032SameAsAC1018(unittest.TestCase):
    """同一张图经 AutoCAD 另存 AC1032（未做修改）后，读出的文字应与 AC1018 相同（10/31，含 × ° ± 的文字曾被读错或读不出）。"""

    @classmethod
    def setUpClass(cls):
        cls.a, cls.b = read_dwg(D1), read_dwg(D1_AC1032)

    def test_versions(self):
        self.assertEqual((self.a.version, self.b.version), ("AC1018", "AC1032"))
        self.assertFalse(self.b.incomplete, self.b.issues)

    def test_no_wrong_text(self):
        # 两个平台都成立：AC1032 的文字要么与 AC1018 相同，要么如实记为读不出，不能读成别的（如"270×7=1890"读成"270"）
        ma, mb = text_map(self.a), text_map(self.b)
        self.assertEqual(ma.keys(), mb.keys())
        for k in ma:
            if ma[k] != mb[k]:
                self.assertTrue(set(mb[k]) - set(ma[k]) <= {"None"}, (k, ma[k], mb[k]))

    def test_same_where_raw_json_intact(self):
        if "原始 JSON 中文完整" not in self.b.path_used:
            self.skipTest("Windows 版 LibreDWG 原始 JSON 中文被截断，只保证不读错；线上环境是 Linux")
        self.assertEqual(text_map(self.a), text_map(self.b))
        self.assertEqual(self.a.text_stats, self.b.text_stats)


if __name__ == "__main__":
    unittest.main()
