# -*- coding: utf-8 -*-
"""重新检查的修正项（规则文档第八部分，10/21 产品决定）。

可修正的只有输入信息：
- premise：stair_type（套内 / 公共 / 不确定）、project（新建 / 改造）、urban（是否城镇住宅）；
- building：storeys（地上层数）、storey_heights（{层号: 层高 m}）、floor_elevs（{层号: 楼面标高 m}）、building_height_m、
  top_entry_elev_m（最高入户层楼面标高）、outdoor_elev_m（室外地坪标高）、elevator_units（每个单元的电梯台数列表）；
- objects：按 object_id 指定对象属性——门 category；楼梯 kind（公共 / 套内 / 检修）与 one_side_open（是否一侧临空）；
  电梯组 count；说明语句 value_m（R2 栏杆高度）、handrail_m、horizontal_m（R3）；
  房间（平面模型，R8 / R11，10/29）category（卧室 / 起居室 / 厨房 / 卫生间 / 其他）、fixtures（卫生间洁具配置，便器 / 洗浴器 / 洗面器 / 洗衣机）、
  unit（所属户编号，同一视图内）、living_bedroom（是否兼起居）；前室（R14，V0.3.1）fire_elevator（该电梯是否为消防电梯）。房间面积与限值不能修正。
不能修改规则限值、不能直接改判结论：出现其他字段一律拒绝。
修正后的读图结果放在 analysis["user"]，规则代码据此取值，受影响的检查项注明"依据用户提供的信息"。
"""
import copy
import json
from pathlib import Path

from drawing.rules.r_doors import CHECKED as DOOR_CATEGORIES

USER_NOTE = "依据用户提供的信息"
PLAN_CATEGORIES = tuple(json.loads((Path(__file__).resolve().parents[1] / "plan" / "ai" / "config.json").read_text(encoding="utf-8"))["categories"])
ROOM_CATEGORY_ALIASES = {"起居室": "起居室/客厅"}
EVAC_ROOM_CATEGORIES = frozenset(("楼梯间", "电梯井", "电梯前室", "公共走道"))
EVAC_EGRESS_CATEGORIES = frozenset(("楼梯间", "电梯井", "电梯前室", "公共走道", "前室", "合用前室", "消防电梯前室", "电梯厅", "门厅", "未命名公共区域"))
SPECIAL_DOOR_SIDES = ("室外", "阳台/平台", "柜体")
DOOR_SIDE_ALIASES = {"阳台 / 平台": "阳台/平台"}
ADJACENT_MAX_DIST_MM = 800.0
PREMISE_FIELDS = {"stair_type": ("套内", "公共", "不确定"), "project": ("新建", "改造"), "urban": (True, False)}
BUILDING_FIELDS = ("storeys", "storey_heights", "floor_elevs", "building_height_m", "top_entry_elev_m", "outdoor_elev_m",
                   "elevator_units")
OBJECT_FIELDS = {"door": ("category",), "stair": ("kind", "one_side_open"), "elev": ("count",),
                 "note": ("value_m", "handrail_m", "horizontal_m"), "room": ("category", "fixtures", "unit", "living_bedroom", "fire_elevator")}
FORBIDDEN_HINT = "只能修正输入信息（前提、建筑信息、对象属性），不能修改限值或直接改判结论"
LABELS = {"stair_type": "楼梯类型", "project": "新建/改造", "urban": "是否城镇住宅", "storeys": "地上层数",
          "storey_heights": "层高", "floor_elevs": "楼面标高", "building_height_m": "建筑高度", "top_entry_elev_m": "最高入户层楼面标高",
          "outdoor_elev_m": "室外地坪标高", "elevator_units": "各单元电梯台数", "category": "门的类别", "kind": "楼梯类别",
          "one_side_open": "是否一侧临空", "count": "电梯台数", "value_m": "栏杆高度", "handrail_m": "扶手高度", "horizontal_m": "水平段栏杆高度",
          "fixtures": "卫生间洁具配置", "unit": "所属户", "living_bedroom": "是否兼起居", "fire_elevator": "该电梯是否为消防电梯"}


class CorrectionError(ValueError):
    def __init__(self, errors):
        super().__init__("；".join(errors))
        self.errors = errors


def _num(v, lo, hi, what):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise CorrectionError([f"{what}应为数字"])
    if not (lo <= x <= hi):
        raise CorrectionError([f"{what} {x:g} 超出合理范围 {lo:g}–{hi:g}"])
    return x


def _floor_map(v, lo, hi, what):
    if not isinstance(v, dict) or not v:
        raise CorrectionError([f"{what}应为 {{层号: 数值}}"])
    out = {}
    for k, x in v.items():
        try:
            f = int(k)
        except (TypeError, ValueError):
            raise CorrectionError([f"{what}的层号 {k} 不是整数"])
        out[str(f)] = _num(x, lo, hi, f"{f} 层{what}")
    return out


def object_index(analysis):
    """object_id → (类别, 对象)。"""
    idx = {}
    for d in (analysis.get("doors") or {}).get("doors", []):
        idx[d["object_id"]] = ("door", d)
    for s in (analysis.get("stairs") or {}).get("stairs", []):
        idx[s["object_id"]] = ("stair", s)
    for r in analysis.get("rails", []):
        idx[r["object_id"]] = ("note", r)
    for row in (analysis.get("elevators") or {}).get("by_view", []):
        for g in row.get("groups", []):
            idx[g["object_id"]] = ("elev", g)
    for v in (analysis.get("plan") or {}).get("views", []):
        for r in v.get("rooms", []):
            idx[r["object_id"]] = ("room", {**r, "_view": v["title"], "_units": [u["id"] for u in v.get("units", [])]})
    for v in (analysis.get("egress") or {}).get("views", []):
        for x in v.get("antechambers") or []:
            if x.get("object_id") in idx:
                idx[x["object_id"]][1]["_fire_elevator"] = x.get("fire_elevator")
                idx[x["object_id"]][1]["_antechamber"] = True
    return idx


