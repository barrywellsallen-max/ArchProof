# -*- coding: utf-8 -*-
"""阶段 5 任务 ②：共同修改（docs/阶段5方案_多人协作.md 第 5、7 节）。

三件事，全部只在 agent/ 的接口层做，不碰 drawing/ 的判定与结论文字的生成：
1. 冲突检查：提交类接口带可选的 base_version（图纸判定版本）/ base_updated_at（项目信息），服务端发现已有更新的修改 → 409 stale_version，不写库、不计次数。
2. 记下"谁做的"：确认功能格局时每个被确认 / 修改的房间、门、边界的确认人（corrections_json.confirm_by）；判定版本的提交人（drawing_versions.actor）。
3. 按看的人改写"你"：存库的结果、说明里写的永远是生成时的"依据你确认的…"；接口返回时，若确认 / 给出口径的人不是看的人，改写成"依据 X 确认的…"。
   只有项目有其他成员时才改写（单成员项目、不在项目里、本地单用户模式一律原样，返回体逐字节不变）。

本模块不写业务表，只读；带 _in_conn 的函数在调用方已持 store._lock 的连接里用（store._lock 不可重入）。
"""
import json
import re

from . import auth, members, mode, store

UNKNOWN = "项目成员"          # 旧数据没有记录是谁做的
STALE_CODE = "stale_version"


# ======================================================================
# 工具
# ======================================================================
def _hhmm(ts):
    from datetime import datetime
    try:
        return datetime.fromtimestamp(float(ts), auth.BJ).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _uniq(seq):
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def display_name(uid, names):
    return (names.get(uid) or UNKNOWN) if uid else UNKNOWN


