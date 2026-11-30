# -*- coding: utf-8 -*-
"""个人规范库（阶段二）单元测试：检索范围、官方 + 个人合并检索、证据判定 v4、引用层级与提示、条文直查、
删除与历史标注、管理后台统计与内容隐藏、用户隔离、官方库回归（与 main 分支生成的基准逐字段对照）。

全部使用替身：路由、证据判定、嵌入、重排序与 OCR（tests/unit/personal_fixtures/），不调用模型接口。
"""
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_personal_qa.db"))
os.environ["PERSONAL_LIB_DIR"] = str(Path(_tmp) / "user_library")

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin_stats, auth, core, glm, personal_api, project, store, structured, tools  # noqa: E402
from agent.app import app  # noqa: E402
from retrieval import clients, config  # noqa: E402
from retrieval.clause_tools import get_clause, search_clauses  # noqa: E402
from retrieval.library import get_library, official_library  # noqa: E402
from retrieval.personal import pipeline as ppl  # noqa: E402
from retrieval.personal import search as psearch  # noqa: E402
from retrieval.qa import llm, pipeline, router, summary  # noqa: E402
from retrieval.qa.pipeline import regulation_qa  # noqa: E402
from tests.unit.personal_fixtures import builder as B  # noqa: E402
from tests.unit.personal_fixtures import official_scenario as S  # noqa: E402

_guards = []


def setUpModule():
    global _saved_config
    _saved_config = (config.EMBED_PROVIDER, config.RERANK_PROVIDER, config.LLM_PROVIDER, config.VECTOR_CANDIDATES, pipeline._retriever)
    # 此组是百炼上线前的逐字段基准，显式复现旧模型与候选数。
    config.set_providers("qwen", "qwen", "qwen")
    config.set_candidates(6)
    pipeline._retriever = None
    # 防护：没有被替身覆盖的模型调用一律报错（各测试再按需换成替身）
    _guards.extend([mock.patch.object(personal_api, "models_factory", lambda: B.ForbiddenModels()),
                    mock.patch.object(clients, "embed", B.forbidden_embed),
                    mock.patch.object(clients, "rerank", B.forbidden_embed),
                    mock.patch.object(llm, "chat", B.forbidden_embed)])
    for g in _guards:
        g.start()


def tearDownModule():
    B.drain(personal_api.manager)
    for g in _guards:
        g.stop()
    config.set_providers(*_saved_config[:3])
    config.set_candidates(_saved_config[3])
    pipeline._retriever = _saved_config[4]


GOLDEN_PATH = Path(__file__).parent / "personal_fixtures" / "official_golden.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text(encoding="utf-8")) if GOLDEN_PATH.is_file() else {}
QUESTION = "楼梯梯段净宽最小是多少"


def personal_pages(code=B.CODE, name=B.NAME):
    """与官方库冲突的个人库内容：楼梯梯段净宽 1.00 m（官方住宅规范为 1.10 m）。"""
    pages = B.pages_text(code=code, name=name)
    pages[3] = [x.replace("测试建筑的楼梯梯段净宽不应小于1.10m", "住宅楼梯梯段净宽不应小于1.00m") for x in pages[3]]
    return pages


def build_doc(owner="U001", code=B.CODE, name=B.NAME, doc_id=None):
    """直接用加工流程建一份个人库文件（不经接口），返回 (doc_id, 目录)。"""
    doc_id = doc_id or os.urandom(6).hex()
    work = Path(os.environ["PERSONAL_LIB_DIR"]) / owner / doc_id
    pdf = Path(tempfile.mkdtemp(dir=_tmp)) / "p.pdf"
    pages = personal_pages(code, name)
    B.make_pdf(pdf, pages)
    with mock.patch.object(clients, "embed", B.fake_embed):
        res = ppl.process(pdf, work, "P" + doc_id, owner, doc_id, models=B.FakeModels(pages))
        ppl.reindex(work, "P" + doc_id, owner, doc_id, res["meta_guess"], res["relation"])
    return doc_id, work


