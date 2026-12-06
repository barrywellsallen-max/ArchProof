# -*- coding: utf-8 -*-
"""图纸自查接口（第 6 步）。字段说明见 docs/图纸自查接口说明.md。

- POST /api/drawing/check                     multipart 上传 DWG 与前提参数，返回 task_id（后台处理）
- GET  /api/drawing/check/{task_id}           查询进度与结果（最新版本 + 版本列表；?version=n 取指定版本）
- POST /api/drawing/check/{task_id}/recheck   提交修正项，用保存的读图明细重新判定（不重新解析 DWG）
- GET  /api/drawing/check/{task_id}/figures/{figure_id}.svg  定位图（局部图 / 全图缩略图），首次请求时生成并缓存（10/22）
- GET  /api/drawing/check/{task_id}/annotations       审图批注与修订清单（V0.4，?version=n），底图 annotations/{page_id}.svg 按需生成
- GET  /api/drawing/check/{task_id}/export/{name}     下载：annotations.dxf、annotations.pdf、checklist.xlsx、checklist.pdf（V0.4）
- POST /api/drawing/check/{task_id}/items/{object_id}/feedback  设计师逐条反馈：已解决 / 未解决 / 不认同（V0.4）
- GET  /api/drawing/tasks                     本邀请码未过期的任务列表（历史侧边栏，按上传时间倒序）
- GET  /api/drawing/rules                     规则列表、前提选项、限额与隐私说明（供上传页展示）

要点：
- 需登录（app.py 的 access_control 已拦截 /api/*），只能查、改自己邀请码的任务；
- 后台线程排队、每份图纸一个子进程（drawing/worker.py），整份超时 DRAWING_TIMEOUT_S 后终止子进程；不占用问答并发名额；
- 图纸单独计次：每个邀请码每天 DRAWING_DAILY_LIMIT 份，按上传的 DWG 文件计；"格式不支持""导出不完整"、处理失败与超时不计入；
  上传时按"今日已用 + 处理中"预占；重新检查不计入每日额度，每个任务最多 DRAWING_RECHECK_LIMIT 次（默认 20）；
- 文件大小上限 DRAWING_MAX_MB；只接受 .dwg 且文件头为 AC10xx；
- 上传的 DWG 与读图明细保留 DRAWING_RETENTION_HOURS（默认 24）小时，期间可重新检查，到期删除文件并清除各版本结果
  （任务记录保留，供管理后台统计，不含图纸内容）。启动时与每小时清理一次（10/21 产品决定，规则文档第八部分）；
- 每个检查项的条文原文由主进程用 get_clause 取得（drawing.rules.attach_clauses）。
"""
import copy
import json
import math
import multiprocessing as mp
import os
import queue
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from retrieval import config as rconfig

from . import auth, check_rules, collab, events, members, mode, store

router = APIRouter(prefix="/api/drawing")


def _env_int(name, default):
    try:
        return int(os.environ.get(name) or rconfig.load_env().get(name) or default)
    except (TypeError, ValueError):
        return default


def daily_limit():
    """每个邀请码每天的图纸份数；0 表示不限（V0.5.1 开发期开关，上线必须为正数）。"""
    return 0 if mode.is_local() else max(0, _env_int("DRAWING_DAILY_LIMIT", 5))


def quota_enabled():
    return daily_limit() > 0


def revise_quota_enabled():
    """复查上传"差异过大"时是否按新上传计额度（DRAWING_REVISE_QUOTA，默认 1；0 = 一律不计，V0.5.1 开发期开关）。
    差异过大的判断与提示照常保留，关闭时只是不计额度。"""
    return not mode.is_local() and _env_int("DRAWING_REVISE_QUOTA", 1) > 0


def max_mb():
    return _env_int("DRAWING_MAX_MB", 20)


def retention_hours():
    """图纸文件与读图明细的保留小时数；0 表示不删除（V0.5.1 开发期开关，上线必须为 24）。"""
    return 0 if mode.is_local() else max(0, _env_int("DRAWING_RETENTION_HOURS", 24))


def files_auto_delete():
    return retention_hours() > 0


def timeout_s():
    return _env_int("DRAWING_TIMEOUT_S", 120)


def recheck_limit():
    return _env_int("DRAWING_RECHECK_LIMIT", 20)


def result_retention_days():
    """检查结果（不含图纸文件与读图明细）的保留天数（V0.5，供改后复查对比；默认 7）；0 表示不删除（V0.5.1 开发期开关）。"""
    return 0 if mode.is_local() else max(0, _env_int("DRAWING_RESULT_RETENTION_DAYS", 7))


def results_auto_delete():
    return result_retention_days() > 0


DEV_PRIVACY = "开发测试版本：图纸暂不自动删除"


def dev_notices():
    """开发期开关处于关闭状态时的提示（启动日志、健康检查、管理后台图纸页顶部）；全部为上线值时为空列表。"""
    if mode.is_local():
        return []
    out = []
    f, r = files_auto_delete(), results_auto_delete()
    if not f and not r:
        out.append("图纸与结果不自动删除（仅限开发）")
    elif not f:
        out.append("图纸文件不自动删除（仅限开发）")
    elif not r:
        out.append("检查结果不自动删除（仅限开发）")
    if not quota_enabled():
        out.append("图纸每日额度已关闭（仅限开发）")
    if not revise_quota_enabled():
        out.append("复查差异过大不计额度（仅限开发）")
    return out


def dev_flags():
    """健康检查与管理后台用：两组开关的当前取值（true = 上线值）与提示。"""
    return {"daily_quota": quota_enabled(), "revise_quota": revise_quota_enabled(),
            "delete_files": files_auto_delete(), "delete_results": results_auto_delete(), "notices": dev_notices()}


def revision_limit():
    """同一份图纸最多几版（第 1 版为首次上传，V0.5 默认 10）。"""
    return _env_int("DRAWING_REVISION_LIMIT", 10)


def revise_new_ratio():
    """复查上传"差异过大"的阈值：无法对应的对象占上一版可对应对象的比例超过此值时按新上传处理并计额度（V0.5，默认 0.5）。"""
    try:
        return float(os.environ.get("DRAWING_REVISE_NEW_RATIO") or rconfig.load_env().get("DRAWING_REVISE_NEW_RATIO") or 0.5)
    except (TypeError, ValueError):
        return 0.5


PLAN_AI_HELP_GLM = "开启后会把房间局部截图，以及房间名称、尺寸等检查信息发送给智谱 GLM，用于识别房间类别和生成说明"


def explain_vendor():
    """通俗说明发给谁（与 drawing/revise/explain.py provider() 一致）。"""
    from drawing.revise import explain
    return "DeepSeek" if explain.provider() == "deepseek" else "智谱 GLM"


def _vendor_seg():
    """隐私说明里的厂商名；glm 时写法与改动前逐字相同（"发送给智谱 GLM 生成"）。"""
    return "智谱 GLM " if explain_vendor() == "智谱 GLM" else f" {explain_vendor()} "


def plan_ai_help():
    """上传页 AI 开关的说明；说明模型为 glm 时与改动前逐字相同。"""
    if explain_vendor() == "智谱 GLM":
        return PLAN_AI_HELP_GLM
    return f"开启后会把房间局部截图发送给智谱 GLM 识别房间类别，并把房间名称、尺寸等检查信息发送给 {explain_vendor()} 生成说明"


def plan_ai_enabled():
    """服务器是否开启 AI 辅助识别（默认开启，DRAWING_PLAN_AI=0 关闭）。用户在上传页还可以按任务关闭。"""
    return str(os.environ.get("DRAWING_PLAN_AI") or rconfig.load_env().get("DRAWING_PLAN_AI") or "1").strip() in ("1", "true", "True", "是")


def plan_ai_timeout_s():
    return _env_int("DRAWING_PLAN_AI_TIMEOUT_S", 120)


def _format_retention_hours(h=None):
    """面向用户的保留时长文案：小时数为 24 的整数倍且 ≥ 48 时写 'N 天'（如 168 → '7 天'），否则写 'N 小时'。"""
    hours = retention_hours() if h is None else int(h)
    if hours >= 48 and hours % 24 == 0:
        return f"{hours // 24} 天"
    return f"{hours} 小时"


def files_gone_reason(subject="图纸文件", hours=False, tail="被删除"):
    """图纸文件缺失（在线版到期删除，或本地版用户自己删掉 / 移走）时给用户的原因短语。
    在线版与改前逐字相同（hours=True 时带保留时长括号）；本地版说明文件已不在本机。"""
    if mode.is_local():
        return f"{subject}已不在本机"
    reason = f"{subject}已超过保留时长"
    if hours:
        reason += f"（{_format_retention_hours()}）"
    return reason + tail


def _retention_text():
    """隐私说明中的保留期部分：删除开关关闭时不写"N 小时/天删除"的承诺（V0.5.1）。"""
    h, d = retention_hours(), result_retention_days()
    if files_auto_delete():
        a = f"上传后保留 {_format_retention_hours(h)}，期间可与助手核对识别信息并重新检查，到期自动删除"
    else:
        a = f"{DEV_PRIVACY}，可随时与助手核对识别信息并重新检查"
    if results_auto_delete():
        b = f"检查结果（不含图纸）保留 {d} 天，供上传修改后的图纸时逐条对比，到期自动删除"
    else:
        b = "检查结果暂不自动删除，供上传修改后的图纸时逐条对比"
    return a, b


def privacy_text():
    if mode.is_local():
        prefix = f"本地模式：图纸与检查结果只保存在本机（{upload_dir().resolve()}）；"
        if plan_ai_enabled():
            return (prefix + "开启 AI 辅助识别时，会把房间局部截图发送给智谱 GLM 识别房间类别，并把检查结果的文字与数字（不含图片）发送给"
                    + _vendor_seg() + "生成通俗说明；关闭后这份图纸不向外部发送任何内容")
        return prefix + "图纸只在本机处理，不发送给第三方"
    a, b = _retention_text()
    if plan_ai_enabled():
        return (f"图纸保存在本服务器，{a}；{b}。"
                f"开启 AI 辅助识别时，会把房间局部截图发送给智谱 GLM 识别房间类别，并把检查结果的文字与数字（不含图片）发送给{_vendor_seg()}生成通俗说明；"
                f"关闭后这份图纸不向外部发送任何内容")
    return f"图纸仅在本服务器处理，不发送给第三方；{a}；{b}"


def upload_dir():
    d = os.environ.get("DRAWING_UPLOAD_DIR") or rconfig.load_env().get("DRAWING_UPLOAD_DIR") or \
        str(rconfig.ROOT / "agent_data" / "drawing_uploads")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


