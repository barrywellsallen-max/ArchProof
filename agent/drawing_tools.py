# -*- coding: utf-8 -*-
"""对话中的图纸自查工具（第 6 步，规则文档第八部分）：drawing_result、drawing_recheck、drawing_revise（V0.5 改后复查）。

- 会话关联一个图纸任务（state["drawing_task_id"]，只能关联自己邀请码的任务）后，这两个工具才提供给调度模型；
- drawing_result：读取关联任务的识别信息、问题清单与"需核对"的原因，由代码渲染为回答；
- drawing_recheck：提交修正项。**确认由代码强制**：
  1. 模型第一次调用时只校验修正项（只能修正输入信息，不能改限值或结论），把"原识别值 → 修正值"复述给用户，
     记为待确认（state["pending"] = DRAWING_CONFIRM），不执行重新检查；
  2. 下一轮用户明确回复确认（"确认""是的""对"等）且模型再次调用 drawing_recheck 时，执行的是上一轮复述给用户的那份修正
     （不采用模型本轮给的参数）；用户回复其他内容时待确认作废。
- drawing_revise（V0.5）：用户说"我改好了，再查一下"时，同样由代码强制确认——第一次只复述"作为哪次检查的第 N 版"，
  记为待确认（state["pending"] = DRAWING_REVISE）；下一轮用户明确确认后，回答中给出上传入口（drawing.upload），
  上传走与结果页按钮相同的接口 POST /api/drawing/check/{task_id}/revise。
- 回答一律由代码从工具结果渲染，不让模型改写结论。
"""
import json
import re

from . import drawing_api, members

TOOLS = [
    {"type": "function", "function": {
        "name": "drawing_result",
        "description": "读取本会话关联的图纸自查结果：识别出的建筑信息、图纸概况（户数户型、房间面积）、问题清单（问题、建议）、需核对的检查项及原因、各对象编号。"
                       "用户询问图纸检查结果、某条规则为什么判为问题或需核对、识别出的层数层高等时调用。",
        "parameters": {"type": "object", "properties": {
            "rule_id": {"type": "string", "description": "可选。只看某条规则，如“R4”“R13”（R1–R11、R13–R16）。"}}}}},
    {"type": "function", "function": {
        "name": "drawing_recheck",
        "description": "按用户明确陈述的修正内容重新检查图纸（不重新解析图纸）。只能修正输入信息：前提、建筑信息、对象属性；"
                       "不能修改限值或直接改判结论。用户告知建筑高度（如“建筑高度是 45 米”）时用 building.building_height_m。必须先由系统向用户复述并得到用户确认，系统会自动处理确认步骤。",
        "parameters": {"type": "object", "properties": {
            "corrections": {"type": "object", "description":
                            "修正项。premise：{stair_type: 套内/公共/不确定, project: 新建/改造, urban: true/false}；"
                            "building：{storeys: 层数, storey_heights: {层号: 层高 m}, floor_elevs: {层号: 楼面标高 m}, building_height_m, "
                            "top_entry_elev_m, outdoor_elev_m, elevator_units: [各单元电梯台数]}；"
                            "objects：[{object_id, category(门的类别) | kind(楼梯：公共/套内/检修) | one_side_open | count(电梯组台数) | "
                            "value_m / handrail_m / horizontal_m(说明语句数值) | 房间（room- 开头的编号）：category(卧室/起居室/厨房/卫生间/其他)、"
                            "fixtures(卫生间洁具：便器/洗浴器/洗面器/洗衣机 的列表)、unit(所属户编号，如 U01)、living_bedroom(是否兼起居，true/false)、"
                            "前室（room- 或 r14-room- 开头的编号）：fire_elevator(该电梯是否为消防电梯，true/false)}]。"
                            "房间面积不能修正。object_id 取自图纸结果中的对象编号。"}},
            "required": ["corrections"]}}},
    {"type": "function", "function": {
        "name": "drawing_revise",
        "description": "用户表示已经按批注改好图纸、要上传修改后的图纸复查（如“我改好了，再查一下”“改完了帮我复查”）时调用。"
                       "系统会先向用户确认关联到哪次检查，确认后给出上传入口；不需要参数。",
        "parameters": {"type": "object", "properties": {}}}},
]
APPLY_CHANGE_TOOL = {
    "type": "function",
    "function": {
        "name": "drawing_apply_change",
        "description": "在图上评论（或回复评论）里，当用户明确要求修改当前图纸的审查结果或识别分类时直接调用。"
                       "支持四种动作：waive（某规则对单处或同类对象不检查→未发现问题）、resolve（将某检查项处理状态标为已解决，仅 single）、"
                       "room_category（修改房间类别，single 或 similar）、door_sides（修改门不确定的一侧或两侧，single 或 similar）。"
                       "范围按话意选：说“这里/这处/这间/这扇”用 single；说“这类/这种/都/所有/一律/以后”用 similar。"
                       "用户只是提问/讨论、或范围/目标/新类别不明确时不调用此工具（直接用带问号（？）的一句向用户追问，或照常回答）。不得修改规范限值、条文，不得改为问题/建议/需核对。",
        "parameters": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "description": "要执行的修改动作列表（同一次调用在一个事务里生效，只生成 1 个版本）。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "enum": ["waive", "resolve", "room_category", "door_sides"],
                                "description": "waive=某规则不检查；resolve=标为已解决；room_category=改房间类别；door_sides=改门一侧/两侧。",
                            },
                            "scope": {
                                "type": "string",
                                "enum": ["single", "similar"],
                                "description": "single=仅当前这一处；similar=同类（仅 waive/room_category/door_sides 支持；resolve 必须为 single）。",
                            },
                            "object_id": {
                                "type": "string",
                                "description": "目标对象或检查项编号（取自上下文，如 room-xxx、door-xxx、r14-room-xxx、r15-door-xxx）。",
                            },
                            "rule_id": {
                                "type": "string",
                                "description": "规则编号（R1–R11、R13–R16）。waive 和 resolve 动作必填。",
                            },
                            "item_key": {
                                "type": "string",
                                "description": "可选，检查项 key（如 R4|door-xxx|1），仅当同一对象有多条同规则项时需要精确指定。",
                            },
                            "category": {
                                "type": "string",
                                "description": "新类别。room_category 填房间类别（如 卧室/起居室/客厅/厨房/卫生间/储物间/衣帽间/阳台/设备/管井/套内过道 等）；"
                                               "door_sides（similar 时或单侧指定时）填目标空间类别（室外/阳台/平台/柜体/识别房间，或 single 时具体相邻房间类别）。",
                            },
                            "sides": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "可选，door_sides 且 scope='single' 时可直接传入长度 2 的两侧列表（如 ['room-1', '阳台/平台']）。",
                            },
                            "side_index": {
                                "type": "integer",
                                "enum": [0, 1],
                                "description": "可选，door_sides 修改其中特定一侧时的索引（0 或 1）。",
                            },
                            "reason": {"type": "string", "description": "可选，简要原因说明。"},
                        },
                        "required": ["action", "scope"],
                    },
                    "minItems": 1,
                },
                "lead": {
                    "type": "string",
                    "description": "可选，一句不超过 40 字的简短引导语（不要自行罗列修改条目，改动清单元由代码渲染）。",
                },
            },
            "required": ["actions"],
        },
    },
}
NAMES = {t["function"]["name"] for t in TOOLS} | {"drawing_apply_change"}


