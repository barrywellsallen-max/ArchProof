# -*- coding: utf-8 -*-
"""阶段 1：修正现有校对库 D01–D10。

做法：
1. 校对库（A）与知识库子块（B）按（规范编号, 条文号）一一对应，归一化后逐字比较，差异处为可疑点；
2. 易错字扫描（入/人、白/自、于/手、十/+、"/²、算/箅、多余"日"，数字与单位异常）：
   扫描命中处若 OCR（C）与 A 不一致，也成为可疑点；条文号不连续单独列出；
3. 每个可疑点三方表决：两方一致即采用；仍无多数时，再调用第二个视觉模型（C2）补一票；
   需要修改且涉及数字、字母（单位）时，不自动修改，列入待项目开发者确认。
4. "表格或公式版面：需结合原页"的记录不改文字。

输出（retrieval_migration/v2/）：stage1_points.json（全部可疑点及判定）、stage1_records.json（修正后的记录）。
运行：python -m retrieval.v2tools.stage1
"""
import json
import re
from collections import Counter, defaultdict

from retrieval.v2tools import common, ocr, ocr_clean
from retrieval.v2tools.align import Alignment

OCR1 = "qwen-vl-ocr"
OCR2 = "qwen3-vl-plus"

SCAN_CHARS = {"入/人": "人入", "白/自": "白自", "于/手": "于手", "十/+": "十+", '"/²': '"²', "算/箅": "算箅",
              "多余的日": "日"}
NUM_PATTERNS = [r"\d[OoIl]\d", r"\d[Oo](?![A-Za-z])", r"(?<![A-Za-z])m[23](?![\d.])", r'm"']
NUMERIC_RE = re.compile(r"[0-9A-Za-z²³℃°%‰Ⅰ-Ⅻ−±+]")
ASCII2FULL = str.maketrans({",": "，", ";": "；", ":": "：", "(": "（", ")": "）", "?": "？", "!": "！"})
MAX_REGION = 40


class Text:
    """原文 + 归一化文字 + 下标映射。"""

    def __init__(self, raw):
        self.norm, self.idx, self.raw = common.norm_keep_map(raw)

    def raw_span(self, j1, j2):
        if j2 <= j1:
            return ""
        return self.raw[self.idx[j1]:self.idx[j2 - 1] + 1]


_ocr_cache = {}


def ocr_text(doc, pages, model):
    key = (doc, tuple(pages), model)
    if key not in _ocr_cache:
        _ocr_cache[key] = Text("\n".join(ocr_clean.clean(ocr.ocr_page(doc, p, model)) for p in pages))
    return _ocr_cache[key]


def ocr_alignment(a_norm, doc, pages, model):
    """A 与 OCR 页文字对齐；先粗对齐定位窗口，再在窗口内精对齐。返回 (Alignment, Text, 偏移)。"""
    t = ocr_text(doc, pages, model)
    rough = Alignment(a_norm, t.norm)
    js = [j for j in rough.map if j is not None]
    if not js:
        return None, t, 0
    lo = max(0, min(js) - 30)
    hi = min(len(t.norm), max(js) + 30)
    aln = Alignment(a_norm, t.norm[lo:hi])
    return aln, t, lo


def pages_of(rec):
    return [int(x) for x in re.findall(r"\d+", rec["PDF文件页码"])]


HEADING_RE = re.compile(r"[0-9]+(\.[0-9]+)?[一-鿿].{0,30}")


def ocr_lines(doc, pages):
    out = set()
    for p in pages:
        for line in ocr_clean.clean(ocr.ocr_page(doc, p, OCR1)).splitlines():
            out.add(common.norm(line))
    return out


def merge_regions(seeds):
    seeds = sorted(seeds)
    out = []
    for s in seeds:
        if out and s[0] <= out[-1][1] + 2:  # 相隔不超过 2 字的差异合并为一处（如"白动火火"）
            out[-1] = (out[-1][0], max(out[-1][1], s[1]), out[-1][2] | s[2])
        else:
            out.append(s)
    return out


def expand(region, alns, max_op=(None, 8)):
    """区间扩展到覆盖与之重叠（或在边界处插入）的各方差异，保证三方文字取的是同一段。
    OCR 对齐中超过 8 字的差异块视为未对齐（多为版面错位），不用于扩展，该处 OCR 视为未定位。"""
    i1, i2, tags = region
    changed = True
    while changed:
        changed = False
        for aln, cap in zip(alns, max_op):
            if aln is None:
                continue
            for _, a1, a2, b1, b2 in aln.diffs:
                if cap is not None and max(a2 - a1, b2 - b1) > cap:
                    continue
                if (a1 < i2 and a2 > i1) or (a1 == a2 and i1 <= a1 <= i2) or (i1 == i2 and a1 <= i1 <= a2):
                    if a1 < i1 or a2 > i2:
                        i1, i2 = min(i1, a1), max(i2, a2)
                        changed = True
    return i1, i2, tags


