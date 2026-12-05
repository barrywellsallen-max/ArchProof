# -*- coding: utf-8 -*-
"""检索时的个人规范库：检索范围、按所有者加载索引、"官方库 + 个人库"组合库与合并检索（需求第 3 节）。

- Scope：检索范围（all / official / personal）与所有者，由服务端（agent 层，按登录身份）构造后传入三个工具，
  不是调度模型可以填写的参数；
- 所有者过滤写在数据访问层：Scope 只接受该所有者的文件（agent/personal_api.ready_docs 按用户编号查库），
  加载索引时再核对一次规范清单里的"所有者"字段，不一致的文件不加载；
- merged_search：两个库分别取向量候选（各 config.VECTOR_CANDIDATES 条），合并后用同一个重排序模型统一排序取 Top K，
  返回结构与 Retriever.search 相同（另带 view，供 pipeline 取子块原文）；
- CombinedLibrary：与 retrieval.library.Library 接口相同；规范编号与某本个人库文件完全相同（含年份）时解析为该文件，
  其余一律交给官方库。与官方库同版重复的文件不建索引，因此不会遮住官方规范。废止提示与替代条文只来自官方数据。
"""
import contextlib
import json
import logging
import re
import threading
from pathlib import Path

import numpy as np

from retrieval import clients, config, kb
from retrieval import library as L
from retrieval.v2tools import store

from . import meta as M

log = logging.getLogger(__name__)

SCOPES = ("all", "official", "personal")
TIER_OFFICIAL, TIER_PERSONAL = "official", "personal"
PERSONAL_NOTE = "依据为你上传的文件，未经校对，请核对原文"


class Scope:
    """docs：[(doc_id, 文件目录)] 或 [(doc_id, 文件目录, doc_owner)]；本人文件 doc_owner 为 owner，
    项目共享文件带实际上传人 doc_owner 与 uploader_names[doc_id]（用户名）。
    scope 为空时：有可用文件 → all，否则 official。"""

    def __init__(self, owner, docs, scope=None, uploader_names=None):
        self.owner = owner or ""
        self.requested = scope
        self.scope = scope if scope in SCOPES else ("all" if docs else "official")
        self._docs = list(docs or [])
        self._uploader_names = {k: v for k, v in (uploader_names or {}).items() if v}
        self._indexes = None

    @property
    def shared_uploaders(self):
        return dict(self._uploader_names)

    @property
    def indexes(self):
        if self._indexes is None:
            out = []
            for item in self._docs:
                if len(item) >= 3:
                    d, w, doc_owner = item[0], item[1], item[2]
                else:
                    d, w, doc_owner = item[0], item[1], self.owner
                ix = load_index(d, w, doc_owner)
                if ix is not None:
                    out.append(ix)
            self._indexes = out
        return self._indexes

    @property
    def active(self):
        """个人库是否参与本次检索。仅官方、或没有可用文件时为 False（走与上线前完全相同的代码路径）。"""
        return self.scope != "official" and bool(self.indexes)

    def describe(self):
        return {"scope": self.scope, "personal_docs": len(self.indexes) if self.scope != "official" else 0}


# ---------------- 单个文件的索引 ----------------
class PersonalIndex:
    def __init__(self, doc_id, work):
        self.doc_id, self.work = doc_id, Path(work)
        lib = self.work / "lib"
        catalog = json.loads((lib / "规范清单.json").read_text(encoding="utf-8"))
        self.std = {**catalog[0]}
        data = self.work / "build" / "data"
        chunks = json.loads((data / "chunks.json").read_text(encoding="utf-8"))
        self.children, self.parents = chunks["children"], chunks["parents"]
        self.records = json.loads((data / "source_records.json").read_text(encoding="utf-8"))
        meta = data / "child_vectors.meta.json"
        self.model = json.loads(meta.read_text(encoding="utf-8")).get("model") if meta.exists() else None   # 建索引时的嵌入模型
        v = np.load(data / "child_vectors.npy") if self.children else np.zeros((0, 1024), dtype=np.float32)
        self.vectors = v / np.linalg.norm(v, axis=1, keepdims=True) if len(v) else v
        figs = store.std_dir(self.std["规范编号"], lib) / "图表" / "图表清单.json"
        self.figures = json.loads(figs.read_text(encoding="utf-8")) if figs.exists() else {}
        self.prefix = self.std["记录ID前缀"]

    def figure_url(self, rel):
        return f"/api/library/docs/{self.doc_id}/figures/{rel.split('/')[-1]}"


