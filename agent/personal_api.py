# -*- coding: utf-8 -*-
"""个人规范库接口（阶段一：上传、后台加工、待确认、查看、修改信息、确认可用）。字段说明见 docs/个人规范库接口说明.md。

- GET    /api/library/info                      限制、上传前须勾选的说明、状态文字、本人已用本数
- POST   /api/library/upload                    multipart：file（PDF）、agree（须为 true），返回文件记录（后台加工）
- GET    /api/library/docs                      本人的文件列表（按上传时间倒序）
- GET    /api/library/docs/{doc_id}             状态、进度、规范信息、与官方库关系与提示、待确认内容（目录、条文数、疑似异常页、条文预览）
- GET    /api/library/docs/{doc_id}/clauses     条文浏览（?offset&limit，或 ?clause_id= 取一条）
- GET    /api/library/docs/{doc_id}/figures/{name}  条文截图（PNG）
- PATCH  /api/library/docs/{doc_id}             修改规范信息（名称、编号、实施日期）；重新比对官方库，按需重建索引
- POST   /api/library/docs/{doc_id}/confirm     待确认 → 可用（之后才进入检索，检索在阶段二接入）
- POST   /api/library/docs/{doc_id}/retry       失败的文件重新处理（已识别的页不重复调用模型）
- POST   /api/library/docs/{doc_id}/pages/{page}/reocr  重新识别这一页（补识别模型，每文件有上限，不计每日额度）

要点：
- 个人库只对上传者本人可见：所有查询都经 _doc(doc_id, owner)，按所有者（用户编号）过滤，不是本人的文件一律按"不存在"处理（404）；
- 加工是后台任务（状态存 personal_docs 表）：PERSONAL_LIB_WORKERS 个线程（默认 1），与问答的并发闸门互不相干；
  服务重启后，排队中与处理中的文件重新排队，从断点继续（每页结果缓存在文件目录，见 retrieval/personal/pipeline.py）；
- 限制（.env 可配置）：每个邀请码最多 PERSONAL_LIB_MAX_DOCS 本（默认 10，处理失败的不计）、单个文件 PERSONAL_LIB_MAX_MB（50）MB、
  单本 PERSONAL_LIB_MAX_PAGES（300）页；只接受 PDF；
- 文件存放在 PERSONAL_LIB_DIR/<用户编号>/<文件 id>/（部署时为挂载目录 /data/user_library），不进代码仓库与镜像；
- 与官方库同一规范同一年版的文件不建索引，状态"已收录于官方库"（第 4 节）；
- 记录每个文件消耗的 OCR 页数与模型调用量（usage），本次不限额。
"""
import json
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
from fastapi.responses import FileResponse, JSONResponse

from retrieval import config as rconfig
from retrieval.personal import extract, index, pipeline
from retrieval.personal import meta as M

from . import auth, events, members, mode, store

router = APIRouter(prefix="/api/library")

AGREEMENT = "文件仅供你本人检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。"
STATUS_LABELS = {"queued": "排队中", "processing": "处理中", "pending_confirm": "待确认", "ready": "可用", "failed": "失败",
                 "in_official": "已收录于官方库"}
ACTIVE = ("queued", "processing")
MAX_ATTEMPTS = 3            # 同一文件连续中断（服务重启）超过这么多次即判失败，避免反复重跑
PREVIEW_N = 5

models_factory = extract.Models        # 测试替换为替身


def _env_int(name, default):
    try:
        return int(os.environ.get(name) or rconfig.load_env().get(name) or default)
    except (TypeError, ValueError):
        return default


def max_docs():
    return _env_int("PERSONAL_LIB_MAX_DOCS", 10)


def max_mb():
    return _env_int("PERSONAL_LIB_MAX_MB", 50)


def max_pages():
    return _env_int("PERSONAL_LIB_MAX_PAGES", 300)


def reocr_limit():
    """每份文件"重新识别这一页"的次数上限（11/06；用补识别模型，不计入每日额度）。"""
    return _env_int("PERSONAL_LIB_REOCR_LIMIT", 10)


def lib_root():
    d = os.environ.get("PERSONAL_LIB_DIR") or rconfig.load_env().get("PERSONAL_LIB_DIR") or \
        str(rconfig.ROOT / "agent_data" / "user_library")
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def doc_dir(owner, doc_id):
    if not re.fullmatch(r"U[0-9]+", owner or "") or not re.fullmatch(r"[0-9a-f]{12}", doc_id or ""):
        raise ValueError("用户编号或文件 id 不合法")
    return lib_root() / owner / doc_id


