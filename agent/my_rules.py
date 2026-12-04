"""账号规则存储、权限、生效范围、试跑与判定版本（不调用模型）。"""
import copy
import json
import time
import uuid

from . import store, members
from drawing.rules.my_rules import validate, execute, snapshot

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_rules (
 rule_id TEXT PRIMARY KEY, owner TEXT NOT NULL, rule_json TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS user_rules_owner ON user_rules(owner);
CREATE TABLE IF NOT EXISTS project_user_rules (
 project_id TEXT NOT NULL, rule_id TEXT NOT NULL, PRIMARY KEY(project_id, rule_id)
);
CREATE TABLE IF NOT EXISTS user_rule_trials (
 id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, owner TEXT NOT NULL, revision INTEGER NOT NULL,
 task_id TEXT NOT NULL, counts_json TEXT NOT NULL, objects_json TEXT NOT NULL, created_at REAL NOT NULL
);
"""


class RuleError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def ensure(c):
    c.executescript(SCHEMA)


def getter(owner, source, connection=None):
    from retrieval.clause_tools import get_clause
    if source.get("tier") != "personal":
        return lambda standard, cid: get_clause(standard, cid)
    if connection is None:
        from .personal_api import scope_for
        scope = scope_for(owner, "personal")
    else:
        # _refresh 已持有 store 的非递归锁，不能再调用 scope_for / ready_docs。
        from .personal_api import doc_dir
        from retrieval.personal.search import Scope
        inv = connection.execute("SELECT uid FROM invites WHERE code=?", (owner,)).fetchone()
        uid = inv["uid"] if inv else ""
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        docs = connection.execute("SELECT doc_id FROM personal_docs WHERE owner=? AND deleted=0 AND status='ready'", (uid,)).fetchall() if uid and "personal_docs" in tables else []
        scope = Scope(uid, [(r[0], doc_dir(uid, r[0])) for r in docs], "personal")
    return lambda standard, cid: get_clause(standard, cid, personal=scope)


def _refresh(c, row):
    r = json.loads(row["rule_json"])
    src = r["source"]
    if src["type"] == "条文":
        current = getter(row["owner"], src, connection=c)(src["standard_code"], src["clause_id"])
        if r["status"] != "已暂停" and snapshot(current.get("text") or "") != src.get("snapshot"):
            r["resume_status"] = "待验收"
            r["status"], r["pause_reason"] = "已暂停", "条文已变化，请重新核对"
            c.execute("UPDATE user_rules SET rule_json=?, updated_at=? WHERE rule_id=?", (json.dumps(r, ensure_ascii=False), time.time(), row["rule_id"]))
        if current.get("standard_code"):
            src["standard_code"] = current["standard_code"]
    return r


def list_rules(owner):
    with store._lock, store._conn() as c:
        ensure(c)
        return [_refresh(c, row) for row in c.execute("SELECT * FROM user_rules WHERE owner=? ORDER BY created_at, rule_id", (owner,)).fetchall()]


def get(rule_id, owner):
    with store._lock, store._conn() as c:
        ensure(c)
        row = c.execute("SELECT * FROM user_rules WHERE rule_id=? AND owner=?", (rule_id, owner)).fetchone()
        if row is None:
            raise RuleError(404, "rule_not_found", "没有这条规则")
        return _refresh(c, row)


def check(draft, owner):
    src = draft.get("source") or {}
    if not isinstance(src, dict):
        src = {}
    return validate(draft, clause_getter=getter(owner, src), existing=list_rules(owner))


def save(draft, owner, rule_id=None, *, project_series=None):
    old = get(rule_id, owner) if rule_id else None
    checked = check(draft, owner)
    if not checked["ok"]:
        raise RuleError(422, "invalid_rule", "；".join(checked["errors"]))
    r = checked["rule"]
    rid = rule_id or uuid.uuid4().hex
    r["rule_id"] = rid
    if old:
        critical = ("object", "metric", "op", "value", "unit", "filter", "when", "uncovered", "source", "level")
        changed = any(old.get(k) != r.get(k) for k in critical)
        if not changed:
            r["status"] = old["status"]
            for key in ("pause_reason", "resume_status"):
                if key in old:
                    r[key] = old[key]
        else:
            r.pop("pause_reason", None)
            r.pop("resume_status", None)
        r["global"] = old.get("global", False)
    now = time.time()
    project_access = None
    with store._lock, store._conn() as c:
        ensure(c)
        if old:
            c.execute("UPDATE user_rules SET rule_json=?, revision=revision+?, updated_at=? WHERE rule_id=? AND owner=?", (json.dumps(r, ensure_ascii=False), int(changed), now, rid, owner))
        else:
            c.execute("INSERT INTO user_rules(rule_id, owner, rule_json, created_at, updated_at) VALUES (?,?,?,?,?)", (rid, owner, json.dumps(r, ensure_ascii=False), now, now))
            if project_series:
                pid = members.project_of_series_in_conn(c, project_series)
                project_access = members.access_in_conn(c, owner, pid) if pid else None
                if project_access == "owner":
                    c.execute("INSERT INTO project_user_rules VALUES (?,?)", (pid, rid))
    result = {**checked, "rule": r}
    if project_series:
        result["project_access"] = project_access
    return result


def action(rule_id, owner, action, value=None):
    get(rule_id, owner)
    with store._lock, store._conn() as c:
        ensure(c)
        row = c.execute("SELECT * FROM user_rules WHERE rule_id=? AND owner=?", (rule_id, owner)).fetchone()
        if row is None:
            raise RuleError(404, "rule_not_found", "没有这条规则")
        r = _refresh(c, row)
        if action == "delete":
            c.execute("DELETE FROM project_user_rules WHERE rule_id=?", (rule_id,))
            c.execute("DELETE FROM user_rule_trials WHERE rule_id=?", (rule_id,))
            c.execute("DELETE FROM user_rules WHERE rule_id=? AND owner=?", (rule_id, owner))
            return {"ok": True}
        if action == "confirm":
            row = c.execute("SELECT revision FROM user_rules WHERE rule_id=?", (rule_id,)).fetchone()
            trial = c.execute("SELECT 1 FROM user_rule_trials WHERE rule_id=? AND owner=? AND revision=?", (rule_id, owner, row["revision"])).fetchone()
            if not trial:
                raise RuleError(409, "trial_required", "请先在自己的图纸上试跑当前规则")
            if r.get("pause_reason"):
                raise RuleError(409, "source_changed", r["pause_reason"])
            r["status"] = "已验收"
        elif action == "pause":
            if r["status"] != "已暂停":
                r["resume_status"], r["status"] = r["status"], "已暂停"
        elif action == "resume":
            if r.get("pause_reason"):
                raise RuleError(409, "source_changed", r["pause_reason"])
            r["status"] = r.pop("resume_status", "待验收")
        elif action == "global":
            if type(value) is not bool:
                raise RuleError(422, "invalid_global", "全局开关必须是布尔值")
            r["global"] = value
        elif action != "confirm":
            raise RuleError(422, "invalid_action", "不支持的规则操作")
        c.execute("UPDATE user_rules SET rule_json=?, updated_at=? WHERE rule_id=? AND owner=?", (json.dumps(r, ensure_ascii=False), time.time(), rule_id, owner))
    return r


def project_rules(project_id, owner, selected=None):
    with store._lock, store._conn() as c:
        ensure(c)
        if members.access_in_conn(c, owner, project_id) != "owner":
            raise RuleError(403, "owner_only", "只有项目所有者能管理我的规则")
        if selected is not None:
            if not isinstance(selected, list) or any(not isinstance(x, str) for x in selected):
                raise RuleError(422, "invalid_rules", "规则编号应为列表")
            for rid in selected:
                if not c.execute("SELECT 1 FROM user_rules WHERE rule_id=? AND owner=?", (rid, owner)).fetchone():
                    raise RuleError(403, "owner_only", "只能勾选所有者自己的规则")
            c.execute("DELETE FROM project_user_rules WHERE project_id=?", (project_id,))
            c.executemany("INSERT INTO project_user_rules VALUES (?,?)", [(project_id, x) for x in set(selected)])
        ids = [x[0] for x in c.execute("SELECT rule_id FROM project_user_rules WHERE project_id=? ORDER BY rule_id", (project_id,))]
    return {"rule_ids": ids, "rules": list_rules(owner)}


def active(task):
    with store._lock, store._conn() as c:
        ensure(c)
        pid = members.project_of_series_in_conn(c, task["series_id"] or task["task_id"])
        if pid:
            rows = c.execute("SELECT u.* FROM user_rules u JOIN project_user_rules pr ON pr.rule_id=u.rule_id JOIN projects p ON p.id=pr.project_id AND p.owner=u.owner WHERE pr.project_id=? ORDER BY u.created_at, u.rule_id", (pid,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM user_rules WHERE owner=? ORDER BY created_at, rule_id", (task["code"],)).fetchall()
        rules = [_refresh(c, row) for row in rows]
    return [r for r in rules if r["status"] != "已暂停" and (pid or r.get("global"))]


def attach(result, task, analysis, premise):
    rules = active(task)
    result.pop("my_rules", None)
    if not rules:
        return result
    results = [execute(r, analysis, premise) for r in rules]
    from drawing.rules.common import COUNTED
    result["my_rules"] = {"rules": results, "counts": {s: sum(r["counts"][s] for r in results) for s in COUNTED}}
    from drawing.revise.annotate import number_my_rule_items
    number_my_rule_items(result["my_rules"])
    return result


def task_analysis(task_id, owner, own=False):
    from . import drawing_api as D
    t = D._task(task_id)
    if t is None or not members.task_access(t, owner) or (own and t["code"] != owner):
        raise RuleError(404, "task_not_found", "没有这份自己的图纸")
    if t["status"] != "done":
        raise RuleError(409, "not_done", "图纸检查尚未完成")
    from . import mode
    if D.expired(t) or (not mode.is_local() and time.time() - t["created_at"] >= 86400):
        raise RuleError(409, "analysis_expired", "读图数据已过期，请重新上传后试跑")
    with store._lock, store._conn() as c:
        ver = c.execute("SELECT * FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1", (task_id,)).fetchone()
    a, _ = D._analysis_for(task_id, ver["version"] if ver else None)
    corrections = json.loads(ver["corrections_json"] or "{}") if ver else {}
    from drawing.rules.corrections import apply
    a = apply(a, corrections) if corrections else a
    premise = {**json.loads(t["premise_json"]), **corrections.get("premise", {})}
    return t, a, premise, ver


def trial(rule_id, owner, task_id, *, comment_preview=False):
    with store._lock, store._conn() as c:
        ensure(c)
        row = c.execute("SELECT * FROM user_rules WHERE rule_id=? AND owner=?", (rule_id, owner)).fetchone()
        if row is None:
            raise RuleError(404, "rule_not_found", "没有这条规则")
        r, rev_before = _refresh(c, row), row["revision"]
    t, a, p, _ = task_analysis(task_id, owner, own=not comment_preview)
    result = execute(r, a, p)
    with store._lock, store._conn() as c:
        current = c.execute("SELECT revision FROM user_rules WHERE rule_id=? AND owner=?", (rule_id, owner)).fetchone()
        if current is None or current[0] != rev_before:
            raise RuleError(409, "rule_changed", "试跑期间规则已变化，请重新试跑")
        rev = current[0]
        # 评论可预览有权访问的共享图纸，只有自己的图纸能生成验收凭据。
        if t["code"] == owner:
            c.execute("INSERT INTO user_rule_trials VALUES (?,?,?,?,?,?,?,?)", (uuid.uuid4().hex, rule_id, owner, rev, task_id, json.dumps(result["counts"], ensure_ascii=False), json.dumps([i["object_id"] for i in result["items"]]), time.time()))
    return result


def rejudge(task_id, owner):
    from . import drawing_api as D
    t, a, p, ver = task_analysis(task_id, owner)
    if ver is None:
        raise RuleError(409, "not_done", "没有判定版本")
    result = attach(json.loads(ver["result_json"]), t, a, p)
    # 仅更新当前版本的我的规则；不复制分析文件，不与官方确认争用新版本号。
    with store._lock, store._conn() as c:
        latest = c.execute("SELECT version,result_json FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1", (task_id,)).fetchone()
        if latest is None or latest["version"] != ver["version"] or latest["result_json"] != ver["result_json"]:
            raise RuleError(409, "version_conflict", "图纸判定已变化，请重新判定")
        c.execute("UPDATE drawing_versions SET result_json=? WHERE task_id=? AND version=?", (json.dumps(result, ensure_ascii=False, default=str), task_id, ver["version"]))
    with D._fig_lock:
        for name in ("annotations.dxf", "annotations.pdf"):
            for path in D._export_cache_paths(task_id, ver["version"], name):
                path.unlink(missing_ok=True)
    return D.task_payload(task_id, owner)["result"]
