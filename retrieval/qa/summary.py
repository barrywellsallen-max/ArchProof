# -*- coding: utf-8 -*-
"""校对汇总与回答组装（第 3 步，替代节点 15 在流程中的位置；节点 15 原件保留在 dify_nodes/ 作对照）。

相对节点 15 的规则变化：
1. 部分依据未通过：要点的依据中至少 1 条通过就保留，标注"待验证：部分依据未通过校对"，回答降为 LIMITED。
   未通过的依据分两类：条文在校对库中不存在 → 丢弃；条文存在但摘录对不上 → 原文区展示校对库原文并注明"以校对库原文为准，请核对"。
2. 含表格、公式的条文（需结合原页）不再整条拦截：引文只与非表格文字比对（见 audit.check_citation）；
   要点中出现非表格文字里没有的数字时标"待验证"；原文区展示非表格原文 + 附图路径。
3. 废止提示：引用了已废止强制性条文（或其替代条文）时，回答末尾附废止提示（依据规范、日期，部分废止精确到款）。
要点全部依据未通过、依据绑定错误、要点正文无效时仍不输出该要点（与节点 15 相同）。
"""
import re

from retrieval.library import code_key, get_library, norm_clause, reverse_notice_item

FALLBACK = "【回答】\n\n当前检索到的规范 Evidence 不足以支持对该问题作出可靠结论，暂无法给出确定性的规范回答。"
PENDING_PARTIAL = "待验证：部分依据未通过校对"
PENDING_NUMBER = "待验证：要点中的数值未见于条文的非表格文字，请对照附图核对"
MAX_ITEMS = 10  # 回答直接展示的要点上限（10/20 产品决定）；其余按所引条文所在的节折叠
ABOLISHED_TABLE_NOTE = "该条强制性条文已废止，新规范中无直接对应条文；表中数值仅供参考，不作为现行要求"
SECTION_MARK_RE = re.compile(r"【(?:回答|简要回答|理解说明|尚无法确认|规范依据|校对说明|废止提示)】")
# 条文号可带一个字母后缀（GB 50016 的 5.1.3A 等，11/05）
LABEL_NUM_RE = re.compile(r"(?:表|图|第|式)\s*[A-Z0-9]+(?:[.．][0-9]+)*[A-Z]?(?:-[0-9]+)?\s*条?|[（(][0-9]+(?:\.[0-9]+)+[A-Z]?(?:-[0-9]+)?[）)]")
NUM_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def numbers(text):
    """去掉表号、条文号、公式编号后剩下的数值。"""
    return set(NUM_RE.findall(LABEL_NUM_RE.sub(" ", text or "")))


PERSONAL_NOTE = "依据为你上传的文件，未经校对，请核对原文"          # 只依据个人规范库形成的要点（10/28）
PERSONAL_LABEL = "（你上传的文件 · 未经校对 · 时效未知）"


def personal_note_for(uploaders):
    """按要点引用的个人库文件上传人生成加注（uploaders：每条引用对应的上传人用户名，空串表示本人）。
    只依据本人沿用 PERSONAL_NOTE；只依据他人写"依据为 X 上传的文件，未经校对，请核对原文"；
    两者都有写"依据为你和 X 上传的文件，未经校对，请核对原文"（多人顿号分隔）。"""
    has_self = any(not u for u in uploaders)
    others = list(dict.fromkeys(u for u in uploaders if u))
    if not others:
        return PERSONAL_NOTE
    who = "、".join(others)
    if has_self:
        return f"依据为你和 {who} 上传的文件，未经校对，请核对原文"
    return f"依据为 {who} 上传的文件，未经校对，请核对原文"


def is_personal_note(text):
    return bool(text) and text.startswith("依据为") and text.endswith("上传的文件，未经校对，请核对原文")


def _cite_uploader(cite, lib):
    if cite.get("tier") != "personal" or not hasattr(lib, "uploader_name"):
        return ""
    doc_id = cite.get("doc_id") or ""
    if not doc_id:
        std, _ = lib.resolve_standard(cite.get("standard_code", ""))
        if std and std.get("来源") == "个人":
            doc_id = std.get("文件id", "")
    return lib.uploader_name(doc_id)


