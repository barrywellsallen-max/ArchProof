# -*- coding: utf-8 -*-
"""V0.11 助手按评论自主修改审查结果（docs/图纸自查规则_V0.11.md）：

- 仅在带图上位置的评论轮次暴露 `drawing_apply_change` 工具；
- 支持四种动作：`waive`（某规则不检查 → 未发现问题，single/similar）、`resolve`（标为已解决，仅 single）、
  `room_category`（改房间类别，single=用户确认 / similar=V0.8 口径）、`door_sides`（改门一侧/两侧，single=用户确认 / similar=V0.9 口径）；
- 参数由确定性代码严格校验；全部动作在单个事务中执行，只生成 1 个判定版本「按评论处理（第 n 次）」；
- 支持一键撤销（POST /api/drawing/check/{task_id}/changes/{change_id}/undo），仅评论作者或项目所有者可撤销（403 owner_only，重复撤销 409）。
"""
import copy
import json
import re
import time
import uuid

from drawing.revise import export as EXP
from drawing.revise import recheck as RC
from drawing.rules import RULE_INFO, attach_clauses, corrections
from drawing.worker import judge as worker_judge

from . import check_rules, collab, drawing_api, events, members, mode, projects, store

ACTIONS = ("waive", "resolve", "room_category", "door_sides")
SCOPES = ("single", "similar")
VALID_RULE_IDS = frozenset(x["id"] for x in RULE_INFO)
ALLOWED_ARGS = frozenset({"actions", "lead"})
ALLOWED_ACTION_KEYS = frozenset({"action", "scope", "object_id", "rule_id", "item_key", "category", "sides", "side_index", "reason"})
FORBIDDEN_TEXT_RE = re.compile(r"(问题|建议|需核对)")
FORBIDDEN_PARAM_KEYS = frozenset({"limit", "threshold", "tolerance", "clause", "status", "conclusion", "project_id", "session_id", "task_id"})


class ApplyChangeError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def _norm_rule_id(raw):
    if not isinstance(raw, str):
        return ""
    s = raw.strip().upper()
    m = re.match(r"^(R(?:[1-9]|1[013-6]))(?:-|$)", s)
    return m.group(1) if m else (s if s in VALID_RULE_IDS else "")


def validate_structural(args):
    """纯粹结构校验（不读任务数据时使用）；返回错误列表。"""
    if not isinstance(args, dict):
        return ["参数必须是 JSON 对象"]
    bad_top = sorted(set(args) - ALLOWED_ARGS)
    if bad_top:
        return [f"不支持的参数：{'、'.join(bad_top)}"]
    actions = args.get("actions")
    if not isinstance(actions, list) or not actions:
        return ["actions 必须为非空数组"]
    if len(actions) > 20:
        return ["单次最多包含 20 项修改动作"]
    errs = []
    for i, act in enumerate(actions, 1):
        p = f"第 {i} 项"
        if not isinstance(act, dict):
            errs.append(f"{p}必须为对象")
            continue
        forb = sorted(set(act) & FORBIDDEN_PARAM_KEYS)
        if forb:
            errs.append(f"{p}包含禁止修改的字段（{'、'.join(forb)}）：不能修改规范限值、条文或直接指定问题/建议/需核对结论")
            continue
        extra = sorted(set(act) - ALLOWED_ACTION_KEYS)
        if extra:
            errs.append(f"{p}包含未知字段：{'、'.join(extra)}")
            continue
        action = act.get("action")
        scope = act.get("scope")
        if action not in ACTIONS:
            errs.append(f"{p}的 action 只能是 waive / resolve / room_category / door_sides")
            continue
        if scope not in SCOPES:
            errs.append(f"{p}的 scope 只能是 single / similar")
            continue
        if action == "resolve" and scope != "single":
            errs.append(f"{p}：标记已解决只支持单处（scope='single'）")
            continue
        if action in ("waive", "resolve"):
            rid = _norm_rule_id(act.get("rule_id") or "")
            if not rid and not act.get("item_key"):
                errs.append(f"{p}（{action}）必须指定有效规则编号 rule_id（如 R4、R8）或 item_key")
        if action == "room_category":
            cat = act.get("category")
            if not isinstance(cat, str) or not cat.strip():
                errs.append(f"{p}（room_category）必须指定目标房间类别 category")
            elif FORBIDDEN_TEXT_RE.search(cat) and cat.strip() in ("问题", "建议", "需核对"):
                errs.append(f"{p}不能把结论改成“{cat}”")
            else:
                try:
                    if scope == "similar":
                        check_rules.normalize_rule_category(cat)
                    else:
                        corrections.normalize_room_category(cat)
                except (corrections.CorrectionError, check_rules.CheckRuleError) as e:
                    msg = e.message if isinstance(e, check_rules.CheckRuleError) else "；".join(e.errors)
                    errs.append(f"{p}：{msg}")
        if action == "door_sides":
            has_sides = "sides" in act and act.get("sides") is not None
            has_cat = isinstance(act.get("category"), str) and bool(act.get("category").strip())
            if not has_sides and not has_cat:
                errs.append(f"{p}（door_sides）必须提供 category 或 sides")
            if has_sides and (not isinstance(act["sides"], list) or len(act["sides"]) != 2):
                errs.append(f"{p}的 sides 必须为包含 2 项的数组")
            if "side_index" in act and act["side_index"] not in (0, 1, None):
                errs.append(f"{p}的 side_index 只能是 0 或 1")
            if scope == "similar" and has_cat:
                raw_cat = act["category"].strip()
                mapped = "阳台/平台" if raw_cat == "阳台" else raw_cat
                try:
                    check_rules.normalize_door_target(mapped)
                except check_rules.CheckRuleError as e:
                    errs.append(f"{p}：{e.message}")
    return errs


def _load_task_state(task_id, code):
    """读取当前任务最新判定状态，供校验、上下文构造与执行共用。"""
    t = drawing_api._task(task_id)
    if t is None or not members.task_access(t, code):
        raise ApplyChangeError(404, "task_not_found", "没有这个图纸任务，或任务不属于当前账号")
    if t["status"] != "done":
        raise ApplyChangeError(409, "not_done", "图纸尚未处理完成，不能修改")
    if t["purged"] or drawing_api.expired(t):
        raise ApplyChangeError(410, "expired", f"{drawing_api.files_gone_reason()}，不能修改")
    if t["whole_status"] in ("格式不支持", "读取不全"):
        raise ApplyChangeError(409, "not_recheckable", f"整图检查为“{t['whole_status']}”，不能按评论修改")
    if (t["confirm_status"] or "skipped") == "pending":
        raise ApplyChangeError(409, "confirm_pending", "图纸尚未完成功能格局确认，请先在确认页提交或跳过确认")

    with store._lock, store._conn() as c:
        _, series_id, project_id = check_rules._drawing_context(c, task_id, code)
        last = check_rules._latest_version_of_task(c, task_id)
        vs_rows = c.execute("SELECT version, kind FROM drawing_versions WHERE task_id=? ORDER BY version", (task_id,)).fetchall()
        rules = check_rules._load_rules_for_task_in_conn(c, code, project_id, series_id)
        exc_map = check_rules._load_exclusions_in_conn(c, code, [r["rule_id"] for r in rules], series_id=series_id)

    last_ver = last["version"] if last else 0
    ap = drawing_api._analysis_path_for(task_id, last_ver)
    orig_ap = drawing_api._task_dir(task_id) / "analysis.json"
    if not ap.exists() or not orig_ap.exists():
        raise ApplyChangeError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
    analysis_text = ap.read_text(encoding="utf-8")
    analysis = json.loads(analysis_text)
    orig_text = orig_ap.read_text(encoding="utf-8")
    orig_analysis = analysis if ap.name == "analysis.json" else json.loads(orig_text)

    prev_res = drawing_api._version_result(task_id, last_ver)
    if prev_res is None:
        raise ApplyChangeError(404, "version_not_found", "没有找到当前版本的检查结果")
    prev_corr = json.loads(last["corrections_json"] or "{}") if last else {}
    model = EXP.build_model(prev_res, analysis)
    fb = drawing_api.feedback_map(task_id)

    # 索引当前平面里的房间与门
    views_list = check_rules._unique_plan_views(analysis)
    room_idx = {}
    door_idx = {}
    rid_to_oid = {}
    for vw in views_list:
        pv = vw.get("plan_view") or {}
        for r in pv.get("rooms") or []:
            oid = r.get("object_id")
            if oid:
                room_idx[oid] = (vw, pv, r)
            if r.get("id") and oid:
                rid_to_oid[r["id"]] = oid
        for d in pv.get("doors") or []:
            did = d.get("id")
            if did:
                door_idx[did] = (vw, pv, d)
    orig_rooms = check_rules._orig_room_map(orig_analysis)
    orig_doors = check_rules._orig_door_map(orig_analysis)
    return {
        "task_id": task_id, "code": code, "t": t, "series_id": series_id, "project_id": project_id,
        "last": last, "last_ver": last_ver, "vs_rows": vs_rows,
        "rules": rules, "exc_map": exc_map, "analysis": analysis, "analysis_text": analysis_text,
        "orig_analysis": orig_analysis, "orig_text": orig_text, "ap": ap, "orig_ap": orig_ap,
        "prev_res": prev_res, "prev_corr": prev_corr, "model": model, "fb": fb,
        "views_list": views_list, "room_idx": room_idx, "door_idx": door_idx,
        "rid_to_oid": rid_to_oid, "orig_rooms": orig_rooms, "orig_doors": orig_doors,
    }


def _eff_room_desc(r):
    cat = r.get("category") or "未识别"
    nm = (r.get("name") or "").strip()
    unit = (r.get("unit") or "").strip()
    nst = r.get("name_status")
    st = "（AI 推测）" if nst == "AI 推测" else ("（推测）" if nst == "推测" else ("（未识别）" if nst in ("需核对", None, "") and not nm else ""))
    if nm and nm != cat and cat != "未识别":
        body = f"{nm}（按{cat}）"
    elif nm:
        # 名称与类别相同但尚非"确定"时保留状态后缀，避免改成同一类别时出现"A → A"
        body = f"{nm}{st}" if st and not nm.endswith(st) else nm
    else:
        body = f"{cat}{st}"
    return f"{unit} {body}".strip() if unit else body


def _door_side_label(sd, rmap):
    rid = sd.get("room")
    if rid in ("室外", "阳台/平台", "柜体"):
        return rid
    if rid and rid in rmap:
        r = rmap[rid]
        cat = r.get("category") or r.get("name") or rid
        return f"{cat}（推测）" if sd.get("confidence") == "低" else cat
    cat = sd.get("category")
    return f"{cat}（推测）" if cat else "未识别"


