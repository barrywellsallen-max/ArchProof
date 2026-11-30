# -*- coding: utf-8 -*-
"""阶段 6 任务 ①单元测试：规范时效监测全链路（全部离线，读取 real/ 真实网页样本与结构变化合成样本）。

覆盖：
1. 真实网页抓取与两段式解析：栏目页 unitbuild.js 取接口地址与 7 个参数、去掉加载器后常量兜底、列表接口翻页 paramJson、li.date 解析；
2. 真实 9 份详情页（信息公开版式 + 2018 普通文章版式）解析：标题、发布时间（非 PubDate）、发布单位、正文、附件（含无扩展名 fileName）；
3. 编码：Content-Type: text/html（无 charset）原始字节按 UTF-8 正确解码中文；
4. 规范编号识别（GB / GB/T / JGJ / JGJ/T / CJJ，全角、无空格/中间空格、多种连字符、版次后缀、GB 与 GB/T 互通、J 备案号兼容、条款号 5.1.3A 不误认）；
5. 变化类型与清单比对（S9/S10：同编号同年份新版不算变化、部分废止、局部修订、无编号废止公告进待确认提示看附件、英文版/职业技能标准无关）；
6. 去重（S11：同去空白标题 + 同发布日期 + 不同网址只记一条）；
7. 失败分类（network / http / parse：无加载器且兜底失败、接口 success!=true / 缺 data.html、缺 li.date、缺正文）；
8. 后台接口、状态流转（pending -> ignored / checking -> written，409 bad_status）、权限（401 / 403）、429 too_frequent、概览连续失败 >= 2 次提示；
9. 没有 checking 公告时 /api/standards、/api/chat、/api/chat/stream、turns 写库与调度输入逐字节不变；
10. 有 checking 公告时 /api/standards 与回答末尾固定写法 + reg_notices[].text（在线 / 本地）、turns 恢复；
11. 本地单用户模式：直接 checking、dismiss（在线 404 not_available）、本地清单年份或状态变化自动消失；
12. scripts/reg_watch.py --once --dry-run [--replay real/]。
"""
import copy
import html as html_lib
import io
import json
import os
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import requests
from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import auth, core, glm, memory, project, reg_watch, store, tools
from agent.app import app
from retrieval.library import get_library
from scripts import reg_watch as reg_watch_cli
from tests.unit.test_admin import admin_client, fresh_db

SAMPLES_DIR = Path(__file__).with_name("reg_watch_samples")
REAL_DIR = SAMPLES_DIR / "real"
MOHURD_BASE = "https://www.mohurd.gov.cn"
REAL_COL_URL = reg_watch.DEFAULT_SOURCE_URL
BASE_URL = "https://www.mohurd.gov.cn/gongkai/fdzdgknr/bzgg/"


def _read_sample(name: str) -> str:
    return (SAMPLES_DIR / name).read_text(encoding="utf-8")


def _read_real(name: str) -> str:
    return (REAL_DIR / name).read_bytes().decode("utf-8")


def _load_real_manifest() -> dict[str, dict]:
    out = {}
    for ln in (REAL_DIR / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            rec = json.loads(ln)
            out[rec["url"]] = rec
    return out


def _wrap_column_html(api_path: str = "/api-gateway/jpaas-publish-server/front/page/build/unit",
                      query_data: dict | None = None) -> str:
    qd = query_data or {
        "parseType": "bulidstatic",
        "webId": "testweb",
        "tplSetId": "testtpl",
        "pageType": "column",
        "tagId": "栏目-list",
        "editType": "null",
        "pageId": "testpage",
    }
    qd_str = json.dumps(qd, ensure_ascii=False).replace('"', "'")
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>标准公告</title></head><body>"
        f'<script id="loader1" src="/cms_files/default/script/AuthorizedRead/unitbuild.js?v=1" '
        f'url="{api_path}" queryData="{qd_str}"></script></body></html>'
    )


def _wrap_list_api(items: list[tuple[str, str, str]], *, success: bool = True) -> str:
    lis = "".join(
        f'<li class="date"><a class="fl" href="{html_lib.escape(u)}" title="{html_lib.escape(t)}">{html_lib.escape(t)}</a>'
        f'<span class="date-info">{html_lib.escape(d)}</span></li>'
        for u, t, d in items
    )
    return json.dumps({"success": success, "code": "200", "data": {"html": f'<div id="栏目-list"><ul>{lis}</ul></div>'}}, ensure_ascii=False)


def _wrap_detail_html(title: str, pub_time: str, body_html: str, *, publisher: str = "住房和城乡建设部",
                      attachments: list[tuple[str, str]] | None = None, ordinary_style: bool = False) -> str:
    meta_box = "" if ordinary_style else (
        '<div class="centralInfo-box"><div class="info-list"><ul>'
        f'<li><span class="title">发文单位：</span><p class="text">{html_lib.escape(publisher)}</p></li>'
        '<li><span class="title">文　　号：</span><p class="text">中华人民共和国住房和城乡建设部公告2026年第1号</p></li>'
        '</ul></div></div>'
    )
    dl = ""
    if attachments:
        lis = "".join(f'<li><a href="{html_lib.escape(u)}">{html_lib.escape(n)}</a></li>' for n, u in attachments)
        dl = f'<div class="editorContent-download"><ul>{lis}</ul></div>'
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f'<meta name="ArticleTitle" content="带 空 格 {html_lib.escape(title)}">'
        '<meta name="PubDate" content="2099-01-01 00:00">'
        "</head><body><div class='centralFile-wrapper'>"
        f"{meta_box}"
        '<div class="editorContent-box">'
        f'<div class="content-title"><h3 class="title-text"><p>{html_lib.escape(title)}</p></h3></div>'
        f'<div class="editorContent-info"><span class="info">发布时间：{html_lib.escape(pub_time)}</span></div>'
        f'<div class="editor-content">{body_html}</div>'
        f"{dl}</div></div></body></html>"
    )


