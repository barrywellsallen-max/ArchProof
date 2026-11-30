# -*- coding: utf-8 -*-
"""图纸自查第一阶段（读图层）单元测试：只用构造的数据，不依赖真实图纸与 LibreDWG。

重点覆盖"读不准 → 不确定"的传递：未解码文字记失败、R2007 原始 JSON 中文被截断时其文字不直接采用、引用撞号记不确定、
标高无法互证记不确定、踏步宽 / 踢面高区分不了时如实标注。
"""
import json
import tempfile
import unittest
from pathlib import Path

from drawing.dwgjson import JsonDoc, decode_cad_escapes, fix_str, fix_tu_str, load_json_text
from drawing.dxfscan import scan
from drawing.extract.doors import parse_code, room_category
from drawing.extract.levels import parse_elev
from drawing.extract.notes import classify_rail, extract_facts, extract_rails
from drawing.extract.stairs import classify, parse_step_text
from drawing.model import Doc, mtext_plain
from drawing.reader import ReadResult, _judge_completeness
from drawing.sheets import cn_to_int, parse_floors
from drawing.texts import Para, build_paragraphs, to_meters
from drawing.world import WText
from drawing.whole import whole_checks


def _tmp(data: bytes, suffix):
    f = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    f.write(data)
    f.close()
    return f.name


class TestJson(unittest.TestCase):
    def test_nan_inf_tolerated(self):
        p = _tmp(b'{"OBJECTS": [{"entity": "TEXT", "ins_pt": [ -nan, nan ], "h": inf, "k": -inf}]}', ".json")
        d, n = load_json_text(p)
        self.assertEqual(n, 4)
        self.assertEqual(d["OBJECTS"][0]["entity"], "TEXT")

    def test_fix_str_gbk_utf8(self):
        gbk = "楼梯栏杆".encode("gbk").decode("latin-1")
        utf = "楼梯栏杆".encode("utf-8").decode("latin-1")
        self.assertEqual(fix_str(gbk), "楼梯栏杆")
        self.assertEqual(fix_str(utf), "楼梯栏杆")
        self.assertEqual(fix_str("M0921"), "M0921")
        self.assertIsNone(fix_str(None))
        self.assertIsNone(fix_str(b"\xff\xfe\xfd".decode("latin-1")))   # 两种编码都解不了 → None（失败），不猜

    def test_fix_tu_str_mixed_bytes(self):
        # LibreDWG 的 R2007+ JSON：U+0100 起输出 UTF-8，U+0080–U+00FF 输出单字节（src/out_json.c print_wcquote）
        def tu(s):
            return b"".join(bytes([ord(c)]) if ord(c) <= 0xFF else c.encode("utf-8") for c in s).decode("latin-1")
        for s in ("270×7=1890", "27.52°", "±0.000以下墙体", "每6000长设30×60伸缩缝", "°C", "300×H", "m²。", "Φ12", "楼梯栏杆", "×±", "M0921", ""):
            self.assertEqual(fix_tu_str(tu(s)), s)
        self.assertIsNone(fix_tu_str(None))
        self.assertEqual(fix_str(tu("°C")), "癈")        # 同样的字节按 GBK 会被错解成汉字：这就是不能共用 fix_str 的原因
        self.assertIsNone(fix_str(tu("270×7=1890")))

    def test_fix_by_version(self):
        self.assertIs(JsonDoc({"FILEHEADER": {"version": "AC1032"}}).fix, fix_tu_str)
        self.assertIs(JsonDoc({"FILEHEADER": {"version": "AC1018"}}).fix, fix_str)

    def test_cad_escapes(self):
        self.assertEqual(decode_cad_escapes(r"\U+697C\U+68AF"), "楼梯")
        self.assertEqual(decode_cad_escapes(r"\M+1C2A5"), bytes.fromhex("C2A5").decode("gbk"))
        self.assertEqual(mtext_plain(r"{\fSimSun|b0;\H0.7x;层高\P3.0m}"), "层高\n3.0m")


def _obj(kind, size, val, **kw):
    o = {"handle": [0, size, val]}
    o["entity" if kind.isupper() and kind not in ("LAYER", "BLOCK_HEADER") else "object"] = kind
    o.update(kw)
    return o