def _door_desc(pv, d):
    rmap = {r.get("id"): r for r in pv.get("rooms") or [] if r.get("id")}
    rmap.update({r.get("object_id"): r for r in pv.get("rooms") or [] if r.get("object_id")})
    sides = d.get("sides") or []
    s0 = _door_side_label(sides[0], rmap) if len(sides) > 0 else "未识别"
    s1 = _door_side_label(sides[1], rmap) if len(sides) > 1 else "未识别"
    w = f" {int(round(d['width_mm']))} mm" if d.get("width_mm") else ""
    return f"门{w}（{s0} ↔ {s1}）"


def _find_items_for_object(ctx, obj):
    """找到评论落点对象相关的规则检查项列表，供调度模型参考。"""
    kind = obj.get("kind") or ""
    oid = obj.get("object_id") or ""
    codes = set(obj.get("rule_codes") or [])
    matched = []
    # 先看 model["rows"]（含批注编号 code / item_key）
    r_unit_oids = set()
    if oid and oid in ctx["room_idx"]:
        r_rid_for_u = ctx["room_idx"][oid][2].get("id")
        if r_rid_for_u:
            for r_res in ctx["prev_res"].get("rules") or []:
                if r_res.get("id") != "R10":
                    continue
                for it in r_res.get("items") or []:
                    if it.get("status") in ("问题", "建议", "需核对") and r_rid_for_u in (it.get("rooms") or []):
                        if it.get("object_id"):
                            r_unit_oids.add(it["object_id"])
    row_by_oid = {}
    for row in ctx["model"]["rows"]:
        key = row["key"]
        row_oid = row.get("object_id") or ""
        mark_hit = kind == "批注" and (row.get("code") == oid or row.get("code") in codes or row_oid == oid)
        obj_hit = oid and (
            row_oid == oid
            or row_oid in (f"r14-{oid}", f"r16-{oid}", f"r11-{oid}", f"r15-{oid}")
            or (row.get("code") in codes)
            or (row["rule_id"] == "R10" and row_oid in r_unit_oids)
        )
        if mark_hit or obj_hit:
            matched.append({
                "rule_id": row["rule_id"], "rule_name": row["rule_name"],
                "item_key": key, "object_id": row_oid, "code": row.get("code") or "",
                "status": row["status"], "item": row.get("item") or "",
                "fb": (ctx["fb"].get(key) or {}).get("value") or "",
            })
            row_by_oid[(row["rule_id"], row_oid)] = True
    # 补充 prev_res 里处于 未发现问题 但属于该对象的条目（如门宽 1200mm 未报错但用户仍要按不检查）
    if oid:
        r_rid = None
        if oid in ctx["room_idx"]:
            r_rid = ctx["room_idx"][oid][2].get("id")
        for r_res in ctx["prev_res"].get("rules") or []:
            rid = r_res.get("id")
            for it in r_res.get("items") or []:
                it_oid = it.get("object_id") or ""
                if not it_oid or (rid, it_oid) in row_by_oid:
                    continue
                hit = (
                    it_oid == oid
                    or it.get("door_id") == oid
                    or (r_rid and it.get("room_id") == r_rid)
                    or it_oid in (f"r14-{oid}", f"r16-{oid}", f"r11-{oid}", f"r15-{oid}")
                )
                if hit and it.get("status") not in ("未纳入检查", "不检查"):
                    matched.append({
                        "rule_id": rid, "rule_name": r_res.get("name") or "",
                        "item_key": "", "object_id": it_oid, "code": "",
                        "status": it.get("status") or "", "item": it.get("item") or "",
                        "fb": "",
                    })
    return matched[:6]


def anchor_context_for_prompt(task_id, code, anchor):
    """给带位置评论的调度上下文补充当前落点对象的精确信息（对象 ID、门两侧、房间类别、相关检查项）。"""
    if not task_id or not anchor:
        return ""
    obj = anchor.get("object") or {}
    if not obj or obj.get("kind") in (None, "", "空白"):
        return ""
    try:
        ctx = _load_task_state(task_id, code)
    except ApplyChangeError:
        return ""
    oid = obj.get("object_id") or ""
    kind = obj.get("kind") or ""
    parts = []
    # 如果落点是批注（例如 R4-01），反查出它对应的底层 door- / room- object_id
    items = _find_items_for_object(ctx, obj)
    room_oid = oid if oid in ctx["room_idx"] else ""
    door_oid = oid if oid in ctx["door_idx"] else ""
    if not room_oid and oid.startswith(("r14-", "r16-")) and oid[4:] in ctx["room_idx"]:
        room_oid = oid[4:]
    if not door_oid and oid.startswith(("r11-", "r15-")) and oid[4:] in ctx["door_idx"]:
        door_oid = oid[4:]
    if not door_oid and not room_oid and items:
        first_oid = items[0]["object_id"]
        if first_oid in ctx["door_idx"]:
            door_oid = first_oid
        elif first_oid in ctx["room_idx"]:
            room_oid = first_oid
        elif first_oid.startswith(("r11-", "r15-")) and first_oid[4:] in ctx["door_idx"]:
            door_oid = first_oid[4:]
        elif first_oid.startswith(("r14-", "r16-")) and first_oid[4:] in ctx["room_idx"]:
            room_oid = first_oid[4:]
    if room_oid and room_oid in ctx["room_idx"]:
        vw, pv, r = ctx["room_idx"][room_oid]
        parts.append(f"房间={room_oid}（{_eff_room_desc(r)}，状态={r.get('name_status') or '未识别'}）")
    if door_oid and door_oid in ctx["door_idx"]:
        vw, pv, d = ctx["door_idx"][door_oid]
        adj, allow_out, allow_cab = corrections.door_adjacent_rooms(d, pv.get("rooms") or [])
        cands = []
        rmap = {r.get("object_id"): r for r in pv.get("rooms") or [] if r.get("object_id")}
        for aoid in sorted(adj):
            rr = rmap.get(aoid)
            cands.append(f"{aoid}({(rr.get('category') or rr.get('name') or '房间') if rr else aoid})")
        if allow_out:
            cands += ["室外", "阳台/平台"]
        if allow_cab:
            cands += ["柜体"]
        parts.append(f"门={door_oid}（{_door_desc(pv, d)}，可选侧：[{'，'.join(cands)}]）")
    if items:
        it_desc = "；".join(
            f"{it['rule_id']}({it['status']}{'·已解决' if it['fb']=='resolved' else ''}) object_id={it['object_id']}"
            + (f" item_key={it['item_key']}" if it["item_key"] else "")
            for it in items
        )
        parts.append(f"相关检查项：[{it_desc}]")
    return "；".join(parts)


def _strip_prefix(oid, prefixes):
    for p in prefixes:
        if isinstance(oid, str) and oid.startswith(p):
            return oid[len(p):]
    return oid


def _resolve_door_and_room_from_mark(ctx, oid):
    """若 oid 是批注编码（如 R4-01），从 model.rows 解析唯一对应的 (rule_id, object_id)。"""
    if not isinstance(oid, str) or not oid:
        return None
    hits = [r for r in ctx["model"]["rows"] if r.get("code") == oid]
    if len(hits) == 1:
        return hits[0]
    return None


def _resolve_room_oid(ctx, raw_oid, anchor):
    oid = (raw_oid or "").strip()
    if not oid and anchor:
        oid = ((anchor.get("object") or {}).get("object_id") or "").strip()
    if oid in ctx["room_idx"]:
        return oid
    stripped = _strip_prefix(oid, ("r14-", "r16-"))
    if stripped in ctx["room_idx"]:
        return stripped
    mk = _resolve_door_and_room_from_mark(ctx, oid)
    if mk:
        c = _strip_prefix(mk["object_id"], ("r14-", "r16-"))
        if c in ctx["room_idx"]:
            return c
    return None


def _resolve_door_oid(ctx, raw_oid, anchor):
    oid = (raw_oid or "").strip()
    if not oid and anchor:
        oid = ((anchor.get("object") or {}).get("object_id") or "").strip()
    if oid in ctx["door_idx"]:
        return oid
    stripped = _strip_prefix(oid, ("r11-", "r15-"))
    if stripped in ctx["door_idx"]:
        return stripped
    mk = _resolve_door_and_room_from_mark(ctx, oid)
    if mk:
        c = _strip_prefix(mk["object_id"], ("r11-", "r15-"))
        if c in ctx["door_idx"]:
            return c
    return None


def _resolve_waive_item(ctx, rid, raw_oid, anchor):
    """找到 rule_id + object_id 在 base/prev_res 中对应的检查项条目；返回 (rule_obj, item_dict) 或抛 ApplyChangeError。"""
    oid = (raw_oid or "").strip()
    if not oid and anchor:
        oid = ((anchor.get("object") or {}).get("object_id") or "").strip()
    if oid:
        mk = _resolve_door_and_room_from_mark(ctx, oid)
        if mk and (not rid or mk["rule_id"] == rid):
            rid = rid or mk["rule_id"]
            oid = mk["object_id"]
    if not rid or rid not in VALID_RULE_IDS:
        raise ApplyChangeError(422, "invalid_rule", f"规则编号无效：{rid or '空'}，只能是 R1–R11、R13–R16")
    r_res = next((r for r in ctx["prev_res"].get("rules") or [] if r.get("id") == rid), None)
    if r_res is None:
        raise ApplyChangeError(422, "invalid_rule", f"当前结果里没有规则 {rid}")
    r_rid = ctx["room_idx"][oid][2].get("id") if oid in ctx["room_idx"] else None
    pref_cands = {oid, f"{rid.lower()}-{oid}"} if oid else set()
    cands = []
    for it in r_res.get("items") or []:
        it_oid = (it.get("object_id") or "").strip()
        if not it_oid or it.get("status") in ("未纳入检查", "不检查"):
            continue
        if not oid:
            continue
        if (
            it_oid in pref_cands
            or it.get("door_id") == oid
            or (r_rid and it.get("room_id") == r_rid)
            or (rid == "R10" and r_rid and r_rid in (it.get("rooms") or []))
        ):
            cands.append(it)
    if len(cands) == 1:
        return r_res, cands[0]
    if len(cands) > 1:
        exact = [it for it in cands if it.get("object_id") == oid]
        if len(exact) == 1:
            return r_res, exact[0]
        raise ApplyChangeError(422, "ambiguous_target", f"规则 {rid} 下匹配到多个检查项（{oid}），请指定具体 object_id")
    raise ApplyChangeError(422, "target_not_found", f"规则 {rid} 下没有编号为 {oid or '空'} 的可修改检查项")