_cache, _cache_lock = {}, threading.Lock()
_warned = set()   # 已记过日志的 (文件, 索引模型, 当前模型)，避免每次检索重复写


def load_index(doc_id, work, owner):
    """按所有者加载；文件不属于该所有者、或索引缺失时返回 None。按向量与模型元数据的修改时间缓存（重建索引后自动重新加载）。"""
    try:
        p = Path(work) / "build" / "data" / "child_vectors.npy"
        meta = p.with_name("child_vectors.meta.json")
        vector_stat = p.stat() if p.exists() else None
        meta_stat = meta.stat() if meta.exists() else None
        # 原子替换的两个临时文件可能有相同时间戳，加入文件身份与大小区分提交前后。
        signature = lambda st: (st.st_mtime_ns, st.st_size, st.st_ino) if st else None
        key = (doc_id, str(work), signature(vector_stat), signature(meta_stat))
        with _cache_lock:
            ix = _cache.get(key)
        if ix is None:
            ix = PersonalIndex(doc_id, work)
            with _cache_lock:
                for k in [k for k in _cache if k[0] == doc_id]:
                    _cache.pop(k)
                _cache[key] = ix
    except (OSError, ValueError, KeyError, IndexError):
        return None
    if not owner or ix.std.get("所有者") != owner or ix.std.get("文件id") != doc_id:
        return None
    if ix.children and ix.model and ix.model != config.EMBED_MODEL:
        # 索引是别的嵌入模型生成的：向量不能与当前问题向量比较，该文件不参与检索（不中断整轮问答），记一条日志；需用新嵌入重新建索引
        key = (doc_id, ix.model, config.EMBED_MODEL)
        with _cache_lock:
            first = key not in _warned
            _warned.add(key)
        if first:
            log.warning("个人库文件 %s 的索引由嵌入模型 %s 生成，当前嵌入配置是 %s，该文件不参与检索（需重新建索引）",
                        doc_id, ix.model, config.EMBED_MODEL)
        return None
    return ix


def forget(doc_id):
    """删除文件后清掉缓存。"""
    with _cache_lock:
        for k in [k for k in _cache if k[0] == doc_id]:
            _cache.pop(k)


