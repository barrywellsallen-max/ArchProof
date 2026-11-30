# -*- coding: utf-8 -*-
"""项目信息（第 4 步）：regulation_qa 的可选参数 project_context 的格式与展示。

字段固定为六项，只保存用户在会话中明确说过的内容（由 Agent 层提取，见 agent/project.py）：
建筑类型、建筑高度（米）、层数、用地性质、所在地区、耐火等级。
"""
import re

FIELDS = ("建筑类型", "建筑高度", "层数", "用地性质", "所在地区", "耐火等级")
_CN = "零一二三四五六七八九"


def clean(ctx):
    """去掉空值与未知字段，返回按固定顺序排列的 dict。"""
    ctx = ctx or {}
    return {k: ctx[k] for k in FIELDS if ctx.get(k) not in (None, "", [])}


def describe(ctx):
    """"住宅、18 层、建筑高度 54 m" 一类的简短描述。"""
    ctx = clean(ctx)
    parts = []
    for k in FIELDS:
        if k not in ctx:
            continue
        v = ctx[k]
        if k == "建筑类型" or k == "所在地区" or k == "用地性质":
            parts.append(str(v))
        elif k == "层数":
            parts.append(str(v) if "层" in str(v) else f"{v} 层")
        elif k == "建筑高度":
            parts.append(f"建筑高度 {v} m")
        elif k == "耐火等级":
            parts.append(f"耐火等级{v}" if str(v).endswith("级") else f"耐火等级 {v}")
    return "、".join(parts)


def router_suffix(ctx):
    """附在路由节点用户消息后的项目条件（路由 v4 的规则据此判断信息是否已足够）。"""
    ctx = clean(ctx)
    if not ctx:
        return ""
    return "\n\n【已知项目信息】" + "；".join(f"{k}：{v}" for k, v in ctx.items()) + "（用户在本次会话中明确提供）"


def _cn_number(n):
    """1–99 的中文写法（如 18 → 十八，9 → 九），用于在查询中识别"十八层"一类写法。"""
    n = int(n)
    if not 0 < n < 100:
        return None
    t, u = divmod(n, 10)
    return ("" if t == 0 else ("" if t == 1 else _CN[t]) + "十") + (_CN[u] if u else "") if n >= 10 else _CN[n]


def used_fields(ctx, texts):
    """路由实际用到的项目条件：字段值出现在 normalized_query / sub_queries 中（第 4 步验收整改）。
    层数、建筑高度按数字匹配（"18层""十八层""18 层"均可），地下层数同时要求出现"地下"；其余字段按原文匹配。"""
    ctx = clean(ctx)
    text = re.sub(r"\s+", "", "；".join(t for t in texts if t))
    used = []
    for k, v in ctx.items():
        sv = str(v)
        if k == "层数":
            m = re.search(r"[0-9]+", sv)
            if not m:
                continue
            n = m.group()
            cn = _cn_number(n)
            pats = [rf"(?<![0-9]){n}层"] + ([rf"(?<![一二三四五六七八九十]){cn}层"] if cn else []) + (["两层"] if n == "2" else [])
            hit = any(re.search(p, text) for p in pats)
            if "地下" in sv:
                hit = hit and "地下" in text
            if hit:
                used.append(k)
        elif k == "建筑高度":
            if re.search(rf"(?<![0-9.]){re.escape(sv)}(?:m|米)", text):
                used.append(k)
        elif sv and sv in text:
            used.append(k)
    return used


def describe_used(ctx, fields):
    return describe({k: v for k, v in clean(ctx).items() if k in fields})