def validate(corr, analysis):
    """检查修正项，返回规范化后的修正项；不合规抛 CorrectionError（含全部原因）。"""
    if not isinstance(corr, dict):
        raise CorrectionError(["修正项应为对象"])
    errors = []
    extra = set(corr) - {"premise", "building", "objects"}
    if extra:
        errors.append(f"不支持的修正内容：{'、'.join(sorted(extra))}。{FORBIDDEN_HINT}")
    out = {"premise": {}, "building": {}, "objects": {}}
    for k, v in (corr.get("premise") or {}).items():
        if k not in PREMISE_FIELDS:
            errors.append(f"前提中不能修改 {k}。{FORBIDDEN_HINT}")
        elif k == "urban":
            out["premise"][k] = v if isinstance(v, bool) else str(v) in ("是", "true", "1", "True")
        elif v not in PREMISE_FIELDS[k]:
            errors.append(f"{LABELS[k]}只能是 {' / '.join(map(str, PREMISE_FIELDS[k]))}")
        else:
            out["premise"][k] = v
    b = corr.get("building") or {}
    for k, v in b.items():
        try:
            if k not in BUILDING_FIELDS:
                errors.append(f"建筑信息中不能修改 {k}。{FORBIDDEN_HINT}")
            elif k == "storeys":
                out["building"][k] = int(_num(v, 1, 200, "地上层数"))
            elif k == "storey_heights":
                out["building"][k] = _floor_map(v, 1.5, 10.0, "层高")
            elif k == "floor_elevs":
                out["building"][k] = _floor_map(v, -30.0, 600.0, "楼面标高")
            elif k == "building_height_m":
                out["building"][k] = _num(v, 1, 600, "建筑高度")
            elif k == "top_entry_elev_m":
                out["building"][k] = _num(v, -10, 600, "最高入户层楼面标高")
            elif k == "outdoor_elev_m":
                out["building"][k] = _num(v, -5, 5, "室外地坪标高")
            elif k == "elevator_units":
                if not isinstance(v, list) or not v:
                    raise CorrectionError(["各单元电梯台数应为列表，如 [2, 2]"])
                out["building"][k] = [int(_num(x, 0, 20, "电梯台数")) for x in v]
        except CorrectionError as e:
            errors += e.errors
    idx = object_index(analysis)
    for o in corr.get("objects") or []:
        if not isinstance(o, dict) or "object_id" not in o:
            errors.append("对象修正须带 object_id")
            continue
        oid = o["object_id"]
        if str(oid).startswith("r14-room-"):       # R14 检查项的编号：对应的房间
            oid = oid[len("r14-"):]
        if oid not in idx:
            errors.append(f"没有编号为 {oid} 的对象")
            continue
        kind = idx[oid][0]
        fields = {k: v for k, v in o.items() if k != "object_id"}
        bad = set(fields) - set(OBJECT_FIELDS[kind])
        if bad:
            errors.append(f"对象 {oid}（{kind}）不能修改 {'、'.join(sorted(bad))}。{FORBIDDEN_HINT}")
            continue
        rec = {}
        try:
            for k, v in fields.items():
                if kind == "room":
                    rec[k] = _room_value(k, v, idx[oid][1])
                elif k == "category":
                    if v not in DOOR_CATEGORIES + ("不检查",):
                        raise CorrectionError([f"门的类别只能是 {' / '.join(DOOR_CATEGORIES)} / 不检查"])
                    rec[k] = v
                elif k == "kind":
                    if v not in ("公共", "套内", "检修"):
                        raise CorrectionError(["楼梯类别只能是 公共 / 套内 / 检修"])
                    rec[k] = v
                elif k == "one_side_open":
                    rec[k] = bool(v) if isinstance(v, bool) else str(v) in ("是", "true", "1", "True")
                elif k == "count":
                    rec[k] = int(_num(v, 0, 20, "电梯台数"))
                else:
                    rec[k] = _num(v, 0.3, 3.0, LABELS[k])
        except CorrectionError as e:
            errors += e.errors
            continue
        if rec:
            out["objects"].setdefault(oid, {}).update(rec)
    if errors:
        raise CorrectionError(errors)
    return out


def _room_value(k, v, room):
    from drawing.rules.r_rooms import FIXTURES, USER_CATEGORIES
    if k == "fire_elevator" and not room.get("_antechamber"):
        raise CorrectionError(["只有前室可以说明该电梯是否为消防电梯"])
    if k == "category":
        if v not in USER_CATEGORIES and v not in PLAN_CATEGORIES:
            raise CorrectionError([f"房间类别只能是 {' / '.join(PLAN_CATEGORIES)}"])
        return "起居室" if v == "起居室/客厅" else v
    if k == "fixtures":
        vals = v if isinstance(v, list) else [x for x in str(v).replace("，", "、").replace(",", "、").split("、") if x]
        bad = [x for x in vals if x not in FIXTURES]
        if bad:
            raise CorrectionError([f"洁具只能是 {' / '.join(FIXTURES)}（不认识：{'、'.join(map(str, bad))}）"])
        return sorted(set(vals), key=FIXTURES.index)
    if k == "unit":
        if v not in room["_units"]:
            raise CorrectionError([f"所属户只能是该平面中识别出的户：{' / '.join(room['_units']) or '（没有识别出户）'}"])
        return v
    return bool(v) if isinstance(v, bool) else str(v) in ("是", "true", "1", "True")


def merge(old, new):
    """累计修正：后一次覆盖前一次的同名字段；保留已有的阶段 3 确认项（confirm）。"""
    m = copy.deepcopy(old) if old else {"premise": {}, "building": {}, "objects": {}}
    m.setdefault("premise", {})
    m.setdefault("building", {})
    m.setdefault("objects", {})
    for sec in ("premise", "building"):
        for k, v in (new.get(sec) or {}).items():
            if isinstance(v, dict) and isinstance(m[sec].get(k), dict):
                m[sec][k] = {**m[sec][k], **v}
            else:
                m[sec][k] = v
    for oid, rec in (new.get("objects") or {}).items():
        m["objects"].setdefault(oid, {}).update(rec)
    if "confirm" in new:
        m["confirm"] = copy.deepcopy(new["confirm"])
    if "check_rules" in new:
        m["check_rules"] = copy.deepcopy(new["check_rules"])
    return m