# ---------------- 组合库 ----------------
class CombinedLibrary:
    """官方库 + 一位用户的个人库（含项目共享进来的他人文件）。未覆盖的属性与方法（如 toc_entries、replacement）一律取官方库。"""

    def __init__(self, official, indexes, shared_uploaders=None):
        self.official = official
        self.indexes = list(indexes)
        self.by_doc = {ix.doc_id: ix for ix in self.indexes}
        # 仅记录他人共享到项目的文件 id → 上传人用户名；本人文件不在此字典中
        self.shared_uploaders = {k: v for k, v in (shared_uploaders or {}).items() if v}

    def uploader_name(self, doc_or_std):
        """他人共享文件返回上传人用户名；本人上传或官方库返回空串。"""
        doc_id = doc_or_std.get("文件id", "") if isinstance(doc_or_std, dict) else (doc_or_std or "")
        return self.shared_uploaders.get(doc_id, "")

    def __getattr__(self, name):
        return getattr(self.official, name)

    @staticmethod
    def is_personal(std):
        return bool(std) and std.get("来源") == "个人"

    def index_of(self, std):
        return self.by_doc.get((std or {}).get("文件id"))

    def _index_by_rid(self, rid):
        m = re.match(r"P([0-9a-f]{12})\.", rid or "")
        return self.by_doc.get(m.group(1)) if m else None

    def personal_standard(self, text, loose=False):
        """个人库中编号完全相同（含年份）的文件；loose=True 时也接受不带年份的编号或名称（条文直查用）。"""
        raw = L.half(text).strip().strip("《》")
        parts = M.parse_code(raw)
        hits = [ix for ix in self.indexes if parts and M.parse_code(ix.std["规范编号"]) == parts]
        if not hits and loose:
            num = L.code_key(raw)[0]
            name = re.sub(r"[《》\s]", "", raw)
            hits = [ix for ix in self.indexes
                    if (num and L.code_key(ix.std["规范编号"])[0] == num)
                    or (name and len(name) >= 3 and (name == ix.std["规范名称"] or name in ix.std["规范名称"]))]
        return hits[0].std if hits else None

    def resolve_standard(self, text):
        std = self.personal_standard(text)
        return (std, "") if std else self.official.resolve_standard(text)

    def clause_record(self, std, cid):
        ix = self.index_of(std) if self.is_personal(std) else None
        if ix is None:
            return self.official.clause_record(std, cid)
        return ix.records.get(f"{ix.prefix}.C.{cid}")

    def page_of(self, std, rec):
        return rec.get("PDF文件页码", "") if self.is_personal(std) else self.official.page_of(std, rec)

    def deprecation(self, std, rec):
        # 个人库：只有官方清单判断为整本废止时（规范清单"状态 = 已废止"）给出废止信息；不按记录推断
        return L.Library.deprecation(std, rec)

    def replacements(self, std, cid):
        return ([], "") if self.is_personal(std) else self.official.replacements(std, cid)

    def reverse_replacements(self, std, cid):
        if isinstance(std, str):
            std, _ = self.resolve_standard(std)
        return [] if (not std or self.is_personal(std)) else self.official.reverse_replacements(std, cid)

    def figure_paths(self, rid):
        ix = self._index_by_rid(rid)
        if ix is None:
            return self.official.figure_paths(rid)
        if ix.doc_id in self.shared_uploaders:
            # 附图原图接口只对上传者开放，项目成员检索他人共享文件时不返回附图地址
            return []
        e = ix.figures.get(rid)
        return list(dict.fromkeys(ix.figure_url(s["路径"]) for it in (e or {}).get("图表", []) for s in it["截图"]))

    def figure_entry(self, rid):
        ix = self._index_by_rid(rid)
        return ix.figures.get(rid) if ix else self.official.figure_entry(rid)

    def non_table_text(self, rid):
        e = self.figure_entry(rid)
        return e["非表格文字"] if e else None

    def figure_info(self, std, paths):
        if not self.is_personal(std):
            return self.official.figure_info(std, paths)
        out = []
        for p in paths:
            m = re.search(r"\.C\.([0-9A-Za-z]+(?:\.[0-9]+)*)_[0-9]+\.png$", p)
            out.append({"path": p, "owner_clause": m.group(1) if m else "", "owner_source": "filename" if m else "",
                        "abolished_no_match": False})
        return out

    def related_appendices(self, std, rec):
        return [] if self.is_personal(std) else self.official.related_appendices(std, rec)


def tier_of(std):
    return TIER_PERSONAL if CombinedLibrary.is_personal(std) else TIER_OFFICIAL


def tier_fields(std, lib=None):
    """引用、条文直查结果上的来源层级字段。官方库：tier = official，其余为空。"""
    if not CombinedLibrary.is_personal(std):
        return {"tier": TIER_OFFICIAL, "doc_id": "", "tier_labels": []}
    if lib is None:
        try:
            lib = L.get_library()
        except Exception:  # noqa: BLE001
            lib = None
    uploader = lib.uploader_name(std) if hasattr(lib, "uploader_name") else ""
    rel = std.get("与官方库关系")
    labels = [M.cite_unchecked(uploader)] + ([M.CITE_OTHER_EDITION] if rel == "other_edition" else [])
    if std.get("状态") == "已废止":
        labels.append(M.TEXT_ABOLISHED)
    return {"tier": TIER_PERSONAL, "doc_id": std.get("文件id", ""), "tier_labels": labels}


