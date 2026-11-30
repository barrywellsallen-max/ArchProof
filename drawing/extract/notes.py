# -*- coding: utf-8 -*-
"""设计说明与图中文字里的语句：层数、建筑高度、层高、室内外高差、栏杆 / 扶手高度。

只做"读出来并标注来源"，不做判定。数值单位不明确的记 value_m=None 并写明原因。
栏杆语句分类（规则文档 R2 / R3）：
- balcony：阳台、外廊、室内回廊、内天井、室外楼梯、上人屋面、临空处栏杆 → R2；
- stair：楼梯栏杆、楼梯扶手（含"水平段 / 靠楼梯井一侧水平扶手长度超过 0.50m"）→ R3；
- window：护窗栏杆、落地窗、窗台、凸窗 → 属窗台防护（GB 55038 第 4.1.16 条），不在 R2 范围；
- other：栏杆材料、式样等不含高度要求的语句。
"""
import re

from drawing.geom import object_id
from drawing.sheets import cn_to_int
from drawing.texts import NUM, to_meters

FLOORS_RE = re.compile(r"(?:建筑)?层数\s*[:：为是]?\s*(?:地上\s*)?([一二三四五六七八九十两\d]{1,3})\s*层"
                       r"|地上\s*([一二三四五六七八九十两\d]{1,3})\s*层")
UNDER_RE = re.compile(r"地下\s*([一二三四五六七八九十两\d]{1,2})\s*层")
HEIGHT_RE = re.compile(r"建筑(?:总)?高度\s*(?:为|是|约|:|：)?\s*" + NUM + r"\s*(m|M|米|mm)?")
STOREY_H_RE = re.compile(r"((?:首|底|一|二|三|四|五|六|七|八|九|十|标准|顶|本|各|住宅|地上)?\S{0,6}?)层高\s*(?:为|均为|:|：)?\s*" + NUM + r"\s*(m|M|米|mm)?")
DIFF_RE = re.compile(r"室内外高差\s*(?:为|:|：)?\s*" + NUM + r"\s*(m|M|米|mm)?")

RAIL_RE = re.compile(r"栏杆|扶手|栏板")
WINDOW_RE = re.compile(r"护窗|落地窗|窗台|凸窗|飘窗|窗前|窗下")
BALCONY_RE = re.compile(r"阳台|外廊|回廊|内天井|天井|室外楼梯|上人屋面|屋面|露台|临空|平台")
STAIR_RE = re.compile(r"楼梯|梯井|梯段")
ATLAS_RE = re.compile(r"详见?\S{0,12}(图集|\d{2}J\d|J\d{3}|标准图)|见图集|选用\S{0,10}图集")
RAIL_NUM_RE = re.compile(NUM + r"\s*(mm|m|M|米|毫米)?")
HORIZONTAL_RE = re.compile(r"水平(段|扶手|栏杆)|长度(超过|大于)\s*" + NUM)


def _floor_ctx(prefix):
    p = prefix.strip()
    m = re.search(r"地下\s*([一二三四五六七八九十两\d]{0,2})\s*层?|地下室", p)
    if m:
        n = cn_to_int(m.group(1)) if m.group(1) else 1
        return {"from": -n, "to": -n, "label": p}
    m = re.search(r"([一二三四五六七八九十两\d]{1,3})\s*[~～\-至]\s*([一二三四五六七八九十两\d]{1,3})\s*层?$", p)
    if m:
        return {"from": cn_to_int(m.group(1)), "to": cn_to_int(m.group(2)), "label": p}
    m = re.search(r"([一二三四五六七八九十两\d]{1,3})\s*层?$", p)
    if m:
        return {"from": cn_to_int(m.group(1)), "to": cn_to_int(m.group(1)), "label": p}
    if re.search(r"首|底", p):
        return {"from": 1, "to": 1, "label": p}
    return {"from": None, "to": None, "label": p}


def _sentence_around(text, start, end, width=60):
    a = max(0, text.rfind("。", 0, start) + 1, start - width)
    b = text.find("。", end)
    b = len(text) if b < 0 else min(b + 1, end + width)
    return text[a:b].strip()


