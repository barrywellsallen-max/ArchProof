# -*- coding: utf-8 -*-
"""本地单用户模式与在线逐字段回归；外部请求全部替身，临时文件只含假 Key。"""
import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import requests
from fastapi.testclient import TestClient

from agent import auth, drawing_api, glm, local_api, mode, store
from agent.app import app
from retrieval import clients, config
from retrieval.qa import llm
from retrieval.v2tools import ocr
from tests.unit.local_mode_scenario import capture

FAKE = "sk-test-0000"


class TestOnlineRegression(unittest.TestCase):
    def test_matches_unmodified_main_fixture(self):
        golden = json.loads(Path(__file__).with_name("local_mode_online_golden.json").read_text(encoding="utf-8"))
        got = capture()
        # 外观为本任务明确新增字段，旧 golden 保留不改。
        self.assertEqual(got['me']['body'].pop('appearance'), {'palette': 'xuanzhi', 'mode': 'light'})
        self.assertEqual(got, golden)

    def test_online_never_reads_settings(self):
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}), mock.patch.object(config, "read_settings", side_effect=AssertionError("在线模式不得读取")):
            config.load_env()
            client = TestClient(app)
            for method, path in (("get", "/api/local/settings"), ("put", "/api/local/settings"), ("post", "/api/local/settings/test")):
                response = getattr(client, method)(path)
                self.assertEqual((response.status_code, response.json()["code"]), (404, "not_local_mode"))

    def test_defaults_remain_online(self):
        example = (config.ROOT / ".env.example").read_text(encoding="utf-8")
        for line in ("APP_MODE=online", "LOCAL_SETTINGS_FILE=", "LOCAL_TRUST_PROXY=", "DRAWING_DAILY_LIMIT=5", "DRAWING_REVISE_QUOTA=1", "DRAWING_RETENTION_HOURS=24", "DRAWING_RESULT_RETENTION_DAYS=7"):
            self.assertIn(line, example.splitlines())
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(config, "file_env", return_value={}):
            self.assertEqual(mode.app_mode(), "online")


