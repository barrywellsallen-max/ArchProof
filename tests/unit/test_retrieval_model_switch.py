# -*- coding: utf-8 -*-
"""检索流程模型可切换（RETRIEVAL_EMBED / RETRIEVAL_RERANK / RETRIEVAL_LLM，docs/模型基座选型方案.md 第 7 节）。

全部用替身与假 Key（sk-test-0000），不发网络请求：
- 三个配置项的取值、非法值；
- 显式百炼配置时，嵌入、重排序、两个对话节点的请求地址、请求头、请求体与改动前逐字段相同
  （基线 retrieval_switch_golden.json 由改动前代码生成，见 retrieval_switch_scenario.py）；
- 智谱、DeepSeek 的请求体关键字段；JSON 模式下按 Schema 校验与重试、call_log 的 schema_invalid；
- 向量缓存、目录向量缓存按嵌入模型区分；RETRIEVAL_BUILD_DIR；索引 meta 模型不一致时报错；个人库索引模型不一致时跳过；
- eval/retrieval_layer_eval.py 的召回与 devset_eval.score() 一致，冻结、按组评测、比较的流程。
"""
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

from retrieval import build_kb, clients, config
from retrieval.qa import llm, outline, schema_check
from tests.unit import retrieval_switch_scenario as sc

ROOT = Path(__file__).resolve().parent.parent.parent
GOLDEN = Path(__file__).parent / "retrieval_switch_golden.json"
FAKE = sc.FAKE_QWEN
GLM_ENV = {"GLM_API_KEY": "sk-test-glm", "GLM_BASE_URL": "https://glm.example/v4/"}
DS_ENV = {"DEEPSEEK_API_KEY": "sk-test-ds", "DEEPSEEK_BASE_URL": "https://ds.example"}


class ConfigRestore(unittest.TestCase):
    """每个测试后恢复 config 中被切换的提供方与索引目录。"""

    def setUp(self):
        self._saved = (config.EMBED_PROVIDER, config.RERANK_PROVIDER, config.LLM_PROVIDER, config.BUILD_DIR, config.VECTOR_CANDIDATES)
        config.set_candidates(6)
        config.set_providers("qwen", "qwen", "qwen")     # 显式复现百炼对照，不受开发机 .env 影响
        config.set_build_dir(None)

    def tearDown(self):
        config.set_providers(*self._saved[:3])
        config.set_build_dir(self._saved[3])
        config.set_candidates(self._saved[4])
        config.reload_env()


def clean_env(**extra):
    """去掉三个 RETRIEVAL_* 与索引目录的环境变量，再加上 extra。"""
    env = {k: v for k, v in os.environ.items() if k not in ("RETRIEVAL_EMBED", "RETRIEVAL_RERANK", "RETRIEVAL_LLM", "RETRIEVAL_BUILD_DIR")}
    env.update(extra)
    return env