def _resolve_model_row(ctx, rid, raw_oid, item_key, anchor):
    """为 resolve 动作匹配问题清单里的条目（必须当前处于问题/建议/需核对）。"""
    rows = ctx["model"]["rows"]
    if item_key:
        hit = next((r for r in rows if r["key"] == item_key), None)
        if hit is None:
            raise ApplyChangeError(422, "item_not_found", f"当前问题清单里没有 {item_key}（可能已是未发现问题或编号不存在）")
        return hit
    oid = (raw_oid or "").strip()
    if not oid and anchor:
        oid = ((anchor.get("object") or {}).get("object_id") or "").strip()
    if oid:
        mk = _resolve_door_and_room_from_mark(ctx, oid)
        if mk and (not rid or mk["rule_id"] == rid):
            return mk
    if not rid or rid not in VALID_RULE_IDS:
        raise ApplyChangeError(422, "invalid_rule", f"规则编号无效：{rid or '空'}")
    pref_cands = {oid, f"{rid.lower()}-{oid}"} if oid else set()
    hits = [
        r for r in rows
        if r["rule_id"] == rid and oid and (r["object_id"] in pref_cands or r.get("code") == oid)
    ]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise ApplyChangeError(422, "ambiguous_target", f"匹配到 {len(hits)} 条检查项，请传 item_key 精确指定")
    # 检查是否本身已经是 未发现问题
    r_res = next((r for r in ctx["prev_res"].get("rules") or [] if r.get("id") == rid), None)
    if r_res and any((it.get("object_id") or "") in pref_cands and it.get("status") == "未发现问题" for it in r_res.get("items") or []):
        raise ApplyChangeError(422, "already_pass", f"{rid} 对该对象当前结论已为“未发现问题”，不需要标记已解决")
    raise ApplyChangeError(422, "item_not_found", f"问题清单里没有对应 {rid} / {oid or '空'} 的问题或需核对项")


def _resolve_single_door_sides(ctx, pv, d, cur_confirm_doors, act):
    """解析 single door_sides 的新两侧列表，并用 door_adjacent_rooms 口径校验合法性。"""
    did = d["id"]
    adj, allow_out, allow_cab = corrections.door_adjacent_rooms(d, pv.get("rooms") or [])
    rmap_oid = {r.get("object_id"): r for r in pv.get("rooms") or [] if r.get("object_id")}
    rmap_rid = {r.get("id"): r for r in pv.get("rooms") or [] if r.get("id")}

    # 当前两侧转为 [object_id | "室外" | "阳台/平台" | "柜体" | None, ...]
    cur_raw = (cur_confirm_doors.get(did) or {}).get("sides")
    if cur_raw and len(cur_raw) == 2:
        cur_sides = list(cur_raw)
        cur_conf = ["高", "高"]
    else:
        orig_sides = d.get("sides") or []
        cur_sides = []
        cur_conf = []
        for idx in range(2):
            sd = orig_sides[idx] if idx < len(orig_sides) else {}
            rm = sd.get("room")
            if rm in ("室外", "阳台/平台", "柜体"):
                cur_sides.append(rm)
            elif rm and rm in rmap_rid:
                cur_sides.append(rmap_rid[rm]["object_id"])
            elif rm and rm in rmap_oid:
                cur_sides.append(rm)
            else:
                cur_sides.append(None)
            cur_conf.append(sd.get("confidence") or ("低" if cur_sides[-1] is None else "高"))

    def _norm_one_side(val):
        s = corrections.DOOR_SIDE_ALIASES.get(str(val or "").strip(), str(val or "").strip())
        if s == "阳台":
            s = "阳台/平台"
        if s in ("室外", "阳台/平台"):
            if not allow_out:
                raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 不在建筑外侧，不能设为“{s}”")
            return s
        if s == "柜体":
            if not allow_cab:
                raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 不是柜门且未邻近未围合区，不能设为“柜体”")
            return "柜体"
        if s in rmap_oid:
            if s not in adj:
                raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 与房间 {s} 不相邻")
            return s
        if s in rmap_rid:
            roid = rmap_rid[s]["object_id"]
            if roid not in adj:
                raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 与房间 {roid} 不相邻")
            return roid
        # 尝试按相邻房间的类别精确唯一匹配
        try:
            want_cat = corrections.normalize_room_category(s)
        except corrections.CorrectionError:
            want_cat = None
        if want_cat:
            cat_hits = [
                aoid for aoid in sorted(adj)
                if (rmap_oid.get(aoid) or {}).get("category") == want_cat
                or corrections.ROOM_CATEGORY_ALIASES.get((rmap_oid.get(aoid) or {}).get("category")) == want_cat
            ]
            if len(cat_hits) == 1:
                return cat_hits[0]
            if len(cat_hits) > 1:
                raise ApplyChangeError(422, "ambiguous_door_side", f"门 {did} 附近有多个“{want_cat}”，请直接传入具体房间编号：{'、'.join(cat_hits)}")
        cands_txt = "、".join(sorted(adj) + (["室外", "阳台/平台"] if allow_out else []) + (["柜体"] if allow_cab else []))
        raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 不能设为“{val}”，可选相邻侧为：{cands_txt}")

    if act.get("sides") is not None:
        new_sides = [_norm_one_side(x) for x in act["sides"]]
        return new_sides, cur_sides

    raw_cat = str(act.get("category") or "").strip()
    norm_cat = "阳台/平台" if raw_cat == "阳台" else corrections.DOOR_SIDE_ALIASES.get(raw_cat, raw_cat)
    side_idx = act.get("side_index")
    if side_idx is None:
        uncertain = [i for i in (0, 1) if cur_sides[i] is None or cur_conf[i] == "低"]
        if len(uncertain) == 1:
            side_idx = uncertain[0]
        elif len(uncertain) == 2 and norm_cat == "识别房间":
            raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 两侧都未识别到具体房间，无法按“识别房间”确认")
        elif not uncertain:
            raise ApplyChangeError(422, "ambiguous_door_side", f"门 {did} 两侧均已明确（{_door_desc(pv, d)}），请传 sides 或 side_index 指定要改哪一侧")
        else:
            side_idx = uncertain[0]

    if norm_cat == "识别房间":
        target_side = cur_sides[side_idx]
        if not target_side:
            raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 该侧没有识别出房间，无法设为“识别房间”")
        resolved_val = _norm_one_side(target_side)
    else:
        resolved_val = _norm_one_side(norm_cat)
    new_sides = list(cur_sides)
    new_sides[side_idx] = resolved_val
    other_idx = 1 - side_idx
    if new_sides[other_idx] is None:
        raise ApplyChangeError(422, "invalid_door_side", f"门 {did} 另一侧仍未识别，请用 sides 同时传入两侧")
    new_sides[other_idx] = _norm_one_side(new_sides[other_idx])
    return new_sides, cur_sides


def _format_sides_readable(sides, pv):
    rmap_oid = {r.get("object_id"): r for r in pv.get("rooms") or [] if r.get("object_id")}
    out = []
    for s in sides or []:
        if s in ("室外", "阳台/平台", "柜体"):
            out.append(s)
        elif s and s in rmap_oid:
            out.append(rmap_oid[s].get("category") or rmap_oid[s].get("name") or s)
        elif s is None:
            out.append("未识别")
        else:
            out.append(str(s))
    return f"{out[0]} ↔ {out[1]}" if len(out) == 2 else "未识别"


def _dedupe_actions_for_prepare(ctx, actions, anchor):
    """执行前归并：同一对象、同一动作类型若既有 single 又有 similar，只保留 similar（同类已包含该处）。"""
    tagged = []
    for orig_idx, act in enumerate(actions):
        action = act.get("action")
        if action == "room_category":
            roid = _resolve_room_oid(ctx, act.get("object_id"), anchor)
            key = ("room_category", roid or f"__raw_{orig_idx}")
        elif action == "door_sides":
            did = _resolve_door_oid(ctx, act.get("object_id"), anchor)
            key = ("door_sides", did or f"__raw_{orig_idx}")
        elif action == "waive":
            rid = _norm_rule_id(act.get("rule_id") or "")
            if not rid and act.get("item_key"):
                rid = _norm_rule_id(str(act["item_key"]).split("|")[0])
            raw_oid = act.get("object_id")
            if not raw_oid and act.get("item_key") and "|" in str(act["item_key"]):
                raw_oid = str(act["item_key"]).split("|")[1]
            try:
                r_res, it = _resolve_waive_item(ctx, rid, raw_oid, anchor)
                key = ("waive", f"{r_res['id']}|{it['object_id']}")
            except ApplyChangeError:
                key = ("waive", f"__raw_{orig_idx}")
        elif action == "resolve":
            rid = _norm_rule_id(act.get("rule_id") or "")
            try:
                row = _resolve_model_row(ctx, rid, act.get("object_id"), act.get("item_key"), anchor)
                key = ("resolve", row["key"])
            except ApplyChangeError:
                key = ("resolve", f"__raw_{orig_idx}")
        else:
            key = (str(action or ""), f"__raw_{orig_idx}")
        tagged.append((key, orig_idx, act))

    has_similar = {k for k, _idx, act in tagged if act.get("scope") == "similar"}
    out = []
    seen = set()
    for k, orig_idx, act in tagged:
        if act.get("scope") == "single" and k in has_similar:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append((orig_idx, act))
    return out


