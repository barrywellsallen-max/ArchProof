# -*- coding: utf-8 -*-
"""档位改名（V0.2）的旧名称兼容：不通过 → 问题、建议改进 → 建议、无法判断 → 需核对、通过 → 未发现问题。

用于：评测标注表与历史评测结果（eval/drawing_eval.py）、数据库中改名前保存的图纸结果（agent/drawing_api.py 启动时迁移）。
评测指标"错误通过"的名称保留，不在映射范围内。
"""
import re

STATUS_MAP = {"不通过": "问题", "建议改进": "建议", "无法判断": "需核对", "通过": "未发现问题"}
STATUS_KEYS = ("status", "overall", "old", "new", "expected", "预期结论", "该处预期结论")

# 文字中的旧名称：三个不会与其他词混淆的直接替换；"通过"只在引号内、箭头后或作计数标签时替换（"错误通过""校对通过"等不动）
_TEXT = [(re.compile("不通过"), "问题"), (re.compile("建议改进"), "建议"), (re.compile("无法判断"), "需核对"),
         (re.compile(r'(["\'“`])通过(["\'”`])'), r"\1未发现问题\2"), (re.compile(r"→ ?通过(?![\w率])"), "→ 未发现问题"),
         (re.compile(r"(?<![\w错未不])通过(?= \d)"), "未发现问题")]


def status(s):
    """单个档位名称：旧 → 新；其他取值原样返回。"""
    if not isinstance(s, str):
        return s
    t = s.strip()
    return STATUS_MAP.get(t, s)


def label(s):
    """标注表中的预期结论（可能带说明，如"无法判断（缺层高）"）：开头是旧档位名称时换成新名称。"""
    if not isinstance(s, str):
        return s
    t = s.strip()
    if t.startswith("错误通过"):
        return t
    for old in sorted(STATUS_MAP, key=len, reverse=True):     # "不通过"先于"通过"
        if t.startswith(old):
            return STATUS_MAP[old] + t[len(old):]
    return t


def text(s):
    if not isinstance(s, str) or not any(k in s for k in STATUS_MAP):
        return s
    for pat, rep in _TEXT:
        s = pat.sub(rep, s)
    return s


def upgrade(obj):
    """递归把一份结果（dict / list）中的旧档位名称换成新名称：档位字段、以档位为键的计数、说明文字。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            k2 = STATUS_MAP.get(k, k)
            if k in STATUS_KEYS and isinstance(v, str):
                out[k2] = text(status(v))
            else:
                out[k2] = upgrade(v)
        return out
    if isinstance(obj, list):
        return [upgrade(x) for x in obj]
    return text(obj)


def needs_upgrade(s):
    """一段 JSON 文本是否含旧名称（迁移前快速判断）。"""
    return isinstance(s, str) and any(k in s for k in ("不通过", "建议改进", "无法判断", '"通过"'))
