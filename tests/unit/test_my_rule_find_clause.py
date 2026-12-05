"""自动查找条文接口使用临时账号库与检索替身。"""
import unittest

from fastapi.testclient import TestClient

from agent import my_rules_api
from retrieval.deadline import DeadlineExceeded
from retrieval.personal.search import Scope
from tests.unit.test_my_rule_comments import CommentFixture
from tests.unit.test_comment_apply_change import app


class FindClauseTests(CommentFixture, unittest.TestCase):
    URL = "/api/my-rules/find-clause"
    DRAFT = {"name": "公共楼梯 不小于 260mm", "object": "stair", "metric": "tread_mm",
             "value": 260, "unit": "mm", "op": "≥", "library": "official"}

    def setUp(self):
        super().setUp()
        self.scope = Scope("owner", [], "official")
        self.scope_for = self._patch(my_rules_api.personal_api, "scope_for", return_value=self.scope)
        self.search = self._patch(my_rules_api.clause_tools, "search_clauses", return_value={"results": []})

    def test_query_and_official_scope(self):
        rsp = self.c.post(self.URL, json=self.DRAFT)
        self.assertEqual(rsp.json(), {"candidates": []})
        self.assertEqual(self.search.call_args.args, ("楼梯梯段 踏步宽度 公共楼梯",))
        self.assertIs(self.search.call_args.kwargs["personal"], self.scope)
        self.assertEqual(self.search.call_args.kwargs["deadline"].seconds, 15)
        self.assertEqual(self.scope_for.call_args.args[1], "official")

    def test_personal_scope_comes_from_authenticated_owner(self):
        scope = Scope("owner", [], "personal")
        scope._indexes = [object()]
        self.scope_for.return_value = scope
        self.c.post(self.URL, json={**self.DRAFT, "library": "personal", "owner": "other"})
        self.assertEqual(self.scope_for.call_args.args[1], "personal")
        self.assertNotEqual(self.scope_for.call_args.args[0], "other")
        self.assertIs(self.search.call_args.kwargs["personal"], scope)

    def test_empty_personal_scope_does_not_fall_back(self):
        self.scope_for.return_value = Scope("owner", [], "personal")
        rsp = self.c.post(self.URL, json={**self.DRAFT, "library": "personal"})
        self.assertEqual(rsp.json(), {"candidates": []})
        self.search.assert_not_called()

    def test_filter_and_limit_candidates_with_original_snippet(self):
        text = "原句，保留换行。\n" * 20
        base = {"standard_code": "TEST", "tier": "official", "text": text}
        self.search.return_value = {"results": [
            {**base, "clause_id": "废止", "deprecation": {"deprecated": True}},
            {**base, "clause_id": "别库", "tier": "personal"},
            *({**base, "clause_id": str(i)} for i in range(8)),
        ]}
        rsp = self.c.post(self.URL, json=self.DRAFT)
        self.assertEqual(rsp.json()["candidates"], [
            {"standard_code": "TEST", "clause_id": str(i), "tier": "official", "snippet": text[:60]}
            for i in range(5)
        ])

    def test_timeout_and_failure_return_messages(self):
        for error, message in ((DeadlineExceeded(), "查找条文超时"), (OSError(), "暂时没能检索条文")):
            with self.subTest(error=error):
                self.search.side_effect = error
                rsp = self.c.post(self.URL, json=self.DRAFT)
                self.assertEqual(rsp.status_code, 200)
                self.assertEqual(rsp.json()["candidates"], [])
                self.assertIn(message, rsp.json()["message"])

    def test_requires_login(self):
        rsp = TestClient(app).post(self.URL, json=self.DRAFT)
        self.assertEqual(rsp.status_code, 401)
        self.search.assert_not_called()
