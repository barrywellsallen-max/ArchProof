# -*- coding: utf-8 -*-
"""图纸评论与问题清单备注 → 结构化核对口径建议（V0.10 第二、三节）。

原则：
1. 原话必须命中口径线索词、且有可定位对象时才调用模型；没有线索词直接返回，不调模型。
2. 模型只负责把自然语言整理成结构化建议 JSON（type: room_category | door_sides | waive | none），
   绝不改写检查结论；输出经过严格代码校验（对象存在当前版本、类别/门侧/规则编号合法、前置校验通过或给明原因），
   不合格（重试 1 次后仍不合格）直接丢弃，不出建议。
3. 「系统理解为：……」完全由代码按已校验的结构化字段确定性拼接，不用模型自由文案。
4. 整理调用不计问答次数与每日额度；模型为 DeepSeek deepseek-flash（关闭思考、JSON 模式、temperature=0）。
"""
import json
import re
import time

import requests

from retrieval import config

CONNECT_TIMEOUT = 5.0
COMMENT_TIMEOUT_S = 15.0
FEEDBACK_TIMEOUT_S = 10.0
TEMPERATURE = 0
MAX_TOKENS = 256
MAX_ATTEMPTS = 2

_SESSION = requests.Session()

# 口径线索词：命中才交模型整理（docs/提示词改动_V0.10口径建议_20261128.md 同步记录）
CUE_WORDS = (
    "按…处理", "按…算", "按…归类", "按…检查", "按…判定",
    "记为", "设为", "定为", "视为", "当作", "当做", "当成", "算作", "算成",
    "归为", "归入", "作为", "改为", "改成", "换成", "标为", "判为", "认为是",
    "是…（房间/门外类别或明确判断）",
    "不检查", "不查", "不用查", "不必查", "无需查", "不适用", "不用检查", "不必检查", "无需检查",
    "免检", "忽略", "跳过", "豁免", "不用管", "别管", "不管", "不算", "不是问题", "不按",
    "同类", "这类", "这种", "统一", "一律", "以后都", "全都", "均按", "全按", "都按", "通通", "统统", "一概",
)

_ROOM_OR_SIDE_NOUNS = (
    r"室外|外部|露天|阳台|露台|平台|飘窗|连廊|柜体|衣柜|橱柜|壁柜|鞋柜|收纳|家具|"
    r"储物|储藏|杂物|管井|水井|风井|电井|强电井|弱电井|管道井|设备|空调|"
    r"卧室|主卧|次卧|客卧|儿童房|老人房|客厅|起居室|餐厅|厨房|厨卫|"
    r"卫生间|洗手间|厕所|浴室|过道|走廊|玄关|门厅|衣帽间|庭院|院子|"
    r"楼梯|电梯|前室|走道|公区|住宅|其他"
)

CUE_RE = re.compile(
    r"(?:"
    r"按.{0,12}(?:处理|算|归类|归|检查|查|判定|对待)"
    r"|记为|设为|定为|视为|当作|当做|当成|算作|算成|归为|归入|作为|改为|改成|换成|标为|判为|认为是"
    r"|不检查|不查|不用查|不必查|无需查|不适用|不用检查|不必检查|无需检查|免检|忽略|跳过|豁免|不用管|别管|不管"
    r"|不算(?:问题|违反|违规)?|不是问题|不应算作|不构成|不按.{0,8}(?:检查|查|算|判)"
    r"|同类|这类|这种|统一|一律|以后都|全都|均按|全按|都按|通通|统统|一概|口径"
    r"|(?:都是|全是|其实就是|就是|其实是|本来是|应该是|属于)(?!否|什么|哪|谁|吗|呢|怎么|为什么|多少|几|啥)"
    rf"|(?:^|[，,。；;：\s])是(?!否|不是|什么|哪|谁|吗|呢|怎么|为什么|多少|几|啥)(?:{_ROOM_OR_SIDE_NOUNS})"
    rf"|[一-龥a-zA-Z0-9]{{1,10}}是(?:{_ROOM_OR_SIDE_NOUNS})"
    r")"
)