def prepare_change(task_id, code, args, anchor=None):
    """严格校验并把模型参数展开成待执行的确定性动作计划；不合规抛 ApplyChangeError。"""
    s_errs = validate_structural(args)
    if s_errs:
        raise ApplyChangeError(422, "invalid_args", "；".join(s_errs))
    ctx = _load_task_state(task_id, code)
    lead = str(args.get("lead") or "").strip()

    prev_cfm = copy.deepcopy(ctx["prev_corr"].get("confirm") or {})
    new_cfm = copy.deepcopy(prev_cfm)
    uc_rooms = dict(new_cfm.get("rooms") or {})
    uc_doors = dict(new_cfm.get("doors") or {})
    uobj = dict(ctx["prev_corr"].get("objects") or {})
    rule_scope_for_sim = check_rules.normalize_scope(
        "project" if ctx["project_id"] else "series", in_project=bool(ctx["project_id"]),
    )
    with store._lock, store._conn() as c:
        existing_cnt = check_rules._rule_limit_count_in_conn(c, ctx["code"], ctx["project_id"], ctx["series_id"])

    plan_actions = []
    created_rule_cnt = 0
    seen_waive = set()
    seen_room_sim = set()
    seen_door_sim = set()

    deduped = _dedupe_actions_for_prepare(ctx, args["actions"], anchor)
    # 排序：先单处房间/门确认，再同类房间/不适用/门口径，最后 resolve
    ordered = sorted(
        deduped,
        key=lambda x: {"room_category": 0 if x[1]["scope"] == "single" else 1,
                       "door_sides": 0 if x[1]["scope"] == "single" else 2,
                       "waive": 3, "resolve": 4}.get(x[1]["action"], 9),
    )

    for orig_idx, act in ordered:
        action, scope = act["action"], act["scope"]
        if action == "room_category":
            roid = _resolve_room_oid(ctx, act.get("object_id"), anchor)
            if not roid:
                raise ApplyChangeError(422, "target_not_found", f"本图纸没有编号为 {act.get('object_id') or '空'} 的房间")
            vw, pv, r = ctx["room_idx"][roid]
            before_cat = (uc_rooms.get(roid) or {}).get("category") or _eff_room_desc(r)
            if scope == "single":
                try:
                    cat = corrections.normalize_room_category(act["category"])
                except corrections.CorrectionError as e:
                    raise ApplyChangeError(422, "invalid_category", "；".join(e.errors))
                uc_rooms[roid] = {"confirm": True, "category": cat}
                new_cfm.setdefault("rooms", {})[roid] = {"confirm": True, "category": cat}
                plan_actions.append({
                    "orig_idx": orig_idx, "action": "room_category", "scope": "single",
                    "object_id": roid, "rule_id": None, "label": f"{vw.get('title') or ''} · {_eff_room_desc(r)}".strip(" ·"),
                    "before": before_cat, "after": cat, "confirm_room": {roid: {"confirm": True, "category": cat}},
                })
            else:
                try:
                    cat = check_rules.normalize_rule_category(act["category"])
                except check_rules.CheckRuleError as e:
                    raise ApplyChangeError(422, "invalid_category", e.message)
                if created_rule_cnt + existing_cnt >= check_rules.PROJECT_RULE_LIMIT:
                    raise ApplyChangeError(409, "rule_limit", f"核对口径已达上限（{check_rules.PROJECT_RULE_LIMIT} 条）")
                try:
                    vw_s, pv_s, r_s, orig_r = check_rules._lookup_room_in_analysis(
                        ctx["analysis"], ctx["orig_analysis"], roid, confirm_data=new_cfm,
                    )
                except check_rules.CheckRuleError as e:
                    raise ApplyChangeError(422, e.code, f"{e.message}；如只需改这一间请传 scope='single'")
                if (roid, cat) in seen_room_sim:
                    continue
                seen_room_sim.add((roid, cat))
                cand = check_rules._build_rule_candidate(
                    ctx["t"], ctx["series_id"], ctx["project_id"], ctx["last_ver"],
                    vw_s, pv_s, r_s, cat, rule_scope_for_sim, act.get("reason"), uc_rooms, uobj,
                )
                nb_map = check_rules._view_neighbors(pv_s, uc_rooms=uc_rooms, uobj=uobj)
                mst, _ = check_rules._match_room_against_rule(pv_s, r_s, orig_r, cand, nb_map, uc_rooms, uobj, {}, set())
                extra_room = None
                if mst != "matched":
                    extra_room = {roid: {"confirm": True, "category": cat}}
                    uc_rooms[roid] = {"confirm": True, "category": cat}
                    new_cfm.setdefault("rooms", {})[roid] = {"confirm": True, "category": cat}
                created_rule_cnt += 1
                plan_actions.append({
                    "orig_idx": orig_idx, "action": "room_category", "scope": "similar",
                    "object_id": roid, "rule_id": cand["rule_id"], "rule_cand": cand,
                    "label": f"{vw.get('title') or ''} · {_eff_room_desc(r)}".strip(" ·"),
                    "before": before_cat, "after": cat, "extra_room": extra_room,
                })

        elif action == "door_sides":
            did = _resolve_door_oid(ctx, act.get("object_id"), anchor)
            if not did:
                raise ApplyChangeError(422, "target_not_found", f"本图纸没有编号为 {act.get('object_id') or '空'} 的门")
            vw, pv, d = ctx["door_idx"][did]
            before_desc = _door_desc(pv, d)
            if scope == "single":
                new_sides, _cur_sides = _resolve_single_door_sides(ctx, pv, d, uc_doors, act)
                uc_doors[did] = {"sides": new_sides}
                new_cfm.setdefault("doors", {})[did] = {"sides": new_sides}
                after_desc = _format_sides_readable(new_sides, pv)
                plan_actions.append({
                    "orig_idx": orig_idx, "action": "door_sides", "scope": "single",
                    "object_id": did, "rule_id": None, "label": f"{vw.get('title') or ''} · {before_desc}".strip(" ·"),
                    "before": before_desc, "after": after_desc, "confirm_door": {did: {"sides": new_sides}},
                })
            else:
                raw_target = (act.get("category") or "").strip()
                if not raw_target and isinstance(act.get("sides"), list):
                    for s in act["sides"]:
                        s_norm = "阳台/平台" if s == "阳台" else corrections.DOOR_SIDE_ALIASES.get(str(s), str(s))
                        if s_norm in check_rules.DOOR_RULE_TARGETS:
                            raw_target = s_norm
                            break
                raw_target = "阳台/平台" if raw_target == "阳台" else raw_target
                if not raw_target:
                    raise ApplyChangeError(422, "invalid_door_side", "同类门修改请指定目标类别（室外 / 阳台/平台 / 柜体 / 识别房间），或改用 scope='single'")
                if created_rule_cnt + existing_cnt >= check_rules.PROJECT_RULE_LIMIT:
                    raise ApplyChangeError(409, "rule_limit", f"核对口径已达上限（{check_rules.PROJECT_RULE_LIMIT} 条）")
                orig_d = ctx["orig_doors"].get(did, d)
                try:
                    vw_d, pv_d, d_obj, orig_d_obj, target, cond, info = check_rules._lookup_door_in_analysis(
                        ctx["analysis"], ctx["orig_analysis"], did,
                        confirm_data=new_cfm, uc_rooms=uc_rooms, uobj=uobj, raw_target=raw_target,
                    )
                except check_rules.CheckRuleError as e:
                    raise ApplyChangeError(422, e.code, f"{e.message}；如只需改这一扇门请传 scope='single'")
                if (did, target) in seen_door_sim:
                    continue
                seen_door_sim.add((did, target))
                cand = check_rules._build_door_rule_candidate(
                    ctx["t"], ctx["series_id"], ctx["project_id"], ctx["last_ver"],
                    vw_d, pv_d, d_obj, orig_d_obj, target, cond, info, rule_scope_for_sim, act.get("reason"),
                )
                created_rule_cnt += 1
                plan_actions.append({
                    "orig_idx": orig_idx, "action": "door_sides", "scope": "similar",
                    "object_id": did, "rule_id": cand["rule_id"], "rule_cand": cand,
                    "label": f"{vw.get('title') or ''} · {before_desc}".strip(" ·"),
                    "before": before_desc, "after": target,
                })

        elif action == "waive":
            rid = _norm_rule_id(act.get("rule_id") or "")
            if not rid and act.get("item_key"):
                rid = _norm_rule_id(str(act["item_key"]).split("|")[0])
            raw_oid = act.get("object_id")
            if not raw_oid and act.get("item_key") and "|" in str(act["item_key"]):
                raw_oid = str(act["item_key"]).split("|")[1]
            r_res, it = _resolve_waive_item(ctx, rid, raw_oid, anchor)
            rid = r_res["id"]
            item_oid = it["object_id"]
            if (rid, item_oid) in seen_waive:
                continue
            seen_waive.add((rid, item_oid))
            if created_rule_cnt + existing_cnt >= check_rules.PROJECT_RULE_LIMIT:
                raise ApplyChangeError(409, "rule_limit", f"核对口径已达上限（{check_rules.PROJECT_RULE_LIMIT} 条）")
            if scope == "single":
                loc = it.get("location") or {}
                vtitle = loc.get("view") or ""
                loc_txt = loc.get("text") or it.get("item") or item_oid
                t_desc = it.get("item") or item_oid
                cond = {"rule_id": rid, "target_type": "single", "object_id": item_oid, "target_desc": t_desc}
                target_info = {
                    "target_type": "single", "rule_id": rid, "item_object_id": item_oid,
                    "view_id": "", "view_title": vtitle, "location_text": loc_txt,
                    "target_desc": t_desc, "conditions": cond,
                }
                cand = check_rules._build_waive_rule_candidate(
                    ctx["t"], ctx["series_id"], ctx["project_id"], ctx["last_ver"],
                    target_info, "series", act.get("reason"),
                )
            else:
                try:
                    lver, _oa, _oorig, _obase, target_info, _src_status = check_rules._lookup_waive_in_analysis(
                        ctx["t"], ctx["code"], ctx["rules"], rid, item_oid,
                    )
                    cand = check_rules._build_waive_rule_candidate(
                        ctx["t"], ctx["series_id"], ctx["project_id"], lver,
                        target_info, rule_scope_for_sim, act.get("reason"),
                    )
                except check_rules.CheckRuleError as e:
                    raise ApplyChangeError(422, e.code, f"{e.message}；如只需跳过这一处请传 scope='single'")
            created_rule_cnt += 1
            plan_actions.append({
                "orig_idx": orig_idx, "action": "waive", "scope": scope,
                "object_id": item_oid, "rule_id": rid, "rule_cand": cand,
                "label": f"{rid} · {it.get('item') or item_oid}",
                "before": it.get("status") or "", "after": "未发现问题",
            })

        elif action == "resolve":
            rid = _norm_rule_id(act.get("rule_id") or "")
            row = _resolve_model_row(ctx, rid, act.get("object_id"), act.get("item_key"), anchor)
            ik = row["key"]
            prev_fb = ctx["fb"].get(ik)
            if prev_fb and prev_fb.get("value") == "resolved":
                before_lbl = "已解决"
            elif prev_fb:
                before_lbl = f"{row['status']}（已标{ {'resolved': '已解决', 'unresolved': '未解决', 'disagree': '不认同'}.get(prev_fb.get('value'), prev_fb.get('value')) }）"
            else:
                before_lbl = f"{row['status']}（未标记处理状态）"
            plan_actions.append({
                "orig_idx": orig_idx, "action": "resolve", "scope": "single",
                "object_id": row["object_id"], "rule_id": row["rule_id"], "item_key": ik,
                "label": f"{row['rule_id']} · {row.get('item') or row['object_id']}",
                "before": before_lbl, "after": "已解决",
                "prev_fb": copy.deepcopy(prev_fb), "note": str(act.get("reason") or "按评论标记已解决")[:drawing_api.NOTE_MAX],
            })

    # 通过 corrections.validate_confirm 确保最终 confirm 集合完全合规（含房间/门）
    if new_cfm != prev_cfm:
        payload_cfm = {
            "rooms": [{"object_id": k, **v} for k, v in (new_cfm.get("rooms") or {}).items()],
            "doors": [{"object_id": k, **v} for k, v in (new_cfm.get("doors") or {}).items()],
        }
        if new_cfm.get("polygons"):
            payload_cfm["polygons"] = new_cfm["polygons"]
        try:
            validated_cfm = corrections.validate_confirm(payload_cfm, ctx["orig_analysis"])
        except corrections.CorrectionError as e:
            raise ApplyChangeError(422, "invalid_confirm", "；".join(e.errors))
    else:
        validated_cfm = new_cfm

    plan_actions.sort(key=lambda x: x["orig_idx"])
    return {
        "ctx": ctx,
        "lead": lead,
        "actions": plan_actions,
        "prev_cfm": prev_cfm,
        "new_cfm": validated_cfm,
    }


