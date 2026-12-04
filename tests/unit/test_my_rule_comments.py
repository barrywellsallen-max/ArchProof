"""图纸评论收录测试，外部模型与 DWG 读取使用替身。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import numpy as np
import requests
from fastapi.testclient import TestClient

from agent import auth, core, drawing_tools, my_rule_comments as comments, my_rules, store
from retrieval import config, library
from retrieval.qa import pipeline
from retrieval.v2tools import common, store as v2store
from tests.unit import test_comment_apply_change as fixture


class CommentFixture:
    _upload = fixture.ApplyChangeTests._upload
    ANCHOR = {"view_id": "view-0", "x": 5500, "y": 1000, "kind": "point"}
    REQUIREMENT = "楼梯踏步宽度不得小于300mm，把这个记录为我的规则"
    TREAD = {"name": "楼梯踏步宽度", "object": "stair", "metric": "tread_mm", "op": "≥",
             "value": 300, "unit": "mm", "level": "问题"}

    def setUp(self):
        fixture.ApplyChangeTests.setUp(self)

    def _patch(self, obj, name, **kwargs):
        patch = mock.patch.object(obj, name, **kwargs)
        replacement = patch.start()
        self.addCleanup(patch.stop)
        return replacement

    def _window(self, project_id=None):
        tid = self._upload(project_id=project_id)["task_id"]
        sid = self.c.get(f"/api/drawing/window/{tid}").json()["session_id"]
        return tid, sid

    def _call(self, name, args, call_id="rule"):
        return {"id": call_id, "type": "function", "function": {
            "name": name, "arguments": json.dumps(args, ensure_ascii=False)}}

    def _comment(self, tid, sid, message, client=None, anchor=ANCHOR):
        data = {"drawing_task_id": tid, "session_id": sid, "message": message}
        if anchor:
            data["anchor"] = anchor
        response = (client or self.c).post("/api/chat", json=data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


class MyRuleComments(CommentFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._patch(requests.sessions.Session, "send", side_effect=AssertionError("禁止真实模型请求"))
        self.draft = self._patch(comments.note_proposals, "call_model", side_effect=AssertionError("未配置起草替身"))
        self.search = self._patch(comments.clause_tools, "search_clauses", return_value={"results": []})
        self.lookup = self._patch(comments.clause_tools, "get_clause", side_effect=AssertionError("未配置条文替身"))

    def _ready(self, message, rule=None, *, idx=None, more=False, extra=()):
        self.draft.side_effect = None
        self.draft.return_value = json.dumps({"rule": rule or self.TREAD, "candidate": idx, "has_more": more})
        self.tool_seq.append({"tool_calls": [self._call(comments.NAME, {"requirement": message}), *extra]})

    def test_no_cue_byte_identical_and_no_anchor_hidden(self):
        tid, sid = self._window()
        message = "这处踏步宽度是多少"
        old_messages = core._messages
        before_gate = []

        def capture(*args, **kwargs):
            messages = old_messages(*args, **kwargs)
            before_gate.append(json.dumps(messages, ensure_ascii=False).encode())
            return messages

        with mock.patch.object(core, "_messages", side_effect=capture) as build:
            out = self._comment(tid, sid, message)
        sid = out["session_id"]
        dispatch, tool_defs = self.calls[-1]
        self.assertEqual(json.dumps(dispatch, ensure_ascii=False).encode(), before_gate[0])
        expected = core.tools.TOOLS + drawing_tools.tools_for(build.call_args.kwargs["anchor"])
        self.assertEqual(json.dumps(tool_defs), json.dumps(expected))
        self.assertNotIn("my_rule", out)
        with store._conn() as c:
            row = c.execute("SELECT result_json, full_json FROM turns WHERE id=?", (out["turn_id"],)).fetchone()
        for value in row:
            self.assertNotIn('"my_rule"', value)
        self.assertNotIn("my_rule", self._comment(tid, sid, self.REQUIREMENT, anchor=None))
        self.assertEqual(json.dumps(self.calls[-1][1]), json.dumps(core.tools.TOOLS + drawing_tools.tools_for()))
        self.draft.assert_not_called()

    def test_custom_fallback_owner_selection_and_trial(self):
        pid = self.c.post("/api/projects", json={"name": "规则测试"}).json()["id"]
        tid, sid = self._window(pid)
        self.search.return_value = {"results": [{"standard_code": "GB 55038", "clause_id": "4.2.2",
                                                "tier": "official", "text": "踏步宽度不得小于0.26 m"}]}
        self.lookup.side_effect = None
        self.lookup.return_value = self.search.return_value["results"][0]
        before = auth.used_today(self.uid)
        self._ready(self.REQUIREMENT, idx=0)
        out = self._comment(tid, sid, self.REQUIREMENT)
        payload = out["my_rule"]
        self.assertIn(comments.TOOL, self.calls[-1][1])
        self.assertIn(comments.GUIDE, [m["content"] for m in self.calls[-1][0]])
        self.assertEqual((payload["result"], payload["status"], payload["source_label"]), ("saved", "待验收", "自定义要求"))
        self.assertEqual(payload["summary"], "踏步宽 ≥ 300 mm · 不满足时为「问题」")
        self.assertEqual(set(payload["trial"]["counts"]), {"满足", "需核对", "读不出", "问题", "建议"})
        self.assertEqual(my_rules.project_rules(pid, self.uid)["rule_ids"], [payload["rule_id"]])
        source = my_rules.get(payload["rule_id"], self.uid)["source"]
        self.assertEqual(source["text"], self.REQUIREMENT)
        self.assertEqual(source["thread_id"], str(out["turn_id"]))
        restored = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertEqual(restored["result"]["my_rule"], payload)
        self.assertEqual(auth.used_today(self.uid), before)

    def test_explicit_clause_including_personal_scope(self):
        tid, sid = self._window()
        message = "按 GB 55038 第 4.1.1 条卧室短边净宽做成规则"
        self.lookup.side_effect = None
        self.lookup.reset_mock()
        self.lookup.return_value = {"standard_code": "GB 55038-2025", "clause_id": "4.1.1",
                                    "tier": "personal", "text": "城镇住宅的卧室短边净宽不应小于1.80 m"}
        self._ready(message, {"name": "卧室净宽", "object": "room", "metric": "short_side_m", "op": "≥",
                              "unit": "m", "value": 1.8, "level": "问题", "filter": {"categories": ["卧室"]}}, idx=0)
        out = self._comment(tid, sid, message)["my_rule"]
        self.assertEqual(out["source_label"], "GB 55038-2025 第 4.1.1 条")
        self.assertEqual(out["scope_warnings"], ["这条条文有「城镇住宅」的适用条件，建议在适用条件里补充城镇条件"])
        self.assertIn(out["scope_warnings"][0], out["message"])
        self.search.assert_not_called()
        first = next(call for call in self.lookup.call_args_list if call.args == ("GB 55038", "4.1.1"))
        self.assertEqual(first.kwargs["personal"].scope, "all")
        self.assertEqual(my_rules.get(out["rule_id"], self.uid)["source"]["tier"], "personal")

    def test_memory_extraction_only_when_rule_record_not_called(self):
        tid, sid = self._window()
        self._ready(self.REQUIREMENT)
        with mock.patch.object(core.memory, "extract", return_value=([], {})) as extract:
            out = self._comment(tid, sid, self.REQUIREMENT)
            self.assertEqual(out["my_rule"]["result"], "saved")
            extract.assert_not_called()
            sid = out["session_id"]
            self._comment(tid, sid, "请记住本项目的设计要求")
            self.assertEqual(extract.call_args.args[0], "请记住本项目的设计要求")
            extract.reset_mock()
            self._comment(tid, sid, self.REQUIREMENT)
            self.assertEqual(extract.call_args.args[0], self.REQUIREMENT)

    def test_unsupported(self):
        tid, sid = self._window()
        message = "楼梯间窗地比不应小于 1/7，记录为我的规则"
        self._ready(message, {**self.TREAD, "metric": "window_ratio", "value": 1 / 7})
        out = self._comment(tid, sid, message)
        self.assertEqual(out["my_rule"], {"result": "unsupported", "message": comments.UNAVAILABLE})
        self.assertEqual(out["answer"], comments.UNAVAILABLE)
        self.assertEqual(my_rules.list_rules(self.uid), [])

    def test_member_owns_rule_and_shared_trial_cannot_confirm(self):
        pid = self.c.post("/api/projects", json={"name": "共享规则测试"}).json()["id"]
        member = TestClient(fixture.app)
        member_id, username = fixture._login(member, "member")
        self.assertEqual(self.c.post(f"/api/projects/{pid}/members", json={"username": username}).status_code, 200)
        tid, sid = self._window(pid)
        self._ready(self.REQUIREMENT)
        out = self._comment(tid, sid, self.REQUIREMENT, client=member)["my_rule"]
        self.assertIn(comments.MEMBER_MESSAGE, out["message"])
        self.assertIn("trial", out)
        self.assertEqual(my_rules.get(out["rule_id"], member_id)["status"], "待验收")
        self.assertEqual(my_rules.project_rules(pid, self.uid)["rule_ids"], [])
        with self.assertRaisesRegex(my_rules.RuleError, "自己的图纸"):
            my_rules.action(out["rule_id"], member_id, "confirm")
        restored = self.c.get(f"/api/session/{sid}/comments").json()["threads"][0]["turns"][0]
        self.assertIn(username, restored["answer"])

    def test_quota_blocks_dispatch_and_model(self):
        tid, sid = self._window()
        for _ in range(20):
            with comments.DraftSlot(self.uid) as slot:
                self.assertTrue(slot.allowed)
                slot.started = True
        with comments.DraftSlot(self.uid) as slot:
            self.assertFalse(slot.allowed)
        before = self.calls.copy()
        out = self._comment(tid, sid, self.REQUIREMENT)
        self.assertEqual(out["answer"], comments.LIMIT_MESSAGE)
        self.assertEqual(before, self.calls)
        self.search.assert_not_called()
        self.draft.assert_not_called()

    def test_retries_bad_schema_then_invalid(self):
        tid, sid = self._window()
        self._ready(self.REQUIREMENT)
        self.draft.side_effect = ["not json", '{"rule": {"source": "不能由模型提供"}}']
        out = self._comment(tid, sid, self.REQUIREMENT)
        self.assertEqual(out["my_rule"], {"result": "invalid", "message": comments.INVALID_DRAFT})
        self.assertEqual(self.draft.call_count, 2)
        self.assertEqual(my_rules.list_rules(self.uid), [])
        with store._conn() as c:
            self.assertEqual(c.execute("SELECT count FROM user_rule_draft_daily").fetchone()[0], 1)

    def test_clarification_does_not_draft(self):
        tid, sid = self._window()
        self.tool_seq.append({"content": "请问你要限制踏步宽还是梯段净宽，最小值是多少？"})
        out = self._comment(tid, sid, "楼梯要宽一点，记为规则")
        self.assertIn("？", out["answer"])
        self.assertNotIn("my_rule", out)
        self.draft.assert_not_called()
        self.search.assert_not_called()
        with store._conn() as c:
            self.assertEqual(c.execute("SELECT count FROM user_rule_draft_daily").fetchone()[0], 0)

    def test_mixed_edit_and_rule_and_first_only(self):
        tid, sid = self._window()
        message = "这处 R8 不查。楼梯踏步宽度不得小于300mm，踢面高不得大于160mm，都做成规则"
        action = self._call("drawing_apply_change", {"actions": [
            {"action": "waive", "scope": "single", "rule_id": "R8", "object_id": "room-bed-s"}]}, "edit")
        self._ready(message, more=True, extra=(action,))
        out = self._comment(tid, sid, message)
        self.assertEqual(out["applied_change"]["status"], "applied")
        self.assertEqual(out["my_rule"]["result"], "saved")
        self.assertIn(comments.MORE_MESSAGE, out["answer"])
        self.assertEqual(len(my_rules.list_rules(self.uid)), 1)

    def test_altered_requirement_is_rejected(self):
        tid, sid = self._window()
        tool = self._call(comments.NAME, {"requirement": self.REQUIREMENT.replace("300", "250")})
        self.tool_seq.extend([{"tool_calls": [tool]}, {"content": "请问要检查的具体要求是什么？"}])
        out = self._comment(tid, sid, self.REQUIREMENT)
        self.assertEqual(out["tools"][0]["status"], "invalid")
        self.assertNotIn("my_rule", out)
        self.draft.assert_not_called()


class MyRuleCommentCallChains(CommentFixture, unittest.TestCase):
    CODE = "GB 99001-2025"
    CLAUSE = "4.1.1"
    TEXT = "卧室短边净宽不应小于1.80 m。"
    ROOM = {"name": "卧室短边净宽", "object": "room", "metric": "short_side_m", "op": "≥",
            "value": 1.8, "unit": "m", "level": "问题", "filter": {"categories": ["卧室"]}}

    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True)))
        paths = {key: root / name for key, name in {
            "SOURCE_TXT": "source.txt", "CHUNKS_JSON": "chunks.json",
            "VECTORS_NPY": "vectors.npy", "VECTORS_META": "vectors.json",
        }.items()}
        for key, path in paths.items():
            self._patch(config, key, new=path)
        self._patch(config, "LIBRARY_MISSING", new=False)
        self._patch(config, "RETRIEVAL_MODE", new="vector")
        self._patch(config, "EMBED_PROVIDER", new="glm")
        self._patch(config, "RERANK_PROVIDER", new="glm")
        self._patch(config, "EMBED_DIM", new=2)
        self._patch(config, "credentials", side_effect=lambda *keys: {
            key: "fixture" if key.endswith("_KEY") else "https://fixture.invalid" for key in keys
        })
        self._patch(library, "LIB_DIR", new=root)
        self._patch(library, "_lib", new=None)
        self._patch(pipeline, "_retriever", new=None)
        catalog = {"规范名称": "测试规范", "规范编号": self.CODE, "状态": "现行", "目录": "synthetic", "记录ID前缀": "ZZ01"}
        (root / "规范清单.json").write_text(json.dumps([catalog]), encoding="utf-8")
        (root / "替代对照表.json").write_text("[]", encoding="utf-8")
        rid = f"ZZ01.C.{self.CLAUSE}"
        record = dict.fromkeys(common.FIELDS, "无")
        record.update({"记录ID": rid, "规范名称": "测试规范", "规范编号": self.CODE, "资料类型": "规范条文",
                       "条文号": self.CLAUSE, "原文文字": self.TEXT, "源文件状态": "现行",
                       "PDF文件页码": "5", "分段": "1/1", "文字差异待复核": "0处", "强制性标注": "全部条文强制"})
        paths["SOURCE_TXT"].write_text(v2store.merged_text({rid: record}), encoding="utf-8")
        child = {"parent_id": "p", "content": self.TEXT, "body": self.TEXT, "standard_name": "测试规范",
                 "standard_code": self.CODE, "clause_id": self.CLAUSE, "status": "现行", "mandatory": ""}
        paths["CHUNKS_JSON"].write_text(json.dumps({
            "parents": {"p": {"content": self.TEXT, "child_ids": [0]}}, "children": [child],
        }), encoding="utf-8")
        np.save(paths["VECTORS_NPY"], np.array([[1.0, 0.0]], dtype=np.float32))
        paths["VECTORS_META"].write_text(json.dumps({"model": config.EMBED_MODEL, "count": 1}), encoding="utf-8")
        self.http_calls = []
        self.search_fails = False
        self.draft_times_out = False
        self._patch(requests.sessions.Session, "send", side_effect=self._send)

    def _send(self, request, *, timeout, **kwargs):
        self.assertTrue(request.url.startswith("https://fixture.invalid/"))
        endpoint = request.url.rsplit("/", 1)[-1]
        body = json.loads(request.body)
        self.http_calls.append((endpoint, body, timeout))
        status = 200
        if endpoint == "embeddings":
            self.assertGreater(timeout, 0)
            data = {"data": [{"index": 0, "embedding": [1.0, 0.0]}]}
            if self.search_fails:
                status, data = 400, {"error": "上游检索故障"}
        elif endpoint == "rerank":
            self.assertGreater(timeout, 0)
            data = {"results": [{"index": 0, "relevance_score": 0.9}]}
        elif endpoint == "completions":
            if self.draft_times_out:
                raise requests.Timeout("起草 HTTP 超时")
            data = {"choices": [{"message": {"content": json.dumps(
                {"rule": self.ROOM, "candidate": 0, "has_more": False}
            )}}]}
        else:
            self.fail(f"未登记的 HTTP 路径：{request.url}")
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(data).encode()
        return response

    def _run_comment(self, message):
        tid, sid = self._window()
        self.tool_seq.append({"tool_calls": [self._call(comments.NAME, {"requirement": message})]})
        return self._comment(tid, sid, message)["my_rule"]

    def _assert_quota_refunded(self):
        with store._conn() as c:
            self.assertEqual(c.execute("SELECT count FROM user_rule_draft_daily").fetchone()[0], 0)
        self.assertEqual(my_rules.list_rules(self.uid), [])

    def test_real_search_and_clients_cap_timeout_then_return_candidate(self):
        out = self._run_comment("卧室短边净宽不应小于1.80 m，做成规则")
        self.assertEqual(out["source_label"], f"{self.CODE} 第 {self.CLAUSE} 条")
        self.assertEqual([x[0] for x in self.http_calls], ["embeddings", "rerank", "completions"])
        self.assertEqual(json.loads(self.http_calls[-1][1]["messages"][-1]["content"])["candidates"][0]["text"], self.TEXT)

    def test_real_search_failure_returns_invalid_and_releases_slot(self):
        self.search_fails = True
        out = self._run_comment(self.REQUIREMENT)
        self.assertEqual(out, {"result": "invalid", "message": comments.RETRIEVAL_FAILED})
        self.assertEqual([x[0] for x in self.http_calls], ["embeddings"])
        self._assert_quota_refunded()

    def test_real_clause_lookup_and_draft_http(self):
        out = self._run_comment(f"按 {self.CODE} 第 {self.CLAUSE} 条卧室短边净宽做成规则")
        self.assertEqual(out["result"], "saved")
        self.assertEqual([x[0] for x in self.http_calls], ["completions"])
        _, body, timeout = self.http_calls[0]
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertTrue(all(0 < seconds <= 12 for seconds in timeout))
        self.assertEqual(json.loads(body["messages"][-1]["content"])["candidates"][0]["text"], self.TEXT)
        self.assertEqual(my_rules.get(out["rule_id"], self.uid)["source"]["text"], self.TEXT)

    def test_real_draft_http_timeout_returns_invalid_and_releases_slot(self):
        self.draft_times_out = True
        out = self._run_comment(f"按 {self.CODE} 第 {self.CLAUSE} 条卧室短边净宽做成规则")
        self.assertEqual(out, {"result": "invalid", "message": comments.DRAFT_UNAVAILABLE})
        self._assert_quota_refunded()

    def test_real_trial_reads_saved_analysis_and_persists_acceptance_evidence(self):
        out = self._run_comment(f"按 {self.CODE} 第 {self.CLAUSE} 条卧室短边净宽做成规则")
        counts = out["trial"]["counts"]
        self.assertEqual(counts, {"满足": 1, "需核对": 0, "读不出": 1, "问题": 0, "建议": 0})
        with store._conn() as c:
            evidence = c.execute("SELECT objects_json FROM user_rule_trials WHERE rule_id=? AND owner=?",
                                 (out["rule_id"], self.uid)).fetchone()
        self.assertCountEqual(json.loads(evidence["objects_json"]), [
            f"my-{out['rule_id']}-room-bed-s", f"my-{out['rule_id']}-R9-uncertain",
        ])
        self.assertEqual(my_rules.action(out["rule_id"], self.uid, "confirm")["status"], "已验收")
