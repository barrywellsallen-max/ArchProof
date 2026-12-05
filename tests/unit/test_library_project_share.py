# -*- coding: utf-8 -*-
"""我的规范库项目共享单元测试：
- 共享 / 取消共享 / 权限 / 错误码全覆盖；
- 上传者退出、被移除、删文件、删项目后立即失效；
- 范围构造（项目窗口 / 非项目窗口 / 本地模式 / 账号制 users 表）；
- 同编号去重（第 97 条 A：本人优先、多人共享取最早）；
- 加注三种文字（本人 / 他人 / 本人和他人）与引用标签、结构化解析；
- 逐字节回归两组（有项目无共享、有共享但窗口不在项目里）；
- 管理后台遮挡覆盖共享文件且不泄露上传人与共享关系；
- project_events 记录与自动失效不单独记；
- my_rule_comments 与 my_rules 在项目上下文下接入共享范围；
- 旧库自动补建 personal_doc_shares。

全部使用替身，不调用真实模型与嵌入。
"""
import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_lib_share.db"))
os.environ["PERSONAL_LIB_DIR"] = str(Path(_tmp) / "user_library")

from fastapi.testclient import TestClient  # noqa: E402

from agent import (  # noqa: E402
    admin_api,
    admin_stats,
    auth,
    core,
    events,
    glm,
    members,
    mode,
    my_rule_comments,
    my_rules,
    personal_api,
    project,
    projects,
    store,
    structured,
    tools,
)
from agent.app import app  # noqa: E402
from retrieval import clients, config  # noqa: E402
from retrieval.clause_tools import get_clause, search_clauses  # noqa: E402
from retrieval.deadline import Deadline  # noqa: E402
from retrieval.personal import pipeline as ppl  # noqa: E402
from retrieval.personal import search as psearch  # noqa: E402
from retrieval.qa import llm, pipeline, router, summary  # noqa: E402
from retrieval.qa.pipeline import regulation_qa  # noqa: E402
from tests.unit.personal_fixtures import builder as B  # noqa: E402
from tests.unit.personal_fixtures import official_scenario as S  # noqa: E402

_INTERNAL_CHUNKS = Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/data/chunks.json"
_INTERNAL_CATALOG = Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/规范清单.json"
GOLDEN_PATH = Path(__file__).parent / "personal_fixtures" / "official_golden.json"
GOLDEN = json.loads(GOLDEN_PATH.read_text(encoding="utf-8")) if GOLDEN_PATH.is_file() else {}
QUESTION = "楼梯梯段净宽最小是多少"

_guards = []
_saved_config = None


def setUpModule():
    global _saved_config
    _saved_config = (config.EMBED_PROVIDER, config.RERANK_PROVIDER, config.LLM_PROVIDER, config.VECTOR_CANDIDATES, pipeline._retriever)
    config.set_providers("qwen", "qwen", "qwen")
    config.set_candidates(6)
    pipeline._retriever = None
    _guards.extend([
        mock.patch.object(personal_api, "models_factory", lambda: B.ForbiddenModels()),
        mock.patch.object(clients, "embed", B.forbidden_embed),
        mock.patch.object(clients, "rerank", B.forbidden_embed),
        mock.patch.object(llm, "chat", B.forbidden_embed),
    ])
    for g in _guards:
        g.start()


def tearDownModule():
    B.drain(personal_api.manager)
    for g in _guards:
        g.stop()
    config.set_providers(*_saved_config[:3])
    config.set_candidates(_saved_config[3])
    pipeline._retriever = _saved_config[4]


def register_and_login(prefix="u"):
    """按真实账号制（仅写 users 表，不写 invites 表）注册并登录。"""
    c = TestClient(app)
    uname = f"{prefix}_{secrets.token_hex(4)}"
    inv = auth.create_user(uname, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": uname, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return c, inv


def make_pages(code=B.CODE, name=B.NAME, width="1.00m"):
    pages = B.pages_text(code=code, name=name)
    pages[3] = [x.replace("测试建筑的楼梯梯段净宽不应小于1.10m", f"住宅楼梯梯段净宽不应小于{width}") for x in pages[3]]
    return pages


def build_ready_doc(owner, code=B.CODE, name=B.NAME, width="1.00m", status="ready"):
    """生成并登记一份个人库文件（不调模型）。"""
    doc_id = secrets.token_hex(6)
    work = Path(os.environ["PERSONAL_LIB_DIR"]) / owner / doc_id
    pdf = Path(tempfile.mkdtemp(dir=_tmp)) / "p.pdf"
    pages = make_pages(code=code, name=name, width=width)
    B.make_pdf(pdf, pages)
    with mock.patch.object(clients, "embed", B.fake_embed):
        res = ppl.process(pdf, work, "P" + doc_id, owner, doc_id, models=B.FakeModels(pages))
        ppl.reindex(work, "P" + doc_id, owner, doc_id, res["meta_guess"], res["relation"])
    meta_json = json.dumps({"name": name, "code": code, "implement_date": "2024-01-01"}, ensure_ascii=False)
    rel_json = json.dumps(res["relation"], ensure_ascii=False)
    now = time.time()
    with store._lock, store._conn() as conn:
        personal_api.ensure_schema(conn)
        conn.execute(
            "INSERT INTO personal_docs(doc_id, owner, invite_code, file_name, size, pages, status, stage, created_at, "
            "finished_at, confirmed_at, meta_guess_json, meta_json, relation_json, clause_count, suspect_count, ocr_pages, deleted) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (doc_id, owner, owner, "secret_file.pdf", 12345, 6, status, "", now, now, now if status == "ready" else None,
             meta_json, meta_json, rel_json, res["clause_count"], 1, 3),
        )
    return doc_id, work


def tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "t1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def judge_for_personal(mode="separate"):
    """mode='separate': 官方与每本个人库各出一条要点；mode='combined': 所有个人库条文合成同一要点（测多人/本人+他人加注）。"""
    def chat(system, user, schema, name, **kw):
        ev = json.loads(user.split("候选条文（本次唯一Evidence）：", 1)[1].strip())["evidence"]
        off = [e for e in ev if "来源=个人上传" not in e["attributes"]]
        per = [e for e in ev if "来源=个人上传" in e["attributes"]]
        by_std = {}
        for e in per:
            sc = e["standard_code"]
            if sc not in by_std or "梯段净宽" in e["quote"]:
                by_std[sc] = e
        per_list = list(by_std.values())
        items = []
        if off and mode == "separate":
            items.append({"item_id": "a1", "text": "官方库规范对该项另有规定", "evidence_ids": [off[0]["evidence_id"]]})
        if mode == "combined" and per_list:
            items.append({"item_id": f"a{len(items) + 1}", "text": "个人库规范规定楼梯梯段净宽要求",
                          "evidence_ids": [e["evidence_id"] for e in per_list]})
        else:
            for e in per_list:
                items.append({"item_id": f"a{len(items) + 1}", "text": f"规范 {e['standard_code']} 规定楼梯梯段净宽要求",
                              "evidence_ids": [e["evidence_id"]]})
        out = {"answer_mode": "FULL", "coverage_ratio": 1, "supported_aspects": ["梯段净宽"], "missing_aspects": [],
               "judge_reason": "替身", "final_answer": "由下游汇总节点生成。", "answer_items": items}
        return json.dumps(out, ensure_ascii=False), {"total_tokens": 0}
    return chat


