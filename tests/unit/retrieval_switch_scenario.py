# -*- coding: utf-8 -*-
"""默认配置（三个 RETRIEVAL_* 都不设置）下，嵌入、重排序、两个对话节点的请求采集。

只用假 Key 与替身会话，不发网络请求。基线 retrieval_switch_golden.json 由改动前（origin/main）的代码生成：
    .venv/Scripts/python -m tests.unit.retrieval_switch_scenario tests/unit/retrieval_switch_golden.json
test_retrieval_model_switch.py 在改动后的代码上重新采集并逐字段比对。
"""
import json
import sys
from unittest import mock

FAKE_QWEN = "sk-test-0000"
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}


class FakeResponse:
    def __init__(self, payload, lines=None):
        self.status_code, self._payload, self._lines = 200, payload, lines
        self.text, self.encoding = "", None

    def json(self):
        return self._payload

    def iter_lines(self, decode_unicode=True):
        return iter(self._lines or [])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def stream_lines(content='{"a": "x"}'):
    return ["data: " + json.dumps({"choices": [{"delta": {"content": content}}]}),
            "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"completion_tokens": 3}}),
            "data: [DONE]"]


def recorder(log, chat_content='{"a": "x"}'):
    """返回替身 post：记录每次请求，并按地址给出合乎接口格式的响应。chat_content 为列表时按次序逐次返回（最后一项重复）。"""
    contents = list(chat_content) if isinstance(chat_content, (list, tuple)) else [chat_content]

    def post(url, **kw):
        body = kw.get("json") or {}
        log.append({"url": url, "headers": dict(kw.get("headers") or {}), "json": body,
                    "timeout": kw.get("timeout"), "stream": bool(kw.get("stream"))})
        if url.endswith("/embeddings"):
            n = len(body["input"]) if isinstance(body["input"], list) else 1
            return FakeResponse({"data": [{"index": i, "embedding": [0.1] * (body.get("dimensions") or 4)} for i in reversed(range(n))],
                                 "usage": {"total_tokens": 7}})
        if url.endswith("/rerank") or url.endswith("/reranks"):
            return FakeResponse({"results": [{"index": 0, "relevance_score": 0.9}], "usage": {"total_tokens": 5}})
        content = contents.pop(0) if len(contents) > 1 else contents[0]
        if kw.get("stream"):
            return FakeResponse(None, stream_lines(content))
        return FakeResponse({"choices": [{"message": {"content": content}}], "usage": {"completion_tokens": 3}})
    return post


def collect(env=None):
    """env：配置值（字典，作为 .env 内容）。返回请求记录列表。"""
    from retrieval import clients, config
    from retrieval.qa import llm
    base = {"QWEN_API_KEY": FAKE_QWEN, "QWEN_BASE_URL": "https://qwen.example/v1/"}
    base.update(env or {})
    log = []
    with mock.patch.object(config, "load_env", return_value=base):
        config.reload_env()
        try:
            with mock.patch.object(clients._session, "post", recorder(log)), \
                    mock.patch.object(llm._session, "post", recorder(log)), \
                    mock.patch.object(llm, "MODEL", "qwen3.8-flash"):
                clients.embed([f"文本{i}" for i in range(25)])
                clients.rerank("问题", ["甲", "乙", "丙"], 6)
                llm.chat("系统提示", "用户输入", SCHEMA, "query_understanding")
                llm.chat("系统提示", "用户输入", SCHEMA, "evidence_judge", stream=True, chunk_timeout=33)
        finally:
            config.reload_env()
    return log


if __name__ == "__main__":
    out = collect()
    with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(len(out), "条请求")
