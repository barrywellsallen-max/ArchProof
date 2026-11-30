# -*- coding: utf-8 -*-
"""配方导出、防泄漏检查、往返自检与示例库单元测试。

运行：.venv\\Scripts\\python -m unittest tests.unit.test_regbuild_recipe -v
"""
import json
from pathlib import Path
import re
import tempfile
import unittest

from retrieval import build_kb, config
from retrieval.regbuild import recipe
from retrieval.v2tools import common, store

ROOT = config.ROOT
INTERNAL_LIB = store.LIB
REGS_DIR = ROOT / "regulations"
RECIPE_DIR = REGS_DIR / "配方"
EXAMPLE_LIB = REGS_DIR / "示例" / "规范库"

HANZI_8_RE = re.compile(r"[\u4e00-\u9fff]{8,}")

# 白名单字段（方案第 4.2 节与防泄漏规则）：允许出现连续汉字
WHITELIST_KEYS = {
    "规范名称",
    "标题",
    "标题文字",
    "编号",
    "名称",
    "列表头",
    "行表头",
    "强制性标注",
    "替代条文",
}

# 规范清单与记录骨架中来自内部清单/状态枚举的固定说明字符串（不含任何条文正文）
KNOWN_METADATA_KEYS = {"页码说明", "说明", "源文件状态"}
KNOWN_METADATA_HANZI8 = {
    "版本时效性校验样本；不参与问答检索，仍可通过条文精确查询查到",
    "已废止；版本时效性校验样本",
    "页码来自非官方版本（PDF 页眉为“Page x of 50”，由网页阅读器打印生成），与正式出版物不一致；界面展示时不显示页码",
    "页码来自非官方版本（网络整理的 Word 导出电子版，PDF 页码比印刷页码大 1），与正式出版物不一致；界面展示时不显示页码",
}

# 第三步第 2 条经逐条核查的已知命中（均为表名/表头在 OCR 原文中出现，或章节标题匹配自身标题记录）
ALLOWED_BODY_SUBSTR_KEYS = {"名称", "列表头", "行表头", "标题", "标题文字"}


