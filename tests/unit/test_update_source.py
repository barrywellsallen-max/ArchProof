# -*- coding: utf-8 -*-
"""源码运行独立更新脚本单元测试（全部替身，不真实联网）。"""
import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

from scripts import update_source as updater

ROOT = Path(__file__).resolve().parents[2]


def _make_source_zip(version: str, files: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    prefix = f'ArchProof-{version}/'
    base = {
        'agent/version.py': f'VERSION = "{version}"\n'.encode('utf-8'),
        'requirements.txt': b'fastapi==0.1.0\n',
        'web/package.json': b'{"name":"web"}\n',
        'scripts/update_source.py': b'# new updater\n',
        '更新.bat': b'@echo off\r\n',
    }
    if files:
        base.update(files)
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for rel, content in base.items():
            zf.writestr(prefix + rel, content)
    return buf.getvalue()


def _seed_tree(root: Path, version: str, extra: dict[str, bytes] | None = None):
    files = {
        'agent/version.py': f'VERSION = "{version}"\n'.encode('utf-8'),
        'agent/old_only.py': b'# old only\n',
        'requirements.txt': b'fastapi==0.1.0\n',
        'web/package.json': b'{"name":"web"}\n',
        'scripts/update_source.py': b'# old updater\n',
        '更新.bat': b'@echo off\r\n',
        'agent_data/agent.db': b'db-data',
        'agent_data/local_settings.json': b'{"keep":true}',
        'data/regulations/book.txt': b'reg-data',
        '.venv/keep.txt': b'venv-data',
        'logs/app.log': b'log-data',
        'tools/libredwg/dwgread.exe': b'bin-data',
        'web/node_modules/pkg/index.js': b'module.exports = 1;',
    }
    if extra:
        files.update(extra)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)


