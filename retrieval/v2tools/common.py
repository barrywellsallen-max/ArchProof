# -*- coding: utf-8 -*-
"""v2 数据加工公用函数：读取现有校对库与知识库、文字归一化、差异定位。只读原始资料。"""
import difflib
import re

from retrieval import config, kb

WIDTH = str.maketrans({chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)})
# 中文标点 → 统一形态（仅用于比较，不写回数据）
# 句号、顿号、间隔号不并入其他标点：它们之间的混淆本身就是要核对的 OCR 差异
PUNCT = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "～": "~", "—": "-", "–": "-", "－": "-",
                       "〔": "[", "〕": "]", "【": "[", "】": "]", "∶": ":"})
STD_CODE_RE = re.compile(r"\b(GB/T|GB|JGJ/T|JGJ|CJJ/T|CJJ|JG/T|JG|CECS|DB\d*/T|DB\d*)\s*(\d)")

FIELDS = ["记录ID", "规范名称", "规范编号", "资料类型", "条文号", "PDF文件页码", "分段", "文字差异待复核",
          "表格或公式版面", "源文件状态", "状态来源", "实施日期", "强制性标注", "替代条文", "附图"]


def unify_std_codes(text):
    """规范编号统一为带空格写法：GB50016 → GB 50016。"""
    return STD_CODE_RE.sub(r"\1 \2", text)


ROMAN = {"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "Ⅴ": "V", "Ⅵ": "VI", "Ⅶ": "VII", "Ⅷ": "VIII",
         "Ⅸ": "IX", "Ⅹ": "X"}
SKIP = "　|_"  # 竖线：OCR 表格分隔符；下划线：OCR 的下标记号。均不参与比较


def norm(text):
    """比较用归一化：全半角、标点、空白、罗马数字写法统一，规范编号统一。"""
    return norm_keep_map(text)[0]


def norm_keep_map(text):
    """返回 (归一化文字, 每个归一化字符对应的原文下标, 规范编号统一后的原文)，用于把差异定位回原文。"""
    t = unify_std_codes(text)
    out, idx = [], []
    for i, ch in enumerate(t):
        c = ROMAN.get(ch) or ch.translate(WIDTH).translate(PUNCT)
        if c.isspace() or c in SKIP:
            continue
        for x in c:  # 罗马数字一个字符可能展开为多个
            out.append(x)
            idx.append(i)
    return "".join(out), idx, t


def strip_clause_prefix(body, cid):
    if cid and cid != "无":
        m = re.match(r"\s*" + re.escape(cid) + r"(?![0-9.])\s*", body)
        if m:
            return body[m.end():]
    return body


def load_records():
    return kb.build_source_records(config.SOURCE_TXT.read_text(encoding="utf-8"))


def load_kb():
    return kb.build_chunks(config.KB_MD.read_text(encoding="utf-8"))


def diff_ops(a, b):
    """a、b 为归一化文字；返回非 equal 的 opcode 列表。autojunk 关闭，避免长文本误对齐。"""
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return [op for op in sm.get_opcodes() if op[0] != "equal"], sm.ratio()


def serialize_record(rec):
    """按现有校对库格式输出一条记录（字段顺序不变）。"""
    lines = [f"{k}：{rec[k]}" for k in FIELDS if k in rec]
    extra = [k for k in rec if k not in FIELDS and k != "原文文字"]
    lines += [f"{k}：{rec[k]}" for k in extra]
    return "\n".join(lines) + "\n原文文字：\n" + rec["原文文字"].strip("\n") + "\n"
