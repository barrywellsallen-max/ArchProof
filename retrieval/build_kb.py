# -*- coding: utf-8 -*-
"""以规范库（校对库）为唯一数据源，生成知识库父子分段、合并校对库与向量索引（增量）。

用法（项目根目录）：
  .venv\\Scripts\\python -m retrieval.build_kb                 # 读当前配置的规范库，输出到当前 build/
  .venv\\Scripts\\python -m retrieval.build_kb --lib 目录 --out 目录 [--no-embed]

规则（与现有知识库一致，差异）：
- 只为规范清单中"是否参与问答检索=是"的规范生成分块；合并校对库包含全部规范（含已废止），供原文校对与条文精确查询；
- 子块 = 一条条文（规范条文、附录条文；分段记录 PART01/02 合并为一条），头部
  【规范】名称（编号）｜【层级】章 > 节｜【条文】条文号｜【属性】时效=…｜性质=…｜[强制项=…｜][版面=…｜]页=…｜【正文】…；
  正文去掉条文号与换行；子块超过 1000 字时在句末标点处切开，各段头部相同；
- 父块 = 同一章节（层级）下连续的子块，超过 4000 字另起一个父块；
- 已废止或部分废止强制性的条文如实标注时效与性质；
- 含表格/图片的条文：正文 = 非表格文字 + 表号表名 + 行列表头（不含数值），属性加"版面=含表格/含图片"；
- 向量缓存以子块内容 SHA-256 为键，只为新增或变化的子块调用嵌入接口；结束时输出新增、变化、复用、删除的子块数。
"""
import argparse
import hashlib
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

import numpy as np

from retrieval import clients, config, kb
from retrieval.v2tools import common, figures, store
from retrieval.library import GRADE_MISMATCH, code_key

PARENT_MAX = 4000
CHILD_MAX = 1000
DEFAULT_OUT = config.REGULATION_BUILD_DIR


# ---------- 属性 ----------

def attributes(rec):
    """返回 [(键, 值)]。依据记录的"强制性标注"字段。"""
    label = rec["强制性标注"]
    status, nature, items = "有效", None, None
    m = re.match(r"原强制性条文已废止；依据(.+?)，自(\S+?)起", label)
    p = re.match(r"第([0-9、]+)款原强制性条文已废止；依据(.+?)，自(\S+?)起；第([0-9、]+)款仍为强制性条文", label)
    # D13（11/05）：只有部分款是强条、这几款全部被废止，其余款本来就不是强条
    q = re.match(r"第([0-9、]+)款原强制性条文已废止；依据(.+?)，自(\S+?)起；其余各款现行有效", label)
    if q:
        status = f"第{q.group(1)}款强制性条文已废止（依据{q.group(2)}，自{q.group(3)}起）；其余各款现行有效"
        nature = "非强制"
    elif p:
        status = f"第{p.group(1)}款强制性条文已废止（依据{p.group(2)}，自{p.group(3)}起）"
        nature, items = "部分强制", p.group(4)
    elif m:
        status = f"强制性条文已废止（依据{m.group(1)}，自{m.group(2)}起）"
        nature = "非强制"
    elif label.startswith(("全部条文强制", "全条为强制性条文")):
        nature = "强制"
    elif re.match(r"第([0-9、]+)款为强制性条文", label):
        nature, items = "部分强制", re.match(r"第([0-9、]+)款", label).group(1)
    else:
        nature = "非强制"
    out = [("时效", status), ("性质", nature)]
    if items:
        out.append(("强制项", items))
    return out


# ---------- 子块 ----------

def clause_body(rec, fig):
    if fig:
        text = fig["非表格文字"]
        extra = []
        for it in fig["图表"]:
            if not it["编号"] and not it["名称"]:
                continue
            s = f"{it['编号']} {it['名称']}".strip()
            heads = []
            if it["列表头"]:
                heads.append("列表头：" + "、".join(it["列表头"]))
            if it["行表头"]:
                heads.append("行表头：" + "、".join(it["行表头"]))
            extra.append(s + ("（" + "；".join(heads) + "）" if heads else ""))
        return (text + (" " if text and extra else "") + "；".join(extra)).strip()
    body = common.strip_clause_prefix(rec["原文文字"], rec["条文号"])
    return re.sub(r"\s*\n\s*", "", body).strip()


