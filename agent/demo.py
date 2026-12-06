# -*- coding: utf-8 -*-
"""示例项目自动生成、ID 重映射与重置（方案：docs/示例项目方案_20261206.md）。

要点：
- 示例数据包目录：环境变量 DEMO_PACK_DIR；未配置时取数据库目录（store.DB_PATH.parent）下的 demo_pack；
- 只在在线模式生效；没有数据包或清单校验不通过时静默停用，所有接口与改动前逐字节一致；
- 按账号并发加锁 + users.demo_seeded 标记保证每个账号只自动生成一份；删除示例项目后不再自动生成；
- 所有字符串 ID（项目、窗口、图纸任务/系列、口径、记忆、评论修改记录）与自增整数 ID（turns.id、feedback.id 等）
  全部重映射为新 ID，整数 ID 仅按结构化字段改写，不对整段文本做数字替换；
- 导入的轮次与图纸任务打 is_demo=1（turns.seq=0），不计额度、不写用量表与操作记录；
- 重置先准备新文件，再在同一 SQLite 事务内复用 delete_project 清理旧示例并写入新示例，提交后再删旧图纸目录，
  失败时自动回滚并清理临时新文件，不会留下半成品状态。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
import uuid

from retrieval import config as rconfig

from . import drawing_api, mode, projects, store

PACK_FORMAT_VERSION = 1
OWNER_PLACEHOLDER = "__DEMO_OWNER__"


class DemoError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


_uid_locks_guard = threading.Lock()
_uid_locks: dict[str, threading.Lock] = {}

_pack_cache_lock = threading.Lock()
_pack_cache: dict = {"key": None, "ok": False, "reason": "", "manifest": None}


def _uid_lock(uid: str) -> threading.Lock:
    with _uid_locks_guard:
        lk = _uid_locks.get(uid)
        if lk is None:
            lk = threading.Lock()
            _uid_locks[uid] = lk
        return lk


def pack_dir() -> Path:
    """示例数据包目录：DEMO_PACK_DIR 优先，留空则取数据目录（AGENT_DB 同目录）下的 demo_pack。"""
    if "DEMO_PACK_DIR" in os.environ:
        raw = (os.environ.get("DEMO_PACK_DIR") or "").strip()
    else:
        raw = (rconfig.load_env().get("DEMO_PACK_DIR") or "").strip()
    if raw:
        return Path(raw)
    return store.DB_PATH.parent / "demo_pack"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _safe_rel_path(base: Path, rel: str) -> Path | None:
    if not rel or "\\" in rel:
        return None
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return None
    resolved = (base / p).resolve()
    base_resolved = base.resolve()
    if resolved != base_resolved and not resolved.is_relative_to(base_resolved):
        return None
    return resolved


def validate_pack(pdir: Path | None = None) -> tuple[bool, str, dict | None]:
    """校验示例数据包目录的清单与全部文件 SHA-256。结果按目录与 mtime 缓存，不把大 JSON 常驻内存。"""
    base = (pdir or pack_dir()).resolve()
    manifest_path = base / "manifest.json"
    if not manifest_path.is_file():
        return False, f"未找到清单文件：{manifest_path}", None
    try:
        m_stat = manifest_path.stat()
    except OSError as e:
        return False, f"无法读取清单文件：{e}", None

    data_path_hint = base / "data.json"
    d_sig = None
    if data_path_hint.is_file():
        try:
            ds = data_path_hint.stat()
            d_sig = (ds.st_mtime_ns, ds.st_size)
        except OSError:
            d_sig = None

    cache_key = (str(base), m_stat.st_mtime_ns, m_stat.st_size, d_sig)
    with _pack_cache_lock:
        if _pack_cache["key"] == cache_key:
            return _pack_cache["ok"], _pack_cache["reason"], _pack_cache["manifest"]

    ok, reason, manifest = _validate_pack_uncached(base, manifest_path)
    with _pack_cache_lock:
        _pack_cache.update(key=cache_key, ok=ok, reason=reason, manifest=manifest)
    return ok, reason, manifest


def _validate_pack_uncached(base: Path, manifest_path: Path) -> tuple[bool, str, dict | None]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return False, f"清单解析失败：{e}", None
    if not isinstance(manifest, dict):
        return False, "清单格式不正确", None
    if manifest.get("format_version") != PACK_FORMAT_VERSION:
        return False, f"不支持的示例包格式版本：{manifest.get('format_version')}", None

    data_rel = manifest.get("data_file") or "data.json"
    data_path = _safe_rel_path(base, data_rel)
    if data_path is None or not data_path.is_file():
        return False, f"缺少数据文件：{data_rel}", None
    want_data_sha = manifest.get("data_sha256") or ""
    if not want_data_sha or _sha256_file(data_path) != want_data_sha:
        return False, "data.json 校验和不一致", None

    files = manifest.get("files")
    if not isinstance(files, list):
        return False, "清单缺少 files 列表", None

    verified_storage: dict[str, str] = {}
    for entry in files:
        if not isinstance(entry, dict):
            return False, "清单文件项格式不正确", None
        storage_rel = entry.get("storage_path") or ""
        rel_path = entry.get("rel_path") or ""
        want_sha = entry.get("sha256") or ""
        if not storage_rel or not rel_path or not want_sha:
            return False, "清单文件项缺少必要字段", None
        if _safe_rel_path(base, rel_path) is None:
            return False, f"文件相对路径不安全：{rel_path}", None
        sp = _safe_rel_path(base, storage_rel)
        if sp is None or not sp.is_file():
            return False, f"缺少示例文件：{storage_rel}", None
        if storage_rel not in verified_storage:
            verified_storage[storage_rel] = _sha256_file(sp)
        if verified_storage[storage_rel] != want_sha:
            return False, f"文件校验和不一致：{storage_rel}", None

    return True, "", manifest


def clear_cache() -> None:
    with _pack_cache_lock:
        _pack_cache.update(key=None, ok=False, reason="", manifest=None)


def startup_log() -> None:
    """应用启动时输出一行示例数据包状态提示，不报错、不阻断启动。"""
    if mode.is_local():
        return
    base = pack_dir()
    if not (base / "manifest.json").is_file():
        print(f"[demo] 未检测到示例数据包（{base}），示例项目功能未启用", flush=True)
        return
    ok, reason, manifest = validate_pack(base)
    if ok and manifest:
        counts = manifest.get("table_counts") or {}
        print(
            f"[demo] 示例数据包已就绪（{base}，窗口 {counts.get('sessions', 0)}，"
            f"轮次 {counts.get('turns', 0)}，判定版本 {counts.get('drawing_versions', 0)}）",
            flush=True,
        )
    else:
        print(f"[demo] 示例数据包校验未通过（{reason}），示例项目功能未启用", flush=True)


def _compile_str_replacer(mapping: dict[str, str]):
    """编译长字符串 ID（项目/窗口/任务/口径/记忆/修改记录 + 占位所有者）的单遍替换器。"""
    items = [(k, v) for k, v in mapping.items() if k and k != v]
    if not items:
        return lambda s: s
    # 按长度倒序避免短前缀先匹配
    items.sort(key=lambda kv: -len(kv[0]))
    pat = re.compile("|".join(re.escape(k) for k, _ in items))
    lut = dict(items)
    return lambda s: pat.sub(lambda m: lut[m.group(0)], s) if s else s


def _remap_int_id(val, turn_id_map: dict[int, int]):
    """按字段改写整数 turn_id / thread_id，保留原类型（int 或数字字符串）。"""
    if isinstance(val, bool) or val is None:
        return val
    if isinstance(val, int):
        return turn_id_map.get(val, val)
    if isinstance(val, str) and val.isdigit():
        old_i = int(val)
        return str(turn_id_map[old_i]) if old_i in turn_id_map else val
    return val


def _remap_turn_json_ints(obj, turn_id_map: dict[int, int], own_new_turn_id: int | None = None):
    """在已解析的 turns.full_json / result_json / anchor_json 中，只按明确字段名改写整数轮次 ID。"""
    if not isinstance(obj, dict):
        return obj
    changed = False
    out = dict(obj)
    if "turn_id" in out:
        new_v = own_new_turn_id if (own_new_turn_id is not None and isinstance(out["turn_id"], int)) else _remap_int_id(out["turn_id"], turn_id_map)
        if new_v != out["turn_id"]:
            out["turn_id"] = new_v
            changed = True
    if "thread_id" in out:
        new_v = _remap_int_id(out["thread_id"], turn_id_map)
        if new_v != out["thread_id"]:
            out["thread_id"] = new_v
            changed = True
    for sub_key in ("anchor", "applied_change", "rule_proposal"):
        sub = out.get(sub_key)
        if isinstance(sub, dict):
            sub_new = dict(sub)
            sub_changed = False
            for fld in ("turn_id", "thread_id"):
                if fld in sub_new:
                    nv = _remap_int_id(sub_new[fld], turn_id_map)
                    if nv != sub_new[fld]:
                        sub_new[fld] = nv
                        sub_changed = True
            if sub_changed:
                out[sub_key] = sub_new
                changed = True
    return out if changed else obj


def _copy_pack_files(base: Path, manifest: dict, tid_map: dict[str, str]) -> list[str]:
    """把数据包里的图纸文件复制到各新任务目录下。
    同一新任务目录内相同内容的文件（如 analysis_v2..v19.json）优先在同目录内硬链接以节省磁盘，
    绝不跨用户或向数据包硬链接。返回新建的新任务 ID 列表（出错时已清理）。"""
    created_tids: list[str] = []
    by_task: dict[str, list[dict]] = {}
    for entry in manifest.get("files") or []:
        by_task.setdefault(entry["task_id"], []).append(entry)

    try:
        for old_tid, new_tid in tid_map.items():
            entries = by_task.get(old_tid)
            if not entries:
                continue
            dst_root = drawing_api._task_dir(new_tid)
            dst_root.mkdir(parents=True, exist_ok=True)
            created_tids.append(new_tid)
            # 在本新任务目录内按 storage_path 复用首个已复制文件（任务内硬链接，失败回退复制）
            local_by_storage: dict[str, Path] = {}
            for entry in entries:
                rel_path = entry["rel_path"]
                storage_rel = entry["storage_path"]
                src_file = _safe_rel_path(base, storage_rel)
                dst_file = _safe_rel_path(dst_root, rel_path)
                if src_file is None or dst_file is None:
                    raise DemoError(500, "demo_pack_invalid", "示例数据包文件路径无效")
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                if storage_rel in local_by_storage:
                    try:
                        os.link(local_by_storage[storage_rel], dst_file)
                    except OSError:
                        shutil.copy2(src_file, dst_file)
                else:
                    shutil.copy2(src_file, dst_file)
                    local_by_storage[storage_rel] = dst_file
        return created_tids
    except Exception:
        for tid in created_tids:
            drawing_api.drop_task_artifacts(tid)
        raise


def _prepare_demo_copy(base: Path, manifest: dict, target_uid: str) -> dict:
    """读取数据包、生成全套新字符串 ID 并提前把图纸文件复制到新任务目录（不持数据库锁）。"""
    data_rel = manifest.get("data_file") or "data.json"
    data_path = _safe_rel_path(base, data_rel)
    if data_path is None or not data_path.is_file():
        raise DemoError(409, "demo_unavailable", "示例数据包不可用")
    payload = json.loads(data_path.read_text(encoding="utf-8"))
    tables = payload.get("tables") or {}
    placeholder = payload.get("owner_placeholder") or OWNER_PLACEHOLDER

    proj_rows = tables.get("projects") or []
    if not proj_rows:
        raise DemoError(500, "demo_pack_invalid", "示例数据包缺少项目数据")

    pid_map = {r["id"]: uuid.uuid4().hex for r in proj_rows}
    sid_map = {r["id"]: uuid.uuid4().hex for r in (tables.get("sessions") or [])}
    tid_map: dict[str, str] = {}
    for r in (tables.get("drawing_tasks") or []):
        tid_map[r["task_id"]] = secrets.token_hex(12)
    for r in (tables.get("drawing_tasks") or []):
        ser = r.get("series_id")
        if ser and ser not in tid_map:
            tid_map[ser] = secrets.token_hex(12)
    for s in (tables.get("sessions") or []):
        ser = s.get("drawing_series_id")
        if ser and ser not in tid_map:
            tid_map[ser] = secrets.token_hex(12)
    rid_map = {r["rule_id"]: f"cr_{uuid.uuid4().hex[:12]}" for r in (tables.get("check_rules") or [])}
    mid_map = {r["id"]: uuid.uuid4().hex for r in (tables.get("memories") or [])}
    cid_map = {r["change_id"]: f"chg_{uuid.uuid4().hex[:12]}" for r in (tables.get("drawing_comment_changes") or [])}

    str_map = {
        placeholder: target_uid,
        **pid_map,
        **sid_map,
        **tid_map,
        **rid_map,
        **mid_map,
        **cid_map,
    }
    created_tids = _copy_pack_files(base, manifest, tid_map)
    return {
        "tables": tables,
        "placeholder": placeholder,
        "pid_map": pid_map,
        "sid_map": sid_map,
        "tid_map": tid_map,
        "rid_map": rid_map,
        "mid_map": mid_map,
        "cid_map": cid_map,
        "replacer": _compile_str_replacer(str_map),
        "created_tids": created_tids,
        "new_project_id": pid_map[proj_rows[0]["id"]],
    }


def _insert_row(c, table: str, cols_in_db: set[str], row: dict) -> int:
    cols = [k for k in row.keys() if k in cols_in_db]
    ph = ",".join("?" for _ in cols)
    cur = c.execute(
        f"INSERT INTO {table}({', '.join(cols)}) VALUES ({ph})",
        tuple(row[k] for k in cols),
    )
    return cur.lastrowid


def _table_cols(c, table: str) -> set[str]:
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}


def _insert_demo_in_conn(c, target_uid: str, prep: dict, now: float | None = None) -> str:
    """在已持 store._lock 的单个 SQLite 事务内写入整份示例项目并重映射全部整数 ID。"""
    drawing_api.ensure_schema(c)
    now = time.time() if now is None else now
    tables = prep["tables"]
    pid_map = prep["pid_map"]
    sid_map = prep["sid_map"]
    tid_map = prep["tid_map"]
    rid_map = prep["rid_map"]
    mid_map = prep["mid_map"]
    cid_map = prep["cid_map"]
    rep = prep["replacer"]

    # 1. projects
    p_cols = _table_cols(c, "projects")
    for r in (tables.get("projects") or []):
        nr = dict(r)
        nr["id"] = pid_map[r["id"]]
        nr["owner"] = target_uid
        nr["deleted"] = 0
        nr["is_demo"] = 1
        nr["created_at"] = now
        nr["updated_at"] = now
        if nr.get("info_json"):
            nr["info_json"] = rep(nr["info_json"])
        _insert_row(c, "projects", p_cols, nr)

    # 2. sessions（保持三个窗口的相对更新时间顺序，并把最大时间压到 <= now）
    s_cols = _table_cols(c, "sessions")
    sess_rows = tables.get("sessions") or []
    max_sess_ts = max((float(s.get("updated_at") or 0) for s in sess_rows), default=0.0)
    ts_shift = (now - max_sess_ts) if max_sess_ts > now else 0.0
    sess_display_titles: dict[str, str] = {}
    for r in sess_rows:
        nr = dict(r)
        new_sid = sid_map[r["id"]]
        nr["id"] = new_sid
        nr["invite_code"] = target_uid
        nr["project_id"] = pid_map.get(r.get("project_id")) if r.get("project_id") else None
        if r.get("drawing_series_id"):
            nr["drawing_series_id"] = tid_map.get(r["drawing_series_id"], r["drawing_series_id"])
        if ts_shift:
            if nr.get("created_at") is not None:
                nr["created_at"] = float(nr["created_at"]) + ts_shift
            if nr.get("updated_at") is not None:
                nr["updated_at"] = float(nr["updated_at"]) + ts_shift
        for jcol in ("project_json", "state_json"):
            if nr.get(jcol):
                nr[jcol] = rep(nr[jcol])
        _insert_row(c, "sessions", s_cols, nr)
        sess_display_titles[new_sid] = nr.get("custom_title") or nr.get("title") or ""

    # 3. turns（按原 id 升序插入，记录 old_turn_id -> new_turn_id；全表插完后再二遍修补 JSON 内整数轮次 ID）
    t_cols = _table_cols(c, "turns")
    turn_id_map: dict[int, int] = {}
    inserted_turns: list[tuple[int, dict]] = []
    for r in sorted(tables.get("turns") or [], key=lambda x: int(x["id"])):
        old_tid_int = int(r["id"])
        nr = {k: v for k, v in r.items() if k != "id"}
        nr["session_id"] = sid_map[r["session_id"]]
        nr["invite_code"] = target_uid
        nr["seq"] = 0
        nr["is_demo"] = 1
        if r.get("drawing_task_id"):
            nr["drawing_task_id"] = tid_map.get(r["drawing_task_id"], r["drawing_task_id"])
        for jcol in ("tools_json", "citations_json", "stages_json", "project_json", "result_json", "full_json", "anchor_json"):
            if nr.get(jcol):
                nr[jcol] = rep(nr[jcol])
        new_tid_int = _insert_row(c, "turns", t_cols, nr)
        turn_id_map[old_tid_int] = new_tid_int
        inserted_turns.append((new_tid_int, nr))

    # 二遍修补 turns 的 anchor_json / full_json / result_json 中的整数 turn_id / thread_id
    for new_tid_int, nr in inserted_turns:
        updates = {}
        for jcol in ("anchor_json", "full_json", "result_json"):
            raw = nr.get(jcol)
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            fixed = _remap_turn_json_ints(parsed, turn_id_map, own_new_turn_id=(new_tid_int if jcol == "full_json" else None))
            if fixed is not parsed:
                updates[jcol] = json.dumps(fixed, ensure_ascii=False)
        if updates:
            set_sql = ", ".join(f"{k}=?" for k in updates)
            c.execute(f"UPDATE turns SET {set_sql} WHERE id=?", (*updates.values(), new_tid_int))

    # 4. resolutions
    if tables.get("resolutions"):
        res_cols = _table_cols(c, "resolutions")
        for r in tables["resolutions"]:
            nr = {k: v for k, v in r.items() if k != "id"}
            nr["session_id"] = sid_map[r["session_id"]]
            _insert_row(c, "resolutions", res_cols, nr)

    # 5. drawing_tasks
    dt_cols = _table_cols(c, "drawing_tasks")
    for r in (tables.get("drawing_tasks") or []):
        nr = dict(r)
        nr["task_id"] = tid_map[r["task_id"]]
        nr["code"] = target_uid
        nr["series_id"] = tid_map.get(r.get("series_id"), nr["task_id"]) if r.get("series_id") else nr["task_id"]
        if r.get("parent_task_id"):
            nr["parent_task_id"] = tid_map.get(r["parent_task_id"], r["parent_task_id"])
        if r.get("converted_from"):
            nr["converted_from"] = tid_map.get(r["converted_from"], r["converted_from"])
        nr["purged"] = 0
        nr["files_purged"] = 0
        nr["is_demo"] = 1
        for jcol in ("premise_json", "summary_json", "result_json", "item_counts_json", "feedback_counts_json",
                     "digest_json", "confirm_json", "confirm_meta_json", "carried_json"):
            if nr.get(jcol):
                nr[jcol] = rep(nr[jcol])
        _insert_row(c, "drawing_tasks", dt_cols, nr)

    # 6. drawing_versions
    dv_cols = _table_cols(c, "drawing_versions")
    for r in (tables.get("drawing_versions") or []):
        nr = dict(r)
        nr["task_id"] = tid_map[r["task_id"]]
        if nr.get("actor"):
            nr["actor"] = target_uid
        for jcol in ("corrections_json", "changes_json", "summary_json", "result_json", "project_info_json"):
            if nr.get(jcol):
                nr[jcol] = rep(nr[jcol])
        _insert_row(c, "drawing_versions", dv_cols, nr)

    # 7. drawing_item_feedback
    fb_cols = _table_cols(c, "drawing_item_feedback")
    for r in (tables.get("drawing_item_feedback") or []):
        nr = {k: v for k, v in r.items() if k != "id"}
        nr["task_id"] = tid_map[r["task_id"]]
        if nr.get("proposal_json"):
            raw = rep(nr["proposal_json"])
            try:
                parsed = json.loads(raw)
                fixed = _remap_turn_json_ints(parsed, turn_id_map)
                nr["proposal_json"] = json.dumps(fixed, ensure_ascii=False)
            except ValueError:
                nr["proposal_json"] = raw
        _insert_row(c, "drawing_item_feedback", fb_cols, nr)

    # 8. drawing_comment_changes
    dcc_cols = _table_cols(c, "drawing_comment_changes")
    for r in (tables.get("drawing_comment_changes") or []):
        nr = dict(r)
        nr["change_id"] = cid_map[r["change_id"]]
        nr["task_id"] = tid_map[r["task_id"]]
        if r.get("session_id"):
            nr["session_id"] = sid_map.get(r["session_id"], r["session_id"])
        if r.get("thread_id") is not None:
            nr["thread_id"] = _remap_int_id(r["thread_id"], turn_id_map)
        if r.get("turn_id") is not None:
            nr["turn_id"] = _remap_int_id(r["turn_id"], turn_id_map)
        if nr.get("actor"):
            nr["actor"] = target_uid
        if nr.get("undone_by"):
            nr["undone_by"] = target_uid
        for jcol in ("actions_json", "items_json", "created_rules_json", "prev_confirm_json",
                     "new_confirm_json", "prev_feedbacks_json", "new_feedbacks_json"):
            if nr.get(jcol):
                nr[jcol] = rep(nr[jcol])
        _insert_row(c, "drawing_comment_changes", dcc_cols, nr)

    # 9. check_rules
    cr_cols = _table_cols(c, "check_rules")
    for r in (tables.get("check_rules") or []):
        nr = dict(r)
        nr["rule_id"] = rid_map[r["rule_id"]]
        nr["code"] = target_uid
        nr["project_id"] = pid_map.get(r.get("project_id")) if r.get("project_id") else None
        if r.get("source_series_id"):
            nr["source_series_id"] = tid_map.get(r["source_series_id"], r["source_series_id"])
        for jcol in ("conditions_json", "source_json"):
            if nr.get(jcol):
                raw = rep(nr[jcol])
                try:
                    parsed = json.loads(raw)
                    fixed = _remap_turn_json_ints(parsed, turn_id_map)
                    nr[jcol] = json.dumps(fixed, ensure_ascii=False)
                except ValueError:
                    nr[jcol] = raw
        _insert_row(c, "check_rules", cr_cols, nr)

    # 10. check_rule_exclusions
    if tables.get("check_rule_exclusions"):
        ce_cols = _table_cols(c, "check_rule_exclusions")
        for r in tables["check_rule_exclusions"]:
            nr = {k: v for k, v in r.items() if k != "id"}
            nr["rule_id"] = rid_map.get(r["rule_id"], r["rule_id"])
            nr["code"] = target_uid
            nr["series_id"] = tid_map.get(r["series_id"], r["series_id"])
            _insert_row(c, "check_rule_exclusions", ce_cols, nr)

    # 11. proposal_dismissals
    if tables.get("proposal_dismissals"):
        pd_cols = _table_cols(c, "proposal_dismissals")
        for r in tables["proposal_dismissals"]:
            nr = dict(r)
            nr["turn_id"] = _remap_int_id(r["turn_id"], turn_id_map)
            nr["series_id"] = tid_map.get(r["series_id"], r["series_id"])
            nr["code"] = target_uid
            _insert_row(c, "proposal_dismissals", pd_cols, nr)

    # 12. memories（保留 forgotten_at，改写 session_id 与 source_json 里的 turn_id / session_id / window_title）
    m_cols = _table_cols(c, "memories")
    for r in (tables.get("memories") or []):
        nr = dict(r)
        nr["id"] = mid_map[r["id"]]
        nr["owner"] = target_uid
        nr["project_id"] = pid_map.get(r.get("project_id")) if r.get("project_id") else None
        if r.get("session_id"):
            nr["session_id"] = sid_map.get(r["session_id"], r["session_id"])
        if nr.get("source_json"):
            raw = rep(nr["source_json"])
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed = _remap_turn_json_ints(parsed, turn_id_map)
                    src_sid = parsed.get("session_id")
                    if src_sid and sess_display_titles.get(src_sid):
                        parsed = {**parsed, "window_title": sess_display_titles[src_sid]}
                    nr["source_json"] = json.dumps(parsed, ensure_ascii=False)
                else:
                    nr["source_json"] = raw
            except ValueError:
                nr["source_json"] = raw
        _insert_row(c, "memories", m_cols, nr)

    return prep["new_project_id"]


def ensure_seeded(uid: str) -> str | None:
    """在线模式下确保 uid 生成过一次示例项目（幂等、并发只生成一份）。
    无示例数据包或校验不通过、或本地模式、或账号已生成过时直接返回 None。"""
    if not uid or mode.is_local():
        return None
    base = pack_dir()
    ok, _, manifest = validate_pack(base)
    if not ok or manifest is None:
        return None

    with _uid_lock(uid):
        with store._lock, store._conn() as c:
            row = c.execute("SELECT COALESCE(demo_seeded, 0) AS seeded FROM users WHERE uid=?", (uid,)).fetchone()
            if not row or row["seeded"]:
                return None
        prep = None
        try:
            prep = _prepare_demo_copy(base, manifest, uid)
            with store._lock, store._conn() as c:
                row = c.execute("SELECT COALESCE(demo_seeded, 0) AS seeded FROM users WHERE uid=?", (uid,)).fetchone()
                if not row or row["seeded"]:
                    # 并发已生成，清理刚刚复制的目录
                    for tid in prep["created_tids"]:
                        drawing_api.drop_task_artifacts(tid)
                    return None
                new_pid = _insert_demo_in_conn(c, uid, prep)
                c.execute("UPDATE users SET demo_seeded=1 WHERE uid=?", (uid,))
                return new_pid
        except Exception as e:
            if prep is not None:
                for tid in prep.get("created_tids") or ():
                    drawing_api.drop_task_artifacts(tid)
            print(f"[demo] 为账号 {uid} 生成示例项目失败：{e}", flush=True)
            return None


def reset_demo_project(project_id: str, uid: str, *, confirm: bool = False) -> str:
    """重置当前用户的示例项目：复用 delete_project 清除逻辑后重新生成。
    先准备好新图纸文件，再在单个 SQLite 事务内完成旧项目清理与新示例写入，提交后再删除旧图纸目录。"""
    if mode.is_local():
        raise DemoError(404, "not_available", "本地单用户模式没有示例项目")

    with _uid_lock(uid):
        # 先核对归属与示例标记（非自己的或非示例项目一律 404 not_found）
        with store._lock, store._conn() as c:
            prow = c.execute(
                "SELECT id, owner, COALESCE(is_demo, 0) AS is_demo FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
                (project_id,),
            ).fetchone()
            if not prow or prow["owner"] != uid or not prow["is_demo"]:
                raise DemoError(404, "not_found", "示例项目不存在")
            if not confirm:
                raise DemoError(400, "confirm_required", "请先确认重置示例项目")
            # 提前校验是否有图纸在排队或检查中，避免白复制文件
            srows = c.execute(
                "SELECT DISTINCT drawing_series_id FROM sessions "
                "WHERE project_id=? AND COALESCE(kind, 'qa')='drawing' AND COALESCE(deleted, 0)=0 "
                "AND COALESCE(drawing_series_id, '') != ''",
                (project_id,),
            ).fetchall()
            for sr in srows:
                running = c.execute(
                    "SELECT 1 FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? AND status IN ('queued','running') LIMIT 1",
                    (sr["drawing_series_id"],),
                ).fetchone()
                if running:
                    raise DemoError(409, "drawing_running", "这个示例项目里还有图纸在检查中，请等检查结束后再重置。")

        base = pack_dir()
        ok, _, manifest = validate_pack(base)
        if not ok or manifest is None:
            raise DemoError(409, "demo_unavailable", "服务器未配置可用的示例数据包，暂时无法重置")

        prep = _prepare_demo_copy(base, manifest, uid)
        old_purged_task_ids: list[str] = []
        try:
            with store._lock, store._conn() as c:
                prow = c.execute(
                    "SELECT id, owner, COALESCE(is_demo, 0) AS is_demo FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
                    (project_id,),
                ).fetchone()
                if not prow or prow["owner"] != uid or not prow["is_demo"]:
                    raise DemoError(404, "not_found", "示例项目不存在")
                del_res = projects._delete_project_in_conn(c, project_id, uid)
                if del_res is None:
                    raise DemoError(404, "not_found", "示例项目不存在")
                _, _, old_purged_task_ids = del_res
                new_pid = _insert_demo_in_conn(c, uid, prep)
                c.execute("UPDATE users SET demo_seeded=1 WHERE uid=?", (uid,))
        except Exception:
            for tid in prep["created_tids"]:
                drawing_api.drop_task_artifacts(tid)
            raise

        for tid in old_purged_task_ids:
            drawing_api.drop_task_artifacts(tid)
        return new_pid