def tools_for(anchor=None):
    """图纸窗口暴露给调度模型的工具列表：没有图上位置时不暴露 drawing_apply_change。"""
    return TOOLS + ([APPLY_CHANGE_TOOL] if anchor else [])


AFFIRM = re.compile(r"^\s*(确认|确定|是的?|对的?|没错|正确|好的?|可以|行|嗯+|ok|OK|没问题|就这样|是这样)"
                    r"[，,。.!！\s]*(重新检查|执行|吧|的|了|，?请?重新检查)?[。.!！\s]*$")


def validate(name, args, task_id=None, invite_code=None, anchor=None):
    if name not in NAMES:
        return [f"未知工具：{name}"]
    if not isinstance(args, dict):
        return ["参数必须是 JSON 对象"]
    if name == "drawing_apply_change":
        if not anchor:
            return ["drawing_apply_change 只能在带图上位置的评论轮次调用"]
        from . import apply_change
        errs = apply_change.validate_structural(args)
        if errs:
            return errs
        if task_id and invite_code is not None:
            try:
                apply_change.prepare_change(task_id, invite_code, args, anchor=anchor)
            except apply_change.ApplyChangeError as e:
                return [e.message]
        return []
    if name == "drawing_revise":
        return [f"多余的参数：{'、'.join(sorted(args))}"] if args else []
    if name == "drawing_result":
        extra = set(args) - {"rule_id"}
        if extra:
            return [f"多余的参数：{'、'.join(sorted(extra))}"]
        rid = args.get("rule_id")
        if rid is not None and not re.fullmatch(r"R(?:[1-9]|1[013-6])", str(rid).upper()):
            return ["参数 rule_id 只能是 R1–R11、R13–R16"]
        return []
    if set(args) - {"corrections"} or not isinstance(args.get("corrections"), dict):
        return ["drawing_recheck 只接受参数 corrections（对象）"]
    return []


def linked_task(s):
    return (s.get("state") or {}).get("drawing_task_id")


def link(s, task_id, invite_code):
    """关联图纸任务；只能关联自己邀请码的任务。返回错误信息（成功时为空串）。"""
    if not task_id:
        (s.setdefault("state", {})).pop("drawing_task_id", None)
        return ""
    p = drawing_api.task_payload(task_id, invite_code)
    if p is None:
        return "没有这个图纸任务，或任务不属于当前邀请码"
    s.setdefault("state", {})["drawing_task_id"] = task_id
    if s.get("id"):
        from . import projects

        projects.mark_drawing_window(s["id"], members.actor_for_session(s, invite_code), task_id)
        s["kind"] = "drawing"
        s["drawing_series_id"] = p.get("series_id") or task_id
        s["title"] = projects.drawing_title(p.get("file_name"), p.get("revision") or 1)
    return ""


# ---------------- 渲染 ----------------
# 用户可见的文字只排版接口字段，不显示内部对象编号（object_id 只放在给调度模型的对话状态中，见 context_line）
UNKNOWN_EXAMPLES = 3          # "需核对"每条规则最多列举的例子数（10/22）
from drawing.rules.corrections import change_text, fmt_m as _m, fmt_val as _val  # noqa: E402  修正项格式与 corrections[].text 共用


def render_changes(chg):
    """修正项复述：每项一行，文字与 result.corrections[].text 完全一致。"""
    return "\n".join(f"- {c.get('text') or change_text(c)}" for c in chg)


def _where(it):
    loc = (it.get("location") or {}).get("text", "")
    return f"（位置：{loc}）" if loc else ""