def decide(a, b, c, c2_fn):
    """返回 (判定, 采用文字, 依据, c2)。判定：keep / fix / review。"""
    c2 = None
    if b is not None:
        if a == b:
            if c is not None and c != a:
                # 校对库与知识库同错的可能：两个 OCR 都给出同一个不同写法时，二对二，交项目开发者确认
                c2 = c2_fn()
                if c2 is not None and c2 == c:
                    return "review", None, "校对库与知识库一致，但两个 OCR 一致给出另一写法", c2
            return "keep", a, "校对库与知识库一致", c2
        if c == b:
            return "fix", b, "知识库+OCR", c2
        if c == a:
            return "keep", a, "校对库+OCR（知识库侧差异）", c2
        c2 = c2_fn()
        if c2 is not None and c2 == b:
            return "fix", b, "知识库+OCR2", c2
        if c2 is not None and c2 == a:
            return "keep", a, "校对库+OCR2（知识库侧差异）", c2
        return "review", None, "三方不一致", c2
    if c == a:
        return "keep", a, "校对库+OCR", c2
    c2 = c2_fn()
    if c2 is not None and c2 == a:
        return "keep", a, "校对库+OCR2", c2
    if c is not None and c2 is not None and c == c2:
        return "fix", c, "OCR+OCR2（无知识库对应）", c2
    return "review", None, "无两方一致" if c is not None else "OCR 未定位", c2


def clause_gaps(records):
    """条文号不连续：同一节内末级编号跳号；记录正文不以本条条文号开头。"""
    out = []
    by_sec = defaultdict(list)
    for rid, r in records.items():
        if r["资料类型"] not in ("规范条文", "附录条文"):
            continue
        cid = r["条文号"]
        m = re.fullmatch(r"([0-9A-Z]+\.[0-9]+)\.([0-9]+)", cid)
        if m:
            by_sec[(rid[:3], m.group(1))].append((int(m.group(2)), rid))
        body = re.sub(r"\s+", "", r["原文文字"])
        if not body.startswith(cid.replace(" ", "")) and not re.search(r"\.PART0[2-9]$", rid):  # 分段记录的后续段除外
            out.append({"rid": rid, "类型": "正文不以本条条文号开头", "说明": body[:30]})
    for (doc, sec), items in by_sec.items():
        nums = sorted(set(n for n, _ in items))
        missing = [n for n in range(1, max(nums) + 1) if n not in nums]
        if missing:
            rid = sorted(items)[0][1]
            out.append({"rid": rid, "类型": "条文号不连续",
                        "说明": f"{doc} 第 {sec} 节缺少 " + "、".join(f"{sec}.{n}" for n in missing)})
    return out


