# -*- coding: utf-8 -*-
"""第 5 步单元测试：邀请码与登录、每日额度、全局并发闸门、登录失败限制、SSE 阶段推送、/api/standards、
/api/drawing/check、回答正文的结构化拆分、统计脚本。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_step5 -v
不调用任何网络接口：问答核心用替身；数据库写到临时目录。
"""
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit5.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, core, store, structured  # noqa: E402
from agent.app import app  # noqa: E402

FAKE = {"session_id": "s", "turn_id": 1, "turn_index": 0, "answer": "a", "answer_mode": "CHAT"}


def login(client, note="测试"):
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = client.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


class TestInvites(unittest.TestCase):
    def setUp(self):
        auth.init()
        auth.login_limiter._fails.clear()

    def test_create_normalize_display(self):
        code = auth.create_code("张三")
        self.assertEqual(len(code), 8)
        self.assertFalse(set(code) & set("01OI"))
        self.assertEqual(auth.normalize(auth.display(code).lower()), code)
        inv = auth.get_invite(" " + auth.display(code).lower() + " ")
        self.assertRegex(inv["uid"], r"^U\d{3}$")
        self.assertIsNone(auth.get_invite("NOPE1234"))

    def test_login_logout_flow(self):
        c = TestClient(app)
        self.assertEqual(c.get("/api/me").status_code, 401)
        u = f"u_{secrets.token_hex(4)}"
        auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        self.assertEqual(c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"}).status_code, 401)
        r = c.post("/api/auth/login", json={"username": u.upper(), "password": "test-pass-123"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("httponly", r.headers["set-cookie"].lower())
        me = c.get("/api/me").json()
        self.assertRegex(me["uid"], r"^U\d{3}$")
        self.assertNotIn("note", me)
        self.assertEqual(me["remaining"], me["daily_limit"])
        self.assertEqual(c.post("/api/logout").status_code, 200)
        self.assertEqual(c.get("/api/me").status_code, 401)

    def test_all_api_need_login_except_health(self):
        c = TestClient(app)
        self.assertEqual(c.get("/api/health").status_code, 200)
        for method, url in [("get", "/api/clause?standard=GB50067&clause_id=4.2.1"), ("get", "/api/standards"),
                            ("post", "/api/chat"), ("post", "/api/chat/stream"), ("post", "/api/feedback"),
                            ("get", "/api/session/x/project"), ("patch", "/api/session/x/project"),
                            ("post", "/api/drawing/check"), ("get", "/figures/GB50067-2014/图表/x.png")]:
            self.assertEqual(getattr(c, method)(url).status_code, 401, url)
        login(c)
        self.assertEqual(c.get("/api/standards").status_code, 200)

    def test_disable_takes_effect_immediately(self):
        c = TestClient(app)
        u = f"u_{secrets.token_hex(4)}"
        inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        self.assertEqual(c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 200)
        code = inv["uid"]
        self.assertEqual(c.get("/api/me").status_code, 200)
        self.assertTrue(auth.set_disabled(code, True))
        self.assertEqual(c.get("/api/me").status_code, 401)
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 403)   # 停用后不能再登录
        self.assertTrue(auth.set_disabled(code, False))
        self.assertEqual(TestClient(app).post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 200)
        self.assertFalse(auth.set_disabled("ZZZZZZZZ"))

    def test_login_failures_locked_by_ip(self):
        c = TestClient(app)
        u = f"u_{secrets.token_hex(4)}"
        auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        u2 = f"u_{secrets.token_hex(4)}"
        auth.create_user(u2, "test-pass-123", secq="问题", secq_answer="答案")
        with mock.patch.dict(os.environ, {"LOGIN_MAX_FAILS": "3"}):
            for _ in range(3):
                self.assertEqual(c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"}).status_code, 401)
            r = c.post("/api/auth/login", json={"username": u2, "password": "test-pass-123"})          # 锁定后即使密码正确也拒绝
            self.assertEqual(r.status_code, 429)
            self.assertEqual(r.json()["code"], "login_locked")
            # 另一个来源 IP 且另一个用户名不受影响（nginx 传来的 X-Real-IP）
            self.assertEqual(c.post("/api/auth/login", json={"username": u2, "password": "test-pass-123"}, headers={"X-Real-IP": "9.9.9.9"}).status_code, 200)

    def test_login_success_clears_failures(self):
        c = TestClient(app)
        u = f"u_{secrets.token_hex(4)}"
        auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        with mock.patch.dict(os.environ, {"LOGIN_MAX_FAILS": "3"}):
            c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"})
            c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"})
            self.assertEqual(c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 200)
            c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"})
            c.post("/api/auth/login", json={"username": u, "password": "wrong-pass"})
            self.assertEqual(c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 200)

    def test_list_invites_shows_usage(self):
        code = auth.create_code("统计")
        auth.consume(code)
        row = next(r for r in auth.list_invites() if r["code"] == code)
        self.assertEqual((row["used_today"], row["disabled"]), (1, 0))


class TestQuota(unittest.TestCase):
    def setUp(self):
        auth.init()

    def test_consume_until_limit_and_reset_next_day(self):
        code = auth.create_code("额度")
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "3"}):
            self.assertEqual([auth.consume(code) for _ in range(4)], [(True, 1), (True, 2), (True, 3), (False, 3)])
            self.assertEqual(auth.quota(code)["remaining"], 0)
            with mock.patch.object(auth, "today", return_value="2099-01-01"):       # 北京时间过了零点
                self.assertEqual(auth.consume(code), (True, 1))

    def test_today_uses_beijing_time(self):
        from datetime import datetime, timezone
        fake = datetime(2026, 10, 20, 16, 30, tzinfo=timezone.utc)      # UTC 16:30 = 北京时间次日 00:30
        with mock.patch.object(auth, "datetime") as dt:
            dt.now.side_effect = lambda tz=None: fake.astimezone(tz) if tz else fake
            self.assertEqual(auth.today(), "2026-10-21")
            self.assertTrue(auth.reset_at().startswith("2026-10-22T00:00:00"))

    def test_concurrent_consume_never_exceeds_limit(self):
        code = auth.create_code("并发额度")
        results = []
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "5"}):
            ts = [threading.Thread(target=lambda: results.append(auth.consume(code)[0])) for _ in range(20)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(sum(results), 5)

    def test_api_returns_429_with_friendly_message(self):
        c = TestClient(app)
        login(c)
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "2"}), mock.patch.object(core, "chat", return_value=FAKE):
            self.assertEqual(c.post("/api/chat", json={"message": "你好"}).status_code, 200)
            self.assertEqual(c.post("/api/chat", json={"message": "你好"}).status_code, 200)
            r = c.post("/api/chat", json={"message": "你好"})
            self.assertEqual(r.status_code, 429)
            body = r.json()
            self.assertEqual((body["code"], body["daily_limit"], body["remaining"]), ("daily_limit", 2, 0))
            self.assertIn("明天零点", body["detail"])
            self.assertTrue(body["reset_at"].endswith("+08:00"))
            self.assertEqual(c.post("/api/chat/stream", json={"message": "你好"}).status_code, 429)      # 流式接口同样计数
            self.assertEqual(c.get("/api/me").json()["remaining"], 0)

    def test_quota_is_per_invite(self):
        a, b = TestClient(app), TestClient(app)
        login(a)
        login(b)
        with mock.patch.dict(os.environ, {"INVITE_DAILY_LIMIT": "1"}), mock.patch.object(core, "chat", return_value=FAKE):
            self.assertEqual(a.post("/api/chat", json={"message": "你好"}).status_code, 200)
            self.assertEqual(a.post("/api/chat", json={"message": "你好"}).status_code, 429)
            self.assertEqual(b.post("/api/chat", json={"message": "你好"}).status_code, 200)

    def test_invalid_message_does_not_consume_quota(self):
        c = TestClient(app)
        login(c)
        self.assertEqual(c.post("/api/chat", json={"message": ""}).status_code, 422)
        self.assertEqual(c.get("/api/me").json()["used_today"], 0)