def render_result(p, rule_id=None, max_items=20):
    """把任务结果渲染为回答文字（只排版接口字段，不改写结论）。"""
    res = p.get("result") or {}
    lines = []
    if res.get("version"):
        lines.append(f"【重新检查结果（第 {res['version']} 版）】")
        if res.get("corrections"):
            lines.append("修正项（原识别值 → 修正值）：\n" + render_changes(res["corrections"]))
    else:
        lines.append(f"【图纸自查结果：{p.get('file_name', '')}】")
    lines.append(res.get("disclaimer", ""))
    w = res.get("whole") or {}
    if w.get("status") and w["status"] != "正常":
        lines.append(f"整图检查：{w['status']}。" + "；".join(i.get("message", "") for i in w.get("issues", [])))
    bi = res.get("building_info") or {}
    if bi:
        sh = "、".join(f"{x['floor']} 层 {_m(x['height_m'])}" for x in bi.get("storey_heights", [])[:8])
        bh = _m(bi.get("building_height_m")) + (f"（{bi['building_height_source']}）" if bi.get("building_height_m") is not None
                                                 and bi.get("building_height_source") else "")
        lines.append(f"识别出的建筑信息：地上层数：{_val('storeys', bi.get('storeys'))}；建筑高度：{bh}；"
                     f"层高：{sh or '未识别'}；最高入户层楼面标高：{_m(bi.get('top_entry_elev_m'))}。")
    rules = [r for r in res.get("rules", []) if not rule_id or r["id"] == rule_id.upper()]
    lines.append("各条结论：" + "；".join(f"{r['id']} {r['name']} {r['status']}" for r in rules))
    issues = [i for i in res.get("issues", []) if not rule_id or i["rule_id"] == rule_id.upper()]
    if issues:
        lines.append(f"问题清单（{len(issues)} 项）：")
        for i in issues[:max_items]:
            lines.append(f"- [{i['rule_id']} {i['status']}] {i['item']}：{i['finding']}{_where(i)}")
        if len(issues) > max_items:
            lines.append(f"……另有 {len(issues) - max_items} 项，请在图纸自查页面查看。")
    # 需核对（10/22）：按规则汇总条数，每条规则最多列 UNKNOWN_EXAMPLES 个例子（原因不同的优先）
    unk = [(r, [it for it in r.get("items", []) if it["status"] == "需核对"]) for r in rules]
    unk = [(r, its) for r, its in unk if its]
    if unk:
        lines.append(f"需核对的检查项（共 {sum(len(its) for _, its in unk)} 项）：")
        for r, its in unk:
            seen, ex = set(), []
            for it in its:
                if it["finding"] not in seen:
                    seen.add(it["finding"])
                    ex.append(it)
            ex = (ex + [it for it in its if it not in ex])[:UNKNOWN_EXAMPLES]
            lines.append(f"- {r['id']} {r['name']}：{len(its)} 项" + ("，例如：" if len(its) > len(ex) else "："))
            for it in ex:
                lines.append(f"  · {it['item']}：{it['finding']}{_where(it)}")
        lines.append("其余见图纸自查结果页；如识别有误，可告诉我正确信息后重新检查。")
    return "\n".join(x for x in lines if x)


# ---- 页内对话的摘要回答（10/22 改版：结果显示在左侧，对话只给摘要） ----
SUMMARY_ISSUES = 10           # 问题清单在对话中最多列出的条数
CHANGED_ITEMS = 20            # 重新检查后"结论变化"最多列出的条数


def _counts(res):
    return drawing_api.item_counts(res)


def _counts_line(c):
    return "；".join(f"{k} {c[k]}" for k in drawing_api.COUNT_KEYS)


def render_summary(p, rule_id=None, max_items=SUMMARY_ISSUES):
    """drawing_result 的回答：四档问题数（按检查项）+ 问题清单每项一行（最多 max_items 项，其余见左侧）。代码排版，不改写结论。"""
    res = p.get("result") or {}
    ver = res.get("version") or 0
    lines = [f"【图纸自查结果：{p.get('file_name', '')}" + (f"（第 {ver} 次修正）" if ver else "") + "】", res.get("disclaimer", "")]
    w = res.get("whole") or {}
    if w.get("status") and w["status"] != "正常":
        lines.append(f"整图检查：{w['status']}。" + "；".join(i.get("message", "") for i in w.get("issues", [])))
    rid = rule_id.upper() if rule_id else None
    view = {**res, "rules": [r for r in res.get("rules", []) if not rid or r["id"] == rid]}
    if not rid:
        lines += overview_lines(res.get("overview"))
    lines.append(("" if not rid else f"{rid}：") + "检查项 " + _counts_line(_counts(view)) + "。")
    issues = [i for i in res.get("issues", []) if not rid or i["rule_id"] == rid]
    if issues:
        lines.append(f"问题清单（{len(issues)} 项）：")
        for i in issues[:max_items]:
            lines.append(f"- [{i['rule_id']} {i['status']}] {i['item']}：{i['finding']}")
        if len(issues) > max_items:
            lines.append(f"……另有 {len(issues) - max_items} 项，见左侧结果。")
    else:
        lines.append("问题清单：没有\"问题\"或\"建议\"的项。")
    cons = [x for x in ((res.get("consistency") or {}).get("sections") or []) if not rid]
    if cons:                                   # 图纸一致性（10/30）：单列，不计入上面的问题数
        lines.append("图纸一致性（不计入规范问题数）：" + "；".join(
            f"{x['name']} {x['status']}" + (f"（{x['counts'].get('需核对', 0)} 处需核对）" if x["counts"].get("需核对") else "") for x in cons) + "。")
    lines.append("各项定位与\"需核对\"的原因见左侧结果；如识别有误，可告诉我正确信息后重新检查。")
    return "\n".join(x for x in lines if x)