class Stubs:
    def __init__(self, judge=None):
        self.patches = [
            mock.patch.object(clients, "embed", S.fake_embed),
            mock.patch.object(clients, "rerank", S.fake_rerank),
            mock.patch.object(router, "route", S.fake_route),
            mock.patch.object(pipeline, "_log"),
            mock.patch.object(llm, "chat", judge or judge_for_personal("separate")),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.patches:
            p.stop()


class TestSharePureUnits(unittest.TestCase):
    """不依赖内部规范库索引的纯逻辑单元测试（公开仓库也能全量通过）。"""

    def test_personal_note_three_variants_and_structured(self):
        # 1. 仅本人
        n_self = summary.personal_note_for([""])
        self.assertEqual(n_self, "依据为你上传的文件，未经校对，请核对原文")
        self.assertEqual(n_self, summary.PERSONAL_NOTE)
        # 2. 仅他人（单人 / 多人顿号分隔去重）
        n_other = summary.personal_note_for(["张三"])
        self.assertEqual(n_other, "依据为 张三 上传的文件，未经校对，请核对原文")
        n_others = summary.personal_note_for(["张三", "李四", "张三"])
        self.assertEqual(n_others, "依据为 张三、李四 上传的文件，未经校对，请核对原文")
        # 3. 本人 + 他人
        n_both = summary.personal_note_for(["", "张三"])
        self.assertEqual(n_both, "依据为你和 张三 上传的文件，未经校对，请核对原文")
        n_both_multi = summary.personal_note_for(["张三", "", "李四"])
        self.assertEqual(n_both_multi, "依据为你和 张三、李四 上传的文件，未经校对，请核对原文")
        # structured.parse_item 正确提取三种加注到 personal_note，不误入 pending
        for note in (n_self, n_other, n_others, n_both, n_both_multi):
            it = structured.parse_item(f"1. 要点内容 [c1]（待验证：部分依据未通过校对）（{note}）")
            self.assertEqual(it["personal_note"], note)
            self.assertEqual(it["pending"], ["待验证：部分依据未通过校对"])

    def test_schema_auto_migration_on_old_db(self):
        old_db = Path(tempfile.mkdtemp(dir=_tmp)) / "old.db"
        conn = sqlite3.connect(old_db)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE personal_docs (doc_id TEXT PRIMARY KEY, owner TEXT, status TEXT, deleted INTEGER DEFAULT 0)")
        conn.commit()
        personal_api.ensure_schema(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("personal_doc_shares", tables)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(personal_doc_shares)")]
        self.assertEqual(cols, ["doc_id", "project_id", "owner", "created_at"])
        conn.close()

    def test_tool_schema_has_no_project_id_or_scope(self):
        for t in tools.TOOLS:
            props = set(t["function"]["parameters"]["properties"])
            self.assertFalse(props & {"scope", "owner", "personal", "uid", "doc_id", "project_id"}, t["function"]["name"])

    def test_rewrite_shared_item_text_variants(self):
        class FakeIx:
            def __init__(self, doc_id, name, code):
                self.doc_id = doc_id
                self.std = {"文件id": doc_id, "来源": "个人", "规范名称": name, "规范编号": code}

        class FakeLib:
            def __init__(self, docs, shared_uploaders):
                self.by_doc = {d.doc_id: d for d in docs}
                self.shared_uploaders = dict(shared_uploaders)

            def uploader_name(self, doc_or_std):
                did = doc_or_std.get("文件id", "") if isinstance(doc_or_std, dict) else (doc_or_std or "")
                return self.shared_uploaders.get(did, "")

            def resolve_standard(self, code):
                for ix in self.by_doc.values():
                    if ix.std["规范编号"] == code:
                        return ix.std, ""
                return None, ""

        ix_shared = FakeIx("aaaa1111bbbb", "广东省居住建筑节能设计标准", "DBJ 15-133-2018")
        ix_own = FakeIx("cccc2222dddd", "本人自用规范", "DBJ 99-2024")
        cites = {
            "c1": {"citation_id": "c1", "tier": "personal", "doc_id": "aaaa1111bbbb",
                   "standard_name": "广东省居住建筑节能设计标准", "standard_code": "DBJ 15-133-2018"},
            "c2": {"citation_id": "c2", "tier": "personal", "doc_id": "cccc2222dddd",
                   "standard_name": "本人自用规范", "standard_code": "DBJ 99-2024"},
        }
        lib_shared = FakeLib([ix_shared, ix_own], {"aaaa1111bbbb": "zhangsan"})
        # 书名号、无书名号、空格/无空格编号写法均替换为上传人，保留原有书名号与否
        self.assertEqual(
            summary._rewrite_shared_item_text("你上传的《广东省居住建筑节能设计标准》规定，南区应不大于0.70。", ["c1"], cites, lib_shared),
            "zhangsan 上传的《广东省居住建筑节能设计标准》规定，南区应不大于0.70。",
        )
        self.assertEqual(
            summary._rewrite_shared_item_text("你上传的广东省居住建筑节能设计标准规定，南区应不大于0.70。", ["c1"], cites, lib_shared),
            "zhangsan 上传的广东省居住建筑节能设计标准规定，南区应不大于0.70。",
        )
        self.assertEqual(
            summary._rewrite_shared_item_text("你上传的 DBJ 15-133-2018 规定如此，你上传的DBJ15-133-2018也一致。", ["c1"], cites, lib_shared),
            "zhangsan 上传的 DBJ 15-133-2018 规定如此，zhangsan 上传的DBJ15-133-2018也一致。",
        )
        # 仅引用本人文件时不动
        self.assertEqual(
            summary._rewrite_shared_item_text("你上传的《本人自用规范》规定不应小于1.05m。", ["c2"], cites, lib_shared),
            "你上传的《本人自用规范》规定不应小于1.05m。",
        )
        # 同一要点同时引用本人与他人文件：仅替换他人共享文件，本人文件保留"你上传的"
        self.assertEqual(
            summary._rewrite_shared_item_text(
                "你上传的《本人自用规范》规定 1.05m，你上传的《广东省居住建筑节能设计标准》规定 0.70。",
                ["c1", "c2"], cites, lib_shared,
            ),
            "你上传的《本人自用规范》规定 1.05m，zhangsan 上传的《广东省居住建筑节能设计标准》规定 0.70。",
        )
        # 无共享时逐字不变
        lib_no_share = FakeLib([ix_own], {})
        raw = "你上传的《本人自用规范》规定不应小于1.05m。"
        self.assertEqual(summary._rewrite_shared_item_text(raw, ["c2"], cites, lib_no_share), raw)

    def test_admin_redaction_covers_shared_uploader(self):
        res = {
            "answer": (
                "【简要回答】\n\n"
                "1. 官方要点 [c1]\n\n"
                "2. 共享规范规定最小宽度 1.00m [c2]（依据为 alice 上传的文件，未经校对，请核对原文）\n\n"
                "【废止提示】\n\n"
                "- alice 上传的测试地方标准 DBJ 99-2020 已整本废止（据官方规范清单），所引第 2.1.1 条仅供查阅，不作为现行有效规范依据。\n\n"
                "【规范依据】\n\n"
                "[c1]《住宅设计规范》GB 50096-2011，条文 6.3.1\n“官方原文”\n\n"
                "[c2]《测试地方标准》DBJ 99-2020，条文 2.1.1（alice 上传的文件 · 未经校对 · 时效未知）\n“秘密条文内容”"
            ),
            "citations": [
                {"citation_id": "c1", "tier": "official", "standard_name": "住宅设计规范", "standard_code": "GB 50096-2011",
                 "clause_id": "6.3.1", "quote": "官方原文", "tier_labels": []},
                {"citation_id": "c2", "tier": "personal", "doc_id": "abcdef012345", "standard_name": "测试地方标准",
                 "standard_code": "DBJ 99-2020", "clause_id": "2.1.1", "quote": "秘密条文内容",
                 "tier_labels": ["alice 上传的文件 · 未经校对 · 时效未知"]},
            ],
            "structured": {
                "kind": "qa",
                "points": [
                    {"no": 1, "text": "官方要点", "cites": ["c1"], "personal_note": ""},
                    {"no": 2, "text": "共享规范规定最小宽度 1.00m", "cites": ["c2"],
                     "personal_note": "依据为 alice 上传的文件，未经校对，请核对原文"},
                ],
            },
            "deprecation_notices": [
                {"tier": "personal", "text": "alice 上传的测试地方标准 DBJ 99-2020 已整本废止"},
            ],
        }
        out = personal_api.redact_for_admin(res)
        dump = json.dumps(out, ensure_ascii=False)
        for secret in ("1.00m", "秘密条文内容", "测试地方标准", "DBJ 99-2020", "abcdef012345", "alice"):
            self.assertNotIn(secret, dump, secret)
        self.assertIn("官方要点", out["answer"])
        self.assertIn("官方原文", out["answer"])
        self.assertEqual(out["structured"]["points"][1]["text"], personal_api.ADMIN_HIDDEN)
        self.assertEqual(out["structured"]["points"][1]["personal_note"], personal_api.ADMIN_SHARED_NOTE)
        self.assertTrue(out["personal_hidden"])


@unittest.skipUnless(_INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文配套内部清单")
class TestShareApiAndLifecycle(unittest.TestCase):
    """共享接口、权限、错误码、立即失效、本地模式、操作记录与只读查看。"""

    def setUp(self):
        auth.init()
        personal_api.init()
        self.c_a, self.u_a = register_and_login("alice")
        self.c_b, self.u_b = register_and_login("bob")
        self.c_c, self.u_c = register_and_login("charlie")
        # 项目 P1（A 所有、B 成员），项目 P2（B 所有、A 成员），项目 P3（C 所有、与 A 无关）
        self.p1 = projects.create_project(self.u_a["uid"], "共享项目一")
        members.add_member(self.p1["id"], self.u_a["uid"], self.u_b["username"])
        self.p2 = projects.create_project(self.u_b["uid"], "共享项目二")
        members.add_member(self.p2["id"], self.u_b["uid"], self.u_a["username"])
        self.p3 = projects.create_project(self.u_c["uid"], "外部项目三")
        self.doc_a, self.work_a = build_ready_doc(self.u_a["uid"], code="DBJ 99-2024", name="测试地方规范甲")
        self.doc_pending, _ = build_ready_doc(self.u_a["uid"], code="DBJ 98-2024", name="待确认规范", status="pending_confirm")

    def test_share_crud_errors_and_events(self):
        # 未登录 401
        anon = TestClient(app)
        self.assertEqual(anon.get("/api/library/shared").status_code, 401)
        self.assertEqual(anon.get(f"/api/library/docs/{self.doc_a}/shares").status_code, 401)
        self.assertEqual(anon.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [], "confirm": True}).status_code, 401)

        # 无共享时 GET /docs 不含 shared_projects 字段（逐字节不变）
        docs_before = self.c_a.get("/api/library/docs").json()
        self.assertEqual(set(docs_before), {"docs", "used", "max_docs"})
        item_a = next(x for x in docs_before["docs"] if x["doc_id"] == self.doc_a)
        self.assertNotIn("shared_projects", item_a)
        # B 无共享时 GET /shared 返回空 projects
        self.assertEqual(self.c_b.get("/api/library/shared").json(), {"projects": []})

        # 非上传者查/改 shares → 404 doc_not_found
        r = self.c_b.get(f"/api/library/docs/{self.doc_a}/shares")
        self.assertEqual((r.status_code, r.json()["code"]), (404, "doc_not_found"))
        r = self.c_b.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True})
        self.assertEqual((r.status_code, r.json()["code"]), (404, "doc_not_found"))

        # 上传者 GET shares → 返回 shares 与 candidates（含 owner 与 member 项目）
        d = self.c_a.get(f"/api/library/docs/{self.doc_a}/shares").json()
        self.assertEqual(d["shares"], [])
        cands = {x["project_id"]: x for x in d["candidates"]}
        self.assertEqual(set(cands), {self.p1["id"], self.p2["id"]})
        self.assertEqual(cands[self.p1["id"]]["role"], "owner")
        self.assertEqual(cands[self.p2["id"]]["role"], "member")

        # 非 ready 文件不能共享 → 409 doc_not_ready
        r = self.c_a.put(f"/api/library/docs/{self.doc_pending}/shares", json={"project_ids": [self.p1["id"]], "confirm": True})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "doc_not_ready"))

        # 新增共享但 confirm 不为 true → 400 confirm_required（不写库）
        for bad in ({}, {"confirm": False}, {"confirm": "true"}):
            r = self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]], **bad})
            self.assertEqual((r.status_code, r.json()["code"]), (400, "confirm_required"))
        self.assertEqual(self.c_a.get(f"/api/library/docs/{self.doc_a}/shares").json()["shares"], [])

        # 包含非成员项目（即使同时含合法项目）→ 400 not_member（整次不写库）
        r = self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"], self.p3["id"]], "confirm": True})
        self.assertEqual((r.status_code, r.json()["code"]), (400, "not_member"))
        self.assertEqual(self.c_a.get(f"/api/library/docs/{self.doc_a}/shares").json()["shares"], [])

        # 正常共享到 P1（A 为 owner）与 P2（A 为 member）
        r = self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"], self.p2["id"]], "confirm": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual({x["project_id"] for x in r.json()["shares"]}, {self.p1["id"], self.p2["id"]})

        # GET /docs：有共享的文件多 shared_projects，未共享的文件仍不加
        docs_after = self.c_a.get("/api/library/docs").json()["docs"]
        d_shared = next(x for x in docs_after if x["doc_id"] == self.doc_a)
        d_unshared = next(x for x in docs_after if x["doc_id"] == self.doc_pending)
        self.assertEqual({x["project_id"] for x in d_shared["shared_projects"]}, {self.p1["id"], self.p2["id"]})
        self.assertNotIn("shared_projects", d_unshared)

        # GET /shared：B 能看到 A 共享到 P1、P2 的文件；A 自己不含自己上传的；C 看不到
        sh_b = self.c_b.get("/api/library/shared").json()
        self.assertEqual({p["project_id"] for p in sh_b["projects"]}, {self.p1["id"], self.p2["id"]})
        doc_entry = sh_b["projects"][0]["docs"][0]
        self.assertEqual(set(doc_entry), {"doc_id", "title", "code", "uploader", "shared_at"})
        self.assertEqual(doc_entry["doc_id"], self.doc_a)
        self.assertEqual(doc_entry["title"], "测试地方规范甲")
        self.assertEqual(doc_entry["code"], "DBJ 99-2024")
        self.assertEqual(doc_entry["uploader"], {"uid": self.u_a["uid"], "username": self.u_a["username"]})
        self.assertEqual(self.c_a.get("/api/library/shared").json(), {"projects": []})
        self.assertEqual(self.c_c.get("/api/library/shared").json(), {"projects": []})

        # project_events 记录共享操作（不含文件内容）
        ev_p1 = events.list_events(self.p1["id"], self.u_b["uid"])["events"]
        share_evs = [e for e in ev_p1 if e["kind"] == "library_share"]
        self.assertEqual(len(share_evs), 1)
        self.assertEqual(share_evs[0]["summary"], f"{self.u_a['username']} 把《测试地方规范甲》共享到本项目")
        self.assertNotIn("secret_file.pdf", json.dumps(share_evs[0], ensure_ascii=False))

        # 只取消共享（不新增）不要求 confirm
        r = self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["project_id"] for x in r.json()["shares"]], [self.p1["id"]])
        ev_p2 = events.list_events(self.p2["id"], self.u_b["uid"])["events"]
        unshare_evs = [e for e in ev_p2 if e["kind"] == "library_unshare"]
        self.assertEqual(len(unshare_evs), 1)
        self.assertEqual(unshare_evs[0]["summary"], f"{self.u_a['username']} 取消共享《测试地方规范甲》")

    def test_readonly_detail_clauses_and_forbidden_writes(self):
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code,
            200,
        )
        # 成员 B 查看只读详情
        r = self.c_b.get(f"/api/library/docs/{self.doc_a}")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["readonly"])
        self.assertEqual(d["uploader"], {"uid": self.u_a["uid"], "username": self.u_a["username"]})
        self.assertEqual(d["title"], "测试地方规范甲")
        self.assertEqual(d["code"], "DBJ 99-2024")
        self.assertGreater(d["clause_count"], 0)
        self.assertEqual(d["actions"], {"confirm": False, "edit": False, "retry": False, "view": True, "reocr": False})
        for forbidden_key in ("file_name", "size", "pages", "stage", "progress", "created_at", "finished_at",
                              "confirmed_at", "error", "suspect_count", "needs_code", "info_guess", "usage", "review"):
            self.assertNotIn(forbidden_key, d, forbidden_key)

        # 成员 B 查看条文（只读，figures 为空）
        rc = self.c_b.get(f"/api/library/docs/{self.doc_a}/clauses")
        self.assertEqual(rc.status_code, 200)
        self.assertGreater(rc.json()["total"], 0)
        self.assertTrue(all(it["figures"] == [] for it in rc.json()["items"]))
        rc_one = self.c_b.get(f"/api/library/docs/{self.doc_a}/clauses", params={"clause_id": "2.2.2"})
        self.assertEqual(rc_one.status_code, 200)
        self.assertIn("1.00m", rc_one.json()["items"][0]["text"])

        # 成员 B 访问附图、改编号、确认、重试、重识别、删除一律 404
        fig_name = f"P{self.doc_a}.C.2.1.2_1.png"
        self.assertEqual(self.c_a.get(f"/api/library/docs/{self.doc_a}/figures/{fig_name}").status_code, 200)
        self.assertEqual(self.c_b.get(f"/api/library/docs/{self.doc_a}/figures/{fig_name}").status_code, 404)
        self.assertEqual(self.c_b.patch(f"/api/library/docs/{self.doc_a}", json={"name": "改名"}).status_code, 404)
        self.assertEqual(self.c_b.post(f"/api/library/docs/{self.doc_a}/confirm").status_code, 404)
        self.assertEqual(self.c_b.post(f"/api/library/docs/{self.doc_a}/retry").status_code, 404)
        self.assertEqual(self.c_b.post(f"/api/library/docs/{self.doc_a}/pages/1/reocr").status_code, 404)
        self.assertEqual(self.c_b.delete(f"/api/library/docs/{self.doc_a}").status_code, 404)

        # 非成员 C 查看详情与条文一律 404
        self.assertEqual(self.c_c.get(f"/api/library/docs/{self.doc_a}").status_code, 404)
        self.assertEqual(self.c_c.get(f"/api/library/docs/{self.doc_a}/clauses").status_code, 404)

    def test_invalidation_on_leave_remove_delete_doc_and_delete_project(self):
        # 1. 上传者退出项目（A 共享到 P2，A 是 P2 成员，A 退出 P2）
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"], self.p2["id"]], "confirm": True}).status_code,
            200,
        )
        self.assertEqual(self.c_a.post(f"/api/projects/{self.p2['id']}/leave").status_code, 200)
        with store._lock, store._conn() as c:
            rem = c.execute("SELECT project_id FROM personal_doc_shares WHERE doc_id=?", (self.doc_a,)).fetchall()
        self.assertEqual([r["project_id"] for r in rem], [self.p1["id"]])
        self.assertEqual([p["project_id"] for p in self.c_b.get("/api/library/shared").json()["projects"]], [self.p1["id"]])
        # 退出导致的失效不单独记 library_unshare
        ev_p2 = events.list_events(self.p2["id"], self.u_b["uid"])["events"]
        self.assertEqual([e for e in ev_p2 if e["kind"] == "library_unshare"], [])
        self.assertEqual(personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p2["id"]).indexes, [])

        # 2. 上传者被移除（把 A 重新加进 P2、再共享，然后所有者 B 移除 A）
        members.add_member(self.p2["id"], self.u_b["uid"], self.u_a["username"])
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"], self.p2["id"]], "confirm": True}).status_code,
            200,
        )
        self.assertEqual(self.c_b.delete(f"/api/projects/{self.p2['id']}/members/{self.u_a['uid']}").status_code, 200)
        self.assertEqual(personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p2["id"]).indexes, [])
        ev_p2_after = events.list_events(self.p2["id"], self.u_b["uid"])["events"]
        self.assertEqual([e for e in ev_p2_after if e["kind"] == "library_unshare"], [])

        # 3. 上传者删除文件 → 共享行同事务清空、成员立即 404 且不单独记 library_unshare
        doc_a2, _ = build_ready_doc(self.u_a["uid"], code="DBJ 97-2024", name="待删共享规范")
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{doc_a2}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code,
            200,
        )
        self.assertEqual(self.c_b.get(f"/api/library/docs/{doc_a2}").status_code, 200)
        self.assertEqual(self.c_a.delete(f"/api/library/docs/{doc_a2}").status_code, 200)
        self.assertEqual(self.c_b.get(f"/api/library/docs/{doc_a2}").status_code, 404)
        self.assertEqual(self.c_b.get(f"/api/library/docs/{doc_a2}/clauses").status_code, 404)
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM personal_doc_shares WHERE doc_id=?", (doc_a2,)).fetchone()[0], 0)
        ev_p1 = events.list_events(self.p1["id"], self.u_b["uid"])["events"]
        self.assertEqual([e for e in ev_p1 if e["kind"] == "library_unshare"], [])

        # 4. 项目删除 → 共享行清空
        self.assertEqual(self.c_a.delete(f"/api/projects/{self.p1['id']}").status_code, 200)
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM personal_doc_shares WHERE project_id=?", (self.p1["id"],)).fetchone()[0], 0)
        self.assertEqual(self.c_b.get("/api/library/shared").json(), {"projects": []})
        self.assertEqual(self.c_b.get(f"/api/library/docs/{self.doc_a}").status_code, 404)

    def test_defensive_read_filter_and_preserve_created_at(self):
        # 共享到 P1 记录 created_at；再追加 P2 时 P1 的 created_at 保持不变（保障第 97 条 A 最早共享顺序）
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code,
            200,
        )
        with store._lock, store._conn() as c:
            t1 = c.execute("SELECT created_at FROM personal_doc_shares WHERE doc_id=? AND project_id=?", (self.doc_a, self.p1["id"])).fetchone()["created_at"]
        time.sleep(0.02)
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"], self.p2["id"]], "confirm": True}).status_code,
            200,
        )
        with store._lock, store._conn() as c:
            t1_after = c.execute("SELECT created_at FROM personal_doc_shares WHERE doc_id=? AND project_id=?", (self.doc_a, self.p1["id"])).fetchone()["created_at"]
            t2 = c.execute("SELECT created_at FROM personal_doc_shares WHERE doc_id=? AND project_id=?", (self.doc_a, self.p2["id"])).fetchone()["created_at"]
        self.assertEqual(t1_after, t1)
        self.assertGreater(t2, t1)

        # 读取时兜底过滤：即使共享行还在，文件若不是 ready（如重新识别中），非上传者也不可见、不进 scope
        personal_api._update(self.doc_a, status="processing")
        self.assertEqual(self.c_b.get("/api/library/shared").json(), {"projects": []})
        self.assertEqual(self.c_b.get(f"/api/library/docs/{self.doc_a}").status_code, 404)
        self.assertEqual(self.c_b.get(f"/api/library/docs/{self.doc_a}/clauses").status_code, 404)
        self.assertEqual(personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p1["id"]).indexes, [])
        personal_api._update(self.doc_a, status="ready")

        # 读取时兜底过滤：手工写入一条非成员残留共享行，同样被过滤
        with store._lock, store._conn() as c:
            c.execute("INSERT OR IGNORE INTO personal_doc_shares(doc_id, project_id, owner, created_at) VALUES (?,?,?,?)",
                      (self.doc_a, self.p3["id"], self.u_a["uid"], time.time()))
        self.assertEqual(self.c_c.get("/api/library/shared").json(), {"projects": []})
        self.assertEqual(self.c_c.get(f"/api/library/docs/{self.doc_a}").status_code, 404)
        self.assertEqual(personal_api.scope_for(self.u_c["uid"], "all", project_id=self.p3["id"]).indexes, [])

    def test_local_mode_returns_404_and_scope_unchanged(self):
        self.assertEqual(
            self.c_a.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code,
            200,
        )
        with mock.patch.object(mode, "is_local", return_value=True):
            auth.init()
            local_c = TestClient(app, client=("127.0.0.1", 12345))
            for r in (
                local_c.get("/api/library/shared"),
                local_c.get(f"/api/library/docs/{self.doc_a}/shares"),
                local_c.put(f"/api/library/docs/{self.doc_a}/shares", json={"project_ids": [], "confirm": True}),
            ):
                self.assertEqual((r.status_code, r.json()["code"]), (404, "not_available"))
            # 本地模式 GET /docs 不加 shared_projects
            docs_local = local_c.get("/api/library/docs").json()["docs"]
            self.assertTrue(all("shared_projects" not in d for d in docs_local))
            # 本地模式非上传者不能通过共享读详情或条文
            self.assertEqual(local_c.get(f"/api/library/docs/{self.doc_a}").status_code, 404)
            self.assertEqual(local_c.get(f"/api/library/docs/{self.doc_a}/clauses").status_code, 404)
            # 本地模式 scope_for 忽略 project_id
            sc_b = personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p1["id"])
            self.assertEqual(sc_b.indexes, [])
            self.assertFalse(sc_b.active)
        auth.init()