class TestHandles(unittest.TestCase):
    def test_restore_and_relative_refs(self):
        objs = [_obj("LAYER", 1, 16, name="WALL"),
                _obj("BLOCK_HEADER", 2, 65000, name="B1"),
                _obj("LINE", 3, 5, entmode=0, ownerhandle=[12, 2, 541, 65000], layer=[5, 1, 16, 16]),  # 真实 65541，属 65541-541=65000
                _obj("LAYER", 3, 16, name="假冒"),                                                    # 真实 65552，与 16 撞低 16 位
                ]
        jd = JsonDoc({"OBJECTS": objs})
        self.assertTrue(jd.handles_restored)
        self.assertEqual(jd.handle_of(objs[2]), 65541)
        self.assertIs(jd.resolve(objs[2], "ownerhandle", {"BLOCK_HEADER"}, "归属"), objs[1])
        self.assertIs(jd.resolve(objs[2], "layer", {"LAYER"}, "图层"), objs[0])   # 长度 1 字节的绝对引用是精确的

    def test_truncated_absolute_ref(self):
        a = _obj("BLOCK_HEADER", 2, 300, name="A")
        b = _obj("BLOCK_HEADER", 3, 300, name="B")          # 真实 65836
        ins = _obj("INSERT", 3, 400, entmode=2, block_header=[5, 3, 300, 300])
        jd = JsonDoc({"OBJECTS": [a, b, ins]})
        # 长度 3 字节的引用只能落在 ≥ 65536 的候选里：唯一一个 → 确定
        self.assertIs(jd.resolve(ins, "block_header", {"BLOCK_HEADER"}, "块定义"), b)
        # 再加一个 131372 的同低位块：两个候选都是块定义 → 不确定，不猜
        filler = _obj("LINE", 3, 65000, entmode=2)
        c = _obj("BLOCK_HEADER", 3, 300, name="C")
        ins2 = _obj("INSERT", 3, 400, entmode=2, block_header=[5, 3, 300, 300])
        jd2 = JsonDoc({"OBJECTS": [a, b, filler, c, ins2]})
        self.assertEqual(jd2.handle_of(c), 131372)
        self.assertIsNone(jd2.resolve(ins2, "block_header", {"BLOCK_HEADER"}, "块定义"))
        self.assertEqual(jd2.ref_stats["块定义"]["ambiguous"], 1)

    def test_non_monotonic_falls_back(self):
        objs = [_obj("LAYER", 2, 500, name="X"), _obj("LAYER", 2, 100, name="Y"),
                _obj("LINE", 2, 600, entmode=2, layer=[5, 2, 100, 100])]
        jd = JsonDoc({"OBJECTS": objs})
        self.assertFalse(jd.handles_restored)
        self.assertEqual(jd.resolve(objs[2], "layer", {"LAYER"}, "图层")["name"], "Y")


class TestDxfScan(unittest.TestCase):
    def test_continuation_and_split_escape(self):
        gbk_line = "楼梯栏杆".encode("gbk")
        dxf = (b"  0\nSECTION\n  2\nENTITIES\n"
               b"  0\nTEXT\n  5\n1A\n  8\nPUB_TEXT\n 10\n1.0\n 20\n2.0\n  1\n" + gbk_line + b"\n\xe7\xac\xac\xe4\xba\x8c\xe8\xa1\x8c\n"
               b"  0\nMTEXT\n  5\n1B\n  8\n0\n 10\n0\n 20\n0\n  3\n\\U+697C\\U+\n  1\n68AF\n"
               b"  0\nENDSEC\n  0\nEOF\n")
        r = scan(_tmp(dxf, ".dxf"))
        self.assertTrue(r.has_entities_section)
        texts = [e.text for e in r.entities]
        self.assertEqual(texts[0], "楼梯栏杆\n第二行")      # GBK 行 + 值中换行
        self.assertEqual(texts[1], "楼梯")                  # 跨分段的 \U+ 转义
        self.assertEqual(r.continuation_lines, 1)

    def test_missing_entities_section(self):
        dxf = b"  0\nSECTION\n  2\nBLOCKS\n  0\nBLOCK\n  2\nB\n  0\nLINE\n  8\n0\n  0\nENDBLK\n  0\nENDSEC\n  0\nEOF\n"
        r = scan(_tmp(dxf, ".dxf"))
        self.assertFalse(r.has_entities_section)
        self.assertEqual(r.count("BLOCKS"), 1)


