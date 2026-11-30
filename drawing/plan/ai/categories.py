# -*- coding: utf-8 -*-
"""房间名 → 固定类别（配置 config.json 的 name_map）。"""
import json
import re
from functools import lru_cache
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("config.json")


@lru_cache(maxsize=1)
def config():
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg["_map"] = [(re.compile(p), c) for p, c in cfg["name_map"]]
    return cfg


def category_of(name):
    """房间名（可含'/'连接的多个名字）→ 类别；空名称返回 None。"""
    if not name:
        return None
    s = re.sub(r"\s+", "", name)
    for pat, cat in config()["_map"]:
        if pat.search(s):
            return cat
    return "其他"


def group_of(cat):
    """判定用的类别组（config.json groups）：储物间与设备 / 管井同组"储藏 / 管井"；不在任何组的返回自身。"""
    for g, members in config().get("groups", {}).items():
        if cat in members:
            return g
    return cat


def same(a, b):
    """两个类别在判定中是否视为相同（同组即相同）。"""
    return a is not None and b is not None and group_of(a) == group_of(b)
