# -*- coding: utf-8 -*-
"""图纸自查第二阶段（规则层）单元测试。

两类用例：
- DXF 夹具（tests/unit/drawing_fixtures/builder.py，用 ezdxf 构造）走"展开 → 切分 → 提取 → 规则"全流程；
- 直接构造读图结果字典，覆盖夹具不便构造的分支（整图问题、公共出入口外门等）。
每条规则覆盖：通过、问题、建议（R4–R6）、需核对（信息缺失、临界值、文字与标高矛盾）、前提参数切换。
"""
import unittest

from drawing.rules import attach_clauses, run_rules
from drawing.rules.common import Premise
from drawing.rules.r_doors import door_categories, judge
from tests.unit.drawing_fixtures.builder import (door, floor_table, new_doc, plain_dim, rule, run, stair_lines, step_dim,
                                                 text, title, wall)


def status(result, rid):
    return rule(result, rid)["status"]


def items(result, rid, st=None):
    return [i for i in rule(result, rid)["items"] if st is None or i["status"] == st]


# ---------------- R1 层高 ----------------

def r1_doc(rows, extra=None):
    d = new_doc()
    m = d.modelspace()
    title(m, "一层平面图 1:100", 0, -3000)
    floor_table(m, 20000, 0, rows)
    if extra:
        extra(m)
    return d


class TestR1(unittest.TestCase):
    ROWS_OK = [("1", "±0.000"), ("2", "3.000"), ("3", "6.000"), ("屋面", "9.000")]
    ROWS_BAD = [("1", "±0.000"), ("2", "2.900"), ("3", "5.800"), ("屋面", "8.700")]

    def test_pass(self):
        _, r = run(r1_doc(self.ROWS_OK))
        self.assertEqual(status(r, "R1"), "未发现问题")
        self.assertEqual(len(items(r, "R1", "未发现问题")), 3)      # 顶层层高取屋面标高

    def test_fail(self):
        _, r = run(r1_doc(self.ROWS_BAD))
        self.assertEqual(status(r, "R1"), "问题")

    def test_missing(self):
        _, r = run(r1_doc([]))
        self.assertEqual(status(r, "R1"), "需核对")

    def test_text_conflicts_with_levels(self):
        _, r = run(r1_doc(self.ROWS_OK, lambda m: text(m, "层高：3.2M", 0, -1000)))   # 一层平面图中的层高文字
        self.assertEqual(status(r, "R1"), "需核对")
        self.assertIn("不一致", items(r, "R1", "需核对")[0]["finding"])

    def test_storeys_text_contradicts_drawing(self):
        _, r = run(r1_doc(self.ROWS_OK, lambda m: text(m, "建筑层数：4层", 0, -6000)))
        self.assertEqual(status(r, "R1"), "需核对")

    def test_premises(self):
        _, r = run(r1_doc(self.ROWS_OK), project="改造")
        self.assertEqual(status(r, "R1"), "需核对")
        _, r = run(r1_doc(self.ROWS_BAD), urban=False)
        self.assertEqual(status(r, "R1"), "需核对")
        self.assertIn("城镇住宅", items(r, "R1", "需核对")[0]["finding"])


# ---------------- R2 / R3 说明语句 ----------------

def note_doc(*lines):
    d = new_doc()
    m = d.modelspace()
    title(m, "设计说明", 0, -2000)
    for i, s in enumerate(lines):
        text(m, s, 0, 6000 - i * 900)
    return d


class TestR2(unittest.TestCase):
    def test_fail_pass(self):
        _, r = run(note_doc("1、阳台栏杆高度为1.10m。"))
        self.assertEqual(status(r, "R2"), "问题")
        _, r = run(note_doc("1、阳台栏杆高度为1.20m。"))
        self.assertEqual(status(r, "R2"), "未发现问题")

    def test_unknown(self):
        _, r = run(note_doc("1、阳台栏杆做法详见05J403-1。"))
        self.assertEqual(status(r, "R2"), "需核对")
        _, r = run(note_doc("1、凡阳台栏板顶面均应向内侧做出不小于1%的坡度。"))   # 百分比不是高度
        self.assertEqual(status(r, "R2"), "需核对")

    def test_window_guard_excluded(self):
        _, r = run(note_doc("1、窗台低于900时应设护窗栏杆，护窗栏杆高度0.90m。"))
        self.assertEqual(status(r, "R2"), "需核对")             # 护窗栏杆不属 R2，不能判"问题"或"未发现问题"
        self.assertEqual(items(r, "R2")[0]["item"], "整体")