def _walk_json_strings(obj, path="", key_name=""):
    """递归遍历 JSON 中的所有字符串，产出 (路径, 所属键名, 字符串)。"""
    if isinstance(obj, str):
        yield path, key_name, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_json_strings(v, f"{path}.{k}" if path else k, k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_json_strings(v, f"{path}[{i}]", key_name)


class TestFingerprintAndTokens(unittest.TestCase):
    """第一步：指纹与数值用词序列（全部使用虚构句，不复制真实条文）。"""

    def test_tokens_number_change(self):
        a = "3.2.1 虚构通道净宽度不应小于1.40m，坡度≤8%，误差±5‰。"
        b = "3.2.1 虚构通道净宽度不应小于1.50m，坡度≤8%，误差±5‰。"
        c = "3.2.1 虚构通道净宽度不应小于1.40m，坡度<8%，误差±5‰。"
        d = "3.2.1 虚构通道净宽度不应小于1.40m，坡度≤8‰，误差±5‰。"
        self.assertNotEqual(recipe.tokens(a, "3.2.1"), recipe.tokens(b, "3.2.1"))
        self.assertNotEqual(recipe.tokens(a, "3.2.1"), recipe.tokens(c, "3.2.1"))
        self.assertNotEqual(recipe.tokens(a, "3.2.1"), recipe.tokens(d, "3.2.1"))

    def test_tokens_normative_words_and_categories(self):
        pairs = [
            ("4.1.1 虚构仓库应设自动喷水装置。", "4.1.1 虚构仓库宜设自动喷水装置。"),
            ("4.1.1 虚构走廊不应堆放杂物。", "4.1.1 虚构走廊不宜堆放杂物。"),
            ("4.1.1 虚构物品属于丙类。", "4.1.1 虚构物品属于丁类。"),
            ("4.1.1 虚构耐火等级为一级。", "4.1.1 虚构耐火等级为二级。"),
            ("4.1.1 虚构出口必须直通室外。", "4.1.1 虚构出口严禁直通室外。"),
            ("4.1.1 虚构构件不得采用木材。", "4.1.1 虚构构件可采用木材。"),
        ]
        for s1, s2 in pairs:
            self.assertNotEqual(recipe.tokens(s1, "4.1.1"), recipe.tokens(s2, "4.1.1"), f"{s1} vs {s2}")
        # "不应"先匹配两字词，不得拆成"不"+"应"后与"应"等价
        self.assertEqual(recipe.tokens("虚构设备不应设开关。", "无"), ["不应"])
        self.assertEqual(recipe.tokens("虚构设备应设开关。", "无"), ["应"])

    def test_tokens_same_fingerprint_diff_on_punctuation_or_ordinary_char(self):
        base = "5.1.1 虚构房间门扇开启方向应朝向疏散通道，且宽度不应小于0.9m。"
        punct_changed = "5.1.1 虚构房间门扇开启方向应朝向疏散通道；且宽度不应小于0.9m！"
        char_changed = "5.1.1 虚构房间门扇开启方向应朝向逃生通道，且宽度不应小于0.9m。"
        self.assertEqual(recipe.tokens(base, "5.1.1"), recipe.tokens(punct_changed, "5.1.1"))
        self.assertEqual(recipe.tokens(base, "5.1.1"), recipe.tokens(char_changed, "5.1.1"))
        self.assertNotEqual(recipe.fingerprint(base, "5.1.1"), recipe.fingerprint(punct_changed, "5.1.1"))
        self.assertNotEqual(recipe.fingerprint(base, "5.1.1"), recipe.fingerprint(char_changed, "5.1.1"))

    def test_fingerprint_invariant_to_width_whitespace_newlines_and_prefix(self):
        a = "6.2.3 虚构管道直径≥100mm，间距不应大于2.5m。"
        b = "6.2.3　虚构管道直径 ≥ １００ mm，\n  间距不应大于 ２．５m。"
        c = "虚构管道直径≥100mm，间距不应大于2.5m。"
        self.assertEqual(recipe.fingerprint(a, "6.2.3"), recipe.fingerprint(b, "6.2.3"))
        self.assertEqual(recipe.fingerprint(a, "6.2.3"), recipe.fingerprint(c, "6.2.3"))
        self.assertEqual(recipe.tokens(a, "6.2.3"), recipe.tokens(b, "6.2.3"))

    def test_subscript_and_latex_equivalence_positive(self):
        # 下标等价
        a = "6.5.5 虚构构件燃烧性能不应低于B₁级，系数γ₀应为1.0。"
        b = "6.5.5 虚构构件燃烧性能不应低于B1级，系数γ0应为1.0。"
        c = "6.5.5 虚构构件燃烧性能不应低于B_{1}级，系数γ_{0}应为1.0。"
        self.assertEqual(recipe.fingerprint(a, "6.5.5"), recipe.fingerprint(b, "6.5.5"))
        self.assertEqual(recipe.fingerprint(a, "6.5.5"), recipe.fingerprint(c, "6.5.5"))
        self.assertEqual(recipe.tokens(a, "6.5.5"), recipe.tokens(b, "6.5.5"))

        # LaTeX 上标与希腊字母等价
        s1 = "8.3.2 虚构电阻值应为2.5×10⁴Ω～1.0×10⁹Ω，系数ψ₁应满足要求。"
        s2 = "8.3.2 虚构电阻值应为2.5×10^4Omega～1.0×10^9Omega，系数psi1应满足要求。"
        s3 = r"8.3.2 虚构电阻值应为2.5\times10^{4}\Omega～1.0\times10^{9}\Omega，系数\psi_{1}应满足要求。"
        self.assertEqual(recipe.fingerprint(s1, "8.3.2"), recipe.fingerprint(s2, "8.3.2"))
        self.assertEqual(recipe.fingerprint(s1, "8.3.2"), recipe.fingerprint(s3, "8.3.2"))
        self.assertEqual(recipe.tokens(s1, "8.3.2"), recipe.tokens(s2, "8.3.2"))

        # 公式中 ξ 写法等价，且不误伤英文单词中的 xi/mu
        f1 = "5.3.3 虚构auxiliary通道exit处multi指标ξ₀不应小于1.0。"
        f2 = "5.3.3 虚构auxiliary通道exit处multi指标xi0不应小于1.0。"
        self.assertEqual(recipe.fingerprint(f1, "5.3.3"), recipe.fingerprint(f2, "5.3.3"))

    def test_normalization_negative_cases(self):
        # 上标不得压成普通数字：10⁵ != 105，m² != m2，10⁵ != 10⁴
        self.assertNotEqual(recipe.tokens("压力10⁵Pa", "无"), recipe.tokens("压力105Pa", "无"))
        self.assertNotEqual(recipe.tokens("面积10m²", "无"), recipe.tokens("面积10m2", "无"))
        self.assertNotEqual(recipe.tokens("压力10⁵Pa", "无"), recipe.tokens("压力10⁴Pa", "无"))
        # 单位字母识别错误：10.0lx != 10.01x
        self.assertNotEqual(recipe.tokens("照度不应低于10.0lx", "无"), recipe.tokens("照度不应低于10.01x", "无"))
        # 比较符变化：≥ != ≤
        self.assertNotEqual(recipe.tokens("坡度≥8%", "无"), recipe.tokens("坡度≤8%", "无"))
        # 破折号与"一"混淆不得归一化抹平
        self.assertNotEqual(recipe.tokens("采用虚构—水系统", "无"), recipe.tokens("采用虚构一水系统", "无"))

    def test_non_table_text_wrapped_reference_and_caption(self):
        # 正例：换行后以表号开头的引用句不应被当作表题行丢弃
        text = (
            "6.14.2 虚构屋面坡度应符合\n"
            "表6.14.2的规定，并应符合下列规定：\n"
            "1 结构找坡不应小于3%；\n"
            "2 卷材屋面坡度不应小于1%。\n"
            "表6.14.2 虚构排水坡度表\n"
            "屋面类别 | 坡度\n"
            "平屋面 | ≥2%"
        )
        ntt = recipe.non_table_text({"原文文字": text, "条文号": "6.14.2"})
        self.assertIn("表6.14.2的规定", ntt)
        self.assertIn("结构找坡不应小于3%", ntt)
        self.assertIn("卷材屋面坡度不应小于1%", ntt)
        # 反例：真正的表题行及表内数值仍被去掉
        self.assertNotIn("虚构排水坡度表", ntt)
        self.assertNotIn("≥2%", ntt)

    def test_non_table_text_wrapped_post_table_clause_and_notes(self):
        # 表格后跨行折行的正文款应恢复退出表格；表格编号表注（注：1、2）应去掉
        text = (
            "6.9.1 虚构设施应符合下列规定：\n"
            "1 不应作为出口；\n"
            "2 候梯厅深度应符合表6.9.1的规定；\n"
            "表6.9.1 虚构深度表\n"
            "类别 | 深度\n"
            "单台 | ≥1.5m\n"
            "注：B为虚构轿厢深度。\n"
            "3 虚构设备不应在转角处贴邻布置且不宜被环绕\n"
            "设置；\n"
            "4 虚构机房应有隔热措施。"
        )
        ntt = recipe.non_table_text({"原文文字": text, "条文号": "6.9.1"})
        self.assertIn("3虚构设备不应在转角处贴邻布置", ntt.replace(" ", ""))
        self.assertIn("4虚构机房应有隔热措施", ntt.replace(" ", ""))
        self.assertNotIn("≥1.5m", ntt)
        self.assertNotIn("轿厢深度", ntt)

        # 表注连续编号（注：1、2、3）不得误判为正文款
        note_text = (
            "3.0.1 虚构分类应符合表3.0.1的规定。\n"
            "表3.0.1 虚构分类表\n"
            "类型 | 数值\n"
            "甲 | 100\n"
            "注：1 第一条表注说明。\n"
            "2 第二条表注说明不应计入正文。\n"
            "3 第三条表注说明可不计入正文。"
        )
        ntt2 = recipe.non_table_text({"原文文字": note_text, "条文号": "3.0.1"})
        self.assertEqual(ntt2, "虚构分类应符合表3.0.1的规定。")

    def test_normalize_stored_text_positive_and_negative(self):
        # 正例：写库前把 10^4Omega / Omega / psi / xi 转为 Unicode，保留下标 B1/γ0 不改回下标
        src = "8.3.2 电阻为2.5×10^4Omega～1.0×10^9Omega及10Omega，psi1、psi2与xi0i，且等级为B1、系数γ0和105。"
        out = recipe.normalize_stored_text(src)
        self.assertEqual(
            out,
            "8.3.2 电阻为2.5×10⁴Ω～1.0×10⁹Ω及10Ω，ψ1、ψ2与ξ0i，且等级为B1、系数γ0和105。",
        )
        # 反例：英文单词 auxiliary / exit、已转换的上标 10⁵、普通数字 105 均不被误改
        keep = "虚构auxiliary通道exit出口，压力10⁵Pa与普通编号105、等级B1、系数γ0。"
        self.assertEqual(recipe.normalize_stored_text(keep), keep)
        self.assertNotEqual(recipe.normalize_stored_text("10^5"), "105")
        self.assertEqual(recipe.normalize_stored_text("10^5"), "10⁵")

    def test_bare_latex_fonts_positive_and_negative(self):
        # 正例：裸 mathrm / mathbf / mathit / operatorname 去掉命令保留单位与字母，且校验一致
        raw = "3.8.1 扶手高度应为850mathrmmm～900mathrmmm，场强不应大于30mathrmA/m，标识mathbfA与mathitB、operatorname{sin}。"
        clean = "3.8.1 扶手高度应为850mm～900mm，场强不应大于30A/m，标识A与B、sin。"
        self.assertEqual(recipe.normalize_stored_text(raw), clean)
        self.assertEqual(recipe.fingerprint(raw, "3.8.1"), recipe.fingerprint(clean, "3.8.1"))
        self.assertEqual(recipe.tokens(raw, "3.8.1"), recipe.tokens(clean, "3.8.1"))

        # 反例：正文中的 text、context、plain text 及普通数字不得被误改
        keep = "3.8.2 原text说明与context文档、plain text100及编号850不应改动。"
        self.assertEqual(recipe.normalize_stored_text(keep), keep)

    def test_figure_two_tier_selection_and_linewrap_independence(self):
        # 单行/折行的表注提取与指纹在含表注、不含表注两套下均与换行位置无关
        ref_wrapped = (
            "4.2.1 虚构间距不应小于表4.2.1的规定。\n"
            "表4.2.1 虚构间距表\n"
            "甲类 | 25\n"
            "注：1 第一条\n"
            "表注折行部分。\n"
            "2 第二条表注不应小于10m。"
        )
        ref_single = (
            "4.2.1 虚构间距不应小于表4.2.1的规定。\n"
            "表4.2.1 虚构间距表\n"
            "甲类 | 25\n"
            "注：1 第一条表注折行部分。\n"
            "2 第二条表注不应小于10m。"
        )
        rec_w = {"原文文字": ref_wrapped, "条文号": "4.2.1"}
        rec_s = {"原文文字": ref_single, "条文号": "4.2.1"}
        ntt_notes_w = recipe.non_table_text(rec_w, include_notes=True)
        ntt_notes_s = recipe.non_table_text(rec_s, include_notes=True)
        ntt_plain_w = recipe.non_table_text(rec_w, include_notes=False)
        ntt_plain_s = recipe.non_table_text(rec_s, include_notes=False)
        self.assertEqual(ntt_notes_w, ntt_notes_s)
        self.assertEqual(ntt_plain_w, ntt_plain_s)
        self.assertTrue(ntt_notes_w.startswith("虚构间距不应小于表4.2.1的规定。注：1"))
        self.assertNotIn("25", ntt_notes_w)
        self.assertEqual(ntt_plain_w, "虚构间距不应小于表4.2.1的规定。")

        fig_entry = {
            "含表注非表格文字指纹": recipe.fingerprint(ntt_notes_s, "无")[0],
            "含表注非表格文字序列": recipe.tokens(ntt_notes_s, "无"),
            "非表格文字指纹": recipe.fingerprint(ntt_plain_s, "无")[0],
            "非表格文字序列": recipe.tokens(ntt_plain_s, "无"),
        }

        # ① 含表注“一致” → 选 ①
        tier1, text1, _ = recipe.grade_figure(ref_wrapped, "4.2.1", fig_entry)
        self.assertEqual(tier1, "一致")
        self.assertEqual(text1, ntt_notes_s)

        # ① 仅“数值一致”、②“一致” → 选 ②（保一致档位，不含表注；只改非记号汉字“折行→折列”）
        typo_note = ref_single.replace("折行", "折列")
        tier2, text2, _ = recipe.grade_figure(typo_note, "4.2.1", fig_entry)
        self.assertEqual(tier2, "一致")
        self.assertEqual(text2, ntt_plain_s)

        # ①② 都只有“数值一致” → 选 ①（保留表注）
        typo_both = typo_note.replace("间距", "距离")
        tier3, text3, _ = recipe.grade_figure(typo_both, "4.2.1", fig_entry)
        self.assertEqual(tier3, "数值一致")
        self.assertIn("注：1", text3)

        # ①② 均不通过 → 数值不一致
        bad = typo_note.replace("10m", "20m").replace("表4.2.1", "表9.9.9")
        tier4, _, _ = recipe.grade_figure(bad, "4.2.1", fig_entry)
        self.assertEqual(tier4, "数值不一致")


class TestFakeExportAndVerify(unittest.TestCase):
    """不依赖内部规范库与原 PDF 的导出、分段与四档校验回归测试。"""

    def _make_fake_lib(self, root: Path) -> Path:
        lib = root / "规范库"
        std_dir = lib / "GB99999-2099"
        (std_dir / "图表").mkdir(parents=True, exist_ok=True)
        catalog = [
            {
                "规范名称": "虚构建筑测试规范",
                "规范编号": "GB 99999-2099",
                "记录ID前缀": "T01",
                "目录": "GB99999-2099",
                "状态": "现行有效",
                "实施日期": "2099-01-01",
                "废止信息": None,
                "是否参与问答检索": True,
                "页码说明": "",
                "记录数": 4,
                "章节目录": [{"编号": "1", "标题": "总则", "记录ID": "T01.HEADING.001", "节": []}],
            }
        ]
        (lib / "规范清单.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
        (lib / "替代对照表.json").write_text("[]", encoding="utf-8")
        records = {
            "T01.HEADING.001": {
                "记录ID": "T01.HEADING.001",
                "规范名称": "虚构建筑测试规范",
                "规范编号": "GB 99999-2099",
                "资料类型": "章节标题",
                "条文号": "无",
                "PDF文件页码": "1",
                "分段": "1/1",
                "文字差异待复核": "0处",
                "表格或公式版面": "普通文字",
                "源文件状态": "现行有效",
                "状态来源": "测试",
                "实施日期": "2099-01-01",
                "强制性标注": "非编号条文",
                "替代条文": "无",
                "附图": "无",
                "原文文字": "1 总则",
            },
            "T01.C.1.0.1": {
                "记录ID": "T01.C.1.0.1",
                "规范名称": "虚构建筑测试规范",
                "规范编号": "GB 99999-2099",
                "资料类型": "规范条文",
                "条文号": "1.0.1",
                "PDF文件页码": "1",
                "分段": "1/1",
                "文字差异待复核": "0处",
                "表格或公式版面": "普通文字",
                "源文件状态": "现行有效",
                "状态来源": "测试",
                "实施日期": "2099-01-01",
                "强制性标注": "非强制",
                "替代条文": "无",
                "附图": "无",
                "原文文字": "1.0.1 虚构条文甲应满足3.0m。",
            },
            "T01.C.1.0.2.PART01": {
                "记录ID": "T01.C.1.0.2.PART01",
                "规范名称": "虚构建筑测试规范",
                "规范编号": "GB 99999-2099",
                "资料类型": "规范条文",
                "条文号": "1.0.2",
                "PDF文件页码": "2",
                "分段": "1/2",
                "文字差异待复核": "0处",
                "表格或公式版面": "普通文字",
                "源文件状态": "现行有效",
                "状态来源": "测试",
                "实施日期": "2099-01-01",
                "强制性标注": "非强制",
                "替代条文": "无",
                "附图": "无",
                "原文文字": "1.0.2 虚构第一段不宜小于2m。",
            },
            "T01.C.1.0.2.PART02": {
                "记录ID": "T01.C.1.0.2.PART02",
                "规范名称": "虚构建筑测试规范",
                "规范编号": "GB 99999-2099",
                "资料类型": "规范条文",
                "条文号": "1.0.2",
                "PDF文件页码": "2",
                "分段": "2/2",
                "文字差异待复核": "0处",
                "表格或公式版面": "普通文字",
                "源文件状态": "现行有效",
                "状态来源": "测试",
                "实施日期": "2099-01-01",
                "强制性标注": "非强制",
                "替代条文": "无",
                "附图": "无",
                "原文文字": "虚构第二段必须≥5%。",
            },
        }
        (std_dir / "校对库.txt").write_text(store.merged_text(records), encoding="utf-8")
        return lib

    def test_export_without_pdf_and_verify_four_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            lib = self._make_fake_lib(tmp_path / "src")
            out = tmp_path / "out"
            exp = recipe.export_recipes(lib_dir=lib, out_dir=out, pdf_dir=tmp_path / "missing_pdfs")
            self.assertFalse(exp["参考PDF可读"])
            self.assertEqual(exp["记录数"], 4)

            r_json = json.loads((out / "配方" / "GB99999-2099.json").read_text(encoding="utf-8"))
            self.assertTrue(r_json["参考PDF"]["需定位"])
            part_counts = [x["分段数"] for x in r_json["记录"] if "PART" in x["骨架"]["记录ID"]]
            self.assertEqual(part_counts, [2, 2])

            # 往返全一致
            ver = recipe.verify_library(lib_dir=lib, recipe_dir=out / "配方")
            self.assertEqual(ver["四档计数"], {"一致": 4, "数值一致": 0, "数值不一致": 0, "缺失": 0})

            # 制造数值一致（改普通字）、数值不一致（改数字）、缺失（删 PART02）
            txt_p = lib / "GB99999-2099" / "校对库.txt"
            recs = common.kb.build_source_records(txt_p.read_text(encoding="utf-8"))
            recs["T01.C.1.0.1"]["原文文字"] = "1.0.1 虚构条目甲应满足3.0m。"
            recs["T01.C.1.0.2.PART01"]["原文文字"] = "1.0.2 虚构第一段不宜小于9m。"
            del recs["T01.C.1.0.2.PART02"]
            txt_p.write_text(store.merged_text(recs), encoding="utf-8")

            ver2 = recipe.verify_library(lib_dir=lib, recipe_dir=out / "配方")
            self.assertEqual(ver2["四档计数"], {"一致": 1, "数值一致": 1, "数值不一致": 1, "缺失": 1})


class TestAntiLeakagePublic(unittest.TestCase):
    """公开仓库可运行的防泄漏与示例库范围检查（不依赖内部规范库）。"""

    def test_recipes_exist_and_pass_whitelist_hanzi_check(self):
        recipe_files = sorted(p for p in RECIPE_DIR.glob("*.json"))
        self.assertEqual(len(recipe_files), 13)
        self.assertTrue((RECIPE_DIR / "说明.md").exists())

        for rf in recipe_files:
            data = json.loads(rf.read_text(encoding="utf-8"))
            for path, key, val in _walk_json_strings(data):
                if key in WHITELIST_KEYS:
                    if key in ("规范名称", "标题", "标题文字", "编号", "列表头"):
                        self.assertLessEqual(len(val), 40, f"{rf.name} {path}: {val!r}")
                    else:
                        # 强制性标注(<=67)、替代条文(<=68)、表格名称(<=48)、行表头(<=66)为实际清单/表头上限
                        self.assertLessEqual(len(val), 70, f"{rf.name} {path}: len={len(val)} {val!r}")
                    continue
                if key in KNOWN_METADATA_KEYS and val in KNOWN_METADATA_HANZI8:
                    continue
                self.assertIsNone(
                    HANZI_8_RE.search(val),
                    f"{rf.name} {path} (key={key}) 含连续 8 个以上汉字: {val!r}",
                )

    @unittest.skipUnless((EXAMPLE_LIB / "GB50016-2014/校对库.txt").is_file(), "公开仓库不含规范全文；本次保守排除示例正文")
    def test_example_library_scope_and_build(self):
        self.assertTrue((EXAMPLE_LIB / "规范清单.json").exists())
        self.assertTrue((EXAMPLE_LIB / "替代对照表.json").exists())
        # 已将可直接演示的示例索引入库，检查四个文本产物而非旧的“不含 build”假设。
        build = REGS_DIR / "示例" / "build"
        for name in ("知识库_父子分段.md", "原文校对库_合并.txt", "data/chunks.json", "data/source_records.json"):
            self.assertTrue((build / name).is_file(), name)

        cat = json.loads((EXAMPLE_LIB / "规范清单.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cat), 13)
        d13_dirs = [p.name for p in EXAMPLE_LIB.iterdir() if p.is_dir()]
        self.assertEqual(d13_dirs, ["GB50016-2014"])

        ex_recs = common.kb.build_source_records(
            (EXAMPLE_LIB / "GB50016-2014" / "校对库.txt").read_text(encoding="utf-8")
        )
        for c in cat:
            if c["记录ID前缀"] == "D13":
                self.assertEqual(c.get("生成方式"), "示例")
                self.assertEqual(c["记录数"], len(ex_recs))
            else:
                self.assertIs(c.get("本地已生成"), False)

        for rid, rec in ex_recs.items():
            self.assertTrue(rid.startswith("D13."), rid)
            if rec["资料类型"] == "规范条文":
                self.assertIn(rec["条文号"].split(".")[0], ("1", "2", "3"), rid)
            elif rec["资料类型"] == "章节标题":
                first = rec["原文文字"].strip().splitlines()[0].strip()
                m = re.match(r"^([0-9]+)(?![0-9])", first)
                self.assertIsNotNone(m, rid)
                self.assertIn(m.group(1), ("1", "2", "3"), rid)
            else:
                self.fail(f"示例库包含非条文/章节标题记录: {rid} ({rec['资料类型']})")

        fig_dir = EXAMPLE_LIB / "GB50016-2014" / "图表"
        fig_manifest = json.loads((fig_dir / "图表清单.json").read_text(encoding="utf-8"))
        self.assertTrue(set(fig_manifest.keys()).issubset(ex_recs.keys()))
        expected_pngs = {
            Path(s["路径"]).name
            for ent in fig_manifest.values()
            for ch in ent["图表"]
            for s in ch["截图"]
        }
        actual_pngs = {p.name for p in fig_dir.glob("*.png")}
        self.assertEqual(actual_pngs, expected_pngs)

    @unittest.skipUnless((EXAMPLE_LIB / "GB50016-2014/校对库.txt").is_file(), "公开仓库不含规范全文；本次保守排除示例正文")
    def test_example_library_contains_chapter_headings(self):
        ex_recs = common.kb.build_source_records(
            (EXAMPLE_LIB / "GB50016-2014" / "校对库.txt").read_text(encoding="utf-8")
        )
        headings = {
            rec["原文文字"].strip().splitlines()[0].strip()
            for rec in ex_recs.values()
            if rec["资料类型"] == "章节标题"
        }
        self.assertEqual(len(headings), 13)
        for expected in ("1总则", "2术语、符号", "3厂房和仓库"):
            self.assertIn(expected, headings)


@unittest.skipUnless((ROOT / "retrieval_migration/v2/规范库/GB50016-2014/校对库.txt").is_file(), "公开仓库不含规范全文；示例库不能替代完整内部库")
class TestInternalRoundtripAndLeakage(unittest.TestCase):
    """依赖内部规范库的往返自检、逐字节一致性与正文片段防泄漏检查。"""

    def test_catalog_and_replacement_identical_to_internal(self):
        for name in ("规范清单.json", "替代对照表.json"):
            self.assertEqual(
                (REGS_DIR / name).read_bytes(),
                (INTERNAL_LIB / name).read_bytes(),
                f"{name} 与内部文件不一致",
            )
        self.assertEqual(
            (EXAMPLE_LIB / "替代对照表.json").read_bytes(),
            (INTERNAL_LIB / "替代对照表.json").read_bytes(),
        )

    def test_roundtrip_verify_all_2977_consistent(self):
        ver = recipe.verify_library(lib_dir=INTERNAL_LIB, recipe_dir=RECIPE_DIR)
        self.assertEqual(
            ver["四档计数"],
            {"一致": 2977, "数值一致": 0, "数值不一致": 0, "缺失": 0},
        )
        self.assertEqual(
            ver["图表非表格文字四档计数"],
            {"一致": 137, "数值一致": 0, "数值不一致": 0, "缺失": 0},
        )

    def test_all_169_screenshot_boxes_located(self):
        total = 0
        for rf in sorted(RECIPE_DIR.glob("*.json")):
            data = json.loads(rf.read_text(encoding="utf-8"))
            self.assertFalse(data["参考PDF"]["需定位"], rf.name)
            for ent in data["图表"].values():
                for ch in ent["图表"]:
                    for s in ch["截图"]:
                        total += 1
                        self.assertFalse(s["需定位"], f"{rf.name} {s['路径']}")
                        self.assertEqual(len(s["截图框"]), 4)
                        self.assertLessEqual(s["匹配误差"], recipe.DEFAULT_MAE_THRESHOLD)
        self.assertEqual(total, 180)

    def test_no_20char_body_substring_in_recipes_or_other_files(self):
        _, recs = store.load_library(lib=INTERNAL_LIB)
        all_norms = [
            (rid, r["资料类型"], common.norm(common.strip_clause_prefix(r["原文文字"], r["条文号"])))
            for rid, r in recs.items()
        ]
        # 1. 配方 JSON 中：非白名单字段仅允许“表格相邻数字单元格经 common.norm 去间隔后拼接”的纯数字串；
        #    白名单字段仅允许表名/表头在原文中出现或章节标题匹配自身标题记录。
        for rf in sorted(RECIPE_DIR.glob("*.json")):
            data = json.loads(rf.read_text(encoding="utf-8"))
            for path, key, val in _walk_json_strings(data):
                nv = common.norm(val)
                if len(nv) < 20:
                    continue
                hits = [(rid, tp) for rid, tp, nb in all_norms if nv in nb]
                if not hits:
                    continue
                if key == "数值与用词序列":
                    self.assertRegex(
                        val,
                        r"^[≥≤><±]?\d+(?:\.\d+)*[%‰]?$",
                        f"{rf.name} {path} 数值序列异常命中: {val!r}",
                    )
                else:
                    self.assertIn(
                        key,
                        ALLOWED_BODY_SUBSTR_KEYS,
                        f"{rf.name} {path} 非白名单字段命中正文片段 {hits[:3]}: {val!r}",
                    )

        # 2. 示例库正文与内部 D13 逐条完全相同
        ex_recs = common.kb.build_source_records(
            (EXAMPLE_LIB / "GB50016-2014" / "校对库.txt").read_text(encoding="utf-8")
        )
        for rid, rec in ex_recs.items():
            self.assertEqual(rec, recs[rid], f"示例库记录 {rid} 与内部库不一致")

        # 3. 配方以外的 regulations/ 文本文件中不得出现非示例正文（不含章节标题）20 字以上片段
        non_ex_body_norms = [
            (rid, nb)
            for rid, tp, nb in all_norms
            if rid not in ex_recs and tp != "章节标题"
        ]
        for p in (
            REGS_DIR / "规范清单.json",
            REGS_DIR / "替代对照表.json",
            REGS_DIR / "README.md",
            RECIPE_DIR / "说明.md",
            EXAMPLE_LIB / "规范清单.json",
            EXAMPLE_LIB / "替代对照表.json",
        ):
            text = p.read_text(encoding="utf-8")
            if p.suffix == ".json":
                strings = [s for _, _, s in _walk_json_strings(json.loads(text))]
            else:
                strings = text.splitlines()
            for s in strings:
                ns = common.norm(s)
                if len(ns) < 20:
                    continue
                hits = [rid for rid, nb in non_ex_body_norms if ns in nb]
                self.assertEqual(hits, [], f"{p.name} 命中非示例正文 {hits[:3]}: {s!r}")

    def test_example_library_build_children_has_chapters(self):
        cat = json.loads((EXAMPLE_LIB / "规范清单.json").read_text(encoding="utf-8"))
        d13_only = []
        for item in cat:
            if item["记录ID前缀"] == "D13":
                item_copy = dict(item)
                item_copy.pop("本地已生成", None)
                d13_only.append(item_copy)
        self.assertEqual(len(d13_only), 1)
        ex_recs = common.kb.build_source_records(
            (EXAMPLE_LIB / "GB50016-2014" / "校对库.txt").read_text(encoding="utf-8")
        )
        children = build_kb.build_children(d13_only, ex_recs, lib=EXAMPLE_LIB)
        self.assertGreater(len(children), 0)
        seen_chapters = set()
        for _, (doc, level), content in children:
            self.assertEqual(doc, "D13")
            self.assertRegex(level, r"^[123]\s+\S+")
            self.assertIn(f"｜【层级】{level}｜", content)
            seen_chapters.add(level.split(" ", 1)[0])
        self.assertEqual(seen_chapters, {"1", "2", "3"})


if __name__ == "__main__":
    unittest.main()