SYSTEM = """你是建筑施工图审查系统的「核对口径结构化整理器」。
用户的输入来自图纸评论或问题清单备注，可能包含把自然语言设成后续核对口径的意思，也可能是普通提问、抱怨、讨论或只做说明。
你的任务是严格根据用户原话和给定的检查对象上下文，判断它是否表达了一条明确可执行的核对口径建议，并只输出 JSON（不要输出任何解释或 Markdown 代码块）。

口径只有三种类型（或 none 表示不是口径）：
1. "room_category"：把未确定/推测/未识别的房间归类为 12 个允许的房间类别之一。
   允许类别仅限：卧室、起居室/客厅、餐厅、厨房、卫生间、阳台、套内过道、储物间、衣帽间、设备/管井、庭院/室外、其他。
   常见同义词须归到上面标准名：主卧/次卧/儿童房->卧室；客厅/起居室->起居室/客厅；洗手间/厕所/卫生间->卫生间；生活阳台/景观阳台->阳台；玄关/过道/入户过道->套内过道；储藏室/杂物间->储物间；管井/水井/风井/电井/设备间->设备/管井；露台/庭院->庭院/室外。
   注意：若上下文中该房间 can_room_rule 为 false（例如已经是确定名称、楼梯间/电梯井、或已修改边界），不要输出 room_category（可看是否属 waive，否则输出 none）。
2. "door_sides"：门的一侧已确定、另一侧不确定，把不确定的那一侧指定为：室外、阳台/平台、柜体、识别房间 这四者之一。
   - 门外画的是阳台、露台、雨棚平台、生活平台 -> "阳台/平台"
   - 门外是室外、院子、屋顶外 -> "室外"
   - 这是壁柜门、衣柜门、储藏柜门、橱柜门 -> "柜体"
   - 不确定一侧其实就是上下文里识别出的那个候选房间 -> "识别房间"
   - 只有上下文存在可设置的门（door 且 can_door_rule 为 true，或用户明确指定该门不确定侧）时才输出 door_sides。
3. "waive"：某条审查规则对当前这类对象（某类门两侧组合，或某类房间）不检查/不适用/忽略/不算问题。
   - rule_id 必须取自上下文中该对象关联的检查规则，且仅限支持不适用的规则：R4、R8、R9、R11、R14、R15、R16。
   - 注意区分「记房间/门类别」与「不检查某规则」：
     * 例如“这间小房是管井”“这是壁柜门”是在指明房间或门另一侧的类别，应分别整理为 room_category 或 door_sides；
     * 例如“消防电梯的门块按不检查处理”“R4 对消防电梯入户门不适用”“无外窗储物间按通风管井不按R8查”“这条不算问题忽略”是对规则不检查，应整理为 waive（并给出对应的 rule_id）。
4. "none"：不是核对口径（普通提问、追问规范、要求修改设计说明、对现状有疑问、没说明白具体类别/动作、或只是记录“已改图/下次再核”等）。

输出 JSON 格式（严格遵守字段名）：
{
  "type": "room_category" | "door_sides" | "waive" | "none",
  "object_id": "必须原样复制上下文里对应 room_object_id / door_object_id / item_object_id",
  "category": "仅 type=room_category 时填 12 类标准名之一，否则空字符串",
  "door_target": "仅 type=door_sides 时填 室外 | 阳台/平台 | 柜体 | 识别房间 之一，否则空字符串",
  "rule_id": "仅 type=waive 时填 R4/R8/R9/R11/R14/R15/R16 之一，否则空字符串"
}

示例：
- 原话“这间没有名字的小房是设备井” + 上下文 room-unk（未识别，can_room_rule=true）
  -> {"type":"room_category","object_id":"room-unk","category":"设备/管井","door_target":"","rule_id":""}
- 原话“卧室这个700的门其实是衣柜门，以后都按柜体算” + 上下文 door-1（can_door_rule=true）
  -> {"type":"door_sides","object_id":"door-1","category":"","door_target":"柜体","rule_id":""}
- 原话“消防电梯的门块按不检查处理” + 上下文 R4 检查项 item_object_id="door-elev"
  -> {"type":"waive","object_id":"door-elev","category":"","door_target":"","rule_id":"R4"}
- 原话“请问这里的门宽规范要求是多少？” / “按要求应该改多宽？” / “已经记为已解决”
  -> {"type":"none","object_id":"","category":"","door_target":"","rule_id":""}
"""


def has_cue(text):
    """原话是否命中口径线索词。"""
    s = (text or "").strip()
    return bool(s and CUE_RE.search(s))


