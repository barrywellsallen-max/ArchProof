# -*- coding: utf-8 -*-
"""阶段 5 任务 ①：项目成员与权限（docs/阶段5方案_多人协作.md 第 3、4 节）。

- 所有者就是 projects.owner（不另存一行也视为成员）；project_members 只存被加入的成员（role='member'），
  移除与退出只写 removed_at；每个项目最多 MEMBER_LIMIT 人（含所有者）。
- access(uid, project_id) → 'owner' / 'member' / None（项目已删除、被移除、退出都是 None）：所有"项目里的东西"的访问检查
  先找所属项目、再用它判断；不在项目里的东西仍只看本人。
- 图纸属于哪个项目：按图纸系列找未删除的图纸窗口（sessions.drawing_series_id），窗口的 project_id 即项目；
  系列在项目里 → 任务按项目成员判断（上传人被移除后也不能再访问），不在项目里 → 只看 drawing_tasks.code 是不是本人。
- 本模块只依赖 store 与 auth；带 _in_conn 的函数在调用方已持 store._lock 的连接里用（store._lock 不可重入）。
"""
import time

from . import auth, events, store

MEMBER_LIMIT = 10


class MemberError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


# ---------------- 访问判断 ----------------
def access_in_conn(c, uid, project_id):
    """uid 对项目的身份：'owner' / 'member' / None（项目不存在、已删除、被移除、退出都是 None）。"""
    if not uid or not project_id:
        return None
    row = c.execute("SELECT owner FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (project_id,)).fetchone()
    if not row:
        return None
    if row["owner"] == uid:
        return "owner"
    m = c.execute(
        "SELECT 1 FROM project_members WHERE project_id=? AND uid=? AND role='member' AND removed_at IS NULL",
        (project_id, uid),
    ).fetchone()
    return "member" if m else None


def access(uid, project_id):
    with store._lock, store._conn() as c:
        return access_in_conn(c, uid, project_id)


def project_of_series_in_conn(c, series_id):
    """图纸系列所在的项目编号（按未删除的图纸窗口，项目未删除）；不在项目里返回 None。"""
    if not series_id:
        return None
    row = c.execute(
        "SELECT s.project_id FROM sessions s JOIN projects p ON p.id = s.project_id "
        "WHERE s.drawing_series_id=? AND COALESCE(s.deleted, 0)=0 AND COALESCE(p.deleted, 0)=0 "
        "AND COALESCE(s.project_id, '') != '' ORDER BY s.updated_at DESC, s.rowid DESC LIMIT 1",
        (series_id,),
    ).fetchone()
    return row["project_id"] if row else None


def task_access_in_conn(c, t, uid):
    """uid 能不能访问这个图纸任务（t 为 drawing_tasks 行）：系列在项目里 → 项目成员；否则只有上传人本人。"""
    if t is None or not uid:
        return False
    pid = project_of_series_in_conn(c, t["series_id"] or t["task_id"])
    if pid:
        return access_in_conn(c, uid, pid) is not None
    return t["code"] == uid


def task_access(t, uid):
    if t is None or not uid:
        return False
    with store._lock, store._conn() as c:
        return task_access_in_conn(c, t, uid)


def series_access_in_conn(c, series_id, uid, fallback_code=None):
    """uid 能不能访问这个图纸系列：在项目里 → 项目成员；否则 fallback_code（上传人）必须是本人。"""
    pid = project_of_series_in_conn(c, series_id)
    if pid:
        return access_in_conn(c, uid, pid) is not None
    return bool(uid) and fallback_code == uid


def series_role_in_conn(c, series_id, uid):
    """uid 在这个系列所在项目里的身份（'owner' / 'member' / None）；不在项目里返回 None。"""
    pid = project_of_series_in_conn(c, series_id)
    return access_in_conn(c, uid, pid) if pid else None


def first_uploader_in_conn(c, series_id):
    """图纸系列第 1 版的上传人（删除图纸窗口的权限用）。"""
    row = c.execute(
        "SELECT code FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? ORDER BY revision ASC, created_at ASC LIMIT 1",
        (series_id,),
    ).fetchone()
    return row["code"] if row else None


def session_access_in_conn(c, srow, uid):
    """uid 对会话行（sessions）的访问：'own'（本人的会话）/ 'shared'（项目里的图纸窗口，按项目成员共享）/ None。
    项目里的图纸窗口一律按项目成员判断（上传人被移除后也不能访问）；项目里的规范检索窗口与不在项目里的窗口仍只看本人；
    第 5 步之前建的无归属会话（invite_code 为空）不限制，与原来一致。"""
    if srow is None:
        return None
    owner = srow["invite_code"] or ""
    pid = srow["project_id"] if "project_id" in srow.keys() else None
    kind = (srow["kind"] if "kind" in srow.keys() else None) or "qa"
    if pid and kind == "drawing":
        prow = c.execute("SELECT 1 FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (pid,)).fetchone()
        if prow:
            acc = access_in_conn(c, uid, pid)
            if acc is None:
                return None
            return "own" if owner == uid else "shared"
    if not owner or owner == uid:
        return "own"
    return None


def session_access(sid, uid):
    with store._lock, store._conn() as c:
        srow = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return session_access_in_conn(c, srow, uid)


def session_hidden(sid):
    """会话在未删除的项目里（访问不了时一律当作不存在，不泄露它的存在）。"""
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT 1 FROM sessions s JOIN projects p ON p.id = s.project_id "
            "WHERE s.id=? AND COALESCE(s.project_id, '') != '' AND COALESCE(p.deleted, 0)=0",
            (sid,),
        ).fetchone()
    return bool(row)


def visible_session_ids(uid, sids):
    """sids 里 uid 能访问的会话编号（左栏历史列表用：项目里被移除的成员不再看到自己上传的图纸窗口）。"""
    if not sids:
        return set()
    out = set()
    with store._lock, store._conn() as c:
        for sid in sids:
            srow = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if srow is not None and session_access_in_conn(c, srow, uid) is not None:
                out.add(sid)
    return out


def actor_for_session(s, invite_code):
    """本轮发言人：成员在项目共享的图纸窗口（别人建的）里发言时是他自己，其余与原来相同（窗口所有人，没有归属时取请求的 invite_code）。"""
    own = (s.get("invite_code") or "") if s else ""
    if invite_code and own and invite_code != own and session_access(s.get("id"), invite_code) == "shared":
        return invite_code
    return own or invite_code or ""


def is_shared_window(s):
    """会话是项目里的图纸窗口（成员共享对话与评论的那一种）。"""
    if not s or not s.get("project_id") or (s.get("kind") or "qa") != "drawing":
        return False
    with store._lock, store._conn() as c:
        return bool(c.execute("SELECT 1 FROM projects WHERE id=? AND COALESCE(deleted, 0)=0", (s["project_id"],)).fetchone())


def other_speakers(sid, uid):
    """会话里有没有别人发过言（turns.invite_code 非空且不是 uid）。"""
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT 1 FROM turns WHERE session_id=? AND COALESCE(invite_code, '') NOT IN ('', ?) LIMIT 1", (sid, uid or "")
        ).fetchone()
    return bool(row)