def _code_regex(code):
    """把规范编号转为容忍空格与连接号写法的正则片段（如 'DBJ 15-133-2018' 匹配 'DBJ15-133-2018'）。"""
    s = (code or "").strip()
    if len(s) < 2:
        return ""
    tokens = [re.escape(t) for t in re.split(r"[\s\-—–－]+", s) if t]
    if not tokens:
        return ""
    # 字母与数字交界处也允许可选空格（如 DBJ15 vs DBJ 15）
    parts = []
    for tok in tokens:
        parts.append(re.sub(r"([A-Za-z])(?=\d)", r"\1\\s*", tok))
    return r"[\s\-—–－]*".join(parts)


def _rewrite_shared_item_text(text, citation_ids, cites, lib):
    """仅当组合库含他人共享文件时，把要点正文中对应他人共享文件的"你上传的…"确定性替换为"<用户名> 上传的…"。
    无他人共享文件、不涉及他人共享文件的要点、本人文件的"你上传的"一律不动。"""
    if not text or "你上传的" not in text or not getattr(lib, "shared_uploaders", None):
        return text
    has_self = False
    # uploader -> {"names": set(), "codes": set()}
    by_uploader = {}
    for cid in citation_ids:
        cite = cites.get(cid)
        if not cite or cite.get("tier") != "personal":
            continue
        uploader = _cite_uploader(cite, lib)
        if not uploader:
            has_self = True
            continue
        bucket = by_uploader.setdefault(uploader, {"names": set(), "codes": set()})
        doc_id = cite.get("doc_id") or ""
        std = None
        if doc_id and hasattr(lib, "by_doc") and doc_id in lib.by_doc:
            std = lib.by_doc[doc_id].std
        if std is None:
            std, _ = lib.resolve_standard(cite.get("standard_code", ""))
        for name in ((std or {}).get("规范名称"), cite.get("standard_name")):
            v = (name or "").strip().strip("《》")
            if len(v) >= 2:
                bucket["names"].add(v)
        for code in ((std or {}).get("规范编号"), cite.get("standard_code")):
            v = (code or "").strip()
            if len(v) >= 2:
                bucket["codes"].add(v)
                no_year = re.sub(r"[\s\-—–－]+[12][0-9]{3}(?:（[^）]*）|\([^)]*\))?$", "", v).strip()
                if len(no_year) >= 2 and no_year != v:
                    bucket["codes"].add(no_year)
    if not by_uploader:
        return text
    out = text
    for uploader, info in by_uploader.items():
        alts = [re.escape(n) for n in sorted(info["names"], key=len, reverse=True)]
        alts += [p for p in (_code_regex(c) for c in sorted(info["codes"], key=len, reverse=True)) if p]
        if alts:
            pat = re.compile(r"你上传的(\s*(?:规范|文件)?\s*《?(?:" + "|".join(alts) + r")》?)", re.IGNORECASE)
            out = pat.sub(lambda m, u=uploader: f"{u} 上传的" + m.group(1), out)
    # 若该要点只引用同一位他人的共享文件（不含本人文件），兜底替换未写书名的"你上传的"（如"你上传的规范规定…"）
    if not has_self and len(by_uploader) == 1 and "你上传的" in out:
        only_uploader = next(iter(by_uploader))
        out = out.replace("你上传的", f"{only_uploader} 上传的")
    return out


def _label(cite, lib=None):
    base = "[%s]《%s》%s，条文 %s" % (cite["citation_id"], cite["standard_name"].strip() or "未提供",
                                   cite["standard_code"].strip() or "未提供", cite["clause_id"].strip() or "未提供")
    if cite.get("tier") != "personal":
        return base
    uploader = _cite_uploader(cite, lib) if lib is not None else ""
    if uploader:
        return base + f"（{uploader} 上传的文件 · 未经校对 · 时效未知）"
    return base + PERSONAL_LABEL


