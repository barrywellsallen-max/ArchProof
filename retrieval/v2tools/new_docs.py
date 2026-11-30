# -*- coding: utf-8 -*-
"""阶段 2：新增 D11 住宅项目规范 GB 55038-2025、D12 住宅设计规范 GB 50096-2011。

- D12：PDF 文字层为主来源（上标还原为 ²/³，全角数字与条文号中的全角点归一化），去掉页脚"Page x of 50"与页码；
  再与 qwen-vl-ocr 交叉核对，不一致处由 qwen3-vl-plus 补一票，文字层得不到任何 OCR 支持的列入待确认。
- D11：扫描版，qwen-vl-ocr 为主来源，qwen3-vl-plus 交叉核对；两者不一致处一律列入待确认。
- 只保留正文条文与附录（含用词说明、引用标准名录等文后资料，与现有做法一致），去掉封面、公告、前言、目次、条文说明。
- 记录格式、记录 ID、资料类型与现有校对库一致；时效与强制性按 docx 清单程序化生成。
输出：retrieval_migration/v2/new_records.json、new_points.json、d12_mandatory_check.json
运行：python -m retrieval.v2tools.new_docs
"""
import json
import re
from collections import Counter

import pymupdf

from retrieval.v2tools import common, mandatory, ocr, ocr_clean
from retrieval.v2tools.align import Alignment
from retrieval.v2tools.stage1 import NUMERIC_RE, Text, merge_regions, expand

META = {
    "D11": {"规范名称": "住宅项目规范", "规范编号": "GB 55038-2025", "实施日期": "2025-05-01"},
    "D12": {"规范名称": "住宅设计规范", "规范编号": "GB 50096-2011", "实施日期": "2012-08-01"},
}
FULLDIGIT = str.maketrans({chr(0xFF10 + i): str(i) for i in range(10)})
CLAUSE_RE = re.compile(r"^([0-9]+\.[0-9]+\.[0-9]+|[A-Z]\.[0-9]+\.[0-9]+)(?![0-9.])\s*(.*)$")
APPENDIX_HEAD_RE = re.compile(r"^附录\s*[A-Z]")
BACK_MATTER = ("本规范用词说明", "本标准用词说明", "引用标准名录")
TABLE_CAPTION_RE = re.compile(r"^表\s*[0-9A-Z]+(\.[0-9]+)+")


def norm_line(s):
    s = s.translate(FULLDIGIT).replace("　", " ")
    s = re.sub(r"(?<=[0-9])\s*[．.]\s*(?=[0-9])", ".", s)       # 2. 0．6 → 2.0.6；1．20m → 1.20m
    s = re.sub(r"^([0-9]+(?:\.[0-9]+){2})\s+", r"\1", s)        # 条文号后不留空格，与现有校对库一致
    return s.rstrip()


# ---------- 取行 ----------

def d12_lines():
    """D12 文字层逐行：[(页码, 行号, 文字)]；上标数字还原。"""
    doc = pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES["D12"])
    out = []
    for pno in range(len(doc)):
        n = 0
        for b in doc[pno].get_text("dict")["blocks"]:
            for line in b.get("lines", []):
                t = ""
                for sp in line["spans"]:
                    txt = sp["text"]
                    if sp["flags"] & 1:  # 上标
                        txt = txt.translate(str.maketrans({"2": "²", "3": "³"}))
                    t += txt
                t = norm_line(t)
                if not t.strip() or re.fullmatch(r"\s*Page \d+ of \d+\s*|\s*\d+\s*", t):
                    continue
                n += 1
                out.append((pno + 1, n, t.strip()))
    return out


def ocr_lines(doc_id, model):
    doc = pymupdf.open(ocr.PDF_DIR / ocr.PDF_FILES[doc_id])
    out = []
    for pno in range(1, len(doc) + 1):
        n = 0
        for t in ocr_clean.clean(ocr.ocr_page(doc_id, pno, model)).splitlines():
            t = norm_line(t.strip())
            if not t or re.fullmatch(r"[·\-—\s]*[0-9IVXⅠ-Ⅻ]+[·\-—\s]*", t):  # 页码
                continue
            n += 1
            out.append((pno, n, t))
    return out


