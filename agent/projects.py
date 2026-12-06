# -*- coding: utf-8 -*-
"""阶段 2 任务 ②：项目、左栏窗口列表、窗口移入项目与项目级联删除。

口径见 docs/阶段2方案_项目制与项目记忆.md 第 3、5 节：
- 项目归属按 owner（用户编号 uid，本地模式为 LOCAL）校验；不是自己的或已删除的一律按不存在处理（404）；
  阶段 5 任务 ① 起"自己的"扩大为"项目成员"（members.access）：所有者与未被移除的成员能访问，其余仍是 404；
- 窗口范围：本人、未删除、且（有至少一轮对话 或 kind='drawing'）；
- 删除项目时检查是否有图纸在排队或检查中（409 drawing_running），否则项目、其中窗口标 deleted=1，图纸窗口按系列立即清除结果与文件；
- 项目内窗口（project_id 非空、项目未删除、info_mismatch=0）读写 projects.info_json。
"""
import json
import time
import uuid
from pathlib import Path

from retrieval.qa.project_context import FIELDS, clean as clean_project

from . import check_rules, collab, events, members, memory, project, store

NAME_MAX = 40
DESC_MAX = 200


class ProjectError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def normalize_info(info):
    """只接受项目信息 6 个字段，经 project.merge 规范化后返回。"""
    if info is None:
        return {}
    if not isinstance(info, dict):
        raise ProjectError(400, "invalid_input", "项目信息格式不正确")
    filtered = {k: v for k, v in info.items() if k in FIELDS}
    normalized, _ = project.merge({}, filtered)
    return normalized


def drawing_title(file_name, revision=1):
    """图纸窗口标题：文件名去后缀 · 第 N 版。"""
    stem = Path(file_name or "drawing.dwg").stem or "未命名图纸"
    return f"{stem} · 第 {int(revision or 1)} 版"


def _fmt_info_val(field, v):
    return f"{v} m" if field == "建筑高度" and v is not None else str(v)


def info_event_summary(changes):
    """操作记录里"改项目信息"的一句话，只写变了的字段："项目信息：建筑高度 79.5 m → 79.8 m；层数 18 → 20"。changes：[{字段, 原值, 新值}]。"""
    parts = []
    for c in changes:
        f, old, new = c["字段"], c.get("原值"), c.get("新值")
        if new is None:
            parts.append(f"{f} 已清除")
        elif old is None:
            parts.append(f"{f} {_fmt_info_val(f, new)}")
        else:
            parts.append(f"{f} {_fmt_info_val(f, old)} → {_fmt_info_val(f, new)}")
    return "项目信息：" + "；".join(parts) if parts else ""


def _info_diff(old, new):
    out = []
    for f in FIELDS:
        if old.get(f) != new.get(f):
            out.append({"字段": f, "原值": old.get(f), "新值": new.get(f)})
    return out


def raise_if_info_stale(project_id, base_updated_at):
    """阶段 5 任务 ②：改项目信息的请求带了 base_updated_at（页面上项目的 updated_at），而项目信息已被改过 → 409 stale_version。没带照旧。"""
    st = collab.stale_project_info(project_id, base_updated_at)
    if st:
        raise ProjectError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_updated_at=st["latest_updated_at"])


def _row_to_project(row):
    try:
        info = clean_project(json.loads(row["info_json"] or "{}"))
    except ValueError:
        info = {}
    out = {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] or "",
        "info": info,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if "is_demo" in row.keys() and row["is_demo"]:
        out["demo"] = True
    return out


def _check_name(name):
    n = (name or "").strip()
    if not (1 <= len(n) <= NAME_MAX):
        raise ProjectError(400, "invalid_input", f"项目名称需为 1–{NAME_MAX} 个字")
    return n


def _check_desc(description):
    d = (description or "").strip()
    if len(d) > DESC_MAX:
        raise ProjectError(400, "invalid_input", f"项目说明不能超过 {DESC_MAX} 个字")
    return d


