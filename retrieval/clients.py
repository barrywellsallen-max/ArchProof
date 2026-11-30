# -*- coding: utf-8 -*-
"""嵌入与重排序接口。默认智谱（embedding-3、rerank）；RETRIEVAL_EMBED / RETRIEVAL_RERANK 可改回百炼
（text-embedding-v4、qwen3-rerank，docs/模型基座选型方案.md）。失败自动重试；返回格式与提供方无关：
embed → 向量列表；rerank → [(文档下标, 分数)] 按分数降序。显式百炼配置时请求与原百炼基准逐字段相同。"""
import threading
import time
from collections import Counter

import requests

from . import config
from .deadline import NO_DEADLINE, DeadlineExceeded

_session = requests.Session()

# 调用统计（只计数，不影响调用逻辑；检索层评测脚本用）：次数、文本条数、字符数、接口返回的 token 数
_stats = Counter()
_stats_lock = threading.Lock()
VENDOR = {"qwen": "百炼", "glm": "智谱"}


def _count(**kw):
    with _stats_lock:
        _stats.update(kw)


def stats():
    with _stats_lock:
        return dict(_stats)


def reset_stats():
    with _stats_lock:
        _stats.clear()


def _headers(key, key_name="QWEN_API_KEY"):
    if not key:
        raise RuntimeError(f".env 中缺少 {key_name}")
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _post(url, body, retries=3, timeout=60, deadline=None, key=None, vendor="百炼", key_name="QWEN_API_KEY"):
    """deadline：整题截止时间，单次请求超时不超过剩余时间，剩余时间不足时不再重试。"""
    deadline = deadline or NO_DEADLINE
    headers = _headers(config.secret(key_name) if key is None else key, key_name)
    last = None
    for attempt in range(retries):
        try:
            r = _session.post(url, headers=headers, json=body, timeout=deadline.cap(timeout))
            if r.status_code == 200:
                return r.json()
            # 错误信息只截取响应正文，不含请求头，避免泄露 Key
            last = config.safe_error(f"HTTP {r.status_code}: {r.text[:200]}")
            if r.status_code < 500 and r.status_code != 429:
                break
        except requests.RequestException as e:
            last = config.safe_error(f"{type(e).__name__}: {e}")
        if deadline.remaining() <= 1.5 * (attempt + 1) + 2:
            raise DeadlineExceeded(f"{vendor}接口调用失败且剩余时间不足（{url.rsplit('/', 1)[-1]}）：{last}")
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{vendor}接口调用失败（{url.rsplit('/', 1)[-1]}）：{last}")


def _glm_base(credentials):
    return (credentials["GLM_BASE_URL"] or config.GLM_DEFAULT_URL).rstrip("/")


def embed(texts, deadline=None):
    """返回与 texts 等长的向量列表（list[list[float]]），自动分批（百炼每批 10 条，智谱每批 64 条）。"""
    out = []
    provider = config.EMBED_PROVIDER
    model, step = config.EMBED_MODEL, config.EMBED_BATCH
    if provider == "glm":
        credentials = config.credentials("GLM_API_KEY", "GLM_BASE_URL")
        url, key, key_name = _glm_base(credentials) + "/embeddings", credentials["GLM_API_KEY"], "GLM_API_KEY"
    else:
        credentials = config.credentials("QWEN_API_KEY", "QWEN_BASE_URL")
        url, key, key_name = credentials["QWEN_BASE_URL"].rstrip("/") + "/embeddings", credentials["QWEN_API_KEY"], "QWEN_API_KEY"
    for i in range(0, len(texts), step):
        batch = texts[i:i + step]
        if provider == "glm":
            # 智谱 embedding-3：dimensions 可选 256 / 512 / 1024 / 2048，取 1024 与官方索引一致；返回 data[].index + embedding
            body = {"model": model, "input": batch, "dimensions": config.EMBED_DIM}
        else:
            body = {"model": model, "input": batch, "encoding_format": "float"}
        d = _post(url, body, deadline=deadline, key=key, vendor=VENDOR[provider], key_name=key_name)
        vecs = sorted(d["data"], key=lambda x: x["index"])
        _count(embed_calls=1, embed_texts=len(batch), embed_chars=sum(len(t) for t in batch),
               embed_tokens=int((d.get("usage") or {}).get("total_tokens") or (d.get("usage") or {}).get("prompt_tokens") or 0))
        if provider == "glm" and any(len(v["embedding"]) != config.EMBED_DIM for v in vecs):
            raise RuntimeError(f"智谱嵌入返回的向量维度不是 {config.EMBED_DIM}")
        out.extend(v["embedding"] for v in vecs)
    return out


def rerank(query, documents, top_n, deadline=None):
    """返回 [(文档下标, 相关性分数)]，按分数降序。"""
    if not documents:
        return []
    provider = config.RERANK_PROVIDER
    if provider == "glm":
        # 智谱 /rerank：候选最多 128 条，query 与单条最长 4096 字符；返回 results[].index + relevance_score（官方已按分数降序）
        if len(documents) > 128:
            raise RuntimeError("智谱重排序一次最多 128 条候选")
        credentials = config.credentials("GLM_API_KEY", "GLM_BASE_URL")
        d = _post(_glm_base(credentials) + "/rerank",
                  {"model": config.RERANK_MODEL, "query": query, "documents": documents, "top_n": min(top_n, len(documents)),
                   "return_raw_scores": True},   # 默认的 0–1 压缩分会让相关文档全部饱和在 1.0，排序等于随机；原始分才可比
                  deadline=deadline, key=credentials["GLM_API_KEY"], vendor="智谱", key_name="GLM_API_KEY")
    else:
        d = _post(config.RERANK_URL, {"model": config.RERANK_MODEL, "query": query,
                                      "documents": documents, "top_n": min(top_n, len(documents))}, deadline=deadline)
    _count(rerank_calls=1, rerank_docs=len(documents), rerank_chars=len(query) + sum(len(t) for t in documents),
           rerank_tokens=int((d.get("usage") or {}).get("total_tokens") or 0))
    ranked = [(r["index"], r["relevance_score"]) for r in d["results"]]
    return sorted(ranked, key=lambda x: -x[1]) if provider == "glm" else ranked