class TestTextMerge(unittest.TestCase):
    def _doc(self, text_value, trust):
        objs = [_obj("LAYER", 1, 10, name="PUB_TEXT"),
                _obj("TEXT", 1, 20, entmode=2, layer=[5, 1, 10, 10], ins_pt=[100.0, 200.0], text_value=text_value, height=300)]
        return Doc(JsonDoc({"OBJECTS": objs}), trust_text=trust)

    def test_r2007_text_not_trusted_without_source(self):
        d = self._doc("900", trust=False)          # R2007 原始文字可能在中文处被截断（"900高" → "900"）
        st = d.merge_texts([])
        self.assertEqual(st["fail"], 1)
        self.assertIsNone(d.model[0].text)

    def test_r2007_text_from_rewrite(self):
        d = self._doc("", trust=False)
        src = ("转存R2000", {}, {("TEXT", 100.0, 200.0): ["楼梯栏杆高度900"]})
        st = d.merge_texts([src])
        self.assertEqual(st["merged"], 1)
        self.assertEqual(d.model[0].text, "楼梯栏杆高度900")

    def test_conflicting_sources_fail(self):
        d = self._doc(None, trust=True)
        src = ("DXF", {}, {("TEXT", 100.0, 200.0): ["卧室", "厨房"]})   # 同一位置两个不同文字 → 不采用
        self.assertEqual(d.merge_texts([src])["fail"], 1)

    def test_r2007_supplement_must_extend_prefix(self):
        # 10/24：Linux 版转存 R2000 会把文字清空——补充值不以原 ASCII 前缀开头时不采用
        d = self._doc("示例图号", trust=False)
        st = d.merge_texts([("转存R2000", {}, {("TEXT", 100.0, 200.0): [""]})])
        self.assertEqual(st["fail"], 1)
        d = self._doc("900", trust=False)
        st = d.merge_texts([("转存R2000", {}, {("TEXT", 100.0, 200.0): ["900高"]})])
        self.assertEqual((st["merged"], d.model[0].text), (1, "900高"))

    def test_r2007_supplement_longest_wins(self):
        # 转存 R2000 在"×"处截断、DXF 完整：不能取第一个来源
        d = self._doc("", trust=False)
        st = d.merge_texts([("转存R2000", {}, {("TEXT", 100.0, 200.0): ["每6000长设30"]}),
                            ("DXF", {}, {("TEXT", 100.0, 200.0): ["每6000长设30×60伸缩缝"]})])
        self.assertEqual((st["merged"], d.model[0].text), (1, "每6000长设30×60伸缩缝"))

    def test_r2007_truncated_supplement_rejected(self):
        # 原始 JSON 残留"270×7=1890"，转存件只有"270"：比原值短的补充值不采用
        tail = "270×7=1890".encode("latin-1").decode("latin-1")
        d = Doc(JsonDoc({"FILEHEADER": {"version": "AC1032"}, "OBJECTS": [
            _obj("LAYER", 1, 10, name="DIM"),
            _obj("TEXT", 1, 20, entmode=2, layer=[5, 1, 10, 10], ins_pt=[100.0, 200.0], text_value=tail)]}), trust_text=False)
        self.assertEqual(d.merge_texts([("转存R2000", {}, {("TEXT", 100.0, 200.0): ["270"]})])["fail"], 1)

    def test_r2007_attribs_same_position(self):
        # 块参照的多个属性位置相同：靠原始 JSON 残留的前缀区分，不因"同一位置两个文字"判失败
        objs = [_obj("LAYER", 1, 10, name="0")]
        objs += [_obj("TEXT", 1, 20 + i, entmode=2, layer=[5, 1, 10, 10], ins_pt=[100.0, 200.0], text_value=t)
                 for i, t in enumerate(["606", "908"])]
        d = Doc(JsonDoc({"OBJECTS": objs}), trust_text=False)
        st = d.merge_texts([("转存R2000", {}, {("TEXT", 100.0, 200.0): ["606", "908"]})])
        self.assertEqual(st["merged"], 2)
        self.assertEqual(sorted(e.text for e in d.model), ["606", "908"])

    def test_r2007_supplement_garbled_rejected(self):
        d = self._doc("", trust=False)
        st = d.merge_texts([("DXF", {}, {("TEXT", 100.0, 200.0): ["卧�"]})])
        self.assertEqual(st["fail"], 1)


