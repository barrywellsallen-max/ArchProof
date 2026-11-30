# -*- coding: utf-8 -*-
"""调度模型可切换（AGENT_LLM）与通俗说明模型可切换（DRAWING_EXPLAIN_LLM）：默认 glm 时请求与改动前逐字段相同；
deepseek 的请求参数与 reasoning_content 回传；配置非法时报错。全部不发网络请求。"""
import importlib
import os
import unittest
from unittest import mock

from agent import glm
from drawing.plan.ai import client as ai_client
from drawing.revise import explain

FAKE = "sk-test-0000"


def reload_glm(env, file_env=None):
    """在给定环境变量与 .env 内容下重新导入 agent.glm；返回模块。测试结束后由 tearDown 恢复。"""
    with mock.patch.dict(os.environ, env, clear=False), \
            mock.patch("retrieval.config.load_env", return_value=dict(file_env or {})):
        for k in ("AGENT_LLM", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODELS"):
            if k not in env:
                os.environ.pop(k, None)
        glm.config.reload_env()
        module = importlib.reload(glm)
        module._endpoint()  # 在假配置作用域内建立缓存；生产保存操作会清除此缓存。
        return module


class TestAgentLLM(unittest.TestCase):
    def tearDown(self):
        # 恢复为真实配置下的模块状态（不替换 load_env），避免影响其他测试
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("AGENT_LLM", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODELS"):
                os.environ.pop(k, None)
            importlib.reload(glm)
            glm.config.reload_env()

    def test_default_is_deepseek(self):
        g = reload_glm({}, {"DEEPSEEK_API_KEY": FAKE})
        self.assertEqual((g.PROVIDER, g.MODEL), ("deepseek", "deepseek-flash"))
        self.assertEqual(g._endpoint()[0], "https://api.deepseek.com/chat/completions")   # 地址有内置默认值

    def test_glm_body_unchanged(self):
        g = reload_glm({"AGENT_LLM": "glm"}, {"GLM_API_KEY": FAKE, "GLM_BASE_URL": "https://glm.example/v4/", "GLM_MODELS": "glm-5.3-flash"})
        self.assertEqual(g.PROVIDER, "glm")
        self.assertEqual(g.MODEL, "glm-5.3-flash")
        self.assertEqual(g._endpoint()[0], "https://glm.example/v4/chat/completions")
        msgs = [{"role": "user", "content": "x"}]
        tools = [{"type": "function", "function": {"name": "t", "parameters": {"type": "object", "properties": {}}}}]
        # 与改动前 chat() 内联构造的请求体逐字段相同
        self.assertEqual(g.build_body(msgs, tools, 0.2, False),
                         {"model": "glm-5.3-flash", "messages": msgs, "temperature": 0.2,
                          "thinking": {"type": "enabled", "effort": "low"}, "tools": tools, "tool_choice": "auto"})
        self.assertEqual(g.build_body(msgs, None, 0, True),
                         {"model": "glm-5.3-flash", "messages": msgs, "temperature": 0,
                          "thinking": {"type": "enabled", "effort": "low"}, "response_format": {"type": "json_object"}})

    def test_glm_assistant_message_has_no_reasoning(self):
        g = reload_glm({"AGENT_LLM": "glm"})
        tcs = [{"id": "1", "type": "function", "function": {"name": "t", "arguments": "{}"}}]
        m = g.assistant_message({"content": None, "reasoning_content": "思考", "tool_calls": tcs}, tcs)
        self.assertEqual(m, {"role": "assistant", "content": "", "tool_calls": tcs})

    def test_deepseek_body_and_reasoning_passback(self):
        g = reload_glm({"AGENT_LLM": "deepseek", "DEEPSEEK_API_KEY": FAKE, "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
                        "DEEPSEEK_MODELS": "deepseek-flash"})
        self.assertEqual((g.PROVIDER, g.LABEL, g.MODEL), ("deepseek", "DeepSeek", "deepseek-flash"))
        self.assertEqual(g._endpoint()[0], "https://api.deepseek.com/chat/completions")
        b = g.build_body([], None, 0.2, True)
        self.assertEqual(b["thinking"], {"type": "enabled"})
        self.assertEqual(b["reasoning_effort"], "low")
        self.assertNotIn("temperature", b)
        self.assertEqual(b["response_format"], {"type": "json_object"})
        tcs = [{"id": "1"}]
        m = g.assistant_message({"content": "", "reasoning_content": "思考"}, tcs)
        self.assertEqual(m["reasoning_content"], "思考")
        self.assertNotIn("reasoning_content", g.assistant_message({"content": ""}, tcs))

    def test_deepseek_missing_key_names_variable(self):
        g = reload_glm({"AGENT_LLM": "deepseek"})
        with self.assertRaises(g.GLMError) as cm:
            g.chat([{"role": "user", "content": "x"}])
        self.assertIn("DEEPSEEK_API_KEY", str(cm.exception))
        self.assertEqual(cm.exception.kind, "config")

    def test_invalid_value_raises(self):
        with self.assertRaises(ValueError):
            reload_glm({"AGENT_LLM": "gpt"})

    def test_env_file_value_also_works(self):
        g = reload_glm({}, {"AGENT_LLM": "deepseek", "DEEPSEEK_API_KEY": FAKE, "DEEPSEEK_BASE_URL": "https://x"})
        self.assertEqual(g.PROVIDER, "deepseek")

    def test_key_not_in_error_message(self):
        g = reload_glm({"AGENT_LLM": "deepseek", "DEEPSEEK_API_KEY": FAKE, "DEEPSEEK_BASE_URL": "https://x"})

        class R:
            status_code, text = 401, "unauthorized"
        with mock.patch.object(g._session, "post", return_value=R()):
            with self.assertRaises(g.GLMError) as cm:
                g.chat([{"role": "user", "content": "x"}], retries=1)
        self.assertNotIn(FAKE, str(cm.exception))
        self.assertTrue(str(cm.exception).startswith("DeepSeek 调用失败"))


    def test_token_counting(self):
        g = reload_glm({})
        before = g.stats()
        g._count_tokens({"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 60})
        g._count_tokens({"prompt_tokens": 50, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 10}})
        after = g.stats()
        self.assertEqual(after.get("prompt_tokens", 0) - before.get("prompt_tokens", 0), 150)
        self.assertEqual(after.get("completion_tokens", 0) - before.get("completion_tokens", 0), 25)
        self.assertEqual(after.get("cache_hit_tokens", 0) - before.get("cache_hit_tokens", 0), 70)

class TestExplainLLM(unittest.TestCase):
    def test_default_deepseek_and_glm_option(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DRAWING_EXPLAIN_LLM", None)
            os.environ.pop("DEEPSEEK_MODELS", None)
            self.assertEqual((explain.provider(), explain.model_name()), ("deepseek", "deepseek-flash"))
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "glm"}):
            self.assertEqual((explain.provider(), explain.model_name()), ("glm", "glm-5.3-flash"))

    def test_deepseek_and_separate_cache(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_CACHE": d}):
            with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "glm"}):
                base = explain._cache_dir()                 # glm 的说明缓存在根目录（与改动前相同）
            with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "deepseek", "DEEPSEEK_MODELS": "deepseek-flash"}):
                self.assertEqual((explain.provider(), explain.model_name()), ("deepseek", "deepseek-flash"))
                self.assertEqual(explain._cache_dir(), base / "deepseek")

    def test_unknown_value_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "other"}):
            self.assertEqual(explain.provider(), "deepseek")

    def test_call_model_uses_provider(self):
        seen = {}

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def chat(self, provider, model, msgs, params, tag=""):
                seen.update(provider=provider, model=model, params=params)
                return {"content": '{"items": []}'}
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "deepseek"}), \
                mock.patch.object(ai_client, "Client", FakeClient):
            explain.call_model([], 10)
        self.assertEqual(seen["provider"], "deepseek")
        self.assertEqual(seen["model"], "deepseek-flash")
        self.assertEqual(seen["params"]["thinking"], {"type": "disabled"})   # 思考 token 计入 max_tokens，关闭思考
        self.assertNotIn("reasoning_effort", seen["params"])
        with mock.patch.dict(os.environ, {"DRAWING_EXPLAIN_LLM": "glm"}),                 mock.patch.object(ai_client, "Client", FakeClient):
            explain.call_model([], 10)
        self.assertEqual({k: v for k, v in seen["params"].items() if k != "max_tokens"}, explain.PARAMS)

    def test_client_knows_deepseek(self):
        self.assertEqual(ai_client.PROVIDERS["deepseek"], ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY"))


if __name__ == "__main__":
    unittest.main()