class TestR3(unittest.TestCase):
    S = "3、楼梯栏杆高度900，靠楼梯井一侧水平扶手长度超过500时，其高度不得小于1050。"

    def test_public(self):
        _, r = run(note_doc(self.S), stair_type="公共")
        self.assertEqual(status(r, "R3"), "问题")                # 水平段 1.05 < 1.20
        st = {i["item"]: i["status"] for i in items(r, "R3")}
        self.assertEqual(st["扶手高度"], "未发现问题")

    def test_private(self):
        _, r = run(note_doc(self.S), stair_type="套内")
        self.assertEqual(status(r, "R3"), "问题")                # 0.90 < 1.10

    def test_uncertain_between(self):
        _, r = run(note_doc("3、楼梯栏杆高度1000。"), stair_type="不确定")
        self.assertEqual(items(r, "R3")[0]["status"], "需核对")   # 1.00 介于 0.90 与 1.10 之间

    def test_missing(self):
        _, r = run(note_doc("3、楼梯栏杆高度900。"), stair_type="公共")
        st = {i["item"]: i["status"] for i in items(r, "R3")}
        self.assertEqual(st["水平段栏杆高度"], "需核对")         # 只写扶手、没写水平段


# ---------------- R4 门宽 ----------------

def door_doc(width, a, b, code=None, extra=None, block="$DorLib2D$00000001"):
    d = new_doc()
    m = d.modelspace()
    title(m, "一层平面图 1:100", 0, -4000)
    door(m, 0, 0, width, code=code, block=block)
    if a:
        text(m, a, 0, 1500)
    if b:
        text(m, b, 0, -1500)
    if extra:
        extra(m)
    return d


class TestR4(unittest.TestCase):
    def test_pass_fail_suggest(self):
        _, r = run(door_doc(700, "卧室", "卫生间"))
        self.assertEqual(status(r, "R4"), "未发现问题")                  # 卧室与卫生间之间的门是卫生间门
        _, r = run(door_doc(700, "卧室", "起居室"))
        self.assertEqual(status(r, "R4"), "问题")                # 卧室门 < 0.80
        _, r = run(door_doc(850, "卧室", "起居室"))
        self.assertEqual(status(r, "R4"), "建议")              # 卧室门 < 0.90（推荐）
        self.assertIn("未扣除门框与门扇", items(r, "R4")[0]["finding"])

    def test_room_missing_is_unknown(self):
        _, r = run(door_doc(700, "卧室", None))
        self.assertEqual(status(r, "R4"), "需核对")              # 不能当作卫生间门而判未发现问题

    def test_walls_block_other_rooms(self):
        def walls(m):
            wall(m, (-3000, 700), (3000, 700))        # 卧室一侧近处有墙：墙后的"厨房"不可见
            wall(m, (-3000, 700), (-3000, 3000))
            text(m, "厨房", 2000, 1000)
        _, r = run(door_doc(700, None, "卫生间", extra=walls))
        d = items(r, "R4")[0]
        self.assertEqual(d["status"], "需核对")

    def test_code_self_check(self):
        _, r = run(door_doc(800, "卧室", "起居室", code="M0921"))
        self.assertEqual(status(r, "R4"), "需核对")
        self.assertIn("不一致", items(r, "R4")[0]["finding"])
        _, r = run(door_doc(900, "卧室", "起居室", code="MM1"))
        self.assertEqual(status(r, "R4"), "未发现问题")                  # 自定义编号跳过自检

    def test_missing_code_when_drawing_numbered(self):
        def other(m):
            door(m, 20000, 0, 900, code="M0921")
            text(m, "卧室", 20000, 1500)
            text(m, "起居室", 20000, -1500)
        _, r = run(door_doc(900, "卧室", "起居室", extra=other))
        sts = sorted(i["status"] for i in items(r, "R4"))
        self.assertEqual(sts, ["未发现问题", "需核对"])

    def test_renovation_entry_door(self):
        _, r = run(door_doc(850, "合用前室", "玄关"), stair_type="公共")
        self.assertEqual(status(r, "R4"), "问题")                # 新建户门 < 0.90
        _, r = run(door_doc(850, "合用前室", "玄关"), stair_type="公共", project="改造")
        self.assertEqual(status(r, "R4"), "建议")              # 改造户门 0.80

    def test_categories_and_public_door(self):
        cats = door_categories({"sides": [{"room": "主卫", "category": "卫生间"}, {"room": "主卧", "category": "卧室"}]}, "套内")
        self.assertEqual(cats, {"卫生间门"})
        pub = {"width_mm": 1150, "kind": "子母门", "leaves_mm": [290, 860]}
        self.assertEqual(judge("公共出入口外门", pub, "新建")[0], "建议")
        pub = {"width_mm": 1500, "kind": "双扇平开", "leaves_mm": [740, 740]}
        self.assertEqual(judge("公共出入口外门", pub, "新建")[0], "问题")   # 没有一扇 ≥ 0.80
        pub = {"width_mm": 1500, "kind": "无开启弧线（推拉门 / 门洞等）", "leaves_mm": []}
        self.assertEqual(judge("公共出入口外门", pub, "新建")[0], "需核对")