def _evac_sig(orig_analysis, cfm, door_applied_map):
    eff = corrections.confirm_with_door_rules(cfm or {}, door_applied_map or {})
    evac_rooms, evac_doors = corrections.evacuation_ids(orig_analysis)
    r_sig = {
        oid: dict(rec)
        for oid, rec in (eff.get("rooms") or {}).items()
        if oid in evac_rooms or rec.get("category") in corrections.EVAC_ROOM_CATEGORIES
    }
    d_sig = {
        did: dict(rec)
        for did, rec in (eff.get("doors") or {}).items()
        if did in evac_doors or any(s in evac_rooms for s in (rec.get("sides") or []))
    }
    return {"rooms": r_sig, "doors": d_sig, "polygons": eff.get("polygons") or {}}


def _needs_evac_rebuild(orig_analysis, prev_cfm, prev_door_rules, new_cfm, new_door_rules, cur_ap_name):
    prev_sig = _evac_sig(orig_analysis, prev_cfm, prev_door_rules)
    new_sig = _evac_sig(orig_analysis, new_cfm, new_door_rules)
    has_new_evac = bool(new_sig["rooms"] or new_sig["doors"] or new_sig["polygons"])
    if prev_sig != new_sig:
        if has_new_evac:
            return "rebuild"
        if cur_ap_name != "analysis.json":
            return "revert"
    return "none"


_REDUNDANT_APPLY_LEAD_RE = re.compile(
    r"(?:^(?:好的[，,、\s]*)?(?:已?按(?:你的|您)?(?:要求|说明|意见)|已(?:为你|帮你|帮您)?(?:处理|修改|更新|调整|标记)|(?:处理|修改)如下)|[：:]\s*$)"
)


def clean_apply_lead(lead):
    """过滤为空、与代码开头"已按你的要求处理："语义重复或以冒号作列表开头的模型引导语。"""
    from .render import clean_lead
    cl = clean_lead(lead)
    if not cl or _REDUNDANT_APPLY_LEAD_RE.search(cl):
        return ""
    return cl


def format_change_line(label, before, after, scope, count=1):
    """格式化单条改动描述：同类带"（同类共 N 处，含这一处）"，禁止输出前后相同的"A → A"。"""
    cnt = count or 1
    scope_note = f"（同类共 {cnt} 处，含这一处）" if scope == "similar" else ""
    b_txt = str(before or "").strip()
    a_txt = str(after or "").strip()
    if b_txt == a_txt:
        return f"{label}：确认为「{a_txt}」{scope_note}"
    return f"{label}：{b_txt} → {a_txt}{scope_note}"


def render_applied_change(items, status="applied", lead=""):
    """由代码按执行结果确定性渲染回复正文（不采纳模型自写结论）。"""
    if status == "processing":
        return "正在按你的要求处理并重新检查图纸，稍后会在下方更新处理结果。"
    if status == "failed":
        return "处理未能完成，审查结果保持不变。"
    lines = ["已按你的要求处理："]
    for it in items:
        text = it.get("text") or format_change_line(
            it.get("label", ""), it.get("before", ""), it.get("after", ""), it.get("scope"), it.get("count") or 1,
        )
        lines.append(f"- {text}")
    body = "\n".join(lines)
    cl = clean_apply_lead(lead)
    return f"{cl}\n\n{body}" if cl else body


def _compute_rejudge_for_state(ctx, rules, new_cfm, new_by_map, version, version_kind, is_cancelled_fn=None):
    """在锁外完成规则评估、必要时的子进程疏散重建与规则判定。"""
    t = ctx["t"]
    task_id = ctx["task_id"]
    series_id = ctx["series_id"]
    code = ctx["code"]
    base = json.loads(t["premise_json"] or "{}")
    prem_eval = ctx["prev_corr"].get("premise") or base
    build_eval = ctx["prev_corr"].get("building") or {}
    uobj = dict(ctx["prev_corr"].get("objects") or {})
    prev_door_rules = ctx["prev_corr"].get("door_check_rules") or {}

    uc_rooms = new_cfm.get("rooms") or {}
    uc_doors = new_cfm.get("doors") or {}
    # 若新 confirm 与上一版 confirm 无变化且上一版有重建图，沿用上一版 analysis；否则以 orig_analysis 为基础评估/重建
    cfm_same = (new_cfm == (ctx["prev_corr"].get("confirm") or {}))
    eval_base = ctx["analysis"] if (cfm_same and ctx["ap"].name != "analysis.json") else ctx["orig_analysis"]

    ev = check_rules.evaluate_rules_for_analysis(
        rules, ctx["exc_map"], eval_base, ctx["orig_analysis"], series_id,
        file_name=t["file_name"] or "", revision=int(t["revision"] or 1), task_id=task_id,
        uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
        premise_dict=prem_eval, building_dict=build_eval,
    )
    applied_map = ev["applied_map"]
    door_applied_map = ev.get("door_applied_map") or {}
    waive_applied_map = ev.get("waive_applied_map") or {}
    merged = check_rules._build_rejudge_merged(
        ctx["prev_corr"], uobj, new_cfm, applied_map, door_applied_map, waive_applied_map=waive_applied_map,
    )

    rb_mode = _needs_evac_rebuild(
        ctx["orig_analysis"], ctx["prev_corr"].get("confirm") or {}, prev_door_rules,
        new_cfm, door_applied_map, ctx["ap"].name,
    )
    work = drawing_api._task_dir(task_id)
    new_digest = None
    analysis = eval_base
    text = ctx["analysis_text"] if eval_base is ctx["analysis"] else ctx["orig_text"]

    if rb_mode == "rebuild":
        dwg_path = work / "input.dwg"
        if not dwg_path.exists():
            raise ApplyChangeError(410, "expired", f"{drawing_api.files_gone_reason(subject='原 DWG 图纸文件', tail='或不存在')}，不能重建疏散模型")
        eff_cfm = corrections.confirm_with_door_rules(new_cfm, door_applied_map)
        overrides = corrections.confirm_to_overrides(ctx["orig_analysis"], eff_cfm)
        out_tmp = work / f"rebuild_comment_v{version}.json"
        a_tmp = work / f"analysis_v{version}.json.tmp"
        a_final = work / f"analysis_v{version}.json"
        use_ai = bool(t["plan_ai"]) and drawing_api.plan_ai_enabled()
        tmo = drawing_api.timeout_s() + (drawing_api.plan_ai_timeout_s() if use_ai else 0)
        rb = drawing_api.run_rebuild_in_child(dwg_path, base, overrides, merged, out_tmp, a_tmp, tmo, plan_ai=use_ai)
        out_tmp.unlink(missing_ok=True)
        if not rb.get("ok") or not a_tmp.exists():
            a_tmp.unlink(missing_ok=True)
            raise ApplyChangeError(504, "rebuild_failed", rb.get("error") or "重建平面与疏散模型失败，请稍后重试")
        if is_cancelled_fn and is_cancelled_fn():
            a_tmp.unlink(missing_ok=True)
            return None
        a_tmp.replace(a_final)
        text = a_final.read_text(encoding="utf-8")
        analysis = json.loads(text)
        new_digest = RC.dumps(RC.digest(analysis))
        ev = check_rules.evaluate_rules_for_analysis(
            rules, ctx["exc_map"], analysis, ctx["orig_analysis"], series_id,
            file_name=t["file_name"] or "", revision=int(t["revision"] or 1), task_id=task_id,
            uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
            premise_dict=prem_eval, building_dict=build_eval,
        )
        applied_map = ev["applied_map"]
        door_applied_map = ev.get("door_applied_map") or {}
        waive_applied_map = ev.get("waive_applied_map") or {}
        merged = check_rules._build_rejudge_merged(
            ctx["prev_corr"], uobj, new_cfm, applied_map, door_applied_map, waive_applied_map=waive_applied_map,
        )
        res = attach_clauses(worker_judge(text, base, merged)[0])
    elif rb_mode == "revert":
        text = ctx["orig_text"]
        analysis = ctx["orig_analysis"]
        new_digest = RC.dumps(RC.digest(analysis))
        res = attach_clauses(worker_judge(text, base, merged)[0])
    else:
        res = attach_clauses(worker_judge(text, base, merged)[0])
        if ctx["ap"].name != "analysis.json":
            (work / f"analysis_v{version}.json").write_text(text, encoding="utf-8")

    res = drawing_api.explain_result(res, t, later=True)
    chg = corrections.changes(analysis, merged, base)
    v0_res = drawing_api._version_result(task_id, 0) or res
    cdiff = drawing_api._confirm_diff(v0_res, res)
    res.update(version=version, version_kind=version_kind, corrections=chg, confirm_diff=cdiff)
    if applied_map or door_applied_map or waive_applied_map or ev["not_applied_items"] or ev["excluded_items"] or ev["conflicts"]:
        active_in_scope = [ru for ru in rules if ru["status"] == "active" and check_rules._rule_in_scope(ru, series_id)]
        res["check_rules"] = check_rules.build_result_check_rules_summary(
            ev, v0_res, res, active_in_scope, orig_analysis=ctx["orig_analysis"], code=code,
        )
    if t["parent_task_id"]:
        res["recheck"] = drawing_api._compare_with_parent(t, res, new_digest or t["digest_json"], t["whole_status"])
    elif (ctx["prev_res"] or {}).get("recheck"):
        res["recheck"] = ctx["prev_res"]["recheck"]

    return {
        "analysis": analysis,
        "ev": ev,
        "merged": merged,
        "res": res,
        "chg": chg,
        "new_digest": new_digest,
        "rebuilt": rb_mode == "rebuild",
    }


def _enrich_item_counts(act, ev, new_res, prev_res):
    scope = act["scope"]
    if scope != "similar":
        return 1
    rid = (act.get("rule_cand") or {}).get("rule_id") or act.get("rule_id")
    by_r = (ev.get("by_rule") or {}).get(rid) or {}
    return max(1, len(by_r.get("applied") or []))


