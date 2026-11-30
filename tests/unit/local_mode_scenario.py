# -*- coding: utf-8 -*-
"""在线回归场景：基准在 c631666 的未修改实现上采集，只使用临时库与假配置。"""
import os
import tempfile
from pathlib import Path
from unittest import mock


def capture():
    from fastapi.testclient import TestClient
    from agent import admin, auth, drawing_api, store
    from agent.app import app
    from retrieval import config

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory, mock.patch.dict(os.environ, {}, clear=True), \
            mock.patch.object(config, "ROOT", Path(directory)), \
            mock.patch.object(store, "DB_PATH", Path(directory) / "fixture.db"), \
            mock.patch.object(auth, "_FILE_ENV", {}), \
            mock.patch.object(auth, "reset_at", return_value="2026-11-16T00:00:00+08:00"):
        if hasattr(config, "reload_env"):
            config.reload_env()
        auth.init()
        admin.init()
        auth.login_limiter._fails.clear()
        auth.create_user("lin_arch", "lin-arch-2026", secq="你第一份工作所在的设计院叫什么？", secq_answer="华东院")
        client = TestClient(app)

        def request(method, path, **kwargs):
            response = getattr(client, method)(path, **kwargs)
            return {"status": response.status_code, "body": response.json()}

        out = {"anonymous": request("get", "/api/me"),
               "login_invalid": request("post", "/api/auth/login", json={"username": "lin_arch", "password": "wrong-password"}),
               "login": request("post", "/api/auth/login", json={"username": "lin_arch", "password": "lin-arch-2026"}),
               "me": request("get", "/api/me"),
               "admin_status": request("get", "/api/admin/status"),
               "admin_denied": request("get", "/api/admin/overview"),
               "quota_default": auth.quota("U001"),
               "drawing_default": drawing_api.dev_flags(),
               "privacy_ai_on": drawing_api.privacy_text()}
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "1"}):
            out["consume"] = [list(auth.consume("U001")), list(auth.consume("U001"))]
            out["quota_used"] = auth.quota("U001")
        with mock.patch.dict(os.environ, {"DRAWING_PLAN_AI": "0"}):
            out["privacy_ai_off"] = drawing_api.privacy_text()
        with mock.patch.dict(os.environ, {k: "0" for k in ("DRAWING_DAILY_LIMIT", "DRAWING_REVISE_QUOTA", "DRAWING_RETENTION_HOURS", "DRAWING_RESULT_RETENTION_DAYS")}):
            out["drawing_dev"] = drawing_api.dev_flags()
            out["privacy_dev"] = drawing_api.privacy_text()
        Path(directory, ".env").write_text("QWEN_API_KEY=sk-test-file\nGLM_API_KEY=\nCUSTOM=original\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"QWEN_API_KEY": "sk-test-env", "CUSTOM": "override", "GLM_API_KEY": "", "UNRELATED": "ignored", "DEEPSEEK_API_KEY": "sk-test-ds"}):
            out["load_env"] = config.load_env()
        if hasattr(config, "reload_env"):
            config.reload_env()
        return out