# ---------------- R5 / R6 楼梯 ----------------

def stair_doc(tread_dim="260X8=2080", spacing=260, n=9, length=1300, riser="150X12=1800", plan_title="一层平面图 1:100",
              arc=False, section=True, outside_arc=False):
    d = new_doc()
    m = d.modelspace()
    title(m, plan_title, 0, -4000)
    stair_lines(m, 0, 0, n, spacing, length)
    if tread_dim:
        step_dim(m, (0, length), (spacing * (n - 1), length), tread_dim)
    if arc:
        m.add_arc((1000, 600), 1500, 0, 90, dxfattribs={"layer": "STAIR"})
    if outside_arc:      # 梯段外的弧形台阶：与踏步线不相交
        m.add_arc((5000, 600), 800, 0, 180, dxfattribs={"layer": "STAIR"})
    if section:
        title(m, "1-1剖面图 1:100", 50000, -4000)
        if riser:
            step_dim(m, (50000, 0), (50000, 1800), riser, distance=-600)
    return d


class TestR5(unittest.TestCase):
    def test_public_pass_and_fail(self):
        _, r = run(stair_doc(), stair_type="公共")
        self.assertEqual(status(r, "R5"), "未发现问题")
        _, r = run(stair_doc("250X8=2000", spacing=250), stair_type="公共")
        self.assertEqual(status(r, "R5"), "问题")

    def test_private_suggest(self):
        _, r = run(stair_doc("210X8=1680", spacing=210), stair_type="套内")
        self.assertEqual(status(r, "R5"), "建议")
        _, r = run(stair_doc("250X8=2000", spacing=250), stair_type="套内")
        self.assertEqual(status(r, "R5"), "未发现问题")

    def test_uncertain_type_between_limits(self):
        _, r = run(stair_doc("250X8=2000", spacing=250), stair_type="不确定")
        self.assertEqual(status(r, "R5"), "需核对")

    def test_too_many_steps(self):
        _, r = run(stair_doc("260X18=4680", n=19), stair_type="公共")   # 18 个踏面 = 19 级
        self.assertEqual(status(r, "R5"), "问题")

    def test_missing_riser(self):
        _, r = run(stair_doc(riser=None), stair_type="公共")
        self.assertEqual(status(r, "R5"), "需核对")

    def test_fan_stair(self):
        _, r = run(stair_doc(arc=True), stair_type="公共")
        self.assertEqual(status(r, "R5"), "需核对")
        _, r = run(stair_doc(outside_arc=True), stair_type="公共")
        self.assertEqual(status(r, "R5"), "未发现问题")                 # 梯段外的弧线不算扇形踏步

    def test_geometry_only(self):
        _, r = run(stair_doc(tread_dim=None, spacing=280, n=9), stair_type="套内")
        geo = [i for i in items(r, "R5") if i["item"].startswith("楼梯踏步线")]
        self.assertEqual(geo[0]["status"], "未发现问题")
        d = stair_doc(tread_dim=None, spacing=280, n=4)
        m = d.modelspace()
        for y in (-100, 1400):        # 梯段两侧的扶手线，使楼梯线段成组
            m.add_line((-200, y), (1200, y), dxfattribs={"layer": "STAIR"})
        _, r = run(d, stair_type="套内")
        geo = [i for i in items(r, "R5") if i["item"].startswith("楼梯踏步线")]
        self.assertEqual(geo[0]["status"], "需核对")             # 不足 5 根

    def test_service_stair_excluded(self):
        _, r = run(stair_doc("250X7=1750", spacing=250, plan_title="屋顶平面图 1:100", riser=None), stair_type="公共")
        self.assertEqual(status(r, "R5"), "需核对")             # 只有检修楼梯：无可检查对象
        self.assertTrue(items(r, "R5", "未纳入检查"))