# ======================================================================
# 1. 冲突检查
# ======================================================================
def parse_base_version(v):
    """base_version 只接受非负整数（布尔与其他类型当作没带，保持旧请求的行为）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def stale_task(task_id, base_version):
    """任务当前最新判定版本比 base_version 新 → {message, by, at, latest_version}；否则（含没带 base_version）None。"""
    bv = parse_base_version(base_version)
    if bv is None:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT version, actor, created_at FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
                        (task_id,)).fetchone()
        if row is None or (row["version"] or 0) <= bv:
            return None
        names = members._usernames_in_conn(c, [row["actor"]])
    by = display_name(row["actor"], names)
    return {"message": f"这份图纸已被 {by} 在 {_hhmm(row['created_at'])} 修改，请刷新后再提交",
            "by": by, "at": row["created_at"], "latest_version": row["version"]}


def stale_project_info(project_id, base_updated_at):
    """项目信息自 base_updated_at（页面上项目的 updated_at）之后被改过 → {message, by, at, latest_updated_at}；否则 None。
    只看"项目信息"的改动（操作记录里 kind = project_info 的最新一条记着改后的 updated_at）：窗口新建、对话落库也会刷新项目的 updated_at，
    不算项目信息被改。"""
    if base_updated_at is None or isinstance(base_updated_at, bool):
        return None
    try:
        base = float(base_updated_at)
    except (TypeError, ValueError):
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT uid, target_json, created_at FROM project_events WHERE project_id=? AND kind='project_info' "
                        "ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
        if row is None:
            return None
        try:
            upd = float((json.loads(row["target_json"] or "{}")).get("updated_at") or 0)
        except (TypeError, ValueError):
            upd = 0.0
        if upd <= base + 1e-6:
            return None
        names = members._usernames_in_conn(c, [row["uid"]])
    by = display_name(row["uid"], names)
    return {"message": f"项目信息已被 {by} 在 {_hhmm(row['created_at'])} 修改，请刷新后再提交",
            "by": by, "at": row["created_at"], "latest_updated_at": upd}


# ======================================================================
# 2. 记下"谁做的"
# ======================================================================
def _poly_items(pg):
    """边界修改 {adjust, split, merge} → [(kind, 主键 oid 列表, item)]。"""
    out = []
    for kind, items in (pg or {}).items():
        for it in items or []:
            if not isinstance(it, dict):
                continue
            oids = list(it.get("object_ids") or []) if kind == "merge" else ([it["object_id"]] if it.get("object_id") else [])
            out.append((kind, oids, it))
    return out


_CARRY_KEYS = {"carried", "carried_from"}


def _strip(it):
    return json.dumps({k: v for k, v in it.items() if k not in _CARRY_KEYS}, sort_keys=True, ensure_ascii=False, default=str)


def _entry_key(kind, rec):
    if kind == "rooms":
        return (rec.get("category"), rec.get("name") or None)
    return (tuple(rec.get("sides") or []), rec.get("opens_to"))


def compute_confirm_by(prev_corr, new_cfm, actor, carried=None):
    """提交确认时，新确认集合里每个房间 / 门 / 边界修改的确认人：{"rooms": {oid: uid}, "doors": {...}, "polygons": {oid: uid}}。
    规则：和上一个判定版本里相同的条目保留原来的人（前端每次提交完整集合，没动的不能算成这次提交人做的）；
    沿用第 N−1 版的确认保留原来的人（carried["by"]）；其余记为提交人。原来就没记录的写空串（= 未知，显示为"项目成员"）。"""
    prev_corr = prev_corr or {}
    prev_cfm = prev_corr.get("confirm") or {}
    prev_by = prev_corr.get("confirm_by") or {}
    car_by = (carried or {}).get("by") or {}
    out = {"rooms": {}, "doors": {}, "polygons": {}}
    for kind in ("rooms", "doors"):
        old_map, pby, cby = prev_cfm.get(kind) or {}, prev_by.get(kind) or {}, car_by.get(kind) or {}
        for oid, rec in (new_cfm.get(kind) or {}).items():
            old = old_map.get(oid)
            same = old is not None and _entry_key(kind, old) == _entry_key(kind, rec)
            if same and oid in pby:
                out[kind][oid] = pby[oid]
            elif rec.get("carried"):
                out[kind][oid] = cby.get(oid, "")
            elif same:
                out[kind][oid] = ""
            else:
                out[kind][oid] = actor
    old_items = {}
    for kind, oids, it in _poly_items(prev_cfm.get("polygons")):
        old_items[(kind, tuple(oids))] = _strip(it)
    pby, cby = prev_by.get("polygons") or {}, car_by.get("polygons") or {}
    for kind, oids, it in _poly_items(new_cfm.get("polygons")):
        same = old_items.get((kind, tuple(oids))) == _strip(it)
        for oid in oids:
            if same and oid in pby:
                out["polygons"][oid] = pby[oid]
            elif it.get("carried"):
                out["polygons"][oid] = cby.get(oid, "")
            elif same:
                out["polygons"][oid] = ""
            else:
                out["polygons"][oid] = actor
    return out


def version_confirm_by(task_id, version):
    """某个判定版本的 confirm_by（旧数据、没有这一版返回 {}）。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=?", (task_id, version)).fetchone()
    try:
        return (json.loads(row["corrections_json"] or "{}") if row else {}).get("confirm_by") or {}
    except ValueError:
        return {}


def change_counts(prev_corr, new_cfm, by_map, actor):
    """这次提交"改了多少"：本次提交人新做的（by == actor 且和上一版不同）房间 / 门 / 边界修改条数 → (rooms, doors, polygons)。"""
    n_r = sum(1 for oid, u in (by_map.get("rooms") or {}).items() if u == actor)
    n_d = sum(1 for oid, u in (by_map.get("doors") or {}).items() if u == actor)
    seen, n_p = set(), 0
    for kind, oids, it in _poly_items(new_cfm.get("polygons")):
        key = (kind, tuple(oids))
        if key not in seen and any((by_map.get("polygons") or {}).get(o) == actor for o in oids):
            seen.add(key)
            n_p += 1
    return n_r, n_d, n_p


