# -*- coding: utf-8 -*-
"""阶段 2 任务 ③单元测试：项目记忆与窗口记忆、自动提取与代码校验、注入调度上下文、CRUD 与导出导入、挂接点。

全部使用临时 SQLite 数据库与替身，不调用任何真实模型。
"""
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit_memory.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, auth, core, drawing_api, drawing_tools, glm, memory, personal_api, project, projects, store, tools  # noqa: E402
from agent.app import app  # noqa: E402

core.PREFETCH = False
DWG_BYTES = b"AC1027" + b"\x00" * 100


def _qa_res():
    return {
        "status": "ok",
        "answer_mode": "FULL",
        "route": "DIRECT_RETRIEVAL",
        "answer": "【简要回答】\n\n1. 楼梯梯段净宽不应小于 1.10 m。 [c1]\n\n【规范依据】\n\n[c1] 原文",
        "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
        "deprecation_notices": [],
        "outline": [],
        "folded_groups": [],
        "folded_items": [],
        "clarification": {},
        "trace": {"tokens": 12, "stages_ms": {}},
    }


def _tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _login_client(username):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"username": username, "password": "valid-pass-123"})
    assert r.status_code == 200, r.text
    r2 = c.post("/api/auth/secq", json={"question": "设计院名称？", "answer": "华东院"})
    assert r2.status_code == 200, r2.text
    return c, r.json()["uid"]


