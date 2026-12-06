# -*- coding: utf-8 -*-
"""SQLite 存储（单文件，便于部署）：会话、每轮问答日志、反馈。

库文件路径：环境变量 AGENT_DB，默认 agent_data/agent.db（不入库，见 .gitignore）。
问答日志（turns 表）记录：问题、改写、路由、工具调用、引用、档位、各阶段耗时、token 数、反馈。
不记录任何 API Key。
"""
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from retrieval import config

DB_PATH = Path(os.environ.get("AGENT_DB") or (config.ROOT / "agent_data" / "agent.db"))
_lock = threading.Lock()
_windows_backfilled = set()     # 已补齐过旧图纸窗口的库文件（按 DB_PATH，进程内只跑一次；换库路径会再跑）

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, created_at REAL, updated_at REAL,
  project_json TEXT DEFAULT '{}', summary TEXT DEFAULT '', summarized_turns INTEGER DEFAULT 0,
  state_json TEXT DEFAULT '{}', invite_code TEXT DEFAULT '', deleted INTEGER DEFAULT 0,
  custom_title TEXT
);
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, idx INTEGER, created_at REAL,
  user_message TEXT, rewritten TEXT, route TEXT, answer_mode TEXT, answer TEXT,
  tools_json TEXT, citations_json TEXT, stages_json TEXT, tokens INTEGER,
  project_json TEXT, result_json TEXT, feedback INTEGER, feedback_reason TEXT, invite_code TEXT DEFAULT '', full_json TEXT,
  deleted INTEGER DEFAULT 0, is_demo INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, idx);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, turn_id INTEGER, rating INTEGER, reason TEXT, created_at REAL, session_id TEXT
);
CREATE TABLE IF NOT EXISTS resolutions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, value TEXT, created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_resolutions_session ON resolutions(session_id);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
  description TEXT DEFAULT '', info_json TEXT DEFAULT '{}',
  created_at REAL, updated_at REAL, deleted INTEGER DEFAULT 0,
  is_demo INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner, deleted, updated_at);
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL,
  project_id TEXT, session_id TEXT,
  category TEXT NOT NULL, text TEXT NOT NULL,
  origin TEXT NOT NULL, source_json TEXT DEFAULT '{}',
  uses INTEGER DEFAULT 0,
  created_at REAL, updated_at REAL, forgotten_at REAL, last_used_at REAL
);
CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(owner, project_id, forgotten_at);
CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(owner, session_id, forgotten_at);
CREATE TABLE IF NOT EXISTS cancelled_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT DEFAULT '',
  session_id TEXT,
  owner TEXT DEFAULT '',
  created_at REAL,
  user_message TEXT,
  record_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_cancelled_turns_session ON cancelled_turns(session_id, created_at);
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
CREATE TABLE IF NOT EXISTS project_members (
  project_id TEXT NOT NULL,
  uid TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  added_by TEXT,
  created_at REAL,
  removed_at REAL,
  UNIQUE(project_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_project_members_uid ON project_members(uid, removed_at);
CREATE TABLE IF NOT EXISTS project_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  uid TEXT,
  kind TEXT NOT NULL,
  series_id TEXT,
  target_json TEXT,
  summary TEXT,
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_project_events_project ON project_events(project_id, id);
CREATE TABLE IF NOT EXISTS personal_doc_shares (
  doc_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (doc_id, project_id)
);
CREATE INDEX IF NOT EXISTS idx_personal_doc_shares_project ON personal_doc_shares(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_personal_doc_shares_owner ON personal_doc_shares(owner, project_id);
CREATE TABLE IF NOT EXISTS reg_notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_url TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL DEFAULT '',
  publisher TEXT DEFAULT '',
  published_date TEXT DEFAULT '',
  fetched_at REAL NOT NULL,
  body TEXT DEFAULT '',
  codes_json TEXT DEFAULT '[]',
  change_type TEXT NOT NULL DEFAULT '待人工判断',
  related INTEGER NOT NULL DEFAULT 0,
  affected_json TEXT DEFAULT '[]',
  match_json TEXT DEFAULT '[]',
  attachments_json TEXT DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'pending',
  status_by TEXT DEFAULT '',
  status_at REAL
);
CREATE INDEX IF NOT EXISTS idx_reg_notices_status ON reg_notices(status, published_date, id);
CREATE TABLE IF NOT EXISTS reg_watch_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at REAL NOT NULL,
  finished_at REAL NOT NULL,
  ok INTEGER NOT NULL,
  error_kind TEXT DEFAULT '',
  message TEXT DEFAULT '',
  new_count INTEGER NOT NULL DEFAULT 0,
  related_count INTEGER NOT NULL DEFAULT 0,
  trigger TEXT NOT NULL DEFAULT 'schedule'
);
CREATE INDEX IF NOT EXISTS idx_reg_watch_runs_time ON reg_watch_runs(started_at, id);
CREATE TABLE IF NOT EXISTS drawing_comment_changes (
  change_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  session_id TEXT,
  thread_id TEXT,
  turn_id INTEGER,
  actor TEXT,
  version INTEGER,
  undo_version INTEGER,
  status TEXT NOT NULL DEFAULT 'applied',
  actions_json TEXT,
  items_json TEXT,
  created_rules_json TEXT,
  prev_confirm_json TEXT,
  new_confirm_json TEXT,
  prev_feedbacks_json TEXT,
  new_feedbacks_json TEXT,
  error TEXT,
  created_at REAL,
  undone_at REAL,
  undone_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_comment_changes_task ON drawing_comment_changes(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_comment_changes_turn ON drawing_comment_changes(turn_id);
"""

RESOLUTIONS = ("resolved", "partial", "unresolved", "skipped")   # 问题解决确认：已解决 / 部分解决 / 未解决 / 跳过
TIMEOUT_WORDS = ("超时", "超出", "预算")


def turn_flags(rec):
    """一轮的异常标记（写入 turns，供管理后台筛选与统计）：
    is_timeout 整轮超时失败 = 最终没有得到回答（FALLBACK）且工具错误或降级说明里有超时 / 超出时间预算；
    is_fallback regulation_qa 出错后改用 search_clauses（fallback_from = regulation_qa）；
    is_degraded 本轮有降级说明（degraded 非空，如调度模型失败改按规则选工具）。"""
    res = rec.get("result") or {}
    degraded = [str(x) for x in (res.get("degraded") or [])]
    errors = [str(t.get("error", "")) + " ".join(str(e) for e in t.get("errors", []) or []) for t in rec.get("tools") or []]
    text = " ".join(degraded + errors)
    return {"is_timeout": int(rec.get("answer_mode") == "FALLBACK" and any(w in text for w in TIMEOUT_WORDS)),
            "is_fallback": int(res.get("fallback_from") == "regulation_qa"), "is_degraded": int(bool(degraded)),
            "total_ms": int((rec.get("stages") or {}).get("total_ms") or 0)}


def _conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(feedback)")}
        if "session_id" not in cols:    # 10/20 验收整改前建的库：补列
            c.execute("ALTER TABLE feedback ADD COLUMN session_id TEXT")
        for table, col, ddl in (("sessions", "invite_code", "TEXT DEFAULT ''"), ("turns", "invite_code", "TEXT DEFAULT ''"),
                                ("sessions", "deleted", "INTEGER DEFAULT 0"), ("turns", "full_json", "TEXT"),
                                ("sessions", "resolution", "TEXT"), ("sessions", "resolution_at", "REAL"),
                                ("turns", "seq", "INTEGER"), ("turns", "total_ms", "INTEGER"), ("turns", "is_timeout", "INTEGER DEFAULT 0"),
                                ("turns", "is_fallback", "INTEGER DEFAULT 0"), ("turns", "is_degraded", "INTEGER DEFAULT 0"),
                                ("turns", "opening", "INTEGER DEFAULT 0"), ("turns", "drawing_task_id", "TEXT"),
                                # 个人规范库（10/28）：回答是否引用了个人库、本轮检索范围
                                ("turns", "uses_personal", "INTEGER DEFAULT 0"), ("turns", "scope", "TEXT"),
                                # 阶段 2 任务 ②（项目与窗口）：所属项目、窗口类型、标题、图纸系列、项目信息不一致标记
                                ("sessions", "project_id", "TEXT"), ("sessions", "kind", "TEXT DEFAULT 'qa'"),
                                ("sessions", "title", "TEXT"), ("sessions", "drawing_series_id", "TEXT"),
                                ("sessions", "info_mismatch", "INTEGER DEFAULT 0"),
                                # 阶段 2 任务 ③（记忆）：最近一次被注入调度上下文的时间
                                ("memories", "last_used_at", "REAL"),
                                # 阶段 3 任务 ④（评论标注与画笔标注）：这一轮在图上的位置（JSON，没有位置的轮次为 NULL）
                                ("turns", "anchor_json", "TEXT"),
                                # V0.9 门口径：启动时升级旧库，不能依赖待采纳提议接口先被访问
                                ("check_rules", "kind", "TEXT NOT NULL DEFAULT 'room'"),
                                # V0.10 第五节（删除评论）：软删除评论串（第一轮及回复），后台对话记录仍保留
                                ("turns", "deleted", "INTEGER DEFAULT 0"),
                                ("users", "appearance_json", "TEXT"),
                                ("invites", "appearance_json", "TEXT"),
                                # 示例项目与窗口重命名（12/06）
                                ("sessions", "custom_title", "TEXT"),
                                ("projects", "is_demo", "INTEGER DEFAULT 0"),
                                ("turns", "is_demo", "INTEGER DEFAULT 0"),
                                ("users", "demo_seeded", "INTEGER DEFAULT 0"),
                                ("drawing_tasks", "is_demo", "INTEGER DEFAULT 0")):   # 旧库补列
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_item_feedback'").fetchone():
            fcols = {r[1] for r in c.execute("PRAGMA table_info(drawing_item_feedback)")}
            for fcol, fddl in (("proposal_json", "TEXT"), ("proposal_dismissed", "INTEGER DEFAULT 0")):
                if fcol not in fcols:
                    c.execute(f"ALTER TABLE drawing_item_feedback ADD COLUMN {fcol} {fddl}")
        _backfill_turns(c)
        _backfill_drawing_turns(c)
        _recompute_seq(c)
        key = str(DB_PATH)
        if key not in _windows_backfilled:
            # 旧会话补齐只在每个库文件首次 init() 时跑一次：之后新建与关联的图纸窗口都由 projects.mark_drawing_window 写好
            _backfill_drawing_windows(c)
            _windows_backfilled.add(key)


def _backfill_drawing_windows(c):
    """旧会话补齐（阶段 2 跟进）：kind 为空或 'qa'、但 state_json 里有 drawing_task_id 的会话，
    按其任务补 kind='drawing'、drawing_series_id、title（任务已不存在或已清除的，只补 kind，系列与标题留空）。只改这三列，幂等。"""
    rows = c.execute(
        "SELECT id, state_json FROM sessions WHERE COALESCE(kind, '') IN ('', 'qa') AND state_json LIKE '%drawing_task_id%'"
    ).fetchall()
    if not rows:
        return
    has_dt = bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_tasks'").fetchone())
    if has_dt:
        dt_cols = {r[1] for r in c.execute("PRAGMA table_info(drawing_tasks)")}
        series_expr = "COALESCE(series_id, task_id)" if "series_id" in dt_cols else "task_id"
        rev_expr = "COALESCE(revision, 1)" if "revision" in dt_cols else "1"
        purged_expr = "COALESCE(purged, 0)" if "purged" in dt_cols else "0"
    for r in rows:
        raw_tid = _state_of(r["state_json"]).get("drawing_task_id")
        tid = str(raw_tid).strip() if raw_tid else ""
        if not tid:
            continue
        t = None
        if has_dt:
            t = c.execute(
                f"SELECT file_name, {series_expr} AS series_id, {rev_expr} AS revision, {purged_expr} AS purged "
                "FROM drawing_tasks WHERE task_id=?",
                (tid,),
            ).fetchone()
        if t is not None and not t["purged"]:
            stem = Path(t["file_name"] or "drawing.dwg").stem or "未命名图纸"
            title = f"{stem} · 第 {int(t['revision'] or 1)} 版"
            c.execute(
                "UPDATE sessions SET kind='drawing', drawing_series_id=?, title=? WHERE id=?",
                (t["series_id"], title, r["id"]),
            )
        else:
            c.execute(
                "UPDATE sessions SET kind='drawing', drawing_series_id=NULL, title=NULL WHERE id=?",
                (r["id"],),
            )


def _recompute_seq(c):
    """按 10/22 口径重算提问序号：每个邀请码的规范检索对话轮按时间编号 1、2、3……；开场回答、图纸自查模块与示例导入的对话轮为 0。
    只更新与口径不一致的行（幂等）。"""
    rows = c.execute("SELECT id, invite_code, seq, COALESCE(opening, 0) AS op, COALESCE(drawing_task_id, '') AS dt, "
                     "COALESCE(is_demo, 0) AS is_demo FROM turns "
                     "ORDER BY invite_code, created_at, id").fetchall()
    n, code = 0, None
    for r in rows:
        if r["invite_code"] != code:
            code, n = r["invite_code"], 0
        if r["op"] or r["dt"] or r["is_demo"]:
            want = 0
        else:
            n += 1
            want = n
        if r["seq"] != want:
            c.execute("UPDATE turns SET seq=? WHERE id=?", (want, r["id"]))


def _backfill_drawing_turns(c):
    """旧库的轮次补"所属图纸任务"（10/22，管理后台日志按模块区分）：drawing_task_id 为 NULL 的行——
    图纸回答（answer_mode = DRAWING）取完整结果中的任务编号；会话目前关联了图纸任务的，从该会话第一次图纸回答（或开场回答）起的各轮归入该任务；
    其余记为 ''（规范检索）。新写入的轮次在 add_turn 时直接记录。"""
    rows = c.execute("SELECT id, session_id, idx, answer_mode, opening, full_json FROM turns WHERE drawing_task_id IS NULL "
                     "ORDER BY session_id, idx").fetchall()
    if not rows:
        return
    linked = {}
    for r in c.execute("SELECT id, state_json FROM sessions"):
        try:
            st = json.loads(r["state_json"] or "{}")
        except ValueError:
            st = {}
        if isinstance(st, dict) and st.get("drawing_task_id"):
            linked[r["id"]] = st["drawing_task_id"]
    start = {}
    for r in rows:
        if r["answer_mode"] == "DRAWING" or r["opening"]:
            start.setdefault(r["session_id"], r["idx"])
    for r in rows:
        tid = ""
        if r["answer_mode"] == "DRAWING":
            try:
                tid = ((json.loads(r["full_json"] or "{}").get("drawing") or {}).get("task_id")) or ""
            except (ValueError, AttributeError):
                tid = ""
        if not tid and r["session_id"] in linked and r["session_id"] in start and r["idx"] >= start[r["session_id"]]:
            tid = linked[r["session_id"]]
        if not tid and r["answer_mode"] == "DRAWING":
            tid = linked.get(r["session_id"], "")
        c.execute("UPDATE turns SET drawing_task_id=? WHERE id=?", (tid, r["id"]))


def _backfill_turns(c):
    """旧库的轮次补：该邀请码的第几条提问（seq）、整轮耗时与异常标记。只处理还没有 seq 的行。"""
    rows = c.execute("SELECT id, invite_code, answer_mode, tools_json, stages_json, result_json FROM turns WHERE seq IS NULL "
                     "ORDER BY created_at, id").fetchall()
    if not rows:
        return
    counts = {code: n for code, n in c.execute("SELECT invite_code, COALESCE(MAX(seq), 0) FROM turns GROUP BY invite_code")}
    for r in rows:
        code = r["invite_code"] or ""
        counts[code] = counts.get(code, 0) + 1
        loads = lambda x: json.loads(x) if x else None   # noqa: E731
        try:
            flags = turn_flags({"answer_mode": r["answer_mode"], "tools": loads(r["tools_json"]) or [],
                                "stages": loads(r["stages_json"]) or {}, "result": loads(r["result_json"]) or {}})
        except ValueError:
            flags = {"is_timeout": 0, "is_fallback": 0, "is_degraded": 0, "total_ms": 0}
        c.execute("UPDATE turns SET seq=?, total_ms=?, is_timeout=?, is_fallback=?, is_degraded=? WHERE id=?",
                  (counts[code], flags["total_ms"], flags["is_timeout"], flags["is_fallback"], flags["is_degraded"], r["id"]))


def new_session_id():
    return uuid.uuid4().hex


def get_session(sid, create=True, owner="", project_id=None, kind="qa"):
    """owner：新建会话时记录所属邀请码（已存在的会话不改）；project_id / kind 只在新建时写入。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            if not create:
                return None
            now = time.time()
            c.execute("INSERT INTO sessions(id, created_at, updated_at, invite_code, project_id, kind) VALUES (?,?,?,?,?,?)",
                      (sid, now, now, owner or "", project_id or None, kind or "qa"))
            row = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    return {"id": row["id"], "project": json.loads(row["project_json"] or "{}"), "summary": row["summary"] or "",
            "summarized_turns": row["summarized_turns"] or 0, "state": json.loads(row["state_json"] or "{}"),
            "invite_code": row["invite_code"] or "",
            "project_id": row["project_id"], "kind": row["kind"] or "qa",
            "title": (row["custom_title"] if "custom_title" in row.keys() and row["custom_title"] else row["title"]) or "",
            "drawing_series_id": row["drawing_series_id"], "info_mismatch": int(row["info_mismatch"] or 0),
            "deleted": int(row["deleted"] or 0)}


def session_owner(sid):
    """会话所属的邀请码；会话不存在返回 None，第 5 步之前建的会话返回空字符串（不限制访问）。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT invite_code FROM sessions WHERE id=?", (sid,)).fetchone()
    return None if row is None else (row["invite_code"] or "")


def save_session(s):
    now = time.time()
    with _lock, _conn() as c:
        c.execute("UPDATE sessions SET updated_at=?, project_json=?, summary=?, summarized_turns=?, state_json=? WHERE id=?",
                  (now, json.dumps(s["project"], ensure_ascii=False), s["summary"], s["summarized_turns"],
                   json.dumps(s["state"], ensure_ascii=False), s["id"]))
        row = c.execute("SELECT project_id FROM sessions WHERE id=?", (s["id"],)).fetchone()
        if row and row["project_id"]:
            c.execute("UPDATE projects SET updated_at=? WHERE id=? AND COALESCE(deleted, 0)=0", (now, row["project_id"]))


def turns(sid, since_idx=0):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM turns WHERE session_id=? AND idx>=? ORDER BY idx", (sid, since_idx)).fetchall()
    return [dict(r) for r in rows]


def count_turns(sid):
    with _lock, _conn() as c:
        return c.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (sid,)).fetchone()[0]


OPENING_FILTER = "COALESCE(t.opening, 0) = 0"     # 统计口径：排除图纸核对的开场回答（不是用户提问）
QA_FILTER = "COALESCE(t.drawing_task_id, '') = ''"   # 规范检索模块的对话轮（10/22：图纸自查模块的对话轮单独统计）
DEMO_FILTER = "COALESCE(t.is_demo, 0) = 0"           # 示例项目导入的轮次不计入管理后台统计、日志与报表


def add_turn(sid, rec):
    with _lock, _conn() as c:
        idx = c.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM turns WHERE session_id=?", (sid,)).fetchone()[0]
        code = rec.get("invite_code", "")
        seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE invite_code=? AND COALESCE(is_demo, 0) = 0", (code,)).fetchone()[0]   # 该邀请码的第几条提问
        opening = 1 if rec.get("opening") else 0
        if opening or rec.get("drawing_task_id"):
            # 图纸核对的开场回答、图纸自查模块的对话轮（10/22）：不占"规定任务"提问序号，不计入规范检索的统计（在图纸统计中单独计数）
            seq = 0
        fl = turn_flags(rec)
        cur = c.execute(
            "INSERT INTO turns(session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, tools_json, "
            "citations_json, stages_json, tokens, project_json, result_json, invite_code, seq, total_ms, is_timeout, is_fallback, is_degraded, "
            "opening, drawing_task_id, uses_personal, scope, anchor_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, idx, time.time(), rec["user_message"], rec["rewritten"], rec["route"], rec["answer_mode"], rec["answer"],
             json.dumps(rec["tools"], ensure_ascii=False), json.dumps(rec["citations"], ensure_ascii=False),
             json.dumps(rec["stages"], ensure_ascii=False), rec["tokens"], json.dumps(rec["project"], ensure_ascii=False),
             json.dumps(rec["result"], ensure_ascii=False), code, seq, fl["total_ms"], fl["is_timeout"], fl["is_fallback"], fl["is_degraded"], opening,
             rec.get("drawing_task_id") or "", 1 if rec.get("uses_personal") else 0, rec.get("scope") or "",
             json.dumps(rec["anchor"], ensure_ascii=False) if rec.get("anchor") else None))
        rule_id = (rec["result"].get("my_rule") or {}).get("rule_id")
        if rule_id and not (rec.get("anchor") or {}).get("thread_id"):
            c.execute(
                "UPDATE user_rules SET rule_json=json_set(rule_json, '$.source.thread_id', ?) "
                "WHERE rule_id=? AND owner=? AND json_extract(rule_json, '$.source.type')='自定义要求'",
                (str(cur.lastrowid), rule_id, code),
            )
        if not opening:
            srow = c.execute("SELECT kind, title FROM sessions WHERE id=?", (sid,)).fetchone()
            if srow and (srow["kind"] or "qa") == "qa" and not (srow["title"] or ""):
                c.execute("UPDATE sessions SET title=? WHERE id=?", ((rec["user_message"] or "")[:30], sid))
        return cur.lastrowid, idx


_full_result_hooks = []


def register_full_result_hook(fn):
    if fn not in _full_result_hooks:
        _full_result_hooks.append(fn)


def save_full_result(turn_id, result):
    """把返回给前端的完整结果存库（含 structured、citations、deprecation_notices 等），供历史对话恢复。"""
    with _lock, _conn() as c:
        c.execute("UPDATE turns SET full_json=? WHERE id=?", (json.dumps(result, ensure_ascii=False), turn_id))
        for fn in list(_full_result_hooks):
            fn(c, turn_id)


def add_cancelled_turn(request_id, session_id, owner, user_message, rec):
    """记录被停止的提问（只留档，不写 turns，不进历史、统计、序号与摘要）。"""
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO cancelled_turns(request_id, session_id, owner, created_at, user_message, record_json) VALUES (?,?,?,?,?,?)",
            (request_id or "", session_id, owner or "", time.time(), user_message, json.dumps(rec, ensure_ascii=False)),
        )
        return cur.lastrowid


def update_turn_stages(turn_id, stages):
    """在记忆提取、摘要压缩完成后更新 turns.stages_json。"""
    with _lock, _conn() as c:
        c.execute("UPDATE turns SET stages_json=? WHERE id=?", (json.dumps(stages, ensure_ascii=False), turn_id))


def set_resolution(sid, value):
    """记录对话的问题解决确认；修改时保留历史（resolutions 表），sessions.resolution 以最后一次为准。"""
    now = time.time()
    with _lock, _conn() as c:
        c.execute("INSERT INTO resolutions(session_id, value, created_at) VALUES (?,?,?)", (sid, value, now))
        c.execute("UPDATE sessions SET resolution=?, resolution_at=? WHERE id=?", (value, now, sid))
    return now


def get_resolution(sid):
    with _lock, _conn() as c:
        row = c.execute("SELECT resolution, resolution_at FROM sessions WHERE id=?", (sid,)).fetchone()
    return (row["resolution"], row["resolution_at"]) if row else (None, None)


def list_sessions(invite_code):
    """本邀请码的会话，按最后更新时间倒序；不含已删除的和还没有任何一轮的。标题 = 第一条用户消息的前 30 字。
    drawing_task_id：会话关联的图纸自查任务（第 6 步，存在会话状态中），未关联为 None。"""
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT s.id, s.updated_at, s.resolution, s.state_json, s.custom_title, (SELECT COUNT(*) FROM turns t WHERE t.session_id = s.id) AS n, "
            "(SELECT user_message FROM turns t WHERE t.session_id = s.id ORDER BY idx LIMIT 1) AS first_msg "
            "FROM sessions s WHERE s.invite_code = ? AND COALESCE(s.deleted, 0) = 0 ORDER BY s.updated_at DESC",
            (invite_code,)).fetchall()
    return [{"id": r["id"], "title": r["custom_title"] if r["custom_title"] else (r["first_msg"] or "")[:30], "updated_at": r["updated_at"], "turns": r["n"],
             "resolution": r["resolution"], "drawing_task_id": _state_of(r["state_json"]).get("drawing_task_id")}
            for r in rows if r["n"] > 0]


def _state_of(state_json):
    try:
        s = json.loads(state_json) if state_json else {}
    except ValueError:
        return {}
    return s if isinstance(s, dict) else {}


def session_turns(sid):
    """会话每一轮的原始记录（含完整结果 full_json，早期记录没有；不含已软删除的评论轮）。"""
    with _lock, _conn() as c:
        rows = c.execute("SELECT id, idx, created_at, user_message, answer, answer_mode, full_json, feedback, feedback_reason "
                         "FROM turns WHERE session_id=? AND COALESCE(deleted, 0)=0 ORDER BY idx", (sid,)).fetchall()
    return [dict(r) for r in rows]


def turn_speakers(sid):
    """{turn_id: 发言人 uid}（阶段 5 任务 ②：共享图纸窗口的评论作者；没有记录的为空串）。"""
    with _lock, _conn() as c:
        rows = c.execute("SELECT id, invite_code FROM turns WHERE session_id=? AND COALESCE(deleted, 0)=0", (sid,)).fetchall()
    return {r["id"]: (r["invite_code"] or "") for r in rows}


def turns_for_restore(sid):
    """历史对话恢复用：每轮的完整结果已解析成 dict（早期记录没有，result 为 None）。"""
    out = []
    for t in session_turns(sid):
        try:
            result = json.loads(t["full_json"]) if t["full_json"] else None
        except ValueError:
            result = None
        out.append({**{k: v for k, v in t.items() if k != "full_json"}, "result": result})
    return out


def _anchor_of(raw):
    try:
        a = json.loads(raw) if raw else None
    except ValueError:
        return None
    return a if isinstance(a, dict) else None


def thread_root(sid, thread_id):
    """评论串的第一轮（阶段 3 任务 ④）：本窗口里带位置、未删除、且自己不是某条评论的回复的一轮 → 它的位置 dict；不是（含不存在、已删除、属于别的窗口）返回 None。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT anchor_json FROM turns WHERE id=? AND session_id=? AND COALESCE(deleted, 0)=0", (thread_id, sid)).fetchone()
    a = _anchor_of(row["anchor_json"]) if row else None
    return a if a and not a.get("thread_id") else None


def comment_thread_info(sid, thread_id):
    """查询本窗口某条评论串第一轮信息（权限校验用）：返回 {'id', 'author', 'deleted'}，不是本窗口评论第一轮返回 None。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT id, invite_code, anchor_json, COALESCE(deleted, 0) AS deleted FROM turns WHERE id=? AND session_id=?", (thread_id, sid)).fetchone()
    if not row:
        return None
    a = _anchor_of(row["anchor_json"])
    if not a or a.get("thread_id"):
        return None
    return {"id": row["id"], "author": row["invite_code"] or "", "deleted": bool(row["deleted"])}


def soft_delete_comment_thread(sid, thread_id):
    """软删除一条评论串（第一轮及全部回复，设 turns.deleted=1）；不退额度，管理后台仍可查。返回被标为删除的轮数。"""
    with _lock, _conn() as c:
        rows = c.execute("SELECT id, anchor_json FROM turns WHERE session_id=? AND anchor_json IS NOT NULL AND COALESCE(deleted, 0)=0", (sid,)).fetchall()
        ids = []
        for r in rows:
            a = _anchor_of(r["anchor_json"])
            if not a:
                continue
            if (r["id"] == thread_id and not a.get("thread_id")) or a.get("thread_id") == thread_id:
                ids.append(r["id"])
        if not ids:
            return 0
        ph = ",".join("?" for _ in ids)
        return c.execute(f"UPDATE turns SET deleted=1 WHERE session_id=? AND id IN ({ph})", (sid, *ids)).rowcount


def _comment_threads_with_conn(c, sid):
    """在已持锁的连接快照里读取评论串与每轮完整结果（含 full_json）。"""
    rows = c.execute(
        "SELECT id, anchor_json FROM turns WHERE session_id=? AND anchor_json IS NOT NULL AND COALESCE(deleted, 0)=0 ORDER BY idx",
        (sid,),
    ).fetchall()
    anchors = {r["id"]: _anchor_of(r["anchor_json"]) for r in rows}
    turn_rows = c.execute(
        "SELECT id, idx, created_at, user_message, answer, answer_mode, full_json, feedback, feedback_reason "
        "FROM turns WHERE session_id=? AND COALESCE(deleted, 0)=0 ORDER BY idx",
        (sid,),
    ).fetchall()
    restore = {}
    for r in turn_rows:
        if r["id"] not in anchors:
            continue
        t = dict(r)
        try:
            result = json.loads(t["full_json"]) if t["full_json"] else None
        except ValueError:
            result = None
        restore[t["id"]] = {**{k: v for k, v in t.items() if k != "full_json"}, "result": result}
    threads = {}
    for tid, a in anchors.items():
        if a is not None and not a.get("thread_id"):
            threads[tid] = {"thread_id": tid, "anchor": a, "created_at": restore[tid]["created_at"], "turns": []}
    for tid, a in anchors.items():
        key = (a or {}).get("thread_id") or tid
        if a is not None and key in threads:
            threads[key]["turns"].append(restore[tid])
    return list(threads.values())


def comment_threads(sid):
    """本窗口的全部未删除评论串（按第一轮升序）：[{thread_id, anchor, created_at, turns: [{turn_id, turn_index, created_at, user_message, answer,
    answer_mode, result, feedback…}]}]。只含 turns 表里未删除的轮次（被停止的轮次在 cancelled_turns，不出现）；每轮字段与 turns_for_restore 相同。"""
    with _lock, _conn() as c:
        return _comment_threads_with_conn(c, sid)


def is_deleted(sid):
    with _lock, _conn() as c:
        row = c.execute("SELECT deleted FROM sessions WHERE id=?", (sid,)).fetchone()
    return bool(row and row["deleted"])


def delete_session(sid):
    """软删除：列表中不再显示，日志与统计保留。"""
    with _lock, _conn() as c:
        return c.execute("UPDATE sessions SET deleted=1 WHERE id=?", (sid,)).rowcount > 0


def add_feedback(session_id, turn_id, rating, reason=""):
    """返回 (状态, feedback_id)。状态：ok / turn_not_found / wrong_session。
    同一轮可多次评价：feedback 表保留全部历史，turns.feedback 只存最新一次（覆盖写入）。"""
    with _lock, _conn() as c:
        row = c.execute("SELECT session_id FROM turns WHERE id=?", (turn_id,)).fetchone()
        if row is None:
            return "turn_not_found", None
        if row["session_id"] != session_id:
            return "wrong_session", None
        cur = c.execute("INSERT INTO feedback(turn_id, rating, reason, created_at, session_id) VALUES (?,?,?,?,?)",
                        (turn_id, rating, reason, time.time(), session_id))
        c.execute("UPDATE turns SET feedback=?, feedback_reason=? WHERE id=?", (rating, reason, turn_id))
        return "ok", cur.lastrowid


def feedback_stats(session_id=None):
    """采用率：按每轮最新评价计算（turns.feedback），点赞轮数 / 有评价的轮数。"""
    sql = ("SELECT SUM(feedback = 1), SUM(feedback = -1) FROM turns WHERE feedback IS NOT NULL AND COALESCE(opening, 0) = 0 "
           "AND COALESCE(drawing_task_id, '') = '' AND COALESCE(is_demo, 0) = 0")       # 规范检索口径：不含图纸自查模块与示例导入的对话轮
    args = ()
    if session_id:
        sql += " AND session_id=?"
        args = (session_id,)
    with _lock, _conn() as c:
        like, dislike = c.execute(sql, args).fetchone()
    like, dislike = like or 0, dislike or 0
    rated = like + dislike
    return {"rated_turns": rated, "likes": like, "dislikes": dislike,
            "adoption_rate": round(like / rated, 4) if rated else None}