def summarize(judge, citations, binding_errors, checks, evidence_clauses=()):
    """返回 {"answer", "answer_mode", "audit", "items", "deprecation_notices"}。
    checks：audit.check_citation 的结果（与 citations 一一对应，按 citation_id 关联）；
    evidence_clauses：检索命中的条文 [(规范编号, 条文号)]，其中已废止的强制性条文也给废止提示（即使未被引用）。"""
    lib = get_library()
    audit = {"status": "", "rule_version": "step3_partial_v1", "original_answer_mode": judge.get("answer_mode", ""),
             "total_count": len(citations), "passed_count": 0, "failed_count": 0, "passed_ids": [], "failed_ids": [],
             "dropped_ids": [], "mismatch_ids": [], "results": checks, "item_total_count": len(judge.get("answer_items") or []),
             "item_passed_count": 0, "item_failed_count": 0, "item_pending_count": 0, "item_results": [],
             "used_citation_ids": [], "binding_error_count": len(binding_errors), "binding_errors": binding_errors,
             "message": ""}
    mode = judge.get("answer_mode")
    if mode == "FALLBACK" or not judge.get("answer_items"):
        audit["status"] = "NO_CITATIONS"
        return {"answer": FALLBACK, "answer_mode": "FALLBACK", "audit": audit, "items": [], "folded_items": [],
                "folded_groups": [], "deprecation_notices": []}
    cites = {c["citation_id"]: c for c in citations}
    chk = {c["citation_id"]: c for c in checks}
    for cid in cites:
        r = chk.get(cid, {})
        if r.get("passed"):
            audit["passed_ids"].append(cid)
        else:
            audit["failed_ids"].append(cid)
            # 条文存在（校对库查得到记录）→ 摘录对不上；否则 → 条文不存在，丢弃
            (audit["mismatch_ids"] if r.get("source_exists") else audit["dropped_ids"]).append(cid)
    audit["passed_count"], audit["failed_count"] = len(audit["passed_ids"]), len(audit["failed_ids"])
    audit["status"] = "ALL_PASS" if not audit["failed_ids"] else "PARTIAL_PASS" if audit["passed_ids"] else "NONE_PASS"

    binding_by_item = {b["item_id"]: b for b in binding_errors}
    retained, dropped, results = [], [], []
    for item in judge["answer_items"]:
        iid, text, deps = item["item_id"], item.get("text") or "", list(item.get("citation_ids") or [])
        res = {"item_id": iid, "retained": False, "citation_ids": deps, "failed_citation_ids": [],
               "pending": [], "reason_code": "", "reason": ""}
        if iid in binding_by_item:
            res.update(reason_code=binding_by_item[iid]["reason_code"], reason="依据ID绑定失败：" + binding_by_item[iid]["reason"])
        elif not text.strip() or SECTION_MARK_RE.search(text):
            res.update(reason_code="INVALID_ITEM_TEXT", reason="要点正文为空或含有独立章节标记，本要点未输出。")
        elif not deps or any(c not in cites for c in deps):
            res.update(reason_code="INVALID_ITEM_BINDING", reason="要点没有有效的依据绑定，本要点未输出。")
        else:
            passed = [c for c in deps if chk.get(c, {}).get("passed")]
            failed = [c for c in deps if c not in passed]
            res["failed_citation_ids"] = failed
            if not passed:
                res.update(reason_code="NO_DEPENDENCY_PASSED", reason="依赖引用 " + "、".join(failed) + " 均未通过校对，本要点未输出。")
            else:
                res.update(retained=True, reason_code="RETAINED", reason="至少一条依据通过校对。")
                if failed:
                    res["pending"].append(PENDING_PARTIAL)
                # 含表格/公式的依据：要点中的数值须见于依据的非表格文字
                layout = [c for c in passed if chk[c].get("layout")]
                if layout:
                    allowed = set()
                    for c in passed + [c for c in failed if c in audit["mismatch_ids"]]:
                        allowed |= numbers(chk[c].get("compared_text") or chk[c].get("reference_text") or "")
                    if numbers(text) - allowed:
                        res["pending"].append(PENDING_NUMBER)
        results.append(res)
        (retained if res["retained"] else dropped).append((item, res))
    audit["item_results"] = results
    audit["item_passed_count"], audit["item_failed_count"] = len(retained), len(dropped)
    audit["item_pending_count"] = sum(1 for _, r in retained if r["pending"])
    # 原文区展示：通过的依据 + 摘录对不上的依据（以校对库原文为准）；条文不存在的依据丢弃
    shown = []
    for item, r in retained:
        for c in item["citation_ids"]:
            if c in audit["dropped_ids"] or c in shown:
                continue
            shown.append(c)
    audit["used_citation_ids"] = [c for c in cites if c in shown]

    missing = list(dict.fromkeys(v.strip() for v in (judge.get("missing_aspects") or []) if isinstance(v, str) and v.strip()))
    reasons = ["要点 " + r["item_id"] + "：" + r["reason"] for r in results if not r["retained"]]
    for c in audit["failed_ids"]:
        kind = "条文在校对库中不存在，已丢弃该依据" if c in audit["dropped_ids"] else "摘录与校对库原文对不上，原文区以校对库原文为准"
        reasons.append(_label(cites[c], lib) + "：" + kind + "（" + (chk.get(c, {}).get("reason") or "未通过校对") + "）")
    if not retained:
        answer = "【回答】\n\n当前没有满足依据校对要求的回答要点，暂无法给出确定性的规范回答。"
        if reasons:
            answer += "\n\n【校对说明】\n\n" + "\n".join(reasons)
        if missing:
            answer += "\n\n【尚无法确认】\n\n当前 Evidence 尚不足以确认：\n" + "\n".join("- " + v for v in missing)
        audit["message"] = "没有要点至少有一条依据通过校对。"
        return {"answer": answer, "answer_mode": "FALLBACK", "audit": audit, "items": [], "folded_items": [],
                "folded_groups": [], "deprecation_notices": []}

    # 废止提示：引用到的已废止强制性条文，或替代条文对应的原条文
    notices = deprecation_notices([cites[c] for c in shown], lib, evidence_clauses)
    # 要点超过 MAX_ITEMS 条时，只展示前 MAX_ITEMS 条（按证据判定给出的顺序），其余按所引条文所在的节分组折叠。
    # 被折叠的要点同样经过上面的引用校对，完整保留在结构化结果 folded_items 中；【规范依据】包含全部通过校对的要点（含折叠要点）所引条文。
    shown_items, folded = retained[:MAX_ITEMS], retained[MAX_ITEMS:]
    folded_items, folded_groups = _fold(folded, cites, chk, lib, audit["dropped_ids"])
    shown_cites = []
    for item, _r in retained:
        for c in item["citation_ids"]:
            if c in shown and c not in shown_cites:
                shown_cites.append(c)
    lines, out_items = [], []
    for i, (item, r) in enumerate(shown_items, 1):
        kept = [c for c in item["citation_ids"] if c not in audit["dropped_ids"]]
        item_text = _rewrite_shared_item_text(item["text"].strip(), kept, cites, lib)
        tags = " ".join("[" + c + "]" for c in kept)
        line = f"{i}. {item_text} {tags}"
        dep_ids = [c for c in item["citation_ids"] if c in shown and _is_abolished(cites[c], lib)]
        if dep_ids:
            line += "（所引" + "、".join("[" + c + "]" for c in dep_ids) + "为已废止的原强制性条文，见废止提示）"
        if r["pending"]:
            line += "（" + "；".join(r["pending"]) + "）"
        if kept and all(cites[c].get("tier") == "personal" for c in kept):
            line += "（" + personal_note_for([_cite_uploader(cites[c], lib) for c in kept]) + "）"
        lines.append(line)
        out_items.append({"item_id": item["item_id"],
                          "text": _rewrite_shared_item_text(item["text"], kept, cites, lib),
                          "citation_ids": item["citation_ids"], "pending": r["pending"]})
    answer = "【简要回答】\n\n" + "\n\n".join(lines)
    if folded_groups:
        multi = len({g["standard_code"] for g in folded_groups}) > 1
        answer += (f"\n\n另有 {len(folded)} 条相关规定（已折叠，可继续追问）："
                   + "、".join((f"《{g['standard_name']}》" if multi else "") + f"第 {g['section']} 节 {g['title']}（{g['count']} 条）"
                              for g in folded_groups))
    blocks = []
    if missing:
        blocks.append("当前 Evidence 尚不足以确认：\n" + "\n".join("- " + v for v in missing))
    if reasons:
        blocks.append("以下要点或依据未通过校对：\n" + "\n".join(reasons))
    if mode == "LIMITED" and not blocks:
        blocks.append("当前 Evidence 仅支持以上部分要点，尚不足以完整回答用户问题。")
    if blocks:
        answer += "\n\n【尚无法确认】\n\n" + "\n\n".join(blocks)
    if notices:
        answer += "\n\n【废止提示】\n\n" + "\n".join(
            "- " + n["text"] + (f"\n  附表截图（{ABOLISHED_TABLE_NOTE}）：" + "；".join(n["figures"]) if n.get("figures") else "")
            + "".join(f"\n  现行条文 {x['standard_code']} 第 {x['clause_id']} 条附图：" + "；".join(x["figures"])
                      for x in n.get("replacement_figures") or [])
            for n in notices)
    sources = []
    for c in shown_cites:
        cite, r = cites[c], chk.get(c, {})
        if c in audit["mismatch_ids"]:
            src = _label(cite, lib) + "\n以校对库原文为准，请核对：\n“" + (r.get("source_text") or "").strip() + "”"
        elif r.get("layout"):
            src = _label(cite, lib) + "\n“" + (r.get("compared_text") or "").strip() + "”"
        else:
            src = _label(cite, lib) + "\n“" + cite["quote"].strip() + "”"
        if r.get("record_id"):
            if r.get("verification_note"):
                src += "\n" + r["verification_note"]
            src += "\n原文定位：" + r["record_id"] + ("；PDF文件页码：" + r["pdf_page"] if r.get("pdf_page") else "")
        if r.get("figures"):
            src += "\n附图：" + "；".join(r["figures"])
        for a in related_appendices(cite, lib):
            src += f"\n{a['note']}" + (f"（附录截图 {len(a['figures'])} 张：{a['figures'][0]} 等）" if a["figures"] else "")
        sources.append(src)
    answer += "\n\n【规范依据】\n\n" + "\n\n".join(sources)
    pending = audit["item_pending_count"] > 0
    final_mode = "LIMITED" if (mode == "LIMITED" or dropped or missing or audit["failed_count"] or pending) else "FULL"
    audit["message"] = "至少一条依据通过即保留要点；部分依据未通过或数值未见于非表格文字的要点标注待验证。"
    return {"answer": answer, "answer_mode": final_mode, "audit": audit,
            "items": out_items,
            "folded_items": folded_items, "folded_groups": folded_groups,
            "deprecation_notices": notices}