# ======================================================================
# 3. 按看的人改写"你"
# ======================================================================
_W = r"(?P<w>[^\s，。；：（）「」、]+?(?:、[^\s，。；：（）「」、]+?)*)"
# (范围, 前文, 后文)：范围 c = 确认，e = 边界修改，r = 核对口径，x = 单处排除，v = 判定版本标签
_PHRASES = [
    ("c", r"依据", r"的确认"),
    ("c", r"依据", r"确认的"),
    ("c", r"沿用第 \d+ 版", r"的确认"),
    ("c", r"沿用上一版", r"的确认"),
    ("c", r"", r"已逐个确认，优先按"),
    ("c", r"优先按", r"的确认"),
    ("e", r"依据", r"修改的边界"),
    ("e", r"", r"(?:修改后|切分后|合并后)"),
    ("e", r"按", r"画的边界计算"),
    ("e", r"按", r"修改的边界重建"),
    ("r", r"按", r"在「"),
    ("r", r"按", r"的核对口径"),
    ("r", r"", r"在这里给出的口径"),
    ("x", r"", r"排除了这处"),
    ("c", r"(?:正在)?已?按", r"的要求处理"),
    ("c", r"依据", r"的评论"),
    ("v", r"依据", r"的确认（第"),
]
_PAT = [(k, re.compile(rf"(?P<pre>{pre})(?P<sp1> ?){_W} ?(?P<post>{post})")) for k, pre, post in _PHRASES]


def _tokens_for(uids, viewer, names):
    toks = []
    for u in _uniq(uids):
        t = "你" if (u and u == viewer) else display_name(u, names)
        if t not in toks:
            toks.append(t)
    return toks


def _render(tokens, lead=True):
    """槽位的写法：只有"你"或"项目成员"时紧贴前后文字；用户名（含"你、甲"这样的列表）前后各空一格，句首的槽位（没有前文）前面不加。"""
    j = "、".join(tokens)
    if tokens == ["你"] or tokens == [UNKNOWN]:
        return j
    return (" " if lead else "") + j + " "


def _sub_phrase(pat, text, new_tokens):
    """把匹配到的"你"槽位换成 new_tokens（只有槽位里确有"你"才改）。"""
    def fn(m):
        toks = m.group("w").split("、")
        if "你" not in toks:
            return m.group(0)
        out = []
        for t in toks:
            for x in (new_tokens if t == "你" else [t]):
                if x not in out:
                    out.append(x)
        lead = bool(m.group("pre"))
        return m.group("pre") + ("" if lead else m.group("sp1")) + _render(out, lead) + m.group("post")
    return pat.sub(fn, text)


