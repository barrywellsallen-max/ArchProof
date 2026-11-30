# -*- coding: utf-8 -*-
"""重新检查的一致性（10/23，截图 13c：只改 2 层层高，助手却列出 R3"通过 → 问题"）。

原因是版本比对的键：同一句说明产生的"扶手高度""水平段栏杆高度"两个检查项 object_id 相同，按 object_id 比对时错配。
本测试对开发集全部图纸（原图与埋错）：
- 空修正（修正值等于原识别值 / 前提不变）重新判定，所有检查项与 version 0 一致；
- 每类修正（层高、楼面标高、建筑高度、门类别、楼梯类别、楼梯类型前提）只改变依赖该字段的规则，其余检查项的结论、object_id、位置、发现不变；
- "问题数变化"与"结论变化的检查项"（drawing.rules.compare.diff）逐项相加能对上；
- 原始判定与重新检查走同一入口（drawing.worker.judge），读图明细经 JSON 往返前后判定一致。
只在本机有 LibreDWG 与开发集图纸时运行。
"""
import json
import unittest
from pathlib import Path

from drawing import libredwg
from drawing.rules.compare import counts_from_changes, diff, keyed_items
from drawing.rules.corrections import USER_NOTE, merge, validate
from drawing.worker import judge

ROOT = Path(__file__).resolve().parents[1] / "drawing"
DIRS = [ROOT / "开发集原图", ROOT / "开发集埋错"]
FILES = [f for d in DIRS if d.exists() for f in sorted(d.glob("*.dwg"))]
PREMISE = {"stair_type": "不确定", "project": "新建", "urban": True, "building_type": "住宅"}
# 修正字段 → 依赖它的规则（据各规则代码读取 analysis["user"] 的位置）
DEPS = {"storey_heights": {"R1"}, "floor_elevs": {"R1", "R6", "R7"}, "building_height_m": {"R6", "R13"}, "door_category": {"R4"},
        "stair_kind": {"R5", "R6"}, "stair_type": {"R3", "R4", "R5", "R6", "R7", "R13", "R14", "R15", "R16"}}


def fingerprint(it):
    return (it["status"], it.get("object_id"), json.dumps(it.get("location") or {}, sort_keys=True, ensure_ascii=False), it["finding"])


