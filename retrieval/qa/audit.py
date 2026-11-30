# -*- coding: utf-8 -*-
"""引用校对：构造记录 ID（节点 13）→ 内存取原文 → 单条校对（节点 14 的 verify_citation）→ 汇总（节点 15）。

节点 14 原版 main() 是 HTTP 响应适配层；这里用内存取值替代 HTTP，其余输入检查与失败结构保持一致：
- lookup_error 非空 → SOURCE_LOOKUP_INPUT_ERROR
- 记录 ID 格式无效 → INVALID_RECORD_ID
- 原文库中无此记录 → SOURCE_NOT_FOUND
- 其余交给原版 verify_citation（比对算法未改动）。
HTTP 专属的状态码、分页、enabled/completed 检查不再适用，删去。

10/16 Q035 排查后新增：把原文交给 verify_citation 前，去掉正文开头的本条条文号。
原文库正文均以条文号开头（如"13.1.2A级数据中心……"），而知识库引文不含条文号；节点 14 的 safe_boundary
为防止"5"误配进"15"，会拒绝前后紧挨字母或数字的匹配，于是以字母或数字开头的引文（"A级……""N+X……"）被误判为不一致。
共影响 17 条记录（50 题评测中误拦 6 条引用：Q024、Q031）。节点 14 的比对算法本身不改。

10/19 新增：引文与原文中的规范编号统一为"GB 50016"写法后再比对（见 unify_std_codes）。
"""
import re

from .dify_nodes import n13_record_id as n13
from .dify_nodes import n14_verify_citation as n14
from .dify_nodes import n15_audit_summary as n15
from .source_store import get_store


def _fail(citation, code, reason):
    # 与节点 14 main() 内部 fail() 的输出结构一致
    fields = ("citation_id", "standard_name", "standard_code", "clause_id", "quote")
    source = citation if isinstance(citation, dict) else {}
    result = {key: source.get(key, "").strip() if isinstance(source.get(key), str) else "" for key in fields}
    result.update({"passed": False, "reason_code": code, "reason": reason,
                   "record_id": "", "pdf_page": "", "reference_text": "", "notes": []})
    return result


_BODY_MARK = re.compile(r"原文文字\s*[：:]")


