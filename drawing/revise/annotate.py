# -*- coding: utf-8 -*-
"""审图批注（V0.4，docs/图纸自查规则_V0.4.md 第二、三、五节）：编号、批注第一行（代码生成）、第二行的代码模板。

编号：每条规则内按"同一原因"分组（与问题清单合并同一口径），R4-03；同一原因合并的多处，每处编号加序号 R4-03-1。
第一行：档位｜量值与限值｜条文号。第二行先写代码模板；AI 通俗说明（explain.py）校对通过时在接口层替换，模板始终保留作兜底。
"""
import re

from drawing.rules import _groups, _norm_finding  # noqa: F401
from drawing.rules.common import FAIL, SUGGEST, UNKNOWN

STATUSES = (FAIL, SUGGEST, UNKNOWN)
TEMPLATE_SOURCE, AI_SOURCE = "模板", "AI"
MAX_CORE = 70
_COMPARE = re.compile(r"[^，。；（）]*?[\d.]+\s*(?:m²|mm|m|个)?\s*[<≥>≤]\s*[\d.]+\s*(?:m²|mm|m|个)?(?:（推荐值）)?")
_AREA = re.compile(r"([\d.]+) m² < ([\d.]+) m²")
_WIDTH_MM = re.compile(r"(\d+) mm < (\d+) mm")
_LEN_M = re.compile(r"([\d.]+) m < ([\d.]+) m")


def clause_text(it):
    cl = it.get("clause") or {}
    return f"{cl['standard_code']} 第 {cl['clause_id']} 条" if cl.get("standard_code") and cl.get("clause_id") else ""


def _short(s):
    return s if len(s) <= MAX_CORE else s[:MAX_CORE - 1] + "…"


def reason_text(it):
    """说明的第一句（需核对的原因；没有比较的问题）。"""
    f = re.sub(r"^类别：[^；]*；", "", it.get("finding") or "")
    return _short(re.split(r"[。；]", f)[0].strip() or it.get("item") or "")


def core_text(it):
    """第一行的量值与限值：写不满足的那一项（V0.4.1：说明中"<"的比较，多项不满足时都写，用"；"隔开）；
    说明中没有不满足的比较时取第一处比较；需核对写检查对象（原因在第二行）；没有比较的问题取说明的第一句。"""
    if it.get("status") == UNKNOWN:
        return _short(it.get("item") or reason_text(it))
    f = re.sub(r"^类别：[^；]*；", "", it.get("finding") or "")
    found = [m.group(0).strip(" ：，；") for m in _COMPARE.finditer(f)]
    unmet = list(dict.fromkeys(x for x in found if "<" in x))
    if unmet:
        return _short("；".join(unmet))
    return _short(found[0]) if found else reason_text(it)


def line_one(it):
    if it.get("my_rule_id"):
        return "｜".join(("我的规则", it["status"], it.get("brief") or it["finding"], it["source_label"]))
    parts = [it.get("status") or "", core_text(it)]
    c = clause_text(it)
    if c:
        parts.append(c)
    return guess_text("｜".join(parts))


# ---------------------------------------------------------------- 推测类别的写法（前端打磨第三轮 Q5，11/08）
# 规则层在推测的房间名后加"?"（如"门 1100 mm（电梯井? ↔ 公共走道?）"）。批注第一行与导出文件改写为"电梯井（推测）"，
# 页面用结构化字段（text + guess）以浅色"推测"显示。只改写法，不改结论与量值；旧结果（仍带"?"）在接口层同样改写。
GUESS_SUFFIX = "（推测）"
_GUESS_Q = re.compile(r"((?:（[^（）]*）)|[^\s（）()↔、，；｜?？:：<≥>≤]+)[?？]")
_GUESS_ANY = re.compile(r"((?:（[^（）]*）)|[^\s（）()↔、，；｜?？:：<≥>≤]+)(?:[?？]|（推测）)")