class TestR6(unittest.TestCase):
    def test_public(self):
        _, r = run(stair_doc(length=1300), stair_type="公共")
        self.assertEqual(status(r, "R6"), "未发现问题")
        _, r = run(stair_doc(length=1050), stair_type="公共")
        self.assertEqual(status(r, "R6"), "需核对")             # 1.00–1.10 m：一侧是否临空读不出
        _, r = run(stair_doc(length=1100), stair_type="公共")
        self.assertEqual(status(r, "R6"), "未发现问题")                 # 不扣余量（10/21）
        _, r = run(stair_doc(length=950), stair_type="公共")
        self.assertEqual(status(r, "R6"), "问题")

    def test_private(self):
        _, r = run(stair_doc(length=1000), stair_type="套内")
        self.assertEqual(status(r, "R6"), "未发现问题")
        _, r = run(stair_doc(length=700), stair_type="套内")
        self.assertEqual(status(r, "R6"), "建议")

    def test_scale_unknown(self):
        _, r = run(stair_doc(length=1300, plan_title="一层平面图"), stair_type="公共")   # 无图名比例、无普通尺寸
        self.assertEqual(status(r, "R6"), "需核对")

    def test_scale_from_door_codes(self):
        # 10/21 答复第 25 条：楼层平面无比例文字、无可用尺寸时，门块宽度与含尺寸门编号一致的门 ≥ 3 樘即按 1:1
        def doc(n):
            d = stair_doc(length=1300, plan_title="一层平面图", section=False, tread_dim=None)
            m = d.modelspace()
            for i in range(n):
                door(m, 20000 + i * 3000, 0, 900, code="M0921")
            return d
        _, r = run(doc(3), stair_type="公共")
        self.assertEqual(status(r, "R6"), "未发现问题")
        _, r = run(doc(2), stair_type="公共")
        self.assertEqual(status(r, "R6"), "需核对")

    def test_scale_from_dims_in_detail(self):
        d = stair_doc(tread_dim=None, spacing=520, n=9, length=2400, plan_title="楼梯一层平面图 1:50", section=False)
        m = d.modelspace()
        title(m, "一层平面图 1:100", 80000, -4000)
        plain_dim(m, (80000, 0), (86000, 0))       # 主图尺寸比例 1，主图比例 1:100
        plain_dim(m, (0, -1000), (2000, -1000))    # 大样中实测 2000、显示 2000 → 尺寸比例 1，与图名比例 2 矛盾
        plain_dim(m, (0, -2000), (1000, -2000))
        _, r = run(d, stair_type="套内")
        self.assertEqual(status(r, "R6"), "需核对")


# ---------------- R7 电梯 ----------------

def ev_doc(floors, elevator=True, storeys_text=None):
    d = new_doc()
    m = d.modelspace()
    title(m, f"{floors}层平面图 1:100", 0, -4000)
    stair_lines(m, 0, 0, 9, 260, 1300)
    if elevator:
        text(m, "电梯", 4000, 600)
    rows = [("1", "±0.000")] + [(str(i), f"{(i - 1) * 3:.3f}") for i in range(2, floors + 1)]
    floor_table(m, 30000, 0, rows)
    if storeys_text:
        text(m, storeys_text, 0, -8000)
    return d