@unittest.skipUnless(_INTERNAL_CHUNKS.is_file() and _INTERNAL_CATALOG.is_file(), "公开仓库不含规范全文与真实索引")
class TestShareScopeDedupNotesAndRegression(unittest.TestCase):
    """范围构造、同编号去重、加注三种文字、问答/直查/历史/后台遮挡、我的规则、逐字节回归两组。"""

    def setUp(self):
        auth.init()
        personal_api.init()
        self.c_a, self.u_a = register_and_login("alice")
        self.c_b, self.u_b = register_and_login("bob")
        self.c_c, self.u_c = register_and_login("charlie")
        self.p1 = projects.create_project(self.u_a["uid"], "协作项目")
        members.add_member(self.p1["id"], self.u_a["uid"], self.u_b["username"])
        members.add_member(self.p1["id"], self.u_a["uid"], self.u_c["username"])

    def _chat(self, client, message=QUESTION, scope=None, project_id=None, session_id=None, judge=None):
        body = {"message": message}
        if scope:
            body["scope"] = scope
        if project_id:
            body["project_id"] = project_id
        if session_id:
            body["session_id"] = session_id
        with Stubs(judge=judge), mock.patch.object(core, "PREFETCH", False), \
                mock.patch.object(glm, "chat", return_value=(tool_msg("regulation_qa", {"question": message}), {}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            return client.post("/api/chat", json=body)

    def test_dedup_own_first_and_earliest_shared(self):
        # A 共享 DBJ 88-2024（宽 1.01m），C 稍后共享同一编号 DBJ88-2024（宽 1.02m）
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="DBJ 88-2024", name="地方规范甲", width="1.01m")
        doc_c, _ = build_ready_doc(self.u_c["uid"], code="DBJ88-2024", name="地方规范丙", width="1.02m")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        time.sleep(0.02)
        self.assertEqual(self.c_c.put(f"/api/library/docs/{doc_c}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)

        # B 没有该编号 → 取最早共享的 A（1.01m），同一编号只出现一本
        sc_b = personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p1["id"])
        self.assertEqual([ix.doc_id for ix in sc_b.indexes], [doc_a])
        self.assertEqual(sc_b.shared_uploaders, {doc_a: self.u_a["username"]})

        # B 自己也上传同一编号 DBJ 88-2024（宽 1.03m）→ 优先用 B 本人那本
        doc_b, _ = build_ready_doc(self.u_b["uid"], code="DBJ 88-2024", name="地方规范乙", width="1.03m")
        sc_b2 = personal_api.scope_for(self.u_b["uid"], "all", project_id=self.p1["id"])
        self.assertEqual([ix.doc_id for ix in sc_b2.indexes], [doc_b])
        self.assertEqual(sc_b2.shared_uploaders, {})

    def test_chat_clause_history_and_admin_with_shared_doc(self):
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="DBJ 77-2024", name="共享规范测试", width="1.00m")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)

        # 1. B 在项目窗口里问答 → 命中 A 的共享文件，加注与引用标签写 A 的用户名，不返回附图
        r = self._chat(self.c_b, project_id=self.p1["id"])
        self.assertEqual(r.status_code, 200)
        d = r.json()
        sid = d["session_id"]
        self.assertEqual(d["scope"], {"scope": "all", "personal_docs": 1})
        pc = next(c for c in d["citations"] if c["tier"] == "personal")
        self.assertEqual(pc["doc_id"], doc_a)
        self.assertEqual(pc["tier_labels"], [f"{self.u_a['username']} 上传的文件 · 未经校对 · 时效未知"])
        self.assertEqual(pc["figures"], [])
        self.assertEqual(pc["figure_urls"], [])
        self.assertIn(f"（{self.u_a['username']} 上传的文件 · 未经校对 · 时效未知）", d["answer"])
        expected_note = f"依据为 {self.u_a['username']} 上传的文件，未经校对，请核对原文"
        self.assertIn(f"（{expected_note}）", d["answer"])
        self.assertEqual([p["personal_note"] for p in d["structured"]["points"] if p["personal_note"]], [expected_note])

        # 2. B 在项目窗口按会话调用 GET /api/clause → 命中共享文件；不带 session_id → 规范未收录；外部成员传他人 session_id 被拒
        rc_proj = self.c_b.get("/api/clause", params={"standard": "DBJ 77-2024", "clause_id": "2.2.2", "session_id": sid}).json()
        self.assertEqual((rc_proj["status"], rc_proj["tier"], rc_proj["doc_id"]), ("找到", "personal", doc_a))
        self.assertEqual(rc_proj["tier_labels"], [f"{self.u_a['username']} 上传的文件 · 未经校对 · 时效未知"])
        self.assertIn(f"（{self.u_a['username']} 上传的文件 · 未经校对 · 时效未知）", rc_proj["answer"])
        rc_no_sid = self.c_b.get("/api/clause", params={"standard": "DBJ 77-2024", "clause_id": "2.2.2"}).json()
        self.assertEqual(rc_no_sid["status"], "规范未收录")
        c_out, _ = register_and_login("outsider")
        self.assertIn(c_out.get("/api/clause", params={"standard": "DBJ 77-2024", "clause_id": "2.2.2", "session_id": sid}).status_code, (403, 404))

        # 3. 历史 /turns 在共享有效时 source_deleted=False，取消共享后变为 source_deleted=True
        h1 = self.c_b.get(f"/api/session/{sid}/turns").json()["turns"][0]
        pc_h1 = next(c for c in h1["result"]["citations"] if c["tier"] == "personal")
        self.assertFalse(pc_h1["source_deleted"])
        self.assertTrue(pc_h1["quote"])

        # 4. 管理后台查看日志与导出：遮挡共享文件内容与上传人用户名；统计不新增共享展示
        turn_id = d["turn_id"]
        detail = admin_stats.log_detail(turn_id)
        self.assertTrue(detail["uses_personal"])
        self.assertTrue(detail["result"]["personal_hidden"])
        dump = json.dumps(detail, ensure_ascii=False)
        for secret in ("1.00m", "DBJ 77-2024", "共享规范测试", doc_a, self.u_a["username"]):
            self.assertNotIn(secret, dump, secret)
        self.assertIn("官方库规范对该项另有规定", detail["answer"])
        rows, _ = admin_stats.rows_for_export(admin_api.filters(uid=self.u_b["uid"]))
        exp = json.dumps(rows, ensure_ascii=False)
        for secret in ("1.00m", "DBJ 77-2024", "共享规范测试", doc_a, self.u_a["username"]):
            self.assertNotIn(secret, exp, secret)
        users_stats = {u["uid"]: u for u in admin_stats.users()}
        self.assertEqual(users_stats[self.u_b["uid"]]["personal_library"]["docs"], 0)
        self.assertEqual(users_stats[self.u_a["uid"]]["personal_library"]["docs"], 1)

        # 5. 取消共享后，B 刷新历史 → source_deleted=True；再在同窗口提问不再命中
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": []}).status_code, 200)
        h2 = self.c_b.get(f"/api/session/{sid}/turns").json()["turns"][0]
        pc_h2 = next(c for c in h2["result"]["citations"] if c["tier"] == "personal")
        self.assertEqual((pc_h2["source_deleted"], pc_h2["source_note"], pc_h2["quote"]), (True, "来源文件已删除", ""))
        d2 = self._chat(self.c_b, session_id=sid).json()
        self.assertEqual(d2["scope"], {"scope": "official", "personal_docs": 0})
        self.assertEqual({c["tier"] for c in d2["citations"]}, {"official"})

    def test_combined_note_own_and_shared_in_qa(self):
        # B 自己有一本 DBJ 71-2024，A 共享 DBJ 72-2024；要点同时引用本人与共享文件
        build_ready_doc(self.u_b["uid"], code="DBJ 71-2024", name="本人规范乙", width="1.05m")
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="DBJ 72-2024", name="共享规范甲", width="1.00m")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        d = self._chat(self.c_b, scope="personal", project_id=self.p1["id"], judge=judge_for_personal("combined")).json()
        expected = f"依据为你和 {self.u_a['username']} 上传的文件，未经校对，请核对原文"
        self.assertIn(f"（{expected}）", d["answer"])
        self.assertEqual(d["structured"]["points"][0]["personal_note"], expected)

    def test_shared_item_body_rewrites_you_uploaded_to_uploader(self):
        """替身 judge 输出"你上传的《名称》规定"：他人共享要点改为"<用户名> 上传的《名称》规定"，本人要点保留，无共享逐字节不变。"""
        doc_own, _ = build_ready_doc(self.u_b["uid"], code="DBJ 71-2024", name="本人规范乙", width="1.05m")
        doc_shared, _ = build_ready_doc(self.u_a["uid"], code="DBJ 72-2024", name="共享节能标准", width="1.00m")

        def judge_you_uploaded(system, user, schema, name, **kw):
            ev = json.loads(user.split("候选条文（本次唯一Evidence）：", 1)[1].strip())["evidence"]
            per = [e for e in ev if "来源=个人上传" in e["attributes"]]
            by_std = {}
            for e in per:
                sc = e["standard_code"]
                if sc not in by_std or "梯段净宽" in e["quote"]:
                    by_std[sc] = e
            items = [
                {"item_id": f"a{i}", "text": f"你上传的《{e['standard_name']}》规定住宅楼梯梯段净宽要求", "evidence_ids": [e["evidence_id"]]}
                for i, e in enumerate(by_std.values(), 1)
            ]
            out = {"answer_mode": "FULL", "coverage_ratio": 1, "supported_aspects": ["梯段净宽"], "missing_aspects": [],
                   "judge_reason": "替身", "final_answer": "由下游汇总节点生成。", "answer_items": items}
            return json.dumps(out, ensure_ascii=False), {"total_tokens": 0}

        # 1. 无共享时（只在非项目/无共享项目下）本人文件逐字节保留"你上传的《本人规范乙》"
        sc_no_share = personal_api.scope_for(self.u_b["uid"], "personal")
        sc_proj_no_share = personal_api.scope_for(self.u_b["uid"], "personal", project_id=self.p1["id"])
        with Stubs(judge=judge_you_uploaded):
            r_no_share = regulation_qa(QUESTION, personal=sc_no_share)
            r_proj_no_share = regulation_qa(QUESTION, personal=sc_proj_no_share)
        self.assertIn("你上传的《本人规范乙》规定", r_no_share["answer"])
        r_no_share.pop("latency_ms", None)
        r_proj_no_share.pop("latency_ms", None)
        r_no_share["trace"].pop("stages_ms", None)
        r_proj_no_share["trace"].pop("stages_ms", None)
        self.assertEqual(json.dumps(r_proj_no_share, ensure_ascii=False, sort_keys=True),
                         json.dumps(r_no_share, ensure_ascii=False, sort_keys=True))

        # 2. A 把《共享节能标准》共享到 P1，B 在项目窗口同时命中本人与共享文件：
        #    answer 与 structured.points 两条各自正确且一致
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_shared}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        d = self._chat(self.c_b, scope="personal", project_id=self.p1["id"], judge=judge_you_uploaded).json()
        want_shared = f"{self.u_a['username']} 上传的《共享节能标准》规定住宅楼梯梯段净宽要求"
        want_own = "你上传的《本人规范乙》规定住宅楼梯梯段净宽要求"
        self.assertIn(want_shared, d["answer"])
        self.assertIn(want_own, d["answer"])
        self.assertNotIn("你上传的《共享节能标准》", d["answer"])
        pts = {p["text"]: p["personal_note"] for p in d["structured"]["points"]}
        self.assertEqual(pts[want_shared], f"依据为 {self.u_a['username']} 上传的文件，未经校对，请核对原文")
        self.assertEqual(pts[want_own], "依据为你上传的文件，未经校对，请核对原文")

    def test_abolished_shared_and_own_doc_notices(self):
        # 1. 他人共享的整本废止文件 → "<用户名> 上传的…"
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="GB 50340-2003", name="老年人居住建筑设计标准", width="1.00m")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        d_shared = self._chat(self.c_b, scope="personal", project_id=self.p1["id"]).json()
        shared_notice = next(n for n in d_shared["deprecation_notices"] if n.get("tier") == "personal")
        self.assertTrue(shared_notice["text"].startswith(f"{self.u_a['username']} 上传的老年人居住建筑设计标准 GB 50340-2003 已整本废止"))
        self.assertEqual(d_shared["citations"][0]["tier_labels"][0], f"{self.u_a['username']} 上传的文件 · 未经校对 · 时效未知")

        # 2. 本人上传的整本废止文件 → "你上传的…"（逐字不变）
        d_own = self._chat(self.c_a, scope="personal").json()
        own_notice = next(n for n in d_own["deprecation_notices"] if n.get("tier") == "personal")
        self.assertTrue(own_notice["text"].startswith("你上传的老年人居住建筑设计标准 GB 50340-2003 已整本废止"))
        self.assertEqual(d_own["citations"][0]["tier_labels"][0], "你上传的文件 · 未经校对 · 时效未知")

    def test_my_rules_stays_own_scope_only(self):
        """我的规则一律只用本人范围（不使用项目共享文件），且账号制 users 表用户本人文件可正常命中。"""
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="DBJ 66-2024", name="项目规则规范", width="1.00m")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        # 成员 B 在评论起草与我的规则取文里均不使用他人共享文件
        self.assertEqual(my_rule_comments._candidates("按 DBJ 66-2024 第 2.2.2 条记为我的规则", self.u_b["uid"], Deadline(10)), [])
        self.assertEqual(my_rules.getter(self.u_b["uid"], {"tier": "personal"})("DBJ 66-2024", "2.2.2")["status"], "规范未收录")
        with store._lock, store._conn() as c:
            self.assertEqual(my_rules.getter(self.u_b["uid"], {"tier": "personal"}, connection=c)("DBJ 66-2024", "2.2.2")["status"], "规范未收录")
        # 上传者 A（真实账号制 users 表用户，无 invites 行）本人文件仍可在评论起草与我的规则中正常取文
        cands_a = my_rule_comments._candidates("按 DBJ 66-2024 第 2.2.2 条记为我的规则", self.u_a["uid"], Deadline(10))
        self.assertEqual(len(cands_a), 1)
        self.assertEqual((cands_a[0]["standard_code"], cands_a[0]["tier"]), ("DBJ 66-2024", "personal"))
        with store._lock, store._conn() as c:
            r_a = my_rules.getter(self.u_a["uid"], {"tier": "personal"}, connection=c)("DBJ 66-2024", "2.2.2")
        self.assertEqual((r_a["status"], r_a["tier"]), ("找到", "personal"))

    def test_own_doc_without_shares_citations_match_baseline_without_doc_id(self):
        """本人有个人库文件、项目里无共享时，pipeline 传给 audit 的引用列表不含 doc_id 且与无项目基准逐字段相同。"""
        build_ready_doc(self.u_a["uid"], code=B.CODE, name=B.NAME)
        sc_no_proj = personal_api.scope_for(self.u_a["uid"], "all")
        sc_in_proj = personal_api.scope_for(self.u_a["uid"], "all", project_id=self.p1["id"])
        seen = []
        orig_audit = pipeline.audit_mod.audit

        def spy_audit(judge_obj, citations, binding_errors, hits):
            seen.append(json.loads(json.dumps(citations, ensure_ascii=False)))
            return orig_audit(judge_obj, citations, binding_errors, hits)

        with Stubs(), mock.patch.object(pipeline.audit_mod, "audit", side_effect=spy_audit):
            res_no_proj = regulation_qa(QUESTION, personal=sc_no_proj)
            res_in_proj = regulation_qa(QUESTION, personal=sc_in_proj)
        self.assertEqual(len(seen), 2)
        self.assertTrue(any(c.get("tier") == "personal" for c in seen[1]))
        # 无共享时，传给 audit 的内部 citations 不附加 doc_id，且与无项目逐字段一致
        self.assertTrue(all("doc_id" not in c for c in seen[0]))
        self.assertTrue(all("doc_id" not in c for c in seen[1]))
        self.assertEqual(seen[1], seen[0])
        self.assertEqual(res_in_proj["citations"], res_no_proj["citations"])

    def test_byte_identical_regression_project_without_shares(self):
        """逐字节回归 1：有项目、项目里无共享，与官方 GOLDEN 及无项目基准完全相同。"""
        scope_proj_empty = personal_api.scope_for(self.u_b["uid"], None, project_id=self.p1["id"])
        self.assertEqual(scope_proj_empty.scope, "official")
        self.assertFalse(scope_proj_empty.active)
        self.assertEqual(scope_proj_empty.shared_uploaders, {})
        with mock.patch.object(psearch, "merged_search", side_effect=AssertionError("无共享时不应走合并检索")):
            self.assertEqual(S.run(lambda q: regulation_qa(q, personal=scope_proj_empty)), GOLDEN)
        # A 自己有文件但未共享到 P1：在 P1 里与不在项目里的 scope、回答、接口返回逐字节相同
        build_ready_doc(self.u_a["uid"], code=B.CODE, name=B.NAME)
        sc_no_proj = personal_api.scope_for(self.u_a["uid"], "all")
        sc_in_proj = personal_api.scope_for(self.u_a["uid"], "all", project_id=self.p1["id"])
        self.assertEqual(sc_in_proj._docs, sc_no_proj._docs)
        self.assertEqual(sc_in_proj.shared_uploaders, {})
        with Stubs():
            res_no_proj = regulation_qa(QUESTION, personal=sc_no_proj)
            res_in_proj = regulation_qa(QUESTION, personal=sc_in_proj)
        res_no_proj.pop("latency_ms", None)
        res_in_proj.pop("latency_ms", None)
        res_no_proj["trace"].pop("stages_ms", None)
        res_in_proj["trace"].pop("stages_ms", None)
        self.assertEqual(json.dumps(res_in_proj, ensure_ascii=False, sort_keys=True),
                         json.dumps(res_no_proj, ensure_ascii=False, sort_keys=True))

    def test_byte_identical_regression_shared_exists_but_window_outside_project(self):
        """逐字节回归 2：项目里有共享，但当前窗口不在项目里，与 GOLDEN 完全相同。"""
        doc_a, _ = build_ready_doc(self.u_a["uid"], code="DBJ 55-2024", name="仅项目内共享规范")
        self.assertEqual(self.c_a.put(f"/api/library/docs/{doc_a}/shares", json={"project_ids": [self.p1["id"]], "confirm": True}).status_code, 200)
        # B 不在项目里的窗口
        sc_outside = personal_api.scope_for(self.u_b["uid"], None)
        self.assertEqual(sc_outside.scope, "official")
        self.assertFalse(sc_outside.active)
        self.assertEqual(sc_outside.indexes, [])
        with mock.patch.object(psearch, "merged_search", side_effect=AssertionError("非项目窗口不应走合并检索")):
            self.assertEqual(S.run(lambda q: regulation_qa(q, personal=sc_outside)), GOLDEN)
        # 通过 /api/chat 不带 project_id 调用同样不命中共享文件
        d = self._chat(self.c_b).json()
        self.assertEqual(d["scope"], {"scope": "official", "personal_docs": 0})
        self.assertEqual({c["tier"] for c in d["citations"]}, {"official"})
        self.assertNotIn(doc_a, json.dumps(d, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
