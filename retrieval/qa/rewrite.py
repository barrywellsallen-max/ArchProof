# -*- coding: utf-8 -*-
"""关键词改写（混合检索实验 B 组，10/18）：把用户问题转换为 3～8 个建筑规范常用表述，只供关键词路检索。

- 独立的一次调用：qwen3.8-flash，temperature 0，结构化输出 {"keywords": [...]}；不改动路由提示词。
- 提示词：retrieval/qa/prompts/rewrite_system_v1.txt（本项目新写，不是 Dify 原版）。
- 输出清洗：去空白、去重；含数字或规范编号写法的词丢弃（提示词要求不输出条文号、编号和数值），丢弃的词记入结果。
- 失败（调用异常、JSON 不合法、清洗后少于 1 个词）时返回 ok=False，由检索层退回 A 组逻辑并标记。
"""
import json
import re
import time

from retrieval import config

from . import llm
from .prompts_loader import load

_QUESTION_VAR = "{{question}}"
_BAD = re.compile(r"[0-9０-９]|GB|JGJ|CJJ|《|》", re.I)


def rewrite(question, deadline=None):
    """返回 {"ok", "keywords", "dropped", "ms", "error", "network_error", "llm_calls"}。"""
    p = load("rewrite")
    user = p["user"].replace(_QUESTION_VAR, question)
    calls = []
    t0 = time.time()
    res = {"ok": False, "keywords": [], "dropped": [], "error": "", "network_error": False, "llm_calls": calls}
    try:
        text, _ = llm.chat(p["system"], user, p["schema"], "keyword_rewrite", deadline=deadline,
                           call_log=calls, timeout=config.REWRITE_TIMEOUT_S, retries=1)
        raw = json.loads(text).get("keywords")
        if not isinstance(raw, list):
            raise ValueError("keywords 不是数组")
        seen = []
        for k in raw:
            k = re.sub(r"\s+", "", str(k))
            if not k or k in seen:
                continue
            (res["dropped"] if _BAD.search(k) else seen).append(k)
        if not seen:
            raise ValueError("清洗后没有可用关键词")
        res.update(ok=True, keywords=seen)
    except llm.LLMError as e:
        net = any(c["outcome"] in ("timeout", "conn_error", "http_429") or c["outcome"].startswith("http_5")
                  for c in calls)
        res.update(error=f"LLMError: {e}"[:300], network_error=net)
    except (ValueError, json.JSONDecodeError) as e:
        res["error"] = f"{type(e).__name__}: {e}"[:300]
    res["ms"] = round((time.time() - t0) * 1000)
    return res
