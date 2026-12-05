# -*- coding: utf-8 -*-
"""regulation_qa 完整流程（Dify 工作流《建筑规范智能检索助手》的代码版）。

问题理解与路由 →（CLARIFY）生成澄清答复
              →（OUTLINE）从规范清单章节目录中找相关章节，返回目录（第 3 步新增，不检索条文）
              →（DIRECT_RETRIEVAL / DECOMPOSE）检索（子问题并行）→ 整理候选条文分配 ID（节点 18）
                → 已废止强制性条文补入替代条文（第 3 步新增）→ 证据判定 + 解析（节点 16）
                → 引用校对（audit.check_citation）→ 校对汇总与回答组装（summary.summarize，替代节点 15）

输出结构见 docs/检索模块设计.md 2.1；所有字段固定存在、不为 null（error 无错误时为空字符串）。
调试信息放在 trace 中（各阶段耗时、token、normalized_query、sub_queries、retrieved_evidence、citation_audit），
Agent 层只需取 trace 以外的字段。
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from retrieval import config
from retrieval.deadline import Deadline, DeadlineExceeded
from retrieval.retriever import Retriever
from retrieval.library import get_library, verification_fields, sample_fields
from . import audit as audit_mod
from . import outline as outline_mod
from . import project_context as pc
from . import judge as judge_mod
from . import router
from .dify_nodes import n10_evidence_summary as n10
from .dify_nodes import n18_build_evidence as n18
from .dify_nodes import n19_clarify as n19
from .source_store import get_store
from retrieval.personal import search as psearch

LOG_DIR = config.ROOT / "retrieval" / "logs"
PERSONAL_JUDGE_VERSION = "v4"      # 证据中含个人规范库条文时使用的证据判定提示词版本（v3 原样保留）
_lock = threading.Lock()
_retriever = None
_log_lock = threading.Lock()


def get_retriever():
    global _retriever
    with _lock:
        if _retriever is None:
            _retriever = Retriever()
        return _retriever


def _empty_result():
    return {"status": "ok", "route": "", "answer_mode": "", "answer": "",
            "clarification": {"message": "", "missing_information": []},
            "citations": [], "missing_aspects": [], "outline": [], "deprecation_notices": [],
            "folded_items": [], "folded_groups": [], "project_context": {},
            "error": "", "latency_ms": 0, "trace": {}}


def _to_dify_items(search_result):
    """把检索结果转换为 Dify 知识检索节点的输出形状，供节点 10 / 18 原样使用。
    个人规范库参与检索时（search_result 带 view），子块原文取自 view；个人库的父块 dataset_id = "personal"、
    document_id = 文件 id（节点 18 原样记入证据来源，据此区分来源层级）。官方库的字段与原先完全相同。"""
    r = search_result.get("view") or get_retriever()
    score_by_cid = {c["child_id"]: c["score"] for c in search_result["children"]}
    items = []
    for p in search_result["parents"]:
        personal = p.get("tier") == "personal"
        items.append({
            "content": p["content"],
            "metadata": {"position": p["rank"], "score": p["score"], "segment_id": p["parent_id"],
                         "document_name": "个人规范库" if personal else config.KB_MD.name,
                         "dataset_id": "personal" if personal else None, "document_id": p.get("doc_id") if personal else None,
                         "child_chunks": [{"content": r.children[cid]["content"], "score": score_by_cid[cid]}
                                          for cid in p["matched_child_ids"]]},
        })
    return items


def has_enumerated_dimensions(text):
    """判断问题是否已并列列举多个具体维度（路由判 OUTLINE 时的代码守卫）：
    去掉书名号《…》中的规范名后：
    ① '在/关于/对/对于……方面'的限定短语内含顿号'、'，且按顿号及并列连词（和/及/以及/与）拆出 ≥ 2 个具体维度；或
    ② 单个分句内用顿号'、'并列列举 ≥ 3 个具体维度/对象。
    单一宽泛主题（如'旅馆项目必须满足哪些基本要求''汽车库防火方面都要满足哪些规定'）返回 False。"""
    if not isinstance(text, str) or not text.strip():
        return False
    cleaned = re.sub(r"《[^》]*》", "", text)
    for m in re.finditer(r"(?:在|关于|对|对于)?([^，。？！；：,?!;:]{2,40}?)方面", cleaned):
        seg = m.group(1).strip()
        if "、" in seg:
            parts = [p.strip() for p in re.split(r"[、]|(?:以及|及|和|与)", seg) if p.strip()]
            if len(parts) >= 2:
                return True
    for clause in re.split(r"[，。？！；：,?!;:]", cleaned):
        if "、" in clause:
            parts = [p.strip() for p in re.split(r"[、]|(?:以及|及|和|与|还是)", clause) if p.strip()]
            if len(parts) >= 3:
                return True
    return False


def _is_deprecated_clarify(qu):
    if config.LIBRARY_MISSING:
        return False
    text = (qu.get("clarification_message") or "") + (qu.get("routing_reason") or "")
    flat = re.sub(r"\s+", "", text)
    for std in get_store().deprecated():
        if std["name"] and std["name"] in text or re.sub(r"\s+", "", std["code"]) in flat:
            return True
    return False


def _citations_view(citations, checks, used_ids):
    lib = get_library()
    by_id = {c.get("citation_id"): c for c in checks}
    out = []
    for c in citations:
        chk = by_id.get(c["citation_id"], {})
        std, _ = lib.resolve_standard(c["standard_code"])
        rec = lib.clause_record(std, c["clause_id"]) if std else None
        dep = lib.deprecation(std, rec) if rec else {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""}
        out.append({**psearch.tier_fields(std if c.get("tier") == "personal" else None),
                    **verification_fields(std, rec),
                    "citation_id": c["citation_id"], "standard_code": c["standard_code"],
                    "standard_name": c["standard_name"], "clause_id": c["clause_id"],
                    # 含表格/公式条文：引文只展示非表格文字；摘录对不上时展示校对库原文
                    "quote": (chk.get("compared_text") if chk.get("layout") else
                              chk.get("source_text") if chk.get("source_exists") and not chk.get("passed") else c["quote"]) or c["quote"],
                    "status": std["状态"] if std else "",
                    "mandatory": (rec or {}).get("强制性标注", ""),
                    "deprecation": dep,
                    "figures": list(chk.get("figures") or []),
                    "related_appendices": lib.related_appendices(std, rec) if rec else [],
                    "page": lib.page_of(std, rec) if rec else "",
                    "audit": "passed" if chk.get("passed") else "failed",
                    "audit_reason": chk.get("reason_code", ""),
                    "audit_note": "" if chk.get("passed") else
                                  ("以校对库原文为准，请核对" if chk.get("source_exists") else "条文在校对库中不存在，已丢弃"),
                    "used": c["citation_id"] in used_ids})
    return out


def _add_replacements(retrieval_results, catalog):
    """证据中有已废止的强制性条文时，从替代对照表补入替代条文（作为额外检索项）。返回 (补入的检索项, 说明)。"""
    if config.LIBRARY_MISSING:
        return [], []
    lib = get_library()
    retr = get_retriever()
    present = {(re.sub(r"\s+", "", e["standard_code"]), e["clause_id"]) for e in catalog["entries"].values()}
    extra, added = [], []
    for e in list(catalog["entries"].values()):
        if "强制性条文已废止" not in e["attributes"]:
            continue
        std, _ = lib.resolve_standard(e["standard_code"])
        reps, _note = lib.replacements(std, e["clause_id"]) if std else ([], "")
        for rp in reps:
            key = (re.sub(r"\s+", "", rp["standard_code"]), rp["clause_id"])
            if key in present:
                continue
            kids = [c for c in retr.children
                    if re.sub(r"\s+", "", c["standard_code"]) == key[0] and c["clause_id"] == key[1]]
            if not kids:
                continue
            head = kids[0]["content"].split("【正文】", 1)[0]
            content = head + "【正文】" + "".join(k["body"] for k in kids)  # 超长条文的多个子块合并为一条
            extra.append({"content": content, "metadata": {"position": None, "score": None, "segment_id": None,
                                                            "document_name": "替代对照表补入", "dataset_id": None,
                                                            "document_id": None, "child_chunks": []}})
            present.add(key)
            added.append({"for": f"{e['standard_code']} {e['clause_id']}", "added": f"{rp['standard_code']} {rp['clause_id']}"})
    return extra, added


def _log(question, res):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        t = res["trace"]
        line = {"time": datetime.now().isoformat(timespec="seconds"), "question": question[:200],
                "status": res["status"], "route": res["route"], "answer_mode": res["answer_mode"],
                "latency_ms": res["latency_ms"], "stages_ms": t.get("stages_ms", {}),
                "tokens": t.get("tokens", 0), "degraded": t.get("degraded", []), "error": res["error"][:300],
                # 每次大模型请求（含重试）的结果与原因；成功且一次通过的只记次数
                "llm_retries": [c for c in t.get("llm_calls", []) if c.get("outcome") != "ok" or c.get("try", 1) > 1],
                "llm_calls": len(t.get("llm_calls", []))}
        with _log_lock, open(LOG_DIR / f"qa_{datetime.now():%Y%m%d}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 日志失败不影响回答


def _stage(on_stage, key):
    """阶段钩子（第 5 步，界面进度用）：on_stage(key)，key ∈ understand / retrieve / verify / compose。钩子出错不影响回答。"""
    if on_stage:
        try:
            on_stage(key)
        except Exception:
            pass


def regulation_qa(question, time_limit_s=None, project_context=None, allow_outline=True, on_stage=None, personal=None):
    """project_context（第 4 步，可选）：会话中用户明确提供的项目信息 {建筑类型, 建筑高度, 层数, 用地性质, 所在地区, 耐火等级}。
    传入后，路由据此判断信息是否已足够（已有条件不再追问），回答开头用一句话说明按哪些项目条件回答。
    allow_outline=False（第 4 步）：用户刚从目录中选了方向时由 Agent 传入，路由仍判为 OUTLINE 也直接检索，不再重复给目录。
    on_stage（第 5 步）：可选的阶段回调，在各阶段开始时调用，仅用于界面显示真实进度，不影响流程。
    personal（个人规范库，10/28）：服务端按登录身份构造的检索范围（retrieval.personal.search.Scope），不由调度模型填写。
    None、范围为仅官方、或用户没有可用文件时，流程与个人库上线前完全相同。"""
    with psearch.use(personal):
        return _regulation_qa(question, time_limit_s, project_context, allow_outline, on_stage,
                              personal if personal is not None and personal.active else None)


def _regulation_qa(question, time_limit_s, project_context, allow_outline, on_stage, personal):
    t0 = time.time()
    res = _empty_result()
    trace = res["trace"]
    trace.update({"stages_ms": {}, "tokens": 0, "degraded": [], "normalized_query": "", "sub_queries": [],
                  "routing_reason": "", "retrieved_evidence": [], "citation_audit": {}, "evidence_count": 0,
                  "llm_calls": [], "time_limit_s": time_limit_s or config.QA_TIME_LIMIT_S})
    deadline = Deadline(trace["time_limit_s"])
    try:
        _run(question if isinstance(question, str) else str(question), res, trace, deadline, project_context, allow_outline, on_stage,
             **({"personal": personal} if personal is not None else {}))
    except DeadlineExceeded as e:
        res.update(status="error", answer_mode="FALLBACK", citations=[], missing_aspects=[],
                   answer="【回答】\n\n本次规范检索超出时间上限，暂无法给出确定性的规范回答，请稍后重试。",
                   error=f"超时：{e}"[:500])
    except Exception as e:  # 兜底：任何意外都不让工具整体报错，降级为 FALLBACK
        res.update(status="error", answer_mode="FALLBACK", citations=[], missing_aspects=[],
                   answer="【回答】\n\n本次规范检索流程出现内部错误，暂无法给出确定性的规范回答。",
                   error=f"{type(e).__name__}: {e}"[:500])
    ctx = pc.clean(project_context)
    res["project_context"] = ctx
    # 验收整改（10/20）：只有路由的检索查询实际用到了项目条件时才加前缀，FALLBACK 不加
    used = pc.used_fields(ctx, [trace.get("normalized_query", "")] + list(trace.get("sub_queries") or []))
    trace["project_context_used"] = used
    if used and res["answer_mode"] in ("FULL", "LIMITED"):
        res["answer"] = f"结合你的项目条件（{pc.describe_used(ctx, used)}）检索\n\n" + res["answer"]
    res["latency_ms"] = round((time.time() - t0) * 1000)
    if personal is None or personal.scope != "personal":
        notice = sample_fields(get_library())
        if notice:
            res.update(notice)
            res["answer"] += "\n\n" + notice["library_notice"]
    _log(question if isinstance(question, str) else "", res)
    return res


def _run(question, res, trace, deadline, project_context=None, allow_outline=True, on_stage=None, personal=None):
    stages = trace["stages_ms"]
    if personal is not None:
        trace["personal_scope"] = personal.describe()

    # 1. 问题理解与路由
    _stage(on_stage, "understand")
    try:
        qu, rt = router.route(question, deadline=deadline, project_context=pc.clean(project_context))
    except router.RouterFailed as e:
        rt = e.trace
        qu = {"route": "DIRECT_RETRIEVAL", "normalized_query": question, "missing_information": [],
              "clarification_message": "", "sub_queries": [], "routing_reason": "路由两次失败，降级为直接检索原始问题。"}
        trace["degraded"].append("router: " + "；".join(rt["errors"])[:300])
    stages["router"] = rt["ms"]
    trace["llm_calls"] += rt.get("llm_calls", [])
    trace["router_prompt_version"] = rt.get("prompt_version", "")
    trace["tokens"] += rt["tokens"]
    res["route"] = qu["route"]
    trace.update(normalized_query=qu["normalized_query"], sub_queries=qu["sub_queries"],
                 routing_reason=qu["routing_reason"])

    # 2a. CLARIFY：原样复用节点 19 生成答复，输出结构固定（不再为 null）
    if qu["route"] == "CLARIFY":
        res["answer"] = n19.main(qu)["answer"]
        res["answer_mode"] = "DEPRECATED" if _is_deprecated_clarify(qu) else "CLARIFY"
        res["clarification"] = {"message": (qu["clarification_message"] or "").strip() or res["answer"],
                                "missing_information": list(qu["missing_information"])}
        return

    # 2b. OUTLINE：宽泛问题不检索条文，返回相关章节目录
    if qu["route"] == "OUTLINE" and personal is not None and (personal.scope == "personal" or config.LIBRARY_MISSING):
        # 仅检索个人库：章节目录来自官方规范清单，不适用
        qu = {**qu, "route": "DIRECT_RETRIEVAL"}
        res["route"] = "DIRECT_RETRIEVAL"
    if qu["route"] == "OUTLINE" and not allow_outline:
        trace["degraded"].append("outline: 用户已从目录中选择方向，不再给目录，转直接检索")
        qu = {**qu, "route": "DIRECT_RETRIEVAL"}
        res["route"] = "DIRECT_RETRIEVAL"
    if qu["route"] == "OUTLINE" and has_enumerated_dimensions(question):
        trace["degraded"].append("outline: 问题已并列列举多个具体维度，不给目录，转直接检索")
        qu = {**qu, "route": "DIRECT_RETRIEVAL"}
        res["route"] = "DIRECT_RETRIEVAL"
    if qu["route"] == "OUTLINE":
        _stage(on_stage, "retrieve")
        t = time.time()
        groups = outline_mod.outline(qu["normalized_query"] or question, deadline=deadline, guard_query=question)
        stages["outline"] = round((time.time() - t) * 1000)
        if groups:
            res.update(answer=outline_mod.outline_answer(groups), answer_mode="OUTLINE", outline=groups)
            return
        # 章节目录中没有足够相关的章节（范围外的问题）：不给空目录，转为直接检索，由证据判定给出依据不足的回答
        trace["degraded"].append("outline: 章节目录无匹配，转直接检索")
        qu = {**qu, "route": "DIRECT_RETRIEVAL"}
        res["route"] = "DIRECT_RETRIEVAL"

    # 2c. 检索：DECOMPOSE 按子问题并行检索，DIRECT 用 normalized_query
    _stage(on_stage, "retrieve")
    t = time.time()
    queries = [s for s in qu["sub_queries"] if s.strip()] if qu["route"] == "DECOMPOSE" else [qu["normalized_query"]]
    retr = None if config.LIBRARY_MISSING and personal is not None else get_retriever()
    decompose_top_k = config.DECOMPOSE_TOP_K if (qu["route"] == "DECOMPOSE" and config.decompose_top8_enabled()) else None
    if decompose_top_k is not None:
        trace["decompose_top_k"] = decompose_top_k
    if personal is not None:
        # 官方库 + 个人库（或仅个人库）：两个库分别取候选，合并后统一重排序（retrieval/personal/search.py）
        if decompose_top_k is not None:
            search = lambda q: psearch.merged_search(q, personal, top_k=decompose_top_k, deadline=deadline)  # noqa: E731
        else:
            search = lambda q: psearch.merged_search(q, personal, deadline=deadline)   # noqa: E731
    else:
        if decompose_top_k is not None:
            search = lambda q: retr.search(q, top_k=decompose_top_k, deadline=deadline)  # noqa: E731
        else:
            search = lambda q: retr.search(q, deadline=deadline)                       # noqa: E731
    with ThreadPoolExecutor(max_workers=min(4, len(queries))) as ex:
        results = list(ex.map(search, queries))
    items = [_to_dify_items(r) for r in results]
    retrieval_results = items if qu["route"] == "DECOMPOSE" else items[0]
    stages["retrieval"] = round((time.time() - t) * 1000)
    trace["retrieved_evidence"] = n10.main(retrieval_results)["result"]

    # 3. 整理候选条文与分配 ID（节点 18）；证据含已废止强制性条文时补入替代条文后重新整理
    ev = n18.main(retrieval_results)
    extra, added = _add_replacements(retrieval_results, ev["evidence_catalog"])
    if extra:
        retrieval_results = (retrieval_results + [extra]) if qu["route"] == "DECOMPOSE" else (retrieval_results + extra)
        ev = n18.main(retrieval_results)
    trace["replacements_added"] = added
    catalog = ev["evidence_catalog"]
    trace["evidence_count"] = len(catalog["entries"])
    trace["evidence_catalog"] = [{"standard_code": e["standard_code"], "clause_id": e["clause_id"]}
                                 for e in catalog["entries"].values()]

    # 4. 证据判定 + 解析（节点 16），失败重试 1 次后降级
    deadline.check("证据判定前")
    _stage(on_stage, "verify")
    # 候选证据中有个人库条文时用证据判定提示词 v4（官方为主、个人为补充、冲突两条都列；见 docs/提示词改动_个人规范库_*.md），否则用原版本
    personal_eids = {eid for eid, e in catalog["entries"].items()
                     if any(s.get("dataset_id") == "personal" for s in e.get("sources", []))}
    trace["personal_evidence_count"] = len(personal_eids)
    parsed, jt = judge_mod.judge(question, ev["evidence_context"], catalog, deadline=deadline,
                                 version=PERSONAL_JUDGE_VERSION if personal_eids else None)
    if personal_eids:
        e2c = parsed["judge"].get("evidence_id_to_citation_id") or {}
        pcids = {cid for eid, cid in e2c.items() if eid in personal_eids}
        has_shared = bool(personal is not None and personal.shared_uploaders)
        cid_doc = {}
        if has_shared:
            for eid, cid in e2c.items():
                if eid in personal_eids and cid not in cid_doc:
                    entry = catalog["entries"].get(eid) or {}
                    for s in entry.get("sources") or []:
                        if s.get("dataset_id") == "personal" and s.get("document_id"):
                            cid_doc[cid] = s["document_id"]
                            break
        for c in parsed["citations"]:
            c["tier"] = "personal" if c["citation_id"] in pcids else "official"
            if has_shared and c["tier"] == "personal" and c["citation_id"] in cid_doc:
                c["doc_id"] = cid_doc[c["citation_id"]]
    stages["judge"] = jt["ms"]
    trace["llm_calls"] += jt.get("llm_calls", [])
    trace["tokens"] += jt["tokens"]
    trace["judge_attempts"] = jt["attempts"]
    if jt["errors"]:
        trace["judge_errors"] = jt["errors"]
    if jt["degraded"]:
        trace["degraded"].append("judge: " + "；".join(jt["errors"])[:300])
    if jt.get("timed_out"):
        # 超时不能用"依据不足"的 FALLBACK 文案回答，否则会误导用户；按超时错误返回，Agent 可据此重试
        raise DeadlineExceeded(f"证据判定未在整题时间上限 {deadline.seconds} 秒内完成")

    # 5. 引用校对 + 汇总（第 3 步规则：summary.summarize）
    _stage(on_stage, "compose")
    t = time.time()
    hits = [(c["standard_code"], c["clause_id"]) for r in results for c in r["children"]]  # 检索命中（rerank 后）的条文
    checks, summary = audit_mod.audit(parsed["judge"], parsed["citations"], parsed["binding_errors"], hits)
    stages["audit"] = round((time.time() - t) * 1000)
    a = summary["audit"]
    trace["citation_audit"] = a
    res["answer"] = summary["answer"]
    res["answer_mode"] = summary["answer_mode"]
    res["missing_aspects"] = list(parsed["judge"].get("missing_aspects") or [])
    res["citations"] = _citations_view(parsed["citations"], checks, set(a.get("used_citation_ids") or []))
    res["deprecation_notices"] = summary.get("deprecation_notices", [])
    res["folded_items"] = summary.get("folded_items", [])
    res["folded_groups"] = summary.get("folded_groups", [])