class AttrCtx:
    """一份图纸某个判定版本 / 一页确认页的"这件事是谁做的"索引 + 看的人。"""

    def __init__(self, viewer, names, rooms_by=None, doors_by=None, door_sides=None, poly_by=None, poly_oids=None,
                 rule_giver=None, excl=None, actors=None, version=None, default=None):
        self.viewer, self.names = viewer, names
        self.rooms_by, self.doors_by = rooms_by or {}, doors_by or {}
        self.door_sides, self.poly_by, self.poly_oids = door_sides or {}, poly_by or {}, set(poly_oids or [])
        self.rule_giver, self.excl = rule_giver or {}, excl or {}
        self.actors, self.version = actors or {}, version
        self.default = default or {}

    # ---- 归因
    def confirm_for(self, oid):
        if oid in self.rooms_by:
            return [self.rooms_by[oid]]
        if oid in self.doors_by:
            out = [self.doors_by[oid]]
            out += [self.rooms_by[s] for s in self.door_sides.get(oid, []) if s in self.rooms_by]
            return out
        return None

    def edit_for(self, oid):
        base = re.sub(r"-s\d+$", "", oid)
        for k in (oid, base):
            if k in self.poly_by:
                return [self.poly_by[k]]
        if oid in self.poly_oids or base in self.poly_oids:
            return [""]
        return None

    def scope_for(self, node, parent):
        oid = node.get("object_id") or node.get("room_object_id") or node.get("door_object_id")
        cr = node.get("check_rule")
        rid = node.get("check_rule_id") or node.get("rule_id") or (cr.get("rule_id") if isinstance(cr, dict) else None)
        new = None
        if isinstance(oid, str):
            c, e = self.confirm_for(oid), self.edit_for(oid)
            if c is not None or e is not None:
                new = dict(parent)
                if c is not None:
                    new["c"] = c
                if e is not None:
                    new["e"] = e
        if isinstance(rid, str) and rid in self.rule_giver:
            new = new if new is not None else dict(parent)
            new["r"] = [self.rule_giver[rid]]
            if isinstance(oid, str) and (rid, oid) in self.excl:
                new["x"] = [self.excl[(rid, oid)]]
        return new if new is not None else parent

    # ---- 改写
    def text(self, s, scope):
        if "你" not in s:
            return s
        for k, pat in _PAT:
            uids = scope.get(k)
            if not uids:
                continue
            toks = _tokens_for(uids, self.viewer, self.names)
            if toks == ["你"]:
                continue
            s = _sub_phrase(pat, s, toks)
        return s

    def tree(self, node, scope=None):
        """就地改写整棵 JSON（字典 / 列表里的字符串）；返回 node。"""
        scope = self.default if scope is None else scope
        if isinstance(node, str):
            return self.text(node, scope)
        if isinstance(node, list):
            for i, x in enumerate(node):
                if isinstance(x, (str, dict, list)):
                    node[i] = self.tree(x, scope)
            return node
        if isinstance(node, dict):
            sc = self.scope_for(node, scope)
            for k, v in list(node.items()):
                if isinstance(v, (str, dict, list)):
                    node[k] = self.tree(v, sc)
            return node
        return node

    def kind_label(self, kind, version):
        """版本标签（"依据你的确认（第 n 次）"）按这个版本的提交人改写。"""
        if not isinstance(kind, str):
            return kind
        actor = self.actors.get(version)
        return self.text(kind, {"v": [actor or ""]}) if "你" in kind else kind

    def given_by_of(self, rule_id):
        """口径 rule_id 的给出人 {uid, username}（与 GET …/check-rules 的 given_by 同形状）；不是本项目的口径返回 None。"""
        if rule_id not in self.rule_giver:
            return None
        return author_of(self.rule_giver[rule_id], self.names)

    def add_given_by(self, cr):
        """阶段 5 任务 ④：结果摘要 result.check_rules 的 rules[] 与 applied_items[] 每条多 given_by（结构化给出人，前端不再从注明文字里解析）。就地改。"""
        if not isinstance(cr, dict):
            return cr
        for key in ("rules", "applied_items"):
            for it in cr.get(key) or []:
                g = self.given_by_of(it.get("rule_id")) if isinstance(it, dict) else None
                if g is not None:
                    it["given_by"] = g
        return cr

    def confirmed_by_name(self, uids):
        """layout 的 confirmed_by：用户名（多人用"、"连接；未知写"项目成员"）。"""
        return "、".join(_uniq(display_name(u, self.names) for u in uids))


def _scan_rule_ids(node, found):
    if isinstance(node, dict):
        for k in ("rule_id", "check_rule_id"):
            v = node.get(k)
            if isinstance(v, str):
                found.add(v)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _scan_rule_ids(v, found)
    elif isinstance(node, list):
        for v in node:
            if isinstance(v, (dict, list)):
                _scan_rule_ids(v, found)


