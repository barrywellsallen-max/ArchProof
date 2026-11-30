"""参考 PDF 中按页编号的附录补齐；不把普通残段当成整页附录。"""
from copy import deepcopy
import re

from retrieval.personal.extract import PAGE_NO_RE


def is_page_appendix(skeleton):
    return skeleton.get("资料类型") == "附录或文后资料"


def supplement(spec, records, pages, reference):
    """只补未对齐的整页记录，保留切分前的页文字；非参考 PDF 不借用配方页码。"""
    out = records.copy()
    by_page = {p["page"]: p for p in pages}
    std = spec["规范信息"]
    headers = {re.sub(r"\s+", "", std[k]) for k in ("规范编号", "规范名称")}
    for entry in spec["记录"]:
        skel = entry["骨架"]
        if not is_page_appendix(skel):
            continue
        rid = skel["记录ID"]
        if not reference:
            # 同页号碰巧生成相同 ID 也不能认定两份 PDF 的页对应。
            out.pop(rid, None)
            continue
        if rid in out:
            continue
        page_text = str(skel.get("PDF文件页码", "")).strip()
        if not re.fullmatch(r"[1-9]\d*", page_text):
            continue
        page = by_page.get(int(page_text))
        if page is None or (page.get("check") or {}).get("status") == "failed":
            continue
        lines = [t.strip() for t in page["lines"] if t.strip() and not PAGE_NO_RE.fullmatch(t.strip())
                 and re.sub(r"\s+", "", t) not in headers]
        if lines:
            out[rid] = {**deepcopy(skel), "原文文字": "\n".join(lines)}
    return out
