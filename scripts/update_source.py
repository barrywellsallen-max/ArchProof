# -*- coding: utf-8 -*-
"""源码运行方式独立更新脚本；只依赖 Python 标准库。"""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.error
from urllib.parse import urlsplit
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent.parent
RELEASES_API_URL = 'https://api.github.com/repos/barrywellsallen-max/ArchProof/releases/latest'
RELEASES_PAGE_URL = 'https://github.com/barrywellsallen-max/ArchProof/releases'
SOURCE_ZIP_TEMPLATE = 'https://github.com/barrywellsallen-max/ArchProof/archive/refs/tags/{tag}.zip'
MIRROR = 'https://pypi.tuna.tsinghua.edu.cn/simple'
OFFICIAL = 'https://pypi.org/simple'
CHECK_TIMEOUT_S = 10.0

PRESERVED_TOP = frozenset({'agent_data', 'data', '.venv', 'logs', 'tools', '.env', '.git'})
PRESERVED_SUBPATHS = frozenset({'web/node_modules'})
SKIP_BAT = '更新.bat'

_SEMVER_RE = re.compile(
    r'^[vV]?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)'
    r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
    r'(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$'
)


def supported(version):
    return tuple(version[:2]) == (3, 12)


def python_path(root):
    return Path(root) / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def read_current_version(root=ROOT):
    """优先从 agent/version.py 读取 VERSION，缺失时回退根目录 VERSION 文件。"""
    root = Path(root)
    ver_py = root / 'agent/version.py'
    if ver_py.is_file():
        try:
            tree = ast.parse(ver_py.read_text(encoding='utf-8'), filename=str(ver_py))
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id == 'VERSION':
                            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                                return node.value.value.strip()
        except (OSError, SyntaxError):
            pass
    ver_file = root / 'VERSION'
    if ver_file.is_file():
        try:
            return ver_file.read_text(encoding='utf-8').strip()
        except OSError:
            pass
    return ''


def parse_semver(raw):
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    m = _SEMVER_RE.fullmatch(text)
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4)
    if pre_raw is None:
        return (major, minor, patch, ())
    parsed = []
    for part in pre_raw.split('.'):
        if not part:
            return None
        if part.isdigit():
            if len(part) > 1 and part.startswith('0'):
                return None
            parsed.append((0, int(part)))
        else:
            parsed.append((1, part))
    return (major, minor, patch, tuple(parsed))


def normalize_version(raw):
    if not isinstance(raw, str):
        return ''
    text = raw.strip()
    if parse_semver(text) is not None and text[:1] in ('v', 'V'):
        return text[1:]
    return text


def compare_versions(current, latest):
    a = parse_semver(current)
    b = parse_semver(latest)
    if a is None or b is None:
        return None
    if a[:3] != b[:3]:
        return -1 if a[:3] < b[:3] else 1
    pa, pb = a[3], b[3]
    if not pa and not pb:
        return 0
    if not pa:
        return 1
    if not pb:
        return -1
    for ia, ib in zip(pa, pb):
        if ia == ib:
            continue
        return -1 if ia < ib else 1
    if len(pa) == len(pb):
        return 0
    return -1 if len(pa) < len(pb) else 1


def local_health(port):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=0.4) as response:
            data = json.load(response)
            return response.status == 200 and data.get('mode') == 'local' and data.get('status') == 'ok'
    except (OSError, ValueError):
        return False


def find_running_port():
    for port in range(8000, 8011):
        if local_health(port):
            return port
    return None


def _is_loopback(url):
    try:
        host = (urlsplit(url).hostname or '').lower()
    except ValueError:
        return False
    return host in ('127.0.0.1', 'localhost', '::1')


def fetch_latest_release(url=None, timeout=CHECK_TIMEOUT_S):
    target = url or (os.environ.get('ARCHPROOF_UPDATE_API_URL') or '').strip() or RELEASES_API_URL
    req = urllib.request.Request(
        target,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'ArchProof-SourceUpdater',
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if _is_loopback(target) else urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f'HTTP {resp.status}')
        data = json.load(resp)
    if not isinstance(data, dict):
        raise RuntimeError('返回内容不是 JSON 对象')
    return data