SCHEMA = """
CREATE TABLE IF NOT EXISTS drawing_tasks (
  task_id TEXT PRIMARY KEY, code TEXT, file_name TEXT, size INTEGER, premise_json TEXT,
  status TEXT, stage TEXT, created_at REAL, started_at REAL, finished_at REAL, seconds REAL,
  whole_status TEXT, overall TEXT, summary_json TEXT, result_json TEXT, error TEXT,
  counted INTEGER DEFAULT 0, purged INTEGER DEFAULT 0, day TEXT
);
CREATE INDEX IF NOT EXISTS idx_drawing_tasks_code ON drawing_tasks(code, day);
CREATE TABLE IF NOT EXISTS drawing_usage_daily (
  code TEXT, day TEXT, count INTEGER DEFAULT 0, PRIMARY KEY (code, day)
);
CREATE TABLE IF NOT EXISTS drawing_versions (
  task_id TEXT, version INTEGER, kind TEXT, created_at REAL, corrections_json TEXT, changes_json TEXT,
  overall TEXT, summary_json TEXT, result_json TEXT, project_info_json TEXT, PRIMARY KEY (task_id, version)
);
CREATE TABLE IF NOT EXISTS drawing_item_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, item_key TEXT, value TEXT, note TEXT, version INTEGER, created_at REAL,
  proposal_json TEXT, proposal_dismissed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_drawing_item_feedback ON drawing_item_feedback(task_id, item_key, id);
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
NOT_COUNTED_WHOLE = ("格式不支持", "导出不完整")
STAIR_TYPES = ("套内", "公共", "不确定")
HEIGHT_SOURCES = ("项目信息", "用户填写")         # 阶段 3 任务 ③：上传表单 building_height_source 的取值


from drawing.rules.compare import COUNT_KEYS, item_counts  # noqa: E402,F401  四档计数（按检查项）与版本比对共用


def ensure_schema(c):
    """建表与旧库补列（幂等；管理后台查询前也会调用，不做任务状态改动）。"""
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(drawing_tasks)")}
    if "recheck_count" not in cols:
        c.execute("ALTER TABLE drawing_tasks ADD COLUMN recheck_count INTEGER DEFAULT 0")
    if "item_counts_json" not in cols:      # 10/22：四档计数（按检查项），结果到期删除后仍保留，供管理后台日志
        c.execute("ALTER TABLE drawing_tasks ADD COLUMN item_counts_json TEXT")
    for r in c.execute("SELECT t.task_id, v.result_json FROM drawing_tasks t JOIN drawing_versions v ON v.task_id = t.task_id "
                       "WHERE t.item_counts_json IS NULL AND t.status = 'done' AND v.result_json IS NOT NULL "
                       "ORDER BY v.version").fetchall():
        try:
            c.execute("UPDATE drawing_tasks SET item_counts_json=? WHERE task_id=?",
                      (json.dumps(item_counts(json.loads(r["result_json"])), ensure_ascii=False), r["task_id"]))
        except ValueError:
            pass
    if "plan_ai" not in cols:              # V0.4：这个任务是否允许 AI（上传页开关）；旧任务按关闭
        c.execute("ALTER TABLE drawing_tasks ADD COLUMN plan_ai INTEGER DEFAULT 0")
    if "dwg_sha" not in cols:              # V0.4：图纸文件摘要（通俗说明按图纸与条目内容缓存）
        c.execute("ALTER TABLE drawing_tasks ADD COLUMN dwg_sha TEXT")
    if "feedback_counts_json" not in cols: # V0.4：逐条反馈的最新状态计数；结果到期删除后仍保留，供管理后台统计
        c.execute("ALTER TABLE drawing_tasks ADD COLUMN feedback_counts_json TEXT")
    # V0.5 改后复查：同一份图纸的各版（series_id = 第 1 版的 task_id，revision 从 1 起）；图纸文件与检查结果分开到期
    for col, decl in (("series_id", "TEXT"), ("revision", "INTEGER DEFAULT 1"), ("parent_task_id", "TEXT"),
                      ("files_purged", "INTEGER DEFAULT 0"), ("digest_json", "TEXT"), ("revise_note", "TEXT"),
                      ("converted_from", "TEXT"),
                      # 阶段 3 确认功能格局：旧任务 confirm_status 为 NULL 时读出视为 skipped
                      ("confirm_status", "TEXT"), ("confirm_reason", "TEXT"), ("confirm_version", "INTEGER"),
                      ("confirm_json", "TEXT"), ("confirm_meta_json", "TEXT"), ("carried_json", "TEXT"),
                      # 阶段 3 任务 ③：上传时填写的建筑高度来自项目信息还是用户填写（不放进 premise_json：Premise 不认识这个字段）
                      ("height_source", "TEXT"),
                      # 示例项目导入标记（12/06）：豁免保留期删除与列表过期过滤，后台统计/记录/报表排除
                      ("is_demo", "INTEGER DEFAULT 0")):
        if col not in cols:
            c.execute(f"ALTER TABLE drawing_tasks ADD COLUMN {col} {decl}")
            if col == "files_purged":       # 旧库：结果已清除的任务，图纸文件也早已删除
                c.execute("UPDATE drawing_tasks SET files_purged=1 WHERE purged=1")
    c.execute("CREATE INDEX IF NOT EXISTS idx_drawing_tasks_series ON drawing_tasks(series_id)")
    fcols = {r[1] for r in c.execute("PRAGMA table_info(drawing_item_feedback)")}
    if "source" not in fcols:              # V0.5：反馈来源 manual（设计师手动）/ recheck（复查确认）
        c.execute("ALTER TABLE drawing_item_feedback ADD COLUMN source TEXT DEFAULT 'manual'")
    if "proposal_json" not in fcols:       # V0.10：备注里模型整理出的核对口径建议（JSON，没有时为 NULL）
        c.execute("ALTER TABLE drawing_item_feedback ADD COLUMN proposal_json TEXT")
    if "proposal_dismissed" not in fcols:  # V0.10：在"重新审查"中已忽略该条备注建议
        c.execute("ALTER TABLE drawing_item_feedback ADD COLUMN proposal_dismissed INTEGER DEFAULT 0")
    vcols = {r[1] for r in c.execute("PRAGMA table_info(drawing_versions)")}
    if "project_info_json" not in vcols:   # 阶段 3 批次一修正：保存每版判定时的项目信息快照
        c.execute("ALTER TABLE drawing_versions ADD COLUMN project_info_json TEXT")
    if "actor" not in vcols:               # 阶段 5 任务 ②：提交这个判定版本的账号（旧行为空）
        c.execute("ALTER TABLE drawing_versions ADD COLUMN actor TEXT")
    _upgrade_legacy_names(c)


def _upgrade_legacy_names(c):
    """档位改名（V0.2，10/29）前保存的任务与版本：结论、计数与结果中的旧名称换成新名称（幂等；只处理仍含旧名称的行）。"""
    from drawing.rules import legacy
    pats = ("%不通过%", "%建议改进%", "%无法判断%", '%"通过"%')
    for table, cols in (("drawing_tasks", ("overall", "summary_json", "result_json", "item_counts_json")),
                        ("drawing_versions", ("overall", "summary_json", "result_json", "changes_json"))):
        cond = " OR ".join(f"{col} LIKE ?" for col in cols for _ in pats) + " OR overall = '通过'"
        rows = c.execute(f"SELECT rowid, {', '.join(cols)} FROM {table} WHERE {cond}",
                         tuple(p for _ in cols for p in pats)).fetchall()
        for r in rows:
            vals = []
            for col in cols:
                v = r[col]
                if col == "overall":
                    vals.append(legacy.status(v))
                elif v and legacy.needs_upgrade(v):
                    try:
                        vals.append(json.dumps(legacy.upgrade(json.loads(v)), ensure_ascii=False))
                    except ValueError:
                        vals.append(v)
                else:
                    vals.append(v)
            c.execute(f"UPDATE {table} SET {', '.join(f'{col}=?' for col in cols)} WHERE rowid=?", (*vals, r["rowid"]))


def init():
    store.init()
    with store._lock, store._conn() as c:
        ensure_schema(c)
        # 进程重启前未完成的任务：标记中断，删除残留文件
        rows = c.execute("SELECT task_id FROM drawing_tasks WHERE status IN ('queued','running')").fetchall()
        for r in rows:
            c.execute("UPDATE drawing_tasks SET status='failed', error=?, finished_at=? WHERE task_id=?",
                      ("服务重启，任务中断，请重新上传", time.time(), r["task_id"]))
    for r in rows:
        _remove_files(r["task_id"])


# ---------------- 额度 ----------------
def used_today(code):
    with store._lock, store._conn() as c:
        row = c.execute("SELECT count FROM drawing_usage_daily WHERE code=? AND day=?", (code, auth.today())).fetchone()
    return row["count"] if row else 0


UNLIMITED_REMAINING = 9999      # 额度关闭时 remaining 的占位值（前端按 remaining <= 0 判断用完，不能给 0 或 null）


def quota(code):
    """额度关闭（DRAWING_DAILY_LIMIT=0，仅限开发）时 unlimited = True、daily_limit = 0，用量照常统计。"""
    used, limit = used_today(code), daily_limit()
    with store._lock, store._conn() as c:
        pending = c.execute("SELECT COUNT(*) n FROM drawing_tasks WHERE code=? AND status IN ('queued','running') AND parent_task_id IS NULL",
                            (code,)).fetchone()["n"]
    if not quota_enabled():
        return {"daily_limit": 0, "unlimited": True, "used_today": used, "pending": pending, "remaining": UNLIMITED_REMAINING,
                "reset_at": auth.reset_at()}
    return {"daily_limit": limit, "unlimited": False, "used_today": used, "pending": pending, "remaining": max(0, limit - used - pending),
            "reset_at": auth.reset_at()}


def _reserve(code, task_id, file_name, size, premise, plan_ai=False, dwg_sha=""):
    """额度检查与建任务在同一把锁内：今日已用 + 处理中（不含复查上传）< 限额才接受。"""
    day, limit = auth.today(), daily_limit()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT count FROM drawing_usage_daily WHERE code=? AND day=?", (code, day)).fetchone()
        used = row["count"] if row else 0
        pending = c.execute("SELECT COUNT(*) n FROM drawing_tasks WHERE code=? AND status IN ('queued','running') AND parent_task_id IS NULL",
                            (code,)).fetchone()["n"]
        if limit and used + pending >= limit:          # limit = 0：额度关闭（仅限开发）
            return False
        c.execute("INSERT INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, day, plan_ai, dwg_sha, "
                  "series_id, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1)",
                  (task_id, code, file_name[:120], size, json.dumps(premise, ensure_ascii=False),
                   "queued", "排队中", time.time(), day, 1 if plan_ai else 0, dwg_sha, task_id))
    return True


class ReviseError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def series_of(t):
    return t["series_id"] or t["task_id"]


def revise_target(parent_id, code):
    """复查上传的前提检查：上一版须属于该邀请码、已完成、检查结果仍在保留期内、可以对比，且是这份图纸的最新一版、未到版本上限。
    → 上一版任务行；不满足时抛 ReviseError。"""
    t = _task(parent_id)
    if t is None or not members.task_access(t, code):
        raise ReviseError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise ReviseError(409, "not_done", "上一版检查尚未完成，不能上传修改后的图纸")
    if t["purged"] or not t["digest_json"]:
        message = ("上一版没有可对比的检查结果，请作为新图纸上传" if mode.is_local()
                   else f"上一版的检查结果已超过保留时长（{result_retention_days()} 天）被删除，或没有可对比的信息（V0.5 之前的检查），请作为新图纸上传")
        raise ReviseError(410, "expired", message)
    if t["whole_status"] in ("格式不支持", "读取不全", "导出不完整"):
        raise ReviseError(409, "not_comparable", f"上一版整图检查为\"{t['whole_status']}\"，没有可逐条对比的检查结果，请作为新图纸上传")
    with store._lock, store._conn() as c:
        latest = c.execute("SELECT task_id, revision FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND status IN ('queued','running','done') "
                           "ORDER BY revision DESC LIMIT 1", (series_of(t),)).fetchone()
    if latest and latest["task_id"] != t["task_id"]:
        raise ReviseError(409, "not_latest", f"这份图纸已有第 {latest['revision']} 版，请在最新一版的结果页上传修改后的图纸",
                          latest_task_id=latest["task_id"])
    if (t["revision"] or 1) >= revision_limit():
        raise ReviseError(409, "revision_limit", f"这份图纸已有 {t['revision'] or 1} 版，达到上限（{revision_limit()} 版），请作为新图纸上传")
    return t


def _reserve_revision(parent, code, task_id, file_name, size, premise, plan_ai, dwg_sha):
    """建复查任务（不检查、不预占每日额度：复查不计额度，差异过大时在处理完成后再计，见 process）。版本号与上限在同一把锁内核对。"""
    with store._lock, store._conn() as c:
        sid = parent["series_id"] or parent["task_id"]
        busy = c.execute("SELECT COUNT(*) n FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND revision>? AND status IN ('queued','running','done')",
                         (sid, parent["revision"] or 1)).fetchone()["n"]
        if busy:
            raise ReviseError(409, "not_latest", "这份图纸已有更新的一版正在处理或已完成，请刷新后在最新一版上传")
        c.execute("INSERT INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, day, plan_ai, dwg_sha, "
                  "series_id, revision, parent_task_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (task_id, code, file_name[:120], size, json.dumps(premise, ensure_ascii=False), "queued", "排队中", time.time(),
                   auth.today(), 1 if plan_ai else 0, dwg_sha, sid, (parent["revision"] or 1) + 1, parent["task_id"]))


def _consume(code, day):
    with store._lock, store._conn() as c:
        c.execute("INSERT INTO drawing_usage_daily(code, day, count) VALUES (?,?,1) "
                  "ON CONFLICT(code, day) DO UPDATE SET count = count + 1", (code, day))


# ---------------- 任务执行 ----------------
def _task_dir(task_id):
    return upload_dir() / task_id


def _remove_files(task_id):
    shutil.rmtree(_task_dir(task_id), ignore_errors=True)


def _update(task_id, **kw):
    cols = ", ".join(f"{k}=?" for k in kw)
    with store._lock, store._conn() as c:
        c.execute(f"UPDATE drawing_tasks SET {cols} WHERE task_id=?", (*kw.values(), task_id))


def _task(task_id):
    with store._lock, store._conn() as c:
        return c.execute("SELECT * FROM drawing_tasks WHERE task_id=?", (task_id[:64],)).fetchone()


def _save_version(task_id, version, kind, result, corrections=None, changes=None, project_info=None, actor=None):
    """actor：提交这个判定版本的账号（阶段 5 任务 ②：确认、重新检查、口径引起的重新判定记给出口径的人；原始识别记上传人）。"""
    from . import my_rules
    task = _task(task_id)
    if task is not None and my_rules.active(task):
        from drawing.rules.corrections import apply
        analysis, _ = _analysis_for(task_id, version)
        if analysis is not None:
            effective = apply(analysis, corrections) if corrections else analysis
            premise = {**json.loads(task["premise_json"] or "{}"), **((corrections or {}).get("premise") or {})}
            my_rules.attach(result, task, effective, premise)
    snap = json.dumps(project_info, ensure_ascii=False) if project_info is not None else None
    with store._lock, store._conn() as c:
        c.execute("INSERT OR REPLACE INTO drawing_versions(task_id, version, kind, created_at, corrections_json, changes_json, "
                  "overall, summary_json, result_json, project_info_json, actor) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (task_id, version, kind, time.time(), json.dumps(corrections or {}, ensure_ascii=False),
                   json.dumps(changes or [], ensure_ascii=False), result.get("overall") or "",
                   json.dumps(result.get("summary", {}), ensure_ascii=False), json.dumps(result, ensure_ascii=False, default=str),
                   snap, actor or None))


_child_sem = None
_child_sem_n = 0
_child_sem_lock = threading.Lock()


def _child_gate():
    """上传队列与确认重建共用同一个 DRAWING_WORKERS 子进程并发闸门。"""
    global _child_sem, _child_sem_n
    n = max(1, _env_int("DRAWING_WORKERS", 1))
    with _child_sem_lock:
        if _child_sem is None or _child_sem_n != n:
            _child_sem = threading.Semaphore(n)
            _child_sem_n = n
        return _child_sem


def run_in_child(dwg_path, premise, work, timeout, plan_ai=False):
    """起子进程跑 drawing.worker.run_job；超时终止。返回 worker 写出的结果字典（超时返回 {"ok": False, "timeout": True}）。
    plan_ai：这个任务是否允许 AI 辅助识别（上传页开关）。"""
    from drawing import worker
    out, prog = work / "result.json", work / "progress.txt"
    ctx = mp.get_context("spawn")
    p = ctx.Process(target=worker.run_job, args=(str(dwg_path), premise, str(out), str(prog), plan_ai), daemon=True)
    p.start()
    p.join(timeout)
    if p.is_alive():
        p.terminate()
        p.join(5)
        return {"ok": False, "timeout": True, "error": f"处理超时（超过 {timeout} 秒）"}
    if not out.exists():
        return {"ok": False, "error": f"处理进程异常退出（返回码 {p.exitcode}）"}
    return json.loads(out.read_text(encoding="utf-8"))


def run_rebuild_in_child(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
    """确认修改涉及疏散时：在共用闸门下起子进程按原 DWG + overrides 重建平面与疏散模型并重判。"""
    from drawing import worker
    out_p, ana_p = Path(out_path), Path(analysis_out_path)
    ctx = mp.get_context("spawn")
    p = ctx.Process(
        target=worker.run_rebuild_job,
        args=(str(dwg_path), premise, overrides, merged, str(out_p), str(ana_p), plan_ai),
        daemon=True,
    )
    with _child_gate():
        p.start()
        p.join(timeout)
        if p.is_alive():
            p.terminate()
            p.join(5)
            out_p.unlink(missing_ok=True)
            ana_p.unlink(missing_ok=True)
            return {"ok": False, "timeout": True, "error": f"重新识别超时（超过 {timeout} 秒）"}
    if not out_p.exists():
        ana_p.unlink(missing_ok=True)
        return {"ok": False, "error": f"重新识别进程异常退出（返回码 {p.exitcode}）"}
    return json.loads(out_p.read_text(encoding="utf-8"))


def progress_of(task_id):
    try:
        return (_task_dir(task_id) / "progress.txt").read_text(encoding="utf-8")
    except OSError:
        return ""


# ---------------- 等待页的分步进度（前端打磨 11/08） ----------------
# 子进程在 progress.txt 写阶段键（drawing/worker.py）；这里换成步骤列表，前端按它点亮圆点（与规范检索的等待样式一致）。
# 通俗说明在后台补出（V0.4.1），不作为等待步骤。
PROGRESS_STEPS = [("read", "读图"), ("plan", "识别房间与疏散"), ("rules", "规则判定"), ("annotate", "生成批注")]
_LEGACY_STAGE = {"读取与识别图纸": "read", "规则判定": "rules", "完成": "done"}     # 旧版进度文件的写法


def typical_seconds(plan_ai):
    """"一次检查通常需要 N 秒"：最近 30 份同一 AI 开关的已完成检查的耗时中位数（向上取整到 5 秒）；
    不足 3 份时用默认值（DRAWING_TYPICAL_S_AI / DRAWING_TYPICAL_S，默认 45 / 20 秒）。"""
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT seconds FROM drawing_tasks WHERE status='done' AND seconds IS NOT NULL AND COALESCE(plan_ai, 0)=? "
                         "ORDER BY finished_at DESC LIMIT 30", (1 if plan_ai else 0,)).fetchall()
    xs = sorted(r["seconds"] for r in rows)
    if len(xs) < 3:
        return _env_int("DRAWING_TYPICAL_S_AI", 45) if plan_ai else _env_int("DRAWING_TYPICAL_S", 20)
    mid = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
    return int(math.ceil(mid / 5.0) * 5)


def progress_payload(t):
    """排队中、处理中的任务 → {"steps": [{key, label, status}], "current", "typical_seconds"}；status 为 todo / now / done。
    子进程已结束、主进程在保存结果（含改后复查的逐条对比）时，最后一步仍为进行中。"""
    if t["status"] == "queued":
        cur = -1
    else:
        key = progress_of(t["task_id"]).strip()
        key = _LEGACY_STAGE.get(key, key)
        keys = [k for k, _ in PROGRESS_STEPS]
        cur = keys.index(key) if key in keys else (len(keys) - 1 if key == "done" else 0)
    steps = [{"key": k, "label": label, "status": "done" if i < cur else "now" if i == cur else "todo"} for i, (k, label) in enumerate(PROGRESS_STEPS)]
    return {"steps": steps, "current": PROGRESS_STEPS[cur][0] if cur >= 0 else None,
            "typical_seconds": typical_seconds(bool(t["plan_ai"]) and plan_ai_enabled()),
            "stage3_steps": stage3_steps(t)}


# 阶段 3 任务 ②：等待页五步（画板 Ⓐ）。旧字段 steps 不变（旧前端与既有单元测试只读它），新前端优先读 stage3_steps。
STAGE3_STEPS = [("read", "读图"), ("plan", "识别功能格局"), ("confirm", "等你确认"), ("rules", "规则判定"), ("explain", "生成说明")]


def stage3_steps(t):
    """五步：读图 → 识别功能格局 → 等你确认 → 规则判定 → 生成说明（status 为 todo / now / done）。
    子进程运行中：read → 读图进行中；plan / rules / annotate（规则判定在后台随识别一起做完，用户看到的"规则判定"在确认之后）→ 识别功能格局进行中；
    任务 done 且 confirm.status = pending：前两步完成、"等你确认"为当前步；skipped / confirmed：五步全部完成；排队中全部为 todo。"""
    if t["status"] == "done":
        cur = 2 if (t["confirm_status"] or "skipped") == "pending" else len(STAGE3_STEPS)
    elif t["status"] == "queued":
        cur = -1
    else:
        key = progress_of(t["task_id"]).strip()
        key = _LEGACY_STAGE.get(key, key)
        cur = 0 if key in ("", "read") else 1
    return [{"key": k, "label": label, "status": "done" if i < cur else "now" if i == cur else "todo"} for i, (k, label) in enumerate(STAGE3_STEPS)]


class Manager:
    """后台排队执行：DRAWING_WORKERS 个线程（默认 1），每份图纸一个子进程。与问答的并发闸门互不相干。"""

    def __init__(self):
        self.q = queue.Queue()
        self.threads = []
        self.lock = threading.Lock()

    def ensure(self):
        with self.lock:
            n = max(1, _env_int("DRAWING_WORKERS", 1))
            self.threads = [t for t in self.threads if t.is_alive()]
            while len(self.threads) < n:
                t = threading.Thread(target=self._loop, daemon=True, name="drawing-worker")
                t.start()
                self.threads.append(t)

    def submit(self, task_id):
        self.ensure()
        self.q.put(task_id)

    def _loop(self):
        while True:
            task_id = self.q.get()
            try:
                process(task_id)
            except Exception as ex:  # noqa: BLE001
                _update(task_id, status="failed", error=f"内部错误：{type(ex).__name__}", finished_at=time.time())
                _remove_files(task_id)


manager = Manager()


def process(task_id):
    t = _task(task_id)
    if t is None or t["status"] != "queued":
        return
    work = _task_dir(task_id)
    t0 = time.time()
    _update(task_id, status="running", stage="读图", started_at=t0)
    use_ai = bool(t["plan_ai"]) and plan_ai_enabled()
    with _child_gate():
        out = run_in_child(work / "input.dwg", json.loads(t["premise_json"]), work, timeout_s() + (plan_ai_timeout_s() if use_ai else 0), plan_ai=use_ai)
    secs = round(time.time() - t0, 2)
    if not out.get("ok"):
        _update(task_id, status="timeout" if out.get("timeout") else "failed", stage="", error=out.get("error", "处理失败"),
                finished_at=time.time(), seconds=secs)
        _remove_files(task_id)            # 失败的任务没有可用的读图明细，文件立即删除
        return
    from drawing.rules import attach_clauses
    res = attach_clauses(out["result"])
    res = explain_result(res, t, work, later=True)           # V0.4.1：先出结果，通俗说明在后台补出
    res.update(version=0, version_kind="原始识别", corrections=[])
    whole = out.get("whole_status")
    counted = 0 if whole in NOT_COUNTED_WHOLE else 1
    dg = _digest_of(work)
    extra = {}
    if t["parent_task_id"]:                # V0.5 改后复查：与上一版逐条对比；复查不计额度，差异过大时按新上传处理并计额度
        counted = 0
        rc = _compare_with_parent(t, res, dg, whole)
        if (rc.get("match") or {}).get("too_different"):
            note = f"与上一版差异过大（{rc['match']['unmatched']} / {rc['match']['matchable']} 个对象对应不上，超过 {rc['match']['threshold']:.0%}），已作为新的检查"
            if revise_quota_enabled():
                if not _consume_if_available(t["code"], t["day"]):     # 维持任务失败、不计额度
                    _update(task_id, status="failed", stage="", finished_at=time.time(), seconds=secs,
                            error=f"新图纸与上一版差异过大（{rc['match']['unmatched']} / {rc['match']['matchable']} 个对象对应不上），应作为新的检查计入额度；"
                                  f"今日额度已用完，请明天再上传")
                    _remove_files(task_id)
                    return
                counted = 1
                if not quota_enabled():
                    note += "（开发测试版本：不受每日额度限制）"
            else:
                note += "（开发测试版本：复查不计额度）"          # V0.5.1：DRAWING_REVISE_QUOTA=0，判断与提示照常，只是不计额度
            rc = {"available": False, "converted": True, "message": note, "match": rc["match"], "prev": rc.get("prev")}
            extra = {"series_id": task_id, "revision": 1, "parent_task_id": None, "converted_from": t["parent_task_id"], "revise_note": note}
        res["recheck"] = rc
    elif counted:
        _consume(t["code"], t["day"])
    later = _explain_generating(res) and _explain_reserve(task_id, 0)     # 先占位，再保存版本：读取时不会被当作中断
    _save_version(task_id, 0, "原始识别", res, project_info=_current_project_info(t), actor=t["code"])
    cfm_status, cfm_reason, cfm_meta, carried = _prepare_confirm_on_done(work, t, extra, res)
    for f in ("result.json",):            # 中间文件；input.dwg 与 analysis.json 保留到期
        try:
            (work / f).unlink()
        except OSError:
            pass
    _update(task_id, status="done", stage="完成", finished_at=time.time(), seconds=secs, whole_status=whole,
            overall=res.get("overall") or "", summary_json=json.dumps(res.get("summary", {}), ensure_ascii=False), counted=counted,
            item_counts_json=json.dumps(item_counts(res), ensure_ascii=False), digest_json=dg,
            confirm_status=cfm_status, confirm_reason=cfm_reason,
            confirm_meta_json=json.dumps(cfm_meta, ensure_ascii=False),
            carried_json=json.dumps(carried, ensure_ascii=False) if carried else None, **extra)
    if (res.get("recheck") or {}).get("available"):
        _auto_feedback(t["parent_task_id"], res["recheck"])
    if later:
        _explain_later(task_id, 0, t)


# ---------------- 改后复查（V0.5） ----------------
def _digest_of(work):
    """读图明细 → 对比摘要 JSON（随检查结果保留，图纸文件删除后仍能复查）；整图读不出时为 None。"""
    from drawing.revise import recheck as RC
    try:
        a = json.loads((work / "analysis.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return RC.dumps(RC.digest(a))


def _consume_if_available(code, day):
    """差异过大的复查上传按新上传计额度：今日已用 + 处理中的新上传 < 限额时计入并返回 True。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT count FROM drawing_usage_daily WHERE code=? AND day=?", (code, day)).fetchone()
        used = row["count"] if row else 0
        pending = c.execute("SELECT COUNT(*) n FROM drawing_tasks WHERE code=? AND status IN ('queued','running') AND parent_task_id IS NULL",
                            (code,)).fetchone()["n"]
        limit = daily_limit()
        if limit and used + pending >= limit:          # limit = 0：额度关闭（仅限开发），照常记用量
            return False
        c.execute("INSERT INTO drawing_usage_daily(code, day, count) VALUES (?,?,1) "
                  "ON CONFLICT(code, day) DO UPDATE SET count = count + 1", (code, day))
    return True


def _compare_with_parent(t, res, dg, whole=None):
    """→ recheck 字段：与上一版（上一版任务的最新判定版本）逐条对比。上一版结果已到期、本版整图不可比时 available = False。"""
    from drawing.revise import recheck as RC
    parent = _task(t["parent_task_id"])
    prev = {"task_id": t["parent_task_id"], "revision": (parent["revision"] or 1) if parent else None,
            "file_name": parent["file_name"] if parent else ""}
    whole = whole or (res.get("whole") or {}).get("status")
    if whole in ("格式不支持", "读取不全", "导出不完整") or not dg:
        return {"available": False, "prev": prev, "message": f"本版整图检查为\"{whole}\"，无法与上一版逐条对比"}
    if parent is None or parent["purged"] or not parent["digest_json"]:
        message = ("上一版没有可对比的检查结果，无法逐条对比" if mode.is_local()
                   else f"上一版的检查结果已超过保留时长（{result_retention_days()} 天）被删除，无法逐条对比")
        return {"available": False, "prev": prev, "message": message}
    vs = _versions(parent["task_id"])
    pres = _version_result(parent["task_id"], vs[-1]["version"]) if vs else None
    if pres is None:
        return {"available": False, "prev": prev, "message": "上一版没有可对比的检查结果"}
    rc = RC.compare(json.loads(parent["digest_json"]), pres, json.loads(dg), res, revise_new_ratio())
    rc["prev"] = {**prev, "version": vs[-1]["version"]}
    return rc


def _auto_feedback(parent_id, rc):
    """复查确认写入上一版的设计师反馈：已解决 → 写"已解决"（来源 recheck）；仍存在的条目不动（设计师选过"不认同"的保持）；
    无法对应不写（V0.5.1 起类别变化按新类别判断，没有"需确认"一档）。之前由复查写入的"已解决"、本次不再是已解决的（例如修正后结论变了）→ 清空（历史保留）。"""
    if not parent_id:
        return
    solved = {r["prev_key"] for r in rc.get("items", []) if r["verdict"] == "已解决" and r.get("prev_key")}
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT item_key, value, source FROM drawing_item_feedback WHERE task_id=? ORDER BY id", (parent_id,)).fetchall()
        ver = c.execute("SELECT MAX(version) v FROM drawing_versions WHERE task_id=?", (parent_id,)).fetchone()["v"] or 0
        last = {}
        for r in rows:
            last[r["item_key"]] = r
        now = time.time()
        ins = []
        for k in sorted(solved):
            cur = last.get(k)
            if cur is not None and cur["value"] == "resolved" and (cur["source"] or "manual") == "recheck":
                continue
            ins.append((parent_id, k, "resolved", "复查确认", ver, now, "recheck"))
        for k, cur in last.items():
            if k not in solved and cur["value"] == "resolved" and (cur["source"] or "manual") == "recheck":
                ins.append((parent_id, k, None, "复查结论变化，反馈清空", ver, now, "recheck"))
        if ins:
            c.executemany("INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source) VALUES (?,?,?,?,?,?,?)", ins)
    if ins:
        _store_counts(parent_id)


def explain_result(res, t, work=None, later=False):
    """AI 通俗说明（V0.4）：写进批注第二行；关闭、超时、出错都退回代码模板，不影响检查结果。用户关闭 AI 时这个任务不向外部发送任何内容。
    later（V0.4.1）：只用缓存中已有的说明，其余先用模板（explain.status = 生成中），保存版本后由 _explain_later 在后台补出。"""
    from drawing.revise import explain
    if not t["plan_ai"]:
        res["explain"] = {"enabled": False, "status": "关闭", "detail": "用户关闭 AI，全部用代码模板", "ai": 0, "pending": 0}
        return res
    try:
        return explain.attach(res, t["dwg_sha"] or t["task_id"], cached_only=later)
    except Exception as ex:  # noqa: BLE001  说明出错不影响检查结果，第二行保持代码模板
        res["explain"] = {"enabled": True, "status": explain.FALLBACK, "detail": f"出错（{type(ex).__name__}），全部用代码模板", "ai": 0, "pending": 0}
        return res


# ---------------- 通俗说明后台补出（V0.4.1） ----------------
_explain_running = set()                  # 正在后台生成说明的 (task_id, version)；进程内（uvicorn 单进程）
_explain_lock = threading.Lock()
EXPLAIN_INTERRUPTED = "生成中断（服务重启或后台出错），第二行为代码模板"


def _explain_generating(res):
    return ((res or {}).get("explain") or {}).get("status") == "生成中"


def _explain_reserve(task_id, version):
    """登记后台生成（保存版本之前调用）。已在生成时返回 False。"""
    with _explain_lock:
        if (task_id, version) in _explain_running:
            return False
        _explain_running.add((task_id, version))
        return True


def _explain_later(task_id, version, t):
    """后台线程：对已保存的版本生成通俗说明，完成后写回同一版本（只改批注第二行与 explain，不改档位与量值）。须先 _explain_reserve。"""
    key = (task_id, version)

    def work():
        from drawing.revise import explain
        try:
            res = _version_result(task_id, version)
            if res is None or not _explain_generating(res):
                return
            t0 = time.time()
            try:
                res = explain.attach(res, t["dwg_sha"] or t["task_id"])
            except Exception as ex:  # noqa: BLE001  说明出错不影响检查结果
                res["explain"] = {**(res.get("explain") or {}), "status": explain.FALLBACK, "pending": 0,
                                  "detail": f"出错（{type(ex).__name__}），全部用代码模板"}
            res["explain"]["later_seconds"] = round(time.time() - t0, 2)
            _write_version_result(task_id, version, res)
        finally:
            with _explain_lock:
                _explain_running.discard(key)
    threading.Thread(target=work, daemon=True, name=f"explain-{task_id[:8]}").start()


def _write_version_result(task_id, version, res):
    """说明补出后写回该版本（任务已到期清除的不写）。"""
    with store._lock, store._conn() as c:
        c.execute("UPDATE drawing_versions SET result_json=? WHERE task_id=? AND version=? AND result_json IS NOT NULL",
                  (json.dumps(res, ensure_ascii=False, default=str), task_id, version))


def _explain_settle(task_id, version, res):
    """读取结果时：状态为"生成中"、但后台没有在生成（服务重启等）→ 改为已退回模板并写回，避免前端一直等待。"""
    if not _explain_generating(res):
        return res
    with _explain_lock:
        if (task_id, version) in _explain_running:
            return res
    res["explain"] = {**res["explain"], "status": "已退回模板", "pending": 0, "detail": EXPLAIN_INTERRUPTED}
    _write_version_result(task_id, version, res)
    return res


# ---------------- 结果与版本 ----------------
def _versions(task_id):
    with store._lock, store._conn() as c:
        return c.execute("SELECT version, kind, created_at, overall, summary_json, changes_json, result_json IS NOT NULL AS has "
                         "FROM drawing_versions WHERE task_id=? ORDER BY version", (task_id,)).fetchall()


def _version_result(task_id, version):
    with store._lock, store._conn() as c:
        r = c.execute("SELECT result_json FROM drawing_versions WHERE task_id=? AND version=?", (task_id, version)).fetchone()
    result = json.loads(r["result_json"]) if r and r["result_json"] else None
    if result and result.get("my_rules"):
        from drawing.revise.annotate import number_my_rule_items
        number_my_rule_items(result["my_rules"])
    return result


def expired(t):
    """图纸文件与读图明细已删除（DRAWING_RETENTION_HOURS 到期）：定位图、批注、导出、重新检查、手动反馈不可用（410）。
    检查结果另保留 DRAWING_RESULT_RETENTION_DAYS 天（purged = 结果也已删除）。"""
    return bool(t["purged"]) or bool(t["files_purged"]) or not (_task_dir(t["task_id"]) / "analysis.json").exists()


def _analysis_path_for(task_id, version=None):
    """取指定判定版本对应的读图明细路径；未重建过该版本时退回 analysis.json（version 0）。"""
    work = _task_dir(task_id)
    if version is not None:
        vp = work / f"analysis_v{int(version)}.json"
        if vp.exists():
            return vp
    return work / "analysis.json"


