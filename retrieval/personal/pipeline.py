# -*- coding: utf-8 -*-
"""个人规范库加工流程（需求第 2 节第 1–6 步）。由 agent/personal_api.py 的后台任务调用，也可单独运行核对：

  python -m retrieval.personal.pipeline 文件.pdf 工作目录      # 真实调用 OCR、视觉与嵌入接口（Key 只从 .env 读取）

process()：逐页取文字 → 识别规范信息 → 与官方清单比对 → 切分条文（排除条文说明）→ 生成记录 → 表格截图 → 质量检查，
结果写入工作目录（pages/、figscan/、figures/、records.json、figures.json、report.json、usage.jsonl），不建索引；
reindex()：按（用户确认或修改后的）规范信息改写记录并建索引。重复收录于官方库的文件不建索引。
每页文字与清点结果都有缓存，任务中断（服务重启）后重跑会从断点继续，已调用过模型的页不再调用。
"""
import json
import sys
import time
from pathlib import Path

import pymupdf

from retrieval.v2tools import store

from . import clauses, extract, figures, index
from . import meta as M
from . import toc as T

META_PAGES = 6        # 从前几页识别规范信息


class ProcessError(Exception):
    """加工失败，message 为给用户看的原因。"""


def _load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def body_range(pages):
    """正文范围（11/07）：(目次第一页, 条文说明起点页)，没有的为 None。正文 = 目次第一页起、条文说明起点页之前。
    条文说明起点与切分（clauses._end_of_body）相同，只在找到正文起点（"1 总则"后接 1.0.1）时判断，避免把封面上的
    "中华人民共和国国家标准"误当作条文说明封面。"""
    tp = T.find_pages(pages)
    lines = [(p["page"], k + 1, t) for p in pages for k, t in enumerate(p["lines"])]
    start = clauses._start(lines)
    end = clauses._end_of_body(lines, start) if start is not None else None
    return (min(tp) if tp else None), (lines[end][0] if end is not None else None)


def process(pdf_path, work, prefix, owner, doc_id, models=None, progress=None, catalog=None, on_meta=None,
            stop_if_duplicate=True, info_override=None):
    """返回 {"meta_guess", "relation", "report", "clause_count", "pages", "usage", "stopped"}。progress(done, total, stage)。
    前 META_PAGES 页取完文字后即识别规范信息并与官方清单比对（on_meta(guess, relation) 回调，供界面尽早显示提示）；
    与官方库同一规范同一年版时（stop_if_duplicate）不再处理其余页，stopped = "duplicate"，不调用后续模型。
    info_override：用户已修改过的规范信息（重新处理时以它为准比对）。"""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    models = models or extract.Models()
    progress = progress or (lambda done, total, stage: None)
    usage = extract.Usage(work / "usage.jsonl")
    try:
        doc = pymupdf.open(pdf_path)
    except Exception as e:  # noqa: BLE001
        raise ProcessError("文件不是有效的 PDF，或已损坏") from e
    n = len(doc)
    pages = []
    guess = rel = None
    budget = extract.FixBudget(work / "ocr_fix.json")
    for pno in range(1, n + 1):
        pages.append(extract.extract_page(doc, pno, models, work / "pages", usage, budget, defer_few=True))
        progress(pno, n, "识别文字")
        if pno == min(META_PAGES, n):
            guess = M.identify(pages)
            rel = M.relation((info_override or guess)["code"], catalog)
            if on_meta:
                on_meta(guess, rel)
            if stop_if_duplicate and rel["kind"] == "duplicate":
                return {"meta_guess": guess, "relation": rel, "report": {}, "pages": n, "clause_count": 0,
                        "usage": usage.summary(), "stopped": "duplicate"}
    # 11/07：判为"文字过少"的页推迟到知道正文范围后再处理——正文范围以外（目次之前、条文说明起点之后）的页
    # 不做"过少"判定（插图页误报与无谓的补识别，如省级标准条文说明中的第 107 页），正文范围内的照常补识别
    deferred = [i for i, p in enumerate(pages) if (p.get("check") or {}).get("status") == "deferred"]
    if deferred:
        first_toc, expl_page = body_range(pages)
        for i in deferred:
            pno = pages[i]["page"]
            in_body = (first_toc is None or pno >= first_toc) and (expl_page is None or pno < expl_page)
            pages[i] = extract.settle_deferred(doc, pages[i], models, work / "pages", usage, budget, in_body)
    progress(n, n, "切分条文")
    lines = [(p["page"], k + 1, t) for p in pages for k, t in enumerate(p["lines"])]
    toc_info = T.parse(pages)
    segs, note = clauses.segment(lines, prefix, toc_info)
    if note.get("error"):
        raise ProcessError(note["error"])
    info = clauses.info_for(info_override or guess, rel)
    ocr_pages = {p["page"] for p in pages if p["source"] == "ocr"}
    records = clauses.build_records(segs, prefix, info, owner, doc_id, ocr_pages)
    if not any(r["资料类型"] in ("规范条文", "附录条文") for r in records.values()):
        raise ProcessError("没有识别出条文（未找到形如 1.0.1、4.2.1 的条文号）")
    progress(n, n, "截取表格")
    fig_entries, n_shot, n_full = figures.make(pdf_path, records, {p["page"]: p["lines"] for p in pages}, models, work, usage)
    report = clauses.quality(pages, records, note)
    report["counts"].update(figure_shots=n_shot, figure_full_pages=n_full, fallback_start=note["fallback"])
    report["toc"] = store.toc(records)
    report["toc_check"] = T.check(toc_info, records)
    report["ocr_fix"] = {"limits": dict(zip(("max_pages", "max_calls"), extract.fix_limits())),
                         "used": {"pages": len(budget.pages), "calls": budget.calls},
                         "pages": [{"page": p["page"], **{k: v for k, v in p["check"].items() if k != "ink"}}
                                   for p in pages if p.get("check") and p["check"].get("status") != "ok"]}
    _save(work / "records.json", records)
    _save(work / "figures.json", fig_entries)
    _save(work / "report.json", report)
    return {"meta_guess": guess, "relation": rel, "report": report, "pages": n,
            "clause_count": report["counts"]["clauses"], "usage": usage.summary(), "stopped": None}