class TestR7(unittest.TestCase):
    def test_public(self):
        _, r = run(ev_doc(6), stair_type="公共")
        self.assertEqual(status(r, "R7"), "未发现问题")
        _, r = run(ev_doc(6, elevator=False), stair_type="公共")
        self.assertEqual(status(r, "R7"), "问题")
        _, r = run(ev_doc(12), stair_type="公共")
        self.assertEqual(status(r, "R7"), "问题")              # 12 层须 ≥ 2 部
        _, r = run(ev_doc(3, elevator=False), stair_type="公共")
        self.assertEqual(status(r, "R7"), "未发现问题")                # 3 层、楼面 6.0 m（+1.5 m 也不超 9 m）
        self.assertIn("不需设置电梯", items(r, "R7")[0]["finding"])

    def test_unknown_and_premises(self):
        _, r = run(ev_doc(6, storeys_text="建筑层数：7层"), stair_type="公共")
        self.assertEqual(status(r, "R7"), "需核对")            # 说明与图纸矛盾
        _, r = run(ev_doc(6, elevator=False), stair_type="套内")
        self.assertEqual(status(r, "R7"), "未发现问题")                # 套内：最高入户层为首层
        _, r = run(ev_doc(6, elevator=False), stair_type="不确定")
        self.assertEqual(status(r, "R7"), "需核对")
        _, r = run(ev_doc(6), stair_type="公共", project="改造")
        self.assertEqual(status(r, "R7"), "需核对")


# ---------------- 整图问题与前提 ----------------

class TestGating(unittest.TestCase):
    def base(self):
        a, _ = run(door_doc(900, "卧室", "起居室"))
        return a

    def test_building_type(self):
        r = run_rules(self.base(), Premise(building_type="宿舍"))
        self.assertFalse(r["supported"])
        self.assertEqual(r["message"], "V0.1 只支持住宅")
        self.assertEqual(r["rules"], [])

    def test_whole_issues(self):
        a = self.base()
        a["whole"] = {"status": "读取不全", "issues": [{"type": "读取不全", "reasons": ["x"]}]}
        r = run_rules(a, Premise())
        self.assertTrue(all(x["status"] == "需核对" for x in r["rules"]))
        a["whole"] = {"status": "格式不支持", "issues": [{"type": "格式不支持"}]}
        r = run_rules(a, Premise())
        self.assertTrue(all(x["status"] == "不适用" for x in r["rules"]))
        a["whole"] = {"status": "导出不完整", "issues": [{"type": "导出不完整", "affected_rules": ["R4"]}]}
        r = run_rules(a, Premise())
        self.assertEqual(status(r, "R4"), "需核对")
        self.assertIn("导出不完整", rule(r, "R1")["notes"][-1])

    def test_attach_clauses(self):
        r = run_rules(self.base(), Premise())

        def getter(code, cid):
            return {"status": "找到", "text": f"{code} {cid} 原文"} if code == "GB 50096" else {"status": "条文不存在", "text": ""}
        attach_clauses(r, getter)
        cl = [i["clause"] for x in r["rules"] for i in x["items"] if i.get("clause")]
        self.assertTrue(any(c["text"] == "GB 50096 5.8.7 原文" for c in cl))
        self.assertTrue(any(c["text"] == "条文原文暂不可用" for c in cl))