def _strip_code_fence(text):
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def _parse_json_obj(raw_text):
    cleaned = _strip_code_fence(raw_text)
    if not cleaned:
        return None
    try:
        data = json.loads(cleaned)
    except ValueError:
        m = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def call_model(messages, timeout_s=COMMENT_TIMEOUT_S, *, model=None, deadline=None):
    """调用 DeepSeek deepseek-flash（关闭思考，JSON 模式，temperature=0）。单元测试可替身替换。"""
    creds = config.credentials("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL")
    api_key = (creds.get("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY 未配置")
    base = (creds.get("DEEPSEEK_BASE_URL") or config.DEEPSEEK_DEFAULT_URL).rstrip("/")
    url = base + "/chat/completions"
    model = model or config.llm_model("deepseek")
    body = {
        "model": model,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    connect_to = min(CONNECT_TIMEOUT, max(1.0, float(timeout_s)))
    read_to = max(1.0, float(timeout_s))
    if deadline is not None:
        connect_to = deadline.cap(connect_to)
        read_to = deadline.cap(read_to)
    r = _SESSION.post(url, json=body, headers=headers, timeout=(connect_to, read_to))
    if r.status_code != 200:
        raise RuntimeError(f"deepseek http {r.status_code}")
    data = r.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("deepseek empty choices")
    msg = choices[0].get("message") or {}
    return msg.get("content") or ""


def _normalize_room_category(raw_cat):
    from . import check_rules, drawing_tools
    s = str(raw_cat or "").strip()
    if not s:
        return None
    norm = check_rules._norm_cat(s)
    if norm in check_rules.ALLOWED_CATEGORIES:
        return norm
    alias = drawing_tools.PROPOSAL_CATEGORY_ALIASES.get(s)
    if alias and alias in check_rules.ALLOWED_CATEGORIES:
        return alias
    return None


def _normalize_door_target(raw_target):
    from . import check_rules
    s = str(raw_target or "").strip()
    if not s:
        return None
    try:
        return check_rules.normalize_door_target(s)
    except check_rules.CheckRuleError:
        alias = {"阳台": "阳台/平台", "平台": "阳台/平台", "户外": "室外", "识别出的房间": "识别房间"}.get(s)
        if alias and alias in check_rules.DOOR_TARGETS:
            return alias
        return None


def format_understood_text(prop):
    """完全根据已校验的结构化字段生成「系统理解为」中文复述（不含模型自由文案）。"""
    kind = (prop.get("kind") or "room").strip()
    if kind == "waive":
        rid = (prop.get("rule_id") or prop.get("category") or "").strip().upper()
        desc = (prop.get("target_desc") or prop.get("label") or prop.get("object_id") or "此类对象").strip()
        return f"{rid} 对「{desc}」不检查（此类不适用）"
    if kind == "door":
        desc = (prop.get("door_desc") or prop.get("label") or prop.get("object_id") or "该门").strip()
        tgt = (prop.get("category") or prop.get("door_target") or "").strip()
        tgt_disp = "识别出的房间" if tgt == "识别房间" else tgt
        return f"将「{desc}」不确定一侧记为「{tgt_disp}」，同类门均按此判定"
    desc = (prop.get("room_desc") or prop.get("label") or prop.get("object_id") or "该房间").strip()
    cat = (prop.get("category") or "").strip()
    return f"将「{desc}」记为「{cat}」，同类房间均按此判定"


def _room_ctx_item(pv, r, orig_r, eff_info):
    from . import check_rules
    oid = (r.get("object_id") or "").strip()
    if not oid:
        return None
    can_room = (
        r.get("kind") not in ("楼梯间", "电梯井")
        and (orig_r or r).get("name_status") != "确定"
        and not r.get("boundary_edit")
        and not re.search(r"-s\d+$", oid)
    )
    return {
        "room_object_id": oid,
        "view_title": pv.get("title") or "平面",
        "orig_name": (r.get("name") or "").strip(),
        "category": (eff_info or {}).get("cat") or check_rules._norm_cat(r.get("category") or ""),
        "name_status": (orig_r or r).get("name_status") or r.get("name_status") or "",
        "confidence": (eff_info or {}).get("conf") or r.get("confidence") or "",
        "area_m2": r.get("area_m2"),
        "can_room_rule": bool(can_room),
    }


def _door_ctx_item(pv, d, orig_d, eff_rooms, by_rid, door_info, uc_doors=None, door_applied_map=None):
    from . import check_rules
    did = (d.get("id") or "").strip()
    if not did:
        return None
    sides_out = []
    for sd in d.get("sides") or []:
        rid = sd.get("room")
        if rid in check_rules.SPECIAL_DOOR_SIDES:
            sides_out.append({
                "orig_name": rid, "category": rid,
                "confidence": sd.get("confidence") or "中", "room_object_id": None,
            })
        elif rid and rid in by_rid:
            rm = by_rid[rid]
            er = (eff_rooms or {}).get(rid) or {}
            sides_out.append({
                "orig_name": (rm.get("name") or "").strip() or (rm.get("category") or "").strip() or "未识别",
                "category": er.get("cat") or check_rules._norm_cat(rm.get("category") or ""),
                "confidence": er.get("conf") or rm.get("confidence") or "低",
                "room_object_id": rm.get("object_id"),
            })
        else:
            sides_out.append({
                "orig_name": (sd.get("name") or "").strip() or "未识别",
                "category": check_rules._norm_cat(sd.get("category") or ""),
                "confidence": sd.get("confidence") or "低",
                "room_object_id": None,
            })
    can_door = False
    allowed_targets = []
    if door_info is not None and not check_rules.door_rule_source_error(door_info):
        can_door = True
        allowed_targets = ["室外", "阳台/平台", "柜体"]
        if (door_info.get("unc") or {}).get("oid"):
            allowed_targets.append("识别房间")
    return {
        "door_object_id": did,
        "view_title": pv.get("title") or "平面",
        "door_place": check_rules.door_location_text(pv, orig_d or d, by_rid, eff_rooms=eff_rooms),
        "width_mm": d.get("width_mm"),
        "sides": sides_out,
        "can_door_rule": can_door,
        "allowed_door_targets": allowed_targets,
        "already_confirmed": bool((uc_doors or {}).get(did) or (door_applied_map or {}).get(did)),
    }


def _find_result_item(res, rule_id, item_oid, nth=1):
    rid_u = (rule_id or "").strip().upper()
    for ru in (res or {}).get("rules") or []:
        if (ru.get("id") or "").strip().upper() != rid_u:
            continue
        rname = ru.get("name") or ""
        matches = [it for it in ru.get("items") or [] if (it.get("object_id") or "") == item_oid]
        if matches:
            idx = max(0, min(int(nth or 1) - 1, len(matches) - 1))
            return ru, rname, matches[idx]
    return None, "", None


def _item_room_candidates(rule_id, oid, it, views_list):
    rid = (rule_id or "").strip().upper()
    room_id_cand = (it or {}).get("room_id") or (oid[4:] if rid == "R16" and oid.startswith("r16-") else None)
    prefixes = tuple(f"r{n}-" for n in range(1, 20))
    room_oid_cands = [oid]
    if oid.lower().startswith(prefixes):
        room_oid_cands.append(oid.split("-", 1)[1])
    out = []
    for vw in views_list:
        pv = vw.get("plan_view") or {}
        for r in pv.get("rooms") or []:
            if (room_id_cand and r.get("id") == room_id_cand) or (r.get("object_id") in room_oid_cands):
                out.append((vw, pv, r))
    return out


def _item_door_candidates(rule_id, oid, it, views_list):
    rid = (rule_id or "").strip().upper()
    did_cand = (it or {}).get("door_id") or (oid if rid == "R4" else None)
    if not did_cand and oid.lower().startswith(("r4-", "r11-", "r15-", "r16-")):
        did_cand = oid.split("-", 1)[1]
    if not did_cand and oid.startswith("door-"):
        did_cand = oid
    if not did_cand:
        return []
    out = []
    for vw in views_list:
        pv = vw.get("plan_view") or {}
        for d in pv.get("doors") or []:
            if d.get("id") == did_cand:
                out.append((vw, pv, d))
    return out


def _build_context(source_kind, task_id, code, t_row, analysis, orig_analysis, base_res, corr, existing_rules,
                   *, anchor=None, item_info=None):
    """构造仅包含图纸已有实体的上下文，供模型选择与代码校验共用。"""
    from . import check_rules
    from drawing.revise import export as X

    cfm = (corr or {}).get("confirm") or {}
    uc_rooms = cfm.get("rooms") or {}
    uc_doors = cfm.get("doors") or {}
    uobj = (corr or {}).get("objects") or {}
    room_applied = (corr or {}).get("check_rules") or {}
    door_applied = (corr or {}).get("door_check_rules") or {}

    views_list = check_rules._unique_plan_views(analysis) if analysis else []
    orig_views = check_rules._unique_plan_views(orig_analysis) if orig_analysis else []
    orig_by_vid = {vw["view_id"]: vw.get("plan_view") or {} for vw in orig_views}
    eff_by_vid = {
        vw["view_id"]: check_rules._view_eff_rooms(
            vw.get("plan_view") or {}, uc_rooms=uc_rooms, uobj=uobj, room_applied_map=room_applied,
        )
        for vw in views_list
    }
    edited_oids = check_rules._edited_oids_from_polygons(cfm.get("polygons") or {})

    rooms_ctx = {}
    doors_ctx = {}
    items_ctx = {}

    def _add_room(vw, pv, r):
        oid = (r.get("object_id") or "").strip()
        if not oid or oid in rooms_ctx:
            return
        opv = orig_by_vid.get(vw["view_id"]) or pv
        orig_r = next((x for x in opv.get("rooms") or [] if x.get("object_id") == oid), None) or r
        eff_r = (eff_by_vid.get(vw["view_id"]) or {}).get(r.get("id"))
        rooms_ctx[oid] = (_room_ctx_item(pv, r, orig_r, eff_r), vw, pv, r, orig_r)

    def _add_door(vw, pv, d):
        did = (d.get("id") or "").strip()
        if not did or did in doors_ctx:
            return
        opv = orig_by_vid.get(vw["view_id"]) or pv
        orig_d = next((x for x in opv.get("doors") or [] if x.get("id") == did), None) or d
        eff_rooms = eff_by_vid.get(vw["view_id"]) or {}
        by_rid = {r.get("id"): r for r in pv.get("rooms") or [] if r.get("id")}
        dinfo = None
        if not uc_doors.get(did) and not door_applied.get(did):
            dinfo = check_rules._analyze_door(opv, orig_d, eff_rooms, edited_oids=edited_oids)
            if pv is not opv:
                cur_info = check_rules._analyze_door(pv, d, eff_rooms, edited_oids=edited_oids)
                if cur_info.get("adj_edited"):
                    dinfo["adj_edited"] = True
        doors_ctx[did] = (_door_ctx_item(pv, d, orig_d, eff_rooms, by_rid, dinfo, uc_doors, door_applied), vw, pv, d, orig_d)
        # 若门连着识别出房间（含不确定侧），把相关房间也放进 rooms_ctx，便于用户指明不确定侧房间类别
        for sd in d.get("sides") or []:
            rid = sd.get("room")
            rm = by_rid.get(rid)
            if rm:
                _add_room(vw, pv, rm)

    def _add_item(rule_id, rname, it):
        rid = (rule_id or "").strip().upper()
        oid = (it.get("object_id") or "").strip()
        if not rid or not oid:
            return
        if it.get("status") in ("未纳入检查", "不检查") or it.get("check_rule_kind") == "waive":
            return
        can_waive_rule = (rid in check_rules._WAIVE_DOOR_RULES or rid in check_rules._WAIVE_ROOM_RULES or rid == "R16")
        key = (rid, oid)
        if key not in items_ctx:
            items_ctx[key] = {
                "rule_id": rid,
                "rule_name": rname,
                "item_object_id": oid,
                "status": it.get("status") or "",
                "object": it.get("object") or "",
                "finding": it.get("finding") or "",
                "can_waive_rule": can_waive_rule,
            }
        for vw, pv, d in _item_door_candidates(rid, oid, it, views_list):
            _add_door(vw, pv, d)
        for vw, pv, r in _item_room_candidates(rid, oid, it, views_list):
            _add_room(vw, pv, r)

    anchor_meta = None
    if source_kind == "feedback" and item_info:
        rid = (item_info.get("rule_id") or "").strip().upper()
        oid = (item_info.get("object_id") or "").strip()
        nth = int(item_info.get("nth") or 1)
        ru, rname, it = _find_result_item(base_res, rid, oid, nth)
        if it is not None:
            _add_item(rid, rname, it)
        else:
            # 兜底：若结果未直接命中，仍尝试按房间或门找实体
            row = item_info.get("row") or {}
            items_ctx[(rid, oid)] = {
                "rule_id": rid, "rule_name": row.get("rule_name") or "", "item_object_id": oid,
                "status": row.get("status") or "", "object": row.get("object") or "", "finding": row.get("finding") or "",
                "can_waive_rule": rid in check_rules._WAIVE_DOOR_RULES or rid in check_rules._WAIVE_ROOM_RULES or rid == "R16",
            }
    elif source_kind == "comment" and isinstance(anchor, dict):
        obj = anchor.get("object") or {}
        akind = (obj.get("kind") or "").strip()
        aoid = (obj.get("object_id") or "").strip()
        rcodes = [str(x).strip() for x in (obj.get("rule_codes") or []) if str(x).strip()]
        anchor_meta = {"kind": akind, "object_id": aoid, "label": obj.get("label") or "", "view_title": obj.get("view_title") or ""}
        model = X.build_model(base_res, analysis) if (base_res and analysis) else {"rows": []}
        row_by_code = {r["code"]: r for r in model.get("rows") or [] if r.get("code")}

        if akind == "房间" and aoid:
            for vw in views_list:
                pv = vw.get("plan_view") or {}
                r = next((x for x in pv.get("rooms") or [] if x.get("object_id") == aoid), None)
                if r is not None:
                    _add_room(vw, pv, r)
                    # 房间边界线上点击门时 locate_in 可能落入房间：同步纳入紧邻落点的门或该房间的门（<=3 扇）
                    ax, ay = anchor.get("x"), anchor.get("y")
                    rid_str = r.get("id")
                    r_door_ids = set(r.get("doors") or [])
                    cand_doors = [
                        d for d in pv.get("doors") or []
                        if d.get("id") in r_door_ids
                        or any(sd.get("room") == rid_str for sd in d.get("sides") or [])
                    ]
                    near_doors = []
                    if ax is not None and ay is not None:
                        try:
                            fx, fy = float(ax), float(ay)
                            near_doors = [
                                d for d in pv.get("doors") or []
                                if d.get("x") is not None and d.get("y") is not None
                                and ((float(d["x"]) - fx) ** 2 + (float(d["y"]) - fy) ** 2) ** 0.5 <= 1500.0
                            ]
                        except (TypeError, ValueError):
                            near_doors = []
                    add_doors = near_doors if near_doors else (cand_doors if len(cand_doors) <= 3 else [])
                    for d in add_doors:
                        _add_door(vw, pv, d)
                    break
        elif akind == "门" and aoid:
            for vw in views_list:
                pv = vw.get("plan_view") or {}
                d = next((x for x in pv.get("doors") or [] if x.get("id") == aoid), None)
                if d is not None:
                    _add_door(vw, pv, d)
                    break

        # 批注（或门/房间自带的关联批注编号）对应到具体检查项
        seen_item_keys = set()
        for rc in rcodes:
            row = row_by_code.get(rc)
            if row and (row["rule_id"], row["object_id"]) not in seen_item_keys:
                seen_item_keys.add((row["rule_id"], row["object_id"]))
                _, rname, it = _find_result_item(base_res, row["rule_id"], row["object_id"], row.get("nth") or 1)
                if it is not None:
                    _add_item(row["rule_id"], rname, it)
        if not seen_item_keys and akind in ("房间", "门") and aoid:
            target_oids = {aoid} | set(doors_ctx.keys())
            for ru in (base_res or {}).get("rules") or []:
                rid = (ru.get("id") or "").strip().upper()
                for it in ru.get("items") or []:
                    ioid = (it.get("object_id") or "").strip()
                    if (
                        ioid in target_oids
                        or it.get("door_id") in target_oids
                        or it.get("room_id") in target_oids
                        or any(ioid.endswith("-" + toid) for toid in target_oids)
                    ):
                        _add_item(rid, ru.get("name") or "", it)
        if not seen_item_keys and akind == "问题" and aoid:
            # 兼容历史/单元测试中锚点 kind="问题"
            rl = (obj.get("label") or "").strip().upper()
            for ru in (base_res or {}).get("rules") or []:
                rid = (ru.get("id") or "").strip().upper()
                if rl and rid != rl:
                    continue
                for it in ru.get("items") or []:
                    if it.get("object_id") == aoid:
                        _add_item(rid, ru.get("name") or "", it)

    return {
        "source_kind": source_kind,
        "task_id": task_id,
        "code": code,
        "t_row": t_row,
        "analysis": analysis,
        "orig_analysis": orig_analysis,
        "base_res": base_res,
        "corr": corr,
        "existing_rules": existing_rules,
        "anchor_meta": anchor_meta,
        "rooms": rooms_ctx,
        "doors": doors_ctx,
        "items": items_ctx,
    }


def _build_user_prompt(text, ctx):
    payload = {
        "来源": "问题清单备注" if ctx["source_kind"] == "feedback" else "图上评论",
        "用户原话": text,
    }
    if ctx["anchor_meta"]:
        payload["评论落点"] = ctx["anchor_meta"]
    payload["关联检查项"] = list(ctx["items"].values())
    payload["关联房间"] = [v[0] for v in ctx["rooms"].values() if v[0] is not None]
    payload["关联门"] = [v[0] for v in ctx["doors"].values() if v[0] is not None]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _validate_and_build_proposal(raw, ctx, user_text):
    """严格代码校验模型输出；返回 (status, proposal_dict_or_None)
    status: 'ok' | 'none' | 'invalid'
    """
    from . import check_rules
    if not isinstance(raw, dict):
        return "invalid", None
    ptype = str(raw.get("type") or "").strip()
    if ptype not in ("room_category", "door_sides", "waive", "none"):
        return "invalid", None
    if ptype == "none":
        return "none", None

    raw_oid = str(raw.get("object_id") or "").strip()
    t_row = ctx["t_row"]
    task_id = ctx["task_id"]
    code = ctx["code"]

    with check_rules.store._lock, check_rules.store._conn() as c:
        _, series_id, project_id = check_rules._drawing_context(c, task_id, code)
        existing_cnt = check_rules._rule_limit_count_in_conn(c, code, project_id, series_id)
        scope_def = check_rules.normalize_scope("project" if project_id else "series", in_project=bool(project_id))
        tasks_in_scope = check_rules._scope_tasks(c, code, t_row, series_id, project_id, scope_def)
        exc_all = check_rules._load_exclusions_in_conn(c, code, [r["rule_id"] for r in ctx["existing_rules"]])
    corr = ctx["corr"] or {}
    cfm = corr.get("confirm") or {}
    uc_rooms = cfm.get("rooms") or {}
    uobj = corr.get("objects") or {}

    if ptype == "room_category":
        cat = _normalize_room_category(raw.get("category"))
        if not cat:
            return "invalid", None
        room_entry = ctx["rooms"].get(raw_oid) if raw_oid else None
        if room_entry is None and len(ctx["rooms"]) == 1 and not raw_oid:
            room_entry = next(iter(ctx["rooms"].values()))
        if room_entry is None:
            return "invalid", None
        rinfo, vw, pv, r, orig_r = room_entry
        if not rinfo["can_room_rule"]:
            # 确定名称 / 楼梯间 / 改边界房间不允许提议为房间归类口径（保持与现有关键词提议一致）
            return "invalid", None
        oid = rinfo["room_object_id"]
        room_place = check_rules.room_location_text(pv, r)
        room_desc = rinfo["orig_name"] or rinfo["category"] or "未识别房间"
        can_apply, reason = True, ""
        try:
            check_rules._validate_proposal_for_task(
                t_row, project_id, existing_cnt, ctx["analysis"], ctx["orig_analysis"], corr, oid, cat,
            )
        except check_rules.CheckRuleError as e:
            can_apply, reason = False, e.message
        prop = {
            "kind": "room",
            "source": "model",
            "task_id": task_id,
            "object_id": oid,
            "category": cat,
            "label": room_desc,
            "room_desc": room_desc,
            "target_place": room_place,
            "summary": user_text.strip(),
            "can_apply": can_apply,
            "reason": reason,
        }
        prop["understood_text"] = format_understood_text(prop)
        return "ok", prop

    if ptype == "door_sides":
        target = _normalize_door_target(raw.get("door_target"))
        if not target:
            return "invalid", None
        door_entry = ctx["doors"].get(raw_oid) if raw_oid else None
        if door_entry is None and len(ctx["doors"]) == 1 and not raw_oid:
            door_entry = next(iter(ctx["doors"].values()))
        if door_entry is None:
            return "invalid", None
        dinfo, vw, pv, d, orig_d = door_entry
        did = dinfo["door_object_id"]
        by_rid = {r.get("id"): r for r in pv.get("rooms") or [] if r.get("id")}
        door_place = check_rules.door_location_text(pv, orig_d or d, by_rid)
        door_desc = dinfo["door_place"]
        can_apply, reason = True, ""
        try:
            check_rules._check_task_rule_ready(t_row)
            if existing_cnt >= check_rules.PROJECT_RULE_LIMIT:
                raise check_rules.CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {check_rules.PROJECT_RULE_LIMIT} 条")
            check_rules._lookup_door_in_analysis(
                ctx["analysis"], ctx["orig_analysis"], did,
                confirm_data=cfm, uc_rooms=uc_rooms, uobj=uobj, raw_target=target,
            )
        except check_rules.CheckRuleError as e:
            can_apply, reason = False, e.message
        prop = {
            "kind": "door",
            "source": "model",
            "task_id": task_id,
            "object_id": did,
            "category": target,
            "door_target": target,
            "label": door_desc,
            "door_desc": door_desc,
            "target_place": door_place,
            "summary": user_text.strip(),
            "can_apply": can_apply,
            "reason": reason,
        }
        prop["understood_text"] = format_understood_text(prop)
        return "ok", prop

    # ptype == "waive"
    rule_id = str(raw.get("rule_id") or "").strip().upper()
    if rule_id not in check_rules._WAIVE_DOOR_RULES and rule_id not in check_rules._WAIVE_ROOM_RULES and rule_id != "R16":
        return "invalid", None
    matched_item = None
    if raw_oid and (rule_id, raw_oid) in ctx["items"]:
        matched_item = ctx["items"][(rule_id, raw_oid)]
    elif raw_oid:
        # 兼容模型把 door_id / room_id 填成 object_id（如 R14 的 room-xxx 对应 r14-room-xxx，R11/R15 的 door-xxx）
        for (k_rid, k_oid), item_ctx in ctx["items"].items():
            if k_rid != rule_id:
                continue
            if k_oid == raw_oid or k_oid.endswith("-" + raw_oid) or raw_oid.endswith("-" + k_oid):
                matched_item = item_ctx
                break
    elif len([k for k in ctx["items"] if k[0] == rule_id]) == 1:
        matched_item = next(v for k, v in ctx["items"].items() if k[0] == rule_id)
    if matched_item is None or not matched_item.get("can_waive_rule"):
        return "invalid", None

    item_oid = matched_item["item_object_id"]
    can_apply, reason = True, ""
    target_place = ""
    target_desc = matched_item.get("object") or item_oid
    text_str = f"{rule_id} 对此类不检查"
    original_status = matched_item.get("status") or ""
    fail_count = 0
    fail_warning = ""
    try:
        lver, oa, oorig, obase, tinfo, src_status = check_rules._lookup_waive_in_analysis(
            t_row, code, ctx["existing_rules"], rule_id, item_oid,
        )
        target_place = tinfo.get("location_text") or target_place
        target_desc = tinfo.get("target_desc") or target_desc
        text_str = check_rules.default_waive_text(tinfo["conditions"])
        original_status = src_status or original_status
        check_rules._check_task_rule_ready(t_row)
        if existing_cnt >= check_rules.PROJECT_RULE_LIMIT:
            raise check_rules.CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {check_rules.PROJECT_RULE_LIMIT} 条")
        cand = check_rules._build_waive_rule_candidate(
            t_row, series_id, project_id, lver, tinfo, scope_def, None,
        )
        pv_res = check_rules._preview_waive_scope(
            task_id, code, t_row, series_id, project_id, scope_def, tasks_in_scope,
            ctx["existing_rules"], exc_all, cand, tinfo, src_status, oa, oorig, obase,
        )
        text_str = cand["text"]
        fail_count = pv_res.get("fail_count") or 0
        fail_warning = pv_res.get("fail_warning") or ""
    except check_rules.CheckRuleError as e:
        can_apply = False
        reason = e.message
        if e.code == "confirm_pending" or not t_row or t_row["status"] != "done":
            pass
        if not target_place:
            target_place = matched_item.get("object") or item_oid
        # 哪怕是"问题"但无法抽取特征（如门一侧低可信度），也把原状态保留以便显示
        if original_status == "问题":
            fail_count = 0

    prop = {
        "kind": "waive",
        "source": "model",
        "rule_id": rule_id,
        "task_id": task_id,
        "object_id": item_oid,
        "category": rule_id,
        "label": target_desc,
        "target_desc": target_desc,
        "target_place": target_place or target_desc,
        "text": text_str,
        "original_status": original_status,
        "fail_count": fail_count,
        "fail_warning": fail_warning,
        "summary": user_text.strip(),
        "can_apply": can_apply,
        "reason": reason,
    }
    prop["understood_text"] = format_understood_text(prop)
    return "ok", prop


def _run_model_with_retry(user_text, ctx, timeout_s):
    if not (ctx["rooms"] or ctx["doors"] or any(v.get("can_waive_rule") for v in ctx["items"].values())):
        return None
    user_msg = _build_user_prompt(user_text, ctx)
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_msg}]
    deadline = time.monotonic() + float(timeout_s)
    for _ in range(MAX_ATTEMPTS):
        rem = deadline - time.monotonic()
        if rem <= 0.3:
            return None
        try:
            raw_text = call_model(messages, timeout_s=rem)
        except Exception:  # noqa: BLE001  超时、断网、未配置 Key 均不影响原流程
            return None
        parsed = _parse_json_obj(raw_text)
        if parsed is None:
            continue
        status, prop = _validate_and_build_proposal(parsed, ctx, user_text)
        if status == "none":
            return None
        if status == "ok":
            return prop
    return None