def prefix_of(doc_id):
    """记录 ID 前缀：P + 文件 id（官方库为 D01–D12，不会冲突）。"""
    return "P" + doc_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS personal_docs (
  doc_id TEXT PRIMARY KEY, owner TEXT, invite_code TEXT, file_name TEXT, size INTEGER, pages INTEGER,
  status TEXT, stage TEXT, job TEXT DEFAULT 'process', return_status TEXT, pages_done INTEGER DEFAULT 0,
  created_at REAL, started_at REAL, finished_at REAL, error TEXT, attempts INTEGER DEFAULT 0,
  meta_guess_json TEXT, meta_json TEXT, relation_json TEXT, clause_count INTEGER DEFAULT 0, suspect_count INTEGER DEFAULT 0,
  usage_json TEXT, ocr_pages INTEGER DEFAULT 0, index_json TEXT, agreed_at REAL, confirmed_at REAL, deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_personal_docs_owner ON personal_docs(owner, deleted, status);
CREATE TABLE IF NOT EXISTS personal_doc_shares (
  doc_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  owner TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (doc_id, project_id)
);
CREATE INDEX IF NOT EXISTS idx_personal_doc_shares_project ON personal_doc_shares(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_personal_doc_shares_owner ON personal_doc_shares(owner, project_id);
"""


def ensure_schema(c):
    """建表与旧库补列（幂等；管理后台统计前也会调用）。"""
    c.executescript(SCHEMA)
    if "deleted_at" not in {r[1] for r in c.execute("PRAGMA table_info(personal_docs)")}:
        c.execute("ALTER TABLE personal_docs ADD COLUMN deleted_at REAL")


def init():
    """建表；进程重启前未完成的文件重新排队（不立即启动线程，由 resume() 在启动时提交）。"""
    store.init()
    with store._lock, store._conn() as c:
        ensure_schema(c)
        c.execute("UPDATE personal_docs SET status='queued', stage='排队中（服务重启后继续）' WHERE status='processing' AND deleted=0")


def resume():
    """提交所有排队中的文件（服务启动时调用）。"""
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT doc_id FROM personal_docs WHERE status='queued' AND deleted=0 ORDER BY created_at").fetchall()
    for r in rows:
        manager.submit(r["doc_id"])
    return len(rows)


# ---------------- 数据访问（按所有者过滤） ----------------
def _row(doc_id):
    """内部使用（后台任务）：不校验所有者。接口一律用 _doc。"""
    with store._lock, store._conn() as c:
        return c.execute("SELECT * FROM personal_docs WHERE doc_id=? AND deleted=0", ((doc_id or "")[:32],)).fetchone()


def _doc(doc_id, owner):
    """接口取文件的唯一入口：只返回该所有者的文件。"""
    if not owner:
        return None
    with store._lock, store._conn() as c:
        return c.execute("SELECT * FROM personal_docs WHERE doc_id=? AND owner=? AND deleted=0",
                         ((doc_id or "")[:32], owner)).fetchone()


def _docs(owner):
    if not owner:
        return []
    with store._lock, store._conn() as c:
        return c.execute("SELECT * FROM personal_docs WHERE owner=? AND deleted=0 ORDER BY created_at DESC", (owner,)).fetchall()


def _tables_in_conn(c):
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _uid_of_in_conn(c, invite_code):
    """邀请码 / LOCAL / 账号 uid → 用户编号（U001…）。先查 invites（兼容本地 LOCAL 与旧邀请码），再查 users（账号制用户）。"""
    if not invite_code:
        return ""
    tables = _tables_in_conn(c)
    if "invites" in tables:
        row = c.execute("SELECT uid FROM invites WHERE code=?", (auth.normalize(invite_code),)).fetchone()
        if row and row["uid"]:
            return row["uid"]
    if "users" in tables:
        row = c.execute("SELECT uid FROM users WHERE uid=?", ((invite_code or "").strip().upper(),)).fetchone()
        if row and row["uid"]:
            return row["uid"]
    return ""


def _uid_of(invite_code):
    if not invite_code:
        return ""
    with store._lock, store._conn() as c:
        return _uid_of_in_conn(c, invite_code)


def _norm_code_key(code):
    """规范编号去重键（第 97 条 A）：优先按 (前缀+顺序号, 四位年份) 归一（避免 DBJ88 与 DBJ 88 切分不同）；
    非标准格式去空格转半角大写。"""
    s = (code or "").strip()
    if not s:
        return ""
    parts = M.parse_code(s)
    return ("std", parts[0] + parts[1], parts[2]) if parts else ("raw", re.sub(r"\s+", "", M._flat(s)))


def _doc_title_of(row):
    info = _j(row["meta_json"]) or {}
    return (info.get("name") or "").strip() or (info.get("code") or "").strip() or ""


def _candidates_in_conn(c, uid):
    """uid 所在且未删除的全部项目（role 为 owner / member）。"""
    if not uid or "projects" not in _tables_in_conn(c):
        return []
    prows = c.execute(
        "SELECT id, name, owner FROM projects "
        "WHERE (owner=? OR id IN (SELECT project_id FROM project_members WHERE uid=? AND role='member' AND removed_at IS NULL)) "
        "AND COALESCE(deleted, 0)=0 "
        "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
        (uid, uid),
    ).fetchall()
    return [{"project_id": r["id"], "name": r["name"], "role": "owner" if r["owner"] == uid else "member"} for r in prows]


def _doc_shares_in_conn(c, doc_id, owner):
    """某份文件当前有效的共享项目列表（按共享时间升序；仅保留未删除且上传者仍是成员的项目）。"""
    if not owner or not doc_id or "projects" not in _tables_in_conn(c):
        return []
    rows = c.execute(
        "SELECT s.project_id, p.name FROM personal_doc_shares s "
        "JOIN projects p ON p.id = s.project_id "
        "WHERE s.doc_id=? AND s.owner=? AND COALESCE(p.deleted, 0)=0 "
        "ORDER BY s.created_at ASC, s.project_id ASC",
        (doc_id, owner),
    ).fetchall()
    return [{"project_id": r["project_id"], "name": r["name"]}
            for r in rows if members.access_in_conn(c, owner, r["project_id"]) is not None]


def _shared_projects_map_in_conn(c, owner, doc_ids):
    """批量查询本人的多个文件的有效共享项目，仅包含至少有一个共享项目的 doc_id。"""
    if not owner or not doc_ids or "projects" not in _tables_in_conn(c):
        return {}
    ph = ",".join("?" for _ in doc_ids)
    rows = c.execute(
        f"SELECT s.doc_id, s.project_id, p.name FROM personal_doc_shares s "
        f"JOIN projects p ON p.id = s.project_id "
        f"WHERE s.owner=? AND s.doc_id IN ({ph}) AND COALESCE(p.deleted, 0)=0 "
        f"ORDER BY s.created_at ASC, s.project_id ASC",
        (owner, *doc_ids),
    ).fetchall()
    access_cache = {}
    out = {}
    for r in rows:
        pid = r["project_id"]
        if pid not in access_cache:
            access_cache[pid] = members.access_in_conn(c, owner, pid) is not None
        if access_cache[pid]:
            out.setdefault(r["doc_id"], []).append({"project_id": pid, "name": r["name"]})
    return out


def _shared_ready_rows_in_conn(c, project_id, viewer):
    """项目里他人共享且仍可用的文件行（按最早共享时间升序；校验查看人与上传人当前均仍是该项目成员）。"""
    if mode.is_local() or not project_id or not viewer:
        return []
    if "projects" not in _tables_in_conn(c):
        return []
    if members.access_in_conn(c, viewer, project_id) is None:
        return []
    rows = c.execute(
        "SELECT d.*, s.created_at AS shared_at FROM personal_doc_shares s "
        "JOIN personal_docs d ON d.doc_id = s.doc_id "
        "WHERE s.project_id=? AND s.owner != ? AND d.owner = s.owner "
        "AND d.deleted=0 AND d.status='ready' "
        "ORDER BY s.created_at ASC, s.doc_id ASC",
        (project_id, viewer),
    ).fetchall()
    return [r for r in rows if members.access_in_conn(c, r["owner"], project_id) is not None]


def ready_docs(owner):
    """该所有者可用（已确认）的文件，供检索使用（每轮问答调用一次；表不存在时先建表）。"""
    if not owner:
        return []
    with store._lock, store._conn() as c:
        ensure_schema(c)
        return c.execute("SELECT * FROM personal_docs WHERE owner=? AND deleted=0 AND status='ready' ORDER BY created_at",
                         (owner,)).fetchall()


def scope_for_in_conn(c, invite_code, requested=None, project_id=None):
    """在已持 store._lock 的连接里构造检索范围（my_rules._refresh 等已持锁路径共用）。
    本地模式或不在项目里时仅含本人可用文件；在线项目窗口内合入他人共享到本项目的可用文件并按第 97 条 A 去重。"""
    from retrieval.personal.search import Scope
    ensure_schema(c)
    owner = _uid_of_in_conn(c, invite_code)
    if not owner:
        return Scope("", [], requested)
    own_rows = c.execute(
        "SELECT * FROM personal_docs WHERE owner=? AND deleted=0 AND status='ready' ORDER BY created_at",
        (owner,),
    ).fetchall()
    docs = [(r["doc_id"], doc_dir(owner, r["doc_id"])) for r in own_rows]
    if mode.is_local() or not project_id:
        return Scope(owner, docs, requested)
    shared_rows = _shared_ready_rows_in_conn(c, project_id, owner)
    if not shared_rows:
        return Scope(owner, docs, requested)
    seen_codes = {k for k in (_norm_code_key(_code_of(r)) for r in own_rows) if k}
    picked = []
    for r in shared_rows:
        k = _norm_code_key(_code_of(r))
        if k and k in seen_codes:
            continue
        if k:
            seen_codes.add(k)
        picked.append(r)
    if not picked:
        return Scope(owner, docs, requested)
    names = members._usernames_in_conn(c, [r["owner"] for r in picked])
    uploader_names = {}
    for r in picked:
        docs.append((r["doc_id"], doc_dir(r["owner"], r["doc_id"]), r["owner"]))
        uploader_names[r["doc_id"]] = names.get(r["owner"]) or "项目成员"
    return Scope(owner, docs, requested, uploader_names=uploader_names)


def scope_for(invite_code, requested=None, project_id=None):
    """本轮问答的检索范围（retrieval.personal.search.Scope）：
    不在项目里或本地模式只含本人"可用"文件；在线版项目窗口里合入共享到本项目的他人可用文件（按第 97 条 A 去重）。
    project_id 只由服务端按会话 / 请求上下文传入，不进工具 Schema、不由前端随意传。
    requested：all / official / personal（界面上的范围开关）；为空时有可用文件 → all，否则 official。"""
    with store._lock, store._conn() as c:
        return scope_for_in_conn(c, invite_code, requested=requested, project_id=project_id)


def counted(owner):
    with store._lock, store._conn() as c:
        return c.execute("SELECT COUNT(*) FROM personal_docs WHERE owner=? AND deleted=0 AND status != 'failed'",
                         (owner,)).fetchone()[0]


def _update(doc_id, **kw):
    cols = ", ".join(f"{k}=?" for k in kw)
    with store._lock, store._conn() as c:
        c.execute(f"UPDATE personal_docs SET {cols} WHERE doc_id=?", (*kw.values(), doc_id))


def _reserve(owner, code, doc_id, file_name, size, pages):
    """本数检查与建记录在同一把锁内。"""
    with store._lock, store._conn() as c:
        n = c.execute("SELECT COUNT(*) FROM personal_docs WHERE owner=? AND deleted=0 AND status != 'failed'",
                      (owner,)).fetchone()[0]
        if n >= max_docs():
            return False
        c.execute("INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, size, pages, status, stage, created_at, agreed_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)", (doc_id, owner, code, file_name[:120], size, pages, "queued", "排队中",
                                                    time.time(), time.time()))
    return True


CODE_REQUIRED = "请先填写规范编号"


def _code_of(row):
    return ((_j(row["meta_json"]) or {}).get("code") or "").strip()


def _j(s, default=None):
    try:
        return json.loads(s) if s else default
    except ValueError:
        return default


# ---------------- 后台任务 ----------------
class Manager:
    """后台排队执行：PERSONAL_LIB_WORKERS 个线程（默认 1）。同一文件不会同时在两个线程中处理。"""

    def __init__(self):
        self.q = queue.Queue()
        self.threads = []
        self.lock = threading.Lock()
        self.running = set()

    def ensure(self):
        with self.lock:
            n = max(1, _env_int("PERSONAL_LIB_WORKERS", 1))
            self.threads = [t for t in self.threads if t.is_alive()]
            while len(self.threads) < n:
                t = threading.Thread(target=self._loop, daemon=True, name="personal-lib-worker")
                t.start()
                self.threads.append(t)

    def submit(self, doc_id):
        self.ensure()
        self.q.put(doc_id)

    def _loop(self):
        while True:
            doc_id = self.q.get()
            with self.lock:
                if doc_id in self.running:
                    continue
                self.running.add(doc_id)
            try:
                run_job(doc_id)
            except Cancelled:
                pass
            except Exception as ex:  # noqa: BLE001
                _update(doc_id, status="failed", stage="", error=f"内部错误：{type(ex).__name__}", finished_at=time.time())
            finally:
                with self.lock:
                    self.running.discard(doc_id)
                _purge_if_deleted(doc_id)          # 处理中途被用户删除：清掉处理过程中又写出的文件


manager = Manager()


class Cancelled(Exception):
    """处理中途文件被用户删除。"""


def _deleted_row(doc_id):
    with store._lock, store._conn() as c:
        return c.execute("SELECT owner, deleted FROM personal_docs WHERE doc_id=?", (doc_id,)).fetchone()


def _purge_if_deleted(doc_id):
    row = _deleted_row(doc_id)
    if row and row["deleted"]:
        shutil.rmtree(doc_dir(row["owner"], doc_id), ignore_errors=True)


def run_job(doc_id):
    row = _row(doc_id)
    if row is None or row["status"] != "queued":
        return
    if (row["attempts"] or 0) >= MAX_ATTEMPTS:
        _update(doc_id, status="failed", stage="", error="处理多次中断，请重试或重新上传", finished_at=time.time())
        return
    owner = row["owner"]
    work = doc_dir(owner, doc_id)
    job = row["job"] or "process"
    reocr_page = int(job.split(":")[1]) if job.startswith("reocr:") else None
    _update(doc_id, status="processing",
            stage="建立索引" if job == "reindex" else (f"重新识别第 {reocr_page} 页" if reocr_page else "识别文字"),
            started_at=time.time(), attempts=(row["attempts"] or 0) + 1, error=None)
    override = _j(row["meta_json"])
    try:
        if row["job"] == "reindex":
            rel = _j(row["relation_json"], {})
            st = pipeline.reindex(work, prefix_of(doc_id), owner, doc_id, override, rel)
            _finish(doc_id, row["return_status"] or "pending_confirm", index_json=json.dumps(st, ensure_ascii=False))
            return

        final = "pending_confirm"
        if reocr_page:
            # 单页重新识别（11/06）：补识别模型重识别这一页，再重新切分、截图与建索引（其余页都有缓存）；完成后回到原状态
            rep = pipeline.report(work)
            reasons = next((x["reasons"] for x in rep.get("suspect_pages", []) if x["page"] == reocr_page), [])
            pipeline.reocr(work / "source.pdf", work, reocr_page, models=models_factory(), reasons=reasons)
            final = row["return_status"] or "pending_confirm"

        def progress(done, total, stage):
            row_now = _deleted_row(doc_id)
            if row_now is None or row_now["deleted"]:
                raise Cancelled()
            _update(doc_id, pages_done=done, stage=stage)

        def on_meta(guess, rel):
            _update(doc_id, meta_guess_json=json.dumps(guess, ensure_ascii=False),
                    relation_json=json.dumps(rel, ensure_ascii=False),
                    **({} if override else {"meta_json": json.dumps(guess, ensure_ascii=False)}))
        res = pipeline.process(work / "source.pdf", work, prefix_of(doc_id), owner, doc_id, models=models_factory(),
                               progress=progress, on_meta=on_meta, info_override=override)
        usage = res["usage"]
        common = {"usage_json": json.dumps(usage, ensure_ascii=False), "ocr_pages": usage["ocr_pages"]}
        if res["stopped"] == "duplicate":
            index.drop(work)
            _finish(doc_id, "in_official", **common)
            return
        _update(doc_id, stage="建立索引", clause_count=res["clause_count"],
                suspect_count=len(res["report"].get("suspect_pages", [])), **common)
        info = override or res["meta_guess"]
        st = pipeline.reindex(work, prefix_of(doc_id), owner, doc_id, info, res["relation"])
        usage = extract.Usage(work / "usage.jsonl").summary()
        _finish(doc_id, final, index_json=json.dumps(st, ensure_ascii=False),
                usage_json=json.dumps(usage, ensure_ascii=False), ocr_pages=usage["ocr_pages"])
    except pipeline.ProcessError as e:
        _finish(doc_id, "failed", error=str(e))
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001  模型接口不可用等：已识别的页有缓存，用户可点"重试"继续
        if reocr_page:      # 单页重新识别失败：文件回到原状态（原结果不变），不判为失败
            _finish(doc_id, row["return_status"] or "pending_confirm")
            return
        _finish(doc_id, "failed", error=f"处理中断（{type(e).__name__}），可稍后重试，已识别的页不会重复处理")


def _finish(doc_id, status, **kw):
    _update(doc_id, status=status, stage="", finished_at=time.time(), job="process", return_status=None, attempts=0, **kw)


# ---------------- 返回结构 ----------------
def _fig_url(doc_id, path):
    return f"/api/library/docs/{doc_id}/figures/{path.split('/')[-1]}"


def clause_view(doc_id, r, include_figures=True):
    figs = [x for x in (r.get("附图") or "无").split("；") if x and x != "无"] if include_figures else []
    return {"record_id": r["记录ID"], "type": r["资料类型"], "clause_id": r["条文号"] if r["条文号"] != "无" else None,
            "pages": r["PDF文件页码"], "text": r["原文文字"], "layout": r["表格或公式版面"],
            "figures": [_fig_url(doc_id, p) for p in figs]}


def _readonly_payload(row, uploader):
    """非上传者（项目共享成员）查看文件详情的只读返回：仅保留标题、编号、条文数等展示字段，
    去掉 file_name、size、pages、stage、progress、created_at、finished_at、confirmed_at、error、
    suspect_count、needs_code、info_guess、usage、review（识别校对与重新识别相关字段）。"""
    rel = _j(row["relation_json"])
    info = _j(row["meta_json"]) or {"name": "", "code": "", "implement_date": ""}
    status = row["status"]
    return {
        "doc_id": row["doc_id"],
        "readonly": True,
        "uploader": uploader,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "info": info,
        "title": _doc_title_of(row),
        "code": (info.get("code") or "").strip(),
        "relation": rel,
        "notices": (rel or {}).get("messages", []),
        "clause_count": row["clause_count"] or 0,
        "actions": {"confirm": False, "edit": False, "retry": False, "view": True, "reocr": False},
    }


def _shared_doc_for_viewer(doc_id, viewer):
    """判断 doc_id 是否经有效项目共享对 viewer（非上传者）只读可见；返回 (doc_row, uploader_dict) 或 (None, None)。"""
    if mode.is_local() or not viewer or not doc_id:
        return None, None
    with store._lock, store._conn() as c:
        ensure_schema(c)
        if "projects" not in _tables_in_conn(c):
            return None, None
        rows = c.execute(
            "SELECT d.*, s.project_id, s.owner AS share_owner FROM personal_doc_shares s "
            "JOIN personal_docs d ON d.doc_id = s.doc_id "
            "JOIN projects p ON p.id = s.project_id "
            "WHERE s.doc_id=? AND d.owner = s.owner AND d.deleted=0 AND d.status='ready' "
            "AND COALESCE(p.deleted, 0)=0 "
            "ORDER BY s.created_at ASC, s.project_id ASC",
            ((doc_id or "")[:32],),
        ).fetchall()
        for r in rows:
            if (members.access_in_conn(c, viewer, r["project_id"]) is not None
                    and members.access_in_conn(c, r["share_owner"], r["project_id"]) is not None):
                names = members._usernames_in_conn(c, [r["owner"]])
                return r, {"uid": r["owner"], "username": names.get(r["owner"], "")}
    return None, None


def payload(row, detail=True):
    rel = _j(row["relation_json"])
    info = _j(row["meta_json"]) or {"name": "", "code": "", "implement_date": ""}
    status = row["status"]
    total = row["pages"] or 0
    done = min(row["pages_done"] or 0, total)
    out = {"doc_id": row["doc_id"], "file_name": row["file_name"], "size": row["size"], "pages": total,
           "status": status, "status_label": STATUS_LABELS.get(status, status), "stage": row["stage"] or "",
           "progress": {"done": done, "total": total, "percent": round(100 * done / total) if total else 0},
           "created_at": row["created_at"], "finished_at": row["finished_at"], "confirmed_at": row["confirmed_at"],
           "error": row["error"] if status == "failed" else None,
           "info": info, "relation": rel, "notices": (rel or {}).get("messages", []),
           "clause_count": row["clause_count"] or 0, "suspect_count": row["suspect_count"] or 0,
           # needs_code：编号未识别、需用户填写后才能确认（10/28）；此时 actions.confirm 为 false，提示文字为 texts.code_required
           "needs_code": status == "pending_confirm" and not (info.get("code") or "").strip(),
           "actions": {"confirm": status == "pending_confirm" and bool((info.get("code") or "").strip()),
                       "edit": status in ("pending_confirm", "ready", "in_official"),
                       "retry": status == "failed", "view": status in ("pending_confirm", "ready"), "reocr": False}}
    if not detail:
        return out
    out["info_guess"] = _j(row["meta_guess_json"])
    out["usage"] = _j(row["usage_json"], {})
    out["review"] = None
    if status in ("pending_confirm", "ready"):
        work = doc_dir(row["owner"], row["doc_id"])
        rep = pipeline.report(work)
        recs = pipeline.records(work)
        clause_recs = [r for r in recs.values() if r["资料类型"] in ("规范条文", "附录条文")]
        preview = clause_recs[:PREVIEW_N] + [r for r in clause_recs[PREVIEW_N:] if r["附图"] != "无"][:3]
        tc = rep.get("toc_check") or {"has_toc": False, "missing": [], "title_mismatch": [], "per_chapter": [], "incomplete": []}
        log = pipeline.reocr_log(work)
        used = log["used"]
        out["review"] = {"toc": rep.get("toc", []), "clause_count": len(clause_recs), "counts": rep.get("counts", {}),
                         "suspect_pages": rep.get("suspect_pages", []),
                         # 11/06：目次核对；incomplete 非空时结果页顶部提示"识别不完整：缺……"，仍允许确认
                         "toc_check": {k: tc.get(k) for k in ("has_toc", "toc_pages", "missing", "title_mismatch", "per_chapter")},
                         "incomplete": tc.get("incomplete", []),
                         "incomplete_text": ("识别不完整：缺" + "、".join(tc["incomplete"])) if tc.get("incomplete") else "",
                         "reocr": {"used": used, "limit": reocr_limit(), "remaining": max(0, reocr_limit() - used),
                                   "history": log["history"][-5:]},
                         "preview": [clause_view(row["doc_id"], r) for r in preview]}
        out["actions"]["reocr"] = used < reocr_limit()
    return out


def err(status, code, message, **extra):
    return JSONResponse({"code": code, "detail": message, **extra}, status_code=status)


def _owner(request):
    return (getattr(request.state, "invite", None) or {}).get("uid") or ""


def _bool(v):
    return str(v or "").strip().lower() in ("1", "true", "yes", "是", "y", "on")


# ---------------- 接口 ----------------
SCOPE_LABELS = {"all": "官方 + 个人", "official": "仅官方", "personal": "仅个人"}
TIER_LABELS = {"official": "官方规范库", "personal": "你上传的文件"}
POLL_INTERVAL_S = 3        # 建议的进度轮询间隔（秒），处理中时使用；其余状态不必轮询


def ui_texts():
    """页面需要显示的说明文字（前端只按字段渲染，不自己拼写）。"""
    from retrieval.qa.summary import PERSONAL_NOTE
    return {"agreement": AGREEMENT, "status_labels": STATUS_LABELS, "scope_labels": SCOPE_LABELS, "tier_labels": TIER_LABELS,
            "citation_label": M.CITE_UNCHECKED, "other_edition_label": M.CITE_OTHER_EDITION, "abolished_label": M.TEXT_ABOLISHED,
            "personal_note": PERSONAL_NOTE, "source_deleted": SOURCE_DELETED,
            "notice_duplicate": M.TEXT_DUPLICATE, "notice_other_edition": M.TEXT_OTHER_EDITION, "notice_abolished": M.TEXT_ABOLISHED,
            "confirm_hint": "请核对规范信息、章节目录与疑似识别异常的页，确认后才会进入检索",
            "code_required": CODE_REQUIRED,
            "incomplete_title": "识别不完整：",
            "incomplete_confirm_hint": "缺失部分不会被检索到",
            "reocr_button": "重新识别这一页",
            "reocr_hint": "用另一个识别模型重新识别这一页，识别结果更完整时替换原结果，并重新切分条文",
            "delete_confirm": "删除后，文件、识别结果与截图都会删除且无法恢复；历史回答保留文字，引用处标注“来源文件已删除”"}


@router.get("/info")
def info(request: Request):
    owner = _owner(request)
    return {"agreement": AGREEMENT, "max_docs": max_docs(), "max_mb": max_mb(), "max_pages": max_pages(),
            "accept": ["application/pdf"], "used": counted(owner) if owner else 0, "status_labels": STATUS_LABELS,
            "citation_label": M.CITE_UNCHECKED, "poll_interval_s": POLL_INTERVAL_S,
            "has_ready_docs": bool(ready_docs(owner)) if owner else False, "texts": ui_texts()}


@router.post("/upload")
async def upload(request: Request, file: UploadFile = File(None), agree: str = Form("")):
    inv = request.state.invite
    owner = inv.get("uid") or ""
    if not owner:
        return err(403, "no_user_id", "当前账号没有用户编号，请联系管理员")
    if not _bool(agree):
        return err(422, "agreement_required", "请先阅读并勾选上传说明", agreement=AGREEMENT)
    if file is None:
        return err(422, "no_file", "请选择要上传的 PDF 文件")
    name = (file.filename or "document.pdf").replace("\\", "/").split("/")[-1]
    if not name.lower().endswith(".pdf"):
        return err(415, "not_pdf", "只接受 PDF 文件")
    if counted(owner) >= max_docs():
        return err(429, "library_full", f"个人规范库最多 {max_docs()} 本，已达上限", max_docs=max_docs())
    limit = max_mb() * 1024 * 1024
    doc_id = secrets.token_hex(6)
    work = doc_dir(owner, doc_id)
    work.mkdir(parents=True, exist_ok=True)
    size, head = 0, b""
    try:
        with open(work / "source.pdf", "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                if not head:
                    head = chunk[:5]
                size += len(chunk)
                if size > limit:
                    raise ValueError("too_large")
                f.write(chunk)
    except ValueError:
        shutil.rmtree(work, ignore_errors=True)
        return err(413, "file_too_large", f"文件超过 {max_mb()} MB 上限", max_mb=max_mb())
    if size == 0 or head != b"%PDF-":
        shutil.rmtree(work, ignore_errors=True)
        return err(415, "not_pdf", "文件不是有效的 PDF（文件头不符）")
    pages, why = await run_in_threadpool(_page_count, work / "source.pdf")
    if pages is None:
        shutil.rmtree(work, ignore_errors=True)
        return err(415, why[0], why[1])
    if pages > max_pages():
        shutil.rmtree(work, ignore_errors=True)
        return err(413, "too_many_pages", f"文件共 {pages} 页，超过单本 {max_pages()} 页上限", pages=pages, max_pages=max_pages())
    if not _reserve(owner, inv["code"], doc_id, name, size, pages):
        shutil.rmtree(work, ignore_errors=True)
        return err(429, "library_full", f"个人规范库最多 {max_docs()} 本，已达上限", max_docs=max_docs())
    manager.submit(doc_id)
    return payload(_doc(doc_id, owner), detail=False)


def _page_count(path):
    import pymupdf
    try:
        doc = pymupdf.open(path)
    except Exception:  # noqa: BLE001
        return None, ("not_pdf", "文件不是有效的 PDF，或已损坏")
    if doc.needs_pass or doc.is_encrypted:
        return None, ("encrypted_pdf", "文件已加密，请上传未加密的 PDF")
    if len(doc) == 0:
        return None, ("not_pdf", "PDF 没有页面")
    return len(doc), None


@router.get("/docs")
def docs(request: Request):
    owner = _owner(request)
    rows = _docs(owner)
    items = [payload(r, detail=False) for r in rows]
    if not mode.is_local() and owner and items:
        with store._lock, store._conn() as c:
            ensure_schema(c)
            shared_map = _shared_projects_map_in_conn(c, owner, [p["doc_id"] for p in items])
        for it in items:
            sp = shared_map.get(it["doc_id"])
            if sp:
                it["shared_projects"] = sp
    return {"docs": items, "used": counted(owner), "max_docs": max_docs()}


def _not_found():
    return err(404, "doc_not_found", "没有这个文件，或文件不属于当前账号")


def _share_unavailable():
    return err(404, "not_available", "本地单用户模式不支持规范库项目共享")


@router.get("/shared")
def shared_docs(request: Request):
    """别人共享到当前用户所在项目的文件（不含自己上传的），按项目分组；本地模式 404 not_available。"""
    if mode.is_local():
        return _share_unavailable()
    viewer = _owner(request)
    if not viewer:
        return {"projects": []}
    with store._lock, store._conn() as c:
        ensure_schema(c)
        cands = _candidates_in_conn(c, viewer)
        if not cands:
            return {"projects": []}
        raw_groups = []
        uploader_uids = set()
        for proj in cands:
            pid = proj["project_id"]
            rows = c.execute(
                "SELECT d.doc_id, d.owner, d.meta_json, s.created_at AS shared_at FROM personal_doc_shares s "
                "JOIN personal_docs d ON d.doc_id = s.doc_id "
                "WHERE s.project_id=? AND s.owner != ? AND d.owner = s.owner "
                "AND d.deleted=0 AND d.status='ready' "
                "ORDER BY s.created_at DESC, d.doc_id ASC",
                (pid, viewer),
            ).fetchall()
            valid = [r for r in rows if members.access_in_conn(c, r["owner"], pid) is not None]
            if valid:
                for r in valid:
                    uploader_uids.add(r["owner"])
                raw_groups.append((proj, valid))
        names = members._usernames_in_conn(c, uploader_uids)
    projects_out = []
    for proj, valid in raw_groups:
        doc_items = []
        for r in valid:
            info = _j(r["meta_json"]) or {}
            doc_items.append({
                "doc_id": r["doc_id"],
                "title": (info.get("name") or "").strip() or (info.get("code") or "").strip() or "",
                "code": (info.get("code") or "").strip(),
                "uploader": {"uid": r["owner"], "username": names.get(r["owner"], "")},
                "shared_at": r["shared_at"],
            })
        projects_out.append({"project_id": proj["project_id"], "name": proj["name"], "docs": doc_items})
    return {"projects": projects_out}


@router.get("/docs/{doc_id}/shares")
def doc_shares_get(doc_id: str, request: Request):
    """查询文件的共享项目与当前用户所在候选项目（仅上传者可用；本地模式 404 not_available）。"""
    if mode.is_local():
        return _share_unavailable()
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    with store._lock, store._conn() as c:
        ensure_schema(c)
        return {"shares": _doc_shares_in_conn(c, doc_id, owner), "candidates": _candidates_in_conn(c, owner)}


@router.put("/docs/{doc_id}/shares")
async def doc_shares_put(doc_id: str, request: Request):
    """整体替换文件的共享项目列表（仅上传者、仅 ready 状态；新增共享须 confirm=true；本地模式 404 not_available）。"""
    if mode.is_local():
        return _share_unavailable()
    owner = _owner(request)
    if _doc(doc_id, owner) is None:
        return _not_found()
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_body", "请求体应为 JSON 对象")
    if not isinstance(body, dict) or not isinstance(body.get("project_ids"), list):
        return err(422, "invalid_body", "project_ids 应为项目编号列表")
    target_ids = []
    for raw in body["project_ids"]:
        if not isinstance(raw, str) or not raw.strip():
            return err(422, "invalid_body", "project_ids 应为非空字符串列表")
        pid = raw.strip()
        if pid not in target_ids:
            target_ids.append(pid)
    confirm = body.get("confirm") is True
    now = time.time()
    with store._lock, store._conn() as c:
        ensure_schema(c)
        row = c.execute("SELECT * FROM personal_docs WHERE doc_id=? AND owner=? AND deleted=0",
                        ((doc_id or "")[:32], owner)).fetchone()
        if row is None:
            return _not_found()
        if row["status"] != "ready":
            return err(409, "doc_not_ready", "只有“可用”状态的文件才能共享到项目")
        candidates = _candidates_in_conn(c, owner)
        cand_ids = {x["project_id"] for x in candidates}
        if any(pid not in cand_ids for pid in target_ids):
            return err(400, "not_member", "只能共享到你所在的项目")
        cur_shares = _doc_shares_in_conn(c, doc_id, owner)
        current_ids = {x["project_id"] for x in cur_shares}
        target_set = set(target_ids)
        added = [pid for pid in target_ids if pid not in current_ids]
        removed = [x["project_id"] for x in cur_shares if x["project_id"] not in target_set]
        if added and not confirm:
            return err(400, "confirm_required", "请先确认你有权让这些项目成员使用该文件")
        # 保留已共享行的 created_at（供第 97 条 A "最早共享优先" 使用），只删移除/失效行、插新增行
        if target_ids:
            ph = ",".join("?" for _ in target_ids)
            c.execute(f"DELETE FROM personal_doc_shares WHERE doc_id=? AND project_id NOT IN ({ph})", (doc_id, *target_ids))
        else:
            c.execute("DELETE FROM personal_doc_shares WHERE doc_id=?", (doc_id,))
        for pid in added:
            c.execute(
                "INSERT OR IGNORE INTO personal_doc_shares(doc_id, project_id, owner, created_at) VALUES (?,?,?,?)",
                (doc_id, pid, owner, now),
            )
        if added or removed:
            uname = members._usernames_in_conn(c, [owner]).get(owner) or "项目成员"
            title = _doc_title_of(row) or "未命名规范"
            code = _code_of(row)
            for pid in added:
                events.record_in_conn(
                    c, pid, owner, "library_share",
                    f"{uname} 把《{title}》共享到本项目",
                    {"doc_id": doc_id, "title": title, "code": code}, now=now,
                )
            for pid in removed:
                events.record_in_conn(
                    c, pid, owner, "library_unshare",
                    f"{uname} 取消共享《{title}》",
                    {"doc_id": doc_id, "title": title, "code": code}, now=now,
                )
        return {"shares": _doc_shares_in_conn(c, doc_id, owner), "candidates": candidates}


@router.get("/docs/{doc_id}")
def doc_detail(doc_id: str, request: Request):
    viewer = _owner(request)
    row = _doc(doc_id, viewer)
    if row is not None:
        return payload(row)
    shared_row, uploader = _shared_doc_for_viewer(doc_id, viewer)
    if shared_row is not None:
        return _readonly_payload(shared_row, uploader)
    return _not_found()


@router.get("/docs/{doc_id}/clauses")
def doc_clauses(doc_id: str, request: Request, offset: int = 0, limit: int = 50, clause_id: str | None = None):
    viewer = _owner(request)
    row = _doc(doc_id, viewer)
    include_figures = True
    if row is None:
        row, _uploader = _shared_doc_for_viewer(doc_id, viewer)
        if row is None:
            return _not_found()
        include_figures = False
    if row["status"] not in ("pending_confirm", "ready"):
        return err(409, "not_processed", "文件还没有处理完成")
    recs = list(pipeline.records(doc_dir(row["owner"], doc_id)).values())
    if clause_id:
        hit = [r for r in recs if r["条文号"] == clause_id.strip()]
        if not hit:
            return err(404, "clause_not_found", f"该文件中没有条文 {clause_id}")
        return {"items": [clause_view(doc_id, r, include_figures=include_figures) for r in hit], "total": len(hit)}
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    return {"items": [clause_view(doc_id, r, include_figures=include_figures) for r in recs[offset:offset + limit]], "total": len(recs),
            "offset": offset, "limit": limit}


@router.get("/docs/{doc_id}/figures/{name}")
def doc_figure(doc_id: str, name: str, request: Request):
    row = _doc(doc_id, _owner(request))
    if row is None:
        return _not_found()
    if not re.fullmatch(r"P[0-9a-f]{12}\.[A-Za-z0-9._#-]+_[0-9]+\.png", name or "") or not name.startswith(prefix_of(doc_id) + "."):
        return err(404, "figure_not_found", "没有这张截图")
    path = doc_dir(row["owner"], doc_id) / "figures" / "图表" / name
    if not path.is_file():
        return err(404, "figure_not_found", "没有这张截图")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


INFO_FIELDS = {"name": 60, "code": 40, "implement_date": 20}


@router.patch("/docs/{doc_id}")
async def doc_edit(doc_id: str, request: Request):
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    if row["status"] not in ("pending_confirm", "ready", "in_official"):
        return err(409, "not_editable", "文件处理完成后才能修改规范信息")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return err(422, "invalid_body", "请求体应为 JSON 对象")
    if not isinstance(body, dict) or not set(body) & set(INFO_FIELDS) or set(body) - set(INFO_FIELDS):
        return err(422, "invalid_body", "可修改的字段：name、code、implement_date")
    info_now = dict(_j(row["meta_json"]) or {"name": "", "code": "", "implement_date": ""})
    for k, n in INFO_FIELDS.items():
        if k in body:
            v = str(body[k] or "").strip()
            if len(v) > n:
                return err(422, "invalid_body", f"{k} 不超过 {n} 字")
            info_now[k] = v
    if info_now.get("implement_date") and not re.fullmatch(r"[12][0-9]{3}-[01][0-9]-[0-3][0-9]", info_now["implement_date"]):
        return err(422, "invalid_date", "实施日期格式为 YYYY-MM-DD")
    rel = await run_in_threadpool(M.relation, info_now.get("code", ""))
    upd = {"meta_json": json.dumps(info_now, ensure_ascii=False), "relation_json": json.dumps(rel, ensure_ascii=False)}
    work = doc_dir(owner, doc_id)
    if rel["kind"] == "duplicate":
        await run_in_threadpool(index.drop, work)
        with store._lock, store._conn() as c:
            ensure_schema(c)
            c.execute("UPDATE personal_docs SET status='in_official', meta_json=?, relation_json=? WHERE doc_id=?",
                      (upd["meta_json"], upd["relation_json"], doc_id))
            c.execute("DELETE FROM personal_doc_shares WHERE doc_id=?", (doc_id,))
    elif row["status"] == "in_official" or not (work / "records.json").exists():
        # 原先判为重复（只处理了前几页）：按修改后的信息完整处理，已识别的页不重复调用模型
        _update(doc_id, status="queued", stage="排队中", job="process", attempts=0, **upd)
        manager.submit(doc_id)
    else:
        _update(doc_id, status="queued", stage="排队中（重建索引）", job="reindex", return_status=row["status"], attempts=0, **upd)
        manager.submit(doc_id)
    return payload(_doc(doc_id, owner))


@router.post("/docs/{doc_id}/confirm")
def doc_confirm(doc_id: str, request: Request):
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    if row["status"] != "pending_confirm":
        return err(409, "not_pending", f"只有“待确认”的文件可以确认，当前为“{STATUS_LABELS.get(row['status'], row['status'])}”")
    if not _code_of(row):
        # 10/28 产品决定：编号识别不出的文件，须先填写规范编号才能确认（没有编号的条文进不了问答的证据判定）
        return err(409, "code_required", CODE_REQUIRED)
    _update(doc_id, status="ready", confirmed_at=time.time())
    return payload(_doc(doc_id, owner))


@router.delete("/docs/{doc_id}")
def doc_delete(doc_id: str, request: Request):
    """删除文件：上传的 PDF、记录、向量索引、截图一并删除（需求第 5 节）。数据库中只保留不含内容的统计行（deleted = 1），
    历史对话中引用过它的回答保留文字，引用卡片标注"来源文件已删除"（mark_deleted_sources）。处理中删除时，后台任务在下一页停止。"""
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    now = time.time()
    with store._lock, store._conn() as c:
        ensure_schema(c)
        c.execute("UPDATE personal_docs SET deleted=1, deleted_at=? WHERE doc_id=?", (now, doc_id))
        c.execute("DELETE FROM personal_doc_shares WHERE doc_id=?", (doc_id,))
    shutil.rmtree(doc_dir(owner, doc_id), ignore_errors=True)
    from retrieval.personal import search as psearch
    psearch.forget(doc_id)
    return {"ok": True, "doc_id": doc_id, "deleted": True, "used": counted(owner), "max_docs": max_docs()}


SOURCE_DELETED = "来源文件已删除"


def mark_deleted_sources(result, invite_code, project_id=None):
    """历史回答恢复显示时：引用的个人库文件已删除（或不再属于该用户且未共享到当前项目）→ 引用卡片标注"来源文件已删除"，
    不再提供原文与截图；回答正文文字保留。没有个人库引用的结果原样返回。"""
    if not isinstance(result, dict):
        return result
    items = list(result.get("citations") or []) + ([result["clause"]] if isinstance(result.get("clause"), dict) else []) + \
        list((result.get("search") or {}).get("results") or [])
    personal = [x for x in items if isinstance(x, dict) and x.get("tier") == "personal"]
    if not personal:
        return result
    viewer = _uid_of(invite_code)
    alive = {r["doc_id"] for r in _docs(viewer)}
    if project_id and viewer and not mode.is_local():
        with store._lock, store._conn() as c:
            ensure_schema(c)
            alive.update(r["doc_id"] for r in _shared_ready_rows_in_conn(c, project_id, viewer))
    for x in personal:
        if x.get("doc_id") in alive:
            x["source_deleted"] = False
            continue
        x.update(source_deleted=True, source_note=SOURCE_DELETED, quote="", text="", figures=[], figure_urls=[],
                 figure_info=[], related_appendices=[])
    return result


# 管理后台查看引用了个人库的对话轮（10/28 产品决定：只遮住个人库部分）：官方库要点与引用照常显示；
# 个人库要点、引文与条文内容替换为下面这句。规则见 redact_answer / redact_for_admin。
ADMIN_HIDDEN = "来自用户上传文件，后台不显示"
ADMIN_SHARED_NOTE = "依据为用户上传的文件，未经校对，请核对原文"
_TAG_RE = re.compile(r"\[(c\d+)\]")


def _personal_marks(citations):
    """个人库引用的编号，以及个人库规范的名称、编号与共享上传人标记（出现在正文任何位置都要遮住）。"""
    cids, words = set(), {"你上传的"}
    has_personal = False
    for c in citations or []:
        if isinstance(c, dict) and c.get("tier") == "personal":
            has_personal = True
            if c.get("citation_id"):
                cids.add(c["citation_id"])
            for k in ("standard_name", "standard_code"):
                v = (c.get(k) or "").strip()
                if len(v) >= 2:
                    words.add(v)
            for lbl in c.get("tier_labels") or []:
                if isinstance(lbl, str) and "上传的文件" in lbl:
                    prefix = lbl.split("上传的文件", 1)[0] + "上传的"
                    if len(prefix) >= 4:
                        words.add(prefix)
    if has_personal:
        words.add("上传的文件，未经校对")
        words.add("上传的文件 · 未经校对")
    return cids, words


def _touches(text, cids, words):
    return bool(set(_TAG_RE.findall(text or "")) & cids) or any(w in (text or "") for w in words)


def redact_answer(answer, citations):
    """回答正文按空行分块：要点块（"N. …"）引用了个人库或提到个人库规范 → 只保留序号与引用标记；
    规范依据中个人库引用的整块 → "[cN] 来自用户上传文件，后台不显示"；其余块中涉及个人库的行逐行替换。官方库部分原样保留。"""
    cids, words = _personal_marks(citations)
    if not cids and len(words) == 1:
        return answer
    out = []
    for block in (answer or "").split("\n\n"):
        m = re.match(r"^(\d+[.、．])\s", block)
        src = re.match(r"^\[(c\d+)\]《", block)
        if m and _touches(block, cids, words):
            out.append(f"{m.group(1)} {ADMIN_HIDDEN} " + " ".join(f"[{t}]" for t in _TAG_RE.findall(block)))
        elif src and src.group(1) in cids:
            out.append(f"[{src.group(1)}] {ADMIN_HIDDEN}")
        else:
            out.append("\n".join((re.match(r"^\s*(?:[-•·*]\s*)?", ln).group(0) + ADMIN_HIDDEN) if _touches(ln, cids, words) else ln
                                 for ln in block.split("\n")))
    return "\n\n".join(out)


def redact_for_admin(result):
    """引用了个人库的对话轮的完整结果（/api/admin/logs/{id} 与导出）：官方库部分照常，个人库部分替换为 ADMIN_HIDDEN。"""
    if not isinstance(result, dict):
        return result
    out = json.loads(json.dumps(result, ensure_ascii=False))
    citations = out.get("citations") or []
    # 条文直查、条文列表返回的个人库条文也算（它们不在 citations 里，回答正文就是条文原文）
    sources = citations + ([out["clause"]] if isinstance(out.get("clause"), dict) else []) + \
        list((out.get("search") or {}).get("results") or [])
    cids, words = _personal_marks(sources)
    hidden = lambda x: {"citation_id": x.get("citation_id"), "tier": "personal", "hidden": True, "note": ADMIN_HIDDEN}  # noqa: E731
    out["citations"] = [hidden(c) if isinstance(c, dict) and c.get("tier") == "personal" else c for c in citations]
    if isinstance(out.get("clause"), dict) and out["clause"].get("tier") == "personal":
        out["answer"] = "【条文查询】\n\n" + ADMIN_HIDDEN
    elif "answer" in out:
        out["answer"] = redact_answer(out["answer"], sources)
    st = out.get("structured")
    if isinstance(st, dict):
        from retrieval.qa.summary import PERSONAL_NOTE, is_personal_note
        for p in st.get("points") or []:
            if set(p.get("cites") or []) & cids or _touches(p.get("text"), cids, words):
                p["text"] = ADMIN_HIDDEN
            pn = p.get("personal_note") or ""
            if pn and pn != PERSONAL_NOTE and is_personal_note(pn):
                # 共享文件的加注含上传人用户名：后台不暴露共享关系与用户名
                p["personal_note"] = ADMIN_SHARED_NOTE
        for k in ("plain",):
            if isinstance(st.get(k), str) and st[k]:
                st[k] = redact_answer(st[k], sources)
        for k in ("reasons",):
            st[k] = [ADMIN_HIDDEN if _touches(x, cids, words) else x for x in st.get(k) or []]
        u = st.get("unconfirmed") or {}
        for k in ("missing", "failed"):
            if isinstance(u.get(k), list):
                u[k] = [ADMIN_HIDDEN if _touches(x, cids, words) else x for x in u[k]]
    for it in out.get("folded_items") or []:
        if set(it.get("citation_ids") or []) & cids or _touches(json.dumps(it, ensure_ascii=False), cids, words):
            it.update(text=ADMIN_HIDDEN, section=ADMIN_HIDDEN, standard_code=ADMIN_HIDDEN)
    for g in out.get("folded_groups") or []:
        if _touches(json.dumps(g, ensure_ascii=False), cids, words):
            g.update(standard_name=ADMIN_HIDDEN, standard_code=ADMIN_HIDDEN, title=ADMIN_HIDDEN)
    out["deprecation_notices"] = [{"tier": "personal", "hidden": True, "text": ADMIN_HIDDEN}
                                  if isinstance(n, dict) and (n.get("tier") == "personal" or _touches(n.get("text"), cids, words)) else n
                                  for n in out.get("deprecation_notices") or []]
    out["removed_items"] = [ADMIN_HIDDEN if _touches(json.dumps(x, ensure_ascii=False), cids, words) else x
                            for x in out.get("removed_items") or []]
    if isinstance(out.get("clause"), dict) and out["clause"].get("tier") == "personal":
        out["clause"] = {"tier": "personal", "hidden": True, "note": ADMIN_HIDDEN}
    if isinstance(out.get("search"), dict):
        out["search"]["results"] = [{"tier": "personal", "hidden": True, "note": ADMIN_HIDDEN} if x.get("tier") == "personal" else x
                                    for x in out["search"].get("results") or []]
    out["personal_hidden"] = True
    return out


def admin_user_stats():
    """管理后台"用户与邀请码"页：每个用户的个人库统计（只有数量，不含文件名与内容）。返回 {用户编号: {...}}。"""
    with store._lock, store._conn() as c:
        ensure_schema(c)
        rows = c.execute("SELECT owner, status, pages, ocr_pages FROM personal_docs WHERE deleted=0").fetchall()
    out = {}
    for r in rows:
        u = out.setdefault(r["owner"], {"docs": 0, "pages": 0, "ocr_pages": 0, "by_status": {}})
        u["docs"] += 1
        u["pages"] += r["pages"] or 0
        u["ocr_pages"] += r["ocr_pages"] or 0
        u["by_status"][r["status"]] = u["by_status"].get(r["status"], 0) + 1
    return out


@router.post("/docs/{doc_id}/pages/{page}/reocr")
def doc_reocr(doc_id: str, page: int, request: Request):
    """重新识别这一页（11/06）：用补识别模型（qwen3-vl-plus）重识别，结果更完整时替换该页并重新切分、建索引。
    不计入每日额度；每份文件最多 PERSONAL_LIB_REOCR_LIMIT 次。待确认与可用的文件都可以用，完成后回到原状态。"""
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    if row["status"] not in ("pending_confirm", "ready"):
        return err(409, "not_reviewable", "文件处理完成后才能重新识别单页")
    if not 1 <= page <= (row["pages"] or 0):
        return err(422, "invalid_page", f"页码应在 1–{row['pages']} 之间")
    if pipeline.reocr_log(doc_dir(owner, doc_id))["used"] >= reocr_limit():
        return err(429, "reocr_limit", f"每份文件最多重新识别 {reocr_limit()} 次，已用完", limit=reocr_limit())
    _update(doc_id, status="queued", stage=f"排队中（重新识别第 {page} 页）", job=f"reocr:{page}",
            return_status=row["status"], attempts=0)
    manager.submit(doc_id)
    return payload(_doc(doc_id, owner))


@router.post("/docs/{doc_id}/retry")
def doc_retry(doc_id: str, request: Request):
    owner = _owner(request)
    row = _doc(doc_id, owner)
    if row is None:
        return _not_found()
    if row["status"] != "failed":
        return err(409, "not_failed", "只有处理失败的文件可以重试")
    if counted(owner) >= max_docs():
        return err(429, "library_full", f"个人规范库最多 {max_docs()} 本，已达上限", max_docs=max_docs())
    _update(doc_id, status="queued", stage="排队中", job="process", attempts=0, error=None)
    manager.submit(doc_id)
    return payload(_doc(doc_id, owner), detail=False)
