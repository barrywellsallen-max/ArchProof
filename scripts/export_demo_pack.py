# -*- coding: utf-8 -*-
"""示例数据包导出脚本（仅使用 Python 标准库）。

用法：
  python scripts/export_demo_pack.py --db <源库> --uploads <源 drawing_uploads 目录> --project <源项目 id> --out <输出目录>

要点：
- 源数据库以只读方式打开（mode=ro），绝不修改源库与源图纸目录；
- 输出目录必须位于代码仓库外，内含 manifest.json、data.json 与 files/；
- 所有用户编号统一替换为占位所有者 __DEMO_OWNER__，不导出 project_members、project_events、
  feedback、cancelled_turns 与用量表；
- 相同内容的图纸文件（如未重建版本的 analysis_v*.json）按 SHA-256 在包内去重存储，
  导入时恢复全部版本文件；
- 导出完成后执行自检：若数据中仍出现源库的任何用户编号或用户名，立即报错退出。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent.parent
PACK_FORMAT_VERSION = 1
OWNER_PLACEHOLDER = "__DEMO_OWNER__"
DEMO_PROJECT_NAME = "示例项目"
DEMO_PROJECT_DESC = "系统自动生成的示例，可随意试用；点「重置示例」可恢复初始状态。"
DEMO_DRAWING_CUSTOM_TITLE = "测试图纸"

SKIP_FILE_NAMES = {"progress.txt", ".DS_Store", "Thumbs.db"}
SKIP_DIR_NAMES = {"exports", "figures", "__pycache__"}
SKIP_SUFFIXES = (".tmp", ".bak")

# 按表列出需替换的直接用户列
USER_COLUMNS = {
    "projects": ("owner",),
    "sessions": ("invite_code",),
    "turns": ("invite_code",),
    "drawing_tasks": ("code",),
    "drawing_versions": ("actor",),
    "drawing_comment_changes": ("actor", "undone_by"),
    "check_rules": ("code",),
    "check_rule_exclusions": ("code",),
    "proposal_dismissals": ("code",),
    "memories": ("owner",),
}

# 需解析 JSON 并递归替换用户编号的列
JSON_COLUMNS = {
    "projects": ("info_json",),
    "sessions": ("project_json", "state_json"),
    "turns": ("tools_json", "citations_json", "stages_json", "project_json", "result_json", "full_json", "anchor_json"),
    "drawing_tasks": ("premise_json", "summary_json", "result_json", "item_counts_json", "feedback_counts_json", "digest_json", "confirm_json", "confirm_meta_json", "carried_json"),
    "drawing_versions": ("corrections_json", "changes_json", "summary_json", "result_json", "project_info_json"),
    "drawing_item_feedback": ("proposal_json",),
    "drawing_comment_changes": ("actions_json", "items_json", "created_rules_json", "prev_confirm_json", "new_confirm_json", "prev_feedbacks_json", "new_feedbacks_json"),
    "check_rules": ("conditions_json", "source_json"),
    "memories": ("source_json",),
}


def validate_out(root: Path, out: Path) -> None:
    """拒绝将输出目录放在仓库内部、仓库祖先、系统根目录或符号链接中。"""
    if out.is_symlink() or (hasattr(out, "is_junction") and out.is_junction()):
        raise ValueError("输出目录不能是符号链接或目录联接")
    r_root = root.resolve()
    r_out = out.resolve()
    if r_out == Path(r_out.anchor):
        raise ValueError("输出目录不能是磁盘根目录")
    if r_out.is_relative_to(r_root) or r_root.is_relative_to(r_out):
        raise ValueError("输出目录必须在代码仓库外，且不能是仓库的祖先目录")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _replace_uids_in_obj(obj, uid_set: set[str]):
    """在已解析的 JSON 结构中，把等于源用户编号的字符串值替换为占位所有者。"""
    if isinstance(obj, dict):
        return {k: _replace_uids_in_obj(v, uid_set) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace_uids_in_obj(v, uid_set) for v in obj]
    if isinstance(obj, str) and obj in uid_set:
        return OWNER_PLACEHOLDER
    return obj


def _anonymize_row(table: str, row: dict, uid_set: set[str]) -> dict:
    out = dict(row)
    for col in USER_COLUMNS.get(table, ()):
        if col in out and out[col]:
            if out[col] in uid_set or col != "undone_by":
                out[col] = OWNER_PLACEHOLDER
    for col in JSON_COLUMNS.get(table, ()):
        val = out.get(col)
        if not val or not isinstance(val, str):
            continue
        if not any(u in val for u in uid_set):
            continue
        try:
            parsed = json.loads(val)
        except ValueError:
            continue
        replaced = _replace_uids_in_obj(parsed, uid_set)
        out[col] = json.dumps(replaced, ensure_ascii=False)
    return out


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise ValueError(f"源数据库不存在：{db_path}")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    c = sqlite3.connect(uri, uri=True)
    c.row_factory = sqlite3.Row
    return c


def _has_table(c: sqlite3.Connection, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _table_rows(c: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    return [dict(r) for r in c.execute(sql, params).fetchall()]


def export_demo_pack(
    db_path: Path,
    uploads_dir: Path,
    project_id: str,
    out_dir: Path,
    *,
    force: bool = False,
    extra_forbidden: list[str] | None = None,
    repo_root: Path = ROOT,
) -> dict:
    """从只读源库与图纸目录导出示例数据包，返回 manifest 字典。"""
    validate_out(repo_root, out_dir)
    if not uploads_dir.is_dir():
        raise ValueError(f"源图纸目录不存在：{uploads_dir}")
    if out_dir.exists():
        if not force:
            raise ValueError(f"输出目录已存在（如需覆盖请加 --force）：{out_dir}")

    c = _open_readonly(db_path)
    try:
        proj_rows = _table_rows(c, "SELECT * FROM projects WHERE id=?", (project_id,))
        if not proj_rows:
            raise ValueError(f"源库中找不到项目：{project_id}")
        proj = proj_rows[0]

        # 收集源库中的全部用户编号与用户名（用于匿名化与导出后自检）
        source_uids: set[str] = set()
        source_usernames: set[str] = set()
        if _has_table(c, "users"):
            for r in c.execute("SELECT uid, username FROM users").fetchall():
                if r["uid"]:
                    source_uids.add(str(r["uid"]))
                if r["username"]:
                    source_usernames.add(str(r["username"]))
        if _has_table(c, "invites"):
            for r in c.execute("SELECT uid FROM invites WHERE COALESCE(uid, '') != ''").fetchall():
                source_uids.add(str(r["uid"]))
        if proj.get("owner"):
            source_uids.add(str(proj["owner"]))

        sessions = _table_rows(
            c,
            "SELECT * FROM sessions WHERE project_id=? ORDER BY created_at, id",
            (project_id,),
        )
        sids = [s["id"] for s in sessions]
        series_ids = sorted({s["drawing_series_id"] for s in sessions if s.get("drawing_series_id")})

        turns: list[dict] = []
        resolutions: list[dict] = []
        if sids:
            ph_s = ",".join("?" for _ in sids)
            turns = _table_rows(c, f"SELECT * FROM turns WHERE session_id IN ({ph_s}) ORDER BY id", sids)
            if _has_table(c, "resolutions"):
                resolutions = _table_rows(c, f"SELECT * FROM resolutions WHERE session_id IN ({ph_s}) ORDER BY id", sids)

        drawing_tasks: list[dict] = []
        drawing_versions: list[dict] = []
        drawing_item_feedback: list[dict] = []
        drawing_comment_changes: list[dict] = []
        if series_ids and _has_table(c, "drawing_tasks"):
            ph_ser = ",".join("?" for _ in series_ids)
            drawing_tasks = _table_rows(
                c,
                f"SELECT * FROM drawing_tasks WHERE COALESCE(series_id, task_id) IN ({ph_ser}) ORDER BY revision, created_at, task_id",
                series_ids,
            )
            dt_ids = [d["task_id"] for d in drawing_tasks]
            if dt_ids:
                ph_dt = ",".join("?" for _ in dt_ids)
                if _has_table(c, "drawing_versions"):
                    drawing_versions = _table_rows(
                        c,
                        f"SELECT * FROM drawing_versions WHERE task_id IN ({ph_dt}) ORDER BY task_id, version",
                        dt_ids,
                    )
                if _has_table(c, "drawing_item_feedback"):
                    drawing_item_feedback = _table_rows(
                        c,
                        f"SELECT * FROM drawing_item_feedback WHERE task_id IN ({ph_dt}) ORDER BY id",
                        dt_ids,
                    )
                if _has_table(c, "drawing_comment_changes"):
                    drawing_comment_changes = _table_rows(
                        c,
                        f"SELECT * FROM drawing_comment_changes WHERE task_id IN ({ph_dt}) ORDER BY created_at, change_id",
                        dt_ids,
                    )

        check_rules_rows: list[dict] = []
        check_rule_exclusions: list[dict] = []
        proposal_dismissals: list[dict] = []
        if _has_table(c, "check_rules"):
            if series_ids:
                ph_ser = ",".join("?" for _ in series_ids)
                check_rules_rows = _table_rows(
                    c,
                    f"SELECT * FROM check_rules WHERE project_id=? OR source_series_id IN ({ph_ser}) ORDER BY created_at, rule_id",
                    [project_id] + series_ids,
                )
            else:
                check_rules_rows = _table_rows(
                    c,
                    "SELECT * FROM check_rules WHERE project_id=? ORDER BY created_at, rule_id",
                    (project_id,),
                )
        rule_ids = [r["rule_id"] for r in check_rules_rows]
        if _has_table(c, "check_rule_exclusions"):
            conds, params = [], []
            if rule_ids:
                conds.append(f"rule_id IN ({','.join('?' for _ in rule_ids)})")
                params.extend(rule_ids)
            if series_ids:
                conds.append(f"series_id IN ({','.join('?' for _ in series_ids)})")
                params.extend(series_ids)
            if conds:
                check_rule_exclusions = _table_rows(
                    c,
                    f"SELECT * FROM check_rule_exclusions WHERE {' OR '.join(conds)} ORDER BY id",
                    params,
                )
        if series_ids and _has_table(c, "proposal_dismissals"):
            ph_ser = ",".join("?" for _ in series_ids)
            proposal_dismissals = _table_rows(
                c,
                f"SELECT * FROM proposal_dismissals WHERE series_id IN ({ph_ser}) ORDER BY turn_id",
                series_ids,
            )

        memories: list[dict] = []
        if _has_table(c, "memories"):
            if sids:
                ph_s = ",".join("?" for _ in sids)
                memories = _table_rows(
                    c,
                    f"SELECT * FROM memories WHERE project_id=? OR session_id IN ({ph_s}) ORDER BY created_at, id",
                    [project_id] + sids,
                )
            else:
                memories = _table_rows(
                    c,
                    "SELECT * FROM memories WHERE project_id=? ORDER BY created_at, id",
                    (project_id,),
                )
    finally:
        c.close()

    # 补充导出行里出现的全部用户编号（即便该用户在源库中已被删）
    raw_tables = {
        "projects": [proj],
        "sessions": sessions,
        "turns": turns,
        "resolutions": resolutions,
        "drawing_tasks": drawing_tasks,
        "drawing_versions": drawing_versions,
        "drawing_item_feedback": drawing_item_feedback,
        "drawing_comment_changes": drawing_comment_changes,
        "check_rules": check_rules_rows,
        "check_rule_exclusions": check_rule_exclusions,
        "proposal_dismissals": proposal_dismissals,
        "memories": memories,
    }
    for tbl, cols in USER_COLUMNS.items():
        for row in raw_tables[tbl]:
            for col in cols:
                val = row.get(col)
                if val:
                    source_uids.add(str(val))

    # 匿名化 + 按方案 2.1 设置示例项目名、说明、图纸窗口自定义标题
    clean_tables: dict[str, list[dict]] = {}
    for tbl, rows in raw_tables.items():
        clean_tables[tbl] = [_anonymize_row(tbl, r, source_uids) for r in rows]

    clean_proj = clean_tables["projects"][0]
    clean_proj["name"] = DEMO_PROJECT_NAME
    clean_proj["description"] = DEMO_PROJECT_DESC
    clean_proj["deleted"] = 0
    clean_proj["is_demo"] = 1

    for s in clean_tables["sessions"]:
        if (s.get("kind") or "qa") == "drawing":
            s["custom_title"] = DEMO_DRAWING_CUSTOM_TITLE
        else:
            s.setdefault("custom_title", None)

    # 先写入临时目录，自检全部通过后再原子替换目标目录
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = out_dir.parent / f".{out_dir.name}.export_tmp_{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    try:
        # 导出图纸文件（按 SHA-256 在包内去重）
        files_manifest: list[dict] = []
        storage_by_sha: dict[str, str] = {}
        storage_files: dict[str, str] = {}
        unique_bytes = 0
        logical_bytes = 0

        for dt in drawing_tasks:
            tid = dt["task_id"]
            src_task_dir = uploads_dir / tid
            if not src_task_dir.is_dir():
                raise ValueError(f"缺少图纸任务目录：{src_task_dir}")
            for dirpath, dirnames, filenames in os.walk(src_task_dir, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not (Path(dirpath) / d).is_symlink())
                rel_dir = Path(dirpath).relative_to(src_task_dir)
                for fname in sorted(filenames):
                    if fname in SKIP_FILE_NAMES or fname.lower().endswith(SKIP_SUFFIXES):
                        continue
                    src_file = Path(dirpath) / fname
                    if src_file.is_symlink():
                        continue
                    rel_posix = fname if rel_dir == Path(".") else (rel_dir / fname).as_posix()
                    digest = _sha256_file(src_file)
                    size = src_file.stat().st_size
                    logical_bytes += size
                    if digest in storage_by_sha:
                        storage_path = storage_by_sha[digest]
                    else:
                        storage_path = f"files/{tid}/{rel_posix}"
                        dst_file = stage_dir / storage_path
                        dst_file.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_file, dst_file)
                        storage_by_sha[digest] = storage_path
                        storage_files[storage_path] = digest
                        unique_bytes += size
                    files_manifest.append({
                        "task_id": tid,
                        "rel_path": rel_posix,
                        "storage_path": storage_path,
                        "sha256": digest,
                        "size": size,
                    })

        data_payload = {
            "format_version": PACK_FORMAT_VERSION,
            "owner_placeholder": OWNER_PLACEHOLDER,
            "source_project_id": project_id,
            "tables": clean_tables,
        }
        data_text = json.dumps(data_payload, ensure_ascii=False)
        data_file = stage_dir / "data.json"
        data_file.write_text(data_text, encoding="utf-8")
        data_sha256 = _sha256_file(data_file)

        manifest = {
            "format_version": PACK_FORMAT_VERSION,
            "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source_project_id": project_id,
            "owner_placeholder": OWNER_PLACEHOLDER,
            "table_counts": {tbl: len(rows) for tbl, rows in clean_tables.items()},
            "data_file": "data.json",
            "data_sha256": data_sha256,
            "files": files_manifest,
            "storage_files": storage_files,
            "stats": {
                "unique_file_bytes": unique_bytes,
                "logical_file_bytes": logical_bytes,
                "data_bytes": data_file.stat().st_size,
            },
        }
        manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        (stage_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")

        # 导出后自检：数据与清单及 JSON 图纸文件中不得残留任何源用户编号或用户名
        forbidden_tokens = sorted(
            {tok for tok in (source_uids | source_usernames | set(extra_forbidden or ())) if tok}
        )
        _selfcheck_no_leaks(stage_dir, data_text, manifest_text, forbidden_tokens)

        if out_dir.exists():
            shutil.rmtree(out_dir)
        shutil.move(str(stage_dir), str(out_dir))
        return manifest
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def _selfcheck_no_leaks(pack_dir: Path, data_text: str, manifest_text: str, forbidden: list[str]) -> None:
    """检查导出的 data.json、manifest.json 与 files/ 下的文本文件，若残留源用户编号或用户名则报错。"""
    hits: list[str] = []
    for tok in forbidden:
        if tok in data_text:
            hits.append(f"data.json 残留敏感标识：{tok}")
        if tok in manifest_text:
            hits.append(f"manifest.json 残留敏感标识：{tok}")
    files_root = pack_dir / "files"
    if files_root.is_dir():
        for p in sorted(files_root.rglob("*")):
            if not p.is_file():
                continue
            if p.suffix.lower() in (".json", ".txt", ".svg", ".md"):
                txt = p.read_text(encoding="utf-8", errors="ignore")
                for tok in forbidden:
                    if tok in txt:
                        hits.append(f"{p.relative_to(pack_dir).as_posix()} 残留敏感标识：{tok}")
    if hits:
        raise ValueError("导出自检失败：\n" + "\n".join(hits))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出建筑 Agent 示例数据包（只读源库，自动匿名化与自检）")
    parser.add_argument("--db", required=True, type=Path, help="源数据库路径（只读打开）")
    parser.add_argument("--uploads", required=True, type=Path, help="源 drawing_uploads 目录")
    parser.add_argument("--project", required=True, help="源项目 id")
    parser.add_argument("--out", required=True, type=Path, help="输出目录（必须位于代码仓库外）")
    parser.add_argument("--force", action="store_true", help="目标输出目录已存在时覆盖")
    parser.add_argument("--forbid", action="append", default=[], help="额外检查不得出现的敏感字符串（可重复指定）")
    args = parser.parse_args(argv)
    try:
        manifest = export_demo_pack(
            db_path=args.db.expanduser(),
            uploads_dir=args.uploads.expanduser(),
            project_id=args.project.strip(),
            out_dir=args.out.expanduser(),
            force=args.force,
            extra_forbidden=args.forbid,
        )
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1

    st = manifest["stats"]
    print(f"示例数据包已导出：{args.out}")
    print(f"表行数：{json.dumps(manifest['table_counts'], ensure_ascii=False)}")
    print(
        f"文件数：{len(manifest['files'])}（去重存储 {len(manifest['storage_files'])} 份，"
        f"存储占用 {st['unique_file_bytes'] / (1024 * 1024):.2f} MB，"
        f"逻辑总大小 {st['logical_file_bytes'] / (1024 * 1024):.2f} MB，"
        f"data.json {st['data_bytes'] / (1024 * 1024):.2f} MB）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
