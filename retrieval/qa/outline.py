# -*- coding: utf-8 -*-
"""宽泛问题先给目录（路由 OUTLINE）：不检索条文、不生成长回答，从规范清单的章节目录中找出相关的章、节。

做法：把参与问答检索的规范的章、节标题展开成条目（"规范名称 章 节"），用与条文检索相同的嵌入模型做向量召回，
再用当前配置的重排序模型重排；以命中条目的最高分给规范打分，按相关度列出规范，每本规范完整列章。
目录向量缓存在 v2/build/toc_vectors.*（RETRIEVAL_BUILD_DIR 设置时在该目录），目录不变时不重算；
缓存按嵌入模型区分：百炼 text-embedding-v4 仍用 toc_vectors.*，其他模型用 toc_vectors.<模型名>.*，meta 同时核对 sha256 与 model。
"""
import hashlib
import json

import numpy as np

from retrieval import clients, config
from retrieval.library import get_library

VEC_TOP = 30       # 向量召回的目录条目数
RERANK_TOP = 10    # 重排后保留的目录条目数（用于给规范打分）
MAX_STANDARDS = 3  # 最多列出的规范本数
STD_RELATIVE = 0.6 # 规范得分不低于最高分的该比例才列出
SKIP_CHAPTERS = {"总则", "术语", "术语和符号", "符号"}
MIN_SCORE = 0.55   # 目录最佳匹配分低于此值时不给目录（开发集：真正的宽泛题 ≥0.68，范围外题 ≤0.50）
GUIDE = "请选择要了解的方向"


def _docs(lib=None):
    lib = lib or get_library()
    out = []
    for std, ch, sec in lib.toc_entries:
        text = f"{std['规范名称']} {ch['编号']} {ch['标题']}" + (f" {sec['编号']} {sec['标题']}" if sec else "")
        out.append((std, ch, sec, text))
    return out


_cache = {}


def _vectors(texts, cache_dir=None):
    key = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
    cache_dir = cache_dir or config.TOC_CACHE_DIR
    model = config.EMBED_MODEL
    cache_key = (key, model, str(cache_dir.resolve()))
    if cache_key in _cache:
        return _cache[cache_key]
    cache_dir.mkdir(parents=True, exist_ok=True)
    stem = "toc_vectors" if model == config.EMBED_SPECS["qwen"]["model"] else f"toc_vectors.{model}"
    npy, meta = cache_dir / (stem + ".npy"), cache_dir / (stem + ".meta.json")
    cached = json.loads(meta.read_text(encoding="utf-8")) if npy.exists() and meta.exists() else {}
    if cached.get("sha256") == key and cached.get("model") == model:   # 内容与嵌入模型都一致才复用，不同模型的向量不混用
        v = np.load(npy)
    else:
        v = np.asarray(clients.embed(texts), dtype=np.float32)
        np.save(npy, v)
        meta.write_text(json.dumps({"sha256": key, "count": len(texts), "model": model}), encoding="utf-8")
    v = v / np.linalg.norm(v, axis=1, keepdims=True)
    _cache[cache_key] = v
    return v


def _standard_scores(query, docs, texts, v, deadline):
    """目录生成与标定共用同一召回、重排序及规范聚合过程。"""
    q = np.asarray(clients.embed([query], deadline=deadline)[0], dtype=np.float32)
    q /= np.linalg.norm(q)
    top = list(np.argsort(-(v @ q))[:VEC_TOP])
    ranked = clients.rerank(query, [texts[i] for i in top], RERANK_TOP, deadline=deadline)
    std_score = {}
    for j, score in ranked:
        std = docs[top[j]][0]
        key = std["规范编号"]
        std_score[key] = max(std_score.get(key, 0.0), float(score))
    return std_score


def _maximum_score(std_score):
    """保留原有按规范聚合后的最佳分（包括原有的零分下界）。"""
    return max(std_score.values(), default=0.0)


def best_match_score(query, deadline=None, guard_query=None):
    """不应用门槛，供离线标定；原问题保护启用时取两次比较值的较小者。"""
    docs = _docs()
    texts = [d[3] for d in docs]
    v = _vectors(texts)
    scores = _standard_scores(query, docs, texts, v, deadline)
    best = _maximum_score(scores)
    if scores and guard_query and guard_query != query:
        best = min(best, _best_score(guard_query, docs, texts, v, deadline))
    return best


def min_score():
    """百炼沿用 0.55，智谱只使用已显式标定的配置。"""
    return MIN_SCORE if config.RERANK_PROVIDER == "qwen" else config.outline_min_score_glm()


def outline(query, deadline=None, guard_query=None):
    """按相关度选规范，再完整列章（总则、术语除外），保留目录原顺序。"""
    docs = _docs()
    texts = [d[3] for d in docs]
    v = _vectors(texts)
    std_score = _standard_scores(query, docs, texts, v, deadline)
    if not std_score:
        return []
    threshold = min_score()
    best = _maximum_score(std_score)
    if best < threshold:   # 与已收录规范的章节都对不上（范围外的宽泛问题）：不给目录，由流程转为直接检索
        return []
    if guard_query and guard_query != query and _best_score(guard_query, docs, texts, v, deadline) < threshold:
        return []          # 用户原问题同样要与目录对得上（路由改写后的查询可能更"像"目录标题）
    chosen = [k for k, sc in sorted(std_score.items(), key=lambda kv: -kv[1]) if sc >= best * STD_RELATIVE][:MAX_STANDARDS]
    lib = get_library()
    out = []
    for code in chosen:
        std = next(c for c in lib.catalog if c["规范编号"] == code)
        for ch in std["章节目录"]:
            if ch["标题"].replace(" ", "") in SKIP_CHAPTERS:
                continue
            out.append({"standard_name": std["规范名称"], "standard_code": code,
                        "chapter": f"{ch['编号']} {ch['标题']}".strip(),
                        "sections": [f"{sec['编号']} {sec['标题']}" for sec in ch["节"]],
                        "score": round(std_score[code], 4)})
    return out


def _best_score(query, docs, texts, v, deadline):
    q = np.asarray(clients.embed([query], deadline=deadline)[0], dtype=np.float32)
    q /= np.linalg.norm(q)
    top = list(np.argsort(-(v @ q))[:VEC_TOP])
    ranked = clients.rerank(query, [texts[i] for i in top], 1, deadline=deadline)
    return float(ranked[0][1]) if ranked else 0.0


def outline_answer(groups):
    if not groups:
        return "【目录】\n\n没有在已收录规范的章节目录中找到与该问题相关的章节。请换一种说法，或直接询问具体对象和要求。"
    lines = ["【目录】", "", "这个问题涉及面较广，以下是已收录规范中相关的章节："]
    by_std = {}
    for g in groups:
        by_std.setdefault((g["standard_name"], g["standard_code"]), []).append(g)
    def chapter_key(g):  # 同一规范内按章号排列，附录排在最后
        num = g["chapter"].split(" ", 1)[0]
        return (1, num) if num.startswith("附录") else (0, int(num) if num.isdigit() else 0)
    for (name, code), gs in by_std.items():
        gs = sorted(gs, key=chapter_key)
        lines += ["", f"《{name}》{code}"]
        for g in gs:
            lines.append(f"- {g['chapter']}" + ("：" + "、".join(g["sections"]) if g["sections"] else ""))
    lines += ["", GUIDE + "（例如回复“" + groups[0]["chapter"].split(" ", 1)[-1] + "的具体要求”）。"]
    return "\n".join(lines)
