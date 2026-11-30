# -*- coding: utf-8 -*-
"""个人规范库（阶段一）单元测试：加工流程、与官方库比对、上传接口、后台任务、续跑、用户隔离。

全部使用替身：OCR / 表格清点（tests/unit/personal_fixtures/builder.py 的 FakeModels）与嵌入（fake_embed），
不调用任何模型接口；测试 PDF 由夹具现场生成（虚构的规范内容）。数据库与文件目录写到临时目录。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_personal.db"))
os.environ["PERSONAL_LIB_DIR"] = str(Path(_tmp) / "user_library")

import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, personal_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from retrieval.personal import extract as E
from retrieval.personal import meta as M  # noqa: E402
from retrieval.personal import pipeline  # noqa: E402
from tests.unit.personal_fixtures import builder as B  # noqa: E402


_INTERNAL_CATALOG = Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/规范清单.json"
_guards = []


def setUpModule():
    # 防护：没有被替身覆盖的模型调用一律报错（各测试再按需换成替身）
    from retrieval import clients
    _guards.extend([mock.patch.object(personal_api, "models_factory", lambda: B.ForbiddenModels()),
                    mock.patch.object(clients, "embed", B.forbidden_embed),
                    mock.patch.object(clients, "rerank", B.forbidden_embed)])
    for g in _guards:
        g.start()


def tearDownModule():
    B.drain(personal_api.manager)
    for g in _guards:
        g.stop()


def tmpdir():
    return Path(tempfile.mkdtemp(dir=_tmp))


def make(kind="text", **kw):
    p = tmpdir() / "测试.pdf"
    pages = B.pages_text(**kw)
    (B.make_pdf if kind == "text" else B.make_scanned)(p, pages)
    return p, pages


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.embed = mock.patch("retrieval.clients.embed", B.fake_embed)
        self.embed.start()

    def tearDown(self):
        self.embed.stop()

    def run_all(self, pdf, models):
        work = tmpdir() / "work"
        res = pipeline.process(pdf, work, "Pabc", "U001", "abc", models=models)
        return work, res

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_text_pdf(self):
        pdf, pages = make()
        fm = B.FakeModels(pages)
        work, res = self.run_all(pdf, fm)
        self.assertEqual(res["meta_guess"], {"name": B.NAME, "code": B.CODE, "implement_date": "2020-10-01"})
        self.assertEqual(res["relation"]["kind"], "none")
        self.assertEqual(fm.calls["ocr"], [])                                # 文字层可用：不调用 OCR
        recs = pipeline.records(work)
        cids = [r["条文号"] for r in recs.values() if r["资料类型"] == "规范条文"]
        self.assertEqual(cids, ["1.0.1", "1.0.2", "1.0.3", "2.1.1", "2.1.2", "2.1.3", "2.2.1", "2.2.2", "2.2.3"])
        # 条文说明被排除
        self.assertEqual(res["report"]["counts"]["excluded_pages"], [5, 6])
        self.assertFalse(any("说明文字不进入检索" in r["原文文字"] for r in recs.values()))
        # 记录格式：官方字段 + 来源 / 所有者 / 文件id
        r = recs["Pabc.C.2.1.1"]
        self.assertEqual((r["来源"], r["所有者"], r["文件id"]), ("个人", "U001", "abc"))
        self.assertEqual(r["源文件状态"], "时效未知")
        self.assertEqual(r["状态来源"], "用户上传，未经校对")
        # 表格条文截图，非表格文字不含表中数值；公式条文也截图
        t = recs["Pabc.C.2.1.2"]
        self.assertEqual(t["表格或公式版面"], "需结合原页")
        self.assertEqual(t["附图"], "图表/Pabc.C.2.1.2_1.png")
        self.assertTrue((work / "figures" / "图表" / "Pabc.C.2.1.2_1.png").is_file())
        figs = json.loads((work / "figures.json").read_text(encoding="utf-8"))
        self.assertNotIn("9.0", figs["Pabc.C.2.1.2"]["非表格文字"])
        self.assertEqual(figs["Pabc.C.2.1.2"]["图表"][0]["列表头"], ["房间", "面积（m²）"])
        self.assertEqual(figs["Pabc.C.2.2.1"]["版面"], "含公式")
        self.assertEqual(fm.calls["scan"], [3, 4])                           # 只清点含表格 / 公式条文所在页
        self.assertEqual(fm.calls["locate"], [4])                            # 公式条文：视觉模型定位条文区域（10/28）
        self.assertEqual((res["report"]["counts"]["figure_shots"], res["report"]["counts"]["figure_full_pages"]), (2, 0))
        self.assertEqual(res["usage"]["locate_calls"], 1)
        self.assertEqual(res["report"]["suspect_pages"], [])
        self.assertEqual([x["编号"] for x in res["report"]["toc"]], ["1", "2"])
        # 索引：与官方相同的分块格式，属性改为个人库口径，表格数值不进向量文本
        st = pipeline.reindex(work, "Pabc", "U001", "abc", res["meta_guess"], res["relation"])
        self.assertEqual(st["children"], 9)
        chunks = json.loads((work / "build" / "data" / "chunks.json").read_text(encoding="utf-8"))
        c = chunks["children"][4]["content"]
        self.assertIn("【规范】测试建筑设计规范（GB 59999-2020）", c)
        self.assertIn("【属性】时效=未知｜性质=未认定｜来源=个人上传（未经校对）｜版面=含表格", c)
        self.assertNotIn("9.0", c)
        self.assertEqual(chunks["children"][0]["status"], "未知")
        self.assertEqual(np.load(work / "build" / "data" / "child_vectors.npy").shape, (9, 1024))
        # 修改信息后重建：只有头部变了，全部子块重新嵌入；再建一次时全部复用缓存
        st2 = pipeline.reindex(work, "Pabc", "U001", "abc", {**res["meta_guess"], "name": "改名后的规范"}, res["relation"])
        self.assertEqual(st2["embedded"], 9)
        st3 = pipeline.reindex(work, "Pabc", "U001", "abc", {**res["meta_guess"], "name": "改名后的规范"}, res["relation"])
        self.assertEqual((st3["embedded"], st3["reused"]), (0, 9))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_scanned_pdf_uses_ocr(self):
        pdf, pages = make("scan")
        fm = B.FakeModels(pages)
        work, res = self.run_all(pdf, fm)
        self.assertEqual(fm.calls["ocr"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(res["clause_count"], 9)
        self.assertEqual(res["usage"]["ocr_pages"], 6)
        self.assertEqual(res["usage"]["models"][E.ocr_model()], {"calls": 6, "input_tokens": 6000, "output_tokens": 1200})
        self.assertEqual(res["report"]["counts"]["pages_ocr"], 6)
        # 重跑：每页有缓存，不再调用模型，用量不重复累计
        fm2 = B.FakeModels(pages)
        pipeline.process(pdf, work, "Pabc", "U001", "abc", models=fm2)
        self.assertEqual(fm2.calls, {"ocr": [], "scan": [], "locate": [], "plus": []})
        self.assertEqual(pipeline.extract.Usage(work / "usage.jsonl").summary()["ocr_pages"], 6)

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_ocr_markdown_table_cover(self):
        # 10/28 真实接口走查发现：qwen-vl-ocr 把条文说明封面按单格 Markdown 表格输出，条文说明混进了正文
        pdf, pages = make("scan")
        cover = "|中华人民共和国国家标准|\n|测试建筑设计规范|\n| GB 59999-2020 |\n|条文说明|"
        table = "\n".join(pages[2][:9]) + "\n|房间|面积（m²）|\n|---|---|\n|卧室| 9.0 |\n|厨房| 5.0 |\n" + "\n".join(pages[2][12:])
        work, res = self.run_all(pdf, B.FakeModels(pages, garbled={5: cover, 3: table}))
        self.assertEqual(res["report"]["counts"]["excluded_pages"], [5, 6])
        recs = pipeline.records(work)
        self.assertEqual(res["clause_count"], 9)
        self.assertNotIn("条文说明", recs["Pabc.C.2.2.3"]["原文文字"])
        self.assertIn("房间|面积（m²）\n卧室| 9.0", recs["Pabc.C.2.1.2"]["原文文字"])   # 汉字两侧去空格（同 new_docs）
        self.assertEqual(recs["Pabc.C.2.1.2"]["表格或公式版面"], "需结合原页")
        self.assertEqual(res["report"]["suspect_pages"], [])
        # OCR 页缓存的是模型原始输出：整理规则改进后读缓存会重新整理，不再调用模型
        cached = json.loads((work / "pages" / "p005.json").read_text(encoding="utf-8"))
        self.assertEqual(cached["raw"], cover)

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_suspect_pages(self):
        pages = B.pages_text(skip_clause="1.0.2")
        pages.insert(3, ["附"])                                              # 正文中几乎没有文字的页
        pdf = tmpdir() / "s.pdf"
        B.make_scanned(pdf, pages)
        garbled = {5: "\n".join(pages[4]) + "\n" + "" * 40}     # 第 5 页（正文第二页）混入大量乱码
        fm = B.FakeModels(pages, garbled=garbled)
        _, res = self.run_all(pdf, fm)
        sp = {x["page"]: x["reasons"] for x in res["report"]["suspect_pages"]}
        self.assertIn("1.0.1 之后直接是 1.0.3，中间 1 条可能漏识别", sp[3])     # 11/06 起用用户看得懂的说明
        self.assertEqual(sp[4], ["这一页文字很少（1 字），可能漏识别"])
        self.assertTrue(sp[5][0].startswith("这一页有较多乱码"))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_fallback_without_zongze(self):
        pages = B.pages_text()
        pages[2] = [x for x in pages[2] if x != "1 总则"]
        pdf = tmpdir() / "f.pdf"
        B.make_pdf(pdf, pages)
        work, res = self.run_all(pdf, B.FakeModels(pages))
        self.assertTrue(res["report"]["counts"]["fallback_start"])
        recs = list(pipeline.records(work).values())
        self.assertEqual(recs[0]["原文文字"], "1章名未识别")
        self.assertEqual(recs[1]["条文号"], "1.0.1")
        self.assertEqual(res["clause_count"], 9)
        st = pipeline.reindex(work, "Pabc", "U001", "abc", res["meta_guess"], res["relation"])
        self.assertEqual(st["children"], 9)

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_no_clauses_fails(self):
        pdf = tmpdir() / "n.pdf"
        pages = [["一份没有条文号的文件", "只有一些说明文字，长度足够作为文字层，不需要识别。"]]
        B.make_pdf(pdf, pages)
        with self.assertRaises(pipeline.ProcessError) as cm:
            self.run_all(pdf, B.FakeModels(pages))
        self.assertIn("没有识别出条文", str(cm.exception))


class TestRelation(unittest.TestCase):
    def test_code_normalization(self):
        for s in ("GB 50096-2011", "gb50096—2011", "ＧＢ ５００９６－２０１１", "GB 50096-11", "《住宅设计规范》GB50096 - 2011"):
            self.assertEqual(M.parse_code(s), ("GB", "50096", "2011"), s)
        self.assertEqual(M.parse_code("GB/T 50001-2017"), ("GB/T", "50001", "2017"))
        self.assertIsNone(M.parse_code("住宅设计规范"))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_duplicate(self):
        r = M.relation("gb 50096—2011")
        self.assertEqual(r["kind"], "duplicate")
        self.assertEqual(r["messages"], ["官方库已收录此规范，将使用已校对版本"])
        self.assertFalse(r["abolished"])

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_other_edition(self):
        r = M.relation("GB 50096-1999")
        self.assertEqual(r["kind"], "other_edition")
        self.assertEqual(r["messages"], ["官方库收录的是 2011 年版"])
        self.assertEqual(r["citation_tags"], ["你上传的文件 · 未经校对 · 时效未知", "非官方收录版本"])
        self.assertEqual(M.record_status(r), "时效未知；非官方收录版本（官方库收录的是 2011 年版）")

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_edition_suffix_gb50016(self):
        """11/05 官方库新增 D13 GB 50016-2014（2018年版）：带版次说明、写作 2018 的编号都按同一年版处理。"""
        for code in ("GB 50016-2014（2018 年版）", "GB50016-2014(2018年版)", "GB 50016-2014", "GB 50016-2018"):
            r = M.relation(code)
            self.assertEqual(r["kind"], "duplicate", code)
            self.assertEqual(r["official"]["code"], "GB 50016-2014（2018年版）")
        self.assertEqual(M.parse_code("GB 50016-2014（2018 年版）"), ("GB", "50016", "2014"))
        r = M.relation("GB 50016-2006")
        self.assertEqual((r["kind"], r["messages"]), ("other_edition", ["官方库收录的是 2014 年版"]))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_abolished(self):
        r = M.relation("GB 50340-2016")                                     # 官方清单中整本废止（D10），且同年版
        self.assertEqual((r["kind"], r["abolished"]), ("duplicate", True))
        self.assertEqual(r["messages"], ["官方库已收录此规范，将使用已校对版本", "该规范已整本废止"])
        r = M.relation("GB 50340-2003")
        self.assertEqual((r["kind"], r["abolished"]), ("other_edition", True))
        self.assertEqual(r["messages"], ["官方库收录的是 2016 年版", "该规范已整本废止"])
        self.assertEqual(M.record_status(r), "已整本废止（据官方规范清单）")
        r = M.relation("GB 50352-2019")                                      # 部分强制性条文废止 ≠ 整本废止
        self.assertEqual((r["kind"], r["abolished"]), ("duplicate", False))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_unknown(self):
        r = M.relation(B.CODE)
        self.assertEqual((r["kind"], r["abolished"], r["status_text"]), ("none", False, "时效未知"))
        self.assertEqual(r["messages"], [])
        self.assertFalse(M.relation("")["code_recognized"])


# ---------------- 接口 ----------------
def login(c):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv


def wait(c, doc_id, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/library/docs/{doc_id}").json()
        if d["status"] not in ("queued", "processing"):
            return d
        time.sleep(0.05)
    raise AssertionError("文件没有处理完成")


def upload(c, path, agree="true", name=None):
    with open(path, "rb") as f:
        return c.post("/api/library/upload", files={"file": (name or Path(path).name, f.read())}, data={"agree": agree})


class ApiBase(unittest.TestCase):
    def setUp(self):
        auth.init()
        personal_api.init()
        self.embed = mock.patch("retrieval.clients.embed", B.fake_embed)
        self.embed.start()
        self.fm = None
        self.factory = mock.patch.object(personal_api, "models_factory", lambda: self.fm)
        self.factory.start()
        self.c = TestClient(app)
        self.inv = login(self.c)

    def tearDown(self):
        B.drain(personal_api.manager)          # 本测试上传的文件处理完之后再撤销替身
        self.factory.stop()
        self.embed.stop()


class TestUploadApi(ApiBase):
    def test_requires_login(self):
        c = TestClient(app)
        for r in (c.get("/api/library/info"), c.get("/api/library/docs"), c.post("/api/library/upload"),
                  c.get("/api/library/docs/0123456789ab")):
            self.assertEqual(r.status_code, 401)

    def test_info(self):
        d = self.c.get("/api/library/info").json()
        self.assertEqual(d["agreement"], "文件仅供你本人检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。")
        self.assertEqual((d["max_docs"], d["max_mb"], d["max_pages"], d["used"]), (10, 50, 300, 0))
        self.assertEqual(d["status_labels"]["in_official"], "已收录于官方库")

    def test_validation(self):
        pdf, pages = make()
        self.fm = B.FakeModels(pages)
        r = upload(self.c, pdf, agree="")
        self.assertEqual((r.status_code, r.json()["code"]), (422, "agreement_required"))
        self.assertEqual(self.c.post("/api/library/upload", data={"agree": "true"}).json()["code"], "no_file")
        self.assertEqual(upload(self.c, pdf, name="a.docx").json()["code"], "not_pdf")
        bad = tmpdir() / "bad.pdf"
        bad.write_bytes(b"PK\x03\x04" + b"0" * 100)
        self.assertEqual(upload(self.c, bad).status_code, 415)
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_MAX_MB": "1"}):
            big = tmpdir() / "big.pdf"
            big.write_bytes(b"%PDF-1.7\n" + b"0" * (1024 * 1024 + 10))
            r = upload(self.c, big)
            self.assertEqual((r.status_code, r.json()["code"]), (413, "file_too_large"))
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_MAX_PAGES": "5"}):
            r = upload(self.c, pdf)                                          # 6 页
            self.assertEqual((r.status_code, r.json()["code"], r.json()["pages"]), (413, "too_many_pages", 6))
        user_dir = Path(os.environ["PERSONAL_LIB_DIR"]) / self.inv["uid"]
        self.assertEqual(list(user_dir.iterdir()) if user_dir.exists() else [], [])   # 被拒绝的上传不留文件
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_MAX_DOCS": "2"}):
            for _ in range(2):
                self.assertEqual(upload(self.c, pdf).status_code, 200)
            r = upload(self.c, pdf)
            self.assertEqual((r.status_code, r.json()["code"]), (429, "library_full"))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_full_flow(self):
        pdf, pages = make("scan")
        self.fm = B.FakeModels(pages)
        r = upload(self.c, pdf)
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual((d["status"], d["status_label"], d["pages"]), ("queued", "排队中", 6))
        doc_id = d["doc_id"]
        d = wait(self.c, doc_id)
        self.assertEqual((d["status"], d["status_label"]), ("pending_confirm", "待确认"))
        self.assertEqual(d["progress"], {"done": 6, "total": 6, "percent": 100})
        self.assertEqual(d["info"], {"name": B.NAME, "code": B.CODE, "implement_date": "2020-10-01"})
        self.assertEqual(d["notices"], [])
        self.assertEqual(d["clause_count"], 9)
        self.assertEqual(d["usage"]["ocr_pages"], 6)
        self.assertEqual(d["usage"]["embed_texts"], 9)
        rv = d["review"]
        self.assertEqual(rv["clause_count"], 9)
        self.assertEqual([x["编号"] for x in rv["toc"]], ["1", "2"])
        self.assertEqual(rv["suspect_pages"], [])
        self.assertIn("2.1.2", [x["clause_id"] for x in rv["preview"]])      # 预览含表格条文
        self.assertEqual(d["actions"], {"confirm": True, "edit": True, "retry": False, "view": True, "reocr": True})
        files = Path(os.environ["PERSONAL_LIB_DIR"]) / self.inv["uid"] / doc_id
        self.assertTrue((files / "source.pdf").is_file() and (files / "build" / "data" / "child_vectors.npy").is_file())
        # 条文浏览与截图
        items = self.c.get(f"/api/library/docs/{doc_id}/clauses?limit=200").json()
        self.assertEqual(items["total"], 13)
        one = self.c.get(f"/api/library/docs/{doc_id}/clauses", params={"clause_id": "2.1.2"}).json()["items"][0]
        self.assertEqual(one["layout"], "需结合原页")
        img = self.c.get(one["figures"][0])
        self.assertEqual((img.status_code, img.headers["content-type"]), (200, "image/png"))
        self.assertEqual(self.c.get(f"/api/library/docs/{doc_id}/figures/..%2Fsource.pdf").status_code, 404)
        self.assertEqual(self.c.get(f"/api/library/docs/{doc_id}/clauses", params={"clause_id": "9.9.9"}).status_code, 404)
        # 确认可用
        d = self.c.post(f"/api/library/docs/{doc_id}/confirm").json()
        self.assertEqual((d["status"], d["status_label"]), ("ready", "可用"))
        self.assertEqual([x["doc_id"] for x in personal_api.ready_docs(self.inv["uid"])], [doc_id])
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/confirm").status_code, 409)
        lst = self.c.get("/api/library/docs").json()
        self.assertEqual(([x["doc_id"] for x in lst["docs"]], lst["used"]), ([doc_id], 1))

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_confirm_requires_code(self):
        # 10/28 产品决定：编号识别不出的文件，确认前须填写规范编号（409 code_required，提示文字由接口提供）
        pages = B.pages_text(code="")
        pdf = tmpdir() / "nocode.pdf"
        B.make_pdf(pdf, pages)
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        d = wait(self.c, doc_id)
        self.assertEqual((d["status"], d["info"]["code"], d["needs_code"]), ("pending_confirm", "", True))
        self.assertFalse(d["actions"]["confirm"])
        r = self.c.post(f"/api/library/docs/{doc_id}/confirm")
        self.assertEqual((r.status_code, r.json()["code"], r.json()["detail"]), (409, "code_required", "请先填写规范编号"))
        self.assertEqual(self.c.get("/api/library/info").json()["texts"]["code_required"], "请先填写规范编号")
        self.assertEqual(self.c.patch(f"/api/library/docs/{doc_id}", json={"code": "  "}).json()["status"], "queued")
        d = wait(self.c, doc_id)
        self.assertTrue(d["needs_code"])                                     # 只填空格不算
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/confirm").status_code, 409)
        self.c.patch(f"/api/library/docs/{doc_id}", json={"code": "Q/TEST 001-2024"})
        d = wait(self.c, doc_id)
        self.assertEqual((d["needs_code"], d["actions"]["confirm"]), (False, True))
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/confirm").json()["status"], "ready")

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_duplicate_upload_stops_early(self):
        pages = B.pages_text(code="GB 50096-2011", name="住宅设计规范") + [["附加页一"], ["附加页二"], ["附加页三"]]
        pdf = tmpdir() / "dup.pdf"
        B.make_scanned(pdf, pages)
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        d = wait(self.c, doc_id)
        self.assertEqual((d["status"], d["status_label"]), ("in_official", "已收录于官方库"))
        self.assertEqual(d["notices"], ["官方库已收录此规范，将使用已校对版本"])
        self.assertEqual(self.fm.calls["ocr"], [1, 2, 3, 4, 5, 6])          # 识别出编号后不再处理其余页
        files = Path(os.environ["PERSONAL_LIB_DIR"]) / self.inv["uid"] / doc_id
        self.assertFalse((files / "build").exists())                         # 不建索引
        self.assertTrue((files / "source.pdf").exists())                     # 文件保留在列表中
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/confirm").status_code, 409)
        # 编号识别错了：用户改编号后完整处理，已识别的页不再调用 OCR
        self.fm = B.FakeModels(pages)
        r = self.c.patch(f"/api/library/docs/{doc_id}", json={"code": "GB 59999-2020"})
        self.assertEqual(r.json()["status"], "queued")
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "pending_confirm")
        self.assertEqual(self.fm.calls["ocr"], [7, 8, 9])
        self.assertEqual(d["info"]["code"], "GB 59999-2020")
        self.assertEqual(d["info_guess"]["code"], "GB 50096-2011")

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_other_edition_and_abolished_upload(self):
        pdf, pages = make(code="GB 50340-2003", name="老年人居住建筑设计标准")
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "pending_confirm")
        self.assertEqual(d["notices"], ["官方库收录的是 2016 年版", "该规范已整本废止"])
        self.assertEqual(d["relation"]["citation_tags"], ["你上传的文件 · 未经校对 · 时效未知", "非官方收录版本"])
        rec = self.c.get(f"/api/library/docs/{doc_id}/clauses", params={"clause_id": "1.0.1"}).json()["items"][0]
        self.assertTrue(rec["text"].startswith("1.0.1"))
        recs = pipeline.records(Path(os.environ["PERSONAL_LIB_DIR"]) / self.inv["uid"] / doc_id)
        self.assertEqual(next(iter(recs.values()))["源文件状态"], "已整本废止（据官方规范清单）")

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_edit_info_reindexes(self):
        pdf, pages = make()
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        wait(self.c, doc_id)
        self.assertEqual(self.c.patch(f"/api/library/docs/{doc_id}", json={"implement_date": "2020/10/01"}).json()["code"],
                         "invalid_date")
        self.assertEqual(self.c.patch(f"/api/library/docs/{doc_id}", json={"owner": "U999"}).status_code, 422)
        r = self.c.patch(f"/api/library/docs/{doc_id}", json={"name": "测试建筑设计规范（修订）"})
        self.assertEqual(r.json()["status"], "queued")
        d = wait(self.c, doc_id)
        self.assertEqual((d["status"], d["info"]["name"]), ("pending_confirm", "测试建筑设计规范（修订）"))
        files = Path(os.environ["PERSONAL_LIB_DIR"]) / self.inv["uid"] / doc_id
        chunks = json.loads((files / "build" / "data" / "chunks.json").read_text(encoding="utf-8"))
        self.assertIn("【规范】测试建筑设计规范（修订）（GB 59999-2020）", chunks["children"][0]["content"])
        # 可用的文件修改信息后回到"可用"
        self.c.post(f"/api/library/docs/{doc_id}/confirm")
        self.c.patch(f"/api/library/docs/{doc_id}", json={"implement_date": "2021-01-01"})
        self.assertEqual(wait(self.c, doc_id)["status"], "ready")
        # 改成官方已收录的编号：不建索引
        d = self.c.patch(f"/api/library/docs/{doc_id}", json={"code": "GB 55038-2025"}).json()
        self.assertEqual((d["status"], d["notices"]), ("in_official", ["官方库已收录此规范，将使用已校对版本"]))
        self.assertFalse((files / "build").exists())
        self.assertEqual(personal_api.ready_docs(self.inv["uid"]), [])


class TestReocrApi(ApiBase):
    """重新识别这一页（11/06）：识别失败的页可单页重新识别，完成后回到原状态；每文件有上限；可用的文件重识别后仍可用。"""

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_reocr_flow(self):
        pages = B.pages_text()
        pdf = tmpdir() / "扫描.pdf"
        B.make_scanned(pdf, pages)
        self.fm = B.FakeModels(pages, garbled={4: "\n".join(f"{400 + i},{100 + i},23,793,90" for i in range(12))},
                               plus={4: ""})                               # 第 4 页输出坐标，自动补识别也失败
        d = wait(self.c, upload(self.c, pdf).json()["doc_id"])
        doc_id = d["doc_id"]
        rv = d["review"]
        sp = {x["page"]: x for x in rv["suspect_pages"]}
        self.assertEqual(sp[4]["kinds"][0], "ocr_failed")
        self.assertEqual(sp[4]["reasons"][0], "这一页没有识别出文字（模型输出的是坐标）")
        self.assertNotIn("2.2.1", [r["clause_id"] for r in self.c.get(f"/api/library/docs/{doc_id}/clauses?limit=200").json()["items"]])
        self.assertEqual((rv["reocr"]["used"], rv["reocr"]["limit"]), (0, 10))
        self.assertTrue(d["actions"]["reocr"])
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/pages/99/reocr").status_code, 422)
        self.fm.plus = {}                                                    # 这次补识别模型识别正确
        r = self.c.post(f"/api/library/docs/{doc_id}/pages/4/reocr")
        self.assertEqual(r.status_code, 200)
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "pending_confirm")
        self.assertNotIn(4, [x["page"] for x in d["review"]["suspect_pages"]])
        self.assertIn("2.2.1", [r["clause_id"] for r in self.c.get(f"/api/library/docs/{doc_id}/clauses?limit=200").json()["items"]])
        h = d["review"]["reocr"]["history"][-1]
        self.assertEqual((h["page"], h["adopted"], h["reasons"][0]), (4, True, "这一页没有识别出文字（模型输出的是坐标）"))
        # 确认后（可用）重识别：完成后仍是可用
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/confirm").json()["status"], "ready")
        self.c.post(f"/api/library/docs/{doc_id}/pages/3/reocr")
        self.assertEqual(wait(self.c, doc_id)["status"], "ready")
        # 上限
        with mock.patch.dict(os.environ, {"PERSONAL_LIB_REOCR_LIMIT": "2"}):
            r = self.c.post(f"/api/library/docs/{doc_id}/pages/3/reocr")
            self.assertEqual((r.status_code, r.json()["code"]), (429, "reocr_limit"))
            self.assertFalse(self.c.get(f"/api/library/docs/{doc_id}").json()["actions"]["reocr"])


class TestResume(ApiBase):
    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_interrupted_then_retry(self):
        pdf, pages = make("scan")
        self.fm = B.FakeModels(pages, fail_at=4)                             # 第 4 页时模型接口失败
        doc_id = upload(self.c, pdf).json()["doc_id"]
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "failed")
        self.assertIn("可稍后重试", d["error"])
        self.assertEqual(d["actions"]["retry"], True)
        self.fm = B.FakeModels(pages)
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/retry").json()["status"], "queued")
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "pending_confirm")
        self.assertEqual(self.fm.calls["ocr"], [4, 5, 6])                    # 前 3 页已缓存
        self.assertEqual(d["usage"]["ocr_pages"], 6)
        self.assertEqual(self.c.post(f"/api/library/docs/{doc_id}/retry").status_code, 409)

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_restart_resumes(self):
        pdf, pages = make("scan")
        self.fm = B.FakeModels(pages, fail_at=3)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        wait(self.c, doc_id)
        # 模拟服务在处理中途重启：库里状态停在"处理中"
        with store._lock, store._conn() as c:
            c.execute("UPDATE personal_docs SET status='processing', stage='识别文字' WHERE doc_id=?", (doc_id,))
        personal_api.init()
        self.assertEqual(self.c.get(f"/api/library/docs/{doc_id}").json()["status"], "queued")
        self.fm = B.FakeModels(pages)
        self.assertGreaterEqual(personal_api.resume(), 1)
        d = wait(self.c, doc_id)
        self.assertEqual(d["status"], "pending_confirm")
        self.assertEqual(self.fm.calls["ocr"], [3, 4, 5, 6])

    def test_repeated_interruptions_fail(self):
        pdf, pages = make()
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        wait(self.c, doc_id)
        with store._lock, store._conn() as c:
            c.execute("UPDATE personal_docs SET status='queued', attempts=? WHERE doc_id=?", (personal_api.MAX_ATTEMPTS, doc_id))
        personal_api.run_job(doc_id)
        d = self.c.get(f"/api/library/docs/{doc_id}").json()
        self.assertEqual((d["status"], d["error"]), ("failed", "处理多次中断，请重试或重新上传"))


class TestIsolation(ApiBase):
    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_other_user_sees_nothing(self):
        pdf, pages = make()
        self.fm = B.FakeModels(pages)
        doc_id = upload(self.c, pdf).json()["doc_id"]
        d = wait(self.c, doc_id)
        fig = self.c.get(f"/api/library/docs/{doc_id}/clauses", params={"clause_id": "2.1.2"}).json()["items"][0]["figures"][0]
        b = TestClient(app)
        inv_b = login(b)
        self.assertNotEqual(inv_b["uid"], self.inv["uid"])
        self.assertEqual(b.get("/api/library/docs").json()["docs"], [])
        self.assertEqual(b.get("/api/library/info").json()["used"], 0)
        for r in (b.get(f"/api/library/docs/{doc_id}"), b.get(f"/api/library/docs/{doc_id}/clauses"),
                  b.get(fig), b.patch(f"/api/library/docs/{doc_id}", json={"name": "x"}),
                  b.post(f"/api/library/docs/{doc_id}/confirm"), b.post(f"/api/library/docs/{doc_id}/retry")):
            self.assertEqual((r.status_code, r.json()["code"]), (404, "doc_not_found"))
        self.assertIsNone(personal_api._doc(doc_id, inv_b["uid"]))
        self.assertIsNone(personal_api._doc(doc_id, ""))
        self.assertEqual(personal_api.ready_docs(""), [])
        # A 的文件不受 B 的操作影响
        self.assertEqual(self.c.get(f"/api/library/docs/{doc_id}").json()["info"], d["info"])


if __name__ == "__main__":
    unittest.main()


class TestRelinkScript(unittest.TestCase):
    """scripts/personal_relink.py：官方库新增规范后，已上传的同版文件改为"已收录于官方库"、旧索引作废（11/05）。"""

    def insert(self, doc_id, code, status, rel_kind):
        with store._lock, store._conn() as c:
            personal_api.ensure_schema(c)
            c.execute("INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, size, pages, status, stage, created_at,"
                      " meta_json, relation_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (doc_id, "U091", "X", "f.pdf", 1, 1, status, "", time.time(),
                       json.dumps({"name": "建筑设计防火规范", "code": code, "implement_date": ""}, ensure_ascii=False),
                       json.dumps({"kind": rel_kind}, ensure_ascii=False)))
        work = personal_api.doc_dir("U091", doc_id)
        for name in ("lib", "build"):
            (work / name).mkdir(parents=True, exist_ok=True)
        return work

    @unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
    def test_relink(self):
        import importlib
        relink = importlib.import_module("scripts.personal_relink")
        w1 = self.insert("a1b2c3d4e501", "GB 50016-2014（2018 年版）", "ready", "none")       # 入库前上传的同版文件
        w2 = self.insert("a1b2c3d4e502", "GB 50016-2006", "ready", "none")                     # 其他年版
        self.insert("a1b2c3d4e503", "GB 50096-2011", "in_official", "duplicate")               # 关系不变
        self.insert("a1b2c3d4e504", "GB 50016-2014", "processing", "none")                     # 处理中：跳过
        out = relink.main(apply=False)
        self.assertEqual([x["doc_id"] for x in out["改为已收录于官方库"]], ["a1b2c3d4e501"])
        self.assertEqual([x["doc_id"] for x in out["其他变化（排队重建索引）"]], ["a1b2c3d4e502"])
        self.assertTrue((w1 / "lib").exists())                                             # 只统计不修改
        self.assertEqual(personal_api._row("a1b2c3d4e501")["status"], "ready")
        relink.main(apply=True)
        r1, r2 = personal_api._row("a1b2c3d4e501"), personal_api._row("a1b2c3d4e502")
        self.assertEqual(r1["status"], "in_official")
        self.assertEqual(json.loads(r1["relation_json"])["kind"], "duplicate")
        self.assertFalse((w1 / "lib").exists() or (w1 / "build").exists())                # 旧索引作废
        self.assertEqual((r2["status"], r2["job"], r2["return_status"]), ("queued", "reindex", "ready"))
        self.assertEqual(json.loads(r2["relation_json"])["kind"], "other_edition")
        self.assertTrue((w2 / "lib").exists())
        self.assertEqual(personal_api._row("a1b2c3d4e504")["status"], "processing")
        with store._lock, store._conn() as c:                                              # 不影响其他测试的排队任务
            c.execute("UPDATE personal_docs SET deleted=1 WHERE doc_id LIKE 'a1b2c3d4e5%'")