def mixed_judge(calls):
    """证据判定替身：第一条官方证据、第一条个人证据各形成一个要点；记录使用的系统提示词。"""
    def chat(system, user, schema, name, **kw):
        calls.append(system)
        ev = json.loads(user.split("候选条文（本次唯一Evidence）：", 1)[1].strip())["evidence"]
        off = [e for e in ev if "来源=个人上传" not in e["attributes"]]
        per = [e for e in ev if "来源=个人上传" in e["attributes"]]
        per = [e for e in per if "梯段净宽" in e["quote"]] or per            # 个人库中与问题直接相关的条文（与官方冲突）
        items = []
        if off:
            items.append({"item_id": "a1", "text": "官方库规范对该项另有规定", "evidence_ids": [off[0]["evidence_id"]]})
        if per:
            items.append({"item_id": f"a{len(items) + 1}", "text": "你上传的规范规定住宅楼梯梯段净宽不应小于1.00m",
                          "evidence_ids": [per[0]["evidence_id"]]})
        out = {"answer_mode": "FULL", "coverage_ratio": 1, "supported_aspects": ["梯段净宽"], "missing_aspects": [],
               "judge_reason": "替身", "final_answer": "由下游汇总节点生成。", "answer_items": items}
        return json.dumps(out, ensure_ascii=False), {"total_tokens": 0}
    return chat


