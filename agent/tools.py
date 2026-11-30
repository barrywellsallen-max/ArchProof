# -*- coding: utf-8 -*-
"""Agent 可调用的三个工具：定义（给 GLM 的 function schema）、参数校验、执行。

分工（写进工具说明）：要得到答案的问题 → regulation_qa；明确给出条文号 → get_clause；只要条文列表、不要结论 → search_clauses。
每个工具都有可选参数 lead：Agent 想加的一句简短引导语（如"根据你的项目条件……"）。规范结论一律由代码从工具结果渲染，
Agent 不重写；lead 中出现数字或规范性用语时由渲染层丢弃（见 render.py）。
"""
import re
from retrieval import config

from retrieval.clause_tools import get_clause, search_clauses
from retrieval.deadline import Deadline
from retrieval.qa.pipeline import regulation_qa

LEAD = {"type": "string", "description": "可选。一句不超过 40 字的引导语（如“根据你提供的项目条件：”）。不得包含任何规范结论、数值或条文号；没有必要时留空。"}

TOOLS = [
    {"type": "function", "function": {
        "name": "regulation_qa",
        "description": "规范问答：用户想得到一个有规范依据的答案时调用（如“住宅楼梯梯段净宽最小是多少”“汽车库防火间距有什么要求”）。"
                       "工具内部完成检索、证据判定与引用校对，可能返回追问（CLARIFY）或章节目录（OUTLINE）。",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "独立、完整的问题：把追问、指代（如“那高层呢”）、补充条件、对上一轮追问的回答或对目录方向的选择与上文合并，使其不看上下文也能理解。不要编造用户没说过的条件。"},
            "lead": LEAD}, "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "get_clause",
        "description": "按规范编号（或名称）和条文号取条文原文、强制性、废止状态与替代条文。只在用户明确给出条文号时调用（如“查一下 GB 50096 第6.3.2条”“GB50067第6.0.3条还有效吗”）。",
        "parameters": {"type": "object", "properties": {
            "standard": {"type": "string", "description": "规范编号或名称，按用户原话，如“GB 50096-2011”“GB50067”“住宅设计规范”。"},
            "clause_id": {"type": "string", "description": "条文号，如“6.3.2”“A.0.1”。"},
            "lead": LEAD}, "required": ["standard", "clause_id"]}}},
    {"type": "function", "function": {
        "name": "search_clauses",
        "description": "只检索相关条文、不生成结论：用户明确只要条文列表或原文（如“列出关于消防电梯前室的条文”“有哪些条文涉及无障碍坡道”）时调用。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "独立、完整的检索主题，规则同 regulation_qa 的 question。"},
            "top_k": {"type": "integer", "description": "返回条数，1–10，默认 6。"},
            "current_only": {"type": "boolean", "description": "是否只看现行条文，默认 true；用户要看已废止条文时为 false。"},
            "lead": LEAD}, "required": ["query"]}}},
]
NAMES = {t["function"]["name"] for t in TOOLS}


def validate(name, args):
    """返回错误信息列表（空表示通过）。校验失败时由调度层把错误回传模型重试 1 次。"""
    if name not in NAMES:
        return [f"未知工具：{name}"]
    if not isinstance(args, dict):
        return ["参数必须是 JSON 对象"]
    errs = []
    allowed = set(next(t for t in TOOLS if t["function"]["name"] == name)["function"]["parameters"]["properties"])
    extra = set(args) - allowed
    if extra:
        errs.append(f"多余的参数：{'、'.join(sorted(extra))}")

    def text(k, lo=2, hi=300):
        v = args.get(k)
        if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
            errs.append(f"参数 {k} 必须是 {lo}–{hi} 字的字符串")
    if name == "regulation_qa":
        text("question")
    elif name == "get_clause":
        text("standard", 2, 60)
        cid = args.get("clause_id")
        if not isinstance(cid, str) or not re.search(r"[0-9A-Za-z]+(?:[.．][0-9]+){1,}", cid):
            errs.append("参数 clause_id 必须是条文号，如“6.3.2”“A.0.1”")
    elif name == "search_clauses":
        text("query")
        k = args.get("top_k", 6)
        if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= 10:
            errs.append("参数 top_k 必须是 1–10 的整数")
        if "current_only" in args and not isinstance(args["current_only"], bool):
            errs.append("参数 current_only 必须是 true 或 false")
    if "lead" in args and not isinstance(args["lead"], str):
        errs.append("参数 lead 必须是字符串")
    return errs


def execute(name, args, project_context=None, allow_outline=True, time_limit_s=None, on_stage=None, personal=None):
    """personal：个人规范库检索范围（retrieval.personal.search.Scope），由服务端按登录身份构造后注入；
    不在工具 Schema 中，调度模型无法填写或指定其他用户（个人规范库，10/28）。"""
    if config.LIBRARY_MISSING and not (personal is not None and personal.active):
        return {"library_missing": True, "message": "规范库未生成。" + config.LIBRARY_MISSING_MESSAGE}
    if name == "regulation_qa":
        return regulation_qa(args["question"].strip(), time_limit_s=time_limit_s, project_context=project_context,
                             allow_outline=allow_outline, on_stage=on_stage, personal=personal)
    if name == "get_clause":
        return get_clause(args["standard"], args["clause_id"], personal=personal)
    if name == "search_clauses":
        return search_clauses(args["query"].strip(), top_k=args.get("top_k", 6), current_only=args.get("current_only", True),
                              deadline=Deadline(time_limit_s) if time_limit_s else None, personal=personal)
    raise ValueError(name)


def is_terminal(name, result):
    """工具结果是否可直接渲染作答（不必再让模型决定下一步）。"""
    if result.get("library_missing"):
        return True
    if name == "regulation_qa":
        return result.get("status") == "ok"
    if name == "get_clause":
        return result.get("status") in ("找到", "整本规范已废止", "本地规范缺失")
    if name == "search_clauses":
        return bool(result.get("results"))
    return False


def brief(name, result):
    """回传给模型的简短结果（只在非终结结果时回传，让模型决定换工具、追问或说明）。"""
    if name == "regulation_qa":
        return {"status": result.get("status"), "answer_mode": result.get("answer_mode"), "error": result.get("error", "")[:200]}
    if name == "get_clause":
        return {"status": result.get("status"), "message": result.get("message", "")}
    if name == "search_clauses":
        return {"results": len(result.get("results", [])), "filtered": len(result.get("filtered", []))}
    return {}
