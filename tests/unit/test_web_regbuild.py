# -*- coding: utf-8 -*-
"""本地版网页生成规范库单元测试（不调用真实模型，使用虚构 PDF 或替身子进程）。"""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from agent import auth, regbuild_api, store
from agent.app import app
from retrieval import config
from retrieval.regbuild import recipe
from retrieval.regbuild.__main__ import run as regbuild_run
from retrieval.regbuild.readers import save
from retrieval.v2tools import figures
from tests.unit import test_regbuild as reg_fixtures


def _make_public_fixture(root: Path):
    """构造仅含 2 本虚构规范的公开目录夹具（与 test_regbuild.py 同一结构）。"""
    public = root / "public"
    source = reg_fixtures.pdf(root / "ref_source.pdf")
    std = {
        "规范名称": "虚构测试规范",
        "规范编号": "GB 99901-2020",
        "记录ID前缀": "T01",
        "目录": "GB99901-2020",
        "状态": "现行有效",
        "是否参与问答检索": True,
        "页码说明": "虚构旧页码说明",
        "记录数": 8,
        "章节目录": [{"编号": "1", "标题": "总则", "记录ID": "T01.HEADING.H1", "节": []}],
    }
    recs = [reg_fixtures.record("T01.HEADING.H1", "无", "1总则", "章节标题")]
    for cid, text in [("1.0.1", reg_fixtures.TEXT[1]), ("1.0.2", reg_fixtures.TEXT[2]), ("1.0.3", "\n".join(reg_fixtures.TEXT[3:7]))]:
        recs.append(reg_fixtures.record("T01.C." + cid, cid, text))
    recs += [
        reg_fixtures.record("T01.C.1.0.4.PART01", "1.0.4", reg_fixtures.TEXT[7], part="1/2"),
        reg_fixtures.record("T01.C.1.0.4.PART02", "1.0.4", reg_fixtures.TEXT[8], part="2/2"),
        reg_fixtures.record("T01.C.1.0.5", "1.0.5", reg_fixtures.TEXT[9]),
    ]
    entries = [reg_fixtures.entry(r) for r in recs]
    entries[0]["标题文字"] = "1总则"
    recipe.add_merged_fingerprints(entries, {r["记录ID"]: r for r in recs})
    ntt = figures.non_table_text(recs[3])
    fig = {
        "记录ID": "T01.C.1.0.3",
        "条文号": "1.0.3",
        "资料类型": "规范条文",
        "页码": "2",
        "需结合原页": True,
        "版面": "含表格",
        "非表格文字指纹": recipe.fingerprint(ntt)[0],
        "非表格文字序列": recipe.tokens(ntt),
        "图表": [{
            "编号": "表1.0.3",
            "名称": "虚构表",
            "类型": "表格",
            "所属条文": "1.0.3",
            "列表头": ["名称", "数值"],
            "行表头": ["甲"],
            "截图": [{"路径": "图表/T01.C.1.0.3_1.png", "页": 2, "整页": False, "需定位": False, "截图框": [30, 130, 330, 220]}],
        }],
    }
    spec = {
        "规范信息": std,
        "参考PDF": {"SHA256": hashlib.sha256(source.read_bytes()).hexdigest()},
        "记录": entries,
        "图表": {"T01.C.1.0.3": fig},
    }
    missing = {**std, "记录ID前缀": "T02", "规范名称": "虚构乙规范", "规范编号": "GB 99902-2020", "目录": "GB99902-2020"}
    save(public / "规范清单.json", [std, missing])
    save(public / "替代对照表.json", [])
    save(public / "配方" / "GB99901-2020.json", spec)
    second = json.loads(json.dumps(spec, ensure_ascii=False).replace("T01", "T02"))
    save(public / "配方" / "GB99902-2020.json", {**second, "规范信息": missing, "参考PDF": {"SHA256": None}})
    return public, source