class Stubs:
    """路由、嵌入、重排序替身（与官方回归场景相同）+ 可替换的证据判定替身。"""

    def __init__(self, judge=None):
        self.calls = []
        self.patches = [mock.patch.object(clients, "embed", S.fake_embed), mock.patch.object(clients, "rerank", S.fake_rerank),
                        mock.patch.object(router, "route", S.fake_route), mock.patch.object(pipeline, "_log"),
                        mock.patch.object(llm, "chat", judge or mixed_judge(self.calls))]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.patches:
            p.stop()


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/data/chunks.json").is_file(), "公开仓库不含规范全文与真实索引")
class TestOfficialRegression(unittest.TestCase):
    """检索范围为仅官方、用户没有可用文件或不传范围时，结果与个人库上线前（main 分支基准）完全相同。"""

    @classmethod
    def setUpClass(cls):
        cls.doc_id, cls.work = build_doc()

    def test_golden_without_scope(self):
        self.assertEqual(S.run(lambda q: regulation_qa(q)), GOLDEN)

    def test_golden_official_scope_with_docs(self):
        scope = psearch.Scope("U001", [(self.doc_id, self.work)], "official")
        with mock.patch.object(psearch, "merged_search", side_effect=AssertionError("仅官方时不应调用合并检索")):
            self.assertEqual(S.run(lambda q: regulation_qa(q, personal=scope)), GOLDEN)

    def test_golden_no_docs(self):
        scope = psearch.Scope("U001", [], None)
        self.assertEqual(scope.scope, "official")
        self.assertFalse(scope.active)
        self.assertEqual(S.run(lambda q: regulation_qa(q, personal=scope)), GOLDEN)

    def test_judge_prompt_unchanged_for_official(self):
        calls = []
        with Stubs(mixed_judge(calls)):
            regulation_qa(QUESTION)
        self.assertNotIn("来源层级", calls[0])
        self.assertEqual(calls[0], (Path(pipeline.__file__).parent / "prompts" / "judge_system_v3.txt").read_text(encoding="utf-8"))


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/data/chunks.json").is_file(), "公开仓库不含规范全文与真实索引")
class TestMergedQa(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc_id, cls.work = build_doc()

    def scope(self, s="all", owner="U001"):
        return psearch.Scope(owner, [(self.doc_id, self.work)], s)

    def test_all_scope_lists_both_and_marks_personal(self):
        with Stubs() as st:
            res = regulation_qa(QUESTION, personal=self.scope("all"))
        self.assertIn("来源层级", st.calls[0])                                # 证据中有个人库条文：提示词 v4
        self.assertEqual(res["answer_mode"], "FULL")
        tiers = {c["citation_id"]: c["tier"] for c in res["citations"]}
        self.assertEqual(sorted(tiers.values()), ["official", "personal"])
        pc = next(c for c in res["citations"] if c["tier"] == "personal")
        oc = next(c for c in res["citations"] if c["tier"] == "official")
        self.assertEqual(pc["audit"], "passed")                                # 引用校对对个人库同样生效
        self.assertEqual((pc["doc_id"], pc["standard_code"]), (self.doc_id, B.CODE))
        self.assertEqual(pc["tier_labels"], ["你上传的文件 · 未经校对 · 时效未知"])
        self.assertEqual((oc["doc_id"], oc["tier_labels"]), ("", []))
        lines = [x for x in res["answer"].split("\n\n") if re.match(r"^\d+\. ", x)]
        self.assertEqual(len(lines), 2)                                       # 冲突时两条都列出
        personal_line = next(x for x in lines if "1.00m" in x)
        official_line = next(x for x in lines if "官方库规范" in x)
        self.assertTrue(personal_line.endswith("（依据为你上传的文件，未经校对，请核对原文）"))
        self.assertNotIn("你上传的文件", official_line)
        self.assertRegex(res["answer"], re.escape(f"[{pc['citation_id']}]《{B.NAME}》{B.CODE}，条文 {pc['clause_id']}（你上传的文件 · 未经校对 · 时效未知）"))
        self.assertIn(f"原文定位：P{self.doc_id}.C.{pc['clause_id']}", res["answer"])
        self.assertEqual(res["trace"]["personal_scope"], {"scope": "all", "personal_docs": 1})
        self.assertIs(get_library(), official_library())                      # 用完后恢复为官方库
        st_ = structured.parse_qa(res["answer"])
        self.assertEqual([p["personal_note"] for p in st_["points"]].count("依据为你上传的文件，未经校对，请核对原文"), 1)

    def test_personal_scope_only_personal(self):
        with Stubs():
            res = regulation_qa(QUESTION, personal=self.scope("personal"))
        self.assertTrue(res["citations"])
        self.assertEqual({c["tier"] for c in res["citations"]}, {"personal"})

    def test_owner_filter_in_data_layer(self):
        self.assertIsNone(psearch.load_index(self.doc_id, self.work, "U999"))  # 规范清单里的所有者不符：不加载
        self.assertIsNone(psearch.load_index(self.doc_id, self.work, ""))
        scope = self.scope("all", owner="U999")
        self.assertEqual(scope.indexes, [])
        self.assertFalse(scope.active)
        with Stubs():
            res = regulation_qa(QUESTION, personal=scope)
        self.assertEqual({c.get("tier") for c in res["citations"]}, {"official"})

    def test_get_clause_scope(self):
        r = get_clause(B.CODE, "2.2.2", personal=self.scope("all"))           # 编号只在个人库中存在
        self.assertEqual((r["status"], r["tier"], r["doc_id"]), ("找到", "personal", self.doc_id))
        self.assertIn("1.00m", r["text"])
        self.assertEqual(r["tier_labels"], ["你上传的文件 · 未经校对 · 时效未知"])
        r = get_clause(B.NAME, "2.1.2", personal=self.scope("all"))           # 按名称
        self.assertEqual(r["figures"], [f"/api/library/docs/{self.doc_id}/figures/P{self.doc_id}.C.2.1.2_1.png"])
        r = get_clause("GB 50096-2011", "6.3.2", personal=self.scope("all"))  # 官方库优先
        self.assertEqual((r["status"], r["tier"]), ("找到", "official"))
        self.assertEqual(get_clause(B.CODE, "2.2.2", personal=self.scope("official"))["status"], "规范未收录")
        self.assertEqual(get_clause(B.CODE, "2.2.2")["status"], "规范未收录")
        r = get_clause("GB 50096-2011", "6.3.2", personal=self.scope("personal"))
        self.assertEqual((r["status"], r["tier"]), ("规范未收录", "personal"))
        self.assertEqual(get_clause(B.CODE, "9.9.9", personal=self.scope("all"))["status"], "条文不存在")
        self.assertEqual(get_clause(B.CODE, "2.2.2", personal=self.scope("all", owner="U999"))["status"], "规范未收录")

    def test_search_clauses_scope(self):
        with Stubs():
            r = search_clauses(QUESTION, personal=self.scope("all"))
            r_off = search_clauses(QUESTION)
        tiers = [x["tier"] for x in r["results"]]
        self.assertIn("personal", tiers)
        self.assertIn("official", tiers)
        self.assertEqual({x["tier"] for x in r_off["results"]}, {"official"})
        p = next(x for x in r["results"] if x["tier"] == "personal")
        self.assertEqual(p["doc_id"], self.doc_id)

    def test_abolished_and_other_edition_personal(self):
        doc_id, work = build_doc(code="GB 50340-2003", name="老年人居住建筑设计标准")
        scope = psearch.Scope("U001", [(doc_id, work)], "personal")
        with Stubs():
            res = regulation_qa(QUESTION, personal=scope)
        pc = res["citations"][0]
        self.assertEqual(pc["tier_labels"], ["你上传的文件 · 未经校对 · 时效未知", "非官方收录版本", "该规范已整本废止"])
        self.assertTrue(pc["deprecation"]["deprecated"])
        self.assertEqual(pc["deprecation"]["scope"], "整本规范")
        self.assertTrue(any(n.get("tier") == "personal" and "已整本废止（据官方规范清单）" in n["text"] for n in res["deprecation_notices"]))
        self.assertIn("【废止提示】", res["answer"])
        self.assertEqual(pc["mandatory"], "用户上传文件，未认定强制性")
        r = get_clause("GB 50340-2003", "2.2.2", personal=scope)              # 整本废止：条文直查同官方口径
        self.assertEqual(r["status"], "整本规范已废止")

    def test_tool_schema_has_no_scope_or_owner(self):
        for t in tools.TOOLS:
            props = set(t["function"]["parameters"]["properties"])
            self.assertFalse(props & {"scope", "owner", "personal", "uid", "doc_id"}, t["function"]["name"])


def tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "t1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def login(c):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    with store._lock, store._conn() as conn:
        conn.execute("INSERT OR IGNORE INTO invites(code, uid, disabled, created_at) VALUES (?,?,0,?)", (inv["uid"], inv["uid"], time.time()))
    return inv["uid"], inv


@unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/规范清单.json").is_file(), "公开仓库不含规范全文配套内部清单")
class TestApi(unittest.TestCase):
    def setUp(self):
        auth.init()
        personal_api.init()
        self.c = TestClient(app)
        self.code, self.inv = login(self.c)
        self.doc_id, self.work = build_doc(owner=self.inv["uid"])
        with store._lock, store._conn() as c:                                 # 直接登记为本人"可用"的文件
            c.execute("INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, size, pages, status, created_at, "
                      "ocr_pages, clause_count) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (self.doc_id, self.inv["uid"], self.code, "p.pdf", 1000, 6, "ready", time.time(), 3, 9))

    def chat(self, scope=None, c=None):
        body = {"message": QUESTION, **({"scope": scope} if scope else {})}
        with Stubs(), mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(glm, "chat", return_value=(tool_msg("regulation_qa", {"question": QUESTION}), {}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            return (c or self.c).post("/api/chat", json=body).json()

    def test_chat_scopes(self):
        d = self.chat()                                                       # 有可用文件：默认 all
        self.assertEqual(d["scope"], {"scope": "all", "personal_docs": 1})
        self.assertIn("personal", {x["tier"] for x in d["citations"]})
        p = next(x for x in d["citations"] if x["tier"] == "personal")
        self.assertTrue(all(u.startswith(f"/api/library/docs/{self.doc_id}/") for u in p["figure_urls"]))
        d = self.chat("official")
        self.assertEqual(d["scope"], {"scope": "official", "personal_docs": 0})
        self.assertEqual({x["tier"] for x in d["citations"]}, {"official"})
        d = self.chat("personal")
        self.assertEqual({x["tier"] for x in d["citations"]}, {"personal"})
        r = self.c.post("/api/chat", json={"message": QUESTION, "scope": "U001"})
        self.assertEqual(r.status_code, 422)
        with store._lock, store._conn() as c:
            flags = [r["uses_personal"] for r in c.execute("SELECT uses_personal FROM turns WHERE invite_code=? ORDER BY id", (self.code,))]
        self.assertEqual(flags, [1, 0, 1])

    def test_other_user_cannot_use_my_library(self):
        b = TestClient(app)
        code_b, inv_b = login(b)
        self.assertEqual(personal_api.scope_for(code_b, "all").indexes, [])
        d = self.chat("personal", c=b)                                        # B 指定仅个人：B 没有文件，按官方处理
        self.assertEqual(d["scope"], {"scope": "personal", "personal_docs": 0})
        self.assertEqual({x["tier"] for x in d["citations"]}, {"official"})
        self.assertNotIn(self.doc_id, json.dumps(d, ensure_ascii=False))
        r = b.get("/api/clause", params={"standard": B.CODE, "clause_id": "2.2.2"}).json()
        self.assertEqual(r["status"], "规范未收录")
        r = self.c.get("/api/clause", params={"standard": B.CODE, "clause_id": "2.2.2"}).json()
        self.assertEqual((r["status"], r["tier"]), ("找到", "personal"))
        self.assertEqual(self.c.get("/api/clause", params={"standard": B.CODE, "clause_id": "2.2.2", "scope": "official"}).json()["status"],
                         "规范未收录")
        self.assertEqual(self.c.get("/api/clause", params={"standard": B.CODE, "clause_id": "2.2.2", "scope": "x"}).status_code, 422)
        # 后台统计只有数量；B 的统计里没有文件
        users = {u["uid"]: u for u in admin_stats.users()}
        self.assertEqual(users[self.inv["uid"]]["personal_library"], {"docs": 1, "pages": 6, "ocr_pages": 3, "by_status": {"ready": 1}})
        self.assertEqual(users[inv_b["uid"]]["personal_library"]["docs"], 0)

    def test_delete_and_history(self):
        d = self.chat()
        sid = d["session_id"]
        h = self.c.get(f"/api/session/{sid}/turns").json()["turns"][0]["result"]
        p = next(x for x in h["citations"] if x["tier"] == "personal")
        self.assertFalse(p["source_deleted"])
        self.assertTrue(p["quote"])
        fig_url = p["figure_urls"][0] if p["figure_urls"] else None
        r = self.c.delete(f"/api/library/docs/{self.doc_id}")
        self.assertEqual(r.json()["deleted"], True)
        self.assertFalse(self.work.exists())                                  # 文件、记录、索引、截图一并删除
        self.assertEqual(personal_api.ready_docs(self.inv["uid"]), [])
        self.assertEqual(self.c.get(f"/api/library/docs/{self.doc_id}").status_code, 404)
        self.assertEqual(self.c.delete(f"/api/library/docs/{self.doc_id}").status_code, 404)
        if fig_url:
            self.assertEqual(self.c.get(fig_url).status_code, 404)            # 截图不再提供
        t = self.c.get(f"/api/session/{sid}/turns").json()["turns"][0]
        p = next(x for x in t["result"]["citations"] if x["tier"] == "personal")
        self.assertEqual((p["source_deleted"], p["source_note"], p["quote"], p["figure_urls"]), (True, "来源文件已删除", "", []))
        o = next(x for x in t["result"]["citations"] if x["tier"] == "official")
        self.assertTrue(o["quote"])                                           # 官方库引用不受影响
        self.assertIn("1.00m", t["answer"])                                   # 回答文字保留
        d2 = self.chat()                                                      # 删除后不再参与检索
        self.assertEqual(d2["scope"], {"scope": "official", "personal_docs": 0})

    def test_admin_hides_personal_content(self):
        self.chat()
        self.chat("official")
        with store._lock, store._conn() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM turns WHERE invite_code=? ORDER BY id", (self.code,))]
        detail = admin_stats.log_detail(ids[0])
        self.assertTrue(detail["uses_personal"])
        # 10/28 产品决定：只遮住个人库部分——官方要点与引用照常显示，个人库要点、引文、条文内容替换为提示语
        hidden = personal_api.ADMIN_HIDDEN
        self.assertEqual(hidden, "来自用户上传文件，后台不显示")
        self.assertIn("官方库规范对该项另有规定", detail["answer"])
        self.assertIn(hidden, detail["answer"])
        dump = json.dumps(detail, ensure_ascii=False)
        for secret in ("1.00m", B.CODE, B.NAME, self.doc_id, "你上传的规范规定"):   # 固定提示语 personal_note 不含内容，保留
            self.assertNotIn(secret, dump, secret)
        res = detail["result"]
        self.assertTrue(res["personal_hidden"])
        oc = [c for c in res["citations"] if c.get("tier") == "official"]
        self.assertTrue(oc and all(c.get("quote") for c in oc))
        self.assertIn(f"[{oc[0]['citation_id']}]《", detail["answer"])                # 官方依据块照常
        pcs = [c for c in res["citations"] if c.get("tier") == "personal"]
        self.assertEqual(pcs, [{"citation_id": pcs[0]["citation_id"], "tier": "personal", "hidden": True, "note": hidden}])
        self.assertIn(f"[{pcs[0]['citation_id']}] {hidden}", detail["answer"])
        pts = res["structured"]["points"]
        self.assertEqual([p["text"] for p in pts], ["官方库规范对该项另有规定", hidden])
        plain = admin_stats.log_detail(ids[1])
        self.assertFalse(plain["uses_personal"])
        self.assertNotIn(hidden, json.dumps(plain, ensure_ascii=False))
        rows, _ = admin_stats.rows_for_export(admin_stats_filters(self.inv["uid"]))
        exported = json.dumps(rows, ensure_ascii=False)
        for secret in ("1.00m", B.CODE, self.doc_id):
            self.assertNotIn(secret, exported, secret)
        self.assertIn("官方库规范对该项另有规定", exported)
        ov = admin_stats.overview("all")["by_source"]
        self.assertGreaterEqual(ov["personal"]["answers"], 1)
        self.assertGreaterEqual(ov["official"]["answers"], 1)
        self.assertEqual(set(ov["personal"]), {"answers", "up", "down", "good_rate", "sessions", "resolution"})


def admin_stats_filters(uid):
    from agent.admin_api import filters
    return filters(uid=uid)


class TestDeleteWhileProcessing(unittest.TestCase):
    def test_delete_cancels_and_purges(self):
        auth.init()
        personal_api.init()
        c = TestClient(app)
        _, inv = login(c)
        pages = B.pages_text()
        pdf = Path(tempfile.mkdtemp(dir=_tmp)) / "s.pdf"
        B.make_scanned(pdf, pages)
        gate = {"n": 0}
        reached, go = threading.Event(), threading.Event()

        class Slow(B.FakeModels):
            def ocr(self, png, page_no):
                gate["n"] += 1
                if page_no == 2:                                              # 处理到第 2 页时等主线程删除
                    reached.set()
                    go.wait(10)
                return super().ocr(png, page_no)
        with mock.patch.object(personal_api, "models_factory", lambda: Slow(pages)), \
                mock.patch.object(clients, "embed", B.fake_embed):
            with open(pdf, "rb") as f:
                doc_id = c.post("/api/library/upload", files={"file": ("s.pdf", f.read())}, data={"agree": "true"}).json()["doc_id"]
            self.assertTrue(reached.wait(10))
            self.assertEqual(c.delete(f"/api/library/docs/{doc_id}").json()["deleted"], True)
            go.set()
            t0 = time.time()
            while personal_api.manager.running or not personal_api.manager.q.empty():
                if time.time() - t0 > 20:
                    raise AssertionError("后台任务没有结束")
                time.sleep(0.05)
            time.sleep(0.1)
        self.assertLessEqual(gate["n"], 2)                                    # 删除后在下一页之前停止
        self.assertFalse((Path(os.environ["PERSONAL_LIB_DIR"]) / inv["uid"] / doc_id).exists())
        self.assertEqual(c.get(f"/api/library/docs/{doc_id}").status_code, 404)


class TestAdminRedaction(unittest.TestCase):
    """条文直查、条文列表返回个人库条文时（没有 citations），后台同样只遮住个人库部分。"""

    def test_clause_turn(self):
        res = {"answer": "【条文查询】测试规范（GB 59999-2020）第 2.1.3 条（你上传的文件 · 未经校对 · 时效未知）\n\n“秘密条文内容”",
               "clause": {"tier": "personal", "standard_code": "GB 59999-2020", "standard_name": "测试规范", "text": "秘密条文内容"},
               "citations": []}
        out = personal_api.redact_for_admin(res)
        self.assertEqual(out["answer"], "【条文查询】\n\n" + personal_api.ADMIN_HIDDEN)
        self.assertNotIn("秘密", json.dumps(out, ensure_ascii=False))

    def test_search_turn(self):
        res = {"answer": "【相关条文】（只列出检索到的条文原文，不作结论）\n\n1. 住宅设计规范（GB 50096-2011）第 6.3.1 条\n“官方原文”"
                         "\n\n2. 测试规范（GB 59999-2020）第 2.1.3 条（你上传的文件 · 未经校对 · 时效未知）\n“秘密条文内容”",
               "search": {"results": [{"tier": "official", "standard_code": "GB 50096-2011", "text": "官方原文"},
                                      {"tier": "personal", "standard_code": "GB 59999-2020", "standard_name": "测试规范",
                                       "text": "秘密条文内容"}]}, "citations": []}
        out = personal_api.redact_for_admin(res)
        dump = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("秘密", dump)
        self.assertNotIn("GB 59999", dump)
        self.assertIn("官方原文", out["answer"])
        self.assertIn("2. " + personal_api.ADMIN_HIDDEN, out["answer"])

    def test_official_only_unchanged(self):
        ans = "【简要回答】\n\n1. 官方要点 [c1]\n\n【规范依据】\n\n[c1]《住宅设计规范》GB 50096-2011，条文 6.3.1\n“原文”"
        self.assertEqual(personal_api.redact_answer(ans, [{"citation_id": "c1", "tier": "official"}]), ans)


class TestStructured(unittest.TestCase):
    def test_personal_note_field(self):
        it = structured.parse_item("1. 你上传的规范规定…… [c2]（待验证：部分依据未通过校对）（依据为你上传的文件，未经校对，请核对原文）")
        self.assertEqual(it["personal_note"], summary.PERSONAL_NOTE)
        self.assertEqual(it["pending"], ["待验证：部分依据未通过校对"])
        it = structured.parse_item("1. 官方要点 [c1]")
        self.assertEqual(it["personal_note"], "")


if __name__ == "__main__":
    unittest.main()