def _orig_building(analysis, k, base_premise=None):
    lv = analysis.get("levels") or {}
    if k == "building_height_m" and (base_premise or {}).get("building_height_m") is not None:
        return base_premise["building_height_m"]        # 上传时填写的建筑高度（V0.3）
    if k == "storeys":
        t = lv.get("top_floor") or {}
        return max([x for x in (t.get("plan"), t.get("table")) if x], default=None) or (t.get("text") or [None])[0]
    if k == "storey_heights":
        return {str(h["floor"]): h["height_m"] for h in lv.get("storey_heights_by_elev", [])}
    if k == "floor_elevs":
        return {k2: v["elev"] for k2, v in (lv.get("floors") or {}).items()}
    if k == "building_height_m":
        hs = [x["value_m"] for x in lv.get("height_text", []) if x.get("value_m")]
        return hs[0] if hs else None
    if k == "outdoor_elev_m":
        return (lv.get("outdoor") or {}).get("outdoor_elev")
    if k == "elevator_units":
        rows = [r for r in (analysis.get("elevators") or {}).get("by_view", []) if r.get("groups")]
        return [g["count"] for g in rows[0]["groups"]] if rows else None
    return None


def changes(analysis, merged, base_premise):
    """修正项列表：[{section, field, label, object_id, object?, location?, original, corrected, text}]（原识别值 → 修正值；text 为显示文字）。"""
    out = []
    for k, v in merged.get("premise", {}).items():
        out.append({"section": "premise", "field": k, "label": LABELS[k], "object_id": None,
                    "original": base_premise.get(k), "corrected": v})
    for k, v in merged.get("building", {}).items():
        orig = _orig_building(analysis, k, base_premise)
        if isinstance(v, dict) and isinstance(orig, dict):      # 按楼层的字段：只列被修正的楼层
            orig = {f: orig.get(f) for f in v}
        out.append({"section": "building", "field": k, "label": LABELS[k], "object_id": None,
                    "original": orig, "corrected": v})
    idx = object_index(analysis)
    for oid, rec in merged.get("objects", {}).items():
        kind, obj = idx[oid]
        for k, v in rec.items():
            if kind == "room":
                from drawing.rules.r_rooms import CATEGORY, detect_fixtures
                loc = {"view": obj["_view"], "rooms": f"{obj.get('name') or '未识别房间'}（{obj['id']}）"}
                orig = {"category": CATEGORY.get(obj.get("category"), obj.get("category")),
                        "fixtures": [x for x in ("便器", "洗浴器", "洗面器", "洗衣机") if x in detect_fixtures(obj)],
                        "unit": obj.get("unit"), "living_bedroom": None, "fire_elevator": obj.get("_fire_elevator")}.get(k)
                out.append({"section": "objects", "field": k, "label": "房间类别" if k == "category" else LABELS[k], "object_id": oid,
                            "object": f"{obj['_view']} / {loc['rooms']}", "location": loc, "original": orig, "corrected": v})
                continue
            if kind == "door" and k == "category":
                from drawing.rules.r_doors import door_categories
                cats = sorted(door_categories(obj, base_premise.get("stair_type", "不确定")))
                out.append({"section": "objects", "field": k, "label": LABELS[k], "object_id": oid,
                            "object": (obj.get("location") or {}).get("text", ""), "location": obj.get("location") or {},
                            "original": "、".join(cats) if len(cats) > 1 else (cats[0] if cats else None), "corrected": v})
                continue
            orig = {"category": None, "kind": ("检修" if obj.get("service") else "按前提"), "one_side_open": None,
                    "count": obj.get("count"), "value_m": next((h["value_m"] for h in obj.get("heights", [])), None),
                    "handrail_m": obj.get("handrail_m"), "horizontal_m": obj.get("horizontal_m")}.get(k)
            out.append({"section": "objects", "field": k, "label": LABELS[k], "object_id": oid,
                        "object": (obj.get("location") or {}).get("text", ""), "location": obj.get("location") or {}, "original": orig, "corrected": v})
    for c in out:
        c["text"] = change_text(c)           # 显示文字（与助手复述一致）
    return out


# ---------------- 修正项的显示文字（10/22：result.corrections[].text 与助手复述共用） ----------------
CHANGE_LABELS = {"category": "门类别", "kind": "楼梯类别", "storey_heights": "层高", "floor_elevs": "楼面标高"}
M_FIELDS = ("building_height_m", "top_entry_elev_m", "outdoor_elev_m", "value_m", "handrail_m", "horizontal_m",
            "storey_heights", "floor_elevs")


def fmt_m(v):
    """长度值：两位小数带单位；读不到为"未识别"（不带单位）。"""
    return "未识别" if v is None else f"{float(v):.2f} m"


def fmt_val(field, v):
    if v is None:
        return "未识别"
    if field in M_FIELDS and isinstance(v, (int, float)) and not isinstance(v, bool):
        return fmt_m(v)
    if v is True:
        return "是"
    if v is False:
        return "否"
    if field == "storeys":
        return f"{v} 层"
    if field == "count":
        return f"{v} 台"
    if field == "elevator_units" and isinstance(v, list):
        return "、".join(f"{x} 台" for x in v)
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def short_loc(loc, fallback=""):
    """对象的简短位置："JZ-102 二层平面图 / 厨房 ↔ 起居室"。"""
    loc = loc or {}
    head = " ".join(x for x in (loc.get("sheet_no"), loc.get("view") or loc.get("sheet")) if x)
    parts = [x for x in (head, loc.get("rooms"), loc.get("axis")) if x]
    return " / ".join(parts) or fallback


def change_text(c):
    """一条修正项的显示文字，如"2 层层高：2.90 m → 3.00 m""建筑高度：未识别 → 88.10 m"
    "门类别（JZ-102 二层平面图 / 厨房 ↔ 起居室）：厨房门 → 卫生间门"；按楼层的字段多层时以"；"分隔。"""
    f = c["field"]
    label = c["label"] if c["label"] == "房间类别" else CHANGE_LABELS.get(f, c["label"])
    if isinstance(c["corrected"], dict):
        orig = c["original"] if isinstance(c["original"], dict) else {}
        return "；".join(f"{fl} 层{label}：{fmt_val(f, orig.get(fl))} → {fmt_val(f, v)}"
                        for fl, v in sorted(c["corrected"].items(), key=lambda kv: int(kv[0])))
    if c.get("object_id"):
        label += f"（{short_loc(c.get('location'), c.get('object') or '图中对象')}）"
    return f"{label}：{fmt_val(f, c['original'])} → {fmt_val(f, c['corrected'])}"


