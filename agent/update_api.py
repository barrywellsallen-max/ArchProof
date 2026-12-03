# -*- coding: utf-8 -*-
"""版本检查（本地设置页与在线后台主管理员）与本地发布包一键更新接口。

只在用户主动点击按钮时联网，服务启动时不发起任何检查请求。
本地模式（APP_MODE=local）发布包使用启动器更新；Docker 配置 updater 时使用隔离更新容器。
发布包下载后严格校验 SHA-256 与压缩包结构，准备好后以约定退出码 76 交由启动器备份替换。
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
import zipfile

import httpx
from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from retrieval import config
from . import mode, version as app_version

update_router = APIRouter(prefix="/api/update")
local_update_router = APIRouter(prefix="/api/local/update")

UPDATE_EXIT_CODE = 76
CHECK_TIMEOUT_S = 10.0
RESTART_DELAY_S = 1.5
BOOT_ID = secrets.token_hex(6)
CHECK_FAIL_MESSAGE = "检查失败，请稍后再试，或到 GitHub Releases 页面查看"

_SHA256_DIGEST_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$", re.IGNORECASE)
_SHA256_LINE_RE = re.compile(r"(?i)SHA-?256\s*[：:]\s*([0-9a-fA-F]{64})\b")
_LOCK = threading.Lock()
_worker_thread = None
_cancel_event = threading.Event()
_cleanup_done = False
_leftover_warning = ""


def _error(status, code, detail, **extra):
    return JSONResponse({"code": code, "detail": detail, **extra}, status_code=status)


def releases_api_url() -> str:
    custom = (os.environ.get("ARCHPROOF_UPDATE_API_URL") or "").strip()
    return custom or app_version.RELEASES_API_URL


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _download_url_allowed(url: str) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    if parsed.scheme == "https" and bool(parsed.hostname):
        return True
    # 仅在显式指向本机测试发布接口时允许回环 HTTP 下载。
    if os.environ.get("ARCHPROOF_UPDATE_API_URL") and parsed.scheme == "http" and _is_loopback_url(url):
        return True
    return False


def update_root(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else config.ROOT
    return base / "agent_data" / "_update"


def _empty_state():
    return {
        "status": "idle",
        "phase": "idle",
        "target_version": "",
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "percent": 0,
        "message": "",
        "error": "",
        "started_at": None,
        "finished_at": None,
    }


_state = _empty_state()


def reset_state():
    """供测试重置进程内更新状态。"""
    global _worker_thread, _cleanup_done, _leftover_warning
    _cancel_event.set()
    thread = None
    with _LOCK:
        thread = _worker_thread
        _worker_thread = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=3)
    _cancel_event.clear()
    with _LOCK:
        _cleanup_done = False
        _leftover_warning = ""
        _state.clear()
        _state.update(_empty_state())


def select_windows_asset(assets) -> dict | None:
    """从 GitHub Release assets 列表中选择 Windows 发布包 zip。"""
    if not isinstance(assets, list):
        return None
    preferred = []
    fallback = []
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        lower = name.lower()
        if lower.endswith("-win64.zip") and lower.startswith("archproof-local-"):
            preferred.append(item)
        elif lower.endswith("win64.zip"):
            fallback.append(item)
    chosen = (preferred or fallback or [None])[0]
    if chosen is None:
        return None
    raw_size = chosen.get("size")
    try:
        size = max(0, int(raw_size)) if raw_size is not None else 0
    except (TypeError, ValueError):
        size = 0
    return {
        "name": str(chosen.get("name") or "").strip(),
        "download_url": str(chosen.get("browser_download_url") or "").strip(),
        "size": size,
        "digest": str(chosen.get("digest") or "").strip(),
    }


def extract_sha256(asset: dict | None, release_notes: str = "") -> str:
    """优先取 GitHub 资产 digest，其次解析发布说明中的 SHA-256 行；缺失或格式无效返回空串。"""
    if isinstance(asset, dict):
        digest = str(asset.get("digest") or "").strip()
        if digest:
            m = _SHA256_DIGEST_RE.fullmatch(digest)
            if m:
                return m.group(1).lower()
    if isinstance(release_notes, str) and release_notes:
        asset_name = str(asset.get("name") or "").strip() if isinstance(asset, dict) else ""
        matched_lines = []
        for line in release_notes.splitlines():
            m = _SHA256_LINE_RE.search(line)
            if m:
                matched_lines.append((line, m.group(1).lower()))
        if matched_lines:
            if asset_name:
                for line, digest in matched_lines:
                    if asset_name in line:
                        return digest
            return matched_lines[-1][1]
    return ""


def _http_get_release(url: str, timeout: float = CHECK_TIMEOUT_S) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"ArchProof/{app_version.VERSION}",
    }
    trust_env = not _is_loopback_url(url)
    with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=trust_env) as client:
        response = client.get(url, headers=headers)
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("invalid_json")
    return data


def _docker_updater_enabled():
    return mode.is_local() and app_version.runtime_kind(config.ROOT) == "docker" and bool(os.environ.get("ARCHPROOF_UPDATER_URL"))


def _docker_request(path, body=None):
    token = (Path(os.environ.get("AGENT_DB", "/data/agent.db")).parent / "_update/updater_token").read_text(encoding="utf-8").strip()
    url = os.environ["ARCHPROOF_UPDATER_URL"].rstrip("/") + path
    with httpx.Client(timeout=10, trust_env=False) as client:
        response = client.request("GET" if body is None else "POST", url,
                                  headers={"X-ArchProof-Updater-Token": token}, json=body)
        response.raise_for_status()
        return response.json()


def _docker_reachable():
    if not _docker_updater_enabled():
        return False
    try:
        return _docker_request("/health?ack_result=1").get("ok") is True
    except Exception:
        return False


def _build_check_payload(data: dict, runtime: str, cur_mode: str) -> dict:
    tag_name = str(data.get("tag_name") or "").strip()
    latest_version = app_version.normalize_version(tag_name)
    current = app_version.VERSION
    cmp_val = app_version.compare_versions(current, tag_name)
    if cmp_val is None:
        has_update = None
        version_status = "unknown"
    elif cmp_val < 0:
        has_update = True
        version_status = "update_available"
    else:
        has_update = False
        version_status = "up_to_date"
    published_at = str(data.get("published_at") or "").strip()
    release_notes = str(data.get("body") or "")
    release_url = str(data.get("html_url") or "").strip() or app_version.RELEASES_PAGE_URL
    asset = select_windows_asset(data.get("assets"))
    asset_out = None
    if asset is not None:
        sha256 = extract_sha256(asset, release_notes)
        asset_out = {
            "name": asset["name"],
            "download_url": asset["download_url"],
            "size": asset["size"],
            "sha256": sha256,
        }
    can_auto = cur_mode == "local" and runtime == "release"
    if cur_mode == "local" and runtime == "docker":
        can_auto = _docker_reachable()
    return {
        "ok": True,
        "current_version": current,
        "latest_version": latest_version,
        "tag_name": tag_name,
        "has_update": has_update,
        "version_status": version_status,
        "published_at": published_at,
        "release_notes": release_notes,
        "release_url": release_url,
        "asset": asset_out,
        "runtime": runtime,
        "can_auto_update": can_auto,
        "update_steps": app_version.update_instructions(runtime, cur_mode),
    }


def check_for_updates() -> dict:
    """向 GitHub Releases 查询最新版本；任何网络或解析失败均返回友好错误，不抛异常。"""
    cur_mode = mode.app_mode()
    runtime = app_version.runtime_kind(config.ROOT)
    can_auto = cur_mode == "local" and runtime == "release"
    try:
        data = _http_get_release(releases_api_url(), timeout=CHECK_TIMEOUT_S)
        return _build_check_payload(data, runtime, cur_mode)
    except Exception:
        if cur_mode == "local" and runtime == "docker":
            can_auto = _docker_reachable()
        return {
            "ok": False,
            "message": CHECK_FAIL_MESSAGE,
            "current_version": app_version.VERSION,
            "runtime": runtime,
            "can_auto_update": can_auto,
            "release_url": app_version.RELEASES_PAGE_URL,
            "update_steps": app_version.update_instructions(runtime, cur_mode),
        }


def _read_last_result(root: Path | None = None) -> dict | None:
    path = update_root(root) / "last_result.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _clear_last_result(root: Path | None = None):
    path = update_root(root) / "last_result.json"
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _status_payload_locked() -> dict:
    cur_mode = mode.app_mode()
    runtime = app_version.runtime_kind(config.ROOT)
    return {
        "boot_id": BOOT_ID,
        "current_version": app_version.VERSION,
        "runtime": runtime,
        "can_auto_update": cur_mode == "local" and runtime == "release",
        "status": _state["status"],
        "phase": _state["phase"],
        "target_version": _state["target_version"],
        "downloaded_bytes": _state["downloaded_bytes"],
        "total_bytes": _state["total_bytes"],
        "percent": _state["percent"],
        "message": _state["message"],
        "error": _state["error"],
        "last_result": _read_last_result(config.ROOT),
        "leftover_warning": _leftover_warning,
        "update_steps": app_version.update_instructions(runtime, cur_mode),
    }


def _version_consistent(root: Path) -> bool:
    """检查发布包根目录 VERSION（若存在）是否与代码 VERSION 一致，用于识别更新中途断电等半更新状态。"""
    ver_file = root / "VERSION"
    if not ver_file.is_file():
        return True
    try:
        return ver_file.read_text(encoding="utf-8").strip() == app_version.VERSION
    except OSError:
        return False


def _has_update_leftovers(up_dir: Path) -> bool:
    if not up_dir.is_dir():
        return False
    for entry in up_dir.iterdir():
        if entry.name == "last_result.json":
            continue
        return True
    return False


def cleanup_on_healthy(health_payload: dict, root: Path | None = None) -> None:
    """新版（或当前版本）经 /api/health 确认正常运行后，清理 agent_data/_update/ 中的备份与暂存文件。

    - 仅在本地模式执行；每次启动最多执行一次。
    - 若程序处于正常状态（status == ok、version 等于当前代码版本且 VERSION 文件一致），清理全部备份与暂存，
      失败只记日志、不影响启动与使用（下次启动重试）。
    - 若检测到上次更新遗留且当前版本状态不一致，保留备份与暂存，并在设置页提示。
    """
    global _cleanup_done, _leftover_warning
    if not mode.is_local():
        return
    with _LOCK:
        if _cleanup_done:
            return
        if _state["status"] in ("downloading", "verifying", "preparing", "restarting"):
            return
        _cleanup_done = True
    base = Path(root) if root is not None else Path(config.ROOT)
    up_dir = update_root(base)
    if not up_dir.is_dir():
        return
    if not _has_update_leftovers(up_dir):
        return
    healthy = (
        isinstance(health_payload, dict)
        and health_payload.get("status") == "ok"
        and health_payload.get("version") == app_version.VERSION
        and _version_consistent(base)
    )
    if not healthy:
        with _LOCK:
            _leftover_warning = "检测到上次更新遗留文件且当前版本状态异常，已保留 agent_data/_update/ 中的备份文件，请检查版本或手动重新安装"
        print(f"[update] {_leftover_warning}", flush=True)
        return
    errors = []
    for entry in list(up_dir.iterdir()):
        # 保留回退失败结果文件供设置页展示“更新失败，已恢复为 x.y.z”，其余备份与暂存一律清空。
        if entry.name == "last_result.json":
            last = _read_last_result(base)
            if isinstance(last, dict) and last.get("ok") is False:
                continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as exc:
            errors.append(f"{entry.name}: {exc}")
    if errors:
        print(f"[update] 清理更新备份或暂存失败（不影响使用，下次启动将重试）：{'; '.join(errors)}", flush=True)


def _safe_extract_zip(zip_path: Path, dest_dir: Path, cancel_event: threading.Event) -> Path:
    """安全解压发布包到 dest_dir，防路径穿越与符号链接，并返回包根目录。"""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if cancel_event.is_set():
                raise _CancelledError()
            # 拒绝符号链接，防止替换时写入目标目录外。
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise ValueError("更新包包含不允许的符号链接")
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or raw_name.startswith("/") or ".." in Path(raw_name).parts:
                raise ValueError("更新包包含不安全路径")
            target = (dest_dir / raw_name).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError("更新包包含越界路径")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=256 * 1024)
    if (dest_dir / "VERSION").is_file():
        return dest_dir
    entries = [p for p in dest_dir.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest_dir


def validate_staging_dir(pkg_root: Path, expected_version: str) -> None:
    """校验解压后的暂存包结构与版本号。"""
    ver_file = pkg_root / "VERSION"
    agent_dir = pkg_root / "agent"
    bat_file = pkg_root / "一键启动.bat"
    launcher_file = pkg_root / "scripts" / "local_launcher.py"
    if not (ver_file.is_file() and agent_dir.is_dir() and bat_file.is_file() and launcher_file.is_file()):
        raise ValueError("更新包结构不完整（缺少 VERSION、agent/、一键启动.bat 或启动器），已中止更新，请手动下载")
    pkg_ver = ver_file.read_text(encoding="utf-8").strip()
    if pkg_ver != expected_version:
        raise ValueError(f"更新包版本号（{pkg_ver}）与发布标签（{expected_version}）不一致，已中止更新，请手动下载")


def _compute_sha256(file_path: Path, cancel_event: threading.Event) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            if cancel_event.is_set():
                raise _CancelledError()
            chunk = f.read(256 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _download_asset(url: str, dest: Path, expected_size: int, cancel_event: threading.Event) -> None:
    headers = {"User-Agent": f"ArchProof/{app_version.VERSION}"}
    trust_env = not _is_loopback_url(url)
    timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    if part.exists():
        part.unlink()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=trust_env) as client:
            with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code != 200:
                    raise ValueError(f"下载失败（HTTP {resp.status_code}），请稍后再试或手动下载")
                total = expected_size
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total = int(cl)
                with _LOCK:
                    _state["total_bytes"] = total
                downloaded = 0
                with part.open("wb") as out:
                    for chunk in resp.iter_bytes(chunk_size=64 * 1024):
                        if cancel_event.is_set():
                            raise _CancelledError()
                        if not chunk:
                            continue
                        out.write(chunk)
                        downloaded += len(chunk)
                        pct = int(min(99, downloaded * 100 // total)) if total > 0 else 0
                        with _LOCK:
                            _state["downloaded_bytes"] = downloaded
                            _state["percent"] = pct
        if cancel_event.is_set():
            raise _CancelledError()
        os.replace(part, dest)
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        raise


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".update-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _exit_process(code: int = UPDATE_EXIT_CODE):
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _schedule_update_exit():
    def _worker():
        time.sleep(RESTART_DELAY_S)
        _exit_process(UPDATE_EXIT_CODE)

    threading.Thread(target=_worker, name="app-update-restart", daemon=True).start()


class _CancelledError(Exception):
    pass


def _cleanup_temp(up_dir: Path):
    for name in ("download.zip", "download.zip.part", "pending.json"):
        p = up_dir / name
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass
    staging = up_dir / "staging"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)


def _run_update(root: Path):
    global _worker_thread
    up_dir = update_root(root)
    zip_path = up_dir / "download.zip"
    staging_dir = up_dir / "staging"
    trigger_restart = False
    try:
        if _cancel_event.is_set():
            raise _CancelledError()
        with _LOCK:
            _state["message"] = "正在获取最新版本信息…"
        try:
            release = _http_get_release(releases_api_url(), timeout=CHECK_TIMEOUT_S)
        except Exception:
            raise ValueError("无法获取最新版本信息，请检查网络或到 GitHub Releases 页面手动下载")

        tag_name = str(release.get("tag_name") or "").strip()
        target_version = app_version.normalize_version(tag_name)
        cmp_val = app_version.compare_versions(app_version.VERSION, tag_name)
        if cmp_val is None:
            raise ValueError("最新标签不是标准语义化版本，无法自动更新，请到 GitHub Releases 页面手动下载")
        if cmp_val >= 0:
            raise ValueError(f"当前已是最新版本（v{app_version.VERSION}），无需更新")

        release_notes = str(release.get("body") or "")
        asset = select_windows_asset(release.get("assets"))
        if asset is None or not _download_url_allowed(asset["download_url"]):
            raise ValueError("当前发布未找到可用的 Windows 发布包，请到 GitHub Releases 页面手动下载")

        expected_sha = extract_sha256(asset, release_notes)
        if not expected_sha:
            raise ValueError("发布信息缺少 SHA-256 校验值，已中止更新，请到 GitHub Releases 页面手动下载")

        with _LOCK:
            _state["target_version"] = target_version
            _state["total_bytes"] = asset["size"]
            _state["message"] = f"正在下载 v{target_version}…"

        up_dir.mkdir(parents=True, exist_ok=True)
        _cleanup_temp(up_dir)
        _download_asset(asset["download_url"], zip_path, asset["size"], _cancel_event)

        with _LOCK:
            _state["status"] = "verifying"
            _state["phase"] = "verifying"
            _state["percent"] = 100
            _state["message"] = "正在校验安装包 SHA-256…"

        actual_sha = _compute_sha256(zip_path, _cancel_event)
        if actual_sha != expected_sha:
            raise ValueError("安装包 SHA-256 校验不一致，已中止更新，请到 GitHub Releases 页面手动下载")

        with _LOCK:
            _state["status"] = "preparing"
            _state["phase"] = "preparing"
            _state["message"] = "正在解压并校验更新包结构…"

        pkg_root = _safe_extract_zip(zip_path, staging_dir, _cancel_event)
        validate_staging_dir(pkg_root, target_version)

        if _cancel_event.is_set():
            raise _CancelledError()

        rel_staging = pkg_root.resolve().relative_to(up_dir.resolve()).as_posix()
        _write_json_atomic(
            up_dir / "pending.json",
            {
                "from_version": app_version.VERSION,
                "to_version": target_version,
                "staging_dir": rel_staging,
                "prepared_at": time.time(),
            },
        )
        try:
            if zip_path.exists():
                zip_path.unlink()
        except OSError:
            pass

        with _LOCK:
            _state["status"] = "restarting"
            _state["phase"] = "restarting"
            _state["message"] = f"更新包 v{target_version} 已准备就绪，程序正在重启…"
            _state["finished_at"] = time.time()
            trigger_restart = True
    except _CancelledError:
        _cleanup_temp(up_dir)
        with _LOCK:
            _state["status"] = "cancelled"
            _state["phase"] = "cancelled"
            _state["message"] = "已取消更新"
            _state["error"] = ""
            _state["finished_at"] = time.time()
    except Exception as exc:
        _cleanup_temp(up_dir)
        msg = str(exc) if isinstance(exc, ValueError) else f"更新准备失败（{type(exc).__name__}），请到 GitHub Releases 页面手动下载"
        with _LOCK:
            _state["status"] = "failed"
            _state["phase"] = "failed"
            _state["error"] = msg
            _state["message"] = ""
            _state["finished_at"] = time.time()
    finally:
        with _LOCK:
            if _worker_thread is threading.current_thread():
                _worker_thread = None

    if trigger_restart:
        _schedule_update_exit()


@update_router.get("/check")
async def check_update():
    return await run_in_threadpool(check_for_updates)


@local_update_router.get("/status")
def update_status():
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供更新状态")
    if _docker_updater_enabled():
        with _LOCK:
            payload = _status_payload_locked()
        # 打开页面只读共享状态文件，不联网探测 updater。
        try:
            root = Path(os.environ.get("AGENT_DB", "/data/agent.db")).parent / "_update"
            payload.update(json.loads((root / "docker_status.json").read_text(encoding="utf-8")))
            payload["last_result"] = json.loads((root / "last_result.json").read_text(encoding="utf-8")) if (root / "last_result.json").exists() else None
            if payload["status"] == "completed" and payload["target_version"] == app_version.VERSION:
                # 新版已运行，不在每次打开设置页时重复展示成功结果。
                payload.update(_empty_state(), last_result=None)
        except (OSError, ValueError):
            pass
        return payload
    with _LOCK:
        return _status_payload_locked()


@local_update_router.post("/start")
def start_update():
    global _worker_thread
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供一键更新")
    if _docker_updater_enabled():
        try:
            release = _http_get_release(releases_api_url())
            target = app_version.normalize_version(release.get("tag_name"))
            if app_version.compare_versions(app_version.VERSION, target) != -1:
                return _error(400, "no_update", "没有可更新的新版本")
            return {**_status_payload_locked(), **_docker_request("/start", {"version": target})}
        except Exception:
            return _error(502, "updater_unavailable", "无法启动 Docker 更新，请手动执行 docker compose -f docker-compose.local.yml pull 与 docker compose -f docker-compose.local.yml up -d；可用 ARCHPROOF_IMAGE_REPO 更换镜像源")
    if app_version.runtime_kind(config.ROOT) != "release":
        return _error(400, "not_release_runtime", "仅发布包运行方式支持一键更新，请按页面说明手动更新")
    with _LOCK:
        if _state["status"] in ("downloading", "verifying", "preparing", "restarting"):
            return _error(409, "update_running", "正在执行更新，请稍候")
        _cancel_event.clear()
        _clear_last_result(config.ROOT)
        _state.clear()
        _state.update(_empty_state())
        _state.update({
            "status": "downloading",
            "phase": "downloading",
            "started_at": time.time(),
            "message": "正在准备下载…",
        })
        root = Path(config.ROOT)
        t = threading.Thread(target=_run_update, args=(root,), name="app-update-worker", daemon=True)
        _worker_thread = t
        t.start()
        return _status_payload_locked()


@local_update_router.post("/cancel")
def cancel_update():
    if not mode.is_local():
        return _error(404, "not_local_mode", "仅本地模式提供取消更新")
    with _LOCK:
        st = _state["status"]
        if st == "restarting":
            return _error(409, "cannot_cancel", "更新已准备就绪，程序正在重启，无法取消")
        if st not in ("downloading", "verifying", "preparing"):
            return _error(409, "not_running", "当前没有正在进行的更新")
        _cancel_event.set()
        thread = _worker_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)
    with _LOCK:
        if _state["status"] in ("downloading", "verifying", "preparing"):
            _state["status"] = "cancelled"
            _state["phase"] = "cancelled"
            _state["message"] = "已取消更新"
            _state["error"] = ""
            _state["finished_at"] = time.time()
        return {"ok": True, **_status_payload_locked()}