def split_body(head, body):
    """子块总长不超过 CHILD_MAX：在句末标点处切开。"""
    if len(head) + len(body) <= CHILD_MAX:
        return [body]
    room = CHILD_MAX - len(head)
    parts, cur = [], ""
    for seg in re.split(r"(?<=[。；])", body):
        if cur and len(cur) + len(seg) > room:
            parts.append(cur)
            cur = ""
        while len(seg) > room:  # 单句过长时硬切
            parts.append(seg[:room])
            seg = seg[room:]
        cur += seg
    if cur:
        parts.append(cur)
    return parts


def retired_from_qa(catalog, lib=None):
    """退出问答检索的条文记录 ID（11/07，GB 50016 收尾）：替代对照表中"状态 = 已确认"、废止范围为"全条"、有对应条文、
    且对应条文都不是"部分对应"的条目（11/08 决定：部分对应的条文，如 GB 50016 第 3.4.1 条，留在问答检索中）。
    项目开发者 11/17 决定：只有全部对应条文所在规范都在清单中且本地已生成，旧条文才退出；
    任一本缺项或标记"本地已生成 = false"时保留旧条文，回答仍带废止提示与现行条文编号。
    只有项目开发者逐条确认过的条目带"状态"字段（目前只有 D13），10/19 的三组条目没有该字段，不受影响；
    "确认无对应"、部分对应、只废止部分款的条文与全部现行条文都保留在检索中。
    退出的只是检索数据（子块与向量）；原文校对库照常收录，get_clause 精确查询、废止提示与替代条文不受影响（与 D10 相同）。"""
    p = Path(lib or store.LIB) / "替代对照表.json"
    if not p.exists():
        return set()
    # 先沿用去空白的编号比较，再统一版次括号（如 D13 的 2018 年版）；保留编号本身的年份。
    prefix = {code_key(re.sub(r"\s+", "", c["规范编号"])): c["记录ID前缀"] for c in catalog
              if c.get("本地已生成") is not False}
    out = set()
    for x in json.loads(p.read_text(encoding="utf-8")):
        if (x.get("状态") == "已确认" and x.get("废止范围") == "全条" and x.get("对应条文")
                and not any(c.get("部分对应") for c in x["对应条文"])
                and all(code_key(re.sub(r"\s+", "", c["规范编号"])) in prefix for c in x["对应条文"])):
            doc = prefix.get(code_key(re.sub(r"\s+", "", x["原规范编号"])))
            if doc:
                out.add(f"{doc}.C.{x['原条文号']}")
    return out


