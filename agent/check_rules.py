# -*- coding: utf-8 -*-
"""阶段 4：核对口径记忆（数据、同类条件生成与匹配、套用与重新判定）。

口径见 docs/阶段4方案_核对口径记忆.md 第 3–5 节与 docs/图纸自查规则_V0.8.md：
- 口径保存在 check_rules / check_rule_exclusions 表，不进 memories 表、不进调度上下文、不导出导入；
- 第一版只做房间类别口径，且不允许设为楼梯间、电梯井、电梯前室、公共走道（第 44 条 A）；
- 同类条件与硬排除全部由确定性代码完成，不用 AI；用户逐个确认 > 核对口径 > 识别；
- 命中多条类别不同的口径时不套用并列出冲突；
- 没有口径时对现有判定、返回体与写库内容逐字节无影响。
"""
import copy
import hashlib
import json
import math
import re
import sys
import threading
import time
import uuid
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime

from shapely.geometry import Polygon
from shapely.ops import unary_union

from drawing.rules.corrections import (
    DOOR_SIDE_ALIASES,
    EVAC_ROOM_CATEGORIES,
    PLAN_CATEGORIES,
    ROOM_CATEGORY_ALIASES,
    SPECIAL_DOOR_SIDES,
)
from drawing.rules.r_rooms import ai_evidence, detect_beds, detect_fixtures

from . import collab, events, members, store