def _commit_single_transaction(
    task_id, code, actor, version, version_kind, res, stored_corr, chg, new_digest,
    cfm, confirm_changed, cfm_meta, rebuilt_confirmed,
    created_rules, deleted_rule_ids, resolve_items, undo_feedbacks,
    change_rec, event_kind, event_summary, project_id, series_id, prev_res,
    later_explain,
):
    """在同一个 SQLite 事务内原子写入口径、版本、任务摘要、反馈、改动记录与项目事件。"""
    from drawing.revise.export import build_rows
    now = time.time()
    # 先算出结论变化的反馈重置条目
    fb_reset_keys = []
    if prev_res is not None:
        before_st = {r["key"]: r["status"] for r in build_rows(prev_res)}
        after_st = {r["key"]: r["status"] for r in build_rows(res)}
        skip_keys = {it["item_key"] for it in resolve_items} | {k for k, _ in undo_feedbacks}
        with store._lock, store._conn() as c:
            rows = c.execute(
                "SELECT item_key, value FROM drawing_item_feedback WHERE task_id=? ORDER BY id", (task_id,),
            ).fetchall()
        live = {}
        for r in rows:
            live[r["item_key"]] = r["value"]
        fb_reset_keys = [k for k, v in live.items() if v and k not in skip_keys and (k not in after_st or before_st.get(k) != after_st[k])]

    snap_pi = drawing_api._current_project_info(drawing_api._task(task_id))
    snap_json = json.dumps(snap_pi, ensure_ascii=False) if snap_pi is not None else None

    with store._lock, store._conn() as c:
        for ru in created_rules:
            check_rules._insert_rule_in_conn(c, code, ru)
        for drid in deleted_rule_ids:
            c.execute("DELETE FROM check_rule_exclusions WHERE rule_id=?", (drid,))
            c.execute("DELETE FROM check_rules WHERE rule_id=?", (drid,))

        c.execute(
            "INSERT OR REPLACE INTO drawing_versions(task_id, version, kind, created_at, corrections_json, changes_json, "
            "overall, summary_json, result_json, project_info_json, actor) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_id, version, version_kind, now,
                json.dumps(stored_corr or {}, ensure_ascii=False),
                json.dumps(chg or [], ensure_ascii=False),
                res.get("overall") or "",
                json.dumps(res.get("summary", {}), ensure_ascii=False),
                json.dumps(res, ensure_ascii=False, default=str),
                snap_json, actor or None,
            ),
        )

        upd = {
            "overall": res.get("overall") or "",
            "summary_json": json.dumps(res.get("summary", {}), ensure_ascii=False),
            "item_counts_json": json.dumps(drawing_api.item_counts(res), ensure_ascii=False),
        }
        if new_digest is not None:
            upd["digest_json"] = new_digest
        if confirm_changed:
            upd["confirm_json"] = json.dumps(cfm, ensure_ascii=False)
            upd["confirm_meta_json"] = json.dumps(cfm_meta, ensure_ascii=False)
        if rebuilt_confirmed:
            upd["confirm_version"] = version

        # 反馈变更（重判清空 + resolve / undo 恢复）与 feedback_counts_json 一并在同一事务写入
        if fb_reset_keys:
            c.executemany(
                "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at) "
                "VALUES (?,?,NULL,'结论变化，反馈清空',?,?)",
                [(task_id, k, version, now) for k in fb_reset_keys],
            )
        for it in resolve_items:
            c.execute(
                "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source, proposal_json, proposal_dismissed) "
                "VALUES (?,?,?,?,?,?,'comment',NULL,0)",
                (task_id, it["item_key"], "resolved", it["note"], version, now),
            )
        for ik, prev_fb in undo_feedbacks:
            if prev_fb:
                c.execute(
                    "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (task_id, ik, prev_fb.get("value"), prev_fb.get("note") or "", version, now, prev_fb.get("source") or "manual"),
                )
            else:
                c.execute(
                    "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source) "
                    "VALUES (?,?,NULL,'撤销按评论标记已解决',?,?,'comment')",
                    (task_id, ik, version, now),
                )

        if fb_reset_keys or resolve_items or undo_feedbacks:
            fb_rows = c.execute(
                "SELECT item_key, value, source FROM drawing_item_feedback WHERE task_id=? ORDER BY id", (task_id,),
            ).fetchall()
            last_fb = {r["item_key"]: r for r in fb_rows}
            counts = {k: 0 for k in drawing_api.FEEDBACK_VALUES}
            counts["resolved_by_recheck"] = 0
            for r in last_fb.values():
                val = r["value"]
                if not val or val not in counts:
                    continue
                counts[val] += 1
                if val == "resolved" and (r["source"] or "manual") == "recheck":
                    counts["resolved_by_recheck"] += 1
            upd["feedback_counts_json"] = json.dumps(counts, ensure_ascii=False)

        cols = ", ".join(f"{k}=?" for k in upd)
        c.execute(f"UPDATE drawing_tasks SET {cols} WHERE task_id=?", (*upd.values(), task_id))

        if change_rec["mode"] == "insert":
            c.execute(
                "INSERT INTO drawing_comment_changes("
                "change_id, task_id, session_id, thread_id, turn_id, actor, version, status, "
                "actions_json, items_json, created_rules_json, prev_confirm_json, new_confirm_json, "
                "prev_feedbacks_json, new_feedbacks_json, created_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    change_rec["change_id"], task_id, change_rec.get("session_id"), change_rec.get("thread_id"),
                    change_rec.get("turn_id"), actor, version, "applied",
                    json.dumps(change_rec["actions_meta"], ensure_ascii=False),
                    json.dumps(change_rec["items"], ensure_ascii=False),
                    json.dumps(change_rec["created_rule_ids"], ensure_ascii=False),
                    json.dumps(change_rec["prev_confirm"], ensure_ascii=False),
                    json.dumps(change_rec["new_confirm"], ensure_ascii=False),
                    json.dumps(change_rec["prev_feedbacks"], ensure_ascii=False),
                    json.dumps(change_rec["new_feedbacks"], ensure_ascii=False),
                    now,
                ),
            )
        elif change_rec["mode"] == "update_done":
            # 后台补出链路中，turns.answer 尚未更新前保持 status='processing'，避免 /comments 提前看到 applied 而停掉轮询；
            # 最终状态由 attach_background_completion 在更新 turns.answer 的同一事务内一并置为 'applied'（同步模式由 bind_change_turn 置为 'applied'）。
            c.execute(
                "UPDATE drawing_comment_changes SET version=?, items_json=?, "
                "created_rules_json=?, prev_confirm_json=?, new_confirm_json=?, prev_feedbacks_json=?, new_feedbacks_json=?, error=NULL "
                "WHERE change_id=?",
                (
                    version,
                    json.dumps(change_rec["items"], ensure_ascii=False),
                    json.dumps(change_rec["created_rule_ids"], ensure_ascii=False),
                    json.dumps(change_rec["prev_confirm"], ensure_ascii=False),
                    json.dumps(change_rec["new_confirm"], ensure_ascii=False),
                    json.dumps(change_rec["prev_feedbacks"], ensure_ascii=False),
                    json.dumps(change_rec["new_feedbacks"], ensure_ascii=False),
                    change_rec["change_id"],
                ),
            )
        elif change_rec["mode"] == "undo":
            c.execute(
                "UPDATE drawing_comment_changes SET status='undone', undone_at=?, undone_by=?, undo_version=? WHERE change_id=?",
                (now, actor, version, change_rec["change_id"]),
            )

        if project_id:
            events.record_in_conn(
                c, project_id, actor, event_kind, event_summary,
                {"task_id": task_id, "series_id": series_id, "version": version, "change_id": change_rec["change_id"]},
                series_id=series_id, now=now,
            )

    if later_explain:
        drawing_api._explain_later(task_id, version, drawing_api._task(task_id))


