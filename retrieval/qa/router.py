# -*- coding: utf-8 -*-
"""问题理解与路由（Dify：Query Understanding LLM）。temperature 0；Schema 与 user 模板逐字照搬。
系统提示词默认 v2（Dify 原版 + 规则 B 补充，见 config.PROMPT_VERSIONS），可用 prompt_version="dify" 切回原版。"""
import json
import time

from retrieval import config

from . import llm
from .project_context import router_suffix
from .prompts_loader import load

ROUTES = ("CLARIFY", "DIRECT_RETRIEVAL", "DECOMPOSE", "OUTLINE")  # OUTLINE：第 3 步新增，宽泛问题先给目录（router v3）
_FIELDS = {"route", "normalized_query", "missing_information", "clarification_message", "sub_queries", "routing_reason"}
_QUERY_VAR = "{{#1788230615530.Query#}}"


def _validate(qu):
    if not isinstance(qu, dict) or set(qu) != _FIELDS:
        raise ValueError("路由输出字段不符合 Schema")
    if qu["route"] not in ROUTES:
        raise ValueError(f"route 取值无效：{qu['route']}")
    for k in ("missing_information", "sub_queries"):
        if not isinstance(qu[k], list) or any(not isinstance(x, str) for x in qu[k]):
            raise ValueError(f"{k} 必须是字符串数组")
    if qu["route"] != "CLARIFY" and not str(qu["normalized_query"]).strip():
        raise ValueError("非 CLARIFY 路由的 normalized_query 为空")
    if qu["route"] == "DECOMPOSE" and len([s for s in qu["sub_queries"] if s.strip()]) < 2:
        raise ValueError("DECOMPOSE 路由的 sub_queries 少于 2 条")
    return qu


def route(question, prompt_version=None, deadline=None, project_context=None):
    """返回 (query_understanding, trace)。失败重试 1 次；仍失败则抛出，由流程层降级。
    prompt_version 为空时用 config.PROMPT_VERSIONS 中的默认版本。"""
    p = load("router", prompt_version)
    user = p["user"].replace(_QUERY_VAR, question) + router_suffix(project_context)  # 第 4 步：已知项目信息（v4 规则 F）
    trace = {"attempts": 0, "tokens": 0, "errors": [], "llm_calls": [],
             "prompt_version": prompt_version or config.PROMPT_VERSIONS["router"]}
    t0 = time.time()
    for _ in range(2):
        trace["attempts"] += 1
        try:
            text, usage = llm.chat(p["system"], user, p["schema"], "query_understanding",
                                   deadline=deadline, call_log=trace["llm_calls"])
            trace["tokens"] += usage.get("total_tokens", 0)
            qu = _validate(json.loads(text))
            trace["ms"] = round((time.time() - t0) * 1000)
            return qu, trace
        except (llm.LLMError, ValueError) as e:  # json.JSONDecodeError 是 ValueError 子类
            trace["errors"].append(f"{type(e).__name__}: {e}"[:300])
            if getattr(e, "deadline_exceeded", False):
                break
    trace["ms"] = round((time.time() - t0) * 1000)
    raise RouterFailed(trace)


class RouterFailed(Exception):
    def __init__(self, trace):
        super().__init__("；".join(trace["errors"]))
        self.trace = trace
