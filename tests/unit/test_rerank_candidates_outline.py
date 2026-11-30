# -*- coding: utf-8 -*-
"""候选数、目录门槛和标定脚本的离线回归；全部模型请求用替身。"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

if all((Path(__file__).resolve().parents[2] / f'eval/{name}.py').is_file()
       for name in ('outline_threshold_probe', 'retrieval_layer_eval')):
    from eval import outline_threshold_probe as probe
    from eval import retrieval_layer_eval as layer
else:
    probe = layer = None
from retrieval import clients, config
from retrieval.personal.search import merged_search
from retrieval.qa import outline
from retrieval.retriever import Retriever


def fake_index(n=24, doc_id=""):
    children = [{"id": i, "parent_id": 0, "content": f"子块{i}", "body": f"正文{i}",
                 "standard_name": "测试规范", "standard_code": "S1", "clause_id": str(i),
                 "status": "现行", "mandatory": False} for i in range(n)]
    return SimpleNamespace(children=children, parents=[{"content": "父块", "child_ids": list(range(n))}],
                           vectors=np.ones((n, 2), dtype=np.float32), doc_id=doc_id)


class Restore(unittest.TestCase):
    def setUp(self):
        self.saved = (config.VECTOR_CANDIDATES, config.EMBED_PROVIDER, config.RERANK_PROVIDER, config.LLM_PROVIDER, config.BUILD_DIR)
        config.set_candidates(6)
        config.set_providers("qwen", "qwen", "qwen")

    def tearDown(self):
        config.set_candidates(self.saved[0])
        config.set_providers(*self.saved[1:4])
        config.set_build_dir(self.saved[4])


class TestCandidates(Restore):
    def test_env_18_applied_at_import(self):
        result = subprocess.run([sys.executable, "-c", "from retrieval import config as c; print(c.VECTOR_CANDIDATES, c.RERANK_CANDIDATES, c.TOP_K)"],
                                env={**os.environ, "RETRIEVAL_RERANK_CANDIDATES": "18"}, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), [b"18", b"18", b"6"])

    def test_default_and_env_file_precedence(self):
        with mock.patch.dict(os.environ, {"RETRIEVAL_RERANK_CANDIDATES": ""}), mock.patch.object(config, "file_env", return_value={}) as file:
            self.assertEqual(config.candidates_from_env(), 18)
            file.return_value = {"RETRIEVAL_RERANK_CANDIDATES": "12"}
            self.assertEqual(config.candidates_from_env(), 12)
            with mock.patch.dict(os.environ, {"RETRIEVAL_RERANK_CANDIDATES": "18"}):
                self.assertEqual(config.candidates_from_env(), 18)

    def test_set_18_then_restore_6(self):
        for n in (18, 6):
            config.set_candidates(n)
            self.assertEqual((config.RETRIEVAL_RERANK_CANDIDATES, config.VECTOR_CANDIDATES, config.RERANK_CANDIDATES), (n, n, n))
            self.assertEqual((config.TOP_K, config.HYBRID_N, config.HYBRID_RERANK_CANDIDATES), (6, 6, 6))

    def test_invalid_candidates_do_not_mutate(self):
        for value in (0, -1, "abc", "6.0", 18.0, True, None, "", "1e2", "１８"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config.set_candidates(value)
        self.assertEqual(config.VECTOR_CANDIDATES, 6)

    def test_invalid_env_fails_at_import(self):
        env = {**os.environ, "RETRIEVAL_RERANK_CANDIDATES": "-2"}
        result = subprocess.run([sys.executable, "-c", "import retrieval.config"], env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"RETRIEVAL_RERANK_CANDIDATES", result.stderr)

    def test_vector_pool_and_top_k(self):
        retr = Retriever.__new__(Retriever)
        ix = fake_index()
        retr.children, retr.parents, retr.vectors = ix.children, ix.parents, ix.vectors
        with mock.patch.object(clients, "embed", return_value=[[1, 1]]), mock.patch.object(clients, "rerank") as rerank:
            rerank.side_effect = lambda q, docs, k, **kw: [(i, 0.9) for i in range(min(k, len(docs)))]
            for n in (6, 18):
                config.set_candidates(n)
                result = retr.search("查询")
                self.assertEqual(len(rerank.call_args.args[1]), n)
                self.assertEqual(rerank.call_args.args[2], 6)
                self.assertEqual(len(result["children"]), 6)
                self.assertEqual(len(result["candidates"]["reranked"]), n)

    def test_hybrid_pool_unchanged(self):
        retr = Retriever.__new__(Retriever)
        ix = fake_index()
        retr.children, retr.parents, retr.vectors = ix.children, ix.parents, ix.vectors
        retr._char_bm25 = SimpleNamespace(top=lambda terms, n: [(i, 1) for i in range(10, 10 + n)])
        config.set_candidates(18)
        with mock.patch.object(clients, "embed", return_value=[[1, 1]]), mock.patch.object(clients, "rerank", return_value=[]) as rerank:
            retr.search("查询", mode="hybrid")
            self.assertEqual(len(rerank.call_args.args[1]), 6)
            retr.search("查询", mode="hybrid", pool_k=12)
            self.assertEqual(len(rerank.call_args.args[1]), 12)

    def test_personal_two_pools_each_take_n(self):
        official = fake_index()
        scope = SimpleNamespace(scope="all", indexes=[fake_index(doc_id="P1"), fake_index(doc_id="P2")], describe=lambda: {})
        with mock.patch("retrieval.qa.pipeline.get_retriever", return_value=official), \
                mock.patch.object(clients, "embed", return_value=[[1, 1]]), mock.patch.object(clients, "rerank") as rerank:
            rerank.side_effect = lambda q, docs, k, **kw: [(i, 0.9) for i in range(min(k, len(docs)))]
            for n in (6, 18):
                config.set_candidates(n)
                result = merged_search("查询", scope)
                self.assertEqual(len(rerank.call_args.args[1]), 2 * n)
                self.assertEqual(len(result["children"]), 6)
                tiers = result["view"].meta
                self.assertEqual(sum(t["tier"] == "official" for t in tiers), n)
                self.assertEqual(sum(t["tier"] == "personal" for t in tiers), n)
            scope.scope = "personal"
            merged_search("查询", scope)
            self.assertEqual(len(rerank.call_args.args[1]), 18)


class TestThreshold(Restore):
    @contextlib.contextmanager
    def scoring(self, score, guard=None):
        chapter = {"编号": "1", "标题": "测试章", "节": []}
        std = {"规范编号": "S1", "规范名称": "测试规范", "章节目录": [chapter]}
        docs = [(std, chapter, None, "目录文本")]
        def ranked(query, texts, n, **kw):
            return [(0, guard if query == "原问题" and guard is not None else score)]
        with mock.patch.object(outline, "_docs", return_value=docs), \
                mock.patch.object(outline, "_vectors", return_value=np.ones((1, 2))), \
                mock.patch.object(outline, "get_library", return_value=SimpleNamespace(catalog=[std])), \
                mock.patch.object(clients, "embed", return_value=[[1, 1]]), \
                mock.patch.object(clients, "rerank", side_effect=ranked) as rerank:
            yield rerank

    def test_qwen_boundary_stays_055(self):
        self.assertEqual(outline.min_score(), 0.55)
        for score, accepted in ((0.5499, False), (0.55, True), (0.56, True)):
            with self.scoring(score):
                self.assertEqual(bool(outline.outline("查询")), accepted)

    def test_glm_threshold_env_file_precedence(self):
        config.set_providers(rerank="glm")
        with mock.patch.object(config, "file_env", return_value={"OUTLINE_MIN_SCORE_GLM": "12"}), \
                mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": "18"}):
            self.assertEqual(outline.min_score(), 18)
            with self.scoring(17.9):
                self.assertEqual(outline.outline("查询"), [])
            with self.scoring(18):
                self.assertTrue(outline.outline("查询"))
            with mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": ""}):
                self.assertEqual(outline.min_score(), 12)

    def test_glm_default_threshold_and_probe_scores(self):
        config.set_providers(rerank="glm")
        with mock.patch.object(config, "file_env", return_value={}), mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": ""}), self.scoring(20):
            self.assertEqual(outline.min_score(), 15.5)
            self.assertTrue(outline.outline("查询"))
            self.assertEqual(outline.best_match_score("查询"), 20)

    def test_glm_bad_threshold(self):
        for value in ("nan", "inf", "-inf", "abc"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": value}), self.assertRaises(ValueError):
                config.outline_min_score_glm()

    def test_guard_uses_provider_threshold(self):
        config.set_providers(rerank="glm")
        with mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": "18"}):
            for guard, accepted in ((17.9, False), (18, True)):
                with self.scoring(21, guard):
                    self.assertEqual(bool(outline.outline("查询", guard_query="原问题")), accepted)
                    self.assertEqual(outline.best_match_score("查询", guard_query="原问题"), guard)

    def test_probe_and_outline_share_actual_comparison_score(self):
        # 第二个目录命中分更高，确保不是直接取 ranked[0] 或另设 top_n=1 的近似分。
        with self.scoring(0.7), mock.patch.object(clients, "rerank", return_value=[(0, 0.6), (0, 0.7)]) as rerank:
            with mock.patch.object(outline, "_maximum_score", wraps=outline._maximum_score) as maximum:
                self.assertEqual(outline.best_match_score("查询"), 0.7)
                self.assertTrue(outline.outline("查询"))
                self.assertEqual(maximum.call_args_list, [mock.call({"S1": 0.7}), mock.call({"S1": 0.7})])
            self.assertEqual([c.args[2] for c in rerank.call_args_list], [outline.RERANK_TOP] * 2)

    def test_original_negative_score_floor_and_empty(self):
        with self.scoring(-2):
            self.assertEqual(outline.best_match_score("查询"), 0)
            self.assertEqual(outline.outline("查询"), [])
        with self.scoring(1), mock.patch.object(clients, "rerank", return_value=[]):
            self.assertEqual(outline.best_match_score("查询"), 0)
            self.assertEqual(outline.outline("查询"), [])


@unittest.skipIf(probe is None or layer is None, '公开副本不含诊断评测脚本')
class TestProbe(Restore):
    def test_evaluate_and_compare_different_candidates(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "llm_model", return_value="测试模型"):
            root = Path(tmp)
            # 空冻结文件足以验证元数据和同进程切换；检索请求条数另由真实 Retriever.search + 替身覆盖。
            dev = root / "dev.json"
            dev.write_text(json.dumps({"version": "测试", "questions": []}), encoding="utf-8")
            fp = root / "inputs.json"
            fp.write_text(json.dumps({"devset": str(dev), "items": []}), encoding="utf-8")
            with mock.patch("retrieval.retriever.Retriever"), mock.patch.object(layer, "OUT", root):
                m1, rows, reruns = layer.evaluate(fp, "QQ", candidates=6)
                md1, raw1 = layer.write_outputs(m1, rows, reruns, {})
                self.assertEqual(m1["retrieval"]["candidates"], 6)
                self.assertIn("候选 6", md1.read_text(encoding="utf-8"))
                m2, rows, reruns = layer.evaluate(fp, "QQ", candidates=18)
                md2, raw2 = layer.write_outputs(m2, rows, reruns, {})
                self.assertEqual(m2["retrieval"]["candidates"], 18)
                self.assertNotEqual(raw1, raw2)
                self.assertIn("候选 18", md2.read_text(encoding="utf-8"))
                text, _ = layer.compare(raw1, raw2)
                self.assertIn("候选 6", text)
                self.assertIn("候选 18", text)
                # 不指定参数时使用当前配置，不重置为写死的默认数。
                m3, _, _ = layer.evaluate(fp, "QQ")
                self.assertEqual(m3["retrieval"]["candidates"], 18)

    def test_classification_uses_labels(self):
        self.assertEqual(probe.category({"expect_routes": ["OUTLINE"], "type": "普通"}), "宽泛题")
        self.assertEqual(probe.category({"expect_routes": ["DIRECT_RETRIEVAL"], "type": "超出范围"}), "超出范围")
        self.assertEqual(probe.category({"expect_routes": ["DIRECT_RETRIEVAL"], "type": "普通"}), "其他题")

    def test_interval_open_lower_closed_upper_and_overlap(self):
        rows = [{"category": "宽泛题", "score": 18}, {"category": "超出范围", "score": 12}]
        self.assertEqual(probe.separation_interval(rows), (12, 18))
        rows[1]["score"] = 18
        self.assertIsNone(probe.separation_interval(rows))
        rows[1]["score"] = 20
        self.assertIsNone(probe.separation_interval(rows))
        self.assertIsNone(probe.separation_interval(rows[:1]))

    def test_full_probe_uses_frozen_input_and_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = {"version": "测试", "questions": [
                {"id": "A", "expect_routes": ["OUTLINE"], "type": "普通"},
                {"id": "B", "expect_routes": ["DIRECT_RETRIEVAL"], "type": "超出范围"},
                {"id": "C", "expect_routes": ["DIRECT_RETRIEVAL"], "type": "普通"},
                {"id": "D", "expect_routes": [], "type": "普通"}]}
            (root / "dev.json").write_text(json.dumps(doc), encoding="utf-8")
            inputs = {"devset": str(root / "dev.json"), "items": [
                {"id": "A", "question": "原问题", "normalized_query": "改写", "route": "DIRECT_RETRIEVAL"},
                {"id": "B", "question": "范围外", "normalized_query": "", "route": "CLARIFY"},
                {"id": "C", "question": "其他", "normalized_query": "其他", "route": "DECOMPOSE"}]}
            fp = root / "inputs.json"
            fp.write_text(json.dumps(inputs), encoding="utf-8")
            with mock.patch.object(outline, "best_match_score", side_effect=[20, 12, 15]) as score:
                meta, rows = probe.probe(fp, "qwen", "glm")
            self.assertEqual(score.call_args_list, [mock.call("改写", guard_query="原问题"), mock.call("范围外", guard_query="范围外"), mock.call("其他", guard_query="其他")])
            self.assertEqual([r["category"] for r in rows], list(probe.GROUPS))
            self.assertEqual(meta["omitted"], ["D"])
            text = probe.report(meta, rows)
            self.assertIn("12 < 门槛 <= 20", text)
            self.assertIn("| 宽泛题 | 1 | 20 | 20 | 20 |", text)
            with mock.patch.object(probe, "OUT", root), mock.patch.object(probe, "probe", return_value=(meta, rows)):
                path = probe.main(["--inputs", str(fp), "--embed", "qwen", "--rerank", "glm"])
            self.assertTrue(path.name.startswith("目录门槛标定_glm_"))
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_glm_embed_requires_build_dir(self):
        with self.assertRaisesRegex(ValueError, "build-dir"):
            probe.probe("不会读取.json", "glm", "glm")

    def test_cli_candidates_passed_to_evaluation(self):
        with mock.patch.object(layer, "evaluate", return_value=({}, [], [])) as evaluate, \
                mock.patch.object(layer, "write_outputs", return_value=("报告", "原始")), \
                mock.patch.object(layer, "label_versions", return_value={}), mock.patch.object(layer.sys.stdout, "reconfigure"):
            layer.main(["--inputs", "f.json", "--group", "QQ", "--candidates", "18"])
            self.assertEqual(evaluate.call_args.kwargs["candidates"], 18)


if __name__ == "__main__":
    unittest.main()