def reindex(work, prefix, owner, doc_id, info_meta, rel):
    """按规范信息改写记录并建索引。info_meta：{"name","code","implement_date"}。返回 index.build 的统计。"""
    work = Path(work)
    records = _load(work / "records.json")
    fig_entries = _load(work / "figures.json", {})
    if records is None:
        raise ProcessError("加工结果不存在，请重新上传")
    info = clauses.info_for(info_meta, rel)
    clauses.apply_info(records, info)
    _save(work / "records.json", records)
    entry = index.catalog_entry(prefix, info, rel, records, owner, doc_id)
    usage = extract.Usage(work / "usage.jsonl")
    try:
        return index.build(work, entry, records, fig_entries, usage)
    except TypeError as e:          # build_kb 在条文前找不到章标题时无法确定层级
        raise ProcessError("未能识别条文所属的章节（章标题缺失或格式不符）") from e


def reocr(pdf_path, work, page_no, models=None, reasons=None):
    """单页重新识别（补识别模型）：结果更好时写入该页缓存；记入 reocr.json（每文件上限由接口检查）。
    之后由调用方重新 process（其余页都有缓存，不再调用 OCR）与 reindex。返回 extract.reocr_page 的结果。"""
    work = Path(work)
    models = models or extract.Models()
    doc = pymupdf.open(pdf_path)
    if not 1 <= page_no <= len(doc):
        raise ProcessError("页码超出范围")
    res = extract.reocr_page(doc, page_no, models, work / "pages", extract.Usage(work / "usage.jsonl"))
    log = _load(work / "reocr.json", {"used": 0, "history": []})
    log["used"] += 1
    log["history"].append({**res, "reasons": reasons or [], "time": time.strftime("%Y-%m-%d %H:%M:%S")})
    _save(work / "reocr.json", log)
    return res


def reocr_log(work):
    return _load(Path(work) / "reocr.json", {"used": 0, "history": []})


def records(work):
    return _load(Path(work) / "records.json", {})


def report(work):
    return _load(Path(work) / "report.json", {})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    pdf, out = Path(sys.argv[1]), Path(sys.argv[2])
    res = process(pdf, out, "PTEST", "U000", "test",
                  progress=lambda d, t, s: print(f"\r{s} {d}/{t}", end="", flush=True))
    print()
    print(json.dumps({k: v for k, v in res.items() if k != "report"}, ensure_ascii=False, indent=1))
    print(json.dumps(res["report"]["counts"], ensure_ascii=False), "疑似异常页", len(res["report"]["suspect_pages"]))
    if res["relation"]["kind"] != "duplicate":
        print(reindex(out, "PTEST", "U000", "test", res["meta_guess"], res["relation"]))