def apply(analysis, merged):
    """返回带修正项的读图结果副本（analysis["user"] = merged）。原读图结果不变。"""
    a = copy.deepcopy(analysis)
    a["user"] = merged
    return a


# ---------------- 阶段 3：确认功能格局 ----------------
def normalize_room_category(v):
    """房间类别归一化：允许平面模型的 16 类及等价写法"起居室"→"起居室/客厅"。"""
    if not isinstance(v, str):
        raise CorrectionError(["房间类别应为文字"])
    vv = ROOM_CATEGORY_ALIASES.get(v, v)
    if vv not in PLAN_CATEGORIES:
        raise CorrectionError([f"房间类别只能是 {' / '.join(PLAN_CATEGORIES)}"])
    return vv


def _egress_view_map(analysis):
    by_idx, by_title = {}, {}
    for ev in (analysis.get("egress") or {}).get("views", []):
        if ev.get("index") is not None:
            by_idx[ev["index"]] = ev
        if ev.get("title"):
            by_title[ev["title"]] = ev
    return by_idx, by_title


def evacuation_ids(analysis):
    """返回分析中疏散相关的对象集合：(房间 object_id 集合, 门 object_id 集合)。
    用于：判断确认是否需要重建疏散模型、标记门卡片的依赖规则 R15。"""
    plan = analysis.get("plan") or {}
    if plan.get("status") != "完成":
        return set(), set()
    by_idx, by_title = _egress_view_map(analysis)
    evac_rooms, evac_doors = set(), set()
    for v in plan.get("views", []):
        if v.get("status") != "可处理":
            continue
        ev = by_idx.get(v.get("index")) or by_title.get(v.get("title")) or {}
        raw_sp = ev.get("spaces") or []
        esp = raw_sp if isinstance(raw_sp, dict) else {x["id"]: x.get("category") for x in raw_sp if isinstance(x, dict) and x.get("id")}
        ante_ids = {x.get("id") for x in (ev.get("antechambers") or []) if x.get("id")}
        stair_ids = {x.get("id") for x in (ev.get("stairs") or []) if x.get("id")}
        ev_doors = (
            {x.get("door") for x in (ev.get("door_swings") or []) if x.get("door")}
            | {x.get("id") for x in (ev.get("exits") or []) if x.get("id")}
            | {x.get("door") for x in (ev.get("outdoor_doors") or []) if x.get("door")}
            | {x.get("door") for x in (ev.get("unit_doors") or []) if x.get("door")}
        )
        view_ev_rids = set()
        for r in v.get("rooms", []):
            rid, oid = r.get("id"), r.get("object_id")
            if (r.get("category") in EVAC_EGRESS_CATEGORIES
                    or r.get("kind") in ("楼梯间", "电梯井")
                    or r.get("egress_category") in EVAC_EGRESS_CATEGORIES
                    or esp.get(rid) in EVAC_EGRESS_CATEGORIES
                    or rid in ante_ids
                    or rid in stair_ids):
                if rid:
                    view_ev_rids.add(rid)
                if oid:
                    evac_rooms.add(oid)
        for d in v.get("doors", []):
            did = d.get("id")
            side_rids = {sd.get("room") for sd in (d.get("sides") or []) if sd.get("room")}
            if (side_rids & view_ev_rids) or (did in ev_doors):
                if did:
                    evac_doors.add(did)
    return evac_rooms, evac_doors


def non_editable_ids(analysis):
    """阶段 3 任务 ⑤a 起开放疏散相关房间与门修改，所有房间与门均可编辑。"""
    return set(), set()


def needs_rebuild(analysis, confirm):
    """判断本次完整确认集合是否需要重建平面与疏散模型：
    1) 含疏散相关房间的类别修改或确认；
    2) 含疏散相关门的两侧或开向修改；
    3) 把任何房间改成或改离 楼梯间 / 电梯井 / 电梯前室 / 公共走道。"""
    if not confirm:
        return False
    if has_polygons(confirm):                        # 边界调整 / 切分 / 合并：面积、门两侧、户归组、疏散路线都要重算（任务 ⑤b）
        return True
    uc_rooms = confirm.get("rooms") or {}
    uc_doors = confirm.get("doors") or {}
    if not uc_rooms and not uc_doors:
        return False
    evac_rooms, evac_doors = evacuation_ids(analysis)
    for oid, rec in uc_rooms.items():
        if oid in evac_rooms:
            return True
        if rec.get("category") in EVAC_ROOM_CATEGORIES:
            return True
    for did, rec in uc_doors.items():
        if did in evac_doors:
            return True
        if any(s in evac_rooms for s in (rec.get("sides") or [])):
            return True
    return False


def confirm_with_door_rules(confirm, door_applied_map):
    """合并确认集合与生效门口径套用结果，供 needs_rebuild 与 confirm_to_overrides 使用。"""
    if not door_applied_map:
        return confirm or {}
    out = {
        "rooms": dict((confirm or {}).get("rooms") or {}),
        "doors": dict((confirm or {}).get("doors") or {}),
    }
    if (confirm or {}).get("polygons"):
        out["polygons"] = confirm["polygons"]
    for did, info in door_applied_map.items():
        if did not in out["doors"] and info.get("sides"):
            out["doors"][did] = {"sides": list(info["sides"])}
    return out


