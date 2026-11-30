# -*- coding: utf-8 -*-
"""图层归类：名称规则 → 内容兜底 → 无法归类。规则在 layer_rules.json 中（说明见该文件）。"""
import json
import re
from functools import lru_cache
from pathlib import Path

from drawing.world import DOOR_BLOCK, WIN_BLOCK

RULES_PATH = Path(__file__).with_name("layer_rules.json")
XREF_SEP = "$0$"
UNCLASSIFIED = ("无法归类", "无法归类")


@lru_cache(maxsize=1)
def config():
    cfg = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    cfg["_rules"] = [(r["大类"], r["小类"], [re.compile(p, re.I) for p in r["名称"]]) for r in cfg["rules"]]
    cfg["_meaningless"] = [re.compile(p, re.I) for p in cfg["meaningless_names"]]
    cfg["_xref_hint"] = re.compile(cfg["xref_section_hint"], re.I)
    rn = cfg["room_names"]
    cfg["_room_re"] = re.compile(rn["pattern"])
    cfg["_room_ex"] = re.compile(rn["exclude"])
    cfg["_area_re"] = re.compile(cfg["area_text"]["pattern"])
    return cfg


def split_xref(name):
    """'参照名$0$图层名' → (参照名, 图层名)；不是绑定参照的图层返回 ("", name)。"""
    if XREF_SEP in name:
        i = name.rfind(XREF_SEP)
        return name[:i], name[i + len(XREF_SEP):]
    return "", name


def is_room_name(text):
    """文字是否像房间名（去空白后 1–max_len 字，命中房间词表，且不含说明类字样）。"""
    if not text:
        return False
    cfg = config()
    s = re.sub(r"\s+", "", text)
    return 1 <= len(s) <= cfg["room_names"]["max_len"] and bool(cfg["_room_re"].search(s)) and not cfg["_room_ex"].search(s)


def area_value(text):
    """天正房间面积文字 → 面积数值（m²）；不是面积文字返回 None。"""
    if not text:
        return None
    m = config()["_area_re"].match(text)
    return float(m.group(1)) if m else None


def by_name(name):
    """只按名称归类：返回 (大类, 小类, 依据) 或 None（名称无意义或没有规则命中）。"""
    cfg = config()
    prefix, base = split_xref(name)
    if prefix and cfg["_xref_hint"].search(prefix):
        return "杂项", "立剖面", f"绑定外部参照（{prefix}）"
    if any(p.search(base) for p in cfg["_meaningless"]):
        return None
    for big, small, pats in cfg["_rules"]:
        for p in pats:
            if p.search(base):
                src = f"名称（{p.pattern}）"
                return big, small, (src + f"，来自绑定外部参照（{prefix}）") if prefix else src
    return None


def by_content(kinds, n_door_win=0, n_room_texts=0):
    """按内容兜底。kinds：{图元类型: 数量}（类型已归并，见 census.norm_kind）。返回 (大类, 小类, 依据) 或 None。"""
    cr = config()["content_rules"]
    total = sum(kinds.values())
    if total < cr["min_entities"]:
        return None
    if n_door_win and n_door_win >= cr["door_window_block_share"] * total:
        return "几何层", "门窗", f"内容：T3 门窗块 {n_door_win}/{total}"
    if kinds.get("DIMENSION", 0) >= cr["dimension_share"] * total:
        return "标注层", "尺寸", f"内容：尺寸标注 {kinds['DIMENSION']}/{total}"
    n_hatch = kinds.get("HATCH", 0) + kinds.get("SOLID", 0)
    if n_hatch >= cr["hatch_share"] * total:
        return "杂项", "填充", f"内容：填充 {n_hatch}/{total}"
    n_text = kinds.get("TEXT", 0) + kinds.get("MTEXT", 0)
    if n_text >= cr["text_share"] * total:
        if n_room_texts >= cr["room_name_share_of_texts"] * n_text:
            return "标注层", "房间名", f"内容：文字 {n_text}/{total}，其中房间名 {n_room_texts}"
        return "标注层", "说明文字", f"内容：文字 {n_text}/{total}"
    return None


def classify(name, kinds, n_door_win=0, n_room_texts=0):
    """返回 (大类, 小类, 依据)。"""
    r = by_name(name)
    if r is not None:
        return r
    r = by_content(kinds, n_door_win, n_room_texts)
    if r is not None:
        return r
    return UNCLASSIFIED + ("名称与内容都不能归类",)


def is_door_window_block(block_name):
    return bool(DOOR_BLOCK.match(block_name or "") or WIN_BLOCK.match(block_name or ""))