# ---------- 切分 ----------

def segment(lines, doc_id):
    """返回记录列表（不含时效字段）。正文从"1 总则"（其后紧跟 1.0.1）开始，到条文说明之前结束。"""
    start = None
    for k, (_, _, t) in enumerate(lines):
        if re.fullmatch(r"1\s*总\s*则", t):
            nxt = next((x[2] for x in lines[k + 1:k + 4] if x[2]), "")
            if nxt.startswith("1.0.1"):
                start = k
                break
    if start is None:
        raise ValueError(f"{doc_id}：未找到正文起点")
    recs = []
    cur = None
    chapter, section = 0, None
    mode = "body"  # body / appendix / back
    for k in range(start, len(lines)):
        page, ln, t = lines[k]
        if t.replace(" ", "") in ("条文说明",) or (t.startswith("中华人民共和国国家标准") and k > start):
            break
        compact = t.replace(" ", "")
        if any(compact.startswith(x) for x in BACK_MATTER) and len(compact) <= 10:
            mode = "back"
            cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{page:03d}", "pages": [page], "lines": [t]}
            recs.append(cur)
            continue
        if mode == "back":
            if cur["pages"][-1] != page:  # 文后资料按页成记录（与现有做法一致）
                cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{page:03d}", "pages": [page], "lines": []}
                recs.append(cur)
            cur["lines"].append(t)
            continue
        m = CLAUSE_RE.match(t)
        if m:
            cid = m.group(1)
            ctype = "附录条文" if cid[0].isalpha() else "规范条文"
            cur = {"type": ctype, "id": "C." + cid, "cid": cid, "pages": [page], "lines": [t]}
            recs.append(cur)
            continue
        # 章、节标题：编号连续、短、句末无标点
        hm = re.fullmatch(r"([0-9]+)\s*([一-鿿（）、\s]{2,20})", t)
        sm = re.fullmatch(r"([0-9]+)\.([0-9]+)\s*([一-鿿（）()、，\s]{2,30})", t)
        am = APPENDIX_HEAD_RE.match(t)
        if hm and int(hm.group(1)) == chapter + 1:
            chapter, section = int(hm.group(1)), 0
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": [t]})
            continue
        if sm and int(sm.group(1)) == chapter and section is not None and int(sm.group(2)) == section + 1:
            section = int(sm.group(2))
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": [t]})
            continue
        if am:
            mode = "appendix"
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": [t]})
            continue
        if cur is None:
            cur = {"type": "其他正文", "id": f"TEXT.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": []}
            recs.append(cur)
        if page not in cur["pages"]:
            cur["pages"].append(page)
        cur["lines"].append(t)
    return recs


# ---------- 时效与强制性 ----------

def d12_mandatory_labels():
    mand = dict(mandatory.mandatory_list("GB50096-2011"))
    new_code, date, abol = mandatory.abolished_list("GB50096-2011")
    abol = dict(abol)
    code = new_code  # 与现有标注写法一致："依据GB 55037-2022"
    labels, check = {}, []
    for cid in sorted(set(mand) | set(abol), key=lambda x: [int(p) for p in x.split(".")]):
        if cid in abol and abol[cid]:
            parts = abol[cid]
            label = (f"第{'、'.join(map(str, parts))}款原强制性条文已废止；依据{code}，自{date}起；"
                     "{rest}仍为强制性条文（据所附Word）")
            verdict = f"部分废止（第{'、'.join(map(str, parts))}款）"
        elif cid in abol:
            label = f"原强制性条文已废止；依据{code}，自{date}起（据所附Word）"
            verdict = "全条废止"
        else:
            label = "全条为强制性条文（据所附Word）"
            verdict = "仍为强制性条文"
        labels[cid] = label
        check.append({"条文号": cid, "在本规范强条清单": cid in mand, "在GB 55038废止清单": cid in abol,
                      "废止款": abol.get(cid), "判定": verdict, "强制性标注": label})
    return labels, check