class TestGate(unittest.TestCase):
    def test_limits_concurrency_and_reports_queue(self):
        gate = auth.Gate(2)
        self.assertTrue(gate.enter())
        self.assertTrue(gate.enter())
        waited = []
        got = []
        t = threading.Thread(target=lambda: got.append(gate.enter(on_wait=waited.append, timeout=5)))
        t.start()
        time.sleep(0.2)
        self.assertEqual(waited, [1])           # 第三个请求排队，并被告知排第 1 位
        self.assertEqual(got, [])
        gate.leave()
        t.join(2)
        self.assertEqual(got, [True])

    def test_queue_timeout(self):
        gate = auth.Gate(1)
        self.assertTrue(gate.enter())
        self.assertFalse(gate.enter(timeout=0.1))
        self.assertEqual(gate.waiting, 0)

    def test_chat_waits_when_gate_full(self):
        c = TestClient(app)
        login(c)
        gate = auth.Gate(1)
        gate.enter()                                   # 占住唯一的名额
        threading.Timer(0.3, gate.leave).start()
        with mock.patch.object(auth, "gate", gate), mock.patch.object(core, "chat", return_value=FAKE):
            self.assertEqual(c.post("/api/chat", json={"message": "你好"}).status_code, 200)

    def test_chat_503_when_queue_timeout(self):
        c = TestClient(app)
        login(c)
        gate = auth.Gate(1)
        gate.enter()
        with mock.patch.object(auth, "gate", gate), mock.patch.dict(os.environ, {"QUEUE_TIMEOUT_S": "1"}), \
                mock.patch.object(core, "chat", return_value=FAKE):
            r = c.post("/api/chat", json={"message": "你好"})
        self.assertEqual((r.status_code, r.json()["code"]), (503, "busy"))


def parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        ev = data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            events.append((ev, data))
    return events


class TestStream(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.code = login(self.c)

    def stream(self, **kw):
        with self.c.stream("POST", "/api/chat/stream", json={"message": "电梯有什么要求", **kw}) as r:
            self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
            return parse_sse("".join(r.iter_text()))

    def test_stage_events_follow_real_stages_then_result(self):
        def fake_chat(sid, message, invite_code="", on_stage=None, **kw):
            for k in ("understand", "retrieve", "verify", "compose"):
                on_stage(k)
                on_stage(k)             # 并行流程的重复信号应被忽略
            return {**FAKE, "session_id": sid}
        with mock.patch.object(core, "chat", side_effect=fake_chat):
            ev = self.stream()
        names = [e for e, _ in ev]
        self.assertEqual(names[0], "accepted")
        self.assertEqual(names[-1], "result")
        stages = [(d["stage"], d["status"]) for e, d in ev if e == "stage"]
        self.assertEqual(stages, [("understand", "start"), ("understand", "done"), ("retrieve", "start"), ("retrieve", "done"),
                                  ("verify", "start"), ("verify", "done"), ("compose", "start"), ("compose", "done")])
        self.assertEqual(ev[-1][1]["answer"], "a")
        self.assertEqual(ev[0][1]["session_id"], ev[-1][1]["session_id"])

    def test_skipped_stages_are_reported(self):
        def fake_chat(sid, message, invite_code="", on_stage=None, **kw):
            on_stage("understand")
            on_stage("compose")          # CLARIFY / 闲聊：不检索
            return FAKE
        with mock.patch.object(core, "chat", side_effect=fake_chat):
            ev = self.stream()
        stages = [(d["stage"], d["status"]) for e, d in ev if e == "stage"]
        self.assertEqual(stages, [("understand", "start"), ("understand", "done"), ("retrieve", "skipped"),
                                  ("verify", "skipped"), ("compose", "start"), ("compose", "done")])

    def test_error_event_when_core_raises(self):
        with mock.patch.object(core, "chat", side_effect=RuntimeError("boom")):
            ev = self.stream()
        self.assertEqual(ev[-1][0], "error")
        self.assertNotIn("boom", json.dumps(ev[-1][1]))          # 内部细节不返回给用户

    def test_queued_event_when_busy(self):
        gate = auth.Gate(1)
        gate.enter()
        threading.Timer(0.4, gate.leave).start()
        with mock.patch.object(auth, "gate", gate), mock.patch.object(core, "chat", return_value=FAKE):
            ev = self.stream()
        names = [e for e, _ in ev]
        self.assertEqual(names[:4], ["accepted", "queued", "started", "result"])
        self.assertEqual(ev[1][1]["position"], 1)
        self.assertIn("稍候", ev[1][1]["message"])

    def test_core_receives_invite_code_and_session(self):
        seen = {}

        def fake_chat(sid, message, invite_code="", on_stage=None, **kw):
            seen.update(sid=sid, code=invite_code)
            return FAKE
        with mock.patch.object(core, "chat", side_effect=fake_chat):
            self.stream(session_id="sess-1")
        self.assertEqual(seen, {"sid": "sess-1", "code": self.code})


class TestSessionOwnership(unittest.TestCase):
    def test_other_invite_cannot_touch_session(self):
        a, b = TestClient(app), TestClient(app)
        code_a = login(a)
        login(b)
        store.get_session("own-sess-1", owner=code_a)
        self.assertEqual(a.get("/api/session/own-sess-1/project").status_code, 200)
        self.assertEqual(b.get("/api/session/own-sess-1/project").status_code, 403)
        self.assertEqual(b.patch("/api/session/own-sess-1/project", json={"层数": 3}).status_code, 403)
        with mock.patch.object(core, "chat", return_value=FAKE):
            self.assertEqual(b.post("/api/chat", json={"session_id": "own-sess-1", "message": "你好"}).status_code, 403)
            self.assertEqual(b.post("/api/chat/stream", json={"session_id": "own-sess-1", "message": "你好"}).status_code, 403)
        tid, _ = store.add_turn("own-sess-1", {"user_message": "m", "rewritten": "", "route": "", "answer_mode": "CHAT", "answer": "a",
                                               "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {},
                                               "invite_code": code_a})
        self.assertEqual(b.post("/api/feedback", json={"session_id": "own-sess-1", "turn_id": tid, "rating": 1}).status_code, 403)
        self.assertEqual(a.post("/api/feedback", json={"session_id": "own-sess-1", "turn_id": tid, "rating": -1, "reason": "引用不准确"}).status_code, 200)

    def test_patch_project_creates_session_before_first_message(self):
        a, b = TestClient(app), TestClient(app)
        code_a = login(a)
        login(b)
        r = a.patch("/api/session/new-sess-by-patch/project", json={"层数": 18})
        self.assertEqual((r.status_code, r.json()["project_info"]), (200, {"层数": 18}))
        self.assertEqual(store.session_owner("new-sess-by-patch"), code_a)
        self.assertEqual(b.patch("/api/session/new-sess-by-patch/project", json={"层数": 3}).status_code, 403)
        self.assertEqual(a.get("/api/session/new-sess-by-patch/project").json()["project_info"], {"层数": 18})

    def test_core_logs_invite_code_on_session_and_turn(self):
        with mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(core.glm, "chat", return_value=({"content": "你好"}, {}, 1)):
            out = core.chat("log-sess-1", "你好", invite_code="ABCD2345")
        self.assertEqual(store.session_owner("log-sess-1"), "ABCD2345")
        self.assertEqual(store.turns("log-sess-1")[0]["invite_code"], "ABCD2345")
        self.assertEqual(out["structured"]["kind"], "chat")
        self.assertEqual(out["lead"], "")
        self.assertGreaterEqual(json.loads(store.turns("log-sess-1")[0]["stages_json"])["total_ms"], 0)   # 报表的耗时列要有值

    def test_legacy_session_without_owner_is_open(self):
        self.assertIsNone(store.session_owner("never-created"))
        store.get_session("legacy-sess")
        self.assertEqual(store.session_owner("legacy-sess"), "")


class TestStandardsAndDrawing(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        login(self.c)

    def test_standards_list(self):
        d = self.c.get("/api/standards").json()
        self.assertEqual(d["count"], 13)                                      # 11/05 新增 D13 GB 50016
        by = {s["code"]: s for s in d["standards"]}
        self.assertEqual(set(by["GB 55037-2022"]), {"code", "name", "status", "effective_date", "whole_abolished", "qa_enabled",
                                                     "partial_deprecation"})
        self.assertEqual(by["GB 55037-2022"]["name"], "建筑防火通用规范")
        self.assertEqual(by["GB 55037-2022"]["effective_date"], "2023-06-01")
        self.assertFalse(by["GB 55037-2022"]["whole_abolished"])
        self.assertTrue(by["GB 50340-2016"]["whole_abolished"])               # 老年人居住建筑设计规范：整本废止
        self.assertFalse(by["GB 50340-2016"]["qa_enabled"])
        self.assertEqual(by["GB 50096-2011"]["partial_deprecation"]["by"], "GB 55038-2025")   # 部分条文被废止
        self.assertFalse(by["GB 50096-2011"]["whole_abolished"])

    def test_drawing_check_open(self):
        # 第 6 步起图纸自查已开放（详细用例见 tests/unit/test_drawing_api.py）：不带文件 → 422；不是 DWG → 415
        r = self.c.post("/api/drawing/check")
        self.assertEqual((r.status_code, r.json()["code"]), (422, "no_file"))
        r = self.c.post("/api/drawing/check", files={"file": ("a.dwg", b"x")})
        self.assertEqual((r.status_code, r.json()["code"]), (415, "not_dwg"))


BODY_FULL = ("结合你的项目条件（住宅、18 层）检索\n\n【简要回答】\n\n"
             "1. 最高入户层为十二层及十二层以上的住宅建筑，每个住宅单元应至少设置2台电梯。 [c1]\n\n"
             "2. 七层及七层以上住宅电梯应在设有户门和公共走廊的每层设站。 [c1] [c4]（所引[c1]为已废止的原强制性条文，见废止提示）"
             "（待验证：部分依据未通过校对；待验证：要点中的数值未见于条文的非表格文字，请对照附图核对）\n\n"
             "另有 11 条相关规定（已折叠，可继续追问）：第 8.1 节 供配电（10 条）、第 3.2 节 性能要求（1 条）\n\n"
             "【尚无法确认】\n\n当前 Evidence 尚不足以确认：\n- 表 4.2.1 中的具体数值\n- 地方标准的另行规定\n\n"
             "以下要点或依据未通过校对：\n要点 3：依赖引用 c3 均未通过校对，本要点未输出。\n\n"
             "【废止提示】\n\n- GB 50096-2011 第 6.4.1 条已废止。\n\n"
             "【规范依据】\n\n[c1]《住宅项目规范》GB 55038-2025，条文 4.2.4\n“原文。”")


class TestStructured(unittest.TestCase):
    def test_parse_full_answer(self):
        s = structured.parse_qa(BODY_FULL)
        self.assertEqual(s["prefix"], "住宅、18 层")
        self.assertEqual([p["no"] for p in s["points"]], [1, 2])
        p1, p2 = s["points"]
        self.assertEqual(p1["text"], "最高入户层为十二层及十二层以上的住宅建筑，每个住宅单元应至少设置2台电梯。")
        self.assertEqual(p1["cites"], ["c1"])
        self.assertEqual((p1["pending"], p1["abolished_cites"]), ([], []))
        self.assertEqual(p2["cites"], ["c1", "c4"])
        self.assertEqual(p2["abolished_cites"], ["c1"])
        self.assertEqual(p2["pending"], ["待验证：部分依据未通过校对", "待验证：要点中的数值未见于条文的非表格文字，请对照附图核对"])
        self.assertEqual(s["folded_count"], 11)
        self.assertEqual(s["unconfirmed"]["missing"], ["表 4.2.1 中的具体数值", "地方标准的另行规定"])
        self.assertEqual(s["unconfirmed"]["failed"], ["要点 3：依赖引用 c3 均未通过校对，本要点未输出。"])
        self.assertFalse(s["unconfirmed"]["limited_note"])

    def test_points_text_is_verbatim(self):
        s = structured.parse_qa(BODY_FULL)
        for p in s["points"]:
            self.assertIn(p["text"], BODY_FULL)                    # 要点原文只拆分、不改写

    def test_limited_note_and_plain_sections(self):
        s = structured.parse_qa("【简要回答】\n\n1. 甲。 [c1]\n\n【尚无法确认】\n\n当前 Evidence 仅支持以上部分要点，尚不足以完整回答用户问题。")
        self.assertTrue(s["unconfirmed"]["limited_note"])
        s = structured.parse_qa("【回答】\n\n请补充前室类型。")
        self.assertEqual((s["plain"], s["points"]), ("请补充前室类型。", []))
        s = structured.parse_qa("【回答】\n\n当前没有满足依据校对要求的回答要点。\n\n【校对说明】\n\n要点 1：依赖引用 c1 均未通过校对。")
        self.assertEqual(s["reasons"], ["要点 1：依赖引用 c1 均未通过校对。"])

    def test_error_flag(self):
        self.assertTrue(structured.build_qa("【回答】\n\n本次规范检索超出时间上限。", {"status": "error"})["error"])
        self.assertFalse(structured.build_qa("【回答】\n\nx", {"status": "ok"})["error"])

    def test_multiline_point_text(self):
        s = structured.parse_qa("【简要回答】\n\n1. 第一行\n第二行 [c2]\n\n2. 乙。 [c3]")
        self.assertEqual(s["points"][0]["text"], "第一行\n第二行")
        self.assertEqual(len(s["points"]), 2)


class TestReportScript(unittest.TestCase):
    def test_stats_and_export(self):
        from scripts import report
        rows = [{"uid": "U001", "major": "建筑", "feedback": 1, "created_at": 1.0, "seq": 1}, {"uid": "U001", "major": "建筑", "feedback": -1, "created_at": 2.0, "seq": 2},
                {"uid": "U001", "major": "建筑", "feedback": None, "created_at": 3.0, "seq": 6}, {"uid": "", "major": "", "feedback": 1, "created_at": 4.0, "seq": 1}]
        items = report.stats(rows)
        a = next(s for s in items if s["uid"] == "U001")
        self.assertEqual((a["turns"], a["likes"], a["dislikes"], a["rated"], a["good_rate"]), (3, 1, 1, 2, 0.5))
        self.assertEqual((a["task"], a["self"]), (2, 1))                       # 前 5 条规定任务，之后自主提问
        self.assertEqual(report.total(items)["turns"], 4)
        self.assertEqual(report.pct(None), "—")

    def test_export_from_real_db(self):
        from openpyxl import load_workbook
        from scripts import report
        u = auth.create_user("report_u", "test-pass-123", secq="问题", secq_answer="答案")
        uid = u["uid"]
        code = uid
        store.get_session("rep-sess", owner=code)
        tid, _ = store.add_turn("rep-sess", {"user_message": "电梯有什么要求", "rewritten": "18层住宅的电梯有什么要求？", "route": "DIRECT_RETRIEVAL",
                                             "answer_mode": "FULL", "answer": "a", "tools": [],
                                             "citations": [{"standard_code": "GB 55038-2025", "clause_id": "4.2.4", "used": True}],
                                             "stages": {"total_ms": 12300}, "tokens": 99, "project": {"层数": 18}, "result": {},
                                             "invite_code": code})
        store.add_feedback("rep-sess", tid, -1, "引用不准确")
        out = Path(_tmp) / "report.xlsx"
        report.main(["--out", str(out)])
        wb = load_workbook(out)
        self.assertEqual(wb.sheetnames, ["汇总", "问答日志"])
        header = [c.value for c in wb["问答日志"][1]]
        for col in ("用户编号", "专业", "问题", "改写后的问题", "档位", "引用", "反馈", "耗时(秒)", "规定任务/自主", "对话解决状态"):
            self.assertIn(col, header)
        self.assertNotIn("邀请码", header)
        self.assertNotIn("备注", header)
        row = next(r for r in wb["问答日志"].iter_rows(min_row=2, values_only=True) if r[header.index("会话")] == "rep-sess")
        d = dict(zip(header, row))
        self.assertEqual((d["用户编号"], d["问题"], d["档位"], d["引用"], d["反馈"], d["反馈原因"], d["耗时(秒)"], d["规定任务/自主"], d["对话解决状态"]),
                         (uid, "电梯有什么要求", "FULL", "GB 55038-2025 第 4.2.4 条", "👎", "引用不准确", 12.3, "规定任务", "未确认"))
        for sheet in wb:                                                          # 导出里没有用户名
            for r in sheet.iter_rows(values_only=True):
                self.assertNotIn(u["username"], [str(x) for x in r])


class TestBackup(unittest.TestCase):
    def test_backup_keeps_14_days(self):
        import sqlite3
        from scripts import backup_db
        d = Path(tempfile.mkdtemp())
        db = d / "x.db"
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE t(a)")
        c.execute("INSERT INTO t VALUES (1)")
        c.commit()
        c.close()
        now = time.time()
        old = d / "backups"
        old.mkdir()
        for name, age in (("agent_old.db", 15), ("agent_recent.db", 13)):
            f = old / name
            f.write_bytes(b"x")
            os.utime(f, (now - age * 86400, now - age * 86400))
        dest = backup_db.backup(db, 14, now)
        names = sorted(p.name for p in old.glob("agent_*.db"))
        self.assertIn(dest.name, names)
        self.assertIn("agent_recent.db", names)        # 13 天前的保留
        self.assertNotIn("agent_old.db", names)        # 15 天前的清理
        self.assertEqual(sqlite3.connect(dest).execute("SELECT a FROM t").fetchone(), (1,))   # 备份内容完整


if __name__ == "__main__":
    unittest.main()