class TestRegBuildIdentifyAndOutputs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.public, self.source = _make_public_fixture(self.root)

    def test_arbitrary_filename_and_skipped_reasons_in_progress(self):
        """任意中文含空格文件名按内容认出；版次不对、不在清单内、同本多份均写入识别表与原因。"""
        folder = self.root / "pdfs"
        folder.mkdir()
        renamed = folder / "随便起的名字 01 副本.pdf"
        renamed.write_bytes(self.source.read_bytes())
        dup = folder / "又一份同本 规范.pdf"
        reg_fixtures.pdf(dup, lines=[t.replace("2m", "9m") for t in reg_fixtures.TEXT])
        wrong_ed = reg_fixtures.pdf(folder / "旧版次 测试.pdf", code="GB 99901-2019")
        unknown = reg_fixtures.pdf(folder / "陌生规范 2020.pdf", code="GB 88888-2020")

        out = self.root / "out"
        pf = self.root / "progress.json"
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"REGBUILD_PROGRESS_FILE": str(pf)}), redirect_stdout(buf):
            res = regbuild_run([renamed, dup, wrong_ed, unknown], out, public_dir=self.public, no_embed=True, models=reg_fixtures.Models())

        self.assertFalse(res["errors"])
        self.assertEqual(len(res["books"]), 1)
        data = json.loads(pf.read_text(encoding="utf-8"))
        by_file = {row["file"]: row for row in data["identified"]}
        self.assertEqual(by_file[renamed.name]["status"], "matched")
        self.assertEqual(by_file[renamed.name]["code"], "GB 99901-2020")
        self.assertEqual(by_file[dup.name]["status"], "duplicate")
        self.assertIn("只使用第一份", by_file[dup.name]["reason"])
        self.assertEqual(by_file[wrong_ed.name]["status"], "skipped")
        self.assertIn("版次与配方不同", by_file[wrong_ed.name]["reason"])
        self.assertEqual(by_file[unknown.name]["status"], "skipped")
        self.assertIn("不在 13 本清单内", by_file[unknown.name]["reason"])
        self.assertEqual([b["code"] for b in data["missing_books"]], ["GB 99902-2020"])
        self.assertIn("[进度] 1/1 GB99901-2020 识别中", buf.getvalue())
        self.assertIn("[进度] 正在建索引", buf.getvalue())

    def test_progress_printing_keeps_output_files_identical(self):
        """加进度打印与可选状态文件不改变 <out> 下的规范库与索引产物。"""
        out_plain = self.root / "out_plain"
        out_with_pf = self.root / "out_pf"
        pf = self.root / "pf.json"
        with mock.patch.dict(os.environ, {"REGBUILD_PROGRESS_FILE": ""}), redirect_stdout(io.StringIO()):
            regbuild_run([self.source], out_plain, public_dir=self.public, no_embed=True, models=reg_fixtures.Models())
        with mock.patch.dict(os.environ, {"REGBUILD_PROGRESS_FILE": str(pf)}), redirect_stdout(io.StringIO()):
            regbuild_run([self.source], out_with_pf, public_dir=self.public, no_embed=True, models=reg_fixtures.Models())

        def snapshot(base: Path):
            files = {}
            for sub in ("规范库", "build"):
                for p in sorted((base / sub).rglob("*")):
                    if p.is_file():
                        files[p.relative_to(base).as_posix()] = p.read_bytes()
            return files

        self.assertEqual(snapshot(out_plain), snapshot(out_with_pf))
        self.assertTrue(pf.is_file())


class TestWebRegBuildAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake_key = "sk-test-regbuild-0000"
        regbuild_api.reset_state()
        self.addCleanup(regbuild_api.reset_state)
        self.base_env = os.environ.copy()
        patches = (
            mock.patch.dict(os.environ, {"APP_MODE": "local", "GLM_API_KEY": self.fake_key, "DRAWING_PLAN_AI": "0", "DRAWING_EXPLAIN_AI": "0"}),
            mock.patch.object(config, "ROOT", self.root),
            mock.patch.object(store, "DB_PATH", self.root / "test.db"),
            mock.patch.object(regbuild_api, "RESTART_DELAY_S", 0.05),
            mock.patch.object(regbuild_api, "_exit_process", mock.Mock()),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        config.reload_env()
        self.addCleanup(config.reload_env)
        auth.init()
        self.client = TestClient(app, client=("127.0.0.1", 12345))
        self.addCleanup(self.client.close)

    def _wait_done(self, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self.client.get("/api/local/regbuild/status").json()
            if data["status"] != "running":
                return data
            time.sleep(0.05)
        self.fail("等待生成任务结束超时")

    def test_upload_filters_non_pdf_traversal_and_size_limit(self):
        # 纯非 PDF 被拒
        r = self.client.post("/api/local/regbuild/upload", files=[("files", ("notes.txt", b"hello", "text/plain"))])
        self.assertEqual((r.status_code, r.json()["code"]), (400, "invalid_file_type"))

        # 路径穿越 + 非法字符 + 混入非 PDF：只保留安全 .pdf，落在批次目录内
        r = self.client.post(
            "/api/local/regbuild/upload",
            files=[
                ("files", ("../../evil/a:b*c?.pdf", b"%PDF-1.4 sample", "application/pdf")),
                ("files", ("readme.md", b"# skip", "text/markdown")),
            ],
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        batch_id = body["batch_id"]
        self.assertEqual(len(body["files"]), 1)
        saved_name = body["files"][0]["name"]
        self.assertNotIn("..", saved_name)
        self.assertNotIn("/", saved_name)
        self.assertNotIn("\\", saved_name)
        self.assertTrue(saved_name.endswith(".pdf"))
        self.assertEqual(len(body["skipped"]), 1)
        batch_dir = self.root / "data" / "regulation_pdfs" / batch_id
        self.assertTrue((batch_dir / saved_name).is_file())

        # 超限（用补丁缩小上限，避免分配 200 MB）
        with mock.patch.object(regbuild_api, "MAX_PDF_BYTES", 32):
            r2 = self.client.post(
                "/api/local/regbuild/upload",
                data={"batch_id": batch_id},
                files=[("files", ("big.pdf", b"x" * 64, "application/pdf"))],
            )
            self.assertEqual((r2.status_code, r2.json()["code"]), (413, "file_too_large"))
            self.assertFalse((batch_dir / "big.pdf").exists())

    def test_start_requires_glm_key(self):
        r = self.client.post("/api/local/regbuild/upload", files=[("files", ("a.pdf", b"%PDF-1.4 ok", "application/pdf"))])
        batch_id = r.json()["batch_id"]
        with mock.patch.dict(os.environ, {"APP_MODE": "local", "GLM_API_KEY": ""}):
            config.reload_env()
            res = self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            self.assertEqual((res.status_code, res.json()["code"]), (400, "keys_missing"))

    def test_all_unrecognized_fails_with_clear_message(self):
        """上传的全部 PDF 都不在清单内或版次不对时，任务以 failed 结束并给出明确提示。"""
        public, _ = _make_public_fixture(self.root)
        wrong = reg_fixtures.pdf(self.root / "wrong.pdf", code="GB 99901-2019")
        unknown = reg_fixtures.pdf(self.root / "unknown.pdf", code="GB 88888-2020")
        up = self.client.post(
            "/api/local/regbuild/upload",
            files=[
                ("files", ("旧版规范 2019.pdf", wrong.read_bytes(), "application/pdf")),
                ("files", ("未知文件.pdf", unknown.read_bytes(), "application/pdf")),
            ],
        )
        batch_id = up.json()["batch_id"]
        script = (
            "import sys; from pathlib import Path; "
            "from retrieval.regbuild.__main__ import run; "
            "from tests.unit.test_regbuild import Models; "
            "run([Path(sys.argv[1])], Path(sys.argv[2]), public_dir=Path(sys.argv[3]), no_embed=True, models=Models())"
        )
        with mock.patch.object(
            regbuild_api,
            "_build_command",
            side_effect=lambda b, o: [sys.executable, "-c", script, str(b), str(o), str(public)],
        ):
            st = self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            self.assertEqual(st.status_code, 200)
            final = self._wait_done()

        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["error"], "没有认出清单里的规范，请检查 PDF 版次")
        self.assertEqual(len(final["identified"]), 2)
        self.assertTrue(any("版次与配方不同" in row["reason"] for row in final["identified"]))
        self.assertTrue(any("不在 13 本清单内" in row["reason"] for row in final["identified"]))
        regbuild_api._exit_process.assert_not_called()

    def test_renamed_pdf_builds_and_reports_four_grades(self):
        """任意中文含空格文件名经 HTTP 上传并启动，完成时返回识别表、缺本与四档校验计数。"""
        public, source = _make_public_fixture(self.root)
        up = self.client.post(
            "/api/local/regbuild/upload",
            files=[("files", ("我的规范 随便命名 01.pdf", source.read_bytes(), "application/pdf"))],
        )
        self.assertEqual(up.status_code, 200)
        batch_id = up.json()["batch_id"]
        script = (
            "import sys; from pathlib import Path; "
            "from retrieval.regbuild.__main__ import run; "
            "from tests.unit.test_regbuild import Models; "
            "run([Path(sys.argv[1])], Path(sys.argv[2]), public_dir=Path(sys.argv[3]), no_embed=True, models=Models())"
        )
        with mock.patch.object(
            regbuild_api,
            "_build_command",
            side_effect=lambda b, o: [sys.executable, "-c", script, str(b), str(o), str(public)],
        ):
            st = self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            self.assertEqual(st.status_code, 200)
            final = self._wait_done()

        self.assertEqual(final["status"], "done")
        self.assertEqual(final["identified"][0]["file"], "我的规范 随便命名 01.pdf")
        self.assertEqual(final["identified"][0]["status"], "matched")
        self.assertEqual(final["identified"][0]["code"], "GB 99901-2020")
        self.assertEqual([b["code"] for b in final["missing_books"]], ["GB 99902-2020"])
        self.assertEqual(len(final["books"]), 1)
        self.assertEqual(final["books"][0]["grades"], {"一致": 5, "数值一致": 0, "数值不一致": 0, "缺失": 0})
        self.assertEqual(len(final["reports"]), 2)
        self.assertTrue((self.root / "data" / "regulations" / "规范库" / "规范清单.json").is_file())

    def test_single_concurrency_cancel_and_cache_preserved(self):
        """同时只能跑一个任务；取消会终止子进程并保留 _work 缓存以便续跑。"""
        up = self.client.post("/api/local/regbuild/upload", files=[("files", ("a.pdf", b"%PDF-1.4 ok", "application/pdf"))])
        batch_id = up.json()["batch_id"]
        cache_file = self.root / "data" / "regulations" / "_work" / "GB99901-2020" / "pages" / "p001.json"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text('{"page": 1}', encoding="utf-8")

        sleeper = "import time, sys; print('[进度] 1/2 GB99901-2020 识别中', flush=True); time.sleep(30)"
        with mock.patch.object(regbuild_api, "_build_command", side_effect=lambda b, o: [sys.executable, "-c", sleeper]):
            r1 = self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            self.assertEqual(r1.status_code, 200)
            # 第二个任务与运行中上传都被 409 拒绝
            r2 = self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            self.assertEqual((r2.status_code, r2.json()["code"]), (409, "regbuild_running"))
            r_up = self.client.post("/api/local/regbuild/upload", files=[("files", ("b.pdf", b"%PDF-1.4", "application/pdf"))])
            self.assertEqual((r_up.status_code, r_up.json()["code"]), (409, "regbuild_running"))

            cancel = self.client.post("/api/local/regbuild/cancel")
            self.assertEqual(cancel.status_code, 200)
            self.assertEqual(cancel.json()["status"], "cancelled")
        self.assertTrue(cache_file.is_file())

    def test_logs_and_status_never_leak_api_key(self):
        """即便子进程输出或错误中包含 Key，状态接口与日志都不得出现完整 Key。"""
        up = self.client.post("/api/local/regbuild/upload", files=[("files", ("a.pdf", b"%PDF-1.4 ok", "application/pdf"))])
        batch_id = up.json()["batch_id"]
        leaker = (
            f"import sys; print('debug token {self.fake_key} leaked', flush=True); "
            f"print('err {self.fake_key}', file=sys.stderr, flush=True); sys.exit(1)"
        )
        with mock.patch.object(regbuild_api, "_build_command", side_effect=lambda b, o: [sys.executable, "-c", leaker]):
            self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            final = self._wait_done()

        self.assertEqual(final["status"], "failed")
        dumped = json.dumps(final, ensure_ascii=False)
        self.assertNotIn(self.fake_key, dumped)
        self.assertIn("***", dumped)

    def test_auto_restart_only_under_launcher_or_docker(self):
        """源码直跑 uvicorn 不自动退出；启动器标记 ZHUCHA_LAUNCHER=1 时生成成功后以退出码 75 退出。"""
        up = self.client.post("/api/local/regbuild/upload", files=[("files", ("a.pdf", b"%PDF-1.4 ok", "application/pdf"))])
        batch_id = up.json()["batch_id"]
        ok_stub = "print('[进度] 1/1 GB99901-2020 识别中', flush=True)"

        # 源码直跑（无启动器标记、非容器）
        with mock.patch.object(regbuild_api, "_build_command", side_effect=lambda b, o: [sys.executable, "-c", ok_stub]):
            self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            final = self._wait_done()
        self.assertEqual(final["status"], "done")
        self.assertFalse(final["can_auto_restart"])
        self.assertFalse(final["restarting"])
        time.sleep(0.15)
        regbuild_api._exit_process.assert_not_called()

        # 启动器模式（ZHUCHA_LAUNCHER=1）
        with mock.patch.dict(os.environ, {regbuild_api.LAUNCHER_ENV: "1"}), mock.patch.object(
            regbuild_api, "_build_command", side_effect=lambda b, o: [sys.executable, "-c", ok_stub]
        ):
            self.client.post("/api/local/regbuild/start", json={"batch_id": batch_id})
            final = self._wait_done()
            self.assertEqual(final["status"], "done")
            self.assertTrue(final["can_auto_restart"])
            self.assertTrue(final["restarting"])
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not regbuild_api._exit_process.called:
                time.sleep(0.02)
            regbuild_api._exit_process.assert_called_once_with(regbuild_api.RESTART_EXIT_CODE)

    def test_online_mode_routes_return_404_and_not_in_openapi(self):
        """在线模式下所有 /api/local/regbuild/* 均返回 404，且 OpenAPI 不暴露。"""
        with mock.patch.dict(os.environ, {"APP_MODE": "online"}):
            client = TestClient(app)
            self.addCleanup(client.close)
            for method, path in (
                ("post", "/api/local/regbuild/upload"),
                ("post", "/api/local/regbuild/start"),
                ("get", "/api/local/regbuild/status"),
                ("post", "/api/local/regbuild/cancel"),
            ):
                resp = getattr(client, method)(path)
                self.assertEqual((resp.status_code, resp.json()["code"]), (404, "not_local_mode"), path)
            # 在线模式启动子进程核对 OpenAPI 与路由均无 regbuild
            code = "import agent.app; paths = agent.app.app.openapi()['paths']; assert not any('/api/local/regbuild' in p for p in paths)"
            env = {**self.base_env, "APP_MODE": "online", "PYTHONUTF8": "1"}
            r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=40)
            self.assertEqual(r.returncode, 0, r.stderr)
