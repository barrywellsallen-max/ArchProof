# -*- coding: utf-8 -*-
"""对 Agent 暴露的两个轻量工具：get_clause（条文精确查询）、search_clauses（只检索、不生成回答）。

两个工具都不调用对话模型；输出字段固定，不出现 null（没有值时为空字符串、空数组或 False）。
"""
from retrieval import config
from retrieval.library import (
    GRADE_MISMATCH,
    code_key,
    get_library,
    missing_clause_message,
    norm_clause,
    reverse_notice_item,
    sample_fields,
    verification_fields,
)

STATUS_FOUND = "找到"
STATUS_NO_STANDARD = "规范未收录"
STATUS_NO_CLAUSE = "条文不存在"
STATUS_MISSING = "本地规范缺失"
STATUS_ABOLISHED = "整本规范已废止"


def _empty_clause():
    return {"status": "", "message": "", "standard_name": "", "standard_code": "", "standard_status": "",
            "clause_id": "", "record_id": "", "text": "", "page": "", "page_note": "", "mandatory": "",
            "deprecation": {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""},
            "replacements": [], "replacement_note": "", "figures": [], "related_appendices": []}


def get_clause(standard, clause_id, personal=None):
    """standard：规范编号或名称（GB50016、GB 50016-2014、《住宅设计规范》、全角均可）；clause_id：条文号（6.3.1、第６．３．１条均可）。
    personal（个人规范库，10/28）：服务端注入的检索范围。范围为 all 时先查官方库，官方库查不到（规范未收录或条文不存在）而
    用户上传的文件中有时返回个人库条文（tier = personal）；范围为 personal 时只查个人库；None 或仅官方时与原先完全相同。"""
    from retrieval.personal import search as psearch
    if personal is None or not personal.active:
        return {**_get_clause(standard, clause_id), "tier": "official", "doc_id": "", "tier_labels": []}
    with psearch.use(personal) as lib:
        official = _get_clause(standard, clause_id, lib.official) if personal.scope == "all" else None
        if official and official["status"] not in (STATUS_NO_STANDARD, STATUS_NO_CLAUSE, STATUS_MISSING):
            return {**official, "tier": "official", "doc_id": "", "tier_labels": []}
        std = lib.personal_standard(standard or "", loose=True)
        if std is None:
            if official:
                return {**official, "tier": "official", "doc_id": "", "tier_labels": []}
            out = _empty_clause()
            has_shared = bool(getattr(lib, "shared_uploaders", None))
            msg = f"个人规范库中没有“{(standard or '').strip()}”" if has_shared else f"你上传的文件中没有“{(standard or '').strip()}”"
            out.update(status=STATUS_NO_STANDARD, clause_id=norm_clause(clause_id or ""),
                       message=msg)
            return {**out, "tier": "personal", "doc_id": "", "tier_labels": []}
        out = _get_clause(std["规范编号"], clause_id, lib)
        if out["status"] == STATUS_NO_CLAUSE and official and official["status"] in (STATUS_NO_CLAUSE, STATUS_MISSING):
            return {**official, "tier": "official", "doc_id": "", "tier_labels": []}
        return {**out, **psearch.tier_fields(std)}