def overview_lines(ov):
    """图纸概况（V0.2，不判定）：每张平面的户数与户型、门窗数、类别不确定的房间数。代码排版。"""
    if not ov:
        return []
    if not ov.get("available"):
        return [f"图纸概况：{ov.get('reason') or '平面模型不可用'}。"] if ov.get("reason") else []
    out = ["图纸概况（只汇总识别结果，不作判定）："]
    for v in ov.get("views", []):
        if v.get("status") != "可处理":
            out.append(f"- {v['title']}：未建出平面模型（{v.get('reason') or '不可处理'}）")
            continue
        types = {}
        for u in v.get("units", []):
            types[u["type"]] = types.get(u["type"], 0) + 1
        ut = "、".join(f"{t}×{n}" if n > 1 else t for t, n in types.items())
        out.append(f"- {v['title']}：{v['unit_count']} 户" + (f"（{ut}，户型为推测）" if ut else "")
                   + f"；门 {v['doors']} 樘、窗 {v['windows']} 樘" + (f"；{v['uncertain_rooms']} 间房间类别不确定" if v.get("uncertain_rooms") else ""))
    return out + egress_lines(ov.get("egress"))


def egress_lines(eg):
    """疏散概况（V0.3，不判定）：每个单元的户数、楼梯、安全出口、该层面积、最远户门距离、是否须设 2 个安全出口。代码排版。"""
    if not eg:
        return []
    if not eg.get("available") or eg.get("not_applicable"):
        return [f"疏散概况：{eg.get('reason')}。"] if eg.get("reason") else []
    h = eg.get("height") or {}
    out = ["疏散概况：建筑高度 " + (f"{h['value_m']:g} m（{h['source']}）" if h.get("value_m") is not None else "读不到，请补充建筑高度") + "。"]
    for u in eg.get("units", []):
        area = f"{u['floor_area_m2']:.2f} m²" if u.get("floor_area_m2") is not None else "读不出"
        far = f"{u['farthest_m']:.2f} m" if u.get("farthest_m") is not None else "未求出"
        out.append(f"- {u['view']} {u['unit']}：{u['households']} 户；{u['stairs']} 部楼梯（{'、'.join(u['forms']) or '形式读不出'}）；安全出口 {u['exits']} 个；"
                   f"该层面积 {area}；最远户门 {far}；须设 2 个安全出口：{u['must_two']}")
    return out


def render_recheck(prev, new, change_texts):
    """drawing_recheck 成功后的回答：本次修正项、新版本号、四档问题数的变化、结论发生变化的检查项，指向左侧第 n 次修正。
    问题数变化与结论变化的检查项都来自 drawing.rules.compare.diff（同一比对键），逐项相加一致。"""
    from drawing.rules.compare import diff
    res = new.get("result") or {}
    ver = res.get("version") or new.get("latest_version") or 0
    lines = [f"已按修正重新检查，生成第 {ver} 版结果。", "本次修正项（原识别值 → 修正值）："]
    lines += [f"- {t}" for t in change_texts] or ["- （无）"]
    d = diff(prev or {}, res)
    c0, c1 = d["counts"]
    moved = [f"{k} {c0[k]} → {c1[k]}" for k in drawing_api.COUNT_KEYS if c0[k] != c1[k]]
    lines.append("问题数变化：" + ("；".join(moved) if moved else f"四档问题数没有变化（{_counts_line(c1)}）") + "。")
    changed = [f"- [{c['rule_id']}] {c['item']}" + (f"（{c['location']}）" if c["location"] and c["location"] not in c["item"] else "")
               + f"：{c['old'] or '（原无此项）'} → {c['new'] or '（本版无此项）'}" for c in d["changed"]]
    if changed:
        lines.append(f"结论发生变化的检查项（{len(changed)} 项）：")
        lines += changed[:CHANGED_ITEMS]
        if len(changed) > CHANGED_ITEMS:
            lines.append(f"……另有 {len(changed) - CHANGED_ITEMS} 项。")
    else:
        lines.append("没有检查项的结论发生变化。")
    lines.append(f"详细结果见左侧第 {ver} 次修正。")
    return "\n".join(lines)


def context_line(s, invite_code):
    """给调度模型的对话状态：关联的图纸任务与可修正的对象编号（问题与需核对项各最多 30 个）。"""
    tid = linked_task(s)
    if not tid:
        return ""
    p = drawing_api.task_payload(tid, invite_code)
    if p is None or p.get("status") != "done" or not p.get("result"):
        return f"本会话关联了图纸任务 {tid}，当前状态：{(p or {}).get('status', '不存在')}。"
    res = p["result"]
    objs = [f"{m['object_id']}（{i['rule_id']} {m.get('item', i['item'])} {i['status']}）"
            for i in res.get("issues", []) for m in (i.get("members") or [i])][:30]   # 合并项展开为各对象编号
    objs += [f"{it.get('object_id')}（{r['id']} {it['item']} 需核对）" for r in res.get("rules", [])
             for it in r.get("items", []) if it["status"] == "需核对"][:30]
    bi = res.get("building_info") or {}
    return (f"本会话关联了图纸任务 {tid}（{p.get('file_name', '')}，第 {p.get('version', 0)} 版结果，前提 {json.dumps(p.get('premise'), ensure_ascii=False)}）。"
            f"识别出的建筑信息：层数 {bi.get('storeys')}，层高 {json.dumps(bi.get('storey_heights', [])[:10], ensure_ascii=False)}。"
            f"可引用的对象编号：{'；'.join(objs) or '无'}。")