def _analysis_for(task_id, version=None):
    """读取指定版本对应的读图明细；不存在时返回 (None, 路径)。"""
    ap = _analysis_path_for(task_id, version)
    if not ap.exists():
        return None, ap
    return json.loads(ap.read_text(encoding="utf-8")), ap


def series_rows(t):
    """同一份图纸的各版（不含失败、超时的复查上传），按版本号排序。"""
    with store._lock, store._conn() as c:
        return c.execute("SELECT task_id, revision, status, created_at, finished_at, overall, summary_json, counted, purged, files_purged "
                         "FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND (revision=1 OR status IN ('queued','running','done')) "
                         "ORDER BY revision, created_at", (series_of(t),)).fetchall()


def _recheck_summary(task_id):
    """某一版最新判定版本中的复查摘要（管理后台与版本列表用）。"""
    vs = _versions(task_id)
    res = _version_result(task_id, vs[-1]["version"]) if vs else None
    rc = (res or {}).get("recheck")
    if not rc:
        return None
    return {"available": rc.get("available", False), "summary": rc.get("summary"), "summary_text": rc.get("summary_text") or rc.get("message", ""),
            "converted": rc.get("converted", False), "offset": bool(rc.get("offset"))}


ADMIN = object()        # 管理员只读查看（10/22）：task_payload / figure_svg 的 code 传 ADMIN 时不校验归属，取图地址改为后台路径


def task_payload(task_id, code, version=None):
    """GET 的返回体；任务不存在或不属于该邀请码时返回 None。code 为 ADMIN 时不校验归属（管理后台只读查看）。"""
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        return None
    done = bool(t["finished_at"] and t["status"] == "done")
    is_demo = bool(t["is_demo"]) if "is_demo" in t.keys() else False
    out = {"task_id": t["task_id"], "status": t["status"], "stage": t["stage"] or "", "file_name": t["file_name"],
           "created_at": t["created_at"], "finished_at": t["finished_at"], "seconds": t["seconds"],
           "counted": bool(t["counted"]), "premise": json.loads(t["premise_json"] or "{}"),
           "recheck_count": t["recheck_count"] or 0, "recheck_limit": recheck_limit(), "plan_ai": bool(t["plan_ai"]),
           # V0.5：图纸文件与检查结果分开计期（阶段 3 起图纸文件 168 小时，12/01 改回 24 小时；检查结果 7 天）；expires_at 为图纸文件到期时刻（沿用旧字段名），results_expire_at 为检查结果到期时刻
           # V0.5.1：删除开关关闭（保留期 = 0，仅限开发）时两个到期时刻为 null，auto_delete 注明；示例自带图纸同样不自动删除
           "expires_at": None if is_demo else ((t["finished_at"] + retention_hours() * 3600) if done and files_auto_delete() else None),
           "results_expire_at": None if is_demo else ((t["finished_at"] + result_retention_days() * 86400) if done and results_auto_delete() else None),
           "auto_delete": {"files": files_auto_delete(), "results": results_auto_delete()},
           "revise_quota": bool(revise_quota_enabled() and quota_enabled()),
           "files_expired": bool(done and not t["purged"] and expired(t)),
           # V0.5 改后复查：图纸版本（第 N 版 = 第 N 次上传的图纸；与"重新检查"的判定版本 version 不同）
           "revision": t["revision"] or 1, "series_id": series_of(t), "parent_task_id": t["parent_task_id"],
           "revision_limit": revision_limit(), "converted_from": t["converted_from"], "revise_note": t["revise_note"] or ""}
    sr = series_rows(t)
    out["revisions"] = [{"task_id": r["task_id"], "revision": r["revision"] or 1, "status": "expired" if r["purged"] else r["status"],
                         "created_at": r["created_at"], "overall": r["overall"] or None, "summary": json.loads(r["summary_json"] or "{}"),
                         "recheck": _recheck_summary(r["task_id"]) if r["status"] == "done" and not r["purged"] else None}
                        for r in sr]
    live = [r for r in sr if r["status"] in ("queued", "running", "done")]
    out["latest_revision_task_id"] = live[-1]["task_id"] if live else t["task_id"]
    out["can_revise"] = bool(done and not t["purged"] and t["digest_json"] and out["latest_revision_task_id"] == t["task_id"]
                             and (t["revision"] or 1) < revision_limit() and t["whole_status"] not in ("格式不支持", "读取不全", "导出不完整"))
    if t["status"] in ("queued", "running"):
        out["progress"] = progress_payload(t)            # 前端打磨 11/08：等待页的分步进度
        cur = out["progress"]["current"]
        out["stage"] = dict(PROGRESS_STEPS).get(cur, t["stage"]) if t["status"] == "running" else (t["stage"] or "排队中")
    if t["status"] in ("failed", "timeout"):
        out["error"] = t["error"]
    if t["status"] == "done":
        vs = _versions(task_id)
        out["versions"] = [{"version": v["version"], "kind": v["kind"], "created_at": v["created_at"], "overall": v["overall"],
                            "summary": json.loads(v["summary_json"] or "{}"), "corrections": len(json.loads(v["changes_json"] or "[]"))}
                           for v in vs]
        if t["purged"]:
            detail = "图纸与检查结果已不在本机" if mode.is_local() else f"图纸与检查结果已超过保留时长（检查结果 {result_retention_days()} 天）被删除"
            out.update(status="expired", detail=detail)
        else:
            out["confirm"] = _confirm_payload(t)
            out["stage3_steps"] = stage3_steps(t)            # 阶段 3 任务 ②：完成后的五步（"等你确认"为当前步时前端停在等待页的确认卡片）；progress 在完成后仍不给
            latest = vs[-1]["version"] if vs else 0
            want = latest if version is None else version
            res = _version_result(task_id, want)
            if res is None:
                out["error"] = f"没有第 {want} 版结果"
            else:
                res = _explain_settle(task_id, want, res)
                if code is ADMIN and "my_rules" in res:
                    res["my_rule_counts"] = res.pop("my_rules")["counts"]
                _fill_urls(res, task_id, admin=code is ADMIN)
                res["header_info"] = header_info(res, out["premise"])
                guess_fields(res)
                if code is not ADMIN:
                    if want == latest and res.get("check_rules"):
                        check_rules.refresh_result_undo_text(res["check_rules"], code)
                    in_proj = check_rules.task_in_project_if_has_rules(task_id, code)
                    if in_proj is not None:
                        out["in_project"] = in_proj
                out["version"], out["latest_version"], out["result"] = want, latest, res
                out["info_used"], out["info_changed"] = _info_diff_payload(t, res, version=want)
                if code is not ADMIN:           # 阶段 5 任务 ②：共享项目里，确认 / 给出口径的不是看的人时，"依据你…"按看的人改写（存库内容不变）
                    collab.rewrite_result_payload(out, task_id, code, want)
    return out


def guess_fields(res):
    """前端打磨第三轮 Q5：问题清单退回 issues[] 显示时（图纸文件已删除），检查对象与批注第一行中推测的类别同样结构化：
    issues[] 与 members[] 加 item_parts，anno.line1 改写为"电梯井（推测）"并加 line1_parts。只改写法，不改结论与量值；检查项（rules）原样。"""
    from drawing.revise.annotate import guess_parts, guess_text
    for iss in res.get("issues") or []:
        for o in [iss, *(iss.get("members") or [])]:
            if o.get("item"):
                o["item_parts"] = guess_parts(o["item"])
            a = o.get("anno")
            if a and a.get("line1"):
                a["line1"] = guess_text(a["line1"])
                a["line1_parts"] = guess_parts(a["line1"])
    return res


def list_tasks(code):
    """本邀请码未过期的任务，按上传时间倒序（历史侧边栏用）。
    未过期：排队中 / 处理中；完成且检查结果仍在保留期内（V0.5：DRAWING_RESULT_RETENTION_DAYS 天）；处理失败 / 超时的在结束后 DRAWING_RETENTION_HOURS 小时内仍列出。
    expires_at：完成的为检查结果删除时刻，失败 / 超时的为从列表消失的时刻，排队中 / 处理中为 null；files_expire_at 为图纸文件删除时刻。
    overall、summary 仅完成时有；revision 为图纸版本（第 N 版）。"""
    now = time.time()
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT * FROM drawing_tasks WHERE code=? AND purged=0 ORDER BY created_at DESC", (code,)).fetchall()
        # 阶段 5 任务 ①：系列在项目里的任务按项目成员判断（被移除后上传人也看不到；成员上传的新版在所有成员的列表里）
        rows = [r for r in rows if members.project_of_series_in_conn(c, r["series_id"] or r["task_id"]) is None]
        pids = {r["project_id"] for r in c.execute(
            "SELECT s.project_id FROM sessions s JOIN projects p ON p.id = s.project_id "
            "WHERE COALESCE(s.deleted, 0)=0 AND COALESCE(p.deleted, 0)=0 AND COALESCE(s.project_id, '') != '' "
            "AND COALESCE(s.drawing_series_id, '') != ''").fetchall()}
        shared = []
        for pid in pids:
            if members.access_in_conn(c, code, pid) is None:
                continue
            sids = [r["drawing_series_id"] for r in c.execute(
                "SELECT DISTINCT drawing_series_id FROM sessions WHERE project_id=? AND COALESCE(deleted, 0)=0 "
                "AND COALESCE(drawing_series_id, '') != ''", (pid,)).fetchall()]
            for sid in sids:
                shared.extend(c.execute(
                    "SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND purged=0", (sid,)).fetchall())
        if shared:
            seen = {r["task_id"] for r in rows}
            rows = rows + [r for r in shared if r["task_id"] not in seen]
            rows.sort(key=lambda r: r["created_at"] or 0, reverse=True)
    out = []
    for t in rows:
        done = t["status"] == "done"
        is_demo = bool(t["is_demo"]) if "is_demo" in t.keys() else False
        keep = result_retention_days() * 86400 if done else retention_hours() * 3600
        exp = None if is_demo else (t["finished_at"] + keep if t["finished_at"] and keep else None)        # keep = 0 或示例自带图纸：不删除
        if exp is not None and exp <= now:      # 与 cleanup 同一口径：结束后超过保留时长即视为过期（清理线程每小时才跑一次）
            continue
        out.append({"task_id": t["task_id"], "filename": t["file_name"], "status": t["status"], "created_at": t["created_at"],
                    "expires_at": exp, "files_expire_at": None if is_demo else (t["finished_at"] + retention_hours() * 3600 if done and files_auto_delete() else None),
                    "overall": (t["overall"] or None) if done else None,
                    "summary": json.loads(t["summary_json"] or "{}") if done else None,
                    "revision": t["revision"] or 1, "series_id": series_of(t)})
    return out


# ---------------- 定位图 ----------------
SVG_HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'none'; img-src 'none'; font-src 'none'",
               "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"}
_geom_cache = {}            # task_id → Geometry（只留最近 2 份，重新检查时几何不变）
_fig_lock = threading.Lock()
_canvas_cache = {}          # task_id → (canvas_box, views, max_zoom)（阶段 3 任务 ②，只留最近 8 份；读图明细完成后不再变化）


def _fill_urls(res, task_id, admin=False):
    """给结果中的定位图补上取图地址（存库的结果不含任务地址）；管理员查看时为后台的取图地址。"""
    from drawing.figures import all_figures
    base = "/api/admin/drawing/check" if admin else "/api/drawing/check"
    for f in all_figures(res):            # 逐份补：检查项、问题清单与合并项成员中的同一张图都带 url（10/22）
        f["url"] = f"{base}/{task_id}/figures/{f['figure_id']}.svg"


HEIGHT_SOURCE = {"用户提供": "用户提供", "文字": "图上读到", "图中文字": "图上读到", "推算": "推算"}


def header_info(res, premise):
    """标题行右侧的建筑信息小表（前端打磨第二轮 P4）：层数、建筑高度（注明来源：用户提供 / 图上读到 / 推算 / 未识别）、建筑类型、楼梯类型、
    是否使用 AI 辅助识别。只从结果与上传前提中取值，不推算任何新数值；前端按 rows 原样显示。"""
    bi = res.get("building_info") or {}
    eg = ((res.get("overview") or {}).get("egress") or {}).get("height") or {}
    bh, src, basis = None, "未识别", ""
    if bi.get("building_height_m") is not None and bi.get("building_height_source") == "用户提供":
        bh, src, basis = bi["building_height_m"], "用户提供", "已按你提供的信息修正"
    elif eg.get("value_m") is not None:
        bh, src, basis = eg["value_m"], HEIGHT_SOURCE.get(eg.get("source") or "", "图上读到"), eg.get("basis") or ""
    elif bi.get("building_height_m") is not None:
        s = bi.get("building_height_source") or ""
        bh, src, basis = bi["building_height_m"], "推算" if s.startswith("由标高推算") else HEIGHT_SOURCE.get(s, "图上读到"), s
    stair = (premise or {}).get("stair_type") or ""
    pa = res.get("plan_ai") or {}
    ai = "已使用" if pa.get("used") else "未完成" if "未完成" in (pa.get("note") or "") else "未使用"      # 取值见 drawing/worker.py plan_ai_note
    storeys = bi.get("storeys")
    rows = [
        {"key": "storeys", "label": "层数", "value": f"{storeys} 层" if storeys is not None else "未识别", "source": "",
         "user": "storeys" in (bi.get("user_fields") or [])},
        {"key": "building_height_m", "label": "建筑高度", "value": f"{bh:.2f} m" if bh is not None else "未识别", "source": src, "basis": basis,
         "user": src == "用户提供"},
        {"key": "building_type", "label": "建筑类型", "value": (premise or {}).get("building_type") or "住宅", "source": ""},
        {"key": "stair_type", "label": "楼梯类型", "value": f"{stair}楼梯" if stair in ("套内", "公共") else "不确定", "source": ""},
        {"key": "plan_ai", "label": "AI 辅助识别", "value": ai, "source": "", "basis": pa.get("note") or ""},
    ]
    return {"rows": rows}


def _geometry(task_id):
    from drawing.figures import GEOM_FILE, load_geometry
    if task_id in _geom_cache:
        return _geom_cache[task_id]
    path = _task_dir(task_id) / GEOM_FILE
    if not path.exists():
        return None
    g = load_geometry(path)
    while len(_geom_cache) >= 2:
        _geom_cache.pop(next(iter(_geom_cache)))
    _geom_cache[task_id] = g
    return g


class FigureRequestError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def figure_svg(task_id, code, figure_id):
    """返回 (SVG 文本, 是否命中缓存)。按需生成：局部图首次请求时绘制；全图底图每张图纸只绘制一次，各检查项只叠加红框。"""
    from drawing import figures as F
    if not re.fullmatch(r"[ds][0-9a-f]{12}", figure_id or ""):
        raise FigureRequestError(404, "figure_not_found", "没有这张定位图")
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if not t["purged"] and not _task_dir(task_id).exists() and auth.is_demo():
        # 演示库（scripts/seed_demo.py）的图纸记录只有结果与统计、没有图纸文件（10/23：给出明确说明，前端照此显示）
        raise FigureRequestError(404, "demo_no_figure", "演示数据无定位图")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，定位图不可用；检查结果仍可查看")
    figdir = _task_dir(task_id) / "figures"
    cached = figdir / f"{figure_id}.svg"
    if cached.exists():
        return cached.read_text(encoding="utf-8"), True
    vs = _versions(task_id)
    res = _version_result(task_id, vs[-1]["version"]) if vs else None
    spec = F.figure_index(res or {}).get(figure_id)
    if spec is None:
        raise FigureRequestError(404, "figure_not_found", "没有这张定位图")
    with _fig_lock:
        if cached.exists():
            return cached.read_text(encoding="utf-8"), True
        g = _geometry(task_id)
        if g is None:
            raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据（定位图功能上线前上传的图纸），请重新上传后查看")
        figdir.mkdir(parents=True, exist_ok=True)
        try:
            if spec["kind"] in ("detail", "table"):
                svg = F.render_detail(g, spec)
            else:
                box = spec.get("bbox") or g.extent()
                key = f"sheet-{spec.get('sheet')}" if spec.get("sheet") is not None else "sheet-all"
                base_file = figdir / f"{key}.base"
                if base_file.exists():
                    base = base_file.read_text(encoding="utf-8")
                else:
                    base = F.render_sheet_base(g, box, spec.get("title", ""))
                    base_file.write_text(base, encoding="utf-8")
                svg = F.overlay_sheet(base, box, spec.get("marks") or [])
        except F.FigureError as e:
            raise FigureRequestError(422, e.code, e.message)
        except Exception as e:  # noqa: BLE001  绘图失败不影响检查结论
            raise FigureRequestError(500, "figure_failed", f"定位图生成失败（{type(e).__name__}），检查结论不受影响")
        cached.write_text(svg, encoding="utf-8")
    return svg, False


# ---------------- 重新检查 ----------------
class RecheckError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def _raise_if_stale(task_id, base_version):
    """阶段 5 任务 ②：请求带了 base_version、而这份图纸已有更新的判定版本 → 409 stale_version（不写库、不计次数）。没带 base_version 照旧。"""
    st = collab.stale_task(task_id, base_version)
    if st:
        raise RecheckError(409, collab.STALE_CODE, st["message"], by=st["by"], at=st["at"], latest_version=st["latest_version"])


def recheck(task_id, code, corrections):
    """用保存的读图明细按修正项重新判定，保存为新版本。返回新版本的 task_payload。不合规时抛 RecheckError。
    请求体可带 base_version（看的人页面上的判定版本号），已有更新的版本 → 409 stale_version。"""
    from drawing.rules import attach_clauses
    from drawing.rules.corrections import CorrectionError, changes, merge, validate
    base_version = None
    if isinstance(corrections, dict) and "base_version" in corrections:
        base_version = corrections["base_version"]
        corrections = {k: v for k, v in corrections.items() if k != "base_version"}
    t = _task(task_id)
    if t is None or not members.task_access(t, code):
        raise RecheckError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise RecheckError(409, "not_done", "任务尚未完成，不能重新检查")
    if expired(t):
        raise RecheckError(410, "expired", f"{files_gone_reason(hours=True)}，不能重新检查；可以上传修改后的图纸与这一版对比")
    if t["whole_status"] in ("格式不支持", "读取不全"):
        raise RecheckError(409, "not_recheckable", f"整图检查为\"{t['whole_status']}\"，没有可修正后重新判定的识别结果")
    _raise_if_stale(task_id, base_version)
    with store._lock, store._conn() as c:
        last_peek = c.execute("SELECT version FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
                              (task_id,)).fetchone()
    ap = _analysis_path_for(task_id, last_peek["version"] if last_peek else None)
    text = ap.read_text(encoding="utf-8")
    a = json.loads(text)
    try:
        new = validate(corrections, a)
    except CorrectionError as e:
        raise RecheckError(422, "invalid_correction", "；".join(e.errors), errors=e.errors)
    if not (new["premise"] or new["building"] or new["objects"]):
        raise RecheckError(422, "empty_correction", "没有修正内容")
    with store._lock, store._conn() as c:   # 次数上限：检查与累加在同一把锁内
        n = c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (task_id,)).fetchone()["recheck_count"] or 0
        if n >= recheck_limit():
            raise RecheckError(429, "recheck_limit", f"这份图纸已重新检查 {n} 次，达到上限（{recheck_limit()} 次）")
        c.execute("UPDATE drawing_tasks SET recheck_count=? WHERE task_id=?", (n + 1, task_id))
        last = c.execute("SELECT version, corrections_json FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
                         (task_id,)).fetchone()
    merged = merge(json.loads(last["corrections_json"] or "{}") if last else {}, new)
    orig_a, _ = _analysis_for(task_id, None)
    uc_cur = (merged.get("confirm") or {})
    base = json.loads(t["premise_json"] or "{}")
    ev_cr, active_cr = check_rules.evaluate_active_for_task(
        task_id, code, a, orig_a or a,
        uc_rooms=uc_cur.get("rooms") or {},
        uobj=merged.get("objects") or {},
        uc_doors=uc_cur.get("doors") or {},
        premise_dict=merged.get("premise") or base,
        building_dict=merged.get("building") or {},
    )
    if ev_cr is not None:
        if ev_cr["applied_map"]:
            merged["check_rules"] = ev_cr["applied_map"]
        else:
            merged.pop("check_rules", None)
        if ev_cr.get("door_applied_map"):
            merged["door_check_rules"] = ev_cr["door_applied_map"]
        else:
            merged.pop("door_check_rules", None)
        if ev_cr.get("waive_applied_map"):
            merged["waive_check_rules"] = ev_cr["waive_applied_map"]
        else:
            merged.pop("waive_check_rules", None)
    from drawing.worker import judge
    res = attach_clauses(judge(text, base, merged)[0])     # 与原始判定同一入口（10/23）
    res = explain_result(res, t, later=True)               # 结论有变化的条目才重新生成（按内容缓存，V0.4）；V0.4.1 起后台补出
    version = (last["version"] if last else 0) + 1
    if ap.name != "analysis.json":
        (_task_dir(task_id) / f"analysis_v{version}.json").write_text(text, encoding="utf-8")
    chg = changes(a, merged, base)
    res.update(version=version, version_kind="重新检查", corrections=chg)
    if ev_cr is not None and (ev_cr["applied_map"] or ev_cr.get("door_applied_map") or ev_cr.get("waive_applied_map") or ev_cr["not_applied_items"] or ev_cr["excluded_items"] or ev_cr["conflicts"]):
        v0_res = _version_result(task_id, 0) or res
        res["check_rules"] = check_rules.build_result_check_rules_summary(ev_cr, v0_res, res, active_cr, orig_analysis=orig_a or a)
    prev = _version_result(task_id, last["version"]) if last else None
    if t["parent_task_id"]:              # V0.5：复查上传的图纸修正后，与上一版重新对比（上一版取其最新判定版本）
        res["recheck"] = _compare_with_parent(t, res, t["digest_json"], t["whole_status"])
    elif (prev or {}).get("recheck"):    # 差异过大转为新检查的说明照旧带上
        res["recheck"] = prev["recheck"]
    later = _explain_generating(res) and _explain_reserve(task_id, version)
    _save_version(task_id, version, "重新检查", res, merged, chg, project_info=_current_project_info(t), actor=code)
    _reset_changed_feedback(task_id, prev, res, version)
    if (res.get("recheck") or {}).get("available"):
        _auto_feedback(t["parent_task_id"], res["recheck"])
    _update(task_id, overall=res.get("overall") or "", summary_json=json.dumps(res.get("summary", {}), ensure_ascii=False),
            item_counts_json=json.dumps(item_counts(res), ensure_ascii=False))
    if later:
        _explain_later(task_id, version, t)
    events.record_series(series_of(t), code, "recheck", _recheck_event_summary(chg, new, version),
                         {"task_id": task_id, "version": version, "revision": t["revision"] or 1, "file_name": t["file_name"]})
    return task_payload(task_id, code)


def _recheck_event_summary(chg, new, version):
    """操作记录里"重新检查"的一句话：只写这次提交改了的修正项（最多 3 条）。"""
    keys = set()
    for k in (new.get("premise") or {}):
        keys.add(("premise", k, None))
    for k in (new.get("building") or {}):
        keys.add(("building", k, None))
    for oid, rec in (new.get("objects") or {}).items():
        for k in rec:
            keys.add(("objects", k, oid))
    texts = [c["text"] for c in chg if (c["section"], c["field"], c.get("object_id")) in keys]
    head = "重新检查" + (f"：{'；'.join(texts[:3])}" + (f" 等 {len(texts)} 项" if len(texts) > 3 else "") if texts else "")
    return f"{head}（第 {version} 版）"