def confirm_to_overrides(analysis, confirm):
    """将 validate_confirm 规范化后的确认集合转换为 analyze(..., overrides=...) 所需的结构。"""
    uc_rooms = (confirm or {}).get("rooms") or {}
    uc_doors = (confirm or {}).get("doors") or {}
    pg_all = (confirm or {}).get("polygons") or {}
    from drawing.plan.boundary import view_specs
    specs = view_specs(analysis) if (pg_all.get("add") or pg_all.get("delete")) else {}
    views_ov = {}
    for v in (analysis.get("plan") or {}).get("views", []):
        if v.get("status") != "可处理":
            continue
        oid_to_rid = {r["object_id"]: r["id"] for r in v.get("rooms", []) if r.get("object_id")}
        v_oids = set(oid_to_rid)
        # 本视图的边界修改（任务 ⑤b）：切分出的新房间、并入第一个房间的其他房间要在确认项里换成能解析的编号
        pg, virtual, alias = {}, set(), {}
        for vid, (pv, box) in specs.items():
            if pv is v:
                for it in pg_all.get("add") or []:
                    if it["view_id"] == vid:
                        pg.setdefault("add", []).append({**it, "_view_box": box})
                virtual |= {f"{vid}-a{k}" for k in range(1, len(pg.get("add", [])) + 1)}
                pg["_view_id"] = vid
        for kind in ("adjust", "split", "merge", "delete"):
            for it in pg_all.get(kind) or []:
                first = it["object_ids"][0] if kind == "merge" else it["object_id"]
                if first not in v_oids:
                    continue
                pg.setdefault(kind, []).append(it)
                if kind == "split":
                    virtual |= {split_part_oid(it["object_id"], k) for k in range(1, len(it["split"]) + 1)}
                elif kind == "merge":
                    alias.update({o: first for o in it["object_ids"][1:]})
        v_rooms = {}
        for r in v.get("rooms", []):
            oid = r.get("object_id")
            if oid and oid in uc_rooms:
                cr = uc_rooms[oid]
                spec = {"category": cr.get("category")}
                if cr.get("name") is not None:
                    spec["name"] = cr["name"]
                if cr.get("carried_from") is not None:
                    spec["carried_from"] = cr["carried_from"]
                v_rooms[r["id"]] = spec
        for oid in sorted(virtual):
            if oid in uc_rooms:
                cr = uc_rooms[oid]
                spec = {"category": cr.get("category")}
                if cr.get("name") is not None:
                    spec["name"] = cr["name"]
                v_rooms[oid] = spec
        v_doors = {}
        for d in v.get("doors", []):
            did = d.get("id")
            if did and did in uc_doors:
                cd = uc_doors[did]
                def ref(s_):
                    s_ = alias.get(s_, s_)
                    return oid_to_rid.get(s_, s_)
                spec = {"sides": [ref(s_) for s_ in (cd.get("sides") or [])]}
                if cd.get("opens_to"):
                    spec["opens_to"] = ref(cd["opens_to"])
                if cd.get("carried_from") is not None:
                    spec["carried_from"] = cd["carried_from"]
                v_doors[did] = spec
        if pg and set(pg) == {"_view_id"}:
            pg = {}
        if v_rooms or v_doors or pg:
            ov = {"rooms": v_rooms, "doors": v_doors}
            if pg:
                ov["polygons"] = pg
            views_ov[str(v["index"])] = ov
    return {"views": views_ov} if views_ov else {}


def has_polygons(confirm):
    pg = (confirm or {}).get("polygons") or {}
    return any(pg.get(k) for k in ("adjust", "split", "merge", "add", "delete"))


def split_part_oid(orig_oid, k):
    """切分出的第 k 块房间的稳定编号（与 drawing/plan/boundary.py 一致）。"""
    return f"{orig_oid}-s{k}"


def door_adjacent_rooms(door, view_rooms):
    """按门的位置与房间轮廓判断这扇门的相邻候选：→ (相邻房间 object_id 集合, 是否可填室外/阳台/平台, 是否可填柜体)。"""
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union

    orig_refs = {sd.get("room") for sd in (door.get("sides") or []) if sd.get("room")}
    adj = set()
    polys = []
    pt = Point(float(door["x"]), float(door["y"])) if door.get("x") is not None and door.get("y") is not None else None
    spts = [Point(float(p[0]), float(p[1])) for p in (door.get("side_pts") or []) if p and len(p) >= 2]
    for r in view_rooms:
        oid, rid = r.get("object_id"), r.get("id")
        if not oid:
            continue
        if oid in orig_refs or rid in orig_refs:
            adj.add(oid)
            if r.get("outline"):
                polys.append(Polygon(r["outline"]).buffer(0))
            continue
        if r.get("outline") and pt is not None:
            poly = Polygon(r["outline"]).buffer(0)
            polys.append(poly)
            if poly.distance(pt) <= ADJACENT_MAX_DIST_MM or any(poly.distance(sp) <= 600.0 for sp in spts):
                adj.add(oid)
    has_none = any(not sd.get("room") for sd in (door.get("sides") or [])) or len(door.get("sides") or []) < 2
    allow_outdoor = "室外" in orig_refs or "阳台/平台" in orig_refs or has_none
    if not allow_outdoor and polys and pt is not None:
        try:
            allow_outdoor = not unary_union(polys).buffer(50).contains(pt.buffer(150))
        except Exception:  # noqa: BLE001
            allow_outdoor = True
    allow_cabinet = "柜体" in orig_refs or str(door.get("kind") or "").startswith("柜门") or has_none
    return adj, allow_outdoor, allow_cabinet