def build_ctx(task_id, viewer, version=None, carried=None, result=None):
    """某个判定版本（version 为空 = 最新一版）的归因索引；不需要改写（不在项目里 / 单成员项目 / 本地模式 / 没有看的人）返回 None。
    carried：待确认页里沿用第 N−1 版的预填（carried_json），其 "by" 提供沿用项的确认人。result：要改写的结果（用来缩小口径给出人的默认范围）。"""
    if mode.is_local() or not viewer:
        return None
    with store._lock, store._conn() as c:
        t = c.execute("SELECT task_id, series_id FROM drawing_tasks WHERE task_id=?", (task_id[:64],)).fetchone()
        if t is None:
            return None
        sid = t["series_id"] or t["task_id"]
        pid = members.project_of_series_in_conn(c, sid)
        if not pid or members.member_count_in_conn(c, pid) <= 1:
            return None
        vrows = c.execute("SELECT version, actor, corrections_json FROM drawing_versions WHERE task_id=? ORDER BY version", (task_id,)).fetchall()
        rrows = c.execute("SELECT rule_id, code FROM check_rules WHERE project_id=? OR (COALESCE(project_id, '')='' AND source_series_id=?)",
                          (pid, sid)).fetchall()
        erows = c.execute("SELECT rule_id, room_object_id, code FROM check_rule_exclusions WHERE series_id=?", (sid,)).fetchall()
        actors = {r["version"]: (r["actor"] or "") for r in vrows}
        want = version if version is not None else (vrows[-1]["version"] if vrows else 0)
        corr = {}
        for r in vrows:
            if r["version"] == want:
                try:
                    corr = json.loads(r["corrections_json"] or "{}") or {}
                except ValueError:
                    corr = {}
        uids = {viewer} | set(actors.values()) | {r["code"] for r in rrows} | {r["code"] for r in erows}
        cfm, cby = corr.get("confirm") or {}, corr.get("confirm_by") or {}
        car_by = (carried or {}).get("by") or {}
        uids |= {u for m in list(cby.values()) + list(car_by.values()) if isinstance(m, dict) for u in m.values() if u}
        names = members._usernames_in_conn(c, uids)

    rooms_by = {oid: (cby.get("rooms") or {}).get(oid, "") for oid in (cfm.get("rooms") or {})}
    doors_by = {oid: (cby.get("doors") or {}).get(oid, "") for oid in (cfm.get("doors") or {})}
    for oid in ((carried or {}).get("rooms") or {}):
        rooms_by.setdefault(oid, (car_by.get("rooms") or {}).get(oid, ""))
    for oid in ((carried or {}).get("doors") or {}):
        doors_by.setdefault(oid, (car_by.get("doors") or {}).get(oid, ""))
    door_sides = {oid: [s for s in (rec.get("sides") or [])] for oid, rec in {**((carried or {}).get("doors") or {}), **(cfm.get("doors") or {})}.items()}
    poly_oids, poly_by = set(), {}
    for pg, by_src in ((cfm.get("polygons"), cby.get("polygons") or {}), ((carried or {}).get("polygons"), car_by.get("polygons") or {})):
        for _kind, oids, _it in _poly_items(pg):
            for o in oids:
                poly_oids.add(o)
                if o in by_src:
                    poly_by.setdefault(o, by_src[o])
    for o in list(poly_oids):
        poly_by.setdefault(o, "")
    rule_giver = {r["rule_id"]: r["code"] for r in rrows}
    excl = {(r["rule_id"], r["room_object_id"]): r["code"] for r in erows}

    found = set()
    if result is not None:
        _scan_rule_ids(result, found)
    used_givers = _uniq(rule_giver[r] for r in sorted(found) if r in rule_giver) or _uniq(rule_giver.values())
    default = {
        "c": _uniq(list(rooms_by.values()) + list(doors_by.values())) or [""],
        "e": _uniq(poly_by.values()) or [""],
        "r": used_givers or [""],
        "x": _uniq(excl.values()) or [""],
        "v": [actors.get(want) or ""],
    }
    return AttrCtx(viewer, names, rooms_by, doors_by, door_sides, poly_by, poly_oids, rule_giver, excl, actors, want, default)