# ---------------- 评论标注（阶段 3 任务 ④）：图上位置 → 检查对象 → 上下文一行 ----------------
DOOR_RADIUS_MM = 1000.0       # 点（或画笔包围盒中心）离门不超过 1 m 才算"在这扇门旁"
MAX_RULE_CODES = 5            # 相关检查项编号最多列几个
NO_VIEW = "（全图，未识别视图图名）"     # 与 drawing.revise.export.PLACEHOLDER_VIEW 同写法
GUIDE_EDIT = (
    '若用户明确要求修改审查结果、房间类别、门的一侧/两侧或将某条标为已解决/不检查，'
    '直接调用 drawing_apply_change（说“这里/这处/这间”用 scope="single"，说“这类/这种/都/所有/以后”用 scope="similar"）；'
    '若范围（单处还是同类）、动作方式、目标或新类别不明确，严禁猜测并调用修改工具，直接用带问号（？）的一句追问用户；'
    '只是提问或讨论则照常回答不修改；要改房间边界时请引导点“回到功能格局修改”。'
)
EDIT_GUIDE_MARKER = "回到功能格局修改"
EDIT_GUIDE_REPLY = (
    '如需修改房间类别、门的两侧或房间边界，请点页面上方的"回到功能格局修改"，改完后会按你的修改重新检查。'
)
EDIT_CUE_WORDS = (
    "改成", "改为", "换成", "修改为", "修改成",
    "应该是", "其实是", "实际上是", "本来是",
    "识别错", "认错", "识别有误", "识别不对", "认成",
    "类别", "边界", "切分", "合并", "门开向", "门的两侧", "门两侧",
)
EDIT_CUE_RE = re.compile(
    "|".join(re.escape(w) for w in EDIT_CUE_WORDS)
    + r"|不是(?!说)[^吗呢\n]{1,16}(?:而是|是)"
)


def has_edit_cue(message):
    """用户消息是否像在要求修改房间类别、门的两侧或边界识别结果。"""
    return bool(EDIT_CUE_RE.search(message or ""))


def should_append_edit_guide(anchor, message, answer):
    """本轮带图上位置、用户话命中修改线索词、且回答尚未包含引导时返回 True。"""
    if not anchor:
        return False
    if EDIT_GUIDE_MARKER in (answer or ""):
        return False
    return has_edit_cue(message)


# ---------------- 评论里提议记为核对口径（阶段 4 任务 ③，画布便签第 10 条） ----------------
PROPOSAL_CUE_WORDS = (
    "都是", "这种", "这类", "这样的", "同类", "一律", "全部", "以后",
    "全都", "都按", "全按", "均按", "统一按", "通通", "统统", "类似",
)
PROPOSAL_CUE_RE = re.compile("|".join(re.escape(w) for w in PROPOSAL_CUE_WORDS))

# 允许作口径的 12 类及其常用说法对照（16 类去掉楼梯间、电梯井、电梯前室、公共走道；拿不准的说法不收）
PROPOSAL_CATEGORY_ALIASES = {
    "卧室": "卧室",
    "主卧": "卧室",
    "次卧": "卧室",
    "客卧": "卧室",
    "儿童房": "卧室",
    "老人房": "卧室",
    "起居室/客厅": "起居室/客厅",
    "起居室": "起居室/客厅",
    "客厅": "起居室/客厅",
    "餐厅": "餐厅",
    "厨房": "厨房",
    "卫生间": "卫生间",
    "洗手间": "卫生间",
    "厕所": "卫生间",
    "主卫": "卫生间",
    "客卫": "卫生间",
    "公卫": "卫生间",
    "浴室": "卫生间",
    "阳台": "阳台",
    "生活阳台": "阳台",
    "景观阳台": "阳台",
    "套内过道": "套内过道",
    "户内过道": "套内过道",
    "入户过道": "套内过道",
    "玄关": "套内过道",
    "过道": "套内过道",
    "储物间": "储物间",
    "储藏": "储物间",
    "储藏间": "储物间",
    "储藏室": "储物间",
    "杂物间": "储物间",
    "衣帽间": "衣帽间",
    "衣柜间": "衣帽间",
    "步入式衣帽间": "衣帽间",
    "步入式衣柜": "衣帽间",
    "设备/管井": "设备/管井",
    "管井": "设备/管井",
    "水井": "设备/管井",
    "风井": "设备/管井",
    "强电井": "设备/管井",
    "弱电井": "设备/管井",
    "电井": "设备/管井",
    "管道井": "设备/管井",
    "设备井": "设备/管井",
    "设备间": "设备/管井",
    "设备平台": "设备/管井",
    "庭院/室外": "庭院/室外",
    "庭院": "庭院/室外",
    "露台": "庭院/室外",
    "其他": "其他",
}
_PROPOSAL_EVAC_TERMS = (
    "楼梯间", "电梯井", "电梯前室", "公共走道",
    "合用前室", "消防电梯前室", "前室", "公共过道", "公区过道",
)
_PROPOSAL_TERM_MAP = {**PROPOSAL_CATEGORY_ALIASES, **{t: "__EVAC__" for t in _PROPOSAL_EVAC_TERMS}}
_PROPOSAL_TERM_RE = re.compile("|".join(re.escape(k) for k in sorted(_PROPOSAL_TERM_MAP, key=len, reverse=True)))
_PROPOSAL_OTHER_PRONOUN_AFTER_RE = re.compile(r"^(?:房间|地方|位置|问题|情况|规则|楼层|门|窗|层|人|的|都|也|还)")
_PROPOSAL_OTHER_PREFIX_RE = re.compile(r"(?:是|为|成|作|归|类|按)\s*$")
_PROPOSAL_NEG_RE = re.compile(r"(?:不是|并非|不算|别按|不要按|别设为|不要设为|别当成|不要|非)\s*$")
_PROPOSAL_TARGET_RE = re.compile(
    r"(?:都是|全是|一律是|一律按|都按|全按|均按|统一按|改为|改成|换成|修改为|修改成|定为|记为|设为|算作|归为|视为|其实是|应该是|本来是)\s*(?:按|为|成)?\s*$"
)


