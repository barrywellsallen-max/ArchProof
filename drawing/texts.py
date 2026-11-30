# -*- coding: utf-8 -*-
"""文字重组：单行文字按位置拼成行、再拼成段落（设计说明常被拆成多段文字）；数值与单位解析。"""
import math
import re
from dataclasses import dataclass, field

from drawing.world import WText

ITEM_START = re.compile(r"^\s*(\d{1,2}\s*[、.．）)]|[（(]\s*\d{1,2}\s*[）)]|[一二三四五六七八九十]{1,3}\s*[、.．]|[①-⑳])")


@dataclass
class Para:
    text: str
    p: tuple                     # 首行位置
    layer: str
    lines: list = field(default_factory=list)
    source: str = "TEXT"         # TEXT（由单行文字拼成）/ MTEXT
    box: tuple | None = None     # 段落范围的估计（世界坐标，供定位图标注，10/22）
    handles: list = field(default_factory=list)   # 组成段落的文字图元句柄（V0.2.5）


def text_width(text, h):
    """单行文字宽度的粗略估计：中文约 0.9 字高，其他字符约 0.6 字高（只用于判断片段间隙的上限）。"""
    return sum(0.9 * h if ord(c) > 0x2E80 else 0.6 * h for c in text)


def _is_horizontal(t: WText):
    r = (t.rotation or 0.0) % (2 * math.pi)
    return min(r, 2 * math.pi - r) < 0.05


def build_paragraphs(texts, min_len=2):
    """texts：WText 列表（只用解码可靠的）。返回段落列表。"""
    paras = []
    singles = []
    for t in texts:
        if not t.text or t.status not in ("ok", "merged"):
            continue
        if t.kind == "MTEXT":
            body = re.sub(r"[ \t]+", " ", t.text).strip()
            if len(body) >= min_len:
                rows = [ln for ln in body.split("\n") if ln.strip()]
                h = t.height if t.height > 0 else 300.0
                box = (t.p[0], t.p[1] - len(rows) * 5 / 3 * h, t.p[0] + max(text_width(ln, h) for ln in rows), t.p[1])
                # 多行文字内部再按条目编号拆段
                cur, start = [], t.p
                for ln in body.split("\n"):
                    ln = ln.strip()
                    if not ln:
                        continue
                    if ITEM_START.match(ln) and cur:
                        paras.append(Para(text="".join(cur), p=start, layer=t.layer, source="MTEXT", box=box, handles=[t.handle] if t.handle else []))
                        cur = []
                    cur.append(ln)
                if cur:
                    paras.append(Para(text="".join(cur), p=start, layer=t.layer, source="MTEXT", box=box, handles=[t.handle] if t.handle else []))
        elif _is_horizontal(t):
            singles.append(t)       # 字高读不到（JSON 中为 inf / nan → 0）的片段也参与拼行，按同行邻居的字高处理
    # 单行文字 → 行：同一基线（高差 < 0.5 字高）、字高相近、起点在前一片段之后、与前一片段估算右端的间隙 < 4 字高。
    # 天正导出时中英文混排的一行会拆成多个同基线 TEXT（"4""、所有楼面外墙的窗台低于""900""，应加护窗栏杆。"），
    # 估算宽度偏大时不能据此拒绝紧随其后的片段（10/21 验收：纯数字片段曾被漏拼），故只用估算宽度判断间隙上限。
    singles.sort(key=lambda t: (-t.p[1], t.p[0]))
    lines = []
    for t in singles:
        placed = False
        th = t.height if t.height > 0 else 0.0
        for ln in lines[-80:]:
            h = max(ln["h"], th)
            last = ln["items"][-1]
            if h <= 0:           # 两边字高都读不到：只接受基线完全一致、间隙 < 5 m 的
                ok = abs(ln["y"] - t.p[1]) < 1.0 and t.p[0] >= last.p[0] and t.p[0] - ln["x1"] < 5000
            else:
                ok = abs(ln["y"] - t.p[1]) < 0.5 * h and (not (ln["h"] and th) or abs(ln["h"] - th) < 0.35 * h) and                     t.p[0] >= last.p[0] and t.p[0] - ln["x1"] < 4 * h
            if ok:
                ln["items"].append(t)
                ln["h"] = ln["h"] or th
                ln["x1"] = max(ln["x1"], t.p[0] + text_width(t.text, th or ln["h"]))
                placed = True
                break
        if not placed:
            lines.append({"y": t.p[1], "h": th, "x0": t.p[0], "x1": t.p[0] + text_width(t.text, th), "items": [t],
                          "layer": t.layer})
    for ln in lines:
        ln["items"].sort(key=lambda t: t.p[0])
        ln["text"] = "".join(t.text.strip() for t in ln["items"])
    # 行 → 段：下一行紧接（行距 < 2.2 字高）、左端相近或为续行，且不以条目编号开头
    lines.sort(key=lambda ln: (-ln["y"], ln["x0"]))
    used = [False] * len(lines)
    for i, ln in enumerate(lines):
        if used[i]:
            continue
        used[i] = True
        cur = [ln]
        last = ln
        for j in range(i + 1, min(len(lines), i + 400)):
            if used[j]:
                continue
            nx = lines[j]
            h = last["h"]
            if h <= 0 or nx["h"] <= 0:
                continue
            dy = last["y"] - nx["y"]
            if dy > 2.2 * h:
                if dy > 6 * h and nx["y"] < last["y"]:
                    break
                continue
            if abs(nx["h"] - h) > 0.35 * h or dy < 0.5 * h:
                continue
            if not (last["x0"] - 3 * h <= nx["x0"] <= last["x0"] + 6 * h):
                continue
            if ITEM_START.match(nx["text"]):
                break
            cur.append(nx)
            used[j] = True
            last = nx
        txt = "".join(c["text"] for c in cur)
        if len(txt) >= min_len:
            hh = max(c["h"] for c in cur) or 300.0
            box = (min(c["x0"] for c in cur), min(c["y"] for c in cur) - 0.3 * hh, max(c["x1"] for c in cur), max(c["y"] for c in cur) + hh)
            paras.append(Para(text=txt, p=cur[0]["items"][0].p, layer=cur[0]["layer"], lines=[c["text"] for c in cur], box=box,
                              handles=[t.handle for c in cur for t in c["items"] if t.handle]))
    return paras


NUM = r"(\d+(?:\.\d+)?)"


def to_meters(value, unit):
    """数值 + 单位 → 米；无法确定单位返回 None（10–100 之间且无单位时既可能是米也可能是毫米之外的数）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    u = (unit or "").lower()
    if u in ("mm", "毫米"):
        return v / 1000.0
    if u in ("m", "米"):
        return v
    if v >= 100:
        return v / 1000.0
    if v < 10:
        return v
    return None