def build_children(catalog, records, lib=None, retired=None):
    """返回 [(子块键, 层级键, 内容)]，按清单与记录顺序。
    retired：不进检索数据的条文记录 ID，默认按替代对照表计算（见 retired_from_qa）。"""
    retired = retired_from_qa(catalog, lib) if retired is None else retired
    # 一条分段记录不可信时，整条退出检索，避免只取其余分段给出不完整依据。
    unverified = {rid.split(".PART")[0] for rid, r in records.items()
                  if r.get("文字差异待复核") == GRADE_MISMATCH}
    out = []
    for std in catalog:
        if std.get("本地已生成", True) is False or not std["是否参与问答检索"]:
            continue
        doc = std["记录ID前缀"]
        figs = figures.load_figures(std["规范编号"], lib, std.get("目录"))
        chapter = section = None
        merged = OrderedDict()  # 条文号 → [记录]（分段记录合并）
        order = []
        doc_recs = OrderedDict((k, v) for k, v in records.items() if k.startswith(doc + "."))
        valid = {rid: (level, num, title) for rid, level, num, title in store.headings(doc_recs)}
        for rid, r in doc_recs.items():
            if rid in valid:
                level_, num, title = valid[rid]
                if level_ == "节":
                    section = f"{num} {title}"
                elif r["资料类型"] == "章节标题":
                    chapter, section = f"{num} {title}", None
                continue
            if r["资料类型"] == "章节标题":
                continue
            if r["资料类型"] not in ("规范条文", "附录条文"):
                continue
            if rid.split(".PART")[0] in retired | unverified:
                continue
            level = chapter + (f" > {section}" if section and section.split(".")[0] == chapter.split(" ")[0] else "")
            key = r["条文号"]
            if key not in merged:
                merged[key] = []
                order.append((key, level))
            merged[key].append(r)
        for cid, level in order:
            recs = merged[cid]
            r = recs[0]
            if len(recs) > 1:
                r = {**r, "原文文字": "\n".join(x["原文文字"] for x in recs),
                     "PDF文件页码": ",".join(dict.fromkeys(p for x in recs for p in x["PDF文件页码"].split(",")))}
            fig = figs.get(r["记录ID"]) or next((figs[x["记录ID"]] for x in recs if x["记录ID"] in figs), None)
            attrs = attributes(r)
            if fig:
                attrs.append(("版面", fig["版面"]))
            attrs.append(("页", r["PDF文件页码"]))
            head = (f"【规范】{std['规范名称']}（{std['规范编号']}）｜【层级】{level}｜【条文】{cid}｜"
                    f"【属性】" + "｜".join(f"{k}={v}" for k, v in attrs) + "｜【正文】")
            parts = split_body(head, clause_body(r, fig))
            for k, part in enumerate(parts):
                ckey = f"{r['记录ID']}" + (f"#{k + 1}" if len(parts) > 1 else "")
                out.append((ckey, (doc, level), head + part))
    return out


def build_md(children):
    blocks, cur, cur_level, cur_len = [], [], None, 0
    for _, level, content in children:
        add = len(content) + (1 if cur else 0)
        if cur and (level != cur_level or cur_len + add > PARENT_MAX):
            blocks.append(cur)
            cur, cur_len = [], 0
            add = len(content)
        cur.append(content)
        cur_level = level
        cur_len += add
    if cur:
        blocks.append(cur)
    lines = []
    for b in blocks:
        lines.append("[PARENT]")
        lines.append(b[0])
        for c in b[1:]:
            lines.append("[CHILD]")
            lines.append(c)
    return "\n".join(lines) + "\n", len(blocks)


# ---------- 向量（增量） ----------

def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def vector_cache_dir(out):
    """向量缓存目录按嵌入模型区分：百炼 text-embedding-v4 仍用 <out>/vector_cache（现有缓存照常命中），
    其他模型用 <out>/vector_cache/<模型名>/，避免悄悄复用别家的向量。"""
    if config.EMBED_MODEL == config.EMBED_SPECS["qwen"]["model"]:
        return out / "vector_cache"
    return out / "vector_cache" / config.EMBED_MODEL


