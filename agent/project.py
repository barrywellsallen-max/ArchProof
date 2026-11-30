# -*- coding: utf-8 -*-
"""项目信息：从用户消息中提取用户明确陈述的本人项目条件，合并进会话的项目信息。

- 字段：建筑类型、建筑高度（米）、层数、用地性质、所在地区、耐火等级（见 retrieval/qa/project_context.py）；
- 只提取用户明确说过的，不推测。问题里作为查询对象出现的建筑类型（如"住宅楼梯梯段净宽是多少"）不算项目信息；
- 新说法与已有信息冲突时以新说法为准，返回变化列表，回答中提示"已更新"；
- 消息中没有项目信息的迹象时不调用模型（省一次调用）。
"""
import json
import re

from retrieval.qa.project_context import FIELDS, clean

from . import glm

CUE_RE = re.compile(r"我|我们|项目|工程|这栋|这个楼|本楼|改成|改为|换成|在做|在设计|负责|[0-9一二三四五六七八九十]+\s*(?:层|米|m\b)|耐火等级|地区|省|市|用地")

SYSTEM = """你从建筑设计咨询对话的一句用户消息中，提取用户明确陈述的“本人项目”的条件。只输出一个 JSON 对象。
字段（都可省略）：
- 建筑类型：如住宅、宿舍、旅馆、办公楼、数据中心、汽车库、商场；
- 建筑高度：数字，单位米；
- 层数：地上层数写整数（如 18）；地下层数写“地下N层”（如“地下2层”）；
- 用地性质：如居住用地、商业用地；
- 所在地区：省、市或气候区；
- 耐火等级：一级、二级、三级、四级；
- 清除：数组，用户明确要求删除或说“不是……了”的字段名。
规则：
1. 只提取用户说的是“自己正在做的项目”的条件（如“我在做一个18层住宅”“改成9层”“项目在上海”）；
2. 问题中作为查询对象出现的内容不算（如“住宅楼梯梯段净宽是多少”“高层建筑防火间距”“宿舍项目有哪些规范要求”“旅馆项目要满足什么”都不提取任何字段）；
   用户用陈述句交代自己的项目时才提取（如“我在做……”“我们这个项目是……”“是地下两层的汽车库”）；
3. 不推测、不换算：没说高度就不写高度，不由层数推算高度；
4. 没有任何项目条件时输出 {}。"""


def has_cue(message):
    return bool(CUE_RE.search(message or ""))


FAIL_HINT = "项目信息暂未记录成功，请再说一次"


def extract(message, current, deadline=None, timeout=15):
    """返回 (提取结果 dict, 调用记录)。不调用模型时调用记录为 None。
    超时不重试（沿用已有项目信息）；遇到 429（模型访问量过大）时，在截止时间内退避后重试 1 次（回归评测修复，10/20）。
    仍失败时调用记录的 error 非空，由调度层在回答中提示 FAIL_HINT。"""
    if not has_cue(message):
        return {}, None
    user = f"当前已记录的项目信息：{json.dumps(clean(current), ensure_ascii=False)}\n用户消息：{message}"
    try:
        msg, usage, ms = glm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                                  temperature=0, json_mode=True, timeout=timeout, retries=2, retry_on={"429"},
                                  deadline=deadline)
        out = json.loads(re.sub(r"^```(?:json)?|```$", "", (msg.get("content") or "").strip()).strip() or "{}")
    except glm.GLMError as e:
        return {}, {"ms": 0, "tokens": 0, "error": str(e)[:200], "kind": e.kind}
    except ValueError as e:
        return {}, {"ms": 0, "tokens": 0, "error": str(e)[:200], "kind": "parse"}
    return (out if isinstance(out, dict) else {}), {"ms": ms, "tokens": usage.get("total_tokens", 0), "error": ""}


def normalize(field, value):
    if value in (None, "", []):
        return None
    if field == "层数":
        m = re.search(r"[0-9]+", str(value))
        if not m:
            return None
        return f"地下{m.group()}层" if "地下" in str(value) else int(m.group())
    if field == "建筑高度":
        m = re.search(r"[0-9]+(?:\.[0-9]+)?", str(value))
        return float(m.group()) if m and "." in m.group() else (int(m.group()) if m else None)
    return str(value).strip()[:30]


def merge(current, extracted):
    """返回 (新的项目信息, 变化列表 [{字段, 原值, 新值}])。"""
    info = dict(clean(current))
    changes = []
    for f in extracted.get("清除") or []:
        if f in info:
            changes.append({"字段": f, "原值": info.pop(f), "新值": None})
    for f in FIELDS:
        v = normalize(f, extracted.get(f))
        if v is None or info.get(f) == v:
            continue
        changes.append({"字段": f, "原值": info.get(f), "新值": v})
        info[f] = v
    return clean(info), changes


def describe_changes(changes):
    """"已更新项目信息：层数 18 → 9" 一类的提示；首次记录的字段写"已记录"。"""
    upd = [c for c in changes if c["原值"] is not None and c["新值"] is not None]
    new = [c for c in changes if c["原值"] is None and c["新值"] is not None]
    rm = [c for c in changes if c["新值"] is None]
    parts = []
    if upd:
        parts.append("已更新项目信息：" + "；".join(f"{c['字段']} {c['原值']} → {c['新值']}" for c in upd))
    if new:
        parts.append("已记录项目信息：" + "；".join(f"{c['字段']} {c['新值']}" for c in new))
    if rm:
        parts.append("已清除项目信息：" + "、".join(c["字段"] for c in rm))
    return "。".join(parts)