class TestIssueMerge(unittest.TestCase):
    """10/22 补充：问题清单合并、顶部问题计数（合并前 / 合并后）；rules[].items 不合并。"""

    def rules(self):
        from drawing.rules.common import item
        cl = {"standard_code": "GB 55038", "clause_id": "4.1.2"}
        r1 = [item(f"{f} 层", "问题", "层高 2.90 m（标高差），低于 3.00 m", cl, {"floors": [f], "text": f"{f} 层"}, object_id=f"floor-{f}")
              for f in range(2, 31)]
        r1.append(item("1 层", "问题", "层高 2.80 m（标高差），低于 3.00 m", cl, {"floors": [1], "text": "1 层"}, object_id="floor-1"))
        r1.append(item("31 层", "需核对", "读不到该层层高（缺楼面标高或层高文字）", cl, {"floors": [31]}, object_id="floor-31"))
        r1.append(item("32 层", "需核对", "读不到该层层高（缺楼面标高或层高文字）", cl, {"floors": [32]}, object_id="floor-32"))
        dcl = {"standard_code": "GB 50096", "clause_id": "5.8.7"}
        f4 = "类别：厨房门；厨房门 700 mm < 800 mm（推荐值）。按门块宽度判定，未扣除门框与门扇"
        r4 = [item("门 700 mm（厨房 ↔ 起居室）", "建议", f4, dcl,
                   {"sheet_no": "JZ-102", "sheet": "二层平面图", "floors": [2], "text": "JZ-102 / 二层平面图 / 2 层"}, object_id="door-a"),
              item("门 700 mm（厨房 ↔ 起居室）", "建议", f4, dcl,
                   {"sheet_no": "JZ-103", "sheet": "平面图", "floors": [3, 4, 5], "text": "JZ-103 / 平面图 / 3–5 层"}, object_id="door-b"),
              item("门 900 mm（卧室 ↔ 走道）", "未发现问题", "类别：卧室门", dcl, {"floors": [2]}, object_id="door-c")]
        return [{"id": "R1", "name": "层高", "items": r1}, {"id": "R4", "name": "门宽", "items": r4}]

    def test_merge(self):
        from drawing.rules import collect_issues
        rules = self.rules()
        iss = collect_issues(rules)
        self.assertEqual([(i["rule_id"], i["count"]) for i in iss], [("R1", 1), ("R1", 29), ("R4", 2)])
        one, r1, r4 = iss
        self.assertEqual((one["item"], one["object_id"], len(one["members"])), ("1 层", "floor-1", 1))
        self.assertEqual(r1["item"], "2–30 层")
        self.assertEqual(r1["finding"], "层高 2.90 m（标高差），低于 3.00 m")
        self.assertEqual(r1["location"]["floors"], list(range(2, 31)))
        self.assertTrue(r1["object_id"].startswith("group-R1-"))
        self.assertEqual([m["object_id"] for m in r1["members"]], [f"floor-{f}" for f in range(2, 31)])
        self.assertEqual(set(r1["members"][0]), {"object_id", "item", "location", "finding", "handle", "instances"})
        self.assertEqual(r4["item"], "门 700 mm（厨房 ↔ 起居室），共 2 樘，2–5 层")
        self.assertIn("JZ-102 二层平面图", r4["location"]["text"])
        self.assertEqual(len(rules[0]["items"]), 32)                                  # rules[].items 不合并
        self.assertEqual(collect_issues(rules)[1]["object_id"], r1["object_id"])     # 合并项编号稳定

    def test_counts(self):
        from drawing.rules import count_issues
        by_item, merged = count_issues(self.rules())
        self.assertEqual(by_item, {"问题": 30, "建议": 2, "需核对": 2})
        self.assertEqual(merged, {"问题": 2, "建议": 1, "需核对": 1})

    def test_counts_in_result(self):
        _, res = run(r1_doc(TestR1.ROWS_BAD), stair_type="公共")
        self.assertIn("issue_counts", res)
        self.assertEqual(res["issue_counts"]["问题"], sum(1 for r in res["rules"] for i in r["items"] if i["status"] == "问题"))
        self.assertLessEqual(res["issue_counts_merged"]["问题"], res["issue_counts"]["问题"])


class TestBuildingHeight(unittest.TestCase):
    """10/22 补充：建筑高度由屋面标高与室外地坪标高推算；缺任一项仍为未识别。"""

    def info(self, roof, outdoor, text=(), user=None):
        from drawing.worker import building_info
        lv = {"roof_elev_table": list(roof), "outdoor": {"outdoor_elev": outdoor}, "top_floor": {},
              "height_text": [{"value_m": v} for v in text]}
        return building_info({"levels": lv, "user": {"building": user or {}}})

    def test_height(self):
        bi = self.info([88.1], -0.45)
        self.assertAlmostEqual(bi["building_height_m"], 88.55)
        self.assertEqual(bi["building_height_source"], "由标高推算（屋面 88.1 m − 室外地坪 -0.45 m）")
        for roof, out in (([88.1], None), ([], -0.45), ([88.1, 91.0], -0.45)):
            bi = self.info(roof, out)
            self.assertIsNone(bi["building_height_m"])
            self.assertEqual(bi["building_height_source"], "")
        self.assertEqual(self.info([88.1], -0.45, text=[87.0])["building_height_source"], "图中文字")
        self.assertEqual(self.info([88.1], -0.45, user={"building_height_m": 80.0})["building_height_source"], "用户提供")