def update_vectors(out, children):
    cache_dir = vector_cache_dir(out)
    cache_dir.mkdir(parents=True, exist_ok=True)
    keys_p, vecs_p = cache_dir / "keys.json", cache_dir / "vectors.npy"
    keys = json.loads(keys_p.read_text(encoding="utf-8")) if keys_p.exists() else []
    vecs = np.load(vecs_p) if vecs_p.exists() else np.zeros((0, config.EMBED_DIM), dtype=np.float32)
    index = {k: i for i, k in enumerate(keys)}
    manifest_p = out / "manifest.json"
    prev = json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.exists() else {}
    cur = {k: sha(c) for k, _, c in children}
    stats = {"新增": sum(1 for k in cur if k not in prev),
             "变化": sum(1 for k in cur if k in prev and prev[k] != cur[k]),
             "未变": sum(1 for k in cur if k in prev and prev[k] == cur[k]),
             "删除": sum(1 for k in prev if k not in cur)}
    todo = [(h, c) for (k, _, c), h in zip(children, cur.values()) if h not in index]
    todo = list(OrderedDict(todo).items())
    stats["计算向量"] = len(todo)
    stats["复用缓存向量"] = len(children) - sum(1 for h in cur.values() if h not in index)
    if todo:
        new = []
        for i in range(0, len(todo), 100):
            new.extend(clients.embed([c for _, c in todo[i:i + 100]]))   # 按嵌入配置分批（百炼 10 条、智谱 64 条）
            print(f"  已嵌入 {len(new)}/{len(todo)}", flush=True)
        vecs = np.concatenate([vecs, np.asarray(new, dtype=np.float32)]) if len(vecs) else np.asarray(new, dtype=np.float32)
        for h, _ in todo:
            index[h] = len(keys)
            keys.append(h)
        np.save(vecs_p, vecs)
        keys_p.write_text(json.dumps(keys), encoding="utf-8")
    arr = np.stack([vecs[index[cur[k]]] for k, _, _ in children]) if children else np.zeros((0, config.EMBED_DIM), dtype=np.float32)
    manifest_p.write_text(json.dumps(cur, ensure_ascii=False, indent=0), encoding="utf-8")
    return arr, stats


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--lib", type=Path, default=config.LIB_DIR, help="规范库目录，默认当前配置的规范库")
    ap.add_argument("--out", type=Path, default=config.BUILD_DIR or DEFAULT_OUT)
    ap.add_argument("--no-embed", action="store_true", help="只生成文本与检索数据，不生成向量")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    catalog, records = store.load_library(lib=a.lib)
    children = build_children(catalog, records, a.lib)
    md, n_parents = build_md(children)
    out = a.out
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    (out / "知识库_父子分段.md").write_text(md, encoding="utf-8")
    merged = store.merged_text(records)
    (out / "原文校对库_合并.txt").write_text(merged, encoding="utf-8")
    # 检索数据：与 retrieval.kb.build_all 相同的解析，保证线上代码可直接读取
    chunks = kb.build_chunks(md)
    if len(chunks["children"]) != len(children):
        raise RuntimeError("知识库解析后的子块数与生成数不一致")
    recs = kb.build_source_records(merged)
    (data / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False, indent=1), encoding="utf-8")
    (data / "source_records.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    mismatched = sum(r.get("文字差异待复核") == GRADE_MISMATCH for r in records.values())
    grade_stats = f"；数值或用词不一致、退出问答检索的记录 {mismatched} 条"
    if a.no_embed:
        print(f"父块 {n_parents} 个，子块 {len(children)} 个（--no-embed：未生成向量）" + grade_stats)
        ready = [c for c in catalog if c.get("本地已生成") is not False]
        print(f"参与检索 {sum(bool(c['是否参与问答检索']) for c in ready)} 本；"
              f"退出问答检索的废止条文 {len(set(retired_from_qa(catalog, a.lib)) & set(records))} 条")
        return None
    arr, stats = update_vectors(out, children)
    vectors_path, meta_path = config.vector_paths(data)
    np.save(vectors_path, arr)
    digest = hashlib.sha256("\n\x00".join(c["content"] for c in chunks["children"]).encode("utf-8")).hexdigest()
    meta_path.write_text(json.dumps(
        {"model": config.EMBED_MODEL, "count": len(children), "dim": int(arr.shape[1]), "sha256": digest},
        ensure_ascii=False, indent=1), encoding="utf-8")
    # 复用目录检索的生成与命名；使用本次规范清单，避免进程中的官方库缓存。
    from types import SimpleNamespace
    from retrieval.library import Library
    from retrieval.qa import outline
    toc = Library.toc_entries.func(SimpleNamespace(catalog=catalog))
    texts = [d[3] for d in outline._docs(SimpleNamespace(toc_entries=toc))]
    if texts:
        outline._vectors(texts, cache_dir=out)
    retired = set(retired_from_qa(catalog, a.lib)) & set(records)
    print(f"规范 {len(catalog)} 本（参与检索 {sum(1 for c in catalog if c.get('本地已生成') is not False and c['是否参与问答检索'])} 本），"
          f"原文记录 {len(records)} 条；父块 {n_parents} 个，子块 {len(children)} 个；"
          f"已被现行条文整条替代、退出问答检索的废止条文 {len(retired)} 条" + grade_stats)
    print("子块：" + "，".join(f"{k} {v}" for k, v in stats.items()))
    return stats


if __name__ == "__main__":
    main()