class TestJsonUnicodeIntact(unittest.TestCase):
    """R2007+ 原始 JSON 中文是否完整（Linux 版 LibreDWG 完整、Windows 版截断）：两个平台统一按此判断。"""

    def _jd(self, texts, layers=("PUB_TEXT",)):
        objs = [_obj("LAYER", 1, 10 + i, name=n) for i, n in enumerate(layers)]
        objs += [_obj("TEXT", 1, 40 + i, entmode=2, layer=[5, 1, 10, 10], ins_pt=[float(i), 0.0], text_value=t)
                 for i, t in enumerate(texts)]
        return JsonDoc({"OBJECTS": objs})

    def test_intact_chinese(self):
        from drawing.model import json_unicode_intact
        ok, n_cjk, n_clean, n_non = json_unicode_intact(self._jd(["卧室", "厨房", "、", "900"], layers=("A-轴网",)))
        self.assertTrue(ok)
        self.assertEqual((n_cjk, n_clean, n_non), (3, 4, 4))

    def test_truncated_json_not_intact(self):
        from drawing.model import json_unicode_intact
        # Windows 版：含中文的字符串在第一个中文字符处被丢弃或截断，只剩 ASCII 前缀
        self.assertFalse(json_unicode_intact(self._jd(["", "900", "", "M0921"], layers=("A-",)))[0])

    def test_mixed_latin1_counts_as_clean(self):
        # Linux 版混用 UTF-8 与单字节：含"×"的中文字符串应算完整
        from drawing.model import json_unicode_intact
        jd = self._jd(["卧室", "厨房", "客厅", "30×60缝".encode("utf-8").replace(b"\xc3\x97", b"\xd7").decode("latin-1")])
        jd.fix = fix_tu_str
        self.assertEqual(json_unicode_intact(jd)[1:], (4, 4, 4))

    def test_garbled_not_intact(self):
        from drawing.model import json_unicode_intact
        texts = ["卧室", "厨房", "客厅"] + ["��"] * 3
        self.assertFalse(json_unicode_intact(self._jd(texts))[0])      # 无乱码的非 ASCII 字符串不足 90%

    def test_trusted_doc_reads_chinese_directly(self):
        from drawing.model import json_unicode_intact
        jd = self._jd(["卧室", "厨房", "客厅", "900"])
        ok = json_unicode_intact(jd)[0]
        d = Doc(jd, trust_text=ok)
        d.merge_texts([])
        self.assertEqual(sorted(e.text for e in d.model), sorted(["900", "厨房", "卧室", "客厅"]))


class TestCompleteness(unittest.TestCase):
    def test_thresholds(self):
        r = ReadResult(file_name="x")
        r.counts = {"json_total": 900, "dxf_total": 1000, "dxf_has_entities": True, "json_model": 500, "dxf_model": 500}
        r.text_stats = {"ok": 90, "fail": 10}
        r.ref_stats = {"块定义": {"ok": 90, "missing": 0, "ambiguous": 10}}
        _judge_completeness(r)
        self.assertEqual(len(r.issues), 3)
        self.assertTrue(r.incomplete)

    def test_complete(self):
        r = ReadResult(file_name="x")
        r.counts = {"json_total": 1000, "dxf_total": 990, "dxf_has_entities": False, "json_model": 500, "dxf_model": 0}
        r.text_stats = {"ok": 1000, "fail": 1}
        _judge_completeness(r)
        self.assertEqual(r.issues, [])


class _FakeDoc:
    def __init__(self, blocks, layers, proxies):
        self.blocks = {i: type("B", (), {"name": n})() for i, n in enumerate(blocks)}
        self.layers = {i: n for i, n in enumerate(layers)}
        self.proxies = proxies


