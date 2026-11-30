# -*- coding: utf-8 -*-
"""阶段 5 任务 ①：单成员逐字节不变的对照场景。

capture() 用临时库跑一遍"只有所有者一人的项目 + 不在项目里的窗口"的常用操作，把各接口的返回体（状态码 + JSON）、
调度模型收到的输入、关键写库内容收集成一个字典（时间戳与随机编号已按出现顺序归一化）。
黄金文件 stage5_single_member_golden.json 由未改动的 origin/main（阶段 5 之前）生成；
test_stage5_members.TestSingleMemberByteIdentical 用本分支再跑一遍并要求逐项相同。
本文件只用阶段 5 之前就有的接口（账号用 auth.create_user + 登录），在 origin/main 上也能原样运行。
"""
import json
import os
import re
import tempfile
import time
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import admin, auth, check_rules, core, drawing_api, glm, memory, personal_api, project, store
from agent.app import app
from tests.unit.test_stage4_check_rules import _analysis_multi, _analysis_other_drawing, _dwg, _fake_child_for, _wait

ID_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{12,32}(?![0-9a-f])")
TIME_KEYS = {"seconds", "created_date", "date", "day"}


class _FrozenDatetime:
    """口径来源日期（source_date，"月/日"）取当天；黄金文件生成于 11/24，固定成这一天，场景才不随日期变化（只用于对照场景）。"""

    @staticmethod
    def fromtimestamp(ts, *a, **k):
        from datetime import datetime
        return datetime(2026, 11, 24, 12, 0, 0)


def _norm_factory():
    ids = {}

    def norm(x, key=""):
        if isinstance(x, dict):
            return {k: norm(v, k) for k, v in x.items() if k != "timings"}
        if isinstance(x, list):
            return [norm(v, key) for v in x]
        if isinstance(x, float) or (isinstance(x, int) and not isinstance(x, bool) and key.endswith("_at")):
            return "<t>" if (key.endswith("_at") or key in TIME_KEYS) else x
        if isinstance(x, str):
            if key in TIME_KEYS:
                return "<t>"
            return ID_RE.sub(lambda m: ids.setdefault(m.group(0), f"<id{len(ids) + 1}>"), x)
        return x

    return norm


