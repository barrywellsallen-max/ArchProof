# -*- coding: utf-8 -*-
"""两家 Key 默认配置与迁移回归；所有嵌入、OCR 及对话请求均使用替身。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from retrieval import build_kb, clients, config
from retrieval.personal import index, search
from retrieval.qa import outline
from retrieval.retriever import Retriever
from retrieval.v2tools import ocr
from scripts import personal_reindex, selfcheck
from agent import glm, local_api


class Restore(unittest.TestCase):
    def setUp(self):
        self.saved = (config.EMBED_PROVIDER, config.RERANK_PROVIDER, config.LLM_PROVIDER, config.BUILD_DIR)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.restore)
        patch = mock.patch.object(config, "file_env", return_value={})
        patch.start()
        self.addCleanup(patch.stop)

    def restore(self):
        config.set_providers(*self.saved[:3])
        config.set_build_dir(self.saved[3])
        outline._cache.clear()

    def switches(self, embed="glm", rerank="glm", llm="deepseek", agent="deepseek", ocr_provider="glm", **env):
        config.set_providers(embed, rerank, llm)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(glm, "PROVIDER", agent))
        stack.enter_context(mock.patch.object(ocr, "get_provider", return_value=ocr_provider))
        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        stack.enter_context(mock.patch.object(config, "load_env", return_value={}))
        return stack


class TestDefaults(Restore):
    def test_clean_import_defaults(self):
        code = "from retrieval import config as c; from retrieval.v2tools import ocr; import json; print(json.dumps([c.EMBED_PROVIDER,c.RERANK_PROVIDER,c.LLM_PROVIDER,c.VECTOR_CANDIDATES,c.TOP_K,c.outline_min_score_glm(),ocr.get_provider()]))"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("RETRIEVAL_", "OUTLINE_", "PERSONAL_OCR_"))}
        p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), ["glm", "glm", "deepseek", 18, 6, 15.5, "glm"])

    def test_v1_startup_requires_qwen(self):
        for provider, ok in (("glm", False), ("qwen", True)):
            p = subprocess.run([sys.executable, "-c", "import retrieval.config"], capture_output=True,
                               env={**os.environ, "REGULATION_DIR": "", "PYTHONIOENCODING": "utf-8", "RETRIEVAL_DATA": "v1", "RETRIEVAL_EMBED": provider})
            self.assertEqual(p.returncode == 0, ok)
            if not ok:
                self.assertIn("v1 数据只有百炼向量，请同时设 RETRIEVAL_EMBED=qwen", p.stderr.decode("utf-8"))

    def test_v1_runtime_rejects_without_mutation(self):
        config.set_providers(embed="qwen")
        with mock.patch.object(config, "DATA_VERSION", "v1"), self.assertRaisesRegex(ValueError, "v1 数据只有百炼向量"):
            config.set_providers(embed="glm")
        self.assertEqual(config.EMBED_PROVIDER, "qwen")


class TestKeys(Restore):
    def test_defaults_only_two_keys(self):
        with self.switches():
            self.assertEqual(config.required_key_providers(), ["deepseek", "glm"])

    def test_qwen_full_path(self):
        with self.switches("qwen", "qwen", "qwen", "glm", "qwen", DRAWING_PLAN_AI="0", DRAWING_EXPLAIN_AI="0"):
            self.assertEqual(config.required_key_providers(), ["qwen", "glm"])

    def test_each_retrieval_stage_requires_its_key(self):
        for args in (("qwen", "glm", "deepseek"), ("glm", "qwen", "deepseek"), ("glm", "glm", "qwen")):
            with self.subTest(args=args), self.switches(*args):
                self.assertEqual(config.required_key_providers(), ["qwen", "deepseek", "glm"])

    def test_ocr_key_always_needed(self):
        with self.switches("glm", "glm", "glm", "glm", "qwen", DRAWING_PLAN_AI="0", DRAWING_EXPLAIN_AI="0"):
            self.assertEqual(config.required_key_providers(), ["qwen", "glm"])

    def test_drawing_switch_combinations(self):
        cases = [
            ("deepseek", "glm", "0", "0", ["qwen", "deepseek"]),
            ("deepseek", "glm", "1", "0", ["qwen", "deepseek", "glm"]),
            ("deepseek", "glm", "0", "1", ["qwen", "deepseek", "glm"]),
            ("glm", "deepseek", "0", "0", ["qwen", "glm"]),
            ("glm", "deepseek", "0", "1", ["qwen", "deepseek", "glm"]),
            ("glm", "deepseek", "0", "否", ["qwen", "glm"]),
            ("glm", "deepseek", "0", "off", ["qwen", "deepseek", "glm"]),
        ]
        for agent, explainer, plan, explain, expected in cases:
            with self.subTest(agent=agent, plan=plan, explain=explain), self.switches("qwen", "qwen", "qwen", agent, "qwen",
                    DRAWING_PLAN_AI=plan, DRAWING_EXPLAIN_AI=explain, DRAWING_EXPLAIN_LLM=explainer):
                self.assertEqual(config.required_key_providers(), expected)

    def test_explain_glm_no_deepseek(self):
        with self.switches("qwen", "qwen", "qwen", "glm", "qwen", DRAWING_PLAN_AI="0", DRAWING_EXPLAIN_AI="1", DRAWING_EXPLAIN_LLM="glm"):
            self.assertEqual(config.required_key_providers(), ["qwen", "glm"])

    def test_selfcheck_uses_same_requirements(self):
        with self.switches(), mock.patch.dict(os.environ, {"GLM_API_KEY": "sk-test-0000", "DEEPSEEK_API_KEY": "sk-test-0000"}):
            self.assertIn("2 项已配置", selfcheck.keys())
            with mock.patch.object(config, "RERANK_PROVIDER", "qwen"), self.assertRaisesRegex(AssertionError, "QWEN_API_KEY"):
                selfcheck.keys()

    def test_local_status_uses_common_function(self):
        with mock.patch.object(config, "required_key_providers", return_value=["glm"]) as fn, mock.patch.object(config, "credentials", return_value={"GLM_API_KEY": "", "QWEN_API_KEY": "", "DEEPSEEK_API_KEY": ""}):
            self.assertEqual(local_api.key_status()["keys_required"], ["glm"])
            fn.assert_called_once_with()


class TestIndexes(Restore):
    def test_names_follow_provider_and_directory(self):
        for directory in (None, self.root):
            config.set_build_dir(directory)
            for provider, stem in (("glm", "child_vectors.embedding-3"), ("qwen", "child_vectors")):
                config.set_providers(embed=provider)
                self.assertEqual(config.VECTORS_NPY.name, stem + ".npy")
                self.assertEqual(config.VECTORS_META.name, stem + ".meta.json")
                self.assertEqual(config.VECTORS_NPY.parent, (directory / "data") if directory else config.DATA_DIR)

    def test_missing_index_gives_generation_command(self):
        config.set_build_dir(self.root)
        config.set_providers(embed="glm")
        r = Retriever.__new__(Retriever)
        with self.assertRaises(FileNotFoundError) as cm:
            r._load_vectors()
        self.assertIn("embedding-3", str(cm.exception))
        self.assertIn("python -m retrieval.build_kb", str(cm.exception))
        self.assertIn("会调用嵌入接口", str(cm.exception))

    def test_missing_meta_is_also_actionable(self):
        config.set_build_dir(self.root)
        config.VECTORS_NPY.parent.mkdir()
        np.save(config.VECTORS_NPY, np.ones((1, 2)))
        with self.assertRaisesRegex(FileNotFoundError, "python -m retrieval.build_kb"):
            Retriever.__new__(Retriever)._load_vectors()

    def test_build_writes_both_models_and_toc(self):
        entry = {"是否参与问答检索": True, "规范名称": "测试规范", "章节目录": [{"编号": "1", "标题": "测试章", "节": []}]}
        children = [("x", (), "内容")]
        chunks = {"parents": [], "children": [{"content": "内容"}]}
        with mock.patch.object(build_kb.store, "load_library", return_value=([entry], {})), mock.patch.object(build_kb, "build_children", return_value=children), \
             mock.patch.object(build_kb, "build_md", return_value=("md", 1)), mock.patch.object(build_kb.store, "merged_text", return_value=""), \
             mock.patch.object(build_kb.kb, "build_chunks", return_value=chunks), mock.patch.object(build_kb.kb, "build_source_records", return_value={}), \
             mock.patch.object(build_kb, "retired_from_qa", return_value=[]), mock.patch.object(clients, "embed", return_value=[[1., 2.]]) as embed:
            config.set_providers(embed="qwen")
            build_kb.main(["--out", str(self.root)])
            old = (self.root / "data/child_vectors.npy").read_bytes()
            config.set_providers(embed="glm")
            build_kb.main(["--out", str(self.root)])
            self.assertEqual((self.root / "data/child_vectors.npy").read_bytes(), old)
            self.assertEqual(json.loads((self.root / "data/child_vectors.embedding-3.meta.json").read_text())["model"], "embedding-3")
            for stem in ("toc_vectors", "toc_vectors.embedding-3"):
                self.assertTrue((self.root / (stem + ".npy")).exists())
                self.assertTrue((self.root / (stem + ".meta.json")).exists())
            self.assertEqual(embed.call_count, 4)

    def test_toc_cache_separates_models_and_directories(self):
        with mock.patch.object(clients, "embed", return_value=[[1., 2.]]) as embed:
            for provider, directory in (("qwen", self.root), ("glm", self.root), ("glm", self.root / "other")):
                config.set_providers(embed=provider)
                outline._vectors(["相同目录"], directory)
                outline._vectors(["相同目录"], directory)
            self.assertEqual(embed.call_count, 3)


class TestPersonalReindex(Restore):
    def fixture(self, owner="U001", doc="abcdef123456", model="text-embedding-v4"):
        work = self.root / owner / doc
        data = work / "build/data"
        data.mkdir(parents=True)
        (data / "chunks.json").write_text(json.dumps({"children": [{"id": 0, "content": "已加工条文"}], "parents": []}), encoding="utf-8")
        (data / "source_records.json").write_text("{}", encoding="utf-8")
        np.save(data / "child_vectors.npy", [[1., 0.]])
        (data / "child_vectors.meta.json").write_text(json.dumps({"model": model}), encoding="utf-8")
        (work / "lib").mkdir()
        (work / "lib/规范清单.json").write_text(json.dumps([{"规范编号": "S1", "记录ID前缀": "P" + doc, "所有者": owner, "文件id": doc}]), encoding="utf-8")
        return work

    def test_lists_count_without_embedding_or_writing(self):
        config.set_providers(embed="glm")
        work = self.fixture()
        self.fixture("U002", model="embedding-3")
        data = work / "build/data"
        old = {p.name: p.read_bytes() for p in data.iterdir()}
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_DIR": str(self.root)}), mock.patch.object(clients, "embed") as embed, contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(personal_reindex.main([]), 0)
        embed.assert_not_called()
        self.assertIn("待重建文件 1 份，预计嵌入条数 1", log.getvalue())
        self.assertEqual(old, {p.name: p.read_bytes() for p in data.iterdir()})

    def test_apply_uses_chunks_only_and_search_reloads(self):
        config.set_providers(embed="glm")
        work = self.fixture()
        self.assertIsNone(search.load_index("abcdef123456", work, "U001"))
        snapshot = {p: p.read_bytes() for p in (work / "build/data/chunks.json", work / "build/data/source_records.json", work / "lib/规范清单.json")}
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_DIR": str(self.root)}), mock.patch.object(clients, "embed", return_value=[[0., 1.]]) as embed, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(personal_reindex.main(["--apply"]), 0)
        self.assertEqual(embed.call_args.args[0], ["已加工条文"])
        self.assertIsNotNone(search.load_index("abcdef123456", work, "U001"))
        self.assertEqual(list(personal_reindex.pending(self.root)), [])
        self.assertEqual(snapshot, {p: p.read_bytes() for p in snapshot})

    def test_failure_exits_nonzero_without_echoing_remote_body(self):
        config.set_providers(embed="glm")
        work = self.fixture()
        original = (work / "build/data/child_vectors.meta.json").read_bytes()
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_DIR": str(self.root)}), mock.patch.object(clients, "embed", side_effect=RuntimeError("敏感正文")), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(personal_reindex.main(["--apply"]), 1)
        self.assertNotIn("敏感正文", log.getvalue())
        self.assertEqual((work / "build/data/child_vectors.meta.json").read_bytes(), original)

    def test_same_model_and_unprocessed_files_are_skipped(self):
        config.set_providers(embed="glm")
        self.fixture(model="embedding-3")
        (self.root / "U003/unprocessed").mkdir(parents=True)
        self.assertEqual(list(personal_reindex.pending(self.root)), [])

    def test_interrupted_replacement_stays_unavailable_and_retryable(self):
        config.set_providers(embed="glm")
        work = self.fixture()
        original_replace = os.replace
        def fail(src, dst):
            if str(dst).endswith(".npy"):
                raise OSError("替换失败")
            original_replace(src, dst)
        with mock.patch.object(clients, "embed", return_value=[[0., 1.]]), mock.patch("os.replace", side_effect=fail), self.assertRaises(OSError):
            index.reindex(work)
        self.assertEqual(len(list(personal_reindex.pending(self.root))), 1)
        self.assertIsNone(search.load_index("abcdef123456", work, "U001"))


    def test_search_during_replacement_reloads_after_meta_commit(self):
        config.set_providers(embed="glm")
        work = self.fixture()
        replace = os.replace
        during = []
        def observe(src, dst):
            replace(src, dst)
            if str(dst).endswith(".npy"):
                during.append(search.load_index("abcdef123456", work, "U001"))
        with mock.patch.object(clients, "embed", return_value=[[0., 1.]]), mock.patch("os.replace", side_effect=observe):
            index.reindex(work)
        self.assertEqual(during, [None])
        self.assertIsNotNone(search.load_index("abcdef123456", work, "U001"))