class TestMemoryModule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (
            mock.patch.object(store, "DB_PATH", root / "memory_test.db"),
            mock.patch.dict(os.environ, {
                "DRAWING_UPLOAD_DIR": str(root / "drawing_uploads"),
                "PERSONAL_LIB_DIR": str(root / "personal_lib"),
                "DRAWING_PLAN_AI": "0",
                "DRAWING_EXPLAIN_AI": "0",
            }),
        ):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()
        with memory._import_lock:
            memory._import_tokens.clear()
        self.a, self.uid_a = _login_client("mem_user_a")
        self.b, self.uid_b = _login_client("mem_user_b")

    def _dispatch_router(self, mem_fn, scheduler_reply=None):
        """按系统提示词区分调度模型 / 项目信息提取 / 记忆提取三种 glm.chat 调用。"""
        captured = {"scheduler": [], "memory": [], "project": []}

        def fake_glm(messages, **kw):
            sys_txt = messages[0]["content"] if messages else ""
            if sys_txt == memory.SYSTEM:
                captured["memory"].append((messages, kw))
                return mem_fn(messages), {"total_tokens": 3}, 2
            if sys_txt == project.SYSTEM:
                captured["project"].append((messages, kw))
                return {"content": "{}"}, {"total_tokens": 2}, 1
            captured["scheduler"].append((messages, kw))
            reply = scheduler_reply if scheduler_reply is not None else {"content": "好的。"}
            return reply, {"total_tokens": 5}, 1

        return fake_glm, captured

    def test_prompt_matches_doc_when_present_and_cue_examples(self):
        doc_path = Path(__file__).resolve().parents[2] / "docs" / "提示词改动_阶段2记忆提取_20261121.md"
        if doc_path.exists():
            txt = doc_path.read_text(encoding="utf-8")
            m = re.search(r"## 2\. 系统提示词[^\n]*\n+```text\n(.*?)\n```", txt, re.S)
            self.assertIsNotNone(m)
            self.assertEqual(memory.SYSTEM, m.group(1))

        # 第 7 节 6 个例子
        pid = self.a.post("/api/projects", json={"name": "示例项目"}).json()["id"]

        # 例 5：无明确项目事实时不写入（"楼梯"虽命中线索词但属于提问，模型输出 []；不命中线索词时根本不调用模型）
        fake_glm, cap = self._dispatch_router(lambda _m: {"content": '{"items": []}'})
        with mock.patch.object(glm, "chat", side_effect=fake_glm):
            r5 = self.a.post("/api/chat", json={"project_id": pid, "message": "住宅楼梯梯段净宽是多少"}).json()
        self.assertEqual(r5["memory_updates"], [])
        self.assertEqual(r5["memory_notice"], "")

        fake_glm_nocue, cap_nocue = self._dispatch_router(lambda _m: {"content": '{"items": []}'})
        with mock.patch.object(glm, "chat", side_effect=fake_glm_nocue):
            r_nocue = self.a.post("/api/chat", json={"project_id": pid, "message": "请问防火分区面积要求"}).json()
        self.assertEqual(len(cap_nocue["memory"]), 0)
        self.assertEqual(r_nocue["memory_updates"], [])

        # 例 4："这次简短点"不命中线索词，不调用模型且无写入
        fake_glm4, cap4 = self._dispatch_router(lambda _m: {"content": '{"items": []}'})
        with mock.patch.object(glm, "chat", side_effect=fake_glm4):
            r4 = self.a.post("/api/chat", json={"project_id": pid, "message": "这次简短点"}).json()
        self.assertEqual(len(cap4["memory"]), 0)
        self.assertEqual(r4["memory_updates"], [])

        # 例 1："标准层是一梯四户，两部剪刀楼梯共用前室"
        fake_glm1, cap1 = self._dispatch_router(
            lambda _m: {"content": json.dumps({"items": [{"category": "项目事实", "text": "标准层为一梯四户，两部剪刀楼梯共用前室"}]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm1):
            r1 = self.a.post("/api/chat", json={"project_id": pid, "message": "我们这个项目标准层是一梯四户，两部剪刀楼梯共用前室"}).json()
        self.assertEqual(len(cap1["memory"]), 1)
        self.assertIn("已有记忆（编号：类别｜内容）：\n无\n用户消息：", cap1["memory"][0][0][1]["content"])
        self.assertEqual(len(r1["memory_updates"]), 1)
        self.assertEqual(r1["memory_updates"][0]["category"], "项目事实")
        self.assertEqual(r1["memory_notice"], "已记入项目记忆：标准层为一梯四户，两部剪刀楼梯共用前室")

        # 例 2：仅有项目信息 6 字段，哪怕模型错输出，代码校验也过滤掉
        fake_glm2, _ = self._dispatch_router(
            lambda _m: {"content": json.dumps({"items": [
                {"category": "项目事实", "text": "18层住宅"},
                {"category": "项目事实", "text": "高度54米"},
                {"category": "项目事实", "text": "耐火等级二级"},
                {"category": "项目事实", "text": "居住用地"},
                {"category": "项目事实", "text": "项目在上海市"},
            ]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm2):
            r2 = self.a.post("/api/chat", json={"project_id": pid, "message": "我在做一个 18 层住宅，建筑高度 54 米"}).json()
        self.assertEqual(r2["memory_updates"], [])
        self.assertEqual(r2["memory_notice"], "")

        # 例 3："以后回答先给结论再列条文"
        fake_glm3, _ = self._dispatch_router(
            lambda _m: {"content": json.dumps({"items": [{"category": "回答偏好", "text": "回答先给结论再列条文"}]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm3):
            r3 = self.a.post("/api/chat", json={"project_id": pid, "message": "以后回答先给结论再列条文"}).json()
        self.assertEqual(r3["memory_updates"][0]["category"], "回答偏好")
        self.assertEqual(r3["memory_notice"], "已记入项目记忆：回答先给结论再列条文")

        # 例 6：替代已有记忆（m3）
        m_old = self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "地下一层设人防"}).json()
        # 此时项目内有 3 条记忆：m1=地下一层设人防(最新), m2=回答先给结论..., m3=标准层...
        fake_glm6, cap6 = self._dispatch_router(
            lambda msgs: {"content": json.dumps({"items": [{"category": "检查范围", "text": "暂不考虑人防", "replaces": ["m1"]}]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm6):
            r6 = self.a.post("/api/chat", json={"project_id": pid, "message": "人防先不考虑了"}).json()
        self.assertIn("m1：项目事实｜地下一层设人防", cap6["memory"][0][0][1]["content"])
        self.assertEqual(r6["memory_updates"][0]["replaced"], [m_old["id"]])
        self.assertEqual(r6["memory_notice"], "已更新项目记忆：暂不考虑人防")
        active_texts = [x["text"] for x in self.a.get(f"/api/projects/{pid}/memories").json()["memories"]]
        self.assertNotIn("地下一层设人防", active_texts)
        self.assertIn("暂不考虑人防", active_texts)

    def test_validation_dedup_replace_and_limits(self):
        pid = self.a.post("/api/projects", json={"name": "校验项目"}).json()["id"]
        sid = store.new_session_id()
        store.get_session(sid, owner=self.uid_a, kind="qa")

        # 单次最多 5 条、拒绝核对口径、拒绝超 60 字与不足 2 字、去重（含 NFKC 与标点/包含）
        cands = [
            {"category": "核对口径", "text": "楼梯间按封闭楼梯间核对"},
            {"category": "项目事实", "text": "字"},
            {"category": "项目事实", "text": "超长记忆" * 16},
            {"category": "项目事实", "text": "阳台均为封闭阳台"},
            {"category": "项目事实", "text": "阳台 均为 封闭阳台！"},  # 与上一条重复
        ]
        res = memory.apply(cands, owner=self.uid_a, project_id=pid, session_id=sid, turn_id=1, window_title="测试")
        self.assertEqual([u["text"] for u in res["updates"]], ["阳台均为封闭阳台"])

        # 6 条合法候选（其中第 1 条被已有记忆包含而跳过后，其余 5 条写入，或 6 条全新候选只取前 5 条）
        cands2 = [
            {"category": "检查范围", "text": "只看住宅设计相关规范"},
            {"category": "回答偏好", "text": "引用规范时附条文原文"},
            {"category": "项目事实", "text": "地下一层设非机动车库"},
            {"category": "项目事实", "text": "首层为架空层不作商业"},
            {"category": "检查范围", "text": "暂不考虑商业裙房部分"},
            {"category": "项目事实", "text": "第6条超出单次5条截断"},
        ]
        res2 = memory.apply(cands2, owner=self.uid_a, project_id=pid, session_id=sid, turn_id=2, window_title="测试")
        self.assertEqual(len(res2["updates"]), 5)
        self.assertNotIn("第6条超出单次5条截断", [u["text"] for u in res2["updates"]])

        # 项目上限 50 条：填满到 50，再写提示已满，但替代仍可成功
        for i in range(44):
            self.assertEqual(len(memory.apply(
                [{"category": "项目事实", "text": f"项目条件编号第{i + 100}项设计要求"}],
                owner=self.uid_a, project_id=pid, session_id=sid, turn_id=10 + i, window_title="测试"
            )["updates"]), 1)
        full_res = memory.apply(
            [{"category": "项目事实", "text": "第51条应该被上限拦截"}],
            owner=self.uid_a, project_id=pid, session_id=sid, turn_id=99, window_title="测试"
        )
        self.assertEqual(full_res["updates"], [])
        self.assertEqual(full_res["notice"], "项目记忆已满 50 条，请在项目记忆里整理")

        # 在满 50 条时替代旧条文仍允许写入
        target_id = res["updates"][0]["id"]
        rep_res = memory.apply(
            [{"category": "项目事实", "text": "所有住宅阳台为开敞阳台", "replaces": [target_id, "bad-id"]}],
            owner=self.uid_a, project_id=pid, session_id=sid, turn_id=100, window_title="测试"
        )
        self.assertEqual(len(rep_res["updates"]), 1)
        self.assertEqual(rep_res["updates"][0]["replaced"], [target_id])
        self.assertEqual(rep_res["notice"], "已更新项目记忆：所有住宅阳台为开敞阳台")

        # 窗口上限 20 条
        for i in range(20):
            r = memory.apply(
                [{"category": "项目事实", "text": f"窗口条件编号第{i + 200}项设计要求"}],
                owner=self.uid_a, project_id=None, session_id=sid, turn_id=200 + i, window_title="自由窗口"
            )
            self.assertEqual(len(r["updates"]), 1)
        w_full = memory.apply(
            [{"category": "项目事实", "text": "第21条窗口记忆应被拦截"}],
            owner=self.uid_a, project_id=None, session_id=sid, turn_id=230, window_title="自由窗口"
        )
        self.assertEqual(w_full["updates"], [])
        self.assertEqual(w_full["notice"], "窗口记忆已满 20 条，请在窗口记忆里整理")

    def test_timeout_and_under_5s_skip_without_breaking_answer(self):
        # 1. 模型提取超时/报错：回答照常，memory_updates 为空，不提示用户，stages 记 memory_error
        def timeout_glm(messages, **kw):
            sys_txt = messages[0]["content"]
            if sys_txt == memory.SYSTEM:
                raise glm.GLMError("timeout", "timeout")
            if sys_txt == project.SYSTEM:
                return {"content": "{}"}, {"total_tokens": 1}, 1
            return _tool_msg("regulation_qa", {"question": "电梯设置要求"}), {"total_tokens": 5}, 1

        with mock.patch.object(glm, "chat", side_effect=timeout_glm), \
                mock.patch.object(tools, "execute", return_value=_qa_res()):
            out = core.chat(store.new_session_id(), "我们这个项目电梯怎么设", invite_code=self.uid_a)
        self.assertEqual(out["answer_mode"], "FULL")
        self.assertEqual(out["memory_updates"], [])
        self.assertEqual(out["memory_notice"], "")
        self.assertIn("memory_error", out["timings"])

        # 2. 整轮剩余不足 5 秒时放弃等待：回答照常，不阻塞
        def slow_mem_glm(messages, **kw):
            sys_txt = messages[0]["content"]
            if sys_txt == memory.SYSTEM:
                time.sleep(0.3)
                return {"content": '{"items": [{"category": "项目事实", "text": "阳台均为封闭阳台"}]}'}, {"total_tokens": 1}, 300
            if sys_txt == project.SYSTEM:
                return {"content": "{}"}, {"total_tokens": 1}, 1
            return {"content": "你好。"}, {"total_tokens": 5}, 1

        with mock.patch.object(core, "TURN_BUDGET_S", 4), \
                mock.patch.object(core, "MIN_DISPATCH_S", 1), \
                mock.patch.object(core, "FALLBACK_RESERVE_S", 0), \
                mock.patch.object(glm, "chat", side_effect=slow_mem_glm):
            t0 = time.time()
            out2 = core.chat(store.new_session_id(), "我们阳台为封闭阳台", invite_code=self.uid_a)
            elapsed = time.time() - t0
        self.assertLess(elapsed, 0.25)
        self.assertEqual(out2["memory_updates"], [])
        self.assertEqual(out2["timings"]["memory_error"], "剩余时间不足，放弃记忆提取")
        self.assertEqual(out2["answer_mode"], "CHAT")

    def test_scope_info_mismatch_and_second_turn_byte_diff(self):
        pid = self.a.post("/api/projects", json={"name": "范围测试项目", "info": {"建筑类型": "住宅"}}).json()["id"]
        # 1. info_mismatch=1 的窗口仍读写项目记忆，而项目信息保持独立
        sid_mm = store.new_session_id()
        store.get_session(sid_mm, owner=self.uid_a, kind="qa")
        with store._lock, store._conn() as c:
            c.execute("UPDATE sessions SET project_id=?, info_mismatch=1, project_json=? WHERE id=?",
                      (pid, json.dumps({"建筑类型": "办公楼"}, ensure_ascii=False), sid_mm))
        fake_glm, _ = self._dispatch_router(
            lambda _m: {"content": json.dumps({"items": [{"category": "项目事实", "text": "阳台均为封闭阳台"}]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm):
            r_mm = self.a.post("/api/chat", json={"session_id": sid_mm, "message": "我们的阳台均为封闭阳台"}).json()
        self.assertEqual(r_mm["memory_notice"], "已记入项目记忆：阳台均为封闭阳台")
        # 同项目另一个窗口能看到这条项目记忆
        self.assertEqual(len(self.a.get(f"/api/projects/{pid}/memories").json()["memories"]), 1)

        # 2. 硬性规则第 3 条：同一会话第二轮在"有一条生效记忆"与"没有记忆"两种情况下，调度模型收到的消息只差记忆那一段
        s_with = store.new_session_id()
        s_without = store.new_session_id()
        fake_glm_plain, cap_plain = self._dispatch_router(
            lambda _m: {"content": '{"items": []}'},
            scheduler_reply=_tool_msg("regulation_qa", {"question": "楼梯梯段净宽是多少"}),
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm_plain), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex_plain:
            self.a.post("/api/chat", json={"session_id": s_with, "message": "楼梯梯段净宽是多少"})
            self.a.post("/api/chat", json={"session_id": s_without, "message": "楼梯梯段净宽是多少"})

        # 给 s_with 写入一条窗口记忆（第二轮将注入），s_without 不写
        self.a.post(f"/api/session/{s_with}/memories", json={"category": "项目事实", "text": "阳台均为封闭阳台"})
        cap_plain["scheduler"].clear()

        with mock.patch.object(glm, "chat", side_effect=fake_glm_plain), \
                mock.patch.object(tools, "execute", return_value=_qa_res()) as ex_t2:
            ans_with = self.a.post("/api/chat", json={"session_id": s_with, "message": "那疏散楼梯呢"}).json()
            ans_without = self.a.post("/api/chat", json={"session_id": s_without, "message": "那疏散楼梯呢"}).json()

        msg_with = cap_plain["scheduler"][0][0]
        msg_without = cap_plain["scheduler"][1][0]
        self.assertEqual(msg_with[0], msg_without[0])  # system 逐字节相同
        mem_prefix = (
            "窗口记忆（用户此前明确说过的，供理解提问与改写检索问题；不改变规范结论）：\n"
            "- [项目事实] 阳台均为封闭阳台\n"
        )
        self.assertIn(mem_prefix, msg_with[1]["content"])
        self.assertEqual(msg_with[1]["content"].replace(mem_prefix, "", 1), msg_without[1]["content"])
        # answer 与 structured 不因记忆改变，regulation_qa 参数不含记忆
        self.assertEqual(ans_with["answer"], ans_without["answer"])
        self.assertEqual(ans_with["structured"], ans_without["structured"])
        self.assertEqual(ex_t2.call_args_list[0][0], ex_t2.call_args_list[1][0])

    def test_context_position_limit_20_uses_and_no_leak_to_prefetch_or_summarize(self):
        pid = self.a.post("/api/projects", json={"name": "注入测试"}).json()["id"]
        sid = store.new_session_id()
        store.get_session(sid, owner=self.uid_a, project_id=pid, kind="qa")
        # 造 25 条记忆 + 1 条已忘记的记忆
        ids = []
        for i in range(25):
            r = self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": f"注入排序条目第{i + 1:02d}号设计条件"}).json()
            ids.append(r["id"])
            time.sleep(0.005)
        forgotten = self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "这条已经被忘记不应注入"}).json()
        self.a.delete(f"/api/memories/{forgotten['id']}")

        # 造关联图纸 + 摘要，检查注入位置：图纸关联之后、摘要之前
        s = store.get_session(sid, create=False)
        s["summary"] = "之前聊过建筑防火。"
        s["state"]["drawing_task_id"] = "fake-task"
        store.save_session(s)
        s = store.get_session(sid, create=False)

        with mock.patch.object(drawing_tools, "context_line", return_value="关联的图纸自查任务：test.dwg"):
            ctx = core._context(s)
        pos_draw = ctx.index("关联的图纸自查任务：test.dwg")
        pos_mem = ctx.index("项目记忆（用户此前明确说过的，供理解提问与改写检索问题；不改变规范结论）：")
        pos_sum = ctx.index("较早对话的摘要：之前聊过建筑防火。")
        self.assertLess(pos_draw, pos_mem)
        self.assertLess(pos_mem, pos_sum)
        self.assertNotIn("这条已经被忘记不应注入", ctx)

        mem_lines = [ln for ln in ctx[pos_mem:pos_sum].splitlines() if ln.startswith("- [")]
        self.assertEqual(len(mem_lines), 20)
        # 最新的 20 条（第 25 号到第 06 号）被注入并递增 uses=1，最旧的 5 条 uses=0
        self.assertIn("第25号", mem_lines[0])
        self.assertNotIn("第01号", ctx)
        all_mems = {m["id"]: m for m in self.a.get(f"/api/projects/{pid}/memories").json()["memories"]}
        self.assertEqual(all_mems[ids[-1]]["uses"], 1)
        self.assertEqual(all_mems[ids[0]]["uses"], 0)

        # _prefetch_qa 与 _summarize 不包含记忆
        with mock.patch.object(tools, "execute", return_value=_qa_res()) as ex_pf:
            core._prefetch_qa("楼梯净宽是多少", None, {}, time.time() + 20)
        self.assertEqual(ex_pf.call_args[0], ("regulation_qa", {"question": "楼梯净宽是多少"}, {}))

        with store._lock, store._conn() as c:
            for k in range(10):
                c.execute(
                    "INSERT INTO turns(session_id, idx, created_at, user_message, rewritten, route, answer_mode, answer, tools_json, citations_json, stages_json, tokens, project_json, result_json, invite_code) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, k, time.time(), f"问题{k}", f"问题{k}", "DIRECT", "FULL", "答", "[]", "[]", "{}", 1, "{}", "{}", self.uid_a),
                )
        sum_msgs = []
        with mock.patch.object(glm, "chat", side_effect=lambda msgs, **kw: (sum_msgs.append(msgs) or {"content": "摘要"}, {}, 1)):
            core._summarize(s, deadline=time.time() + 30)
        self.assertEqual(len(sum_msgs), 1)
        self.assertNotIn("项目记忆", sum_msgs[0][1]["content"])

    def test_crud_apis_isolation_409_and_project_detail(self):
        pid = self.a.post("/api/projects", json={"name": "接口项目"}).json()["id"]
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 1}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            in_proj_sid = self.a.post("/api/chat", json={"project_id": pid, "message": "普通问题"}).json()["session_id"]
            free_sid = self.a.post("/api/chat", json={"message": "自由窗口问题"}).json()["session_id"]

        # 在项目里的窗口查/加窗口记忆 -> 409 in_project
        self.assertEqual((self.a.get(f"/api/session/{in_proj_sid}/memories").status_code,
                          self.a.get(f"/api/session/{in_proj_sid}/memories").json()["code"]), (409, "in_project"))
        self.assertEqual(self.a.post(f"/api/session/{in_proj_sid}/memories", json={"category": "项目事实", "text": "不应写入窗口"}).status_code, 409)

        # 他人项目/窗口/记忆 -> 一律 404
        self.assertEqual(self.b.get(f"/api/projects/{pid}/memories").status_code, 404)
        self.assertEqual(self.b.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "越权添加内容"}).status_code, 404)
        self.assertEqual(self.b.get(f"/api/session/{free_sid}/memories").status_code, 404)

        # 手动添加（不做 6 字段过滤）+ 校验 + 去重
        self.assertEqual(self.a.post(f"/api/projects/{pid}/memories", json={"category": "核对口径", "text": "阶段4类别应拒"}).status_code, 400)
        self.assertEqual(self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "一"}).status_code, 400)
        m1 = self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "耐火等级二级"}).json()
        self.assertEqual(m1["origin"], "manual")
        self.assertEqual(self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "耐火等级二级"}).status_code, 409)
        for i in range(6):
            time.sleep(0.005)
            self.a.post(f"/api/projects/{pid}/memories", json={"category": "检查范围", "text": f"检查范围条目第{i}条"})

        # GET /api/projects/{id} 返回前 5 条与总数
        det = self.a.get(f"/api/projects/{pid}").json()
        self.assertEqual(det["memories_total"], 7)
        self.assertEqual(len(det["memories"]), 5)
        self.assertEqual(det["memories"][0]["text"], "检查范围条目第5条")

        # 编辑、忘记、include_forgotten、他人 404
        self.assertEqual(self.b.patch(f"/api/memories/{m1['id']}", json={"text": "越权修改内容"}).status_code, 404)
        self.assertEqual(self.b.delete(f"/api/memories/{m1['id']}").status_code, 404)
        patched = self.a.patch(f"/api/memories/{m1['id']}", json={"category": "检查范围", "text": "只看住宅建筑规范"}).json()
        self.assertEqual((patched["category"], patched["text"]), ("检查范围", "只看住宅建筑规范"))
        del_r = self.a.delete(f"/api/memories/{m1['id']}")
        self.assertTrue(del_r.json()["ok"])
        self.assertEqual(self.a.patch(f"/api/memories/{m1['id']}", json={"text": "已忘记不可编辑"}).status_code, 409)
        active_ids = [x["id"] for x in self.a.get(f"/api/projects/{pid}/memories").json()["memories"]]
        self.assertNotIn(m1["id"], active_ids)
        all_with_f = self.a.get(f"/api/projects/{pid}/memories?include_forgotten=1").json()["memories"]
        f_item = next(x for x in all_with_f if x["id"] == m1["id"])
        self.assertIsNotNone(f_item["forgotten_at"])

        # 自由窗口记忆添加与查询
        wm = self.a.post(f"/api/session/{free_sid}/memories", json={"category": "回答偏好", "text": "先给结论再列条文"}).json()
        self.assertEqual(wm["source"]["session_id"], free_sid)
        self.assertEqual(len(self.a.get(f"/api/session/{free_sid}/memories").json()["memories"]), 1)

    def test_export_format_and_import_validation_confirm(self):
        pid = self.a.post("/api/projects", json={"name": "滨江 3# 楼"}).json()["id"]
        pid2 = self.a.post("/api/projects", json={"name": "导入目标项目"}).json()["id"]

        # 构造一条自动提取（规范检索窗口）、一条手动添加、一条已忘记
        fake_glm, _ = self._dispatch_router(
            lambda _m: {"content": json.dumps({"items": [{"category": "项目事实", "text": "标准层为一梯四户，设两部剪刀楼梯"}]}, ensure_ascii=False)}
        )
        with mock.patch.object(glm, "chat", side_effect=fake_glm):
            self.a.post("/api/chat", json={"project_id": pid, "message": "我们标准层是一梯四户，设两部剪刀楼梯"})
        self.a.post(f"/api/projects/{pid}/memories", json={"category": "回答偏好", "text": "回答先给结论再列条文"})
        fg = self.a.post(f"/api/projects/{pid}/memories", json={"category": "检查范围", "text": "这条已忘记不应导出"}).json()
        self.a.delete(f"/api/memories/{fg['id']}")

        exp = self.a.get(f"/api/projects/{pid}/memories/export")
        self.assertEqual(exp.status_code, 200)
        disp = exp.headers["content-disposition"]
        self.assertIn("filename*=UTF-8''" + quote("滨江 3# 楼_项目记忆_"), disp)
        lines = exp.text.splitlines()
        self.assertRegex(lines[0], r"^<!-- 筑查 · 项目记忆 · format=1 · exported_by=mem_user_a · 20\d{2}-\d{2}-\d{2} -->$")
        self.assertEqual(lines[1], "# 滨江 3# 楼")
        self.assertEqual(lines[3], "| 类别 | 内容 | 来源 |")
        self.assertEqual(lines[4], "|---|---|---|")
        self.assertIn("手动添加 · ", lines[5])
        self.assertIn("规范检索窗口「我们标准层是一梯四户，设两部剪刀楼梯」· ", lines[6])
        self.assertNotIn("这条已忘记不应导出", exp.text)

        # 手工改了内容但格式对 -> 仍可导入
        edited_md = exp.text.replace("回答先给结论再列条文", "回答先给结论，并附带条文号")
        r_ok = self.a.post("/api/memories/import", files={"file": ("mem.md", edited_md.encode("utf-8"), "text/markdown")})
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        preview = r_ok.json()
        self.assertEqual(preview["title"], "滨江 3# 楼")
        self.assertEqual(len(preview["items"]), 2)
        self.assertEqual(preview["items"][0]["text"], "回答先给结论，并附带条文号")

        # 确认导入到目标项目：先预填 1 条重复与满 49 条的边界来测 skipped
        self.a.post(f"/api/projects/{pid2}/memories", json={"category": "回答偏好", "text": "回答先给结论，并附带条文号"})
        conf = self.a.post("/api/memories/import/confirm", json={
            "token": preview["token"],
            "project_id": pid2,
            "ids": [1, 2],
        }).json()
        self.assertEqual(conf["imported"], 1)
        self.assertEqual(conf["skipped"], [{"idx": 1, "reason": "与已有记忆重复"}])
        # 他人不能使用该 token
        self.assertEqual(self.b.post("/api/memories/import/confirm", json={"token": preview["token"], "project_id": pid2, "ids": [2]}).status_code, 404)

        # 改坏第一行注释 / 表头 / 类别 -> 一律 400 invalid_memory_file
        bad_cases = [
            exp.text.replace("format=1", "format=2"),
            exp.text.replace("筑查", "其他产品"),
            exp.text.replace("# 滨江 3# 楼", "滨江 3# 楼"),
            exp.text.replace("| 类别 | 内容 | 来源 |", "| 类型 | 内容 | 来源 |"),
            exp.text.replace("| 回答偏好 |", "| 核对口径 |"),
        ]
        for bad in bad_cases:
            rb = self.a.post("/api/memories/import", files={"file": ("bad.md", bad.encode("utf-8"), "text/markdown")})
            self.assertEqual((rb.status_code, rb.json()["code"]), (400, "invalid_memory_file"))

        # 超 200 KB / 超 200 条 -> 400
        self.assertEqual(
            self.a.post("/api/memories/import", files={"file": ("big.md", b"a" * (200 * 1024 + 1), "text/markdown")}).status_code,
            400,
        )
        many_rows = "\n".join(lines[:5] + [f"| 项目事实 | 第{i}条测试记忆内容 | 手动添加 · 11/21 |" for i in range(201)])
        self.assertEqual(
            self.a.post("/api/memories/import", files={"file": ("many.md", many_rows.encode("utf-8"), "text/markdown")}).status_code,
            400,
        )

    def test_product_name_import_compat(self):
        """产品改名：新导出注释以“筑查”开头，旧名文件照常导入；其他名字或不以产品名开头的一律拒绝；新导出可再次导入。"""
        def preview(text):
            return self.a.post("/api/memories/import", files={"file": ("mem.md", text.encode("utf-8"), "text/markdown")})

        pid = self.a.post("/api/projects", json={"name": "改名往返项目"}).json()["id"]
        self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "本项目外墙采用单元式幕墙体系"})
        exp = self.a.get(f"/api/projects/{pid}/memories/export")
        self.assertEqual(exp.status_code, 200)
        self.assertRegex(
            exp.text.splitlines()[0],
            r"^<!-- 筑查 · 项目记忆 · format=1 · exported_by=mem_user_a · 20\d{2}-\d{2}-\d{2} -->$",
        )

        # 改名前（旧名）导出的文件照常导入
        r_old = preview(exp.text.replace("<!-- 筑查 ·", "<!-- 建筑规范智能检索助手 ·", 1))
        self.assertEqual(r_old.status_code, 200, r_old.text)
        self.assertEqual(r_old.json()["items"][0]["text"], "本项目外墙采用单元式幕墙体系")

        # 新名导出能导入；导入后再次导出再导入，内容逐字一致
        r_new = preview(exp.text)
        self.assertEqual(r_new.status_code, 200, r_new.text)
        # 项目名同一所有者下不能重名：先把原项目改名，再建同名项目接收导入
        self.assertEqual(self.a.patch(f"/api/projects/{pid}", json={"name": "改名往返项目_原"}).status_code, 200)
        pid2 = self.a.post("/api/projects", json={"name": "改名往返项目"}).json()["id"]
        conf = self.a.post("/api/memories/import/confirm", json={"token": r_new.json()["token"], "project_id": pid2, "ids": [1]})
        self.assertEqual(conf.status_code, 200, conf.text)
        self.assertEqual(conf.json()["imported"], 1)
        exp2 = self.a.get(f"/api/projects/{pid2}/memories/export")
        self.assertEqual(exp2.status_code, 200)
        self.assertIn("<!-- 筑查 · 项目记忆 · format=1 ·", exp2.text)
        r_round = preview(exp2.text)
        self.assertEqual(r_round.status_code, 200, r_round.text)
        self.assertEqual(self.a.patch(f"/api/projects/{pid2}", json={"name": "改名往返项目_二"}).status_code, 200)
        pid3 = self.a.post("/api/projects", json={"name": "改名往返项目"}).json()["id"]
        conf2 = self.a.post("/api/memories/import/confirm", json={"token": r_round.json()["token"], "project_id": pid3, "ids": [1]})
        self.assertEqual(conf2.status_code, 200, conf2.text)
        self.assertEqual(conf2.json()["imported"], 1)
        exp3 = self.a.get(f"/api/projects/{pid3}/memories/export")
        self.assertEqual(exp3.text, exp2.text)

        # 其他产品名开头、或产品名只出现在 exported_by 里而不在开头 -> 400
        bad_cases = [
            exp.text.replace("<!-- 筑查 ·", "<!-- 其他产品 ·", 1),
            exp.text.replace(
                exp.text.splitlines()[0],
                "<!-- 其他产品 · 项目记忆 · format=1 · exported_by=筑查 · 2026-11-30 -->",
                1,
            ),
        ]
        for bad in bad_cases:
            rb = preview(bad)
            self.assertEqual((rb.status_code, rb.json()["code"]), (400, "invalid_memory_file"))

    def test_task2_hooks_move_delete_session_and_delete_project(self):
        pid = self.a.post("/api/projects", json={"name": "挂接测试项目"}).json()["id"]
        with mock.patch.object(glm, "chat", return_value=({"content": "hi"}, {"total_tokens": 1}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            sid_move = self.a.post("/api/chat", json={"message": "移入测试窗口"}).json()["session_id"]
            sid_stay = self.a.post("/api/chat", json={"message": "自由删除窗口"}).json()["session_id"]

        # 项目里已有 49 条记忆 + 1 条将被去重的记忆
        self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": "项目中已有阳台封闭条件"})
        for i in range(48):
            self.a.post(f"/api/projects/{pid}/memories", json={"category": "项目事实", "text": f"已有项目记忆第{i:02d}号"})

        # 待移入窗口有 3 条：1 条与项目重复，1 条能移入（凑满 50），1 条超上限保留为窗口记忆
        m_dup = self.a.post(f"/api/session/{sid_move}/memories", json={"category": "项目事实", "text": "项目中已有阳台封闭条件"}).json()
        m_ok = self.a.post(f"/api/session/{sid_move}/memories", json={"category": "检查范围", "text": "移入后暂不考虑人防"}).json()
        time.sleep(0.005)
        m_keep = self.a.post(f"/api/session/{sid_move}/memories", json={"category": "回答偏好", "text": "超上限留在窗口的偏好"}).json()

        mv = self.a.patch(f"/api/session/{sid_move}", json={"project_id": pid}).json()
        self.assertEqual((mv["memories_moved"], mv["memories_kept"]), (1, 1))

        # 验证数据库状态：m_dup 标 forgotten_at；1 条移入项目且保留 session_id；1 条保持 project_id=None
        with store._lock, store._conn() as c:
            r_dup = c.execute("SELECT project_id, forgotten_at FROM memories WHERE id=?", (m_dup["id"],)).fetchone()
            r_moved = c.execute("SELECT project_id, session_id, forgotten_at FROM memories WHERE id IN (?,?)",
                                (m_ok["id"], m_keep["id"])).fetchall()
        self.assertIsNone(r_dup["project_id"])
        self.assertIsNotNone(r_dup["forgotten_at"])
        moved_rows = [r for r in r_moved if r["project_id"] == pid]
        kept_rows = [r for r in r_moved if not r["project_id"]]
        self.assertEqual(len(moved_rows), 1)
        self.assertEqual(moved_rows[0]["session_id"], sid_move)
        self.assertEqual(len(kept_rows), 1)

        # 删除窗口：本窗口记忆物理删除，项目记忆里来源于该窗口的条目保留
        self.a.post(f"/api/session/{sid_stay}/memories", json={"category": "项目事实", "text": "自由窗口自己的记忆"})
        self.assertEqual(self.a.delete(f"/api/session/{sid_stay}").json(), {"ok": True})
        self.assertEqual(self.a.delete(f"/api/session/{sid_move}").json(), {"ok": True})
        with store._lock, store._conn() as c:
            win_left = c.execute("SELECT COUNT(*) FROM memories WHERE session_id IN (?,?) AND COALESCE(project_id, '')=''",
                                 (sid_stay, sid_move)).fetchone()[0]
            proj_from_move = c.execute("SELECT COUNT(*) FROM memories WHERE project_id=? AND session_id=?", (pid, sid_move)).fetchone()[0]
        self.assertEqual(win_left, 0)
        self.assertEqual(proj_from_move, 1)

        # 删除项目：项目记忆一并物理删除
        self.assertTrue(self.a.delete(f"/api/projects/{pid}").json()["ok"])
        with store._lock, store._conn() as c:
            proj_left = c.execute("SELECT COUNT(*) FROM memories WHERE project_id=?", (pid,)).fetchone()[0]
        self.assertEqual(proj_left, 0)


if __name__ == "__main__":
    unittest.main()
