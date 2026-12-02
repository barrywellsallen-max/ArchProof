"""本地单用户版启动器；只依赖 Python 标准库。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
MIRROR = 'https://pypi.tuna.tsinghua.edu.cn/simple'
OFFICIAL = 'https://pypi.org/simple'
RESTART_EXIT_CODE = 75
UPDATE_EXIT_CODE = 76
LAUNCHER_ENV = 'ZHUCHA_LAUNCHER'
PORT_ENV = 'ZHUCHA_LAUNCHER_PORT'
NO_BROWSER_ENV = 'ZHUCHA_NO_BROWSER'
ROLLBACK_VERSION_ENV = 'ZHUCHA_UPDATE_ROLLBACK_VERSION'
ROLLBACK_DIR_ENV = 'ZHUCHA_UPDATE_ROLLBACK_DIR'
PRESERVED_TOP = frozenset({'agent_data', 'data', '.venv', 'logs', '.env'})
SKIP_BAT = '一键启动.bat'


def supported(version):
    return tuple(version[:2]) == (3, 12)


def requirement_hash(root):
    return hashlib.sha256((root / 'requirements.txt').read_bytes()).hexdigest()


def python_path(root):
    return root / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def install_dependencies(root):
    python = python_path(root)
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(root / '.venv')], check=True)
    marker = root / '.venv' / 'requirements.sha256'
    digest = requirement_hash(root)
    if marker.is_file() and marker.read_text().strip() == digest:
        print('依赖未变化，跳过安装', flush=True)
        return
    for source in (MIRROR, OFFICIAL):
        print(f'安装依赖，使用源：{source}', flush=True)
        result = subprocess.run([str(python), '-m', 'pip', 'install', '-r', 'requirements.txt', '--index-url', source], cwd=root)
        if result.returncode == 0:
            marker.write_text(digest, encoding='ascii')
            return
    raise RuntimeError('依赖安装失败，请检查网络后重试')


def ensure_frontend(root):
    if (root / 'web/dist/index.html').is_file():
        return
    npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
    if not npm:
        raise RuntimeError('请下载 Releases 页面的发布包，或安装 Node.js 20.19+ 后重试')
    for args in (['ci'], ['run', 'build']):
        subprocess.run([npm, *args], cwd=root / 'web', check=True)


def warn_libredwg(root):
    directory = Path(os.environ.get('LIBREDWG_DIR', str(root / 'tools/libredwg')))
    if not any((directory / name).is_file() for name in ('dwgread', 'dwgread.exe')):
        print('未找到 LibreDWG，图纸自查不可用，规范检索不受影响', flush=True)


def local_health(port):
    try:
        # 不经过系统 HTTP 代理，只探测回环地址。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=0.4) as response:
            data = json.load(response)
            return response.status == 200 and data.get('mode') == 'local' and data.get('status') == 'ok'
    except (OSError, ValueError):
        return False


def port_free(port):
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def select_port():
    # 先检查整个范围的已有实例，再找空闲端口，避免 8000 空闲却重复启动。
    for port in range(8000, 8011):
        if local_health(port):
            return port, True
    for port in range(8000, 8011):
        if port_free(port):
            return port, False
    raise RuntimeError('8000–8010 端口均被占用，请关闭占用程序后重试')


def stop_child(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def _wait_port_free(port, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_free(port):
            return
        time.sleep(0.1)


def _is_preserved(name):
    return name.lower() in PRESERVED_TOP


def _collect_program_files(base):
    """收集程序文件相对路径（POSIX），跳过数据、虚拟环境、日志目录及 __pycache__。"""
    files = set()
    base = Path(base)
    if not base.is_dir():
        return files
    for entry in base.iterdir():
        if _is_preserved(entry.name) or entry.name == '__pycache__':
            continue
        if entry.is_file() or entry.is_symlink():
            files.add(entry.name)
        elif entry.is_dir():
            for dirpath, dirnames, filenames in os.walk(entry):
                dirnames[:] = [d for d in dirnames if d != '__pycache__']
                for fname in filenames:
                    full = Path(dirpath) / fname
                    files.add(full.relative_to(base).as_posix())
    return files


def _copy_program_file(src, dst, rel):
    """复制单个程序文件；正在执行的 一键启动.bat 内容未变化时不覆盖。"""
    if rel == SKIP_BAT and dst.is_file():
        try:
            if dst.read_bytes() == src.read_bytes():
                return
        except OSError:
            pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _remove_pycache(root):
    for entry in Path(root).iterdir():
        if _is_preserved(entry.name) or not entry.is_dir():
            continue
        for dirpath, dirnames, _ in os.walk(entry, topdown=False):
            if Path(dirpath).name == '__pycache__':
                shutil.rmtree(dirpath, ignore_errors=True)


def _remove_empty_dirs(root):
    root = Path(root)
    for entry in list(root.iterdir()):
        if _is_preserved(entry.name) or not entry.is_dir():
            continue
        for dirpath, _, _ in os.walk(entry, topdown=False):
            p = Path(dirpath)
            try:
                if not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                pass


def backup_program_files(root, backup_dir):
    """把当前程序文件（不含数据、.venv、logs）完整备份到 backup_dir。"""
    root = Path(root)
    backup_dir = Path(backup_dir)
    tmp_dir = backup_dir.with_name(backup_dir.name + '.tmp')
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        for rel in sorted(_collect_program_files(root)):
            src = root / rel
            dst = tmp_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        os.replace(tmp_dir, backup_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def replace_program_files(root, source_dir):
    """用 source_dir 中的程序文件替换 root，删除已不存在的旧程序文件，保留数据与 .venv。"""
    root = Path(root)
    source_dir = Path(source_dir)
    old_files = _collect_program_files(root)
    new_files = _collect_program_files(source_dir)
    for rel in sorted(new_files):
        _copy_program_file(source_dir / rel, root / rel, rel)
    if os.name == 'nt':
        keep_keys = {rel.lower() for rel in new_files}
        obsolete = [rel for rel in old_files if rel.lower() not in keep_keys]
    else:
        obsolete = [rel for rel in old_files if rel not in new_files]
    for rel in sorted(obsolete):
        target = root / rel
        if target.exists() or target.is_symlink():
            target.unlink()
    _remove_pycache(root)
    _remove_empty_dirs(root)


def restore_backup(root, backup_dir):
    """从备份目录完整恢复旧版程序文件，保留数据与 .venv。"""
    replace_program_files(root, backup_dir)


def prune_old_backups(update_dir, keep_name):
    """只保留最近一次备份，删除更早的 backup_* 目录。"""
    update_dir = Path(update_dir)
    if not update_dir.is_dir():
        return
    for entry in update_dir.iterdir():
        if entry.is_dir() and entry.name.startswith('backup_') and entry.name != keep_name:
            shutil.rmtree(entry, ignore_errors=True)


def _write_last_result(update_dir, payload):
    update_dir = Path(update_dir)
    update_dir.mkdir(parents=True, exist_ok=True)
    target = update_dir / 'last_result.json'
    fd, tmp = tempfile.mkstemp(prefix='.result-', dir=update_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _cleanup_staging(update_dir):
    update_dir = Path(update_dir)
    for name in ('pending.json', 'download.zip', 'download.zip.part'):
        p = update_dir / name
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass
    staging = update_dir / 'staging'
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)


def _read_version_file(root):
    p = Path(root) / 'VERSION'
    try:
        if p.is_file():
            return p.read_text(encoding='utf-8').strip()
    except OSError:
        pass
    return 'unknown'


def apply_staged_update(root):
    """执行暂存更新：备份旧版 → 替换程序文件 → 清理旧备份；失败时自动回退并记录结果。

    返回 (ok, active_version, backup_dir, error_message)。
    """
    root = Path(root)
    update_dir = root / 'agent_data' / '_update'
    current_ver = _read_version_file(root)
    pending_path = update_dir / 'pending.json'
    backup_dir = None
    from_ver = current_ver
    to_ver = ''
    try:
        if not pending_path.is_file():
            raise RuntimeError('找不到待安装的更新描述文件')
        pending = json.loads(pending_path.read_text(encoding='utf-8'))
        from_ver = str(pending.get('from_version') or current_ver).strip() or current_ver
        to_ver = str(pending.get('to_version') or '').strip()
        staging_rel = str(pending.get('staging_dir') or '').strip()
        if not to_ver or not staging_rel:
            raise RuntimeError('更新描述文件缺少版本或暂存路径')
        staging = (update_dir / staging_rel).resolve()
        if not staging.is_relative_to(update_dir.resolve()) or not staging.is_dir():
            raise RuntimeError('暂存目录无效')
        if not ((staging / 'VERSION').is_file() and (staging / 'agent').is_dir()
                and (staging / SKIP_BAT).is_file() and (staging / 'scripts/local_launcher.py').is_file()):
            raise RuntimeError('暂存更新包结构不完整')
        if _read_version_file(staging) != to_ver:
            raise RuntimeError('暂存更新包版本号不匹配')

        backup_dir = update_dir / f'backup_{from_ver}'
        backup_program_files(root, backup_dir)
        replace_program_files(root, staging)
        if _read_version_file(root) != to_ver:
            raise RuntimeError('更新后版本号核对失败')

        _cleanup_staging(update_dir)
        last_result = update_dir / 'last_result.json'
        if last_result.exists():
            try:
                last_result.unlink()
            except OSError:
                pass
        prune_old_backups(update_dir, backup_dir.name)
        return True, to_ver, backup_dir, ''
    except Exception as exc:
        err_msg = str(exc) or type(exc).__name__
        if backup_dir is not None and backup_dir.is_dir():
            try:
                restore_backup(root, backup_dir)
            except Exception as restore_exc:
                err_msg = f'{err_msg}（恢复时出现异常：{restore_exc}）'
            else:
                # 备份已用于恢复且恢复成功，随即删除备份目录与更早残留备份。
                shutil.rmtree(backup_dir, ignore_errors=True)
                prune_old_backups(update_dir, '')
        _cleanup_staging(update_dir)
        restored = _read_version_file(root)
        if restored == 'unknown':
            restored = from_ver
        _write_last_result(update_dir, {
            'ok': False,
            'from_version': from_ver,
            'to_version': to_ver,
            'restored_version': restored,
            'message': f'更新失败，已恢复为 {restored}',
            'detail': err_msg,
            'at': time.time(),
        })
        return False, restored, backup_dir, err_msg


def reexec_launcher(root, port, rollback_version='', rollback_dir=None):
    """以新版启动器重新启动（POSIX 使用 os.execve，Windows 使用等效子进程调用以保持批处理窗口）。"""
    env = os.environ.copy()
    env[PORT_ENV] = str(port)
    env[NO_BROWSER_ENV] = '1'
    if rollback_version and rollback_dir is not None:
        env[ROLLBACK_VERSION_ENV] = str(rollback_version)
        env[ROLLBACK_DIR_ENV] = str(rollback_dir)
    else:
        env.pop(ROLLBACK_VERSION_ENV, None)
        env.pop(ROLLBACK_DIR_ENV, None)
    cmd = [sys.executable, str(Path(root) / 'scripts/local_launcher.py')]
    if os.name != 'nt':
        os.execve(sys.executable, cmd, env)
    return subprocess.call(cmd, cwd=root, env=env)


def serve(root, port, open_browser=True, on_ready=None):
    env = os.environ.copy()
    env['APP_MODE'] = 'local'
    env['PYTHONUTF8'] = '1'
    env[LAUNCHER_ENV] = '1'
    opened = not open_browser
    while True:
        # Windows Job Object 在本窗口意外关闭时也负责清理子进程。
        job = windows_job() if os.name == 'nt' else None
        child = subprocess.Popen([str(python_path(root)), '-m', 'uvicorn', 'agent.app:app', '--host', '127.0.0.1', '--port', str(port)], cwd=root, env=env)
        if job is not None:
            import ctypes
            if not ctypes.windll.kernel32.AssignProcessToJobObject(job, int(child._handle)):
                stop_child(child)
                ctypes.windll.kernel32.CloseHandle(job)
                raise RuntimeError('无法绑定后台进程到启动窗口')
        try:
            deadline = time.monotonic() + 60
            ready = False
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError('服务启动失败，请查看上面的错误信息')
                if local_health(port):
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=2) as response:
                        health = json.load(response)
                        if health.get('regulations', {}).get('source') == '未生成':
                            print('还没有规范库，可在网页中选择规范 PDF 文件夹生成（或在设置页操作）。详见 regulations/README.md', flush=True)
                    url = f'http://127.0.0.1:{port}'
                    if not opened:
                        print(f'已启动：{url}，关闭本窗口即退出', flush=True)
                        webbrowser.open(url)
                        opened = True
                    else:
                        print(f'已重启：{url}', flush=True)
                    ready = True
                    if on_ready is not None:
                        on_ready()
                    break
                time.sleep(0.3)
            if not ready:
                raise RuntimeError('等待服务就绪超过 60 秒，请查看上面的错误信息')
            code = child.wait()
        finally:
            stop_child(child)
            if job is not None:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(job)
        if code == RESTART_EXIT_CODE:
            print('规范库已生成，正在重启', flush=True)
            _wait_port_free(port)
            continue
        if code == UPDATE_EXIT_CODE:
            print('正在应用版本更新…', flush=True)
            _wait_port_free(port)
            ok, ver, backup_dir, err = apply_staged_update(root)
            if not ok:
                print(f'更新失败，已恢复为 {ver}：{err}', flush=True)
                continue
            print(f'已更新到 {ver}，正在重启启动器', flush=True)
            old_ver = backup_dir.name.removeprefix('backup_') if backup_dir else ''
            return reexec_launcher(root, port, rollback_version=old_ver, rollback_dir=backup_dir)
        return code


def windows_job():
    """以退出即终止的 Job 管理服务，无须业务进程配合。"""
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [('ProcessTime', ctypes.c_int64), ('JobTime', ctypes.c_int64), ('LimitFlags', wintypes.DWORD), ('Min', ctypes.c_size_t), ('Max', ctypes.c_size_t), ('Active', wintypes.DWORD), ('Affinity', ctypes.c_size_t), ('Priority', wintypes.DWORD), ('Scheduling', wintypes.DWORD)]
    class IO(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ('ReadOps', 'WriteOps', 'OtherOps', 'ReadBytes', 'WriteBytes', 'OtherBytes')]
    class Extended(ctypes.Structure):
        _fields_ = [('Basic', Basic), ('IO', IO), ('ProcessMemory', ctypes.c_size_t), ('JobMemory', ctypes.c_size_t), ('PeakProcess', ctypes.c_size_t), ('PeakJob', ctypes.c_size_t)]
    api = ctypes.windll.kernel32
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000
    if not handle or not api.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise RuntimeError('无法创建后台进程保护')
    return handle


def main():
    forced_port = os.environ.pop(PORT_ENV, '').strip()
    no_browser = os.environ.pop(NO_BROWSER_ENV, '').strip() == '1'
    rollback_ver = os.environ.pop(ROLLBACK_VERSION_ENV, '').strip()
    rollback_dir_str = os.environ.pop(ROLLBACK_DIR_ENV, '').strip()
    rollback_armed = [bool(forced_port and rollback_ver and rollback_dir_str)]

    def disarm_rollback():
        rollback_armed[0] = False

    try:
        if not supported(sys.version_info):
            raise RuntimeError('需要 Python 3.12：https://www.python.org/downloads/')
        os.chdir(ROOT)
        if forced_port:
            port = int(forced_port)
            _wait_port_free(port)
        else:
            port, reuse = select_port()
            if reuse:
                print(f'本地版已运行：http://127.0.0.1:{port}', flush=True)
                webbrowser.open(f'http://127.0.0.1:{port}')
                return 0
        install_dependencies(ROOT)
        ensure_frontend(ROOT)
        warn_libredwg(ROOT)
        return serve(ROOT, port, open_browser=not no_browser, on_ready=disarm_rollback)
    except KeyboardInterrupt:
        return 0
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        if rollback_armed[0] and rollback_dir_str and Path(rollback_dir_str).is_dir():
            try:
                rb_path = Path(rollback_dir_str)
                restore_backup(ROOT, rb_path)
                update_dir = ROOT / 'agent_data' / '_update'
                shutil.rmtree(rb_path, ignore_errors=True)
                prune_old_backups(update_dir, '')
                _cleanup_staging(update_dir)
                restored = _read_version_file(ROOT)
                if restored == 'unknown':
                    restored = rollback_ver
                _write_last_result(update_dir, {
                    'ok': False,
                    'restored_version': restored,
                    'message': f'更新失败，已恢复为 {restored}',
                    'detail': str(exc),
                    'at': time.time(),
                })
                print(f'新版启动失败，已恢复为 {restored}：{exc}', flush=True)
                return reexec_launcher(ROOT, int(forced_port))
            except Exception as rb_exc:
                print(f'回退旧版失败：{rb_exc}', flush=True)
        print(f'启动失败：{exc}', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