def extract_comment_proposal(anchor, message, task_id, invite_code, timeout=COMMENT_TIMEOUT_S):
    """评论提议（非关键词路径）：命中线索词且有可定位对象时调用模型整理并做代码校验。"""
    from . import check_rules, drawing_api
    if not task_id or not isinstance(anchor, dict):
        return None
    obj = anchor.get("object") or {}
    akind = (obj.get("kind") or "").strip()
    aoid = (obj.get("object_id") or "").strip()
    if akind not in ("批注", "房间", "门", "问题") or not aoid:
        return None
    if not has_cue(message):
        return None
    try:
        with check_rules.store._lock, check_rules.store._conn() as c:
            t_row, series_id, project_id = check_rules._drawing_context(c, task_id, invite_code)
            if t_row["status"] != "done" or t_row["purged"] or drawing_api.expired(t_row):
                return None
            existing_rules = check_rules._load_rules_for_task_in_conn(c, invite_code, project_id, series_id)
            lv = check_rules._latest_version_of_task(c, task_id)
            latest_ver = lv["version"] if lv else None
            corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
        base_res = drawing_api._version_result(task_id, latest_ver) or {}
        analysis, _ = drawing_api._analysis_for(task_id, latest_ver)
        orig_analysis, _ = drawing_api._analysis_for(task_id, None)
        if analysis is None:
            return None
        ctx = _build_context(
            "comment", task_id, invite_code, t_row, analysis, orig_analysis or analysis,
            base_res, corr, existing_rules, anchor=anchor,
        )
        return _run_model_with_retry((message or "").strip(), ctx, timeout)
    except Exception:  # noqa: BLE001
        return None


