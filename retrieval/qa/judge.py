# -*- coding: utf-8 -*-
"""证据判定（Dify：Evidence Judge LLM）+ 输出解析（节点 16，原样复用）。

相对 Dify 的改动（迁移方案第五节）：
- temperature 0.7 → 0；
- Schema 中 answer_items[].evidence_ids 的元素加上 enum = 本次实际存在的证据 ID（动态枚举），
  从根上杜绝 d1、d10 这类错误 ID。提示词与其余 Schema 不变；
- 节点 16 抛异常（JSON 不完整、FALLBACK 却带要点等）时重试 1 次，仍失败则降级为 FALLBACK 并记录原因，
  不再让整题失败（测试 A：Q044）。
- 流式调用 + 整题截止时间（10/16 Q035 排查）：长输出不再被 120 秒超时截断重来；超出整题时间上限时直接降级为 FALLBACK。
"""
import json
import time

from retrieval import config

from . import llm
from .dify_nodes import n16_parse_judge as n16
from .prompts_loader import load

_QUERY_VAR = "{{#1788230615530.Query#}}"
_EVIDENCE_VAR = "{{#1791811856371.evidence_context#}}"
PLACEHOLDER = "由下游汇总节点生成。"


def _schema_with_enum(schema, evidence_ids):
    if evidence_ids:
        item = schema["properties"]["answer_items"]["items"]["properties"]["evidence_ids"]["items"]
        item["enum"] = list(evidence_ids)
    return schema


def fallback_judge(reason):
    """降级用的 FALLBACK 判定，结构满足节点 15 对 FALLBACK 的全部约束。"""
    judge = {"answer_mode": "FALLBACK", "coverage_ratio": 0, "supported_aspects": [], "missing_aspects": [],
             "judge_reason": reason[:50], "final_answer": PLACEHOLDER, "answer_items": [],
             "citations": [], "binding_errors": [], "evidence_id_to_citation_id": {}, "binding_normalizations": []}
    return {"judge": judge, "citations": [], "binding_errors": []}


def judge(question, evidence_context, catalog, deadline=None, version=None):
    """返回 (节点 16 输出 {judge, citations, binding_errors}, trace)。
    version：提示词版本，None 时用 config.PROMPT_VERSIONS（个人规范库条文参与时 pipeline 传 v4）。"""
    p = load("judge", version)
    user = p["user"].replace(_QUERY_VAR, question).replace(_EVIDENCE_VAR, evidence_context)
    schema = _schema_with_enum(p["schema"], list(catalog["entries"]))
    trace = {"attempts": 0, "tokens": 0, "errors": [], "degraded": False, "llm_calls": [], "timed_out": False}
    t0 = time.time()
    for _ in range(2):
        trace["attempts"] += 1
        try:
            text, usage = llm.chat(p["system"], user, schema, "evidence_judge", stream=True, deadline=deadline,
                                   call_log=trace["llm_calls"], chunk_timeout=config.JUDGE_CHUNK_TIMEOUT_S)
            trace["tokens"] += usage.get("total_tokens", 0)
            out = n16.main(text, catalog)
            trace["ms"] = round((time.time() - t0) * 1000)
            trace["prompt_version"] = version or config.PROMPT_VERSIONS.get("judge", "dify")
            return out, trace
        except (llm.LLMError, ValueError) as e:
            trace["errors"].append(f"{type(e).__name__}: {e}"[:300])
            if getattr(e, "deadline_exceeded", False):
                trace["timed_out"] = True
                break
    trace["degraded"] = True
    trace["ms"] = round((time.time() - t0) * 1000)
    reason = "证据判定超出整题时间上限，按依据不足处理。" if trace["timed_out"] else "证据判定输出两次未通过解析，按依据不足处理。"
    return fallback_judge(reason), trace