class TestLocalMode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for patch in (
            mock.patch.dict(os.environ, {"APP_MODE": "local", "DRAWING_PLAN_AI": "0", "DRAWING_EXPLAIN_AI": "0", "DRAWING_UPLOAD_DIR": str(self.root / "uploads")}, clear=True),
            mock.patch.object(config, "ROOT", self.root),
            mock.patch.object(store, "DB_PATH", self.root / "test.db"),
            mock.patch.object(auth, "_FILE_ENV", {}),
            mock.patch.object(glm, "PROVIDER", "deepseek"),
            mock.patch.object(requests.sessions.Session, "request", side_effect=AssertionError("禁止真实网络请求")),
            mock.patch.object(httpx.AsyncClient, "request", side_effect=AssertionError("禁止真实网络请求")),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        config.reload_env()
        self.addCleanup(config.reload_env)
        auth.init()
        drawing_api.init()
        self.client = TestClient(app, client=("127.0.0.1", 12345))
        self.addCleanup(self.client.close)

    def save(self, **values):
        return self.client.put("/api/local/settings", json=values)

    def fill(self):
        response = self.save(QWEN_API_KEY=FAKE, DEEPSEEK_API_KEY=FAKE, GLM_API_KEY=FAKE)
        self.assertEqual(response.status_code, 200)
        return response

    def test_builtin_user_and_no_cookie(self):
        inv = auth.get_invite("LOCAL")
        self.assertEqual((inv["uid"], inv["disabled"], inv["note"]), ("U001", 0, ""))
        auth.init()
        self.assertEqual(len(auth.list_invites()), 1)
        response = self.client.get("/api/me")
        self.assertEqual(response.json(), {"uid": "U001", "username": None, "mode": "local", "appearance": {"palette": "xuanzhi", "mode": "light"}, "daily_limit": None, "used_today": 0, "remaining": None, "reset_at": None})

    def test_existing_users_are_preserved(self):
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}):
            other = auth.create_invite()
        auth.init()
        self.assertEqual(auth.get_invite("LOCAL")["uid"], "U001")
        self.assertEqual(auth.get_invite(other["code"])["uid"], "U002")

    def test_remote_denied_even_with_forged_headers(self):
        client = TestClient(app, client=("192.0.2.1", 12))
        for path in ("/", "/api/health", "/api/me", "/api/local/settings", "/figures/a.png"):
            response = client.get(path, headers={"X-Real-IP": "127.0.0.1", "X-Forwarded-For": "127.0.0.1"})
            self.assertEqual((response.status_code, response.json()["code"]), (403, "local_only"))

    def test_ipv6_and_explicit_proxy(self):
        self.assertEqual(TestClient(app, client=("::1", 12)).get("/api/me").status_code, 200)
        with mock.patch.dict(os.environ, {"LOCAL_TRUST_PROXY": "1"}):
            self.assertEqual(TestClient(app, client=("172.18.0.2", 12)).get("/api/me").status_code, 200)

    def test_login_logout_and_admin_are_absent(self):
        for path in ("/api/login", "/api/logout", "/api/admin/status", "/api/admin/login", "/admin", "/admin/users"):
            response = self.client.post(path)
            self.assertEqual((response.status_code, response.json()["code"]), (404, "local_mode"))

    def test_local_code_is_disabled_and_rejected_when_back_online(self):
        """同一数据目录先本地、后在线：内置用户 LOCAL 仍停用，且用户名 local 不能注册。"""
        self.assertEqual(auth.get_invite("LOCAL")["disabled"], 0)
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}):
            auth.init()
            self.assertEqual(auth.get_invite("LOCAL")["disabled"], 1)
            client = TestClient(app, client=("127.0.0.1", 12345))
            for name in ("LOCAL", "local", "ＬＯＣＡＬ"):
                response = client.post("/api/auth/register", json={"username": name, "password": "valid-password-1"})
                self.assertEqual((response.status_code, response.json()["code"]), (400, "invalid_input"), name)
            self.assertEqual(client.get("/api/me").status_code, 401)
        # 再切回本地模式：重新启用，内置用户可正常使用
        auth.init()
        self.assertEqual(auth.get_invite("LOCAL")["disabled"], 0)
        self.assertEqual(self.client.get("/api/me").json()["uid"], "U001")

    def test_online_init_without_local_record_is_noop(self):
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}):
            with store._conn() as conn:
                conn.execute("DELETE FROM invites WHERE code='LOCAL'")
            conn.close()
            auth.init()
            self.assertIsNone(auth.get_invite("LOCAL"))

    def test_mode_precedence_and_invalid_values(self):
        (self.root / ".env").write_text("APP_MODE=local\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"APP_MODE": ""}):
            self.assertTrue(mode.is_local())
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}):
            self.assertFalse(mode.is_local())
        with mock.patch.dict(os.environ, {"APP_MODE": "invalid"}):
            with self.assertRaisesRegex(ValueError, "online 或 local"):
                mode.app_mode()

    def test_quota_unlimited_but_recorded(self):
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "1", "DRAWING_DAILY_LIMIT": "1", "DRAWING_REVISE_QUOTA": "1"}):
            for count in range(1, 4):
                self.assertEqual(auth.consume("LOCAL"), (True, count))
            self.assertEqual(auth.quota("LOCAL")["used_today"], 3)
            self.assertIsNone(auth.quota("LOCAL")["remaining"])
            self.assertTrue(drawing_api.quota("LOCAL")["unlimited"])
            self.assertFalse(drawing_api.revise_quota_enabled())

    def test_cleanup_preserves_old_files_and_results(self):
        directory = self.root / "uploads" / "old-task"
        directory.mkdir(parents=True)
        (directory / "sample.txt").write_text("保留", encoding="utf-8")
        os.utime(directory, (1, 1))
        with store._conn() as conn:
            conn.execute("INSERT INTO drawing_tasks(task_id,code,status,finished_at,result_json) VALUES ('old-task','LOCAL','done',1,'{}')")
        conn.close()
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24", "DRAWING_RESULT_RETENTION_DAYS": "7"}):
            self.assertEqual(drawing_api.cleanup(), (0, 0))
        self.assertTrue((directory / "sample.txt").exists())
        with store._conn() as conn:
            self.assertEqual(conn.execute("SELECT result_json FROM drawing_tasks WHERE task_id='old-task'").fetchone()[0], "{}")
        conn.close()

    def test_local_privacy_and_notices(self):
        self.assertEqual(drawing_api.dev_notices(), [])
        privacy = drawing_api.privacy_text()
        self.assertNotIn("自动删除", privacy)
        self.assertNotIn("保留", privacy)
        self.assertIn("图纸与检查结果只保存在本机", privacy)
        self.assertIn("不发送给第三方", privacy)
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "1"}):
            self.assertIn("DeepSeek", drawing_api.privacy_text())
            self.assertIn("智谱 GLM", drawing_api.privacy_text())

    def test_local_rules_and_missing_files_text(self):
        """本地版没有保留期功能：接口固定不删除，图纸文件缺失的说明不写保留时长。"""
        rules = self.client.get("/api/drawing/rules").json()
        self.assertEqual((rules["retention_hours"], rules["result_retention_days"]), (0, 0))
        self.assertEqual(rules["auto_delete"], {"files": False, "results": False})
        self.assertNotIn("保留", rules["privacy"])
        self.assertNotIn("自动删除", rules["privacy"])
        with store._conn() as conn:
            conn.execute("INSERT INTO drawing_tasks(task_id,code,status,finished_at,result_json) "
                         "VALUES ('gone-task','LOCAL','done',1,'{}')")
        response = self.client.get("/api/drawing/check/gone-task/canvas")
        self.assertEqual((response.status_code, response.json()["code"]), (410, "expired"))
        self.assertIn("图纸文件已不在本机", response.json()["detail"])
        self.assertNotIn("保留时长", response.json()["detail"])

    def test_local_no_compare_text_has_no_retention(self):
        """本地版 result_retention_days() = 0：没有对比信息时不写"保留时长（0 天）"。"""
        with store._conn() as conn:
            conn.execute("INSERT INTO drawing_tasks(task_id,code,status,finished_at) "
                         "VALUES ('no-digest','LOCAL','done',1)")
        with self.assertRaises(drawing_api.ReviseError) as ctx:
            drawing_api.revise_target("no-digest", "LOCAL")
        message = ctx.exception.message
        self.assertEqual(message, "上一版没有可对比的检查结果，请作为新图纸上传")
        self.assertNotIn("保留时长", message)
        self.assertNotIn("0 天", message)
        got = drawing_api._compare_with_parent({"parent_task_id": "missing-parent"}, {}, '{"v": 2}', whole="正常")
        self.assertFalse(got["available"])
        self.assertEqual(got["message"], "上一版没有可对比的检查结果，无法逐条对比")
        self.assertNotIn("保留时长", got["message"])
        self.assertNotIn("0 天", got["message"])

    def test_local_compose_has_no_retention_vars(self):
        """本地 compose 不再传保留期变量（本地版没有这个功能）。"""
        compose = (Path(__file__).resolve().parents[2] / "docker-compose.local.yml").read_text(encoding="utf-8")
        self.assertNotIn("DRAWING_RETENTION_HOURS", compose)
        self.assertNotIn("DRAWING_RESULT_RETENTION_DAYS", compose)
        self.assertIn("DRAWING_DAILY_LIMIT", compose)

    def test_missing_keys_gate_before_request_validation(self):
        for path in ("/api/chat", "/api/chat/stream", "/api/drawing/check", "/api/drawing/check/x/revise"):
            response = self.client.post(path)
            self.assertEqual((response.status_code, response.json()["code"]), (400, "keys_missing"))
        self.fill()
        with mock.patch("agent.core.chat", return_value={"answer": "替身"}):
            self.assertEqual(self.client.post("/api/chat", json={"message": "你好"}).json()["answer"], "替身")

    def test_required_providers_follow_switches(self):
        self.assertEqual(local_api.key_status()["keys_required"], ["deepseek", "glm"])
        with mock.patch.object(glm, "PROVIDER", "glm"):
            # 检索对话节点仍用 DeepSeek，所以调度改回智谱后也不能省略该 Key。
            self.assertEqual(local_api.key_status()["keys_required"], ["deepseek", "glm"])
        with mock.patch.object(config, "LLM_PROVIDER", "qwen"):
            self.assertEqual(local_api.key_status()["keys_required"], ["qwen", "deepseek", "glm"])

    def test_save_clear_and_mask(self):
        response = self.fill()
        self.assertNotIn(FAKE, response.text)
        item = response.json()["items"]["QWEN_API_KEY"]
        self.assertEqual(item, {"set": True, "hint": "…0000", "source": "settings", "editable": True})
        self.assertEqual(config.secret("QWEN_API_KEY"), FAKE)
        self.assertEqual(self.save(QWEN_API_KEY="").status_code, 200)
        self.assertEqual(config.secret("QWEN_API_KEY"), "")
        self.assertNotIn("QWEN_API_KEY", json.loads(config.settings_path().read_text(encoding="utf-8")))

    def test_short_key_is_never_returned(self):
        response = self.save(QWEN_API_KEY="abcd")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("abcd", response.text)

    def test_validation_does_not_echo_key(self):
        for body in ({"QWEN_API_KEY": FAKE + " bad"}, {"QWEN_API_KEY": [FAKE]}, {"QWEN_API_KEY": "x" * 201}, {"unknown": FAKE}, {"QWEN_BASE_URL": "http://example.invalid/"}, {"QWEN_BASE_URL": "https://example.invalid/?key=" + FAKE}):
            response = self.client.put("/api/local/settings", json=body)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(FAKE, response.text)
        response = self.client.put("/api/local/settings", content='{"QWEN_API_KEY": "' + FAKE)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(FAKE, response.text)

    def test_four_sources_and_atomic_readonly_rejection(self):
        self.save(QWEN_API_KEY=FAKE)
        (self.root / ".env").write_text("QWEN_API_KEY=sk-test-file\nGLM_API_KEY=\n", encoding="utf-8")
        config.reload_env()
        self.assertEqual(config.secret("QWEN_API_KEY"), "sk-test-file")
        with mock.patch.dict(os.environ, {"QWEN_API_KEY": "sk-test-env"}):
            config.reload_env()
            self.assertEqual(config.secret("QWEN_API_KEY"), "sk-test-env")
            data = self.client.get("/api/local/settings").json()
            self.assertEqual(data["items"]["QWEN_API_KEY"]["source"], "env")
            self.assertFalse(data["items"]["QWEN_API_KEY"]["editable"])
            response = self.save(QWEN_API_KEY="changed", GLM_API_KEY="changed")
            self.assertEqual((response.status_code, response.json()["code"]), (409, "not_editable"))
            self.assertNotIn("GLM_API_KEY", config.read_settings())
        data = self.client.get("/api/local/settings").json()
        self.assertEqual(data["items"]["QWEN_API_KEY"]["source"], "dotenv")
        self.assertEqual(data["items"]["QWEN_BASE_URL"]["source"], "default")
        self.assertEqual(data["items"]["GLM_API_KEY"]["source"], "none")
        (self.root / ".env").write_text("QWEN_API_KEY=\n", encoding="utf-8")
        config.reload_env()
        self.assertEqual(config.secret("QWEN_API_KEY"), FAKE)

    def test_file_location_permissions_and_backup(self):
        from scripts.backup_db import backup
        with mock.patch.dict(os.environ, {"AGENT_DB": str(self.root / "data" / "agent.db")}):
            self.assertEqual(config.settings_path(), self.root / "data" / "local_settings.json")
        with mock.patch.dict(os.environ, {"LOCAL_SETTINGS_FILE": str(self.root / "custom.json")}):
            self.fill()
            self.assertTrue(config.settings_path().exists())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(config.settings_path().stat().st_mode), 0o600)
        dest = backup(store.DB_PATH)
        self.assertEqual([p.name for p in dest.parent.iterdir()], [dest.name])

    def test_replace_failure_preserves_previous_settings(self):
        self.fill()
        before = config.settings_path().read_bytes()
        with mock.patch("agent.local_api.os.replace", side_effect=OSError("替身失败")):
            self.assertEqual(self.save(QWEN_API_KEY="sk-test-new").status_code, 503)
        self.assertEqual(config.settings_path().read_bytes(), before)
        self.assertEqual(list(config.settings_path().parent.glob(".local-settings-*")), [])

    def test_corrupt_settings_are_not_overwritten(self):
        self.fill()
        config.settings_path().write_text("broken " + FAKE, encoding="utf-8")
        response = self.save(QWEN_API_KEY="new")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(FAKE, response.text)
        self.assertEqual(config.settings_path().read_text(encoding="utf-8"), "broken " + FAKE)

    def test_connection_success_and_skipped_without_usage(self):
        self.save(QWEN_API_KEY=FAKE, DEEPSEEK_API_KEY=FAKE)
        with mock.patch.object(httpx.AsyncClient, "post", new_callable=mock.AsyncMock, return_value=httpx.Response(200, json={"ok": True})) as post:
            data = self.client.post("/api/local/settings/test").json()
        self.assertTrue(data["qwen"]["ok"])
        self.assertTrue(data["deepseek"]["ok"])
        self.assertTrue(data["glm"]["skipped"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(auth.used_today("LOCAL"), 0)

    def test_connection_errors_are_categorized_and_redacted(self):
        self.fill()
        for problem, kind in ((httpx.Response(401, text=FAKE), "auth"), (httpx.Response(500, text=FAKE), "other"), (httpx.ConnectError(FAKE), "network"), (httpx.ReadTimeout(FAKE), "timeout")):
            kwargs = {"side_effect": problem} if isinstance(problem, Exception) else {"return_value": problem}
            with mock.patch.object(httpx.AsyncClient, "post", new_callable=mock.AsyncMock, **kwargs):
                response = self.client.post("/api/local/settings/test")
            self.assertNotIn(FAKE, response.text)
            self.assertTrue(all(value["error"] == kind for value in response.json().values()))

    def test_clients_reload_without_restart(self):
        self.fill()
        payloads = [(glm, "deepseek"), (glm, "glm")]
        for module, provider in payloads:
            prefix = provider.upper()
            with mock.patch.object(glm, "PROVIDER", provider), mock.patch.object(module._session, "post") as post:
                post.return_value.status_code = 200
                post.return_value.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
                for key in ("sk-test-old", "sk-test-new"):
                    self.save(**{prefix + "_API_KEY": key, prefix + "_BASE_URL": "https://example.invalid/v1"})
                    glm.chat([], retries=1)
                    self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer " + key)
                    self.assertEqual(post.call_args.args[0], "https://example.invalid/v1/chat/completions")
        # 以下请求夹具是百炼格式，显式指定提供方，仍验证保存后免重启。
        with mock.patch.object(config, "EMBED_PROVIDER", "qwen"), mock.patch.object(config, "LLM_PROVIDER", "qwen"), mock.patch.object(ocr, "get_provider", return_value="qwen"):
            for key in ("sk-test-old", "sk-test-new"):
                self.save(QWEN_API_KEY=key)
                with mock.patch.object(clients._session, "post") as post:
                    post.return_value.status_code = 200
                    post.return_value.json.return_value = {"data": [{"index": 0, "embedding": [1]}]}
                    self.assertEqual(clients.embed(["测"]), [[1]])
                    self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer " + key)
                with mock.patch.object(llm._session, "post") as post:
                    post.return_value.status_code = 200
                    post.return_value.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
                    llm.chat("", "", {}, "test", retries=0)
                    self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer " + key)
                with mock.patch.object(ocr._session, "post") as post:
                    post.return_value.status_code = 200
                    post.return_value.json.return_value = {"output": {"choices": [{"message": {"content": "ok"}}]}}
                    ocr._call("test", b"fake", "test", retries=1)
                    self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer " + key)

    def test_inflight_retry_keeps_original_credentials(self):
        self.fill()
        calls = []

        def post(url, **kwargs):
            calls.append(kwargs["headers"]["Authorization"])
            if len(calls) == 1:
                self.save(DEEPSEEK_API_KEY="sk-test-new")
                return mock.Mock(status_code=500, text="retry")
            return mock.Mock(status_code=200, json=lambda: {"choices": [{"message": {"content": "ok"}}]})

        with mock.patch.object(glm._session, "post", side_effect=post), mock.patch.object(glm.time, "sleep"):
            glm.chat([], retries=2)
        self.assertEqual(calls, ["Bearer " + FAKE] * 2)
        self.assertEqual(config.secret("DEEPSEEK_API_KEY"), "sk-test-new")

    def test_ai_client_reads_local_settings(self):
        from drawing.plan.ai.client import Client
        self.fill()
        client = Client(self.root / "cache")
        try:
            for provider in ("qwen", "glm", "deepseek"):
                self.assertEqual(client._endpoint(provider)[1], FAKE)
        finally:
            client._http.close()

    def test_settings_responses_and_logs_contain_no_key(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            responses = [self.fill(), self.client.get("/api/local/settings"), self.client.get("/api/health"), self.client.get("/api/me"), self.client.get("/api/drawing/rules")]
            with mock.patch.object(glm._session, "post", return_value=mock.Mock(status_code=401, text=FAKE)):
                with self.assertRaises(glm.GLMError) as raised:
                    glm.chat([], retries=1)
        self.assertNotIn(FAKE, str(raised.exception))
        self.assertNotIn(FAKE, out.getvalue())
        self.assertNotIn(FAKE, "\n".join(response.text for response in responses))

    def test_admin_and_invite_scripts_exit_without_work(self):
        from scripts import admin as admin_script
        scripts = [admin_script]
        with self.subTest("旧邀请码脚本"):
            if not (Path(__file__).resolve().parents[2] / "scripts/invite.py").is_file():
                self.skipTest("公开副本不含旧邀请码命令；管理员断言仍执行")
            from scripts import invite as invite_script
            scripts.append(invite_script)
        for script in scripts:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(script.main(["create", "ignored"]), 0)
            self.assertIn("本地模式没有管理员与邀请码", out.getvalue())


if __name__ == "__main__":
    unittest.main()
