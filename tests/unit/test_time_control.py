# -*- coding: utf-8 -*-
"""回归评测修复（10/20）的单元测试：时间控制与降级。

- glm.chat 的截止时间：单次超时不超过剩余时间；剩余时间不足一次完整超时时不重试、不退避；只按指定错误类型重试；
- regulation_qa 超时后由代码直接降级为 search_clauses（fallback_from = "regulation_qa"），检索也失败时给兜底文案；
- 项目信息提取遇到 429 时退避重试 1 次，仍失败且消息有项目信息迹象时在回答中提示；
- 超时组合（真实等待，预算缩小为 12 秒）：整轮耗时不超过 TURN_BUDGET_S + 2 秒。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_time_control -v
不调用任何网络接口：HTTP 层与工具执行都用替身；数据库写到临时目录。超时组合用例共约 1–2 分钟。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

os.environ.setdefault("AGENT_DB", str(Path(tempfile.mkdtemp()) / "agent_time.db"))

from agent import core, glm, memory, project, render, store, tools  # noqa: E402

BUDGET = 12          # 超时组合用例的整轮预算（秒）
SLACK = 2            # 验收标准：整轮耗时 ≤ TURN_BUDGET_S + 2 秒


def _tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _qa_ok():
    return {"status": "ok", "answer_mode": "FULL", "route": "DIRECT_RETRIEVAL", "error": "",
            "answer": "【简要回答】\n\n1. 结论甲。 [c1]\n\n【规范依据】\n\n[c1] 原文",
            "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [], "trace": {}}


def _qa_timeout(msg="超时：已超出整题时间上限 20 秒"):
    return {**_qa_ok(), "status": "error", "answer_mode": "FALLBACK", "answer": "【回答】\n\n本次规范检索超出时间上限", "error": msg,
            "citations": []}


def _search_ok():
    dep = {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""}
    return {"query": "q", "filtered": [], "results": [{"standard_name": "住宅设计规范", "standard_code": "GB 50096-2011",
                                                       "clause_id": "6.3.1", "text": "6.3.1楼梯梯段净宽不应小于1.10m。",
                                                       "deprecation": dep, "figures": [], "page": ""}]}


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}
        self.text = json.dumps(self._payload, ensure_ascii=False)

    def json(self):
        return self._payload


def _ok_resp(content="{}"):
    return _Resp(200, {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 3}})


def _hang_post(url, headers=None, data=None, timeout=None):
    """模拟网络卡住：等满本次超时后抛出 ReadTimeout。"""
    time.sleep(timeout)
    raise requests.ReadTimeout("simulated read timeout")


# ---------------------------------------------------------------- glm.chat 截止时间与重试

class TestGlmDeadline(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(glm.config, "secret", return_value="test-key")
        p.start()
        self.addCleanup(p.stop)

    def test_no_deadline_retries_as_before(self):
        post = mock.Mock(side_effect=[requests.ReadTimeout("t"), _ok_resp("好")])
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep") as sl:
            msg, _, _ = glm.chat([{"role": "user", "content": "x"}], timeout=5, retries=2)
        self.assertEqual(msg["content"], "好")
        self.assertEqual(post.call_count, 2)
        sl.assert_called_once_with(2)

    def test_not_enough_time_for_full_retry_no_sleep(self):
        post = mock.Mock(side_effect=requests.ReadTimeout("t"))
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep") as sl:
            with self.assertRaises(glm.GLMError) as cm:
                glm.chat([{"role": "user", "content": "x"}], timeout=20, retries=2, deadline=time.time() + 15)
        self.assertEqual(post.call_count, 1)        # 退避后剩余 < 20 秒：不重试
        sl.assert_not_called()                      # 也不等待
        self.assertEqual(cm.exception.kind, "timeout")

    def test_attempt_timeout_capped_by_deadline(self):
        post = mock.Mock(side_effect=requests.ReadTimeout("t"))
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep"):
            with self.assertRaises(glm.GLMError):
                glm.chat([{"role": "user", "content": "x"}], timeout=20, retries=2, deadline=time.time() + 3)
        self.assertLessEqual(post.call_args[1]["timeout"], 3)

    def test_no_request_when_deadline_passed(self):
        post = mock.Mock()
        with mock.patch.object(glm._session, "post", post):
            with self.assertRaises(glm.GLMError) as cm:
                glm.chat([{"role": "user", "content": "x"}], timeout=20, deadline=time.time() + 0.2)
        post.assert_not_called()
        self.assertEqual(cm.exception.kind, "deadline")

    def test_retry_only_on_listed_kinds(self):
        post = mock.Mock(side_effect=requests.ReadTimeout("t"))
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep") as sl:
            with self.assertRaises(glm.GLMError):
                glm.chat([{"role": "user", "content": "x"}], timeout=5, retries=2, retry_on={"429"})
        self.assertEqual(post.call_count, 1)        # 超时不在重试范围内
        sl.assert_not_called()
        post = mock.Mock(side_effect=[_Resp(429, {"error": {"code": "1305"}}), _ok_resp("好")])
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep") as sl:
            msg, _, _ = glm.chat([{"role": "user", "content": "x"}], timeout=5, retries=2, retry_on={"429"},
                                 deadline=time.time() + 30)
        self.assertEqual(post.call_count, 2)
        sl.assert_called_once_with(2)


# ---------------------------------------------------------------- 项目信息提取：429 重试与失败提示

class TestProjectExtract429(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(glm.config, "secret", return_value="test-key")
        p.start()
        self.addCleanup(p.stop)

    def test_429_then_success(self):
        post = mock.Mock(side_effect=[_Resp(429, {"error": {"code": "1305"}}),
                                      _ok_resp('{"建筑类型": "住宅", "层数": 18}')])
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep"):
            out, call = project.extract("我在做一个18层的住宅项目。", {}, deadline=time.time() + 60)
        self.assertEqual(out, {"建筑类型": "住宅", "层数": 18})
        self.assertEqual(call["error"], "")
        self.assertEqual(post.call_count, 2)

    def test_429_twice_fails_with_kind(self):
        post = mock.Mock(return_value=_Resp(429, {"error": {"code": "1305"}}))
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep"):
            out, call = project.extract("我在做一个18层的住宅项目。", {}, deadline=time.time() + 60)
        self.assertEqual(out, {})
        self.assertEqual(call["kind"], "429")
        self.assertEqual(post.call_count, 2)        # 只重试 1 次

    def test_timeout_not_retried(self):
        post = mock.Mock(side_effect=requests.ReadTimeout("t"))
        with mock.patch.object(glm._session, "post", post), mock.patch.object(glm.time, "sleep"):
            _, call = project.extract("我在做一个18层的住宅项目。", {}, deadline=time.time() + 60)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(call["kind"], "timeout")

    def test_hint_in_answer_when_extraction_fails(self):
        fail = ({}, {"ms": 0, "tokens": 0, "error": "GLM 调用失败：HTTP 429", "kind": "429"})
        with mock.patch.object(glm, "chat", return_value=({"content": ""}, {}, 1)), \
                mock.patch.object(project, "extract", return_value=fail):
            out = core.chat("tc-proj-fail", "我在做一个18层的住宅项目。")
        self.assertIn(project.FAIL_HINT, out["answer"])
        self.assertEqual(out["project_notice"], project.FAIL_HINT)
        self.assertNotIn("后续问题会按这些项目条件检索", out["answer"])   # 没记录成功，不能说"会按这些条件检索"
        self.assertEqual(out["project_info"], {})

    def test_no_hint_without_cue(self):
        fail = ({}, {"ms": 0, "tokens": 0, "error": "GLM 调用失败：HTTP 429", "kind": "429"})
        with mock.patch.object(glm, "chat", return_value=({"content": ""}, {}, 1)), \
                mock.patch.object(project, "extract", return_value=fail):
            out = core.chat("tc-proj-nocue", "你好")
        self.assertNotIn(project.FAIL_HINT, out["answer"])
        self.assertEqual(out["project_notice"], "")


# ---------------------------------------------------------------- regulation_qa 超时 → 代码直接降级

class TestCodeFallback(unittest.TestCase):
    """TURN_BUDGET_S = 30、FALLBACK_RESERVE_S = 10：regulation_qa 超时后由代码改用 search_clauses。"""

    def setUp(self):
        for k, v in (("TURN_BUDGET_S", 30), ("FALLBACK_RESERVE_S", 10), ("PREFETCH", False)):
            p = mock.patch.object(core, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_turn(self, sid, message, glm_steps, exec_side, prefetch=False):
        side = [x if isinstance(x, Exception) else (x, {"total_tokens": 5}, 1) for x in glm_steps]
        with mock.patch.object(core, "PREFETCH", prefetch), \
                mock.patch.object(glm, "chat", side_effect=side) as g, \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", side_effect=exec_side) as ex:
            out = core.chat(sid, message)
        return out, g, ex

    def test_timeout_falls_back_to_search_by_code(self):
        out, g, ex = self.run_turn("tc-fb-1", "住宅楼梯梯段净宽是多少",
                                   [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})],
                                   [_qa_timeout(), _search_ok()])
        self.assertEqual(g.call_count, 1)                          # 降级不经过调度模型
        self.assertEqual([c[0][0] for c in ex.call_args_list], ["regulation_qa", "search_clauses"])
        self.assertEqual(ex.call_args_list[1][0][1]["query"], "住宅楼梯梯段净宽是多少")   # 同一问题
        self.assertEqual(out["fallback_from"], "regulation_qa")
        self.assertEqual(out["fallback_error"], "超时")
        self.assertEqual(out["answer_mode"], "SEARCH")
        self.assertTrue(out["answer"].startswith(render.FALLBACK_SEARCH_NOTICE))
        self.assertEqual(out["tools"][-1]["by"], "code_fallback")

    def test_qa_time_limit_reserves_fallback_time(self):
        _, _, ex = self.run_turn("tc-fb-2", "住宅楼梯梯段净宽是多少",
                                 [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})], [_qa_ok()])
        limit = ex.call_args_list[0][1]["time_limit_s"]
        self.assertLessEqual(limit, 30 - 10)                       # 时间上限 = 剩余 − 预留
        self.assertGreater(limit, 30 - 10 - 2)

    def test_prefetch_timeout_falls_back(self):
        out, g, ex = self.run_turn("tc-fb-3", "住宅楼梯梯段净宽是多少",
                                   [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})],
                                   [_qa_timeout(), _search_ok()], prefetch=True)
        self.assertEqual(out["prefetch"], "hit")
        self.assertEqual(out["fallback_from"], "regulation_qa")
        self.assertLessEqual(ex.call_args_list[0][1]["time_limit_s"], 30 - 10)

    def test_search_also_fails_gives_no_result_text(self):
        out, _, _ = self.run_turn("tc-fb-4", "住宅楼梯梯段净宽是多少",
                                  [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})],
                                  [_qa_timeout(), RuntimeError("检索也超时")])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertIn(core.NO_RESULT_TEXT, out["answer"])
        self.assertEqual(out["fallback_from"], "")
        self.assertEqual(out["tools"][-1]["status"], "failed")

    def test_search_empty_gives_no_result_text(self):
        out, _, _ = self.run_turn("tc-fb-5", "住宅楼梯梯段净宽是多少",
                                  [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})],
                                  [_qa_timeout(), {"query": "q", "results": [], "filtered": []}])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertIn(core.NO_RESULT_TEXT, out["answer"])

    def test_internal_error_not_code_fallback(self):
        """非超时的内部错误仍按原流程交回调度模型（本次只改超时）。"""
        out, g, ex = self.run_turn("tc-fb-6", "住宅楼梯梯段净宽是多少",
                                   [_tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"}),
                                    _tool_msg("search_clauses", {"query": "住宅楼梯梯段净宽"})],
                                   [_qa_timeout("RuntimeError: boom"), _search_ok()])
        self.assertEqual(g.call_count, 2)
        self.assertNotIn("by", out["tools"][-1])

    def test_failed_turn_keeps_pending(self):
        sid = "tc-fb-7"
        clarify = {**_qa_ok(), "answer_mode": "CLARIFY", "route": "CLARIFY", "answer": "【回答】\n\n请补充前室类型",
                   "clarification": {"message": "请补充前室类型"}}
        self.run_turn(sid, "这个前室的面积要求是多少", [_tool_msg("regulation_qa", {"question": "这个前室的面积要求是多少"})], [clarify])
        self.assertEqual(store.get_session(sid)["state"]["pending"]["type"], "CLARIFY")
        out, _, _ = self.run_turn(sid, "消防电梯前室", [_tool_msg("regulation_qa", {"question": "消防电梯前室的面积要求是多少"})],
                                  [_qa_timeout(), RuntimeError("检索也超时")])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertEqual(store.get_session(sid)["state"]["pending"]["type"], "CLARIFY")   # 失败轮次保留待衔接


# ---------------------------------------------------------------- 超时组合：整轮不超过预算 + 2 秒

class TestTurnBudgetCombos(unittest.TestCase):
    """真实等待：HTTP 层卡住（等满超时）、工具按时间上限卡住；预算 12 秒、预留 4 秒、调度单次 5 秒、项目提取 3 秒。"""

    def setUp(self):
        for obj, k, v in ((core, "TURN_BUDGET_S", BUDGET), (core, "FALLBACK_RESERVE_S", 4), (core, "DISPATCH_TIMEOUT_S", 5),
                          (core, "DISPATCH_RETRIES", 1), (core, "PROJECT_TIMEOUT_S", 3), (core, "MIN_DISPATCH_S", 3),
                          (glm.config, "secret", lambda name: "test-key")):
            p = mock.patch.object(obj, k, v)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def make_exec(qa="hang", search="ok", qa_extra=0.0):
        """qa：hang = 等满时间上限后返回超时错误（再多拖 qa_extra 秒，模拟超出上限才返回）；ok = 立即成功。
        search：ok / hang（等满时间上限后抛出）/ empty。"""
        def execute(name, args, project_context=None, allow_outline=True, time_limit_s=None, on_stage=None):
            if name == "regulation_qa":
                if qa == "ok":
                    return _qa_ok()
                time.sleep((time_limit_s or 1) + qa_extra)
                return _qa_timeout()
            if name == "search_clauses":
                if search == "hang":
                    time.sleep(time_limit_s or 1)
                    raise RuntimeError("DeadlineExceeded: 检索超时")
                return _search_ok() if search == "ok" else {"query": "q", "results": [], "filtered": []}
            raise ValueError(name)
        return execute

    def timed_turn(self, sid, message, execute, prefetch=True, post=_hang_post, prior_turn=False):
        if prior_turn:      # 非首轮：先跑一轮闲聊
            with mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {}, 1)), \
                    mock.patch.object(project, "extract", return_value=({}, None)), mock.patch.object(core, "PREFETCH", False):
                core.chat(sid, "你好")
        with mock.patch.object(core, "PREFETCH", prefetch), mock.patch.object(glm._session, "post", side_effect=post), \
                mock.patch.object(tools, "execute", side_effect=execute):
            t = time.time()
            out = core.chat(sid, message)
            elapsed = time.time() - t
        self.assertLessEqual(elapsed, BUDGET + SLACK, f"整轮 {elapsed:.1f} 秒，超出预算 {BUDGET}+{SLACK}")
        return out, elapsed

    def test_dispatch_hangs_qa_times_out_search_ok(self):
        out, _ = self.timed_turn("tc-t1", "住宅楼梯梯段净宽是多少", self.make_exec("hang", "ok"))
        self.assertEqual(out["fallback_from"], "regulation_qa")

    def test_everything_hangs(self):
        out, _ = self.timed_turn("tc-t2", "我在做一个18层的住宅项目，楼梯梯段净宽是多少", self.make_exec("hang", "hang"))
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertIn(core.NO_RESULT_TEXT, out["answer"])
        self.assertIn(project.FAIL_HINT, out["answer"])           # 项目信息提取也卡住：提示再说一次

    def test_prefetch_overruns_its_limit(self):
        """预执行超出自己的时间上限才返回：等待超时后标记为已用、不重复等待，改用条文列表。"""
        out, _ = self.timed_turn("tc-t3", "住宅楼梯梯段净宽是多少", self.make_exec("hang", "ok", qa_extra=6))
        self.assertEqual(out["prefetch"], "timeout")
        self.assertEqual(out["fallback_from"], "regulation_qa")
        self.assertEqual(sum("预执行的 regulation_qa 超出时间上限" in d for d in out["degraded"]), 1)

    def test_non_first_turn_dispatch_hangs(self):
        out, _ = self.timed_turn("tc-t4", "住宅楼梯梯段净宽是多少", self.make_exec("hang", "ok"), prefetch=False, prior_turn=True)
        self.assertIn(out["answer_mode"], ("SEARCH", "FALLBACK"))

    def test_glm_429_storm(self):
        def post_429(url, headers=None, data=None, timeout=None):
            return _Resp(429, {"error": {"code": "1305", "message": "该模型当前访问量过大"}})
        out, _ = self.timed_turn("tc-t5", "我在做一个18层的住宅项目，楼梯梯段净宽是多少", self.make_exec("ok", "ok"), post=post_429)
        self.assertEqual(out["answer_mode"], "FULL")             # 调度 429 → 规则兜底 → 使用预执行结果
        self.assertIn(project.FAIL_HINT, out["answer"])

    def test_dispatch_ok_qa_hangs_non_first_turn(self):
        def post_tool(url, headers=None, data=None, timeout=None):
            msg = _tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"})
            return _Resp(200, {"choices": [{"message": msg}], "usage": {"total_tokens": 3}})
        out, _ = self.timed_turn("tc-t6", "那楼梯呢", self.make_exec("hang", "hang"), prefetch=False, post=post_tool,
                                 prior_turn=True)
        self.assertEqual(out["answer_mode"], "FALLBACK")

    def test_summary_skipped_when_no_time(self):
        s = store.get_session("tc-t7")
        with mock.patch.object(store, "turns", return_value=[{"user_message": "m", "answer_mode": "FULL", "rewritten": "", "idx": i}
                                                             for i in range(12)]), mock.patch.object(glm, "chat") as g:
            self.assertEqual(core._summarize(s, deadline=time.time() + 1), 0)
        g.assert_not_called()


if __name__ == "__main__":
    unittest.main()