def extract_facts(paras, where):
    out = {"floors": [], "underground": [], "height": [], "storey_heights": [], "level_diff": []}
    seen = set()
    for pa in paras:
        t = pa.text
        loc = where(pa.p)
        for m in FLOORS_RE.finditer(t):
            n = cn_to_int(m.group(1) or m.group(2))
            key = ("f", n, t[:30])
            if n and key not in seen:
                seen.add(key)
                out["floors"].append({"value": n, "text": _sentence_around(t, m.start(), m.end()), "location": loc})
        for m in UNDER_RE.finditer(t):
            out["underground"].append({"value": cn_to_int(m.group(1)), "text": _sentence_around(t, m.start(), m.end()), "location": loc})
        for m in HEIGHT_RE.finditer(t):
            v = to_meters(m.group(1), m.group(2) or "m")
            out["height"].append({"value_m": v, "text": _sentence_around(t, m.start(), m.end()), "location": loc})
        for m in STOREY_H_RE.finditer(t):
            if "机房" in t[max(0, m.start() - 4):m.end()]:
                continue      # 电梯机房层高等不是住宅楼层层高
            v = to_meters(m.group(2), m.group(3))
            key = ("h", v, m.group(1), t[:30])
            if key in seen:
                continue
            seen.add(key)
            out["storey_heights"].append({"value_m": v, "floor": _floor_ctx(m.group(1)),
                                          "text": _sentence_around(t, m.start(), m.end()), "location": loc,
                                          "note": "" if v is not None else "数值单位不明确"})
        for m in DIFF_RE.finditer(t):
            out["level_diff"].append({"value_m": to_meters(m.group(1), m.group(2)), "text": _sentence_around(t, m.start(), m.end()),
                                      "location": loc})
    return out


def classify_rail(sentence):
    if WINDOW_RE.search(sentence):
        return "window"
    if STAIR_RE.search(sentence):
        return "stair"
    if BALCONY_RE.search(sentence):
        return "balcony"
    return "other"


def _heights_in(sentence):
    """句中与"高"相关的数值（米）。只取"高 / 高度 / 不低于 / 不小于 / ≥"附近的数，避免把间距、长度当高度。"""
    vals = []
    if "高" not in sentence:
        return vals          # 没有"高"字的语句（如"顶面坡度不小于 1%"）不取数值
    for m in re.finditer(r"(高度|高|不应?低于|不应?小于|不得小于|≥|>=|净高)\s*(?:为|应为|均为|:|：)?\s*" + NUM + r"\s*(mm|m|M|米|毫米)?", sentence):
        nxt = sentence[m.end():m.end() + 1]
        if nxt in ("%", "％", "‰", "°") or (not m.group(3) and nxt in ("%",)):
            continue         # 百分比、坡度、角度不是高度
        v = to_meters(m.group(2), m.group(3))
        vals.append({"value_m": v, "raw": m.group(0), "pos": m.start()})
    return vals


def extract_rails(paras, where, world=None):
    out = []
    for pa in paras:
        t = pa.text
        if not RAIL_RE.search(t):
            continue
        # 按句号 / 分号切句，保留含栏杆、扶手的句子
        for sent in re.split(r"(?<=[。；;])", t):
            if not RAIL_RE.search(sent):
                continue
            cat = classify_rail(sent)
            hs = _heights_in(sent)
            item = {"object_id": object_id("note", sent.strip()[:200]), "category": cat, "text": sent.strip()[:200], "heights": hs,
                    "location": where(pa.p), "box": [round(v) for v in pa.box] if pa.box else None,
                    "atlas": bool(ATLAS_RE.search(sent)), "horizontal": None}
            if world is not None and pa.handles:     # 说明语句由多个文字图元拼成：handle 为第一段，handles 为全部（V0.2.5）
                item.update(world.ref(pa.handles[0]), handles=pa.handles)
            if cat == "stair":
                hm = HORIZONTAL_RE.search(sent)
                item["horizontal"] = bool(hm)
                # 水平段语句之前的高度 = 扶手高度，之后的 = 水平段栏杆高度
                cut = hm.start() if hm else len(sent)
                before = [h for h in hs if h["pos"] < cut]
                after = [h for h in hs if h["pos"] >= cut]
                item["handrail_m"] = before[0]["value_m"] if before else None
                item["horizontal_m"] = after[0]["value_m"] if after else None
                # "临空一侧栏杆及平台水平段栏杆高度均为1100"：水平段之前只写了对象、数值在后且用"均为 / 都为"——两项共用该数值（10/22）
                if hm and not before and after and re.search(r"[均都](?:应)?(?:为|不低于|不小于|不得低于)", sent[cut:])                         and re.search(r"栏杆|扶手", sent[:cut]):
                    item["handrail_m"] = after[0]["value_m"]
                    item["shared_value"] = True
            if not hs:
                item["note"] = "未写高度" + ("（写明详见图集）" if item["atlas"] else "")
            elif any(h["value_m"] is None for h in hs):
                item["note"] = "高度数值单位不明确"
            out.append(item)
    return out