# ---------------- 清理 ----------------
def cleanup():
    """两段到期（V0.5）：
    1. 图纸文件与读图明细：结束后 DRAWING_RETENTION_HOURS 小时删除目录（files_purged = 1），检查结果与对比摘要保留；
    2. 检查结果：结束后 DRAWING_RESULT_RETENTION_DAYS 天清除各版本结果、对比摘要与逐条反馈（purged = 1，任务记录保留，供管理后台统计）。
    另删除没有对应任务的残留目录。返回 (删除的目录数, 清除结果的任务数)。"""
    now = time.time()
    del_files, del_res = files_auto_delete(), results_auto_delete()     # V0.5.1：保留期 = 0 时该段不删除（仅限开发）
    cut_files = now - retention_hours() * 3600
    cut_res = now - result_retention_days() * 86400
    with store._lock, store._conn() as c:
        frows = c.execute("SELECT task_id FROM drawing_tasks WHERE files_purged=0 AND COALESCE(is_demo, 0)=0 AND finished_at IS NOT NULL AND finished_at < ?",
                          (cut_files,)).fetchall() if del_files else []
        for r in frows:
            c.execute("UPDATE drawing_tasks SET files_purged=1 WHERE task_id=?", (r["task_id"],))
        rows = c.execute("SELECT task_id FROM drawing_tasks WHERE purged=0 AND COALESCE(is_demo, 0)=0 AND finished_at IS NOT NULL AND finished_at < ?",
                         (cut_res,)).fetchall() if del_res else []
        for r in rows:
            c.execute("DELETE FROM drawing_item_feedback WHERE task_id=?", (r["task_id"],))       # 反馈随检查结果保留，计数留在任务记录
            c.execute("UPDATE drawing_versions SET result_json=NULL WHERE task_id=?", (r["task_id"],))
            c.execute("UPDATE drawing_tasks SET result_json=NULL, digest_json=NULL, purged=1, files_purged=1 WHERE task_id=?", (r["task_id"],))
        active = {r["task_id"] for r in c.execute("SELECT task_id FROM drawing_tasks WHERE files_purged=0")}
    gone = {r["task_id"] for r in frows} | {r["task_id"] for r in rows}
    for tid in gone:
        _geom_cache.pop(tid, None)
        _canvas_cache.pop(tid, None)
    n_dir = 0
    for tid in gone:
        if _task_dir(tid).exists():
            _remove_files(tid)
            n_dir += 1
    if not del_files:                    # 不删除图纸文件时，说明缓存与残留目录也不清（失败任务的目录在失败时已删除）
        return n_dir, len(rows)
    try:
        from drawing.revise import explain
        explain.cleanup_cache(retention_hours() * 3600)     # 通俗说明的缓存与图纸同样到期
    except OSError:
        pass
    for d in upload_dir().iterdir():
        try:
            if d.name not in active and d.stat().st_mtime < cut_files:
                shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink()
                n_dir += 1
        except OSError:
            continue
    return n_dir, len(rows)


def _purge_series_in_conn(c, series_id, code):
    """在已持锁的连接内清除某系列全部任务（共享项目里含各成员上传的版本）的反馈、结果、对比摘要与目录占位；有排队/检查中任务时返回 ('running', [], 0)。
    调用方须已核对 code 对这个系列的访问权（删除项目：所有者；删除图纸窗口：所有者或第 1 版上传人）。"""
    rows = c.execute(
        "SELECT task_id, status, purged FROM drawing_tasks WHERE COALESCE(series_id, task_id)=?",
        (series_id,),
    ).fetchall()
    if any(r["status"] in ("queued", "running") for r in rows):
        return "running", [], 0
    tids = []
    purged_n = 0
    for r in rows:
        tid = r["task_id"]
        tids.append(tid)
        c.execute("DELETE FROM drawing_item_feedback WHERE task_id=?", (tid,))
        c.execute("UPDATE drawing_versions SET result_json=NULL WHERE task_id=?", (tid,))
        c.execute("UPDATE drawing_tasks SET result_json=NULL, digest_json=NULL, confirm_json=NULL, "
                  "confirm_meta_json=NULL, carried_json=NULL, confirm_version=NULL, purged=1, files_purged=1 WHERE task_id=?", (tid,))
        if not r["purged"]:
            purged_n += 1
    check_rules.delete_series_rules_in_conn(c, series_id, code)
    return "ok", tids, purged_n


def drop_task_artifacts(task_id):
    """清几何缓存并删任务目录（在锁外执行）。"""
    _geom_cache.pop(task_id, None)
    _canvas_cache.pop(task_id, None)
    _remove_files(task_id)


def purge_series(series_id, code):
    """按系列立即清除本人图纸的结果与文件（阶段 2 删除项目 / 删除图纸窗口）；任务记录保留供后台统计。
    系列内有 queued / running 任务时不清除，返回 ('running', 0)。"""
    with store._lock, store._conn() as c:
        st, tids, purged_n = _purge_series_in_conn(c, series_id, code)
    if st == "running":
        return "running", 0
    for tid in tids:
        drop_task_artifacts(tid)
    return "ok", purged_n


_cleaner_started = False


def start_cleaner(interval_s=3600):
    global _cleaner_started
    if _cleaner_started:
        return
    _cleaner_started = True

    def loop():
        while True:
            try:
                cleanup()
            except Exception:  # noqa: BLE001  清理失败下次再试
                pass
            time.sleep(interval_s)
    threading.Thread(target=loop, daemon=True, name="drawing-cleaner").start()


# ---------------- 接口 ----------------
def err(status, code, message, **extra):
    return JSONResponse({"code": code, "detail": message, **extra}, status_code=status)


def _bool(v, default=True):
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "是", "y", "on")


HEIGHT_MIN_M, HEIGHT_MAX_M = 1, 600     # 与 drawing/rules/corrections.py 中建筑高度的范围一致
RULE_DESC = {
    "R1": "地上住宅楼层层高不低于 3.00 m（GB 55038）",
    "R2": "阳台、外廊、上人屋面等临空栏杆高度不低于 1.20 m（设计说明）",
    "R3": "楼梯扶手与水平段栏杆高度（公共楼梯 GB 55038；套内楼梯 GB 55031）",
    "R4": "户门、卧室门、厨房门、卫生间门、起居室门及公共出入口外门宽度（按门块宽度）",
    "R5": "楼梯踏步宽、踏步高与每梯段级数",
    "R6": "楼梯梯段净宽",
    "R7": "最高入户层与电梯设置",
    "R8": "卧室、起居室、厨房、卫生间的使用面积（按墙线围合的房间轮廓，GB 55038 / GB 50096）",
    "R9": "卧室短边净宽不小于 1.80 m（GB 55038）",
    "R10": "套型的基本功能空间与套内使用面积（只对户归组可靠的套型，GB 55038 / GB 50096）",
    "R11": "卫生间的门不直接开在厨房内、不直接开向起居室（厅）（GB 55038 / GB 50096）",
    "R13": "住宅单元每层的安全出口数量（GB 55037 第 7.3.1 条；只适用于有公共楼梯的住宅）",
    "R14": "防烟楼梯间前室、消防电梯前室、合用前室的使用面积与短边（GB 55037）",
    "R15": "疏散楼梯间及其前室的门向疏散方向开启（GB 55037 第 7.1.6 条；户门不查）",
    "R16": "疏散走道、首层疏散外门净宽不小于 1.10 m（GB 55037 第 7.1.4 条）",
}


# 前提选项的说明文字（10/22，供上传页显示在选项下方）：取自 docs/图纸自查规则_V0.1.md 第二部分，措辞以产品为准
PREMISE_HELP = {
    "stair_type": {
        "套内": "独栋、联排、双拼住宅的户内楼梯",
        "公共": "单元式住宅的公共楼梯",
        "不确定": "两套限值都判：满足公共楼梯限值的判“未发现问题”，连套内楼梯限值都不满足的按套内楼梯的档位处理，介于两者之间的判“需核对”",
    },
    "project": {
        "新建": "默认。R1 层高、R4 门宽、R7 电梯设置的条文只针对新建住宅",
        "改造": "R1、R7 的条文只针对新建住宅，判“需核对”；R4 户门宽度按改造限值 0.80 m 判定",
    },
    "urban": {
        "true": "默认。按城镇住宅项目判定",
        "false": "GB 55038 只适用于城镇住宅项目，以其为依据的检查项判“需核对”",
    },
    "building_type": {
        "住宅": "只支持住宅",
        "其他": "只支持住宅，选其他类型时不给出规则判定",
    },
}


@router.get("/rules")
def rules_info(request: Request):
    from drawing.rules import RULE_INFO
    inv = getattr(request.state, "invite", None)
    return {"rules": [{**r, "description": RULE_DESC.get(r["id"], "")} for r in RULE_INFO],
            "premise_options": {"stair_type": list(STAIR_TYPES), "project": ["新建", "改造"], "urban": [True, False],
                                "building_type": ["住宅", "其他"]},
            "premise_help": PREMISE_HELP,
            "premise_defaults": {"stair_type": "不确定", "project": "新建", "urban": True, "building_type": "住宅"},
            "premise_optional": {"building_height_m": {"label": "建筑高度（m）", "min": HEIGHT_MIN_M, "max": HEIGHT_MAX_M, "placeholder": "选填",
                                                       "help": "选填。R13 安全出口数量要用；图上读不到又没有填时，相关结论判“需核对”，也可以在对话中告知后重新检查"}},
            "scope": "只支持住宅；只接受天正 T3 导出的 DWG",
            "max_mb": max_mb(), "retention_hours": retention_hours(), "daily_limit": daily_limit(), "timeout_s": timeout_s(),
            "result_retention_days": result_retention_days(), "auto_delete": {"files": files_auto_delete(), "results": results_auto_delete()},
            "recheck_limit": recheck_limit(), "privacy": privacy_text(),
            "plan_ai": {"available": plan_ai_enabled(), "default": True, "label": "AI 辅助识别房间类别", "help": plan_ai_help()},
            "quota": quota(inv["code"]) if inv else None}


def _premise_of(stair_type, project, urban, building_type, building_height_m):
    """→ (前提字典, 错误响应)。"""
    if stair_type not in STAIR_TYPES or project not in ("新建", "改造"):
        return None, err(422, "bad_premise", "前提参数不正确：楼梯类型为 套内 / 公共 / 不确定，项目为 新建 / 改造")
    if (building_type or "住宅") != "住宅":
        return None, err(422, "unsupported_building_type", "只支持住宅")
    height = None
    if (building_height_m or "").strip():
        try:
            height = float(building_height_m)
        except ValueError:
            height = -1.0
        if not HEIGHT_MIN_M <= height <= HEIGHT_MAX_M:
            return None, err(422, "bad_premise", f"建筑高度应为 {HEIGHT_MIN_M}–{HEIGHT_MAX_M} m 之间的数字，读不到可以不填")
    premise = {"stair_type": stair_type, "project": project, "urban": _bool(urban), "building_type": "住宅"}
    if height is not None:
        premise["building_height_m"] = height
    return premise, None