def get_project(project_id, owner):
    """返回 owner（访问人）能访问的未删除项目字典（所有者或成员），不存在、已删除或不是成员返回 None。"""
    if not project_id:
        return None
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, owner, project_id) is None:
            return None
        row = c.execute(
            "SELECT * FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
    return _row_to_project(row) if row else None


def active_project_for_session(s):
    """若会话当前'在项目里'（project_id 非空、项目未删除且 info_mismatch=0），返回项目字典（含 owner）；否则返回 None。"""
    if not s or not s.get("project_id") or s.get("info_mismatch"):
        return None
    owner = s.get("invite_code") or ""
    with store._lock, store._conn() as c:
        if owner and members.access_in_conn(c, owner, s["project_id"]) is None:     # 窗口所有人须是项目成员（成员的窗口在项目里照常读写项目信息）
            return None
        row = c.execute(
            "SELECT * FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (s["project_id"],),
        ).fetchone()
    if not row:
        return None
    out = _row_to_project(row)
    out["owner"] = row["owner"]
    return out


def touch_project(project_id):
    if not project_id:
        return
    with store._lock, store._conn() as c:
        c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (time.time(), project_id))


def _query_windows(c, owner, project_id=None, ungrouped=False):
    """项目里：本人的窗口 + 项目里全部图纸窗口（图纸窗口按项目共享，成员上传的也在内；规范检索窗口仍只看本人）；不在项目里：只看本人。
    单成员项目里所有窗口都是所有者的，结果与原来相同。"""
    sql = (
        "SELECT s.id, COALESCE(s.kind, 'qa') AS kind, s.title, s.custom_title, s.updated_at, COALESCE(s.info_mismatch, 0) AS info_mismatch, "
        "(SELECT user_message FROM turns t WHERE t.session_id = s.id ORDER BY idx LIMIT 1) AS first_msg "
        "FROM sessions s WHERE "
        + ("(s.invite_code = ? OR COALESCE(s.kind, 'qa') = 'drawing')" if project_id is not None else "s.invite_code = ?") +
        " AND COALESCE(s.deleted, 0) = 0 "
        "AND ((SELECT COUNT(*) FROM turns t WHERE t.session_id = s.id) > 0 OR COALESCE(s.kind, 'qa') = 'drawing')"
    )
    args = [owner]
    if project_id is not None:
        sql += " AND s.project_id = ?"
        args.append(project_id)
    elif ungrouped:
        sql += " AND COALESCE(s.project_id, '') = ''"
    sql += " ORDER BY s.updated_at DESC, s.created_at DESC, s.rowid DESC"
    rows = c.execute(sql, tuple(args)).fetchall()
    shared = project_id is not None and members.member_count_in_conn(c, project_id) > 1     # 阶段 5 任务 ④：只有项目有其他成员时，图纸窗口才多 uploader
    out = []
    for r in rows:
        item = {
            "id": r["id"],
            "kind": r["kind"] or "qa",
            "title": r["custom_title"] if r["custom_title"] else (r["title"] if r["title"] else (r["first_msg"] or "")[:30]),
            "updated_at": r["updated_at"],
            "info_mismatch": bool(r["info_mismatch"]),
        }
        if r["custom_title"]:
            item["custom"] = True
        if item["kind"] == "drawing":
            srow = c.execute("SELECT drawing_series_id FROM sessions WHERE id=?", (r["id"],)).fetchone()
            sid = srow["drawing_series_id"] if srow else None
            if shared:
                up = members.first_uploader_in_conn(c, sid) if sid else None
                item["uploader"] = {"uid": up or "", "username": members._usernames_in_conn(c, [up]).get(up, "") if up else ""}
            if sid:
                cols = {col[1] for col in c.execute("PRAGMA table_info(drawing_tasks)")}
                sel = "status, purged, confirm_status" if "confirm_status" in cols else "status, purged, NULL AS confirm_status"
                latest = c.execute(
                    f"SELECT {sel} FROM drawing_tasks "
                    "WHERE COALESCE(series_id, task_id)=? "
                    "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if latest and latest["status"] == "done" and not latest["purged"] and latest["confirm_status"] == "pending":
                    item["pending_confirm"] = True
        out.append(item)
    return out


def sidebar(owner):
    """左栏数据：按 updated_at 倒序的项目列表（含各自窗口）+ 未放入项目的窗口。"""
    with store._lock, store._conn() as c:
        prows = c.execute(
            "SELECT id, name, updated_at, COALESCE(is_demo, 0) AS is_demo FROM projects "
            "WHERE (owner=? OR id IN (SELECT project_id FROM project_members WHERE uid=? AND role='member' AND removed_at IS NULL)) "
            "AND COALESCE(deleted, 0)=0 "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
            (owner, owner),
        ).fetchall()
        projects_out = [
            {
                "id": p["id"],
                "name": p["name"],
                "updated_at": p["updated_at"],
                "windows": _query_windows(c, owner, project_id=p["id"]),
                **({"demo": True} if p["is_demo"] else {}),
                **members.project_flags_in_conn(c, p["id"], owner),     # 只有项目有其他成员时才多 shared / role / member_count
            }
            for p in prows
        ]
        ungrouped = _query_windows(c, owner, ungrouped=True)
    return {"projects": projects_out, "windows": ungrouped}


def create_project(owner, name, description="", info=None):
    clean_name = _check_name(name)
    clean_desc = _check_desc(description)
    clean_info = normalize_info(info)
    pid = uuid.uuid4().hex
    now = time.time()
    with store._lock, store._conn() as c:
        dup = c.execute(
            "SELECT 1 FROM projects WHERE owner=? AND name=? AND COALESCE(deleted, 0)=0",
            (owner, clean_name),
        ).fetchone()
        if dup:
            raise ProjectError(400, "duplicate_name", "已有同名项目，请换一个名称")
        c.execute(
            "INSERT INTO projects(id, owner, name, description, info_json, created_at, updated_at, deleted) "
            "VALUES (?,?,?,?,?,?,?,0)",
            (pid, owner, clean_name, clean_desc, json.dumps(clean_info, ensure_ascii=False), now, now),
        )
        row = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    return _row_to_project(row)


def project_detail(project_id, owner):
    """项目首页详情：信息、窗口、图纸（各系列最新一版）、记忆摘要（任务 ③ 接入前为空列表）。"""
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, owner, project_id) is None:
            return None
        prow = c.execute(
            "SELECT * FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
        if not prow:
            return None
        windows = _query_windows(c, owner, project_id=project_id)
        drows = c.execute(
            "SELECT drawing_series_id FROM sessions "
            "WHERE project_id=? AND COALESCE(deleted, 0)=0 "
            "AND COALESCE(kind, 'qa')='drawing' AND COALESCE(drawing_series_id, '') != '' "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
            (project_id,),
        ).fetchall()
        drawings = []
        seen_series = set()
        for dr in drows:
            sid = dr["drawing_series_id"]
            if sid in seen_series:
                continue
            seen_series.add(sid)
            cols = {col[1] for col in c.execute("PRAGMA table_info(drawing_tasks)")}
            sel = ("task_id, file_name, revision, status, purged, confirm_status"
                   if "confirm_status" in cols else "task_id, file_name, revision, status, purged, NULL AS confirm_status")
            latest = c.execute(
                f"SELECT {sel} FROM drawing_tasks "
                "WHERE COALESCE(series_id, task_id)=? "
                "ORDER BY CASE WHEN status IN ('queued','running','done') THEN 0 ELSE 1 END, revision DESC, created_at DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if latest:
                ditem = {
                    "series_id": sid,
                    "title": latest["file_name"],
                    "revision": latest["revision"] or 1,
                    "task_id": latest["task_id"],
                    "status": "expired" if latest["purged"] else latest["status"],
                }
                if latest["status"] == "done" and not latest["purged"] and latest["confirm_status"] == "pending":
                    ditem["pending_confirm"] = True
                drawings.append(ditem)
        memories_list, memories_total = memory.project_summary(c, project_id, owner, limit=5)
        flags = members.project_flags_in_conn(c, project_id, owner)
    out = _row_to_project(prow)
    out["windows"] = windows
    out["drawings"] = drawings
    out["memories"] = memories_list
    out["memories_total"] = memories_total
    out.update(flags)        # 只有项目有其他成员时才多 shared / role / member_count
    return out


def update_project(project_id, owner, name=None, description=None, info=None, update_info=False, base_updated_at=None):
    """编辑项目：name/description 非 None 时校验并更新；update_info=True 时整体替换 info_json。
    base_updated_at（阶段 5 任务 ②）：改项目信息时页面上项目的 updated_at，项目信息已被别人改过 → 409 stale_version。"""
    clean_name = _check_name(name) if name is not None else None
    clean_desc = _check_desc(description) if description is not None else None
    clean_info = normalize_info(info) if update_info else None
    now = time.time()
    if update_info and base_updated_at is not None and members.access(owner, project_id) is not None:
        raise_if_info_stale(project_id, base_updated_at)
    with store._lock, store._conn() as c:
        acc = members.access_in_conn(c, owner, project_id)
        if acc is None:
            return None
        if acc != "owner" and (name is not None or description is not None):
            raise ProjectError(403, "owner_only", "只有项目所有者可以修改项目名称与说明")      # 成员只能改项目信息
        row = c.execute(
            "SELECT * FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
        if not row:
            return None
        if clean_name is not None:
            dup = c.execute(
                "SELECT 1 FROM projects WHERE owner=? AND name=? AND id != ? AND COALESCE(deleted, 0)=0",
                (row["owner"], clean_name, project_id),
            ).fetchone()
            if dup:
                raise ProjectError(400, "duplicate_name", "已有同名项目，请换一个名称")
        new_name = clean_name if clean_name is not None else row["name"]
        new_desc = clean_desc if clean_desc is not None else (row["description"] or "")
        new_info_json = json.dumps(clean_info, ensure_ascii=False) if update_info else (row["info_json"] or "{}")
        c.execute(
            "UPDATE projects SET name=?, description=?, info_json=?, updated_at=? WHERE id=?",
            (new_name, new_desc, new_info_json, now, project_id),
        )
        if update_info:
            try:
                old_info = clean_project(json.loads(row["info_json"] or "{}"))
            except ValueError:
                old_info = {}
            summary = info_event_summary(_info_diff(old_info, clean_info))
            if summary:
                events.record_in_conn(c, project_id, owner, "project_info", summary, {"updated_at": now}, now=now)
        updated = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _row_to_project(updated)


def add_project_fields(project_id, owner, new_changes, actor=None):
    """项目内窗口把项目里原本没有的字段写回 projects.info_json。actor：这轮的发言人（操作记录用；没给取 owner）。"""
    if not new_changes:
        return
    now = time.time()
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, owner, project_id) is None:
            return
        row = c.execute(
            "SELECT info_json FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
        if not row:
            return
        try:
            cur = clean_project(json.loads(row["info_json"] or "{}"))
        except ValueError:
            cur = {}
        for ch in new_changes:
            f = ch.get("字段")
            if f in FIELDS and f not in cur and ch.get("新值") is not None:
                cur[f] = ch["新值"]
        old_keys = set(cur)
        cur = clean_project(cur)
        c.execute(
            "UPDATE projects SET info_json=?, updated_at=? WHERE id=?",
            (json.dumps(cur, ensure_ascii=False), now, project_id),
        )
        added = [{"字段": k, "原值": None, "新值": cur[k]} for k in FIELDS if k in cur and k not in old_keys]
        summary = info_event_summary(added)
        if summary:
            events.record_in_conn(c, project_id, actor or owner, "project_info", summary, {"updated_at": now}, now=now)


def patch_project_info(project_id, owner, patch, base_updated_at=None):
    """PATCH /api/session/{sid}/project 在项目内窗口时修改 projects.info_json，返回 (info, changes)。
    base_updated_at（阶段 5 任务 ②）：页面上项目的 updated_at，项目信息已被别人改过 → 409 stale_version。"""
    now = time.time()
    if base_updated_at is not None and members.access(owner, project_id) is not None:
        raise_if_info_stale(project_id, base_updated_at)
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, owner, project_id) is None:
            return None, []
        row = c.execute(
            "SELECT info_json FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
        if not row:
            return None, []
        try:
            cur = clean_project(json.loads(row["info_json"] or "{}"))
        except ValueError:
            cur = {}
        if (patch or {}).get("clear"):
            patch = {k: None for k in cur}
        extracted = {k: v for k, v in (patch or {}).items() if v is not None and k in FIELDS}
        extracted["清除"] = [k for k, v in (patch or {}).items() if v is None and k in FIELDS]
        merged, changes = project.merge(cur, extracted)
        c.execute(
            "UPDATE projects SET info_json=?, updated_at=? WHERE id=?",
            (json.dumps(merged, ensure_ascii=False), now, project_id),
        )
        summary = info_event_summary([{"字段": ch["字段"], "原值": ch.get("原值"), "新值": ch.get("新值")} for ch in changes])
        if summary:
            events.record_in_conn(c, project_id, owner, "project_info", summary, {"updated_at": now}, now=now)
    return merged, changes


def _delete_project_in_conn(c, project_id, owner, now=None):
    """在已持锁的连接内执行项目级联删除（供 delete_project 与示例项目重置共用）。
    返回 (deleted_windows, purged_drawings, purged_task_ids)，不存在/无权访问返回 None。"""
    from . import drawing_api

    now = time.time() if now is None else now
    acc = members.access_in_conn(c, owner, project_id)
    if acc is None:
        return None
    if acc != "owner":
        raise ProjectError(403, "owner_only", "只有项目所有者可以删除项目")
    # 项目里的全部图纸窗口（含成员上传的）与所有者自己的窗口；其他成员的规范检索窗口归个人，删除项目时只移出项目
    wrows = c.execute(
        "SELECT id, COALESCE(kind, 'qa') AS kind, drawing_series_id FROM sessions "
        "WHERE project_id=? AND (invite_code=? OR COALESCE(kind, 'qa')='drawing') AND COALESCE(deleted, 0)=0",
        (project_id, owner),
    ).fetchall()
    series_ids = []
    seen = set()
    for w in wrows:
        if w["kind"] == "drawing" and w["drawing_series_id"] and w["drawing_series_id"] not in seen:
            seen.add(w["drawing_series_id"])
            series_ids.append(w["drawing_series_id"])
    # 先全部校验，有任一系列在检查中则整批拒绝
    for sid_series in series_ids:
        running = c.execute(
            "SELECT 1 FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND status IN ('queued','running') LIMIT 1",
            (sid_series,),
        ).fetchone()
        if running:
            raise ProjectError(409, "drawing_running", "这个项目里还有图纸在检查中，请等检查结束后再删除。")
    purged_task_ids = []
    purged_drawings = 0
    for sid_series in series_ids:
        st, tids, n_purged = drawing_api._purge_series_in_conn(c, sid_series, owner)
        if st == "running":
            raise ProjectError(409, "drawing_running", "这个项目里还有图纸在检查中，请等检查结束后再删除。")
        purged_task_ids.extend(tids)
        purged_drawings += n_purged
    deleted_windows = c.execute(
        "UPDATE sessions SET deleted=1 WHERE project_id=? AND (invite_code=? OR COALESCE(kind, 'qa')='drawing') AND COALESCE(deleted, 0)=0",
        (project_id, owner),
    ).rowcount
    c.execute(      # 其他成员的规范检索窗口：移出项目、仍归本人（单成员项目里没有这样的窗口）
        "UPDATE sessions SET project_id=NULL, info_mismatch=0 WHERE project_id=? AND COALESCE(deleted, 0)=0",
        (project_id,),
    )
    c.execute("UPDATE projects SET deleted=1, updated_at=? WHERE id=? AND owner=?", (now, project_id, owner))
    c.execute("DELETE FROM project_members WHERE project_id=?", (project_id,))
    c.execute("DELETE FROM personal_doc_shares WHERE project_id=?", (project_id,))
    memory.delete_project_memories_in_conn(c, project_id, owner)
    check_rules.delete_project_rules_in_conn(c, project_id, owner)
    events.delete_project_events_in_conn(c, project_id)
    return deleted_windows, purged_drawings, purged_task_ids


def delete_project(project_id, owner):
    """删除项目：若其中有图纸在排队或检查中，返回 409 drawing_running 且不删任何内容；
    否则项目与其中窗口标 deleted=1，图纸窗口按系列清除结果与文件。"""
    from . import drawing_api

    with store._lock, store._conn() as c:
        res = _delete_project_in_conn(c, project_id, owner)
    if res is None:
        return None
    deleted_windows, purged_drawings, purged_task_ids = res
    for tid in purged_task_ids:
        drawing_api.drop_task_artifacts(tid)
    return {"ok": True, "deleted_windows": deleted_windows, "purged_drawings": purged_drawings}


def rename_session(sid, owner, title):
    """窗口重命名（在线版与本地版通用）：去首尾空白后 1–40 字写入 custom_title；空字符串恢复自动标题。
    权限：规范检索窗口只有本人；共享项目里的图纸窗口只有项目所有者或第 1 版上传人，其余成员 403 owner_only；
    不存在、已删除或无权查看返回 404 not_found。"""
    clean = (title or "").strip()
    with store._lock, store._conn() as c:
        srow = c.execute(
            "SELECT id, invite_code, project_id, COALESCE(kind, 'qa') AS kind, title, custom_title, drawing_series_id, COALESCE(deleted, 0) AS deleted "
            "FROM sessions WHERE id=?",
            (sid,),
        ).fetchone()
        if not srow or srow["deleted"]:
            raise ProjectError(404, "not_found", "窗口不存在")
        acc = members.session_access_in_conn(c, srow, owner)
        if acc is None:
            raise ProjectError(404, "not_found", "窗口不存在")
        if srow["kind"] == "drawing" and srow["project_id"]:
            prow = c.execute("SELECT 1 FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (srow["project_id"],)).fetchone()
            if prow:
                role = members.access_in_conn(c, owner, srow["project_id"])
                series_id = srow["drawing_series_id"]
                first = members.first_uploader_in_conn(c, series_id) if series_id else (srow["invite_code"] or "")
                if role != "owner" and first != owner:
                    raise ProjectError(403, "owner_only", "只有项目所有者或这份图纸的上传人可以重命名图纸窗口")
        if len(clean) > NAME_MAX:
            raise ProjectError(400, "title_too_long", f"窗口名称不能超过 {NAME_MAX} 个字")
        new_custom = clean if clean else None
        c.execute("UPDATE sessions SET custom_title=? WHERE id=?", (new_custom, sid))
        if new_custom:
            display_title = new_custom
            custom = True
        else:
            auto = srow["title"] or ""
            if not auto:
                frow = c.execute("SELECT user_message FROM turns WHERE session_id=? ORDER BY idx LIMIT 1", (sid,)).fetchone()
                auto = (frow["user_message"] or "")[:30] if frow else ""
            display_title = auto
            custom = False
    return {"id": sid, "title": display_title, "custom": custom}


def move_session_to_project(sid, owner, project_id, info_choice=None):
    """未放入项目的窗口移入项目。有字段不一致且未给 info_choice 时抛 409 info_mismatch。"""
    if info_choice not in (None, "use_project", "keep"):
        raise ProjectError(400, "invalid_input", "info_choice 只能是 use_project 或 keep")
    now = time.time()
    with store._lock, store._conn() as c:
        srow = c.execute(
            "SELECT id, project_id, project_json, COALESCE(kind, 'qa') AS kind, drawing_series_id FROM sessions WHERE id=? AND invite_code=? AND COALESCE(deleted, 0)=0",
            (sid, owner),
        ).fetchone()
        if not srow:
            raise ProjectError(404, "session_not_found", "窗口不存在")
        if srow["project_id"]:
            raise ProjectError(409, "already_in_project", "这个窗口已经在项目里了")
        prow = c.execute(
            "SELECT id, info_json FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
        if not prow or members.access_in_conn(c, owner, project_id) is None:
            raise ProjectError(404, "project_not_found", "项目不存在")
        try:
            win_info = clean_project(json.loads(srow["project_json"] or "{}"))
        except ValueError:
            win_info = {}
        try:
            proj_info = clean_project(json.loads(prow["info_json"] or "{}"))
        except ValueError:
            proj_info = {}
        diffs = []
        for f in FIELDS:
            if f in win_info and win_info[f] != proj_info.get(f):
                diffs.append({"field": f, "window_value": win_info[f], "project_value": proj_info.get(f)})
        if diffs and info_choice is None:
            raise ProjectError(409, "info_mismatch", "窗口的项目信息与目标项目不一致", diffs=diffs)
        mismatch = 1 if (diffs and info_choice == "keep") else 0
        c.execute(
            "UPDATE sessions SET project_id=?, info_mismatch=?, updated_at=? WHERE id=?",
            (project_id, mismatch, now, sid),
        )
        c.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
        memories_moved, memories_kept = memory.merge_session_to_project_in_conn(c, owner, sid, project_id, now=now)
        if srow["kind"] == "drawing" and srow["drawing_series_id"]:
            check_rules.move_series_to_project_in_conn(c, owner, srow["drawing_series_id"], project_id, now=now)
    return {
        "ok": True,
        "session_id": sid,
        "project_id": project_id,
        "info_mismatch": bool(mismatch),
        "memories_moved": memories_moved,
        "memories_kept": memories_kept,
    }


def find_drawing_session_in_conn(c, owner, series_id):
    """在已有连接中查找 owner（访问人）能访问的、未删除的同一图纸系列的窗口 id（优先最近更新的一条）。"""
    if not owner or not series_id:
        return None
    rows = c.execute(
        "SELECT * FROM sessions WHERE COALESCE(deleted, 0)=0 AND drawing_series_id=? "
        "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
        (series_id,),
    ).fetchall()
    for row in rows:
        if (row["invite_code"] == owner and not row["project_id"]) or members.session_access_in_conn(c, row, owner) is not None:
            return row["id"]
    return None


def find_drawing_session(owner, series_id):
    """查找 owner（访问人）能访问的、未删除的同一图纸系列的窗口 id（优先最近更新的一条）。
    阶段 5 任务 ① 起图纸窗口按项目共享：成员上传的窗口、其他成员也能找到；调用方须已核对图纸任务的访问权。"""
    if not owner or not series_id:
        return None
    with store._lock, store._conn() as c:
        return find_drawing_session_in_conn(c, owner, series_id)


def find_other_drawing_session(owner, series_id, sid):
    """本人（或项目成员，图纸窗口按项目共享）未删除、同一图纸系列、但不是 sid 的窗口 id（优先最近更新的一条）；没有时返回 None。
    阶段 2 规定同一图纸系列只一个窗口：把另一个会话关联到这份图纸之前先查它。"""
    if not owner or not series_id:
        return None
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT * FROM sessions WHERE COALESCE(deleted, 0)=0 AND drawing_series_id=? AND id<>? "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
            (series_id, sid or ""),
        ).fetchall()
        for row in rows:
            if (row["invite_code"] == owner and not row["project_id"]) or members.session_access_in_conn(c, row, owner) is not None:
                return row["id"]
    return None


def mark_drawing_window(sid, owner, task_id):
    """会话关联图纸任务后，归为图纸窗口并写入图纸系列与标题。"""
    if not sid or not task_id:
        return False
    from . import drawing_api

    now = time.time()
    with store._lock, store._conn() as c:
        t = c.execute(
            "SELECT task_id, code, file_name, series_id, revision FROM drawing_tasks WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if not t or (owner and not members.task_access_in_conn(c, t, owner)):
            return False
        srow = c.execute(
            "SELECT id, project_id, invite_code, kind FROM sessions WHERE id=? AND COALESCE(deleted, 0)=0",
            (sid,),
        ).fetchone()
        if not srow or (owner and members.session_access_in_conn(c, srow, owner) is None):
            return False
        series_id = drawing_api.series_of(t)
        title = drawing_title(t["file_name"], t["revision"] or 1)
        c.execute(
            "UPDATE sessions SET kind='drawing', drawing_series_id=?, title=?, updated_at=? WHERE id=?",
            (series_id, title, now, sid),
        )
        if srow["project_id"]:
            c.execute(
                "UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0",
                (now, srow["project_id"]),
            )
    return True


def link_drawing_session(sid, owner, task_id, file_name):
    """POST /api/drawing/check 带 session_id：将本人未删除窗口转为图纸窗口并关联任务。"""
    now = time.time()
    title = drawing_title(file_name, 1)
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT id, project_id, state_json FROM sessions WHERE id=? AND invite_code=? AND COALESCE(deleted, 0)=0",
            (sid, owner),
        ).fetchone()
        if not row:
            return None
        try:
            st = json.loads(row["state_json"] or "{}")
            if not isinstance(st, dict):
                st = {}
        except ValueError:
            st = {}
        st["drawing_task_id"] = task_id
        c.execute(
            "UPDATE sessions SET kind='drawing', drawing_series_id=?, title=?, state_json=?, updated_at=? WHERE id=?",
            (task_id, title, json.dumps(st, ensure_ascii=False), now, sid),
        )
        if row["project_id"]:
            c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (now, row["project_id"]))
    return sid


def create_drawing_session(owner, project_id, task_id, file_name):
    """POST /api/drawing/check 只带 project_id：复用同系列窗口或新建图纸窗口放进该项目。"""
    now = time.time()
    title = drawing_title(file_name, 1)
    with store._lock, store._conn() as c:
        existing = c.execute(
            "SELECT id, project_id, state_json FROM sessions "
            "WHERE invite_code=? AND COALESCE(deleted, 0)=0 AND drawing_series_id=? "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT 1",
            (owner, task_id),
        ).fetchone()
        if existing:
            try:
                st = json.loads(existing["state_json"] or "{}")
                if not isinstance(st, dict):
                    st = {}
            except ValueError:
                st = {}
            st["drawing_task_id"] = task_id
            pid_to_set = existing["project_id"] or project_id
            c.execute(
                "UPDATE sessions SET kind='drawing', title=?, state_json=?, project_id=?, updated_at=? WHERE id=?",
                (title, json.dumps(st, ensure_ascii=False), pid_to_set, now, existing["id"]),
            )
            if pid_to_set:
                c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (now, pid_to_set))
            return existing["id"]
        sid = store.new_session_id()
        state_json = json.dumps({"drawing_task_id": task_id}, ensure_ascii=False)
        c.execute(
            "INSERT INTO sessions(id, created_at, updated_at, state_json, invite_code, deleted, project_id, kind, title, drawing_series_id, info_mismatch) "
            "VALUES (?,?,?,?,?,0,?,'drawing',?,?,0)",
            (sid, now, now, state_json, owner, project_id, title, task_id),
        )
        c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (now, project_id))
    return sid


def on_drawing_revised(series_id, owner, file_name, revision):
    """revise 排队成功后，同步更新同系列图纸窗口的标题与 updated_at（第 N 版仍在同一窗口）。"""
    now = time.time()
    title = drawing_title(file_name, revision)
    with store._lock, store._conn() as c:
        rows = c.execute(       # 同一系列只一个窗口；成员在别人建的窗口里上传新版时窗口归项目共享，不再按上传人过滤
            "SELECT id, project_id FROM sessions WHERE drawing_series_id=? AND COALESCE(deleted, 0)=0",
            (series_id,),
        ).fetchall()
        if not rows:
            return
        c.execute(
            "UPDATE sessions SET title=?, updated_at=? WHERE drawing_series_id=? AND COALESCE(deleted, 0)=0",
            (title, now, series_id),
        )
        pids = {r["project_id"] for r in rows if r["project_id"]}
        for pid in pids:
            c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (now, pid))