class TestWhole(unittest.TestCase):
    def _rr(self, doc, issues=()):
        r = ReadResult(file_name="x")
        r.doc, r.issues = doc, list(issues)
        return r

    def test_unsupported(self):
        out = whole_checks(self._rr(_FakeDoc(["A$C1"], ["0", "墙"], [])), None)
        self.assertEqual(out["status"], "格式不支持")

    def test_incomplete_export_only_instances(self):
        p = type("E", (), {"class_name": "TCH_OPENING"})()
        out = whole_checks(self._rr(_FakeDoc(["$DorLib2D$00000001"], ["WALL", "WINDOW", "STAIR"], [p] * 3)), None)
        self.assertEqual(out["status"], "导出不完整")
        self.assertIn("R4", out["issues"][0]["affected_rules"])
        ok = whole_checks(self._rr(_FakeDoc(["$DorLib2D$00000001"], ["WALL", "WINDOW", "STAIR"], [])), None)
        self.assertEqual(ok["status"], "正常")   # 只有类定义、没有实例 → 不算

    def test_read_incomplete(self):
        out = whole_checks(self._rr(_FakeDoc(["$DorLib2D$1"], ["WALL", "WINDOW", "STAIR"], []), ["文字解码失败 10%"]), None)
        self.assertEqual(out["status"], "读取不全")


class TestParsers(unittest.TestCase):
    def test_floors(self):
        self.assertEqual(cn_to_int("十六"), 16)
        self.assertEqual(cn_to_int("二十"), 20)
        self.assertEqual(parse_floors("三～十五层、十七～三十层平面图")[0], list(range(3, 16)) + list(range(17, 31)))
        self.assertEqual(parse_floors("负一层平面图")[0], [-1])
        self.assertEqual(parse_floors("屋顶平面图")[0], [])
        self.assertEqual(parse_floors("标准层平面图"), ([], "标准层（未写层号）"))

    def test_units(self):
        self.assertEqual(to_meters("900", None), 0.9)
        self.assertEqual(to_meters("1.10", "m"), 1.1)
        self.assertEqual(to_meters("1100", "mm"), 1.1)
        self.assertIsNone(to_meters("45", None))           # 单位不明确 → None

    def test_elev(self):
        self.assertEqual(parse_elev("±0.000"), 0.0)
        self.assertEqual(parse_elev("%%p0.000"), 0.0)
        self.assertEqual(parse_elev("-0.450"), -0.45)
        self.assertEqual(parse_elev("5.80"), 5.8)
        self.assertIsNone(parse_elev("H+0.300"))

    def test_step_text(self):
        a = parse_step_text("260X8=2080")
        self.assertEqual((a["size_mm"], a["count"], a["order"], a["consistent"]), (260, 8, "宽在前", True))
        b = parse_step_text("7X220=1540")
        self.assertEqual((b["size_mm"], b["count"], b["order"]), (220, 7, "级数在前"))
        c = parse_step_text("270×7=1900")
        self.assertFalse(c["consistent"])                  # 乘积不自洽如实标注
        self.assertEqual(parse_step_text("166.67*9=1500")["size_mm"], 166.67)
        self.assertIsNone(parse_step_text("18x2=36"))      # 非楼梯标注

    def test_classify_tread_riser(self):
        self.assertEqual(classify("水平", "详图", True, 260)[0], "踏步宽")
        self.assertEqual(classify("竖直", "平面", True, 270)[0], "踏步宽")
        self.assertEqual(classify("竖直", "剖面", False, 150)[0], "踢面高")
        self.assertEqual(classify("竖直", "详图", True, 150)[0], "区分不了")
        self.assertEqual(classify("竖直", None, False, 150)[0], "区分不了")
        self.assertEqual(classify("水平", "平面", False, 150)[0], "区分不了")   # 数值与方向矛盾
        self.assertEqual(classify("斜向", "平面", False, 260)[0], "区分不了")

    def test_door_code(self):
        self.assertEqual(parse_code("M0921"), ("含尺寸", 900))
        self.assertEqual(parse_code("TLM1523"), ("含尺寸", 1500))
        self.assertEqual(parse_code("FM甲1021"), ("含尺寸", 1000))
        self.assertEqual(parse_code("MM1")[0], "自定义")
        self.assertEqual(parse_code("LC2")[0], "非门编号")
        self.assertEqual(parse_code(None)[0], "缺编号")
        self.assertEqual(room_category("主卧"), "卧室")
        self.assertEqual(room_category("卫"), "卫生间")
        self.assertEqual(room_category("合用前室"), "公共")


def _wt(text, x, y, h=482.0):
    return WText(text=text, p=(x, y), layer="PUB_TEXT", kind="TEXT", height=h, rotation=0.0, path=(), status="ok")