class TestChoices(ConfigRestore):
    def test_defaults_are_two_key(self):
        with mock.patch.dict(os.environ, clean_env(), clear=True), mock.patch.object(config, "file_env", return_value={}):
            self.assertEqual([config._choice(n, a) for n, a in (("RETRIEVAL_EMBED", config.EMBED_CHOICES),
                                                                ("RETRIEVAL_RERANK", config.RERANK_CHOICES),
                                                                ("RETRIEVAL_LLM", config.LLM_CHOICES))], ["glm", "glm", "deepseek"])

    def test_values_and_env_over_dotenv(self):
        with mock.patch.dict(os.environ, clean_env(RETRIEVAL_EMBED="GLM", RETRIEVAL_LLM="deepseek"), clear=True), \
                mock.patch.object(config, "file_env", return_value={"RETRIEVAL_EMBED": "qwen", "RETRIEVAL_RERANK": "glm", "RETRIEVAL_LLM": "glm"}):
            self.assertEqual(config._choice("RETRIEVAL_EMBED", config.EMBED_CHOICES), "glm")        # 环境变量 > .env，不区分大小写
            self.assertEqual(config._choice("RETRIEVAL_RERANK", config.RERANK_CHOICES), "glm")      # 环境变量为空时用 .env
            self.assertEqual(config._choice("RETRIEVAL_LLM", config.LLM_CHOICES), "deepseek")

    def test_empty_env_falls_back(self):
        with mock.patch.dict(os.environ, clean_env(RETRIEVAL_EMBED=""), clear=True), mock.patch.object(config, "file_env", return_value={}):
            self.assertEqual(config._choice("RETRIEVAL_EMBED", config.EMBED_CHOICES), "glm")

    def test_invalid_values_name_allowed(self):
        with mock.patch.dict(os.environ, clean_env(RETRIEVAL_EMBED="deepseek", RETRIEVAL_LLM="gpt"), clear=True), \
                mock.patch.object(config, "file_env", return_value={}):
            with self.assertRaises(ValueError) as cm:
                config._choice("RETRIEVAL_EMBED", config.EMBED_CHOICES)   # deepseek 没有嵌入模型
            self.assertIn("qwen 或 glm", str(cm.exception))
            with self.assertRaises(ValueError) as cm:
                config._choice("RETRIEVAL_LLM", config.LLM_CHOICES)
            self.assertIn("qwen 或 glm 或 deepseek", str(cm.exception))

    def test_invalid_value_fails_at_startup(self):
        proc = subprocess.run([sys.executable, "-c", "import retrieval.config"], cwd=ROOT, capture_output=True, text=True,
                              env=clean_env(RETRIEVAL_RERANK="cohere"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("RETRIEVAL_RERANK 只能是 qwen 或 glm", proc.stderr)

    def test_default_import_values(self):
        proc = subprocess.run([sys.executable, "-c", "from retrieval import config as c;"
                               "print(c.EMBED_PROVIDER, c.RERANK_PROVIDER, c.LLM_PROVIDER, c.EMBED_MODEL, c.EMBED_BATCH, c.RERANK_MODEL, c.BUILD_DIR)"],
                              cwd=ROOT, capture_output=True, text=True, env=clean_env(LOCAL_SETTINGS_FILE=str(ROOT / "nonexistent.json")))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        if not (ROOT / ".env").exists():   # 开发机的 .env 可能显式设置；没有 .env 时就是"都不设置"
            self.assertEqual(proc.stdout.split(), ["glm", "glm", "deepseek", "embedding-3", "64", "rerank", "None"])

    def test_set_providers_updates_models(self):
        config.set_providers(embed="glm", rerank="glm", llm="deepseek")
        self.assertEqual((config.EMBED_MODEL, config.EMBED_BATCH, config.RERANK_MODEL), ("embedding-3", 64, "rerank"))
        self.assertEqual(config.EMBED_DIM, 1024)
        with self.assertRaises(ValueError):
            config.set_providers(embed="deepseek")
        config.set_providers(embed="qwen", rerank="qwen")
        self.assertEqual((config.EMBED_MODEL, config.EMBED_BATCH, config.RERANK_MODEL), ("text-embedding-v4", 10, "qwen3-rerank"))

    def test_llm_model_names(self):
        with mock.patch.object(config, "load_env", return_value={}):
            config.reload_env()
            self.assertEqual([config.llm_model(p) for p in ("qwen", "glm", "deepseek")], ["qwen3.8-flash", "glm-5.3-flash", "deepseek-flash"])
        with mock.patch.object(config, "load_env", return_value={"GLM_MODELS": "glm-x，glm-y", "DEEPSEEK_MODELS": "ds-x"}):
            config.reload_env()
            self.assertEqual((config.llm_model("glm"), config.llm_model("deepseek")), ("glm-x", "ds-x"))

    def test_model_summary_from_runtime(self):
        config.set_providers("glm", "qwen", "deepseek")
        with mock.patch.object(config, "load_env", return_value={}):
            config.reload_env()
            self.assertEqual(config.model_summary(), {"embed": "glm:embedding-3（1024 维）", "rerank": "qwen:qwen3-rerank",
                                                      "llm_nodes": "deepseek:deepseek-flash"})


class TestDefaultRequestsUnchanged(ConfigRestore):
    def test_golden(self):
        """显式百炼配置：地址、请求头（假 Key）、请求体、超时与改动前逐字段相同。"""
        got = json.loads(json.dumps(sc.collect()))
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(len(got), len(golden))
        for g, w in zip(got, golden):
            self.assertEqual(g, w)

    def test_explicit_qwen_same_as_default(self):
        self.assertEqual(json.loads(json.dumps(sc.collect())), json.loads(GOLDEN.read_text(encoding="utf-8")))

    def test_qwen_error_messages_unchanged(self):
        with mock.patch.object(config, "load_env", return_value={"QWEN_API_KEY": ""}):
            config.reload_env()
            with self.assertRaises(RuntimeError) as cm:
                clients.embed(["x"])
            self.assertEqual(str(cm.exception), ".env 中缺少 QWEN_API_KEY")
            with self.assertRaises(llm.LLMError) as cm:
                llm.chat("s", "u", {}, "n")
            self.assertEqual(str(cm.exception), ".env 中缺少 QWEN_API_KEY")


class TestGlmEmbedRerank(ConfigRestore):
    def run_clients(self):
        log = []
        with mock.patch.object(config, "load_env", return_value=dict(GLM_ENV, QWEN_API_KEY=FAKE, QWEN_BASE_URL="https://qwen.example/v1")):
            config.reload_env()
            with mock.patch.object(clients._session, "post", sc.recorder(log)):
                vecs = clients.embed([f"文本{i}" for i in range(130)])
                ranked = clients.rerank("问题", ["甲", "乙", "丙"], 6)
        return log, vecs, ranked

    def test_embed_request(self):
        config.set_providers(embed="glm", rerank="glm")
        log, vecs, ranked = self.run_clients()
        emb = [r for r in log if r["url"].endswith("/embeddings")]
        self.assertEqual([len(r["json"]["input"]) for r in emb], [64, 64, 2])            # 智谱每批最多 64 条
        self.assertEqual(emb[0]["url"], "https://glm.example/v4/embeddings")
        self.assertEqual(emb[0]["json"]["model"], "embedding-3")
        self.assertEqual(emb[0]["json"]["dimensions"], 1024)                                # 与官方索引同维度
        self.assertNotIn("encoding_format", emb[0]["json"])
        self.assertEqual(emb[0]["headers"]["Authorization"], "Bearer sk-test-glm")
        self.assertEqual(len(vecs), 130)
        self.assertEqual(len(vecs[0]), 1024)

    def test_rerank_request(self):
        config.set_providers(embed="glm", rerank="glm")
        log, _, ranked = self.run_clients()
        rr = [r for r in log if r["url"].endswith("/rerank")]
        self.assertEqual(len(rr), 1)
        self.assertEqual(rr[0]["url"], "https://glm.example/v4/rerank")
        self.assertEqual(rr[0]["json"], {"model": "rerank", "query": "问题", "documents": ["甲", "乙", "丙"], "top_n": 3, "return_raw_scores": True})
        self.assertEqual(rr[0]["headers"]["Authorization"], "Bearer sk-test-glm")
        self.assertEqual(ranked, [(0, 0.9)])

    def test_mixed_groups(self):
        """GQ：智谱嵌入 + 百炼重排序；QG：百炼嵌入 + 智谱重排序（互不影响）。"""
        config.set_providers(embed="glm", rerank="qwen")
        log, _, _ = self.run_clients()
        self.assertTrue(all(r["url"] == "https://glm.example/v4/embeddings" for r in log if "embeddings" in r["url"]))
        self.assertEqual([r["url"] for r in log if "rerank" in r["url"]], [config.RERANK_URL])
        config.set_providers(embed="qwen", rerank="glm")
        log, _, _ = self.run_clients()
        self.assertTrue(all(r["url"] == "https://qwen.example/v1/embeddings" for r in log if "embeddings" in r["url"]))
        self.assertEqual([r["url"] for r in log if "rerank" in r["url"]], ["https://glm.example/v4/rerank"])

    def test_default_glm_url_and_missing_key(self):
        config.set_providers(embed="glm", rerank="glm")
        log = []
        with mock.patch.object(config, "load_env", return_value={"GLM_API_KEY": "sk-test-glm"}):
            config.reload_env()
            with mock.patch.object(clients._session, "post", sc.recorder(log)):
                clients.embed(["x"])
        self.assertEqual(log[0]["url"], "https://open.bigmodel.cn/api/paas/v4/embeddings")
        with mock.patch.object(config, "load_env", return_value={}):
            config.reload_env()
            with self.assertRaises(RuntimeError) as cm:
                clients.embed(["x"])
            self.assertIn("GLM_API_KEY", str(cm.exception))

    def test_wrong_dimension_is_error(self):
        config.set_providers(embed="glm")

        def bad_post(url, **kw):
            return sc.FakeResponse({"data": [{"index": 0, "embedding": [0.1] * 2048}]})
        with mock.patch.object(config, "load_env", return_value=GLM_ENV):
            config.reload_env()
            with mock.patch.object(clients._session, "post", bad_post):
                with self.assertRaises(RuntimeError):
                    clients.embed(["x"])

    def test_stats_and_glm_sorted(self):
        config.set_providers(rerank="glm")
        clients.reset_stats()

        def post(url, **kw):
            return sc.FakeResponse({"results": [{"index": 1, "relevance_score": 0.2}, {"index": 0, "relevance_score": 0.8}], "usage": {"total_tokens": 9}})
        with mock.patch.object(config, "load_env", return_value=GLM_ENV):
            config.reload_env()
            with mock.patch.object(clients._session, "post", post):
                self.assertEqual(clients.rerank("问", ["甲", "乙"], 2), [(0, 0.8), (1, 0.2)])
        st = clients.stats()
        self.assertEqual((st["rerank_calls"], st["rerank_docs"], st["rerank_tokens"]), (1, 2, 9))

    def test_glm_raw_scores_flag_and_order(self):
        """智谱请求带 return_raw_scores，按原始分（可大于 1）降序；百炼请求体不含该字段。"""
        bodies = []

        def post(url, **kw):
            bodies.append(kw["json"])
            return sc.FakeResponse({"results": [{"index": 2, "relevance_score": 13.6}, {"index": 0, "relevance_score": 25.2},
                                                {"index": 1, "relevance_score": 20.7}]})
        for provider in ("glm", "qwen"):
            config.set_providers(rerank=provider)
            with mock.patch.object(config, "load_env", return_value=dict(GLM_ENV, QWEN_API_KEY=FAKE)):
                config.reload_env()
                with mock.patch.object(clients._session, "post", post):
                    ranked = clients.rerank("问", ["甲", "乙", "丙"], 3)
            if provider == "glm":
                self.assertIs(bodies[-1]["return_raw_scores"], True)
                self.assertEqual(ranked, [(0, 25.2), (1, 20.7), (2, 13.6)])
            else:
                self.assertNotIn("return_raw_scores", bodies[-1])


class TestOutlineThreshold(ConfigRestore):
    def run_outline(self, provider):
        config.set_providers(rerank=provider)
        docs = [({"规范编号": "S1", "规范名称": "甲规范"}, {"编号": "1", "标题": "章"}, None, "甲规范 1 章")]
        with mock.patch.object(outline, "_docs", return_value=docs),                 mock.patch.object(outline, "_vectors", return_value=np.ones((1, 2), dtype=np.float32)),                 mock.patch.object(clients, "embed", return_value=[[1.0, 1.0]]),                 mock.patch.object(clients, "rerank", return_value=[(0, 0.1)]):
            return outline.outline("问题")

    def test_glm_uses_calibrated_default(self):
        with mock.patch.object(config, "file_env", return_value={}), mock.patch.dict(os.environ, {"OUTLINE_MIN_SCORE_GLM": ""}):
            self.assertEqual(config.outline_min_score_glm(), 15.5)
            self.assertEqual(self.run_outline("glm"), [])  # 0.1 低于新默认门槛

    def test_qwen_unchanged(self):
        self.assertEqual(self.run_outline("qwen"), [])   # 0.1 < MIN_SCORE，照常不给目录


SCHEMA = sc.SCHEMA


def run_chat(provider, env, contents, stream=False, schema=SCHEMA, models=None):
    """provider 下调用一次 llm.chat，返回 (log, call_log, 结果或异常)。"""
    log, call_log = [], []
    config.set_providers(llm=provider)
    base = dict(env)
    base.update(models or {})
    with mock.patch.object(config, "load_env", return_value=base):
        config.reload_env()
        with mock.patch.object(llm._session, "post", sc.recorder(log, contents)):
            try:
                out = llm.chat("系统提示", "用户输入", schema, "query_understanding", stream=stream, call_log=call_log)
            except llm.LLMError as e:
                out = e
    return log, call_log, out


class TestLlmRequests(ConfigRestore):
    def test_glm_body(self):
        log, _, out = run_chat("glm", GLM_ENV, '{"a": "x"}')
        r = log[0]
        self.assertEqual(r["url"], "https://glm.example/v4/chat/completions")
        self.assertEqual(r["headers"]["Authorization"], "Bearer sk-test-glm")
        self.assertEqual(r["json"], {"model": "glm-5.3-flash",
                                     "messages": [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "用户输入"}],
                                     "temperature": 0,
                                     # 官方：glm-5.3-flash 强制思考、不能关闭，用 reasoning_effort=low 压到最低档
                                     "thinking": {"type": "enabled"}, "reasoning_effort": "low",
                                     "response_format": {"type": "json_object"}})
        self.assertEqual(out[0], '{"a": "x"}')

    def test_glm_other_model_disables_thinking(self):
        log, _, _ = run_chat("glm", GLM_ENV, '{"a": "x"}', models={"GLM_MODELS": "glm-5.2"})
        self.assertEqual(log[0]["json"]["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", log[0]["json"])

    def test_deepseek_body(self):
        log, _, _ = run_chat("deepseek", DS_ENV, '{"a": "x"}')
        r = log[0]
        self.assertEqual(r["url"], "https://ds.example/chat/completions")
        self.assertEqual(r["headers"]["Authorization"], "Bearer sk-test-ds")
        self.assertEqual(r["json"], {"model": "deepseek-flash",
                                     "messages": [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "用户输入"}],
                                     "temperature": 0, "thinking": {"type": "disabled"},
                                     "response_format": {"type": "json_object"}})

    def test_deepseek_default_url_and_stream(self):
        log, _, out = run_chat("deepseek", {"DEEPSEEK_API_KEY": "sk-test-ds"}, '{"a": "y"}', stream=True)
        self.assertEqual(log[0]["url"], "https://api.deepseek.com/chat/completions")
        self.assertTrue(log[0]["json"]["stream"])
        self.assertEqual(log[0]["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(out[0], '{"a": "y"}')

    def test_missing_key_names_variable(self):
        for provider, name in (("glm", "GLM_API_KEY"), ("deepseek", "DEEPSEEK_API_KEY")):
            _, _, out = run_chat(provider, {}, '{"a": "x"}')
            self.assertIsInstance(out, llm.LLMError)
            self.assertEqual(str(out), f".env 中缺少 {name}")

    def test_model_names_from_env(self):
        log, _, _ = run_chat("deepseek", DS_ENV, '{"a": "x"}', models={"DEEPSEEK_MODELS": "deepseek-pro"})
        self.assertEqual(log[0]["json"]["model"], "deepseek-pro")


class TestSchemaValidation(ConfigRestore):
    def test_retry_once_then_ok(self):
        log, call_log, out = run_chat("deepseek", DS_ENV, ['{"b": 1}', '{"a": "ok"}'])
        self.assertEqual(out[0], '{"a": "ok"}')
        self.assertEqual(len(log), 2)
        self.assertEqual([c["outcome"] for c in call_log], ["schema_invalid", "ok"])
        self.assertEqual([c["try"] for c in call_log], [1, 2])
        self.assertIn("缺少必填字段 a", call_log[0]["detail"])

    def test_invalid_twice_raises_llm_error(self):
        log, call_log, out = run_chat("glm", GLM_ENV, ['{"b": 1}', '{"a": 5}'])
        self.assertIsInstance(out, llm.LLMError)
        self.assertEqual(len(log), 2)                                   # 重试 1 次，不是 2 次
        self.assertEqual([c["outcome"] for c in call_log], ["schema_invalid", "schema_invalid"])
        self.assertIn("智谱调用失败", str(out))
        self.assertFalse(out.deadline_exceeded)

    def test_blank_and_truncated_are_invalid(self):
        for text in ("   ", '{"a": "x', ""):
            _, call_log, out = run_chat("deepseek", DS_ENV, [text])
            self.assertIsInstance(out, llm.LLMError, text)
            self.assertEqual([c["outcome"] for c in call_log], ["schema_invalid"] * 2)

    def test_additional_properties_enforced(self):
        _, call_log, out = run_chat("deepseek", DS_ENV, ['{"a": "x", "extra": 1}'])
        self.assertIsInstance(out, llm.LLMError)
        self.assertIn("Schema 之外的字段 extra", call_log[0]["detail"])

    def test_stream_retry(self):
        log, call_log, out = run_chat("deepseek", DS_ENV, ['{"b": 1}', '{"a": "ok"}'], stream=True)
        self.assertEqual(out[0], '{"a": "ok"}')
        self.assertEqual([c["outcome"] for c in call_log], ["schema_invalid", "ok"])
        self.assertTrue(all(c["stream"] for c in call_log))

    def test_qwen_not_validated(self):
        """百炼走 strict json_schema，由服务端保证；代码不再校验，行为与改动前相同（一次调用）。"""
        log, call_log, out = run_chat("qwen", {"QWEN_API_KEY": FAKE, "QWEN_BASE_URL": "https://q.example/v1"}, ['{"b": 1}'])
        self.assertEqual(out[0], '{"b": 1}')
        self.assertEqual(len(log), 1)
        self.assertEqual([c["outcome"] for c in call_log], ["ok"])

    def test_schema_check_keywords(self):
        s = {"type": "object", "required": ["n", "l"], "additionalProperties": False,
             "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 5},
                            "l": {"type": "array", "minItems": 1, "maxItems": 2, "items": {"type": "string", "enum": ["a", "b"], "maxLength": 1}},
                            "o": {"type": ["string", "null"]}}}
        ok = {"n": 3, "l": ["a"], "o": None}
        self.assertIsNone(schema_check.problem(ok, s))
        for bad in ({"n": True, "l": ["a"]}, {"n": 6, "l": ["a"]}, {"n": 1, "l": []}, {"n": 1, "l": ["a", "b", "a"]},
                    {"n": 1, "l": ["c"]}, {"n": 1, "l": [1]}, {"n": 1, "l": ["a"], "o": 3}, {"l": ["a"]}, [], {"n": 1.5, "l": ["a"]}):
            self.assertIsNotNone(schema_check.problem(bad, s), bad)

    def test_real_schemas_accept_their_examples(self):
        """项目里的 Schema 全部能被校验器读懂：空对象缺必填字段，而不是抛异常。"""
        for p in (ROOT / "retrieval" / "qa" / "prompts").glob("*schema*.json"):
            schema = json.loads(p.read_text(encoding="utf-8"))
            self.assertIsNotNone(schema_check.problem({}, schema), p.name)


def make_children(n=3):
    return [(f"k{i}", 1, f"【规范】测试（GB 5{i}000-2020）｜【条文】{i}.0.1｜【正文】内容{i}") for i in range(n)]


class TestVectorCache(ConfigRestore):
    def seed_default_cache(self, out, children):
        cache = out / "vector_cache"
        cache.mkdir(parents=True)
        hashes = [build_kb.sha(c) for _, _, c in children]
        (cache / "keys.json").write_text(json.dumps(hashes), encoding="utf-8")
        np.save(cache / "vectors.npy", np.arange(len(hashes) * 4, dtype=np.float32).reshape(len(hashes), 4))
        return cache

    def test_default_cache_hit_no_embed(self):
        children = make_children()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            self.seed_default_cache(out, children)
            with mock.patch.object(clients, "embed", side_effect=AssertionError("默认配置下现有百炼缓存必须命中，不得重算")):
                arr, stats = build_kb.update_vectors(out, children)
            self.assertEqual((stats["计算向量"], stats["复用缓存向量"]), (0, 3))
            self.assertEqual(arr.shape, (3, 4))
            self.assertEqual(build_kb.vector_cache_dir(out), out / "vector_cache")

    def test_glm_does_not_reuse_qwen_cache(self):
        children = make_children()
        config.set_providers(embed="glm")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            cache = self.seed_default_cache(out, children)
            before = {p.name: p.read_bytes() for p in cache.iterdir() if p.is_file()}
            calls = []

            def fake_embed(texts, deadline=None):
                calls.append(len(texts))
                return [[1.0] * 8 for _ in texts]
            with mock.patch.object(clients, "embed", fake_embed):
                arr, stats = build_kb.update_vectors(out, children)
            self.assertEqual(calls, [3])                                        # 重新计算，没有复用百炼的向量
            self.assertEqual((stats["计算向量"], stats["复用缓存向量"]), (3, 0))
            self.assertEqual(arr.shape, (3, 8))
            self.assertEqual(build_kb.vector_cache_dir(out), out / "vector_cache" / "embedding-3")
            self.assertTrue((out / "vector_cache" / "embedding-3" / "vectors.npy").exists())
            self.assertEqual({p.name: p.read_bytes() for p in cache.iterdir() if p.is_file()}, before)   # 百炼缓存原封不动
            # 同模型再建一次：命中智谱自己的缓存
            with mock.patch.object(clients, "embed", side_effect=AssertionError("应命中智谱缓存")):
                _, stats = build_kb.update_vectors(out, children)
            self.assertEqual(stats["计算向量"], 0)


class TestTocCache(ConfigRestore):
    TEXTS = ["规范甲 1 总则", "规范甲 2 基本规定"]

    def setUp(self):
        super().setUp()
        outline._cache.clear()
        self._toc = config.TOC_CACHE_DIR

    def tearDown(self):
        config.TOC_CACHE_DIR = self._toc
        outline._cache.clear()
        super().tearDown()

    def vectors(self, tmp, embed_dim=4):
        config.TOC_CACHE_DIR = Path(tmp)
        calls = []

        def fake_embed(texts, deadline=None):
            calls.append(len(texts))
            return [[1.0] * embed_dim for _ in texts]
        with mock.patch.object(outline.clients, "embed", fake_embed):
            outline._vectors(self.TEXTS)
        return calls

    def test_default_files_and_hit(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.vectors(d), [2])
            meta = json.loads((Path(d) / "toc_vectors.meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["model"], "text-embedding-v4")                 # 文件名与改动前相同
            outline._cache.clear()
            self.assertEqual(self.vectors(d), [])                                  # 内容与模型一致：命中

    def test_glm_does_not_reuse_qwen_vectors(self):
        with tempfile.TemporaryDirectory() as d:
            self.vectors(d)
            default_npy = (Path(d) / "toc_vectors.npy").read_bytes()
            config.set_providers(embed="glm")
            outline._cache.clear()
            self.assertEqual(self.vectors(d, embed_dim=8), [2])                    # 不同模型：重算
            self.assertTrue((Path(d) / "toc_vectors.embedding-3.npy").exists())
            self.assertEqual((Path(d) / "toc_vectors.npy").read_bytes(), default_npy)
            meta = json.loads((Path(d) / "toc_vectors.embedding-3.meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["model"], "embedding-3")

    def test_meta_model_mismatch_recomputes(self):
        """同一文件名下 meta 的 model 与当前不一致（或缺失）时不复用。"""
        with tempfile.TemporaryDirectory() as d:
            self.vectors(d)
            meta_p = Path(d) / "toc_vectors.meta.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            meta["model"] = "other-model"
            meta_p.write_text(json.dumps(meta), encoding="utf-8")
            outline._cache.clear()
            self.assertEqual(self.vectors(d), [2])


def write_index(base, model="text-embedding-v4", count=2, dim=4):
    data = Path(base) / "data"
    data.mkdir(parents=True, exist_ok=True)
    children = [{"parent_id": 0, "content": f"【规范】测试（GB 59999-2020）｜【条文】1.0.{i}｜【正文】内容{i}", "body": f"内容{i}",
                 "standard_code": "GB 59999-2020", "standard_name": "测试", "clause_id": f"1.0.{i}", "status": "有效", "mandatory": ""}
                for i in range(count)]
    parents = [{"id": 0, "content": "父块", "child_ids": list(range(count))}]
    (data / "chunks.json").write_text(json.dumps({"parents": parents, "children": children}, ensure_ascii=False), encoding="utf-8")
    np.save(data / "child_vectors.npy", np.ones((count, dim), dtype=np.float32))
    (data / "child_vectors.meta.json").write_text(json.dumps({"model": model, "count": count, "dim": dim, "sha256": "x"}), encoding="utf-8")
    return data


class TestBuildDirAndIndexCheck(ConfigRestore):
    @unittest.skipUnless((ROOT / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单，该内部清单不公开")
    def test_unset_uses_default_paths(self):
        self.assertIsNone(config.BUILD_DIR)
        self.assertEqual(config.CHUNKS_JSON, config.DATA_DIR / "chunks.json")
        self.assertEqual(config.VECTORS_NPY, config.DATA_DIR / "child_vectors.npy")
        self.assertEqual(config.VECTORS_META, config.DATA_DIR / "child_vectors.meta.json")
        self.assertEqual(config.TOC_CACHE_DIR, config.MIGRATION_DIR / "v2" / "build")

    @unittest.skipUnless((ROOT / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单，该内部清单不公开")
    def test_build_dir_redirects_everything(self):
        with tempfile.TemporaryDirectory() as d:
            config.set_build_dir(d)
            self.assertEqual(config.CHUNKS_JSON, Path(d) / "data" / "chunks.json")
            self.assertEqual(config.VECTORS_NPY, Path(d) / "data" / "child_vectors.npy")
            self.assertEqual(config.VECTORS_META, Path(d) / "data" / "child_vectors.meta.json")
            self.assertEqual(config.TOC_CACHE_DIR, Path(d))
            config.set_build_dir(None)
            self.assertEqual(config.CHUNKS_JSON, config.DATA_DIR / "chunks.json")
            self.assertEqual(config.TOC_CACHE_DIR, config.MIGRATION_DIR / "v2" / "build")

    def test_build_dir_from_environment(self):
        with tempfile.TemporaryDirectory() as d:
            proc = subprocess.run([sys.executable, "-c", "from retrieval import config as c; print(c.CHUNKS_JSON); print(c.TOC_CACHE_DIR)"],
                                  cwd=ROOT, capture_output=True, text=True, env=clean_env(RETRIEVAL_BUILD_DIR=d))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual([Path(x) for x in proc.stdout.split("\n") if x], [Path(d) / "data" / "chunks.json", Path(d)])

    def test_retriever_loads_from_build_dir(self):
        from retrieval.retriever import Retriever
        with tempfile.TemporaryDirectory() as d:
            write_index(d)
            config.set_build_dir(d)
            r = Retriever()
            self.assertEqual(len(r.children), 2)
            self.assertEqual(r.vectors.shape, (2, 4))

    def test_index_model_mismatch_raises(self):
        """嵌入配置与索引不一致：加载索引时直接报错（不静默），双向都检查。"""
        from retrieval.retriever import Retriever
        with tempfile.TemporaryDirectory() as d:
            write_index(d, model="text-embedding-v4")
            config.set_build_dir(d)
            config.set_providers(embed="glm")
            # 在当前模型路径下故意放入错误标签，仍应拒绝加载。
            config.VECTORS_NPY.write_bytes((Path(d) / "data/child_vectors.npy").read_bytes())
            config.VECTORS_META.write_bytes((Path(d) / "data/child_vectors.meta.json").read_bytes())
            with self.assertRaises(RuntimeError) as cm:
                Retriever()
            self.assertIn("text-embedding-v4", str(cm.exception))
            self.assertIn("embedding-3", str(cm.exception))
        with tempfile.TemporaryDirectory() as d:
            write_index(d, model="embedding-3")
            config.set_build_dir(d)
            config.set_providers(embed="qwen")
            with self.assertRaises(RuntimeError):
                Retriever()
            config.set_providers(embed="glm")
            config.VECTORS_NPY.write_bytes((Path(d) / "data/child_vectors.npy").read_bytes())
            config.VECTORS_META.write_bytes((Path(d) / "data/child_vectors.meta.json").read_bytes())
            Retriever()                                                            # 一致则正常


class TestPersonalIndexModel(ConfigRestore):
    OWNER, DOC = "U001", "abcdef123456"

    def make_work(self, base, model):
        work = Path(base)
        lib = work / "lib"
        lib.mkdir(parents=True)
        std = {"规范名称": "测试", "规范编号": "GB 59999-2020", "记录ID前缀": "P" + self.DOC, "所有者": self.OWNER, "文件id": self.DOC,
               "来源": "个人", "状态": "时效未知"}
        (lib / "规范清单.json").write_text(json.dumps([std], ensure_ascii=False), encoding="utf-8")
        write_index(work / "build", model=model)
        (work / "build" / "data" / "source_records.json").write_text("{}", encoding="utf-8")
        return work

    def setUp(self):
        super().setUp()
        from retrieval.personal import search as psearch
        self.psearch = psearch
        psearch._warned.clear()

    def tearDown(self):
        self.psearch._warned.clear()
        self.psearch.forget(self.DOC)
        super().tearDown()

    def test_matching_model_loads(self):
        with tempfile.TemporaryDirectory() as d:
            work = self.make_work(d, "text-embedding-v4")
            self.assertIsNotNone(self.psearch.load_index(self.DOC, work, self.OWNER))

    def test_mismatch_skips_with_one_log(self):
        with tempfile.TemporaryDirectory() as d:
            work = self.make_work(d, "text-embedding-v4")
            config.set_providers(embed="glm")
            with self.assertLogs("retrieval.personal.search", level="WARNING") as cm:
                self.assertIsNone(self.psearch.load_index(self.DOC, work, self.OWNER))
            self.assertEqual(len(cm.output), 1)
            self.assertIn("text-embedding-v4", cm.output[0])
            self.assertIn("embedding-3", cm.output[0])
            self.assertNotIn("sk-", cm.output[0])
            # 重复检索不重复写日志；切回一致的配置后恢复参与检索
            self.assertIsNone(self.psearch.load_index(self.DOC, work, self.OWNER))
            config.set_providers(embed="qwen")
            self.assertIsNotNone(self.psearch.load_index(self.DOC, work, self.OWNER))

    def test_scope_ignores_mismatched_file(self):
        with tempfile.TemporaryDirectory() as d:
            work = self.make_work(d, "text-embedding-v4")
            config.set_providers(embed="glm")
            scope = self.psearch.Scope(self.OWNER, [(self.DOC, work)])
            self.assertEqual(scope.indexes, [])
            self.assertFalse(scope.active)                                         # 没有可用文件：走与上线前相同的官方路径


# ---------------------------------------------------------------- 检索层评测脚本

def child_text(code, clause, name="测试规范"):
    return f"【规范】{name}（{code}）｜【条文】{clause}｜【正文】内容"


def fake_search_result(clauses):
    """按 Retriever.search 的返回结构构造：clauses = [(规范编号, 条文号)]，每条一个子块、一个父块。"""
    view = SimpleNamespace(children=[{"content": child_text(c, n)} for c, n in clauses])
    parents = [{"parent_id": i, "rank": i + 1, "score": 0.9 - i * 0.1, "content": "父块", "matched_child_ids": [i]} for i in range(len(clauses))]
    children = [{"child_id": i, "parent_id": i, "score": 0.9 - i * 0.1, "standard_code": c, "clause_id": n} for i, (c, n) in enumerate(clauses)]
    return {"view": view, "parents": parents, "children": children, "query": "q"}


def qa_result(clauses_per_query):
    """regulation_qa 返回结构中 qa_record 用到的字段；retrieved_evidence 与流程相同，经节点 10 得到。"""
    from retrieval.qa import pipeline
    from retrieval.qa.dify_nodes import n10_evidence_summary as n10
    results = [fake_search_result(c) for c in clauses_per_query]
    items = [pipeline._to_dify_items(r) for r in results]
    evidence = n10.main(items if len(items) > 1 else items[0])["result"]
    return {"trace": {"retrieved_evidence": evidence, "citation_audit": {}}, "citations": [], "answer": "", "route": "DIRECT_RETRIEVAL",
            "answer_mode": "FULL", "status": "ok", "deprecation_notices": [], "outline": [], "folded_items": [], "folded_groups": [], "error": ""}


class TestRetrievalLayerEval(ConfigRestore):
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/retrieval_layer_eval.py').is_file(), '公开副本不含此评测脚本')
    def setUp(self):
        super().setUp()
        from eval import devset_eval
        from eval import retrieval_layer_eval as rle
        self.devset_eval, self.rle = devset_eval, rle
        self.doc = json.loads(devset_eval.DEFAULT.read_text(encoding="utf-8"))
        self.by = {q["id"]: q for q in self.doc["questions"]}

    def questions_with_groups(self):
        return [q for q in self.doc["questions"] if not q.get("dialog") and q["required_citation_groups"]
                and "OUTLINE" not in q["expect_routes"] and not self.rle.is_clause_lookup(q)]

    def test_recall_same_as_devset_score(self):
        """同一份假检索结果：本脚本的召回 == devset_eval.score() 对完整评测记录算出的 recall（全部有标注的题、多种命中情形）。"""
        qs = self.questions_with_groups()
        self.assertGreater(len(qs), 40)
        for q in qs:
            labels = sorted({self.devset_eval.key(c) for g in q["required_citation_groups"] for c in g})
            for pick in (labels, labels[:1], labels[: len(labels) // 2], []):
                # 假检索结果：标注条文（规范编号、条文号）+ 一条无关条文；DECOMPOSE 式拆成两个子问题取并集
                found = [(c, n) for c, n in pick] + [("GB 50000-2000", "9.9.9")]
                halves = [found[::2], found[1::2]] if len(found) > 1 else [found]
                res = [fake_search_result([(self.devset_eval_code(c), n) for c, n in h]) for h in halves]
                hits = self.rle.hits_of(res)
                want = self.devset_eval.score(q, self.devset_eval.qa_record(qa_result([[(self.devset_eval_code(c), n) for c, n in h] for h in halves])))["recall"]
                got = self.rle.recall_of(q, hits)
                self.assertEqual(got, want, q["id"])

    @staticmethod
    def devset_eval_code(code):
        """标注里的规范编号是规范化后的（去空格、去年份），还原成带空格的写法给假子块。"""
        import re
        m = re.match(r"(GB(?:/T)?)(\d+)", code)
        return f"{m.group(1)} {m.group(2)}-2020" if m else code

    def test_not_counted_cases(self):
        outline_q = next(q for q in self.doc["questions"] if "OUTLINE" in q["expect_routes"] and q["required_citation_groups"])
        self.assertIsNone(self.rle.recall_of(outline_q, {("GB55037", "1.0.1")}, "OUTLINE"))
        lookup = [q for q in self.doc["questions"] if self.rle.is_clause_lookup(q)]
        self.assertTrue(lookup)
        no_label = [q for q in self.doc["questions"] if not q["required_citation_groups"]]
        self.assertTrue(no_label)
        self.assertIsNone(self.rle.recall_of(no_label[0], set()))

    def test_queries_of(self):
        self.assertEqual(self.rle.queries_of({"route": "CLARIFY", "normalized_query": "x", "sub_queries": []}), [])
        self.assertEqual(self.rle.queries_of({"route": "DIRECT_RETRIEVAL", "normalized_query": "问题", "sub_queries": ["无关"]}), ["问题"])
        self.assertEqual(self.rle.queries_of({"route": "DECOMPOSE", "normalized_query": "总", "sub_queries": ["甲", " ", "乙"]}), ["甲", "乙"])
        self.assertEqual(self.rle.queries_of({"route": "DECOMPOSE", "normalized_query": "总", "sub_queries": []}), ["总"])

    def test_freeze(self):
        qu = {"route": "DIRECT_RETRIEVAL", "normalized_query": "归一化", "missing_information": [], "clarification_message": "",
              "sub_queries": [], "routing_reason": "原因"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(self.rle, "OUT", Path(d)), \
                mock.patch("retrieval.qa.router.route", return_value=(qu, {"ms": 5})) as route:
            path = self.rle.freeze(self.rle.devset_eval.DEFAULT, concurrency=2)
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(path.name.startswith("检索输入_开发集_"))
        dialog = [q["id"] for q in self.doc["questions"] if q.get("dialog")]
        self.assertEqual(data["skipped_dialog"], dialog)
        self.assertTrue(dialog)
        self.assertEqual(len(data["items"]) + len(dialog) + len(data["skipped_clause_lookup"]), len(self.doc["questions"]))
        self.assertEqual(route.call_count, len(data["items"]))
        self.assertEqual(data["items"][0]["normalized_query"], "归一化")
        self.assertEqual(data["router"]["provider"], config.LLM_PROVIDER)

    def test_group_setup(self):
        with self.assertRaises(SystemExit):
            self.rle.setup_group("GG", None)                                        # 智谱嵌入必须给智谱索引
        with self.assertRaises(SystemExit):
            self.rle.setup_group("GQ", None)
        for group, (e, r) in (("QQ", ("qwen", "qwen")), ("QG", ("qwen", "glm"))):
            self.rle.setup_group(group, None)
            self.assertEqual((config.EMBED_PROVIDER, config.RERANK_PROVIDER), (e, r))
        with tempfile.TemporaryDirectory() as d:
            self.rle.setup_group("GQ", d)
            self.assertEqual((config.EMBED_PROVIDER, config.RERANK_PROVIDER), ("glm", "qwen"))
            self.assertEqual(config.BUILD_DIR, Path(d))

    def run_group(self, group, frozen_path, fake_by_query, out_dir, build_dir=None):
        class FakeRetriever:
            def search(self_inner, q):
                clients._count(embed_calls=1, embed_texts=1, embed_chars=len(q), embed_tokens=3, rerank_calls=1, rerank_docs=6,
                               rerank_chars=10, rerank_tokens=4)
                return fake_search_result(fake_by_query[q])
        with mock.patch("retrieval.retriever.Retriever", FakeRetriever), mock.patch.object(self.rle, "OUT", Path(out_dir)), \
                mock.patch.object(config, "load_env", return_value={}):
            meta, rows, reruns = self.rle.evaluate(frozen_path, group, build_dir)
            md, raw = self.rle.write_outputs(meta, rows, reruns, {})
        return meta, rows, md, raw

    def test_evaluate_report_and_compare(self):
        q1 = next(q for q in self.questions_with_groups() if len(q["required_citation_groups"]) == 1 and len(q["required_citation_groups"][0]) >= 2)
        q2 = next(q for q in self.questions_with_groups() if q["id"] != q1["id"] and len(q["required_citation_groups"]) == 1)
        labels1 = sorted({self.devset_eval.key(c) for c in q1["required_citation_groups"][0]})
        labels2 = sorted({self.devset_eval.key(c) for c in q2["required_citation_groups"][0]})
        by_q = {"检索输入甲": [(self.devset_eval_code(c), n) for c, n in labels1], "检索输入乙": [(self.devset_eval_code(c), n) for c, n in labels2]}
        worse = {"检索输入甲": [(self.devset_eval_code(c), n) for c, n in labels1[:1]], "检索输入乙": by_q["检索输入乙"]}
        frozen = {"devset": str(self.devset_eval.DEFAULT.relative_to(ROOT)), "skipped_dialog": ["X"], "skipped_clause_lookup": [],
                  "items": [{"id": q1["id"], "question": "", "route": "DIRECT_RETRIEVAL", "normalized_query": "检索输入甲", "sub_queries": []},
                            {"id": q2["id"], "question": "", "route": "DIRECT_RETRIEVAL", "normalized_query": "检索输入乙", "sub_queries": []},
                            {"id": "ZZ", "question": "", "route": "CLARIFY", "normalized_query": "", "sub_queries": []}]}
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "frozen.json"
            # 第三项是路由为 CLARIFY 的题（没有检索输入）：id 取题库里另一道普通题占位
            clarify = next(q for q in self.doc["questions"] if q["id"] not in (q1["id"], q2["id"]) and not q.get("dialog")
                           and not self.rle.is_clause_lookup(q))
            frozen["items"][2]["id"] = clarify["id"]
            fp.write_text(json.dumps(frozen, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(config, "set_build_dir"):
                m1, rows1, md1, raw1 = self.run_group("QQ", fp, by_q, d)
                clients.reset_stats()
                m2, rows2, md2, raw2 = self.run_group("QG", fp, worse, d)
            self.assertEqual(rows1[0]["recall"], 1.0)
            self.assertEqual(rows1[0]["usage"]["embed_calls"], 1)
            self.assertEqual(rows1[2]["queries"], [])                                # CLARIFY 无检索输入，不计
            self.assertFalse(rows1[2]["counted"])
            self.assertLess(rows2[0]["recall"], 1.0)
            text = md1.read_text(encoding="utf-8")
            self.assertIn("实际模型（取自运行时配置）：嵌入 qwen:text-embedding-v4（1024 维）；重排序 qwen:qwen3-rerank", text)
            self.assertIn("平均召回", text)
            self.assertIn("全部命中题数", text)
            self.assertIn("零命中题数", text)
            self.assertIn("单题检索耗时中位数", text)
            self.assertIn("嵌入调用", text)
            self.assertIn("重排序调用", text)
            self.assertIn("网络错误重跑：0 次", text)
            self.assertIn(rows1[0]["id"], text)
            self.assertTrue(raw1.name.endswith("_raw.jsonl"))
            self.assertEqual(md1.stem + "_raw.jsonl", raw1.name)
            self.assertEqual(json.loads(raw2.read_text(encoding="utf-8").splitlines()[0])["meta"]["models"]["rerank"], "glm:rerank")
            # 比较：第二份相对第一份，q1 下降且丢失条文被逐条列出
            text, res = self.rle.compare(raw1, raw2)
            self.assertEqual([e["id"] for e in res["down"]], [q1["id"]])
            self.assertEqual(res["up"], [])
            self.assertEqual(res["down"][0]["lost"], labels1[1:])
            self.assertIn("下降的题", text)
            self.assertIn(f"{labels1[1][0]} {labels1[1][1]}", text)
            text, res = self.rle.compare(raw2, raw1)                                  # 反向：变成上升
            self.assertEqual([e["id"] for e in res["up"]], [q1["id"]])
            self.assertEqual(res["up"][0]["gained"], labels1[1:])

    def test_network_error_rerun_not_counted(self):
        item = {"id": "Q", "route": "DIRECT_RETRIEVAL", "normalized_query": "问", "sub_queries": []}
        attempts = []

        class Flaky:
            def search(self_inner, q):
                attempts.append(q)
                if len(attempts) < 3:
                    raise RuntimeError("连接重置")
                return fake_search_result([("GB 59999-2020", "1.0.1")])
        reruns = []
        with mock.patch.object(self.rle.time, "sleep"):
            res = self.rle.run_item(Flaky(), item, max_reruns=3, reruns=reruns)
        self.assertEqual(len(reruns), 2)
        self.assertEqual([tuple(h) for h in res["hits"]], [("GB59999", "1.0.1")])
        reruns = []
        with mock.patch.object(self.rle.time, "sleep"):
            self.assertIsNone(self.rle.run_item(mock.Mock(search=mock.Mock(side_effect=RuntimeError("x"))), item, max_reruns=1, reruns=reruns))
        self.assertEqual(len(reruns), 2)


class TestReportsShowActualModels(ConfigRestore):
    def test_model_line_from_runtime(self):
        from eval import devset_eval
        config.set_providers("glm", "glm", "deepseek")
        with mock.patch.object(config, "load_env", return_value={}):
            config.reload_env()
            line = devset_eval.model_line()
        self.assertIn("glm:embedding-3", line)
        self.assertIn("glm:rerank", line)
        self.assertIn("deepseek:deepseek-flash", line)


if __name__ == "__main__":
    unittest.main()
