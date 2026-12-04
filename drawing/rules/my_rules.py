"""我的规则的确定性格式校验与执行入口（阶段 7）。不调用模型。"""
import copy
import hashlib
import math
import re
import unicodedata

CATALOG = {
    "room": {"area_m2": ("m²", "R8"), "short_side_m": ("m", "R9")},
    "door": {"width_mm": ("mm", "R4")},
    "unit": {"unit_area_m2": ("m²", "R10"), "has_category": ("个", "R10")},
    "floor": {"storey_height_m": ("m", "R1")},
    "stair": {"flight_width_m": ("m", "R6"), "tread_mm": ("mm", "R5"), "riser_mm": ("mm", "R5")},
}
UNAVAILABLE = "图纸自查暂无该项数据，无法制定规则"
WHEN = {"building_type", "urban", "project", "stair_type", "building_height_m", "storeys"}
METRIC_LABELS = {"area_m2": "使用面积", "short_side_m": "短边净宽", "width_mm": "门宽", "unit_area_m2": "套内使用面积", "has_category": "房间组成", "storey_height_m": "层高", "flight_width_m": "梯段净宽", "tread_mm": "踏步宽", "riser_mm": "踢面高"}
NUM = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万点]+)(?![\d.])")
UNITS = {"mm": ("length", .001), "毫米": ("length", .001), "m": ("length", 1), "米": ("length", 1),
         "m²": ("area", 1), "m2": ("area", 1), "㎡": ("area", 1), "平方米": ("area", 1), "个": ("count", 1)}
SCOPE_STAIR_TYPES = {"公共楼梯": "公共", "套内楼梯": "套内"}
SCOPE_DOOR_USES = re.compile(r"公共出入口外门|公共出入口|入户门|户门|外门")
SCOPE_CONDITIONS = (
    ("building_height_m", re.compile(r"建筑高度\s*(?:不[大小]于|[大小]于|不超过|超过)?\s*\d+(?:\.\d+)?\s*(?:m|米)"), "建筑高度范围"),
    ("storeys", re.compile(r"(?:建筑)?层数\s*(?:不[大小]于|[大小]于|不超过|超过)?\s*\d+\s*层?|[一二两三四五六七八九十\d]+层(?:及)?(?:以上|以下)"), "层数范围"),
    ("project", re.compile(r"(?:新建|改造)(?:住宅|建筑|工程|项目)|(?:住宅|建筑)改造"), "新建 / 改造类型"),
    ("urban", re.compile(r"(?:非)?城镇(?:住宅|居住建筑|建筑|地区)"), "城镇条件"),
)
SCOPE_BOUNDARY = re.compile(r"[。；;！？!?\n]|(?<!\d)\.|\.(?!\d)")