def validate_confirm(payload, analysis, carried=None):
    """校验阶段 3 提交的整套确认集合；返回规范化后的 {"rooms": {...}, "doors": {...}}。不合规抛 CorrectionError。"""
    if not isinstance(payload, dict):
        raise CorrectionError(["确认内容应为 JSON 对象"])
    extra = set(payload) - {"rooms", "doors", "polygons", "rules", "exclude_rules"}
    if extra:
        raise CorrectionError([f"不支持的确认字段：{'、'.join(sorted(extra))}。{FORBIDDEN_HINT}"])
    rooms_in = payload.get("rooms", [])
    doors_in = payload.get("doors", [])
    if not isinstance(rooms_in, list) or not isinstance(doors_in, list):
        raise CorrectionError(["rooms 与 doors 必须为数组"])
    plan = analysis.get("plan") or {}
    if plan.get("status") != "完成":
        raise CorrectionError(["平面模型未完成，不能提交确认"])

    room_idx = {}
    door_idx = {}
    pg_norm, vroom_of, blocked = _validate_polygons(payload.get("polygons"), plan, carried=carried, analysis=analysis)
    for v in plan.get("views", []):
        if v.get("status") != "可处理":
            continue
        vrooms = vroom_of.get(v["index"], v.get("rooms", []))
        rid_map, oid_map = {}, {}
        for r in vrooms:
            oid, rid = r.get("object_id"), r.get("id")
            if oid:
                oid_map[oid] = r
                room_idx[oid] = (v, r, vrooms)
            if rid:
                rid_map[rid] = r
        for old_oid, new_r in (blocked.get(v["index"]) or {}).get("alias", {}).items():      # 并入第一个房间的其他房间：引用它们就是引用合并后的房间
            oid_map[old_oid] = new_r
        for old_rid, new_r in (blocked.get(v["index"]) or {}).get("alias_rid", {}).items():
            rid_map[old_rid] = new_r
        for d in v.get("doors", []):
            did = d.get("id")
            if did:
                door_idx[did] = (v, d, vrooms, rid_map, oid_map)

    carried_rooms = (carried or {}).get("rooms") or {}
    carried_doors = (carried or {}).get("doors") or {}
    carried_rev = (carried or {}).get("from_revision")
    errors = []
    out_rooms, out_doors = {}, {}

    for entry in rooms_in:
        if not isinstance(entry, dict) or not entry.get("object_id"):
            errors.append("房间确认项须带 object_id")
            continue
        oid = entry["object_id"]
        bad_keys = set(entry) - {"object_id", "confirm", "category", "name", "carried"}
        if bad_keys:
            errors.append(f"房间 {oid} 不能修改 {'、'.join(sorted(bad_keys))}。{FORBIDDEN_HINT}")
            continue
        if oid in blocked.get("_gone", {}):
            errors.append(f"房间 {oid} {blocked['_gone'][oid]}，不能单独确认")
            continue
        if oid not in room_idx:
            errors.append(f"没有编号为 {oid} 的房间")
            continue
        cfm = entry.get("confirm", True)
        if not isinstance(cfm, bool):
            errors.append(f"房间 {oid} 的 confirm 应为布尔值")
            continue
        cat_raw = entry.get("category")
        cat = None
        if cat_raw is not None:
            try:
                cat = normalize_room_category(cat_raw)
            except CorrectionError as e:
                errors += [f"房间 {oid}：{m}" for m in e.errors]
                continue
        name = entry.get("name")
        if name is not None:
            if not isinstance(name, str):
                errors.append(f"房间 {oid} 的 name 应为文字")
                continue
            name = name.strip()[:40] or None
        if not cfm:
            out_rooms.pop(oid, None)
            continue
        _, r, _ = room_idx[oid]
        if cat is None and (not r.get("category") or r.get("name_status") == "需核对"):
            errors.append(f"房间 {oid} 尚未识别出类别，确认时须指定 category")
            continue
        eff_cat = cat or normalize_room_category(ROOM_CATEGORY_ALIASES.get(r.get("category"), r.get("category")))
        rec = {"confirm": True, "category": eff_cat}
        if name is not None:
            rec["name"] = name
        cr = carried_rooms.get(oid)
        if cr and eff_cat == cr.get("category") and (name is None or name == cr.get("name")):
            rec["carried"] = True
            if carried_rev is not None:
                rec["carried_from"] = carried_rev
        out_rooms[oid] = rec

    for entry in doors_in:
        if not isinstance(entry, dict) or not entry.get("object_id"):
            errors.append("门确认项须带 object_id")
            continue
        oid = entry["object_id"]
        bad_keys = set(entry) - {"object_id", "sides", "opens_to", "confirm", "carried"}
        if bad_keys:
            errors.append(f"门 {oid} 不能修改 {'、'.join(sorted(bad_keys))}。{FORBIDDEN_HINT}")
            continue
        if oid not in door_idx:
            errors.append(f"没有编号为 {oid} 的门")
            continue
        cfm = entry.get("confirm", True)
        if not isinstance(cfm, bool):
            errors.append(f"门 {oid} 的 confirm 应为布尔值")
            continue
        if not cfm:
            out_doors.pop(oid, None)
            continue
        _, d, vrooms, rid_map, oid_map = door_idx[oid]
        sides = entry.get("sides")
        if not isinstance(sides, list) or len(sides) != 2:
            errors.append(f"门 {oid} 的 sides 必须包含两个相邻房间")
            continue
        adj, allow_outdoor, allow_cabinet = door_adjacent_rooms(d, vrooms)
        resolved_sides = []
        side_err = False
        for s in sides:
            if not isinstance(s, str) or not s:
                errors.append(f"门 {oid} 的 sides 必须为非空字符串")
                side_err = True
                break
            s_norm = DOOR_SIDE_ALIASES.get(s, s)
            if s_norm == "室外":
                if not allow_outdoor:
                    errors.append(f"门 {oid} 不在建筑外侧，不能将两侧设为“室外”")
                    side_err = True
                    break
                resolved_sides.append("室外")
            elif s_norm == "阳台/平台":
                if not allow_outdoor:
                    errors.append(f"门 {oid} 不在建筑外侧，不能将两侧设为“阳台/平台”")
                    side_err = True
                    break
                resolved_sides.append("阳台/平台")
            elif s_norm == "柜体":
                if not allow_cabinet:
                    errors.append(f"门 {oid} 不是柜门或邻近未围合区，不能将两侧设为“柜体”")
                    side_err = True
                    break
                resolved_sides.append("柜体")
            else:
                target_r = oid_map.get(s) or rid_map.get(s)
                if target_r is None:
                    errors.append(f"门 {oid} 的一侧“{s}”不是本视图中的房间")
                    side_err = True
                    break
                toid = target_r["object_id"]
                if toid not in adj:
                    errors.append(f"门 {oid} 与房间“{toid}”不相邻")
                    side_err = True
                    break
                resolved_sides.append(toid)
        if side_err:
            continue
        if resolved_sides[0] == resolved_sides[1] and resolved_sides[0] != "阳台/平台":
            errors.append(f"门 {oid} 两侧不能是同一个房间")
            continue
        opens_to = entry.get("opens_to")
        resolved_open = None
        if opens_to is not None:
            if not isinstance(opens_to, str) or not opens_to:
                errors.append(f"门 {oid} 的 opens_to 应为字符串")
                continue
            open_norm = DOOR_SIDE_ALIASES.get(opens_to, opens_to)
            if open_norm in SPECIAL_DOOR_SIDES:
                cand = open_norm
            else:
                tr = oid_map.get(opens_to) or rid_map.get(opens_to)
                cand = tr["object_id"] if tr else opens_to
            if cand not in resolved_sides:
                errors.append(f"门 {oid} 的开向 opens_to（{opens_to}）必须是两侧房间之一")
                continue
            resolved_open = cand
        drec = {"sides": resolved_sides}
        if resolved_open is not None:
            drec["opens_to"] = resolved_open
        cd = carried_doors.get(oid)
        if cd and sorted(resolved_sides) == sorted(cd.get("sides") or []) and resolved_open == cd.get("opens_to"):
            drec["carried"] = True
            if carried_rev is not None:
                drec["carried_from"] = carried_rev
        out_doors[oid] = drec

    if errors:
        raise CorrectionError(errors)
    out = {"rooms": out_rooms, "doors": out_doors}
    if pg_norm:                                      # 没有边界修改时不出现这个字段（confirm_json 与原来逐字节相同）
        out["polygons"] = pg_norm
    return out