def _sample_fetcher(pages_override=None):
    """基于住建部真实两段式接口结构的离线样本替身，供状态流转/权限/字节一致等端到端单测使用。"""
    params = {
        "parseType": "bulidstatic",
        "webId": "testweb",
        "tplSetId": "testtpl",
        "pageType": "column",
        "tagId": "栏目-list",
        "editType": "null",
        "pageId": "testpage",
    }
    api_base = MOHURD_BASE + "/api-gateway/jpaas-publish-server/front/page/build/unit"
    p1_url = reg_watch.build_list_api_url(api_base, params, page_no=1)
    p2_url = reg_watch.build_list_api_url(api_base, params, page_no=2)

    t_new = "住房城乡建设部关于发布国家标准《无障碍设计规范》的公告"
    t_rev = "住房城乡建设部关于发布国家标准《建筑设计防火规范》局部修订的公告"
    t_unrel = "住房城乡建设部关于发布行业标准《严寒和寒冷地区居住建筑节能设计标准》的公告"
    t_abol = "住房城乡建设部关于废止《住宅设计规范》等工程建设标准的公告"
    t_amb = "住房城乡建设部办公厅关于《城乡历史文化保护利用项目规范》勘误的通知"

    mapping = {
        BASE_URL + "index.html": _wrap_column_html(api_path="/api-gateway/jpaas-publish-server/front/page/build/unit", query_data=params),
        p1_url: _wrap_list_api([
            ("detail_new.html", t_new, "2026-11-18"),
            ("detail_revision.html", t_rev, "2026-11-19"),
            ("detail_unrelated.html", t_unrel, "2026-11-15"),
        ]),
        p2_url: _wrap_list_api([
            ("detail_abolish.html", t_abol, "2026-11-10"),
            ("detail_ambiguous.html", t_amb, "2026-11-08"),
        ]),
        BASE_URL + "detail_new.html": _wrap_detail_html(
            t_new, "2026-11-18 10:00:00",
            "<p>现批准《无障碍设计规范》为国家标准，编号为GB 50763-2025，自2027年3月1日起实施。其中，第3.1.2条为强制性条文，必须严格执行。原国家标准《无障碍设计规范》（GB 50763-2012）同时废止。</p>",
            attachments=[("《无障碍设计规范》文本（GB 50763-2025）.pdf", "/files/GB50763-2025.pdf")],
        ),
        BASE_URL + "detail_revision.html": _wrap_detail_html(
            t_rev, "2026-11-19 09:00:00",
            "<p>现批准国家标准《建筑设计防火规范》ＧＢ　５００１６—２０１４（2018年版）局部修订的条文，自2027年1月1日起实施。</p>",
            attachments=[("局部修订条文.pdf", "/files/GB50016-revision.pdf")],
        ),
        BASE_URL + "detail_unrelated.html": _wrap_detail_html(
            t_unrel, "2026-11-15 08:30:00",
            "<p>现批准《严寒和寒冷地区居住建筑节能设计标准》为行业标准，编号为JGJ 26-2018，自2026年12月1日起实施。原行业标准CJJ 1-2008及GB/T 50353-2013相关内容按规定执行。</p>",
        ),
        BASE_URL + "detail_abolish.html": _wrap_detail_html(
            t_abol, "2026-11-10 14:00:00",
            "<p>经组织复审，现决定废止国家标准《住宅设计规范》（GB 50096－2011），自2026年12月1日起执行。</p>",
        ),
        BASE_URL + "detail_ambiguous.html": _wrap_detail_html(
            t_amb, "2026-11-08 16:00:00",
            "<p>国家标准《城乡历史文化保护利用项目规范》（GB 55035-2023）第4.2.1条印刷文字有误，现予以勘误说明。</p>",
            publisher="住房和城乡建设部办公厅",
        ),
    }
    if pages_override:
        mapping.update(pages_override)

    def _fetch(url: str) -> str:
        if url not in mapping:
            raise reg_watch.FetchHTTPError(404, url)
        return mapping[url]

    return _fetch


def _qa_result(code="GB 50763-2012", name="无障碍设计规范", cid="3.1.2"):
    return {
        "status": "ok",
        "answer_mode": "FULL",
        "route": "DIRECT_RETRIEVAL",
        "answer": f"【简要回答】\n\n1. 无障碍通道应符合规定。 [c1]\n\n【规范依据】\n\n[c1] 《{name}》（{code}）第 {cid} 条",
        "citations": [{
            "citation_id": "c1",
            "standard_code": code,
            "standard_name": name,
            "clause_id": cid,
            "quote": "无障碍通道应符合规定。",
            "used": True,
            "tier": "official",
            "figures": [],
            "related_appendices": [],
        }],
        "deprecation_notices": [],
        "outline": [],
        "folded_groups": [],
        "folded_items": [],
        "clarification": {},
        "trace": {"tokens": 10, "stages_ms": {}},
    }


def _tool_msg(name, args):
    return {
        "content": "",
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }],
    }


def _login_user(username="u_rw_test"):
    c = TestClient(app)
    auth.create_user(username, "valid-pass-123", secq="设计院？", secq_answer="华东院")
    r = c.post("/api/auth/login", json={"username": username, "password": "valid-pass-123"})
    assert r.status_code == 200, r.text
    return c