async def _receive_dwg(file):
    """保存上传的 DWG → (task_id, 文件名, 大小, 错误响应)。"""
    name = (file.filename or "drawing.dwg").replace("\\", "/").split("/")[-1]
    if not name.lower().endswith(".dwg"):
        return None, name, 0, err(415, "not_dwg", "只接受 .dwg 文件（天正 T3 导出图）")
    limit = max_mb() * 1024 * 1024
    task_id = secrets.token_hex(12)
    work = _task_dir(task_id)
    work.mkdir(parents=True, exist_ok=True)
    size = 0
    head = b""
    try:
        with open(work / "input.dwg", "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                if not head:
                    head = chunk[:6]
                size += len(chunk)
                if size > limit:
                    raise ValueError("too_large")
                f.write(chunk)
    except ValueError:
        _remove_files(task_id)
        return None, name, 0, err(413, "file_too_large", f"文件超过 {max_mb()} MB 上限", max_mb=max_mb())
    if size == 0 or not head.startswith(b"AC10"):
        _remove_files(task_id)
        return None, name, 0, err(415, "not_dwg", "文件不是有效的 DWG（文件头不符）")
    return task_id, name, size, None


@router.post("/check")
async def check(request: Request, file: UploadFile = File(None), stair_type: str = Form("不确定"), project: str = Form("新建"),
                urban: str = Form("是"), building_type: str = Form("住宅"), building_height_m: str = Form(""), plan_ai: str = Form(""),
                session_id: str | None = Form(None), project_id: str | None = Form(None), building_height_source: str = Form("")):
    from . import projects

    inv = request.state.invite
    sid = (session_id or "").strip() or None
    pid = (project_id or "").strip() or None
    if sid:
        s = store.get_session(sid, create=False)
        if s is None or s["deleted"] or s["invite_code"] != inv["code"]:
            return err(404, "session_not_found", "窗口不存在")
    elif pid:
        if projects.get_project(pid, inv["code"]) is None:
            return err(404, "project_not_found", "项目不存在")
    if file is None:
        return err(422, "no_file", "请选择要上传的 DWG 文件")
    premise, bad = _premise_of(stair_type, project, urban, building_type, building_height_m)
    if bad:
        return bad
    if (building_height_source or "") not in ("", *HEIGHT_SOURCES):
        return err(422, "bad_premise", f"建筑高度来源只能是 {' / '.join(HEIGHT_SOURCES)}")
    task_id, name, size, bad = await _receive_dwg(file)
    if bad:
        return bad
    work = _task_dir(task_id)
    from drawing.revise.explain import file_digest
    if not _reserve(inv["code"], task_id, name, size, premise, plan_ai=_bool(plan_ai, True) and plan_ai_enabled(), dwg_sha=file_digest(work / "input.dwg")):
        _remove_files(task_id)
        q = quota(inv["code"])
        return err(429, "drawing_daily_limit",
                   f"今天的图纸自查次数已用完（每个邀请码每天最多 {q['daily_limit']} 份），北京时间明天零点恢复。", **q)
    if building_height_source and premise.get("building_height_m") is not None:
        _update(task_id, height_source=building_height_source)           # 没填建筑高度时来源无意义，不存
    if sid:
        projects.link_drawing_session(sid, inv["code"], task_id, name)
    elif pid:
        sid = projects.create_drawing_session(inv["code"], pid, task_id, name)
    manager.submit(task_id)
    events.record_series(task_id, inv["code"], "drawing_upload", f"上传《{name}》第 1 版", {"task_id": task_id, "file_name": name, "revision": 1})
    out = {"task_id": task_id, "status": "queued", "stage": "排队中", "quota": quota(inv["code"])}
    if sid:
        out["session_id"] = sid
    return out


@router.post("/check/{task_id}/revise")
async def revise(task_id: str, request: Request, file: UploadFile = File(None), stair_type: str = Form(""), project: str = Form(""),
                 urban: str = Form(""), building_type: str = Form("住宅"), building_height_m: str = Form(None), plan_ai: str = Form("")):
    """改后复查（V0.5）：上传修改后的图纸，作为这份图纸的下一版做完整检查，再与这一版逐条对比。
    前提默认沿用这一版，表单中给出的项覆盖；AI 辅助识别开关默认沿用。不计入每日额度；处理后与这一版差异过大时按新上传处理并计额度。"""
    from . import projects

    inv = request.state.invite
    if file is None:
        return err(422, "no_file", "请选择修改后的 DWG 文件")
    try:
        parent = revise_target(task_id, inv["code"])
    except ReviseError as e:
        return err(e.status, e.code, e.message, **e.extra)
    base = json.loads(parent["premise_json"] or "{}")
    h = base.get("building_height_m")
    premise, bad = _premise_of(stair_type or base.get("stair_type", "不确定"), project or base.get("project", "新建"),
                               urban if urban != "" else ("是" if base.get("urban", True) else "否"), building_type,
                               building_height_m if building_height_m is not None else ("" if h is None else str(h)))
    if bad:
        return bad
    new_id, name, size, bad = await _receive_dwg(file)
    if bad:
        return bad
    from drawing.revise.explain import file_digest
    try:
        _reserve_revision(parent, inv["code"], new_id, name, size, premise,
                          _bool(plan_ai, bool(parent["plan_ai"])) and plan_ai_enabled(), file_digest(_task_dir(new_id) / "input.dwg"))
    except ReviseError as e:
        _remove_files(new_id)
        return err(e.status, e.code, e.message, **e.extra)
    if parent["height_source"] and premise.get("building_height_m") is not None and premise.get("building_height_m") == base.get("building_height_m"):
        _update(new_id, height_source=parent["height_source"])           # 复查上传时建筑高度没改：沿用上一版的来源
    manager.submit(new_id)
    rev = (parent["revision"] or 1) + 1
    sid_series = series_of(parent)
    projects.on_drawing_revised(sid_series, inv["code"], name, rev)
    events.record_series(sid_series, inv["code"], "drawing_revise", f"上传《{name}》第 {rev} 版", {"task_id": new_id, "file_name": name, "revision": rev})
    return {"task_id": new_id, "status": "queued", "stage": "排队中", "revision": rev,
            "parent_task_id": parent["task_id"], "series_id": sid_series, "quota": quota(inv["code"])}


@router.get("/check/{task_id}/figures/{name}")
def figure(task_id: str, name: str, request: Request):
    inv = request.state.invite
    if not name.endswith(".svg"):
        return err(404, "figure_not_found", "没有这张定位图")
    try:
        svg, _hit = figure_svg(task_id, inv["code"], name[:-4])
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    return Response(svg, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.get("/tasks")
def tasks(request: Request):
    return {"tasks": list_tasks(request.state.invite["code"])}


@router.get("/check/{task_id}")
def task_status(task_id: str, request: Request, version: int | None = None):
    inv = request.state.invite
    out = task_payload(task_id, inv["code"], version)
    if out is None:
        return err(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    out["quota"] = quota(inv["code"])
    return out


@router.post("/check/{task_id}/recheck")
async def recheck_api(task_id: str, request: Request):
    inv = request.state.invite
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_correction", "请求体应为 JSON 对象")
    try:
        out = await run_in_threadpool(recheck, task_id, inv["code"], body)
    except RecheckError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return out


# ---------------- 审图批注、修订清单与逐条反馈（V0.4） ----------------
FEEDBACK_VALUES = ("resolved", "unresolved", "disagree", "noted")
NOTE_MAX = 200
EXPORTS = {"annotations.dxf": ("application/dxf", "审图批注"), "annotations.pdf": ("application/pdf", "审图批注"),
           "checklist.xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "修订清单"), "checklist.pdf": ("application/pdf", "修订清单")}


def _export_ctx(task_id, code, version=None, rewrite=False):
    """→ (任务, 版本号, 结果, 页面模型)。不存在 / 未完成 / 已过期时抛 FigureRequestError。
    rewrite=True（阶段 5 任务 ④，只有下载导出文件用）：写进文件的结论与说明文字按下载的人改写"你"（同 collab.rewrite_*，只改本次读出的副本、不改存库内容）；
    改写后文字有变化时 model["_rewritten"] = True（导出缓存是按存库文字生成的，这种文件不读不写缓存）。"""
    from drawing.revise.export import build_model
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if not t["purged"] and not _task_dir(task_id).exists() and auth.is_demo():
        raise FigureRequestError(404, "demo_no_figure", "演示数据没有批注图")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，批注图、修订清单与逐条反馈不可用；检查结果仍可查看")
    vs = _versions(task_id)
    want = vs[-1]["version"] if version is None and vs else version
    res = _version_result(task_id, want)
    if res is None:
        raise FigureRequestError(404, "version_not_found", f"没有第 {want} 版结果")
    res = _explain_settle(task_id, want, res)
    if code is ADMIN and "my_rules" in res:
        res["my_rule_counts"] = res.pop("my_rules")["counts"]
    analysis, _ = _analysis_for(task_id, want)
    if analysis is None:
        raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
    rewritten = False
    if rewrite and code is not ADMIN:
        before = json.dumps(res, ensure_ascii=False, sort_keys=True)
        collab.rewrite_tree_for(res, task_id, code, want)          # 不在项目 / 单成员项目 / 本地模式：原样返回，文字不变
        rewritten = json.dumps(res, ensure_ascii=False, sort_keys=True) != before
    model = build_model(res, analysis)
    model["analysis"] = analysis          # 功能格局图用（不随导出文件输出）
    if rewritten:
        model["_rewritten"] = True
    return t, want, res, model


def feedback_map(task_id):
    """{条目: {value, note, at}}：每条最后一次反馈；被重新检查清空的（value 为空）不算。"""
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT item_key, value, note, created_at, source, proposal_json "
            "FROM drawing_item_feedback WHERE task_id=? ORDER BY id",
            (task_id,),
        ).fetchall()
    last = {}
    for r in rows:
        last[r["item_key"]] = r
    out = {}
    for k, r in last.items():
        if not r["value"]:
            continue
        entry = {"value": r["value"], "note": r["note"] or "", "at": r["created_at"], "source": r["source"] or "manual"}
        pj = r["proposal_json"]
        if pj:
            try:
                pobj = json.loads(pj)
                if isinstance(pobj, dict):
                    entry["proposal"] = pobj
                    entry["proposal_status"] = "understood"
            except ValueError:
                pass
        out[k] = entry
    return out


def _store_counts(task_id):
    counts = {k: 0 for k in FEEDBACK_VALUES}
    counts["resolved_by_recheck"] = 0      # V0.5：复查确认写入的"已解决"（也计在 resolved 中），与手动反馈分开统计
    for f in feedback_map(task_id).values():
        counts[f["value"]] += 1
        if f["value"] == "resolved" and f["source"] == "recheck":
            counts["resolved_by_recheck"] += 1
    _update(task_id, feedback_counts_json=json.dumps(counts, ensure_ascii=False))
    return counts


def set_feedback(task_id, code, rule_id, object_id, nth, value, note=""):
    """逐条反馈：同一条以最后一次为准、保留历史。不合规时抛 FigureRequestError。"""
    from drawing.revise.export import row_key
    from . import note_proposals
    t, ver, res, model = _export_ctx(task_id, code)
    if value not in FEEDBACK_VALUES:
        raise FigureRequestError(422, "bad_feedback", "反馈只能是 已解决（resolved）/ 未解决（unresolved）/ 不认同（disagree）/ 已备注（noted）")
    key = row_key(rule_id, object_id, nth)
    if key not in {r["key"] for r in model["rows"]}:
        raise FigureRequestError(404, "item_not_found", "这份结果里没有这一条")
    note_clean = (note or "").strip()[:NOTE_MAX]
    if value == "noted" and not note_clean:
        value = "unresolved"
    has_cue = note_proposals.has_cue(note_clean)
    prop = None
    if has_cue:
        prop = note_proposals.extract_feedback_proposal(
            task_id, code, rule_id, object_id, nth, note_clean, res, model,
            timeout=note_proposals.FEEDBACK_TIMEOUT_S,
        )
    prop_json = json.dumps(prop, ensure_ascii=False) if prop else None
    now = time.time()
    with store._lock, store._conn() as c:
        c.execute(
            "INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at, source, proposal_json, proposal_dismissed) "
            "VALUES (?,?,?,?,?,?,'manual',?,0)",
            (task_id, key, value, note_clean, ver, now, prop_json),
        )
    out = {"key": key, "value": value, "note": note_clean, "at": now, "counts": _store_counts(task_id)}
    if has_cue:
        out["proposal_status"] = "understood" if prop else "none"
        out["proposal"] = prop
        out["proposal_message"] = "" if prop else "没有识别出口径"
    return out


def _reset_changed_feedback(task_id, prev, new, version):
    """重新检查后：结论未变的条目保留反馈；结论变化或消失的条目反馈清空，历史保留（插入一条空值）。"""
    from drawing.revise.export import build_rows
    if not prev:
        return
    before = {r["key"]: r["status"] for r in build_rows(prev)}
    after = {r["key"]: r["status"] for r in build_rows(new)}
    live = feedback_map(task_id)
    changed = [k for k in live if k not in after or before.get(k) != after[k]]
    if changed:
        now = time.time()
        with store._lock, store._conn() as c:
            c.executemany("INSERT INTO drawing_item_feedback(task_id, item_key, value, note, version, created_at) VALUES (?,?,NULL,'结论变化，反馈清空',?,?)",
                          [(task_id, k, version, now) for k in changed])
        _store_counts(task_id)


def annotations_payload(task_id, code, version=None):
    from drawing.plan import layout as L
    from drawing.revise.export import DISCLAIMER, page_payload
    t, ver, res, model = _export_ctx(task_id, code, version)
    admin = code is ADMIN
    base = ("/api/admin/drawing/check" if admin else "/api/drawing/check") + f"/{task_id}"
    pages = [{**page_payload(p), "base_url": f"{base}/annotations/{p['page_id']}.svg"} for p in model["pages"]]
    fb = feedback_map(task_id)
    rows = [{**r, "feedback": fb.get(r["key"])} for r in model["rows"]]
    # 平面功能格局图（前端打磨第二轮 P5）：每张平面一张，图幅与同名批注页一致；地址带判定版本（图幅随该版本的批注页范围）
    plans = L.views_payload(model["analysis"], model["pages"], lambda pid, box: f"{base}/plan/{pid}.svg?version={ver}")
    out = {"task_id": task_id, "version": ver, "disclaimer": DISCLAIMER, "pages": pages, "rows": rows, "unplaced": model["unplaced"], "explain": res.get("explain"),
            "plan_ai": (res.get("plan_ai") or {}), "downloads": {} if admin else {k: f"{base}/export/{k}?version={ver}" for k in EXPORTS},
            "plan_views": plans,
            "feedback_counts": {k: sum(1 for f in fb.values() if f["value"] == k) for k in FEEDBACK_VALUES}}
    return out if admin else collab.rewrite_tree_for(out, task_id, code, ver)


def plan_svg(task_id, code, plan_id, version=None):
    """平面功能格局图（前端打磨第二轮 P5）：首次请求时生成并缓存（按图幅缓存；到期规则与定位图、批注底图一致：图纸文件删除后 410）。"""
    from drawing.plan import layout as L
    if not re.fullmatch(r"v\d{1,4}", plan_id or ""):
        raise FigureRequestError(404, "plan_not_found", "没有这张平面")
    _, want, _, model = _export_ctx(task_id, code, version)
    view = next((v for v in (model["analysis"].get("plan") or {}).get("views", []) if L.plan_id(v) == plan_id), None)
    if view is None or view.get("status") != "可处理" or not view.get("rooms"):
        raise FigureRequestError(404, "plan_not_found", "这张平面没有建出平面模型")
    box, _ = L.frame_of(view, model["pages"])
    if box is None:
        raise FigureRequestError(404, "plan_not_found", "这张平面没有建出平面模型")
    figdir = _task_dir(task_id) / "figures"
    rebuilt_ver = want is not None and (_task_dir(task_id) / f"analysis_v{int(want)}.json").exists()
    cached = figdir / (f"plan3-v{int(want)}-{plan_id}-{L.box_key(box)}.svg" if rebuilt_ver else f"plan3-{plan_id}-{L.box_key(box)}.svg")          # 前端打磨第三轮：底色加深、房间名移到前端，缓存换代；重建版本按版本号隔开缓存
    if cached.exists():
        return cached.read_text(encoding="utf-8")
    with _fig_lock:
        if cached.exists():
            return cached.read_text(encoding="utf-8")
        figdir.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        try:
            svg = L.render_view(view, _geometry(task_id), box, tmp)
        except Exception as e:  # noqa: BLE001  绘图失败不影响检查结论
            tmp.unlink(missing_ok=True)
            raise FigureRequestError(500, "plan_failed", f"功能格局图生成失败（{type(e).__name__}），检查结论不受影响")
        tmp.replace(cached)
    return svg


def page_base_svg(task_id, code, page_id):
    """批注页的底图（原图，不含批注）：首次请求时生成并缓存。"""
    from drawing import figures as F
    if not re.fullmatch(r"p[0-9a-f]{10}", page_id or ""):
        raise FigureRequestError(404, "page_not_found", "没有这一页")
    _, _, _, model = _export_ctx(task_id, code)
    pg = next((p for p in model["pages"] if p["page_id"] == page_id), None)
    if pg is None:
        raise FigureRequestError(404, "page_not_found", "没有这一页")
    figdir = _task_dir(task_id) / "figures"
    cached = figdir / f"{page_id}.svg"
    if cached.exists():
        return cached.read_text(encoding="utf-8")
    with _fig_lock:
        g = _geometry(task_id)
        if g is None:
            raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据，请重新上传后查看")
        figdir.mkdir(parents=True, exist_ok=True)
        try:
            svg = F.render_sheet_base(g, tuple(pg["box"]), pg["title"]) + "</svg>"
        except F.FigureError as e:
            raise FigureRequestError(422, e.code, e.message)
        cached.write_text(svg, encoding="utf-8")
    return svg


def _export_cache_paths(task_id, version, name):
    root = _task_dir(task_id) / "exports"
    return root / f"v{version}_{name}", root / f"v{version}_my-rules-short-code_{name}"


def export_file(task_id, code, name, version=None):
    """下载文件 → (字节, 媒体类型, 文件名)。批注图按版本缓存；清单含最新反馈，不缓存。"""
    from drawing.revise import export as X
    if name not in EXPORTS:
        raise FigureRequestError(404, "export_not_found", "没有这个下载文件")
    t, ver, res, model = _export_ctx(task_id, code, version, rewrite=True)          # 阶段 5 任务 ④：文件里的"你"按下载的人改写
    media, label = EXPORTS[name]
    rewritten = bool(model.get("_rewritten"))
    stem = re.sub(r"\.dwg$", "", t["file_name"] or "drawing", flags=re.I)
    partial = _explain_generating(res)                    # V0.4.1：说明还在后台生成，文件中注明，且不缓存
    meta = {"file_name": t["file_name"], "checked_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(t["finished_at"] or time.time())), "partial": partial}
    if res.get("my_rules"):
        meta["my_rules"] = res["my_rules"]
    if res.get("deleted_rooms"):
        titles = {vw["view_id"]: vw["title"] for vw in _collect_views(model["analysis"])}
        meta["deleted_rooms"] = [{**d, "view_title": titles.get(d["view_id"])} for d in res["deleted_rooms"]]
    fname = f"{stem}_{label}_第{ver}版{Path(name).suffix}"
    fb = feedback_map(task_id)
    if name.startswith("checklist"):
        data = X.to_xlsx(model["rows"], meta, fb) if name.endswith("xlsx") else X.list_pdf(model["rows"], meta, fb)
        return data, media, fname
    has_handled = any(X.is_handled_feedback(v) for v in fb.values())
    ordinary_cache, my_rules_cache = _export_cache_paths(task_id, ver, name)
    cache = my_rules_cache if res.get("my_rules") else ordinary_cache
    if cache.exists() and not partial and not rewritten and not has_handled:
        return cache.read_bytes(), media, fname
    export_model = X.build_model(res, model["analysis"], feedback=fb) if has_handled else model
    with _fig_lock:
        if name.endswith("dxf"):
            data = X.to_dxf(export_model, partial=partial).encode("utf-8")
        else:
            data = X.to_pdf(export_model, _geometry(task_id), meta)
        if not partial and not rewritten and not has_handled:           # 按下载的人改写过或含已处理反馈的文件只属于当前状态，不进缓存（缓存里是存库文字且无已处理反馈的版本）
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(data)
    return data, media, fname


@router.get("/check/{task_id}/annotations")
def annotations(task_id: str, request: Request, version: int | None = None):
    try:
        return annotations_payload(task_id, request.state.invite["code"], version)
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)


@router.get("/check/{task_id}/annotations/{name}")
def annotation_base(task_id: str, name: str, request: Request):
    if not name.endswith(".svg"):
        return err(404, "page_not_found", "没有这一页")
    try:
        svg = page_base_svg(task_id, request.state.invite["code"], name[:-4])
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    return Response(svg, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.get("/check/{task_id}/plan/{name}")
def plan_figure(task_id: str, name: str, request: Request, version: int | None = None):
    if not name.endswith(".svg"):
        return err(404, "plan_not_found", "没有这张平面")
    try:
        svg = plan_svg(task_id, request.state.invite["code"], name[:-4], version)
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    return Response(svg, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.get("/check/{task_id}/export/{name}")
def export_download(task_id: str, name: str, request: Request, version: int | None = None):
    from urllib.parse import quote
    try:
        data, media, fname = export_file(task_id, request.state.invite["code"], name, version)
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    return Response(data, media_type=media, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


@router.post("/check/{task_id}/items/{object_id:path}/feedback")
async def item_feedback(task_id: str, object_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "bad_feedback", "请求体应为 JSON 对象")
    if not isinstance(body, dict):
        return err(422, "bad_feedback", "请求体应为 JSON 对象")
    try:
        nth = int(body.get("nth") or 1)
        return await run_in_threadpool(set_feedback, task_id, request.state.invite["code"], str(body.get("rule_id") or ""), object_id, nth, body.get("value"), str(body.get("note") or ""))
    except (TypeError, ValueError):
        return err(422, "bad_feedback", "nth 应为整数")
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)


# ---------------- 阶段 3：确认功能格局（确认状态、整套图识别结果、提交确认、沿用、项目信息变更） ----------------
_VIEW_COUNTS_ZERO = {"rooms_total": 0, "rooms_guess": 0, "rooms_ai": 0, "rooms_unknown": 0, "doors_uncertain": 0}


def _view_box_fallback(pv):
    pts = [p for r in pv.get("rooms", []) for p in (r.get("outline") or [])]
    pts += [[d["x"], d["y"]] for d in pv.get("doors", []) if d.get("x") is not None and d.get("y") is not None]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs) - 1000, min(ys) - 1000, max(xs) + 1000, max(ys) + 1000]


def _collect_views(analysis):
    """汇总整套图全部视图（含未建出平面模型的视图），统一分配稳定的 view_id。"""
    # 按图名与楼层一一关联：平面模型 index 仅是平面内序号，不能与含表格、立面的总视图序号互换。
    layout = analysis.get("layout") or {}
    plan = analysis.get("plan") or {}
    pviews = plan.get("views") or []
    plan_ok = plan.get("status") == "完成"
    plan_why = plan.get("reason") or ""

    raw = []
    for s in layout.get("sheets") or []:
        sname = s.get("sheet_no") or s.get("title") or ""
        for v in s.get("views") or []:
            raw.append((sname, v))
    for v in layout.get("views_without_sheet") or []:
        raw.append(("", v))

    views = []
    if raw:
        used_pvs = set()
        for i, (sname, v) in enumerate(raw):
            pv = next((x for j, x in enumerate(pviews) if j not in used_pvs
                       and v.get("type") in (None, "平面")
                       and x.get("title") == v.get("title") and (x.get("floors") or []) == (v.get("floors") or [])), None)
            if pv is not None:
                for j, x in enumerate(pviews):
                    if x is pv:
                        used_pvs.add(j)
                        break
            pst = (pv.get("status") if pv else (plan.get("status") or "未运行")) if plan_ok else (plan.get("status") or "未运行")
            preason = (pv.get("reason") or "") if (pv and plan_ok) else plan_why
            views.append({
                "view_id": f"view-{i}",
                "index": pv.get("index", i) if pv else i,
                "title": v.get("title") or (pv.get("title") if pv else "") or f"视图 {i + 1}",
                "floors": v.get("floors") or (pv.get("floors") if pv else []) or [],
                "box": v.get("box") or (_view_box_fallback(pv) if pv else None),
                "sheet": sname,
                "plan_status": pst,
                "plan_reason": preason,
                "plan_view": pv if (pv and plan_ok and pv.get("status") == "可处理") else None,
            })
        return views

    for i, pv in enumerate(pviews):
        idx = pv.get("index", i)
        views.append({
            "view_id": f"view-{idx}",
            "index": idx,
            "title": pv.get("title") or f"视图 {i + 1}",
            "floors": pv.get("floors") or [],
            "box": pv.get("box") or _view_box_fallback(pv),
            "sheet": "",
            "plan_status": pv.get("status") if plan_ok else (plan.get("status") or "未运行"),
            "plan_reason": (pv.get("reason") or "") if plan_ok else plan_why,
            "plan_view": pv if (plan_ok and pv.get("status") == "可处理") else None,
        })
    return views


def _room_state_and_why(r, cr=None, carried_rec=None):
    """平面模型房间状态 → (state, why, category, name)。"""
    if cr:
        cat = cr.get("category") or r.get("category")
        name = cr.get("name") or r.get("name")
        cf = cr.get("carried_from")
        why = "依据你确认的功能分区" + (f"（沿用第 {cf} 版）" if cf else "")
        return "你已确认", why, cat, name
    if carried_rec:
        cat = carried_rec.get("category") or r.get("category")
        name = carried_rec.get("name") or r.get("name")
        cf = carried_rec.get("carried_from")
        why = f"沿用第 {cf} 版你的确认" if cf else "沿用上一版你的确认"
        return "你已确认", why, cat, name
    ns = r.get("name_status")
    cb = r.get("confidence_basis") or ""
    basis = r.get("basis") or ""
    if ns == "确定":
        st, why = "确定", (cb or "图上面内房间名文字直接确定")
    elif ns in ("推测", "推测（可信度高）"):
        st = "推测"
        why = f"{cb}：{basis}".rstrip("：") if (cb and basis and basis not in cb) else (cb or basis or "按相邻房间或尺寸推测")
    elif ns == "AI 推测":
        st = "AI 推测"
        why = (f"AI 识别为{r.get('category')}" + (f"：{basis}" if basis else "")) if r.get("category") else (cb or "由 AI 辅助识别")
    else:
        st = "未识别"
        why = (f"{cb}：{basis}".rstrip("：") if (cb and basis and basis not in cb) else (basis or cb)) or "未识别到房间名或规则与 AI 不一致"
    return st, why, r.get("category"), r.get("name")


def _build_confirm_meta(analysis, confirm_data=None):
    """计算画板 Ⓐ / confirm 字段需要的整套图与分视图计数。"""
    uc_rooms = (confirm_data or {}).get("rooms") or {}
    uc_doors = (confirm_data or {}).get("doors") or {}
    total = dict(_VIEW_COUNTS_ZERO)
    by_view = []
    for vw in _collect_views(analysis):
        pv = vw["plan_view"]
        if pv is None:
            continue
        cnt = dict(_VIEW_COUNTS_ZERO)
        room_state_by_rid = {}
        for r in pv.get("rooms", []):
            oid = r.get("object_id")
            be_cat = (r.get("boundary_edit") or {}).get("category")
            st, _, _, _ = _room_state_and_why(r, uc_rooms.get(oid) or ({"category": be_cat} if be_cat else None))
            room_state_by_rid[r["id"]] = st
            cnt["rooms_total"] += 1
            if st == "推测":
                cnt["rooms_guess"] += 1
            elif st == "AI 推测":
                cnt["rooms_ai"] += 1
            elif st == "未识别":
                cnt["rooms_unknown"] += 1
        oid_to_rid = {r["object_id"]: r["id"] for r in pv.get("rooms", []) if r.get("object_id")}
        for d in pv.get("doors", []):
            cd = uc_doors.get(d["id"])
            if cd:
                uncertain = any(
                    s not in ("室外", "阳台/平台", "柜体") and room_state_by_rid.get(oid_to_rid.get(s, s)) == "未识别"
                    for s in cd.get("sides", [])
                )
            else:
                sides = d.get("sides") or []
                uncertain = len(sides) < 2 or any(
                    not sd.get("room") or sd.get("confidence") == "低"
                    or (sd.get("room") not in ("室外", "阳台/平台", "柜体") and room_state_by_rid.get(sd.get("room")) == "未识别")
                    for sd in sides
                )
            if uncertain:
                cnt["doors_uncertain"] += 1
        for k in total:
            total[k] += cnt[k]
        by_view.append({"view_id": vw["view_id"], "title": vw["title"], **cnt})
    return {"counts": total, "by_view": by_view}


def _shift_pts(pts, dx, dy):
    return [[p[0] + dx, p[1] + dy] for p in pts] if (dx or dy) else pts


def _carry_room_obj(r, sx=0.0, sy=0.0):
    """沿用时对应用的房间对象：轮廓（按偏移量平移）与质心。"""
    from types import SimpleNamespace
    from shapely.geometry import Polygon
    out = r.get("outline") or []
    poly = Polygon(_shift_pts(out, sx, sy)).buffer(0) if out else None
    pt = (poly.centroid.x, poly.centroid.y) if poly is not None and not poly.is_empty else None
    return SimpleNamespace(poly=poly, pt=pt)


def _geom_match_rooms(prev_rooms, cur_rooms, space_geom, skip_prev=(), used=None):
    """房间几何对应（drawing/revise/match.py space_geom）：上一版房间按顺序各取重叠最大、尚未被占用的新版房间。
    prev_rooms / cur_rooms：{object_id: (视图, 房间, 对应用对象)}；返回 {上一版 object_id: 新版 object_id}。"""
    match, used = {}, set(used or ())
    for o_oid, (_, _, o_obj) in prev_rooms.items():
        if o_oid in skip_prev:
            continue
        cands = []
        for c_oid, (_, _, c_obj) in cur_rooms.items():
            if c_oid in used:
                continue
            ok, _ = space_geom(o_obj, c_obj)
            if ok:
                inter = o_obj.poly.intersection(c_obj.poly).area if (o_obj.poly is not None and c_obj.poly is not None) else 0.0
                cands.append((inter, c_oid))
        if cands:
            cands.sort(key=lambda x: -x[0])
            best = cands[0][1]
            match[o_oid] = best
            used.add(best)
    return match


def _polygons_of(cfm):
    pg = (cfm or {}).get("polygons") or {}
    return pg if (any(pg.get(k) for k in ("adjust", "split", "merge", "add", "delete"))) else {}


def _apply_polygons_preview(analysis, pg):
    """在读图明细（version 0）的副本上套用边界修改（不重读 DWG、不改原件）：用于沿用时判断门两侧、待确认页预填显示；
    与提交前预检同一个 apply_edits。有错返回 None。"""
    from drawing.plan.boundary import apply_edits
    from drawing.rules.corrections import confirm_to_overrides
    a = copy.deepcopy(analysis)
    ov = (confirm_to_overrides(a, {"polygons": pg}) or {}).get("views") or {}
    for v in (a.get("plan") or {}).get("views", []):
        pgv = (ov.get(str(v.get("index"))) or {}).get("polygons")
        if v.get("status") != "可处理" or not pgv:
            continue
        errs, _ = apply_edits(v, pgv, None)
        if errs:
            return None
    return a


def _carry_boundary_edits(parent_task_id, parent_rev, prev_pg, cur_analysis, dx, dy, ne_rooms, prev_confirmed=None):
    """V0.12：删除沿用原房间对应；新增按平移后的占位与整组几何校验沿用。"""
    from shapely.geometry import Polygon
    from drawing.plan.boundary import view_specs, preflight, BoundaryError, room_polys
    from drawing.revise.match import space_geom
    from drawing.rules.corrections import validate_confirm, confirm_to_overrides, CorrectionError
    norm, dropped, mapping, used = _carry_existing_boundary_edits(
        parent_task_id, parent_rev, prev_pg, cur_analysis, dx, dy, ne_rooms)
    if not prev_pg.get("add"):
        return norm, dropped, mapping, used
    prev0, _ = _analysis_for(parent_task_id, None)
    old_specs, specs = view_specs(prev0 or {}), view_specs(cur_analysis)
    confirmed_specs = view_specs(prev_confirmed or {})
    clip_sources = {}
    for vid, (view, _) in confirmed_specs.items():
        for room in view.get("rooms", []):
            edit = room.get("boundary_edit") or {}
            if edit.get("kind") == "clipped":
                for source in edit.get("by") or []:
                    clip_sources.setdefault((vid, source), set()).add(room["object_id"])
        for room in view.get("deleted_rooms", []):
            if room.get("reason") == "covered":
                for source in room.get("by") or []:
                    clip_sources.setdefault((vid, source), set()).add(room["object_id"])

    def matching_rooms(old_view, new_view):
        old = {r["object_id"]: (old_view, r, _carry_room_obj(r, dx, dy))
               for r in old_view.get("rooms", []) if r.get("object_id")}
        new = {r["object_id"]: (new_view, r, _carry_room_obj(r))
               for r in new_view.get("rooms", []) if r.get("object_id")}
        matched = {}
        for old_id, new_id in _geom_match_rooms(old, new, space_geom).items():
            old_room, new_room = old[old_id][1], new[new_id][1]
            old_area = float(old_room.get("area_m2") or 0)
            new_area = float(new_room.get("area_m2") or 0)
            if (old_room.get("category") == new_room.get("category") and old_area > 0 and new_area > 0
                    and abs(new_area - old_area) <= max(0.10, 0.02 * old_area)):
                matched[new_id] = old_id
        return matched

    def validate_additions(entries):
        candidate = {**(norm or {}), "add": entries}
        cfm = validate_confirm({"polygons": candidate}, cur_analysis)
        errs = preflight(cur_analysis, confirm_to_overrides(cur_analysis, cfm))
        if errs:
            raise BoundaryError(errs)
        return cfm["polygons"]

    old_counts, new_counts, room_matches = {}, {}, {}
    additions = []
    for it in prev_pg["add"]:
        vid = it["view_id"]
        old_counts[vid] = old_counts.get(vid, 0) + 1
        oid = f"{vid}-a{old_counts[vid]}"
        oldv = (old_specs.get(vid) or ({}, None))[0]
        matches = [(key, v) for key, (v, _) in specs.items() if v.get("status") == "可处理"
                   and v.get("title") == oldv.get("title") and v.get("floors") == oldv.get("floors")]
        why = "这一版找不到对应的平面图"
        if len(matches) == 1:
            key, v = matches[0]
            cur = {**it, "view_id": key, "outline": [[round(p[0] + dx), round(p[1] + dy)] for p in it["outline"]]}
            poly = Polygon(cur["outline"])
            sources = clip_sources.get((vid, oid), set())
            if sources and (vid, key) not in room_matches:
                room_matches[vid, key] = matching_rooms(oldv, v)
            matched = room_matches.get((vid, key), {})
            recognized = next((r for r in v.get("rooms", [])
                               if matched.get(r.get("object_id")) not in sources
                               and sum(poly.intersection(g).area for g in room_polys(r)) > poly.area / 2), None)
            why = f"这一版已识别出这里的房间「{recognized.get('name') or recognized.get('id')}」" if recognized else None
            if not why:
                additions.append((oid, cur))
        if why:
            dropped.append({"kind": "add", "object_ids": [oid], "label": it.get("name") or it["category"], "reason": why})

    if additions:
        try:
            # 共同扣除可能只在整组套用时成立。
            norm = validate_additions([it for _, it in additions])
        except (BoundaryError, CorrectionError):
            accepted = []
            for oid, it in additions:
                try:
                    norm = validate_additions(accepted + [it])
                    accepted = norm["add"]
                except (BoundaryError, CorrectionError) as e:
                    dropped.append({"kind": "add", "object_ids": [oid], "label": it.get("name") or it["category"],
                                    "reason": f"套到这一版上校验没通过：{e}"})
            rejected = {rec["object_ids"][0] for rec in dropped if rec["kind"] == "add"}
            additions = [(oid, it) for oid, it in additions if oid not in rejected]
        for oid, it in additions:
            key = it["view_id"]
            new_counts[key] = new_counts.get(key, 0) + 1
            mapping[oid] = f"{key}-a{new_counts[key]}"
        for entries in (norm or {}).values():
            for entry in entries:
                entry.update(carried=True, carried_from=parent_rev)
    return norm, dropped, mapping, used


def _carry_existing_boundary_edits(parent_task_id, parent_rev, prev_pg, cur_analysis, dx, dy, ne_rooms):
    """第 N 版沿用第 N−1 版的边界修改（V0.7.4）。
    边界修改是相对原识别（version 0）写的，所以用第 N−1 版的 analysis.json 对第 N 版的 version 0 做几何对应。
    一处修改沿用的条件：涉及的每个原房间在第 N 版都对应上（位置 + 类别），两版原识别面积在 R8 误差带内，
    轮廓平移、换号后在第 N 版 version 0 上通过同一套校正与校验（贴墙、丢门、重叠、自相交、不足 1 m²、合并不相邻）。
    逐处剔除有错的修改再整体复核。
    → (沿用的 polygons | None, [不沿用的修改], {第 N−1 版确认版本的房间编号: 第 N 版编号}, 被占用的第 N 版 version 0 房间编号)"""
    from drawing.plan.boundary import BoundaryError, preflight
    from drawing.revise.match import space_geom
    from drawing.rules.corrections import CorrectionError, confirm_to_overrides, split_part_oid, validate_confirm

    prev0, _ = _analysis_for(parent_task_id, None)
    if prev0 is None:
        prev0 = {}
    prev_rooms, cur_rooms = {}, {}
    for v in (prev0.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    prev_rooms[r["object_id"]] = (v, r, _carry_room_obj(r, dx, dy))
    for v in (cur_analysis.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    cur_rooms[r["object_id"]] = (v, r, _carry_room_obj(r))
    m0 = _geom_match_rooms(prev_rooms, cur_rooms, space_geom)

    def _name(oid):
        r = (prev_rooms.get(oid) or (None, {}, None))[1]
        return r.get("name") or r.get("category") or oid

    def shift(ring):
        return [[round(p[0] + dx), round(p[1] + dy)] for p in ring]

    edits, dropped = [], []
    for kind in ("adjust", "split", "merge", "delete"):
        for it in prev_pg.get(kind) or []:
            oids = list(it["object_ids"]) if kind == "merge" else [it["object_id"]]
            rec = {"kind": kind, "it": it, "oids": oids, "label": "、".join(_name(o) for o in oids)}
            why = None
            for o in oids:
                if o not in prev_rooms:
                    why = "上一版的原识别里找不到这个房间"
                    break
                c = m0.get(o)
                if not c or c in ne_rooms:
                    why = f"房间“{_name(o)}”在这一版里没有位置对得上的房间"
                    break
                old_r, new_r = prev_rooms[o][1], cur_rooms[c][1]
                oc, nc = old_r.get("category"), new_r.get("category")
                if oc and nc and oc != nc:
                    why = f"房间“{_name(o)}”在这一版里识别成了{nc}（上一版是{oc}）"
                    break
                old_a, new_a = float(old_r.get("area_m2") or 0), float(new_r.get("area_m2") or 0)
                if abs(new_a - old_a) > max(0.10, 0.02 * old_a):
                    why = f"房间“{_name(o)}”的面积在这一版变了（原识别 {old_a:.2f} → {new_a:.2f} m²），超出误差带"
                    break
            if why is None and kind == "merge" and len({cur_rooms[m0[o]][0].get("index") for o in oids}) != 1:
                why = "要合并的房间在这一版不在同一张平面图里"
            if why:
                dropped.append({"kind": kind, "object_ids": oids, "label": rec["label"], "reason": why})
                continue
            cur_oids = [m0[o] for o in oids]
            rec["cur_oids"] = cur_oids
            if kind == "delete":
                rec["cur"] = {"object_id": cur_oids[0]}
            elif kind == "adjust":
                rec["cur"] = {"object_id": cur_oids[0], "outline": shift(it["outline"])}
            elif kind == "split":
                rec["cur"] = {"object_id": cur_oids[0], "split": [shift(o) for o in it["split"]], "categories": list(it["categories"])}
            else:
                rec["cur"] = {"object_ids": cur_oids, "category": it["category"]}
                if it.get("outlines"):
                    rec["cur"]["outlines"] = [shift(o) for o in it["outlines"]]
            edits.append(rec)

    def _group(es):
        pg = {}
        for e in es:
            pg.setdefault(e["kind"], []).append(e["cur"])
        return pg

    # 逐处剔除有错的修改，再整体复核，直到全部通过
    norm = None
    converged = not edits
    for _ in range(len(edits) + 2):
        if not edits:
            converged = True
            break
        errs = []
        try:
            out = validate_confirm({"rooms": [], "doors": [], "polygons": _group(edits)}, cur_analysis)
            norm = out.get("polygons")
            errs = preflight(cur_analysis, confirm_to_overrides(cur_analysis, out)) if norm else []
        except BoundaryError as e:
            errs = e.errors
        except CorrectionError as e:
            errs = [{"object_id": None, "message": m} for m in e.errors]
        if not errs:
            converged = True
            break
        norm = None
        gone = set()
        for e in errs:
            oid = e.get("object_id")
            hit = [i for i, x in enumerate(edits) if oid and (oid in x["cur_oids"] or re.sub(r"-s\d+$", "", oid) in x["cur_oids"])]
            if hit:
                hit = hit[:1]
            else:                                                  # 对不上具体哪一处：这一张图上的修改一律不沿用
                hit = [i for i, x in enumerate(edits) if e.get("view") is None or cur_rooms[x["cur_oids"][0]][0].get("index") == e.get("view")]
            for i in hit:
                if i not in gone:
                    gone.add(i)
                    dropped.append({"kind": edits[i]["kind"], "object_ids": edits[i]["oids"], "label": edits[i]["label"],
                                    "reason": f"套到这一版上校验没通过：{e.get('message')}"})
        edits = [x for i, x in enumerate(edits) if i not in gone]
    if not converged:                                              # 反复校验仍不通过：保守起见全部不沿用
        for x in edits:
            dropped.append({"kind": x["kind"], "object_ids": x["oids"], "label": x["label"], "reason": "套到这一版上反复校验没有通过"})
        edits, norm = [], None
    if not edits:
        norm = None

    edit_map = {}
    for x in edits:
        if x["kind"] == "split":
            for k in range(1, len(x["it"]["split"]) + 1):
                edit_map[split_part_oid(x["oids"][0], k)] = split_part_oid(x["cur_oids"][0], k)
        else:                                                      # 调整：本房间；合并：合并后的房间取第一个房间的编号
            edit_map[x["oids"][0]] = x["cur_oids"][0]
    if norm:
        for items in norm.values():
            for it in items:
                it["carried"] = True
                it["carried_from"] = parent_rev
    used = {c for x in edits for c in x["cur_oids"]}
    return (norm or None), dropped, edit_map, used


def _compute_carried(parent_task_id, cur_analysis, offset=None, with_by=False):
    """第 N 版沿用第 N−1 版最后一次确认（阶段 3 方案第 4.2 节）：
    使用 drawing/revise/match.py 的几何对应，房间面积差在 R8 误差带内，门及两侧房间都对应上才沿用；只预填，不改变 version 0。"""
    parent = _task(parent_task_id)
    if parent is None or parent["confirm_status"] != "confirmed" or not parent["confirm_json"] or parent["files_purged"]:
        return None
    try:
        prev_a, _ = _analysis_for(parent_task_id, parent["confirm_version"])
        if prev_a is None:
            return None
        prev_cfm = json.loads(parent["confirm_json"])
    except (OSError, ValueError):
        return None
    prev_pg = _polygons_of(prev_cfm)
    if not prev_cfm.get("rooms") and not prev_cfm.get("doors") and not prev_pg:
        return None

    from types import SimpleNamespace
    from drawing.revise.match import door_geom, space_geom
    from drawing.rules.corrections import door_adjacent_rooms, non_editable_ids

    dx = float((offset or {}).get("dx_mm") or 0.0)
    dy = float((offset or {}).get("dy_mm") or 0.0)
    ne_rooms, ne_doors = non_editable_ids(cur_analysis)
    _room_obj = _carry_room_obj

    # 边界修改的沿用（第 114 条 B）：第 N−1 版没有边界修改时下面的全部为空，整个函数的输出与改前逐字节相同
    pg_carried, pg_dropped, edit_map, edit_used = None, [], {}, set()
    cur_for_doors = cur_analysis
    if prev_pg:
        try:
            pg_carried, pg_dropped, edit_map, edit_used = _carry_boundary_edits(
                parent_task_id, parent["revision"] or 1, prev_pg, cur_analysis, dx, dy, ne_rooms, prev_a)
        except Exception:  # noqa: BLE001  边界修改的沿用出任何意外都不能让上传完成失败：这几处一律不沿用，房间 / 门的沿用照常
            pg_carried, edit_map, edit_used = None, {}, set()
            pg_dropped = [{"kind": k, "object_ids": list(it["object_ids"]) if k == "merge" else [it["object_id"]], "label": "",
                           "reason": "沿用时出错，没有沿用"} for k, its in prev_pg.items() for it in its]
        if pg_carried:
            cur_for_doors = _apply_polygons_preview(cur_analysis, pg_carried)
            if cur_for_doors is None:                              # 套用失败（预检通过后不该出现）：保守起见一处都不沿用
                cur_for_doors = cur_analysis
                pg_dropped += [{"kind": k, "object_ids": list(it["object_ids"]) if k == "merge" else [it["object_id"]], "label": "",
                                "reason": "套用到这一版时出错"} for k, its in pg_carried.items() for it in its]
                pg_carried, edit_map, edit_used = None, {}, set()

    def _door_map(a):
        dm = {}
        for dd in (a.get("doors") or {}).get("doors", []):
            dm[dd["object_id"]] = dd
        return dm

    def _door_obj(pd, dd, sx=0.0, sy=0.0):
        dd = dict(dd or {})
        fr = dd.get("frame") or {}
        if fr.get("c") and (sx or sy):
            dd["frame"] = {**fr, "c": [fr["c"][0] + sx, fr["c"][1] + sy]}
        x = (pd.get("x") or 0) + sx
        y = (pd.get("y") or 0) + sy
        fr_c = (dd.get("frame") or {}).get("c")
        pt = tuple(fr_c) if fr_c else (x, y)

        def _span():
            f2 = dd.get("frame") or {}
            if not f2.get("c") or not f2.get("u"):
                return None
            b = (dd.get("opening") or {}).get("bounds")
            w = (dd.get("opening") or {}).get("width_mm") or dd.get("width_mm") or pd.get("width_mm") or 0
            lo, hi = (b if b else (-w / 2, w / 2))
            return tuple(f2["c"]), tuple(f2["u"]), lo, hi

        def _width():
            return (dd.get("opening") or {}).get("width_mm") or dd.get("width_mm") or pd.get("width_mm")

        return SimpleNamespace(door=dd, pt=pt, span=_span, width=_width)

    prev_rooms, cur_rooms = {}, {}
    for v in (prev_a.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    prev_rooms[r["object_id"]] = (v, r, _room_obj(r, dx, dy))
    for v in (cur_analysis.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for r in v.get("rooms", []):
                if r.get("object_id"):
                    cur_rooms[r["object_id"]] = (v, r, _room_obj(r))

    # 全量房间几何对应（门的未修改邻接侧房间也需对应上）；沿用了边界修改的房间另按 version 0 对应，不参加这里的对应
    room_match = _geom_match_rooms(prev_rooms, cur_rooms, space_geom, skip_prev=set(edit_map), used=edit_used)

    prev_by = collab.version_confirm_by(parent_task_id, parent["confirm_version"])      # 阶段 5 任务 ②：沿用项保留原来的确认人
    car_by = {"rooms": {}, "doors": {}, "polygons": {}}
    c_rooms = {}
    for o_oid, rec in (prev_cfm.get("rooms") or {}).items():
        c_oid = edit_map.get(o_oid)
        if c_oid:                                                    # 沿用了边界修改的房间：类别 / 名称确认随修改一起沿用（面积变化来自用户自己的修改，不再查误差带）
            c_rooms[c_oid] = {
                "confirm": True,
                "category": rec.get("category"),
                **({"name": rec["name"]} if rec.get("name") else {}),
                "carried": True,
                "carried_from": parent["revision"] or 1,
            }
            if o_oid in (prev_by.get("rooms") or {}):
                car_by["rooms"][c_oid] = prev_by["rooms"][o_oid]
            continue
        c_oid = room_match.get(o_oid)
        if not c_oid or c_oid in ne_rooms or o_oid not in prev_rooms:
            continue
        old_r = prev_rooms[o_oid][1]
        new_r = cur_rooms[c_oid][1]
        old_area = float(old_r.get("area_m2") or 0)
        new_area = float(new_r.get("area_m2") or 0)
        tol = max(0.10, 0.02 * old_area)
        if abs(new_area - old_area) > tol:
            continue
        c_rooms[c_oid] = {
            "confirm": True,
            "category": rec.get("category"),
            **({"name": rec["name"]} if rec.get("name") else {}),
            "carried": True,
            "carried_from": parent["revision"] or 1,
        }
        if o_oid in (prev_by.get("rooms") or {}):
            car_by["rooms"][c_oid] = prev_by["rooms"][o_oid]

    prev_dd, cur_dd = _door_map(prev_a), _door_map(cur_analysis)
    prev_doors, cur_doors = {}, {}
    for v in (prev_a.get("plan") or {}).get("views", []):
        if v.get("status") == "可处理":
            for d in v.get("doors", []):
                prev_doors[d["id"]] = (v, d, _door_obj(d, prev_dd.get(d["id"]), dx, dy))
    for v in (cur_for_doors.get("plan") or {}).get("views", []):      # 沿用了边界修改时，门两侧按"套用修改之后"的房间判断
        if v.get("status") == "可处理":
            for d in v.get("doors", []):
                cur_doors[d["id"]] = (v, d, _door_obj(d, cur_dd.get(d["id"])))

    c_doors = {}
    used_cur_doors = set()
    for o_did, rec in (prev_cfm.get("doors") or {}).items():
        if o_did not in prev_doors:
            continue
        o_obj = prev_doors[o_did][2]
        matched_did = None
        for c_did, (_, _, c_obj) in cur_doors.items():
            if c_did in used_cur_doors or c_did in ne_doors:
                continue
            ok, _ = door_geom(o_obj, c_obj)
            if ok:
                matched_did = c_did
                break
        if not matched_did:
            continue
        c_view, c_d, _ = cur_doors[matched_did]
        view_room_oids = {r.get("object_id") for r in c_view.get("rooms", []) if r.get("object_id")}
        adj, allow_outdoor, allow_cabinet = door_adjacent_rooms(c_d, c_view.get("rooms", []))
        new_sides = []
        ok_sides = True
        for s in rec.get("sides") or []:
            if s == "室外":
                if not allow_outdoor:
                    ok_sides = False
                    break
                new_sides.append("室外")
            elif s == "阳台/平台":
                if not allow_outdoor:
                    ok_sides = False
                    break
                new_sides.append("阳台/平台")
            elif s == "柜体":
                if not allow_cabinet:
                    ok_sides = False
                    break
                new_sides.append("柜体")
            else:
                ms = edit_map.get(s) or room_match.get(s)
                if not ms or ms not in view_room_oids or ms not in adj:
                    ok_sides = False
                    break
                new_sides.append(ms)
        if not ok_sides or len(new_sides) != 2 or (new_sides[0] == new_sides[1] and new_sides[0] != "阳台/平台"):
            continue
        used_cur_doors.add(matched_did)
        drec = {"sides": new_sides, "carried": True, "carried_from": parent["revision"] or 1}
        ot = rec.get("opens_to")
        if ot:
            if ot in ("室外", "阳台/平台", "柜体"):
                drec["opens_to"] = ot
            elif (edit_map.get(ot) or room_match.get(ot)) in new_sides:
                drec["opens_to"] = edit_map.get(ot) or room_match[ot]
        c_doors[matched_did] = drec
        if o_did in (prev_by.get("doors") or {}):
            car_by["doors"][matched_did] = prev_by["doors"][o_did]

    if not c_rooms and not c_doors and not pg_carried and not pg_dropped:
        return None
    out = {
        "from_revision": parent["revision"] or 1,
        "from_task_id": parent_task_id,
        "rooms": c_rooms,
        "doors": c_doors,
    }
    for o_oid, c_oid in edit_map.items():
        if o_oid in (prev_by.get("polygons") or {}):
            car_by["polygons"][c_oid] = prev_by["polygons"][o_oid]
    car_by = {k: v for k, v in car_by.items() if v}
    if with_by and car_by:
        out["by"] = car_by                # 沿用项原来的确认人（阶段 5 任务 ②；只在上一版记过确认人、且存进 carried_json 时出现，其余调用返回值不变）
    if pg_carried:                       # 只在有可沿用 / 被剔除的边界修改时才出现这两个键
        out["polygons"] = pg_carried
    if pg_dropped:
        out["polygons_dropped"] = pg_dropped
    return out


def _prepare_confirm_on_done(work, t, extra, res):
    """任务完成时计算初始确认状态（pending / skipped）、各视图计数与第 N 版沿用预填。"""
    ap = work / "analysis.json"
    if not ap.exists():
        return "skipped", "没有建出平面模型", {"counts": dict(_VIEW_COUNTS_ZERO), "by_view": []}, None
    try:
        analysis = json.loads(ap.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "skipped", "读图明细不可读", {"counts": dict(_VIEW_COUNTS_ZERO), "by_view": []}, None
    from drawing.plan.integrate import unavailable_reason, usable
    plan = analysis.get("plan")
    meta = _build_confirm_meta(analysis)
    if not usable(plan):
        return "skipped", unavailable_reason(plan) or "没有建出可用的平面模型", meta, None
    carried = None
    still_revise = t["parent_task_id"] and not ("parent_task_id" in extra and extra["parent_task_id"] is None)
    if still_revise:
        offset = (res.get("recheck") or {}).get("offset")
        carried = _compute_carried(t["parent_task_id"], analysis, offset, with_by=True)
        check_rules.carry_exclusions_on_revise(t["parent_task_id"], t["code"], series_of(t), analysis, offset)
    return "pending", None, meta, carried


def _confirm_payload(t):
    """GET /api/drawing/check/{id} 的 confirm 字段；阶段 3 前的旧任务视为 skipped。"""
    st = t["confirm_status"] or "skipped"
    try:
        meta = json.loads(t["confirm_meta_json"] or "{}") if t["confirm_meta_json"] else {}
    except ValueError:
        meta = {}
    out = {
        "status": st,
        "counts": meta.get("counts") or dict(_VIEW_COUNTS_ZERO),
        "by_view": meta.get("by_view") or [],
    }
    if t["confirm_reason"]:
        out["reason"] = t["confirm_reason"]
    if t["confirm_version"] is not None:
        out["confirmed_version"] = t["confirm_version"]
    if t["carried_json"]:
        try:
            car = json.loads(t["carried_json"])
            rn = len(car.get("rooms") or {})
            dn = len(car.get("doors") or {})
            pn = sum(len(v) for v in (car.get("polygons") or {}).values())            # 沿用的边界修改（第 114 条 B）；没有时不出现，输出与原来逐字节相同
            dropn = len(car.get("polygons_dropped") or [])
            if rn or dn or pn or dropn:
                out["carried"] = {"from_revision": car.get("from_revision"), "rooms": rn, "doors": dn}
                if pn:
                    out["carried"]["polygons"] = pn
                if dropn:
                    out["carried"]["polygons_dropped"] = dropn
        except ValueError:
            pass
    return out


def _parse_height(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_storeys(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    m = re.fullmatch(r"(?:地上\s*)?(\d+)\s*层?", str(val).strip())
    return int(m.group(1)) if m else None


def _current_project_info(t):
    """任务所属窗口当前的项目信息（在项目里读项目 info，否则读窗口自身 project_json）；没有关联窗口返回 None。"""
    sid = series_of(t)
    with store._lock, store._conn() as c:
        s = c.execute(      # 同一系列只一个窗口；共享项目里窗口可能是别的成员建的，不再按上传人过滤
            "SELECT * FROM sessions WHERE drawing_series_id=? AND COALESCE(deleted, 0)=0 "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
            (sid,),
        ).fetchone()
    if s is None:
        return None
    from . import projects
    from retrieval.qa.project_context import clean as clean_project
    sdict = dict(s)
    proj = projects.active_project_for_session(sdict)
    if proj is not None:
        return proj.get("info") or {}
    try:
        return clean_project(json.loads(sdict.get("project_json") or "{}"))
    except ValueError:
        return {}


def _version_project_info(task_id, version):
    """某一判定版本生成时的项目信息快照；没有快照（旧版本）返回 None。"""
    if version is None:
        return None
    with store._lock, store._conn() as c:
        row = c.execute("SELECT project_info_json FROM drawing_versions WHERE task_id=? AND version=?",
                        (task_id, version)).fetchone()
    if row is None or row["project_info_json"] is None:
        return None
    try:
        d = json.loads(row["project_info_json"])
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def _info_diff_payload(t, res, version=None):
    """这一判定版本实际使用的建筑高度、层数、建筑类型（info_used），以及与当前项目信息的差异（info_changed）。"""
    bi = res.get("building_info") or {}
    prem = res.get("premise") or {}
    ufs = set(bi.get("user_fields") or [])
    h_val = bi.get("building_height_m")
    h_src = bi.get("building_height_source") or ""
    if (t["height_source"] == "项目信息" and h_src == "用户提供"
            and not any(c.get("field") == "building_height_m" for c in res.get("corrections") or [])):
        h_src = "项目信息"                    # 上传时的建筑高度来自项目信息，且没有被后续修正覆盖
    s_val = bi.get("storeys")
    s_src = "用户提供" if "storeys" in ufs else ("图纸识别" if s_val is not None else "")
    t_val = prem.get("building_type") or "住宅"
    t_src = "上传前提"
    used = {
        "building_height_m": h_val,
        "building_height_source": h_src,
        "storeys": s_val,
        "storeys_source": s_src,
        "building_type": t_val,
        "building_type_source": t_src,
    }
    cur = _current_project_info(t)
    if cur is None:
        return used, []
    ver = res.get("version") if version is None else version
    snap = _version_project_info(t["task_id"], ver)

    changed = []
    nh = _parse_height(cur.get("建筑高度"))
    if nh is not None and (h_val is None or abs(nh - float(h_val)) > 0.01):
        if snap is None:
            hit = h_src == "项目信息"
        else:
            sh = _parse_height(snap.get("建筑高度"))
            hit = (h_val is not None or h_src == "项目信息") and (sh is None or abs(nh - sh) > 0.01)
        if hit:
            changed.append({"field": "building_height_m", "label": "建筑高度", "used": h_val, "now": cur["建筑高度"]})

    ns = _parse_storeys(cur.get("层数"))
    if ns is not None and (s_val is None or ns != int(s_val)):
        if snap is None:
            hit = s_src == "项目信息"
        else:
            ss = _parse_storeys(snap.get("层数"))
            hit = (s_val is not None or s_src == "项目信息") and (ss is None or ns != ss)
        if hit:
            changed.append({"field": "storeys", "label": "层数", "used": s_val, "now": ns})

    nt = str(cur.get("建筑类型") or "").strip()
    if nt and nt != str(t_val).strip():
        if snap is None:
            hit = t_src == "项目信息"
        else:
            st = str(snap.get("建筑类型") or "").strip()
            hit = (bool(t_val) or t_src == "项目信息") and nt != st
        if hit:
            changed.append({"field": "building_type", "label": "建筑类型", "used": t_val, "now": cur["建筑类型"]})
    return used, changed


def _confirm_diff(v0_res, new_res):
    """新判定版本与 version 0 逐条对比结论变化，供画板 Ⓓ 展示。"""
    from drawing.revise.export import row_key
    from drawing.rules.compare import diff, keyed_items
    d = diff(v0_res, new_res)
    a_map = keyed_items(v0_res)
    b_map = keyed_items(new_res)
    items = []
    for c in d["changed"]:
        k = c["key"]
        entry = b_map.get(k)
        if entry is None and c["new"] is not None:
            oid = k[2]
            entry = next((v for kk, v in b_map.items() if kk[0] == c["rule_id"] and (kk[2] or "") == oid), None)
        if entry is None:
            entry = a_map.get(k)
        it = entry[1] if entry else {}
        oid = it.get("object_id") or k[2] or ""
        nth = k[3]
        basis = it.get("user_basis") or ("用户提供" if it.get("user_provided") else "")
        items.append({
            "key": row_key(c["rule_id"], oid, nth),
            "rule": c["rule_id"],
            "object": c["item"] or c["location"],
            "before": c["old"],
            "after": c["new"],
            "basis": basis,
        })
    c0, c1 = d["counts"]
    summary = {st: [c0.get(st, 0), c1.get(st, 0)] for st in ("需核对", "问题", "建议", "未发现问题")}
    return {"items": items, "summary": summary}


def _recognized_opens_to(d, orig_door, room_map_by_rid):
    if not orig_door or not orig_door.get("quad"):
        return None
    from drawing.egress.model import swing_side
    raw = swing_side(d, orig_door.get("quad"), orig_door.get("kind"))
    if not raw:
        return None
    if raw in ("室外", "阳台/平台", "柜体"):
        return raw
    rr = room_map_by_rid.get(raw)
    return rr["object_id"] if rr else None


_ZONE_SOURCE = {"确定": "识别", "你已确认": "你确认", "推测": "推测", "AI 推测": "AI推测", "未识别": "未识别"}
_ZONE_UNKNOWN = "未识别类别"


def _zones(views_out, rooms_out, all_views, categories):
    """阶段 3 任务 ③：功能分区汇总。按视图 [{view_id, title, units（户数）, rooms（房间数）, rows: [{category, count, area_m2, source}]}]；
    面积为该类房间 area_m2 之和（两位小数）；类别顺序按 categories，没有类别的房间放在最后一行"未识别类别"；类别为判定所用（有确认时是确认后的）。"""
    order = {c: i for i, c in enumerate(categories)}
    order["起居室"] = order.get("起居室/客厅", len(order))            # 平面模型的别名
    pv_by_vid = {v["view_id"]: v["plan_view"] for v in all_views if v.get("plan_view") is not None}
    out = []
    for v in views_out:
        pv = pv_by_vid.get(v["view_id"])
        if pv is None:
            continue
        rows = {}
        rs = [r for r in rooms_out if r["view_id"] == v["view_id"]]
        for r in rs:
            cat = r.get("category") or _ZONE_UNKNOWN
            row = rows.setdefault(cat, {"category": cat, "count": 0, "area": 0.0,
                                        "source": {"识别": 0, "你确认": 0, "推测": 0, "AI推测": 0, "未识别": 0}})
            row["count"] += 1
            row["area"] += float(r.get("area_m2") or 0.0)
            row["source"][_ZONE_SOURCE.get(r.get("state"), "未识别")] += 1
        ordered = sorted(rows.values(), key=lambda x: (order.get(x["category"], len(order) + (1 if x["category"] == _ZONE_UNKNOWN else 0)), x["category"]))
        out.append({"view_id": v["view_id"], "title": v["title"], "units": len(pv.get("units") or []), "rooms": len(rs),
                    "rows": [{"category": x["category"], "count": x["count"], "area_m2": round(x["area"], 2), "source": x["source"]} for x in ordered]})
    return out


def _version_corrections(task_id, version):
    """某个判定版本判定时用的修正集合（confirm 与 check_rules）；没有这一版返回 None。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=?", (task_id, version)).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["corrections_json"] or "{}") or {}
    except ValueError:
        return {}


def _version_confirm(task_id, version):
    """某个判定版本判定时用的确认集合（该版本修正项里的 confirm）；没有这一版返回 None。"""
    corr = _version_corrections(task_id, version)
    return (corr.get("confirm") or {}) if corr is not None else None


def layout_payload(task_id, code, version=None):
    """GET /api/drawing/check/{id}/layout：整套图的视图布局、房间多边形、门、状态与识别依据，以及功能分区汇总 zones。
    version（任务 ③，可选）：按这一判定版本判定时用的确认显示（原始识别 = 没有确认）；不给时按任务当前的确认（确认页用）。"""
    from drawing.rules.corrections import PLAN_CATEGORIES, door_adjacent_rooms, evacuation_ids
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，确认页面不可用")

    cfm_status = t["confirm_status"] or "skipped"
    target_ver = version if version is not None else (t["confirm_version"] if cfm_status == "confirmed" else None)
    latest_ver_corr = None
    latest_is_rule_ver = False
    if version is None and cfm_status != "pending":
        with store._lock, store._conn() as c:
            lv_row = c.execute(
                "SELECT version, kind, corrections_json FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        if lv_row and (lv_row["version"] or 0) > 0:
            try:
                latest_ver_corr = json.loads(lv_row["corrections_json"] or "{}")
            except ValueError:
                latest_ver_corr = {}
            latest_is_rule_ver = bool(
                latest_ver_corr.get("check_rules")
                or latest_ver_corr.get("door_check_rules")
                or str(lv_row["kind"] or "").startswith(("核对口径", "按评论处理", "撤销按评论处理"))
            )
            if latest_is_rule_ver and (_task_dir(task_id) / f"analysis_v{int(lv_row['version'])}.json").exists():
                target_ver = int(lv_row["version"])
    analysis, ap = _analysis_for(task_id, target_ver)
    if analysis is None:
        raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
    orig_ap = _task_dir(task_id) / "analysis.json"
    orig_analysis = json.loads(orig_ap.read_text(encoding="utf-8")) if ap.name != "analysis.json" and orig_ap.exists() else analysis

    try:
        cfm = json.loads(t["confirm_json"] or "{}") if t["confirm_json"] else {}
    except ValueError:
        cfm = {}
    version_check_rules = {}
    version_door_rules = {}
    if version is not None:
        vc = _version_corrections(task_id, version)
        if vc is not None:
            cfm = vc.get("confirm") or {}
            version_check_rules = vc.get("check_rules") or {}
            version_door_rules = vc.get("door_check_rules") or {}
    elif latest_ver_corr and latest_is_rule_ver:
        cfm = latest_ver_corr.get("confirm") or cfm
        version_check_rules = latest_ver_corr.get("check_rules") or {}
        version_door_rules = latest_ver_corr.get("door_check_rules") or {}
    try:
        carried = json.loads(t["carried_json"] or "{}") if (cfm_status == "pending" and t["carried_json"]) else {}
    except ValueError:
        carried = {}

    uc_rooms = cfm.get("rooms") or {}
    uc_doors = cfm.get("doors") or {}
    car_rooms = carried.get("rooms") or {}
    car_doors = carried.get("doors") or {}

    # 第 N 版沿用的边界修改（第 114 条 B）：待确认页按"已套用这些修改"的房间显示（只在读图明细的副本上套用，不改 version 0）
    prefill_pg = None
    if cfm_status == "pending" and target_ver is None and not _polygons_of(cfm):
        pgc = _polygons_of(carried)
        edited = _apply_polygons_preview(analysis, pgc) if pgc else None
        if edited is not None:
            analysis, prefill_pg = edited, pgc

    if version is None and cfm_status == "pending" and code is not ADMIN:
        ev_cr, _ = check_rules.evaluate_active_for_task(
            task_id, code, analysis, orig_analysis,
            uc_rooms=uc_rooms, uobj=None, car_rooms=car_rooms,
            uc_doors=uc_doors, car_doors=car_doors,
        )
        if ev_cr is not None:
            version_check_rules = ev_cr["applied_map"]
            version_door_rules = ev_cr.get("door_applied_map") or {}

    evac_rooms, evac_doors = evacuation_ids(analysis)
    orig_rooms, orig_doors, orig_room_vid = {}, {}, {}
    for ovw in _collect_views(orig_analysis):
        opv = ovw["plan_view"]
        if opv is None:
            continue
        for orr in opv.get("rooms", []):
            if orr.get("object_id"):
                orig_rooms[orr["object_id"]] = orr
                orig_room_vid[orr["object_id"]] = ovw["view_id"]
        for odd in opv.get("doors", []):
            orig_doors[odd["id"]] = odd
    orig_raw_doors = {dd["object_id"]: dd for dd in (orig_analysis.get("doors") or {}).get("doors", []) if dd.get("object_id")}

    all_views = _collect_views(analysis)
    extent = analysis.get("extent")
    if not extent:
        boxes = [v["box"] for v in all_views if v.get("box")]
        if boxes:
            extent = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]

    views_out = [{k: v[k] for k in ("view_id", "title", "floors", "box", "sheet", "plan_status", "plan_reason")} for v in all_views]
    rooms_out, doors_out = [], []

    for vw in all_views:
        pv = vw["plan_view"]
        if pv is None:
            continue
        vid = vw["view_id"]
        room_by_rid = {}
        eff_cat_by_oid, eff_conf_by_oid = {}, {}
        for r in pv.get("rooms", []):
            oid = r.get("object_id")
            be = r.get("boundary_edit") or {}
            from_oid = (be.get("from")[0] if isinstance(be.get("from"), list) else be.get("from")) if be else None
            orig_r = orig_rooms.get(oid) or orig_rooms.get(from_oid) or r
            room_by_rid[r["id"]] = r
            cr = uc_rooms.get(oid) or ({"category": be["category"]} if be.get("category") else None)     # 切分出的新房间 / 合并后的房间：选的类别就是确认
            car = car_rooms.get(oid)
            cr_rule = None if (cr or car) else version_check_rules.get(oid)
            if cr_rule:
                st, why, cat, nm = "你已确认", check_rules.room_layout_why(cr_rule), cr_rule.get("category") or orig_r.get("category"), cr_rule.get("name") or orig_r.get("name")
            else:
                st, why, cat, nm = _room_state_and_why(orig_r, cr, car)
            eff_cat_by_oid[oid] = cat
            eff_conf_by_oid[oid] = "高" if st == "你已确认" else orig_r.get("confidence")
            item = {
                "object_id": oid,
                "view_id": vid,
                "outline": r.get("outline") or [],
                "area_m2": r.get("area_m2"),
                "name": nm,
                "category": cat,
                "state": st,
                "why": why,
                "editable": True,
                "unit": r.get("unit"),
            }
            if cr_rule:
                item["check_rule"] = {
                    k: cr_rule[k] for k in ("rule_id", "category", "text", "source_loc", "source_file", "source_revision", "source_date", "name")
                    if k in cr_rule
                }
                rec_st, rec_why, rec_cat, rec_nm = _room_state_and_why(orig_r)
                item.update(recognized_state=rec_st, recognized_why=rec_why, recognized_category=rec_cat, recognized_name=rec_nm)
            if oid in evac_rooms:
                item["evacuation"] = True
            if r.get("outlines"):
                item["outlines"] = r["outlines"]
            if be:
                item["boundary_edit"] = {k: be[k] for k in ("kind", "orig_area_m2", "area_m2", "no_wall", "across_wall", "from", "part", "carried_from", "by") if k in be}
                if be["kind"] == "adjust" and orig_r.get("outline"):
                    item["recognized_outline"] = orig_r["outline"]
            if car and not cr:
                item["carried"] = True
                item["carried_from"] = car.get("carried_from")
                rec_st, rec_why, rec_cat, rec_nm = _room_state_and_why(orig_r)
                item["recognized_state"] = rec_st
                item["recognized_why"] = rec_why
                item["recognized_category"] = rec_cat
                item["recognized_name"] = rec_nm
            elif cr and cr.get("carried"):
                item["carried"] = True
                item["carried_from"] = cr.get("carried_from")
            if cr:
                rec_st, rec_why, rec_cat, rec_nm = _room_state_and_why(orig_r)
                item.update(recognized_state=rec_st, recognized_why=rec_why, recognized_category=rec_cat, recognized_name=rec_nm)
            rooms_out.append(item)

        edited_view = bool(pv.get("deleted_rooms")) or any(r.get("boundary_edit") for r in pv.get("rooms", []))
        for d in pv.get("doors", []):
            did = d["id"]
            orig_d = d if edited_view else orig_doors.get(did, d)       # 改过边界的视图：门的两侧按当前房间显示（原房间编号已不存在）
            cd = uc_doors.get(did)
            car_d = car_doors.get(did)
            drule = None if (cd or car_d) else version_door_rules.get(did)
            rec_open = _recognized_opens_to(orig_d, orig_raw_doors.get(did), room_by_rid)
            if cd:
                sides_out = []
                for s in cd["sides"]:
                    if s in ("室外", "阳台/平台", "柜体"):
                        sides_out.append({"room": s, "category": s})
                    else:
                        sides_out.append({"room": s, "category": eff_cat_by_oid.get(s)})
                opens_to = cd.get("opens_to") or rec_open
                uncertain = any(
                    s["room"] not in ("室外", "阳台/平台", "柜体") and eff_conf_by_oid.get(s["room"]) == "低"
                    for s in sides_out
                )
            elif car_d:
                sides_out = []
                for s in car_d["sides"]:
                    if s in ("室外", "阳台/平台", "柜体"):
                        sides_out.append({"room": s, "category": s})
                    else:
                        sides_out.append({"room": s, "category": eff_cat_by_oid.get(s)})
                opens_to = car_d.get("opens_to") or rec_open
                uncertain = False
            elif drule:
                sides_out = []
                for s in drule.get("sides") or []:
                    if s in ("室外", "阳台/平台", "柜体"):
                        sides_out.append({"room": s, "category": s})
                    else:
                        sides_out.append({"room": s, "category": eff_cat_by_oid.get(s)})
                opens_to = rec_open
                uncertain = False
            else:
                sides_out = []
                low_side = False
                for sd in orig_d.get("sides") or []:
                    rid = sd.get("room")
                    if rid in ("室外", "阳台/平台", "柜体"):
                        sides_out.append({"room": rid, "category": rid})
                    elif rid and rid in room_by_rid:
                        rr = room_by_rid[rid]
                        roid = rr.get("object_id")
                        sides_out.append({"room": roid, "category": eff_cat_by_oid.get(roid, rr.get("category"))})
                        if sd.get("confidence") == "低" or eff_conf_by_oid.get(roid) == "低":
                            low_side = True
                    else:
                        sides_out.append({"room": None, "category": None})
                        low_side = True
                opens_to = rec_open
                uncertain = len(sides_out) < 2 or low_side

            dep = ["R4"]
            if any(s.get("category") == "卫生间" for s in sides_out):
                dep.append("R11")
            if did in evac_doors:
                dep.append("R15")
            adj, allow_out, allow_cab = door_adjacent_rooms(orig_d, pv.get("rooms", []))
            cands = [rr["object_id"] for rr in pv.get("rooms", []) if rr.get("object_id") in adj]
            if allow_out:
                cands.append("室外")
                cands.append("阳台/平台")
            if allow_cab:
                cands.append("柜体")
            ditem = {
                "object_id": did,
                "view_id": vid,
                "x": d.get("x"),
                "y": d.get("y"),
                "width_mm": d.get("width_mm"),
                "sides": sides_out,
                "uncertain": uncertain,
                "depends_rules": dep,
                "editable": True,
                "side_candidates": cands,
            }
            if opens_to is not None:
                ditem["opens_to"] = opens_to
            if d.get("side_pts"):
                ditem["side_pts"] = d["side_pts"]
            if car_d and not cd:
                ditem["carried"] = True
                ditem["carried_from"] = car_d.get("carried_from")
            elif cd and cd.get("carried"):
                ditem["carried"] = True
                ditem["carried_from"] = cd.get("carried_from")
            if cd:
                ditem["confirmed"] = True
            if drule:
                ditem["check_rule"] = {
                    k: drule[k] for k in ("rule_id", "target", "category", "text", "source_loc", "source_file", "source_revision", "source_date")
                    if k in drule
                }
                ditem["check_rule"]["why"] = check_rules.door_layout_why(drule)
            if cd or car_d or drule:
                rec_sides, rec_low = [], False
                for sd in orig_d.get("sides") or []:
                    rid = sd.get("room")
                    if rid in ("室外", "阳台/平台", "柜体"):
                        rec_sides.append(rid)
                    elif rid and rid in room_by_rid:
                        rec_sides.append(room_by_rid[rid].get("object_id"))
                        rec_low = rec_low or sd.get("confidence") == "低"
                    else:
                        rec_sides.append(None)
                        rec_low = True
                ditem["recognized_sides"] = rec_sides
                ditem["recognized_uncertain"] = len(rec_sides) < 2 or rec_low
                if rec_open is not None:
                    ditem["recognized_opens_to"] = rec_open
            info = check_rules._analyze_door(pv, orig_d, check_rules._view_eff_rooms(
                pv, uc_rooms=uc_rooms, uobj=(latest_ver_corr or {}).get("objects"),
                car_rooms=car_rooms, room_applied_map=version_check_rules))
            ditem["check_rule_eligible"] = check_rules.door_rule_source_error(info) is None
            doors_out.append(ditem)

    out = {
        "task_id": task_id,
        "confirm_status": cfm_status,
        "extent": extent,
        "views": views_out,
        "rooms": rooms_out,
        "doors": doors_out,
        "categories": list(PLAN_CATEGORIES),
        "zones": _zones(views_out, rooms_out, all_views, PLAN_CATEGORIES),
    }
    if cfm.get("polygons") or prefill_pg:         # 已提交的边界修改，或待确认页沿用来的预填（相对原识别；前端在此基础上继续改并整体再提交）
        out["boundary_edits"] = cfm.get("polygons") or prefill_pg
        origin = []                               # 被切分 / 合并掉的原房间（原识别的边界与状态），前端"还原边界"时用
        pg = out["boundary_edits"]
        deleted_rooms = [d for vw in all_views for d in (vw.get("plan_view") or {}).get("deleted_rooms", [])]
        if deleted_rooms:
            out["deleted_rooms"] = deleted_rooms
        for oid in [it["object_id"] for it in pg.get("split", [])] + [o for it in pg.get("merge", []) for o in it["object_ids"]] + [d["object_id"] for d in deleted_rooms]:
            orr = orig_rooms.get(oid)
            if orr is None:
                continue
            st, why, cat, nm = _room_state_and_why(orr)
            origin.append({"object_id": oid, "view_id": orig_room_vid[oid], "outline": orr.get("outline") or [], "area_m2": orr.get("area_m2"),
                           "name": nm, "category": cat, "state": st, "why": why, "editable": True, "unit": orr.get("unit")})
        out["origin_rooms"] = origin
    if cfm_status == "pending" and carried.get("polygons_dropped"):          # 上一版有几处边界修改在这一版对不上，没有沿用（界面提示用）
        out["polygons_dropped"] = carried["polygons_dropped"]
    if code is not ADMIN:                         # 阶段 5 任务 ②：共享项目里 why 等说明按看的人改写，并多 confirmed_by（用户名）；状态枚举不改
        collab.rewrite_layout(out, task_id, code, target_ver, carried if carried else None)
    return out


def walls_payload(task_id, code, view_id):
    """GET /api/drawing/check/{id}/walls?view_id=：这张平面的墙线与门位置，前端画边界时实时吸附用（世界坐标 mm）。"""
    if not re.fullmatch(r"view-\d+", view_id or ""):
        raise FigureRequestError(404, "view_not_found", "没有这一张视图")
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，确认页面不可用")
    analysis, _ = _analysis_for(task_id, t["confirm_version"] if (t["confirm_status"] or "skipped") == "confirmed" else None)
    if analysis is None:
        raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的识别数据")
    vw = next((v for v in _collect_views(analysis) if v["view_id"] == view_id), None)
    pv = vw["plan_view"] if vw else None
    if pv is None:
        raise FigureRequestError(404, "view_not_found", "这张视图没有建出平面模型，没有墙线数据")
    return {"task_id": task_id, "view_id": view_id, "snap_mm": 250,
            "walls": [list(s) for s in pv.get("wall_segs") or []],
            "doors": [[d["x"], d["y"]] for d in pv.get("doors", []) if d.get("x") is not None and d.get("y") is not None]}


def layout_svg(task_id, code, view_id):
    """GET /api/drawing/check/{id}/layout/{view_id}.svg：按视图渲染底图矢量 SVG（坐标系与 layout 一致）。"""
    from drawing import figures as F
    if not re.fullmatch(r"view-\d+", view_id or ""):
        raise FigureRequestError(404, "view_not_found", "没有这一张视图")
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，底图不可用")
    analysis, _ = _analysis_for(task_id, t["confirm_version"] if (t["confirm_status"] or "skipped") == "confirmed" else None)
    if analysis is None:
        raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据")
    vw = next((v for v in _collect_views(analysis) if v["view_id"] == view_id), None)
    if vw is None or not vw.get("box"):
        raise FigureRequestError(404, "view_not_found", "没有这一张视图或视图范围不可用")

    figdir = _task_dir(task_id) / "figures"
    cached = figdir / f"layout_{view_id}.svg"
    if cached.exists():
        return cached.read_text(encoding="utf-8")
    with _fig_lock:
        g = _geometry(task_id)
        if g is None:
            raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据，请重新上传后查看")
        figdir.mkdir(parents=True, exist_ok=True)
        try:
            svg = F.render(g, tuple(vw["box"]), F.SHEET_PX, (), vw["title"], 0.5, 2.5)
        except F.FigureError as e:
            raise FigureRequestError(422, e.code, e.message)
        cached.write_text(svg, encoding="utf-8")
    return svg


def _canvas_ctx(task_id, code):
    """整套图画布的 (canvas_box, views, max_zoom)：检查任务归属、完成与到期（与 layout_svg 一致），范围按 drawing.figures.canvas_box 算一次后缓存。"""
    from drawing import figures as F
    t = _task(task_id)
    if t is None or (code is not ADMIN and not members.task_access(t, code)):
        raise FigureRequestError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise FigureRequestError(409, "not_done", "任务尚未完成")
    if expired(t):
        raise FigureRequestError(410, "expired", f"{files_gone_reason(hours=True)}，底图不可用")
    ctx = _canvas_cache.get(task_id)
    if ctx is None:
        analysis, _ = _analysis_for(task_id, t["confirm_version"] if (t["confirm_status"] or "skipped") == "confirmed" else None)
        if analysis is None:
            raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据")
        g = _geometry(task_id)
        box = F.canvas_box(analysis, g.extent() if g is not None else None)
        if box is None:
            raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据")
        views = [{"view_id": v["view_id"], "title": v["title"], "box": v["box"]} for v in _collect_views(analysis) if v.get("box")]
        ctx = (box, views, F.canvas_max_zoom(box))
        while len(_canvas_cache) >= 8:
            _canvas_cache.pop(next(iter(_canvas_cache)))
        _canvas_cache[task_id] = ctx
    return ctx


def canvas_payload(task_id, code):
    """GET /api/drawing/check/{id}/canvas：整套图画布的范围、分块参数与可跳转的视图。"""
    from drawing import figures as F
    box, views, max_zoom = _canvas_ctx(task_id, code)
    return {"task_id": task_id, "canvas_box": box, "tile_px": F.TILE_PX, "max_zoom": max_zoom, "views": views}


def tile_svg(task_id, code, z, x, y):
    """GET /api/drawing/check/{id}/tiles/{z}/{x}/{y}.svg：返回 SVG 文本；这一块没有图元时返回 None（接口 204）。"""
    from drawing import figures as F
    box, _, _ = _canvas_ctx(task_id, code)
    if F.tile_box(box, z, x, y) is None:
        raise FigureRequestError(404, "tile_not_found", "没有这一块底图")
    g = _geometry(task_id)
    if g is None:
        raise FigureRequestError(404, "figure_unavailable", "这份图纸没有可用的图形数据，请重新上传后查看")
    try:
        return F.render_tile(g, box, z, x, y)
    except F.FigureError as e:
        raise FigureRequestError(422, e.code, e.message)


def skip_confirm(task_id, code):
    """POST /api/drawing/check/{id}/confirm/skip：跳过确认功能格局，直接按 version 0 显示；若有核对口径照样套用（第 45 条 A）。"""
    t = _task(task_id)
    if t is None or not members.task_access(t, code):
        raise RecheckError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise RecheckError(409, "not_done", "任务尚未完成，不能跳过确认")
    if t["purged"]:
        raise RecheckError(410, "expired", "图纸与检查结果已不在本机" if mode.is_local() else "图纸与检查结果已超过保留时长被删除")
    if (t["confirm_status"] or "skipped") == "confirmed":
        raise RecheckError(409, "already_confirmed", "已经提交过确认，不能跳过确认")
    was_pending = (t["confirm_status"] or "skipped") == "pending"
    _update(task_id, confirm_status="skipped")
    try:
        applied = check_rules.apply_on_skip(task_id, code) if was_pending else None
    except RecheckError:
        if was_pending:
            _update(task_id, confirm_status="pending")
        raise
    events.record_series(series_of(t), code, "confirm_skip", "跳过确认功能格局",
                         {"task_id": task_id, "revision": t["revision"] or 1, "file_name": t["file_name"]})
    out = {"ok": True, "confirm": _confirm_payload(_task(task_id))}
    if applied:
        out["applied_check_rules"] = True
        out["version"] = applied["version"]
    return out


def confirm_submit(task_id, code, payload):
    """POST /api/drawing/check/{id}/confirm：提交完整确认集合，生成新判定版本；涉及疏散时按原 DWG 重建平面与疏散模型。"""
    from drawing.rules import attach_clauses
    from drawing.rules.corrections import CorrectionError, changes, confirm_to_overrides, confirm_with_door_rules, needs_rebuild, validate_confirm
    base_version = None
    if isinstance(payload, dict) and "base_version" in payload:       # 阶段 5 任务 ②：看的人页面上的判定版本号（冲突检查）
        base_version = payload["base_version"]
        payload = {k: v for k, v in payload.items() if k != "base_version"}
    t = _task(task_id)
    if t is None or not members.task_access(t, code):
        raise RecheckError(404, "task_not_found", "没有这个任务，或任务不属于当前邀请码")
    if t["status"] != "done":
        raise RecheckError(409, "not_done", "任务尚未完成，不能提交确认")
    if expired(t):
        raise RecheckError(410, "expired", f"{files_gone_reason(hours=True)}，不能提交确认")
    if t["whole_status"] in ("格式不支持", "读取不全"):
        raise RecheckError(409, "not_recheckable", f"整图检查为\"{t['whole_status']}\"，没有可确认的识别结果")
    _raise_if_stale(task_id, base_version)
    work = _task_dir(task_id)
    text0 = (work / "analysis.json").read_text(encoding="utf-8")
    a0 = json.loads(text0)
    try:
        carried = json.loads(t["carried_json"]) if t["carried_json"] else None
    except ValueError:
        carried = None
    from drawing.plan.boundary import BoundaryError, preflight
    try:
        new_cfm = validate_confirm(payload, a0, carried=carried)
        if new_cfm.get("polygons"):             # 边界修改（任务 ⑤b）：先用读图明细预检校正与校验，不合规不占重建、不扣次数
            bad = preflight(a0, confirm_to_overrides(a0, new_cfm))
            if bad:
                raise BoundaryError(bad)
        prepared_rules = check_rules.validate_and_prepare_confirm_rules(
            task_id, code, payload.get("rules"), a0, a0, new_cfm, pending_polygons=new_cfm.get("polygons"),
        )
        prepared_exclusions = check_rules.validate_and_prepare_confirm_exclusions(payload.get("exclude_rules"))
    except check_rules.CheckRuleError as e:
        raise RecheckError(e.status, e.code, e.message, **e.extra)
    except BoundaryError as e:
        raise RecheckError(422, "invalid_boundary", "；".join(x["message"] for x in e.errors[:3]) + (f" 等 {len(e.errors)} 处" if len(e.errors) > 3 else ""),
                           errors=e.errors)
    except CorrectionError as e:
        raise RecheckError(422, "invalid_confirm", "；".join(e.errors), errors=e.errors)

    with store._lock, store._conn() as c:
        n = c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (task_id,)).fetchone()["recheck_count"] or 0
        if n >= recheck_limit():
            raise RecheckError(429, "recheck_limit", f"这份图纸已重新检查 / 确认 {n} 次，达到上限（{recheck_limit()} 次）")
        last = c.execute("SELECT version, corrections_json FROM drawing_versions WHERE task_id=? ORDER BY version DESC LIMIT 1",
                         (task_id,)).fetchone()
        vs_rows = c.execute("SELECT kind FROM drawing_versions WHERE task_id=?", (task_id,)).fetchall()

    last_corr = json.loads(last["corrections_json"] or "{}") if last else {}
    merged = {
        "premise": dict(last_corr.get("premise") or {}),
        "building": dict(last_corr.get("building") or {}),
        "objects": dict(last_corr.get("objects") or {}),
        "confirm": new_cfm,
    }
    has_other = bool(merged["premise"] or merged["building"] or merged["objects"])
    has_cfm = bool(new_cfm["rooms"] or new_cfm["doors"])
    merged_for_judge = merged if (has_other or has_cfm) else {}

    base = json.loads(t["premise_json"] or "{}")
    version = (last["version"] if last else 0) + 1
    ev_pre, active_pre = check_rules.evaluate_active_for_task(
        task_id, code, a0, a0,
        uc_rooms=new_cfm["rooms"], uobj=merged["objects"], uc_doors=new_cfm["doors"],
        extra_rules=prepared_rules, extra_exclusions=prepared_exclusions,
        premise_dict=merged.get("premise") or base, building_dict=merged.get("building") or {},
    )
    eff_cfm = confirm_with_door_rules(new_cfm, (ev_pre or {}).get("door_applied_map"))
    need_rb = needs_rebuild(a0, eff_cfm)
    new_digest = None
    ev_cr, active_cr = None, []
    series_id = series_of(t)
    if need_rb:
        dwg_path = work / "input.dwg"
        if not dwg_path.exists():
            raise RecheckError(410, "expired", f"{files_gone_reason(subject='原 DWG 图纸文件', tail='或不存在')}，不能重建疏散模型")
        overrides = confirm_to_overrides(a0, eff_cfm)
        merged_for_rb = dict(merged)
        if ev_pre and ev_pre.get("applied_map"):
            merged_for_rb["check_rules"] = ev_pre["applied_map"]
        if ev_pre and ev_pre.get("door_applied_map"):
            merged_for_rb["door_check_rules"] = ev_pre["door_applied_map"]
        out_tmp = work / f"rebuild_v{version}.json"
        a_tmp = work / f"analysis_v{version}.json.tmp"
        a_final = work / f"analysis_v{version}.json"
        use_ai = bool(t["plan_ai"]) and plan_ai_enabled()
        tmo = timeout_s() + (plan_ai_timeout_s() if use_ai else 0)
        rb = run_rebuild_in_child(dwg_path, base, overrides, merged_for_rb, out_tmp, a_tmp, tmo, plan_ai=use_ai)
        out_tmp.unlink(missing_ok=True)
        if rb.get("invalid_boundary"):
            a_tmp.unlink(missing_ok=True)
            bad = rb["invalid_boundary"]
            raise RecheckError(422, "invalid_boundary", "；".join(x["message"] for x in bad[:3]) + (f" 等 {len(bad)} 处" if len(bad) > 3 else ""), errors=bad)
        if not rb.get("ok") or not a_tmp.exists():
            a_tmp.unlink(missing_ok=True)
            raise RecheckError(504, "rebuild_failed", rb.get("error") or "按修改重建平面与疏散模型失败，请稍后重试")
        try:
            _raise_if_stale(task_id, base_version)       # 重建要几秒：这段时间里别人提交了，不计次数、不写库
        except RecheckError:
            a_tmp.unlink(missing_ok=True)
            raise
        with store._lock, store._conn() as c:
            row_n = c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (task_id,)).fetchone()["recheck_count"] or 0
            if row_n >= recheck_limit():
                a_tmp.unlink(missing_ok=True)
                raise RecheckError(429, "recheck_limit", f"这份图纸已重新检查 / 确认 {row_n} 次，达到上限（{recheck_limit()} 次）")
            c.execute("UPDATE drawing_tasks SET recheck_count=? WHERE task_id=?", (row_n + 1, task_id))
            if prepared_rules:
                check_rules.save_rules_batch_in_conn(c, code, prepared_rules)
            if prepared_exclusions:
                _, _, pid_cur = check_rules._drawing_context(c, task_id, code)
                cur_active = [ru["rule_id"] for ru in check_rules._load_rules_for_task_in_conn(c, code, pid_cur, series_id) if ru["status"] == "active"]
                check_rules.save_exclusions_batch_in_conn(c, code, series_id, prepared_exclusions, active_rule_ids=cur_active)
        a_tmp.replace(a_final)
        a_eff_text = a_final.read_text(encoding="utf-8")
        a_eff = json.loads(a_eff_text)
        ev_cr, active_cr = check_rules.evaluate_active_for_task(
            task_id, code, a_eff, a0,
            uc_rooms=new_cfm["rooms"], uobj=merged["objects"], uc_doors=new_cfm["doors"],
            premise_dict=merged.get("premise") or base, building_dict=merged.get("building") or {},
        )
        if ev_cr and (ev_cr["applied_map"] or ev_cr.get("door_applied_map") or ev_cr.get("waive_applied_map")):
            if ev_cr["applied_map"]:
                merged["check_rules"] = ev_cr["applied_map"]
            if ev_cr.get("door_applied_map"):
                merged["door_check_rules"] = ev_cr["door_applied_map"]
            if ev_cr.get("waive_applied_map"):
                merged["waive_check_rules"] = ev_cr["waive_applied_map"]
            merged_for_judge = merged
            from drawing.worker import judge
            res = attach_clauses(judge(a_eff_text, base, merged_for_judge)[0])
        else:
            res = attach_clauses(rb["result"])
        from drawing.revise import recheck as RC
        new_digest = RC.dumps(RC.digest(a_eff))
    else:
        ev_cr, active_cr = ev_pre, active_pre
        if ev_cr and (ev_cr["applied_map"] or ev_cr.get("door_applied_map") or ev_cr.get("waive_applied_map")):
            if ev_cr["applied_map"]:
                merged["check_rules"] = ev_cr["applied_map"]
            if ev_cr.get("door_applied_map"):
                merged["door_check_rules"] = ev_cr["door_applied_map"]
            if ev_cr.get("waive_applied_map"):
                merged["waive_check_rules"] = ev_cr["waive_applied_map"]
            merged_for_judge = merged
        with store._lock, store._conn() as c:
            row_n = c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (task_id,)).fetchone()["recheck_count"] or 0
            if row_n >= recheck_limit():
                raise RecheckError(429, "recheck_limit", f"这份图纸已重新检查 / 确认 {row_n} 次，达到上限（{recheck_limit()} 次）")
            c.execute("UPDATE drawing_tasks SET recheck_count=? WHERE task_id=?", (row_n + 1, task_id))
            if prepared_rules:
                check_rules.save_rules_batch_in_conn(c, code, prepared_rules)
            if prepared_exclusions:
                check_rules.save_exclusions_batch_in_conn(
                    c, code, series_id, prepared_exclusions,
                    active_rule_ids=[ru["rule_id"] for ru in active_cr],
                )
        from drawing.worker import judge
        res = attach_clauses(judge(text0, base, merged_for_judge)[0])
        a_eff = a0
        if last and (work / f"analysis_v{last['version']}.json").exists():
            from drawing.revise import recheck as RC
            new_digest = RC.dumps(RC.digest(a0))

    res = explain_result(res, t, later=True)
    confirm_n = sum(1 for r in vs_rows if str(r["kind"] or "").startswith("依据你的确认")) + 1
    kind = f"依据你的确认（第 {confirm_n} 次）"
    chg = changes(a0, merged, base)
    v0_res = _version_result(task_id, 0) or res
    cdiff = _confirm_diff(v0_res, res)
    res.update(version=version, version_kind=kind, corrections=chg, confirm_diff=cdiff)
    if ev_cr and (ev_cr["applied_map"] or ev_cr.get("door_applied_map") or ev_cr.get("waive_applied_map") or ev_cr["not_applied_items"] or ev_cr["excluded_items"] or ev_cr["conflicts"]):
        res["check_rules"] = check_rules.build_result_check_rules_summary(ev_cr, v0_res, res, active_cr, orig_analysis=a0, code=code)
    prev = _version_result(task_id, last["version"]) if last else None
    if t["parent_task_id"]:
        res["recheck"] = _compare_with_parent(t, res, new_digest or t["digest_json"], t["whole_status"])
    elif (prev or {}).get("recheck"):
        res["recheck"] = prev["recheck"]
    later = _explain_generating(res) and _explain_reserve(task_id, version)
    by_map = collab.compute_confirm_by(last_corr, new_cfm, code, carried)          # 阶段 5 任务 ②：每个房间 / 门 / 边界的确认人
    _save_version(task_id, version, kind, res, {**merged, "confirm_by": by_map}, chg, project_info=_current_project_info(t), actor=code)
    _reset_changed_feedback(task_id, prev, res, version)
    if (res.get("recheck") or {}).get("available"):
        _auto_feedback(t["parent_task_id"], res["recheck"])
    meta = _build_confirm_meta(a_eff, new_cfm)
    extra_upd = {"digest_json": new_digest} if new_digest is not None else {}
    _update(task_id, overall=res.get("overall") or "", summary_json=json.dumps(res.get("summary", {}), ensure_ascii=False),
            item_counts_json=json.dumps(item_counts(res), ensure_ascii=False),
            confirm_status="confirmed", confirm_version=version,
            confirm_json=json.dumps(new_cfm, ensure_ascii=False),
            confirm_meta_json=json.dumps(meta, ensure_ascii=False), **extra_upd)
    if later:
        _explain_later(task_id, version, t)
    affected, skipped = ([], [])
    if prepared_rules:
        affected, skipped = check_rules.rejudge_other_tasks_for_rules(code, prepared_rules, source_task_id=task_id)
    n_r, n_d, n_p = collab.change_counts(last_corr, new_cfm, by_map, code)
    parts = [x for x in ((f"{n_r} 处房间类别" if n_r else ""), (f"{n_d} 处门" if n_d else ""), (f"{n_p} 处边界" if n_p else "")) if x]
    events.record_series(series_id, code, "confirm", "确认功能格局" + (f"：改 {'、'.join(parts)}" if parts else "") + f"（第 {confirm_n} 次）",
                         {"task_id": task_id, "version": version, "revision": t["revision"] or 1, "file_name": t["file_name"],
                          "rooms": n_r, "doors": n_d, "polygons": n_p})
    for ru in prepared_rules or []:
        events.record_series(series_id, code, "rule_create", check_rules.rule_event_summary("给出核对口径", ru),
                             {"task_id": task_id, "rule_id": ru["rule_id"], "file_name": t["file_name"]})
    for ex in prepared_exclusions or []:
        rid_ex, oid_ex = ex if isinstance(ex, tuple) else (None, ex)
        events.record_series(series_id, code, "rule_exclude", "单处排除核对口径（随确认一起提交）",
                             {"task_id": task_id, "rule_id": rid_ex, "room_object_id": oid_ex, "file_name": t["file_name"]})
    out = task_payload(task_id, code)
    out["confirm_diff"] = cdiff
    if prepared_rules:
        out["saved_rules"] = [check_rules.rule_with_stats(ru["rule_id"], code) for ru in prepared_rules]
        out["affected_tasks"] = affected
        out["skipped_tasks"] = skipped
    return out


@router.get("/check/{task_id}/layout")
def get_layout(task_id: str, request: Request, version: int | None = None):
    try:
        return layout_payload(task_id, request.state.invite["code"], version)
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)


@router.get("/check/{task_id}/walls")
def get_walls(task_id: str, request: Request, view_id: str = ""):
    try:
        return walls_payload(task_id, request.state.invite["code"], view_id)
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)


@router.get("/check/{task_id}/layout/{name}")
def get_layout_svg(task_id: str, name: str, request: Request):
    if not name.endswith(".svg"):
        return err(404, "view_not_found", "没有这一张视图")
    try:
        svg = layout_svg(task_id, request.state.invite["code"], name[:-4])
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    return Response(svg, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.get("/check/{task_id}/canvas")
def get_canvas(task_id: str, request: Request):
    try:
        return canvas_payload(task_id, request.state.invite["code"])
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)


@router.get("/check/{task_id}/tiles/{z}/{x}/{name}")
def get_tile(task_id: str, z: str, x: str, name: str, request: Request):
    m = re.fullmatch(r"(\d{1,6})\.svg", name or "")
    if not (m and re.fullmatch(r"\d{1,3}", z or "") and re.fullmatch(r"\d{1,6}", x or "")):
        return err(404, "tile_not_found", "没有这一块底图")
    try:
        svg = tile_svg(task_id, request.state.invite["code"], int(z), int(x), int(m.group(1)))
    except FigureRequestError as e:
        return err(e.status, e.code, e.message)
    if svg is None:
        return Response(status_code=204, headers={"Cache-Control": SVG_HEADERS["Cache-Control"]})
    return Response(svg, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.post("/check/{task_id}/confirm/skip")
def post_confirm_skip(task_id: str, request: Request):
    try:
        return skip_confirm(task_id, request.state.invite["code"])
    except RecheckError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check/{task_id}/confirm")
async def post_confirm(task_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_confirm", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(confirm_submit, task_id, request.state.invite["code"], body)
    except RecheckError as e:
        return err(e.status, e.code, e.message, **e.extra)


# ---------------- 阶段 4：核对口径接口 ----------------
@router.post("/check/{task_id}/check-rules/preview")
async def preview_check_rule_api(task_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.preview_check_rule, task_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check/{task_id}/check-rules")
async def create_check_rule_api(task_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.create_check_rule, task_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.get("/check/{task_id}/check-rules")
def list_task_check_rules_api(task_id: str, request: Request):
    try:
        return check_rules.list_task_rules(task_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.get("/check-rules/{rule_id}/places")
def get_check_rule_places_api(rule_id: str, request: Request):
    try:
        return check_rules.get_rule_places(rule_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.patch("/check-rules/{rule_id}")
async def patch_check_rule_api(rule_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.update_rule, rule_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.delete("/check-rules/{rule_id}")
async def delete_check_rule_api(rule_id: str, request: Request):
    try:
        return await run_in_threadpool(check_rules.delete_check_rule, rule_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check-rules/{rule_id}/exclude")
async def exclude_check_rule_room_api(rule_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.exclude_room, rule_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check-rules/{rule_id}/unexclude")
async def unexclude_check_rule_room_api(rule_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.unexclude_room, rule_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


# ---------------- V0.9 第五节：评论待生效提议汇总与一次生效 ----------------
@router.get("/check/{task_id}/pending-proposals")
def list_pending_proposals_api(task_id: str, request: Request):
    try:
        return check_rules.list_pending_proposals(task_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check/{task_id}/pending-proposals/apply")
async def apply_pending_proposals_api(task_id: str, request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_rule", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(check_rules.apply_pending_proposals, task_id, request.state.invite["code"], body)
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check/{task_id}/pending-proposals/{proposal_id}/dismiss")
def dismiss_pending_proposal_api(task_id: str, proposal_id: str, request: Request):
    try:
        return check_rules.dismiss_pending_proposal(task_id, proposal_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.post("/check/{task_id}/changes/{change_id}/undo")
async def undo_comment_change_api(task_id: str, change_id: str, request: Request):
    from . import apply_change
    base_version = None
    try:
        raw = await request.body()
        if raw and raw.strip():
            body = json.loads(raw)
            if isinstance(body, dict) and "base_version" in body:
                base_version = body.get("base_version")
    except Exception:  # noqa: BLE001
        return err(422, "invalid_body", "请求体应为 JSON 对象")
    try:
        return await run_in_threadpool(apply_change.undo_comment_change, task_id, change_id, request.state.invite["code"], base_version=base_version)
    except apply_change.ApplyChangeError as e:
        return err(e.status, e.code, e.message, **e.extra)


# ---------------- 管理后台统计（不含图纸内容） ----------------
def stats():
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT status, whole_status, overall, counted, day, seconds, code, recheck_count, parent_task_id, converted_from "
                         "FROM drawing_tasks").fetchall()
    out = {"total": len(rows), "by_status": {}, "by_whole": {}, "by_overall": {}, "counted": 0, "by_day": {}, "users": 0,
           "rechecks": sum(r["recheck_count"] or 0 for r in rows),
           "revisions": sum(1 for r in rows if r["parent_task_id"] or r["converted_from"]),    # V0.5：复查上传次数（含转为新检查的）
           "revise_converted": sum(1 for r in rows if r["converted_from"])}
    secs = [r["seconds"] for r in rows if r["seconds"]]
    for r in rows:
        out["by_status"][r["status"]] = out["by_status"].get(r["status"], 0) + 1
        if r["whole_status"]:
            out["by_whole"][r["whole_status"]] = out["by_whole"].get(r["whole_status"], 0) + 1
        if r["overall"]:
            out["by_overall"][r["overall"]] = out["by_overall"].get(r["overall"], 0) + 1
        out["counted"] += r["counted"] or 0
        out["by_day"][r["day"]] = out["by_day"].get(r["day"], 0) + 1
    out["users"] = len({r["code"] for r in rows})
    out["avg_seconds"] = round(sum(secs) / len(secs), 1) if secs else None
    return out