class TestFixes1022(unittest.TestCase):
    """10/22 评测后修复（报告第 4.4 节 1–4 项）与"只针对公共楼梯"的检查在三种前提下的处理。"""

    def r1_text_doc(self, upper_values):
        d = new_doc()
        m = d.modelspace()
        for i, (t, vals) in enumerate((("一层平面图 1:100", ["±0.000"]), ("二层平面图 1:100", ["4.000"] * 3),
                                       ("三层平面图 1:100", upper_values))):
            x = i * 40000
            title(m, t, x, -4000)
            for j, v in enumerate(vals):
                text(m, v, x + 2000 + j * 3000, 0, layer="DIM_ELEV")
        text(m, "层高：3.0M", 40000, -5000)          # 二层平面图名下的层高文字
        return d

    def test_r1_text_height_unconfirmed(self):
        a, r = run(self.r1_text_doc(["7.200", "7.400"]))
        it = next(i for i in items(r, "R1") if i["item"] == "2 层")
        self.assertEqual(it["status"], "需核对")
        self.assertIn("不能互证", it["finding"])
        a, r = run(self.r1_text_doc(["7.000", "7.400"]))
        it = next(i for i in items(r, "R1") if i["item"] == "2 层")
        self.assertEqual(it["status"], "未发现问题")                 # 上层平面有 4.000 + 3.0 = 7.000：能互证，仍按文字判定

    def test_r7_contradiction_first(self):
        for st in ("套内", "不确定", "公共"):
            _, r = run(ev_doc(3, elevator=False, storeys_text="建筑层数：4层"), stair_type=st)
            self.assertEqual(status(r, "R7"), "需核对", st)
            self.assertIn("矛盾", items(r, "R7")[0]["finding"])
        _, r = run(ev_doc(3, elevator=False, storeys_text="建筑层数：3层"), stair_type="套内")
        self.assertEqual(status(r, "R7"), "未发现问题")

    def test_r3_each_sentence_and_shared_value(self):
        doc = note_doc("1、楼梯临空一侧栏杆及平台水平段栏杆高度均为1100。", "2、楼梯水平段栏杆长度大于500时，其高度不小于1050。")
        _, r = run(doc, stair_type="套内")
        its = items(r, "R3")
        side = [i for i in its if i["item"] == "梯段临空一侧栏杆高度"]
        horiz = [i for i in its if i["item"] == "水平段栏杆高度"]
        self.assertEqual([i["status"] for i in side], ["未发现问题"])
        self.assertIn("两项共用该数值", side[0]["finding"])
        self.assertEqual(sorted(i["status"] for i in horiz), ["未发现问题", "问题"])   # 每句单列
        self.assertEqual(status(r, "R3"), "问题")

    def test_r6_walls_both_sides(self):
        d = stair_doc(length=1000)
        m = d.modelspace()
        wall(m, (0, -60), (2080, -60))
        wall(m, (0, 1060), (2080, 1060))
        a, r = run(d, stair_type="公共")
        self.assertTrue(a["stairs"]["stairs"][0]["runs"][0]["walls_both_sides"])
        self.assertEqual(status(r, "R6"), "问题")
        self.assertIn("两侧为墙", items(r, "R6")[0]["finding"])
        a, r = run(stair_doc(length=1000), stair_type="公共")
        self.assertFalse(a["stairs"]["stairs"][0]["runs"][0]["walls_both_sides"])
        self.assertEqual(status(r, "R6"), "需核对")           # 读不出两侧是否为墙：维持需核对，不推断临空
        d = stair_doc(length=1000)
        wall(d.modelspace(), (0, -60), (2080, -60))            # 只有一侧有墙
        _, r = run(d, stair_type="公共")
        self.assertEqual(status(r, "R6"), "需核对")

    def test_r6_high_building_limit(self):
        # 规则文档 R6：最高入户层 > 15 m 时不论是否临空均 ≥ 1.10 m
        d = stair_doc(length=1050)
        floor_table(d.modelspace(), 30000, 0, [("1", "±0.000")] + [(str(i), f"{(i - 1) * 3:.3f}") for i in range(2, 8)])
        _, r = run(d, stair_type="公共")
        self.assertEqual(status(r, "R6"), "问题")
        self.assertIn("不论是否临空", items(r, "R6")[0]["finding"])
        d = stair_doc(length=1050)
        floor_table(d.modelspace(), 30000, 0, [("1", "±0.000"), ("2", "3.000"), ("3", "6.000")])
        _, r = run(d, stair_type="公共")
        self.assertEqual(status(r, "R6"), "需核对")           # 低于 15 m：仍取决于是否临空

    def test_public_only_checks_by_premise(self):
        # GB 55031 第 5.3.8 条（每梯段 2–18 级）只针对公共楼梯：套内不检查，不确定时不满足判需核对
        doc = lambda: stair_doc("260X19=4940", n=20)          # noqa: E731  19 个踏面 = 20 级
        _, r = run(doc(), stair_type="公共")
        self.assertEqual(status(r, "R5"), "问题")
        _, r = run(doc(), stair_type="套内")
        self.assertEqual(status(r, "R5"), "未发现问题")
        self.assertFalse(any("5.3.8" in str((i.get("clause") or {}).get("clause_id")) for i in items(r, "R5")))
        _, r = run(doc(), stair_type="不确定")
        it = next(i for i in items(r, "R5") if i["item"].startswith("踏步标注"))
        self.assertEqual(it["status"], "需核对")
        self.assertIn("只针对公共楼梯", it["finding"])
        # 读不到级数的提示只在公共 / 不确定时出现
        for st, want in (("公共", True), ("不确定", True), ("套内", False)):
            _, r = run(stair_doc(tread_dim=None, riser=None), stair_type=st)
            self.assertEqual(any(i["item"] == "梯段级数" for i in items(r, "R5")), want, st)
        # 踏步宽 250：公共问题、套内未发现问题、不确定需核对
        for st, want in (("公共", "问题"), ("套内", "未发现问题"), ("不确定", "需核对")):
            _, r = run(stair_doc("250X8=2000", spacing=250), stair_type=st)
            self.assertEqual(status(r, "R5"), want, st)