def process():
    records = common.load_records()
    kb = common.load_kb()
    kbmap = {(c["standard_code"], c["clause_id"]): c for c in kb["children"]}
    points, unmatched, stats, split_headings = [], [], Counter(), []
    headings = defaultdict(set)
    for rid, rec in records.items():
        if rec["资料类型"] == "章节标题":
            headings[rid[:3]].add(common.norm(rec["原文文字"]))
    new_records = {}
    for rid, rec in records.items():
        rec = dict(rec)
        new_records[rid] = rec
        doc = rid[:3]
        if rec["表格或公式版面"] != "普通文字":
            stats["表格或公式版面，跳过"] += 1
            continue
        A = Text(rec["原文文字"])
        if not A.norm:
            continue
        # B：知识库（只有条文类记录才有对应）
        B = None
        if rec["资料类型"] in ("规范条文", "附录条文") and doc != "D10":
            ch = kbmap.get((rec["规范编号"], rec["条文号"]))
            if ch is None:
                unmatched.append({"rid": rid, "条文号": rec["条文号"], "原因": "知识库中无（规范编号, 条文号）对应子块"})
            else:
                B = Text(rec["条文号"] + ch["body"])
        alnB = Alignment(A.norm, B.norm) if B else None
        alnC, C, offC = ocr_alignment(A.norm, doc, pages_of(rec), OCR1)

        seeds = []
        if alnB:
            for _, a1, a2, _, _ in alnB.diffs:
                seeds.append((a1, a2, frozenset(["知识库差异"])))
        for name, chars in SCAN_CHARS.items():
            for p, ch_ in enumerate(A.norm):
                if ch_ in chars:
                    stats[f"扫描命中:{name}"] += 1
                    if alnC is None or alnC.map[p] is None:
                        seeds.append((p, p + 1, frozenset([name])))
        if B is None and alnC is not None:
            # 无知识库对应的记录：OCR 的其他短差异（不超过 4 字）也作为可疑点，由第二个 OCR 表决
            for _, a1, a2, b1, b2 in alnC.diffs:
                if max(a2 - a1, b2 - b1) <= 4:
                    stats["无知识库记录的其他 OCR 差异"] += 1
                    seeds.append((a1, a2, frozenset(["其他OCR差异"])))
        for pat in NUM_PATTERNS:
            for m in re.finditer(pat, A.norm):
                stats["扫描命中:数字与单位异常"] += 1
                seeds.append((m.start(), m.end(), frozenset(["数字与单位异常"])))
        if not seeds:
            continue

        c2_state = {}

        def c2_span(i1, i2):
            if "aln" not in c2_state:
                c2_state["aln"] = ocr_alignment(A.norm, doc, pages_of(rec), OCR2)
            aln2, C2, off2 = c2_state["aln"]
            if aln2 is None:
                return None
            return aln2.span(i1, i2)

        fixes = []
        regions = merge_regions([expand(r, [alnB, alnC]) for r in merge_regions(seeds)])
        for i1, i2, tags in regions:
            a = A.norm[i1:i2]
            b = alnB.span(i1, i2) if alnB else None
            c = alnC.span(i1, i2) if alnC else None
            if alnB and b is None:
                b = "<未定位>"
            if (b == "" and i2 == len(A.norm) and HEADING_RE.fullmatch(a)
                    and (a in headings[doc] or a in ocr_lines(doc, pages_of(rec)))):
                # 记录末尾混入了下一节标题：知识库不含；OCR 中该标题独占一行（或校对库已有同文字标题记录）
                tags = tags | {"混入下一节标题"}
                verdict, chosen, basis, c2 = "fix", "", "知识库+OCR（标题独占一行）", None
                if a not in headings[doc]:
                    hid = f"{doc}.HEADING.{doc}_{pages_of(rec)[-1]:03d}_SPLIT"
                    new_records[hid] = {**rec, "记录ID": hid, "资料类型": "章节标题", "条文号": "无",
                                        "PDF文件页码": str(pages_of(rec)[-1]), "分段": "1/1",
                                        "文字差异待复核": "0处", "表格或公式版面": "普通文字",
                                        "强制性标注": "非编号条文，不单独认定强制性", "原文文字": A.raw_span(i1, i2).strip()}
                    split_headings.append(hid)
            elif i2 - i1 > MAX_REGION:
                verdict, chosen, basis, c2 = "review", None, "差异段过长", None
            else:
                verdict, chosen, basis, c2 = decide(a, b, c, lambda: c2_span(i1, i2))
            if verdict == "keep" and basis == "校对库与知识库一致" and tags <= set(SCAN_CHARS) | {"数字与单位异常"}:
                stats["扫描命中但校对库与知识库一致"] += 1
                continue
            if verdict == "keep" and basis.startswith("校对库+OCR") and "知识库差异" not in tags:
                stats["扫描命中但 OCR 确认校对库"] += 1
                continue
            numeric = any(NUMERIC_RE.search(x or "") for x in (a, b, c, c2))
            if verdict == "fix" and basis.startswith("OCR+OCR2") and chosen == "" and re.search(r"[一-鿿]", a):
                verdict, basis = "review", basis + "；两个 OCR 都缺这段文字，可能是版面错位，需项目开发者确认"
            elif verdict == "fix" and numeric and "混入下一节标题" not in tags:
                verdict, basis = "review", basis + "；涉及数字或字母，需项目开发者确认"
            pt = {"rid": rid, "doc": doc, "规范编号": rec["规范编号"], "条文号": rec["条文号"],
                  "页码": rec["PDF文件页码"], "类型": sorted(tags), "i1": i1, "i2": i2,
                  "A": A.raw_span(i1, i2), "A_norm": a, "B": b, "C": c, "C2": c2,
                  "判定": verdict, "依据": basis,
                  "上下文": A.norm[max(0, i1 - 12):i1] + "【" + a + "】" + A.norm[i2:i2 + 12]}
            if verdict == "fix":
                # 采用文字取自来源的原文写法；OCR 来源的半角标点转全角
                if "混入下一节标题" in tags:
                    new = ""
                elif basis.startswith("知识库"):
                    j1, j2 = alnB.span_idx(i1, i2)
                    new = B.raw_span(j1, j2)
                else:
                    j1, j2 = alnC.span_idx(i1, i2)
                    new = C.raw_span(offC + j1, offC + j2).translate(ASCII2FULL)
                pt["修正后"] = new
                fixes.append((i1, i2, new))
            points.append(pt)
        # 应用修正（从后往前）
        text = A.raw
        for i1, i2, new in sorted(fixes, reverse=True):
            s = A.idx[i1] if i1 < len(A.idx) else len(text)
            e = A.idx[i2 - 1] + 1 if i2 > i1 else s
            text = text[:s] + new + text[e:]
        if fixes:
            rec["原文文字"] = text
    stats["拆出章节标题记录"] = len(split_headings)
    return records, new_records, points, unmatched, clause_gaps(records), stats


def main():
    records, new_records, points, unmatched, gaps, stats = process()
    out = ocr.V2_DIR
    (out / "stage1_points.json").write_text(json.dumps(
        {"points": points, "unmatched": unmatched, "gaps": gaps, "stats": stats}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    (out / "stage1_records.json").write_text(json.dumps(new_records, ensure_ascii=False, indent=1), encoding="utf-8")
    c = Counter((p["判定"], p["依据"]) for p in points)
    for k, v in sorted(c.items()):
        print(k, v)
    print("无法对应", len(unmatched), "条文号异常", len(gaps))
    for k, v in sorted(stats.items()):
        print(k, v)


if __name__ == "__main__":
    main()
