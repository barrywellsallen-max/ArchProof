"""短结论只改变展示字段；开发集与既有返回回归。"""
import copy
import hashlib
import json
import re
import unittest
from pathlib import Path

import tests.unit
from drawing import libredwg
from drawing.rules import collect_issues, run_rules
from drawing.rules.common import Premise, item, rule_result
from drawing.rules.r_doors import door_brief
from drawing.rules.brief import ante_brief, room_notes, short_brief, unit_brief


def without_brief(node):
    if isinstance(node, dict):
        return {k: without_brief(v) for k, v in node.items()
                if k != "brief" and not (k == "notes" and "brief" in node)}
    if isinstance(node, list):
        return [without_brief(v) for v in node]
    return node


class TestFindingBrief(unittest.TestCase):
    def test_golden_only_adds_presentation_fields(self):
        golden = Path(__file__).with_name("stage5_single_member_golden.json")
        if not golden.is_file():
            self.skipTest("公开副本没有内部黄金文件")
        payload = without_brief(json.loads(golden.read_text(encoding="utf-8")))
        # 改前原黄金规范化序列化的散列；保留既有规则级 notes。
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), "159b9379dd0144d24163971d99e45fb3431e61437aceea65f4647218af4493a5")

    def test_source_labels(self):
        self.assertEqual(room_notes({"conf": "中"}, "建议"), ["原判 建议·推测封顶", "类别为推测"])
        self.assertEqual(room_notes({"ai_evidence": ["床"]}), ["类别 AI 推断"])

    def test_door_branches(self):
        self.assertEqual(door_brief("户门", {"width_mm": 800}, "新建", set(), None), "户门 800 mm，小于 900 mm")
        self.assertEqual(door_brief("厨房门", {"width_mm": 700}, "新建", None, None), "厨房门 700 mm，小于推荐 800 mm")
        self.assertEqual(door_brief("卫生间门", {"width_mm": 800}, "新建", set(), None), "卫生间门 800 mm，一侧为推测")
        self.assertEqual(door_brief("卧室门", {"width_mm": 900}, "新建", None, 800), "门块宽与墙洞宽不一致")

    def test_confirmation_notes_and_merge(self):
        it = item("门", "问题", "原文完整保留", brief="门宽不足", notes=[], user_basis="门的两侧", object_id="door-1")
        self.assertEqual(it["notes"], ["依据你的确认"])
        edited = item("房间", "需核对", "依据你修改的边界", brief="面积口径待核", user_basis="修改的边界")
        self.assertEqual(edited["notes"], [])
        issues = collect_issues([rule_result("R4", "门宽", [it])])
        self.assertEqual(issues[0]["brief"], "门宽不足")
        self.assertEqual(issues[0]["members"][0]["notes"], ["依据你的确认"])

    def test_shared_viewer_rewrites_brief_and_notes(self):
        from agent.collab import AttrCtx
        ctx = AttrCtx("b", {"a": "设计甲"}, default={"c": ["a"]})
        got = ctx.tree({"brief": "依据你的确认", "notes": ["依据你的确认"]})
        self.assertEqual(got, {"brief": "依据 设计甲 的确认", "notes": ["依据 设计甲 的确认"]})

    def test_short_side_and_unit_phrases(self):
        r = {"outline": [[0, 0], [3000, 0], [3000, 4000], [0, 4000]]}
        self.assertEqual(short_brief(r, {"combined": True}, 3, 2.4, .05), ("量不出卧室短边净宽", ["含衣帽间等"]))
        meta = {"floors_apart": False, "missing": ["厨房"], "waive_used": False}
        self.assertEqual(unit_brief(meta, 30, {}, set(), "问题"), ("套内没有厨房", []))
        meta = {"floors_apart": False, "missing": [], "waive_used": False,
                "only_living_triggered": False, "only_living": False}
        self.assertEqual(unit_brief(meta, 100, {"normal_min_m2": 30, "minimal_min_m2": 22}, {"起居室"}, "需核对"), ("套型用途或面积口径待核", []))

    @unittest.skipUnless(libredwg.available() and (Path(__file__).resolve().parents[2] / "eval/drawing_eval.py").is_file(), "需要 LibreDWG 与六份开发集原图")
    def test_all_six_originals(self):
        from eval.drawing_eval import ORIGINALS
        from drawing.pipeline import analyze
        from drawing.rules.r_batch2 import consistency
        root = Path(__file__).resolve().parents[2] / "tests/drawing/开发集原图"
        observed = []
        for stem in ORIGINALS.values():
            with self.subTest(drawing=stem):
                a = analyze(root / (stem + ".dwg"), plan_ai=False)
                res = run_rules(a, Premise())
                if stem == ORIGINALS["D2"]:
                    from drawing.worker import compact
                    fixture = json.loads((root.parents[2] / "web/e2e/fixtures/finding-brief-real.json").read_text(encoding="utf-8"))
                    self.assertEqual(fixture["sha256"], hashlib.sha256((root / (stem + ".dwg")).read_bytes()).hexdigest())
                    compacted = compact(a, copy.deepcopy(res))
                    expected = {it["anno"]["code"]: {k: it[k] for k in ("brief", "notes", "finding")}
                                for b in compacted["rules"] + compacted["consistency"]["sections"]
                                for it in b["items"] if it.get("anno")}
                    self.assertEqual(fixture["rows"], expected)
                for rule in res["rules"] + consistency(a)["sections"]:
                    for it in rule["items"]:
                        if it["status"] not in ("问题", "建议", "需核对"):
                            continue
                        self.assertTrue(it.get("brief"), (rule["id"], it))
                        self.assertLessEqual(len(it["brief"]), 24, it)
                        self.assertFalse(re.search(r"第\s*\d+(?:\.\d+)+\s*条", it["brief"]))
                        self.assertFalse(it["brief"].startswith(("请核对", "需核对")))
                        self.assertLessEqual(len(it["notes"]), 4)
                        self.assertTrue(all(len(n) <= 10 for n in it["notes"]), it)
                        observed.append(it)
        # 已确认对照表作为独立期望来源，逐行抽例验证，不从实现生成期望。
        spec = root.parents[2] / "docs/图纸结论短句对照_20261203.md"
        for line in spec.read_text(encoding="utf-8").splitlines():
            cells = [x.strip() for x in line.split("|")[1:-1]]
            if len(cells) != 5 or cells[1] not in ("问题", "建议", "需核对"):
                continue
            for phrase in cells[3].split(" / "):
                pattern = re.escape(phrase).replace("N", r"[0-9.]+")
                matches = [it for it in observed if re.fullmatch(pattern, it["brief"])]
                self.assertTrue(matches, (cells[0], phrase))
                tags = re.findall(r"`([^`]+)`", cells[4])
                # “或”表示来源二选一；标为有时的附加标签允许分布在不同对象。
                actual = {n for it in matches for n in it["notes"]}
                if " 或 " in cells[4]:
                    self.assertTrue(actual.intersection(tags), (phrase, actual))
                else:
                    for tag in tags:
                        if "…" in tag:
                            self.assertTrue(any(n.startswith(tag.split("…")[0]) for n in actual), (phrase, tag))
                        else:
                            self.assertIn(tag, actual, phrase)