class TestVersionDiff(unittest.TestCase):
    """10/23：版本比对的键含检查项名称——同一句说明的两个 R3 检查项 object_id 相同，不得错配（截图 13c）。"""

    def test_same_object_two_items(self):
        from drawing.rules.compare import counts_from_changes, diff
        r3 = {"id": "R3", "items": [{"item": "水平段栏杆高度", "status": "问题", "object_id": "note-1", "finding": "1.05"},
                                    {"item": "扶手高度", "status": "未发现问题", "object_id": "note-1", "finding": "0.90"}]}
        r1 = lambda st: {"id": "R1", "items": [{"item": "2 层", "status": st, "object_id": "floor-2", "finding": ""}]}   # noqa: E731
        v0, v1 = {"rules": [r1("问题"), r3]}, {"rules": [r1("未发现问题"), r3]}
        d = diff(v0, v1)
        self.assertEqual([(c["rule_id"], c["item"], c["old"], c["new"]) for c in d["changed"]], [("R1", "2 层", "问题", "未发现问题")])
        self.assertEqual(counts_from_changes(d["counts"][0], d["changed"]), d["counts"][1])

    def test_renamed_item_paired_by_object(self):
        from drawing.rules.compare import diff
        v0 = {"rules": [{"id": "R5", "items": [{"item": "楼梯踏步线（一层平面图）", "status": "需核对", "object_id": "stair-1", "finding": ""}]}]}
        v1 = {"rules": [{"id": "R5", "items": [{"item": "楼梯（一层平面图）", "status": "未纳入检查", "object_id": "stair-1", "finding": ""}]}]}
        self.assertEqual([(c["item"], c["old"], c["new"]) for c in diff(v0, v1)["changed"]], [("楼梯（一层平面图）", "需核对", "未纳入检查")])


if __name__ == "__main__":
    unittest.main()