def download_source_zip(url, dest_path, timeout=60.0):
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part = dest_path.with_suffix(dest_path.suffix + '.part')
    if part.exists():
        part.unlink()
    req = urllib.request.Request(url, headers={'User-Agent': 'ArchProof-SourceUpdater'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if _is_loopback(url) else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f'下载失败（HTTP {resp.status}）')
            with part.open('wb') as out:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
        os.replace(part, dest_path)
    except Exception:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        raise


def _is_preserved_rel(rel_posix):
    parts = rel_posix.split('/')
    if not parts:
        return False
    if parts[0].lower() in PRESERVED_TOP:
        return True
    if any(p == '__pycache__' for p in parts):
        return True
    lower = rel_posix.lower()
    for sub in PRESERVED_SUBPATHS:
        if lower == sub or lower.startswith(sub + '/'):
            return True
    return False


def _collect_source_files(base):
    """收集可替换的源码文件相对路径（POSIX），保留数据、虚拟环境、日志、工具、node_modules 与 .git。"""
    files = set()
    base = Path(base)
    if not base.is_dir():
        return files
    for dirpath, dirnames, filenames in os.walk(base):
        rel_dir = Path(dirpath).relative_to(base).as_posix()
        kept_dirs = []
        for d in dirnames:
            child_rel = d if rel_dir == '.' else f'{rel_dir}/{d}'
            if not _is_preserved_rel(child_rel):
                kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in filenames:
            rel_file = fname if rel_dir == '.' else f'{rel_dir}/{fname}'
            if not _is_preserved_rel(rel_file):
                files.add(rel_file)
    return files


def _copy_file(src, dst, rel):
    if rel == SKIP_BAT and dst.is_file():
        try:
            if dst.read_bytes() == src.read_bytes():
                return
        except OSError:
            pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _remove_empty_dirs(root):
    root = Path(root)
    for dirpath, _, _ in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p == root:
            continue
        rel = p.relative_to(root).as_posix()
        if _is_preserved_rel(rel):
            continue
        try:
            if not any(p.iterdir()):
                p.rmdir()
        except OSError:
            pass


def _safe_extract_zip(zip_path, dest_dir):
    dest_dir = Path(dest_dir)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, 'r') as zf:
        for info in zf.infolist():
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise RuntimeError('源码包包含不允许的符号链接')
            raw = info.filename.replace('\\', '/')
            if not raw or raw.startswith('/') or '..' in Path(raw).parts:
                raise RuntimeError('源码包包含不安全路径')
            target = (dest_dir / raw).resolve()
            if not target.is_relative_to(dest_resolved):
                raise RuntimeError('源码包包含越界路径')
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, 'r') as src, target.open('wb') as out:
                    shutil.copyfileobj(src, out, length=256 * 1024)
    if (dest_dir / 'agent' / 'version.py').is_file():
        return dest_dir
    entries = [p for p in dest_dir.iterdir() if p.is_dir() and p.name != '__MACOSX']
    if len(entries) == 1:
        return entries[0]
    return dest_dir


def backup_source_files(root, backup_dir):
    root = Path(root)
    backup_dir = Path(backup_dir)
    tmp_dir = backup_dir.with_name(backup_dir.name + '.tmp')
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        for rel in sorted(_collect_source_files(root)):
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


def replace_source_files(root, source_dir):
    root = Path(root)
    source_dir = Path(source_dir)
    old_files = _collect_source_files(root)
    new_files = _collect_source_files(source_dir)
    for rel in sorted(new_files):
        _copy_file(source_dir / rel, root / rel, rel)
    if os.name == 'nt':
        keep_keys = {rel.lower() for rel in new_files}
        obsolete = [rel for rel in old_files if rel.lower() not in keep_keys]
    else:
        obsolete = [rel for rel in old_files if rel not in new_files]
    for rel in sorted(obsolete):
        target = root / rel
        if target.exists() or target.is_symlink():
            target.unlink()
    _remove_empty_dirs(root)


