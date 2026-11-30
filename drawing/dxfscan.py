# -*- coding: utf-8 -*-
"""容错读取 dwg2dxf 输出的 DXF（只取核对与补文字所需的信息）。

为什么不直接用 ezdxf.read / recover：LibreDWG 0.13.3 输出的 DXF 有结构缺陷——
文字值内含原始换行（GBK 多行文字）、\\U+XXXX 转义被 250 字符分段截断在两个组码之间，
导致 ezdxf 在 10 份开发图中有 3 份报"Invalid group code"无法打开。这里逐行扫描组码：
- 每行先试 UTF-8、失败再按 GBK 解码（规则文档第六部分第 2 条）；
- 组码行不是整数时，视为上一个值的续行（还原值中的换行）；
- 多行文字把各段（组码 3、1）先拼接再处理转义。
"""
import re
from collections import Counter
from dataclasses import dataclass, field

from drawing.dwgjson import decode_cad_escapes

_INT_RE = re.compile(r"-?\d+")

TEXT_TYPES = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}
NON_GRAPHIC = {"BLOCK", "ENDBLK", "SEQEND", "SECTION", "ENDSEC", "EOF"}


@dataclass
class DxfEntity:
    type: str
    section: str
    block: str = ""         # 所在块名（BLOCKS 段内）
    layer: str = ""
    x: float | None = None
    y: float | None = None
    height: float | None = None
    text: str | None = None


@dataclass
class DxfScan:
    ok: bool = False
    sections: list = field(default_factory=list)
    entities: list = field(default_factory=list)   # 只含图形图元（BLOCK/ENDBLK/SEQEND 不算）
    bad_lines: int = 0          # UTF-8 与 GBK 都解不了的行
    continuation_lines: int = 0
    error: str = ""

    @property
    def has_entities_section(self):
        return "ENTITIES" in self.sections

    def count(self, section=None, exclude=()):
        return sum(1 for e in self.entities if (section is None or e.section == section) and e.type not in exclude)

    def type_counts(self, section=None):
        return Counter(e.type for e in self.entities if section is None or e.section == section)


def _decode_lines(raw):
    out, bad = [], 0
    for ln in raw.split(b"\n"):
        ln = ln.rstrip(b"\r")
        try:
            out.append(ln.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                out.append(ln.decode("gbk"))
            except UnicodeDecodeError:
                out.append(ln.decode("gbk", "replace"))
                bad += 1
    return out, bad


def _f(v):
    try:
        return float(v.strip())
    except (ValueError, AttributeError):
        return None


def scan(path):
    res = DxfScan()
    try:
        with open(path, "rb") as f:
            lines, res.bad_lines = _decode_lines(f.read())
        while lines and not lines[-1].strip():   # 文件末尾的空行
            lines.pop()
    except OSError as e:
        res.error = f"无法读取 DXF：{e}"
        return res
    tags = []
    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if _INT_RE.fullmatch(s) and i + 1 < n:
            tags.append([int(s), lines[i + 1]])
            i += 2
        else:
            if tags:
                tags[-1][1] += "\n" + lines[i]
                res.continuation_lines += 1
            i += 1

    section, block, cur, parts1, parts3 = "", "", None, [], []
    expect_section_name = False

    def flush():
        if cur is None:
            return
        if cur.type in TEXT_TYPES:
            raw = "".join(parts3) + "".join(parts1)
            cur.text = decode_cad_escapes(raw)
        if cur.type not in NON_GRAPHIC and section in ("ENTITIES", "BLOCKS"):
            res.entities.append(cur)

    for code, val in tags:
        if code == 0:
            flush()
            v = val.strip()
            cur, parts1, parts3 = None, [], []
            if v == "SECTION":
                expect_section_name = True
                continue
            if v == "ENDSEC":
                section, block = "", ""
                continue
            cur = DxfEntity(type=v, section=section, block=block)
            continue
        if expect_section_name and code == 2:
            section = val.strip()
            res.sections.append(section)
            expect_section_name = False
            continue
        if cur is None:
            continue
        if cur.type == "BLOCK" and code == 2:
            block = val.strip()
            cur.block = block
        elif code == 8:
            cur.layer = val.strip()
        elif code == 10:
            cur.x = _f(val)
        elif code == 20:
            cur.y = _f(val)
        elif code == 40 and cur.height is None:
            cur.height = _f(val)
        elif code == 1:
            parts1.append(val)
        elif code == 3 and cur.type == "MTEXT":
            parts3.append(val)
    flush()
    res.ok = True
    return res