def guess_text(s):
    """"电梯井?" → "电梯井（推测）"（导出文件与旧字段的文字写法）。已经是"（推测）"的不重复加。"""
    return _GUESS_Q.sub(lambda m: m.group(1) + GUESS_SUFFIX, s or "")


def guess_parts(s):
    """文字 → [{"text"} | {"text", "guess": True}]：推测的类别单独成段（"?"与"（推测）"两种写法都认）。前端按段显示，推测段浅色加"推测"。"""
    out, pos = [], 0
    for m in _GUESS_ANY.finditer(s or ""):
        if m.start() > pos:
            out.append({"text": s[pos:m.start()]})
        out.append({"text": m.group(1), "guess": True})
        pos = m.end()
    if pos < len(s or ""):
        out.append({"text": s[pos:]})
    return out


# ---------------------------------------------------------------- 第五节：代码模板
def _fmt(v):
    return f"{v:g}"


def _scheme_text(s):
    """有虚线时补一句（规则文档第五节 R4）。"""
    if not s or not s.get("available") or not s.get("schemes"):
        return ""
    sc = s["schemes"][0]
    if s.get("type") == "door_widen":
        return f"；可{sc['direction']}加宽 {sc['distance_mm']} mm，见虚线"
    if s.get("type") == "wall_move":
        return f"；可{sc['summary']}，见虚线"
    return "；见虚线"


def template(rid, it):
    """第二行的兜底文字。数值只取检查项已有的字段或说明中代码写出的数值。"""
    f = it.get("finding") or ""
    st = it.get("status")
    s = it.get("suggestion")
    if it.get("my_rule_id"):
        return f
    if st == UNKNOWN:
        return f"请核对：{reason_text(it)}"
    tail = _scheme_text(s)
    if rid == "R4":
        m = _WIDTH_MM.search(f)
        cat = (it.get("category") or "门").split("/")[0]
        if m:
            return f"将{cat}净宽增加至不小于 {int(m.group(2)) / 1000:.2f} m（当前 {int(m.group(1)) / 1000:.2f} m）{tail}"
    elif rid == "R8":
        m = _AREA.findall(f)
        if m:
            a, b = max(m, key=lambda x: float(x[1]))
            name = (it.get("location") or {}).get("rooms") or it.get("category") or "房间"
            return f"将{name}使用面积增加至不小于 {_fmt(float(b))} m²（尚差 {float(b) - float(a):.2f} m²）{tail}"
    elif rid == "R9":
        if it.get("short_m") is not None:
            return f"将卧室短边净宽增加至不小于 1.80 m（当前 {it['short_m']:.2f} m）{tail}"
    elif rid == "R10":
        m = _AREA.search(f)
        if m:
            return f"套内使用面积不小于 {_fmt(float(m.group(2)))} m²（当前 {float(m.group(1)):.2f} m²），需调整套型布局"
        return "套内应有卧室、起居室、厨房和卫生间等基本功能空间，需调整套型布局"
    elif rid == "R11":
        target = "厨房" if "厨房" in f else "起居室"
        return f"卫生间门不应直接开向{target}，建议改为经过道或前室进入"
    elif rid == "R13":
        n = it.get("exit_count")
        m = re.search(r"大于 (\d+) m", f)
        if m:
            return f"该单元每层应设不少于 2 个安全出口（当前 {n} 个），或使最远户门至安全出口的距离不大于 {m.group(1)} m"
        return f"该单元每层应设不少于 2 个安全出口（当前 {n} 个）"
    elif rid == "R14":
        ma, mb = _AREA.search(f), _LEN_M.search(f)
        kind = re.match(r"([^使]*?)使用面积", f)
        name = (kind.group(1) if kind else "") or "前室"
        limit = _fmt(float(ma.group(2))) if ma else None
        if limit:
            return f"将{name}使用面积增加至不小于 {limit} m²" + ("、短边不小于 2.4 m" if mb else "") + f"（当前 {it.get('area_m2'):.2f} m²、{it.get('short_m'):.2f} m）{tail}"
        return f"将{name}短边增加至不小于 2.4 m（当前 {it.get('area_m2'):.2f} m²、{it.get('short_m'):.2f} m）{tail}"
    elif rid == "R15":
        return f"将该门改为向{it.get('should_open_to') or '疏散方向一侧'}开启{tail}"
    elif rid == "R16":
        w = it.get("width_m")
        if w is None and it.get("width_mm") is not None:
            w = it["width_mm"] / 1000
        if w is not None:
            return f"将{'首层疏散外门' if it.get('door_id') else '走道最窄处'}净宽增加至不小于 1.10 m（当前 {w:.2f} m）{tail}"
    # 第五节没有列出的规则：照写量值，请对照条文调整
    return f"请对照条文调整：{reason_text(it)}"