@unittest.skipUnless(libredwg.available() and FILES, "本机没有 LibreDWG 或开发集图纸")
class TestRecheckConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from drawing.pipeline import analyze
        cls.cases = []
        for f in FILES:
            a = analyze(str(f))
            text = json.dumps(a, ensure_ascii=False, default=str)
            v0, a_json = judge(text, PREMISE)
            cls.cases.append((f"{f.parent.name}/{f.name}", a, text, a_json, v0))

    def recheck(self, text, a_json, corr):
        merged = merge({}, validate(corr, a_json))
        return judge(text, PREMISE, merged)[0]

    def check_only(self, name, v0, v1, allowed, what):
        d = diff(v0, v1)
        rules = {c["rule_id"] for c in d["changed"]}
        self.assertTrue(rules <= allowed, f"{name} {what}：变化的规则 {rules} 超出 {allowed}")
        k0, k1 = keyed_items(v0), keyed_items(v1)
        self.assertEqual({k for k in k0 if k[0] not in allowed}, {k for k in k1 if k[0] not in allowed},
                         f"{name} {what}：不依赖该字段的规则的检查项集合变了")
        for k, (rid, it) in k0.items():
            if rid not in allowed:
                self.assertEqual(fingerprint(it), fingerprint(k1[k][1]), f"{name} {what}：{k} 不应变化")
        c0, c1 = d["counts"]
        self.assertEqual(counts_from_changes(c0, d["changed"]), c1, f"{name} {what}：问题数变化与逐项变化对不上")
        return d

    def test_original_and_recheck_share_entry(self):
        from drawing.rules import run_rules
        from drawing.rules.common import Premise
        from drawing.worker import compact
        for name, a, text, a_json, v0 in self.cases:
            direct = compact(a, run_rules(a, Premise(**PREMISE)))             # 内存中的读图结果直接判定
            self.assertEqual({k: fingerprint(v[1]) for k, v in keyed_items(direct).items()},
                             {k: fingerprint(v[1]) for k, v in keyed_items(v0).items()}, name)

    def test_empty_corrections(self):
        for name, a, text, a_json, v0 in self.cases:
            v1 = self.recheck(text, a_json, {"premise": {"stair_type": PREMISE["stair_type"], "urban": True}})
            d = diff(v0, v1)
            self.assertEqual(d["changed"], [], name)
            self.assertEqual({k: fingerprint(v[1]) for k, v in keyed_items(v0).items()},
                             {k: fingerprint(v[1]) for k, v in keyed_items(v1).items()}, f"{name}：前提不变的重新检查应与原结果完全一致")
            sh = {str(x["floor"]): x["height_m"] for x in v0["building_info"]["storey_heights"]}
            if sh:
                f, h = next(iter(sh.items()))
                v2 = self.recheck(text, a_json, {"building": {"storey_heights": {f: h}}})       # 修正值 = 原识别值
                self.assertEqual(diff(v0, v2)["changed"], [], f"{name}：层高修正值等于原识别值，结论不应变化")
                for k, (rid, it) in keyed_items(v0).items():
                    it2 = keyed_items(v2)[k][1]
                    self.assertEqual(fingerprint(it)[:3], fingerprint(it2)[:3], f"{name} {k}")
                    # 发现文字只有数值来源的注明不同（"标高差" → "依据用户提供的信息"），数值部分相同
                    self.assertEqual(it2["finding"].split("（")[0], it["finding"].split("（")[0], f"{name} {k}")

    def test_each_correction_type(self):
        seen = set()
        for name, a, text, a_json, v0 in self.cases:
            bi = v0["building_info"]
            cases = []
            if bi["storey_heights"]:
                cases.append(("storey_heights", {"building": {"storey_heights": {str(bi["storey_heights"][0]["floor"]): 3.5}}}))
            if bi["floor_elevs"]:
                x = bi["floor_elevs"][-1]
                cases.append(("floor_elevs", {"building": {"floor_elevs": {str(x["floor"]): x["elev_m"] + 0.3}}}))
            cases.append(("building_height_m", {"building": {"building_height_m": 30.0}}))
            door = next((d for d in (a.get("doors") or {}).get("doors", []) if d.get("quad")), None)
            if door:
                cases.append(("door_category", {"objects": [{"object_id": door["object_id"], "category": "户门"}]}))
            stair = next((s for s in (a.get("stairs") or {}).get("stairs", []) if s.get("runs")), None)
            if stair:
                cases.append(("stair_kind", {"objects": [{"object_id": stair["object_id"], "kind": "检修"}]}))
            cases.append(("stair_type", {"premise": {"stair_type": "公共"}}))
            for what, corr in cases:
                v1 = self.recheck(text, a_json, corr)
                self.check_only(name, v0, v1, DEPS[what], what)
                seen.add(what)
        self.assertEqual(seen, set(DEPS))

    def test_13c_case(self):
        # 截图 13c 的情形：D2 埋错图只改 2 层层高 → 只有 R1 2 层变化，R3 不变
        case = next((c for c in self.cases if c[0].startswith("开发集埋错/（JZ")), None)
        if case is None:
            self.skipTest("没有 D2 埋错图")
        name, a, text, a_json, v0 = case
        v1 = self.recheck(text, a_json, {"building": {"storey_heights": {"2": 3.0}}})
        d = self.check_only(name, v0, v1, {"R1"}, "2 层层高")
        self.assertEqual([(c["rule_id"], c["item"], c["old"], c["new"]) for c in d["changed"]], [("R1", "2 层", "问题", "未发现问题")])
        r3 = [it for it in next(r for r in v0["rules"] if r["id"] == "R3")["items"]]
        self.assertEqual(len({it["object_id"] for it in r3}), 1)        # 两个 R3 检查项 object_id 相同（同一句说明）——比对键需含检查项名称


if __name__ == "__main__":
    unittest.main()