def strip_clause_prefix(section):
    """去掉原文记录正文开头的本条条文号（只去与"条文号"字段完全一致、且后面不再接数字或小数点的前缀）。"""
    row = n14.parse(section)
    m = _BODY_MARK.search(section)
    cid = (row or {}).get("条文号", "")
    if not (row and m and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+[A-Z]?", cid)):
        return section
    body = section[m.end():]
    p = re.match(r"\s*" + re.escape(cid) + r"(?![0-9.])\s*", body)
    return section[:m.end()] + body[p.end():] if p else section


_STD_CODE = re.compile(r"\b(GB/T|GB|JGJ/T|JGJ|CJJ/T|CJJ|JG/T|JG|CECS)\s*(?=\d)")


def unify_std_codes(text):
    """规范编号统一为带空格写法（GB50016 → GB 50016）。
    10/19 新增：节点 14 的归一化保留字母与数字之间的空格，知识库"GB50016"与原文库"GB 50016"因此被判不一致（Q004）。
    引文与原文在交给节点 14 前统一写法，节点 14 比对算法本身不改。"""
    return _STD_CODE.sub(r"\1 ", text) if isinstance(text, str) else text


def _layout_quote_text(quote, rec, fig):
    """含表格/公式条文：知识库子块正文 = 非表格文字 + 表号表名与表头（build_kb.clause_body）。
    引文去掉末尾的表号表头部分，只留非表格文字参与比对。"""
    from retrieval.build_kb import clause_body
    nt = (fig or {}).get("非表格文字", "")
    body = clause_body(rec, fig) if fig else ""
    extra = body[len(nt):].strip() if fig and body.startswith(nt) else ""
    q = quote.strip()
    if extra and q.endswith(extra):
        q = q[: -len(extra)].strip()
    return q


def check_citation(citation):
    """单条引用校对（第 3 步）：
    - 规范与条文在规范库中查找（支持附录条文 A.0.1 与分段记录），查不到 → 条文不存在（source_exists=False）；
    - 普通条文：引文与校对库原文比对（节点 14 算法不变）；
    - 含表格、公式的条文（需结合原页）：不再整条拦截，引文去掉表号表头后只与非表格文字比对；
    结果比节点 14 多 source_exists、layout、compared_text、source_text、figures 五个字段，供 summary 使用。"""
    from retrieval.library import get_library, GRADE_EXACT, GRADE_TEXT, GRADE_MISMATCH, verification_fields
    from retrieval.v2tools.common import serialize_record
    lib = get_library()
    if not isinstance(citation, dict):
        return {**_fail(citation, "INVALID_CITATION", "引用输入不是对象。"), "source_exists": False}
    std, why = lib.resolve_standard(citation.get("standard_code", ""))
    if not std:
        return {**_fail(citation, "SOURCE_LOOKUP_INPUT_ERROR", why or "规范未收录。"), "source_exists": False}
    rec = lib.clause_record(std, (citation.get("clause_id") or "").strip())
    if not rec:
        return {**_fail(citation, "SOURCE_NOT_FOUND", "规范库中没有这一条文。"), "source_exists": False}
    if std.get("来源") != "个人" and rec.get("文字差异待复核") == GRADE_MISMATCH:
        # 2026-11-17：自建数值不一致记录只供精确查询，不可支撑问答结论。
        return {**_fail(citation, "LOCAL_VERIFICATION_MISMATCH", "本条识别结果与校对版的数值或用词不一致。"),
                "source_exists": False}
    rid = rec["记录ID"]
    fig = lib.figure_entry(rid) or next((lib.figure_entry(k) for k in rec.get("_parts", []) if lib.figure_entry(k)), None)
    layout = rec.get("表格或公式版面", "普通文字") != "普通文字"
    source_text = strip_clause_prefix_text(rec["原文文字"], rec["条文号"])
    quote = unify_std_codes(citation.get("quote", ""))
    row = dict(rec)
    # 节点 14 只匹配资料类型为"规范条文"的记录；附录条文（A.0.1 等）按条文参与比对
    row.update({"替代条文": rec.get("替代条文", "无"), "附图": rec.get("附图", "无"), "资料类型": "规范条文"})
    if std.get("来源") == "个人":
        # 个人规范库（10/28）：上传文件没有人工复核（记录写"未核对"），节点 14 会因此整条拦截；
        # 这里只校验引文与该文件识别出的原文是否一致，"未经校对"由引用上的来源标注说明
        row["文字差异待复核"] = "0处"
    elif rec.get("文字差异待复核") in (GRADE_EXACT, GRADE_TEXT):
        # 2026-11-17：这里只校对引文是否与本地记录一致；机器识别提示另由结构化字段与代码渲染。
        row["文字差异待复核"] = "0处"
    compared = source_text
    if layout:
        compared = fig["非表格文字"] if fig else re.sub(r"\s*\n\s*", "", source_text)
        quote = _layout_quote_text(quote, rec, fig)
        row["表格或公式版面"] = "普通文字"
        row["原文文字"] = rec["条文号"] + compared
    extra = {**verification_fields(std, rec),
             "source_exists": True, "layout": layout, "compared_text": compared, "source_text": source_text,
             "figures": lib.figure_paths(rid) or [p for k in rec.get("_parts", []) for p in lib.figure_paths(k)]}
    if layout and not quote:
        # 子块只有表号表名与表头（整页表格的附录等）：没有可比对的非表格文字
        base = _fail(citation, "PASS", "")
        base.update(passed=True, reason="仅含表号、表名与表头，表格内容以附图为准。", record_id=rid,
                    pdf_page=lib.page_of(std, rec), reference_text=compared)
        return {**base, **extra}
    section = serialize_record(row)
    res = n14.verify_citation({**citation, "quote": quote}, [{"content": unify_std_codes(strip_clause_prefix(section))}])["result"]
    res["pdf_page"] = lib.page_of(std, rec)
    if layout and res.get("passed"):
        res["reason"] = "非表格文字一致；表格、公式内容以附图为准。"
    return {**res, **extra}


def strip_clause_prefix_text(body, cid):
    m = re.match(r"\s*" + re.escape(cid) + r"(?![0-9.])\s*", body or "")
    return (body[m.end():] if m else body or "").strip()


def audit(judge, citations, binding_errors, evidence_clauses=()):
    """返回 (checks, summary 输出 {answer, answer_mode, audit, items, deprecation_notices})。
    10/20 起汇总改用 summary.summarize（第 3 步校对规则），节点 15 原件保留作对照。"""
    from .summary import summarize
    checks = [check_citation(c) for c in citations]
    return checks, summarize(judge, citations, binding_errors, checks, evidence_clauses)
