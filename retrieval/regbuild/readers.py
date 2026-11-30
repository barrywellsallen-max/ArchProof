"""只读 PDF 的适配层：通用个人库路径，以及参考 PDF 的确定性读取器。"""
import json
from types import FunctionType

import pymupdf

from retrieval.personal import clauses, extract, pipeline, toc
from retrieval.regbuild import boundary
from retrieval.v2tools import gb50016, gb50016_pdf, new_docs


class NoRecognition:
    """离线复核时即使误走识别分支也立即失败，不允许补调模型。"""

    def __getattr__(self, name):
        raise RuntimeError("--verify-only 禁止调用识别模型")


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def reference_records(pdf_path, prefix):
    """专用读取器只返回内存记录，不调用其 build/write 或内部缓存。"""
    if prefix == "D13":
        with pymupdf.open(pdf_path) as doc:
            # 原函数的 open_pdf 无路径参数；复制函数的全局命名空间进行依赖注入，
            # 不修改模块全局状态，也不影响同进程中正在运行的其他读取任务。
            namespace = {**gb50016_pdf.page_content.__globals__, "open_pdf": lambda: doc}
            read_page = FunctionType(gb50016_pdf.page_content.__code__, namespace)
            items = []
            for pno in range(gb50016_pdf.BODY_FIRST_PAGE, gb50016_pdf.BODY_LAST_PAGE + 1):
                lines, images, leaks = read_page(pno)
                if leaks:
                    raise ValueError(f"D13 第 {pno} 页正文带内存在水印，拒绝按参考读取器继续")
                items.extend((kind, obj) for kind, obj, _ in sorted(
                    [("line", l, l.y0) for l in lines] + [("image", i, i.bbox[1]) for i in images],
                    key=lambda x: x[2]))
            segs, _ = gb50016.segment(items)
            gb50016.apply_fixes(segs, {})
            records = {f"{prefix}.{s['id']}": gb50016.build_record(s, "") for s in segs}
            pages = [{"page": p, "lines": [o.text for k, o in items if k == "line" and o.page == p]}
                     for p in range(1, len(doc) + 1)]
            return records, pages
    if prefix == "D12":
        # extract.text_layer_lines 是 new_docs.d12_lines 的单页版，复用同一归一化逻辑。
        with pymupdf.open(pdf_path) as doc:
            pages = [{"page": p + 1, "lines": extract.text_layer_lines(doc[p])} for p in range(len(doc))]
        lines = [(p["page"], k + 1, t) for p in pages for k, t in enumerate(p["lines"])]
        segs = new_docs.segment(lines, prefix)
        return {f"{prefix}.{s['id']}": new_docs.build_record(prefix, s, {}) for s in segs}, pages
    return None


def extract_cover(pdf_path, work, models, usage):
    """先读前六页；扫描封面也走个人库缓存与识别预算。"""
    with pymupdf.open(pdf_path) as doc:
        budget = extract.FixBudget(work / "ocr_fix.json")
        return [extract.extract_page(doc, n, models, work / "pages", usage, budget)
                for n in range(1, min(6, len(doc)) + 1)]


def read_records(pdf_path, std, work, reference, models, usage, spec=None):
    prefix = std["记录ID前缀"]
    special = reference_records(pdf_path, prefix) if reference else None
    if special is not None:
        records, pages = special
        for p in pages:
            p["rule_version"] = extract.PAGE_RULE_VERSION
            save(work / "pages" / f"p{p['page']:03d}.json", p)
    else:
        with pymupdf.open(pdf_path) as doc:
            budget = extract.FixBudget(work / "ocr_fix.json")
            pages = [extract.extract_page(doc, p, models, work / "pages", usage, budget, defer_few=True)
                     for p in range(1, len(doc) + 1)]
            first, end = pipeline.body_range(pages)
            for i, p in enumerate(pages):
                if (p.get("check") or {}).get("status") == "deferred":
                    pages[i] = extract.settle_deferred(doc, p, models, work / "pages", usage, budget,
                                                       (first is None or p["page"] >= first) and
                                                       (end is None or p["page"] < end))
        lines = [(p["page"], k + 1, t) for p in pages for k, t in enumerate(p["lines"])]
        if spec is not None:
            lines = boundary.preprocess_lines(lines, spec)
        segs, note = clauses.segment(lines, prefix, toc.parse(pages))
        info = {"name": std["规范名称"], "code": std["规范编号"], "status": "", "implement_date": ""}
        records = clauses.build_records(segs, prefix, info, "", "", {p["page"] for p in pages if p["source"] == "ocr"})
        save(work / "切分说明.json", note)
    save(work / "records.json", records)
    return records, pages