@contextlib.contextmanager
def use(scope):
    """个人库参与本次检索时，在 with 块内让 retrieval.library.get_library() 返回组合库；否则什么也不做。"""
    if scope is None or not scope.active:
        yield None
        return
    lib = CombinedLibrary(
        L.official_library(),
        scope.indexes if scope.scope != "official" else [],
        shared_uploaders=scope.shared_uploaders if scope.scope != "official" else None,
    )
    token = L._active.set(lib)
    try:
        yield lib
    finally:
        L._active.reset(token)


# ---------------- 合并检索 ----------------
class View:
    """一次合并检索的子块与父块（全局编号），供 pipeline._to_dify_items 取原文；metadata 区分来源。"""

    def __init__(self):
        self.children, self.parents, self.meta = [], [], []
        self._pmap = {}

    def add_child(self, child, parent, src, obj, doc_id=""):
        key = (src, doc_id, child["parent_id"])
        if key not in self._pmap:
            self._pmap[key] = len(self.parents)
            # clauses：父块中全部条文（与 Retriever._group 相同，证据取整个父块）
            self.parents.append({**parent, "id": len(self.parents), "child_ids": [], "_src": (src, doc_id),
                                 "clauses": [(obj.children[c]["standard_code"], obj.children[c]["clause_id"])
                                             for c in parent["child_ids"]]})
        pid = self._pmap[key]
        cid = len(self.children)
        self.children.append({**child, "id": cid, "parent_id": pid})
        self.meta.append({"tier": src, "doc_id": doc_id})
        return cid


def merged_search(query, scope, top_k=config.TOP_K, deadline=None):
    """scope.scope = all：官方 + 个人；personal：只检索个人库。返回结构同 Retriever.search（child_id、parent_id 为 view 中的编号）。"""
    from retrieval.qa.pipeline import get_retriever
    q = np.asarray(clients.embed([query], deadline=deadline)[0], dtype=np.float32)
    q = q / np.linalg.norm(q)
    n = config.VECTOR_CANDIDATES  # 官方库、全部个人库分别取 N 条，合计最多 2N 条送重排序
    cands = []                                  # (来源, 索引对象, 子块下标, 相似度)
    if scope.scope != "personal" and not config.LIBRARY_MISSING:
        retr = get_retriever()
        sims = retr.vectors @ q
        cands += [(TIER_OFFICIAL, retr, int(i), float(sims[i])) for i in np.argsort(-sims)[:n]]
    pers = []
    for ix in scope.indexes:
        if len(ix.vectors):
            sims = ix.vectors @ q
            pers += [(TIER_PERSONAL, ix, int(i), float(sims[i])) for i in np.argsort(-sims)[:n]]
    cands += sorted(pers, key=lambda x: -x[3])[:n]
    view = View()
    ids = []
    for src, obj, i, _s in cands:
        child = obj.children[i]
        ids.append(view.add_child(child, obj.parents[child["parent_id"]], src, obj, getattr(obj, "doc_id", "")))
    ranked = clients.rerank(query, [view.children[c]["content"] for c in ids], top_k, deadline=deadline)
    hits = [(ids[j], score) for j, score in ranked][:top_k]
    children = []
    for cid, score in hits:
        c = view.children[cid]
        children.append({"child_id": cid, "parent_id": c["parent_id"], "score": score,
                         "standard_name": c["standard_name"], "standard_code": c["standard_code"],
                         "clause_id": c["clause_id"], "status": c["status"], "mandatory": c["mandatory"],
                         "text": c["body"], **view.meta[cid]})
    groups = {}
    for cid, score in hits:
        pid = view.children[cid]["parent_id"]
        g = groups.setdefault(pid, {"parent_id": pid, "score": score, "matched_child_ids": []})
        g["score"] = max(g["score"], score)
        g["matched_child_ids"].append(cid)
    parents = sorted(groups.values(), key=lambda g: -g["score"])
    for rank, g in enumerate(parents, 1):
        p = view.parents[g["parent_id"]]
        g.update(rank=rank, content=p["content"], clauses=p["clauses"], tier=p["_src"][0], doc_id=p["_src"][1])
    return {"query": query, "mode": "vector", "rewrite": None, "children": children, "parents": parents,
            "candidates": {"vector": list(ids), "keyword": [], "reranked": list(ids)},
            "view": view, "scope": scope.describe()}
