# -*- coding: utf-8 -*-
"""从《文档时效性与强制性条文信息.docx》程序化解析强制性条文清单与废止清单（只读）。"""
import re

import docx

from retrieval.v2tools.ocr import PDF_DIR

DOCX = PDF_DIR / "文档时效性与强制性条文信息.docx"


def docx_paragraphs():
    d = docx.Document(DOCX)
    return [p.text.strip() for p in d.paragraphs if p.text.strip()]


def _items(s):
    """'5.1.1、8.1.4（1、3、4）、8.1.7' → [('5.1.1', None), ('8.1.4', [1,3,4]), ...]"""
    out = []
    for m in re.finditer(r"([0-9]+(?:\.[0-9]+){2})\s*(?:[（(]([0-9、,，\s]+)[）)])?", s):
        cid = m.group(1)
        parts = [int(x) for x in re.split(r"[、,，\s]+", m.group(2)) if x] if m.group(2) else None
        out.append((cid, parts))
    return out


def mandatory_list(code_nospace):
    """规范自身公告中列为强制性条文的条（款），如 GB50096-2011。"""
    for p in docx_paragraphs():
        if re.sub(r"\s+", "", p).find("编号为" + code_nospace) >= 0 and "强制性条文" in p:
            seg = p.split("其中，", 1)[-1].split("为强制性条文")[0]
            return _items(seg)
    return []


def abolished_list(old_code_nospace):
    """被通用规范废止的强制性条文：返回 (新规范编号, 实施日期, 条款清单)。"""
    paras = docx_paragraphs()
    for i, p in enumerate(paras):
        flat = re.sub(r"\s+", "", p)
        # 废止清单可能紧跟在新规范公告段之后（如 GB 55038 的清单单独成段）
        ctx = p if "现批准" in p else paras[i - 1] + p
        self_notice = "编号为" + old_code_nospace in flat  # 本规范自身的发布公告，不是废止清单
        if "废止" not in ctx or old_code_nospace not in flat or self_notice:
            continue
        m = re.search(r"编号为\s*(GB\s*[0-9]+-[0-9]{4})，自([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日起实施", ctx)
        if not m:
            continue
        seg = flat.split(old_code_nospace, 1)[1]
        seg = seg.split("条", 1)[0] if "条（款）" not in seg else seg.split("条（款）", 1)[0]
        new_code = re.sub(r"GB\s*", "GB ", m.group(1))
        date = f"{m.group(2)}-{int(m.group(3)):02d}-{int(m.group(4)):02d}"
        return new_code, date, _items(seg)
    return None


if __name__ == "__main__":
    for code in ("GB50096-2011", "GB50352-2019", "GB50067-2014"):
        print(code, "强条", mandatory_list(code))
        print(code, "废止", abolished_list(code))