def _get_clause(standard, clause_id, lib=None):
    lib = lib or get_library()
    out = _empty_clause()
    out.update(sample_fields(lib))
    std, why = lib.resolve_standard(standard or "")
    cid = norm_clause(clause_id or "")
    out["clause_id"] = cid
    if not std:
        out.update(status=STATUS_NO_STANDARD, message=why)
        return out
    out.update(standard_name=std["规范名称"], standard_code=std["规范编号"], standard_status=std["状态"],
               page_note="页码来自非官方版本，不显示" if std.get("页码说明") else "")
    if std.get("来源") == "个人":
        out.pop("library_notice", None)
    if std.get("本地已生成", True) is False:
        out.update(status=STATUS_MISSING,
                   message=f"本地规范库未包含《{std['规范名称']}》（{std['规范编号']}）：未提供该规范的 PDF，生成方法见 regulations/README.md")
        return out
    rec = lib.clause_record(std, cid) if cid else None
    if not rec:
        out.update(status=STATUS_NO_CLAUSE,
                   message=missing_clause_message(std, cid) or
                   f"{std['规范名称']}（{std['规范编号']}）中没有第 {cid or '（空）'} 条；不代表该规范对此没有要求")
        return out
    reps, rep_note = lib.replacements(std, cid)
    out.update(verification_fields(std, rec))
    out.update(record_id=rec["记录ID"], text=rec["原文文字"].strip(), page=lib.page_of(std, rec),
               mandatory=rec.get("强制性标注", ""), deprecation=lib.deprecation(std, rec),
               replacements=reps, replacement_note=rep_note,
               figures=lib.figure_paths(rec["记录ID"]) or [p for k in rec.get("_parts", []) for p in lib.figure_paths(k)],
               related_appendices=lib.related_appendices(std, rec))
    if std["状态"] == "已废止":
        out.update(status=STATUS_ABOLISHED, message=f"{std['规范名称']}（{std['规范编号']}）整本已废止，以下原文仅供查阅，不作为现行有效规范依据")
    else:
        out["status"] = STATUS_FOUND
        if out["deprecation"]["deprecated"]:
            out["message"] = out["deprecation"]["note"]
        if std.get("来源") != "个人" and hasattr(lib, "reverse_replacements"):
            rev_list = lib.reverse_replacements(std, cid)
            if rev_list:
                forward_pairs = {
                    (code_key(std["规范编号"])[0], cid, code_key(x["standard_code"])[0], norm_clause(x["clause_id"]))
                    for x in reps
                }
                rev_notices = [
                    reverse_notice_item(old, std["规范编号"], std["规范名称"], cid)
                    for old in rev_list
                    if (code_key(old["standard_code"])[0], norm_clause(old["clause_id"]),
                        code_key(std["规范编号"])[0], cid) not in forward_pairs
                ]
                if rev_notices:
                    out["deprecation_notices"] = rev_notices
    return out


def search_clauses(query, top_k=config.TOP_K, current_only=True, deadline=None, personal=None):
    """返回 {"query", "results": [...], "filtered": [...] }。
    检索配置与 regulation_qa 相同（向量候选 config.VECTOR_CANDIDATES → qwen3-rerank）。
    current_only=True 时去掉全条废止的强制性条文（部分废止的保留并标注）；整本已废止的规范本来就不在检索索引中。
    personal（个人规范库，10/28）：服务端注入的检索范围；个人库参与时两个库分别取候选、统一重排序，结果带 tier。"""
    from retrieval.personal import search as psearch
    with psearch.use(personal):
        return _search_clauses(query, top_k, current_only, deadline,
                               personal if personal is not None and personal.active else None)


def _search_clauses(query, top_k, current_only, deadline, personal):
    from retrieval.personal import search as psearch
    from retrieval.qa.pipeline import get_retriever  # 共用已加载的检索器
    lib = get_library()
    if personal is not None:
        res = psearch.merged_search(query, personal, top_k=top_k, deadline=deadline)
    else:
        res = get_retriever().search(query, top_k=top_k, deadline=deadline)
    results, filtered = [], []
    for c in res["children"]:
        if personal is not None and c.get("tier") == "personal":
            ix = next((x for x in personal.indexes if x.doc_id == c.get("doc_id")), None)
            std = ix.std if ix else None
        else:
            std, _ = (lib.official if personal is not None else lib).resolve_standard(c["standard_code"])
        rec = lib.clause_record(std, c["clause_id"]) if std else None
        if not rec or (std.get("来源") != "个人" and rec.get("文字差异待复核") == GRADE_MISMATCH):
            continue
        dep = lib.deprecation(std, rec)
        item = {**psearch.tier_fields(std),
                **verification_fields(std, rec),
                "standard_name": std["规范名称"], "standard_code": std["规范编号"], "clause_id": c["clause_id"],
                "record_id": rec["记录ID"], "text": rec["原文文字"].strip(), "score": round(float(c["score"]), 4),
                "standard_status": std["状态"], "mandatory": rec.get("强制性标注", ""), "deprecation": dep,
                "page": lib.page_of(std, rec), "figures": lib.figure_paths(rec["记录ID"])}
        if current_only and dep["deprecated"] and dep["scope"] == "全条":
            filtered.append({k: item[k] for k in ("standard_code", "clause_id", "score")})
            continue
        if any(r["record_id"] == item["record_id"] for r in results):  # 超长条文切成多个子块时只保留一条
            continue
        results.append(item)
    notice = sample_fields(lib) if personal is None or personal.scope != "personal" else {}
    return {"query": query, "results": results, "filtered": filtered, **notice}