def capture():
    out = {}
    norm = _norm_factory()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        root = Path(d)
        with mock.patch.object(store, "DB_PATH", root / "scenario.db"), \
                mock.patch.dict(os.environ, {"DRAWING_UPLOAD_DIR": str(root / "uploads"), "PERSONAL_LIB_DIR": str(root / "plib"),
                                             "DRAWING_PLAN_AI": "0", "DRAWING_EXPLAIN_AI": "0"}), \
                mock.patch.object(auth, "reset_at", return_value="2026-11-24T00:00:00+08:00"),                 mock.patch.object(check_rules, "datetime", _FrozenDatetime), \
                mock.patch.object(core, "PREFETCH", False):
            store.init()
            auth.init()
            admin.init()
            drawing_api.init()
            personal_api.init()
            auth.login_limiter._fails.clear()
            auth.register_limiter.clear()
            auth.create_user("solo_a", "valid-pass-123", secq="问题", secq_answer="答案")
            c = TestClient(app)
            assert c.post("/api/auth/login", json={"username": "solo_a", "password": "valid-pass-123"}).status_code == 200

            def rec(name, r):
                try:
                    body = r.json()
                except ValueError:
                    body = {"_text": r.text}
                out[name] = norm({"status": r.status_code, "body": body})
                return body

            def upload(factory, tag, **extra):
                data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0", **extra}
                with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
                    r = c.post("/api/drawing/check", data=data, files={"file": (f"{tag.decode()}.dwg", _dwg(tag))})
                    assert r.status_code == 200, r.text
                    j = r.json()
                    done = _wait(c, j["task_id"])
                return j, done

            rec("me", c.get("/api/me"))
            pid = rec("project_create", c.post("/api/projects", json={"name": "单人项目", "description": "说明", "info": {"建筑类型": "住宅", "层数": 18}}))["id"]
            up, done = upload(lambda _: _analysis_multi(), b"p1", project_id=pid)
            tid, sid = up["task_id"], up["session_id"]
            out["upload"] = norm({k: v for k, v in up.items() if k != "quota"})
            out["done_status"] = done["status"]
            rec("skip", c.post(f"/api/drawing/check/{tid}/confirm/skip"))
            up2, _ = upload(lambda _: _analysis_other_drawing(), b"p2", project_id=pid)
            tid2 = up2["task_id"]
            c.post(f"/api/drawing/check/{tid2}/confirm/skip")
            rec("sidebar", c.get("/api/sidebar"))
            rec("project_detail", c.get(f"/api/projects/{pid}"))
            rec("task_payload", c.get(f"/api/drawing/check/{tid}"))
            rec("task_payload2", c.get(f"/api/drawing/check/{tid2}"))
            rec("tasks", c.get("/api/drawing/tasks"))
            rec("window_of_task", c.get(f"/api/drawing/window/{tid}"))
            rec("layout", c.get(f"/api/drawing/check/{tid}/layout"))
            rec("annotations", c.get(f"/api/drawing/check/{tid}/annotations"))
            rec("turns", c.get(f"/api/session/{sid}/turns"))
            rec("comments", c.get(f"/api/session/{sid}/comments"))
            rec("session_project", c.get(f"/api/session/{sid}/project"))
            rec("session_drawing", c.get(f"/api/session/{sid}/drawing"))
            rec("sessions", c.get("/api/sessions"))
            # 核对口径（项目范围）
            rec("rule_preview", c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}))
            created = rec("rule_create", c.post(f"/api/drawing/check/{tid}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}))
            rid = created["rule"]["rule_id"]
            rec("rules_project", c.get(f"/api/projects/{pid}/check-rules"))
            rec("rules_task", c.get(f"/api/drawing/check/{tid}/check-rules"))
            rec("rules_task_other", c.get(f"/api/drawing/check/{tid2}/check-rules"))
            rec("rule_places", c.get(f"/api/drawing/check-rules/{rid}/places"))
            rec("rule_patch", c.patch(f"/api/drawing/check-rules/{rid}", json={"text": "改过的措辞"}))
            rec("rule_pause", c.patch(f"/api/drawing/check-rules/{rid}", json={"status": "paused"}))
            rec("rule_resume", c.patch(f"/api/drawing/check-rules/{rid}", json={"status": "active"}))
            rec("rule_exclude", c.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": tid2, "object_id": "room-o-same"}))
            rec("rule_unexclude", c.post(f"/api/drawing/check-rules/{rid}/unexclude", json={"task_id": tid2, "object_id": "room-o-same"}))
            rec("task_payload_after_rule", c.get(f"/api/drawing/check/{tid}"))
            rec("task_payload2_after_rule", c.get(f"/api/drawing/check/{tid2}"))
            # 项目记忆
            m1 = rec("memory_add", c.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "本项目的外墙采用幕墙体系"}))
            rec("memory_list", c.get(f"/api/projects/{pid}/memories"))
            rec("memory_patch", c.patch(f"/api/memories/{m1['id']}", json={"text": "本项目的外墙采用单元式幕墙体系"}))
            r_exp = c.get(f"/api/projects/{pid}/memories/export")
            out["memory_export"] = norm({"status": r_exp.status_code, "text": ID_RE.sub("<id>", re.sub(r"\d{4}-\d{2}-\d{2}", "<d>", re.sub(r"\d\d/\d\d", "<d>", r_exp.text)))})
            rec("project_patch_info", c.patch(f"/api/session/{sid}/project", json={"层数": 20}))
            rec("project_patch", c.patch(f"/api/projects/{pid}", json={"name": "单人项目改名", "info": {"建筑类型": "住宅", "层数": 20}}))

            # 对话：图纸窗口里的两轮 + 项目里的规范检索窗口 + 不在项目里的窗口
            glm_calls = []

            def fake_glm(messages, **kw):
                if messages and messages[0].get("role") == "system" and messages[0].get("content") == memory.SYSTEM:
                    return {"content": '{"items": []}'}, {"total_tokens": 1}, 1
                glm_calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
                return {"content": "好的。"}, {"total_tokens": 5}, 1

            def chat(name, body):
                with mock.patch.object(glm, "chat", side_effect=fake_glm), \
                        mock.patch.object(project, "extract", return_value=({}, None)):
                    r = c.post("/api/chat", json=body)
                return rec(name, r)

            chat("chat_drawing_1", {"session_id": sid, "message": "这份图纸还有哪些问题？"})
            chat("chat_drawing_2", {"session_id": sid, "message": "再说一下上一条"})
            chat("chat_qa_in_project", {"message": "你好", "project_id": pid})
            chat("chat_free_1", {"message": "你好呀"})
            out["glm_calls"] = norm(glm_calls)
            rec("sessions_after", c.get("/api/sessions"))
            rec("sidebar_after", c.get("/api/sidebar"))

            # 不在项目里的图纸：开启窗口、口径（图纸范围）
            up3, _ = upload(lambda _: _analysis_multi(), b"p3")
            tid3 = up3["task_id"]
            c.post(f"/api/drawing/check/{tid3}/confirm/skip")
            rec("open_drawing", c.post("/api/drawing/open", json={"drawing_task_id": tid3}))
            rec("window_of_task3", c.get(f"/api/drawing/window/{tid3}"))
            rec("sidebar_nonproject", c.get("/api/sidebar"))
            rec("rule3_preview", c.post(f"/api/drawing/check/{tid3}/check-rules/preview", json={"object_id": "room-0-src", "category": "设备/管井"}))
            c3 = rec("rule3_create", c.post(f"/api/drawing/check/{tid3}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井"}))
            rec("rules3_task", c.get(f"/api/drawing/check/{tid3}/check-rules"))
            rec("task3_payload", c.get(f"/api/drawing/check/{tid3}"))
            rec("rule3_delete", c.delete(f"/api/drawing/check-rules/{c3['rule']['rule_id']}"))

            # 清理：删除图纸窗口、删除项目
            rec("delete_drawing_window", c.delete(f"/api/session/{sid}"))
            rec("project_delete", c.delete(f"/api/projects/{pid}"))
            rec("sidebar_end", c.get("/api/sidebar"))
            rec("rules_after_delete_task_gone", c.get(f"/api/drawing/check/{tid}"))
            with store._lock, store._conn() as conn:
                out["db_turns"] = norm([dict(r) for r in conn.execute(
                    "SELECT idx, user_message, answer_mode, invite_code, drawing_task_id, seq, opening FROM turns ORDER BY id").fetchall()])
                out["db_sessions"] = norm([dict(r) for r in conn.execute(
                    "SELECT id, invite_code, deleted, project_id, kind, title, drawing_series_id FROM sessions ORDER BY rowid").fetchall()])
                out["db_memories"] = norm([dict(r) for r in conn.execute(
                    "SELECT owner, project_id, session_id, category, text FROM memories ORDER BY rowid").fetchall()])
                out["db_rules"] = norm([dict(r) for r in conn.execute("SELECT code, project_id, scope, category, text FROM check_rules").fetchall()])
    return json.loads(json.dumps(out, ensure_ascii=False))
