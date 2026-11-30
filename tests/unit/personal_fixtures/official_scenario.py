# -*- coding: utf-8 -*-
"""官方库回归场景（个人规范库，10/28）：固定替身（路由、证据判定、嵌入、重排序）下跑 regulation_qa，输出可比较的结果。

只用个人库上线前（main 分支）就存在的接口，因此同一份场景可以在 main 上运行生成基准
（tests/unit/personal_fixtures/official_golden.json），再在本分支上对照：检索范围为"仅官方"或用户没有可用文件时，
回答、引用与废止提示应与基准完全相同（本分支新增的 tier、doc_id、tier_labels 字段除外）。
生成基准：在 main 的工作区里运行  python official_scenario.py <输出 json>。
"""
import hashlib
import json
import re
import sys
from unittest import mock

import numpy as np

QUESTIONS = ["住宅公共楼梯梯段净宽最小是多少", "汽车库防火间距有什么要求", "无障碍坡道的坡度要求"]
NEW_KEYS = {"tier", "doc_id", "tier_labels"}          # 个人库新增的引用字段，比较时去掉


def fake_embed(texts, deadline=None):
    out = []
    for t in texts:
        seed = int(hashlib.sha256(t.encode("utf-8")).hexdigest()[:8], 16)
        v = np.random.default_rng(seed).standard_normal(1024).astype(np.float32)
        out.append((v / np.linalg.norm(v)).tolist())
    return out


def fake_rerank(query, documents, top_n, deadline=None):
    """按与问题共有的汉字数打分（固定、可复现）。"""
    q = set(query)
    scored = [(i, len(q & set(d.split("【正文】")[-1])) / (1 + len(d) / 500)) for i, d in enumerate(documents)]
    scored.sort(key=lambda x: (-x[1], x[0]))
    return [(i, round(s, 6)) for i, s in scored[:min(top_n, len(documents))]]


def fake_route(question, deadline=None, project_context=None):
    qu = {"route": "DIRECT_RETRIEVAL", "normalized_query": question, "missing_information": [], "clarification_message": "",
          "sub_queries": [], "routing_reason": "替身"}
    return qu, {"ms": 1, "tokens": 0, "errors": [], "llm_calls": [], "prompt_version": "替身"}


def fake_judge_chat(system, user, schema, name, **kw):
    """证据判定替身：前两条证据各形成一个要点（要点文字取正文前 20 字，不含数字，避免"数值待验证"随证据变化）。"""
    ev = json.loads(user.split("候选条文（本次唯一Evidence）：", 1)[1].strip())["evidence"]
    items = []
    for k, e in enumerate(ev[:2], 1):
        text = re.sub(r"[0-9０-９.．]", "", e["quote"])[:20] or "相关规定"
        items.append({"item_id": f"a{k}", "text": f"{text}的规定", "evidence_ids": [e["evidence_id"]]})
    out = {"answer_mode": "FULL" if items else "FALLBACK", "coverage_ratio": 1 if items else 0,
           "supported_aspects": ["替身"] if items else [], "missing_aspects": [], "judge_reason": "替身",
           "final_answer": "由下游汇总节点生成。", "answer_items": items}
    return json.dumps(out, ensure_ascii=False), {"total_tokens": 0}


def comparable(res):
    """regulation_qa 结果中与回答内容有关的字段；引用去掉个人库新增字段。"""
    keep = ("status", "route", "answer_mode", "answer", "missing_aspects", "outline", "deprecation_notices",
            "folded_items", "folded_groups", "clarification", "error")
    out = {k: res.get(k) for k in keep}
    out["citations"] = [{k: v for k, v in c.items() if k not in NEW_KEYS} for c in res.get("citations", [])]
    return json.loads(json.dumps(out, ensure_ascii=False))


def run(qa_call):
    """qa_call(question) → regulation_qa 结果。返回 {问题: 可比较结果}。"""
    from retrieval import clients
    from retrieval.qa import llm, pipeline, router
    with mock.patch.object(clients, "embed", fake_embed), mock.patch.object(clients, "rerank", fake_rerank), \
            mock.patch.object(router, "route", fake_route), mock.patch.object(llm, "chat", fake_judge_chat), \
            mock.patch.object(pipeline, "_log"):
        return {q: comparable(qa_call(q)) for q in QUESTIONS}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from retrieval.qa.pipeline import regulation_qa
    res = run(lambda q: regulation_qa(q))
    with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print({q: (r["answer_mode"], len(r["citations"])) for q, r in res.items()})