def extract_proposal_category(message):
    """从评论文本中提取唯一明确的可作口径类别（12 类之一）；疏散四类、否定、多类别歧义或拿不准时返回 None。"""
    msg = (message or "").strip()
    if not msg:
        return None
    hits = []
    for m in _PROPOSAL_TERM_RE.finditer(msg):
        term = m.group(0)
        start, end = m.span()
        before = msg[max(0, start - 8):start]
        after = msg[end:]
        if term == "其他":
            if _PROPOSAL_OTHER_PRONOUN_AFTER_RE.match(after):
                continue
            if not _PROPOSAL_OTHER_PREFIX_RE.search(before) and after.strip():
                continue
        neg = bool(_PROPOSAL_NEG_RE.search(before)) and not before.endswith("不是说")
        target = bool(_PROPOSAL_TARGET_RE.search(before))
        hits.append((_PROPOSAL_TERM_MAP[term], neg, target))
    pos = [cat for cat, neg, _ in hits if not neg]
    if not pos:
        return None
    targets = [cat for cat, neg, tgt in hits if tgt and not neg]
    if targets:
        if len(set(targets)) != 1:
            return None
        if "还是" in msg and len(set(pos)) > 1:
            return None
        cat = targets[0]
        return None if cat == "__EVAC__" else cat
    if len(set(pos)) != 1:
        return None
    cat = pos[0]
    return None if cat == "__EVAC__" else cat


def parse_rule_proposal(anchor, message):
    """纯函数：判断带位置评论是否满足提议记为核对口径的文本与位置基础条件（不查库）。"""
    from . import check_rules
    if not isinstance(anchor, dict):
        return None
    obj = anchor.get("object") or {}
    if obj.get("kind") != "房间":
        return None
    oid = (obj.get("object_id") or "").strip()
    if not oid:
        return None
    msg = (message or "").strip()
    if not msg or not PROPOSAL_CUE_RE.search(msg):
        return None
    cat = extract_proposal_category(msg)
    if not cat or cat not in check_rules.ALLOWED_CATEGORIES:
        return None
    return {"object_id": oid, "category": cat, "label": obj.get("label") or ""}


def detect_rule_proposal(anchor, message, task_id, invite_code):
    """评论提议完整判定：基础条件 + 源房间校验（与 preview_check_rule 一致）。"""
    from . import check_rules
    cand = parse_rule_proposal(anchor, message)
    if cand is None or not task_id:
        return None
    if not check_rules.can_propose_source_room(task_id, invite_code, cand["object_id"], cand["category"]):
        return None
    return {"task_id": task_id, **cand}


def _stroke_points(anchor):
    pts = anchor.get("stroke") if anchor.get("kind") == "stroke" else None
    return [(float(p[0]), float(p[1])) for p in pts] if pts else [(float(anchor["x"]), float(anchor["y"]))]


def _bounds(pts):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _frame_bounds(m):
    pts = m.get("frame") or []
    return _bounds(pts) if pts else tuple(m["box"])


def _in_poly(x, y, poly):
    """射线法：点是否在多边形内（边上不保证）。"""
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i][0], poly[i][1]
        x2, y2 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _poly_area(poly):
    return abs(sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))) / 2


def _overlap(a, b):
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w >= 0 and h >= 0 else -1.0


def place_text(place):
    """问题清单第二行位置（row.place）的纯文字写法：楼层 · 房间 · 轴线（图名另给，不重复；推测的房间写"（推测）"）。"""
    if not place:
        return ""
    rooms = "".join((x.get("sep") and f" {x['sep']} ") or (x.get("text", "") + ("（推测）" if x.get("guess") else "")) for x in place.get("rooms") or [])
    return " · ".join(x for x in (place.get("sheet"), place.get("floors"), rooms.strip(), place.get("axis")) if x)