# ---------------------------------------------------------------- 编号
def _rule_blocks(result):
    for r in result.get("rules", []):
        yield r["id"], r
    for sec in ((result.get("consistency") or {}).get("sections") or []):
        yield sec["id"], sec
    for r in (result.get("my_rules") or {}).get("rules", []):
        rid = "my-" + r["rule_id"]
        yield rid, {**r, "id": rid, "name": "我的规则 / " + r["name"]}


def attach_annotations(result):
    """给每个"问题""建议""需核对"检查项写 anno = {code, group, line1, line2, line2_template, line2_source}；问题清单同步。"""
    by_key = {}
    for rid, r in _rule_blocks(result):
        flat = [(r, it, None) for it in r.get("items", []) if it.get("status") in STATUSES]
        for i, g in enumerate(_groups(flat)):
            base = g[0][1].get("code") if rid.startswith("my-") else None
            base = base or f"{rid}-{i + 1:02d}"
            for j, (_, it, _) in enumerate(g):
                code = (it.get("code") if rid.startswith("my-") else None) or (base if len(g) == 1 else f"{base}-{j + 1}")
                tpl = template(rid, it)
                it["anno"] = {**{k: it[k] for k in ("brief", "notes") if k in it}, "code": code, "group": base, "line1": line_one(it), "line2": tpl, "line2_template": tpl, "line2_source": TEMPLATE_SOURCE}
                by_key.setdefault((rid, it.get("object_id"), it.get("item")), it)
    for iss in result.get("issues", []):
        for m in iss.get("members") or []:
            src = by_key.get((iss["rule_id"], m.get("object_id"), m.get("item")))
            if src:
                m["anno"] = dict(src["anno"])
                if src.get("suggestion"):
                    m["suggestion"] = src["suggestion"]
        if (iss.get("count") or 1) == 1 and iss.get("members"):
            if iss["members"][0].get("anno"):
                iss["anno"] = dict(iss["members"][0]["anno"])
    return result


def number_my_rule_items(section):
    """与结果页编号口径一致，按规则及项顺序给可展示的检查项编号。"""
    items = [it for rule in section["rules"] for it in rule["items"] if it["status"] in STATUSES]
    if all(it.get("code") for it in items):
        return
    for i, it in enumerate(items, 1):
        it["code"] = f"M-{i:02d}"
    attach_annotations({"my_rules": section})


def annotated_items(result):
    """全部带批注的检查项：[(规则编号, 规则名, 检查项)]，顺序与编号一致。"""
    out = []
    for rid, r in _rule_blocks(result):
        for it in r.get("items", []):
            if it.get("anno"):
                out.append((rid, r.get("name", ""), it))
    return out


def scheme_marks(scheme):
    """虚线建议 → 定位图标注（复用定位图的折线与文字）。"""
    out = []
    for e in scheme.get("entities") or []:
        if e["kind"] == "dim":
            out.append({"route": e["pts"], "label": e["text"], "at": e["at"]})
        else:
            out.append({"route": e["pts"]})
    return out
