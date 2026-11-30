# -*- coding: utf-8 -*-
"""废止链路单元测试：
1. Library.reverse_replacements 反查（整条替代 / 部分对应不出 / 部分款废止不出 / 待确认不出 / 多条旧条文）；
2. summary.deprecation_notices 与 render_clause 反向说明固定写法、新建【废止提示】段、去重（同一旧条文只说一次、不与正向提示重复）、kind='reverse'；
3. 没有相关数据时逐字节不变；
4. 多轮中不被已废止规范卡住（原话未提但改写带入 → 去掉并重试一次且计入预算；原话直接提 → 行为不变）。

全部使用替身或临时小库，不调用模型。
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_abolish_reverse.db"))

from agent import core, glm, memory, project, render, store, tools  # noqa: E402
from retrieval import clause_tools, config, library  # noqa: E402
from retrieval.qa import audit, summary  # noqa: E402
from retrieval.v2tools import common, store as v2store  # noqa: E402

core.PREFETCH = False

_FULL_LIB = (Path(__file__).resolve().parents[2] / "retrieval_migration/v2/规范库/GB50016-2014/校对库.txt").is_file()


def _make_mini_library(tmp_dir, include_old_records=True, extra_table=()):
    """构造不依赖内部全文的迷你规范库，用于离线与公开库回归验证。"""
    root = Path(tmp_dir)
    libdir = root / "规范库"
    catalog = [
        {"规范名称": "现行测试规范", "规范编号": "GB 95001-2025", "目录": "GB95001-2025",
         "记录ID前缀": "D01", "状态": "现行有效", "是否参与问答检索": True, "页码说明": "", "章节目录": []},
        {"规范名称": "旧测试规范", "规范编号": "GB 90001-2011", "目录": "GB90001-2011",
         "记录ID前缀": "D02", "状态": "现行有效", "是否参与问答检索": True, "页码说明": "", "章节目录": [],
         **({"本地已生成": False} if not include_old_records else {})},
        {"规范名称": "旧普通现行规范", "规范编号": "GB 95002-2020", "目录": "GB95002-2020",
         "记录ID前缀": "D03", "状态": "现行有效", "是否参与问答检索": True, "页码说明": "", "章节目录": []},
        {"规范名称": "老年人居住建筑设计规范", "规范编号": "GB 50340-2016", "目录": "GB50340-2016",
         "记录ID前缀": "D10", "状态": "已废止", "是否参与问答检索": False, "页码说明": "", "章节目录": [],
         "废止信息": {"范围": "整本", "被哪本规范废止": "GB 55038-2025", "自何日起": "2025-05-01"}},
    ]
    libdir.mkdir(parents=True, exist_ok=True)
    (libdir / "规范清单.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    table = [
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.1", "废止范围": "全条",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "已确认",
         "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.1", "记录ID": "D01.C.2.0.1"}]},
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.2", "废止范围": "全条",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "已确认",
         "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.1", "记录ID": "D01.C.2.0.1"}]},
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.3", "废止范围": "全条",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "已确认",
         "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.2", "记录ID": "D01.C.2.0.2", "部分对应": True}]},
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.4", "废止范围": "全条",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": library.PENDING,
         "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.3", "记录ID": "D01.C.2.0.3"}]},
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.5", "废止范围": "第1款",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "已确认",
         "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.4", "记录ID": "D01.C.2.0.4"}]},
        {"原规范编号": "GB 90001-2011", "原条文号": "1.0.6", "废止范围": "全条",
         "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "确认无对应",
         "对应条文": []},
        *extra_table,
    ]
    (libdir / "替代对照表.json").write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")

    def rec(std, cid, text, mandatory="全部条文强制"):
        r = {k: "无" for k in common.FIELDS}
        r.update({"记录ID": f"{std['记录ID前缀']}.C.{cid}", "规范名称": std["规范名称"], "规范编号": std["规范编号"],
                  "资料类型": "规范条文", "条文号": cid, "PDF文件页码": "5", "分段": "1/1", "文字差异待复核": "0处",
                  "表格或公式版面": "普通文字", "源文件状态": std["状态"], "强制性标注": mandatory,
                  "原文文字": f"{cid} {text}"})
        return r

    records = {}
    for cid in ("2.0.1", "2.0.2", "2.0.3", "2.0.4"):
        r = rec(catalog[0], cid, f"现行要求 {cid}。")
        records[r["记录ID"]] = r
    r_plain = rec(catalog[2], "3.0.1", "普通现行条文要求。")
    records[r_plain["记录ID"]] = r_plain
    if include_old_records:
        for cid in ("1.0.1", "1.0.2", "1.0.3", "1.0.4", "1.0.6"):
            r = rec(catalog[1], cid, f"旧条文 {cid}。", "原强制性条文已废止；依据GB 95001-2025，自2025-05-01起")
            records[r["记录ID"]] = r
        r_p = rec(catalog[1], "1.0.5", "旧条文 1.0.5。", "第1款原强制性条文已废止；依据GB 95001-2025，自2025-05-01起；其余各款现行有效")
        records[r_p["记录ID"]] = r_p

    source = root / "source.txt"
    source.write_text(v2store.merged_text(records), encoding="utf-8")
    with mock.patch.object(library, "LIB_DIR", libdir), mock.patch.object(config, "SOURCE_TXT", source):
        return library.Library()


class TestReverseLookupSynthetic(unittest.TestCase):
    """不依赖内部规范全文的反向查询、渲染与去重测试。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = _make_mini_library(self.tmp.name, include_old_records=False)

    def test_reverse_lookup_filters(self):
        # 整条替代 + 多条旧条文
        revs = self.lib.reverse_replacements("GB 95001-2025", "2.0.1")
        self.assertEqual([x["clause_id"] for x in revs], ["1.0.1", "1.0.2"])
        self.assertEqual(revs[0]["standard_code"], "GB 90001-2011")
        self.assertEqual(revs[0]["standard_name"], "旧测试规范")
        self.assertEqual((revs[0]["basis"], revs[0]["date"]), ("GB 95001-2025", "2025-05-01"))
        # 部分对应不出
        self.assertEqual(self.lib.reverse_replacements("GB 95001-2025", "2.0.2"), [])
        # 待项目开发者确认不出
        self.assertEqual(self.lib.reverse_replacements("GB 95001-2025", "2.0.3"), [])
        # 部分款废止不出
        self.assertEqual(self.lib.reverse_replacements("GB 95001-2025", "2.0.4"), [])
        # 无替代关系不出
        self.assertEqual(self.lib.reverse_replacements("GB 95002-2020", "3.0.1"), [])
        # 整本已废止规范不出
        self.assertEqual(self.lib.reverse_replacements("GB 50340-2016", "1.0.1"), [])

    def test_summary_creates_section_and_deduplicates(self):
        # 旧规范本地未生成（无正向废止提示），问答引用现行条文时新建【废止提示】并写入 kind='reverse'
        with mock.patch.object(summary, "get_library", return_value=self.lib), \
                mock.patch.object(audit, "check_citation", return_value={"citation_id": "c1", "passed": True, "record_id": "D01.C.2.0.1",
                                                                         "pdf_page": "5", "figures": [], "layout": False}):
            cite = {"citation_id": "c1", "standard_name": "现行测试规范", "standard_code": "GB 95001-2025",
                    "clause_id": "2.0.1", "quote": "现行要求 2.0.1。"}
            judge = {"answer_mode": "FULL", "missing_aspects": [],
                     "answer_items": [{"item_id": "a1", "text": "应满足要求。", "citation_ids": ["c1"]}]}
            checks = [audit.check_citation(cite)]
            out = summary.summarize(judge, [cite], [], checks)
        self.assertIn("【废止提示】", out["answer"])
        self.assertEqual(len(out["deprecation_notices"]), 2)
        self.assertTrue(all(n["kind"] == "reverse" for n in out["deprecation_notices"]))
        self.assertEqual(
            out["deprecation_notices"][0]["text"],
            "原《旧测试规范》GB 90001-2011 第 1.0.1 条已废止（依据 GB 95001-2025，自 2025-05-01 起），现由 GB 95001-2025 第 2.0.1 条替代。",
        )
        self.assertIn(out["deprecation_notices"][0]["text"], out["answer"])
        self.assertIn(out["deprecation_notices"][1]["text"], out["answer"])

    def test_summary_same_old_clause_only_once(self):
        # 同一旧条文 1.0.7 同时被 2.0.5 和 2.0.6 替代，且两个现行条文都被引用时，只说一次
        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        extra = [{"原规范编号": "GB 90001-2011", "原条文号": "1.0.7", "废止范围": "全条",
                  "废止依据": "GB 95001-2025", "废止日期": "2025-05-01", "状态": "已确认",
                  "对应条文": [{"规范编号": "GB 95001-2025", "条文号": "2.0.1", "记录ID": "D01.C.2.0.1"},
                               {"规范编号": "GB 95001-2025", "条文号": "2.0.2", "记录ID": "D01.C.2.0.2"}]}]
        lib2 = _make_mini_library(tmp2.name, include_old_records=False, extra_table=extra)
        cites = [
            {"citation_id": "c1", "standard_name": "现行测试规范", "standard_code": "GB 95001-2025", "clause_id": "2.0.1", "quote": "a"},
            {"citation_id": "c2", "standard_name": "现行测试规范", "standard_code": "GB 95001-2025", "clause_id": "2.0.2", "quote": "b"},
        ]
        notices = summary.deprecation_notices(cites, lib2)
        hits_107 = [n for n in notices if n["clause_ids"] == ["1.0.7"]]
        self.assertEqual(len(hits_107), 1)
        self.assertEqual(hits_107[0]["kind"], "reverse")

    def test_summary_no_duplicate_with_forward_notice(self):
        # 当旧规范在库中存在、正向废止提示已包含该对（旧条文 → 现行条文）时，不再重复添加反向提示
        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        lib_with_old = _make_mini_library(tmp2.name, include_old_records=True)
        cites = [{"citation_id": "c1", "standard_name": "现行测试规范", "standard_code": "GB 95001-2025",
                  "clause_id": "2.0.1", "quote": "现行要求 2.0.1。"}]
        notices = summary.deprecation_notices(cites, lib_with_old)
        self.assertEqual(len(notices), 1)
        self.assertNotIn("kind", notices[0])
        self.assertEqual(notices[0]["clause_ids"], ["1.0.1", "1.0.2"])

    def test_get_clause_and_render_reverse(self):
        with mock.patch.object(clause_tools, "get_library", return_value=self.lib), \
                mock.patch.object(library, "get_library", return_value=self.lib):
            r = clause_tools.get_clause("GB 95001-2025", "2.0.1")
            rendered = render.render_clause(r)
            r_plain = clause_tools.get_clause("GB 95002-2020", "3.0.1")
            rendered_plain = render.render_clause(r_plain)
        self.assertIn("deprecation_notices", r)
        self.assertEqual(len(r["deprecation_notices"]), 2)
        self.assertTrue(all(n["kind"] == "reverse" for n in r["deprecation_notices"]))
        self.assertIn("【废止提示】", rendered)
        self.assertIn(
            "- 原《旧测试规范》GB 90001-2011 第 1.0.1 条已废止（依据 GB 95001-2025，自 2025-05-01 起），现由 GB 95001-2025 第 2.0.1 条替代。",
            rendered,
        )
        # 没有相关数据时：get_clause 不新增字段、render_clause 不出现【废止提示】
        self.assertNotIn("deprecation_notices", r_plain)
        self.assertNotIn("【废止提示】", rendered_plain)

    def test_byte_for_byte_invariant_without_reverse_data(self):
        """引用的条文都不是任何已废止条文的整条替代且无多轮已废止上下文时，结果与改前逐字节一致。"""
        cite = {"citation_id": "c1", "standard_name": "旧普通现行规范", "standard_code": "GB 95002-2020",
                "clause_id": "3.0.1", "quote": "普通现行条文要求。"}
        check = {"citation_id": "c1", "passed": True, "record_id": "D03.C.3.0.1", "pdf_page": "5", "figures": [], "layout": False}
        judge = {"answer_mode": "FULL", "missing_aspects": [],
                 "answer_items": [{"item_id": "a1", "text": "应符合普通现行条文。", "citation_ids": ["c1"]}]}
        with mock.patch.object(summary, "get_library", return_value=self.lib):
            out = summary.summarize(judge, [cite], [], [check])
        expected_answer = (
            "【简要回答】\n\n"
            "1. 应符合普通现行条文。 [c1]\n\n"
            "【规范依据】\n\n"
            "[c1]《旧普通现行规范》GB 95002-2020，条文 3.0.1\n"
            "“普通现行条文要求。”\n"
            "原文定位：D03.C.3.0.1；PDF文件页码：5"
        )
        self.assertEqual(out["answer"], expected_answer)
        self.assertEqual(out["deprecation_notices"], [])

    def test_core_chat_byte_invariant_without_reverse_or_deprecated(self):
        """调度层无反向说明与已废止上下文时，回答正文、结构化字段与写库 full_json 与改前一致。"""
        qa_res = {
            "status": "ok", "answer_mode": "FULL", "route": "DIRECT_RETRIEVAL",
            "answer": "【简要回答】\n\n1. 应符合普通现行条文。 [c1]\n\n【规范依据】\n\n[c1] 原文",
            "citations": [{"citation_id": "c1", "standard_code": "GB 95002-2020", "standard_name": "旧普通现行规范",
                           "clause_id": "3.0.1", "quote": "普通现行条文要求。", "used": True,
                           "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [],
            "clarification": {}, "trace": {"tokens": 10, "stages_ms": {}},
        }
        with mock.patch.object(library, "get_library", return_value=self.lib), \
                mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "普通现行条文有什么要求"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", return_value=qa_res):
            out = core.chat("inv-chat", "普通现行条文有什么要求")
        self.assertEqual(out["answer"], qa_res["answer"])
        self.assertEqual(out["deprecation_notices"], [])
        self.assertEqual(out["structured"], {
            "kind": "qa", "prefix": "",
            "points": [{"text": "应符合普通现行条文。", "cites": ["c1"], "abolished_cites": [],
                        "pending": [], "personal_note": "", "no": 1}],
            "folded_count": 0, "plain": "",
            "unconfirmed": {"missing": [], "failed": [], "limited_note": False},
            "reasons": [], "error": False,
        })
        saved = store.turns("inv-chat")[0]
        self.assertEqual(json.loads(saved["full_json"])["answer"], qa_res["answer"])
        self.assertEqual(json.loads(saved["full_json"])["deprecation_notices"], [])


@unittest.skipUnless(_FULL_LIB, "公开仓库不含规范全文")
class TestReverseLookupOfficialData(unittest.TestCase):
    """基于真实规范库与替代对照表的反查与条文直查验证。"""

    @classmethod
    def setUpClass(cls):
        cls.lib = library.official_library()

    def test_official_reverse_cases(self):
        # 1 对多反向（GB 55038-2025 4.2.2 整条替代 GB 50096-2011 6.3.1, 6.3.2, 6.3.5）
        revs = self.lib.reverse_replacements("GB 55038-2025", "4.2.2")
        self.assertEqual([x["clause_id"] for x in revs], ["6.3.1", "6.3.2", "6.3.5"])
        # 部分对应不出（GB 50016 3.4.1 -> GB 55037 3.1.3 为部分对应，而整条替代的 GB 50067 4.2.5 正常出现）
        revs_313 = [(x["standard_code"], x["clause_id"]) for x in self.lib.reverse_replacements("GB 55037-2022", "3.1.3")]
        self.assertNotIn(("GB 50016-2014（2018年版）", "3.4.1"), revs_313)
        self.assertIn(("GB 50067-2014", "4.2.5"), revs_313)
        # 部分款废止不出（GB 50016 7.3.5 第2、3、4款废止 -> GB 55037 2.2.8）
        self.assertEqual(self.lib.reverse_replacements("GB 55037-2022", "2.2.8"), [])
        # 全条废止且已确认（GB 50016 5.5.18, 5.5.30 -> GB 55037 7.1.4）
        revs_714 = self.lib.reverse_replacements("GB 55037-2022", "7.1.4")
        self.assertEqual([(x["standard_code"], x["clause_id"]) for x in revs_714],
                         [("GB 50016-2014（2018年版）", "5.5.18"), ("GB 50016-2014（2018年版）", "5.5.30")])

    def test_get_clause_official_reverse_render(self):
        r = clause_tools.get_clause("GB 55038-2025", "4.2.2")
        self.assertEqual(len(r["deprecation_notices"]), 3)
        self.assertTrue(all(n["kind"] == "reverse" for n in r["deprecation_notices"]))
        text = render.render_clause(r)
        self.assertIn("【废止提示】", text)
        for cid in ("6.3.1", "6.3.2", "6.3.5"):
            self.assertIn(
                f"原《住宅设计规范》GB 50096-2011 第 {cid} 条已废止（依据 GB 55038-2025，自 2025-05-01 起），现由 GB 55038-2025 第 4.2.2 条替代。",
                text,
            )


def _tool_msg(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def _qa_deprecated():
    return {"status": "ok", "answer_mode": "DEPRECATED", "route": "CLARIFY",
            "answer": "【回答】\n\n《老年人居住建筑设计规范》GB 50340-2016 已废止。",
            "clarification": {"message": "《老年人居住建筑设计规范》GB 50340-2016 已废止。", "missing_information": []},
            "citations": [], "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [],
            "trace": {"tokens": 3, "stages_ms": {}}}


def _qa_full():
    return {"status": "ok", "answer_mode": "FULL", "route": "DIRECT_RETRIEVAL",
            "answer": "【简要回答】\n\n1. 住宅公共走道净宽应符合现行规范。 [c1]\n\n【规范依据】\n\n[c1] 原文",
            "citations": [{"citation_id": "c1", "used": True, "figures": [], "related_appendices": []}],
            "deprecation_notices": [], "outline": [], "folded_groups": [], "folded_items": [],
            "clarification": {}, "trace": {"tokens": 10, "stages_ms": {}}}


class TestMultiTurnDeprecatedRetry(unittest.TestCase):
    """第二部分：多轮中不被已废止规范卡住。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = _make_mini_library(self.tmp.name, include_old_records=False)

    def _run_turn(self, sid, message, rewritten, tool_side_effect):
        with mock.patch.object(library, "get_library", return_value=self.lib), \
                mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": rewritten}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", side_effect=tool_side_effect) as ex:
            return core.chat(sid, message), ex

    def test_rewrite_only_abolished_retries_once_and_answers_current(self):
        # 第1轮：问已废止规范（原话直接提及）
        out1, ex1 = self._run_turn(
            "dep-q048",
            "老年人居住建筑设计规范里，公用走廊宽度要求是多少？",
            "老年人居住建筑设计规范中公用走廊宽度要求是多少？",
            [_qa_deprecated()],
        )
        self.assertEqual(out1["answer_mode"], "DEPRECATED")
        self.assertEqual(ex1.call_count, 1)

        # 第2轮：原话未提已废止规范，但调度改写带入了旧规范名与编号
        out2, ex2 = self._run_turn(
            "dep-q048",
            "那现在住宅的公共走廊宽度按什么规范？要求多少？",
            "《老年人居住建筑设计规范》（GB 50340-2016）已废止，现在住宅的公共走廊宽度按什么规范？要求多少？",
            [_qa_deprecated(), _qa_full()],
        )
        self.assertEqual(ex2.call_count, 2)
        retried_q = ex2.call_args_list[1][0][1]["question"]
        self.assertNotIn("老年人居住建筑设计规范", retried_q)
        self.assertNotIn("50340", retried_q)
        self.assertIn("住宅的公共走廊宽度按什么规范", retried_q)
        self.assertEqual(out2["answer_mode"], "FULL")
        self.assertEqual(out2["rewritten_question"], retried_q)
        self.assertEqual(out2["tokens"]["tool"], 13)
        self.assertEqual([t["by"] if "by" in t else "dispatch" for t in out2["tools"]],
                         ["dispatch", "deprecated_rewrite_retry"])

    def test_direct_abolished_question_unchanged(self):
        # Q049 / Q050 类：原话直接提旧规范名称或编号，不去掉、不重试
        for msg in (
            "老年人居住建筑设计规范中，电梯配置有什么要求？",
            "老年人住宅的公用走廊宽度，按GB 50340-2016要求是多少？",
            "按 ＧＢ５０３４０ 走廊宽度是多少？",
        ):
            out, ex = self._run_turn("dep-direct-" + str(hash(msg)), msg, msg, [_qa_deprecated()])
            self.assertEqual(out["answer_mode"], "DEPRECATED")
            self.assertEqual(ex.call_count, 1)

    def test_retry_at_most_once(self):
        # 先跑第 1 轮使会话进入多轮状态；第 2 轮即使重试后仍返回 DEPRECATED，也只重试一次，不循环
        self._run_turn("dep-once", "GB 50340-2016 走廊宽度", "GB 50340-2016 走廊宽度", [_qa_deprecated()])
        out, ex = self._run_turn(
            "dep-once",
            "那现在住宅的公共走廊按什么规范？",
            "《老年人居住建筑设计规范》废止后，住宅公共走廊按什么规范？",
            [_qa_deprecated(), _qa_deprecated()],
        )
        self.assertEqual(ex.call_count, 2)
        self.assertEqual(out["answer_mode"], "DEPRECATED")

    def test_retry_respects_time_budget(self):
        # 先跑第 1 轮进入多轮；第 2 轮初次执行耗尽可重试窗口，剩余时间扣掉 FALLBACK_RESERVE_S 不足 MIN_QA_S 时不重试 regulation_qa，直接走 code_fallback
        self._run_turn("dep-budget", "GB 50340-2016 走廊宽度", "GB 50340-2016 走廊宽度", [_qa_deprecated()])

        def fake_exec(name, args, *a, **kw):
            if name == "regulation_qa":
                time.sleep(0.35)
                return _qa_deprecated()
            return {"query": args["query"], "results": [{"standard_name": "住宅项目规范", "standard_code": "GB 95001-2025",
                                                         "clause_id": "2.0.1", "text": "2.0.1 走廊",
                                                         "deprecation": {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""},
                                                         "figures": [], "page": ""}], "filtered": []}

        with mock.patch.object(library, "get_library", return_value=self.lib), \
                mock.patch.object(core, "TURN_BUDGET_S", 11.2), \
                mock.patch.object(core, "FALLBACK_RESERVE_S", 8.0), \
                mock.patch.object(core, "MIN_DISPATCH_S", 0.0), \
                mock.patch.object(glm, "chat", return_value=(_tool_msg("regulation_qa", {"question": "GB 50340-2016 住宅公共走廊"}), {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)), \
                mock.patch.object(memory, "extract", return_value=([], None)), \
                mock.patch.object(tools, "execute", side_effect=fake_exec) as ex:
            out = core.chat("dep-budget", "那现在住宅的公共走廊按什么规范？")
        self.assertEqual([c[0][0] for c in ex.call_args_list], ["regulation_qa", "search_clauses"])
        self.assertEqual(out["answer_mode"], "SEARCH")
        self.assertEqual(out["fallback_from"], "regulation_qa")

    def test_business_term_not_treated_as_abolished_standard(self):
        # 仅谈"老年人居住建筑"业务对象，不算提到《老年人居住建筑设计规范》
        self.assertFalse(core._mentions_deprecated("老年人居住建筑有哪些无障碍要求？", self.lib.deprecated_standards()))
        self.assertTrue(core._mentions_deprecated("《老年人居住建筑设计规范》有哪些要求？", self.lib.deprecated_standards()))