def build_record(doc_id, r, labels):
    meta = META[doc_id]
    body = "\n".join(r["lines"]).strip()
    # 跨行的小数点：2．\n5mm² → 2.\n5mm²
    body = re.sub(r"(?<=[0-9])[ \t]*[．.][ \t]*(\n?)[ \t]*(?=[0-9])", r".\1", body)
    if doc_id == "D11":  # qwen-vl-ocr 输出半角标点，统一为现有校对库的全角写法；比例"1:20"中的冒号保留
        body = body.replace(",", "，").replace(";", "；").replace("?", "？").replace("!", "！")
        body = re.sub(r"(?<![0-9]):|:(?![0-9])", "：", body)
        body = re.sub(r"\((?=[^()]*[一-鿿])([^()]*)\)", r"（\1）", body)
    # 与现有校对库写法一致：汉字及中文标点两侧不留空格（"1 总 则"→"1总则"，"不应小于 0.60m²"→"不应小于0.60m²"）
    body = re.sub(r"(?<=[一-鿿，。；：、（）“”])[ \t　]+|[ \t　]+(?=[一-鿿，。；：、（）“”])",
                  "", body)
    layout = "普通文字"
    # 引用本条自身表格（表格在 PDF 中为图片或版面复杂）、含表题、含表格行或计算公式 → 需结合原页
    own_table = r.get("cid") and re.search(r"表\s*" + r"\s*\.\s*".join(r["cid"].split(".")), body)
    if (own_table or any(TABLE_CAPTION_RE.match(x) for x in r["lines"]) or " | " in body
            or re.search(r"[=＝]\s*[^，。；]{0,20}[×/÷]", body)):
        layout = "需结合原页"
    if r["type"] in ("规范条文", "附录条文"):
        if doc_id == "D11":
            mand = "全部条文强制（据所附Word）"
        else:
            mand = labels.get(r["cid"], "所附Word未将本条列为强制性条文")
            if "{rest}" in mand:  # 部分废止：按本条实际的款号算出仍为强条的款
                items = [int(m.group(1)) for m in re.finditer(r"^([0-9]+)(?![0-9.])", body, flags=re.M)]
                abol = [int(x) for x in re.search(r"第([0-9、]+)款", mand).group(1).split("、")]
                rest = [x for x in items if x not in abol]
                mand = mand.replace("{rest}", ("第" + "、".join(map(str, rest)) + "款") if rest else "其余款")
    else:
        mand = "非编号条文，不单独认定强制性"
    return {"记录ID": f"{doc_id}.{r['id']}", **{"规范名称": meta["规范名称"], "规范编号": meta["规范编号"]},
            "资料类型": r["type"], "条文号": r.get("cid", "无"),
            "PDF文件页码": ",".join(map(str, r["pages"])), "分段": "1/1", "文字差异待复核": "0处",
            "表格或公式版面": layout, "源文件状态": "现行有效", "状态来源": "用户确认及所附Word",
            "实施日期": meta["实施日期"], "强制性标注": mand, "原文文字": body}


# ---------- 交叉核对 ----------

