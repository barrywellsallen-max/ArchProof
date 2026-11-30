-- 来源：fd8fd87253bfc134adad13e3ccab3273f271ef84 的 store/auth/admin/drawing_api/personal_api 启动建表与补列。
-- 无业务数据；用于逐表对比升级后与新库的列定义，列顺序允许不同。
BEGIN TRANSACTION;
CREATE TABLE admin_tokens (
  token TEXT PRIMARY KEY, username TEXT, created_at REAL, expires_at REAL
);
CREATE TABLE admin_users (
  username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, disabled INTEGER DEFAULT 0, created_at REAL, last_login_at REAL
);
CREATE TABLE cancelled_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT DEFAULT '',
  session_id TEXT,
  owner TEXT DEFAULT '',
  created_at REAL,
  user_message TEXT,
  record_json TEXT
);
CREATE TABLE check_rule_exclusions (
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
CREATE TABLE check_rules (
  rule_id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  project_id TEXT,
  source_series_id TEXT NOT NULL,
  category TEXT NOT NULL,
  text TEXT NOT NULL,
  conditions_json TEXT NOT NULL,
  scope TEXT NOT NULL,
  source_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  created_at REAL,
  updated_at REAL
);
CREATE TABLE drawing_item_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, item_key TEXT, value TEXT, note TEXT, version INTEGER, created_at REAL
, source TEXT DEFAULT 'manual');
CREATE TABLE drawing_tasks (
  task_id TEXT PRIMARY KEY, code TEXT, file_name TEXT, size INTEGER, premise_json TEXT,
  status TEXT, stage TEXT, created_at REAL, started_at REAL, finished_at REAL, seconds REAL,
  whole_status TEXT, overall TEXT, summary_json TEXT, result_json TEXT, error TEXT,
  counted INTEGER DEFAULT 0, purged INTEGER DEFAULT 0, day TEXT
, recheck_count INTEGER DEFAULT 0, item_counts_json TEXT, plan_ai INTEGER DEFAULT 0, dwg_sha TEXT, feedback_counts_json TEXT, series_id TEXT, revision INTEGER DEFAULT 1, parent_task_id TEXT, files_purged INTEGER DEFAULT 0, digest_json TEXT, revise_note TEXT, converted_from TEXT, confirm_status TEXT, confirm_reason TEXT, confirm_version INTEGER, confirm_json TEXT, confirm_meta_json TEXT, carried_json TEXT, height_source TEXT);
CREATE TABLE drawing_usage_daily (
  code TEXT, day TEXT, count INTEGER DEFAULT 0, PRIMARY KEY (code, day)
);
CREATE TABLE drawing_versions (
  task_id TEXT, version INTEGER, kind TEXT, created_at REAL, corrections_json TEXT, changes_json TEXT,
  overall TEXT, summary_json TEXT, result_json TEXT, project_info_json TEXT, actor TEXT, PRIMARY KEY (task_id, version)
);
CREATE TABLE feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, turn_id INTEGER, rating INTEGER, reason TEXT, created_at REAL, session_id TEXT
);
CREATE TABLE invites (
  code TEXT PRIMARY KEY, note TEXT DEFAULT '', disabled INTEGER DEFAULT 0, created_at REAL
, uid TEXT DEFAULT '', major TEXT DEFAULT '', years TEXT DEFAULT '', org TEXT DEFAULT '');
CREATE TABLE login_tokens (
  token TEXT PRIMARY KEY, code TEXT, created_at REAL, expires_at REAL
);
CREATE TABLE memories (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL,
  project_id TEXT, session_id TEXT,
  category TEXT NOT NULL, text TEXT NOT NULL,
  origin TEXT NOT NULL, source_json TEXT DEFAULT '{}',
  uses INTEGER DEFAULT 0,
  created_at REAL, updated_at REAL, forgotten_at REAL, last_used_at REAL
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE personal_docs (
  doc_id TEXT PRIMARY KEY, owner TEXT, invite_code TEXT, file_name TEXT, size INTEGER, pages INTEGER,
  status TEXT, stage TEXT, job TEXT DEFAULT 'process', return_status TEXT, pages_done INTEGER DEFAULT 0,
  created_at REAL, started_at REAL, finished_at REAL, error TEXT, attempts INTEGER DEFAULT 0,
  meta_guess_json TEXT, meta_json TEXT, relation_json TEXT, clause_count INTEGER DEFAULT 0, suspect_count INTEGER DEFAULT 0,
  usage_json TEXT, ocr_pages INTEGER DEFAULT 0, index_json TEXT, agreed_at REAL, confirmed_at REAL, deleted INTEGER DEFAULT 0
, deleted_at REAL);
CREATE TABLE project_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  uid TEXT,
  kind TEXT NOT NULL,
  series_id TEXT,
  target_json TEXT,
  summary TEXT,
  created_at REAL
);
CREATE TABLE project_members (
  project_id TEXT NOT NULL,
  uid TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member',
  added_by TEXT,
  created_at REAL,
  removed_at REAL,
  UNIQUE(project_id, uid)
);
CREATE TABLE projects (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
  description TEXT DEFAULT '', info_json TEXT DEFAULT '{}',
  created_at REAL, updated_at REAL, deleted INTEGER DEFAULT 0
);
CREATE TABLE reg_notices (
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
CREATE TABLE reg_watch_runs (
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
CREATE TABLE resolutions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, value TEXT, created_at REAL
);
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, created_at REAL, updated_at REAL,
  project_json TEXT DEFAULT '{}', summary TEXT DEFAULT '', summarized_turns INTEGER DEFAULT 0,
  state_json TEXT DEFAULT '{}', invite_code TEXT DEFAULT '', deleted INTEGER DEFAULT 0
, resolution TEXT, resolution_at REAL, project_id TEXT, kind TEXT DEFAULT 'qa', title TEXT, drawing_series_id TEXT, info_mismatch INTEGER DEFAULT 0);
CREATE TABLE turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, idx INTEGER, created_at REAL,
  user_message TEXT, rewritten TEXT, route TEXT, answer_mode TEXT, answer TEXT,
  tools_json TEXT, citations_json TEXT, stages_json TEXT, tokens INTEGER,
  project_json TEXT, result_json TEXT, feedback INTEGER, feedback_reason TEXT, invite_code TEXT DEFAULT '', full_json TEXT
