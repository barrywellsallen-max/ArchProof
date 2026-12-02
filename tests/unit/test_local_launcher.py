"""启动器离线分支测试。"""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
from scripts import local_launcher as launcher


class LauncherTests(unittest.TestCase):
    def test_version(self):
        self.assertTrue(launcher.supported((3, 12, 0)))
        self.assertFalse(launcher.supported((3, 13, 0)))

    def test_hash_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'requirements.txt').write_text('first')
            first = launcher.requirement_hash(root)
            (root / 'requirements.txt').write_text('second')
            self.assertNotEqual(first, launcher.requirement_hash(root))

    def test_skip_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = launcher.python_path(root)
            python.parent.mkdir(parents=True)
            python.touch()
            (root / 'requirements.txt').write_text('first')
            (root / '.venv/requirements.sha256').write_text(launcher.requirement_hash(root))
            with patch.object(launcher.subprocess, 'run') as run:
                launcher.install_dependencies(root)
                run.assert_not_called()

    def test_mirror_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = launcher.python_path(root)
            python.parent.mkdir(parents=True)
            python.touch()
            (root / 'requirements.txt').write_text('first')
            with patch.object(launcher.subprocess, 'run', side_effect=[Mock(returncode=1), Mock(returncode=0)]) as run:
                launcher.install_dependencies(root)
                self.assertEqual([c.args[0][-1] for c in run.call_args_list], [launcher.MIRROR, launcher.OFFICIAL])

    def test_both_sources_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = launcher.python_path(root)
            python.parent.mkdir(parents=True)
            python.touch()
            (root / 'requirements.txt').write_text('first')
            with patch.object(launcher.subprocess, 'run', return_value=Mock(returncode=1)):
                with self.assertRaises(RuntimeError):
                    launcher.install_dependencies(root)
            self.assertFalse((root / '.venv/requirements.sha256').exists())

    def test_port_occupied(self):
        with patch.object(launcher, 'local_health', return_value=False), patch.object(launcher, 'port_free', side_effect=lambda p: p == 8002):
            self.assertEqual(launcher.select_port(), (8002, False))

    def test_reuse_later_port(self):
        with patch.object(launcher, 'local_health', side_effect=lambda p: p == 8005), patch.object(launcher, 'port_free') as free:
            self.assertEqual(launcher.select_port(), (8005, True))
            free.assert_not_called()

    def test_all_ports_busy(self):
        with patch.object(launcher, 'local_health', return_value=False), patch.object(launcher, 'port_free', return_value=False):
            with self.assertRaises(RuntimeError):
                launcher.select_port()

    def test_frontend_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'web/dist').mkdir(parents=True)
            (root / 'web/dist/index.html').touch()
            with patch.object(launcher.shutil, 'which') as which:
                launcher.ensure_frontend(root)
                which.assert_not_called()

    def test_npm_missing(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Releases'):
                launcher.ensure_frontend(Path(directory))

    def test_libredwg_missing(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(launcher.os.environ, {'LIBREDWG_DIR': directory}), patch('builtins.print') as output:
            launcher.warn_libredwg(Path(directory))
            output.assert_called_once()

    def test_health_requires_local(self):
        response = Mock(status=200)
        response.read.return_value = b'{"status":"ok","mode":"online"}'
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        with patch.object(launcher.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value = context
            self.assertFalse(launcher.local_health(8000))

    def test_serve_restarts_on_restart_exit_code_and_stops_on_other(self):
        first = Mock()
        first.poll.return_value = None
        first.wait.return_value = launcher.RESTART_EXIT_CODE
        second = Mock()
        second.poll.return_value = None
        second.wait.return_value = 0

        health_resp = Mock(status=200)
        health_resp.read.return_value = '{"status":"ok","mode":"local","regulations":{"source":"本地生成"}}'.encode('utf-8')
        ctx = Mock()
        ctx.__enter__ = Mock(return_value=health_resp)
        ctx.__exit__ = Mock(return_value=False)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(launcher, 'windows_job', return_value=None), \
                patch.object(launcher.subprocess, 'Popen', side_effect=[first, second]) as popen, \
                patch.object(launcher, 'local_health', return_value=True), \
                patch.object(launcher, '_wait_port_free'), \
                patch.object(launcher.webbrowser, 'open') as browser_open, \
                patch.object(launcher.urllib.request, 'build_opener') as opener, \
                patch('builtins.print') as output:
            opener.return_value.open.return_value = ctx
            code = launcher.serve(Path(directory), 8000)

        self.assertEqual(code, 0)
        self.assertEqual(popen.call_count, 2)
        # 仅首次启动自动打开浏览器，重启时不重复弹新标签页；且子进程带启动器标记与相同端口。
        browser_open.assert_called_once_with('http://127.0.0.1:8000')
        for call in popen.call_args_list:
            self.assertEqual(call.kwargs['env'].get(launcher.LAUNCHER_ENV), '1')
            self.assertIn('8000', call.args[0])
        printed = '\n'.join(str(c.args[0]) for c in output.call_args_list if c.args)
        self.assertIn('规范库已生成，正在重启', printed)

    def test_serve_does_not_restart_on_nonzero_other_exit_code(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.return_value = 2

        health_resp = Mock(status=200)
        health_resp.read.return_value = '{"status":"ok","mode":"local","regulations":{"source":"本地生成"}}'.encode('utf-8')
        ctx = Mock()
        ctx.__enter__ = Mock(return_value=health_resp)
        ctx.__exit__ = Mock(return_value=False)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(launcher, 'windows_job', return_value=None), \
                patch.object(launcher.subprocess, 'Popen', return_value=child) as popen, \
                patch.object(launcher, 'local_health', return_value=True), \
                patch.object(launcher.webbrowser, 'open'), \
                patch.object(launcher.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value = ctx
            code = launcher.serve(Path(directory), 8000)

        self.assertEqual(code, 2)
        self.assertEqual(popen.call_count, 1)

    def _seed_release_tree(self, root: Path, version: str, files: dict[str, bytes]):
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content)
        (root / 'VERSION').write_text(version + '\n', encoding='utf-8')

    def test_apply_staged_update_replaces_deletes_preserves_data_and_prunes_backups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bat_bytes = b'@echo off\r\necho same\r\n'
            self._seed_release_tree(root, '0.1.0', {
                'agent/version.py': b'VERSION = "0.1.0"\n',
                'agent/obsolete.py': b'# old only\n',
                'obsolete_dir/stale.txt': b'old',
                'scripts/local_launcher.py': b'# old launcher\n',
                '一键启动.bat': bat_bytes,
                'agent_data/agent.db': b'sqlite-data',
                'agent_data/local_settings.json': b'{"ok":true}',
                'data/regulations/index.json': b'{"books":13}',
                '.venv/marker.txt': b'venv-intact',
                'logs/run.log': b'log-intact',
            })
            # 更早的一次旧备份应被删除，只保留本次新产生的 backup_0.1.0
            older_backup = root / 'agent_data/_update/backup_0.0.9'
            older_backup.mkdir(parents=True)
            (older_backup / 'VERSION').write_text('0.0.9\n', encoding='utf-8')

            # 记录 一键启动.bat 原时间戳，确认内容一致时不覆盖
            bat_path = root / '一键启动.bat'
            launcher.os.utime(bat_path, (1700000000, 1700000000))
            bat_mtime_before = bat_path.stat().st_mtime_ns

            staging = root / 'agent_data/_update/staging/archproof-local-0.1.1'
            self._seed_release_tree(staging, '0.1.1', {
                'agent/version.py': b'VERSION = "0.1.1"\n',
                'agent/added.py': b'# new file\n',
                'scripts/local_launcher.py': b'# new launcher\n',
                '一键启动.bat': bat_bytes,
            })
            (root / 'agent_data/_update/pending.json').write_text(
                '{"from_version":"0.1.0","to_version":"0.1.1","staging_dir":"staging/archproof-local-0.1.1"}',
                encoding='utf-8',
            )

            ok, ver, backup_dir, err = launcher.apply_staged_update(root)
            self.assertTrue(ok, err)
            self.assertEqual(ver, '0.1.1')
            self.assertEqual((root / 'VERSION').read_text(encoding='utf-8').strip(), '0.1.1')
            self.assertEqual((root / 'agent/version.py').read_bytes(), b'VERSION = "0.1.1"\n')
            self.assertTrue((root / 'agent/added.py').is_file())
            self.assertFalse((root / 'agent/obsolete.py').exists())
            self.assertFalse((root / 'obsolete_dir').exists())
            # 内容不变时 一键启动.bat 未被重写
            self.assertEqual(bat_path.stat().st_mtime_ns, bat_mtime_before)
            # 数据、虚拟环境与日志目录完好
            self.assertEqual((root / 'agent_data/agent.db').read_bytes(), b'sqlite-data')
            self.assertEqual((root / 'agent_data/local_settings.json').read_bytes(), b'{"ok":true}')
            self.assertEqual((root / 'data/regulations/index.json').read_bytes(), b'{"books":13}')
            self.assertEqual((root / '.venv/marker.txt').read_bytes(), b'venv-intact')
            self.assertEqual((root / 'logs/run.log').read_bytes(), b'log-intact')
            # 只保留最近一次备份，且备份不含数据目录
            self.assertEqual(backup_dir, root / 'agent_data/_update/backup_0.1.0')
            self.assertTrue((backup_dir / 'agent/obsolete.py').is_file())
            self.assertFalse((backup_dir / 'agent_data').exists())
            self.assertFalse((backup_dir / 'data').exists())
            self.assertFalse((backup_dir / '.venv').exists())
            self.assertFalse(older_backup.exists())
            self.assertFalse((root / 'agent_data/_update/pending.json').exists())

    def test_apply_staged_update_rolls_back_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._seed_release_tree(root, '0.1.0', {
                'agent/version.py': b'VERSION = "0.1.0"\n',
                'agent/keep_old.py': b'# keep\n',
                'scripts/local_launcher.py': b'# old launcher\n',
                '一键启动.bat': b'@echo off\r\n',
                'agent_data/agent.db': b'db-keep',
                'data/regulations/keep.txt': b'reg-keep',
            })
            staging = root / 'agent_data/_update/staging/archproof-local-0.1.1'
            self._seed_release_tree(staging, '0.1.1', {
                'agent/version.py': b'VERSION = "0.1.1"\n',
                'agent/partial_new.py': b'# partial\n',
                'scripts/local_launcher.py': b'# new launcher\n',
                '一键启动.bat': b'@echo off\r\n',
            })
            (root / 'agent_data/_update/pending.json').write_text(
                '{"from_version":"0.1.0","to_version":"0.1.1","staging_dir":"staging/archproof-local-0.1.1"}',
                encoding='utf-8',
            )

            real_copy = launcher._copy_program_file
            tripped = [False]

            def flaky_copy(src, dst, rel):
                if rel == 'scripts/local_launcher.py' and not tripped[0]:
                    tripped[0] = True
                    raise OSError('模拟写入失败')
                return real_copy(src, dst, rel)

            with patch.object(launcher, '_copy_program_file', side_effect=flaky_copy):
                ok, ver, _backup_dir, err = launcher.apply_staged_update(root)

            self.assertFalse(ok)
            self.assertEqual(ver, '0.1.0')
            self.assertIn('模拟写入失败', err)
            # 旧版已完整恢复，半截新文件已清除，数据目录未受影响
            self.assertEqual((root / 'VERSION').read_text(encoding='utf-8').strip(), '0.1.0')
            self.assertEqual((root / 'agent/version.py').read_bytes(), b'VERSION = "0.1.0"\n')
            self.assertTrue((root / 'agent/keep_old.py').is_file())
            self.assertFalse((root / 'agent/partial_new.py').exists())
            self.assertEqual((root / 'agent_data/agent.db').read_bytes(), b'db-keep')
            self.assertEqual((root / 'data/regulations/keep.txt').read_bytes(), b'reg-keep')
            # 恢复成功后备份目录与暂存文件一并删除，仅留 last_result.json 供页面展示
            self.assertFalse((root / 'agent_data/_update/backup_0.1.0').exists())
            self.assertFalse((root / 'agent_data/_update/staging').exists())
            self.assertFalse((root / 'agent_data/_update/pending.json').exists())
            last_res = launcher.json.loads((root / 'agent_data/_update/last_result.json').read_text(encoding='utf-8'))
            self.assertFalse(last_res['ok'])
            self.assertEqual(last_res['message'], '更新失败，已恢复为 0.1.0')

    def test_serve_handles_update_exit_code_success_and_rollback(self):
        health_resp = Mock(status=200)
        health_resp.read.return_value = '{"status":"ok","mode":"local","regulations":{"source":"本地生成"}}'.encode('utf-8')
        ctx = Mock()
        ctx.__enter__ = Mock(return_value=health_resp)
        ctx.__exit__ = Mock(return_value=False)

        # 成功应用更新 → 调 reexec_launcher
        child = Mock()
        child.poll.return_value = None
        child.wait.return_value = launcher.UPDATE_EXIT_CODE
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(launcher, 'windows_job', return_value=None), \
                patch.object(launcher.subprocess, 'Popen', return_value=child), \
                patch.object(launcher, 'local_health', return_value=True), \
                patch.object(launcher, '_wait_port_free'), \
                patch.object(launcher.webbrowser, 'open'), \
                patch.object(launcher.urllib.request, 'build_opener') as opener, \
                patch.object(launcher, 'apply_staged_update', return_value=(True, '0.1.1', Path(directory) / 'agent_data/_update/backup_0.1.0', '')), \
                patch.object(launcher, 'reexec_launcher', return_value=0) as reexec:
            opener.return_value.open.return_value = ctx
            code = launcher.serve(Path(directory), 8000)
        self.assertEqual(code, 0)
        reexec.assert_called_once()

        # 应用更新失败 → 恢复并同端口继续拉起旧版服务
        first = Mock(); first.poll.return_value = None; first.wait.return_value = launcher.UPDATE_EXIT_CODE
        second = Mock(); second.poll.return_value = None; second.wait.return_value = 0
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(launcher, 'windows_job', return_value=None), \
                patch.object(launcher.subprocess, 'Popen', side_effect=[first, second]) as popen, \
                patch.object(launcher, 'local_health', return_value=True), \
                patch.object(launcher, '_wait_port_free'), \
                patch.object(launcher.webbrowser, 'open'), \
                patch.object(launcher.urllib.request, 'build_opener') as opener, \
                patch.object(launcher, 'apply_staged_update', return_value=(False, '0.1.0', None, 'boom')), \
                patch.object(launcher, 'reexec_launcher') as reexec:
            opener.return_value.open.return_value = ctx
            code = launcher.serve(Path(directory), 8000)
        self.assertEqual(code, 0)
        self.assertEqual(popen.call_count, 2)
        reexec.assert_not_called()
