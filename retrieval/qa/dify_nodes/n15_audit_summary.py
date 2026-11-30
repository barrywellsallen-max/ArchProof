"""Dify 输入 judge:Object、checks:Array[Object]、binding_errors:Array[Object]。
输出仍为 answer:String、answer_mode:String、audit:Object。
依赖引用全部通过才保留对应要点；永不直接输出 Judge.final_answer。
"""
import re

FALLBACK = "【回答】\n\n当前检索到的规范 Evidence 不足以支持对该问题作出可靠结论，暂无法给出确定性的规范回答。"


def main(judge, checks, binding_errors):
    audit = {
        "status": "CHECK_ERROR", "original_answer_mode": "", "rule_version": "evidence_ids_v3",
        "total_count": 0, "passed_count": 0, "failed_count": 0,
        "passed_ids": [], "failed_ids": [], "results": [], "message": "",
        "item_total_count": 0, "item_passed_count": 0, "item_failed_count": 0,
        "item_results": [], "used_citation_ids": [],
        "binding_error_count": 0, "binding_errors": []
    }

    def stop(message):
        audit["status"] = "CHECK_ERROR"
        audit["message"] = message
        return {"answer": "【回答】\n\n本次引用校对未能完整完成，暂无法给出确定性的规范回答。\n\n【校对说明】\n" + message,
                "answer_mode": "FALLBACK", "audit": audit}

    if not isinstance(judge, dict) or judge.get("answer_mode") not in ("FULL", "LIMITED", "FALLBACK"):
        return stop("Judge 输入或回答模式无效。")
    mode = judge["answer_mode"]
    audit["original_answer_mode"] = mode
    citations, items = judge.get("citations"), judge.get("answer_items")
    if not isinstance(citations, list) or not isinstance(items, list):
        return stop("Judge 缺少 citations 或 answer_items 数组，请使用新版解析节点的 judge 输出。")
    if not isinstance(checks, list):
        return stop("迭代校对结果不是数组。")
    missing = judge.get("missing_aspects")
    if not isinstance(missing, list) or any(not isinstance(v, str) for v in missing):
        return stop("missing_aspects 必须是字符串数组。")
    audit["total_count"], audit["item_total_count"] = len(citations), len(items)
    if mode == "FALLBACK":
        if citations or items or checks or binding_errors or judge.get("binding_errors") != []:
            return stop("FALLBACK 却含有引用、要点或残留校对结果。")
        audit.update(status="NO_CITATIONS", message="没有待校对的引用及可放行要点。")
        return {"answer": FALLBACK, "answer_mode": "FALLBACK", "audit": audit}
    if not items:
        return stop("FULL/LIMITED 必须提供回答要点。")

    expected = {}
    fields = ("citation_id", "standard_name", "standard_code", "clause_id", "quote")
    for cite in citations:
        if not isinstance(cite, dict) or any(not isinstance(cite.get(k), str) for k in fields):
            return stop("引用缺少约定的字符串字段。")
        cid = cite["citation_id"]
        if not re.fullmatch(r"c[1-9][0-9]*", cid) or cid in expected or not cite["quote"].strip():
            return stop("引用编号无效、重复或原文为空。")
        expected[cid] = cite
    item_ids = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str):
            return stop("要点结构异常。")
        iid = item["item_id"]
        if not re.fullmatch(r"a[1-9][0-9]*", iid) or iid in item_ids:
            return stop("要点编号无效或重复，无法确定删除范围。")
        item_ids.add(iid)

    if not isinstance(binding_errors, list) or judge.get("binding_errors") != binding_errors:
        return stop("binding_errors未绑定本次解析节点输出，或与judge不一致。")
    binding_by_item = {}
    for row in binding_errors:
        if (not isinstance(row, dict) or row.get("item_id") not in item_ids or
                row["item_id"] in binding_by_item or
                not isinstance(row.get("reason_code"), str) or not row["reason_code"] or
                not isinstance(row.get("reason"), str) or not row["reason"]):
            return stop("依据绑定错误记录无效或要点编号重复。")
        binding_by_item[row["item_id"]] = row
    audit["binding_errors"] = binding_errors
    audit["binding_error_count"] = len(binding_errors)

    actual = {}
    for row in checks:
        if row is None:
            continue
        if not isinstance(row, dict):
            return stop("校对结果必须是一维对象数组。")
        cid = row.get("citation_id")
        if not isinstance(cid, str) or cid not in expected or cid in actual:
            return stop("校对结果引用编号缺失、重复或不属于本次回答。")
        if type(row.get("passed")) is not bool:
            return stop("passed 必须是布尔值。")
        # 通过和失败结果均核对当前引用，避免复用旧测试产生的误放行/误删除。
        for field in fields[1:]:
            if row.get(field) != expected[cid][field].strip():
                return stop("校对结果与本次引用不一致，请检查变量绑定或旧测试数据。")
        if row["passed"] and (row.get("reason_code") != "PASS" or
                any(not isinstance(row.get(k), str) or not row[k].strip() for k in ("record_id", "reference_text"))):
            return stop("通过结果缺少有效的原文定位信息。")
        actual[cid] = row
    for cid, cite in expected.items():
        if cid not in actual:
            actual[cid] = {**{k: cite[k].strip() for k in fields}, "passed": False,
                           "reason_code": "MISSING_CHECK", "reason": "本条引用未取得校对结果。",
                           "record_id": "", "pdf_page": "", "reference_text": "", "notes": []}
        row = actual[cid]
        audit["results"].append(row)
        audit["passed_ids" if row["passed"] else "failed_ids"].append(cid)
    audit["passed_count"], audit["failed_count"] = len(audit["passed_ids"]), len(audit["failed_ids"])
    audit["status"] = ("NO_CITATIONS" if not expected else "ALL_PASS" if not audit["failed_count"] else "PARTIAL_PASS" if audit["passed_count"] else "NONE_PASS")

    retained, dropped = [], []
    for item in items:
        iid, text, deps = item["item_id"], item.get("text"), item.get("citation_ids")
        valid_deps = isinstance(deps, list) and all(isinstance(v, str) for v in deps)
        result = {"item_id": iid, "retained": False, "citation_ids": deps if valid_deps else [],
                  "failed_citation_ids": [], "reason_code": "", "reason": ""}
        if iid in binding_by_item:
            err = binding_by_item[iid]
            result.update(reason_code=err["reason_code"], reason="依据ID绑定失败：" + err["reason"] + "本要点未输出。")
        elif not isinstance(text, str) or not text.strip() or re.search(r"【(?:回答|简要回答|理解说明|尚无法确认|规范依据|校对说明)】", text):
            result.update(reason_code="INVALID_ITEM_TEXT", reason="要点正文为空或含有独立章节标记，本要点未输出。")
        elif not valid_deps or not deps or len(set(deps)) != len(deps) or any(cid not in expected for cid in deps):
            result.update(reason_code="INVALID_ITEM_BINDING", reason="要点没有有效、唯一且存在于本次引用列表中的依据绑定，本要点未输出。")
        else:
            failed_deps = [cid for cid in deps if not actual[cid]["passed"]]
            result["failed_citation_ids"] = failed_deps
            if failed_deps:
                result.update(reason_code="DEPENDENCY_NOT_PASSED", reason="依赖引用 " + "、".join(failed_deps) + " 未全部通过，本要点未输出。")
            else:
                result.update(retained=True, reason_code="RETAINED", reason="全部依赖引用通过，按 Judge 的引用绑定关系保留本要点。")
        audit["item_results"].append(result)
        (retained if result["retained"] else dropped).append(item)
    audit["item_passed_count"], audit["item_failed_count"] = len(retained), len(dropped)
    used = {cid for item in retained for cid in item["citation_ids"]}
    audit["used_citation_ids"] = [cid for cid in expected if cid in used]

    def label(cid):
        cite = expected[cid]
        return "[%s]《%s》%s，条文 %s" % (cid, cite["standard_name"].strip() or "未提供",
                   cite["standard_code"].strip() or "未提供", cite["clause_id"].strip() or "未提供")

    reasons = ["要点 " + row["item_id"] + "：" + row["reason"] for row in audit["item_results"] if not row["retained"]]
    for cid in audit["failed_ids"]:
        reason = actual[cid].get("reason")
        reasons.append(label(cid) + "：" + (reason.strip() if isinstance(reason, str) and reason.strip() else "引用未通过校对。"))
    missing = list(dict.fromkeys(v.strip() for v in missing if v.strip()))
    if not retained:
        audit["message"] = "没有要点的全部依赖引用同时通过或绑定有效，停止输出规范结论；引用通过数量不等于可放行要点数量。"
        answer = "【回答】\n\n当前没有满足依据校对要求的完整回答要点，暂无法给出确定性的规范回答。"
        if reasons:
            answer += "\n\n【校对说明】\n\n" + "\n".join(reasons)
        if missing:
            answer += "\n\n【尚无法确认】\n\n当前 Evidence 尚不足以确认：\n" + "\n".join("- " + v for v in missing)
        return {"answer": answer, "answer_mode": "FALLBACK", "audit": audit}

    final_mode = "LIMITED" if mode == "LIMITED" or dropped or missing or audit["failed_count"] else "FULL"
    audit["message"] = "仅放行依赖引用全部通过且绑定有效的要点；未进行结论正确性或适用性审查。"
    lines = [str(i) + ". " + item["text"].strip() + " " + " ".join("[" + cid + "]" for cid in item["citation_ids"])
             for i, item in enumerate(retained, 1)]
    answer = "【简要回答】\n\n" + "\n\n".join(lines)
    notices = []
    if missing:
        notices.append("当前 Evidence 尚不足以确认：\n" + "\n".join("- " + v for v in missing))
    if reasons:
        notices.append("以下要点因依据校对或绑定问题暂未输出：\n" + "\n".join(reasons))
    if mode == "LIMITED" and not notices:
        notices.append("当前 Evidence 仅支持以上部分要点，尚不足以完整回答用户问题。")
    if notices:
        answer += "\n\n【尚无法确认】\n\n" + "\n\n".join(notices)
    sources = []
    for cid in audit["used_citation_ids"]:
        cite, row = expected[cid], actual[cid]
        source = label(cid) + "\n“" + cite["quote"].strip() + "”"
        source += "\n原文定位：" + row["record_id"] + "；PDF文件页码：" + str(row.get("pdf_page", ""))
        if row.get("notes"):
            source += "\n校对备注：存在规则允许的文字排版或列表标点差异。"
        sources.append(source)
    answer += "\n\n【规范依据】\n\n" + "\n\n".join(sources)
    return {"answer": answer, "answer_mode": final_mode, "audit": audit}
