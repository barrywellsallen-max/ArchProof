# -*- coding: utf-8 -*-
"""子块检索 → qwen3-rerank 取 Top 6 子块 → 按父块归组返回。三种模式（config.RETRIEVAL_MODE，默认 vector）：

- vector：子块向量 Top N → rerank（N 默认 18；显式 6 可复现百炼对照）。
  兼容旧实验：keyword_k > 0 时再并入 jieba BM25 候选（第 1 步对照组 A）。
- hybrid：向量 Top N + 字级 BM25 Top N（retrieval/bm25.py），RRF（k=60）融合去重，默认取前 6 条送 rerank。
- hybrid_rewrite：同 hybrid，但 BM25 的检索词 = 原问题 + 大模型改写出的规范用语（retrieval/qa/rewrite.py）；
  向量路仍只用原问题；改写与向量检索并行；改写失败时退回 hybrid，结果中 rewrite.fallback = True。
纯向量候选数可配，混合模式参数保持原样；rerank 之后仍为 Top 6、按父块归组、不设阈值。
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import jieba
import numpy as np
from rank_bm25 import BM25Okapi

from . import clients, config, kb
from .bm25 import CharNgramBM25, ngrams

jieba.setLogLevel(60)
_PUNCT = re.compile(r"^[\s\W_]+$")


def tokenize(text):
    return [t for t in jieba.lcut_for_search(text) if not _PUNCT.match(t)]


class Retriever:
    def __init__(self):
        data = kb.load_chunks()
        self.parents = data["parents"]
        self.children = data["children"]
        self.vectors = self._load_vectors()
        self._jieba_bm25 = None   # 旧实验用，用到时才建
        self._char_bm25 = None    # 混合模式用，用到时才建

    @property
    def jieba_bm25(self):
        if self._jieba_bm25 is None:
            self._jieba_bm25 = BM25Okapi([tokenize(c["content"]) for c in self.children])
        return self._jieba_bm25

    @property
    def char_bm25(self):
        if self._char_bm25 is None:
            self._char_bm25 = CharNgramBM25([c["content"] for c in self.children], k1=config.BM25_K1, b=config.BM25_B)
        return self._char_bm25

    def _load_vectors(self):
        if not config.VECTORS_NPY.exists() or not config.VECTORS_META.exists():
            raise FileNotFoundError(f"找不到嵌入模型 {config.EMBED_MODEL} 的子块索引：{config.VECTORS_NPY}；"
                                    "请运行 python -m retrieval.build_kb（会调用嵌入接口；自定义目录使用 --out <目录>）")
        meta = json.loads(config.VECTORS_META.read_text(encoding="utf-8"))
        if meta.get("model") != config.EMBED_MODEL:   # 嵌入配置与索引不一致：用别家的问题向量去查，结果全错却不报错，所以直接报错
            raise RuntimeError(f"子块向量索引由嵌入模型 {meta.get('model')!r} 生成，当前嵌入配置（RETRIEVAL_EMBED）是 {config.EMBED_MODEL!r}；"
                               "请改回一致的配置，或用 RETRIEVAL_BUILD_DIR 指向对应模型生成的索引")
        if meta.get("count") != len(self.children):
            raise RuntimeError("子块向量缓存与当前知识库不一致，请重新运行 build_index")
        v = np.load(config.VECTORS_NPY)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    # —— 两路召回 ——
    def vector_search(self, query, k, deadline=None):
        q = np.asarray(clients.embed([query], deadline=deadline)[0], dtype=np.float32)
        sims = self.vectors @ (q / np.linalg.norm(q))
        idx = np.argsort(-sims)[:k]
        return [(int(i), float(sims[i])) for i in idx]

    def keyword_search(self, query, k):
        if k <= 0:
            return []
        scores = self.jieba_bm25.get_scores(tokenize(query))
        idx = np.argsort(-scores)[:k]
        return [(int(i), float(scores[i])) for i in idx if scores[i] > 0] if k > 0 else []

    @staticmethod
    def rrf(*ranked_lists, k=config.RRF_K):
        """RRF 融合：score = Σ 1 / (k + 名次)，名次从 1 开始；同分时按各路中的最好名次、再按路的先后排序。"""
        score, best = {}, {}
        for li, lst in enumerate(ranked_lists):
            for rank, (i, _) in enumerate(lst, 1):
                score[i] = score.get(i, 0.0) + 1.0 / (k + rank)
                best[i] = min(best.get(i, (rank, li)), (rank, li))
        return sorted(score, key=lambda i: (-score[i], best[i]))

    # —— 主入口 ——
    def search(self, query, top_k=config.TOP_K, vector_k=None, keyword_k=config.KEYWORD_CANDIDATES,
               deadline=None, mode=None, pool_k=None):
        """vector_k：vector 模式下向量路条数（即送 rerank 的条数）；混合模式下向量路、BM25 路各取的条数 N。
        pool_k：混合模式下 RRF 融合后送入 rerank 的候选数，默认 6（不随纯向量候选数变化）。"""
        mode = mode or config.RETRIEVAL_MODE
        info = {"mode": mode, "rewrite": None}
        if mode == "vector":
            vec = self.vector_search(query, vector_k or config.VECTOR_CANDIDATES, deadline)
            kw = self.keyword_search(query, keyword_k)
            cand = list(dict.fromkeys([i for i, _ in vec] + [i for i, _ in kw]))  # 合并去重，保持顺序
        elif mode in ("hybrid", "hybrid_rewrite"):
            n = vector_k or config.HYBRID_N
            terms = ngrams(query)
            if mode == "hybrid_rewrite":
                from .qa.rewrite import rewrite  # 延迟导入，避免与 retrieval.qa 循环引用
                with ThreadPoolExecutor(max_workers=1) as ex:  # 改写与向量检索并行
                    fut = ex.submit(rewrite, query, deadline)
                    vec = self.vector_search(query, n, deadline)
                    rw = fut.result()
                rw["fallback"] = not rw["ok"]
                info["rewrite"] = rw
                for kword in rw["keywords"]:
                    terms += ngrams(kword)
            else:
                vec = self.vector_search(query, n, deadline)
            kw = self.char_bm25.top(terms, n)
            cand = self.rrf(vec, kw)[:pool_k or config.HYBRID_RERANK_CANDIDATES]
        else:
            raise ValueError(f"未知检索模式：{mode}")
        ranked = clients.rerank(query, [self.children[i]["content"] for i in cand], top_k, deadline=deadline)
        hits = [(cand[j], score) for j, score in ranked][:top_k]
        return {
            "query": query, **info,
            "children": [self._child_view(i, s) for i, s in hits],
            "parents": self._group(hits),
            "candidates": {"vector": [i for i, _ in vec], "keyword": [i for i, _ in kw], "reranked": cand},
        }

    def _child_view(self, cid, score):
        c = self.children[cid]
        return {"child_id": cid, "parent_id": c["parent_id"], "score": score,
                "standard_name": c["standard_name"], "standard_code": c["standard_code"],
                "clause_id": c["clause_id"], "status": c["status"], "mandatory": c["mandatory"],
                "text": c["body"]}

    def _group(self, hits):
        groups = {}
        for cid, score in hits:
            pid = self.children[cid]["parent_id"]
            g = groups.setdefault(pid, {"parent_id": pid, "score": score, "matched_child_ids": []})
            g["score"] = max(g["score"], score)
            g["matched_child_ids"].append(cid)
        out = sorted(groups.values(), key=lambda g: -g["score"])
        for rank, g in enumerate(out, 1):
            p = self.parents[g["parent_id"]]
            g["rank"] = rank
            g["content"] = p["content"]
            g["clauses"] = [(self.children[i]["standard_code"], self.children[i]["clause_id"])
                            for i in p["child_ids"]]
        return out