POLYGON_CARRY_KEYS = {"carried", "carried_from"}


def _mark_carried_polygons(norm, carried):
    """提交的边界修改里与沿用项（carried["polygons"]）内容完全相同的，标 carried / carried_from；用户改动过的按"你修改的"处理。"""
    cp = (carried or {}).get("polygons") or {}
    rev = (carried or {}).get("from_revision")
    if not cp or rev is None:
        return norm
    key = {"adjust": lambda it: (it["object_id"], it["outline"]),
           "split": lambda it: (it["object_id"], it["split"], it["categories"]),
           "merge": lambda it: (tuple(it["object_ids"]), it["category"], it.get("outlines")),
           "add": lambda it: (it["view_id"], it["outline"], it["category"], it.get("name")),
           "delete": lambda it: it["object_id"]}
    for kind, items in norm.items():
        have = {json.dumps(key[kind](c), sort_keys=True) for c in cp.get(kind) or []}
        for it in items:
            if json.dumps(key[kind](it), sort_keys=True) in have:
                it["carried"] = True
                it["carried_from"] = rev
    return norm


def _validate_polygons(raw, plan, carried=None, analysis=None):
    """校验边界修改（payload["polygons"]）→ (规范化结果 | None, {视图 index: 改后的房间列表（给门两侧校验用）}, 被替换 / 并入的房间信息)。
    结构、顶点、类别、相邻等不需要墙线的问题在这里查，不合规抛 BoundaryError（接口层 422 invalid_boundary）；
    与墙线、相邻房间有关的校正与校验（重叠、丢门）在 drawing/plan/boundary.py（接口层预检与重建共用）。"""
    from shapely.geometry import Polygon

    from drawing.plan import boundary as B
    if raw in (None, {}):
        return None, {}, {"_gone": {}}
    if not isinstance(raw, dict) or set(raw) - {"adjust", "split", "merge", "add", "delete"}:
        raise CorrectionError(["polygons 应为 {adjust, split, merge} 对象"])
    for k in ("adjust", "split", "merge", "add", "delete"):
        if raw.get(k) is not None and not isinstance(raw[k], list):
            raise CorrectionError([f"polygons.{k} 应为数组"])
    room_view = {}
    for v in plan.get("views", []):
        if v.get("status") != "可处理":
            continue
        for r in v.get("rooms", []):
            if r.get("object_id"):
                room_view[r["object_id"]] = (v, r)
    errors, used = [], set()
    norm = {"adjust": [], "split": [], "merge": []}

    def claim(oid, what):
        if not isinstance(oid, str) or oid not in room_view:
            errors.append(B.err(oid if isinstance(oid, str) else None, "unknown_room", f"没有编号为 {oid} 的房间，不能{what}"))
            return None
        if oid in used:
            errors.append(B.err(oid, "duplicate", f"房间 {oid} 同时出现在多项边界修改里，一个房间一次只能做一种修改"))
            return None
        used.add(oid)
        return room_view[oid]

    def clean(outline, oid, label):
        poly, why = B.polygon_of(outline)
        if poly is None:
            errors.append(B.err(oid, "invalid_polygon", f"{label}：{why}"))
            return None
        return [[round(x), round(y)] for x, y in list(poly.exterior.coords)[:-1]]

    for it in raw.get("adjust") or []:
        if not isinstance(it, dict) or set(it) - {"object_id", "outline"} - POLYGON_CARRY_KEYS:
            errors.append(B.err(None, "invalid_polygon", "调整边界项应为 {object_id, outline}"))
            continue
        oid = it.get("object_id")
        if claim(oid, "调整边界") is None:
            continue
        o = clean(it.get("outline"), oid, "调整后的边界")
        if o is not None:
            norm["adjust"].append({"object_id": oid, "outline": o})
    for it in raw.get("split") or []:
        if not isinstance(it, dict) or set(it) - {"object_id", "split", "categories"} - POLYGON_CARRY_KEYS:
            errors.append(B.err(None, "invalid_polygon", "切分项应为 {object_id, split, categories}"))
            continue
        oid = it.get("object_id")
        if claim(oid, "切分") is None:
            continue
        parts, cats = it.get("split"), it.get("categories")
        if not isinstance(parts, list) or len(parts) < 2 or not isinstance(cats, list) or len(cats) != len(parts) or not all(cats):
            errors.append(B.err(oid, "split_category", "切分要给出至少两块轮廓，并且每个新房间都要选类别"))
            continue
        outs, ncats = [], []
        for k, (p_, c_) in enumerate(zip(parts, cats), 1):
            o = clean(p_, oid, f"切出的第 {k} 块")
            try:
                ncats.append(normalize_room_category(c_))
            except CorrectionError as e:
                errors.append(B.err(oid, "split_category", f"切出的第 {k} 块：{e.errors[0]}"))
                o = None
            outs.append(o)
        if all(o is not None for o in outs):
            norm["split"].append({"object_id": oid, "split": outs, "categories": ncats})
    for it in raw.get("merge") or []:
        if not isinstance(it, dict) or set(it) - {"object_ids", "category", "outlines"} - POLYGON_CARRY_KEYS:
            errors.append(B.err(None, "invalid_polygon", "合并项应为 {object_ids, category}"))
            continue
        oids = it.get("object_ids")
        if not isinstance(oids, list) or len(oids) < 2 or not all(isinstance(x, str) for x in oids) or len(set(oids)) != len(oids):
            errors.append(B.err(oids[0] if isinstance(oids, list) and oids and isinstance(oids[0], str) else None, "merge_count", "合并至少要选两个不同的房间"))
            continue
        vs = [claim(o, "合并") for o in oids]
        if any(x is None for x in vs):
            continue
        if len({id(x[0]) for x in vs}) != 1:
            errors.append(B.err(oids[0], "not_adjacent", "合并的房间要在同一张平面图里"))
            continue
        try:
            cat = normalize_room_category(it.get("category")) if it.get("category") else None
        except CorrectionError as e:
            errors.append(B.err(oids[0], "merge_category", e.errors[0]))
            continue
        if cat is None:
            errors.append(B.err(oids[0], "merge_category", "合并后的房间要重新选类别"))
            continue
        rec = {"object_ids": oids, "category": cat}
        if it.get("outlines") is not None:
            if not isinstance(it["outlines"], list) or len(it["outlines"]) != len(oids):
                errors.append(B.err(oids[0], "invalid_polygon", "合并的 outlines 要与 object_ids 一一对应"))
                continue
            outs = [clean(o, oid_, "合并前调整后的边界") for o, oid_ in zip(it["outlines"], oids)]
            if any(o is None for o in outs):
                continue
            rec["outlines"] = outs
        # 相邻：相距 ≤ 0.8 m（隔一道墙），按各块当前的轮廓（给了 outlines 用调整后的，否则用原识别的）
        polys = [Polygon(o).buffer(0) for o in (rec.get("outlines") or [x[1]["outline"] for x in vs])]
        reach, todo = {0}, [0]
        while todo:
            i = todo.pop()
            for j in range(len(polys)):
                if j not in reach and polys[i].distance(polys[j]) <= B.ADJACENT_MAX_MM:
                    reach.add(j)
                    todo.append(j)
        if len(reach) != len(polys):
            far = next(j for j in range(len(polys)) if j not in reach)
            errors.append(B.err(oids[far], "not_adjacent", f"房间 {oids[far]} 与要合并的其他房间不相邻（相距超过 {B.ADJACENT_MAX_MM / 1000:g} m），不能合并"))
            continue
        norm["merge"].append(rec)
    specs = B.view_specs(analysis or {"plan": plan})
    counts = {}
    for it in raw.get("delete") or []:
        if not isinstance(it, dict) or set(it) - {"object_id"} - POLYGON_CARRY_KEYS:
            errors.append(B.err(None, "unknown_room", "删除项应为 {object_id}"))
        elif claim(it.get("object_id"), "删除") is not None:
            norm.setdefault("delete", []).append({"object_id": it["object_id"]})
    for it in raw.get("add") or []:
        if not isinstance(it, dict) or set(it) - {"view_id", "outline", "category", "name"} - POLYGON_CARRY_KEYS:
            errors.append(B.err(None, "invalid_polygon", "新增项应为 {view_id, outline, category, name?}"))
            continue
        vid = it.get("view_id")
        if not isinstance(vid, str) or vid not in specs or specs[vid][0].get("status") != "可处理":
            errors.append(B.err(None, "outside_view", "请选择一张可处理的平面图"))
            continue
        counts[vid] = counts.get(vid, 0) + 1
        oid = f"{vid}-a{counts[vid]}"
        try:
            cat = normalize_room_category(it.get("category"))
        except CorrectionError:
            errors.append(B.err(oid, "add_category", "新增的房间必须选择类别"))
            continue
        outline = clean(it.get("outline"), oid, "新增的房间")
        if outline is None:
            continue
        rec = {"view_id": vid, "outline": outline, "category": cat}
        if it.get("name") is not None:
            if not isinstance(it["name"], str):
                errors.append(B.err(oid, "invalid_polygon", "新增房间的名称应为文字"))
                continue
            rec["name"] = it["name"].strip()[:40]
        norm.setdefault("add", []).append(rec)
    if errors:
        raise B.BoundaryError(errors)
    norm = {k: v for k, v in norm.items() if v}
    if not norm:
        return None, {}, {"_gone": {}}
    norm = _mark_carried_polygons(norm, carried)
    # 改后的房间列表（门两侧校验用）与"已不存在 / 已并入"的房间
    vroom_of, blocked = {}, {"_gone": {}}
    for v in plan.get("views", []):
        if v.get("status") != "可处理":
            continue
        rooms = list(v.get("rooms", []))
        by_oid = {r.get("object_id"): r for r in rooms}
        info = {"alias": {}, "alias_rid": {}}
        touched = False
        for it in norm.get("adjust", []):
            r = by_oid.get(it["object_id"])
            if r is not None:
                rooms[rooms.index(r)] = {**r, "outline": it["outline"]}
                touched = True
        for it in norm.get("split", []):
            r = by_oid.get(it["object_id"])
            if r is None:
                continue
            idx = rooms.index(r)
            parts = [{**r, "id": f"{r['id']}-S{k}", "object_id": split_part_oid(r["object_id"], k), "outline": o, "category": c,
                      "name": c.split("/")[0], "name_status": "确定"}
                     for k, (o, c) in enumerate(zip(it["split"], it["categories"]), 1)]
            rooms[idx:idx + 1] = parts
            blocked["_gone"][r["object_id"]] = "已被切分"
            touched = True
        for it in norm.get("merge", []):
            first = by_oid.get(it["object_ids"][0])
            if first is None:
                continue
            fidx = rooms.index(first)
            merged = {**first, "category": it["category"], "name": it["category"].split("/")[0]}
            rooms[fidx] = merged
            for o in it["object_ids"][1:]:
                gone = by_oid[o]
                rooms = [x for x in rooms if x is not gone]
                info["alias"][o] = merged
                info["alias_rid"][gone["id"]] = merged
                blocked["_gone"][o] = "已并入合并后的房间"
            touched = True
        if touched:
            vroom_of[v["index"]] = rooms
            blocked[v["index"]] = info
    if norm.get("add") or norm.get("delete"):
        import copy
        ov = confirm_to_overrides(analysis or {"plan": plan}, {"polygons": norm})
        for v in plan.get("views", []):
            pg = (ov.get("views", {}).get(str(v["index"])) or {}).get("polygons")
            if not pg:
                continue
            preview = copy.deepcopy(v)
            errs, _ = B.apply_edits(preview, pg)
            if errs:
                raise B.BoundaryError(errs)
            vroom_of[v["index"]] = preview["rooms"]
            for rec in preview.get("deleted_rooms", []):
                blocked["_gone"][rec["object_id"]] = "已被删除或覆盖"
    return norm, vroom_of, blocked