, seq INTEGER, total_ms INTEGER, is_timeout INTEGER DEFAULT 0, is_fallback INTEGER DEFAULT 0, is_degraded INTEGER DEFAULT 0, opening INTEGER DEFAULT 0, drawing_task_id TEXT, uses_personal INTEGER DEFAULT 0, scope TEXT, anchor_json TEXT);
CREATE TABLE usage_daily (
  code TEXT, day TEXT, count INTEGER DEFAULT 0, PRIMARY KEY (code, day)
);
CREATE TABLE users (
  uid TEXT PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  secq TEXT,
  secq_hash TEXT,
  must_change INTEGER DEFAULT 0,
  tags_json TEXT DEFAULT '{}',
  disabled INTEGER DEFAULT 0,
  created_at REAL,
  last_login_at REAL
);
CREATE INDEX idx_turns_session ON turns(session_id, idx);
CREATE INDEX idx_resolutions_session ON resolutions(session_id);
CREATE INDEX idx_projects_owner ON projects(owner, deleted, updated_at);
CREATE INDEX idx_memories_project ON memories(owner, project_id, forgotten_at);
CREATE INDEX idx_memories_session ON memories(owner, session_id, forgotten_at);
CREATE INDEX idx_cancelled_turns_session ON cancelled_turns(session_id, created_at);
CREATE INDEX idx_check_rules_project ON check_rules(code, project_id, status);
CREATE INDEX idx_check_rules_series ON check_rules(code, source_series_id, status);
CREATE INDEX idx_check_rule_exclusions_series ON check_rule_exclusions(code, series_id);
CREATE INDEX idx_project_members_uid ON project_members(uid, removed_at);
CREATE INDEX idx_project_events_project ON project_events(project_id, id);
CREATE INDEX idx_reg_notices_status ON reg_notices(status, published_date, id);
CREATE INDEX idx_reg_watch_runs_time ON reg_watch_runs(started_at, id);
CREATE INDEX idx_drawing_tasks_code ON drawing_tasks(code, day);
CREATE INDEX idx_drawing_item_feedback ON drawing_item_feedback(task_id, item_key, id);
CREATE INDEX idx_drawing_tasks_series ON drawing_tasks(series_id);
CREATE INDEX idx_personal_docs_owner ON personal_docs(owner, deleted, status);
DELETE FROM "sqlite_sequence";
COMMIT;