class TestParagraphs(unittest.TestCase):
    def test_mixed_fragments_on_one_baseline(self):
        # 10/21 验收：D1 设计说明"4""、所有楼面外墙的窗台低于""900""，应加护窗栏杆。"为四个同基线 TEXT，数字片段曾被漏拼
        ts = [_wt("4", -291, 0, 499), _wt("、所有楼面外墙的窗台低于", 0, 0), _wt("900", 4206, 0, 499), _wt("，应加护窗栏杆。", 5081, 0)]
        self.assertEqual([p.text for p in build_paragraphs(ts)], ["4、所有楼面外墙的窗台低于900，应加护窗栏杆。"])

    def test_e2_stair_rail_sentence(self):
        h = 311.0
        ts = [_wt("3", -532, 0, 256), _wt("、", -350, 0, 256), _wt("楼梯栏杆高度", 0, 0, h), _wt("900", 1420, 0, h),
              _wt("，靠楼梯井一侧水平扶手长度超过", 1998, 0, h), _wt("500", 5653, 0, h), _wt("时，其高度不得小于", 6169, 0, h),
              _wt("1050", 8300, 0, h)]
        txt = build_paragraphs(ts)[0].text
        self.assertEqual(txt, "3、楼梯栏杆高度900，靠楼梯井一侧水平扶手长度超过500时，其高度不得小于1050")
        r = extract_rails([Para(text=txt, p=(0, 0), layer="0")], lambda p: {"view": ""})[0]
        self.assertEqual((r["handrail_m"], r["horizontal_m"]), (0.9, 1.05))

    def test_unknown_height_fragment(self):
        # S2：正文片段字高在 JSON 中为 inf（读成 0），编号片段字高 500，同一插入点
        ts = [_wt("4", 0, 0, 500), _wt("、栏杆应以坚固的材料制作", 0, 0, 0.0)]
        self.assertEqual(build_paragraphs(ts)[0].text, "4、栏杆应以坚固的材料制作")

    def test_far_fragment_not_joined(self):
        ts = [_wt("卧室", 0, 0, 300), _wt("900", 5000, 0, 300)]
        self.assertEqual(sorted(p.text for p in build_paragraphs(ts)), ["900", "卧室"])


class TestNotes(unittest.TestCase):
    def _where(self, p):
        return {"view": ""}

    def test_facts(self):
        paras = [Para(text="4、建筑层数：3层，建筑高度 14.15 m", p=(0, 0), layer="0"),
                 Para(text="首层层高3.6米，二~三层层高3.0米", p=(0, 0), layer="0")]
        f = extract_facts(paras, self._where)
        self.assertEqual(f["floors"][0]["value"], 3)
        self.assertEqual(f["height"][0]["value_m"], 14.15)
        hs = [(x["value_m"], x["floor"]["from"], x["floor"]["to"]) for x in f["storey_heights"]]
        self.assertIn((3.6, 1, 1), hs)
        self.assertIn((3.0, 2, 3), hs)
        g = extract_facts([Para(text="1、地下室层高3.60m,首层层高3.30m", p=(0, 0), layer="0")], self._where)
        self.assertEqual([(x["value_m"], x["floor"]["from"]) for x in g["storey_heights"]], [(3.6, -1), (3.3, 1)])

    def test_rails(self):
        paras = [Para(text="楼梯栏杆高度900，靠楼梯井一侧水平扶手长度超过500时，其高度不得小于1050。", p=(0, 0), layer="0"),
                 Para(text="阳台栏杆详见图集05J403-1。", p=(0, 0), layer="0"),
                 Para(text="凸窗窗台低于900时应设护窗栏杆，高度900。", p=(0, 0), layer="0")]
        r = extract_rails(paras, self._where)
        stair = [x for x in r if x["category"] == "stair"][0]
        self.assertEqual((stair["handrail_m"], stair["horizontal_m"], stair["horizontal"]), (0.9, 1.05, True))
        bal = [x for x in r if x["category"] == "balcony"][0]
        self.assertTrue(bal["atlas"])
        self.assertEqual(bal["heights"], [])                     # 未写高度 → 规则层判需核对
        self.assertEqual(classify_rail("落地窗处设护窗栏杆，高度1100"), "window")   # 不属 R2


if __name__ == "__main__":
    unittest.main()