def locate_in(anchor, layout, model):
    """按位置找最近的检查对象（纯函数，数据由调用方给）：先看点（画笔取包围盒）落在哪个审图批注框里，其次落在哪个房间多边形里、
    离哪扇门最近（≤ DOOR_RADIUS_MM），都没有为空白。画笔以包围盒中心代表"落在哪个房间 / 离哪扇门"。
    → {object_id, kind: 批注 / 房间 / 门 / 空白, label, rule_codes, view_title}"""
    from drawing.revise.export import OTHER_PAGE
    pts = _stroke_points(anchor)
    bb = _bounds(pts)
    cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
    stroke = anchor.get("kind") == "stroke" and len(pts) > 1
    codes_by_oid = {}
    row_by_code = {}
    for r in model.get("rows") or []:
        row_by_code[r["code"]] = r
        if r.get("object_id"):
            codes_by_oid.setdefault(r["object_id"], []).append(r["code"])
    blank = {"object_id": "", "kind": "空白", "label": "", "rule_codes": [], "view_title": ""}
    titles = {v["view_id"]: v.get("title") or "" for v in layout.get("views") or []}
    vid = anchor.get("view_id") or None

    # 1. 审图批注框：点落在框内；画笔时与包围盒重叠最多的框。多个时取面积最小（点）/ 重叠最多（画笔）
    best = None
    for pg in model.get("pages") or []:
        for m in pg.get("marks") or []:
            fb = _frame_bounds(m)
            if stroke:
                score = _overlap(bb, fb)
                if score < 0:
                    continue
            elif not (fb[0] <= pts[0][0] <= fb[2] and fb[1] <= pts[0][1] <= fb[3]):
                continue
            else:
                score = 0.0
            area = max((fb[2] - fb[0]) * (fb[3] - fb[1]), 1e-9)
            key = (score, -area)
            if best is None or key > best[0]:
                best = (key, pg, m)
    if best is not None:
        _, pg, m = best
        title = pg.get("title") or ""
        title = "" if title == OTHER_PAGE else title
        member = next((x for x in m.get("members") or [] if _in_box(x["box"], bb if stroke else (pts[0][0], pts[0][1]))), None)
        code = member["code"] if member else m["code"]
        label_code = member["code"] if member else (m.get("label") or m["code"])
        place = place_text((row_by_code.get(code) or {}).get("place")) if (member or not m.get("members")) else ""
        rule_codes = [code] if (member or not m.get("members")) else [x["code"] for x in m["members"]]
        return {"object_id": code, "kind": "批注", "label": f"批注 {label_code}" + (f"（{place}）" if place else ""),
                "rule_codes": rule_codes[:MAX_RULE_CODES], "view_title": title}

    # 2. 房间多边形（嵌套时取面积最小的）
    rooms = [r for r in layout.get("rooms") or [] if (not vid or r.get("view_id") == vid) and r.get("outline")]
    hit = [r for r in rooms if _in_poly(cx, cy, r["outline"])]
    if hit:
        r = min(hit, key=lambda x: _poly_area(x["outline"]))
        nm = r.get("name") or r.get("category") or "未识别房间"
        tag = {"推测": "（推测）", "AI 推测": "（AI 推测）"}.get(r.get("state") or "", "")
        label = (f"{r['unit']} " if r.get("unit") else "") + nm + tag
        return {"object_id": r["object_id"], "kind": "房间", "label": label, "rule_codes": codes_by_oid.get(r["object_id"], [])[:MAX_RULE_CODES],
                "view_title": titles.get(r.get("view_id"), "")}

    # 3. 最近的门（≤ DOOR_RADIUS_MM）
    doors = [d for d in layout.get("doors") or [] if (not vid or d.get("view_id") == vid) and d.get("x") is not None and d.get("y") is not None]
    near = min(doors, key=lambda d: (d["x"] - cx) ** 2 + (d["y"] - cy) ** 2, default=None)
    if near is not None and ((near["x"] - cx) ** 2 + (near["y"] - cy) ** 2) ** 0.5 <= DOOR_RADIUS_MM:
        names = {r["object_id"]: r.get("name") or r.get("category") for r in layout.get("rooms") or [] if r.get("view_id") == near.get("view_id")}
        sides = [(s.get("category") or names.get(s.get("room")) or "未识别") for s in near.get("sides") or []]
        width = f" {near['width_mm']:g} mm" if near.get("width_mm") else ""
        return {"object_id": near["object_id"], "kind": "门", "label": f"门{width}" + (f"（{' ↔ '.join(sides)}）" if sides else ""),
                "rule_codes": codes_by_oid.get(near["object_id"], [])[:MAX_RULE_CODES], "view_title": titles.get(near.get("view_id"), "")}
    return {**blank, "view_title": titles.get(vid, "") if vid else ""}


def _in_box(b, ref):
    if len(ref) == 4:
        return _overlap(ref, b) >= 0
    return b[0] <= ref[0] <= b[2] and b[1] <= ref[1] <= b[3]


def locate(task_id, invite_code, anchor):
    """评论的位置 → 检查对象（见 locate_in）。view_id 必须是这份图纸 /layout 里的视图（为空表示画在空白处）。
    图纸已到期、未完成等按 drawing_api.FigureRequestError 抛出（状态码与 detail 与整套图接口一致）。"""
    layout = drawing_api.layout_payload(task_id, invite_code)
    vid = anchor.get("view_id")
    if vid and vid not in {v["view_id"] for v in layout.get("views") or []}:
        raise drawing_api.FigureRequestError(400, "bad_anchor", "评论位置所在的视图不在这份图纸里")
    _, _, _, model = drawing_api._export_ctx(task_id, invite_code)
    return locate_in(anchor, layout, model)


def anchor_line(anchor, detail=""):
    """本轮带图上位置时，调度上下文在图纸上下文行之后多出的一行（文字见 docs/提示词改动_V0.11助手自主修改_20261128.md；没有位置时不出现）。"""
    pen = "（画笔圈出的范围）" if anchor.get("kind") == "stroke" else ""
    obj = anchor.get("object") or {}
    if not obj or obj.get("kind") in (None, "", "空白"):
        return f"本轮是用户在图上空白处的评论{pen}，没有对应的检查对象，按整份图纸的检查结果回答。{GUIDE_EDIT}"
    codes = "、".join(obj.get("rule_codes") or []) or "无"
    title = obj.get("view_title") or anchor.get("view_title") or NO_VIEW
    det = f"；{detail}" if detail else ""
    return f"本轮是用户在图上{title}的评论{pen}（位置：{obj.get('label', '')}；相关检查项：{codes}{det}）。{GUIDE_EDIT}"