def execute_prepared(
    prep, actor, session_id=None, thread_id=None, turn_id=None,
    is_cancelled_fn=None, existing_change_id=None,
):
    """执行已校验的修改计划；全部分析/重建与 DB 落库在单个事务里只生成 1 个版本。"""
    ctx = prep["ctx"]
    task_id = ctx["task_id"]
    code = ctx["code"]
    t = ctx["t"]
    actions = prep["actions"]
    created_rules = [a["rule_cand"] for a in actions if a.get("rule_cand")]
    rules_for_eval = list(ctx["rules"]) + list(created_rules)

    # confirm_by 更新
    new_by = copy.deepcopy(ctx["prev_corr"].get("confirm_by") or {})
    for a in actions:
        for oid in (a.get("confirm_room") or a.get("extra_room") or {}):
            new_by.setdefault("rooms", {})[oid] = actor
        for did in (a.get("confirm_door") or {}):
            new_by.setdefault("doors", {})[did] = actor

    version = ctx["last_ver"] + 1
    apply_n = sum(1 for r in ctx["vs_rows"] if str(r["kind"] or "").startswith("按评论处理")) + 1
    version_kind = f"按评论处理（第 {apply_n} 次）"

    has_rule_or_confirm = bool(created_rules or prep["new_cfm"] != prep["prev_cfm"])
    if has_rule_or_confirm:
        rejudged = _compute_rejudge_for_state(
            ctx, rules_for_eval, prep["new_cfm"], new_by, version, version_kind, is_cancelled_fn=is_cancelled_fn,
        )
        if rejudged is None:
            return None
        res = rejudged["res"]
        ev = rejudged["ev"]
        merged = rejudged["merged"]
        chg = rejudged["chg"]
        analysis = rejudged["analysis"]
        new_digest = rejudged["new_digest"]
    else:
        # 纯 resolve：生成 1 个判定版本（结论与输入不变，只推进版本与写反馈）
        res = copy.deepcopy(ctx["prev_res"])
        res.update(version=version, version_kind=version_kind)
        ev = {"by_rule": {}}
        merged = copy.deepcopy(ctx["prev_corr"])
        chg = ctx["prev_res"].get("corrections") or []
        analysis = ctx["analysis"]
        new_digest = None
        if ctx["ap"].name != "analysis.json":
            (drawing_api._task_dir(task_id) / f"analysis_v{version}.json").write_text(ctx["analysis_text"], encoding="utf-8")

    if is_cancelled_fn and is_cancelled_fn():
        return None

    change_id = existing_change_id or f"chg_{uuid.uuid4().hex[:12]}"
    items_out = []
    resolve_items = []
    prev_fbs = {}
    new_fbs = []
    for a in actions:
        cnt = _enrich_item_counts(a, ev, res, ctx["prev_res"])
        after_val = a["after"]
        if a["action"] == "waive" and a.get("rule_id") == "R10":
            r10_blk = next((r for r in (res.get("rules") or []) if r.get("id") == "R10"), None)
            r10_it = next((x for x in (r10_blk or {}).get("items") or [] if x.get("object_id") == a["object_id"]), None)
            if r10_it and r10_it.get("status"):
                after_val = r10_it["status"]
        text = format_change_line(a["label"], a["before"], after_val, a["scope"], cnt)
        items_out.append({
            "action": a["action"],
            "scope": a["scope"],
            "object_id": a["object_id"],
            "rule_id": a.get("rule_id"),
            "label": a["label"],
            "before": a["before"],
            "after": after_val,
            "count": cnt,
            "text": text,
        })
        if a["action"] == "resolve":
            resolve_items.append(a)
            prev_fbs[a["item_key"]] = a.get("prev_fb")
            new_fbs.append(a["item_key"])

    if (res.get("recheck") or {}).get("available") and has_rule_or_confirm:
        drawing_api._auto_feedback(t["parent_task_id"], res["recheck"])

    confirm_changed = prep["new_cfm"] != prep["prev_cfm"]
    cfm_meta = drawing_api._build_confirm_meta(analysis, prep["new_cfm"]) if confirm_changed else None
    stored = {**merged, "confirm_by": new_by} if (new_by and merged.get("confirm")) else merged
    later_explain = drawing_api._explain_generating(res) and drawing_api._explain_reserve(task_id, version)

    # 引导语统一由上层 core 经 render.compose 渲染，避免模型引导语在工具正文与回复层重复拼出两次
    summary_txt = render_applied_change(items_out, status="applied", lead="")
    rebuilt_confirmed = has_rule_or_confirm and bool(new_digest) and (t["confirm_status"] or "skipped") == "confirmed"

    # 记录每间房/门改动的原始 confirm 快照（用于精准撤销，不误伤其他确认）
    touched_rooms = {
        oid: prep["prev_cfm"].get("rooms", {}).get(oid)
        for a in actions for oid in ((a.get("confirm_room") or a.get("extra_room") or {}).keys())
    }
    touched_doors = {
        did: prep["prev_cfm"].get("doors", {}).get(did)
        for a in actions for did in ((a.get("confirm_door") or {}).keys())
    }
    touched_by_rooms = {
        oid: (ctx["prev_corr"].get("confirm_by") or {}).get("rooms", {}).get(oid)
        for oid in touched_rooms
    }
    touched_by_doors = {
        did: (ctx["prev_corr"].get("confirm_by") or {}).get("doors", {}).get(did)
        for did in touched_doors
    }

    _commit_single_transaction(
        task_id=task_id, code=code, actor=actor, version=version, version_kind=version_kind,
        res=res, stored_corr=stored, chg=chg, new_digest=new_digest,
        cfm=prep["new_cfm"], confirm_changed=confirm_changed, cfm_meta=cfm_meta,
        rebuilt_confirmed=rebuilt_confirmed,
        created_rules=created_rules, deleted_rule_ids=[],
        resolve_items=resolve_items, undo_feedbacks=[],
        change_rec={
            "mode": "update_done" if existing_change_id else "insert",
            "change_id": change_id,
            "session_id": session_id,
            "thread_id": thread_id,
            "turn_id": turn_id,
            "actions_meta": [{"action": a["action"], "scope": a["scope"], "object_id": a["object_id"], "rule_id": a.get("rule_id")} for a in actions],
            "items": items_out,
            "created_rule_ids": [ru["rule_id"] for ru in created_rules],
            "prev_confirm": {"rooms": touched_rooms, "doors": touched_doors, "by_rooms": touched_by_rooms, "by_doors": touched_by_doors},
            "new_confirm": {"rooms": list(touched_rooms.keys()), "doors": list(touched_doors.keys())},
            "prev_feedbacks": prev_fbs,
            "new_feedbacks": new_fbs,
        },
        event_kind="comment_apply_change",
        event_summary=f"按评论处理（第 {apply_n} 次）：" + "；".join(it["text"] for it in items_out[:3]),
        project_id=ctx["project_id"], series_id=ctx["series_id"], prev_res=ctx["prev_res"],
        later_explain=later_explain,
    )

    affected_tasks = []
    if created_rules and ctx["project_id"] and any(ru["scope"] == "project" for ru in created_rules):
        affected_tasks, _ = check_rules._rejudge_other_tasks(code, ctx["project_id"], "project", source_task_id=task_id)

    applied_change = {
        "change_id": change_id,
        "task_id": task_id,
        "version": version,
        "version_kind": version_kind,
        "status": "applied",
        "actor": actor,
        "items": items_out,
        "undo_allowed": True,
        "affected_tasks": affected_tasks,
    }
    return {
        "status": "ok",
        "text": summary_txt,
        "payload": {"task_id": task_id, "version": version, "version_kind": version_kind},
        "applied_change": applied_change,
    }


def reserve_processing_change(prep, actor, session_id=None, thread_id=None):
    """超出本轮预算时预占一条 processing 记录，后台线程完成后回写结果。"""
    change_id = f"chg_{uuid.uuid4().hex[:12]}"
    now = time.time()
    ctx = prep["ctx"]
    with store._lock, store._conn() as c:
        c.execute(
            "INSERT INTO drawing_comment_changes("
            "change_id, task_id, session_id, thread_id, actor, status, actions_json, created_at"
            ") VALUES (?,?,?,?,?,'processing',?,?)",
            (
                change_id, ctx["task_id"], session_id, thread_id, actor,
                json.dumps([{"action": a["action"], "scope": a["scope"], "object_id": a["object_id"], "rule_id": a.get("rule_id")} for a in prep["actions"]], ensure_ascii=False),
                now,
            ),
        )
    return {
        "change_id": change_id,
        "task_id": ctx["task_id"],
        "version": None,
        "version_kind": None,
        "status": "processing",
        "actor": actor,
        "items": [],
        "undo_allowed": False,
    }


def bind_change_turn(change_id, turn_id, thread_id=None, mark_applied=False):
    if not change_id or not turn_id:
        return
    with store._lock, store._conn() as c:
        if mark_applied:
            if thread_id is not None:
                c.execute(
                    "UPDATE drawing_comment_changes SET turn_id=?, thread_id=?, status='applied' WHERE change_id=?",
                    (turn_id, str(thread_id), change_id),
                )
            else:
                c.execute(
                    "UPDATE drawing_comment_changes SET turn_id=?, status='applied' WHERE change_id=?",
                    (turn_id, change_id),
                )
        elif thread_id is not None:
            c.execute("UPDATE drawing_comment_changes SET turn_id=?, thread_id=? WHERE change_id=?", (turn_id, str(thread_id), change_id))
        else:
            c.execute("UPDATE drawing_comment_changes SET turn_id=? WHERE change_id=?", (turn_id, change_id))


def delete_change_record(change_id):
    if not change_id:
        return
    with store._lock, store._conn() as c:
        c.execute("DELETE FROM drawing_comment_changes WHERE change_id=?", (change_id,))


_pending_bg_completions = {}


def _apply_completion_in_conn(c, change_id, turn_id, thread_id=None, res=None, err=None, lead="", note=""):
    """在已持 store._lock 的事务里原子回写 turns 与 drawing_comment_changes；若 full_json 尚未落库则返回 False，保持 processing 等落库时补齐。"""
    if err is not None:
        row = c.execute("SELECT full_json FROM turns WHERE id=?", (turn_id,)).fetchone()
        if not row or not row["full_json"]:
            return False
        err_msg = getattr(err, "message", None) or str(err)
        fail_text = f"按评论修改未能完成：{err_msg}"
        full = json.loads(row["full_json"])
        if full.get("my_rule"):
            from . import my_rule_comments
            fail_text += "\n\n" + my_rule_comments.render(full["my_rule"])
        full["answer"] = fail_text
        full["drawing"] = {**(full.get("drawing") or {}), "status": "error"}
        full["structured"] = {"kind": "drawing", "text": fail_text, **full["drawing"]}
        full["applied_change"] = {**(full.get("applied_change") or {}), "status": "failed", "error": err_msg[:300]}
        c.execute(
            "UPDATE turns SET answer=?, full_json=? WHERE id=?",
            (fail_text, json.dumps(full, ensure_ascii=False), turn_id),
        )
        c.execute("UPDATE drawing_comment_changes SET status='failed', error=? WHERE change_id=?", (err_msg[:300], change_id))
        return True
    if res is None:
        c.execute("DELETE FROM drawing_comment_changes WHERE change_id=?", (change_id,))
        return True
    row = c.execute("SELECT full_json FROM turns WHERE id=?", (turn_id,)).fetchone()
    if not row or not row["full_json"]:
        return False
    from .render import compose
    full = json.loads(row["full_json"])
    body = res["text"]
    if full.get("my_rule"):
        from . import my_rule_comments
        body += "\n\n" + my_rule_comments.render(full["my_rule"])
    ans_txt = compose(body, clean_apply_lead(lead), note)
    full["answer"] = ans_txt
    full["drawing"] = {**(full.get("drawing") or {}), "status": "ok", "version": res["payload"]["version"]}
    full["structured"] = {"kind": "drawing", "text": body, **full["drawing"]}
    full["applied_change"] = res["applied_change"]
    c.execute(
        "UPDATE turns SET answer=?, full_json=? WHERE id=?",
        (ans_txt, json.dumps(full, ensure_ascii=False), turn_id),
    )
    if thread_id is not None:
        c.execute(
            "UPDATE drawing_comment_changes SET turn_id=?, thread_id=?, status='applied' WHERE change_id=?",
            (turn_id, str(thread_id), change_id),
        )
    else:
        c.execute(
            "UPDATE drawing_comment_changes SET turn_id=?, status='applied' WHERE change_id=?",
            (turn_id, change_id),
        )
    return True


def _flush_pending_completion_in_conn(c, turn_id):
    pending = _pending_bg_completions.pop(turn_id, None)
    if pending:
        _apply_completion_in_conn(c, **pending)


store.register_full_result_hook(_flush_pending_completion_in_conn)


def attach_background_completion(change_id, fut, turn_id, thread_id=None, lead="", note=""):
    """把后台执行中的 Future 绑定到已落库的 turn；Future 完成时在同一事务里回写 turns.answer / full_json 并置 status='applied'。
    若绑定时 Future 已完成则立即同步执行回写；若调用时 turn 尚未写完 full_json 则保持 processing 并在 save_full_result 时同事务补写。"""

    def _apply_done(f):
        res, err = None, None
        try:
            res = f.result()
        except Exception as e:  # noqa: BLE001
            err = e
        payload = {
            "change_id": change_id,
            "turn_id": turn_id,
            "thread_id": thread_id,
            "res": res,
            "err": err,
            "lead": lead,
            "note": note,
        }
        with store._lock, store._conn() as c:
            if not _apply_completion_in_conn(c, **payload):
                _pending_bg_completions[turn_id] = payload

    if fut.done():
        _apply_done(fut)
    else:
        fut.add_done_callback(_apply_done)


