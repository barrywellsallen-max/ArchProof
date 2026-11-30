# -*- coding: utf-8 -*-
"""个人规范库扫描件识别提供方切换（PERSONAL_OCR_PROVIDER）与识别准确率对比脚本（eval/ocr_compare.py）单元测试。

全部使用替身与假 Key（sk-test-0000），不发任何网络请求：
- PERSONAL_OCR_PROVIDER 的默认值（glm）、环境变量与 load_env 优先级、非法值报错；
- 显式 qwen 时，三类视觉调用（逐页识别、补识别、找图表与定位）的地址、请求头、请求体、超时与 origin/main 逐字段相同；
- glm 时，逐页识别（glm-ocr → /layout_parsing）与补识别 / 找图表 / 定位（glm-5.3-flash → /chat/completions）的请求体关键字段
  （模型、图片字段、思考参数），以及其他 GLM 视觉模型（如 glm-4.6v）关闭思考的字段；
- 智谱缓存目录位于不入库的 agent_data/ocr_cache_glm/（可由环境变量覆盖），绝不写入 retrieval_migration/；
- eval/ocr_compare.py 的三项指标（字符准确率、条文号是否齐全、数值是否一致）、表格/公式页单列、抽样与报告生成。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest import mock

if (Path(__file__).resolve().parents[2] / 'eval/ocr_compare.py').is_file():
    from eval import ocr_compare
else:
    ocr_compare = None
from retrieval import config
from retrieval.personal import extract
from retrieval.v2tools import figure_scan, ocr, ocr_clean
from retrieval.v2tools import figures as v2_figures

ROOT = Path(__file__).resolve().parent.parent.parent
FAKE_QWEN_KEY = "sk-test-0000"
FAKE_GLM_KEY = "sk-test-glm0"
FAKE_PNG = b"\x89PNG\r\n\x1a\nfake"

# 在未修改的 origin/main（943ddc8）上用替身实测采集的四次调用基准（ocr、ocr_plus、scan_figures、locate）
GOLDEN_QWEN_REQUESTS = [
    {
        "url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "headers": {
            "Authorization": "Bearer sk-test-0000",
            "Content-Type": "application/json",
        },
        "json": {
            "model": "qwen-vl-ocr",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"image": "data:image/png;base64,iVBORw0KGgpmYWtl"},
                            {"text": ocr.PROMPT_OCR},
                        ],
                    }
                ]
            },
            "parameters": {"temperature": 0, "max_tokens": 8192},
        },
        "timeout": 180,
    },
    {
        "url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "headers": {
            "Authorization": "Bearer sk-test-0000",
            "Content-Type": "application/json",
        },
        "json": {
            "model": "qwen3-vl-plus",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"image": "data:image/png;base64,iVBORw0KGgpmYWtl"},
                            {"text": ocr.PROMPT_OCR},
                        ],
                    }
                ]
            },
            "parameters": {"temperature": 0},
        },
        "timeout": 180,
    },
    {
        "url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "headers": {
            "Authorization": "Bearer sk-test-0000",
            "Content-Type": "application/json",
        },
        "json": {
            "model": "qwen3-vl-plus",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"image": "data:image/png;base64,iVBORw0KGgpmYWtl"},
                            {"text": figure_scan.PROMPT},
                        ],
                    }
                ]
            },
            "parameters": {"temperature": 0},
        },
        "timeout": 180,
    },
    {
        "url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "headers": {
            "Authorization": "Bearer sk-test-0000",
            "Content-Type": "application/json",
        },
        "json": {
            "model": "qwen3-vl-plus",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"image": "data:image/png;base64,iVBORw0KGgpmYWtl"},
                            {"text": v2_figures.LOCATE_PROMPT.format(cid="2.2.1", tail="（从以该条文号开头的一行起）")},
                        ],
                    }
                ]
            },
            "parameters": {"temperature": 0},
        },
        "timeout": 180,
    },
]


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class OcrProviderTestCase(unittest.TestCase):
    def setUp(self):
        self._env_backup = os.environ.get("PERSONAL_OCR_PROVIDER")
        self._cache_backup = os.environ.get("PERSONAL_OCR_GLM_CACHE_DIR")
        os.environ.pop("PERSONAL_OCR_PROVIDER", None)
        os.environ.pop("PERSONAL_OCR_GLM_CACHE_DIR", None)
        ocr.set_provider(None)
        config.reload_env()

    def tearDown(self):
        if self._env_backup is None:
            os.environ.pop("PERSONAL_OCR_PROVIDER", None)
        else:
            os.environ["PERSONAL_OCR_PROVIDER"] = self._env_backup
        if self._cache_backup is None:
            os.environ.pop("PERSONAL_OCR_GLM_CACHE_DIR", None)
        else:
            os.environ["PERSONAL_OCR_GLM_CACHE_DIR"] = self._cache_backup
        ocr.set_provider(None)
        config.reload_env()


class TestProviderConfig(OcrProviderTestCase):
    def test_default_is_glm(self):
        with mock.patch.object(config, "load_env", return_value={}):
            self.assertEqual(ocr.get_provider(), "glm")
            self.assertEqual((extract.ocr_model(), extract.fix_model(), extract.figure_model()),
                             (extract.GLM_OCR_MODEL, extract.GLM_FIX_MODEL, extract.GLM_FIGURE_MODEL))

    def test_env_over_load_env(self):
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_PROVIDER": "GLM"}), \
                mock.patch.object(config, "load_env", return_value={"PERSONAL_OCR_PROVIDER": "qwen"}):
            self.assertEqual(ocr.get_provider(), "glm")
            self.assertEqual((extract.ocr_model(), extract.fix_model(), extract.figure_model()),
                             (extract.GLM_OCR_MODEL, extract.GLM_FIX_MODEL, extract.GLM_FIGURE_MODEL))
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_PROVIDER": "  "}), \
                mock.patch.object(config, "load_env", return_value={"PERSONAL_OCR_PROVIDER": "glm"}):
            self.assertEqual(ocr.get_provider(), "glm")

    def test_invalid_value_raises(self):
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_PROVIDER": "deepseek"}), \
                mock.patch.object(config, "load_env", return_value={}):
            with self.assertRaises(ValueError) as cm:
                ocr.get_provider()
            self.assertIn("qwen 或 glm", str(cm.exception))
        with self.assertRaises(ValueError):
            ocr.set_provider("openai")

    def test_invalid_value_fails_on_import(self):
        env = dict(os.environ, PERSONAL_OCR_PROVIDER="invalid_provider")
        proc = subprocess.run(
            [sys.executable, "-c", "import retrieval.v2tools.ocr"],
            cwd=ROOT, capture_output=True, text=True, env=env,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("PERSONAL_OCR_PROVIDER 只能是 qwen 或 glm", proc.stderr)


class TestDefaultRequestsUnchanged(OcrProviderTestCase):
    def _collect_four_calls(self, env_dict=None):
        log = []

        def record_post(url, **kw):
            log.append({
                "url": url,
                "headers": dict(kw.get("headers") or {}),
                "json": kw.get("json"),
                "timeout": kw.get("timeout"),
            })
            return FakeResponse({
                "output": {"choices": [{"message": {"content": [{"text": "识别文本"}]}}]},
                "usage": {"input_tokens": 10, "output_tokens": 5},
            })

        base_env = {"QWEN_API_KEY": FAKE_QWEN_KEY, "PERSONAL_OCR_PROVIDER": "qwen"}
        base_env.update(env_dict or {})
        with mock.patch.object(config, "load_env", return_value=base_env):
            config.reload_env()
            with mock.patch.object(ocr._session, "post", side_effect=record_post):
                m = extract.Models()
                m.ocr(FAKE_PNG, 1)
                m.ocr_plus(FAKE_PNG, 1)
                m.scan_figures(FAKE_PNG, 1)
                m.locate(FAKE_PNG, 1, v2_figures.LOCATE_PROMPT.format(cid="2.2.1", tail="（从以该条文号开头的一行起）"))
        return log

    def test_qwen_matches_golden_field_by_field(self):
        got = self._collect_four_calls()
        self.assertEqual(got, GOLDEN_QWEN_REQUESTS)

    def test_explicit_qwen_matches_golden(self):
        got = self._collect_four_calls({"PERSONAL_OCR_PROVIDER": "qwen"})
        self.assertEqual(got, GOLDEN_QWEN_REQUESTS)


class TestGlmRequests(OcrProviderTestCase):
    def test_glm_three_uses_request_fields(self):
        log = []

        def record_post(url, **kw):
            body = kw.get("json") or {}
            log.append({
                "url": url,
                "headers": dict(kw.get("headers") or {}),
                "json": body,
                "timeout": kw.get("timeout"),
            })
            if url.endswith("/layout_parsing"):
                return FakeResponse({"id": "t1", "model": "GLM-OCR", "md_results": "1 总则\n1.0.1 条文正文",
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})
            return FakeResponse({"choices": [{"message": {"content": "[]"}}],
                                 "usage": {"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160}})

        glm_env = {"PERSONAL_OCR_PROVIDER": "glm", "GLM_API_KEY": FAKE_GLM_KEY, "GLM_BASE_URL": "https://glm.example/v4/"}
        with mock.patch.object(config, "load_env", return_value=glm_env):
            config.reload_env()
            with mock.patch.object(ocr._session, "post", side_effect=record_post):
                m = extract.Models()
                t_ocr, u_ocr = m.ocr(FAKE_PNG, 1)
                t_plus, u_plus = m.ocr_plus(FAKE_PNG, 1)
                t_scan, _ = m.scan_figures(FAKE_PNG, 1)
                t_loc, _ = m.locate(FAKE_PNG, 1, "定位提示")

        self.assertEqual(len(log), 4)
        # 1. 逐页识别：glm-ocr 走 /layout_parsing，图片字段为 file
        self.assertEqual(log[0]["url"], "https://glm.example/v4/layout_parsing")
        self.assertEqual(log[0]["headers"]["Authorization"], f"Bearer {FAKE_GLM_KEY}")
        self.assertEqual(log[0]["json"], {
            "model": "glm-ocr",
            "file": "data:image/png;base64,iVBORw0KGgpmYWtl",
        })
        self.assertEqual(t_ocr, "1 总则\n1.0.1 条文正文")
        self.assertEqual(u_ocr["total_tokens"], 120)

        # 2. 补识别、找图表、定位：glm-5.3-flash 走 /chat/completions，带 image_url、thinking=enabled、reasoning_effort=low
        for idx, expected_prompt in ((1, ocr.PROMPT_OCR), (2, figure_scan.PROMPT), (3, "定位提示")):
            self.assertEqual(log[idx]["url"], "https://glm.example/v4/chat/completions")
            self.assertEqual(log[idx]["headers"]["Authorization"], f"Bearer {FAKE_GLM_KEY}")
            self.assertEqual(log[idx]["json"], {
                "model": "glm-5.3-flash",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgpmYWtl"}},
                        {"type": "text", "text": expected_prompt},
                    ],
                }],
                "temperature": 0,
                "thinking": {"type": "enabled"},
                "reasoning_effort": "low",
            })
        self.assertEqual((t_plus, t_scan, t_loc), ("[]", "[]", "[]"))
        self.assertEqual(u_plus["total_tokens"], 160)

    def test_glm_other_vlm_disables_thinking_and_uses_default_url(self):
        log = []

        def record_post(url, **kw):
            log.append({"url": url, "json": kw.get("json")})
            return FakeResponse({"choices": [{"message": {"content": "文本"}}], "usage": {"total_tokens": 10}})

        with mock.patch.object(config, "load_env", return_value={"PERSONAL_OCR_PROVIDER": "glm", "GLM_API_KEY": FAKE_GLM_KEY}):
            config.reload_env()
            with mock.patch.object(ocr._session, "post", side_effect=record_post):
                text, usage = ocr._call("glm-4.6v", FAKE_PNG, ocr.PROMPT_OCR)
        self.assertEqual(text, "文本")
        self.assertEqual(usage, {"total_tokens": 10})
        self.assertEqual(log[0]["url"], "https://open.bigmodel.cn/api/paas/v4/chat/completions")
        self.assertEqual(log[0]["json"]["model"], "glm-4.6v")
        self.assertEqual(log[0]["json"]["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", log[0]["json"])

    def test_glm_missing_key_raises(self):
        with mock.patch.object(config, "load_env", return_value={"PERSONAL_OCR_PROVIDER": "glm"}):
            config.reload_env()
            with self.assertRaises(RuntimeError) as cm:
                ocr._call("glm-ocr", FAKE_PNG, ocr.PROMPT_OCR)
            self.assertIn("GLM_API_KEY", str(cm.exception))


class TestGlmCacheIsolation(OcrProviderTestCase):
    def test_glm_cache_dir_outside_migration_dir(self):
        default_glm_dir = ocr.glm_cache_dir().resolve()
        mig_dir = config.MIGRATION_DIR.resolve()
        self.assertNotEqual(default_glm_dir, mig_dir)
        self.assertNotIn(mig_dir, default_glm_dir.parents)
        self.assertEqual( ocr.cache_dir_for("glm-ocr"), ocr.GLM_CACHE_DIR)
        self.assertEqual( ocr.cache_dir_for("qwen-vl-ocr"), ocr.CACHE_DIR)

    def test_glm_cache_dir_rejects_migration_dir(self):
        with mock.patch.dict(os.environ, {"PERSONAL_OCR_GLM_CACHE_DIR": str(config.MIGRATION_DIR / "v2" / "ocr_cache")}):
            with self.assertRaises(ValueError) as cm:
                ocr.glm_cache_dir()
            self.assertIn("retrieval_migration", str(cm.exception))

    def test_ocr_page_glm_writes_to_custom_cache_not_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PERSONAL_OCR_PROVIDER": "glm", "PERSONAL_OCR_GLM_CACHE_DIR": tmp}), \
                    mock.patch.object(ocr, "render_png", return_value=FAKE_PNG), \
                    mock.patch.object(ocr, "_call", return_value=("1.0.1 识别结果", {"total_tokens": 42})) as m_call:
                out1 = ocr.ocr_page("D11", 4, "glm-ocr")
                out2 = ocr.ocr_page("D11", 4, "glm-ocr")
            self.assertEqual(out1, "1.0.1 识别结果")
            self.assertEqual(out2, "1.0.1 识别结果")
            self.assertEqual(m_call.call_count, 1)  # 第二次命中缓存
            cached_files = list((Path(tmp) / "glm-ocr" / "D11").glob("p004_*.txt"))
            self.assertEqual(len(cached_files), 1)
            self.assertTrue((Path(tmp) / "usage.jsonl").exists())
            self.assertFalse((ocr.CACHE_DIR / "glm-ocr").exists())


@unittest.skipIf(ocr_compare is None, '公开副本不含 OCR 对比脚本')
class TestOcrCompareMetricsAndPipeline(OcrProviderTestCase):
    def test_evaluate_text_exact_and_punct_whitespace_ignored(self):
        ref = "1总则\n1.0.1为促进住宅建设，层高不应低于3.00m（面积≥9.0m²）。\n1.0.2必须执行本规范。"
        # 识别结果带多余空格、半角标点、Markdown 标题 # 与表格竖线 |、^2 上标
        hyp = "# 1 总 则\n| 1.0.1 为促进住宅建设, 层高不应低于 3.00 m (面积 ≥ 9.0 m^2). |\n1.0.2 必须执行本规范;"
        m = ocr_compare.evaluate_text(ref, ocr_clean.clean(hyp), clause_ids=["1.0.1", "1.0.2"])
        self.assertEqual(m["char_accuracy"], 1.0)
        self.assertEqual(m["edit_distance"], 0)
        self.assertTrue(m["clause_complete"])
        self.assertEqual((m["clause_hits"], m["clause_total"], m["clause_recall"]), (2, 2, 1.0))
        self.assertTrue(m["number_consistent"])
        self.assertEqual((m["number_hits"], m["number_total"], m["number_recall"]), (5, 5, 1.0))

    def test_evaluate_text_detects_char_clause_and_number_errors(self):
        ref = "2.1.1层高不应低于3.00m。\n2.1.2走廊净宽不应小于1.20m，踏步高度不应大于0.175m。"
        # 漏了 2.1.2（错写为 2.1.20），1.20 错识别为 1.25，少 2 个汉字
        hyp = "2.1.1层高不低于3.00m。\n2.1.20走廊宽不应小于1.25m，踏步高度不应大于0.175m。"
        m = ocr_compare.evaluate_text(ref, hyp, clause_ids=["2.1.1", "2.1.2"])
        self.assertLess(m["char_accuracy"], 1.0)
        self.assertGreater(m["char_accuracy"], 0.8)
        self.assertFalse(m["clause_complete"])
        self.assertEqual(m["clause_missing"], ["2.1.2"])
        self.assertEqual(m["clause_recall"], 0.5)
        self.assertFalse(m["number_consistent"])
        self.assertIn("2.1.2", m["number_missing"])
        self.assertIn("1.20", m["number_missing"])
        self.assertEqual(m["number_hits"], 3)  # 2.1.1、3.00、0.175 命中；2.1.2、1.20 缺失
        self.assertEqual(m["number_total"], 5)
        self.assertEqual(m["number_recall"], 0.6)

    def test_group_sample_and_report_with_table_formula_pages(self):
        records = OrderedDict([
            ("D99.H.1", {"记录ID": "D99.H.1", "资料类型": "章节标题", "条文号": "无", "PDF文件页码": "1",
                         "表格或公式版面": "普通文字", "原文文字": "1总则"}),  # 第 1 页只有标题无条文，应跳过
            ("D99.C.1.0.1", {"记录ID": "D99.C.1.0.1", "资料类型": "规范条文", "条文号": "1.0.1", "PDF文件页码": "2",
                             "表格或公式版面": "普通文字", "原文文字": "1.0.1层高不应低于3.00m。"}),
            ("D99.C.2.1.1", {"记录ID": "D99.C.2.1.1", "资料类型": "规范条文", "条文号": "2.1.1", "PDF文件页码": "3",
                             "表格或公式版面": "需结合原页", "原文文字": "2.1.1面积应符合表2.1.1规定：卧室9.0m²，厨房5.0m²。"}),
        ])
        page_map = ocr_compare.group_pages(records)
        self.assertEqual(list(page_map.keys()), [2, 3])  # 第 1 页无条文被跳过
        self.assertFalse(page_map[2]["is_table_formula"])
        self.assertTrue(page_map[3]["is_table_formula"])
        self.assertEqual(page_map[3]["layout_type"], "表格/公式")

        sampled = ocr_compare.sample_pages(page_map, max_pages=2, seed=42)
        qwen_map = {
            2: "<p>1.0.1 层高不应低于 3.00m。</p>",
            3: "<p>2.1.1 面积应符合表 2.1.1 规定：卧室 9.0m^2，厨房 5.0m^2。</p>",
        }
        glm_map = {
            2: "1.0.1 层高不应低于 3.00m。",
            3: "2.1.1 面积应符合表 2.1.1 规定：卧室 8.0m²，厨房 5.0m²。",  # 9.0 误识为 8.0
        }
        rows = ocr_compare.compare_pages(
            "D11", sampled, glm_model="glm-ocr",
            qwen_getter=lambda d, p: qwen_map[p],
            glm_getter=lambda d, p: glm_map[p],
        )
        with tempfile.TemporaryDirectory() as tmp:
            std = {"规范名称": "测试规范", "规范编号": "GB 59999-2025", "目录": "GB59999-2025"}
            md_path, raw_path = ocr_compare.write_outputs("D11", std, rows, out_dir=tmp, stamp="20261116_1600")
            md_text = md_path.read_text(encoding="utf-8")
            raw_lines = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(raw_lines), 2)
        self.assertEqual(raw_lines[0]["qwen"]["char_accuracy"], 1.0)
        self.assertTrue(raw_lines[1]["qwen"]["number_consistent"])
        self.assertFalse(raw_lines[1]["glm"]["number_consistent"])
        self.assertIn("9.0", raw_lines[1]["glm"]["number_missing"])
        self.assertIn("表格 / 公式页（单列）", md_text)
        self.assertIn("普通文字页", md_text)

    def test_missing_pdf_dir_raises_clear_error(self):
        with mock.patch.object(ocr, "PDF_DIR", Path(r"C:/nonexistent_dir_for_test_12345")):
            with self.assertRaises(FileNotFoundError) as cm:
                ocr_compare.ensure_pdf_exists("D11")
            self.assertIn("nonexistent_dir_for_test_12345", str(cm.exception))

    @unittest.skipUnless(any((ocr.CACHE_DIR / "qwen-vl-ocr/D11").glob("p004_*.txt")), "公开仓库不含规范全文 OCR 缓存")
    def test_get_qwen_page_reads_existing_cache_and_writes_misses_outside_migration(self):
        # D11 第 4 页在 retrieval_migration/v2/ocr_cache/qwen-vl-ocr/D11/ 下已有缓存，不调用 _call
        with mock.patch.object(ocr, "_call", side_effect=AssertionError("命中已有缓存时不得调用模型")):
            cached_text = ocr_compare.get_qwen_page("D11", 4)
        self.assertIn("1.0.1", cached_text)
        # 缓存未命中时写入不入库的 glm_cache_dir，不写入 retrieval_migration
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"PERSONAL_OCR_GLM_CACHE_DIR": tmp}), \
                    mock.patch.object(ocr_compare, "ensure_pdf_exists", return_value=Path(tmp) / "fake.pdf"), \
                    mock.patch.object(ocr, "render_png", return_value=FAKE_PNG), \
                    mock.patch.object(ocr, "_call", return_value=("9.9.9 新页文本", {"total_tokens": 11})) as m_call:
                out = ocr_compare.get_qwen_page("D11", 999)
            self.assertEqual(out, "9.9.9 新页文本")
            self.assertEqual(m_call.call_count, 1)
            self.assertEqual(len(list((Path(tmp) / "qwen-vl-ocr" / "D11").glob("p999_*.txt"))), 1)
            self.assertEqual(len(list((ocr.CACHE_DIR / "qwen-vl-ocr" / "D11").glob("p999_*.txt"))), 0)


if __name__ == "__main__":
    unittest.main()