# ---------------- 执行 ----------------
def execute(name, args, s, invite_code, message):
    """返回 {"status", "text", "payload"?, "pending"?}。text 为渲染后的回答。"""
    tid = linked_task(s)
    if not tid:
        return {"status": "no_task", "text": "本会话还没有关联图纸自查任务。请先在图纸自查页面上传图纸，再从结果页进入对话。"}
    if name == "drawing_result":
        p = drawing_api.task_payload(tid, invite_code)
        if p is None:
            return {"status": "no_task", "text": "关联的图纸任务不存在或不属于当前邀请码。"}
        if p["status"] == "expired":
            return {"status": "expired", "text": p.get("detail", "图纸已过期删除，请重新上传。")}
        if p["status"] != "done":
            return {"status": p["status"], "text": f"图纸任务当前状态：{p['status']}（{p.get('stage') or p.get('error', '')}），完成后再查看。"}
        return {"status": "ok", "text": render_summary(p, args.get("rule_id")), "payload": p}
    if name == "drawing_revise":
        return _revise(tid, s, invite_code, message)
    # ---- drawing_recheck：确认由代码强制 ----
    pending = (s.get("state") or {}).get("pending") or {}
    confirmed = pending.get("type") == "DRAWING_CONFIRM" and pending.get("task_id") == tid and AFFIRM.match(message or "")
    if confirmed:
        before = drawing_api.task_payload(tid, invite_code) or {}
        try:
            p = drawing_api.recheck(tid, invite_code, pending["corrections"])
        except drawing_api.RecheckError as e:
            s["state"].pop("pending", None)
            return {"status": e.code, "text": f"未能重新检查：{e.message}"}
        s["state"].pop("pending", None)
        return {"status": "ok", "text": render_recheck(before.get("result"), p, pending.get("texts") or []), "payload": p}
    try:
        normalized, chg = preview(tid, invite_code, args["corrections"])
    except drawing_api.RecheckError as e:
        s["state"].pop("pending", None)
        return {"status": e.code, "text": f"不能按这样修正：{e.message}"}
    s.setdefault("state", {})["pending"] = {"type": "DRAWING_CONFIRM", "task_id": tid, "corrections": args["corrections"],
                                            "texts": [c.get("text") or change_text(c) for c in chg]}
    text = ("我将按以下修正重新检查这份图纸（原识别值 → 修正值）：\n" + render_changes(chg) +
            "\n\n修正只改变用于判定的输入信息，不改变规范限值。确认无误请回复“确认”；如需调整请直接说明。")
    return {"status": "confirm", "text": text, "pending": True}


def _revise(tid, s, invite_code, message):
    """改后复查的对话入口（V0.5）：先复述"作为哪次检查的第 N 版"并请用户确认；下一轮确认后给出上传入口（不在对话中上传或执行检查）。"""
    import time as _t
    state = s.setdefault("state", {})
    pending = state.get("pending") or {}
    try:
        parent = drawing_api.revise_target(tid, invite_code)
    except drawing_api.ReviseError as e:
        state.pop("pending", None)
        return {"status": e.code, "text": f"不能上传修改后的图纸复查：{e.message}"}
    rev = (parent["revision"] or 1) + 1
    when = _t.strftime("%m-%d %H:%M", _t.localtime(parent["finished_at"] or parent["created_at"]))
    if pending.get("type") == "DRAWING_REVISE" and pending.get("task_id") == tid and AFFIRM.match(message or ""):
        state.pop("pending", None)
        return {"status": "upload", "upload": {"task_id": tid, "revision": rev},
                "text": (f"好的，请在下方选择修改后的图纸（DWG）上传。系统会把它作为《{parent['file_name']}》的第 {rev} 版做完整检查，"
                         f"再与第 {rev - 1} 版逐条对比，告诉你上次的问题改好了没有。\n复查不计入每日图纸额度；与上一版差异过大时按新上传处理并计入额度。")}
    state["pending"] = {"type": "DRAWING_REVISE", "task_id": tid, "revision": rev}
    return {"status": "confirm", "pending": True,
            "text": (f"要上传修改后的图纸，作为《{parent['file_name']}》（第 {rev - 1} 版，{when} 检查）的第 {rev} 版复查吗？"
                     f"确认请回复“确认”；如果要复查的是另一份图纸，请先从那份图纸的结果页进入对话。")}


def preview(task_id, invite_code, corrections):
    """校验修正项并给出"原识别值 → 修正值"（累计之前已确认的修正），不执行重新检查。"""
    from drawing.rules.corrections import CorrectionError, changes, merge, validate as cvalidate
    t = drawing_api._task(task_id)
    if t is None or not members.task_access(t, invite_code):
        raise drawing_api.RecheckError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done" or drawing_api.expired(t):
        raise drawing_api.RecheckError(410, "expired", f"{drawing_api.files_gone_reason(subject='图纸')}（或尚未处理完成），不能重新检查")
    a = json.loads((drawing_api._task_dir(task_id) / "analysis.json").read_text(encoding="utf-8"))
    try:
        new = cvalidate(corrections, a)
    except CorrectionError as e:
        raise drawing_api.RecheckError(422, "invalid_correction", "；".join(e.errors))
    if not (new["premise"] or new["building"] or new["objects"]):
        raise drawing_api.RecheckError(422, "empty_correction", "没有修正内容")
    return new, [c for c in changes(a, merge({}, new), json.loads(t["premise_json"] or "{}"))]
