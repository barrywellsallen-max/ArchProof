# -*- coding: utf-8 -*-
"""个人库检索索引：把一份上传文件写成单本"规范库"目录，用 build_kb 的同一套函数生成分块、原文记录与向量。

目录（<工作目录>/）：
  lib/规范清单.json、lib/<去空格编号>/校对库.txt、lib/<去空格编号>/图表/（截图与 图表清单.json）
  build/知识库_父子分段.md、build/原文校对库_合并.txt、build/data/{chunks.json, source_records.json, child_vectors.npy, ...}
  build/vector_cache/（以子块内容 SHA-256 为键，修改规范信息后重建时只为变化的子块调用嵌入接口）
与官方库唯一的不同：子块【属性】中的时效与性质改写为个人库口径（时效只用官方清单能判断的部分，不认定强制性），
因为 build_kb.attributes 按官方强制性标注推断，用在未经校对的上传文件上会写出"时效=有效"。
"""
import hashlib
import json
import re
import shutil
from pathlib import Path

import numpy as np

from retrieval import build_kb, config, kb
from retrieval.v2tools import store

ATTR_RE = re.compile(r"【属性】时效=[^｜]*｜性质=[^｜]*｜")


def personal_attrs(content, status):
    return ATTR_RE.sub(f"【属性】时效={status}｜性质=未认定｜来源=个人上传（未经校对）｜", content, count=1)


def catalog_entry(prefix, info, rel, records, owner, doc_id):
    code = info["code"] or "编号未识别"
    return {"规范名称": info["name"] or "未识别名称", "规范编号": code, "记录ID前缀": prefix, "目录": store.dir_name(code),
            "状态": "已废止" if rel.get("abolished") else "时效未知", "实施日期": info["implement_date"] or "未识别",
            "废止信息": rel.get("abolish_info") if rel.get("abolished") else None, "是否参与问答检索": True,
            "页码说明": "", "记录数": len(records), "章节目录": store.toc(records),
            "来源": "个人", "所有者": owner, "文件id": doc_id, "与官方库关系": rel.get("kind", "none")}


def write_lib(work, entry, records, fig_entries):
    lib = work / "lib"
    if lib.exists():
        shutil.rmtree(lib)
    d = store.std_dir(entry["规范编号"], lib)
    d.mkdir(parents=True, exist_ok=True)
    (d / "校对库.txt").write_text(store.merged_text(records), encoding="utf-8")
    src = work / "figures" / "图表"
    if src.exists():
        shutil.copytree(src, d / "图表")
    (d / "图表").mkdir(exist_ok=True)
    (d / "图表" / "图表清单.json").write_text(json.dumps(fig_entries, ensure_ascii=False, indent=1), encoding="utf-8")
    (lib / "规范清单.json").write_text(json.dumps([entry], ensure_ascii=False, indent=1), encoding="utf-8")
    return lib


def build(work, entry, records, fig_entries, usage=None):
    """返回 {"children", "parents", "embedded", "reused"}。records 为空或没有条文时 children = 0、不生成向量。"""
    lib = write_lib(work, entry, records, fig_entries)
    catalog, recs = store.load_library(lib=lib)          # 读回一遍：与线上解析同一代码，格式不对时在这里报错
    status = entry["状态"] if entry["状态"] == "已废止" else "未知"
    children = [(k, lvl, personal_attrs(c, status)) for k, lvl, c in build_kb.build_children(catalog, recs, lib)]
    md, n_parents = build_kb.build_md(children)
    out = work / "build"
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    (out / "知识库_父子分段.md").write_text(md, encoding="utf-8")
    merged = store.merged_text(recs)
    (out / "原文校对库_合并.txt").write_text(merged, encoding="utf-8")
    chunks = kb.build_chunks(md) if children else {"parents": [], "children": []}
    if len(chunks["children"]) != len(children):
        raise RuntimeError("知识库解析后的子块数与生成数不一致")
    (data / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False, indent=1), encoding="utf-8")
    (data / "source_records.json").write_text(json.dumps(kb.build_source_records(merged), ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    stats = {"children": len(children), "parents": n_parents, "embedded": 0, "reused": 0}
    if children:
        arr, st = build_kb.update_vectors(out, children)
        np.save(data / "child_vectors.npy", arr)
        digest = hashlib.sha256("\n\x00".join(c["content"] for c in chunks["children"]).encode("utf-8")).hexdigest()
        (data / "child_vectors.meta.json").write_text(json.dumps(
            {"model": config.EMBED_MODEL, "count": len(children), "dim": int(arr.shape[1]), "sha256": digest},
            ensure_ascii=False, indent=1), encoding="utf-8")
        stats["embedded"], stats["reused"] = st["计算向量"], st["复用缓存向量"]
        if usage is not None and st["计算向量"]:
            usage.add(config.EMBED_MODEL, "embed", None, {"texts": st["计算向量"]})
    return stats


def drop(work):
    """删除索引（重复收录于官方库时不建索引）。"""
    for name in ("lib", "build"):
        shutil.rmtree(work / name, ignore_errors=True)


def reindex(work):
    """只用已有分块重算当前模型向量；不读取 PDF、不重建文本或图表。"""
    import os
    import tempfile
    work = Path(work)
    out = work / "build"
    data = out / "data"
    chunks = json.loads((data / "chunks.json").read_text(encoding="utf-8"))
    children = [(str(c["id"]), (), c["content"]) for c in chunks["children"]]
    if not children:
        return {"children": 0, "embedded": 0, "reused": 0}
    # 向量缓存仍按模型分目录；只保存向量，保留原来的分块与原文记录。
    arr, stats = build_kb.update_vectors(out, children)
    digest = hashlib.sha256("\n\x00".join(c["content"] for c in chunks["children"]).encode("utf-8")).hexdigest()
    meta = {"model": config.EMBED_MODEL, "count": len(children), "dim": int(arr.shape[1]), "sha256": digest}
    npy, mp = data / "child_vectors.npy", data / "child_vectors.meta.json"
    # 替换期间先标为不可用，避免新向量被旧模型标签误用；失败后下次 --apply 可重试。
    temps = []
    try:
        for suffix, value in ((".npy", arr), (".json", meta), (".json", {"model": "reindex-in-progress"})):
            fd, raw = tempfile.mkstemp(dir=data, suffix=suffix)
            os.close(fd)
            temp = Path(raw)
            temps.append(temp)
            if suffix == ".npy":
                np.save(temp, value)
            else:
                temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temps[2], mp)
        os.replace(temps[0], npy)
        os.replace(temps[1], mp)
    finally:
        for temp in temps:
            temp.unlink(missing_ok=True)
    return {"children": len(children), "embedded": stats["计算向量"], "reused": stats["复用缓存向量"]}