class TestRealSamplesParsing(unittest.TestCase):
    def test_column_loader_extraction_and_constant_fallback(self):
        col_html = _read_real("list_bzgg_p1.html")
        info = reg_watch.extract_list_api(col_html, base_url=REAL_COL_URL)
        self.assertFalse(info["used_fallback"])
        self.assertEqual(info["api_url"], "https://www.mohurd.gov.cn/api-gateway/jpaas-publish-server/front/page/build/unit")
        self.assertEqual(set(info["params"].keys()), {"parseType", "webId", "tplSetId", "pageType", "tagId", "editType", "pageId"})
        self.assertEqual(info["params"]["tagId"], "栏目-list")
        self.assertEqual(info["params"]["pageId"], "Y53uSscFTKvrbHxaF9Cvp")

        # 去掉加载器脚本 → 走 11/26 实测常量兜底
        stripped = re.sub(r"<script[^>]*unitbuild\.js[^>]*>.*?</script>", "", col_html, flags=re.S | re.I)
        fb = reg_watch.extract_list_api(stripped, base_url=REAL_COL_URL)
        self.assertTrue(fb["used_fallback"])
        self.assertEqual(fb["api_url"], info["api_url"])
        self.assertEqual(fb["params"], info["params"])

    def test_list_api_pages_and_param_json(self):
        col_info = reg_watch.extract_list_api(_read_real("list_bzgg_p1.html"), base_url=REAL_COL_URL)
        u1 = reg_watch.build_list_api_url(col_info["api_url"], col_info["params"], page_no=1)
        u2 = reg_watch.build_list_api_url(col_info["api_url"], col_info["params"], page_no=2)
        self.assertNotIn("paramJson", u1)
        self.assertIn("paramJson=%7B%22pageNo%22%3A2%2C%22pageSize%22%3A%2220%22%7D", u2)

        manifest = _load_real_manifest()
        self.assertIn(u1, manifest)
        self.assertIn(u2, manifest)

        p1 = reg_watch.parse_list_api_response(_read_real("list_api_bzgg_p1.json"), base_url=REAL_COL_URL)
        p2 = reg_watch.parse_list_api_response(_read_real("list_api_bzgg_p2.json"), base_url=REAL_COL_URL)
        for page in (p1, p2):
            self.assertEqual(len(page["items"]), 20)
            for it in page["items"]:
                self.assertTrue(it["title"])
                self.assertTrue(it["url"].startswith("https://www.mohurd.gov.cn/"))
                self.assertRegex(it["published_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_all_9_real_detail_pages(self):
        expected = [
            ("detail_A_1.html", "2026-11-03", "住房城乡建设部", "GB/T50179-2026", 1),
            ("detail_A_2.html", "2025-12-31", "住房城乡建设部", "GB/T51048-2025", 1),
            ("detail_B_1.html", "2025-07-24", "住房城乡建设部", "GB/T50720-2011", 1),
            ("detail_B_2.html", "2026-08-07", "住房城乡建设部", "GB50333-2013", 1),
            ("detail_C_F_72x.html", "2026-01-30", "住房城乡建设部", "72项现行标准", 1),
            ("detail_D_B_GB50016.html", "2018-05-09", "住房和城乡建设部", "GB50016-2014", 1),  # 2018 普通文章页版式，无元数据表
            ("detail_D_GB55038.html", "2025-03-31", "住房城乡建设部", "GB 55038-2025", 1),
            ("detail_E_1.html", "2026-09-23", "住房城乡建设部", "JGJ/T450-2018", 1),
            ("detail_G_1.html", "2026-02-12", "住房城乡建设部", "GB50705-2012", 1),
        ]
        for fname, exp_date, exp_pub, body_token, att_count in expected:
            with self.subTest(file=fname):
                d = reg_watch.parse_detail_page(_read_real(fname), url=MOHURD_BASE + "/gongkai/zc/wjk/art/x.html")
                self.assertTrue(d["title"])
                self.assertNotIn("  ", d["title"])
                # 确认发布时间不是页面重建时间 meta PubDate (2026-11-25)
                self.assertEqual(d["published_date"], exp_date)
                self.assertEqual(d["publisher"], exp_pub)
                self.assertIn(body_token, d["body"])
                self.assertEqual(len(d["attachments"]), att_count)
                for att in d["attachments"]:
                    self.assertTrue(att["name"])
                    self.assertTrue(att["url"].startswith("https://www.mohurd.gov.cn/api-gateway/"))

        # 附件链接文字为空时从 fileName 参数兜底取值
        d_noname = reg_watch.parse_detail_page(
            '<h3 class="title-text">标题</h3><div class="editor-content"><p>正文内容</p></div>'
            '<div class="editorContent-download"><a href="/api-gateway/download?fileUrl=x&fileName=%E6%B5%8B%E8%AF%95%E9%99%84%E4%BB%B6.pdf"></a></div>',
            url=MOHURD_BASE + "/a.html",
        )
        self.assertEqual(d_noname["attachments"], [{"name": "测试附件.pdf", "url": MOHURD_BASE + "/api-gateway/download?fileUrl=x&fileName=%E6%B5%8B%E8%AF%95%E9%99%84%E4%BB%B6.pdf"}])

    def test_utf8_decoding_without_charset_header(self):
        raw_bytes = (REAL_DIR / "detail_A_1.html").read_bytes()
        resp = requests.Response()
        resp.status_code = 200
        resp.headers["Content-Type"] = "text/html"  # 不带 charset，requests 默认给 ISO-8859-1
        resp.encoding = requests.utils.get_encoding_from_headers(resp.headers)
        resp._content = raw_bytes
        self.assertEqual(resp.encoding, "ISO-8859-1")

        reg_watch._last_req_at = 0.0
        with mock.patch("agent.reg_watch.requests.get", return_value=resp):
            txt = reg_watch.default_fetcher("https://www.mohurd.gov.cn/gongkai/zc/wjk/art/2026/art_a1.html")
        self.assertIn("河流流量测验标准", txt)
        self.assertIn("住房城乡建设部", txt)


class TestCodeRecognitionAndClassification(unittest.TestCase):
    def test_extract_codes_variants_and_clause_exclusion(self):
        samples = [
            ("批准GB 50016-2014发布", "GB 50016-2014", "GB50016", "2014"),
            ("参照GB/T 50353-2013执行", "GB/T 50353-2013", "GB/T50353", "2013"),
            ("编号为GB/T50179-2026，原GB50179-2015废止", "GB/T 50179-2026", "GB/T50179", "2026"),
            ("强制性规范GB 55037-2022", "GB 55037-2022", "GB55037", "2022"),
            ("行业标准JGJ450-2018改号为JGJ/T450-2018", "JGJ/T 450-2018", "JGJ/T450", "2018"),
            ("城市道路CJJ 1—2008及CJJ/T 15－2011", "CJJ 1-2008", "CJJ1", "2008"),
            ("全角ＧＢ　５００１６—２０１４（2018年版）", "GB 50016-2014（2018年版）", "GB50016", "2014"),
            ("全角ＪＧＪ／Ｔ　２６－２０１８", "JGJ/T 26-2018", "JGJ/T26", "2018"),
            ("双破折号GB 50096——2011", "GB 50096-2011", "GB50096", "2011"),
            ("现批准行业标准《…》（JGJ/T 450-2018，备案号J 2543—2025）", "JGJ/T 450-2018", "JGJ/T450", "2018"),
        ]
        for text, expected_code, expected_num, expected_year in samples:
            hits = reg_watch.extract_codes(text)
            self.assertTrue(hits, text)
            self.assertTrue(
                any(h["code"] == expected_code and h["num"] == expected_num and h["year"] == expected_year for h in hits),
                (text, hits),
            )
        # 条款号 5.1.3A、5.4.4（1、2）与备案号 J 2543—2025 不被误认成标准编号
        self.assertEqual(reg_watch.extract_codes("第5.1.3A、5.4.4（1、2、3、4）、5.4.4B条（款）及备案号J 2543—2025"), [])

        # 真实样本：GB/T50179-2026 与 GB50179-2015、JGJ/T450-2018 与 JGJ450-2018、GB50720-2011 与 GB/T50720-2011 同号互通
        d_a1 = reg_watch.parse_detail_page(_read_real("detail_A_1.html"))
        h_a1 = reg_watch.extract_codes(d_a1["body"])
        self.assertEqual({h["base_num"] for h in h_a1}, {"GB50179"})
        self.assertEqual({h["code"] for h in h_a1}, {"GB/T 50179-2026", "GB 50179-2015"})

        d_e1 = reg_watch.parse_detail_page(_read_real("detail_E_1.html"))
        h_e1 = reg_watch.extract_codes(d_e1["body"])
        self.assertEqual({h["base_num"] for h in h_e1}, {"JGJ450"})
        self.assertEqual({h["code"] for h in h_e1}, {"JGJ 450-2018", "JGJ/T 450-2018"})

        d_b1 = reg_watch.parse_detail_page(_read_real("detail_B_1.html"))
        h_b1 = reg_watch.extract_codes(d_b1["body"])
        self.assertEqual({h["base_num"] for h in h_b1}, {"GB50720"})
        self.assertEqual({h["code"] for h in h_b1}, {"GB 50720-2011", "GB/T 50720-2011"})

        # detail_C_F_72x 正文一个编号都没有
        d_72 = reg_watch.parse_detail_page(_read_real("detail_C_F_72x.html"))
        self.assertEqual(reg_watch.extract_codes(d_72["title"] + "\n" + d_72["body"]), [])

    def test_real_samples_against_13_catalog(self):
        lib = get_library()
        # 1) detail_D_GB55038：GB 55038-2025 同编号同年份不算变化；GB 50096-2011 记"部分废止"
        d_55038 = reg_watch.parse_detail_page(_read_real("detail_D_GB55038.html"))
        a_55038 = reg_watch.analyze_notice(d_55038["title"], d_55038["body"], lib=lib)
        self.assertTrue(a_55038["related"])
        self.assertEqual(a_55038["change_type"], "新版")
        self.assertEqual(len(a_55038["affected"]), 1)
        self.assertEqual(a_55038["affected"][0]["code"], "GB 50096-2011")
        self.assertEqual(a_55038["affected"][0]["relation"], "部分废止")
        self.assertIn("qa_enabled", a_55038["affected"][0])
        self.assertTrue(all(set(("code", "text", "where")).issubset(m.keys()) and len(m["text"]) <= 60 for m in a_55038["match"]))

        # 2) detail_D_B_GB50016：局部修订、与 GB 50016 有关，条款号 5.1.3A 不被认成编号
        d_50016 = reg_watch.parse_detail_page(_read_real("detail_D_B_GB50016.html"))
        a_50016 = reg_watch.analyze_notice(d_50016["title"], d_50016["body"], lib=lib)
        self.assertTrue(a_50016["related"])
        self.assertEqual(a_50016["change_type"], "局部修订")
        self.assertEqual(a_50016["codes"], ["GB 50016-2014"])
        self.assertEqual(a_50016["affected"][0]["code"], "GB 50016-2014（2018年版）")
        self.assertEqual(a_50016["affected"][0]["relation"], "局部修订")

        # 3) detail_C_F_72x：废止公告正文没有编号 → related=True（进待确认）、affected 为空、匹配依据提示看附件
        d_72 = reg_watch.parse_detail_page(_read_real("detail_C_F_72x.html"))
        a_72 = reg_watch.analyze_notice(d_72["title"], d_72["body"], lib=lib)
        self.assertTrue(a_72["related"])
        self.assertEqual(a_72["change_type"], "废止")
        self.assertEqual(a_72["affected"], [])
        self.assertEqual(a_72["match"], [{"code": "", "text": "正文没有列出编号，目录在附件里，请打开附件核对", "where": "正文"}])

        # 4) detail_E_1（JGJ 行业标准）、detail_A_1（河流流量测验标准）、detail_G_1（英文版）→ 无关
        for fn in ("detail_E_1.html", "detail_A_1.html", "detail_G_1.html"):
            d = reg_watch.parse_detail_page(_read_real(fn))
            a = reg_watch.analyze_notice(d["title"], d["body"], lib=lib)
            self.assertFalse(a["related"], fn)
            self.assertEqual(a["affected"], [], fn)
        self.assertEqual(reg_watch.classify_change_type(reg_watch.parse_detail_page(_read_real("detail_G_1.html"))["title"]), "无关")
        # 即使英文版公告正文提到清单内编号，也判无关
        a_en_cat = reg_watch.analyze_notice("关于发布国家标准《住宅项目规范》英文版的公告", "GB 55038-2025", lib=lib)
        self.assertEqual(a_en_cat["change_type"], "无关")
        self.assertFalse(a_en_cat["related"])

        # 5) 替身清单含 GB 50720-2011 时，detail_B_1（GB50720-2011 → GB/T50720-2011）能命中
        fake_lib = mock.Mock(catalog=[{"规范编号": "GB 50720-2011", "规范名称": "建设工程施工现场消防安全技术规范", "状态": "现行有效", "是否参与问答检索": True}], replacement={})
        d_b1 = reg_watch.parse_detail_page(_read_real("detail_B_1.html"))
        a_b1 = reg_watch.analyze_notice(d_b1["title"], d_b1["body"], lib=fake_lib)
        self.assertTrue(a_b1["related"])
        self.assertEqual(a_b1["affected"][0]["code"], "GB 50720-2011")

    def test_change_types_and_catalog_match(self):
        self.assertEqual(reg_watch.classify_change_type("关于发布国家标准《无障碍设计规范》的公告", ""), "新版")
        self.assertEqual(reg_watch.classify_change_type("关于发布《建筑设计防火规范》局部修订的公告", ""), "局部修订")
        self.assertEqual(reg_watch.classify_change_type("关于废止《住宅设计规范》的公告", ""), "废止")
        self.assertEqual(reg_watch.classify_change_type("关于发布行业标准《机械清扫工职业技能标准》的公告", ""), "无关")
        self.assertEqual(reg_watch.classify_change_type("关于《城乡历史文化保护利用项目规范》勘误的通知", "第4.2.1条印刷有误"), "待人工判断")

        lib = get_library()
        # 同编号更新年份 → 新版替代
        a_new = reg_watch.analyze_notice(
            "关于发布国家标准《无障碍设计规范》的公告",
            "编号为GB 50763-2025，原标准GB 50763-2012同时废止。",
            lib=lib,
        )
        self.assertTrue(a_new["related"])
        self.assertEqual(a_new["change_type"], "新版")
        self.assertEqual(a_new["affected"][0]["code"], "GB 50763-2012")
        self.assertEqual(a_new["affected"][0]["relation"], "新版")
        self.assertTrue(any(m["relation"] == "新版替代" for m in a_new["match"]))

        # 同编号同年份局部修订
        a_rev = reg_watch.analyze_notice(
            "关于发布国家标准《建筑设计防火规范》局部修订的公告",
            "现批准ＧＢ　５００１６—２０１４（2018年版）局部修订条文。",
            lib=lib,
        )
        self.assertTrue(a_rev["related"])
        self.assertEqual(a_rev["change_type"], "局部修订")
        self.assertEqual(a_rev["affected"][0]["code"], "GB 50016-2014（2018年版）")
        self.assertEqual(a_rev["match"][0]["relation"], "局部修订")
        self.assertTrue(a_rev["affected"][0]["replaced_by"])

        # 文号命中：where="文号"，text <= 60 字
        a_doc = reg_watch.analyze_notice(
            "关于规范勘误的通知",
            "相关勘误见正文说明。",
            lib=lib,
            doc_num="建标〔2026〕GB 55035-2023号",
        )
        self.assertTrue(a_doc["related"])
        self.assertEqual(a_doc["match"][0]["where"], "文号")
        self.assertLessEqual(len(a_doc["match"][0]["text"]), 60)


class TestParserAndFetcher(unittest.TestCase):
    def test_parse_errors_for_broken_and_changed_structures(self):
        # 合成结构变化页（非 li.date / 无加载器）均抛 ParseError
        with self.assertRaises(reg_watch.ParseError):
            reg_watch.parse_list_page(_read_sample("synthetic_broken_list.html"), base_url=BASE_URL)
        with self.assertRaises(reg_watch.ParseError):
            reg_watch.parse_list_page(_read_sample("synthetic_list_page1.html"), base_url=BASE_URL)  # 没有 li.date
        with self.assertRaises(reg_watch.ParseError):
            reg_watch.parse_list_api_response('{"success": false, "data": {"html": ""}}', base_url=BASE_URL)
        with self.assertRaises(reg_watch.ParseError):
            reg_watch.parse_list_api_response('{"success": true, "data": {"html": "<div>无条目</div>"}}', base_url=BASE_URL)
        with self.assertRaises(reg_watch.ParseError):
            reg_watch.parse_detail_page(_read_sample("synthetic_broken_detail.html"), url=BASE_URL + "x.html")

    def test_fetcher_user_agent_and_interval(self):
        self.assertEqual(reg_watch.USER_AGENT, "jianzhu-agent-reg-watch/1.0")
        sleeps = []
        reg_watch._last_req_at = 0.0
        fake_resp = mock.Mock(status_code=200, text="<html>ok</html>", encoding="utf-8")
        with mock.patch("agent.reg_watch.requests.get", return_value=fake_resp) as mget, \
                mock.patch("agent.reg_watch.time.monotonic", side_effect=[100.0, 100.1, 100.2, 102.3]):
            reg_watch.default_fetcher("https://example.invalid/1", sleep_fn=sleeps.append)
            reg_watch.default_fetcher("https://example.invalid/2", sleep_fn=sleeps.append)
        self.assertEqual(mget.call_args_list[0][1]["headers"]["User-Agent"], reg_watch.USER_AGENT)
        self.assertTrue(sleeps and sleeps[0] >= 1.8)


class TestCrawlRunsAndAdminApi(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_dedup_by_title_whitespace_and_date(self):
        api_base = MOHURD_BASE + "/api-gateway/jpaas-publish-server/front/page/build/unit"
        params = {"parseType": "bulidstatic", "webId": "w", "tplSetId": "t", "pageType": "column", "tagId": "栏目-list", "editType": "null", "pageId": "p"}
        p1_url = reg_watch.build_list_api_url(api_base, params, page_no=1)
        t1 = "住房城乡建设部关于发布国家标准《无障碍设计规范》的公告"
        t2 = "住房城乡建设部 关于发布国家标准 《无障碍设计规范》 的公告"  # 仅空白不同
        mapping = {
            BASE_URL + "index.html": _wrap_column_html(query_data=params),
            p1_url: _wrap_list_api([
                ("/gongkai/zc/wjk/art/2026/art_aaa.html", t1, "2026-11-18"),
                ("/gongkai/fdzdgknr/bzgg/art_bbb.html", t2, "2026-11-18"),
            ]),
            MOHURD_BASE + "/gongkai/zc/wjk/art/2026/art_aaa.html": _wrap_detail_html(
                t1, "2026-11-18 10:00:00", "<p>编号为GB 50763-2025。</p>"
            ),
            MOHURD_BASE + "/gongkai/fdzdgknr/bzgg/art_bbb.html": _wrap_detail_html(
                t2, "2026-11-18 10:00:00", "<p>编号为GB 50763-2025。</p>"
            ),
        }
        res = reg_watch.run_once(trigger="schedule", fetcher=lambda u: mapping[u], url=BASE_URL + "index.html", pages=1)
        self.assertTrue(res["ok"])
        self.assertEqual(res["new_count"], 1)
        self.assertEqual(len(reg_watch.list_notices("all")), 1)

    def test_column_fallback_succeeds_and_notes_in_message(self):
        api_base = MOHURD_BASE + reg_watch.FALLBACK_API_PATH
        p1_url = reg_watch.build_list_api_url(api_base, reg_watch.FALLBACK_API_PARAMS, page_no=1)
        col_no_loader = "<!doctype html><html><body><div>无加载器</div></body></html>"
        mapping = {
            REAL_COL_URL: col_no_loader,
            p1_url: _wrap_list_api([("/gongkai/zc/wjk/art/2026/art_1.html", "住房城乡建设部关于发布国家标准《河流流量测验标准》的公告", "2026-11-03")]),
            MOHURD_BASE + "/gongkai/zc/wjk/art/2026/art_1.html": _wrap_detail_html(
                "住房城乡建设部关于发布国家标准《河流流量测验标准》的公告", "2026-11-03 14:17:21", "<p>编号为GB/T50179-2026。</p>"
            ),
        }
        res = reg_watch.run_once(trigger="schedule", fetcher=lambda u: mapping[u], url=REAL_COL_URL, pages=1)
        self.assertTrue(res["ok"])
        self.assertIn("兜底", res["message"])

    def test_crawl_dedup_failures_and_overview_alert(self):
        # 1) 首次抓取（2 页：5 条公告，4 条与清单相关，1 条无关）
        r1 = reg_watch.run_once(trigger="schedule", fetcher=_sample_fetcher(), url=BASE_URL + "index.html", pages=2)
        self.assertTrue(r1["ok"])
        self.assertEqual((r1["new_count"], r1["related_count"]), (5, 4))

        # 2) 重复抓取同一组网页不重复生成
        r2 = reg_watch.run_once(trigger="schedule", fetcher=_sample_fetcher(), url=BASE_URL + "index.html", pages=2)
        self.assertTrue(r2["ok"])
        self.assertEqual((r2["new_count"], r2["related_count"]), (0, 0))

        # 3) 失败分类：network / http / parse，连续失败 >= 2 次才在概览出现 reg_watch_alert
        c = admin_client()
        self.assertNotIn("reg_watch_alert", c.get("/api/admin/overview").json())

        def net_fail(_u):
            raise requests.Timeout("timed out")

        r_net = reg_watch.run_once(trigger="schedule", fetcher=net_fail, url=BASE_URL + "index.html")
        self.assertEqual((r_net["ok"], r_net["error_kind"]), (False, "network"))
        self.assertNotIn("reg_watch_alert", c.get("/api/admin/overview").json())
        self.assertEqual(c.get("/api/admin/reg-watch").json()["consecutive_failures"], 1)

        def http_fail(u):
            raise reg_watch.FetchHTTPError(503, u)

        r_http = reg_watch.run_once(trigger="schedule", fetcher=http_fail, url=BASE_URL + "index.html")
        self.assertEqual((r_http["ok"], r_http["error_kind"]), (False, "http"))
        ov = c.get("/api/admin/overview").json()
        self.assertIn("reg_watch_alert", ov)
        self.assertEqual(ov["reg_watch_alert"]["consecutive_failures"], 2)
        self.assertIn("503", ov["reg_watch_alert"]["last_error"])

        # 无加载器且常量兜底也失败 → parse
        r_parse = reg_watch.run_once(
            trigger="schedule",
            fetcher=_sample_fetcher({BASE_URL + "index.html": _read_sample("synthetic_broken_list.html")}),
            url=BASE_URL + "index.html",
        )
        self.assertEqual((r_parse["ok"], r_parse["error_kind"]), (False, "parse"))
        self.assertEqual(c.get("/api/admin/overview").json()["reg_watch_alert"]["consecutive_failures"], 3)

        # 成功一次后报警清除
        r_ok = reg_watch.run_once(trigger="schedule", fetcher=_sample_fetcher(), url=BASE_URL + "index.html", pages=1)
        self.assertTrue(r_ok["ok"])
        self.assertNotIn("reg_watch_alert", c.get("/api/admin/overview").json())
        self.assertEqual(c.get("/api/admin/reg-watch").json()["consecutive_failures"], 0)

    def test_admin_permissions_rate_limit_and_status_transitions(self):
        anon = TestClient(app)
        self.assertEqual(anon.get("/api/admin/reg-watch").status_code, 401)
        self.assertEqual(anon.get("/api/admin/reg-notices").status_code, 401)
        user_c = _login_user("u_non_admin")
        self.assertEqual(user_c.get("/api/admin/reg-watch").status_code, 401)
        self.assertEqual(user_c.post("/api/admin/reg-watch/run").status_code, 401)
        self.assertEqual(user_c.post("/api/admin/reg-notices/1/confirm").status_code, 401)

        adm = admin_client("adm_rw")
        with mock.patch.dict(os.environ, {"ADMIN_ALLOWED_IPS": "1.2.3.4"}):
            self.assertEqual(adm.get("/api/admin/reg-watch", headers={"X-Real-IP": "9.9.9.9"}).status_code, 403)

        with mock.patch("agent.reg_watch.default_fetcher", side_effect=_sample_fetcher()), \
                mock.patch("agent.reg_watch.source_url", return_value=BASE_URL + "index.html"):
            r_run = adm.post("/api/admin/reg-watch/run")
        self.assertEqual(r_run.status_code, 200, r_run.text)
        self.assertTrue(r_run.json()["ok"])
        self.assertEqual(r_run.json()["run"]["new_count"], 5)

        r_429 = adm.post("/api/admin/reg-watch/run")
        self.assertEqual((r_429.status_code, r_429.json()["code"]), (429, "too_frequent"))

        pend = adm.get("/api/admin/reg-notices?status=pending").json()["notices"]
        self.assertEqual(len(pend), 4)
        all_list = adm.get("/api/admin/reg-notices?status=all").json()["notices"]
        self.assertEqual(len(all_list), 5)
        self.assertEqual(adm.get("/api/admin/reg-notices?status=done").json()["notices"], [])

        nid_new = next(n["id"] for n in pend if "无障碍设计规范" in n["title"])
        nid_amb = next(n["id"] for n in pend if "勘误" in n["title"])
        self.assertEqual(next(n["change_type"] for n in pend if n["id"] == nid_amb), "待人工判断")

        r_bad = adm.post(f"/api/admin/reg-notices/{nid_new}/written")
        self.assertEqual((r_bad.status_code, r_bad.json()["code"]), (409, "bad_status"))

        r_conf = adm.post(f"/api/admin/reg-notices/{nid_new}/confirm")
        self.assertEqual(r_conf.status_code, 200)
        n_conf = r_conf.json()["notice"]
        self.assertEqual((n_conf["status"], n_conf["status_by"]), ("checking", "adm_rw"))
        self.assertIsNotNone(n_conf["status_at"])

        self.assertEqual(adm.post(f"/api/admin/reg-notices/{nid_new}/confirm").status_code, 409)
        self.assertEqual(adm.post(f"/api/admin/reg-notices/{nid_new}/ignore").status_code, 409)

        r_ign = adm.post(f"/api/admin/reg-notices/{nid_amb}/ignore")
        self.assertEqual((r_ign.status_code, r_ign.json()["notice"]["status"]), (200, "ignored"))

        r_wr = adm.post(f"/api/admin/reg-notices/{nid_new}/written")
        self.assertEqual((r_wr.status_code, r_wr.json()["notice"]["status"]), (200, "written"))

        self.assertEqual(adm.post("/api/admin/reg-notices/999999/confirm").status_code, 404)
        self.assertEqual(len(adm.get("/api/admin/reg-notices?status=done").json()["notices"]), 2)


class TestUserStandardsAndAnswerByteIdentical(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def _baseline_standards(self):
        out = []
        for c in get_library().catalog:
            dep = c.get("废止信息") or {}
            whole = c["状态"] == "已废止" or dep.get("范围") == "整本"
            partial = None if whole or not dep else {
                "by": dep.get("被哪本规范废止", ""),
                "since": dep.get("自何日起", ""),
                "count": dep.get("废止条款数", 0),
            }
            out.append({
                "code": c["规范编号"],
                "name": c["规范名称"],
                "status": c["状态"],
                "effective_date": c.get("实施日期", ""),
                "whole_abolished": whole,
                "qa_enabled": bool(c.get("是否参与问答检索", True)),
                "partial_deprecation": partial,
            })
        return {"count": len(out), "standards": out}

    def _run_chat_and_stream(self, client, sid_prefix):
        glm_inputs = []

        def fake_glm(messages, **kw):
            glm_inputs.append(copy.deepcopy(messages))
            return _tool_msg("regulation_qa", {"question": "无障碍通道有什么要求？"}), {"total_tokens": 5}, 1

        with mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(glm, "chat", side_effect=fake_glm), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa_result()):
            r_chat = client.post("/api/chat", json={"session_id": f"{sid_prefix}-chat", "message": "无障碍通道有什么要求？"})
            self.assertEqual(r_chat.status_code, 200, r_chat.text)
            r_stream = client.post("/api/chat/stream", json={"session_id": f"{sid_prefix}-stream", "message": "无障碍通道有什么要求？"})
            self.assertEqual(r_stream.status_code, 200, r_stream.text)
        stream_result = None
        for blk in r_stream.text.strip().split("\n\n"):
            if blk.startswith("event: result\n"):
                stream_result = json.loads(blk.split("\ndata: ", 1)[1])
        turns_chat = client.get(f"/api/session/{sid_prefix}-chat/turns").json()["turns"]
        with store._lock, store._conn() as conn:
            row = dict(conn.execute("SELECT answer, result_json, full_json FROM turns WHERE session_id=?", (f"{sid_prefix}-chat",)).fetchone())
        return {
            "glm_inputs": glm_inputs,
            "chat": {k: v for k, v in r_chat.json().items() if k != "timings"},
            "stream_result": {k: v for k, v in stream_result.items() if k != "timings"},
            "turns_api": [{k: v for k, v in t.items() if k != "created_at"} for t in turns_chat],
            "db_answer": row["answer"],
            "db_result_json": row["result_json"],
        }

    def test_byte_identical_when_no_checking_and_prompts_when_checking(self):
        user_c = _login_user("u_byte_check")
        # 1) 从未抓取过：/api/standards 与完整问答逐字节一致
        r_std0 = user_c.get("/api/standards")
        self.assertEqual(r_std0.status_code, 200)
        self.assertEqual(r_std0.text, json.dumps(self._baseline_standards(), ensure_ascii=False, separators=(",", ":")))
        snap_never = self._run_chat_and_stream(user_c, "never")

        # 2) 抓取过但没有 checking：问答逐字节不变，/api/standards 仅顶层多 last_checked_at
        run_res = reg_watch.run_once(trigger="schedule", fetcher=_sample_fetcher(), url=BASE_URL + "index.html", pages=2)
        self.assertTrue(run_res["ok"])
        adm = admin_client("adm_byte")
        pend = adm.get("/api/admin/reg-notices?status=pending").json()["notices"]
        nid_new = next(n["id"] for n in pend if "无障碍设计规范" in n["title"])
        nid_amb = next(n["id"] for n in pend if "勘误" in n["title"])
        adm.post(f"/api/admin/reg-notices/{nid_amb}/ignore")

        std_no_chk = user_c.get("/api/standards").json()
        self.assertIn("last_checked_at", std_no_chk)
        self.assertFalse(any("notice" in s for s in std_no_chk["standards"]))

        snap_no_chk = self._run_chat_and_stream(user_c, "nochk")
        self.assertEqual(snap_no_chk["glm_inputs"], snap_never["glm_inputs"])
        self.assertEqual(snap_no_chk["db_answer"], snap_never["db_answer"])
        self.assertEqual(snap_no_chk["db_result_json"], snap_never["db_result_json"])
        self.assertNotIn("reg_notices", snap_no_chk["chat"])
        self.assertNotIn("reg_notices", snap_no_chk["stream_result"])
        for k in ("answer", "answer_mode", "citations", "structured", "route"):
            self.assertEqual(snap_no_chk["chat"][k], snap_never["chat"][k])
            self.assertEqual(snap_no_chk["stream_result"][k], snap_never["stream_result"][k])

        # 3) 在线模式：在后台确认（checking）后，/api/standards 与回答末尾附固定提示，reg_notices[].text 与正文末尾一致
        adm.post(f"/api/admin/reg-notices/{nid_new}/confirm")
        std_chk = user_c.get("/api/standards").json()
        hit = next(s for s in std_chk["standards"] if s["code"] == "GB 50763-2012")
        self.assertEqual(hit["notice"], {
            "id": nid_new,
            "change_type": "新版",
            "title": "住房城乡建设部关于发布国家标准《无障碍设计规范》的公告",
            "published_date": "2026-11-18",
            "source_url": BASE_URL + "detail_new.html",
        })
        self.assertFalse(any("notice" in s for s in std_chk["standards"] if s["code"] != "GB 50763-2012"))

        snap_chk = self._run_chat_and_stream(user_c, "chk")
        self.assertEqual(snap_chk["glm_inputs"], snap_never["glm_inputs"])
        expected_text = (
            "《无障碍设计规范》（GB 50763-2012）2026-11-18有新的官方公告（新版），"
            "系统正在核对，本回答仍按当前收录的条文。"
        )
        expected_line = f"{expected_text}公告原文：{BASE_URL}detail_new.html"
        expected_notices = [{
            "code": "GB 50763-2012",
            "name": "无障碍设计规范",
            "change_type": "新版",
            "published_date": "2026-11-18",
            "source_url": BASE_URL + "detail_new.html",
            "text": expected_text,
        }]
        self.assertTrue(snap_chk["chat"]["answer"].endswith(expected_line))
        self.assertEqual(snap_chk["chat"]["reg_notices"], expected_notices)
        self.assertEqual(snap_chk["stream_result"]["reg_notices"], expected_notices)
        self.assertTrue(snap_chk["stream_result"]["answer"].endswith(expected_line))
        self.assertEqual(snap_chk["turns_api"][0]["result"]["reg_notices"], expected_notices)
        self.assertTrue(snap_chk["db_answer"].endswith(expected_line))
        self.assertEqual(json.loads(snap_chk["db_result_json"])["reg_notices"], expected_notices)

        r_dis = user_c.post(f"/api/reg-notices/{nid_new}/dismiss")
        self.assertEqual((r_dis.status_code, r_dis.json()["code"]), (404, "not_available"))

        adm.post(f"/api/admin/reg-notices/{nid_new}/written")
        self.assertFalse(any("notice" in s for s in user_c.get("/api/standards").json()["standards"]))
        snap_after = self._run_chat_and_stream(user_c, "written")
        self.assertEqual(snap_after["db_answer"], snap_never["db_answer"])
        self.assertNotIn("reg_notices", snap_after["chat"])


class TestLocalModeRegWatch(unittest.TestCase):
    def setUp(self):
        fresh_db(self)
        p_mode = mock.patch.dict(os.environ, {"APP_MODE": "local"})
        p_mode.start()
        self.addCleanup(p_mode.stop)
        auth.init()
        self.c = TestClient(app, client=("127.0.0.1", 12345))

    def test_local_direct_checking_dismiss_and_auto_disappear(self):
        r = reg_watch.run_once(trigger="schedule", fetcher=_sample_fetcher(), url=BASE_URL + "index.html", pages=1)
        self.assertTrue(r["ok"])
        checking = reg_watch.active_checking_notices()
        self.assertEqual(len(checking), 2)

        with mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "无障碍"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=_qa_result()):
            ans = core.chat("local-s1", "无障碍", invite_code="LOCAL")
        expected_text = (
            "《无障碍设计规范》（GB 50763-2012）2026-11-18有新的官方公告（新版），"
            "请核对后用新版 PDF 重新生成规范库，本回答仍按当前收录的条文。"
        )
        expected_line = f"{expected_text}公告原文：{BASE_URL}detail_new.html"
        self.assertTrue(ans["answer"].endswith(expected_line))
        self.assertEqual(ans["reg_notices"][0]["text"], expected_text)

        fake_lib_new_year = mock.Mock(catalog=[
            {**c, "规范编号": "GB 50763-2025"} if c["规范编号"] == "GB 50763-2012" else c
            for c in get_library().catalog
        ])
        with mock.patch("agent.reg_watch.get_library", return_value=fake_lib_new_year), \
                mock.patch("agent.app.get_library", return_value=fake_lib_new_year):
            std_new_year = self.c.get("/api/standards").json()
            s_acc = next(s for s in std_new_year["standards"] if s["code"] == "GB 50763-2025")
            self.assertNotIn("notice", s_acc)

        fake_lib_abolished = mock.Mock(catalog=[
            {**c, "状态": "已废止"} if c["规范编号"] == "GB 50763-2012" else c
            for c in get_library().catalog
        ])
        with mock.patch("agent.reg_watch.get_library", return_value=fake_lib_abolished), \
                mock.patch("agent.app.get_library", return_value=fake_lib_abolished):
            std_ab = self.c.get("/api/standards").json()
            s_acc = next(s for s in std_ab["standards"] if s["code"] == "GB 50763-2012")
            self.assertNotIn("notice", s_acc)

        nid = next(n["id"] for n in checking if "无障碍设计规范" in n["title"])
        r_dis = self.c.post(f"/api/reg-notices/{nid}/dismiss")
        self.assertEqual((r_dis.status_code, r_dis.json()["status"]), (200, "written"))
        std_after = self.c.get("/api/standards").json()
        s_acc = next(s for s in std_after["standards"] if s["code"] == "GB 50763-2012")
        self.assertNotIn("notice", s_acc)
        self.assertEqual(self.c.post(f"/api/reg-notices/{nid}/dismiss").status_code, 409)
        self.assertEqual(self.c.post("/api/reg-notices/999999/dismiss").status_code, 404)


class TestRegWatchCliAndScheduler(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def test_cli_dry_run_once_and_offline_replay(self):
        with mock.patch("agent.reg_watch.default_fetcher", side_effect=_sample_fetcher()), \
                mock.patch("agent.reg_watch.source_url", return_value=BASE_URL + "index.html"):
            rc_dry = reg_watch_cli.main(["--once", "--dry-run"])
            self.assertEqual(rc_dry, 0)
            self.assertFalse(reg_watch.has_any_runs())
            self.assertEqual(reg_watch.list_notices("all"), [])

            rc_real = reg_watch_cli.main(["--once"])
            self.assertEqual(rc_real, 0)
            self.assertTrue(reg_watch.has_any_runs())
            self.assertEqual(len(reg_watch.list_notices("all")), 5)

        # --replay 离线回放真实样本目录，不联网、不写库
        fresh_db(self)
        buf = io.StringIO()
        with mock.patch("agent.reg_watch.requests.get", side_effect=AssertionError("回放禁止联网")), \
                redirect_stdout(buf):
            rc_rep = reg_watch_cli.main(["--once", "--dry-run", "--replay", str(REAL_DIR)])
        out = buf.getvalue()
        self.assertEqual(rc_rep, 0)
        self.assertFalse(reg_watch.has_any_runs())
        self.assertIn("住宅项目规范", out)
        self.assertIn("GB 50096-2011[部分废止]", out)

    def test_is_due_logic(self):
        self.assertTrue(reg_watch.is_due(now=100000.0))
        reg_watch._record_run(100000.0, 100001.0, False, "network", "err", 0, 0, "schedule")
        self.assertFalse(reg_watch.is_due(now=100100.0))
        self.assertTrue(reg_watch.is_due(now=100000.0 + reg_watch.FAILURE_RETRY_COOLDOWN_S + 10))
        reg_watch._record_run(200000.0, 200001.0, True, "", "ok", 0, 0, "schedule")
        self.assertFalse(reg_watch.is_due(now=200001.0 + 3 * 86400))
        self.assertTrue(reg_watch.is_due(now=200001.0 + 7 * 86400 + 1))


if __name__ == "__main__":
    unittest.main()