def extract_feedback_proposal(task_id, code, rule_id, object_id, nth, note, base_res, model, timeout=FEEDBACK_TIMEOUT_S):
    """问题清单备注口径整理：命中线索词时同步调用模型（默认 10 秒超时）；无线索词返回 None。"""
    from . import check_rules, drawing_api
    note_s = (note or "").strip()
    if not has_cue(note_s):
        return None
    try:
        with check_rules.store._lock, check_rules.store._conn() as c:
            t_row, series_id, project_id = check_rules._drawing_context(c, task_id, code)
            existing_rules = check_rules._load_rules_for_task_in_conn(c, code, project_id, series_id)
            lv = check_rules._latest_version_of_task(c, task_id)
            latest_ver = lv["version"] if lv else 0
            corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
        analysis, _ = drawing_api._analysis_for(task_id, latest_ver)
        orig_analysis, _ = drawing_api._analysis_for(task_id, None)
        if analysis is None:
            return None
        from drawing.revise.export import row_key
        key = row_key(rule_id, object_id, nth)
        row = next((r for r in (model or {}).get("rows") or [] if r.get("key") == key), None)
        ctx = _build_context(
            "feedback", task_id, code, t_row, analysis, orig_analysis or analysis,
            base_res, corr, existing_rules,
            item_info={"rule_id": rule_id, "object_id": object_id, "nth": nth, "row": row},
        )
        return _run_model_with_retry(note_s, ctx, timeout)
    except Exception:  # noqa: BLE001
        return None
