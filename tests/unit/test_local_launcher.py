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