PROJECT_RULE_LIMIT = 50
ALLOWED_CATEGORIES = tuple(c for c in PLAN_CATEGORIES if c not in EVAC_ROOM_CATEGORIES)
DOOR_TARGETS = ("室外", "阳台/平台", "柜体", "识别房间")
_DOOR_TARGET_ALIASES = {
    **DOOR_SIDE_ALIASES,
    "这一侧就是识别出的那间房": "识别房间",
    "识别出的那间房": "识别房间",
    "识别出的房间": "识别房间",
}
_DOOR_TARGET_TEXT = {
    "室外": "室外",
    "阳台/平台": "阳台 / 平台",
    "柜体": "柜体",
    "识别房间": "识别出的房间",
}
_DOOR_UNCERTAIN_TEXT = {
    "no_room": "另一侧没有房间",
    "unrecognized_room": "另一侧所在房间未识别",
    "low_confidence": "另一侧房间类别可信度低",
}
SCOPES = ("project", "series", "view")
SCOPE_LABELS = {
    "project": "本项目所有图纸（含以后的版本）",
    "series": "只限这份图纸",
    "view": "只限这张平面",
}
ADJACENT_TARGET_CATS = ("楼梯间", "电梯井", "电梯前室", "公共走道", "卫生间", "厨房", "阳台")
ADJACENT_WALL_MAX_MM = 400.0
ADJACENT_SHARED_MIN_AREA_MM2 = 4000.0
TEXT_MAX_LEN = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS check_rules (
  rule_id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  project_id TEXT,
  source_series_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'room',
  category TEXT NOT NULL,
  text TEXT NOT NULL,
  conditions_json TEXT NOT NULL,
  scope TEXT NOT NULL,
  source_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at REAL,
  updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_check_rules_project ON check_rules(code, project_id, status);
CREATE INDEX IF NOT EXISTS idx_check_rules_series ON check_rules(code, source_series_id, status);
CREATE TABLE IF NOT EXISTS check_rule_exclusions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rule_id TEXT NOT NULL,
  code TEXT NOT NULL,
  series_id TEXT NOT NULL,
  room_object_id TEXT NOT NULL,
  view_title TEXT DEFAULT '',
  location_text TEXT DEFAULT '',
  created_at REAL,
  UNIQUE(rule_id, series_id, room_object_id)
);
CREATE INDEX IF NOT EXISTS idx_check_rule_exclusions_series ON check_rule_exclusions(code, series_id);
CREATE TABLE IF NOT EXISTS proposal_dismissals (
  turn_id INTEGER PRIMARY KEY,
  series_id TEXT NOT NULL,
  code TEXT NOT NULL DEFAULT '',
  dismissed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_proposal_dismissals_series ON proposal_dismissals(series_id);
"""


class CheckRuleError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


_SCOPE_SHORT = {"project": "本项目", "series": "这份图纸", "view": "这张平面"}


def rule_event_summary(prefix, ru):
    """操作记录里核对口径事件的一句话："给出核对口径：标注「储物间」的房间是设备/管井（本项目）"。"""
    loc = (ru.get("source") or {}).get("location_text") or ""
    scope = _SCOPE_SHORT.get(ru.get("scope"), ru.get("scope") or "")
    if ru.get("kind") == "waive":
        head = f"{prefix}：{ru.get('text') or ru.get('category') or ''}"
        return head + (f"（{scope}）" if scope else "")
    if ru.get("kind") == "door":
        tgt = _DOOR_TARGET_TEXT.get(ru.get("category"), ru.get("category") or "")
        head = f"{prefix}：门「{loc}」另一侧是{tgt}" if loc else f"{prefix}：门另一侧是{tgt}"
        return head + (f"（{scope}）" if scope else "")
    head = f"{prefix}：标注「{loc}」的房间是{ru.get('category') or ''}" if loc else f"{prefix}：房间是{ru.get('category') or ''}"
    return head + (f"（{scope}）" if scope else "")


def _record_rule_event(ru, code, kind, prefix, extra=None):
    """核对口径的给出 / 改措辞 / 暂停 / 恢复 / 撤销 / 排除记进项目操作记录（口径不在项目里时什么也不做）。"""
    src = ru.get("source") or {}
    sid = ru.get("source_series_id")
    extra = extra or {}
    target = {"rule_id": ru["rule_id"], "series_id": sid, "task_id": src.get("task_id"), "file_name": src.get("file_name"), **extra}
    summary = rule_event_summary(prefix, ru)
    if extra.get("place"):
        summary += f"：{extra['place']}"
    if ru.get("project_id"):
        events.record(ru["project_id"], code, kind, summary, target, series_id=sid)
    else:
        events.record_series(sid, code, kind, summary, target)


def _snapshot_given_by_in_conn(c, rules):
    """在 store._lock 内预取共享项目的给出人信息，供锁外拼接到口径列表（单成员项目与独立图纸返回空映射）。"""
    ids = [r["rule_id"] for r in rules if r.get("project_id")]
    if not ids:
        return {}
    ph = ",".join("?" for _ in ids)
    codes = {r["rule_id"]: r["code"] for r in c.execute(f"SELECT rule_id, code FROM check_rules WHERE rule_id IN ({ph})", tuple(ids)).fetchall()}
    counts = {}
    uid_by_rid = {}
    for r in rules:
        pid = r.get("project_id")
        rid = r["rule_id"]
        if not pid or rid not in codes:
            continue
        if pid not in counts:
            counts[pid] = members.member_count_in_conn(c, pid)
        if counts[pid] > 1:
            uid_by_rid[rid] = codes[rid]
    if not uid_by_rid:
        return {}
    names = members._usernames_in_conn(c, list(uid_by_rid.values()))
    return {rid: {"uid": uid, "username": names.get(uid, "")} for rid, uid in uid_by_rid.items()}


def _apply_given_by(rules, given_by_map):
    """在锁外为共享项目的口径附加 given_by 并改写 usage_text 中的“你排除”（与 _add_given_by 逐字节一致）。"""
    if not given_by_map:
        return
    for r in rules:
        gb = given_by_map.get(r["rule_id"])
        if gb is not None:
            r["given_by"] = dict(gb)
            st = r.get("stats")
            if isinstance(st, dict) and isinstance(st.get("usage_text"), str):      # "· 你排除 k 处"：排除的可能是别的成员，共享项目里不写"你"
                st["usage_text"] = st["usage_text"].replace("你排除", "排除")


def _add_given_by(c, rules):
    """共享项目（有其他成员）里，口径多一个 given_by（给出人 {uid, username}）；单成员项目、不在项目里不出现（返回体与原来相同）。"""
    _apply_given_by(rules, _snapshot_given_by_in_conn(c, rules))


def ensure_schema(c):
    c.executescript(SCHEMA)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(check_rules)").fetchall()}
    if "kind" not in cols:
        c.execute("ALTER TABLE check_rules ADD COLUMN kind TEXT NOT NULL DEFAULT 'room'")


def normalize_door_target(raw):
    if not isinstance(raw, str):
        raise CheckRuleError(422, "invalid_rule", "门口径结论应为文字")
    v = _DOOR_TARGET_ALIASES.get(raw.strip(), raw.strip())
    if v not in DOOR_TARGETS:
        raise CheckRuleError(422, "invalid_rule", f"门口径只能记为 {' / '.join(DOOR_TARGETS)}")
    return v


def _norm_cat(raw):
    if not isinstance(raw, str):
        return ""
    v = ROOM_CATEGORY_ALIASES.get(raw.strip(), raw.strip())
    return v


def normalize_rule_category(raw):
    """校验并归一化口径类别（16 类里除疏散相关 4 类之外的 12 类）。"""
    v = _norm_cat(raw)
    if v in EVAC_ROOM_CATEGORIES:
        raise CheckRuleError(422, "invalid_rule", f"第一版核对口径不能设为“{v}”，请在功能格局里逐个确认")
    if v not in ALLOWED_CATEGORIES:
        raise CheckRuleError(422, "invalid_rule", f"核对口径类别只能是 {' / '.join(ALLOWED_CATEGORIES)}")
    return v


def normalize_scope(raw, in_project=True):
    s = (raw or "").strip()
    if s not in SCOPES:
        raise CheckRuleError(422, "invalid_rule", "范围只能是 project（本项目）/ series（只限这份图纸）/ view（只限这张平面）")
    if s == "project" and not in_project:
        raise CheckRuleError(422, "invalid_rule", "未放入项目的图纸窗口只能设置只限这份图纸或只限这张平面的口径")
    return s


def normalize_text(raw, fallback=""):
    t = re.sub(r"\s+", " ", (raw if raw is not None else fallback) or "").strip()
    if not t:
        raise CheckRuleError(422, "invalid_rule", "口径说明文字不能为空")
    if len(t) > TEXT_MAX_LEN:
        raise CheckRuleError(422, "invalid_rule", f"口径说明文字不能超过 {TEXT_MAX_LEN} 个字")
    return t


# ---------------- 级联清理与移入项目 ----------------
def delete_project_rules_in_conn(c, project_id, code):
    """删除项目时物理清除本项目全部口径与排除记录（共享项目里全体成员给出的口径一起删，所以不再按 code 过滤）。"""
    if not project_id:
        return
    c.execute(
        "DELETE FROM check_rule_exclusions WHERE rule_id IN "
        "(SELECT rule_id FROM check_rules WHERE project_id=?)",
        (project_id,),
    )
    c.execute("DELETE FROM check_rules WHERE project_id=?", (project_id,))


def delete_series_rules_in_conn(c, series_id, code):
    """删除图纸窗口时清除只限该图纸的口径（series / view 或未放入项目）、该图纸上的排除记录及提议忽略记录。"""
    if not series_id:
        return
    c.execute("DELETE FROM check_rule_exclusions WHERE series_id=?", (series_id,))       # 同一系列的排除不论谁排除的一起删
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='proposal_dismissals'").fetchone():
        c.execute("DELETE FROM proposal_dismissals WHERE series_id=?", (series_id,))
    rows = c.execute(
        "SELECT rule_id FROM check_rules WHERE source_series_id=? "
        "AND (COALESCE(project_id, '')='' OR scope IN ('series', 'view'))",
        (series_id,),
    ).fetchall()
    if rows:
        rids = [r["rule_id"] for r in rows]
        ph = ",".join("?" for _ in rids)
        c.execute(f"DELETE FROM check_rule_exclusions WHERE rule_id IN ({ph})", tuple(rids))
        c.execute(f"DELETE FROM check_rules WHERE rule_id IN ({ph})", tuple(rids))


def delete_series_rules(series_id, code):
    if not series_id:
        return
    with store._lock, store._conn() as c:
        delete_series_rules_in_conn(c, series_id, code)


def move_series_to_project_in_conn(c, code, series_id, project_id, now=None):
    """图纸窗口移入项目时，窗口内独立口径跟着进项目，范围（series / view）不自动放宽。"""
    if not series_id or not project_id:
        return 0
    now = time.time() if now is None else now
    existing = c.execute(
        "SELECT COUNT(*) AS n FROM check_rules WHERE project_id=?",
        (project_id,),
    ).fetchone()["n"]
    room_left = max(0, PROJECT_RULE_LIMIT - existing)
    if room_left <= 0:
        return 0
    rows = c.execute(
        "SELECT rule_id FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=? "
        "ORDER BY created_at ASC, rule_id ASC LIMIT ?",
        (code, series_id, room_left),
    ).fetchall()
    if not rows:
        return 0
    rids = [r["rule_id"] for r in rows]
    ph = ",".join("?" for _ in rids)
    c.execute(
        f"UPDATE check_rules SET project_id=?, updated_at=? WHERE rule_id IN ({ph})",
        (project_id, now, *rids),
    )
    return len(rids)


# ---------------- 房间几何与同类条件 ----------------
def _room_poly(r):
    if r.get("outlines"):
        polys = [Polygon(o).buffer(0) for o in r["outlines"] if len(o) >= 3]
        polys = [p for p in polys if not p.is_empty and p.area > 0]
        return unary_union(polys) if polys else None
    out = r.get("outline") or []
    if len(out) < 3:
        return None
    p = Polygon(out).buffer(0)
    return p if not p.is_empty and p.area > 0 else None


def _room_door_ids(v, r):
    rid = r.get("id")
    doors = set(r.get("doors") or [])
    for d in v.get("doors") or []:
        if any(sd.get("room") == rid for sd in (d.get("sides") or [])):
            if d.get("id"):
                doors.add(d["id"])
    return doors


def _view_neighbors(v, uc_rooms=None, uobj=None, car_rooms=None):
    """平面内每个房间的相邻房间与高可信度目标类别：
    共墙（间距 ≤ 400 mm 且共墙带宽重叠 ≥ 4000 mm²）或经门相连。
    返回 {room_id: {相邻类别, ...}}。"""
    rooms = v.get("rooms") or []
    by_rid = {r["id"]: r for r in rooms if r.get("id")}
    adj_rids = defaultdict(set)

    # 1. 经门相连
    for d in v.get("doors") or []:
        side_rids = [sd.get("room") for sd in (d.get("sides") or []) if sd.get("room") in by_rid]
        if len(side_rids) >= 2:
            for a in side_rids:
                for b in side_rids:
                    if a != b:
                        adj_rids[a].add(b)
    by_door = defaultdict(list)
    for r in rooms:
        for did in r.get("doors") or []:
            by_door[did].append(r["id"])
    for rids in by_door.values():
        if len(rids) >= 2:
            for a in rids:
                for b in rids:
                    if a != b:
                        adj_rids[a].add(b)

    # 2. 共墙相连
    polys = [(r["id"], _room_poly(r)) for r in rooms if r.get("id")]
    for i in range(len(polys)):
        rid1, p1 = polys[i]
        if p1 is None:
            continue
        for j in range(i + 1, len(polys)):
            rid2, p2 = polys[j]
            if p2 is None or rid2 in adj_rids[rid1]:
                continue
            gap = p1.distance(p2)
            if gap > ADJACENT_WALL_MAX_MM:
                continue
            b = gap / 2.0 + 10.0
            try:
                if p1.buffer(b).intersection(p2.buffer(b)).area >= ADJACENT_SHARED_MIN_AREA_MM2:
                    adj_rids[rid1].add(rid2)
                    adj_rids[rid2].add(rid1)
            except Exception:  # noqa: BLE001
                continue

    # 提取高可信度相邻目标类别
    eff_cat_conf = {}
    for rid, r in by_rid.items():
        oid = r.get("object_id")
        cr = (uc_rooms or {}).get(oid) if oid else None
        car = (car_rooms or {}).get(oid) if oid else None
        uo = (uobj or {}).get(oid) if oid else None
        if cr:
            cat, conf = _norm_cat(cr.get("category") or r.get("category") or ""), "高"
        elif uo and uo.get("category"):
            cat, conf = _norm_cat(uo["category"]), "高"
        elif car:
            cat, conf = _norm_cat(car.get("category") or r.get("category") or ""), "高"
        else:
            cat, conf = _norm_cat(r.get("category") or ""), r.get("confidence")
        eff_cat_conf[rid] = (cat, conf)

    out = {}
    for rid in by_rid:
        cats = set()
        for nb in adj_rids.get(rid, ()):
            ncat, nconf = eff_cat_conf.get(nb, ("", None))
            if nconf == "高" and ncat in ADJACENT_TARGET_CATS:
                cats.add(ncat)
        out[rid] = cats
    return out


def _ceil_half_m2(val):
    """加 0.5 m² 后向上取到 0.5 m² 的整数倍。"""
    target = round(float(val) + 0.5, 6)
    return round(math.ceil(target * 2.0 - 1e-9) / 2.0, 1)


def generate_conditions(v, r, uc_rooms=None, uobj=None, neighbors=None):
    """按源房间特征生成同类条件（方案第 4.1 节）。"""
    rname = (r.get("name") or "").strip()
    name_cond = {"type": "exact_name", "name": rname} if rname else {"type": "no_name"}
    max_doors = len(_room_door_ids(v, r))
    max_area = _ceil_half_m2(float(r.get("area_m2") or 0.0))
    nb_map = neighbors if neighbors is not None else _view_neighbors(v, uc_rooms=uc_rooms, uobj=uobj)
    adj_set = nb_map.get(r["id"], set())
    adj_cats = [c for c in ADJACENT_TARGET_CATS if c in adj_set]
    return {
        "name": name_cond,
        "max_doors": max_doors,
        "max_area_m2": max_area,
        "adjacent_categories": adj_cats,
        "states": ["推测", "AI 推测", "未识别"],
    }


def condition_texts(cond):
    out = []
    nc = cond.get("name") or {}
    if nc.get("type") == "exact_name" and nc.get("name"):
        out.append(f"房间名为「{nc['name']}」")
    else:
        out.append("没有房间名称")
    md = int(cond.get("max_doors") or 0)
    out.append("没有门" if md == 0 else f"门数 ≤ {md}")
    out.append(f"面积 ≤ {float(cond.get('max_area_m2') or 0):.1f} m²")
    adj = cond.get("adjacent_categories") or []
    if adj:
        out.append("与" + "或".join(adj) + "相邻")
    return out


def default_rule_text(cond, category):
    nc = cond.get("name") or {}
    if nc.get("type") == "exact_name" and nc.get("name"):
        prefix = f"标注「{nc['name']}」的房间"
    else:
        prefix = "无名小房间" if float(cond.get("max_area_m2") or 0) <= 6.0 else "无名房间"
    return f"{prefix}是{category}"[:TEXT_MAX_LEN]


def room_location_text(v, r):
    vtitle = v.get("title") or "平面"
    nm = (r.get("name") or "").strip() or (r.get("category") or "").strip() or "未识别房间"
    unit = (r.get("unit") or "").strip()
    head = f"{unit} {nm}".strip() if unit else nm
    return f"{vtitle} · {head}（{r['id']}）"


def _room_evidence_reason(r, category):
    """V0.8.1：只排除与口径类别不一致的佐证；混有矛盾佐证仍排除。"""
    fx = detect_fixtures(r)
    has_fx = [k for k in ("便器", "洗浴器", "洗面器") if k in fx]
    if has_fx and category != "卫生间":
        return f"房间内有{'、'.join(has_fx)}，不符合口径条件，仍按原判定"
    if category != "厨房" and ai_evidence(r, "厨房", fx):
        return "房间内有灶台或水池，不符合口径条件，仍按原判定"
    if category != "卧室" and detect_beds(r):
        return "房间内有床，不符合口径条件，仍按原判定"
    return None


def _match_room_against_rule(v, r, orig_r, rule, neighbors, uc_rooms, uobj, car_rooms, excluded_oids):
    """判定一个房间相对一条口径的结果：
    返回 (status, reason)：
      status = 'matched' | 'excluded' | 'not_applied' | 'skip'
    """
    oid = r.get("object_id")
    if not oid or r.get("kind") in ("楼梯间", "电梯井"):
        return "skip", None
    if orig_r.get("name_status") == "确定":
        return "skip", None

    cond = rule["conditions"]
    nc = cond.get("name") or {}
    rname = (r.get("name") or "").strip()
    if nc.get("type") == "exact_name":
        if rname != (nc.get("name") or ""):
            return "skip", None
        name_exact = True
    else:
        if rname:
            return "skip", None
        name_exact = False

    door_cnt = len(_room_door_ids(v, r))
    doors_ok = door_cnt <= int(cond.get("max_doors") or 0)
    adj_req = cond.get("adjacent_categories") or []
    adj_ok = not adj_req or bool(set(adj_req) & neighbors.get(r["id"], set()))

    if not doors_ok:
        return ("not_applied", "门数超出口径条件，仍按原判定") if name_exact else ("skip", None)
    if not adj_ok:
        return ("not_applied", "相邻房间不符合口径条件，仍按原判定") if name_exact else ("skip", None)

    if oid in excluded_oids:
        return "excluded", "你排除了这处"
    if r.get("boundary_edit") or re.search(r"-s\d+$", oid):
        return "not_applied", "已修改边界，不套用口径"
    if oid in (uc_rooms or {}) or oid in (car_rooms or {}) or bool((uobj or {}).get(oid, {}).get("category")):
        return "not_applied", "你已逐个确认，优先按你的确认"
    ev_why = _room_evidence_reason(r, rule["category"])
    if ev_why:
        return "not_applied", ev_why
    # V0.8.2：卫生间有洁具时不因外窗排除；矛盾佐证已在上面排除。
    if (r.get("windows") or 0) > 0 and not (
        rule["category"] == "卫生间"
        and any(k in detect_fixtures(r) for k in ("便器", "洗浴器", "洗面器"))
    ):
        return "not_applied", "有外窗，不符合口径条件，仍为需核对"
    area = float(r.get("area_m2") or 0.0)
    max_area = float(cond.get("max_area_m2") or 0.0)
    if area > max_area + 1e-6:
        return "not_applied", f"面积 {area:.2f} m² 超出上限 {max_area:.1f} m²，不符合口径条件"
    return "matched", None


def door_condition_texts(cond, target=""):
    out = []
    det_cat = cond.get("determined_category") or ""
    det_disp = "起居室" if det_cat == "起居室/客厅" else det_cat
    out.append(f"一侧为可信度高的「{det_disp}」")
    um = cond.get("uncertain_mode") or "no_room"
    out.append(_DOOR_UNCERTAIN_TEXT.get(um, "另一侧不确定"))
    if cond.get("in_unit"):
        comp = cond.get("unit_composition") or {}
        if comp:
            comp_txt = "、".join(f"{('起居室' if k == '起居室/客厅' else k)}×{v}" for k, v in sorted(comp.items()))
            out.append(f"同户型（{comp_txt}）")
        else:
            out.append("同一户型")
    else:
        out.append("不在户里（公共区域）")
    if target == "柜体" and cond.get("max_width_mm") is not None:
        out.append(f"门宽 ≤ {int(round(cond['max_width_mm']))} mm")
    return out


def default_door_rule_text(cond, target):
    det_cat = cond.get("determined_category") or ""
    det_disp = "起居室" if det_cat == "起居室/客厅" else det_cat
    tgt_disp = _DOOR_TARGET_TEXT.get(target, target)
    return f"门：一侧是{det_disp}、另一侧是{tgt_disp}"[:TEXT_MAX_LEN]


def door_location_text(v, d, by_rid=None, eff_rooms=None):
    vtitle = v.get("title") or "平面"
    by_rid = by_rid or {r["id"]: r for r in (v.get("rooms") or []) if r.get("id")}
    parts = []
    for sd in d.get("sides") or []:
        rid = sd.get("room")
        if rid in SPECIAL_DOOR_SIDES:
            parts.append(rid)
        elif rid and eff_rooms and rid in eff_rooms:
            er = eff_rooms[rid]
            rm = er.get("room") or by_rid.get(rid) or {}
            parts.append((rm.get("name") or "").strip() or (er.get("cat") or "").strip() or (rm.get("category") or "").strip() or "未识别")
        elif rid and rid in by_rid:
            rm = by_rid[rid]
            parts.append((rm.get("name") or "").strip() or (rm.get("category") or "").strip() or "未识别")
        else:
            parts.append("未识别")
    sides_txt = " ↔ ".join(parts) if parts else "门"
    return f"{vtitle} · {sides_txt}（{d['id']}）"


def _view_eff_rooms(pv, uc_rooms=None, uobj=None, car_rooms=None, room_applied_map=None):
    """汇总平面内各房间在当前确认 / 房间口径后的有效类别、可信度、所在户与边界修改标记。"""
    out = {}
    for r in pv.get("rooms") or []:
        rid = r.get("id")
        if not rid:
            continue
        oid = r.get("object_id")
        cr = (uc_rooms or {}).get(oid) if oid else None
        uo = (uobj or {}).get(oid) if oid else None
        car = (car_rooms or {}).get(oid) if oid else None
        rr = (room_applied_map or {}).get(oid) if oid else None
        if cr:
            cat = _norm_cat(cr.get("category") or r.get("category") or "")
            conf, ns = "高", "你已确认"
        elif uo and uo.get("category"):
            cat = _norm_cat(uo["category"])
            conf, ns = "高", "你已确认"
        elif car:
            cat = _norm_cat(car.get("category") or r.get("category") or "")
            conf, ns = "高", "你已确认"
        elif rr:
            cat = _norm_cat(rr.get("category") or r.get("category") or "")
            conf, ns = "高", "你已确认"
        else:
            cat = _norm_cat(r.get("category") or "")
            conf = r.get("confidence") or "低"
            ns = r.get("name_status") or ""
        unit = (uo.get("unit") if (uo and uo.get("unit")) else None) or r.get("unit")
        out[rid] = {
            "room": r,
            "id": rid,
            "object_id": oid,
            "cat": cat,
            "conf": conf,
            "name_status": ns,
            "unit": unit,
            "edited": bool(r.get("boundary_edit")),
        }
    return out


def _view_unit_compositions(pv, eff_rooms):
    """按户归组统计每户的房间类别组成 {unit_id: {规范类别: 数量}}；取不到户的门按不在户里处理。"""
    comps = defaultdict(Counter)
    for r in pv.get("rooms") or []:
        info = eff_rooms.get(r.get("id"))
        if not info:
            continue
        uid = info.get("unit")
        if not uid:
            continue
        cat_lbl = info["cat"] or "未识别"
        comps[uid][cat_lbl] += 1
    return {uid: dict(sorted(c.items())) for uid, c in comps.items()}


def _analyze_door(pv, d, eff_rooms, edited_oids=None):
    """分析一樘门两侧的有效状态、是否邻接改边界房间、确定一侧、不确定一侧及所属户。"""
    sides = d.get("sides") or []
    edited_oids = edited_oids or set()
    slots = []
    adj_edited = False
    for i, sd in enumerate(sides):
        rid = sd.get("room")
        if rid in SPECIAL_DOOR_SIDES:
            slots.append({"kind": "special", "ref": rid, "conf": sd.get("confidence") or "中", "unit": None, "slot": i})
        elif rid and rid in eff_rooms:
            info = eff_rooms[rid]
            oid = info.get("object_id")
            if info["edited"] or (oid and (oid in edited_oids or re.search(r"-s\d+$", oid))):
                adj_edited = True
            if info["conf"] == "高" and info["cat"]:
                slots.append({"kind": "det_room", "cat": info["cat"], "oid": oid, "rid": rid, "unit": info["unit"], "slot": i})
            elif info["conf"] == "低" or sd.get("confidence") == "低":
                um = "unrecognized_room" if (not info["cat"] or info["name_status"] == "未识别") else "low_confidence"
                slots.append({"kind": "uncertain", "mode": um, "oid": oid, "rid": rid, "unit": info["unit"], "slot": i})
            else:
                slots.append({"kind": "mid_room", "cat": info["cat"], "oid": oid, "rid": rid, "unit": info["unit"], "slot": i})
        else:
            slots.append({"kind": "uncertain", "mode": "no_room", "oid": None, "rid": None, "unit": None, "slot": i})

    det_slots = [s for s in slots if s["kind"] == "det_room"]
    unc_slots = [s for s in slots if s["kind"] == "uncertain"]
    eligible_shape = len(slots) == 2 and len(det_slots) == 1 and len(unc_slots) == 1
    unit_id = None
    if eligible_shape:
        unit_id = det_slots[0].get("unit") or unc_slots[0].get("unit")
    return {
        "slots": slots,
        "adj_edited": adj_edited,
        "has_uncertain": len(slots) < 2 or bool(unc_slots),
        "eligible_shape": eligible_shape,
        "det": det_slots[0] if eligible_shape else None,
        "unc": unc_slots[0] if eligible_shape else None,
        "unit_id": unit_id,
    }


def door_rule_source_error(info):
    """门口径源资格的唯一校验：确认提交与 /layout 共用。"""
    if info["adj_edited"]:
        return "相邻房间改过边界的门不能记为核对口径"
    if not info["has_uncertain"]:
        return "两侧都已确定的门不能记为核对口径"
    if not info["eligible_shape"]:
        return "门的两侧须一侧为可信度高的已识别房间、另一侧不确定，才能记为核对口径"
    return None


def generate_door_conditions(pv, d, target, eff_rooms, unit_comps, info=None):
    """按 V0.9 第三节生成门口径同类条件。"""
    info = info or _analyze_door(pv, d, eff_rooms)
    det = info["det"]
    unc = info["unc"]
    uid = info.get("unit_id")
    comp = unit_comps.get(uid) if uid else None
    in_unit = bool(uid and comp is not None)
    max_w = None
    if target == "柜体" and d.get("width_mm") is not None:
        max_w = int(round(float(d["width_mm"])))
    return {
        "determined_category": det["cat"],
        "uncertain_mode": unc["mode"],
        "in_unit": in_unit,
        "unit_composition": dict(comp) if in_unit else {},
        "max_width_mm": max_w,
    }


def _match_door_against_rule(pv, d, orig_d, rule, eff_rooms, unit_comps, uc_doors, car_doors, exc_set, edited_oids):
    """检查单樘门是否满足一条门口径（V0.9 第三节条件与硬排除）。
    返回 ("matched"|"excluded"|"not_applied", reason_or_none, resolved_info_or_none)。
    """
    did = d["id"]
    cond = rule["conditions"]
    target = rule["category"]
    info = _analyze_door(pv, orig_d, eff_rooms, edited_oids=edited_oids)
    # 边界编辑也检查当前视图上的 d（如某侧刚切分/合并）
    if d is not orig_d:
        cur_info = _analyze_door(pv, d, eff_rooms, edited_oids=edited_oids)
        if cur_info["adj_edited"]:
            info["adj_edited"] = True

    if did in exc_set:
        return "excluded", "你排除了这处", None
    if uc_doors and did in uc_doors:
        return "not_applied", "你已逐个确认，优先按你的确认", None
    if car_doors and did in car_doors:
        return "not_applied", "你已逐个确认，优先按你的确认", None
    if info["adj_edited"]:
        return "not_applied", "相邻房间改过边界，不套用核对口径", None
    if not info["has_uncertain"]:
        return "not_applied", "门两侧已确定，不套用核对口径", None
    if not info["eligible_shape"]:
        return "not_applied", "确定一侧房间类别不符或不确定，不符合口径条件", None

    det = info["det"]
    unc = info["unc"]
    if det["cat"] != cond.get("determined_category"):
        return "not_applied", f"确定一侧为「{det['cat']}」，不是「{cond.get('determined_category')}」，不符合口径条件", None
    if unc["mode"] != cond.get("uncertain_mode"):
        return "not_applied", "不确定方式不同，不符合口径条件", None

    uid = info.get("unit_id")
    door_comp = unit_comps.get(uid) if uid else None
    door_in_unit = bool(uid and door_comp is not None)
    want_in_unit = bool(cond.get("in_unit"))
    if door_in_unit != want_in_unit:
        return "not_applied", ("在户内（源门不在户里），不符合口径条件" if door_in_unit else "不在户里（源门在户内），不符合口径条件"), None
    if want_in_unit and door_comp != (cond.get("unit_composition") or {}):
        return "not_applied", "不在同一户型，不符合口径条件", None

    if target == "柜体":
        max_w = cond.get("max_width_mm")
        dw = d.get("width_mm")
        if max_w is None or dw is None:
            return "not_applied", "门宽读不出，不能按「柜体」口径套用", None
        if int(round(float(dw))) > int(round(float(max_w))):
            return "not_applied", f"门宽 {int(round(float(dw)))} mm 超出上限 {int(round(float(max_w)))} mm，不符合口径条件", None

    if target == "识别房间" and not unc.get("oid"):
        return "not_applied", "该侧没有识别出的房间对象，不符合口径条件", None

    resolved_side = unc["oid"] if target == "识别房间" else target
    sides_ordered = [None, None]
    sides_ordered[det["slot"]] = det["oid"]
    sides_ordered[unc["slot"]] = resolved_side
    return "matched", None, {
        "target": target,
        "resolved_side": resolved_side,
        "kept_side": det["oid"],
        "sides": sides_ordered,
    }


def _waive_rule_names():
    from drawing.rules import RULE_INFO
    return {x["id"]: x["name"] for x in RULE_INFO}


_WAIVE_DOOR_RULES = frozenset(("R4", "R11", "R15"))
_WAIVE_ROOM_RULES = frozenset(("R8", "R9", "R14"))
_WAIVE_UNIT_RULES = frozenset(("R10",))


def _norm_r10_unit_cats(cats):
    from drawing.rules.r_batch2 import _norm_r10_unit_cats as _r10_norm
    return _r10_norm(cats)


def format_waive_r10_desc(reason_type, missing, unit_cats):
    from drawing.rules.r_batch2 import format_r10_waive_desc
    return format_r10_waive_desc(reason_type, missing, unit_cats)


def waive_condition_texts(cond):
    rid = (cond or {}).get("rule_id") or ""
    rname = _waive_rule_names().get(rid, "")
    rlabel = f"{rid}（{rname}）" if rname else rid
    if (cond or {}).get("target_type") == "single":
        desc = (cond or {}).get("target_desc") or (cond or {}).get("object_id") or "该检查项"
        return [f"规则：{rlabel}", f"仅此一处：{desc}"]
    if (cond or {}).get("target_type") == "unit":
        rt = (cond or {}).get("reason_type") or ""
        cats = _norm_r10_unit_cats((cond or {}).get("unit_categories") or [])
        cats_txt = "、".join(cats) or "未知"
        if rt == "only_living":
            r_txt = "原因类别：有起居室、没有卧室（套内面积仍按兼起居最小套型限值核对）"
        else:
            miss = [x for x in ("厨房", "卫生间") if x in ((cond or {}).get("missing") or ())]
            r_txt = f"原因类别：套内没有{'、'.join(miss) or '基本功能空间'}（套内面积仍按现有限值核对）"
        return [
            f"规则：{rlabel}",
            r_txt,
            f"户内房间类别集合为「{cats_txt}」（不看房间数量、面积、朝向与楼层，户内房间均须高可信度或已确认）",
        ]
    if (cond or {}).get("target_type") == "door":
        sc = cond.get("side_categories") or ["?", "?"]
        s0 = "起居室" if sc[0] == "起居室/客厅" else sc[0]
        s1 = "起居室" if len(sc) > 1 and sc[1] == "起居室/客厅" else (sc[1] if len(sc) > 1 else "?")
        return [f"规则：{rlabel}", f"门两侧类别为「{s0}」↔「{s1}」（不分先后，两侧高可信度或已确认）"]
    rc = (cond or {}).get("room_category") or ""
    rc_disp = "起居室" if rc == "起居室/客厅" else rc
    return [f"规则：{rlabel}", f"房间类别为「{rc_disp}」（高可信度或已确认）"]


def default_waive_text(cond):
    rid = (cond or {}).get("rule_id") or ""
    if (cond or {}).get("target_type") == "single":
        desc = (cond or {}).get("target_desc") or (cond or {}).get("object_id") or "该处"
        return f"{rid} 对「{desc}」不检查"[:TEXT_MAX_LEN]
    if (cond or {}).get("target_type") == "unit":
        return format_waive_r10_desc(
            (cond or {}).get("reason_type"),
            (cond or {}).get("missing"),
            (cond or {}).get("unit_categories"),
        )[:TEXT_MAX_LEN]
    if (cond or {}).get("target_type") == "door":
        sc = cond.get("side_categories") or []
        if len(sc) == 2:
            s0 = "起居室" if sc[0] == "起居室/客厅" else sc[0]
            s1 = "起居室" if sc[1] == "起居室/客厅" else sc[1]
            desc = f"{s0}↔{s1}的门"
        else:
            desc = "该类门"
    else:
        rc = (cond or {}).get("room_category") or "该类房间"
        desc = "起居室" if rc == "起居室/客厅" else rc
    return f"{rid} 对{desc}不检查"[:TEXT_MAX_LEN]


def _waive_target_desc(cond):
    if (cond or {}).get("target_type") == "single":
        return (cond or {}).get("target_desc") or (cond or {}).get("object_id") or "该处"
    if (cond or {}).get("target_type") == "unit":
        return format_waive_r10_desc(
            (cond or {}).get("reason_type"),
            (cond or {}).get("missing"),
            (cond or {}).get("unit_categories"),
        )
    if (cond or {}).get("target_type") == "door":
        sc = cond.get("side_categories") or []
        if len(sc) == 2:
            s0 = "起居室" if sc[0] == "起居室/客厅" else sc[0]
            s1 = "起居室" if sc[1] == "起居室/客厅" else sc[1]
            return f"{s0}↔{s1}的门"
        return "该类门"
    rc = (cond or {}).get("room_category") or "该类房间"
    return "起居室" if rc == "起居室/客厅" else rc


def format_waive_door_desc(orig_cat_pairs, *, suffix_when_plain=True):
    """生成门对象的中文描述：原名与归类不一致时同时给出原名与归类（如“消防电梯 ↔ 入户门厅（按电梯井 ↔ 公共走道归类）”）。"""
    if len(orig_cat_pairs) != 2:
        return "该类门"
    (o0, c0), (o1, c1) = orig_cat_pairs[0], orig_cat_pairs[1]
    o0s = (o0 or "").strip() or c0
    o1s = (o1 or "").strip() or c1
    if o0s != c0 or o1s != c1:
        return f"{o0s} ↔ {o1s}（按{c0} ↔ {c1}归类）"
    c0_disp = "起居室" if c0 == "起居室/客厅" else c0
    c1_disp = "起居室" if c1 == "起居室/客厅" else c1
    pair = sorted([c0_disp, c1_disp])
    return f"{pair[0]}↔{pair[1]}的门" if suffix_when_plain else f"{pair[0]} ↔ {pair[1]}"


def format_waive_room_desc(orig_name, room_cat):
    """生成房间对象的中文描述：原名与归类不一致时同时给出原名与归类（如“主卧（按卧室归类）”）。"""
    o = (orig_name or "").strip()
    c = _norm_cat(room_cat or "")
    if o and c and o != c:
        return f"{o}（按{c}归类）"
    c_disp = "起居室" if c == "起居室/客厅" else c
    return c_disp or o or "该类房间"


def _resolve_waive_door_sides_info(d, eff_rooms, by_rid=None, uc_doors=None, car_doors=None, door_applied_map=None):
    did = d.get("id")
    uc = (uc_doors or {}).get(did) or (car_doors or {}).get(did)
    drule = None if uc else (door_applied_map or {}).get(did)
    by_oid = {info.get("object_id"): info for info in eff_rooms.values() if info.get("object_id")}
    by_rid = by_rid or {}
    pairs = []
    if uc or drule:
        raw_sides = (uc or drule).get("sides") or []
        if len(raw_sides) != 2:
            return None, None, "门两侧类别不完整，无法提取门两侧特征"
        for s in raw_sides:
            if s in SPECIAL_DOOR_SIDES:
                pairs.append((s, s))
            else:
                info = by_oid.get(s) or eff_rooms.get(s)
                if not info or info["conf"] != "高" or not info["cat"]:
                    return None, None, "该门至少一侧房间类别不确定或可信度不高，无法提取门两侧特征"
                rm = info.get("room") or by_rid.get(s) or {}
                orig = (rm.get("name") or "").strip() or info["cat"]
                pairs.append((orig, _norm_cat(info["cat"])))
    else:
        raw_sides = d.get("sides") or []
        if len(raw_sides) != 2:
            return None, None, "该门至少一侧未识别或不确定，无法提取门两侧特征"
        for sd in raw_sides:
            rid = sd.get("room")
            if rid in SPECIAL_DOOR_SIDES:
                if (sd.get("confidence") or "中") != "高":
                    return None, None, "该门至少一侧可信度不高，无法提取门两侧特征"
                pairs.append((rid, rid))
            elif rid and rid in eff_rooms:
                info = eff_rooms[rid]
                if info["conf"] != "高" or not info["cat"]:
                    return None, None, "该门至少一侧房间类别不确定或可信度不高，无法提取门两侧特征"
                rm = info.get("room") or by_rid.get(rid) or {}
                orig = (rm.get("name") or "").strip() or info["cat"]
                pairs.append((orig, _norm_cat(info["cat"])))
            else:
                return None, None, "该门至少一侧未识别或不确定，无法提取门两侧特征"
    if len(pairs) != 2:
        return None, None, "门两侧类别不完整，无法提取门两侧特征"
    return sorted([_norm_cat(pairs[0][1]), _norm_cat(pairs[1][1])]), pairs, None


def _resolve_waive_door_sides(d, eff_rooms, uc_doors=None, car_doors=None, door_applied_map=None):
    cats, _, err = _resolve_waive_door_sides_info(
        d, eff_rooms, uc_doors=uc_doors, car_doors=car_doors, door_applied_map=door_applied_map,
    )
    return cats, err


def _extract_waive_target_for_item(rule_id, it, views_list, eff_rooms_by_vid, uc_doors=None, car_doors=None, door_applied_map=None, *, for_source=False):
    """从一条规则检查项提取「不适用」口径的对象类型与特征；不可提取返回 (None, 原因)。"""
    rid = (rule_id or "").strip().upper()
    if rid not in _WAIVE_DOOR_RULES and rid not in _WAIVE_ROOM_RULES and rid not in _WAIVE_UNIT_RULES and rid != "R16":
        return None, "该规则不是针对单个门、房间或户的检查，不能记为「此类不检查」口径"
    if it.get("status") in ("未纳入检查", "不检查"):
        return None, "该项未纳入检查，不能记为「此类不检查」口径"
    if it.get("check_rule_kind") == "waive":
        return None, "该项已按不适用口径判定"

    oid = (it.get("object_id") or "").strip()
    if not oid:
        return None, "该检查项没有具体对象编号，无法提取特征"

    loc_view = ((it.get("location") or {}).get("view") or "").strip()
    ordered_views = sorted(
        views_list,
        key=lambda vw: 0 if (loc_view and (vw["title"] == loc_view or (vw.get("plan_view") or {}).get("title") == loc_view)) else 1,
    )

    # R10（套型）：按户提取原因类别（缺项类 / 无卧室类）与户内房间类别集合（V0.10.1 第七节）
    if rid in _WAIVE_UNIT_RULES:
        if oid == "R10-unreliable" or not it.get("unit_id"):
            return None, "户归组不可靠或非按户检查项，不能记为「此类不检查」口径"
        rw = it.get("r10_waive")
        if not isinstance(rw, dict):
            return None, "该户不属于缺项或无卧室原因，不能记为「此类不检查」口径"
        block = rw.get("block_reason") or ""
        reason_type = rw.get("reason_type") or ""
        if block == "line_mismatch":
            return None, "户归组与套型面积线不一致，不能记为「此类不检查」口径"
        if block == "cross_floor":
            return None, "户可能跨层，不能记为「此类不检查」口径"
        if block == "unreliable":
            return None, "户归组不可靠，不能记为「此类不检查」口径"
        if block == "uncertain_room":
            return None, "套内有类别不确定、推测或仅 AI 判断的房间，不能记为「此类不检查」口径"
        if reason_type not in ("missing", "only_living"):
            return None, "该户只因套内面积不足或无需核对，不属于可记不适用口径的情形"
        if for_source and not rw.get("eligible"):
            if block == "already_pass":
                return None, "该户当前结论为未发现问题，无需记为「此类不检查」口径"
            return None, "该户按兼起居最小套型面积仍不足或待核对，不能记为「此类不检查」口径"
        unit_cats = _norm_r10_unit_cats(rw.get("unit_categories") or [])
        if not unit_cats:
            return None, "无法提取户内房间类别集合，不能记为「此类不检查」口径"
        missing = [x for x in ("厨房", "卫生间") if x in (rw.get("missing") or ())]
        if reason_type == "missing" and not missing:
            return None, "缺少的套型功能空间信息不完整，无法提取特征"

        uid = it.get("unit_id")
        target_vw, target_pv, target_u = None, None, None
        for vw in ordered_views:
            pv = vw.get("plan_view") or {}
            u_obj = next(
                (x for x in pv.get("units") or [] if x.get("object_id") == oid or x.get("id") == uid),
                None,
            )
            if u_obj is not None:
                target_vw, target_pv, target_u = vw, pv, u_obj
                break
        if target_vw is None:
            return None, "没有找到对应的户对象，无法提取套型特征"

        eff_rooms = eff_rooms_by_vid.get(target_vw["view_id"]) or {}
        room_ids = list(it.get("rooms") or target_u.get("rooms") or [])
        if not room_ids:
            return None, "该户没有房间信息，无法提取套型特征"
        room_oids = []
        for rm_id in room_ids:
            info_rm = eff_rooms.get(rm_id)
            if not info_rm or info_rm["conf"] != "高" or not info_rm["cat"]:
                return None, "套内有类别不确定、推测或仅 AI 判断的房间，不能记为「此类不检查」口径"
            if info_rm.get("object_id"):
                room_oids.append(info_rm["object_id"])

        vtitle = target_pv.get("title") or target_vw.get("title") or "平面"
        obj_desc = format_waive_r10_desc(reason_type, missing, unit_cats)
        loc_txt = f"{vtitle} · {uid}"
        cond = {
            "rule_id": rid,
            "target_type": "unit",
            "reason_type": reason_type,
            **({"missing": missing} if reason_type == "missing" else {}),
            "unit_categories": unit_cats,
        }
        return {
            "target_type": "unit",
            "rule_id": rid,
            "reason_type": reason_type,
            "missing": missing,
            "unit_categories": unit_cats,
            "unit_id": uid,
            "room_object_ids": room_oids,
            "item_object_id": oid,
            "view_id": target_vw["view_id"],
            "view_title": target_vw["title"],
            "location_text": loc_txt,
            "target_desc": obj_desc,
            "conditions": cond,
        }, None

    # 先判断是否为门对象（R4 / R11 / R15，以及 R16 的首层疏散外门）
    did_cand = it.get("door_id") or (oid if rid == "R4" else (oid[4:] if oid.startswith(("r11-", "r15-", "r16-")) else None))
    if rid in _WAIVE_DOOR_RULES or (rid == "R16" and did_cand):
        for vw in ordered_views:
            pv = vw.get("plan_view") or {}
            d = next((x for x in pv.get("doors") or [] if x.get("id") == did_cand), None)
            if d is None:
                continue
            eff_rooms = eff_rooms_by_vid.get(vw["view_id"]) or {}
            by_rid = {r.get("id"): r for r in pv.get("rooms") or [] if r.get("id")}
            side_cats, orig_cat_pairs, why = _resolve_waive_door_sides_info(
                d, eff_rooms, by_rid=by_rid, uc_doors=uc_doors, car_doors=car_doors, door_applied_map=door_applied_map,
            )
            if side_cats is None:
                return None, why
            vtitle = pv.get("title") or vw.get("title") or "平面"
            obj_desc = format_waive_door_desc(orig_cat_pairs, suffix_when_plain=True)
            loc_body = format_waive_door_desc(orig_cat_pairs, suffix_when_plain=False)
            loc_txt = f"{vtitle} · {loc_body}（{d['id']}）"
            cond = {"rule_id": rid, "target_type": "door", "side_categories": side_cats}
            return {
                "target_type": "door",
                "rule_id": rid,
                "side_categories": side_cats,
                "orig_cat_pairs": orig_cat_pairs,
                "door_object_id": d["id"],
                "item_object_id": oid,
                "view_id": vw["view_id"],
                "view_title": vw["title"],
                "location_text": loc_txt,
                "target_desc": obj_desc,
                "conditions": cond,
            }, None
        if rid in _WAIVE_DOOR_RULES:
            return None, "没有找到对应的门对象，无法提取门两侧特征"

    # 再判断是否为房间对象（R8 / R9 / R14，以及 R16 的疏散走道）
    if rid in _WAIVE_ROOM_RULES or (rid == "R16" and oid.startswith("r16-")):
        room_id_cand = it.get("room_id") or (oid[4:] if rid == "R16" and oid.startswith("r16-") else None)
        room_oid_cand = oid[4:] if (rid == "R14" and oid.startswith("r14-")) else oid
        for vw in ordered_views:
            pv = vw.get("plan_view") or {}
            r = next(
                (
                    x for x in pv.get("rooms") or []
                    if (room_id_cand and x.get("id") == room_id_cand) or (room_oid_cand and x.get("object_id") == room_oid_cand)
                ),
                None,
            )
            if r is None:
                continue
            eff_rooms = eff_rooms_by_vid.get(vw["view_id"]) or {}
            info = eff_rooms.get(r.get("id"))
            if not info or info["conf"] != "高" or not info["cat"]:
                return None, "该房间类别未确定或可信度不高，无法提取房间特征"
            cond = {"rule_id": rid, "target_type": "room", "room_category": info["cat"]}
            vtitle = pv.get("title") or vw.get("title") or "平面"
            room_desc = format_waive_room_desc(r.get("name"), info["cat"])
            unit = (r.get("unit") or "").strip()
            head = f"{unit} {room_desc}".strip() if unit else room_desc
            loc_txt = f"{vtitle} · {head}（{r['id']}）"
            return {
                "target_type": "room",
                "rule_id": rid,
                "room_category": info["cat"],
                "room_object_id": r.get("object_id") or oid,
                "room_id": r.get("id"),
                "item_object_id": oid,
                "view_id": vw["view_id"],
                "view_title": vw["title"],
                "location_text": loc_txt,
                "target_desc": room_desc,
                "conditions": cond,
            }, None
        return None, "该检查项没有对应的单个房间，不能记为「此类不检查」口径"

    return None, "该检查项不能记为「此类不检查」口径"


def _waive_user_override_reason(rule_id, target_info, uobj):
    if not uobj:
        return None
    if target_info["target_type"] == "door":
        did = target_info.get("door_object_id")
        if rule_id == "R4" and did and (uobj.get(did) or {}).get("category"):
            return "你已逐个确认，优先按你的确认"
    elif target_info["target_type"] == "unit":
        if rule_id == "R10":
            for roid in target_info.get("room_object_ids") or []:
                if "unit" in (uobj.get(roid) or {}):
                    return "你已逐个确认，优先按你的确认"
    else:
        roid = target_info.get("room_object_id")
        uo = uobj.get(roid) or {}
        if rule_id == "R9" and "living_bedroom" in uo:
            return "你已逐个确认，优先按你的确认"
        if rule_id == "R14" and "fire_elevator" in uo:
            return "你已逐个确认，优先按你的确认"
        if rule_id == "R11" and "fixtures" in uo:
            return "你已逐个确认，优先按你的确认"
    return None


def _row_to_rule(row):
    cond = json.loads(row["conditions_json"] or "{}")
    src = json.loads(row["source_json"] or "{}")
    kind = (row["kind"] if "kind" in row.keys() else None) or "room"
    if kind == "waive":
        return {
            "rule_id": row["rule_id"],
            "project_id": row["project_id"],
            "source_series_id": row["source_series_id"],
            "kind": "waive",
            "category": row["category"],
            "text": row["text"],
            "conditions": cond,
            "condition_texts": waive_condition_texts(cond),
            "scope": row["scope"],
            "scope_label": SCOPE_LABELS.get(row["scope"], row["scope"]),
            "source": src,
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    if kind == "door":
        return {
            "rule_id": row["rule_id"],
            "project_id": row["project_id"],
            "source_series_id": row["source_series_id"],
            "kind": "door",
            "category": row["category"],
            "text": row["text"],
            "conditions": cond,
            "condition_texts": door_condition_texts(cond, row["category"]),
            "scope": row["scope"],
            "scope_label": SCOPE_LABELS.get(row["scope"], row["scope"]),
            "source": src,
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    return {
        "rule_id": row["rule_id"],
        **({"name": src["name"]} if src.get("name") else {}),
        "project_id": row["project_id"],
        "source_series_id": row["source_series_id"],
        "category": row["category"],
        "text": row["text"],
        "conditions": cond,
        "condition_texts": condition_texts(cond),
        "scope": row["scope"],
        "scope_label": SCOPE_LABELS.get(row["scope"], row["scope"]),
        "source": src,
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _load_rules_for_task_in_conn(c, code, project_id, series_id):
    if project_id:      # 共享项目：项目里全体成员给出的口径都生效（单成员项目里口径都是所有者给出的，结果不变）
        rows = c.execute(
            "SELECT * FROM check_rules WHERE (project_id=? OR (COALESCE(project_id, '')='' AND source_series_id=?)) "
            "ORDER BY created_at ASC, rule_id ASC",
            (project_id, series_id),
        ).fetchall()
    else:
        rows = c.execute(
            "SELECT * FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=? "
            "ORDER BY created_at ASC, rule_id ASC",
            (code, series_id),
        ).fetchall()
    return [_row_to_rule(r) for r in rows]


def _load_exclusions_in_conn(c, code, rule_ids, series_id=None):
    if not rule_ids:
        return defaultdict(set)
    ph = ",".join("?" for _ in rule_ids)
    sql = f"SELECT rule_id, series_id, room_object_id FROM check_rule_exclusions WHERE rule_id IN ({ph})"     # 排除跟着口径走，任何成员排除的都生效
    args = [*rule_ids]
    if series_id is not None:
        sql += " AND series_id=?"
        args.append(series_id)
    out = defaultdict(set)
    for r in c.execute(sql, tuple(args)).fetchall():
        if series_id is not None:
            out[r["rule_id"]].add(r["room_object_id"])
        else:
            out[r["rule_id"]].add((r["series_id"], r["room_object_id"]))
    return out


def _rule_in_scope(rule, series_id, view_title=None):
    sc = rule["scope"]
    if sc == "project":
        return True
    if rule["source_series_id"] != series_id:
        return False
    if sc == "series":
        return True
    if view_title is None:
        return True
    return view_title == (rule["source"] or {}).get("view_title")


def _orig_room_map(orig_analysis):
    out = {}
    for v in (orig_analysis.get("plan") or {}).get("views", []):
        if v.get("status") != "可处理":
            continue
        for r in v.get("rooms", []):
            if r.get("object_id"):
                out[r["object_id"]] = r
    return out


def _orig_door_map(orig_analysis):
    out = {}
    for v in (orig_analysis.get("plan") or {}).get("views", []):
        if v.get("status") != "可处理":
            continue
        for d in v.get("doors", []):
            if d.get("id"):
                out[d["id"]] = d
    return out


def _unique_plan_views(analysis):
    """按底层 plan_view 去重视图列表（已统一采用按图名与楼层对应的视图映射）。"""
    from .drawing_api import _collect_views
    picked = {}
    order = []
    for vw in _collect_views(analysis):
        pv = vw.get("plan_view")
        if pv is None:
            continue
        k = id(pv)
        if k not in picked:
            picked[k] = vw
            order.append(k)
        elif vw.get("title") == pv.get("title") and picked[k].get("title") != pv.get("title"):
            picked[k] = vw
    return [picked[k] for k in order]


def evaluate_rules_for_analysis(
    rules,
    exclusions_by_rule,
    analysis,
    orig_analysis,
    series_id,
    file_name="",
    revision=1,
    task_id="",
    uc_rooms=None,
    uobj=None,
    car_rooms=None,
    uc_doors=None,
    car_doors=None,
    edited_oids=None,
    premise_dict=None,
    building_dict=None,
    base_result=None,
):
    """对单份图纸的读图明细评估全部有效口径：
    返回 {"applied_map": {room_oid: ...}, "applied_items": [...], "not_applied_items": [...],
          "excluded_items": [...], "conflicts": [...], "by_rule": {rule_id: {...}}}（有门口径或请求参数含门口径时另带 door_applied_map；有不适用口径时另带 waive_applied_map）。
    """
    active = [ru for ru in rules if ru["status"] == "active" and _rule_in_scope(ru, series_id)]
    if not active:
        return {
            "applied_map": {}, "applied_items": [], "not_applied_items": [],
            "excluded_items": [], "conflicts": [], "by_rule": {},
        }
    room_rules_active = [ru for ru in active if (ru.get("kind") or "room") == "room"]
    door_rules_active = [ru for ru in active if ru.get("kind") == "door"]
    waive_rules_active = [ru for ru in active if ru.get("kind") == "waive"]

    orig_rooms = _orig_room_map(orig_analysis or analysis)
    orig_doors = _orig_door_map(orig_analysis or analysis) if door_rules_active else {}
    by_rule = {
        ru["rule_id"]: {"applied": [], "not_applied": [], "excluded": []}
        for ru in active
    }
    applied_map = {}
    door_applied_map = {}
    applied_items = []
    not_applied_items = []
    excluded_items = []
    conflicts = []

    views_list = _unique_plan_views(analysis)
    if room_rules_active:
        for vw in views_list:
            pv = vw.get("plan_view")
            v_rules = [ru for ru in room_rules_active if _rule_in_scope(ru, series_id, vw["title"])]
            if not v_rules:
                continue
            nb_map = _view_neighbors(pv, uc_rooms=uc_rooms, uobj=uobj, car_rooms=car_rooms)
            for r in pv.get("rooms") or []:
                oid = r.get("object_id")
                if not oid:
                    continue
                orig_r = orig_rooms.get(oid, r)
                matched = []
                for ru in v_rules:
                    exc_set = exclusions_by_rule.get(ru["rule_id"], set())
                    st, why = _match_room_against_rule(pv, r, orig_r, ru, nb_map, uc_rooms, uobj, car_rooms, exc_set)
                    if st == "matched":
                        matched.append(ru)
                    elif st == "excluded":
                        item_ex = {
                            "rule_id": ru["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "room_object_id": oid,
                            "room_id": r["id"],
                            "area_m2": r.get("area_m2"),
                            "place": room_location_text(pv, r),
                            "reason": why,
                        }
                        excluded_items.append(item_ex)
                        by_rule[ru["rule_id"]]["excluded"].append(item_ex)
                    elif st == "not_applied":
                        src = ru.get("source") or {}
                        is_own_src = (src.get("series_id") == series_id and src.get("room_object_id") == oid)
                        uc_cat = _norm_cat(((uc_rooms or {}).get(oid) or {}).get("category") or "")
                        if is_own_src and why == "你已逐个确认，优先按你的确认" and uc_cat == ru["category"]:
                            continue
                        item_na = {
                            "rule_id": ru["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "room_object_id": oid,
                            "room_id": r["id"],
                            "area_m2": r.get("area_m2"),
                            "place": room_location_text(pv, r),
                            "reason": why,
                        }
                        not_applied_items.append(item_na)
                        by_rule[ru["rule_id"]]["not_applied"].append(item_na)
                if not matched:
                    continue
                cats = {m["category"] for m in matched}
                if len(cats) > 1:
                    c_rec = {
                        "task_id": task_id,
                        "series_id": series_id,
                        "file_name": file_name,
                        "revision": revision,
                        "view_id": vw["view_id"],
                        "view_title": vw["title"],
                        "room_object_id": oid,
                        "room_id": r["id"],
                        "place": room_location_text(pv, r),
                        "rules": [{"rule_id": m["rule_id"], "category": m["category"], "text": m["text"]} for m in matched],
                        "reason": "命中多条类别不同的口径（" + "、".join(sorted(cats)) + "），暂不套用",
                    }
                    conflicts.append(c_rec)
                    for m in matched:
                        item_cf = {
                            "rule_id": m["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "room_object_id": oid,
                            "room_id": r["id"],
                            "area_m2": r.get("area_m2"),
                            "place": room_location_text(pv, r),
                            "reason": c_rec["reason"],
                        }
                        not_applied_items.append(item_cf)
                        by_rule[m["rule_id"]]["not_applied"].append(item_cf)
                    continue
                winner = min(matched, key=lambda m: (m.get("created_at") or 0, m["rule_id"]))
                src = winner.get("source") or {}
                src_loc = src.get("location_text") or ""
                is_src = (src.get("series_id") == series_id and src.get("room_object_id") == oid)
                applied_map[oid] = {
                    **({"name": winner["name"]} if winner.get("name") else {}),
                    "category": winner["category"],
                    "rule_id": winner["rule_id"],
                    "source_loc": src_loc,
                    "text": winner["text"],
                    "source_file": src.get("file_name") or "",
                    "source_revision": src.get("revision") or 1,
                    "source_date": src.get("created_date") or "",
                }
                app_item = {
                    "rule_id": winner["rule_id"],
                    "rule_text": winner["text"],
                    "category": winner["category"],
                    "source_loc": src_loc,
                    "source_file": src.get("file_name") or "",
                    "source_revision": src.get("revision") or 1,
                    "source_date": src.get("created_date") or "",
                    "is_source": is_src,
                    "task_id": task_id,
                    "series_id": series_id,
                    "file_name": file_name,
                    "revision": revision,
                    "view_id": vw["view_id"],
                    "view_title": vw["title"],
                    "room_object_id": oid,
                    "room_id": r["id"],
                    "area_m2": r.get("area_m2"),
                    "place": room_location_text(pv, r),
                    "note": (
                        f"你在这里给出的口径 · 按你在「{src_loc}」的核对口径"
                        if is_src else f"按你在「{src_loc}」的核对口径"
                    ),
                }
                applied_items.append(app_item)
                by_rule[winner["rule_id"]]["applied"].append(app_item)

    if door_rules_active:
        for vw in views_list:
            pv = vw.get("plan_view")
            d_rules = [ru for ru in door_rules_active if _rule_in_scope(ru, series_id, vw["title"])]
            if not d_rules:
                continue
            eff_rooms = _view_eff_rooms(pv, uc_rooms=uc_rooms, uobj=uobj, car_rooms=car_rooms, room_applied_map=applied_map)
            unit_comps = _view_unit_compositions(pv, eff_rooms)
            edited_view = any(r.get("boundary_edit") for r in pv.get("rooms") or [])
            by_rid = {r.get("id"): r for r in (pv.get("rooms") or []) if r.get("id")}
            for d in pv.get("doors") or []:
                did = d.get("id")
                if not did:
                    continue
                orig_d = d if edited_view else orig_doors.get(did, d)
                place = door_location_text(pv, orig_d, by_rid)
                matched = []
                for ru in d_rules:
                    exc_set = exclusions_by_rule.get(ru["rule_id"], set())
                    st, why, info = _match_door_against_rule(
                        pv, d, orig_d, ru, eff_rooms, unit_comps,
                        uc_doors, car_doors, exc_set, edited_oids,
                    )
                    if st == "matched":
                        matched.append((ru, info))
                    elif st == "excluded":
                        item_ex = {
                            "kind": "door",
                            "rule_id": ru["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "object_id": did,
                            "door_object_id": did,
                            "room_object_id": did,
                            "place": place,
                            "reason": why,
                        }
                        excluded_items.append(item_ex)
                        by_rule[ru["rule_id"]]["excluded"].append(item_ex)
                    elif st == "not_applied":
                        src = ru.get("source") or {}
                        src_did = src.get("door_object_id") or src.get("room_object_id")
                        is_own_src = (src.get("series_id") == series_id and src_did == did)
                        uc_sides = set(((uc_doors or {}).get(did) or {}).get("sides") or [])
                        want_side = src.get("uncertain_room_oid") if ru["category"] == "识别房间" else ru["category"]
                        if is_own_src and why == "你已逐个确认，优先按你的确认" and want_side and want_side in uc_sides:
                            continue
                        item_na = {
                            "kind": "door",
                            "rule_id": ru["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "object_id": did,
                            "door_object_id": did,
                            "room_object_id": did,
                            "place": place,
                            "reason": why,
                        }
                        not_applied_items.append(item_na)
                        by_rule[ru["rule_id"]]["not_applied"].append(item_na)
                if not matched:
                    continue
                cats = {m["category"] for m, _ in matched}
                if len(cats) > 1:
                    c_rec = {
                        "kind": "door",
                        "task_id": task_id,
                        "series_id": series_id,
                        "file_name": file_name,
                        "revision": revision,
                        "view_id": vw["view_id"],
                        "view_title": vw["title"],
                        "object_id": did,
                        "door_object_id": did,
                        "room_object_id": did,
                        "place": place,
                        "rules": [{"rule_id": m["rule_id"], "category": m["category"], "text": m["text"]} for m, _ in matched],
                        "reason": "命中多条结论不同的门口径（" + "、".join(_DOOR_TARGET_TEXT.get(c, c) for c in sorted(cats)) + "），暂不套用",
                    }
                    conflicts.append(c_rec)
                    for m, _ in matched:
                        item_cf = {
                            "kind": "door",
                            "rule_id": m["rule_id"],
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": vw["view_id"],
                            "view_title": vw["title"],
                            "object_id": did,
                            "door_object_id": did,
                            "room_object_id": did,
                            "place": place,
                            "reason": c_rec["reason"],
                        }
                        not_applied_items.append(item_cf)
                        by_rule[m["rule_id"]]["not_applied"].append(item_cf)
                    continue
                winner, w_info = min(matched, key=lambda x: (x[0].get("created_at") or 0, x[0]["rule_id"]))
                src = winner.get("source") or {}
                src_loc = src.get("location_text") or ""
                src_did = src.get("door_object_id") or src.get("room_object_id")
                is_src = (src.get("series_id") == series_id and src_did == did)
                door_applied_map[did] = {
                    "kind": "door",
                    "target": w_info["target"],
                    "category": winner["category"],
                    "resolved_side": w_info["resolved_side"],
                    "kept_side": w_info["kept_side"],
                    "sides": w_info["sides"],
                    "rule_id": winner["rule_id"],
                    "source_loc": src_loc,
                    "text": winner["text"],
                    "source_file": src.get("file_name") or "",
                    "source_revision": src.get("revision") or 1,
                    "source_date": src.get("created_date") or "",
                }
                app_item = {
                    "kind": "door",
                    "rule_id": winner["rule_id"],
                    "rule_text": winner["text"],
                    "category": winner["category"],
                    "source_loc": src_loc,
                    "source_file": src.get("file_name") or "",
                    "source_revision": src.get("revision") or 1,
                    "source_date": src.get("created_date") or "",
                    "is_source": is_src,
                    "task_id": task_id,
                    "series_id": series_id,
                    "file_name": file_name,
                    "revision": revision,
                    "view_id": vw["view_id"],
                    "view_title": vw["title"],
                    "object_id": did,
                    "door_object_id": did,
                    "room_object_id": did,
                    "place": place,
                    "note": (
                        f"你在这里给出的口径 · 门两侧按你在「{src_loc}」的核对口径"
                        if is_src else f"门两侧按你在「{src_loc}」的核对口径"
                    ),
                }
                applied_items.append(app_item)
                by_rule[winner["rule_id"]]["applied"].append(app_item)

    waive_applied_map = {}
    if waive_rules_active:
        if base_result is None:
            from drawing.rules import attach_clauses
            from drawing.worker import judge as worker_judge
            base_merged = {}
            if premise_dict:
                base_merged["premise"] = dict(premise_dict)
            if building_dict:
                base_merged["building"] = dict(building_dict)
            if uobj:
                base_merged["objects"] = dict(uobj)
            eff_uc_r = {**(car_rooms or {}), **(uc_rooms or {})}
            eff_uc_d = {**(car_doors or {}), **(uc_doors or {})}
            if eff_uc_r or eff_uc_d:
                base_merged["confirm"] = {
                    **({"rooms": eff_uc_r} if eff_uc_r else {}),
                    **({"doors": eff_uc_d} if eff_uc_d else {}),
                }
            if applied_map:
                base_merged["check_rules"] = applied_map
            if door_applied_map:
                base_merged["door_check_rules"] = door_applied_map
            a_text = json.dumps(analysis, ensure_ascii=False, default=str)
            base_result = attach_clauses(worker_judge(a_text, premise_dict or {}, base_merged or None)[0])

        eff_rooms_by_vid = {
            vw["view_id"]: _view_eff_rooms(
                vw["plan_view"], uc_rooms=uc_rooms, uobj=uobj, car_rooms=car_rooms, room_applied_map=applied_map,
            )
            for vw in views_list
            if vw.get("plan_view") is not None
        }
        want_rule_ids = {(ru.get("conditions") or {}).get("rule_id") for ru in waive_rules_active}
        for r_res in (base_result or {}).get("rules") or []:
            rid = r_res.get("id")
            if rid not in want_rule_ids:
                continue
            r_rules_all = [ru for ru in waive_rules_active if (ru.get("conditions") or {}).get("rule_id") == rid]
            for it in r_res.get("items") or []:
                item_oid = (it.get("object_id") or "").strip()
                if not item_oid or it.get("status") in ("未纳入检查", "不检查"):
                    continue
                vw_title_fb = (it.get("location") or {}).get("view")
                single_rules = [
                    ru for ru in r_rules_all
                    if (ru.get("conditions") or {}).get("target_type") == "single"
                    and (ru.get("conditions") or {}).get("object_id") == item_oid
                    and _rule_in_scope(ru, series_id, vw_title_fb)
                ]
                single_active = []
                for ru in single_rules:
                    exc_set = exclusions_by_rule.get(ru["rule_id"], set())
                    if item_oid in exc_set:
                        place_fb = (it.get("location") or {}).get("text") or it.get("item") or item_oid
                        item_ex = {
                            "kind": "waive",
                            "rule_id": ru["rule_id"],
                            "target_rule_id": rid,
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": (ru.get("source") or {}).get("view_id") or "",
                            "view_title": vw_title_fb or "",
                            "object_id": item_oid,
                            "room_object_id": item_oid,
                            "place": place_fb,
                            "reason": "你排除了这处",
                        }
                        excluded_items.append(item_ex)
                        by_rule[ru["rule_id"]]["excluded"].append(item_ex)
                    else:
                        single_active.append(ru)
                if single_active:
                    winner = min(single_active, key=lambda m: (m.get("created_at") or 0, m["rule_id"]))
                    src = winner.get("source") or {}
                    src_loc = src.get("location_text") or (it.get("location") or {}).get("text") or it.get("item") or item_oid
                    is_src = (
                        src.get("series_id") == series_id
                        and (src.get("item_object_id") or src.get("room_object_id") or item_oid) == item_oid
                        and (src.get("rule_id") or winner["category"]) == rid
                    )
                    waive_applied_map[f"{rid}|{item_oid}"] = {
                        "rule_id": winner["rule_id"],
                        "source_loc": src_loc,
                        "text": winner["text"],
                        "target_desc": (winner.get("conditions") or {}).get("target_desc") or it.get("item") or item_oid,
                        "before_status": it.get("status") or "",
                    }
                    app_item = {
                        "kind": "waive",
                        "rule_id": winner["rule_id"],
                        "target_rule_id": rid,
                        "rule_text": winner["text"],
                        "category": winner["category"],
                        "source_loc": src_loc,
                        "source_file": src.get("file_name") or "",
                        "source_revision": src.get("revision") or 1,
                        "source_date": src.get("created_date") or "",
                        "is_source": is_src,
                        "task_id": task_id,
                        "series_id": series_id,
                        "file_name": file_name,
                        "revision": revision,
                        "view_id": src.get("view_id") or "",
                        "view_title": vw_title_fb or src.get("view_title") or "",
                        "object_id": item_oid,
                        "room_object_id": item_oid,
                        "place": (it.get("location") or {}).get("text") or src_loc,
                        "before_status": it.get("status") or "",
                        "before_summary": f"原：{it.get('status') or ''}（{rid} {r_res.get('name') or ''}）",
                        "after_status": "未发现问题",
                        "note": (
                            f"你在这里给出的口径 · 按你在「{src_loc}」的核对口径"
                            if is_src else f"按你在「{src_loc}」的核对口径"
                        ),
                    }
                    applied_items.append(app_item)
                    by_rule[winner["rule_id"]]["applied"].append(app_item)
                    continue
                class_rules = [ru for ru in r_rules_all if (ru.get("conditions") or {}).get("target_type") != "single"]
                if not class_rules:
                    continue
                target_info, unextract_why = _extract_waive_target_for_item(
                    rid, it, views_list, eff_rooms_by_vid,
                    uc_doors=uc_doors, car_doors=car_doors, door_applied_map=door_applied_map,
                )
                vw_title = (target_info or {}).get("view_title") or (it.get("location") or {}).get("view")
                w_rules = [ru for ru in class_rules if _rule_in_scope(ru, series_id, vw_title)]
                if not w_rules:
                    continue
                if target_info is None:
                    # 对象属于本规则但特征提取不出（如门一侧不确定、房间低可信度），记录到对应同类型规则的未套用原因
                    if rid in _WAIVE_UNIT_RULES:
                        # R10 普通未发现问题户与只因面积不足的户本来就不属两类可记原因，不写入未套用噪声列表
                        rw_blk = (it.get("r10_waive") or {}).get("block_reason") or ""
                        if item_oid != "R10-unreliable" and rw_blk not in ("line_mismatch", "cross_floor", "unreliable", "uncertain_room"):
                            continue
                        cand_rules = [ru for ru in w_rules if (ru.get("conditions") or {}).get("target_type") == "unit"]
                    elif rid in _WAIVE_DOOR_RULES or (rid == "R16" and (it.get("door_id") or "")):
                        cand_rules = [ru for ru in w_rules if (ru.get("conditions") or {}).get("target_type") == "door"]
                    else:
                        cand_rules = [ru for ru in w_rules if (ru.get("conditions") or {}).get("target_type") == "room"]
                    place_fb = (it.get("location") or {}).get("text") or it.get("item") or item_oid
                    for ru in cand_rules:
                        exc_set = exclusions_by_rule.get(ru["rule_id"], set())
                        if item_oid in exc_set:
                            item_ex = {
                                "kind": "waive",
                                "rule_id": ru["rule_id"],
                                "target_rule_id": rid,
                                "task_id": task_id,
                                "series_id": series_id,
                                "file_name": file_name,
                                "revision": revision,
                                "view_id": "",
                                "view_title": vw_title or "",
                                "object_id": item_oid,
                                "room_object_id": item_oid,
                                "place": place_fb,
                                "reason": "你排除了这处",
                            }
                            excluded_items.append(item_ex)
                            by_rule[ru["rule_id"]]["excluded"].append(item_ex)
                            continue
                        item_na = {
                            "kind": "waive",
                            "rule_id": ru["rule_id"],
                            "target_rule_id": rid,
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": "",
                            "view_title": vw_title or "",
                            "object_id": item_oid,
                            "room_object_id": item_oid,
                            "place": place_fb,
                            "reason": unextract_why,
                        }
                        not_applied_items.append(item_na)
                        by_rule[ru["rule_id"]]["not_applied"].append(item_na)
                    continue

                matched = []
                for ru in w_rules:
                    cond = ru.get("conditions") or {}
                    if cond.get("target_type") != target_info["target_type"]:
                        continue
                    if cond.get("target_type") == "door":
                        if sorted(cond.get("side_categories") or []) != target_info["side_categories"]:
                            continue
                    elif cond.get("target_type") == "unit":
                        if (cond.get("reason_type") or "") != target_info["reason_type"]:
                            continue
                        if target_info["reason_type"] == "missing":
                            if sorted(cond.get("missing") or []) != sorted(target_info.get("missing") or []):
                                continue
                        if set(_norm_r10_unit_cats(cond.get("unit_categories") or [])) != set(target_info["unit_categories"]):
                            continue
                    else:
                        if _norm_cat(cond.get("room_category") or "") != target_info["room_category"]:
                            continue
                    exc_set = exclusions_by_rule.get(ru["rule_id"], set())
                    if item_oid in exc_set:
                        item_ex = {
                            "kind": "waive",
                            "rule_id": ru["rule_id"],
                            "target_rule_id": rid,
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": target_info["view_id"],
                            "view_title": target_info["view_title"],
                            "object_id": item_oid,
                            "room_object_id": item_oid,
                            **({"door_object_id": target_info["door_object_id"]} if target_info.get("door_object_id") else {}),
                            **({"target_room_object_id": target_info["room_object_id"]} if target_info.get("room_object_id") else {}),
                            "place": target_info["location_text"],
                            "reason": "你排除了这处",
                        }
                        excluded_items.append(item_ex)
                        by_rule[ru["rule_id"]]["excluded"].append(item_ex)
                        continue
                    ov_why = _waive_user_override_reason(rid, target_info, uobj)
                    if ov_why:
                        item_na = {
                            "kind": "waive",
                            "rule_id": ru["rule_id"],
                            "target_rule_id": rid,
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": target_info["view_id"],
                            "view_title": target_info["view_title"],
                            "object_id": item_oid,
                            "room_object_id": item_oid,
                            **({"door_object_id": target_info["door_object_id"]} if target_info.get("door_object_id") else {}),
                            **({"target_room_object_id": target_info["room_object_id"]} if target_info.get("room_object_id") else {}),
                            "place": target_info["location_text"],
                            "reason": ov_why,
                        }
                        not_applied_items.append(item_na)
                        by_rule[ru["rule_id"]]["not_applied"].append(item_na)
                        continue
                    matched.append(ru)

                if not matched:
                    continue
                cond_keys = {json.dumps(m.get("conditions") or {}, sort_keys=True, ensure_ascii=False) for m in matched}
                if len(cond_keys) > 1:
                    c_rec = {
                        "kind": "waive",
                        "task_id": task_id,
                        "series_id": series_id,
                        "file_name": file_name,
                        "revision": revision,
                        "view_id": target_info["view_id"],
                        "view_title": target_info["view_title"],
                        "object_id": item_oid,
                        "room_object_id": item_oid,
                        "place": target_info["location_text"],
                        "rules": [{"rule_id": m["rule_id"], "category": m["category"], "text": m["text"]} for m in matched],
                        "reason": "命中多条结论不同的口径，暂不套用",
                    }
                    conflicts.append(c_rec)
                    for m in matched:
                        item_cf = {
                            "kind": "waive",
                            "rule_id": m["rule_id"],
                            "target_rule_id": rid,
                            "task_id": task_id,
                            "series_id": series_id,
                            "file_name": file_name,
                            "revision": revision,
                            "view_id": target_info["view_id"],
                            "view_title": target_info["view_title"],
                            "object_id": item_oid,
                            "room_object_id": item_oid,
                            "place": target_info["location_text"],
                            "reason": c_rec["reason"],
                        }
                        not_applied_items.append(item_cf)
                        by_rule[m["rule_id"]]["not_applied"].append(item_cf)
                    continue

                winner = min(matched, key=lambda m: (m.get("created_at") or 0, m["rule_id"]))
                src = winner.get("source") or {}
                src_loc = src.get("location_text") or ""
                src_oid = src.get("item_object_id") or src.get("room_object_id") or src.get("door_object_id")
                is_src = (src.get("series_id") == series_id and src_oid == item_oid and (src.get("rule_id") or winner["category"]) == rid)
                waive_entry = {
                    "rule_id": winner["rule_id"],
                    "source_loc": src_loc,
                    "text": winner["text"],
                    "target_desc": target_info["target_desc"],
                    "before_status": it.get("status") or "",
                }
                if target_info["target_type"] == "unit":
                    waive_entry["target_type"] = "unit"
                    waive_entry["reason_type"] = target_info["reason_type"]
                    if target_info["reason_type"] == "missing":
                        waive_entry["missing"] = list(target_info["missing"])
                waive_applied_map[f"{rid}|{item_oid}"] = waive_entry
                app_item = {
                    "kind": "waive",
                    "rule_id": winner["rule_id"],
                    "target_rule_id": rid,
                    "rule_text": winner["text"],
                    "category": winner["category"],
                    "source_loc": src_loc,
                    "source_file": src.get("file_name") or "",
                    "source_revision": src.get("revision") or 1,
                    "source_date": src.get("created_date") or "",
                    "is_source": is_src,
                    "task_id": task_id,
                    "series_id": series_id,
                    "file_name": file_name,
                    "revision": revision,
                    "view_id": target_info["view_id"],
                    "view_title": target_info["view_title"],
                    "object_id": item_oid,
                    "room_object_id": item_oid,
                    **({"door_object_id": target_info["door_object_id"]} if target_info.get("door_object_id") else {}),
                    **({"target_room_object_id": target_info["room_object_id"]} if target_info.get("room_object_id") else {}),
                    "place": target_info["location_text"],
                    "before_status": it.get("status") or "",
                    "before_summary": f"原：{it.get('status') or ''}（{rid} {r_res.get('name') or ''}）",
                    "after_status": "未发现问题",
                    "note": (
                        f"你在这里给出的口径 · 按你在「{src_loc}」的核对口径"
                        if is_src else f"按你在「{src_loc}」的核对口径"
                    ),
                }
                applied_items.append(app_item)
                by_rule[winner["rule_id"]]["applied"].append(app_item)

        # V0.10.1：R10 按户不适用口径只免掉对应原因、套内面积照查，算出各命中户的实际套用后结论
        if any(isinstance(v, dict) and v.get("target_type") == "unit" for v in waive_applied_map.values()):
            from drawing.rules.common import Premise
            from drawing.rules.r_batch2 import run_r10
            r10_user = {}
            if premise_dict:
                r10_user["premise"] = dict(premise_dict)
            if building_dict:
                r10_user["building"] = dict(building_dict)
            if uobj:
                r10_user["objects"] = dict(uobj)
            eff_uc_r = {**(car_rooms or {}), **(uc_rooms or {})}
            eff_uc_d = {**(car_doors or {}), **(uc_doors or {})}
            if eff_uc_r or eff_uc_d:
                r10_user["confirm"] = {
                    **({"rooms": eff_uc_r} if eff_uc_r else {}),
                    **({"doors": eff_uc_d} if eff_uc_d else {}),
                }
            if applied_map:
                r10_user["check_rules"] = applied_map
            if door_applied_map:
                r10_user["door_check_rules"] = door_applied_map
            r10_user["waive_check_rules"] = waive_applied_map
            r10_a = {**analysis, "user": r10_user}
            p_kwargs = {k: v for k, v in (premise_dict or {}).items() if k in ("stair_type", "project", "urban", "building_type", "building_height_m")}
            r10_after = run_r10(r10_a, Premise(**p_kwargs))
            r10_status_by_oid = {x.get("object_id"): x.get("status") for x in r10_after.get("items") or [] if x.get("object_id")}
            for app_it in applied_items:
                if app_it.get("kind") == "waive" and app_it.get("target_rule_id") == "R10":
                    a_st = r10_status_by_oid.get(app_it.get("object_id"))
                    if a_st:
                        app_it["after_status"] = a_st

    out = {
        "applied_map": applied_map,
        "applied_items": applied_items,
        "not_applied_items": not_applied_items,
        "excluded_items": excluded_items,
        "conflicts": conflicts,
        "by_rule": by_rule,
    }
    if door_applied_map:
        out["door_applied_map"] = door_applied_map
    if waive_applied_map:
        out["waive_applied_map"] = waive_applied_map
    return out


def _drawing_context(c, task_id, code):
    """查询任务所属的图纸系列与项目归属（在项目里则返回 project_id，否则 None）。"""
    t = c.execute("SELECT * FROM drawing_tasks WHERE task_id=?", (task_id[:64],)).fetchone()
    if t is None or not members.task_access_in_conn(c, t, code):        # 系列在项目里按项目成员判断，否则只有上传人本人
        raise CheckRuleError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    sid = t["series_id"] or t["task_id"]
    pid = members.project_of_series_in_conn(c, sid)
    return t, sid, pid


def _project_latest_series_tasks(c, code, project_id):
    """本项目全部图纸窗口中每个系列的最新一版任务行（共享项目里含各成员上传的系列与版本；code 为访问人，不再用来过滤）。"""
    srows = c.execute(
        "SELECT DISTINCT drawing_series_id FROM sessions "
        "WHERE project_id=? AND COALESCE(deleted, 0)=0 "
        "AND COALESCE(kind, 'qa')='drawing' AND COALESCE(drawing_series_id, '') != ''",
        (project_id,),
    ).fetchall()
    out = []
    for sr in srows:
        sid = sr["drawing_series_id"]
        latest = c.execute(
            "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? "
            "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if latest is not None:
            out.append(latest)
    return out


def _latest_version_of_task(c, task_id):
    return c.execute(
        "SELECT version, kind, corrections_json FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def _edited_oids_from_polygons(pg_all):
    edited_oids = set()
    for it in (pg_all or {}).get("adjust") or []:
        if it.get("object_id"):
            edited_oids.add(it["object_id"])
    for it in (pg_all or {}).get("split") or []:
        if it.get("object_id"):
            edited_oids.add(it["object_id"])
            for k in range(1, len(it.get("split") or []) + 1):
                edited_oids.add(f"{it['object_id']}-s{k}")
    for it in (pg_all or {}).get("merge") or []:
        for oid in it.get("object_ids") or []:
            edited_oids.add(oid)
    return edited_oids


def _lookup_room_in_analysis(analysis, orig_analysis, room_oid, confirm_data=None, pending_polygons=None):
    from . import drawing_api
    cfm = confirm_data or {}
    edited_oids = _edited_oids_from_polygons(pending_polygons or cfm.get("polygons") or {})

    if not room_oid or not isinstance(room_oid, str):
        raise CheckRuleError(422, "invalid_rule", "请指定源房间编号 room_object_id")
    if room_oid in edited_oids or re.search(r"-s\d+$", room_oid):
        raise CheckRuleError(422, "invalid_rule", "改过边界的房间不能记为核对口径")

    target_vw, target_pv, target_r = None, None, None
    for vw in _unique_plan_views(analysis):
        pv = vw.get("plan_view")
        for r in pv.get("rooms") or []:
            if r.get("object_id") == room_oid:
                target_vw, target_pv, target_r = vw, pv, r
                break
        if target_r is not None:
            break
    if target_r is None:
        raise CheckRuleError(422, "invalid_rule", f"没有找到编号为 {room_oid} 的房间")
    if target_r.get("boundary_edit"):
        raise CheckRuleError(422, "invalid_rule", "改过边界的房间不能记为核对口径")

    orig_rooms = _orig_room_map(orig_analysis or analysis)
    orig_r = orig_rooms.get(room_oid, target_r)
    if orig_r.get("name_status") == "确定":
        raise CheckRuleError(422, "invalid_rule", "房间名称确定的房间不需要记为核对口径")
    return target_vw, target_pv, target_r, orig_r


def _source_room_lookup(task_id, version, room_oid, confirm_data=None, pending_polygons=None):
    from . import drawing_api
    t = drawing_api._task(task_id)
    if t is None:
        raise CheckRuleError(404, "task_not_found", "没有这个任务")
    if t["status"] != "done":
        raise CheckRuleError(409, "not_done", "任务尚未完成，不能设置核对口径")
    if drawing_api.expired(t):
        raise CheckRuleError(410, "expired", drawing_api.files_gone_reason())
    if t["whole_status"] in ("格式不支持", "读取不全"):
        raise CheckRuleError(409, "not_recheckable", f"整图检查为“{t['whole_status']}”，不能设置核对口径")

    latest_ver = version
    if latest_ver is not None:
        if isinstance(latest_ver, bool) or not isinstance(latest_ver, int) or latest_ver < 0:
            raise CheckRuleError(422, "invalid_rule", "version 必须为非负整数")
    if latest_ver is None:
        with store._lock, store._conn() as c:
            lv = _latest_version_of_task(c, task_id)
            latest_ver = lv["version"] if lv else 0
            corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
    else:
        with store._lock, store._conn() as c:
            vr = c.execute(
                "SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=?",
                (task_id, latest_ver),
            ).fetchone()
            corr = json.loads(vr["corrections_json"] or "{}") if vr else {}

    analysis, _ = drawing_api._analysis_for(task_id, latest_ver)
    orig_analysis, _ = drawing_api._analysis_for(task_id, None)
    if analysis is None or orig_analysis is None:
        raise CheckRuleError(404, "figure_unavailable", "这份图纸没有可用的识别数据")

    cfm = confirm_data if confirm_data is not None else (corr.get("confirm") or {})
    if version is None and (t["confirm_status"] or "skipped") == "pending" and not drawing_api._polygons_of(cfm) and t["carried_json"]:
        try:
            car_pg = drawing_api._polygons_of(json.loads(t["carried_json"]))
        except ValueError:
            car_pg = None
        if car_pg:
            edited = drawing_api._apply_polygons_preview(analysis, car_pg)
            if edited is not None:
                analysis = edited
    uc_rooms = cfm.get("rooms") or {}
    uobj = corr.get("objects") or {}
    target_vw, target_pv, target_r, orig_r = _lookup_room_in_analysis(
        analysis, orig_analysis, room_oid, confirm_data=cfm, pending_polygons=pending_polygons
    )
    return t, latest_ver, analysis, orig_analysis, target_vw, target_pv, target_r, orig_r, uc_rooms, uobj


def _lookup_door_in_analysis(
    analysis, orig_analysis, door_oid, confirm_data=None, pending_polygons=None,
    uc_rooms=None, uobj=None, room_applied_map=None, confirmed_sides=None, raw_target=None,
):
    """查找并校验门口径源门，返回 (vw, pv, target_d, orig_d, target, cond, unit_comps, info, eff_rooms)。"""
    cfm = confirm_data or {}
    edited_oids = _edited_oids_from_polygons(pending_polygons or cfm.get("polygons") or {})
    if not door_oid or not isinstance(door_oid, str):
        raise CheckRuleError(422, "invalid_rule", "请指定源门编号 door_object_id")

    cands = []
    for vw in _unique_plan_views(analysis):
        pv = vw.get("plan_view")
        for d in pv.get("doors") or []:
            if d.get("id") == door_oid:
                cands.append((vw, pv, d))
    if not cands:
        raise CheckRuleError(422, "invalid_rule", f"没有找到编号为 {door_oid} 的门")
    target_vw, target_pv, target_d = cands[0]
    if len(cands) > 1 and isinstance(confirmed_sides, (list, tuple)):
        cset = {str(x).strip() for x in confirmed_sides if isinstance(x, str) and x not in SPECIAL_DOOR_SIDES}
        for vw, pv, d in cands:
            roids = {r.get("object_id") for r in (pv.get("rooms") or []) if r.get("object_id")}
            if cset & roids:
                target_vw, target_pv, target_d = vw, pv, d
                break

    edited_view = any(r.get("boundary_edit") for r in target_pv.get("rooms") or [])
    orig_doors = _orig_door_map(orig_analysis or analysis)
    orig_d = target_d if edited_view else orig_doors.get(door_oid, target_d)

    eff_rooms = _view_eff_rooms(target_pv, uc_rooms=uc_rooms, uobj=uobj, room_applied_map=room_applied_map)
    info = _analyze_door(target_pv, orig_d, eff_rooms, edited_oids=edited_oids)
    if target_d is not orig_d:
        cur_info = _analyze_door(target_pv, target_d, eff_rooms, edited_oids=edited_oids)
        if cur_info["adj_edited"]:
            info["adj_edited"] = True
    source_error = door_rule_source_error(info)
    if source_error:
        raise CheckRuleError(422, "invalid_rule", source_error)

    det = info["det"]
    unc = info["unc"]
    det_oid = det["oid"]
    if confirmed_sides is not None:
        if not isinstance(confirmed_sides, (list, tuple)) or len(confirmed_sides) != 2:
            raise CheckRuleError(422, "invalid_rule", "门的确认必须包含两侧")
        s0, s1 = [DOOR_SIDE_ALIASES.get(str(x).strip(), str(x).strip()) if isinstance(x, str) else "" for x in confirmed_sides]
        if det_oid not in (s0, s1) or s0 == s1:
            raise CheckRuleError(422, "invalid_rule", "门的两侧确认须保留原本确定的一侧房间")
        other = s1 if s0 == det_oid else s0
        if other in SPECIAL_DOOR_SIDES:
            target = other
        elif unc.get("oid") and other == unc["oid"]:
            target = "识别房间"
        else:
            raise CheckRuleError(422, "invalid_rule", "不能把具体的其他房间记为门口径；如该侧房间类别不对，请使用房间核对口径")
        if raw_target is not None and str(raw_target).strip():
            norm_t = normalize_door_target(raw_target)
            if norm_t != target:
                raise CheckRuleError(422, "invalid_rule", f"门 {door_oid} 的确认结论与门口径结论不一致")
    elif raw_target is not None and str(raw_target).strip():
        target = normalize_door_target(raw_target)
        if target == "识别房间" and not unc.get("oid"):
            raise CheckRuleError(422, "invalid_rule", "该侧没有识别出的房间，不能记为「识别房间」")
    else:
        raise CheckRuleError(422, "invalid_rule", "请提供门两侧确认结果或门口径结论")

    unit_comps = _view_unit_compositions(target_pv, eff_rooms)
    cond = generate_door_conditions(target_pv, orig_d, target, eff_rooms, unit_comps, info=info)
    return target_vw, target_pv, target_d, orig_d, target, cond, info


def _build_door_rule_candidate(t, series_id, project_id, latest_ver, vw, pv, d, orig_d, target, cond, info, scope, text):
    by_rid = {r.get("id"): r for r in (pv.get("rooms") or []) if r.get("id")}
    raw_txt = None if (isinstance(text, str) and not text.strip()) else text
    txt = normalize_text(raw_txt, default_door_rule_text(cond, target))
    loc_txt = door_location_text(pv, orig_d, by_rid)
    now = time.time()
    src = {
        "series_id": series_id,
        "task_id": t["task_id"],
        "revision": int(t["revision"] or 1),
        "version": int(latest_ver or 0),
        "file_name": t["file_name"] or "",
        "view_id": vw["view_id"],
        "view_title": vw["title"],
        "door_object_id": d["id"],
        "determined_room_oid": info["det"]["oid"],
        "uncertain_room_oid": info["unc"].get("oid"),
        "location_text": loc_txt,
        "created_date": datetime.fromtimestamp(now).strftime("%m/%d"),
    }
    return {
        "rule_id": f"cr_{uuid.uuid4().hex[:12]}",
        "project_id": project_id,
        "source_series_id": series_id,
        "kind": "door",
        "category": target,
        "text": txt,
        "conditions": cond,
        "condition_texts": door_condition_texts(cond, target),
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "source": src,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }


def _build_rule_candidate(t, series_id, project_id, latest_ver, vw, pv, r, category, scope, text, uc_rooms, uobj):
    cond = generate_conditions(pv, r, uc_rooms=uc_rooms, uobj=uobj)
    raw_txt = None if (isinstance(text, str) and not text.strip()) else text
    txt = normalize_text(raw_txt, default_rule_text(cond, category))
    loc_txt = room_location_text(pv, r)
    now = time.time()
    src = {
        "series_id": series_id,
        "task_id": t["task_id"],
        "revision": int(t["revision"] or 1),
        "version": int(latest_ver or 0),
        "file_name": t["file_name"] or "",
        "view_id": vw["view_id"],
        "view_title": vw["title"],
        "room_object_id": r["object_id"],
        "room_id": r["id"],
        "location_text": loc_txt,
        "created_date": datetime.fromtimestamp(now).strftime("%m/%d"),
    }
    return {
        "rule_id": f"cr_{uuid.uuid4().hex[:12]}",
        "project_id": project_id,
        "source_series_id": series_id,
        "category": category,
        "text": txt,
        "conditions": cond,
        "condition_texts": condition_texts(cond),
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "source": src,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }


def _scope_tasks(c, code, t, series_id, project_id, scope):
    if scope == "project" and project_id:
        tasks = _project_latest_series_tasks(c, code, project_id)
        if not any(x["task_id"] == t["task_id"] for x in tasks):
            tasks.insert(0, t)
        return tasks
    return [t]


def _build_waive_rule_candidate(t, series_id, project_id, latest_ver, target_info, scope, text):
    cond = dict(target_info["conditions"])
    raw_txt = None if (isinstance(text, str) and not text.strip()) else text
    txt = normalize_text(raw_txt, default_waive_text(cond))
    loc_txt = target_info["location_text"]
    now = time.time()
    src = {
        "series_id": series_id,
        "task_id": t["task_id"],
        "revision": int(t["revision"] or 1),
        "version": int(latest_ver or 0),
        "file_name": t["file_name"] or "",
        "view_id": target_info["view_id"],
        "view_title": target_info["view_title"],
        "rule_id": target_info["rule_id"],
        "item_object_id": target_info["item_object_id"],
        "object_id": target_info["item_object_id"],
        **({"door_object_id": target_info["door_object_id"]} if target_info.get("door_object_id") else {}),
        **({"room_object_id": target_info["room_object_id"], "room_id": target_info.get("room_id")} if target_info.get("room_object_id") else {"room_object_id": target_info["item_object_id"]}),
        "target_desc": target_info.get("target_desc") or "",
        "location_text": loc_txt,
        "created_date": datetime.fromtimestamp(now).strftime("%m/%d"),
    }
    return {
        "rule_id": f"cr_{uuid.uuid4().hex[:12]}",
        "project_id": project_id,
        "source_series_id": series_id,
        "kind": "waive",
        "category": target_info["rule_id"],
        "text": txt,
        "conditions": cond,
        "condition_texts": waive_condition_texts(cond),
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "source": src,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }


def _lookup_waive_in_analysis(t_row, code, existing_rules, rule_id, item_oid, ver=None):
    """在指定任务最新/指定版本中查找检查项并提取「不适用」口径对象特征；不可提取抛 CheckRuleError(422)。"""
    from drawing.rules import attach_clauses
    from drawing.worker import judge as worker_judge
    from . import drawing_api

    if t_row["status"] != "done":
        raise CheckRuleError(409, "not_done", "任务尚未完成，不能设置核对口径")
    if drawing_api.expired(t_row):
        raise CheckRuleError(410, "expired", drawing_api.files_gone_reason())
    if t_row["whole_status"] in ("格式不支持", "读取不全"):
        raise CheckRuleError(422, "invalid_rule", f"整图检查为“{t_row['whole_status']}”，不能设置核对口径")

    rid = (rule_id or "").strip().upper()
    oid = (item_oid or "").strip()
    if not rid:
        raise CheckRuleError(422, "invalid_rule", "请指定规则编号 rule_id")
    if not oid:
        raise CheckRuleError(422, "invalid_rule", "请指定检查项编号 object_id")

    with store._lock, store._conn() as c:
        lv = _latest_version_of_task(c, t_row["task_id"]) if ver is None else c.execute(
            "SELECT version, corrections_json FROM drawing_versions WHERE task_id=? AND version=?",
            (t_row["task_id"], int(ver)),
        ).fetchone()
    latest_ver = lv["version"] if lv else (int(ver) if ver is not None else 0)
    corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
    analysis, _ = drawing_api._analysis_for(t_row["task_id"], latest_ver)
    orig_analysis, _ = drawing_api._analysis_for(t_row["task_id"], None)
    if analysis is None:
        raise CheckRuleError(422, "invalid_rule", "这份图纸没有可用的识别数据")

    cfm = corr.get("confirm") or {}
    uc_rooms = cfm.get("rooms") or {}
    uc_doors = cfm.get("doors") or {}
    uobj = corr.get("objects") or {}
    premise_dict = corr.get("premise") or json.loads(t_row["premise_json"] or "{}")
    building_dict = corr.get("building") or {}

    series_id = t_row["series_id"] or t_row["task_id"]
    non_waive_rules = [ru for ru in existing_rules if (ru.get("kind") or "room") != "waive"]
    with store._lock, store._conn() as c:
        exc_map = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in non_waive_rules], series_id=series_id)
    ev_base = evaluate_rules_for_analysis(
        non_waive_rules, exc_map, analysis, orig_analysis or analysis, series_id,
        file_name=t_row["file_name"] or "", revision=int(t_row["revision"] or 1), task_id=t_row["task_id"],
        uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
    )
    applied_map = ev_base["applied_map"]
    door_applied_map = ev_base.get("door_applied_map") or {}
    base_merged = {}
    if premise_dict:
        base_merged["premise"] = dict(premise_dict)
    if building_dict:
        base_merged["building"] = dict(building_dict)
    if uobj:
        base_merged["objects"] = dict(uobj)
    if uc_rooms or uc_doors:
        base_merged["confirm"] = {
            **({"rooms": uc_rooms} if uc_rooms else {}),
            **({"doors": uc_doors} if uc_doors else {}),
        }
    if applied_map:
        base_merged["check_rules"] = applied_map
    if door_applied_map:
        base_merged["door_check_rules"] = door_applied_map

    base_res = attach_clauses(
        worker_judge(json.dumps(analysis, ensure_ascii=False, default=str), premise_dict, base_merged or None)[0]
    )
    res_now = drawing_api._version_result(t_row["task_id"], latest_ver) or base_res

    target_item = None
    src_status = ""
    for src_res in (res_now, base_res):
        for r_blk in (src_res or {}).get("rules") or []:
            if r_blk.get("id") != rid:
                continue
            for it in r_blk.get("items") or []:
                if it.get("object_id") == oid:
                    if src_res is res_now and it.get("check_rule_kind") == "waive":
                        raise CheckRuleError(422, "invalid_waive_target", "该项已按不适用口径判定")
                    target_item = it
                    src_status = it.get("status") or ""
                    break
            if target_item is not None:
                break
        if target_item is not None:
            break

    if target_item is not None and rid in _WAIVE_UNIT_RULES and "r10_waive" not in target_item:
        for r_blk in (base_res or {}).get("rules") or []:
            if r_blk.get("id") != rid:
                continue
            for it in r_blk.get("items") or []:
                if it.get("object_id") == oid:
                    target_item = it
                    break

    if target_item is None:
        raise CheckRuleError(422, "invalid_waive_target", f"没有找到 {rid} 里编号为 {oid} 的检查项")

    views_list = _unique_plan_views(analysis)
    eff_rooms_by_vid = {
        vw["view_id"]: _view_eff_rooms(
            vw["plan_view"], uc_rooms=uc_rooms, uobj=uobj, room_applied_map=applied_map,
        )
        for vw in views_list
        if vw.get("plan_view") is not None
    }
    target_info, why = _extract_waive_target_for_item(
        rid, target_item, views_list, eff_rooms_by_vid,
        uc_doors=uc_doors, door_applied_map=door_applied_map,
        for_source=True,
    )
    if target_info is None:
        raise CheckRuleError(422, "invalid_waive_target", why)

    ov_why = _waive_user_override_reason(rid, target_info, uobj)
    if ov_why:
        raise CheckRuleError(422, "invalid_waive_target", ov_why)

    return latest_ver, analysis, orig_analysis or analysis, base_res, target_info, src_status


def _preview_waive_scope(task_id, code, t_row, series_id, project_id, scope, tasks_in_scope, existing_rules, exc_all, cand, src_target_info, src_status, src_analysis, src_orig_analysis, src_base_res):
    from . import drawing_api
    rid = cand["category"]
    src_oid = src_target_info["item_object_id"]
    applied_all = [{
        "is_source": True,
        "kind": "waive",
        "target_rule_id": rid,
        "task_id": t_row["task_id"],
        "series_id": series_id,
        "file_name": t_row["file_name"] or "",
        "revision": int(t_row["revision"] or 1),
        "view_id": src_target_info["view_id"],
        "view_title": src_target_info["view_title"],
        "object_id": src_oid,
        "room_object_id": src_oid,
        **({"door_object_id": src_target_info["door_object_id"]} if src_target_info.get("door_object_id") else {}),
        **({"target_room_object_id": src_target_info["room_object_id"]} if src_target_info.get("room_object_id") else {}),
        "place": src_target_info["location_text"],
        "before_status": src_status,
        "after_status": "未发现问题",
        "label": f"这处 · {src_target_info['location_text']}",
    }]
    not_applied_all, conflicts_all = [], []
    for ot in tasks_in_scope:
        if ot["status"] != "done" or ot["purged"] or drawing_api.expired(ot):
            continue
        otid = ot["task_id"]
        osid = ot["series_id"] or otid
        with store._lock, store._conn() as c:
            lv2 = _latest_version_of_task(c, otid)
            lver = lv2["version"] if lv2 else 0
            ocorr = json.loads(lv2["corrections_json"] or "{}") if lv2 else {}
        if otid == task_id:
            oa, oorig, obase = src_analysis, src_orig_analysis, src_base_res
        else:
            oa, _ = drawing_api._analysis_for(otid, lver)
            oorig, _ = drawing_api._analysis_for(otid, None)
            obase = None
            if oa is None:
                continue
        ouc_r = (ocorr.get("confirm") or {}).get("rooms") or {}
        ouc_d = (ocorr.get("confirm") or {}).get("doors") or {}
        ouobj = ocorr.get("objects") or {}
        oprem = ocorr.get("premise") or json.loads(ot["premise_json"] or "{}")
        obuild = ocorr.get("building") or {}
        exc_for_series = {k: {oid for s_, oid in pairs if s_ == osid} for k, pairs in exc_all.items()}
        ev = evaluate_rules_for_analysis(
            [*existing_rules, cand], exc_for_series, oa, oorig or oa, osid,
            file_name=ot["file_name"] or "", revision=int(ot["revision"] or 1), task_id=otid,
            uc_rooms=ouc_r, uobj=ouobj, uc_doors=ouc_d,
            premise_dict=oprem, building_dict=obuild, base_result=obase,
        )
        for it in ev["by_rule"].get(cand["rule_id"], {}).get("applied", []):
            if otid == task_id and it["object_id"] == src_oid:
                if it.get("after_status"):
                    applied_all[0]["after_status"] = it["after_status"]
                continue
            applied_all.append({
                "is_source": False,
                "kind": "waive",
                "target_rule_id": rid,
                "task_id": it["task_id"],
                "series_id": it["series_id"],
                "file_name": it["file_name"],
                "revision": it["revision"],
                "view_id": it["view_id"],
                "view_title": it["view_title"],
                "object_id": it["object_id"],
                "room_object_id": it["object_id"],
                **({"door_object_id": it["door_object_id"]} if it.get("door_object_id") else {}),
                **({"target_room_object_id": it["target_room_object_id"]} if it.get("target_room_object_id") else {}),
                "place": it["place"],
                "before_status": it.get("before_status") or "",
                "after_status": it.get("after_status") or "未发现问题",
                "label": f"{it['file_name']} · {it['place']}" if otid != task_id else it["place"],
            })
        for it in ev["by_rule"].get(cand["rule_id"], {}).get("not_applied", []):
            if otid == task_id and it["object_id"] == src_oid:
                continue
            not_applied_all.append({
                "kind": "waive",
                "task_id": it["task_id"],
                "series_id": it["series_id"],
                "file_name": it["file_name"],
                "revision": it["revision"],
                "view_id": it["view_id"],
                "view_title": it["view_title"],
                "object_id": it["object_id"],
                "room_object_id": it["object_id"],
                "place": it["place"],
                "reason": it["reason"],
            })
        for cf in ev["conflicts"]:
            if any(x["rule_id"] == cand["rule_id"] for x in cf["rules"]):
                conflicts_all.append(cf)

    by_view_cnt = defaultdict(int)
    for it in applied_all:
        by_view_cnt[it["view_title"]] += 1
    total_n = len(applied_all)
    other_n = max(0, total_n - 1)
    in_drawing_n = sum(1 for it in applied_all if it["task_id"] == task_id)
    fail_count = sum(1 for it in applied_all if it.get("before_status") == "问题")
    return {
        "kind": "waive",
        "rule_id": rid,
        "category": rid,
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "in_project": bool(project_id),
        "text": cand["text"],
        "conditions": cand["conditions"],
        "condition_texts": cand["condition_texts"],
        "source": cand["source"],
        "target_desc": src_target_info["target_desc"],
        "original_status": src_status,
        "fail_count": fail_count,
        "fail_warning": (
            (f"将不再按缺项把 {fail_count} 处强制性条文问题判为问题（套内面积仍照常核对）" if rid == "R10"
             else f"将把 {fail_count} 处强制性条文问题改为未发现问题")
            if fail_count > 0 else ""
        ),
        "applied": applied_all,
        "not_applied": not_applied_all,
        "conflicts": conflicts_all,
        "counts": {
            "total": total_n,
            "other": other_n,
            "in_drawing": in_drawing_n,
            "not_applied": len(not_applied_all),
            "conflict": len(conflicts_all),
            "fail": fail_count,
        },
        "by_view": [{"view_title": k, "count": v} for k, v in by_view_cnt.items()],
    }


# ---------------- 预览 ----------------
def preview_check_rule(task_id, code, body):
    """预览新建口径的条件、默认措辞与套用/不套用位置（不写库；结果页与待确认页都可用）。"""
    from . import drawing_api
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    is_waive = body.get("kind") == "waive"
    oid_raw = body.get("door_object_id") or body.get("room_object_id") or body.get("object_id")
    is_door = (not is_waive) and ((body.get("kind") == "door") or bool(body.get("door_object_id")) or (isinstance(oid_raw, str) and oid_raw.startswith("door-")))
    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        scope = normalize_scope(body.get("scope") or ("project" if project_id else "series"), in_project=bool(project_id))
        tasks_in_scope = _scope_tasks(c, code, t_row, series_id, project_id, scope)
        existing_rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
        exc_all = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in existing_rules])
    ver = body.get("version")

    if is_waive:
        rule_id_raw = body.get("rule_id") or body.get("category")
        item_oid = body.get("object_id") or body.get("item_object_id") or body.get("door_object_id") or body.get("room_object_id")
        latest_ver, analysis, orig_analysis, base_res, target_info, src_status = _lookup_waive_in_analysis(
            t_row, code, existing_rules, rule_id_raw, item_oid, ver=ver,
        )
        cand = _build_waive_rule_candidate(t_row, series_id, project_id, latest_ver, target_info, scope, body.get("text"))
        return _preview_waive_scope(
            task_id, code, t_row, series_id, project_id, scope, tasks_in_scope,
            existing_rules, exc_all, cand, target_info, src_status, analysis, orig_analysis, base_res,
        )

    if is_door:
        if t_row["status"] != "done":
            raise CheckRuleError(409, "not_done", "任务尚未完成，不能设置核对口径")
        if drawing_api.expired(t_row):
            raise CheckRuleError(410, "expired", drawing_api.files_gone_reason())
        if t_row["whole_status"] in ("格式不支持", "读取不全"):
            raise CheckRuleError(422, "invalid_rule", f"整图检查为“{t_row['whole_status']}”，不能设置核对口径")
        with store._lock, store._conn() as c:
            lv = _latest_version_of_task(c, task_id)
            latest_ver = lv["version"] if lv else 0
            corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
        want_ver = latest_ver if ver is None else int(ver)
        analysis, _ = drawing_api._analysis_for(task_id, want_ver)
        orig_analysis, _ = drawing_api._analysis_for(task_id, None)
        if analysis is None:
            raise CheckRuleError(422, "invalid_rule", "这份图纸没有可用的平面模型数据")
        cfm = dict(corr.get("confirm") or {})
        uc_rooms = dict(cfm.get("rooms") or {})
        for rm in body.get("rooms") or []:
            if isinstance(rm, dict) and rm.get("object_id") and rm.get("category"):
                uc_rooms[rm["object_id"]] = {"confirm": True, "category": _norm_cat(rm["category"])}
        uc_doors = dict(cfm.get("doors") or {})
        uobj = corr.get("objects") or {}
        vw, pv, d, orig_d, target, cond, info = _lookup_door_in_analysis(
            analysis, orig_analysis, oid_raw, confirm_data=cfm,
            uc_rooms=uc_rooms, uobj=uobj,
            confirmed_sides=body.get("sides"), raw_target=body.get("category") or body.get("target"),
        )
        cand = _build_door_rule_candidate(t_row, series_id, project_id, latest_ver, vw, pv, d, orig_d, target, cond, info, scope, body.get("text"))
        by_rid = {r.get("id"): r for r in (pv.get("rooms") or []) if r.get("id")}
        src_place = door_location_text(pv, orig_d, by_rid)
        applied_all = [{
            "is_source": True,
            "kind": "door",
            "task_id": t_row["task_id"],
            "series_id": series_id,
            "file_name": t_row["file_name"] or "",
            "revision": int(t_row["revision"] or 1),
            "view_id": vw["view_id"],
            "view_title": vw["title"],
            "object_id": d["id"],
            "door_object_id": d["id"],
            "room_object_id": d["id"],
            "place": src_place,
            "label": f"这处 · {src_place}",
        }]
        not_applied_all, conflicts_all = [], []
        for ot in tasks_in_scope:
            if ot["status"] != "done" or ot["purged"] or drawing_api.expired(ot):
                continue
            otid = ot["task_id"]
            osid = ot["series_id"] or otid
            if otid == task_id:
                oa, oorig = analysis, orig_analysis or analysis
                ouc_r, ouc_d, ouobj = uc_rooms, dict(uc_doors), uobj
                ocar_r, ocar_d = {}, {}
                if (t_row["confirm_status"] or "skipped") == "pending" and t_row["carried_json"]:
                    try:
                        car_j = json.loads(t_row["carried_json"]) or {}
                        ocar_r = dict(car_j.get("rooms") or {})
                        ocar_d = dict(car_j.get("doors") or {})
                    except ValueError:
                        pass
                ocar_d.pop(oid_raw, None)
            else:
                with store._lock, store._conn() as c:
                    lv2 = _latest_version_of_task(c, otid)
                    lver = lv2["version"] if lv2 else 0
                    ocorr = json.loads(lv2["corrections_json"] or "{}") if lv2 else {}
                oa, _ = drawing_api._analysis_for(otid, lver)
                oorig, _ = drawing_api._analysis_for(otid, None)
                if oa is None:
                    continue
                ouc_r = ocorr.get("confirm", {}).get("rooms") or {}
                ouc_d = dict(ocorr.get("confirm", {}).get("doors") or {})
                ouobj = ocorr.get("objects") or {}
                ocar_r, ocar_d = {}, {}
                if (ot["confirm_status"] or "skipped") == "pending" and ot["carried_json"]:
                    try:
                        car_j = json.loads(ot["carried_json"]) or {}
                        ocar_r = car_j.get("rooms") or {}
                        ocar_d = car_j.get("doors") or {}
                    except ValueError:
                        pass
            ouc_d_eff = dict(ouc_d)
            if otid == task_id:
                ouc_d_eff.pop(oid_raw, None)
            exc_for_series = {rid: {oid for s_, oid in pairs if s_ == osid} for rid, pairs in exc_all.items()}
            ev = evaluate_rules_for_analysis(
                [*existing_rules, cand], exc_for_series, oa, oorig, osid,
                file_name=ot["file_name"] or "", revision=int(ot["revision"] or 1), task_id=otid,
                uc_rooms=ouc_r, uobj=ouobj, car_rooms=ocar_r, uc_doors=ouc_d_eff, car_doors=ocar_d,
            )
            for it in ev["by_rule"].get(cand["rule_id"], {}).get("applied", []):
                if otid == task_id and it["door_object_id"] == oid_raw:
                    continue
                applied_all.append({
                    "is_source": False,
                    "kind": "door",
                    "task_id": it["task_id"],
                    "series_id": it["series_id"],
                    "file_name": it["file_name"],
                    "revision": it["revision"],
                    "view_id": it["view_id"],
                    "view_title": it["view_title"],
                    "object_id": it["door_object_id"],
                    "door_object_id": it["door_object_id"],
                    "room_object_id": it["door_object_id"],
                    "place": it["place"],
                    "label": f"{it['file_name']} · {it['place']}" if otid != task_id else it["place"],
                })
            for it in ev["by_rule"].get(cand["rule_id"], {}).get("not_applied", []):
                if otid == task_id and it["door_object_id"] == oid_raw:
                    continue
                not_applied_all.append({
                    "kind": "door",
                    "task_id": it["task_id"],
                    "series_id": it["series_id"],
                    "file_name": it["file_name"],
                    "revision": it["revision"],
                    "view_id": it["view_id"],
                    "view_title": it["view_title"],
                    "object_id": it["door_object_id"],
                    "door_object_id": it["door_object_id"],
                    "room_object_id": it["door_object_id"],
                    "place": it["place"],
                    "reason": it["reason"],
                })
            for cf in ev["conflicts"]:
                if any(x["rule_id"] == cand["rule_id"] for x in cf["rules"]):
                    conflicts_all.append(cf)
        total_n = len(applied_all)
        return {
            "kind": "door",
            "category": target,
            "target": target,
            "scope": scope,
            "scope_label": SCOPE_LABELS.get(scope, scope),
            "in_project": bool(project_id),
            "text": cand["text"],
            "conditions": cand["conditions"],
            "condition_texts": cand["condition_texts"],
            "source": cand["source"],
            "applied": applied_all,
            "not_applied": not_applied_all,
            "conflicts": conflicts_all,
            "counts": {
                "total": total_n,
                "other": max(0, total_n - 1),
                "in_drawing": sum(1 for it in applied_all if it["task_id"] == task_id),
                "not_applied": len(not_applied_all),
                "conflict": len(conflicts_all),
            },
        }

    room_oid = body.get("room_object_id") or body.get("object_id")
    category = normalize_rule_category(body.get("category"))
    t, latest_ver, analysis, orig_analysis, vw, pv, r, _, uc_rooms, uobj = _source_room_lookup(task_id, ver, room_oid)
    cand = _build_rule_candidate(t, series_id, project_id, latest_ver, vw, pv, r, category, scope, body.get("text"), uc_rooms, uobj)

    applied_all, not_applied_all, conflicts_all = [], [], []
    # 源房间作为第一项（"这处 …"）
    src_entry = {
        "is_source": True,
        "task_id": t["task_id"],
        "series_id": series_id,
        "file_name": t["file_name"] or "",
        "revision": int(t["revision"] or 1),
        "view_id": vw["view_id"],
        "view_title": vw["title"],
        "room_object_id": r["object_id"],
        "room_id": r["id"],
        "area_m2": r.get("area_m2"),
        "place": room_location_text(pv, r),
        "label": f"这处 · {room_location_text(pv, r)}",
    }
    applied_all.append(src_entry)

    for ot in tasks_in_scope:
        if ot["status"] != "done" or ot["purged"] or drawing_api.expired(ot):
            continue
        otid = ot["task_id"]
        osid = ot["series_id"] or otid
        if otid == task_id:
            oa, oorig = analysis, orig_analysis
            ouc, ouobj = uc_rooms, uobj
            ocar = {}
            if (t["confirm_status"] or "skipped") == "pending" and t["carried_json"]:
                try:
                    ocar = dict((json.loads(t["carried_json"]) or {}).get("rooms") or {})
                except ValueError:
                    ocar = {}
                ocar.pop(room_oid, None)
        else:
            with store._lock, store._conn() as c:
                lv = _latest_version_of_task(c, otid)
                lver = lv["version"] if lv else 0
                ocorr = json.loads(lv["corrections_json"] or "{}") if lv else {}
            oa, _ = drawing_api._analysis_for(otid, lver)
            oorig, _ = drawing_api._analysis_for(otid, None)
            if oa is None:
                continue
            ouc = ocorr.get("confirm", {}).get("rooms") or {}
            ouobj = ocorr.get("objects") or {}
            ocar = {}
            if (ot["confirm_status"] or "skipped") == "pending" and ot["carried_json"]:
                try:
                    ocar = (json.loads(ot["carried_json"]) or {}).get("rooms") or {}
                except ValueError:
                    ocar = {}
        # 跳过源房间本身（已作为 is_source=True 加入，避免硬排除/重复计数）
        ouc_eff = dict(ouc)
        if otid == task_id:
            ouc_eff.pop(room_oid, None)
        exc_for_series = {rid: {oid for s_, oid in pairs if s_ == osid} for rid, pairs in exc_all.items()}
        ev = evaluate_rules_for_analysis(
            [*existing_rules, cand], exc_for_series, oa, oorig, osid,
            file_name=ot["file_name"] or "", revision=int(ot["revision"] or 1), task_id=otid,
            uc_rooms=ouc_eff, uobj=ouobj, car_rooms=ocar,
        )
        for it in ev["by_rule"].get(cand["rule_id"], {}).get("applied", []):
            if otid == task_id and it["room_object_id"] == room_oid:
                continue
            applied_all.append({
                "is_source": False,
                "task_id": it["task_id"],
                "series_id": it["series_id"],
                "file_name": it["file_name"],
                "revision": it["revision"],
                "view_id": it["view_id"],
                "view_title": it["view_title"],
                "room_object_id": it["room_object_id"],
                "room_id": it["room_id"],
                "area_m2": it["area_m2"],
                "place": it["place"],
                "label": f"{it['file_name']} · {it['place']}" if otid != task_id else it["place"],
            })
        for it in ev["by_rule"].get(cand["rule_id"], {}).get("not_applied", []):
            if otid == task_id and it["room_object_id"] == room_oid:
                continue
            not_applied_all.append({
                "task_id": it["task_id"],
                "series_id": it["series_id"],
                "file_name": it["file_name"],
                "revision": it["revision"],
                "view_id": it["view_id"],
                "view_title": it["view_title"],
                "room_object_id": it["room_object_id"],
                "room_id": it["room_id"],
                "area_m2": it["area_m2"],
                "place": it["place"],
                "reason": it["reason"],
            })
        for cf in ev["conflicts"]:
            if any(x["rule_id"] == cand["rule_id"] for x in cf["rules"]):
                conflicts_all.append(cf)

    by_view_cnt = defaultdict(int)
    for it in applied_all:
        by_view_cnt[it["view_title"]] += 1
    total_n = len(applied_all)
    other_n = max(0, total_n - 1)
    in_drawing_n = sum(1 for it in applied_all if it["task_id"] == task_id)
    return {
        "category": category,
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "in_project": bool(project_id),         # 这份图纸的窗口在不在项目里（预览只在给口径时调用；第一条口径时前端也据此选范围）
        "text": cand["text"],
        "conditions": cand["conditions"],
        "condition_texts": cand["condition_texts"],
        "source": cand["source"],
        "applied": applied_all,
        "not_applied": not_applied_all,
        "conflicts": conflicts_all,
        "counts": {
            "total": total_n,
            "other": other_n,
            "in_drawing": in_drawing_n,
            "not_applied": len(not_applied_all),
            "conflict": len(conflicts_all),
        },
        "by_view": [{"view_title": k, "count": v} for k, v in by_view_cnt.items()],
    }


# ---------------- 检查结果摘要构造 ----------------
def _before_item_map(v0_res):
    from drawing.rules.common import SEVERITY
    by_oid, by_rid = {}, {}
    for r in (v0_res or {}).get("rules", []):
        if r["id"] not in ("R8", "R9", "R10", "R11", "R4", "R15", "R16"):
            continue
        is_room_rule = r["id"] in ("R8", "R9")
        for it in r.get("items", []):
            st_rank = SEVERITY.get(it.get("status"), 0)
            oid = it.get("object_id")
            if oid:
                prev = by_oid.get(oid)
                if prev is None or (is_room_rule and prev[0] not in ("R8", "R9")) or (
                    is_room_rule and prev[0] in ("R8", "R9") and st_rank > SEVERITY.get(prev[2].get("status"), 0)
                ):
                    by_oid[oid] = (r["id"], r["name"], it)
            did = it.get("door_id")
            if did:
                prev = by_oid.get(did)
                if prev is None or st_rank > SEVERITY.get(prev[2].get("status"), 0):
                    by_oid[did] = (r["id"], r["name"], it)
            rid = it.get("room_id")
            if rid:
                prev = by_rid.get(rid)
                if prev is None or (is_room_rule and prev[0] not in ("R8", "R9")) or (
                    is_room_rule and prev[0] in ("R8", "R9") and st_rank > SEVERITY.get(prev[2].get("status"), 0)
                ):
                    by_rid[rid] = (r["id"], r["name"], it)
    return by_oid, by_rid


def _after_item_map(res):
    from drawing.rules.common import SEVERITY
    by_oid, by_rid, by_door = {}, {}, {}
    for r in (res or {}).get("rules", []):
        if r["id"] in ("R8", "R9"):
            for it in r.get("items", []):
                st_rank = SEVERITY.get(it.get("status"), 0)
                oid = it.get("object_id")
                if oid and (oid not in by_oid or st_rank > SEVERITY.get(by_oid[oid].get("status"), 0)):
                    by_oid[oid] = it
                rid = it.get("room_id")
                if rid and (rid not in by_rid or st_rank > SEVERITY.get(by_rid[rid].get("status"), 0)):
                    by_rid[rid] = it
        elif r["id"] in ("R4", "R11", "R15", "R16"):
            for it in r.get("items", []):
                st_rank = SEVERITY.get(it.get("status"), 0)
                did = it.get("door_id") or (it.get("object_id") if r["id"] == "R4" else None)
                if did and (did not in by_door or st_rank > SEVERITY.get(by_door[did].get("status"), 0)):
                    by_door[did] = it
    return by_oid, by_rid, by_door


def undo_text_for(scope, applied_count):
    scope_target = "本项目的图纸" if scope == "project" else ("这份图纸" if scope == "series" else "这张平面")
    return f"这 {applied_count} 处恢复原判定，{scope_target}会重新检查，不计次数。"


def build_result_check_rules_summary(ev, v0_res, new_res, active_rules, orig_analysis=None, code=None):
    """构造 result['check_rules']（供前端画板 Ⓕ 展示分组与顶部提示条）；无口径套用与排除时不调用。"""
    before_oid, before_rid = _before_item_map(v0_res)
    after_oid, after_rid, after_door = _after_item_map(new_res)
    orig_rooms = _orig_room_map(orig_analysis) if orig_analysis else {}

    r10_after_status = {}
    for r_blk in (new_res or {}).get("rules") or []:
        if r_blk.get("id") == "R10":
            for x in r_blk.get("items") or []:
                if x.get("object_id") and x.get("status"):
                    r10_after_status[x["object_id"]] = x["status"]

    applied_out = []
    for it in ev["applied_items"]:
        if it.get("kind") == "waive":
            after_st = (
                r10_after_status.get(it.get("object_id")) or it.get("after_status") or "未发现问题"
                if it.get("target_rule_id") == "R10"
                else (it.get("after_status") or "未发现问题")
            )
            applied_out.append({
                **it,
                "before_status": it.get("before_status") or "问题",
                "after_status": after_st,
                "before_summary": it.get("before_summary") or "",
            })
            continue
        if it.get("kind") == "door":
            did = it.get("door_object_id") or it.get("object_id")
            b_entry = before_oid.get(did)
            if b_entry:
                b_rule_id, b_rule_name, b_it = b_entry
                b_st = b_it.get("status") or "需核对"
                b_sum = f"原：{b_st}（{b_rule_id} {b_rule_name}）"
            else:
                b_st = "不涉及"
                b_sum = "原：不涉及"
            a_it = after_door.get(did)
            a_st = a_it.get("status") if a_it else "不涉及"
            applied_out.append({**it, "before_status": b_st, "after_status": a_st, "before_summary": b_sum})
            continue
        oid, rid = it["room_object_id"], it.get("room_id")
        b_entry = before_oid.get(oid) or before_rid.get(rid)
        if b_entry:
            b_rule_id, b_rule_name, b_it = b_entry
            b_st = b_it.get("status") or "需核对"
            b_sum = f"原：{b_st}（{b_rule_id} {b_rule_name}）"
        elif (orig_rooms.get(oid) or {}).get("confidence") == "低":
            b_st = "需核对"
            b_sum = "原：需核对（类别不确定，未检查）"
        else:
            b_st = "不涉及"
            b_sum = "原：不涉及"
        a_it = after_oid.get(oid) or after_rid.get(rid)
        a_st = a_it.get("status") if a_it else "不涉及"
        applied_out.append({**it, "before_status": b_st, "after_status": a_st, "before_summary": b_sum})

    rules_meta = []
    by_rule = ev["by_rule"]
    need_project_stats = bool(code and any(ru["scope"] == "project" and ru.get("project_id") and by_rule.get(ru["rule_id"]) is not None for ru in active_rules))
    project_undo = {}
    if need_project_stats:
        proj_targets = []
        with store._lock, store._conn() as c:
            for ru in active_rules:
                if ru["scope"] == "project" and ru.get("project_id") and by_rule.get(ru["rule_id"]) is not None:
                    row = _rule_row_if_access(c, ru["rule_id"], code)
                    if row is not None:
                        proj_targets.append(ru)
            snap = _snapshot_rules_places_in_conn(c, code, proj_targets) if proj_targets else None
        if proj_targets:
            for ru in proj_targets:
                project_undo[ru["rule_id"]] = _compute_rule_places_from_snapshot(snap, ru, need_items=False)["stats"]["undo_text"]
    for ru in active_rules:
        st = by_rule.get(ru["rule_id"])
        if st is None:
            continue
        undo_txt = project_undo.get(ru["rule_id"]) or undo_text_for(ru["scope"], len(st["applied"]))
        rules_meta.append({
            "rule_id": ru["rule_id"],
            **({"kind": ru["kind"]} if ru.get("kind") in ("door", "waive") else {}),
            "category": ru["category"],
            "text": ru["text"],
            "scope": ru["scope"],
            "source_loc": (ru["source"] or {}).get("location_text") or "",
            "source_file": (ru["source"] or {}).get("file_name") or "",
            "source_revision": (ru["source"] or {}).get("revision") or 1,
            "source_date": (ru["source"] or {}).get("created_date") or "",
            "applied_count": len(st["applied"]),
            "not_applied_count": len(st["not_applied"]),
            "excluded_count": len(st["excluded"]),
            "undo_text": undo_txt,
        })

    return {
        "applied_count": len(applied_out),
        "not_applied_count": len(ev["not_applied_items"]),
        "excluded_count": len(ev["excluded_items"]),
        "conflict_count": len(ev["conflicts"]),
        "rules": rules_meta,
        "applied_items": applied_out,
        "not_applied_items": ev["not_applied_items"],
        "excluded_items": ev["excluded_items"],
        "conflicts": ev["conflicts"],
    }


def _evac_door_sig(analysis, door_map):
    """提取 door_map 中涉及疏散门（判定口径同 evacuation_ids）的条目及两侧，用于判断是否需重建或退回原识别。"""
    if not door_map or analysis is None:
        return {}
    from drawing.rules.corrections import evacuation_ids
    evac_rooms, evac_doors = evacuation_ids(analysis)
    out = {}
    for did, info in door_map.items():
        sides = list((info or {}).get("sides") or [])
        if did in evac_doors or any(s in evac_rooms for s in sides):
            out[did] = sides
    return out


def _build_rejudge_merged(last_corr, uobj, cfm, applied_map, door_applied_map, waive_applied_map=None):
    merged = {}
    if last_corr.get("premise"):
        merged["premise"] = dict(last_corr["premise"])
    if last_corr.get("building"):
        merged["building"] = dict(last_corr["building"])
    if uobj:
        merged["objects"] = uobj
    if cfm.get("rooms") or cfm.get("doors") or cfm.get("polygons"):
        merged["confirm"] = cfm
    if applied_map:
        merged["check_rules"] = applied_map
    if door_applied_map:
        merged["door_check_rules"] = door_applied_map
    if waive_applied_map:
        merged["waive_check_rules"] = waive_applied_map
    return merged


def _rejudge_single_task(task_id, code, version_kind=None, extra_confirm_rooms=None, raise_on_rebuild_fail=False):
    """按当前生效口径对已完成且非 pending 的图纸重新判定，生成新版本（不计 recheck_count、不计额度）。
    若本次门口径套用的门或原已重建的疏散门口径发生变化且涉及疏散门（同 evacuation_ids），走与 /confirm 相同的子进程重建流程。"""
    from drawing.revise import recheck as RC
    from drawing.rules import attach_clauses
    from drawing.rules.corrections import changes, confirm_to_overrides, confirm_with_door_rules, has_polygons, needs_rebuild
    from drawing.worker import judge
    from . import drawing_api

    t = drawing_api._task(task_id)
    if t is None or not members.task_access(t, code) or t["status"] != "done" or t["purged"] or drawing_api.expired(t):
        return None
    if t["whole_status"] in ("格式不支持", "读取不全"):
        return None
    if (t["confirm_status"] or "skipped") == "pending":
        return None

    with store._lock, store._conn() as c:
        _, series_id, project_id = _drawing_context(c, task_id, code)
        last = _latest_version_of_task(c, task_id)
        vs_rows = c.execute("SELECT kind FROM drawing_versions WHERE task_id=?", (task_id,)).fetchall()
        rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
        exc_map = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in rules], series_id=series_id)

    last_ver = last["version"] if last else 0
    ap = drawing_api._analysis_path_for(task_id, last_ver)
    if not ap.exists():
        return None
    text = ap.read_text(encoding="utf-8")
    analysis = json.loads(text)
    orig_ap = drawing_api._task_dir(task_id) / "analysis.json"
    orig_analysis = json.loads(orig_ap.read_text(encoding="utf-8")) if orig_ap.exists() and ap.name != "analysis.json" else analysis

    last_corr = json.loads(last["corrections_json"] or "{}") if last else {}
    cfm = copy.deepcopy(last_corr.get("confirm") or {})
    if extra_confirm_rooms:
        cfm.setdefault("rooms", {}).update(extra_confirm_rooms)
    uobj = dict(last_corr.get("objects") or {})
    uc_rooms = cfm.get("rooms") or {}
    uc_doors = cfm.get("doors") or {}

    prev_door_rules = last_corr.get("door_check_rules") or {}
    prev_evac_sig = _evac_door_sig(orig_analysis, prev_door_rules)
    base = json.loads(t["premise_json"] or "{}")
    prem_for_eval = last_corr.get("premise") or base
    build_for_eval = last_corr.get("building") or {}
    # 若上一版仅因门口径重建过（用户自身确认无边界修改且不涉及疏散），以 orig_analysis 重算可避免旧门口径残留影响恢复/撤销
    eval_base = orig_analysis if (prev_evac_sig and ap.name != "analysis.json" and not has_polygons(cfm) and not needs_rebuild(orig_analysis, cfm)) else analysis
    ev = evaluate_rules_for_analysis(
        rules, exc_map, eval_base, orig_analysis, series_id,
        file_name=t["file_name"] or "", revision=int(t["revision"] or 1), task_id=task_id,
        uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
        premise_dict=prem_for_eval, building_dict=build_for_eval,
    )
    applied_map = ev["applied_map"]
    door_applied_map = ev.get("door_applied_map") or {}
    waive_applied_map = ev.get("waive_applied_map") or {}
    cur_evac_sig = _evac_door_sig(orig_analysis, door_applied_map)

    by_map = copy.deepcopy(last_corr.get("confirm_by") or {})          # 阶段 5 任务 ②：重新判定沿用上一版的确认人
    if extra_confirm_rooms:        # 给口径时顺带确认的源房间：算给出口径的人确认的；这间房已被别人按同一结论确认过的，保留原来的人
        prev_rooms = (last_corr.get("confirm") or {}).get("rooms") or {}
        for oid, rec in extra_confirm_rooms.items():
            old = prev_rooms.get(oid)
            if old and old.get("category") == rec.get("category") and oid in (by_map.get("rooms") or {}):
                continue
            by_map.setdefault("rooms", {})[oid] = code

    merged = _build_rejudge_merged(last_corr, uobj, cfm, applied_map, door_applied_map, waive_applied_map=waive_applied_map)
    version = last_ver + 1
    new_digest = None
    work = drawing_api._task_dir(task_id)

    need_door_rb = bool(cur_evac_sig) and (cur_evac_sig != prev_evac_sig or ap.name == "analysis.json")
    need_revert_rb = bool(prev_evac_sig) and not cur_evac_sig and ap.name != "analysis.json" and needs_rebuild(orig_analysis, cfm)

    if need_door_rb or need_revert_rb:
        dwg_path = work / "input.dwg"
        if not dwg_path.exists():
            if raise_on_rebuild_fail:
                raise drawing_api.RecheckError(410, "expired", f"{drawing_api.files_gone_reason(subject='原 DWG 图纸文件', tail='或不存在')}，不能重建疏散模型")
            return None
        eff_cfm = confirm_with_door_rules(cfm, door_applied_map)
        overrides = confirm_to_overrides(orig_analysis, eff_cfm)
        out_tmp = work / f"rebuild_rule_v{version}.json"
        a_tmp = work / f"analysis_v{version}.json.tmp"
        a_final = work / f"analysis_v{version}.json"
        use_ai = bool(t["plan_ai"]) and drawing_api.plan_ai_enabled()
        tmo = drawing_api.timeout_s() + (drawing_api.plan_ai_timeout_s() if use_ai else 0)
        rb = drawing_api.run_rebuild_in_child(dwg_path, base, overrides, merged, out_tmp, a_tmp, tmo, plan_ai=use_ai)
        out_tmp.unlink(missing_ok=True)
        if not rb.get("ok") or not a_tmp.exists():
            a_tmp.unlink(missing_ok=True)
            if raise_on_rebuild_fail:
                raise drawing_api.RecheckError(504, "rebuild_failed", rb.get("error") or "按核对口径重建平面与疏散模型失败，请稍后重试")
            return None
        a_tmp.replace(a_final)
        text = a_final.read_text(encoding="utf-8")
        analysis = json.loads(text)
        new_digest = RC.dumps(RC.digest(analysis))
        ev = evaluate_rules_for_analysis(
            rules, exc_map, analysis, orig_analysis, series_id,
            file_name=t["file_name"] or "", revision=int(t["revision"] or 1), task_id=task_id,
            uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
            premise_dict=prem_for_eval, building_dict=build_for_eval,
        )
        applied_map = ev["applied_map"]
        door_applied_map = ev.get("door_applied_map") or {}
        waive_applied_map = ev.get("waive_applied_map") or {}
        merged = _build_rejudge_merged(last_corr, uobj, cfm, applied_map, door_applied_map, waive_applied_map=waive_applied_map)
        res = attach_clauses(judge(text, base, merged)[0])
    elif prev_evac_sig and not cur_evac_sig and ap.name != "analysis.json":
        # 之前仅因疏散门口径重建、现在已全部撤销/暂停/排除且用户确认不涉疏散：直接退回 version 0 识别明细
        text = orig_ap.read_text(encoding="utf-8")
        analysis = orig_analysis
        new_digest = RC.dumps(RC.digest(analysis))
        res = attach_clauses(judge(text, base, merged)[0])
    else:
        res = attach_clauses(judge(text, base, merged)[0])
        if ap.name != "analysis.json":
            (work / f"analysis_v{version}.json").write_text(text, encoding="utf-8")

    res = drawing_api.explain_result(res, t, later=True)

    if version_kind is None:
        rule_n = sum(1 for r in vs_rows if str(r["kind"] or "").startswith("核对口径")) + 1
        version_kind = f"核对口径（第 {rule_n} 次）"

    chg = changes(analysis, merged, base)
    v0_res = drawing_api._version_result(task_id, 0) or res
    cdiff = drawing_api._confirm_diff(v0_res, res)
    res.update(version=version, version_kind=version_kind, corrections=chg, confirm_diff=cdiff)
    if applied_map or door_applied_map or waive_applied_map or ev["not_applied_items"] or ev["excluded_items"] or ev["conflicts"]:
        active_in_scope = [ru for ru in rules if ru["status"] == "active" and _rule_in_scope(ru, series_id)]
        res["check_rules"] = build_result_check_rules_summary(ev, v0_res, res, active_in_scope, orig_analysis=orig_analysis, code=code)

    prev = drawing_api._version_result(task_id, last_ver) if last else None
    if t["parent_task_id"]:
        res["recheck"] = drawing_api._compare_with_parent(t, res, new_digest or t["digest_json"], t["whole_status"])
    elif (prev or {}).get("recheck"):
        res["recheck"] = prev["recheck"]

    later = drawing_api._explain_generating(res) and drawing_api._explain_reserve(task_id, version)
    stored = {**merged, "confirm_by": by_map} if (by_map and merged.get("confirm")) else merged
    drawing_api._save_version(task_id, version, version_kind, res, stored, chg, project_info=drawing_api._current_project_info(t), actor=code)
    drawing_api._reset_changed_feedback(task_id, prev, res, version)
    if (res.get("recheck") or {}).get("available"):
        drawing_api._auto_feedback(t["parent_task_id"], res["recheck"])

    upd = {
        "overall": res.get("overall") or "",
        "summary_json": json.dumps(res.get("summary", {}), ensure_ascii=False),
        "item_counts_json": json.dumps(drawing_api.item_counts(res), ensure_ascii=False),
    }
    if new_digest is not None:
        upd["digest_json"] = new_digest
    if extra_confirm_rooms:
        upd["confirm_json"] = json.dumps(cfm, ensure_ascii=False)
        upd["confirm_meta_json"] = json.dumps(drawing_api._build_confirm_meta(analysis, cfm), ensure_ascii=False)
    drawing_api._update(task_id, **upd)
    if later:
        drawing_api._explain_later(task_id, version, t)
    return {"task_id": task_id, "file_name": t["file_name"], "revision": int(t["revision"] or 1), "version": version}


def _rejudge_other_tasks(code, project_id, scope, source_task_id=None, only_series_id=None):
    """对范围内其他图纸系列的最新一版重新判定；正在排队/检查中或待确认的跳过并列出。"""
    from . import drawing_api
    affected, skipped = [], []
    if scope != "project" and not only_series_id:
        return affected, skipped
    with store._lock, store._conn() as c:
        if only_series_id:
            latest = c.execute(
                "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? "
                "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
                (only_series_id,),
            ).fetchall()
            targets = [x for x in latest if members.task_access_in_conn(c, x, code)]
        elif project_id:
            targets = _project_latest_series_tasks(c, code, project_id)
        else:
            targets = []

    for ot in targets:
        otid = ot["task_id"]
        if source_task_id and otid == source_task_id:
            continue
        if ot["status"] in ("queued", "running"):
            skipped.append({"task_id": otid, "file_name": ot["file_name"], "reason": "正在检查或排队中，已跳过"})
            continue
        if ot["status"] != "done" or ot["purged"] or drawing_api.expired(ot):
            continue
        if ot["whole_status"] in ("格式不支持", "读取不全"):
            skipped.append({"task_id": otid, "file_name": ot["file_name"], "reason": f"整图检查为“{ot['whole_status']}”，已跳过"})
            continue
        if (ot["confirm_status"] or "skipped") == "pending":
            skipped.append({"task_id": otid, "file_name": ot["file_name"], "reason": "等待确认功能格局，已记录口径，确认或跳过时将自动套用"})
            continue
        done_info = _rejudge_single_task(otid, code)
        if done_info:
            affected.append(done_info)
    return affected, skipped


# ---------------- 保存与管理接口 ----------------
def _insert_rule_in_conn(c, code, rule):
    if rule["project_id"]:
        cnt = c.execute(
            "SELECT COUNT(*) AS n FROM check_rules WHERE project_id=?",
            (rule["project_id"],),
        ).fetchone()["n"]
    else:
        cnt = c.execute(
            "SELECT COUNT(*) AS n FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=?",
            (code, rule["source_series_id"]),
        ).fetchone()["n"]
    if cnt >= PROJECT_RULE_LIMIT:
        raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
    c.execute(
        "INSERT INTO check_rules(rule_id, code, project_id, source_series_id, kind, category, text, "
        "conditions_json, scope, source_json, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            rule["rule_id"], code, rule["project_id"], rule["source_series_id"],
            rule.get("kind") or "room", rule["category"], rule["text"],
            json.dumps(rule["conditions"], ensure_ascii=False),
            rule["scope"],
            json.dumps(rule["source"], ensure_ascii=False),
            "active", rule["created_at"], rule["updated_at"],
        ),
    )


def create_check_rule(task_id, code, body):
    """审查结果页 Ⓔ / 检查项卡片单独保存核对口径并立即套用（生成新判定版本，不计重新检查次数与额度）。"""
    from . import drawing_api
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    if body.get("kind") == "waive":
        with store._lock, store._conn() as c:
            t_row, series_id, project_id = _drawing_context(c, task_id, code)
            scope = normalize_scope(body.get("scope") or ("project" if project_id else "series"), in_project=bool(project_id))
            tasks_in_scope = _scope_tasks(c, code, t_row, series_id, project_id, scope)
            existing_rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
            exc_all = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in existing_rules])
        if (t_row["confirm_status"] or "skipped") == "pending":
            raise CheckRuleError(409, "confirm_pending", "图纸尚未完成功能格局确认，请在确认页勾选保存或先跳过确认")
        st = collab.stale_task(task_id, body.get("base_version"))
        if st:
            raise CheckRuleError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_version=st["latest_version"])
        ver = body.get("version")
        rule_id_raw = body.get("rule_id") or body.get("category")
        item_oid = body.get("object_id") or body.get("item_object_id") or body.get("door_object_id") or body.get("room_object_id")
        latest_ver, analysis, orig_analysis, base_res, target_info, src_status = _lookup_waive_in_analysis(
            t_row, code, existing_rules, rule_id_raw, item_oid, ver=ver,
        )
        cand = _build_waive_rule_candidate(t_row, series_id, project_id, latest_ver, target_info, scope, body.get("text"))
        pv = _preview_waive_scope(
            task_id, code, t_row, series_id, project_id, scope, tasks_in_scope,
            existing_rules, exc_all, cand, target_info, src_status, analysis, orig_analysis, base_res,
        )
        if pv["fail_count"] > 0 and not body.get("confirm_fail"):
            warn_msg = pv.get("fail_warning") or f"将把 {pv['fail_count']} 处强制性条文问题改为未发现问题"
            raise CheckRuleError(
                422, "confirm_fail_required",
                f"{warn_msg}，请勾选确认后再保存",
                fail_count=pv["fail_count"],
            )
        with store._lock, store._conn() as c:
            _insert_rule_in_conn(c, code, cand)
        _record_rule_event(cand, code, "rule_create", "给出核对口径", {"task_id": task_id, "file_name": t_row["file_name"]})
        _rejudge_single_task(task_id, code)
        affected, skipped = _rejudge_other_tasks(code, project_id, scope, source_task_id=task_id)
        payload = drawing_api.task_payload(task_id, code)
        return {
            **payload,
            "rule": rule_with_stats(cand["rule_id"], code),
            "affected_tasks": affected,
            "skipped_tasks": skipped,
        }
    room_oid = body.get("room_object_id") or body.get("object_id")
    if body.get("kind") == "door" or body.get("door_object_id") or (isinstance(room_oid, str) and room_oid.startswith("door-")):
        raise CheckRuleError(422, "invalid_rule", "门的核对口径只能在确认功能格局页给出")
    category = normalize_rule_category(body.get("category"))
    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        scope = normalize_scope(body.get("scope") or ("project" if project_id else "series"), in_project=bool(project_id))
    if (t_row["confirm_status"] or "skipped") == "pending":
        raise CheckRuleError(409, "confirm_pending", "图纸尚未完成功能格局确认，请在确认页勾选保存或先跳过确认")
    st = collab.stale_task(task_id, body.get("base_version"))        # 阶段 5 任务 ②：冲突检查（没带 base_version 照旧）
    if st:
        raise CheckRuleError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_version=st["latest_version"])

    ver = body.get("version")
    t, latest_ver, analysis, orig_analysis, vw, pv, r, orig_r, uc_rooms, uobj = _source_room_lookup(task_id, ver, room_oid)
    cand = _build_rule_candidate(t, series_id, project_id, latest_ver, vw, pv, r, category, scope, body.get("text"), uc_rooms, uobj)

    # 源房间本身如果被硬排除，仍需按用户结论确认该源房间
    extra_confirm = None
    nb_map = _view_neighbors(pv, uc_rooms=uc_rooms, uobj=uobj)
    st, _ = _match_room_against_rule(pv, r, orig_r, cand, nb_map, uc_rooms, uobj, {}, set())
    if st != "matched":
        extra_confirm = {room_oid: {"confirm": True, "category": category}}

    with store._lock, store._conn() as c:
        _insert_rule_in_conn(c, code, cand)
    _record_rule_event(cand, code, "rule_create", "给出核对口径", {"task_id": task_id, "file_name": t_row["file_name"]})

    _rejudge_single_task(task_id, code, extra_confirm_rooms=extra_confirm)
    affected, skipped = _rejudge_other_tasks(code, project_id, scope, source_task_id=task_id)
    payload = drawing_api.task_payload(task_id, code)
    return {
        **payload,
        "rule": rule_with_stats(cand["rule_id"], code),
        "affected_tasks": affected,
        "skipped_tasks": skipped,
    }


def validate_and_prepare_confirm_rules(task_id, code, raw_rules, analysis, orig_analysis, new_cfm, pending_polygons=None):
    """校验随 POST /confirm 一起提交的 rules（第 48 条 B），不写库，返回待保存的规则对象列表。"""
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise CheckRuleError(422, "invalid_rule", "rules 必须为数组")
    if not raw_rules:
        return []

    from . import drawing_api
    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        if project_id:
            existing_cnt = c.execute(
                "SELECT COUNT(*) AS n FROM check_rules WHERE project_id=?",
                (project_id,),
            ).fetchone()["n"]
        else:
            existing_cnt = c.execute(
                "SELECT COUNT(*) AS n FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=?",
                (code, series_id),
            ).fetchone()["n"]
        lv = _latest_version_of_task(c, task_id)
        latest_ver = lv["version"] if lv else 0
        uobj = (json.loads(lv["corrections_json"] or "{}") if lv else {}).get("objects") or {}

    if existing_cnt + len(raw_rules) > PROJECT_RULE_LIMIT:
        raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")

    uc_rooms = new_cfm.get("rooms") or {}
    uc_doors = new_cfm.get("doors") or {}
    room_entries, door_entries = [], []
    seen_oids = set()
    errors = []

    def collect(kind, oid, exc):
        vid = None
        label = None
        for view in _unique_plan_views(analysis):
            pv = view["plan_view"]
            objects = pv.get("rooms" if kind == "room" else "doors", [])
            target = next((obj for obj in objects if obj.get("object_id" if kind == "room" else "id") == oid), None)
            if target is not None:
                vid = view["view_id"]
                by_room = {key: r for r in pv.get("rooms", []) for key in (r.get("id"), r.get("object_id")) if key}

                def room_label(ref):
                    if ref in SPECIAL_DOOR_SIDES:
                        return "阳台 / 平台" if ref == "阳台/平台" else ref
                    room = by_room.get(ref) or {}
                    confirmed = uc_rooms.get(room.get("object_id")) or {}
                    name = confirmed.get("name") or room.get("name") or confirmed.get("category") or room.get("category") or "未识别房间"
                    return f"{room['unit']} · {name}" if room.get("unit") else name

                if kind == "door":
                    sides = (uc_doors.get(oid) or {}).get("sides") or [side.get("room") for side in target.get("sides", [])]
                    a, b = (list(sides) + [None, None])[:2]
                    place = f"{room_label(a)} ↔ {room_label(b)} 的门"
                else:
                    place = room_label(oid)
                label = f"{view['title']} · {place}"
                break
        errors.append({"kind": kind, "object_id": oid, "view_id": vid, "message": exc.message, **({"label": label} if label else {})})

    allowed_fields = {"kind", "object_id", "room_object_id", "door_object_id", "category", "scope", "text", "name"}
    for entry in raw_rules:
        if not isinstance(entry, dict):
            raise CheckRuleError(422, "invalid_rule", "每条核对口径须为对象")
        oid = entry.get("door_object_id") or entry.get("room_object_id") or entry.get("object_id")
        is_door = (entry.get("kind") == "door") or bool(entry.get("door_object_id")) or (isinstance(oid, str) and oid.startswith("door-"))
        bad = set(entry) - allowed_fields
        if bad:
            collect("door" if is_door else "room", oid, CheckRuleError(422, "invalid_rule", f"核对口径包含不支持的字段：{'、'.join(sorted(bad))}"))
            continue
        if oid in seen_oids:
            collect("door" if is_door else "room", oid, CheckRuleError(422, "invalid_rule", f"{'门' if is_door else '房间'} {oid} 重复出现在 rules 中"))
            continue
        seen_oids.add(oid)
        if is_door:
            door_entries.append((oid, entry))
        else:
            room_entries.append((oid, entry))

    prepared = []
    for room_oid, entry in room_entries:
        try:
            category = normalize_rule_category(entry.get("category"))
            scope = normalize_scope(entry.get("scope") or ("project" if project_id else "series"), in_project=bool(project_id))
            if room_oid in uc_rooms and _norm_cat(uc_rooms[room_oid].get("category")) != category:
                raise CheckRuleError(422, "invalid_rule", f"房间 {room_oid} 的确认类别与核对口径类别不一致")
            vw, pv, r, _ = _lookup_room_in_analysis(
                analysis, orig_analysis, room_oid, confirm_data=new_cfm, pending_polygons=pending_polygons
            )
            # 注意：条件按源房间特征生成（若确认页已修改边界会上面拦截；类别用用户给出的 category）
            cand = _build_rule_candidate(t_row, series_id, project_id, latest_ver, vw, pv, r, category, scope, entry.get("text"), uc_rooms, uobj)
            name = entry.get("name")
            if name is not None:
                if not isinstance(name, str) or len(name.strip()) > 40:
                    raise CheckRuleError(422, "invalid_rule", "房间名称须为不超过 40 字的文字")
                if name.strip():
                    cand["name"] = cand["source"]["name"] = name.strip()
            prepared.append(cand)
        except CheckRuleError as exc:
            collect("room", room_oid, exc)

    if door_entries:
        ev_r, _ = evaluate_active_for_task(task_id, code, analysis, orig_analysis, uc_rooms=uc_rooms, uobj=uobj, extra_rules=prepared)
        room_applied_map = (ev_r or {}).get("applied_map") or {}
        for door_oid, entry in door_entries:
            try:
                scope = normalize_scope(entry.get("scope") or ("project" if project_id else "series"), in_project=bool(project_id))
                cd = uc_doors.get(door_oid)
                if not cd or not cd.get("sides"):
                    raise CheckRuleError(422, "invalid_rule", f"门 {door_oid} 须同时提交两侧确认才能记为核对口径")
                vw, pv, d, orig_d, target, cond, info = _lookup_door_in_analysis(
                    analysis, orig_analysis, door_oid, confirm_data=new_cfm, pending_polygons=pending_polygons,
                    uc_rooms=uc_rooms, uobj=uobj, room_applied_map=room_applied_map,
                    confirmed_sides=cd["sides"], raw_target=entry.get("category"),
                )
                cand = _build_door_rule_candidate(t_row, series_id, project_id, latest_ver, vw, pv, d, orig_d, target, cond, info, scope, entry.get("text"))
                prepared.append(cand)
            except CheckRuleError as exc:
                collect("door", door_oid, exc)
    if errors:
        raise CheckRuleError(422, "invalid_rule", f"有 {len(errors)} 处核对口径不能保存", errors=errors)
    return prepared


def validate_and_prepare_confirm_exclusions(raw_excludes):
    """校验随 POST /confirm 一起提交的 exclude_rules，返回 [(rule_id_or_None, room_oid), ...]。"""
    if raw_excludes is None:
        return []
    if not isinstance(raw_excludes, list):
        raise CheckRuleError(422, "invalid_rule", "exclude_rules 必须为数组")
    out = []
    for entry in raw_excludes:
        if isinstance(entry, str):
            oid = entry.strip()
            if not oid:
                raise CheckRuleError(422, "invalid_rule", "exclude_rules 中的房间编号不能为空")
            out.append((None, oid))
        elif isinstance(entry, dict):
            bad = set(entry) - {"rule_id", "object_id", "room_object_id"}
            if bad:
                raise CheckRuleError(422, "invalid_rule", f"exclude_rules 包含不支持的字段：{'、'.join(sorted(bad))}")
            oid = (entry.get("room_object_id") or entry.get("object_id") or "").strip()
            if not oid:
                raise CheckRuleError(422, "invalid_rule", "exclude_rules 每项须带 object_id")
            rid = (entry.get("rule_id") or "").strip() or None
            out.append((rid, oid))
        else:
            raise CheckRuleError(422, "invalid_rule", "exclude_rules 每项须为对象或房间编号字符串")
    return out


def save_rules_batch_in_conn(c, code, rules):
    for ru in rules:
        _insert_rule_in_conn(c, code, ru)


def save_exclusions_batch_in_conn(c, code, series_id, pairs, active_rule_ids=None, now=None):
    if not pairs:
        return
    now = time.time() if now is None else now
    for rid, oid in pairs:
        target_rids = [rid] if rid else list(active_rule_ids or [])
        for trid in target_rids:
            c.execute(
                "INSERT OR IGNORE INTO check_rule_exclusions(rule_id, code, series_id, room_object_id, created_at) "
                "VALUES (?,?,?,?,?)",
                (trid, code, series_id, oid, now),
            )


def rejudge_other_tasks_for_rules(code, rules, source_task_id=None):
    """提交确认保存多条口径后，对范围内其他图纸重新判定（合并去重）。"""
    proj_rules = [ru for ru in rules if ru.get("scope") == "project" and ru.get("project_id")]
    if not proj_rules:
        return [], []
    return _rejudge_other_tasks(code, proj_rules[0]["project_id"], "project", source_task_id=source_task_id)


def room_layout_why(rule_info):
    loc = (rule_info or {}).get("source_loc") or ""
    txt = (rule_info or {}).get("text") or ""
    if loc and txt:
        return f"按你在「{loc}」的核对口径：{txt}"
    if loc:
        return f"按你在「{loc}」的核对口径"
    return f"按你的核对口径：{txt}" if txt else "按你的核对口径"


def door_layout_why(rule_info):
    loc = (rule_info or {}).get("source_loc") or ""
    txt = (rule_info or {}).get("text") or ""
    if loc and txt:
        return f"门两侧按你在「{loc}」的核对口径：{txt}"
    if loc:
        return f"门两侧按你在「{loc}」的核对口径"
    return f"门两侧按你的核对口径：{txt}" if txt else "门两侧按你的核对口径"


def evaluate_active_for_task(
    task_id, code, analysis, orig_analysis,
    uc_rooms=None, uobj=None, car_rooms=None,
    uc_doors=None, car_doors=None,
    extra_rules=None, extra_exclusions=None,
    premise_dict=None, building_dict=None,
):
    """在指定图纸任务上评估全部有效口径（含可选的待提交规则与待排除对象）。
    返回 (ev_dict, active_rules_in_scope)；若没有任何生效口径，返回 (None, [])。"""
    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
        if extra_rules:
            rules.extend(extra_rules)
        active = [ru for ru in rules if ru["status"] == "active" and _rule_in_scope(ru, series_id)]
        if not active:
            return None, []
        exc_map = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in active], series_id=series_id)
    if extra_exclusions:
        for item_ex in extra_exclusions:
            if isinstance(item_ex, tuple):
                rid, oid = item_ex
                if rid:
                    exc_map[rid].add(oid)
                else:
                    for ru in active:
                        exc_map[ru["rule_id"]].add(oid)
            else:
                for ru in active:
                    exc_map[ru["rule_id"]].add(item_ex)
    prem = premise_dict if premise_dict is not None else json.loads(t_row["premise_json"] or "{}")
    ev = evaluate_rules_for_analysis(
        active, exc_map, analysis, orig_analysis, series_id,
        file_name=t_row["file_name"] or "", revision=int(t_row["revision"] or 1), task_id=task_id,
        uc_rooms=uc_rooms, uobj=uobj, car_rooms=car_rooms, uc_doors=uc_doors, car_doors=car_doors,
        premise_dict=prem, building_dict=building_dict,
    )
    return ev, active


def record_exclusions_in_conn(c, code, series_id, rule_ids, room_oids, now=None):
    if not rule_ids or not room_oids:
        return
    now = time.time() if now is None else now
    for rid in rule_ids:
        for oid in room_oids:
            c.execute(
                "INSERT OR IGNORE INTO check_rule_exclusions(rule_id, code, series_id, room_object_id, created_at) "
                "VALUES (?,?,?,?,?)",
                (rid, code, series_id, oid, now),
            )


def apply_on_skip(task_id, code):
    """跳过确认功能格局（第 45 条 A）：若有生效口径命中（或有未套用/冲突），
    保留 version 0 为原始识别，另生成“核对口径（第 1 次）”判定版本。无口径时返回 None（逐字节不变）。"""
    from . import drawing_api
    t = drawing_api._task(task_id)
    if t is None or not members.task_access(t, code) or t["status"] != "done" or t["purged"] or drawing_api.expired(t):
        return None
    if t["whole_status"] in ("格式不支持", "读取不全"):
        return None
    with store._lock, store._conn() as c:
        _, series_id, project_id = _drawing_context(c, task_id, code)
        rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
        active = [ru for ru in rules if ru["status"] == "active" and _rule_in_scope(ru, series_id)]
        if not active:
            return None
        exc_map = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in active], series_id=series_id)
    analysis, _ = drawing_api._analysis_for(task_id, None)
    if analysis is None:
        return None
    ev = evaluate_rules_for_analysis(
        active, exc_map, analysis, analysis, series_id,
        file_name=t["file_name"] or "", revision=int(t["revision"] or 1), task_id=task_id,
        premise_dict=json.loads(t["premise_json"] or "{}"),
    )
    if not (ev["applied_map"] or ev.get("door_applied_map") or ev.get("waive_applied_map") or ev["not_applied_items"] or ev["excluded_items"] or ev["conflicts"]):
        return None
    return _rejudge_single_task(task_id, code, raise_on_rebuild_fail=True)


PLACES_STATS_CACHE_MAX_ENTRIES = 256
PLACES_STATS_CACHE_MAX_BYTES = 4 * 1024 * 1024     # 仅统计摘要（计数 + 按平面分布），256 条常驻约 1–2 MB
PLACES_ITEMS_CACHE_MAX_ENTRIES = 32
PLACES_ITEMS_CACHE_MAX_BYTES = 16 * 1024 * 1024    # 完整位置清单（供 /places 使用），上限 16 MB；两级合计远低于 50 MB

_PLACES_CACHE_LOCK = threading.Lock()
_PLACES_STATS_CACHE = OrderedDict()                # cache_key -> (stats_by_rule, est_bytes)
_PLACES_STATS_BYTES = 0
_PLACES_ITEMS_CACHE = OrderedDict()                # cache_key -> (slim_ev, est_bytes)
_PLACES_ITEMS_BYTES = 0
_PLACES_INFLIGHT = {}                              # cache_key -> threading.Event
_PLACES_CACHE_STATS = {"hits": 0, "misses": 0, "evictions": 0}

_TASK_SNAP_COLS = (
    "task_id", "series_id", "status", "purged", "files_purged",
    "file_name", "revision", "confirm_status", "carried_json", "premise_json",
)


def clear_places_cache():
    """清空套用位置统计缓存（测试或手工重置用）。"""
    global _PLACES_STATS_BYTES, _PLACES_ITEMS_BYTES
    with _PLACES_CACHE_LOCK:
        _PLACES_STATS_CACHE.clear()
        _PLACES_STATS_BYTES = 0
        _PLACES_ITEMS_CACHE.clear()
        _PLACES_ITEMS_BYTES = 0
        _PLACES_CACHE_STATS["hits"] = 0
        _PLACES_CACHE_STATS["misses"] = 0
        _PLACES_CACHE_STATS["evictions"] = 0


def places_cache_stats():
    """返回套用位置统计缓存的当前状态快照。"""
    with _PLACES_CACHE_LOCK:
        return {
            "entries": len(_PLACES_STATS_CACHE),
            "items_entries": len(_PLACES_ITEMS_CACHE),
            "stats_est_bytes": _PLACES_STATS_BYTES,
            "items_est_bytes": _PLACES_ITEMS_BYTES,
            "est_bytes": _PLACES_STATS_BYTES + _PLACES_ITEMS_BYTES,
            "max_entries": PLACES_STATS_CACHE_MAX_ENTRIES,
            "max_items_entries": PLACES_ITEMS_CACHE_MAX_ENTRIES,
            "max_bytes": PLACES_STATS_CACHE_MAX_BYTES + PLACES_ITEMS_CACHE_MAX_BYTES,
            "hits": _PLACES_CACHE_STATS["hits"],
            "misses": _PLACES_CACHE_STATS["misses"],
            "evictions": _PLACES_CACHE_STATS["evictions"],
        }


def _estimate_obj_bytes(obj):
    """估算缓存条目的 Python 内存占用（字节），用于限制常驻内存上限。"""
    seen = set()
    stack = [obj]
    total = 0
    while stack:
        cur = stack.pop()
        oid = id(cur)
        if oid in seen:
            continue
        seen.add(oid)
        total += sys.getsizeof(cur)
        if isinstance(cur, dict):
            for k, v in cur.items():
                stack.append(k)
                stack.append(v)
        elif isinstance(cur, (list, tuple, set, frozenset)):
            stack.extend(cur)
    return total


def _lru_put_locked(cache, cur_bytes, cache_key, value, est_bytes, max_entries, max_bytes):
    if est_bytes > max_bytes or max_entries <= 0:
        return cur_bytes
    old = cache.pop(cache_key, None)
    if old is not None:
        cur_bytes -= old[1]
    while cache and (len(cache) >= max_entries or cur_bytes + est_bytes > max_bytes):
        _, (_, evicted_bytes) = cache.popitem(last=False)
        cur_bytes -= evicted_bytes
        _PLACES_CACHE_STATS["evictions"] += 1
    cache[cache_key] = (value, est_bytes)
    cur_bytes += est_bytes
    return cur_bytes


def _places_cache_put(cache_key, stats_by_rule, stats_bytes, slim_ev=None, items_bytes=0):
    """写入两级 LRU 缓存（统计摘要 + 位置明细），按条目数与估算字节数双上限淘汰最久未用条目。"""
    global _PLACES_STATS_BYTES, _PLACES_ITEMS_BYTES
    with _PLACES_CACHE_LOCK:
        _PLACES_STATS_BYTES = _lru_put_locked(
            _PLACES_STATS_CACHE, _PLACES_STATS_BYTES, cache_key, stats_by_rule, stats_bytes,
            PLACES_STATS_CACHE_MAX_ENTRIES, PLACES_STATS_CACHE_MAX_BYTES,
        )
        if slim_ev is not None:
            _PLACES_ITEMS_BYTES = _lru_put_locked(
                _PLACES_ITEMS_CACHE, _PLACES_ITEMS_BYTES, cache_key, slim_ev, items_bytes,
                PLACES_ITEMS_CACHE_MAX_ENTRIES, PLACES_ITEMS_CACHE_MAX_BYTES,
            )


def _summarize_task_eval_stats(ev):
    """从单份图纸的评估结果提取每条口径的紧凑统计（计数 + 保序平面分布），供统计类接口以极低内存复用。"""
    conflict_counts = defaultdict(int)
    for cf in ev["conflicts"]:
        for crid in {x["rule_id"] for x in cf["rules"]}:
            conflict_counts[crid] += 1
    out = {}
    for rid, st in ev["by_rule"].items():
        bv = {}
        for it in st["applied"]:
            vt = it["view_title"]
            bv[vt] = bv.get(vt, 0) + 1
        out[rid] = (
            len(st["applied"]),
            len(st["not_applied"]),
            len(st["excluded"]),
            conflict_counts.get(rid, 0),
            tuple(bv.items()),
        )
    for rid, ccnt in conflict_counts.items():
        if rid not in out:
            out[rid] = (0, 0, 0, ccnt, ())
    return out


def _task_row_to_snap_dict(row):
    keys = set(row.keys())
    return {k: (row[k] if k in keys else None) for k in _TASK_SNAP_COLS}


def _file_stat_sig(path):
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), None, None)


def _build_task_eval_cache_key(ot, lver, lv_corr_json, ap, orig_ap, active_rules, exc_for_series):
    """按库路径、任务元数据、最新版本/确认/修正、磁盘读图明细指纹、全部生效口径内容及单处排除构造确定性缓存键。"""
    payload = {
        "osid": ot["series_id"] or ot["task_id"],
        "file_name": ot["file_name"] or "",
        "revision": int(ot["revision"] or 1),
        "confirm_status": ot["confirm_status"] or "skipped",
        "carried_json": ot["carried_json"] or "",
        "premise_json": ot["premise_json"] or "",
        "lver": lver,
        "corr_json": lv_corr_json or "",
        "ap": _file_stat_sig(ap),
        "orig_ap": _file_stat_sig(orig_ap),
        "rules": [
            [
                ru["rule_id"],
                ru.get("project_id") or "",
                ru.get("source_series_id") or "",
                ru.get("kind") or "room",
                ru.get("category") or "",
                ru.get("name") or "",
                ru.get("text") or "",
                ru.get("conditions") or {},
                ru.get("scope") or "",
                ru.get("source") or {},
                ru.get("status") or "",
                ru.get("created_at"),
                ru.get("updated_at"),
                sorted(exc_for_series.get(ru["rule_id"], ())),
            ]
            for ru in active_rules
        ],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return (str(store.DB_PATH), ot["task_id"], lver, hashlib.sha256(raw).hexdigest())


def _snapshot_rules_places_in_conn(c, code, rules):
    """在 store._lock 内一次性读取统计所需数据库行并转为纯 Python 结构，不读盘、不跑判定。"""
    proj_task_ids = {}
    series_task_ids = {}
    tasks = {}
    rules_by_ctx = {}

    def _register_task(ot):
        otid = ot["task_id"]
        if otid not in tasks:
            lv = _latest_version_of_task(c, otid)
            lver = lv["version"] if lv else 0
            lv_corr_json = (lv["corrections_json"] or "") if lv else ""
            tasks[otid] = (_task_row_to_snap_dict(ot), lver, lv_corr_json)
        return otid

    for ru in rules:
        pid = ru["project_id"]
        sid = ru["source_series_id"]
        ctx_key = (pid or "", sid)
        if ctx_key not in rules_by_ctx:
            all_rules = _load_rules_for_task_in_conn(c, code, pid, sid)
            exc_all = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in all_rules])
            rules_by_ctx[ctx_key] = (all_rules, exc_all)
        if ru["status"] != "active":
            continue
        if ru["scope"] == "project" and pid:
            if pid not in proj_task_ids:
                trows = _project_latest_series_tasks(c, code, pid)
                proj_task_ids[pid] = tuple(_register_task(ot) for ot in trows)
        else:
            if sid not in series_task_ids:
                trows = c.execute(
                    "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? "
                    "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
                    (sid,),
                ).fetchall()
                series_task_ids[sid] = tuple(_register_task(ot) for ot in trows)

    return {
        "proj_task_ids": proj_task_ids,
        "series_task_ids": series_task_ids,
        "tasks": tasks,
        "rules_by_ctx": rules_by_ctx,
    }


def _eval_task_places_cached(ot, lver, lv_corr_json, all_rules, exc_for_series, *, need_items=True):
    """在 store._lock 外按任务缓存口径套用评估结果；同一图纸的多条口径共用一次评估与并发去重。"""
    from . import drawing_api
    if ot["status"] != "done" or ot["purged"] or drawing_api.expired(ot):
        return None
    otid = ot["task_id"]
    osid = ot["series_id"] or otid
    active = [ru for ru in all_rules if ru["status"] == "active" and _rule_in_scope(ru, osid)]
    if not active:
        return {"by_rule": {}, "conflicts": []} if need_items else {}

    ap = drawing_api._analysis_path_for(otid, lver)
    if not ap.exists():
        return None
    orig_ap = drawing_api._analysis_path_for(otid, None)
    cache_key = _build_task_eval_cache_key(ot, lver, lv_corr_json, ap, orig_ap, active, exc_for_series)

    while True:
        with _PLACES_CACHE_LOCK:
            if need_items:
                hit = _PLACES_ITEMS_CACHE.get(cache_key)
                if hit is not None:
                    _PLACES_ITEMS_CACHE.move_to_end(cache_key)
                    if cache_key in _PLACES_STATS_CACHE:
                        _PLACES_STATS_CACHE.move_to_end(cache_key)
                    _PLACES_CACHE_STATS["hits"] += 1
                    return hit[0]
            else:
                hit = _PLACES_STATS_CACHE.get(cache_key)
                if hit is not None:
                    _PLACES_STATS_CACHE.move_to_end(cache_key)
                    _PLACES_CACHE_STATS["hits"] += 1
                    return hit[0]
            wait_ev = _PLACES_INFLIGHT.get(cache_key)
            if wait_ev is None:
                my_ev = threading.Event()
                _PLACES_INFLIGHT[cache_key] = my_ev
                _PLACES_CACHE_STATS["misses"] += 1
                break
        # 另一个并发请求正在算同一个键：在锁外等待其完成再复用结果
        wait_ev.wait()

    try:
        try:
            oa = json.loads(ap.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if orig_ap == ap:
            oorig = oa
        elif orig_ap.exists():
            try:
                oorig = json.loads(orig_ap.read_text(encoding="utf-8"))
            except FileNotFoundError:
                oorig = None
        else:
            oorig = None
        ocorr = json.loads(lv_corr_json or "{}") if lv_corr_json else {}
        ouc = (ocorr.get("confirm") or {}).get("rooms") or {}
        ouc_d = (ocorr.get("confirm") or {}).get("doors") or {}
        ouobj = ocorr.get("objects") or {}
        ocar, ocar_d = {}, {}
        if (ot["confirm_status"] or "skipped") == "pending" and ot["carried_json"]:
            try:
                ocar_j = json.loads(ot["carried_json"]) or {}
                ocar = ocar_j.get("rooms") or {}
                ocar_d = ocar_j.get("doors") or {}
            except ValueError:
                ocar, ocar_d = {}, {}
        oprem = ocorr.get("premise") or json.loads(ot["premise_json"] or "{}")
        obuild = ocorr.get("building") or {}
        ev = evaluate_rules_for_analysis(
            active, exc_for_series, oa, oorig, osid,
            file_name=ot["file_name"] or "", revision=int(ot["revision"] or 1), task_id=otid,
            uc_rooms=ouc, uobj=ouobj, car_rooms=ocar, uc_doors=ouc_d, car_doors=ocar_d,
            premise_dict=oprem, building_dict=obuild,
        )
        slim = {"by_rule": ev["by_rule"], "conflicts": ev["conflicts"]}
        stats_by_rule = _summarize_task_eval_stats(slim)
        stats_bytes = _estimate_obj_bytes(stats_by_rule)
        items_bytes = _estimate_obj_bytes(slim)
        _places_cache_put(cache_key, stats_by_rule, stats_bytes, slim, items_bytes)
        return slim if need_items else stats_by_rule
    finally:
        with _PLACES_CACHE_LOCK:
            ev_obj = _PLACES_INFLIGHT.pop(cache_key, None)
        if ev_obj is not None:
            ev_obj.set()


def _compute_rule_places_from_snapshot(snap, rule, *, need_items=True):
    """在 store._lock 外依据数据库快照与缓存汇总单条口径的套用/未套用/排除/冲突与统计文案。"""
    rid = rule["rule_id"]
    pid = rule["project_id"]
    sid = rule["source_series_id"]
    if rule["scope"] == "project" and pid:
        task_ids = snap["proj_task_ids"].get(pid, ())
    else:
        task_ids = snap["series_task_ids"].get(sid, ())

    all_rules, exc_all = snap["rules_by_ctx"].get((pid or "", sid), ([], {}))

    if not need_items:
        n = m = k = ccnt = 0
        by_view = defaultdict(int)
        if rule["status"] == "active":
            for otid in task_ids:
                ot, lver, lv_corr_json = snap["tasks"][otid]
                osid = ot["series_id"] or otid
                exc_for_series = {rk: {oid for s_, oid in pairs if s_ == osid} for rk, pairs in exc_all.items()}
                stats_map = _eval_task_places_cached(ot, lver, lv_corr_json, all_rules, exc_for_series, need_items=False)
                if stats_map is None:
                    continue
                tup = stats_map.get(rid)
                if tup is not None:
                    rn, rm, rk_n, rcc, bv_pairs = tup
                    n += rn
                    m += rm
                    k += rk_n
                    ccnt += rcc
                    for vt, cnt in bv_pairs:
                        by_view[vt] += cnt
        else:
            k = len(exc_all.get(rid, ()))
        by_view_list = [{"view_title": vt, "count": cnt} for vt, cnt in by_view.items()]
        view_part = "（" + "、".join(f"{x['view_title']} {x['count']}" for x in by_view_list) + "）" if by_view_list else ""
        usage_text = f"套用 {n} 处{view_part} · 不符合条件未套用 {m} 处 · 你排除 {k} 处"
        undo_text = undo_text_for(rule["scope"], n)
        return {
            "stats": {
                "applied_count": n,
                "not_applied_count": m,
                "excluded_count": k,
                "conflict_count": ccnt,
                "by_view": by_view_list,
                "usage_text": usage_text,
                "undo_text": undo_text,
            },
        }

    applied, not_applied, excluded, conflicts = [], [], [], []
    if rule["status"] == "active":
        for otid in task_ids:
            ot, lver, lv_corr_json = snap["tasks"][otid]
            osid = ot["series_id"] or otid
            exc_for_series = {rk: {oid for s_, oid in pairs if s_ == osid} for rk, pairs in exc_all.items()}
            ev = _eval_task_places_cached(ot, lver, lv_corr_json, all_rules, exc_for_series, need_items=True)
            if ev is None:
                continue
            st = ev["by_rule"].get(rid)
            if st is not None:
                applied.extend(copy.deepcopy(st["applied"]))
                not_applied.extend(copy.deepcopy(st["not_applied"]))
                excluded.extend(copy.deepcopy(st["excluded"]))
            for cf in ev["conflicts"]:
                if any(x["rule_id"] == rid for x in cf["rules"]):
                    conflicts.append(copy.deepcopy(cf))
    else:
        # 已暂停的口径：套用数为 0，仍统计用户在该口径上记录的排除项
        for s_id, oid in sorted(exc_all.get(rid, ())):
            excluded.append({
                "rule_id": rid,
                "series_id": s_id,
                "room_object_id": oid,
                **({"kind": "door", "door_object_id": oid, "object_id": oid} if rule.get("kind") == "door" else {}),
                "reason": "你排除了这处",
            })

    by_view = defaultdict(int)
    for it in applied:
        by_view[it["view_title"]] += 1
    by_view_list = [{"view_title": vt, "count": cnt} for vt, cnt in by_view.items()]
    view_part = "（" + "、".join(f"{x['view_title']} {x['count']}" for x in by_view_list) + "）" if by_view_list else ""
    n, m, k = len(applied), len(not_applied), len(excluded)
    usage_text = f"套用 {n} 处{view_part} · 不符合条件未套用 {m} 处 · 你排除 {k} 处"
    undo_text = undo_text_for(rule["scope"], n)
    return {
        "applied": applied,
        "not_applied": not_applied,
        "excluded": excluded,
        "conflicts": conflicts,
        "stats": {
            "applied_count": n,
            "not_applied_count": m,
            "excluded_count": k,
            "conflict_count": len(conflicts),
            "by_view": by_view_list,
            "usage_text": usage_text,
            "undo_text": undo_text,
        },
    }


def _compute_rule_places(c, code, rule):
    """兼容入口：按数据库连接读取快照并统计单条口径的套用位置（生产接口已改为锁内快照 + 锁外计算）。"""
    snap = _snapshot_rules_places_in_conn(c, code, [rule])
    return _compute_rule_places_from_snapshot(snap, rule, need_items=True)


def task_in_project_if_has_rules(task_id, code):
    """若该图纸所在项目（或独立图纸自身）存在核对口径，返回是否在项目里（True/False）；否则返回 None（无口径时返回体逐字节不变）。"""
    with store._lock, store._conn() as c:
        _, series_id, project_id = _drawing_context(c, task_id, code)
        if project_id:
            row = c.execute(
                "SELECT 1 FROM check_rules WHERE (project_id=? OR (COALESCE(project_id, '')='' AND source_series_id=?)) LIMIT 1",
                (project_id, series_id),
            ).fetchone()
            return True if row else None
        row = c.execute(
            "SELECT 1 FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=? LIMIT 1",
            (code, series_id),
        ).fetchone()
        return False if row else None


def refresh_result_undo_text(cr_summary, code):
    """刷新结果摘要里各条生效口径的 undo_text（与 stats.undo_text 同口径，只在 result.check_rules 存在时调用）。"""
    rules_meta = (cr_summary or {}).get("rules") or []
    if not rules_meta or not code:
        return
    active_pairs = []
    fallback_items = []
    with store._lock, store._conn() as c:
        for rm in rules_meta:
            rid = rm.get("rule_id")
            if not rid:
                continue
            row = _rule_row_if_access(c, rid, code)
            if row is not None and row["status"] == "active":
                active_pairs.append((rm, _row_to_rule(row)))
            elif "undo_text" not in rm:
                fallback_items.append(rm)
        snap = _snapshot_rules_places_in_conn(c, code, [ru for _, ru in active_pairs]) if active_pairs else None
    for rm, ru in active_pairs:
        rm["undo_text"] = _compute_rule_places_from_snapshot(snap, ru, need_items=False)["stats"]["undo_text"]
    for rm in fallback_items:
        rm["undo_text"] = undo_text_for(rm.get("scope") or "project", int(rm.get("applied_count") or 0))


def can_propose_source_room(task_id, code, room_oid, category):
    """校验图上评论命中的房间是否可作核对口径源：复用 normalize_rule_category、_drawing_context 与 _source_room_lookup。"""
    if not task_id or not code or not room_oid or not category:
        return False
    try:
        normalize_rule_category(category)
        with store._lock, store._conn() as c:
            t_row, _, _ = _drawing_context(c, task_id, code)
        if (t_row["confirm_status"] or "skipped") == "pending":
            return False
        _source_room_lookup(task_id, None, room_oid)
        return True
    except CheckRuleError:
        return False


def _rule_row_if_access(c, rule_id, code):
    """访问人（code）能访问的口径行，否则 None：口径在（未删除的）项目里按项目成员判断，不在项目里只有给出人本人。"""
    row = c.execute("SELECT * FROM check_rules WHERE rule_id=?", (rule_id,)).fetchone()
    if row is None:
        return None
    pid = row["project_id"]
    if pid and c.execute("SELECT 1 FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (pid,)).fetchone():
        return row if members.access_in_conn(c, code, pid) is not None else None
    return row if row["code"] == code else None


def _rule_row(c, rule_id, code):
    row = _rule_row_if_access(c, rule_id, code)
    if row is None:
        raise CheckRuleError(404, "rule_not_found", "核对口径不存在")
    return row


def rule_with_stats(rule_id, code):
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        ru = _row_to_rule(row)
        snap = _snapshot_rules_places_in_conn(c, code, [ru])
        given_by_map = _snapshot_given_by_in_conn(c, [ru])
    places = _compute_rule_places_from_snapshot(snap, ru, need_items=False)
    rule_out = {**ru, "stats": places["stats"]}
    _apply_given_by([rule_out], given_by_map)
    return rule_out


def list_project_rules(project_id, code):
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, code, project_id) is None:
            raise CheckRuleError(404, "project_not_found", "项目不存在")
        rows = c.execute(
            "SELECT * FROM check_rules WHERE project_id=? ORDER BY created_at DESC, rule_id DESC",
            (project_id,),
        ).fetchall()
        rules_list = [_row_to_rule(r) for r in rows]
        snap = _snapshot_rules_places_in_conn(c, code, rules_list) if rules_list else None
        given_by_map = _snapshot_given_by_in_conn(c, rules_list) if rules_list else {}
    out = []
    for ru in rules_list:
        places = _compute_rule_places_from_snapshot(snap, ru, need_items=False)
        out.append({**ru, "stats": places["stats"]})
    _apply_given_by(out, given_by_map)
    return {"project_id": project_id, "rules": out, "total": len(out)}


def list_task_rules(task_id, code):
    with store._lock, store._conn() as c:
        _, series_id, project_id = _drawing_context(c, task_id, code)
        rows = _load_rules_for_task_in_conn(c, code, project_id, series_id)
        in_scope = sorted(
            (ru for ru in rows if _rule_in_scope(ru, series_id)),
            key=lambda x: (-(x.get("created_at") or 0), x["rule_id"]),
        )
        snap = _snapshot_rules_places_in_conn(c, code, in_scope) if in_scope else None
        given_by_map = _snapshot_given_by_in_conn(c, in_scope) if in_scope else {}
    out = []
    for ru in in_scope:
        places = _compute_rule_places_from_snapshot(snap, ru, need_items=False)
        out.append({**ru, "stats": places["stats"]})
    _apply_given_by(out, given_by_map)
    return {"task_id": task_id, "series_id": series_id, "project_id": project_id, "rules": out, "total": len(out)}


def get_rule_places(rule_id, code):
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        ru = _row_to_rule(row)
        snap = _snapshot_rules_places_in_conn(c, code, [ru])
        given_by_map = _snapshot_given_by_in_conn(c, [ru])
    places = _compute_rule_places_from_snapshot(snap, ru, need_items=True)
    rule_out = {**ru, "stats": places["stats"]}
    _apply_given_by([rule_out], given_by_map)
    out = {
        "rule": rule_out,
        "applied": places["applied"],
        "not_applied": places["not_applied"],
        "excluded": places["excluded"],
        "conflicts": places["conflicts"],
    }
    return collab.rewrite_items_by_task(out, code)       # 阶段 5 任务 ②：共享项目里"按你在…"等按看的人改写


def update_rule_text(rule_id, code, text):
    new_text = normalize_text(text)
    now = time.time()
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        c.execute("UPDATE check_rules SET text=?, updated_at=? WHERE rule_id=?", (new_text, now, rule_id))
        ru = _row_to_rule(c.execute("SELECT * FROM check_rules WHERE rule_id=?", (rule_id,)).fetchone())
    affected, skipped = ([], [])
    if ru["status"] == "active":
        affected, skipped = _rejudge_other_tasks(
            code, ru["project_id"], ru["scope"],
            only_series_id=(None if ru["scope"] == "project" else ru["source_series_id"]),
        )
    return {"ok": True, "rule": rule_with_stats(rule_id, code), "affected_tasks": affected, "skipped_tasks": skipped}


def set_rule_status(rule_id, code, status):
    if status not in ("active", "paused"):
        raise CheckRuleError(422, "invalid_rule", "状态只能是 active 或 paused")
    now = time.time()
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        changed = row["status"] != status
        if changed:
            c.execute("UPDATE check_rules SET status=?, updated_at=? WHERE rule_id=?", (status, now, rule_id))
        ru = _row_to_rule(c.execute("SELECT * FROM check_rules WHERE rule_id=?", (rule_id,)).fetchone())
    affected, skipped = ([], [])
    if changed:
        affected, skipped = _rejudge_other_tasks(
            code, ru["project_id"], ru["scope"],
            only_series_id=(None if ru["scope"] == "project" else ru["source_series_id"]),
        )
    return {"ok": True, "rule": rule_with_stats(rule_id, code), "affected_tasks": affected, "skipped_tasks": skipped}


def update_rule(rule_id, code, body):
    """同时支持修改措辞 text 与/或 切换状态 status（active / paused）。"""
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    bad = set(body) - {"text", "status"}
    if bad:
        raise CheckRuleError(422, "invalid_rule", f"不支持修改字段：{'、'.join(sorted(bad))}")
    has_text = "text" in body and body["text"] is not None
    has_status = "status" in body and body["status"] is not None
    if not has_text and not has_status:
        raise CheckRuleError(422, "invalid_rule", "请提供要修改的 text 或 status")
    new_text = normalize_text(body["text"]) if has_text else None
    new_status = body["status"] if has_status else None
    if has_status and new_status not in ("active", "paused"):
        raise CheckRuleError(422, "invalid_rule", "状态只能是 active 或 paused")
    now = time.time()
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        text_changed = has_text and row["text"] != new_text
        status_changed = has_status and row["status"] != new_status
        if text_changed or status_changed:
            c.execute(
                "UPDATE check_rules SET text=?, status=?, updated_at=? WHERE rule_id=?",
                (new_text if has_text else row["text"], new_status if has_status else row["status"], now, rule_id),
            )
        ru = _row_to_rule(c.execute("SELECT * FROM check_rules WHERE rule_id=?", (rule_id,)).fetchone())
    if text_changed:
        _record_rule_event(ru, code, "rule_edit", "改核对口径措辞", {"place": f"「{ru['text']}」"})
    if status_changed:
        _record_rule_event(ru, code, "rule_pause" if new_status == "paused" else "rule_resume",
                           "暂停核对口径" if new_status == "paused" else "恢复核对口径")
    affected, skipped = ([], [])
    if status_changed or (text_changed and ru["status"] == "active"):
        affected, skipped = _rejudge_other_tasks(
            code, ru["project_id"], ru["scope"],
            only_series_id=(None if ru["scope"] == "project" else ru["source_series_id"]),
        )
    return {"ok": True, "rule": rule_with_stats(rule_id, code), "affected_tasks": affected, "skipped_tasks": skipped}


def delete_check_rule(rule_id, code):
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        if row["code"] != code and not (row["project_id"] and members.access_in_conn(c, code, row["project_id"]) == "owner"):
            raise CheckRuleError(403, "owner_only", "只有给出这条核对口径的人或项目所有者可以撤销")       # 撤销只有给出人或所有者
        ru = _row_to_rule(row)
        c.execute("DELETE FROM check_rule_exclusions WHERE rule_id=?", (rule_id,))
        c.execute("DELETE FROM check_rules WHERE rule_id=?", (rule_id,))
    _record_rule_event(ru, code, "rule_delete", "撤销核对口径")
    affected, skipped = ([], [])
    if ru["status"] == "active":
        affected, skipped = _rejudge_other_tasks(
            code, ru["project_id"], ru["scope"],
            only_series_id=(None if ru["scope"] == "project" else ru["source_series_id"]),
        )
    return {"ok": True, "rule_id": rule_id, "affected_tasks": affected, "skipped_tasks": skipped}


def _resolve_exclusion_target(c, code, body):
    from . import drawing_api
    task_id = (body.get("task_id") or "").strip() or None
    series_id = (body.get("series_id") or "").strip() or None
    room_oid = (body.get("door_object_id") or body.get("room_object_id") or body.get("object_id") or "").strip()
    if not room_oid:
        raise CheckRuleError(422, "invalid_rule", "请指定房间编号 room_object_id")
    if task_id:
        t = c.execute("SELECT * FROM drawing_tasks WHERE task_id=?", (task_id[:64],)).fetchone()
        if t is None or not members.task_access_in_conn(c, t, code):
            raise CheckRuleError(404, "task_not_found", "没有这个图纸任务")
        series_id = t["series_id"] or t["task_id"]
    elif series_id:
        t = c.execute(
            "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? "
            "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
            (series_id,),
        ).fetchone()
        if t is not None and not members.task_access_in_conn(c, t, code):
            t = None
    else:
        raise CheckRuleError(422, "invalid_rule", "请提供 task_id 或 series_id")
    return t, series_id, room_oid


def exclude_room(rule_id, code, body):
    from . import drawing_api
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    now = time.time()
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        t, series_id, room_oid = _resolve_exclusion_target(c, code, body)
        cur = c.execute(
            "INSERT OR IGNORE INTO check_rule_exclusions(rule_id, code, series_id, room_object_id, created_at) "
            "VALUES (?,?,?,?,?)",
            (rule_id, code, series_id, room_oid, now),
        )
        changed = cur.rowcount > 0
    if changed:
        _record_rule_event(_row_to_rule(row), code, "rule_exclude", "单处排除核对口径", {"series_id": series_id, "room_object_id": room_oid})
    affected, skipped = ([], [])
    if changed and row["status"] == "active":
        affected, skipped = _rejudge_other_tasks(code, row["project_id"], row["scope"], only_series_id=series_id)
    tp = drawing_api.task_payload(t["task_id"], code) if t else None
    return {
        "ok": True,
        "rule": rule_with_stats(rule_id, code),
        "task": tp,
        "affected_tasks": affected,
        "skipped_tasks": skipped,
    }


def unexclude_room(rule_id, code, body):
    from . import drawing_api
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    with store._lock, store._conn() as c:
        row = _rule_row(c, rule_id, code)
        t, series_id, room_oid = _resolve_exclusion_target(c, code, body)
        cur = c.execute(        # 取消排除：任何成员都能做（排除记录里的 code 只是排除人，不限制）
            "DELETE FROM check_rule_exclusions WHERE rule_id=? AND series_id=? AND room_object_id=?",
            (rule_id, series_id, room_oid),
        )
        changed = cur.rowcount > 0
    if changed:
        _record_rule_event(_row_to_rule(row), code, "rule_unexclude", "取消单处排除核对口径", {"series_id": series_id, "room_object_id": room_oid})
    affected, skipped = ([], [])
    if changed and row["status"] == "active":
        affected, skipped = _rejudge_other_tasks(code, row["project_id"], row["scope"], only_series_id=series_id)
    tp = drawing_api.task_payload(t["task_id"], code) if t else None
    return {
        "ok": True,
        "rule": rule_with_stats(rule_id, code),
        "task": tp,
        "affected_tasks": affected,
        "skipped_tasks": skipped,
    }


def carry_exclusions_on_revise(parent_task_id, code, series_id, cur_analysis, offset=None):
    """上传第 N 版时，把第 N−1 版的单处排除按几何位置 + R8 误差带沿用到第 N 版的 room_object_id。"""
    from drawing.revise.match import space_geom
    from . import drawing_api

    with store._lock, store._conn() as c:
        ex_rows = c.execute(
            "SELECT DISTINCT rule_id, room_object_id FROM check_rule_exclusions WHERE series_id=?",
            (series_id,),
        ).fetchall()
    if not ex_rows:
        return 0
    prev_a, _ = drawing_api._analysis_for(parent_task_id, None)
    if prev_a is None:
        return 0

    dx = float((offset or {}).get("dx_mm") or 0.0)
    dy = float((offset or {}).get("dy_mm") or 0.0)
    prev_rooms, cur_rooms = {}, {}
    for v in (prev_a.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    prev_rooms[r["object_id"]] = (v, r, drawing_api._carry_room_obj(r, dx, dy))
    for v in (cur_analysis.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    cur_rooms[r["object_id"]] = (v, r, drawing_api._carry_room_obj(r))
    if not prev_rooms or not cur_rooms:
        return 0
    room_match = drawing_api._geom_match_rooms(prev_rooms, cur_rooms, space_geom)

    now = time.time()
    added = 0
    with store._lock, store._conn() as c:
        for er in ex_rows:
            old_oid = er["room_object_id"]
            new_oid = room_match.get(old_oid)
            if not new_oid or new_oid == old_oid or old_oid not in prev_rooms:
                continue
            old_a = float(prev_rooms[old_oid][1].get("area_m2") or 0.0)
            new_a = float(cur_rooms[new_oid][1].get("area_m2") or 0.0)
            if abs(new_a - old_a) > max(0.10, 0.02 * old_a):
                continue
            cur = c.execute(
                "INSERT OR IGNORE INTO check_rule_exclusions(rule_id, code, series_id, room_object_id, created_at) "
                "VALUES (?,?,?,?,?)",
                (er["rule_id"], code, series_id, new_oid, now),
            )
            added += cur.rowcount
    return added


# ---------------- 阶段 4/V0.9：评论口径提议汇总与一次生效（"重新审查"） ----------------
def _comment_summary(text, limit=60):
    s = re.sub(r"\s+", " ", (text or "")).strip()
    return (s[:limit] + "…") if len(s) > limit else s


def _collect_window_proposal_turns_in_conn(c, sid):
    """收集图纸窗口中有效评论串里的口径提议轮次（按轮次顺序；被停止轮次不在 turns 中）。"""
    rows = c.execute(
        "SELECT id, idx, created_at, user_message, invite_code, anchor_json, full_json "
        "FROM turns WHERE session_id=? AND anchor_json IS NOT NULL AND COALESCE(deleted, 0)=0 ORDER BY idx ASC, id ASC",
        (sid,),
    ).fetchall()
    thread_no_by_root = {}
    parsed = []
    for r in rows:
        try:
            anc = json.loads(r["anchor_json"]) if r["anchor_json"] else None
        except ValueError:
            anc = None
        if not isinstance(anc, dict):
            continue
        if not anc.get("thread_id"):
            thread_no_by_root[r["id"]] = len(thread_no_by_root) + 1
        parsed.append((r, anc))

    out = []
    for r, anc in parsed:
        root_id = anc.get("thread_id") or r["id"]
        if root_id not in thread_no_by_root:
            continue
        try:
            full = json.loads(r["full_json"]) if r["full_json"] else None
        except ValueError:
            full = None
        prop = full.get("rule_proposal") if isinstance(full, dict) else None
        if not isinstance(prop, dict):
            continue
        pkind = (prop.get("kind") or "room").strip() or "room"
        oid = (prop.get("object_id") or "").strip()
        if pkind == "waive":
            rule_id = (prop.get("rule_id") or prop.get("category") or "").strip().upper()
            if not oid or not rule_id:
                continue
            cat = rule_id
        elif pkind == "door":
            rule_id = ""
            cat = _norm_cat(prop.get("category") or prop.get("door_target") or "")
            if not oid or cat not in DOOR_TARGETS:
                continue
        else:
            rule_id = ""
            cat = _norm_cat(prop.get("category") or "")
            if not oid or not cat:
                continue
        out.append({
            "source_type": "comment",
            "id": str(r["id"]),
            "turn_id": r["id"],
            "turn_index": r["idx"],
            "thread_id": root_id,
            "comment_no": thread_no_by_root[root_id],
            "created_at": r["created_at"],
            "user_message": r["user_message"] or "",
            "speaker": r["invite_code"] or "",
            "anchor": anc,
            "proposal": prop,
            "kind": pkind,
            "rule_id": rule_id,
            "object_id": oid,
            "category": cat,
        })
    return out


def _collect_feedback_proposals_in_conn(c, task_id):
    """收集问题清单逐条反馈里最新的有效模型口径建议（最后一条反馈生效；结论变化清空或已忽略的除外）。"""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_item_feedback'").fetchone():
        return []
    fcols = {r[1] for r in c.execute("PRAGMA table_info(drawing_item_feedback)")}
    if "proposal_json" not in fcols:
        return []
    dis_expr = "COALESCE(proposal_dismissed, 0)" if "proposal_dismissed" in fcols else "0"
    rows = c.execute(
        f"SELECT id, item_key, value, note, created_at, proposal_json, {dis_expr} AS dismissed "
        "FROM drawing_item_feedback WHERE task_id=? ORDER BY id ASC",
        (task_id,),
    ).fetchall()
    last = {}
    for r in rows:
        last[r["item_key"]] = r
    out = []
    for r in last.values():
        if not r["value"] or not r["proposal_json"] or int(r["dismissed"] or 0):
            continue
        try:
            prop = json.loads(r["proposal_json"])
        except ValueError:
            continue
        if not isinstance(prop, dict):
            continue
        pkind = (prop.get("kind") or "room").strip() or "room"
        oid = (prop.get("object_id") or "").strip()
        if pkind == "waive":
            rule_id = (prop.get("rule_id") or prop.get("category") or "").strip().upper()
            if not oid or not rule_id:
                continue
            cat = rule_id
        elif pkind == "door":
            rule_id = ""
            cat = _norm_cat(prop.get("category") or prop.get("door_target") or "")
            if not oid or cat not in DOOR_TARGETS:
                continue
        else:
            rule_id = ""
            cat = _norm_cat(prop.get("category") or "")
            if not oid or not cat:
                continue
        out.append({
            "source_type": "feedback",
            "id": f"fb:{r['id']}",
            "feedback_id": int(r["id"]),
            "item_key": r["item_key"],
            "turn_id": None,
            "turn_index": 0,
            "thread_id": 0,
            "comment_no": 0,
            "created_at": r["created_at"] or 0.0,
            "user_message": r["note"] or prop.get("summary") or "",
            "speaker": "",
            "anchor": {},
            "proposal": prop,
            "kind": pkind,
            "rule_id": rule_id,
            "object_id": oid,
            "category": cat,
        })
    return out


def _dismissed_turn_ids_in_conn(c, turn_ids):
    if not turn_ids:
        return set()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='proposal_dismissals'").fetchone():
        return set()
    ph = ",".join("?" for _ in turn_ids)
    rows = c.execute(f"SELECT turn_id FROM proposal_dismissals WHERE turn_id IN ({ph})", tuple(turn_ids)).fetchall()
    return {int(r["turn_id"]) for r in rows}


def _adopted_db_snap_in_conn(c, code, t_row, series_id, project_id):
    """在 store._lock 内读取判定提议是否已采纳所需的数据库行，不读盘、不跑判定。"""
    rules = _load_rules_for_task_in_conn(c, code, project_id, series_id)
    active_room_rules = [
        ru for ru in rules
        if ru["status"] == "active" and (ru.get("kind") or "room") == "room" and _rule_in_scope(ru, series_id)
    ]
    active_door_rules = [
        ru for ru in rules
        if ru["status"] == "active" and ru.get("kind") == "door" and _rule_in_scope(ru, series_id)
    ]
    active_waive_rules = [
        ru for ru in rules
        if ru["status"] == "active" and ru.get("kind") == "waive" and _rule_in_scope(ru, series_id)
    ]
    if t_row is None:
        return {
            "t_snap": None, "series_id": series_id, "rules": rules,
            "active_room_rules": active_room_rules, "active_door_rules": active_door_rules,
            "active_waive_rules": active_waive_rules,
            "latest_ver": 0, "corr": {}, "exc_map": {},
        }
    lv = _latest_version_of_task(c, t_row["task_id"])
    latest_ver = lv["version"] if lv else 0
    corr = json.loads(lv["corrections_json"] or "{}") if lv else {}
    applied_map = corr.get("check_rules") or {}
    door_applied_map = corr.get("door_check_rules") or {}
    waive_applied_map = corr.get("waive_check_rules") or {}
    need_eval = (
        t_row["status"] == "done" and not t_row["purged"] and (
            (active_room_rules and not applied_map)
            or (active_door_rules and not door_applied_map)
            or (active_waive_rules and not waive_applied_map)
        )
    )
    exc_map = (
        _load_exclusions_in_conn(c, code, [r["rule_id"] for r in rules if r["status"] == "active"], series_id=series_id)
        if need_eval else {}
    )
    return {
        "t_snap": _task_row_to_snap_dict(t_row), "series_id": series_id, "rules": rules,
        "active_room_rules": active_room_rules, "active_door_rules": active_door_rules,
        "active_waive_rules": active_waive_rules,
        "latest_ver": latest_ver, "corr": corr, "exc_map": exc_map,
    }


def _finish_adopted_context(snap):
    """在 store._lock 外读取读图明细并按需评估生效口径，返回与 _adopted_context_for_task 相同的 14 元组。"""
    from . import drawing_api
    active_room_rules = snap["active_room_rules"]
    active_door_rules = snap["active_door_rules"]
    active_waive_rules = snap["active_waive_rules"]
    rules = snap["rules"]
    t_snap = snap["t_snap"]
    if t_snap is None:
        return active_room_rules, {}, {}, {}, rules, 0, None, None, {}, active_waive_rules, {}, active_door_rules, {}, {}
    series_id = snap["series_id"]
    latest_ver = snap["latest_ver"]
    corr = snap["corr"]
    cfm = corr.get("confirm") or {}
    uc_rooms = cfm.get("rooms") or {}
    uc_doors = cfm.get("doors") or {}
    uobj = corr.get("objects") or {}
    applied_map = corr.get("check_rules") or {}
    door_applied_map = corr.get("door_check_rules") or {}
    waive_applied_map = corr.get("waive_check_rules") or {}
    if t_snap["status"] == "done" and not t_snap["purged"]:
        ap = drawing_api._analysis_path_for(t_snap["task_id"], latest_ver)
        orig_ap = drawing_api._analysis_path_for(t_snap["task_id"], None)
        analysis = json.loads(ap.read_text(encoding="utf-8")) if ap.exists() else None
        if orig_ap == ap:
            orig_analysis = analysis
        else:
            orig_analysis = json.loads(orig_ap.read_text(encoding="utf-8")) if orig_ap.exists() else None
    else:
        analysis, orig_analysis = None, None
    if analysis is not None and (
        (active_room_rules and not applied_map)
        or (active_door_rules and not door_applied_map)
        or (active_waive_rules and not waive_applied_map)
    ):
        prem = corr.get("premise") or json.loads(t_snap["premise_json"] or "{}")
        ev = evaluate_rules_for_analysis(
            rules, snap["exc_map"], analysis, orig_analysis or analysis, series_id,
            file_name=t_snap["file_name"] or "", revision=int(t_snap["revision"] or 1), task_id=t_snap["task_id"],
            uc_rooms=uc_rooms, uobj=uobj, uc_doors=uc_doors,
            premise_dict=prem, building_dict=corr.get("building") or {},
        )
        if not applied_map:
            applied_map = ev.get("applied_map") or {}
        if not door_applied_map:
            door_applied_map = ev.get("door_applied_map") or {}
        if not waive_applied_map:
            waive_applied_map = ev.get("waive_applied_map") or {}
    return (
        active_room_rules, applied_map, uc_rooms, uobj, rules, latest_ver, analysis, orig_analysis, corr,
        active_waive_rules, waive_applied_map, active_door_rules, door_applied_map, uc_doors,
    )


def _adopted_context_for_task(c, code, t_row, series_id, project_id):
    """兼容入口：读取判定提议是否已采纳所需的数据（生产接口已改为锁内快照 + 锁外读图与评估）。"""
    return _finish_adopted_context(_adopted_db_snap_in_conn(c, code, t_row, series_id, project_id))


def _is_proposal_adopted(series_id, oid, cat, active_room_rules, applied_map, uc_rooms, uobj,
                         pkind="room", rule_id="", active_waive_rules=None, waive_applied_map=None,
                         active_door_rules=None, door_applied_map=None, uc_doors=None):
    if pkind == "waive":
        rid = (rule_id or cat or "").strip().upper()
        for ru in active_waive_rules or ():
            if (ru.get("conditions") or {}).get("rule_id") != rid:
                continue
            src = ru.get("source") or {}
            src_oid = src.get("item_object_id") or src.get("object_id") or src.get("room_object_id")
            if src.get("series_id") == series_id and src_oid == oid:
                return True
        if f"{rid}|{oid}" in (waive_applied_map or {}):
            return True
        return False
    if pkind == "door":
        norm_t = _norm_cat(cat)
        for ru in active_door_rules or ():
            if _norm_cat(ru.get("category")) != norm_t:
                continue
            src = ru.get("source") or {}
            if src.get("series_id") == series_id and src.get("door_object_id") == oid:
                return True
        if oid in (door_applied_map or {}):
            da = door_applied_map[oid]
            if _norm_cat(da.get("target") or da.get("category") or "") == norm_t:
                return True
        if oid in (uc_doors or {}):
            sides = (uc_doors[oid] or {}).get("sides") or []
            if norm_t in SPECIAL_DOOR_SIDES and norm_t in sides:
                return True
            if norm_t == "识别房间" and len(sides) == 2 and all(s not in SPECIAL_DOOR_SIDES for s in sides):
                return True
        return False
    norm_cat = _norm_cat(cat)
    for ru in active_room_rules:
        if _norm_cat(ru.get("category")) != norm_cat:
            continue
        src = ru.get("source") or {}
        if src.get("series_id") == series_id and src.get("room_object_id") == oid:
            return True
    if oid in applied_map and _norm_cat(applied_map[oid].get("category")) == norm_cat:
        return True
    if oid in uc_rooms and _norm_cat(uc_rooms[oid].get("category")) == norm_cat:
        return True
    if oid in uobj and _norm_cat(uobj[oid].get("category")) == norm_cat:
        return True
    return False


def _rule_limit_count_in_conn(c, code, project_id, series_id):
    if project_id:
        return c.execute("SELECT COUNT(*) AS n FROM check_rules WHERE project_id=?", (project_id,)).fetchone()["n"]
    return c.execute(
        "SELECT COUNT(*) AS n FROM check_rules WHERE code=? AND COALESCE(project_id, '')='' AND source_series_id=?",
        (code, series_id),
    ).fetchone()["n"]


def _best_effort_room_place(analysis, anchor, oid, label):
    if analysis is not None and oid:
        for vw in _unique_plan_views(analysis):
            pv = vw.get("plan_view")
            for r in pv.get("rooms") or []:
                if r.get("object_id") == oid:
                    return room_location_text(pv, r)
    vtitle = (anchor.get("object") or {}).get("view_title") or anchor.get("view_title") or ""
    nm = label or oid
    return f"{vtitle} · {nm}" if vtitle and nm else (nm or vtitle)


def _check_task_rule_ready(t_row):
    from . import drawing_api
    if t_row["status"] != "done":
        raise CheckRuleError(409, "not_done", "任务尚未完成，不能设置核对口径")
    if drawing_api.expired(t_row):
        raise CheckRuleError(410, "expired", drawing_api.files_gone_reason())
    if t_row["whole_status"] in ("格式不支持", "读取不全"):
        raise CheckRuleError(409, "not_recheckable", f"整图检查为“{t_row['whole_status']}”，不能设置核对口径")
    if (t_row["confirm_status"] or "skipped") == "pending":
        raise CheckRuleError(409, "confirm_pending", "图纸尚未完成功能格局确认，请在确认页勾选保存或先跳过确认")


def _validate_proposal_for_task(t_row, project_id, existing_cnt, analysis, orig_analysis, corr, oid, cat):
    _check_task_rule_ready(t_row)
    category = normalize_rule_category(cat)
    scope = normalize_scope("project" if project_id else "series", in_project=bool(project_id))
    if existing_cnt >= PROJECT_RULE_LIMIT:
        raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
    if analysis is None or orig_analysis is None:
        raise CheckRuleError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
    cfm = corr.get("confirm") or {}
    vw, pv, r, orig_r = _lookup_room_in_analysis(analysis, orig_analysis, oid, confirm_data=cfm)
    return category, scope, vw, pv, r, orig_r


def annotate_comment_proposals(sid, threads, code):
    """给 /comments 中已采纳的口径提议补上 adopted=True（无提议或未采纳时逐字节不变）。"""
    has_prop = any(
        isinstance(t.get("result"), dict) and isinstance(t["result"].get("rule_proposal"), dict)
        for th in threads for t in th.get("turns") or []
    )
    if not has_prop:
        return
    with store._lock, store._conn() as c:
        srow = c.execute("SELECT drawing_series_id FROM sessions WHERE id=?", (sid,)).fetchone()
        series_id = (srow["drawing_series_id"] if srow else None) or ""
        if not series_id:
            for th in threads:
                for t in th.get("turns") or []:
                    prop = (t.get("result") or {}).get("rule_proposal")
                    if isinstance(prop, dict) and prop.get("task_id"):
                        tr = c.execute("SELECT task_id, series_id FROM drawing_tasks WHERE task_id=?", (prop["task_id"][:64],)).fetchone()
                        if tr:
                            series_id = tr["series_id"] or tr["task_id"]
                            break
                if series_id:
                    break
        if not series_id:
            return
        t_row = c.execute(
            "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? "
            "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
            (series_id,),
        ).fetchone()
        pid = members.project_of_series_in_conn(c, series_id)
        adopted_snap = _adopted_db_snap_in_conn(c, code, t_row, series_id, pid)
    (
        active_rules, applied_map, uc_rooms, uobj, _, _, _, _, _,
        active_waive_rules, waive_applied_map, active_door_rules, door_applied_map, uc_doors,
    ) = _finish_adopted_context(adopted_snap)
    for th in threads:
        for t in th.get("turns") or []:
            res = t.get("result")
            prop = res.get("rule_proposal") if isinstance(res, dict) else None
            if not isinstance(prop, dict):
                continue
            pkind = (prop.get("kind") or "room").strip() or "room"
            oid = (prop.get("object_id") or "").strip()
            rule_id = (prop.get("rule_id") or prop.get("category") or "").strip().upper() if pkind == "waive" else ""
            cat = rule_id if pkind == "waive" else _norm_cat(prop.get("category") or prop.get("door_target") or "")
            if oid and cat and _is_proposal_adopted(
                series_id, oid, cat, active_rules, applied_map, uc_rooms, uobj,
                pkind=pkind, rule_id=rule_id, active_waive_rules=active_waive_rules, waive_applied_map=waive_applied_map,
                active_door_rules=active_door_rules, door_applied_map=door_applied_map, uc_doors=uc_doors,
            ):
                res["rule_proposal"] = {**prop, "adopted": True}


def list_pending_proposals(task_id, code):
    """GET /api/drawing/check/{task_id}/pending-proposals：合并列出评论与问题清单备注中尚未采纳/忽略的口径提议及前置校验结果。"""
    from . import note_proposals, projects
    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        sid = projects.find_drawing_session_in_conn(c, code, series_id)
        comment_items = _collect_window_proposal_turns_in_conn(c, sid) if sid else []
        fb_items = _collect_feedback_proposals_in_conn(c, task_id)
        items = sorted(comment_items + fb_items, key=lambda x: (float(x.get("created_at") or 0.0), str(x.get("id") or "")))
        if not items:
            return {"task_id": task_id, "proposals": [], "total": 0}
        dismissed = _dismissed_turn_ids_in_conn(c, [it["turn_id"] for it in comment_items if it.get("turn_id") is not None])
        adopted_snap = _adopted_db_snap_in_conn(c, code, t_row, series_id, project_id)
        all_rules = adopted_snap["rules"]
        existing_cnt = _rule_limit_count_in_conn(c, code, project_id, series_id)
        scope_def = normalize_scope("project" if project_id else "series", in_project=bool(project_id))
        tasks_in_scope = _scope_tasks(c, code, t_row, series_id, project_id, scope_def)
        exc_all = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in all_rules])
        uids = [it["speaker"] for it in items if it.get("speaker")]
        if t_row["code"]:
            uids.append(t_row["code"])
        names = members._usernames_in_conn(c, uids)
    (
        active_rules, applied_map, uc_rooms, uobj, all_rules, latest_ver, analysis, orig_analysis, corr,
        active_waive_rules, waive_applied_map, active_door_rules, door_applied_map, uc_doors,
    ) = _finish_adopted_context(adopted_snap)

    proposals = []
    for it in items:
        if it.get("source_type") == "comment" and it.get("turn_id") in dismissed:
            continue
        pkind = it.get("kind") or "room"
        if _is_proposal_adopted(
            series_id, it["object_id"], it["category"], active_rules, applied_map, uc_rooms, uobj,
            pkind=pkind, rule_id=it.get("rule_id") or "",
            active_waive_rules=active_waive_rules, waive_applied_map=waive_applied_map,
            active_door_rules=active_door_rules, door_applied_map=door_applied_map, uc_doors=uc_doors,
        ):
            continue
        can_apply, reason = True, ""
        target_place = ""
        extra = {}
        prop_raw = it["proposal"]
        if pkind == "waive":
            try:
                _check_task_rule_ready(t_row)
                if existing_cnt >= PROJECT_RULE_LIMIT:
                    raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
                lver, oa, oorig, obase, tinfo, src_status = _lookup_waive_in_analysis(
                    t_row, code, all_rules, it["rule_id"], it["object_id"],
                )
                cand = _build_waive_rule_candidate(
                    t_row, series_id, project_id, lver, tinfo, scope_def, prop_raw.get("text"),
                )
                pv = _preview_waive_scope(
                    task_id, code, t_row, series_id, project_id, scope_def, tasks_in_scope,
                    all_rules, exc_all, cand, tinfo, src_status, oa, oorig, obase,
                )
                target_place = tinfo["location_text"]
                extra = {
                    "kind": "waive",
                    "rule_id": it["rule_id"],
                    "target_desc": tinfo["target_desc"],
                    "text": cand["text"],
                    "original_status": src_status,
                    "fail_count": pv["fail_count"],
                    "fail_warning": pv["fail_warning"],
                }
            except CheckRuleError as e:
                can_apply = False
                reason = e.message
                target_place = prop_raw.get("target_place") or _best_effort_room_place(
                    analysis, it["anchor"], it["object_id"], prop_raw.get("label") or ""
                )
                extra = {
                    "kind": "waive",
                    "rule_id": it["rule_id"],
                    "target_desc": prop_raw.get("target_desc") or prop_raw.get("label") or "",
                    "text": prop_raw.get("text") or "",
                    "original_status": prop_raw.get("original_status") or "",
                    "fail_count": 0,
                    "fail_warning": "",
                }
        elif pkind == "door":
            try:
                _check_task_rule_ready(t_row)
                if existing_cnt >= PROJECT_RULE_LIMIT:
                    raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
                if analysis is None or orig_analysis is None:
                    raise CheckRuleError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
                cfm = (corr or {}).get("confirm") or {}
                vw, pv, d, orig_d, target, cond, info = _lookup_door_in_analysis(
                    analysis, orig_analysis, it["object_id"],
                    confirm_data=cfm, uc_rooms=uc_rooms, uobj=uobj, raw_target=it["category"],
                )
                by_rid = {r.get("id"): r for r in (pv.get("rooms") or []) if r.get("id")}
                target_place = door_location_text(pv, orig_d, by_rid)
                extra = {"kind": "door", "door_target": target}
            except CheckRuleError as e:
                can_apply = False
                reason = e.message
                target_place = prop_raw.get("target_place") or prop_raw.get("label") or it["object_id"]
                extra = {"kind": "door", "door_target": it["category"]}
        else:
            try:
                _, _, vw, pv, r, _ = _validate_proposal_for_task(
                    t_row, project_id, existing_cnt, analysis, orig_analysis, corr, it["object_id"], it["category"]
                )
                target_place = room_location_text(pv, r)
                extra = {"kind": "room"} if prop_raw.get("source") == "model" else {}
            except CheckRuleError as e:
                can_apply = False
                reason = e.message
                target_place = prop_raw.get("target_place") or _best_effort_room_place(
                    analysis, it["anchor"], it["object_id"], prop_raw.get("label") or ""
                )
                if prop_raw.get("source") == "model":
                    extra = {"kind": "room"}

        src_type = it.get("source_type") or "comment"
        spk = it["speaker"] if src_type == "comment" else (t_row["code"] or "")
        understood = prop_raw.get("understood_text") or note_proposals.format_understood_text({
            "kind": pkind,
            "rule_id": it.get("rule_id") or "",
            "object_id": it["object_id"],
            "category": it["category"],
            "label": prop_raw.get("label") or target_place,
            "target_desc": extra.get("target_desc") or prop_raw.get("target_desc") or prop_raw.get("label") or "",
            "room_desc": prop_raw.get("room_desc") or prop_raw.get("label") or target_place,
            "door_desc": prop_raw.get("door_desc") or prop_raw.get("label") or target_place,
        })
        proposals.append({
            "id": it["id"],
            "source_type": src_type,
            "source_label": f"评论 #{it['comment_no']}" if src_type == "comment" else "问题清单备注",
            "turn_id": it.get("turn_id") or 0,
            "turn_index": it.get("turn_index") or 0,
            "thread_id": it.get("thread_id") or 0,
            "comment_no": it.get("comment_no") or 0,
            **({"feedback_id": it["feedback_id"]} if it.get("feedback_id") is not None else {}),
            "author": {"uid": spk, "username": names.get(spk, "") if spk else ""},
            "summary": _comment_summary(it["user_message"]),
            "understood_text": understood,
            "created_at": it["created_at"],
            "task_id": prop_raw.get("task_id") or task_id,
            "object_id": it["object_id"],
            "category": it["category"],
            "label": prop_raw.get("label") or "",
            "target_place": target_place,
            "can_apply": can_apply,
            "reason": reason,
            **extra,
        })
    return {"task_id": task_id, "proposals": proposals, "total": len(proposals)}


def dismiss_pending_proposal(task_id, proposal_id, code):
    """POST /api/drawing/check/{task_id}/pending-proposals/{proposal_id}/dismiss：记录已忽略（支持评论 turn_id 与问题清单备注 fb:<id>）。"""
    from . import projects
    pid_raw = str(proposal_id or "").strip()
    if pid_raw.startswith("fb:"):
        try:
            fid_int = int(pid_raw[3:])
        except (TypeError, ValueError):
            raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
        with store._lock, store._conn() as c:
            _drawing_context(c, task_id, code)
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_item_feedback'").fetchone():
                raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
            row = c.execute(
                "SELECT id, proposal_json FROM drawing_item_feedback WHERE id=? AND task_id=?",
                (fid_int, task_id),
            ).fetchone()
            if row is None or not row["proposal_json"]:
                raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
            c.execute("UPDATE drawing_item_feedback SET proposal_dismissed=1 WHERE id=? AND task_id=?", (fid_int, task_id))
        return {"ok": True, "id": f"fb:{fid_int}"}

    try:
        tid_int = int(pid_raw)
    except (TypeError, ValueError):
        raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
    now = time.time()
    with store._lock, store._conn() as c:
        _, series_id, _ = _drawing_context(c, task_id, code)
        sid = projects.find_drawing_session_in_conn(c, code, series_id)
        if not sid:
            raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
        items = _collect_window_proposal_turns_in_conn(c, sid)
        if not any(it["turn_id"] == tid_int for it in items):
            raise CheckRuleError(404, "proposal_not_found", "没有找到这条口径提议")
        ensure_schema(c)
        c.execute(
            "INSERT OR IGNORE INTO proposal_dismissals(turn_id, series_id, code, dismissed_at) VALUES (?,?,?,?)",
            (tid_int, series_id, code, now),
        )
    return {"ok": True, "id": str(tid_int)}


def apply_pending_proposals(task_id, code, body):
    """POST /api/drawing/check/{task_id}/pending-proposals/apply：勾选提议一次生效并生成单个新判定版本（支持评论与问题清单备注、三种口径）。"""
    from . import drawing_api, projects
    if not isinstance(body, dict):
        raise CheckRuleError(422, "invalid_rule", "请求体应为 JSON 对象")
    raw_ids = body.get("proposal_ids") if "proposal_ids" in body else body.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise CheckRuleError(422, "invalid_rule", "请至少选择一条核对口径提议")

    with store._lock, store._conn() as c:
        t_row, series_id, project_id = _drawing_context(c, task_id, code)
        _check_task_rule_ready(t_row)
    st = collab.stale_task(task_id, body.get("base_version"))
    if st:
        raise CheckRuleError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_version=st["latest_version"])

    with store._lock, store._conn() as c:
        sid = projects.find_drawing_session_in_conn(c, code, series_id)
        comment_items = _collect_window_proposal_turns_in_conn(c, sid) if sid else []
        fb_items = _collect_feedback_proposals_in_conn(c, task_id)
        items = comment_items + fb_items
        by_id = {it["id"]: it for it in items}
        dismissed = _dismissed_turn_ids_in_conn(c, [it["turn_id"] for it in comment_items if it.get("turn_id") is not None])
        adopted_snap = _adopted_db_snap_in_conn(c, code, t_row, series_id, project_id)
        all_rules = adopted_snap["rules"]
        existing_cnt = _rule_limit_count_in_conn(c, code, project_id, series_id)
        scope_def = normalize_scope("project" if project_id else "series", in_project=bool(project_id))
        tasks_in_scope = _scope_tasks(c, code, t_row, series_id, project_id, scope_def)
        exc_all = _load_exclusions_in_conn(c, code, [r["rule_id"] for r in all_rules])

    (
        active_rules, applied_map, uc_rooms, uobj, all_rules, latest_ver, analysis, orig_analysis, corr,
        active_waive_rules, waive_applied_map, active_door_rules, door_applied_map, uc_doors,
    ) = _finish_adopted_context(adopted_snap)
    seen_ids = set()
    req_ids = []
    for x in raw_ids:
        k = str(x).strip()
        if k and k not in seen_ids:
            seen_ids.add(k)
            req_ids.append(k)
    if not req_ids:
        raise CheckRuleError(422, "invalid_rule", "请至少选择一条核对口径提议")

    confirm_fail_all = bool(body.get("confirm_fail"))
    confirm_fail_ids = {str(x).strip() for x in (body.get("confirm_fail_ids") or []) if str(x).strip()}

    # 预先校验待采纳的不适用提议是否需要强制性条文问题二次确认（未确认时整体拒绝，不写半截口径）
    prepared_waive_cands = {}
    missing_fail_confirms = []
    for pid_str in req_ids:
        it = by_id.get(pid_str)
        if it is None or (it.get("source_type") == "comment" and it.get("turn_id") in dismissed) or it.get("kind") != "waive":
            continue
        oid, rule_id = it["object_id"], it["rule_id"]
        if _is_proposal_adopted(
            series_id, oid, it["category"], active_rules, applied_map, uc_rooms, uobj,
            pkind="waive", rule_id=rule_id, active_waive_rules=active_waive_rules, waive_applied_map=waive_applied_map,
            active_door_rules=active_door_rules, door_applied_map=door_applied_map, uc_doors=uc_doors,
        ):
            continue
        try:
            _check_task_rule_ready(t_row)
            if existing_cnt >= PROJECT_RULE_LIMIT:
                raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
            lver, oa, oorig, obase, tinfo, src_status = _lookup_waive_in_analysis(
                t_row, code, all_rules, rule_id, oid,
            )
            cand = _build_waive_rule_candidate(
                t_row, series_id, project_id, lver, tinfo, scope_def, it["proposal"].get("text"),
            )
            pv = _preview_waive_scope(
                task_id, code, t_row, series_id, project_id, scope_def, tasks_in_scope,
                all_rules, exc_all, cand, tinfo, src_status, oa, oorig, obase,
            )
            if pv["fail_count"] > 0 and not (confirm_fail_all or pid_str in confirm_fail_ids):
                missing_fail_confirms.append(pid_str)
            prepared_waive_cands[pid_str] = (cand, pv)
        except CheckRuleError as e:
            prepared_waive_cands[pid_str] = e
    if missing_fail_confirms:
        raise CheckRuleError(
            422, "confirm_fail_required",
            "勾选的不适用口径提议将把强制性条文问题改为未发现问题，请单独勾选确认后再生效",
            fail_proposal_ids=missing_fail_confirms,
        )

    created_rules = []
    applied_proposals = []
    skipped_proposals = []
    extra_confirm = {}
    batch_pairs = set()
    batch_uc_rooms = dict(uc_rooms or {})

    # 同一批里先建 room / waive、后建 door：若同户型有未确定房间在同一批里归类，门口径生成的户型构成与随后一次重判一致
    ordered_req_ids = [
        pid for pid in req_ids if (by_id.get(pid) or {}).get("kind") != "door"
    ] + [
        pid for pid in req_ids if (by_id.get(pid) or {}).get("kind") == "door"
    ]

    for pid_str in ordered_req_ids:
        it = by_id.get(pid_str)
        if it is None or (it.get("source_type") == "comment" and it.get("turn_id") in dismissed):
            skipped_proposals.append({"id": pid_str, "reason": "提议不存在或已忽略"})
            continue
        pkind = it.get("kind") or "room"
        oid, cat = it["object_id"], it["category"]
        if (pkind, oid, cat) in batch_pairs or _is_proposal_adopted(
            series_id, oid, cat, active_rules, applied_map, uc_rooms, uobj,
            pkind=pkind, rule_id=it.get("rule_id") or "", active_waive_rules=active_waive_rules, waive_applied_map=waive_applied_map,
            active_door_rules=active_door_rules, door_applied_map=door_applied_map, uc_doors=uc_doors,
        ):
            skipped_proposals.append({"id": pid_str, "object_id": oid, "category": cat, "reason": "该位置已按此口径生效"})
            continue
        if pkind == "waive":
            prep = prepared_waive_cands.get(pid_str)
            if isinstance(prep, CheckRuleError):
                skipped_proposals.append({"id": pid_str, "object_id": oid, "category": cat, "reason": prep.message})
                continue
            cand, _pv = prep
            if existing_cnt >= PROJECT_RULE_LIMIT:
                skipped_proposals.append({"id": pid_str, "object_id": oid, "category": cat, "reason": f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条"})
                continue
            with store._lock, store._conn() as c:
                _insert_rule_in_conn(c, code, cand)
            existing_cnt += 1
            batch_pairs.add((pkind, oid, cat))
            _record_rule_event(cand, code, "rule_create", "给出核对口径", {"task_id": task_id, "file_name": t_row["file_name"]})
            created_rules.append(cand)
            applied_proposals.append({"id": pid_str, "rule_id": cand["rule_id"], "object_id": oid, "category": cat, "kind": "waive"})
            continue
        if pkind == "door":
            try:
                _check_task_rule_ready(t_row)
                if existing_cnt >= PROJECT_RULE_LIMIT:
                    raise CheckRuleError(409, "rule_limit", f"每个项目的核对口径最多 {PROJECT_RULE_LIMIT} 条")
                if analysis is None or orig_analysis is None:
                    raise CheckRuleError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
                cfm = (corr or {}).get("confirm") or {}
                vw, pv, d, orig_d, target, cond, info = _lookup_door_in_analysis(
                    analysis, orig_analysis, oid,
                    confirm_data=cfm, uc_rooms=batch_uc_rooms, uobj=uobj, raw_target=cat,
                )
                cand = _build_door_rule_candidate(t_row, series_id, project_id, latest_ver, vw, pv, d, orig_d, target, cond, info, scope_def, None)
                with store._lock, store._conn() as c:
                    _insert_rule_in_conn(c, code, cand)
                existing_cnt += 1
                batch_pairs.add((pkind, oid, target))
                _record_rule_event(cand, code, "rule_create", "给出核对口径", {"task_id": task_id, "file_name": t_row["file_name"]})
                created_rules.append(cand)
                applied_proposals.append({"id": pid_str, "rule_id": cand["rule_id"], "object_id": oid, "category": target, "kind": "door"})
            except CheckRuleError as e:
                skipped_proposals.append({"id": pid_str, "object_id": oid, "category": cat, "reason": e.message})
            continue
        try:
            category, scope, vw, pv, r, orig_r = _validate_proposal_for_task(
                t_row, project_id, existing_cnt, analysis, orig_analysis, corr, oid, cat
            )
            cand = _build_rule_candidate(t_row, series_id, project_id, latest_ver, vw, pv, r, category, scope, None, uc_rooms, uobj)
            nb_map = _view_neighbors(pv, uc_rooms=uc_rooms, uobj=uobj)
            mst, _ = _match_room_against_rule(pv, r, orig_r, cand, nb_map, uc_rooms, uobj, {}, set())
            if mst != "matched":
                extra_confirm[oid] = {"confirm": True, "category": category}
            batch_uc_rooms[oid] = {"confirm": True, "category": category}
            with store._lock, store._conn() as c:
                _insert_rule_in_conn(c, code, cand)
            existing_cnt += 1
            batch_pairs.add((pkind, oid, category))
            _record_rule_event(cand, code, "rule_create", "给出核对口径", {"task_id": task_id, "file_name": t_row["file_name"]})
            created_rules.append(cand)
            applied_proposals.append({"id": pid_str, "rule_id": cand["rule_id"], "object_id": oid, "category": category})
        except CheckRuleError as e:
            skipped_proposals.append({"id": pid_str, "object_id": oid, "category": cat, "reason": e.message})

    affected, skipped_tasks = [], []
    if created_rules:
        _rejudge_single_task(task_id, code, extra_confirm_rooms=extra_confirm or None)
        if project_id and any(ru["scope"] == "project" for ru in created_rules):
            affected, skipped_tasks = _rejudge_other_tasks(code, project_id, "project", source_task_id=task_id)

    payload = drawing_api.task_payload(task_id, code)
    return {
        **payload,
        "applied_proposals": applied_proposals,
        "skipped_proposals": skipped_proposals,
        "rules": [rule_with_stats(ru["rule_id"], code) for ru in created_rules],
        "affected_tasks": affected,
        "skipped_tasks": skipped_tasks,
    }