class SourceUpdaterTests(unittest.TestCase):
    def _run_capture(self, root: Path, answer: str = 'y'):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = updater.run(root, input_reader=lambda _prompt: answer)
        return rc, out.getvalue()

    def test_entry_scripts_contract(self):
        bat = (ROOT / '更新.bat').read_bytes()
        bat_text = bat.decode('ascii')
        self.assertEqual(len(bat.splitlines()), 1)
        self.assertIn('scripts\\update_source.py', bat_text)
        sh = (ROOT / 'update.sh').read_text(encoding='utf-8')
        self.assertNotIn('\r', sh)
        self.assertIn('scripts/update_source.py', sh)
        if updater.os.name == 'nt':
            git_exe = shutil.which('git')
            bash = Path(git_exe).resolve().parents[1] / 'bin' / 'bash.exe' if git_exe else None
        else:
            found = shutil.which('bash')
            bash = Path(found) if found else None
        if bash and bash.is_file():
            res = subprocess.run([str(bash), '-n', 'update.sh'], cwd=ROOT, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_rejects_when_app_is_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            with mock.patch.object(updater, 'find_running_port', return_value=8000), \
                    mock.patch.object(updater, 'fetch_latest_release', side_effect=AssertionError('运行中不得联网')):
                rc, out = self._run_capture(root)
            self.assertEqual(rc, 1)
            self.assertIn('请先关闭程序再更新', out)
            self.assertEqual(updater.read_current_version(root), '0.1.0')

    def test_up_to_date_changes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            with mock.patch.object(updater, 'find_running_port', return_value=None), \
                    mock.patch.object(updater, 'fetch_latest_release', return_value={'tag_name': 'v0.1.0'}):
                rc, out = self._run_capture(root)
            after = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            self.assertEqual(rc, 0)
            self.assertIn('已是最新版本', out)
            self.assertEqual(before, after)

    def test_git_dirty_worktree_stops_and_lists_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            (root / '.git').mkdir()
            dirty_result = mock.Mock(returncode=0, stdout=' M agent/app.py\n?? notes.txt\n', stderr='')
            with mock.patch.object(updater, 'find_running_port', return_value=None), \
                    mock.patch.object(updater, 'fetch_latest_release', return_value={'tag_name': 'v0.1.1'}), \
                    mock.patch.object(updater.subprocess, 'run', return_value=dirty_result) as run_mock:
                rc, out = self._run_capture(root, answer='y')
            self.assertEqual(rc, 1)
            self.assertIn('未提交改动', out)
            self.assertIn('agent/app.py', out)
            self.assertIn('notes.txt', out)
            self.assertEqual(run_mock.call_count, 1)

    def test_git_clean_updates_to_tag_and_tolerates_missing_node(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            (root / '.git').mkdir()
            py = updater.python_path(root)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.touch()

            calls = []

            def fake_run(cmd, **_kwargs):
                calls.append(cmd)
                if cmd[:2] == ['git', 'status']:
                    return mock.Mock(returncode=0, stdout='', stderr='')
                if cmd[:2] == ['git', 'fetch']:
                    return mock.Mock(returncode=0, stdout='', stderr='')
                if cmd[:2] == ['git', 'rev-parse']:
                    return mock.Mock(returncode=0, stdout='abc123\n', stderr='')
                if cmd[:2] == ['git', 'checkout']:
                    return mock.Mock(returncode=0, stdout='', stderr='')
                if '-m' in cmd and 'pip' in cmd:
                    # 模拟清华源失败后自动回退官方源成功
                    return mock.Mock(returncode=1 if updater.MIRROR in cmd else 0, stdout='', stderr='')
                return mock.Mock(returncode=0, stdout='', stderr='')

            with mock.patch.object(updater, 'find_running_port', return_value=None), \
                    mock.patch.object(updater, 'fetch_latest_release', return_value={'tag_name': 'v0.1.1'}), \
                    mock.patch.object(updater.subprocess, 'run', side_effect=fake_run), \
                    mock.patch.object(updater.shutil, 'which', return_value=None):
                rc, out = self._run_capture(root, answer='y')

            self.assertEqual(rc, 0)
            self.assertIn('未检测到 Node.js / npm', out)
            self.assertIn('已更新到 0.1.1，请重新启动', out)
            self.assertIn(['git', 'fetch', '--tags', 'origin'], calls)
            self.assertIn(['git', 'checkout', 'v0.1.1'], calls)
            pip_calls = [c for c in calls if 'pip' in c]
            self.assertEqual(len(pip_calls), 2)

    def test_zip_update_preserves_data_and_cleans_backup_on_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            zip_bytes = _make_source_zip('0.1.1', {'agent/new_only.py': b'# new\n'})

            def fake_dl(_url, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zip_bytes)

            with mock.patch.object(updater, 'find_running_port', return_value=None), \
                    mock.patch.object(updater, 'fetch_latest_release', return_value={'tag_name': 'v0.1.1'}), \
                    mock.patch.object(updater, 'download_source_zip', side_effect=fake_dl), \
                    mock.patch.object(updater.shutil, 'which', return_value=None):
                rc, out = self._run_capture(root, answer='y')

            self.assertEqual(rc, 0, out)
            self.assertIn('已更新到 0.1.1，请重新启动', out)
            self.assertEqual(updater.read_current_version(root), '0.1.1')
            self.assertTrue((root / 'agent/new_only.py').is_file())
            self.assertFalse((root / 'agent/old_only.py').exists())
            # 所有用户数据、虚拟环境、日志、工具与 node_modules 均完整保留
            self.assertEqual((root / 'agent_data/agent.db').read_bytes(), b'db-data')
            self.assertEqual((root / 'agent_data/local_settings.json').read_bytes(), b'{"keep":true}')
            self.assertEqual((root / 'data/regulations/book.txt').read_bytes(), b'reg-data')
            self.assertEqual((root / '.venv/keep.txt').read_bytes(), b'venv-data')
            self.assertEqual((root / 'logs/app.log').read_bytes(), b'log-data')
            self.assertEqual((root / 'tools/libredwg/dwgread.exe').read_bytes(), b'bin-data')
            self.assertEqual((root / 'web/node_modules/pkg/index.js').read_bytes(), b'module.exports = 1;')
            # 成功后备份与暂存全部清空
            self.assertEqual(list((root / 'agent_data/_update').iterdir()), [])

    def test_zip_update_rolls_back_and_cleans_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _seed_tree(root, '0.1.0')
            zip_bytes = _make_source_zip('0.1.1', {'agent/partial_new.py': b'# partial\n'})

            def fake_dl(_url, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zip_bytes)

            real_copy = updater._copy_file
            tripped = [False]

            def flaky_copy(src, dst, rel):
                if rel == 'scripts/update_source.py' and not tripped[0]:
                    tripped[0] = True
                    raise OSError('模拟替换中断')
                return real_copy(src, dst, rel)

            with mock.patch.object(updater, 'find_running_port', return_value=None), \
                    mock.patch.object(updater, 'fetch_latest_release', return_value={'tag_name': 'v0.1.1'}), \
                    mock.patch.object(updater, 'download_source_zip', side_effect=fake_dl), \
                    mock.patch.object(updater, '_copy_file', side_effect=flaky_copy):
                rc, out = self._run_capture(root, answer='y')

            self.assertEqual(rc, 1)
            self.assertIn('已恢复旧版', out)
            self.assertEqual(updater.read_current_version(root), '0.1.0')
            self.assertTrue((root / 'agent/old_only.py').is_file())
            self.assertFalse((root / 'agent/partial_new.py').exists())
            self.assertEqual((root / 'agent_data/agent.db').read_bytes(), b'db-data')
            self.assertEqual((root / 'data/regulations/book.txt').read_bytes(), b'reg-data')
            self.assertEqual((root / 'tools/libredwg/dwgread.exe').read_bytes(), b'bin-data')
            self.assertEqual((root / 'web/node_modules/pkg/index.js').read_bytes(), b'module.exports = 1;')
            # 恢复成功后备份与暂存均已删除
            self.assertEqual(list((root / 'agent_data/_update').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
