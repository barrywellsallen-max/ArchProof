# -*- coding: utf-8 -*-
"""第 4 步单元测试：工具参数校验、引导语过滤与渲染、项目信息合并、会话存储、调度层（模型用替身）、HTTP 接口；
验收整改（10/20）：模型自由文本过滤、项目条件前缀、整轮预算、首轮预执行、反馈校验与覆盖。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_agent -v
不调用任何网络接口：GLM 与工具执行都用替身；数据库写到临时目录。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ["AGENT_DB"] = str(Path(_tmp) / "agent_unit.db")

from agent import core, glm, memory, project, render, store, tools  # noqa: E402

core.PREFETCH = False   # 预执行在后台线程运行，普通用例关闭，专门的用例再打开


def _tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _qa_result(mode="FULL", route="DIRECT_RETRIEVAL", answer="【简要回答】\n\n1. 结论甲。 [c1]\n\n2. 没有引用的结论。\n\n【规范依据】\n\n[c1] 原文"):
    return {"status": "ok", "answer_mode": mode, "route": route, "answer": answer,
            "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [],
            "clarification": {"message": "请补充前室类型"} if mode == "CLARIFY" else {},
            "trace": {"tokens": 10, "stages_ms": {}}}


class TestValidate(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(tools.validate("regulation_qa", {"question": "住宅楼梯净宽"}), [])
        self.assertEqual(tools.validate("get_clause", {"standard": "GB 50096", "clause_id": "6.3.2"}), [])
        self.assertEqual(tools.validate("search_clauses", {"query": "消防电梯前室", "top_k": 5, "current_only": False}), [])

    def test_errors(self):
        self.assertTrue(tools.validate("nope", {}))
        self.assertTrue(tools.validate("regulation_qa", {}))
        self.assertTrue(tools.validate("regulation_qa", {"question": "x", "foo": 1}))
        self.assertTrue(tools.validate("get_clause", {"standard": "GB 50096", "clause_id": "第六条"}))
        self.assertTrue(tools.validate("search_clauses", {"query": "前室", "top_k": 20}))
        self.assertTrue(tools.validate("search_clauses", {"query": "前室", "top_k": True}))


class TestRender(unittest.TestCase):
    def test_lead_filter(self):
        self.assertEqual(render.clean_lead("根据你提供的项目条件："), "根据你提供的项目条件：")
        for bad in ("净宽不应小于1.10m。", "依据第6.3.2条，", "住宅必须设置电梯。"):
            self.assertEqual(render.clean_lead(bad), "")
        self.assertLessEqual(len(render.clean_lead("好" * 80)), 40)

    def test_compose(self):
        self.assertEqual(render.compose("正文", "引导语", "已记录项目信息：层数 18"), "已记录项目信息：层数 18\n\n引导语\n\n正文")
        self.assertEqual(render.compose("结合你的项目条件（住宅）检索\n\n正文", "引导语"), "结合你的项目条件（住宅）检索\n\n正文")

    def test_filter_model_text(self):
        self.assertEqual(render.filter_model_text("没有找到这一条。GB 50096 没有第 9.9.9 条。请换一种问法。"),
                         "没有找到这一条。请换一种问法。")
        self.assertEqual(render.filter_model_text("该条规定楼梯净宽不应小于1.10m。"), render.MODEL_TEXT_FALLBACK)
        self.assertEqual(render.filter_model_text(""), render.MODEL_TEXT_FALLBACK)

    def test_render_qa_audits(self):
        body, removed = render.render_qa(_qa_result())
        self.assertIn("结论甲", body)
        self.assertNotIn("没有引用的结论", body)
        self.assertEqual(len(removed), 1)

    def test_figure_url(self):
        self.assertEqual(render.figure_url("GB50067-2014/图表/x.png"), "/figures/GB50067-2014/图表/x.png")


class TestProject(unittest.TestCase):
    def test_cue(self):
        self.assertTrue(project.has_cue("我在做一个18层住宅"))
        self.assertTrue(project.has_cue("改成9层"))
        self.assertFalse(project.has_cue("住宅楼梯梯段净宽是多少？"))

    def test_merge_and_describe(self):
        info, ch = project.merge({}, {"建筑类型": "住宅", "层数": "18层"})
        self.assertEqual(info, {"建筑类型": "住宅", "层数": 18})
        self.assertEqual(project.describe_changes(ch), "已记录项目信息：建筑类型 住宅；层数 18")
        info, ch = project.merge(info, {"层数": 9})
        self.assertEqual(info["层数"], 9)
        self.assertEqual(project.describe_changes(ch), "已更新项目信息：层数 18 → 9")
        info, ch = project.merge(info, {"清除": ["建筑类型"]})
        self.assertEqual(info, {"层数": 9})
        self.assertEqual(project.describe_changes(ch), "已清除项目信息：建筑类型")

    def test_underground_floors(self):
        from retrieval.qa.project_context import describe
        info, _ = project.merge({}, {"建筑类型": "汽车库", "层数": "地下2层"})
        self.assertEqual(info["层数"], "地下2层")
        self.assertEqual(describe(info), "汽车库、地下2层")

    def test_used_fields(self):
        from retrieval.qa.project_context import used_fields
        ctx = {"建筑类型": "住宅", "层数": 18}
        self.assertEqual(used_fields(ctx, ["18层住宅的楼梯有什么要求"]), ["建筑类型", "层数"])
        self.assertEqual(used_fields(ctx, ["十八层住宅电梯"]), ["建筑类型", "层数"])
        self.assertEqual(used_fields(ctx, ["汽车库与民用建筑的防火间距"]), [])
        self.assertEqual(used_fields(ctx, ["118层"]), [])
        self.assertEqual(used_fields({"层数": "地下2层"}, ["地下两层汽车库"]), ["层数"])
        self.assertEqual(used_fields({"层数": "地下2层"}, ["2层汽车库"]), [])

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/原文校对库_合并.txt").is_file(), "公开仓库不含规范全文；示例回答有额外提示")
    def test_pipeline_prefix_only_when_used(self):
        from retrieval.qa import pipeline

        def fake_run(mode, nq):
            def run(question, res, trace, deadline, project_context=None, allow_outline=True, on_stage=None):
                res.update(status="ok", answer_mode=mode, answer="【简要回答】")
                trace["normalized_query"] = nq
            return run
        ctx = {"建筑类型": "住宅", "层数": 18}
        cases = [("FULL", "18层住宅楼梯梯段净宽", "结合你的项目条件（住宅、18 层）检索\n\n【简要回答】", ["建筑类型", "层数"]),
                 ("FULL", "住宅楼梯梯段净宽", "结合你的项目条件（住宅）检索\n\n【简要回答】", ["建筑类型"]),
                 ("FULL", "汽车库防火间距", "【简要回答】", []),
                 ("FALLBACK", "18层住宅楼梯", "【简要回答】", ["建筑类型", "层数"])]
        for mode, nq, answer, used in cases:
            with mock.patch.object(pipeline, "_run", fake_run(mode, nq)), mock.patch.object(pipeline, "_log"):
                r = pipeline.regulation_qa("问题", project_context=ctx)
            self.assertEqual(r["answer"], answer)
            self.assertEqual(r["trace"]["project_context_used"], used)

    def test_merge_ignores_unknown_and_same(self):
        info, ch = project.merge({"层数": 9}, {"层数": 9, "颜色": "红"})
        self.assertEqual((info, ch), ({"层数": 9}, []))


class TestStore(unittest.TestCase):
    def test_roundtrip(self):
        store.init()
        s = store.get_session("unit-store")
        s["project"] = {"层数": 3}
        s["state"] = {"pending": {"type": "CLARIFY", "question": "q", "ask": "a"}}
        store.save_session(s)
        self.assertEqual(store.get_session("unit-store")["project"], {"层数": 3})
        rec = {"user_message": "m", "rewritten": "r", "route": "", "answer_mode": "CHAT", "answer": "a", "tools": [],
               "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}}
        tid, idx = store.add_turn("unit-store", rec)
        tid2, idx2 = store.add_turn("unit-store", rec)
        self.assertEqual((idx, idx2), (0, 1))
        self.assertEqual(store.add_feedback("unit-store", tid, -1, "不对")[0], "ok")
        self.assertEqual(store.add_feedback("unit-store", 10 ** 9, 1)[0], "turn_not_found")
        self.assertEqual(store.add_feedback("other-session", tid, 1)[0], "wrong_session")
        self.assertEqual(store.turns("unit-store")[0]["feedback"], -1)

    def test_feedback_overwrite_and_stats(self):
        store.init()
        store.get_session("unit-fb")
        rec = {"user_message": "m", "rewritten": "", "route": "", "answer_mode": "FULL", "answer": "a", "tools": [],
               "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}}
        t1, _ = store.add_turn("unit-fb", rec)
        t2, _ = store.add_turn("unit-fb", rec)
        store.add_feedback("unit-fb", t1, -1, "先点踩")
        store.add_feedback("unit-fb", t1, 1, "改为点赞")      # 同一轮覆盖：只保留最后一次
        store.add_feedback("unit-fb", t2, -1)
        rows = {t["id"]: t for t in store.turns("unit-fb")}
        self.assertEqual((rows[t1]["feedback"], rows[t1]["feedback_reason"]), (1, "改为点赞"))
        with store._conn() as c:                                # feedback 表保留历史
            self.assertEqual(c.execute("SELECT COUNT(*) FROM feedback WHERE turn_id=?", (t1,)).fetchone()[0], 2)
        st = store.feedback_stats("unit-fb")                    # 采用率按每轮最新评价：1 赞 1 踩
        self.assertEqual((st["rated_turns"], st["likes"], st["adoption_rate"]), (2, 1, 0.5))
        self.assertIsNone(store.get_session("unit-nope", create=False))


class TestCore(unittest.TestCase):
    """调度层：GLM 与工具执行用替身。"""

    def run_turns(self, sid, script):
        """script：[(消息, 模型返回或异常, 工具结果)]。"""
        outs = []
        for message, model_reply, tool_result in script:
            side = model_reply if isinstance(model_reply, list) else [model_reply]
            side = [x if isinstance(x, Exception) else (x, {"total_tokens": 5}, 1) for x in side]
            with mock.patch.object(glm, "chat", side_effect=side), \
                    mock.patch.object(project, "extract", return_value=({}, None)), \
                    mock.patch.object(memory, "extract", return_value=([], None)), \
                    mock.patch.object(tools, "execute", return_value=tool_result) as ex:
                outs.append((core.chat(sid, message), ex))
        return outs

    def test_chat_template(self):
        (out, ex), = self.run_turns("u-chat", [("你好", {"content": "18 层住宅属高层住宅……"}, None)])
        self.assertEqual(out["answer_mode"], "CHAT")
        self.assertEqual(out["answer"], render.chat_intro())   # 模型自由文本不展示
        ex.assert_not_called()

    def test_clarify_pending_and_merge(self):
        outs = self.run_turns("u-clarify", [
            ("这个前室的面积要求是多少", _tool_msg("regulation_qa", {"question": "这个前室的面积要求是多少"}), _qa_result("CLARIFY", "CLARIFY", "请补充前室类型")),
        ])
        self.assertEqual(outs[0][0]["answer_mode"], "CLARIFY")
        self.assertEqual(store.get_session("u-clarify")["state"]["pending"]["type"], "CLARIFY")
        # 下一轮：检查模型看到了待衔接状态
        captured = {}

        def fake_chat(messages, **kw):
            captured["user"] = messages[-1]["content"]
            return _tool_msg("regulation_qa", {"question": "消防电梯前室的面积要求是多少"}), {}, 1
        with mock.patch.object(glm, "chat", side_effect=fake_chat), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa_result()):
            out = core.chat("u-clarify", "消防电梯前室")
        self.assertIn("待衔接", captured["user"])
        self.assertEqual(out["rewritten_question"], "消防电梯前室的面积要求是多少")
        self.assertNotIn("pending", store.get_session("u-clarify")["state"])

    def test_invalid_args_retry_once(self):
        bad = _tool_msg("get_clause", {"standard": "GB 50096", "clause_id": "第六条"})
        (out, ex), = self.run_turns("u-invalid", [("查条文", [bad, bad], None)])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertEqual([t["status"] for t in out["tools"]], ["invalid", "invalid"])
        ex.assert_not_called()

    def test_glm_failure_falls_back_to_rules(self):
        with mock.patch.object(glm, "chat", side_effect=glm.GLMError("timeout")), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(tools, "execute", return_value=_qa_result()) as ex:
            out = core.chat("u-degraded", "住宅楼梯梯段净宽是多少")
        self.assertEqual(ex.call_args[0][0], "regulation_qa")
        self.assertTrue(out["degraded"])
        call = core._rule_based_call({"state": {}}, "帮我查一下GB 50096第6.3.2条")
        args = json.loads(call["tool_calls"][0]["function"]["arguments"])
        self.assertEqual((call["tool_calls"][0]["function"]["name"], args["clause_id"]), ("get_clause", "6.3.2"))

    def test_first_turn_uses_original_question(self):
        (out, ex), = self.run_turns("u-fresh", [
            ("数据中心在建筑布局、结构荷载和抗震设计方面分别有哪些要求？",
             _tool_msg("regulation_qa", {"question": "数据中心在建筑布局方面有哪些规范要求？"}), _qa_result())])
        self.assertEqual(ex.call_args[0][1]["question"], "数据中心在建筑布局、结构荷载和抗震设计方面分别有哪些要求？")
        self.assertEqual(out["tools"][0]["agent_rewrite"], "数据中心在建筑布局方面有哪些规范要求？")
        self.assertTrue(ex.call_args[1]["allow_outline"])

    def test_outline_followup_disallows_outline(self):
        outline = {**_qa_result("OUTLINE", "OUTLINE", "【目录】"),
                   "outline": [{"chapter": "4 旅馆建筑", "standard_code": "GB 55025-2022"}]}
        outs = self.run_turns("u-outline", [
            ("旅馆项目有哪些规范要求？", _tool_msg("regulation_qa", {"question": "旅馆项目有哪些规范要求？"}), outline),
            ("公共部分", _tool_msg("regulation_qa", {"question": "旅馆项目公共部分有哪些要求？"}), _qa_result()),
        ])
        self.assertTrue(outs[0][1].call_args[1]["allow_outline"])
        self.assertFalse(outs[1][1].call_args[1]["allow_outline"])
        self.assertEqual(outs[1][1].call_args[0][1]["question"], "旅馆项目公共部分有哪些要求？")   # 非首轮用模型改写

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/原文校对库_合并.txt").is_file(), "公开仓库不含规范全文")
    def test_model_text_filtered_when_tool_not_terminal(self):
        from retrieval.clause_tools import get_clause
        not_found = get_clause("GB 50096", "9.9.9")               # 本地查询，不调用网络
        self.assertEqual(not_found["status"], "条文不存在")
        replies = [_tool_msg("get_clause", {"standard": "GB 50096", "clause_id": "9.9.9"}),
                   {"content": "该规范没有第9.9.9条，住宅楼梯净宽应不小于1.10m。请核对条文号。"}]
        (out, ex), = self.run_turns("u-modeltext", [("查一下GB 50096第9.9.9条", replies, not_found)])
        self.assertEqual(out["answer_mode"], "NOT_FOUND")
        self.assertIn("请核对条文号。", out["answer"])
        self.assertNotIn("1.10", out["answer"])
        logged = json.loads(store.turns("u-modeltext")[0]["result_json"])
        self.assertIn("1.10m", logged["model_text"])              # 原文只进日志
        self.assertNotIn("model_text", out)

    def test_turn_budget_exhausted(self):
        with mock.patch.object(core, "TURN_BUDGET_S", 1), \
                mock.patch.object(glm, "chat") as g, \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)):
            out = core.chat("u-budget", "住宅楼梯净宽是多少")
        g.assert_not_called()
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertTrue(any("预算" in d for d in out["degraded"]))

    def test_prefetch_hit(self):
        with mock.patch.object(core, "PREFETCH", True), \
                mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "改写过的问题"}), {}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa_result()) as ex:
            out = core.chat("u-prefetch-hit", "住宅楼梯梯段净宽是多少")
        self.assertEqual(ex.call_count, 1)                         # 只执行了预执行那一次
        self.assertEqual(ex.call_args[0][1]["question"], "住宅楼梯梯段净宽是多少")
        self.assertEqual(out["prefetch"], "hit")
        self.assertEqual(out["tools"][0]["prefetch"], "hit")
        self.assertEqual(out["answer_mode"], "FULL")

    def test_prefetch_miss_discarded(self):
        import threading
        done = threading.Event()

        def slow_exec(*a, **k):
            done.set()
            return _qa_result()
        with mock.patch.object(core, "PREFETCH", True), \
                mock.patch.object(glm, "chat", return_value=({"content": "你好"}, {}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(tools, "execute", side_effect=slow_exec):
            out = core.chat("u-prefetch-miss", "你好")
            done.wait(2)
        self.assertEqual(out["answer_mode"], "CHAT")
        self.assertEqual(out["prefetch"], "miss")
        self.assertEqual(out["answer"], render.chat_intro())

    def test_no_prefetch_after_first_turn(self):
        self.run_turns("u-prefetch-2", [("你好", {"content": "你好"}, None)])
        with mock.patch.object(core, "PREFETCH", True):
            (out, ex), = self.run_turns("u-prefetch-2", [
                ("住宅楼梯梯段净宽是多少", _tool_msg("regulation_qa", {"question": "住宅楼梯梯段净宽是多少"}), _qa_result())])
        self.assertIsNone(out["prefetch"])
        self.assertEqual(ex.call_count, 1)

    def test_project_note_and_update(self):
        with mock.patch.object(glm, "chat", return_value=({"content": ""}, {}, 1)), \
                mock.patch.object(project, "extract", return_value=({"建筑类型": "住宅", "层数": 18}, None)):
            out = core.chat("u-proj", "我在做一个18层住宅")
        self.assertEqual(out["project_info"], {"建筑类型": "住宅", "层数": 18})
        self.assertTrue(out["answer"].startswith("已记录项目信息"))
        info, ch = core.update_project("u-proj", {"层数": None})
        self.assertEqual(info, {"建筑类型": "住宅"})


class TestApi(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from agent import auth
        from agent.app import app
        self.c = TestClient(app)
        import secrets
        u = f"u_{secrets.token_hex(4)}"
        auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        self.assertEqual(self.c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code, 200)

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/原文校对库_合并.txt").is_file(), "公开仓库不含规范全文及对应截图")
    def test_health_clause_figure(self):
        self.assertEqual(self.c.get("/api/health").json()["status"], "ok")
        r = self.c.get("/api/clause", params={"standard": "GB50067", "clause_id": "4.2.1"}).json()
        self.assertEqual(r["status"], "找到")
        self.assertEqual(self.c.get(r["figure_urls"][0]).status_code, 200)

    def test_chat_feedback_project(self):
        with mock.patch.object(core, "chat", return_value={"session_id": "x", "turn_id": 1, "answer": "a"}):
            r = self.c.post("/api/chat", json={"message": "你好"}).json()
        self.assertEqual(r["answer"], "a")
        self.assertEqual(self.c.post("/api/chat", json={"message": ""}).status_code, 422)
        self.assertEqual(self.c.post("/api/feedback", json={"session_id": "x", "turn_id": 10 ** 9, "rating": 1}).status_code, 404)
        self.assertEqual(self.c.post("/api/feedback", json={"session_id": "x", "turn_id": 1, "rating": 5}).status_code, 422)
        self.assertEqual(self.c.post("/api/feedback", json={"turn_id": 1, "rating": 1}).status_code, 422)   # 缺 session_id
        store.get_session("u-api-fb")
        tid, _ = store.add_turn("u-api-fb", {"user_message": "m", "rewritten": "", "route": "", "answer_mode": "CHAT",
                                             "answer": "a", "tools": [], "citations": [], "stages": {}, "tokens": 0,
                                             "project": {}, "result": {}})
        self.assertEqual(self.c.post("/api/feedback", json={"session_id": "别的会话", "turn_id": tid, "rating": 1}).status_code, 403)
        self.assertEqual(self.c.post("/api/feedback", json={"session_id": "u-api-fb", "turn_id": tid, "rating": 1}).status_code, 200)
        self.assertEqual(self.c.get("/api/session/nope/project").status_code, 404)
        store.get_session("u-api")
        self.assertEqual(self.c.patch("/api/session/u-api/project", json={"层数": 9}).json()["project_info"], {"层数": 9})
        self.assertEqual(self.c.patch("/api/session/u-api/project", json={"clear": True}).json()["project_info"], {})


if __name__ == "__main__":
    unittest.main()
