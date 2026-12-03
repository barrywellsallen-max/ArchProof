# -*- coding: utf-8 -*-
"""版本检查、权限边界、SHA-256 校验、暂存包结构与启动不联网单元测试（全部替身，不真实联网）。"""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

from fastapi.testclient import TestClient

from agent import admin, auth, drawing_api, personal_api, reg_watch, store, update_api, version as app_version
from agent.app import app
from retrieval import config

PASSWORD = "owner-password-2026"


def _make_release_zip(version: str, *, include_bat=True, include_agent=True, include_version=True,
                      include_launcher=True, version_text=None, extra_files=None, top_dir=True) -> bytes:
    buf = io.BytesIO()
    prefix = f"archproof-local-{version}/" if top_dir else ""
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_version:
            zf.writestr(prefix + "VERSION", (version if version_text is None else version_text) + "\n")
        if include_agent:
            zf.writestr(prefix + "agent/version.py", f'VERSION = "{version}"\n')
        if include_bat:
            zf.writestr(prefix + "一键启动.bat", "@echo off\r\n")
        if include_launcher:
            zf.writestr(prefix + "scripts/local_launcher.py", "# launcher\n")
        for rel, content in (extra_files or {}).items():
            zf.writestr(rel, content)
    return buf.getvalue()


class TestSemverAndRuntime(unittest.TestCase):
    def test_compare_versions(self):
        self.assertEqual(app_version.compare_versions("0.1.0", "v0.1.1"), -1)
        self.assertEqual(app_version.compare_versions("0.1.0", "0.1.0"), 0)
        self.assertEqual(app_version.compare_versions("0.1.0", "v0.1.0"), 0)
        self.assertEqual(app_version.compare_versions("0.2.0", "v0.1.9"), 1)
        self.assertEqual(app_version.compare_versions("0.1.0", "v0.1.1-test"), -1)
        self.assertEqual(app_version.compare_versions("0.1.1-test", "v0.1.1"), -1)
        self.assertEqual(app_version.compare_versions("0.1.1-alpha.2", "0.1.1-alpha.10"), -1)
        self.assertEqual(app_version.compare_versions("0.1.1-alpha.1", "0.1.1-beta.1"), -1)
        self.assertEqual(app_version.compare_versions("0.1.0+build1", "0.1.0+build2"), 0)
        for bad in ("nightly", "v1.0", "2026-12-02", "01.2.3", "", None):
            with self.subTest(tag=bad):
                self.assertIsNone(app_version.compare_versions("0.1.0", bad))

    def test_runtime_kind_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with mock.patch.object(app_version, "is_docker", return_value=False), \
                    mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(app_version.runtime_kind(root), "source")
                (root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
                # 有 VERSION 但无启动器标记仍视为源码运行
                self.assertEqual(app_version.runtime_kind(root), "source")
                with mock.patch.dict(os.environ, {app_version.LAUNCHER_ENV: "1"}):
                    self.assertEqual(app_version.runtime_kind(root), "release")
            with mock.patch.object(app_version, "is_docker", return_value=True):
                self.assertEqual(app_version.runtime_kind(root), "docker")

    def test_extract_sha256_precedence_and_fallback(self):
        d1 = "1" * 64
        d2 = "2" * 64
        # 优先取资产 digest
        self.assertEqual(
            update_api.extract_sha256({"name": "a.zip", "digest": f"sha256:{d1}"}, f"说明\nSHA-256：{d2}"),
            d1,
        )
        # 资产无 digest 时解析发布说明末行 SHA-256：
        self.assertEqual(
            update_api.extract_sha256({"name": "a.zip", "digest": ""}, f"更新内容\nSHA-256：{d2.upper()}"),
            d2,
        )
        # 两者都没有或格式无效 → 空串
        self.assertEqual(update_api.extract_sha256({"name": "a.zip", "digest": "sha512:abc"}, "没有校验值"), "")


class TestUpdateApiOnlineAndHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for p in (
            mock.patch.dict(os.environ, {"APP_MODE": "online"}, clear=True),
            mock.patch.object(config, "ROOT", self.root),
            mock.patch.object(store, "DB_PATH", self.root / "online.db"),
            mock.patch.object(auth, "_FILE_ENV", {}),
        ):
            p.start()
            self.addCleanup(p.stop)
        config.reload_env()
        self.addCleanup(config.reload_env)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        admin.limiter._fails.clear()
        auth.login_limiter._fails.clear()
        update_api.reset_state()
        self.addCleanup(update_api.reset_state)

    def _admin_client(self, username: str, password: str) -> TestClient:
        c = TestClient(app)
        self.addCleanup(c.close)
        r = c.post("/api/admin/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200)
        return c

    def test_health_only_adds_version_in_online_mode(self):
        c = TestClient(app)
        self.addCleanup(c.close)
        body = c.get("/api/health").json()
        self.assertEqual(body["version"], app_version.VERSION)
        expected_keys = {
            "status", "version", "uptime_s", "data_version", "standards", "records",
            "regulations", "drawing", "mode", "keys_ready", "keys_required",
        }
        if config.LIBRARY_MISSING:
            expected_keys |= {"drawing_keys_missing", "library_build_command"}
        self.assertEqual(set(body.keys()), expected_keys)
        self.assertEqual(body["mode"], "online")

    def test_no_network_check_on_startup(self):
        with mock.patch.object(update_api, "check_for_updates", side_effect=AssertionError("启动时不得检查更新")), \
                mock.patch.object(update_api.httpx, "Client", side_effect=AssertionError("启动时不得联网")), \
                mock.patch.object(reg_watch, "start_scheduler"), \
                mock.patch.object(drawing_api, "start_cleaner"):
            with TestClient(app) as c:
                r = c.get("/api/health")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["version"], app_version.VERSION)

    def test_online_permissions_owner_regular_pending_user_anonymous(self):
        admin.create_admin("owner", PASSWORD)
        owner = self._admin_client("owner", PASSWORD)
        temp_reg = admin.manage_admin("owner", "add", "regular", PASSWORD)
        admin.update_account("regular", temp_reg, new_password=PASSWORD)
        regular = self._admin_client("regular", PASSWORD)
        temp_pend = admin.manage_admin("owner", "add", "pending", PASSWORD)
        pending = self._admin_client("pending", temp_pend)

        auth.create_user("normal_user", PASSWORD, secq="你本科毕业设计的题目是什么？", secq_answer="住宅")
        user = TestClient(app)
        self.addCleanup(user.close)
        self.assertEqual(user.post("/api/auth/login", json={"username": "normal_user", "password": PASSWORD}).status_code, 200)
        anon = TestClient(app)
        self.addCleanup(anon.close)

        release_payload = {
            "tag_name": "v0.2.0",
            "published_at": "2026-12-03T10:00:00Z",
            "body": "新版发布\nSHA-256：" + "a" * 64,
            "html_url": "https://github.com/barrywellsallen-max/ArchProof/releases/tag/v0.2.0",
            "assets": [{
                "name": "archproof-local-0.2.0-win64.zip",
                "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.2.0/archproof-local-0.2.0-win64.zip",
                "size": 1024,
            }],
        }
        with mock.patch.object(update_api, "_http_get_release", return_value=release_payload) as fetched, \
                mock.patch.object(app_version, "is_docker", return_value=True):
            # 主管理员允许检查更新，但在线模式不提供一键更新
            r = owner.get("/api/update/check")
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["has_update"])
            self.assertEqual(data["latest_version"], "0.2.0")
            self.assertFalse(data["can_auto_update"])
            self.assertIn("docker compose up -d --build", data["update_steps"]["command"])
            self.assertEqual(fetched.call_count, 1)

            # 普通管理员 → 403 owner_only，不联网
            r_reg = regular.get("/api/update/check")
            self.assertEqual((r_reg.status_code, r_reg.json()["code"]), (403, "owner_only"))

            # 首次登录未改密管理员 → 403 must_change_password
            r_pend = pending.get("/api/update/check")
            self.assertEqual((r_pend.status_code, r_pend.json()["code"]), (403, "must_change_password"))

            # 普通用户 → 404 接口不存在
            r_user = user.get("/api/update/check")
            self.assertEqual((r_user.status_code, r_user.json()["code"]), (404, "not_found"))

            # 未登录 → 401
            r_anon = anon.get("/api/update/check")
            self.assertEqual((r_anon.status_code, r_anon.json()["code"]), (401, "unauthorized"))
            self.assertEqual(fetched.call_count, 1)

            # 在线模式所有 /api/local/update/* 一律 404 not_local_mode
            for cli in (owner, regular, user, anon):
                for method, path in (("get", "/api/local/update/status"), ("post", "/api/local/update/start"), ("post", "/api/local/update/cancel")):
                    resp = getattr(cli, method)(path)
                    self.assertEqual((resp.status_code, resp.json()["code"]), (404, "not_local_mode"))


class TestLocalUpdateFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "VERSION").write_text(app_version.VERSION + "\n", encoding="utf-8")
        for p in (
            mock.patch.dict(os.environ, {"APP_MODE": "local", app_version.LAUNCHER_ENV: "1"}, clear=True),
            mock.patch.object(config, "ROOT", self.root),
            mock.patch.object(store, "DB_PATH", self.root / "agent_data" / "agent.db"),
            mock.patch.object(auth, "_FILE_ENV", {}),
            mock.patch.object(app_version, "is_docker", return_value=False),
        ):
            p.start()
            self.addCleanup(p.stop)
        config.reload_env()
        self.addCleanup(config.reload_env)
        store.init()
        auth.init()
        update_api.reset_state()
        self.addCleanup(update_api.reset_state)
        self.client = TestClient(app, client=("127.0.0.1", 12345))
        self.addCleanup(self.client.close)

    def _wait_terminal(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self.client.get("/api/local/update/status").json()
            if data["status"] in ("restarting", "failed", "cancelled"):
                return data
            time.sleep(0.05)
        self.fail("等待更新任务结束超时")

    def test_check_failure_returns_friendly_200(self):
        with mock.patch.object(update_api, "_http_get_release", side_effect=RuntimeError("network down")):
            r = self.client.get("/api/update/check")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["message"], "检查失败，请稍后再试，或到 GitHub Releases 页面查看")

    def test_check_unsupported_tag_is_unknown(self):
        with mock.patch.object(update_api, "_http_get_release", return_value={"tag_name": "nightly-build", "assets": []}):
            r = self.client.get("/api/update/check")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertIsNone(body["has_update"])
        self.assertEqual(body["version_status"], "unknown")

    def test_start_rejected_when_not_release_runtime(self):
        with mock.patch.dict(os.environ, {app_version.LAUNCHER_ENV: "0"}):
            r = self.client.post("/api/local/update/start")
        self.assertEqual((r.status_code, r.json()["code"]), (400, "not_release_runtime"))
        with mock.patch.object(app_version, "is_docker", return_value=True):
            r = self.client.post("/api/local/update/start")
        self.assertEqual((r.status_code, r.json()["code"]), (400, "not_release_runtime"))

    @mock.patch.object(app_version, "VERSION", "0.1.0")  # 发布接口替身固定为 v0.1.1，发版改 VERSION 后仍须是"有更新"
    def test_missing_sha256_aborts_without_download(self):
        release = {
            "tag_name": "v0.1.1",
            "body": "没有校验值",
            "assets": [{
                "name": "archproof-local-0.1.1-win64.zip",
                "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.1.1/archproof-local-0.1.1-win64.zip",
                "size": 100,
            }],
        }
        with mock.patch.object(update_api, "_http_get_release", return_value=release), \
                mock.patch.object(update_api, "_download_asset", side_effect=AssertionError("缺少校验值不得下载")) as dl, \
                mock.patch.object(update_api, "_schedule_update_exit") as sched:
            self.assertEqual(self.client.post("/api/local/update/start").status_code, 200)
            st = self._wait_terminal()
        self.assertEqual(st["status"], "failed")
        self.assertIn("SHA-256", st["error"])
        dl.assert_not_called()
        sched.assert_not_called()

    @mock.patch.object(app_version, "VERSION", "0.1.0")  # 发布接口替身固定为 v0.1.1，发版改 VERSION 后仍须是"有更新"
    def test_sha256_mismatch_aborts(self):
        zip_bytes = _make_release_zip("0.1.1")
        release = {
            "tag_name": "v0.1.1",
            "body": "说明\nSHA-256：" + "f" * 64,
            "assets": [{
                "name": "archproof-local-0.1.1-win64.zip",
                "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.1.1/archproof-local-0.1.1-win64.zip",
                "size": len(zip_bytes),
            }],
        }

        def fake_dl(_url, dest, _size, _ev):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zip_bytes)

        with mock.patch.object(update_api, "_http_get_release", return_value=release), \
                mock.patch.object(update_api, "_download_asset", side_effect=fake_dl), \
                mock.patch.object(update_api, "_schedule_update_exit") as sched:
            self.assertEqual(self.client.post("/api/local/update/start").status_code, 200)
            st = self._wait_terminal()
        self.assertEqual(st["status"], "failed")
        self.assertIn("SHA-256 校验不一致", st["error"])
        sched.assert_not_called()
        self.assertFalse((self.root / "agent_data" / "_update" / "pending.json").exists())

    def test_bad_staging_structure_and_version_mismatch_abort(self):
        cases = [
            ("缺少 bat", _make_release_zip("0.1.1", include_bat=False)),
            ("缺少 agent", _make_release_zip("0.1.1", include_agent=False)),
            ("缺少 VERSION", _make_release_zip("0.1.1", include_version=False)),
            ("版本号不符", _make_release_zip("0.1.1", version_text="0.1.2")),
            ("路径穿越", _make_release_zip("0.1.1", extra_files={"../escape.txt": "bad"})),
        ]
        for label, zip_bytes in cases:
            with self.subTest(case=label):
                update_api.reset_state()
                digest = hashlib.sha256(zip_bytes).hexdigest()
                release = {
                    "tag_name": "v0.1.1",
                    "body": f"SHA-256：{digest}",
                    "assets": [{
                        "name": "archproof-local-0.1.1-win64.zip",
                        "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.1.1/archproof-local-0.1.1-win64.zip",
                        "size": len(zip_bytes),
                        "digest": f"sha256:{digest}",
                    }],
                }

                def fake_dl(_url, dest, _size, _ev, data=zip_bytes):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)

                with mock.patch.object(update_api, "_http_get_release", return_value=release), \
                        mock.patch.object(update_api, "_download_asset", side_effect=fake_dl), \
                        mock.patch.object(update_api, "_schedule_update_exit") as sched:
                    self.assertEqual(self.client.post("/api/local/update/start").status_code, 200)
                    st = self._wait_terminal()
                self.assertEqual(st["status"], "failed")
                sched.assert_not_called()
                self.assertFalse((self.root / "agent_data" / "_update" / "pending.json").exists())

    @mock.patch.object(app_version, "VERSION", "0.1.0")  # 发布接口替身固定为 v0.1.1，发版改 VERSION 后仍须是"有更新"
    def test_valid_package_prepares_pending_and_schedules_exit_76(self):
        zip_bytes = _make_release_zip("0.1.1")
        digest = hashlib.sha256(zip_bytes).hexdigest()
        release = {
            "tag_name": "v0.1.1",
            "body": "发布说明",
            "assets": [{
                "name": "archproof-local-0.1.1-win64.zip",
                "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.1.1/archproof-local-0.1.1-win64.zip",
                "size": len(zip_bytes),
                "digest": f"sha256:{digest}",
            }],
        }

        def fake_dl(_url, dest, _size, _ev):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zip_bytes)

        with mock.patch.object(update_api, "_http_get_release", return_value=release), \
                mock.patch.object(update_api, "_download_asset", side_effect=fake_dl), \
                mock.patch.object(update_api, "_schedule_update_exit") as sched:
            self.assertEqual(self.client.post("/api/local/update/start").status_code, 200)
            st = self._wait_terminal()
        self.assertEqual(st["status"], "restarting")
        self.assertEqual(st["target_version"], "0.1.1")
        sched.assert_called_once()
        pending = json.loads((self.root / "agent_data" / "_update" / "pending.json").read_text(encoding="utf-8"))
        self.assertEqual(pending["from_version"], app_version.VERSION)
        self.assertEqual(pending["to_version"], "0.1.1")
        staged = self.root / "agent_data" / "_update" / pending["staging_dir"]
        self.assertTrue((staged / "VERSION").is_file())
        self.assertFalse((self.root / "agent_data" / "_update" / "download.zip").exists())

    @mock.patch.object(app_version, "VERSION", "0.1.0")  # 发布接口替身固定为 v0.1.1，发版改 VERSION 后仍须是"有更新"
    def test_cancel_during_download(self):
        started = threading.Event()
        release = {
            "tag_name": "v0.1.1",
            "body": f"SHA-256：{'a' * 64}",
            "assets": [{
                "name": "archproof-local-0.1.1-win64.zip",
                "browser_download_url": "https://github.com/barrywellsallen-max/ArchProof/releases/download/v0.1.1/archproof-local-0.1.1-win64.zip",
                "size": 1000,
            }],
        }

        def slow_dl(_url, _dest, _size, cancel_event):
            started.set()
            while not cancel_event.is_set():
                time.sleep(0.02)
            raise update_api._CancelledError()

        with mock.patch.object(update_api, "_http_get_release", return_value=release), \
                mock.patch.object(update_api, "_download_asset", side_effect=slow_dl), \
                mock.patch.object(update_api, "_schedule_update_exit") as sched:
            self.assertEqual(self.client.post("/api/local/update/start").status_code, 200)
            self.assertTrue(started.wait(timeout=3.0))
            r = self.client.post("/api/local/update/cancel")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["status"], "cancelled")
        sched.assert_not_called()

    def test_healthy_startup_cleans_backup_and_staging(self):
        up_dir = self.root / "agent_data" / "_update"
        (up_dir / "backup_0.0.9" / "agent").mkdir(parents=True)
        (up_dir / "backup_0.0.9" / "VERSION").write_text("0.0.9\n", encoding="utf-8")
        (up_dir / "staging" / "pkg").mkdir(parents=True)
        (up_dir / "staging" / "pkg" / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (up_dir / "download.zip").write_bytes(b"zip")
        (up_dir / "pending.json").write_text("{}", encoding="utf-8")

        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["version"], app_version.VERSION)
        self.assertEqual(list(up_dir.iterdir()), [])
        self.assertEqual(self.client.get("/api/local/update/status").json()["leftover_warning"], "")

    def test_cleanup_failure_does_not_affect_startup_or_health(self):
        up_dir = self.root / "agent_data" / "_update"
        (up_dir / "backup_0.0.9").mkdir(parents=True)
        (up_dir / "backup_0.0.9" / "VERSION").write_text("0.0.9\n", encoding="utf-8")
        with mock.patch.object(update_api.shutil, "rmtree", side_effect=PermissionError("locked")), \
                mock.patch("builtins.print") as printer:
            r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        printed = "\n".join(str(c.args[0]) for c in printer.call_args_list if c.args)
        self.assertIn("清理更新备份或暂存失败", printed)

    def test_leftover_retained_and_warned_when_version_inconsistent(self):
        # 模拟更新中途断电导致根目录 VERSION 与代码版本不一致
        (self.root / "VERSION").write_text("0.0.9\n", encoding="utf-8")
        up_dir = self.root / "agent_data" / "_update"
        (up_dir / "backup_0.0.9").mkdir(parents=True)
        (up_dir / "backup_0.0.9" / "VERSION").write_text("0.0.9\n", encoding="utf-8")
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        # 备份被保留，并在设置页状态接口给出提示
        self.assertTrue((up_dir / "backup_0.0.9").is_dir())
        st = self.client.get("/api/local/update/status").json()
        self.assertIn("已保留 agent_data/_update/ 中的备份文件", st["leftover_warning"])


if __name__ == "__main__":
    unittest.main()
