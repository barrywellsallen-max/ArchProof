# -*- coding: utf-8 -*-
"""阶段 5 任务 ②：项目操作记录（docs/阶段5方案_多人协作.md 第 6 节）。

- 新表 project_events（store.SCHEMA）：项目里的改动逐条记，成员都能查；单成员项目也记；不记对话与评论内容、不记规范检索窗口里的任何事。
- 记录失败从不影响业务（吞掉异常）；本地单用户模式不记。
- 本模块只依赖 store、mode，成员判断用 members（members 在加入 / 移除时反过来调用本模块的 record_in_conn，所以这里延迟导入 members）。
- 带 _in_conn 的函数在调用方已持 store._lock 的连接里用（store._lock 不可重入）。
"""
import json
import time

from . import mode, store

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def _insert(c, project_id, uid, kind, summary, target, series_id, now):
    c.execute(
        "INSERT INTO project_events(project_id, uid, kind, series_id, target_json, summary, created_at) VALUES (?,?,?,?,?,?,?)",
        (project_id, uid or "", kind, series_id or "", json.dumps(target or {}, ensure_ascii=False), summary or "", now),
    )


def record_in_conn(c, project_id, uid, kind, summary, target=None, series_id=None, now=None):
    """在已持锁的连接里记一条；任何异常都吞掉。"""
    if not project_id or mode.is_local():
        return
    try:
        _insert(c, project_id, uid, kind, summary, target, series_id, time.time() if now is None else now)
    except Exception:  # noqa: BLE001  记录失败不能影响业务
        pass


def record(project_id, uid, kind, summary, target=None, series_id=None):
    """记一条（自己取锁）。project_id 为空（不在项目里）时什么也不做。"""
    if not project_id or mode.is_local():
        return
    try:
        with store._lock, store._conn() as c:
            _insert(c, project_id, uid, kind, summary, target, series_id, time.time())
    except Exception:  # noqa: BLE001
        pass


def record_series(series_id, uid, kind, summary, target=None):
    """图纸系列上发生的事：系列在（未删除的）项目里才记，不在项目里什么也不做。"""
    if not series_id or mode.is_local():
        return
    try:
        from . import members
        with store._lock, store._conn() as c:
            pid = members.project_of_series_in_conn(c, series_id)
            if pid:
                _insert(c, pid, uid, kind, summary, {"series_id": series_id, **(target or {})}, series_id, time.time())
    except Exception:  # noqa: BLE001
        pass


def _window_of_series_in_conn(c, series_id):
    row = c.execute(
        "SELECT id FROM sessions WHERE drawing_series_id=? AND COALESCE(deleted, 0)=0 AND COALESCE(kind, 'qa')='drawing' "
        "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
        (series_id,),
    ).fetchone()
    return row["id"] if row else None


def list_events(project_id, viewer, uid=None, series_id=None, before=None, limit=DEFAULT_LIMIT):
    """GET /api/projects/{pid}/events：成员都能看，按时间倒序（最新在前）。非成员（含项目不存在、已删除、已被移除）返回 None。
    before = 上一页最后一条的 id（只返回 id 更小的）；→ {events: [...], next_before: 下一页的 before 或 None}。"""
    from . import members
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    limit = max(1, min(MAX_LIMIT, limit))
    with store._lock, store._conn() as c:
        if members.access_in_conn(c, viewer, project_id) is None:
            return None
        sql, args = "SELECT * FROM project_events WHERE project_id=?", [project_id]
        if uid:
            sql += " AND uid=?"
            args.append(uid)
        if series_id:
            sql += " AND series_id=?"
            args.append(series_id)
        if before not in (None, ""):
            try:
                sql += " AND id<?"
                args.append(int(before))
            except (TypeError, ValueError):
                pass
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit + 1)
        rows = c.execute(sql, tuple(args)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        names = members._usernames_in_conn(c, [r["uid"] for r in rows])
        out = []
        for r in rows:
            try:
                target = json.loads(r["target_json"] or "{}")
            except ValueError:
                target = {}
            sid = target.get("series_id") or r["series_id"]
            if sid:
                target["series_id"] = sid
                target["session_id"] = _window_of_series_in_conn(c, sid)      # 能跳转的窗口；窗口已删除时为 null
            out.append({"id": r["id"], "created_at": r["created_at"], "uid": r["uid"] or "", "username": names.get(r["uid"], ""),
                        "kind": r["kind"], "summary": r["summary"] or "", "target": target})
    return {"events": out, "next_before": out[-1]["id"] if (more and out) else None}


def delete_project_events_in_conn(c, project_id):
    """删除项目时一起删除。"""
    c.execute("DELETE FROM project_events WHERE project_id=?", (project_id,))
