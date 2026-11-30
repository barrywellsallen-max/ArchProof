# -*- coding: utf-8 -*-
"""读取 retrieval/qa/prompts/ 下的提示词与 Schema。

- <name>_system.txt 等：从 Dify DSL 原样导出（extract_prompts.py 生成），版本名 "dify"；
- <name>_system_<版本>.txt：在 Dify 原版基础上修改的系统提示词，改动见 docs/提示词改动_*.md。
  user 模板各版本共用；Schema 有同版本文件（<name>_schema_<版本>.json）时用该文件，否则共用原版。
默认版本见 retrieval/config.py 中的 PROMPT_VERSIONS。
"""
import functools
import json
from pathlib import Path

from retrieval import config

_DIR = Path(__file__).resolve().parent / "prompts"


@functools.lru_cache(maxsize=None)
def _load(name, version):
    system = f"{name}_system.txt" if version == "dify" else f"{name}_system_{version}.txt"
    return {"system": (_DIR / system).read_text(encoding="utf-8"),
            "user": (_DIR / f"{name}_user.txt").read_text(encoding="utf-8"),
            "schema": json.loads(_versioned(name, "schema", version, ".json").read_text(encoding="utf-8"))}


def _versioned(name, part, version, suffix):
    """有 <name>_<part>_<版本>.json 时用该版本（如 router_schema_v3.json 增加了 OUTLINE），否则用原版。"""
    p = _DIR / f"{name}_{part}_{version}{suffix}"
    return p if version != "dify" and p.exists() else _DIR / f"{name}_{part}{suffix}"


def order_by_required(schema):
    """把 properties 按 required 的顺序排列（递归）。

    DSL 导出时 Schema 属性被按字母排序，而严格结构化输出按属性顺序生成：路由节点会先写
    clarification_message、后写 route，导致废止规范题的固定提示被留空（10/16 实测）。
    required 的顺序与两份提示词"输出契约"中的字段顺序一致。属性顺序在 JSON Schema 中没有语义，
    字段、类型与约束均不改变。
    """
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            order = [k for k in schema.get("required", []) if k in props] + \
                    [k for k in props if k not in schema.get("required", [])]
            schema["properties"] = {k: order_by_required(props[k]) for k in order}
        if isinstance(schema.get("items"), dict):
            schema["items"] = order_by_required(schema["items"])
    return schema


def load(name, version=None):
    p = _load(name, version or config.PROMPT_VERSIONS.get(name, "dify"))
    return {"system": p["system"], "user": p["user"],
            "schema": order_by_required(json.loads(json.dumps(p["schema"])))}
