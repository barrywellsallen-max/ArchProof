# -*- coding: utf-8 -*-
"""解析迁移资料（只读），生成父子块与原文记录索引。

切分规则与 Dify 父子分段一致：
- 父块按 [PARENT] 切分；
- 父块内按 [CHILD] 切分出子块，[PARENT] 后到第一个 [CHILD] 之间的文字也是一个子块
  （实测父块 267 个、子块 1,384 个，与迁移方案一致）。
"""
import json
import re

from . import config

# 11/05：规范编号允许带一层版次括号（"GB 50016-2014（2018年版）"），与 n10 的同步改动一致
_STD_RE = re.compile(r"【规范】\s*(.*?)（\s*((?:[^（）]|（[^（）]*）)+?)\s*）")
_CLAUSE_RE = re.compile(r"【条文】\s*([^｜]+)")
_BODY_RE = re.compile(r"【正文】\s*(.*)$", re.S)
_ATTR_RE = re.compile(r"【属性】([^【]*)")


def parse_child(content):
    """解析子块的结构化头部；规则同 Dify 第 10 号代码节点 parse_child_content。"""
    s = _STD_RE.search(content)
    c = _CLAUSE_RE.search(content)
    b = _BODY_RE.search(content)
    attrs = {}
    a = _ATTR_RE.search(content)
    if a:
        for kv in a.group(1).strip("｜").split("｜"):
            if "=" in kv:
                k, v = kv.split("=", 1)
                attrs[k.strip()] = v.strip()
    return {
        "standard_name": s.group(1).strip() if s else None,
        "standard_code": s.group(2).strip() if s else None,
        "clause_id": c.group(1).strip() if c else None,
        "body": b.group(1).strip() if b else content.strip(),
        "status": attrs.get("时效"),
        "mandatory": attrs.get("性质"),
        "page": attrs.get("页"),
    }


def build_chunks(text):
    parents, children = [], []
    for p_raw in text.split("[PARENT]"):
        if not p_raw.strip():
            continue
        pid = len(parents)
        child_ids = []
        for c_raw in p_raw.split("[CHILD]"):
            content = c_raw.strip()
            if not content:
                continue
            cid = len(children)
            children.append({"id": cid, "parent_id": pid, "content": content, **parse_child(content)})
            child_ids.append(cid)
        # 父块正文：去掉分隔符后的全部子块文字
        parents.append({"id": pid, "content": "\n".join(children[i]["content"] for i in child_ids),
                        "child_ids": child_ids})
    return {"parents": parents, "children": children}


def build_source_records(text):
    """原文校对库：按 <<<CLAUSE>>> 切分，每条记录解析为字段字典，以记录 ID 为键。"""
    records = {}
    for block in text.split("<<<CLAUSE>>>"):
        block = block.strip()
        if not block:
            continue
        head, sep, body = block.partition("原文文字：")
        rec = {}
        for line in head.splitlines():
            if "：" in line:
                k, v = line.split("：", 1)
                rec[k.strip()] = v.strip()
        rec["原文文字"] = body.strip() if sep else ""
        rid = rec.get("记录ID")
        if not rid:
            raise ValueError(f"原文记录缺少记录ID：{block[:60]}")
        if rid in records:
            raise ValueError(f"记录ID 重复：{rid}")
        records[rid] = rec
    return records


def build_all():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    chunks = build_chunks(config.KB_MD.read_text(encoding="utf-8"))
    records = build_source_records(config.SOURCE_TXT.read_text(encoding="utf-8"))
    config.CHUNKS_JSON.write_text(json.dumps(chunks, ensure_ascii=False, indent=1), encoding="utf-8")
    config.SOURCE_JSON.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    return chunks, records


def load_chunks():
    return json.loads(config.CHUNKS_JSON.read_text(encoding="utf-8"))


def load_source_records():
    return json.loads(config.SOURCE_JSON.read_text(encoding="utf-8"))