def _fold(folded, cites, chk, lib, dropped_ids=()):
    """折叠的要点按其第一条通过校对的依据所在的节分组，返回 (folded_items, folded_groups)。"""
    items, groups = [], {}
    for item, r in folded:
        passed = [c for c in item["citation_ids"] if chk.get(c, {}).get("passed")] or item["citation_ids"]
        cite = cites[passed[0]]
        std, _ = lib.resolve_standard(cite["standard_code"])
        sec, title = lib.section_of(std, cite["clause_id"]) if std else (cite["clause_id"].rsplit(".", 1)[0], "")
        key = (cite["standard_code"], sec)
        g = groups.setdefault(key, {"standard_code": cite["standard_code"], "standard_name": cite["standard_name"],
                                    "section": sec, "title": title, "count": 0, "item_ids": []})
        g["count"] += 1
        g["item_ids"].append(item["item_id"])
        kept = [c for c in item["citation_ids"] if c not in dropped_ids]
        items.append({"item_id": item["item_id"], "text": _rewrite_shared_item_text(item["text"], kept, cites, lib),
                      "citation_ids": item["citation_ids"],
                      "pending": r["pending"], "section": f"{sec} {title}".strip(), "standard_code": cite["standard_code"]})
    return items, list(groups.values())


def _is_abolished(cite, lib):
    std, _ = lib.resolve_standard(cite["standard_code"])
    if not std:
        return False
    rec = lib.clause_record(std, cite["clause_id"])
    return bool(rec) and lib.deprecation(std, rec)["deprecated"] and std["状态"] != "已废止"


