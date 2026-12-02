# -*- coding: utf-8 -*-
"""本地单用户版：在网页里上传规范 PDF 并调用 retrieval.regbuild 子进程生成规范库。

仅在 APP_MODE=local 生效；在线模式由 app.py 中间件与本模块双重拦截，一律返回 404 not_local_mode。
生成调用与命令行完全一致的入口 `python -m retrieval.regbuild --pdf <批次目录> --out <默认输出>`，
不改任何识别、校验或输出逻辑；所有状态与日志均清除 API Key。
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from retrieval import config
from . import mode

router = APIRouter(prefix="/api/local/regbuild")

MAX_PDF_BYTES = 200 * 1024 * 1024
MAX_LOG_LINES = 200
RESTART_EXIT_CODE = 75
LAUNCHER_ENV = "ZHUCHA_LAUNCHER"
RESTART_DELAY_S = 2.0
BOOT_ID = secrets.token_hex(6)
_REPO_ROOT = Path(__file__).resolve().parent.parent

_BATCH_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_PROGRESS_RE = re.compile(r"^\[进度\]\s+(\d+)/(\d+)\s+(\S+)(?:\s+(.*))?$")
_LOCK = threading.Lock()
_proc = None
_monitor_thread = None


def _error(status, code, detail, **extra):
    return JSONResponse({"code": code, "detail": detail, **extra}, status_code=status)


def data_root():
    """与 retrieval.regbuild.default_out 一致的数据根目录。"""
    return Path("/data") if Path("/.dockerenv").exists() else config.ROOT / "data"


def pdf_upload_root():
    return data_root() / "regulation_pdfs"


def default_out_dir():
    return data_root() / "regulations"


def can_auto_restart():
    """在启动器（发布包）或 Docker 容器中运行才允许自动退出重启；源码直跑 uvicorn 不自动退出。"""
    return os.environ.get(LAUNCHER_ENV) == "1" or Path("/.dockerenv").exists()


def _catalog_total():
    path = config.ROOT / "regulations" / "规范清单.json"
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return len(data)
    except (OSError, ValueError):
        pass
    return 13


def _empty_state():
    return {
        "status": "idle",
        "phase": "idle",
        "batch_id": "",
        "started_at": None,
        "finished_at": None,
        "total": 0,
        "current": 0,
        "current_book": None,
        "identified": [],
        "catalog_total": _catalog_total(),
        "missing_books": [],
        "books": [],
        "reports": [],
        "logs": [],
        "error": "",
        "cancel_requested": False,
        "restarting": False,
        "progress_file": "",
    }


_state = _empty_state()
_last_batch_id = ""


def reset_state():
    """供测试重置进程内状态。"""
    global _proc, _monitor_thread, _last_batch_id
    proc = None
    with _LOCK:
        proc = _proc
        _proc = None
        _monitor_thread = None
        _last_batch_id = ""
        _state.clear()
        _state.update(_empty_state())
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _secret_values():
    found = set()
    try:
        vals = config.credentials("QWEN_API_KEY", "DEEPSEEK_API_KEY", "GLM_API_KEY")
        for v in vals.values():
            if v and len(v) >= 4:
                found.add(v)
    except Exception:
        pass
    for k, v in os.environ.items():
        if k.endswith("_API_KEY") and v and len(v) >= 4:
            found.add(v)
    return found


def scrub_text(text):
    """清除日志与错误信息中可能出现的任何 API Key。"""
    if not text:
        return ""
    out = str(text)
    for secret in _secret_values():
        out = out.replace(secret, "***")
    return out


def sanitize_pdf_name(raw_name):
    """去掉路径部分与非法字符，仅保留安全的 .pdf 文件名；非 PDF 返回 None。"""
    if not raw_name:
        return None
    # 同时兼容 Windows 与 POSIX 路径分隔符，防止路径穿越。
    base = re.split(r"[/\\]", str(raw_name))[-1].strip()
    if not base:
        return None
    cleaned = _ILLEGAL_CHARS.sub("_", base).strip(" .")
    if not cleaned:
        return None
    if not cleaned.lower().endswith(".pdf"):
        return None
    stem = cleaned[:-4].strip(" .")
    if not stem:
        stem = "file"
    if len(stem) > 150:
        stem = stem[:150].rstrip(" .") or "file"
    return stem + ".pdf"


def _unique_dest(batch_dir, filename):
    stem = filename[:-4]
    candidate = batch_dir / filename
    idx = 2
    while candidate.exists():
        candidate = batch_dir / f"{stem}_{idx}.pdf"
        idx += 1
    return candidate


def _list_batch_files(batch_dir):
    files = []
    total_size = 0
    if batch_dir.is_dir():
        for p in sorted(batch_dir.iterdir(), key=lambda x: x.name):
            if p.is_file() and p.suffix.lower() == ".pdf":
                size = p.stat().st_size
                files.append({"name": p.name, "size": size})
                total_size += size
    return files, total_size


def _resolve_batch_dir(batch_id, must_exist=True):
    if not batch_id or not _BATCH_RE.fullmatch(batch_id):
        return None
    root = pdf_upload_root().resolve()
    target = (root / batch_id).resolve()
    if target.parent != root:
        return None
    if must_exist and not target.is_dir():
        return None
    return target


def _sync_progress_locked():
    pf = _state.get("progress_file")
    if not pf:
        return
    path = Path(pf)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for key in ("total", "current", "current_book", "identified", "catalog_total", "missing_books", "books", "reports"):
        if key in data:
            _state[key] = data[key]
    if _state["status"] == "running" and data.get("phase") in ("identifying", "building", "indexing"):
        _state["phase"] = data["phase"]


def _status_payload_locked():
    _sync_progress_locked()
    started = _state["started_at"]
    finished = _state["finished_at"]
    if started is None:
        elapsed = 0.0
    elif finished is not None:
        elapsed = max(0.0, round(finished - started, 1))
    else:
        elapsed = max(0.0, round(time.time() - started, 1))
    return {
        "boot_id": BOOT_ID,
        "status": _state["status"],
        "phase": _state["phase"],
        "batch_id": _state["batch_id"],
        "started_at": started,
        "finished_at": finished,
        "elapsed_s": elapsed,
        "total": _state["total"],
        "current": _state["current"],
        "current_book": _state["current_book"],
        "identified": list(_state["identified"]),
        "catalog_total": _state["catalog_total"],
        "missing_books": list(_state["missing_books"]),
        "books": list(_state["books"]),
        "reports": list(_state["reports"]),
        "logs": [scrub_text(line) for line in _state["logs"]],
        "error": scrub_text(_state["error"]),
        "can_auto_restart": can_auto_restart(),
        "restarting": bool(_state["restarting"]),
    }


def _build_command(batch_dir, out_dir):
    return [sys.executable, "-m", "retrieval.regbuild", "--pdf", str(batch_dir), "--out", str(out_dir)]


def _exit_process(code=RESTART_EXIT_CODE):
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _schedule_restart():
    def _worker():
        time.sleep(RESTART_DELAY_S)
        _exit_process(RESTART_EXIT_CODE)

    threading.Thread(target=_worker, name="regbuild-restart", daemon=True).start()


def _monitor(proc, progress_file):
    global _proc
    try:
        if proc.stdout is not None:
            try:
                for raw_line in proc.stdout:
                    line = scrub_text(raw_line.rstrip("\r\n"))
                    if not line:
                        continue
                    with _LOCK:
                        _state["logs"].append(line)
                        if len(_state["logs"]) > MAX_LOG_LINES:
                            del _state["logs"][:-MAX_LOG_LINES]
                        m = _PROGRESS_RE.match(line)
                        if m and not Path(progress_file).is_file():
                            _state["current"] = int(m.group(1))
                            _state["total"] = int(m.group(2))
                            _state["phase"] = "building"
                            _state["current_book"] = {
                                "dirname": m.group(3),
                                "code": m.group(3),
                                "name": m.group(3),
                                "stage": (m.group(4) or "识别中").strip(),
                            }
                        _sync_progress_locked()
            finally:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
        rc = proc.wait()
    except Exception as exc:
        with _LOCK:
            _state["status"] = "failed"
            _state["phase"] = "failed"
            _state["finished_at"] = time.time()
            _state["error"] = scrub_text(f"监控生成进程失败（{type(exc).__name__}）")
            if _proc is proc:
                _proc = None
        return

    trigger_restart = False
    with _LOCK:
        _sync_progress_locked()
        _state["finished_at"] = time.time()
        if _proc is proc:
            _proc = None
        if _state["cancel_requested"]:
            _state["status"] = "cancelled"
            _state["phase"] = "cancelled"
            _state["current_book"] = None
            _state["error"] = ""
        else:
            pf_data = {}
            pf_path = Path(progress_file)
            if pf_path.is_file():
                try:
                    pf_data = json.loads(pf_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pf_data = {}
            pf_errors = pf_data.get("errors") or []
            if rc != 0:
                _state["status"] = "failed"
                _state["phase"] = "failed"
                _state["current_book"] = None
                if pf_errors:
                    _state["error"] = scrub_text(str(pf_errors[0]))
                elif _state["logs"]:
                    _state["error"] = scrub_text(_state["logs"][-1])
                else:
                    _state["error"] = f"规范库生成失败（退出码 {rc}），请检查 PDF 与日志"
            elif pf_data and not _state["books"]:
                _state["status"] = "failed"
                _state["phase"] = "failed"
                _state["current_book"] = None
                if pf_errors:
                    _state["error"] = scrub_text(str(pf_errors[0]))
                else:
                    _state["error"] = "没有认出清单里的规范，请检查 PDF 版次"
            else:
                _state["status"] = "done"
                _state["phase"] = "done"
                _state["current_book"] = None
                _state["error"] = ""
                if can_auto_restart():
                    _state["restarting"] = True
                    trigger_restart = True
    if trigger_restart:
        _schedule_restart()


@router.post("/upload")
async def upload_pdfs(request: Request):
    global _last_batch_id
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供规范库生成")
    with _LOCK:
        if _state["status"] == "running":
            return _error(409, "regbuild_running", "规范库正在生成中，暂不能上传新文件")
        if _state["restarting"]:
            return _error(409, "regbuild_restarting", "规范库已生成，服务正在重启")

    form = await request.form()
    raw_batch_id = form.get("batch_id")
    created_new = False
    if raw_batch_id is not None and str(raw_batch_id).strip():
        batch_id = str(raw_batch_id).strip()
        batch_dir = _resolve_batch_dir(batch_id, must_exist=True)
        if batch_dir is None:
            return _error(400, "invalid_batch", "批次号无效或不存在")
    else:
        batch_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(4)
        batch_dir = pdf_upload_root() / batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        created_new = True

    uploads = [v for _, v in form.multi_items() if isinstance(v, StarletteUploadFile)]
    if not uploads:
        if created_new:
            try:
                batch_dir.rmdir()
            except OSError:
                pass
        return _error(400, "no_files", "请选择至少一个 PDF 文件")

    skipped = []
    saved_any = False
    for uf in uploads:
        safe_name = sanitize_pdf_name(uf.filename)
        if not safe_name:
            await uf.close()
            skipped.append({"name": str(uf.filename or ""), "reason": "仅支持 .pdf 文件"})
            continue
        dest = _unique_dest(batch_dir, safe_name)
        if dest.resolve().parent != batch_dir.resolve():
            await uf.close()
            skipped.append({"name": str(uf.filename or ""), "reason": "文件名不合法"})
            continue
        written = 0
        too_large = False
        try:
            with dest.open("wb") as out:
                while True:
                    chunk = await uf.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_PDF_BYTES:
                        too_large = True
                        break
                    out.write(chunk)
        finally:
            await uf.close()
        if too_large:
            try:
                dest.unlink()
            except OSError:
                pass
            if created_new and not saved_any:
                try:
                    batch_dir.rmdir()
                except OSError:
                    pass
            return _error(413, "file_too_large", "单个 PDF 文件不能超过 200 MB")
        if written == 0:
            try:
                dest.unlink()
            except OSError:
                pass
            skipped.append({"name": safe_name, "reason": "文件为空"})
            continue
        saved_any = True

    files, total_size = _list_batch_files(batch_dir)
    if not files:
        if created_new:
            try:
                batch_dir.rmdir()
            except OSError:
                pass
        return _error(400, "invalid_file_type", "仅接受非空的 PDF 文件（.pdf）", skipped=skipped)

    with _LOCK:
        _last_batch_id = batch_id
    return {"batch_id": batch_id, "files": files, "total_size": total_size, "skipped": skipped}


@router.post("/start")
async def start_regbuild(request: Request):
    global _proc, _monitor_thread
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供规范库生成")

    batch_id = ""
    raw = await request.body()
    if raw:
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            return _error(422, "invalid_body", "请求体必须是 JSON 对象")
        if not isinstance(body, dict):
            return _error(422, "invalid_body", "请求体必须是 JSON 对象")
        batch_id = str(body.get("batch_id") or "").strip()

    with _LOCK:
        if not batch_id:
            batch_id = _last_batch_id
        if _state["status"] == "running":
            return _error(409, "regbuild_running", "规范库正在生成中，请等待完成或先取消")
        if _state["restarting"]:
            return _error(409, "regbuild_restarting", "规范库已生成，服务正在重启")

    batch_dir = _resolve_batch_dir(batch_id, must_exist=True)
    if batch_dir is None:
        return _error(400, "no_pdfs", "请先选择并上传规范 PDF 文件")
    files, _ = _list_batch_files(batch_dir)
    if not files:
        return _error(400, "no_pdfs", "当前批次没有 PDF 文件，请重新选择上传")

    try:
        creds = config.credentials("GLM_API_KEY", "QWEN_API_KEY")
    except (OSError, ValueError):
        return _error(503, "settings_unavailable", "无法读取本机设置文件，请检查文件与权限")
    if not creds.get("GLM_API_KEY"):
        return _error(400, "keys_missing", "请先在设置中填写智谱 API Key")
    if config.EMBED_PROVIDER == "qwen" and not creds.get("QWEN_API_KEY"):
        return _error(400, "keys_missing", "当前嵌入提供方为百炼，请先在设置中填写百炼 API Key")

    out_dir = default_out_dir()
    progress_file = pdf_upload_root() / f"{batch_id}_progress.json"
    if progress_file.exists():
        try:
            progress_file.unlink()
        except OSError:
            pass

    cmd = _build_command(batch_dir, out_dir)
    env = os.environ.copy()
    env["APP_MODE"] = "local"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["REGBUILD_PROGRESS_FILE"] = str(progress_file)
    if not env.get("LOCAL_SETTINGS_FILE"):
        env["LOCAL_SETTINGS_FILE"] = str(config.settings_path())

    with _LOCK:
        if _state["status"] == "running":
            return _error(409, "regbuild_running", "规范库正在生成中，请等待完成或先取消")
        if _state["restarting"]:
            return _error(409, "regbuild_restarting", "规范库已生成，服务正在重启")
        _state.clear()
        _state.update(_empty_state())
        _state.update({
            "status": "running",
            "phase": "identifying",
            "batch_id": batch_id,
            "started_at": time.time(),
            "progress_file": str(progress_file),
        })
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(_REPO_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            _state["status"] = "failed"
            _state["phase"] = "failed"
            _state["finished_at"] = time.time()
            _state["error"] = scrub_text(f"无法启动规范库生成进程（{type(exc).__name__}）")
            return _error(500, "start_failed", _state["error"])
        _proc = proc
        thread = threading.Thread(target=_monitor, args=(proc, str(progress_file)), name="regbuild-monitor", daemon=True)
        _monitor_thread = thread
        thread.start()
        return _status_payload_locked()


@router.get("/status")
def regbuild_status():
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供规范库生成")
    with _LOCK:
        return _status_payload_locked()


@router.post("/cancel")
def cancel_regbuild():
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供规范库生成")
    with _LOCK:
        if _state["status"] != "running" or _proc is None:
            return _error(409, "not_running", "当前没有正在进行的规范库生成任务")
        _state["cancel_requested"] = True
        proc = _proc
        thread = _monitor_thread

    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        except OSError:
            pass
    if thread is not None and thread.is_alive():
        thread.join(timeout=3)

    with _LOCK:
        if _state["status"] == "running":
            _state["status"] = "cancelled"
            _state["phase"] = "cancelled"
            _state["finished_at"] = time.time()
            _state["current_book"] = None
            _state["error"] = ""
        return {"ok": True, **_status_payload_locked()}