def cross_check(doc_id, rec, primary_name, checkers):
    """rec 文字（A）与各 OCR 页文字逐处比对。返回可疑点列表。
    checkers：[(名称, 模型)]。D12：第一个 OCR 不一致时由第二个补票；D11：两者不一致即待确认。"""
    from retrieval.v2tools.stage1 import ocr_alignment, pages_of
    A = Text(rec["原文文字"])
    if not A.norm:
        return []
    name1, model1 = checkers[0]
    aln1, _, _ = ocr_alignment(A.norm, doc_id, pages_of(rec), model1)
    if aln1 is None:
        return [{"rid": rec["记录ID"], "i1": 0, "i2": len(A.norm), "A": rec["原文文字"], "C": None, "C2": None,
                 "判定": "review", "依据": f"{name1} 未定位"}]
    pts = []
    seeds = [(a1, a2, frozenset([f"{primary_name}与{name1}不一致"])) for _, a1, a2, _, _ in aln1.diffs]
    aln2 = None
    for i1, i2, tags in merge_regions([expand(s, [None, aln1], (None, 12)) for s in merge_regions(seeds)]):
        a = A.norm[i1:i2]
        c = aln1.span(i1, i2)
        if c == a:
            continue
        if len(checkers) > 1:
            if aln2 is None:
                aln2, _, _ = ocr_alignment(A.norm, doc_id, pages_of(rec), checkers[1][1])
            c2 = aln2.span(i1, i2) if aln2 else None
        else:
            c2 = None
        if doc_id == "D12" and c2 is not None and c2 == a:
            continue  # 文字层得到第二个 OCR 支持：两方一致，保留文字层
        pts.append({"rid": rec["记录ID"], "doc": doc_id, "规范编号": rec["规范编号"], "条文号": rec["条文号"],
                    "页码": rec["PDF文件页码"], "类型": sorted(tags), "i1": i1, "i2": i2,
                    "A": A.raw_span(i1, i2), "A_norm": a, "B": None, "C": c, "C2": c2,
                    "判定": "review",
                    "依据": "文字层与两个 OCR 均不一致" if doc_id == "D12" else "两个 OCR 模型不一致",
                    "涉及数字": any(NUMERIC_RE.search(x or "") for x in (a, c, c2)),
                    "上下文": A.norm[max(0, i1 - 12):i1] + "【" + a + "】" + A.norm[i2:i2 + 12]})
    return pts


def main():
    labels, check = d12_mandatory_labels()
    all_recs, all_pts, stats = {}, [], Counter()
    for doc_id in ("D11", "D12"):
        if doc_id == "D12":
            lines = d12_lines()
            checkers = [("qwen-vl-ocr", "qwen-vl-ocr"), ("qwen3-vl-plus", "qwen3-vl-plus")]
            primary = "文字层"
        else:
            lines = ocr_lines("D11", "qwen-vl-ocr")
            checkers = [("qwen3-vl-plus", "qwen3-vl-plus")]
            primary = "qwen-vl-ocr"
        segs = segment(lines, doc_id)
        for s in segs:
            rec = build_record(doc_id, s, labels)
            if rec["记录ID"] in all_recs:
                raise ValueError("记录ID 重复：" + rec["记录ID"])
            all_recs[rec["记录ID"]] = rec
            stats[(doc_id, rec["资料类型"])] += 1
            if rec["表格或公式版面"] != "普通文字":
                stats[(doc_id, "需结合原页")] += 1
            # 表格或公式版面的记录与现有做法一致：不做逐字核对，引用校对时按设计拦截
            pts = [] if rec["表格或公式版面"] != "普通文字" else cross_check(doc_id, rec, primary, checkers)
            rec["文字差异待复核"] = f"{len(pts)}处"
            all_pts += pts
    # 强条清单与切分结果核对：清单中的条文必须都切出来了
    for c in check:
        c["已切分出记录"] = f"D12.C.{c['条文号']}" in all_recs
        if c["已切分出记录"]:
            c["强制性标注"] = all_recs[f"D12.C.{c['条文号']}"]["强制性标注"]
    out = ocr.V2_DIR
    (out / "new_records.json").write_text(json.dumps(all_recs, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "new_points.json").write_text(json.dumps(all_pts, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "d12_mandatory_check.json").write_text(json.dumps(check, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in sorted(stats.items()):
        print(k, v)
    print("待确认", Counter(p["doc"] for p in all_pts), "其中涉及数字", sum(p["涉及数字"] for p in all_pts))
    print("强条清单中未切出的条文", [c["条文号"] for c in check if not c["已切分出记录"]])


if __name__ == "__main__":
    main()