def summary_usable(sid, summarized_turns, uid):
    """会话摘要（sessions.summary）只由这个窗口里 idx < summarized_turns 的轮次压缩而成：这些轮次里出现过 uid 以外的人发言，就不能给 uid 用。"""
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT 1 FROM turns WHERE session_id=? AND idx < ? AND COALESCE(invite_code, '') NOT IN ('', ?) LIMIT 1",
            (sid, int(summarized_turns or 0), uid or ""),
        ).fetchone()
    return not row


def last_turn_speaker(sid):
    """窗口最后一轮的发言人（没有轮次或没有记录返回空串）。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT invite_code FROM turns WHERE session_id=? ORDER BY idx DESC LIMIT 1", (sid,)).fetchone()
    return (row["invite_code"] or "") if row else ""


# ---------------- 成员数据 ----------------
def active_members_in_conn(c, project_id):
    """未被移除的成员（不含所有者），按加入时间升序。"""
    return c.execute(
        "SELECT * FROM project_members WHERE project_id=? AND role='member' AND removed_at IS NULL "
        "ORDER BY created_at ASC, rowid ASC",
        (project_id,),
    ).fetchall()


def member_count_in_conn(c, project_id):
    """项目成员数（含所有者）。"""
    return 1 + len(active_members_in_conn(c, project_id))


def project_flags_in_conn(c, project_id, uid):
    """只有项目有其他成员时才返回 {shared, role, member_count}；单成员项目返回 {}（返回体与原来逐字节相同）。"""
    n = member_count_in_conn(c, project_id)
    if n <= 1:
        return {}
    return {"shared": True, "role": access_in_conn(c, uid, project_id), "member_count": n}


def _usernames_in_conn(c, uids):
    uids = [u for u in set(uids) if u]
    if not uids:
        return {}
    ph = ",".join("?" for _ in uids)
    rows = c.execute(f"SELECT uid, username FROM users WHERE uid IN ({ph})", tuple(uids)).fetchall()
    return {r["uid"]: r["username"] for r in rows}


def list_members(project_id, uid):
    """成员都能看：[{uid, username, role, added_by（用户名）, created_at}]，所有者在前；非成员返回 None。"""
    with store._lock, store._conn() as c:
        if access_in_conn(c, uid, project_id) is None:
            return None
        prow = c.execute("SELECT owner, created_at FROM projects WHERE id=?", (project_id,)).fetchone()
        rows = active_members_in_conn(c, project_id)
        names = _usernames_in_conn(c, [prow["owner"]] + [r["uid"] for r in rows] + [r["added_by"] for r in rows])
    out = [{"uid": prow["owner"], "username": names.get(prow["owner"], ""), "role": "owner", "added_by": None,
            "created_at": prow["created_at"]}]
    for r in rows:
        out.append({"uid": r["uid"], "username": names.get(r["uid"], ""), "role": "member",
                    "added_by": names.get(r["added_by"], "") if r["added_by"] else None, "created_at": r["created_at"]})
    return out


def add_member(project_id, actor, username):
    """所有者按用户名添加成员；→ 成员条目。"""
    with store._lock, store._conn() as c:
        acc = access_in_conn(c, actor, project_id)
        if acc is None:
            raise MemberError(404, "project_not_found", "项目不存在")
        if acc != "owner":
            raise MemberError(403, "owner_only", "只有项目所有者可以添加成员")
        prow = c.execute("SELECT COALESCE(is_demo, 0) AS is_demo FROM projects WHERE id=?", (project_id,)).fetchone()
        if prow and prow["is_demo"]:
            raise MemberError(403, "demo_project", "示例项目每人各自一份，不能添加成员")
    user = auth.get_user(username)
    if not user or user.get("disabled"):
        raise MemberError(404, "user_not_found", "没有这个用户")
    uid = user["uid"]
    now = time.time()
    with store._lock, store._conn() as c:
        acc = access_in_conn(c, actor, project_id)           # 取用户期间项目可能被删除或所有者变化：再核对一次
        if acc != "owner":
            raise MemberError(404 if acc is None else 403, "project_not_found" if acc is None else "owner_only",
                              "项目不存在" if acc is None else "只有项目所有者可以添加成员")
        prow = c.execute("SELECT COALESCE(is_demo, 0) AS is_demo FROM projects WHERE id=?", (project_id,)).fetchone()
        if prow and prow["is_demo"]:
            raise MemberError(403, "demo_project", "示例项目每人各自一份，不能添加成员")
        if access_in_conn(c, uid, project_id) is not None:
            raise MemberError(409, "already_member", "这个用户已经是项目成员")
        if member_count_in_conn(c, project_id) >= MEMBER_LIMIT:
            raise MemberError(409, "member_limit", f"每个项目最多 {MEMBER_LIMIT} 名成员（含所有者）", limit=MEMBER_LIMIT)
        old = c.execute("SELECT rowid FROM project_members WHERE project_id=? AND uid=?", (project_id, uid)).fetchone()
        if old:
            c.execute("UPDATE project_members SET role='member', added_by=?, created_at=?, removed_at=NULL WHERE rowid=?",
                      (actor, now, old["rowid"]))
        else:
            c.execute("INSERT INTO project_members(project_id, uid, role, added_by, created_at, removed_at) VALUES (?,?,'member',?,?,NULL)",
                      (project_id, uid, actor, now))
        names = _usernames_in_conn(c, [uid, actor])
        events.record_in_conn(c, project_id, actor, "member_add",
                              f"{names.get(uid, user['username'])} 被 {names.get(actor, '')} 加入项目", {"uid": uid}, now=now)
    return {"uid": uid, "username": names.get(uid, user["username"]), "role": "member",
            "added_by": names.get(actor, ""), "created_at": now}


def _detach_member_in_conn(c, project_id, uid, now):
    """成员离开（被移除或退出）：他在项目里的规范检索窗口移出项目、仍归他自己；他共享到本项目的规范库文件立即失效；
    他上传的图纸窗口、写入的项目记忆、给出的口径都留在项目里。"""
    c.execute("UPDATE project_members SET removed_at=? WHERE project_id=? AND uid=? AND role='member' AND removed_at IS NULL",
              (now, project_id, uid))
    c.execute(
        "UPDATE sessions SET project_id=NULL, info_mismatch=0 WHERE project_id=? AND invite_code=? "
        "AND COALESCE(kind, 'qa') != 'drawing'",
        (project_id, uid),
    )
    c.execute("DELETE FROM personal_doc_shares WHERE project_id=? AND owner=?", (project_id, uid))


def remove_member(project_id, actor, target_uid):
    """所有者移除成员（不能移除自己）。"""
    now = time.time()
    with store._lock, store._conn() as c:
        acc = access_in_conn(c, actor, project_id)
        if acc is None:
            raise MemberError(404, "project_not_found", "项目不存在")
        if acc != "owner":
            raise MemberError(403, "owner_only", "只有项目所有者可以移除成员")
        if target_uid == actor:
            raise MemberError(400, "cannot_remove_owner", "不能移除自己；所有者只能删除项目")
        row = c.execute(
            "SELECT 1 FROM project_members WHERE project_id=? AND uid=? AND role='member' AND removed_at IS NULL",
            (project_id, target_uid),
        ).fetchone()
        if not row:
            raise MemberError(404, "member_not_found", "这个用户不是项目成员")
        _detach_member_in_conn(c, project_id, target_uid, now)
        names = _usernames_in_conn(c, [actor, target_uid])
        events.record_in_conn(c, project_id, actor, "member_remove",
                              f"{names.get(target_uid, '')} 被 {names.get(actor, '')} 移出项目", {"uid": target_uid}, now=now)
    return {"ok": True}


def leave(project_id, uid):
    """成员退出项目；所有者调用 → 400 owner_cannot_leave。"""
    now = time.time()
    with store._lock, store._conn() as c:
        acc = access_in_conn(c, uid, project_id)
        if acc is None:
            raise MemberError(404, "project_not_found", "项目不存在")
        if acc == "owner":
            raise MemberError(400, "owner_cannot_leave", "所有者不能退出项目，只能删除项目")
        _detach_member_in_conn(c, project_id, uid, now)
        events.record_in_conn(c, project_id, uid, "member_leave", f"{_usernames_in_conn(c, [uid]).get(uid, '')} 退出项目", {"uid": uid}, now=now)
    return {"ok": True}


def member_uids_in_conn(c, project_id):
    """项目当前全部成员的 uid（含所有者）。"""
    prow = c.execute("SELECT owner FROM projects WHERE id=?", (project_id,)).fetchone()
    out = [prow["owner"]] if prow else []
    out.extend(r["uid"] for r in active_members_in_conn(c, project_id))
    return out


def turn_speaker(turn_id):
    """某一轮的发言人（不存在返回 None）。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT invite_code FROM turns WHERE id=?", (turn_id,)).fetchone()
    return None if row is None else (row["invite_code"] or "")