def snapshot(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _category(room, info, overrides):
    """保留目录的 16 类；官方 R8 的四类名称仅作别名，不丢失其他类别。"""
    cat = info.get("plan_cat") or (overrides.get(room.get("object_id")) or {}).get("category") or info.get("cat") or room.get("category")
    return "起居室/客厅" if cat == "起居室" else cat


def number(s):
    try:
        return float(s)
    except ValueError:
        digits = dict(zip("零〇一二两三四五六七八九", [0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9]))
        left, _, right = s.partition("点")
        total = part = cur = 0
        for c in left:
            if c in digits:
                cur = digits[c]
            elif c == "万":
                total += (part + cur) * 10000
                part = cur = 0
            else:
                part += (cur or 1) * {"十": 10, "百": 100, "千": 1000}[c]
                cur = 0
        return total + part + cur + (float("0." + "".join(str(digits[c]) for c in right)) if right else 0)


def _limit_matches(text, spec, metric, val, unit):
    norm = unicodedata.normalize("NFKC", "\n".join(line for line in text.splitlines() if "|" not in line)).replace("m2", "m²")
    # 多级条文号整段移除，不能把其中一段误当成限值。
    norm = re.sub(r"(?<!\d)\d+(?:\.\d+){2,}(?!\d)", "", norm)
    matches = []
    if spec and metric != "has_category" and type(val) in (int, float) and unit in UNITS:
        for m in NUM.finditer(norm):
            tail = norm[m.end():].lstrip()
            u = next((u for u in sorted(UNITS, key=len, reverse=True) if tail.startswith(u)), None)
            if u and UNITS[u][0] == UNITS[unit][0] and math.isclose(number(m.group()) * UNITS[u][1], val * UNITS[unit][1], abs_tol=1e-9):
                matches.append(m)
    elif metric == "has_category" and isinstance(val, str):
        matches = list(re.finditer(re.escape(val), norm))
    return norm, matches


def _scope_warnings(obj, when, norm, matches):
    if not matches:
        return []
    # 只看同句内限值前面的限定语。重复限值只提示每处都支持的条件。
    prefixes = [SCOPE_BOUNDARY.split(norm[:m.start()])[-1] for m in matches]
    sentence_ends = [SCOPE_BOUNDARY.split(norm[m.end():], maxsplit=1)[0] for m in matches]
    warnings = []
    if obj == "stair" and "stair_type" not in when:
        for term, value in SCOPE_STAIR_TYPES.items():
            if all(term in prefix and sum(other in prefix + end for other in SCOPE_STAIR_TYPES) == 1
                   for prefix, end in zip(prefixes, sentence_ends)):
                warnings.append(f'这条条文只适用于{term}，建议在适用条件里把楼梯类型选为"{value}"')
    if obj == "door":
        uses = set(SCOPE_DOOR_USES.findall(prefixes[0]))
        if len(uses) == 1 and all(set(SCOPE_DOOR_USES.findall(prefix)) == uses
                                  and set(SCOPE_DOOR_USES.findall(prefix + end)) == uses
                                  for prefix, end in zip(prefixes, sentence_ends)):
            term = uses.pop()
            warnings.append(f"这条条文只适用于{term}，当前规则按门两侧类别筛选，可能查到其他门，建议补充筛选或核对结果")
    for key, pattern, label in SCOPE_CONDITIONS:
        hit = pattern.search(prefixes[0])
        if key not in when and hit and all(hit.group() in pattern.findall(prefix) for prefix in prefixes):
            warnings.append(f"这条条文有「{hit.group()}」的适用条件，建议在适用条件里补充{label}")
    return warnings


def rule_scope_warnings(rule):
    """按已存条文快照生成展示提示，不读取规范库。"""
    source = rule["source"]
    if source["type"] != "条文" or rule.get("pause_reason") == "条文已变化，请重新核对":
        return []
    obj, metric = rule["object"], rule["metric"]
    norm, matches = _limit_matches(source["text"], CATALOG[obj][metric], metric, rule["value"], rule["unit"])
    return _scope_warnings(obj, rule["when"], norm, matches)


def validate(draft, *, clause_getter=None, existing=()):
    """返回 ok、errors、reasons、warnings、rule；不相信客户端快照、状态与力度。"""
    from drawing.rules.corrections import PLAN_CATEGORIES
    r = copy.deepcopy(draft) if isinstance(draft, dict) else {}
    errors, reasons, warnings = [], [], []
    obj, metric = r.get("object"), r.get("metric")
    if not isinstance(obj, str) or not isinstance(metric, str):
        return {"ok": False, "errors": [UNAVAILABLE], "reasons": [], "warnings": [], "rule": r}
    spec = CATALOG.get(obj, {}).get(metric)
    unit = r.get("unit")
    if not isinstance(unit, str):
        unit = ""
    if not spec or unit not in UNITS:
        errors.append(UNAVAILABLE)
    elif UNITS[unit][0] != UNITS[spec[0]][0]:
        errors.append(UNAVAILABLE)
    if not isinstance(r.get("name"), str) or not r["name"].strip() or len(r["name"]) > 120:
        errors.append("请填写不超过 120 字的规则名称")
    filt = r.get("filter", {})
    allowed = {"room": {"categories"}, "door": {"sides"}, "unit": {"categories"}, "floor": {"from", "to"}, "stair": set()}
    if not isinstance(filt, dict) or set(filt) - allowed.get(obj, set()):
        errors.append(UNAVAILABLE)
        filt = {}
    elif "categories" in filt and (not isinstance(filt["categories"], list) or not filt["categories"] or any(c not in PLAN_CATEGORIES for c in filt["categories"])):
        errors.append(UNAVAILABLE)
    elif "sides" in filt and (not isinstance(filt["sides"], list) or len(filt["sides"]) != 2 or any(c not in (*PLAN_CATEGORIES, "室外", "阳台/平台") for c in filt["sides"])):
        errors.append(UNAVAILABLE)
    for k in ("from", "to"):
        if k in filt and (type(filt[k]) is not int or filt[k] < 1):
            errors.append(UNAVAILABLE)
    if "from" in filt and "to" in filt and filt["from"] > filt["to"]:
        errors.append("楼层范围倒置")
    if r.get("op") not in (("含", "不含") if metric == "has_category" else ("≥", "≤", ">", "<")):
        errors.append(UNAVAILABLE)
    val = r.get("value")
    if metric == "has_category":
        if val not in PLAN_CATEGORIES:
            errors.append(UNAVAILABLE)
    elif type(val) not in (float, int) or not math.isfinite(val) or val <= 0:
        errors.append("限值必须是大于零的有限数值")
    src = r.get("source")
    text = ""
    if not isinstance(src, dict):
        errors.append("缺少来源")
    elif src.get("type") == "自定义要求":
        text = src.get("text") or ""
    elif src.get("type") == "条文":
        if not all(isinstance(src.get(k), str) and src[k].strip() for k in ("standard_code", "clause_id")):
            errors.append("请填写规范编号和条文号")
        else:
            if clause_getter is None:
                from retrieval.clause_tools import get_clause
                clause_getter = get_clause
            got = clause_getter(src["standard_code"], src["clause_id"])
            text = got.get("text") or ""
            src.update(text=text, snapshot=snapshot(text), tier=got.get("tier", "official"), doc_id=got.get("doc_id", ""))
            if got.get("standard_code"):
                src["standard_code"] = got["standard_code"]
    else:
        errors.append("来源只能是条文或自定义要求")
    if not isinstance(text, str) or not text.strip():
        errors.append("没有可核对的来源文字")
        text = ""
    norm, matches = _limit_matches(text, spec, metric, val, unit)
    if spec and metric != "has_category" and type(val) in (int, float) and unit in UNITS:
        if not matches:
            errors.append(f"数值 {val} 与原话 / 原文对不上（第一版不支持表格或图片中的数值）")
    elif metric == "has_category" and isinstance(val, str):
        if not matches:
            errors.append("房间类别与来源文字对不上")
    dirs, levels = set(), set()
    for m in matches:
        before = re.split(r"[。；;，,\n]", norm[:m.start()])[-1]
        after = norm[m.end():m.end() + 10]
        # 只采用数值前最近的比较用词，避免跨到另一个限值。
        terms = list(re.finditer(r"不宜小于|不宜低于|不宜大于|不宜超过|不应小于|不得小于|不小于|不应低于|不得低于|不应大于|不得大于|不大于|不应超过|不得超过|大于|小于|超过|至少|至多|不少于|不多于", before))
        direction = None
        if terms:
            term = terms[-1].group()
            direction = "≥" if term in ("不宜小于", "不宜低于", "不应小于", "不得小于", "不小于", "不应低于", "不得低于", "至少", "不少于") else ("≤" if term in ("不宜大于", "不宜超过", "不应大于", "不得大于", "不大于", "不应超过", "不得超过", "至多", "不多于") else ("<" if term == "小于" else ">"))
        elif re.search(r"以上|以下", after):
            direction = "≥" if "以上" in after else "≤"
        elif metric == "has_category":
            direction = "不含" if re.search(r"不应含|不得含|不得设|不含", before) else ("含" if re.search(r"应含|应设|必须含|含", before) else None)
        if direction:
            dirs.add(direction)
        # 宜优先识别，不能把“不宜”误当成强制。
        modal = list(re.finditer(r"不宜|宜|不应|应|必须|不得|严禁|可", before))
        if modal:
            levels.add("建议" if "宜" in modal[-1].group() else ("可" if modal[-1].group() == "可" else "问题"))
    if len(dirs) != 1:
        errors.append("无法唯一确定限值的比较方向，请拆分或补全来源文字")
    else:
        op = next(iter(dirs))
        if op != r.get("op"):
            reasons.append("比较方向以来源文字为准改正")
        r["op"] = op
    if levels == {"可"}:
        errors.append("只有‘可’的要求不制定规则")
    elif not levels and isinstance(src, dict) and src.get("type") == "自定义要求":
        r["level"] = "问题"
        reasons.append("原话没有'应/宜'，按'应'处理")
    elif len(levels) != 1 or "可" in levels:
        errors.append("无法唯一确定来源文字的力度")
    else:
        level = next(iter(levels))
        if r.get("level") != level:
            reasons.append("力度以来源文字为准改正")
        r["level"] = level
    when = r.get("when", {})
    uncovered = r.get("uncovered", [])
    if not isinstance(when, dict) or not isinstance(uncovered, list) or any(not isinstance(s, str) for s in uncovered):
        errors.append("适用条件格式不正确")
    else:
        for key in list(when):
            if key not in WHEN:
                uncovered.append(f"{key}: {when.pop(key)}")
        for key, value in when.items():
            if key in ("building_height_m", "storeys"):
                if not isinstance(value, dict) or not value or set(value) - {"min", "max"} or any(type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in value.values()):
                    errors.append("高度 / 层数条件必须是 min / max 数值范围")
                elif value.get("min", 0) > value.get("max", math.inf):
                    errors.append("高度 / 层数范围倒置")
            elif key == "urban" and type(value) is not bool:
                errors.append("城镇条件必须是布尔值")
            elif key == "building_type" and value != "住宅":
                errors.append("只支持住宅")
            elif key == "project" and value not in ("新建", "改造"):
                errors.append("新建 / 改造条件不正确")
            elif key == "stair_type" and value not in ("公共", "套内"):
                errors.append("楼梯类型条件不正确")
        r["when"], r["uncovered"] = when, list(dict.fromkeys(uncovered))
    r.setdefault("filter", {})
    r["status"] = "待验收"
    r["global"] = False
    if spec:
        warnings.append(f"官方规则 {spec[1]} 也在查这一项")
    warnings.extend(f"已有规则「{x['name']}」也在查这一项" for x in existing if x.get("object") == obj and x.get("metric") == metric)
    if not errors and src.get("type") == "条文":
        warnings.extend(_scope_warnings(obj, when, norm, matches))
    return {"ok": not errors, "errors": list(dict.fromkeys(errors)), "reasons": reasons, "warnings": warnings, "rule": r}


def execute(rule, analysis, premise):
    """在读图明细副本上执行，官方量法与不确定性处理由相应规则提供。"""
    from drawing.rules.common import FAIL, PASS, SUGGEST, UNKNOWN, COUNTED, Premise
    from drawing.rules.r_rooms import (_views, build_infos, _location, _cap, compare, config,
                                       effective_units, plan_state)
    from drawing.rules.r_batch2 import _r9_eval, unit_area, unit_rooms, area_line_check, unit_area_comparison
    p = premise if isinstance(premise, Premise) else Premise(**premise)
    obj, metric = rule["object"], rule["metric"]
    limit = rule["value"]
    canonical = CATALOG[obj][metric][0]
    if metric != "has_category":
        limit = limit * UNITS[rule["unit"]][1] / UNITS[canonical][1]
    filt = rule.get("filter") or {}
    items = []
    user = analysis.get("user") or {}
    uc = user.get("confirm") or {}
    uobj, cr = user.get("objects") or {}, user.get("check_rules") or {}
    unknown_conditions = []
    condition_names = {"building_type": "建筑类型", "urban": "城乡类别", "project": "工程类型",
                       "stair_type": "楼梯类型", "building_height_m": "建筑高度", "storeys": "层数"}
    from drawing.rules.r_levels import top_floor, user_building
    facts = {**p.__dict__, "storeys": top_floor(analysis.get("levels") or {}, user_building(analysis))[0]}
    if user_building(analysis).get("building_height_m") is not None:
        facts["building_height_m"] = user_building(analysis)["building_height_m"]
    for key, expected in (rule.get("when") or {}).items():
        actual = facts.get(key)
        if actual is None or actual == "不确定":
            unknown_conditions.append(condition_names[key])
        elif isinstance(expected, dict):
            if ("min" in expected and actual < expected["min"]) or ("max" in expected and actual > expected["max"]):
                return _result(rule, [])
        elif actual != expected:
            return _result(rule, [])

    def emit(oid, value, loc, *, reasons=(), notes=(), finding=None, status=None):
        if value is None:
            st, brief = UNKNOWN, "未读到可用数值"
        else:
            op = rule["op"]
            good = {"≥": lambda: value >= limit, "≤": lambda: value <= limit,
                    ">": lambda: value > limit, "<": lambda: value < limit,
                    "含": lambda: bool(value), "不含": lambda: not value}[op]()
            st = status or (PASS if good else rule["level"])
            brief = f"{METRIC_LABELS[metric]} {value:g} {canonical}，要求 {op} {limit:g} {canonical}" if metric != "has_category" else f"{'含' if value else '不含'}{limit}，要求{op}{limit}"
        reasons = [reason for reason in reasons if reason]
        if unknown_conditions:
            reasons.append("适用条件中的" + "、".join(unknown_conditions) + "未确定")
        if rule.get("uncovered"):
            reasons.append("尚未检查的适用条件：" + "、".join(rule["uncovered"]) + "，需核对")
        if reasons:
            st = UNKNOWN
        if st in (FAIL, SUGGEST) and rule.get("status") != "已验收":
            st = UNKNOWN
            reasons.append("规则待验收，结论最多为需核对")
            finding = None
        if st == UNKNOWN:
            details = list(dict.fromkeys([*reasons, *([finding] if finding and finding != brief else [])]))
            finding = "；".join([brief, *details])
        items.append({"item": rule["name"], "status": st, "finding": finding or brief, "measured_value": value,
                      "brief": brief, "notes": list(notes), "object_id": f"my-{rule['rule_id']}-{oid}",
                      "location": loc or {}, "figures": [], "my_rule_id": rule["rule_id"],
                      "my_rule_status": rule["status"], "source_label": source_label(rule), "clause": None})

    def guard_reason(guard, missing):
        if not guard:
            return missing
        if guard.get("status") == UNKNOWN:
            if metric == "flight_width_m":
                return guard["finding"]
            return guard.get("brief") or guard["finding"]
        return None

    if obj in ("room", "unit"):
        ok, why = plan_state(analysis)
        if not ok:
            emit("unavailable", None, {}, finding=why)
            return _result(rule, items)
        low = 0
        for v in _views(analysis):
            infos = build_infos(v, uobj, uc.get("rooms"), uc.get("doors"), ucheck_rules=cr)
            if obj == "room":
                for r in v["rooms"]:
                    info = infos[r["id"]]
                    cats = filt.get("categories")
                    if info["conf"] == "低":
                        low += 1
                        continue
                    if cats and _category(r, info, uobj) not in cats and not {"起居室/客厅" if c == "起居室" else c for c in info.get("cands") or []} & set(cats):
                        continue
                    reason = None
                    st, finding = None, None
                    if metric == "area_m2":
                        value = r.get("area_m2")
                        if value is not None:
                            cmp, finding = compare(value, limit, info["combined"])
                            if cmp in ("near", "combined"):
                                reason = finding
                    else:
                        value, st9, finding = _r9_eval(r, info, limit, config()["r9"]["tol_m"])
                        if st9 == UNKNOWN:
                            reason = finding
                        elif rule["op"] != "≥":
                            from drawing.rules.r_batch2 import short_side
                            if not short_side(r)[1] or info["combined"] or r.get("outlines"):
                                reason = "房间非矩形、合并或与其他空间开敞相连，短边净宽没有唯一量法"
                    # 官方可信度函数仍负责来源说明；我的规则对推测类别保守封顶。
                    if value is not None:
                        good = {"≥": value >= limit, "≤": value <= limit, ">": value > limit, "<": value < limit}[rule["op"]]
                        st, finding = _cap(PASS if good else rule["level"], finding or "未读到数值", info)
                        if info.get("ai_only"):
                            from drawing.rules.r_rooms import over_candidates, ai_only_finding
                            comb, desc = over_candidates(info["cands"], lambda c: st if not cats or ("起居室/客厅" if c == "起居室" else c) in cats else None)
                            st, finding = ai_only_finding(st, finding, comb, desc, info)
                    from drawing.rules.brief import room_notes
                    emit(r["object_id"], value, _location(v, r), reasons=[reason],
                         finding=finding if st == UNKNOWN or not reason else None, status=st, notes=room_notes(info, st))
            else:
                units = effective_units(v, uobj, uc.get("rooms"), uc.get("doors"), ucheck_rules=cr)
                groups = {u["id"]: unit_rooms(v, infos, u["id"]) for u in units}
                conflicts = area_line_check(v, groups)
                for u in units:
                    rooms = groups[u["id"]]
                    cats = {_category(r, infos[r["id"]], uobj) for r in rooms}
                    category_uncertain = any(infos[r["id"]]["conf"] != "高" for r in rooms)
                    if filt.get("categories") and not set(filt["categories"]) & cats and not category_uncertain:
                        continue
                    reasons = [
                        "户归组不可靠" if not (u.get("reliable") or any(infos[r["id"]]["unit_user"] for r in rooms)) else None,
                        conflicts.get(u["id"]),
                        "套型跨层，无法可靠确定全套范围" if len(u.get("floors") or []) > 1 or u.get("cross_floor") else None,
                        "套内房间类别未可靠确认" if category_uncertain else None,
                        "套内楼梯或入户门接楼梯，需核对套型范围"
                        if p.stair_type == "套内" or any("楼梯" in str(e.get("to") or "") for e in u.get("entry_doors", [])) else None,
                    ]
                    value = bool(limit in cats)
                    if metric == "unit_area_m2":
                        value, excluded = unit_area(rooms, infos)
                        cmp, why = unit_area_comparison(value, limit, rooms, excluded)
                        if cmp in ("near", "combined"):
                            reasons.append(why)
                    loc = {"view": v["title"], "floors": v.get("floors") or [], "rooms": u["id"], "text": " / ".join(x for x in (v["title"], u["id"]) if x)}
                    if rooms:
                        from shapely.geometry import Polygon
                        from shapely.ops import unary_union
                        center = unary_union([Polygon(r["outline"]).buffer(0) for r in rooms]).centroid
                        loc.update(x=round(center.x), y=round(center.y))
                    emit(u.get("object_id") or f"unit-{v['index']}-{u['id']}", value if rooms else None, loc, reasons=reasons)
        if obj == "room" and low:
            emit("R9-uncertain" if metric == "short_side_m" else "R8-uncertain", None, {}, finding=f"{low} 间房间类别不确定，未检查")
    else:
        # 原有规则的对象筛选、不自洽与来源核对作统一安全门；限值另由比较器执行。
        from drawing.rules.r_doors import run_r4
        from drawing.rules.r_levels import run_r1
        from drawing.rules.r_stairs import run_r5, run_r6, user_stairs, measurable_runs
        measurements = {}
        official = run_r1(analysis, p, measurements=measurements) if obj == "floor" else {"door": run_r4, "stair": run_r6 if metric == "flight_width_m" else run_r5}[obj](analysis, p)
        guards = {i.get("object_id"): i for i in official["items"]}
        if obj == "door":
            from drawing.rules.r_doors import opening_mismatch, plan_doors
            pdoors = plan_doors(analysis)
            for d in (analysis.get("doors") or {}).get("doors", []):
                oid = d.get("object_id")
                guard = guards.get(oid, {})
                pd = pdoors.get(oid) or {}
                sides = [(s.get("category") or (s.get("room") if s.get("room") in ("室外", "阳台/平台", "柜体") else None)) for s in (pd.get("sides") or [])] if isinstance(pd.get("sides"), list) else []
                sides_known = len(sides) == 2 and all(sides) and all(s.get("confidence") == "高" for s in pd.get("sides", []))
                if filt.get("sides") and sides_known and sorted(sides) != sorted(filt["sides"]):
                    if not (uc.get("rooms") or uc.get("doors")):
                        continue
                small = opening_mismatch(d)
                value = small if small is not None else d.get("width_mm")
                emit(oid, value, d.get("location"), reasons=[
                         guard_reason(guard, "未能按门对象核对宽度"),
                         "门两侧类别未可靠确认" if not sides_known else None,
                         "门块宽度与墙洞宽度不一致" if small is not None else None],
                     notes=guard.get("notes") or ["按门块宽度", "未扣门框门扇"])
        elif obj == "floor":
            # 量值直接由 R1 量取分支提供，不从已舍入的展示文字反推。
            for oid, guard in guards.items():
                if oid and oid.startswith("floor-") and oid not in measurements:
                    measurements[oid] = (None, guard.get("location") or {})
            for oid, (value, loc) in measurements.items():
                it = guards.get(oid) or {}
                floor = loc.get("floors") or []
                if floor and (floor[0] < filt.get("from", 1) or floor[0] > filt.get("to", math.inf)):
                    continue
                emit(oid, value, loc, reasons=[guard_reason(it, None), "楼层未确定" if filt and not floor else None],
                     notes=it.get("notes") or [])
        else:
            stairs = user_stairs(analysis)
            if metric == "flight_width_m":
                from drawing.rules.common import R6_MARGIN_MM
                for s in stairs:
                    if s.get("service") or s.get("view_type") not in ("平面", ""):
                        continue
                    runs = measurable_runs(s, "width_mm")
                    guard = guards.get(s.get("object_id"), {})
                    value = (min(r["width_mm"] for r in runs) - R6_MARGIN_MM) / 1000 if runs else None
                    emit(s["object_id"], value, s.get("location"),
                         reasons=[guard_reason(guard, "未能按梯段核对净宽")],
                         notes=["量至墙线与踏步线", "未扣装饰层与扶手"])
            else:
                role = "踏步宽" if metric == "tread_mm" else "踢面高"
                measured_stairs = set()
                for d in (analysis.get("stairs") or {}).get("step_dims", []):
                    if d.get("service") or not d.get("usable_view") or d.get("role") not in (role, "区分不了"):
                        continue
                    oid = d.get("object_id")
                    guard = guards.get(oid, {})
                    if d.get("stair") is not None:
                        measured_stairs.add(d["stair"])
                    emit(oid, d.get("size_mm") if d.get("role") == role else None, d.get("location"), reasons=[
                        guard_reason(guard, "未能按楼梯标注核对尺寸"),
                        "楼梯尺寸标注自身不一致" if not d.get("consistent") else None,
                    ])
                if metric == "riser_mm":
                    for index, s in enumerate(stairs):
                        if not s.get("service") and s.get("view_type") == "平面" and index not in measured_stairs:
                            emit(s["object_id"], None, s.get("location"), finding="未读到踢面高度标注")
                if metric == "tread_mm":
                    for s in stairs:
                        if s.get("service") or s.get("dims") or s.get("view_type") != "平面":
                            continue
                        good = [r for r in measurable_runs(s, "tread_mm") if r["lines"] >= 5 and r.get("equal")]
                        guard = guards.get(s.get("object_id"), {})
                        emit(s["object_id"], min(r["tread_mm"] for r in good) if good else None, s.get("location"), reasons=[
                            guard_reason(guard, "未能按楼梯图形核对尺寸"),
                            "有扇形或螺旋踏步" if s.get("fan_or_spiral") else None,
                        ], notes=["按踏步线量取"])
    if not items:
        emit("unavailable", None, {})
    incomplete = any(x.get("type") == "导出不完整" and (not x.get("affected_rules") or "全部" in x["affected_rules"] or CATALOG[obj][metric][1] in x["affected_rules"]) for x in (analysis.get("whole") or {}).get("issues", []))
    if p.building_type != "住宅" or incomplete or (analysis.get("whole") or {}).get("status") in ("格式不支持", "读取不全"):
        for it in items:
            it["status"] = UNKNOWN
            it["brief"] = it["finding"] = "图纸读取不全，无法可靠判定"
    # 沿用官方定位生成器，临时使用原对象编号以查到图元，输出时恢复稳定编号。
    from drawing.figures import attach_figures
    temporary = copy.deepcopy(items)
    for it in temporary:
        it["object_id"] = it["object_id"].removeprefix(f"my-{rule['rule_id']}-")
    attached = attach_figures({"rules": [{"id": CATALOG[obj][metric][1], "items": temporary}]}, analysis)
    for it, located in zip(items, attached["rules"][0]["items"]):
        it["figures"] = located.get("figures") or []
    return _result(rule, items)


def source_label(rule):
    s = rule["source"]
    return f"{s['standard_code']} 第 {s['clause_id']} 条" if s["type"] == "条文" else "自定义要求"


def _result(rule, items):
    from drawing.rules.common import COUNTED
    return {"rule_id": rule["rule_id"], "name": rule["name"], "status": rule["status"], "source_label": source_label(rule),
            "items": items, "counts": {s: sum(i["status"] == s for i in items) for s in COUNTED}}
