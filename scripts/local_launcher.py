"""本地单用户版启动器；只依赖 Python 标准库。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
MIRROR = 'https://pypi.tuna.tsinghua.edu.cn/simple'
OFFICIAL = 'https://pypi.org/simple'
RESTART_EXIT_CODE = 75
LAUNCHER_ENV = 'ZHUCHA_LAUNCHER'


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


def serve(root, port):
    env = os.environ.copy()
    env['APP_MODE'] = 'local'
    env['PYTHONUTF8'] = '1'
    env[LAUNCHER_ENV] = '1'
    opened = False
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
    try:
        if not supported(sys.version_info):
            raise RuntimeError('需要 Python 3.12：https://www.python.org/downloads/')
        os.chdir(ROOT)
        port, reuse = select_port()
        if reuse:
            print(f'本地版已运行：http://127.0.0.1:{port}', flush=True)
            webbrowser.open(f'http://127.0.0.1:{port}')
            return 0
        install_dependencies(ROOT)
        ensure_frontend(ROOT)
        warn_libredwg(ROOT)
        return serve(ROOT, port)
    except KeyboardInterrupt:
        return 0
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f'启动失败：{exc}', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