def update_via_git(root, tag_name):
    """在干净的 git 仓库中拉取标签并切换到目标版本标签（保守方式，不覆盖未提交改动）。"""
    root = Path(root)
    status = subprocess.run(
        ['git', 'status', '--porcelain'],
        cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    if status.returncode != 0:
        raise RuntimeError(f'检查 git 状态失败：{status.stderr.strip() or status.stdout.strip()}')
    dirty = [line for line in status.stdout.splitlines() if line.strip()]
    if dirty:
        listing = '\n'.join('  ' + line for line in dirty)
        raise RuntimeError(f'工作区存在未提交改动，已停止更新以避免覆盖：\n{listing}\n请先提交、暂存或还原改动后重试。')
    fetch = subprocess.run(
        ['git', 'fetch', '--tags', 'origin'],
        cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    if fetch.returncode != 0:
        raise RuntimeError(f'拉取标签失败：{fetch.stderr.strip() or fetch.stdout.strip()}；可手动执行 git fetch --tags origin && git checkout {tag_name}')
    verify = subprocess.run(
        ['git', 'rev-parse', '--verify', f'refs/tags/{tag_name}'],
        cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    if verify.returncode != 0:
        raise RuntimeError(f'未找到远端标签 {tag_name}；请检查网络或手动执行 git fetch --tags origin && git checkout {tag_name}')
    checkout = subprocess.run(
        ['git', 'checkout', tag_name],
        cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    if checkout.returncode != 0:
        raise RuntimeError(f'切换到标签 {tag_name} 失败：{checkout.stderr.strip() or checkout.stdout.strip()}')


def update_via_zip(root, current_ver, tag_name, latest_ver):
    """非 git 目录：下载对应标签源码 zip，备份旧程序文件、替换并删除备份与暂存；失败自动恢复并清理。"""
    root = Path(root)
    up_dir = root / 'agent_data' / '_update'
    zip_path = up_dir / 'source_download.zip'
    staging_dir = up_dir / 'source_staging'
    backup_dir = up_dir / f'backup_{current_ver or "old"}'
    zip_url = (os.environ.get('ARCHPROOF_SOURCE_ZIP_URL') or '').strip() or SOURCE_ZIP_TEMPLATE.format(tag=tag_name)

    def cleanup_temp():
        for p in (zip_path, zip_path.with_suffix('.zip.part')):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    backup_ready = False
    try:
        up_dir.mkdir(parents=True, exist_ok=True)
        cleanup_temp()
        print(f'正在下载源码包：{zip_url}', flush=True)
        download_source_zip(zip_url, zip_path)
        pkg_root = _safe_extract_zip(zip_path, staging_dir)
        if not ((pkg_root / 'agent' / 'version.py').is_file() and (pkg_root / 'requirements.txt').is_file() and (pkg_root / 'web').is_dir()):
            raise RuntimeError('下载的源码包结构不完整（缺少 agent/version.py、requirements.txt 或 web/）')
        pkg_ver = read_current_version(pkg_root)
        if pkg_ver and latest_ver and pkg_ver != latest_ver:
            raise RuntimeError(f'源码包版本号（{pkg_ver}）与目标版本（{latest_ver}）不一致')

        print('正在备份当前程序文件…', flush=True)
        backup_source_files(root, backup_dir)
        backup_ready = True

        print('正在替换程序文件…', flush=True)
        replace_source_files(root, pkg_root)
    except Exception as exc:
        if backup_ready and backup_dir.is_dir():
            print('替换失败，正在从备份恢复旧版…', flush=True)
            try:
                replace_source_files(root, backup_dir)
            except Exception as rb_exc:
                cleanup_temp()
                raise RuntimeError(f'更新失败（{exc}），自动恢复也出现异常（{rb_exc}），备份保留在 {backup_dir}')
            shutil.rmtree(backup_dir, ignore_errors=True)
        cleanup_temp()
        raise RuntimeError(f'源码包更新失败，已恢复旧版：{exc}；也可前往 {RELEASES_PAGE_URL} 手动下载替换')

    # 更新成功：清理备份与暂存目录
    shutil.rmtree(backup_dir, ignore_errors=True)
    cleanup_temp()


def install_python_deps(root):
    root = Path(root)
    py = python_path(root)
    req_file = root / 'requirements.txt'
    if not py.is_file() or not req_file.is_file():
        print('未找到 .venv 虚拟环境，跳过 Python 依赖安装（首次运行前请按文档建虚拟环境并安装 requirements.txt）', flush=True)
        return
    digest = hashlib.sha256(req_file.read_bytes()).hexdigest()
    marker = root / '.venv' / 'requirements.sha256'
    if marker.is_file() and marker.read_text(encoding='ascii', errors='ignore').strip() == digest:
        print('Python 依赖未变化，跳过安装', flush=True)
        return
    for source in (MIRROR, OFFICIAL):
        print(f'正在更新 Python 依赖，使用源：{source}', flush=True)
        res = subprocess.run([str(py), '-m', 'pip', 'install', '-r', 'requirements.txt', '--index-url', source], cwd=root)
        if res.returncode == 0:
            marker.write_text(digest, encoding='ascii')
            return
    raise RuntimeError('Python 依赖安装失败，请检查网络后手动运行：pip install -r requirements.txt')


def rebuild_frontend(root):
    root = Path(root)
    web_dir = root / 'web'
    if not (web_dir / 'package.json').is_file():
        return
    npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
    if not npm:
        print('提示：未检测到 Node.js / npm，已跳过前端重建；如需更新网页界面，请安装 Node.js 20.19+ 后在 web/ 目录执行 npm ci && npm run build', flush=True)
        return
    print('正在重建前端…', flush=True)
    for args in (['ci'], ['run', 'build']):
        res = subprocess.run([npm, *args], cwd=web_dir)
        if res.returncode != 0:
            raise RuntimeError(f'前端构建失败（npm {" ".join(args)}），请手动在 web/ 目录执行 npm ci && npm run build')


def run(root=ROOT, input_reader=input):
    root = Path(root)
    if not supported(sys.version_info):
        print('需要 Python 3.12：https://www.python.org/downloads/', flush=True)
        return 1

    running = find_running_port()
    if running is not None:
        print(f'检测到程序正在运行（端口 {running}），请先关闭程序再更新', flush=True)
        return 1

    current_ver = read_current_version(root)
    if not current_ver:
        print('无法读取当前版本号（缺少 agent/version.py），请检查程序目录', flush=True)
        return 1

    print(f'当前版本：v{current_ver}，正在检查最新版本…', flush=True)
    try:
        release = fetch_latest_release()
    except (OSError, RuntimeError, ValueError, urllib.error.URLError) as exc:
        print(f'检查更新失败（{exc}），请稍后再试或前往 {RELEASES_PAGE_URL} 手动更新', flush=True)
        return 1

    tag_name = str(release.get('tag_name') or '').strip()
    latest_ver = normalize_version(tag_name)
    cmp_val = compare_versions(current_ver, tag_name)
    if cmp_val is None:
        print(f'无法判断最新标签「{tag_name}」的版本号，请前往 {RELEASES_PAGE_URL} 手动更新', flush=True)
        return 1
    if cmp_val >= 0:
        print(f'当前已是最新版本（v{current_ver}），无需更新', flush=True)
        return 0

    print(f'发现新版本：v{latest_ver}（标签 {tag_name}）', flush=True)
    answer = (input_reader(f'确认从 v{current_ver} 更新到 v{latest_ver}？输入 y 确认：') or '').strip().lower()
    if answer != 'y':
        print('已取消更新', flush=True)
        return 0

    try:
        if (root / '.git').exists():
            update_via_git(root, tag_name)
        else:
            update_via_zip(root, current_ver, tag_name, latest_ver)
        install_python_deps(root)
        rebuild_frontend(root)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f'更新失败：{exc}', flush=True)
        return 1

    print(f'已更新到 {latest_ver}，请重新启动', flush=True)
    return 0


def main():
    try:
        return run(ROOT)
    except KeyboardInterrupt:
        print('\n已取消更新', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