def related_appendices(cite, lib):
    std, _ = lib.resolve_standard(cite["standard_code"])
    rec = lib.clause_record(std, cite["clause_id"]) if std else None
    return lib.related_appendices(std, rec) if rec else []


def _section(cid):
    return cid.rsplit(".", 1)[0]


def deprecation_notices(cites, lib, evidence_clauses=()):
    """废止提示（10/20 中期检查后的口径）：
    - 只为与回答直接相关的已废止强制性条文生成：① 回答中引用的；② 回答引用了它的替代条文的；
      ③ 检索命中、且与某条被引用条文同属一节（同规范、条文号前两级相同）的；
    - 依据规范、日期、废止范围与替代条文都相同的多条合并为一行，例如
      "GB 50096-2011 第 6.3.1、6.3.2、6.3.5 条已废止（依据 GB 55038-2025，自 2025-05-01 起），现行条文为 GB 55038-2025 第 4.2.2 条"。"""
    cited = [(c["standard_code"], c["clause_id"]) for c in cites]
    cited_flat = {(code.replace(" ", ""), cid) for code, cid in cited}
    candidates = list(cited)
    for (_code, cid), x in lib.replacement.items():                      # ②
        if any((r["规范编号"].replace(" ", ""), r["条文号"]) in cited_flat for r in x["对应条文"]):
            candidates.append((x["原规范编号"], cid))
    cited_sections = {(code.replace(" ", ""), _section(cid)) for code, cid in cited}
    for code, cid in evidence_clauses:                                   # ③
        if (code.replace(" ", ""), _section(cid)) in cited_sections:
            candidates.append((code, cid))
        elif hasattr(lib, "replacement_state"):
            std, _ = lib.resolve_standard(code)
            norm_cid = norm_clause(cid)
            if (std and std.get("来源") != "个人" and std["状态"] != "已废止"
                    and lib.replacement_state(std, norm_cid) == "确认无对应"):
                candidates.append((code, norm_cid))
    rows, seen = [], set()
    for code, cid in candidates:
        std, _ = lib.resolve_standard(code)
        if not std or (std["规范编号"], cid) in seen or std["状态"] == "已废止":
            continue
        rec = lib.clause_record(std, cid)
        dep = lib.deprecation(std, rec) if rec else None
        if not dep or not dep["deprecated"]:
            continue
        seen.add((std["规范编号"], cid))
        reps, note = lib.replacements(std, cid)
        pending = lib.replacement_state(std, cid) == "待项目开发者确认"  # 项目开发者确认前：只写已废止，不写对应条文的有无（11/05）
        rows.append({"std": std, "clause_id": cid, "dep": dep, "reps": reps, "no_direct_match": bool(note),
                     "pending": pending, "rest": "其余各款现行有效" if "其余各款现行有效" in rec.get("强制性标注", "")
                     else "本条其余款仍为强制性条文"})
    groups = {}
    for r in rows:
        partial = r["dep"]["scope"] if r["dep"]["scope"] != "全条" else ""
        key = (r["std"]["规范编号"], r["dep"]["basis"], r["dep"]["date"], r["clause_id"] if partial else "",  # 部分废止的各条单独成行
               tuple((x["standard_code"], x["clause_id"], bool(x.get("partial"))) for x in r["reps"]),
               r["no_direct_match"], r["pending"])
        groups.setdefault(key, []).append(r)
    out = []
    for (code, basis, date, _p, reps_key, no_match, pending), rs in groups.items():
        std = rs[0]["std"]
        ids = [r["clause_id"] for r in rs]
        scope = rs[0]["dep"]["scope"]
        where = f"{std['规范名称']} {code} 第 {'、'.join(ids)} 条" + (scope if scope.startswith("第") else "")
        if pending:
            text = f"{where}已废止（依据 {basis}，自 {date} 起）。"
        elif no_match or not reps_key:
            text = f"{where}已废止（依据 {basis}，自 {date} 起）；该强制性条文已废止，新规范中未找到直接对应条文。"
        else:
            rest = f"（{rs[0]['rest']}）" if scope.startswith("第") else ""
            text = (f"{where}已废止（依据 {basis}，自 {date} 起）{rest}，现行条文为 "
                    + "、".join(f"{c} 第 {k} 条" + ("（部分对应）" if p else "") for c, k, p in reps_key)
                    + "，结论以现行条文为准。")
        # 已废止且无直接对应的表格条文：附原表截图供参考（10/20 产品决定）
        figs = [p for r in rs for p in lib.figure_paths(f"{std['记录ID前缀']}.C.{r['clause_id']}")] if no_match else []
        # 11/07：替代条文有附图、而回答没有引用该替代条文时，附图随替代条文一起展示（回答已引用的，附图已在规范依据中）
        rep_figs = [{"standard_code": x["standard_code"], "clause_id": x["clause_id"], "figures": x["figures"]}
                    for x in rs[0]["reps"] if x.get("figures")
                    and (x["standard_code"].replace(" ", ""), x["clause_id"]) not in cited_flat]
        out.append({"standard_code": code, "clause_ids": ids, "scope": scope, "basis": basis, "date": date,
                    "replacements": rs[0]["reps"], "no_direct_match": no_match, "figures": figs,
                    "replacement_figures": rep_figs, "text": text})
    # 个人规范库：上传文件的编号在官方规范清单中为整本废止（10/28，需求第 4 节）
    personal = {}
    for c in cites:
        if c.get("tier") != "personal":
            continue
        std, _ = lib.resolve_standard(c["standard_code"])
        if std and std.get("来源") == "个人" and std["状态"] == "已废止":
            personal.setdefault(std["规范编号"], (std, []))[1].append(c["clause_id"])
    for code, (std, ids) in personal.items():
        info = std.get("废止信息") or {}
        uploader = lib.uploader_name(std) if hasattr(lib, "uploader_name") else ""
        who_prefix = f"{uploader} 上传的" if uploader else "你上传的"
        out.append({"standard_code": code, "clause_ids": ids, "scope": "整本规范", "basis": info.get("被哪本规范废止", ""),
                    "date": info.get("自何日起", ""), "replacements": [], "no_direct_match": True, "figures": [], "tier": "personal",
                    "text": f"{who_prefix}{std['规范名称']} {code} 已整本废止（据官方规范清单），所引第 {'、'.join(ids)} 条仅供查阅，"
                            "不作为现行有效规范依据。"})
    # 反向说明（11/26）：引用的现行条文若整条替代了已废止旧条文，且该对（旧条文 → 现行条文）未在正向提示中出现，补加固定一行
    if hasattr(lib, "reverse_replacements"):
        forward_pairs = set()
        for n in out:
            if n.get("tier") == "personal":
                continue
            old_num = code_key(n["standard_code"])[0]
            for ocid in n.get("clause_ids") or []:
                ocid_norm = norm_clause(ocid)
                for rep in n.get("replacements") or []:
                    forward_pairs.add((old_num, ocid_norm, code_key(rep["standard_code"])[0], norm_clause(rep["clause_id"])))
        seen_reverse_old = set()
        for c in cites:
            if c.get("tier") == "personal":
                continue
            std, _ = lib.resolve_standard(c["standard_code"])
            if not std or std.get("来源") == "个人" or std["状态"] == "已废止":
                continue
            cid = norm_clause(c["clause_id"])
            if not cid:
                continue
            cur_num = code_key(std["规范编号"])[0]
            for old in lib.reverse_replacements(std, cid):
                old_key = (code_key(old["standard_code"])[0], norm_clause(old["clause_id"]))
                if (*old_key, cur_num, cid) in forward_pairs or old_key in seen_reverse_old:
                    continue
                seen_reverse_old.add(old_key)
                out.append(reverse_notice_item(old, std["规范编号"], std["规范名称"], cid))
    return out


