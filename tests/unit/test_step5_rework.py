# -*- coding: utf-8 -*-
"""第 5 步验收整改（10/20）单元测试：失败轮次保留待衔接状态、regulation_qa 出错后改用 search_clauses、附图归属与"仅供参考"标注、
整轮预算可配置、历史对话（列表、恢复、软删除、权限、旧库补列）。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_step5_rework -v
不调用任何网络接口：模型与工具用替身；数据库写到临时目录。
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_unit5r.db"))

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, core, glm, memory, project, render, store, tools  # noqa: E402
from agent.app import app  # noqa: E402
from tests.unit.test_step5 import FAKE, login  # noqa: E402

core.PREFETCH = False


def _tool_call(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _qa(mode="FULL", status="ok", answer="【简要回答】\n\n1. 结论甲。 [c1]\n\n【规范依据】\n\n[c1] 原文", **extra):
    return {"status": status, "answer_mode": mode, "route": "DIRECT_RETRIEVAL", "answer": answer, "error": "",
            "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [], "trace": {}, **extra}


def _qa_error(error="超时：x"):
    return _qa("FALLBACK", status="error", answer="【回答】\n\n本次规范检索超出时间上限", error=error)


def _search_result():
    dep = {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""}
    return {"query": "q", "filtered": [], "results": [{"standard_name": "住宅设计规范", "standard_code": "GB 50096-2011", "clause_id": "6.3.1",
                                                       "text": "6.3.1楼梯梯段净宽不应小于1.10m。", "deprecation": dep, "figures": [], "page": ""}]}


def run_script(sid, message, steps, tool_results, invite=""):
    """steps：模型每次调用的返回（消息或异常）；tool_results：工具每次调用的返回。"""
    side = [x if isinstance(x, Exception) else (x, {"total_tokens": 5}, 1) for x in steps]
    with mock.patch.object(glm, "chat", side_effect=side), mock.patch.object(project, "extract", return_value=({}, None)), \
            mock.patch.object(memory, "extract", return_value=([], None)), \
            mock.patch.object(tools, "execute", side_effect=tool_results) as ex:
        return core.chat(sid, message, invite_code=invite), ex


def clarify_first(sid):
    run_script(sid, "这个前室的面积要求是多少", [_tool_call("regulation_qa", {"question": "这个前室的面积要求是多少"})],
               [_qa("CLARIFY", answer="【回答】\n\n请补充前室类型")])
    assert store.get_session(sid)["state"]["pending"]["type"] == "CLARIFY"


class TestPendingKeptOnFailure(unittest.TestCase):
    """整改 1：本轮没有得到结果（出错、超预算、调度失败）时保留待衔接状态。"""

    def test_clarify_pending_survives_failed_turn(self):
        clarify_first("pk-1")
        out, _ = run_script("pk-1", "消防电梯前室", [_tool_call("regulation_qa", {"question": "消防电梯前室的面积要求"}), {"content": "出错了。"}],
                            [_qa_error()])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertEqual(store.get_session("pk-1")["state"]["pending"]["type"], "CLARIFY")        # 仍在
        seen = {}

        def fake(messages, **kw):
            seen["user"] = messages[-1]["content"]
            return _tool_call("regulation_qa", {"question": "消防电梯前室的面积要求是多少"}), {}, 1
        with mock.patch.object(glm, "chat", side_effect=fake), mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa()):
            out = core.chat("pk-1", "消防电梯前室")
        self.assertIn("待衔接", seen["user"])               # 重试时模型仍然看到待衔接状态
        self.assertEqual(out["answer_mode"], "FULL")
        self.assertNotIn("pending", store.get_session("pk-1")["state"])   # 成功后才清除

    def test_outline_pending_survives_and_retry_still_disallows_outline(self):
        outline = {**_qa("OUTLINE", answer="【目录】"), "outline": [{"chapter": "7 安全疏散", "standard_code": "GB 55037-2022", "standard_name": "x", "sections": []}]}
        run_script("pk-2", "建筑防火有哪些要求", [_tool_call("regulation_qa", {"question": "建筑防火有哪些要求"})], [outline])
        self.assertEqual(store.get_session("pk-2")["state"]["pending"]["type"], "OUTLINE")
        for _ in range(2):          # 点章节连续失败两次：待衔接状态一直保留，重试时仍不重复给目录
            out, ex = run_script("pk-2", "7 安全疏散", [_tool_call("regulation_qa", {"question": "建筑防火中安全疏散有哪些要求"}), {"content": "出错了。"}],
                                 [_qa_error()])
            self.assertEqual(out["answer_mode"], "FALLBACK")
            self.assertEqual(store.get_session("pk-2")["state"]["pending"]["type"], "OUTLINE")
            # 回归评测修复后，regulation_qa 超时会由代码接着调用 search_clauses 降级，所以检查第一次（regulation_qa）调用的参数
            qa_call = ex.call_args_list[0]
            self.assertEqual(qa_call[0][0], "regulation_qa")
            self.assertFalse(qa_call[1]["allow_outline"])
        out, _ = run_script("pk-2", "7 安全疏散", [_tool_call("regulation_qa", {"question": "建筑防火中安全疏散有哪些要求"})], [_qa()])
        self.assertEqual(out["answer_mode"], "FULL")
        self.assertNotIn("pending", store.get_session("pk-2")["state"])

    def test_dispatch_failure_and_budget_keep_pending(self):
        clarify_first("pk-3")
        with mock.patch.object(core, "TURN_BUDGET_S", 0.5), mock.patch.object(glm, "chat", side_effect=glm.GLMError("timeout")), \
                mock.patch.object(project, "extract", return_value=({}, None)), mock.patch.object(tools, "execute", return_value=_qa_error()):
            out = core.chat("pk-3", "消防电梯前室")
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertTrue(out["degraded"])
        self.assertEqual(store.get_session("pk-3")["state"]["pending"]["type"], "CLARIFY")

    def test_invalid_args_turn_keeps_pending(self):
        clarify_first("pk-4")
        bad = _tool_call("get_clause", {"standard": "GB 50096", "clause_id": "第六条"})
        out, _ = run_script("pk-4", "查条文", [bad, bad], [])
        self.assertEqual(out["answer_mode"], "FALLBACK")
        self.assertEqual(store.get_session("pk-4")["state"]["pending"]["type"], "CLARIFY")

    def test_normal_turn_still_clears_pending(self):
        clarify_first("pk-5")
        run_script("pk-5", "你好", [{"content": "你好"}], [])          # 闲聊：正常结束一轮，清除
        self.assertNotIn("pending", store.get_session("pk-5")["state"])


class TestSearchFallback(unittest.TestCase):
    """整改 2：regulation_qa 出错后改用 search_clauses——顶部固定提示、记录 fallback_from 与错误类型、报表统计。"""

    def fallback_turn(self, sid, error, invite="FB000001"):
        return run_script(sid, "汽车库和民用建筑的防火间距", [_tool_call("regulation_qa", {"question": "汽车库和民用建筑的防火间距"}),
                                                             _tool_call("search_clauses", {"query": "汽车库防火间距"})],
                          [_qa_error(error), _search_result()], invite=invite)

    def test_notice_and_fields(self):
        out, _ = self.fallback_turn("fb-1", "ModuleNotFoundError: No module named 'pymupdf'")
        self.assertEqual(out["answer_mode"], "SEARCH")
        self.assertEqual(render.FALLBACK_SEARCH_NOTICE, "完整回答暂时无法生成，以下是检索到的相关条文原文，未作结论，可稍后重试")
        self.assertEqual(out["notice"], render.FALLBACK_SEARCH_NOTICE)
        self.assertTrue(out["answer"].startswith(render.FALLBACK_SEARCH_NOTICE))
        self.assertEqual((out["fallback_from"], out["fallback_error"]), ("regulation_qa", "ModuleNotFoundError"))
        logged = json.loads(store.turns("fb-1")[0]["result_json"])
        self.assertEqual((logged["fallback_from"], logged["fallback_error"]), ("regulation_qa", "ModuleNotFoundError"))
        self.assertIn("ModuleNotFoundError", json.loads(store.turns("fb-1")[0]["tools_json"])[0]["error"])

    def test_timeout_error_type(self):
        out, _ = self.fallback_turn("fb-2", "超时：证据判定未在整题时间上限 180 秒内完成")
        self.assertEqual(out["fallback_error"], "超时")

    def test_plain_search_has_no_notice(self):
        out, _ = run_script("fb-3", "列出前室条文", [_tool_call("search_clauses", {"query": "前室"})], [_search_result()])
        self.assertEqual((out["notice"], out["fallback_from"], out["fallback_error"]), ("", "", ""))
        self.assertNotIn("完整回答暂时无法生成", out["answer"])

    def test_report_counts_fallback_turns(self):
        from scripts import report
        u = auth.create_user("fb_user_rework", "test-pass-123", secq="问题", secq_answer="答案")
        uid = u["uid"]
        self.fallback_turn("fb-4", "超时：x", invite=uid)
        run_script("fb-5", "列出前室条文", [_tool_call("search_clauses", {"query": "前室"})], [_search_result()], invite=uid)
        rows = report.load(store.DB_PATH)
        mine = [r for r in rows if r["invite_code"] == uid]
        items = report.stats(mine)
        self.assertEqual((items[0]["turns"], items[0]["fallbacks"]), (2, 1))
        self.assertEqual(report.total(report.stats(rows))["fallbacks"], sum(x["fallbacks"] for x in report.stats(rows)))
        log = report.log_rows(mine)
        self.assertIn("降级", report.LOG_COLUMNS)
        flag = report.LOG_COLUMNS.index("降级")
        self.assertEqual(sorted(x[flag] for x in log), ["", "regulation_qa → search_clauses（超时）"])


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/原文校对库_合并.txt").is_file(), "公开仓库不含规范全文及对应截图")
class TestFigureOwnership(unittest.TestCase):
    """整改 4：附图属于已废止且无直接对应的条文时标注"仅供参考"；归属先看数据，判断不出再看文件名。"""

    def setUp(self):
        from retrieval.library import get_library
        self.lib = get_library()
        self.std, _ = self.lib.resolve_standard("GB 50067-2014")

    def test_owner_from_data_not_filename(self):
        p = "GB50067-2014/图表/D09.C.4.2.1_1.png"
        self.assertEqual(self.lib.figure_owner_map[p], "4.2.1")          # 图表清单里"所属条文"
        info = self.lib.figure_info(self.std, [p])[0]
        self.assertEqual((info["owner_clause"], info["owner_source"], info["abolished_no_match"]), ("4.2.1", "data", True))

    def test_citation_of_other_clause_inherits_owner_status(self):
        """第 4.2.2 条自己的附图是第 4.2.1 条的表 4.2.1。"""
        rec = self.lib.clause_record(self.std, "4.2.2")
        paths = self.lib.figure_paths(rec["记录ID"])
        self.assertEqual(paths, ["GB50067-2014/图表/D09.C.4.2.1_1.png"])
        infos = self.lib.figure_info(self.std, paths)
        self.assertTrue(all(x["owner_clause"] == "4.2.1" and x["abolished_no_match"] for x in infos))
        cites = core._citations({"citations": [{"citation_id": "c2", "used": True, "standard_code": "GB 50067-2014", "clause_id": "4.2.2",
                                                "figures": paths, "related_appendices": []}]})
        self.assertTrue(cites[0]["figure_info"][0]["abolished_no_match"])
        self.assertEqual(cites[0]["figure_info"][0]["url"], render.figure_url(paths[0]))

    def test_current_clause_figure_not_flagged(self):
        std, _ = self.lib.resolve_standard("GB 55031-2022")
        paths = self.lib.figure_paths("D08.C.5.3.9")
        self.assertTrue(paths)
        self.assertFalse(any(x["abolished_no_match"] for x in self.lib.figure_info(std, paths)))
        # 已废止但有替代的条文：表仍有现行对应条文，不按"无直接对应"标注
        self.assertFalse(self.lib.figure_info(self.std, ["GB50067-2014/图表/D09.C.4.2.5_1.png"])[0]["abolished_no_match"])

    def test_filename_fallback_when_data_has_no_owner(self):
        info = self.lib.figure_info(self.std, ["GB50067-2014/图表/D09.C.4.2.1_9.png"])[0]
        self.assertEqual((info["owner_clause"], info["owner_source"], info["abolished_no_match"]), ("4.2.1", "filename", True))
        none = self.lib.figure_info(self.std, ["GB50067-2014/图表/未知.png"])[0]
        self.assertEqual((none["owner_clause"], none["abolished_no_match"]), ("", False))          # 判断不出归属：不标注

    def test_clause_result_carries_figure_info(self):
        out, _ = run_script("fig-1", "查GB50067第4.2.2条", [_tool_call("get_clause", {"standard": "GB 50067", "clause_id": "4.2.2"})],
                            [tools.get_clause("GB 50067", "4.2.2")])
        self.assertTrue(out["clause"]["figure_info"][0]["abolished_no_match"])


class TestTimeSettings(unittest.TestCase):
    """整改 5：整轮预算、调度模型单次超时和重试次数可在 .env 配置。"""

    def test_env_int(self):
        with mock.patch.dict(os.environ, {"TURN_BUDGET_S": "90"}):
            self.assertEqual(auth.env_int("TURN_BUDGET_S", 60), 90)
        with mock.patch.dict(os.environ, {"TURN_BUDGET_S": "abc"}):
            self.assertEqual(auth.env_int("TURN_BUDGET_S", 60), 60)
        self.assertEqual(auth.env_int("NOT_SET_ANYWHERE_X", 7), 7)

    def test_defaults(self):
        self.assertEqual((core.TURN_BUDGET_S, core.DISPATCH_TIMEOUT_S, core.DISPATCH_RETRIES), (60, 20, 1))

    def test_dispatch_settings_are_used(self):
        seen = {}

        def fake(messages, **kw):
            seen.update(kw)
            return {"content": "你好"}, {}, 1
        with mock.patch.object(core, "DISPATCH_TIMEOUT_S", 33), mock.patch.object(core, "DISPATCH_RETRIES", 2), \
                mock.patch.object(glm, "chat", side_effect=fake), mock.patch.object(project, "extract", return_value=({}, None)):
            core.chat("ts-1", "你好")
        self.assertTrue(30 < seen["timeout"] <= 33)
        self.assertEqual(seen["retries"], 3)                   # 共尝试 1 + 2 次

    def test_docs_and_compose_list_the_settings(self):
        root = Path(__file__).resolve().parents[2]
        for f in (".env.example", "docker-compose.yml", "docs/部署说明.md"):
            text = (root / f).read_text(encoding="utf-8")
            for name in ("TURN_BUDGET_S", "DISPATCH_TIMEOUT_S", "DISPATCH_RETRIES"):
                self.assertIn(name, text, f"{f} 缺少 {name}")


class TestHistory(unittest.TestCase):
    """整改 8：历史对话。"""

    def setUp(self):
        self.a, self.b = TestClient(app), TestClient(app)
        self.code_a, self.code_b = login(self.a, "甲"), login(self.b, "乙")

    def chat(self, sid, message, code, reply=None):
        return run_script(sid, message, [_tool_call("regulation_qa", {"question": message})], [reply or _qa()], invite=code)[0]

    def test_list_sessions(self):
        long_q = "这是一个很长的问题" * 6
        self.chat("hs-1", long_q, self.code_a)
        time.sleep(0.02)
        self.chat("hs-2", "第二个对话", self.code_a)
        self.chat("hs-3", "别人的对话", self.code_b)
        store.get_session("hs-empty", owner=self.code_a)                       # 还没有任何一轮：不列出
        rows = self.a.get("/api/sessions").json()["sessions"]
        ids = [r["id"] for r in rows]
        self.assertEqual(ids[:2], ["hs-2", "hs-1"])                             # 按最后更新时间倒序
        self.assertNotIn("hs-3", ids)
        self.assertNotIn("hs-empty", ids)
        first = next(r for r in rows if r["id"] == "hs-1")
        self.assertEqual((first["title"], first["turns"]), (long_q[:30], 1))
        self.assertGreater(first["updated_at"], 0)
        time.sleep(0.02)
        self.chat("hs-1", "再问一句", self.code_a)                              # 继续旧对话后，它回到最前面
        self.assertEqual(self.a.get("/api/sessions").json()["sessions"][0]["id"], "hs-1")
        self.assertEqual(TestClient(app).get("/api/sessions").status_code, 401)

    def test_restore_turns_with_full_result(self):
        reply = _qa(deprecation_notices=[{"standard_code": "GB 50067-2014", "clause_ids": ["4.2.1"], "scope": "全条", "basis": "GB 55037-2022",
                                          "date": "2023-06-01", "replacements": [], "no_direct_match": True, "figures": [], "text": "已废止"}])
        out = self.chat("ht-1", "电梯有什么要求", self.code_a, reply)
        out2 = self.chat("ht-1", "楼梯呢", self.code_a)
        d = self.a.get("/api/session/ht-1/turns").json()
        self.assertEqual([t["user_message"] for t in d["turns"]], ["电梯有什么要求", "楼梯呢"])
        t0 = d["turns"][0]
        self.assertFalse(t0["legacy"])
        self.assertEqual(t0["result"], json.loads(json.dumps(out)))              # 与 /api/chat 返回的结构一致、原样保存
        self.assertTrue(t0["result"]["deprecation_notices"][0]["no_direct_match"])
        self.assertEqual(t0["result"]["structured"]["points"][0]["cites"], ["c1"])
        self.assertEqual(d["turns"][1]["result"]["turn_id"], out2["turn_id"])
        self.assertIn("project_info", d)
        self.assertIsNone(t0["feedback"])
        self.a.post("/api/feedback", json={"session_id": "ht-1", "turn_id": out["turn_id"], "rating": -1, "reason": "引用不准确"})
        self.assertEqual(self.a.get("/api/session/ht-1/turns").json()["turns"][0]["feedback"], {"rating": -1, "reason": "引用不准确"})

    def test_legacy_turns_without_full_result(self):
        store.get_session("hl-1", owner=self.code_a)
        store.add_turn("hl-1", {"user_message": "旧问题", "rewritten": "", "route": "", "answer_mode": "FULL", "answer": "早期回答文字", "tools": [],
                                "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": self.code_a})
        t = self.a.get("/api/session/hl-1/turns").json()["turns"][0]
        self.assertEqual((t["legacy"], t["result"], t["answer"], t["answer_mode"]), (True, None, "早期回答文字", "FULL"))

    def test_other_invite_gets_403(self):
        self.chat("ho-1", "我的问题", self.code_a)
        self.assertEqual(self.b.get("/api/session/ho-1/turns").status_code, 403)
        self.assertEqual(self.b.delete("/api/session/ho-1").status_code, 403)
        self.assertEqual(self.a.get("/api/session/nope-nope/turns").status_code, 404)
        self.assertEqual(TestClient(app).get("/api/session/ho-1/turns").status_code, 401)

    def test_soft_delete_keeps_logs_and_stats(self):
        from scripts import report
        self.chat("hd-1", "要删除的对话", self.code_a)
        self.assertEqual(self.a.delete("/api/session/hd-1").json(), {"ok": True})
        self.assertNotIn("hd-1", [r["id"] for r in self.a.get("/api/sessions").json()["sessions"]])
        self.assertEqual(self.a.get("/api/session/hd-1/turns").status_code, 404)
        self.assertEqual(self.a.get("/api/session/hd-1/project").status_code, 404)
        with mock.patch.object(core, "chat", return_value=FAKE):
            self.assertEqual(self.a.post("/api/chat", json={"session_id": "hd-1", "message": "再问"}).status_code, 404)
        rows = report.load(store.DB_PATH)                                        # 日志与统计保留
        self.assertTrue(any(r["session_id"] == "hd-1" and r["user_message"] == "要删除的对话" for r in rows))

    def test_old_db_gets_new_columns(self):
        db = Path(tempfile.mkdtemp()) / "old.db"
        c = sqlite3.connect(db)
        c.executescript("CREATE TABLE sessions (id TEXT PRIMARY KEY, created_at REAL, updated_at REAL, project_json TEXT, summary TEXT, "
                        "summarized_turns INTEGER, state_json TEXT); CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
                        "idx INTEGER, created_at REAL, user_message TEXT, rewritten TEXT, route TEXT, answer_mode TEXT, answer TEXT, tools_json TEXT, "
                        "citations_json TEXT, stages_json TEXT, tokens INTEGER, project_json TEXT, result_json TEXT, feedback INTEGER, feedback_reason TEXT);")
        c.commit()
        c.close()
        with mock.patch.object(store, "DB_PATH", db):
            store.init()
        cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(turns)")}
        scols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(sessions)")}
        self.assertIn("full_json", cols)
        self.assertTrue({"invite_code", "deleted"} <= scols)


if __name__ == "__main__":
    unittest.main()