def _can_undo(change_actor, viewer, project_owner, task_owner):
    if mode.is_local():
        return True
    if change_actor and viewer == change_actor:
        return True
    if project_owner and viewer == project_owner:
        return True
    if not project_owner and task_owner and viewer == task_owner:
        return True
    return False


def undo_comment_change(task_id, change_id, code, base_version=None):
    """撤销一次按评论自主修改：删建的口径、还原确认与反馈、重新判定生成新版本，回到修改前结论。"""
    t = drawing_api._task(task_id)
    if t is None or not members.task_access(t, code):
        raise ApplyChangeError(404, "task_not_found", "没有这个图纸任务，或任务不属于当前账号")
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT * FROM drawing_comment_changes WHERE change_id=? AND task_id=?",
            (change_id, task_id),
        ).fetchone()
        if row is None:
            raise ApplyChangeError(404, "change_not_found", "没有找到这条按评论修改记录")
        _, series_id, project_id = check_rules._drawing_context(c, task_id, code)
        p_owner = None
        if project_id:
            pr = c.execute("SELECT owner FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (project_id,)).fetchone()
            p_owner = pr["owner"] if pr else None

    if not _can_undo(row["actor"] or "", code, p_owner, t["code"] or ""):
        raise ApplyChangeError(403, "owner_only", "只有这条评论的作者或项目所有者可以撤销这次改动")
    if row["status"] == "undone":
        raise ApplyChangeError(409, "already_undone", "这次改动已经撤销过")
    if row["status"] != "applied":
        raise ApplyChangeError(409, "change_not_ready", "这次改动仍在处理中或未能生效，暂时不能撤销")

    st = collab.stale_task(task_id, base_version)
    if st:
        raise ApplyChangeError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_version=st["latest_version"])

    ctx = _load_task_state(task_id, code)
    deleted_ids = json.loads(row["created_rules_json"] or "[]")
    deleted_set = set(deleted_ids)
    deleted_project_scope = any(ru["rule_id"] in deleted_set and ru["scope"] == "project" for ru in ctx["rules"])
    rules_after = [ru for ru in ctx["rules"] if ru["rule_id"] not in deleted_set]

    prev_cfm_snap = json.loads(row["prev_confirm_json"] or "{}")
    new_cfm = copy.deepcopy(ctx["prev_corr"].get("confirm") or {})
    new_by = copy.deepcopy(ctx["prev_corr"].get("confirm_by") or {})
    for oid, old_val in (prev_cfm_snap.get("rooms") or {}).items():
        if old_val is None:
            (new_cfm.get("rooms") or {}).pop(oid, None)
        else:
            new_cfm.setdefault("rooms", {})[oid] = old_val
    for did, old_val in (prev_cfm_snap.get("doors") or {}).items():
        if old_val is None:
            (new_cfm.get("doors") or {}).pop(did, None)
        else:
            new_cfm.setdefault("doors", {})[did] = old_val
    for oid, old_by in (prev_cfm_snap.get("by_rooms") or {}).items():
        if old_by is None:
            (new_by.get("rooms") or {}).pop(oid, None)
        else:
            new_by.setdefault("rooms", {})[oid] = old_by
    for did, old_by in (prev_cfm_snap.get("by_doors") or {}).items():
        if old_by is None:
            (new_by.get("doors") or {}).pop(did, None)
        else:
            new_by.setdefault("doors", {})[did] = old_by

    version = ctx["last_ver"] + 1
    undo_n = sum(1 for r in ctx["vs_rows"] if str(r["kind"] or "").startswith("撤销按评论处理")) + 1
    version_kind = f"撤销按评论处理（第 {undo_n} 次）"

    has_rejudge_changes = bool(deleted_ids or new_cfm != (ctx["prev_corr"].get("confirm") or {}))
    if has_rejudge_changes:
        rejudged = _compute_rejudge_for_state(ctx, rules_after, new_cfm, new_by, version, version_kind)
        res = rejudged["res"]
        merged = rejudged["merged"]
        chg = rejudged["chg"]
        analysis = rejudged["analysis"]
        new_digest = rejudged["new_digest"]
    else:
        res = copy.deepcopy(ctx["prev_res"])
        res.update(version=version, version_kind=version_kind)
        merged = copy.deepcopy(ctx["prev_corr"])
        chg = ctx["prev_res"].get("corrections") or []
        analysis = ctx["analysis"]
        new_digest = None
        if ctx["ap"].name != "analysis.json":
            (drawing_api._task_dir(task_id) / f"analysis_v{version}.json").write_text(ctx["analysis_text"], encoding="utf-8")

    prev_fbs = json.loads(row["prev_feedbacks_json"] or "{}")
    new_fbs = json.loads(row["new_feedbacks_json"] or "[]")
    undo_feedbacks = [(ik, prev_fbs.get(ik)) for ik in new_fbs]

    confirm_changed = new_cfm != (ctx["prev_corr"].get("confirm") or {})
    cfm_meta = drawing_api._build_confirm_meta(analysis, new_cfm) if confirm_changed else None
    stored = {**merged, "confirm_by": new_by} if (new_by and merged.get("confirm")) else merged
    later_explain = drawing_api._explain_generating(res) and drawing_api._explain_reserve(task_id, version)
    rebuilt_confirmed = has_rejudge_changes and bool(new_digest) and (t["confirm_status"] or "skipped") == "confirmed"

    items_old = json.loads(row["items_json"] or "[]")
    summary = f"撤销按评论处理（第 {undo_n} 次）：" + "；".join(it.get("label", "") for it in items_old[:3])

    _commit_single_transaction(
        task_id=task_id, code=code, actor=code, version=version, version_kind=version_kind,
        res=res, stored_corr=stored, chg=chg, new_digest=new_digest,
        cfm=new_cfm, confirm_changed=confirm_changed, cfm_meta=cfm_meta,
        rebuilt_confirmed=rebuilt_confirmed,
        created_rules=[], deleted_rule_ids=deleted_ids,
        resolve_items=[], undo_feedbacks=undo_feedbacks,
        change_rec={"mode": "undo", "change_id": change_id},
        event_kind="comment_undo_change", event_summary=summary,
        project_id=project_id, series_id=series_id, prev_res=ctx["prev_res"],
        later_explain=later_explain,
    )

    if row["turn_id"]:
        with store._lock, store._conn() as c:
            tr = c.execute("SELECT full_json FROM turns WHERE id=?", (row["turn_id"],)).fetchone()
            if tr and tr["full_json"]:
                full = json.loads(tr["full_json"])
                ac = full.get("applied_change")
                if isinstance(ac, dict):
                    ac["status"] = "undone"
                    ac["undo_version"] = version
                    ac["undone_by"] = code
                    c.execute("UPDATE turns SET full_json=? WHERE id=?", (json.dumps(full, ensure_ascii=False), row["turn_id"]))

    if deleted_project_scope and project_id:
        check_rules._rejudge_other_tasks(code, project_id, "project", source_task_id=task_id)

    payload = drawing_api.task_payload(task_id, code)
    return {
        **payload,
        "undone_change": {"change_id": change_id, "status": "undone", "undo_version": version, "undone_by": code},
    }


def _load_comment_changes_with_conn(c, sid):
    srow = c.execute("SELECT invite_code, project_id, drawing_series_id FROM sessions WHERE id=?", (sid,)).fetchone()
    p_owner = None
    if srow and srow["project_id"]:
        pr = c.execute("SELECT owner FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (srow["project_id"],)).fetchone()
        p_owner = pr["owner"] if pr else None
    rows = c.execute(
        "SELECT c.*, dt.code AS task_owner FROM drawing_comment_changes c "
        "LEFT JOIN drawing_tasks dt ON dt.task_id = c.task_id "
        "WHERE c.session_id=? ORDER BY c.created_at",
        (sid,),
    ).fetchall()
    return (dict(srow) if srow else None), p_owner, [dict(r) for r in rows]


def _apply_comment_changes_decoration(threads, viewer, srow, p_owner, rows):
    by_turn = {r["turn_id"]: r for r in rows if r["turn_id"]}
    by_cid = {r["change_id"]: r for r in rows}
    task_owner_fb = (srow["invite_code"] if srow else "") or ""

    for th in threads:
        for t in th.get("turns") or []:
            res = t.get("result")
            if not isinstance(res, dict):
                continue
            ac = res.get("applied_change")
            r = by_turn.get(t.get("turn_id")) or (by_cid.get(ac.get("change_id")) if isinstance(ac, dict) else None)
            if r is None:
                if isinstance(ac, dict):
                    ac["undo_allowed"] = _can_undo(ac.get("actor") or "", viewer, p_owner, task_owner_fb) and ac.get("status") == "applied"
                continue
            items = json.loads(r["items_json"] or "[]")
            eff_status = ac.get("status") if (r["status"] == "processing" and isinstance(ac, dict) and ac.get("status") == "applied") else r["status"]
            ac_new = {
                **(ac if isinstance(ac, dict) else {}),
                "change_id": r["change_id"],
                "task_id": r["task_id"],
                "version": r["version"],
                "undo_version": r["undo_version"],
                "status": eff_status,
                "actor": r["actor"] or "",
                "items": items,
                "undone_at": r["undone_at"],
                "undone_by": r["undone_by"] or "",
                "undo_allowed": eff_status == "applied" and _can_undo(r["actor"] or "", viewer, p_owner, r["task_owner"] or task_owner_fb),
            }
            if r["error"]:
                ac_new["error"] = r["error"]
            res["applied_change"] = ac_new
    return threads


def load_decorated_comment_threads(sid, viewer, format_turn_fn):
    """在同一把 store._lock + 连接快照里读取评论串与 drawing_comment_changes，避免后台完成写回在两步之间造成状态已 applied 但 answer 仍是旧正文的撕裂读。"""
    with store._lock, store._conn() as c:
        raw_threads = store._comment_threads_with_conn(c, sid)
        srow, p_owner, rows = _load_comment_changes_with_conn(c, sid)
    threads = [
        {
            "thread_id": th["thread_id"],
            "anchor": th["anchor"],
            "created_at": th["created_at"],
            "turns": [format_turn_fn(t, viewer) for t in th["turns"]],
        }
        for th in raw_threads
    ]
    return _apply_comment_changes_decoration(threads, viewer, srow, p_owner, rows)


def decorate_session_comments(sid, threads, viewer):
    """给评论串里带 applied_change 的轮次补齐最新状态（applied / undone / processing / failed）与 undo_allowed。"""
    if not threads:
        return threads
    with store._lock, store._conn() as c:
        srow, p_owner, rows = _load_comment_changes_with_conn(c, sid)
    return _apply_comment_changes_decoration(threads, viewer, srow, p_owner, rows)