def rewrite_result_payload(out, task_id, viewer, want):
    """任务详情 /api/drawing/check/{id}（task_payload 的返回体）按看的人改写：版本列表的 kind 标签、result 里的结论与说明。就地改，返回 out。"""
    res = out.get("result")
    ctx = build_ctx(task_id, viewer, want, result=res)
    if ctx is None:
        return out
    for v in out.get("versions") or []:
        v["kind"] = ctx.kind_label(v.get("kind"), v.get("version"))
    if isinstance(res, dict):
        ctx.tree(res)
        ctx.add_given_by(res.get("check_rules"))
    return out


def rewrite_tree_for(obj, task_id, viewer, version=None):
    """任意返回体（批注页、口径位置清单……）按看的人改写；不需要改写时原样返回。"""
    ctx = build_ctx(task_id, viewer, version, result=obj)
    if ctx is None:
        return obj
    return ctx.tree(obj)


def rewrite_layout(out, task_id, viewer, version, carried):
    """/layout 的返回体：why 等说明按看的人改写；共享项目里房间 / 门加 confirmed_by（用户名）。状态枚举（"你已确认"）不改。"""
    ctx = build_ctx(task_id, viewer, version, carried=carried)
    if ctx is None:
        return out
    for r in out.get("rooms") or []:
        oid = r.get("object_id")
        uids = None
        cr = r.get("check_rule")
        if isinstance(cr, dict) and cr.get("rule_id") in ctx.rule_giver:
            uids = [ctx.rule_giver[cr["rule_id"]]]
        elif r.get("state") == "你已确认" or r.get("carried"):
            uids = ctx.confirm_for(oid) or ctx.edit_for(oid)
        if uids:
            r["confirmed_by"] = ctx.confirmed_by_name(uids)
    for d in out.get("doors") or []:
        uids = None
        cr = d.get("check_rule")
        if isinstance(cr, dict) and cr.get("rule_id") in ctx.rule_giver:
            uids = [ctx.rule_giver[cr["rule_id"]]]
        elif d.get("confirmed") or d.get("carried"):
            uids = ctx.confirm_for(d.get("object_id"))
        if uids:
            d["confirmed_by"] = ctx.confirmed_by_name(uids)
    ctx.tree(out)
    return out


# ======================================================================
# 4. 评论作者
# ======================================================================
def shared_drawing_window(s):
    """会话是不是"有其他成员的项目里的图纸窗口"（评论作者只在这种窗口里出现）。"""
    if mode.is_local() or not members.is_shared_window(s):
        return False
    with store._lock, store._conn() as c:
        return members.member_count_in_conn(c, s["project_id"]) > 1


def author_of(uid, names):
    return {"uid": uid, "username": names.get(uid, "") if uid else ""}


def names_for(uids):
    with store._lock, store._conn() as c:
        return members._usernames_in_conn(c, [u for u in uids if u])


def other_voice(obj, speaker, viewer, names):
    """别人（speaker）的轮次里存的"你"指的是 speaker：看的人不是 speaker 时，把那几句话里的"你"换成 speaker 的用户名。就地改，返回 obj。"""
    if not speaker or speaker == viewer:
        return obj
    ctx = AttrCtx(viewer, names)
    scope = {k: [speaker] for k in "cerxv"}
    return ctx.tree(obj, scope)


def rewrite_items_by_task(out, viewer):
    """核对口径的位置清单（applied / not_applied / excluded / conflicts）：每条按它所在图纸任务的归因改写（"按你在…""你排除了这处"等）。就地改，返回 out。"""
    cache = {}
    for key in ("applied", "not_applied", "excluded", "conflicts"):
        for it in out.get(key) or []:
            tid = it.get("task_id") if isinstance(it, dict) else None
            if not tid:
                continue
            if tid not in cache:
                cache[tid] = build_ctx(tid, viewer)
            if cache[tid] is not None:
                cache[tid].tree(it)
    return out