ITEM_LINE_RE = re.compile(r"^\s*(?:[0-9]+[.、．)]|[-•·*])\s*\S")
CITE_TAG_RE = re.compile(r"\[(c[1-9][0-9]*)\]")


def audit_citations(answer_text, citation_ids=None):
    """输出前统一关口：回答文本中每个结论性要点（编号或项目符号开头的行）都必须带引用编号 [cN]，
    且编号须在本次引用列表中（citation_ids 为 None 时不检查列表）。没有有效引用的要点删除，其余编号顺延。
    【尚无法确认】【校对说明】【废止提示】【规范依据】等非结论段落不检查。返回 {"answer", "removed", "checked"}。"""
    out, removed, checked, section, n = [], [], 0, "", 0
    valid = set(citation_ids) if citation_ids is not None else None
    for line in (answer_text or "").splitlines():
        m = re.match(r"^\s*【([^】]+)】", line)
        if m:
            section = m.group(1)
        conclusion = section in ("", "回答", "简要回答") and ITEM_LINE_RE.match(line)
        if conclusion:
            checked += 1
            tags = CITE_TAG_RE.findall(line)
            if not tags or (valid is not None and not any(t in valid for t in tags)):
                removed.append(line.strip())
                continue
            n += 1
            line = re.sub(r"^(\s*)[0-9]+([.、．)])", lambda mm: f"{mm.group(1)}{n}{mm.group(2)}", line, count=1)
        out.append(line)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return {"answer": text, "removed": removed, "checked": checked}
