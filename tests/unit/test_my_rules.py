"""我的规则：临时库与合成图纸，模型不可调用。"""
import copy
import json
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import patch

import tests.unit
from drawing.rules.my_rules import validate, execute, rule_scope_warnings
from agent import my_rules as M, store


def draft(**kw):
    return {"name": "卧室短边", "object": "room", "filter": {"categories": ["卧室"]},
            "metric": "short_side_m", "op": "≥", "value": 1.8, "unit": "m", "when": {}, "uncovered": [],
            "source": {"type": "自定义要求", "text": "卧室短边净宽不应小于1.80m"}, **kw}


class Validation(unittest.TestCase):
    def test_outside(self):
        self.assertFalse(validate(draft(metric="daylight"))["ok"])
        for bad in ({"object": []}, {"unit": []}, {"filter": None}, {"source": [1]}, {"source": {"type": "条文", "standard_code": [], "clause_id": "1.1.1"}}):
            with self.subTest(bad=bad):
                self.assertFalse(validate(draft(**bad))["ok"])

    def test_absent(self):
        self.assertFalse(validate(draft(value=2))["ok"])

    def test_units(self):
        self.assertTrue(validate(draft(value=1800, unit="mm"))["ok"])

    def test_chinese(self):
        for text in ("卧室短边不得小于一点八米", "卧室短边不得小于一千八百毫米", "卧室短边不得小于１８００ｍｍ"):
            with self.subTest(text=text):
                self.assertTrue(validate(draft(source={"type": "自定义要求", "text": text}))["ok"])

    def test_clause_number(self):
        self.assertFalse(validate(draft(value=4.2, source={"type": "自定义要求", "text": "4.2.2 踏步应核对"}))["ok"])

    def test_direction_level(self):
        r = validate(draft(op="<", source={"type": "自定义要求", "text": "卧室短边不宜小于1.8m"}))
        self.assertTrue(r["ok"])
        self.assertEqual((r["rule"]["op"], r["rule"]["level"]), ("≥", "建议"))

    def test_only_may(self):
        self.assertFalse(validate(draft(source={"type": "自定义要求", "text": "卧室短边可在1.8m以上"}))["ok"])

    def test_no_modal(self):
        r = validate(draft(source={"type": "自定义要求", "text": "卧室短边至少1.8m"}))
        self.assertTrue(r["ok"])
        self.assertIn("原话没有'应/宜'，按'应'处理", r["reasons"])

    def test_uncovered(self):
        r = validate(draft(when={"sunshine": "南向"}))
        self.assertTrue(r["ok"])
        self.assertEqual(r["rule"]["when"], {})
        self.assertTrue(r["rule"]["uncovered"])

    def test_table(self):
        r = validate(draft(source={"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1"}), clause_getter=lambda *a: {"text": "1.1.1 卧室短边应符合表1.1.1", "figures": ["table.png"]})
        self.assertFalse(r["ok"])

    def test_snapshot(self):
        r = validate(draft(source={"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1"}), clause_getter=lambda *a: {"text": "卧室短边不应小于1.8m"})
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["rule"]["source"]["snapshot"]), 64)

    def scope(self, text, **fields):
        r = draft(source={"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1"}, **fields)
        result = validate(r, clause_getter=lambda *args: {"text": text})
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["rule"]["when"], r["when"])
        self.assertNotIn("warnings", result["rule"])
        hints = rule_scope_warnings(result["rule"])
        self.assertEqual(result["warnings"][1:], hints)
        return hints

    def test_scope_stair(self):
        for kind in ("公共", "套内"):
            with self.subTest(kind=kind):
                text = f"2{kind}楼梯踏步宽度不应小于0.26m，踏步高度不应大于0.175m"
                fields = dict(object="stair", filter={}, metric="riser_mm", value=175, unit="mm", op="≤")
                self.assertEqual(self.scope(text, **fields), [
                    f'这条条文只适用于{kind}楼梯，建议在适用条件里把楼梯类型选为"{kind}"'])
                self.assertEqual(self.scope(text, when={"stair_type": kind}, **fields), [])

    def test_scope_stair_other_items_and_repeated_limit(self):
        fields = dict(object="stair", filter={}, metric="riser_mm", value=175, unit="mm", op="≤")
        for first in ("公共楼梯踏步宽度不应小于0.26m", "公共楼梯踏步高度不应大于0.175m"):
            for separator in ("。", "；", "\n2 "):
                with self.subTest(first=first, separator=separator):
                    self.assertEqual(self.scope(first + separator + "踏步高度不应大于0.175m", **fields), [])

    def test_scope_door(self):
        for term in ("户门", "公共出入口", "外门", "公共出入口外门"):
            with self.subTest(term=term):
                self.assertEqual(self.scope(f"{term}净宽不应小于900mm", object="door", filter={},
                                            metric="width_mm", value=900, unit="mm"), [
                    f"这条条文只适用于{term}，当前规则按门两侧类别筛选，可能查到其他门，建议补充筛选或核对结果"])

    def test_scope_catalog_conditions(self):
        for term, key, value, label in (
            ("建筑高度大于27m", "building_height_m", {"min": 27}, "建筑高度范围"),
            ("七层及以上", "storeys", {"min": 7}, "层数范围"),
            ("新建住宅", "project", "新建", "新建 / 改造类型"),
            ("改造工程", "project", "改造", "新建 / 改造类型"),
            ("非城镇住宅", "urban", False, "城镇条件"),
        ):
            with self.subTest(term=term):
                text = f"{term}的卧室短边净宽不应小于1.8m"
                self.assertEqual(self.scope(text), [f"这条条文有「{term}」的适用条件，建议在适用条件里补充{label}"])
                self.assertEqual(self.scope(text, when={key: value}), [])

    def test_scope_does_not_change_validation_or_rule(self):
        text = "公共楼梯踏步高度不应大于0.175m"
        rule = draft(object="stair", filter={}, metric="riser_mm", value=175, unit="mm", op="≤",
                     source={"type": "自定义要求", "text": text})
        custom = validate(rule)
        clause = validate({**rule, "source": {"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1"}},
                          clause_getter=lambda *args: {"text": text})
        self.assertTrue(custom["ok"])
        self.assertTrue(clause["ok"])
        self.assertEqual(custom["warnings"], ["官方规则 R5 也在查这一项"])
        self.assertEqual({**clause["rule"], "source": custom["rule"]["source"]}, custom["rule"])


class Storage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(store, "DB_PATH", Path(self.tmp.name) / "temp.db")
        p.start()
        self.addCleanup(p.stop)
        store.init()

    def test_default_and_owner(self):
        r = M.save(draft(), "A")["rule"]
        self.assertEqual(r["status"], "待验收")
        self.assertFalse(r["global"])
        with self.assertRaises(M.RuleError) as e:
            M.get(r["rule_id"], "B")
        self.assertEqual(e.exception.status, 404)

    def test_confirm_requires_trial(self):
        r = M.save(draft(), "A")["rule"]
        with self.assertRaises(M.RuleError) as e:
            M.action(r["rule_id"], "A", "confirm")
        self.assertEqual(e.exception.status, 409)

    def test_pause_resume(self):
        r = M.save(draft(), "A")["rule"]
        self.assertEqual(M.action(r["rule_id"], "A", "pause")["status"], "已暂停")
        self.assertEqual(M.action(r["rule_id"], "A", "resume")["status"], "待验收")

    def test_scope(self):
        r = M.save(draft(), "A")["rule"]
        task = {"task_id": "t", "series_id": "t", "code": "A"}
        self.assertEqual(M.active(task), [])
        M.action(r["rule_id"], "A", "global", True)
        self.assertEqual(len(M.active(task)), 1)
        self.assertEqual(M.active({**task, "code": "B"}), [])

    def test_no_rules_identity(self):
        data = {"rules": [], "issues": [], "issue_counts": {"问题": 0}}
        before = json.dumps(data).encode()
        M.attach(data, {"task_id": "t", "series_id": "t", "code": "A"}, {}, {})
        self.assertEqual(before, json.dumps(data).encode())

    def test_project_owner_scope(self):
        with store._lock, store._conn() as c:
            c.execute("INSERT INTO projects(id, owner, name, created_at, updated_at) VALUES ('p','A','项目',0,0)")
            c.execute("INSERT INTO sessions(id, invite_code, drawing_series_id, project_id, updated_at) VALUES ('s','B','t','p',0)")
        a = M.save(draft(), "A")["rule"]
        b = M.save(draft(), "B")["rule"]
        M.action(b["rule_id"], "B", "global", True)
        with self.assertRaises(M.RuleError) as e:
            M.project_rules("p", "B", [b["rule_id"]])
        self.assertEqual(e.exception.code, "owner_only")
        with self.assertRaises(M.RuleError):
            M.project_rules("p", "A", [b["rule_id"]])
        M.project_rules("p", "A", [a["rule_id"]])
        self.assertEqual([r["rule_id"] for r in M.active({"task_id": "t", "series_id": "t", "code": "B"})], [a["rule_id"]])


class Execution(unittest.TestCase):
    def rule(self, obj, metric, value, **kw):
        from drawing.rules.my_rules import CATALOG
        return {"rule_id": "test", "name": metric, "object": obj, "metric": metric, "value": value,
                "unit": CATALOG[obj][metric][0], "op": "≥", "filter": {}, "when": {}, "uncovered": [],
                "level": "问题", "status": "已验收", "source": {"type": "自定义要求"}, **kw}

    def room_analysis(self, width=2000, confidence="高"):
        from tests.unit.test_stage4_check_rules import _room, _make_view
        r = _room("r1", "room-1", 0, 0, width, 4000, name="卧室", name_status="确定" if confidence == "高" else "推测", category="卧室", confidence=confidence, unit="u1")
        v = _make_view(0, "一层平面", [1], [r], units=[{"id": "u1", "object_id": "unit-0-u1", "rooms": ["r1"], "reliable": True}])
        return {"plan": {"status": "完成", "views": [v]}, "whole": {"status": "正常"}}

    def test_short_side(self):
        r = self.rule("room", "short_side_m", 1.8)
        for w, expected in ((2000, "未发现问题"), (1700, "问题"), (1800, "需核对")):
            with self.subTest(w=w):
                self.assertEqual(execute(r, self.room_analysis(w), {})["items"][0]["status"], expected)
        self.assertEqual(execute(r, self.room_analysis(1700, "中"), {})["items"][0]["status"], "需核对")

    def test_area(self):
        r = self.rule("room", "area_m2", 8)
        for w, expected in ((2500, "未发现问题"), (1500, "问题"), (2000, "需核对")):
            self.assertEqual(execute(r, self.room_analysis(w), {})["items"][0]["status"], expected)
        a = self.room_analysis(2500)
        room = a["plan"]["views"][0]["rooms"][0]
        room.update(category="电梯井", categories=["电梯井"], name="电梯井", names=["电梯井"], kind="电梯井")
        self.assertEqual(execute({**r, "filter": {"categories": ["电梯井"]}}, a, {})["items"][0]["status"], "未发现问题")

    def test_unit_area(self):
        r = self.rule("unit", "unit_area_m2", 8)
        for w, expected in ((2500, "未发现问题"), (1500, "问题"), (2000, "需核对")):
            self.assertEqual(execute(r, self.room_analysis(w), {})["items"][0]["status"], expected)
        self.assertEqual(execute(r, self.room_analysis(1500), {"stair_type": "套内"})["items"][0]["status"], "需核对")
        a = self.room_analysis(2500)
        a["plan"]["views"][0]["rooms"][0]["strips_m2"] = 3
        self.assertEqual(execute(r, a, {})["items"][0]["status"], "需核对")

    def test_composition(self):
        r = self.rule("unit", "has_category", "卧室", op="含")
        self.assertEqual(execute(r, self.room_analysis(), {})["items"][0]["status"], "未发现问题")
        self.assertEqual(execute({**r, "value": "厨房"}, self.room_analysis(), {})["items"][0]["status"], "问题")
        self.assertEqual(execute(r, self.room_analysis(confidence="中"), {})["items"][0]["status"], "需核对")

    def test_floor(self):
        r = self.rule("floor", "storey_height_m", 3)
        for h, expected in ((3.2, "未发现问题"), (2.8, "问题")):
            a = {"levels": {"top_floor": {"plan": 1}, "storey_heights_by_elev": [{"floor": 1, "height_m": h}]}}
            self.assertEqual(execute(r, a, {})["items"][0]["status"], expected)
        self.assertEqual(execute(r, {}, {})["items"][0]["status"], "需核对")

    def stair_analysis(self, *, width=1200, tread=320, riser=150):
        return {"stairs": {"stairs": [{"object_id": "stair-1", "view": "一层", "view_type": "平面", "scale_k": 1, "dims": [],
                                         "runs": [{"width_mm": width, "tread_mm": tread, "lines": 8, "equal": True, "walls_both_sides": True}]}],
                           "step_dims": [{"object_id": "dim-1", "raw": "踏步", "usable_view": True, "stair": None, "role": "踢面高", "role_reason": "标注", "consistent": True,
                                          "measurement_check": "一致", "size_mm": riser, "count": 12}]}}

    def test_flight(self):
        r = self.rule("stair", "flight_width_m", 1)
        for w, expected in ((1200, "未发现问题"), (900, "问题")):
            self.assertEqual(execute(r, self.stair_analysis(width=w), {"stair_type": "公共"})["items"][0]["status"], expected)

    def test_tread(self):
        r = self.rule("stair", "tread_mm", 300)
        for t, expected in ((320, "未发现问题"), (280, "问题")):
            self.assertEqual(execute(r, self.stair_analysis(tread=t), {"stair_type": "公共"})["items"][0]["status"], expected)

    def test_riser(self):
        r = self.rule("stair", "riser_mm", 160, op="≤")
        for h, expected in ((150, "未发现问题"), (180, "问题")):
            self.assertEqual(execute(r, self.stair_analysis(riser=h), {"stair_type": "公共"})["items"][0]["status"], expected)

    def test_door(self):
        from tests.unit.test_stage4_check_rules import _analysis_multi
        r = self.rule("door", "width_mm", 800)
        items = execute(r, _analysis_multi(), {"stair_type": "公共"})["items"]
        self.assertTrue(items)
        self.assertTrue(any(i["status"] == "问题" for i in items))
        self.assertTrue(any(i["status"] == "需核对" and "门两侧类别未可靠确认" in i["finding"] for i in items))

    def test_pending_and_uncovered(self):
        for extra, satisfied in (({"status": "待验收"}, "未发现问题"), ({"uncovered": ["南向"]}, "需核对")):
            r = self.rule("room", "short_side_m", 1.8, **extra)
            self.assertEqual(execute(r, self.room_analysis(1700), {})["items"][0]["status"], "需核对")
            self.assertEqual(execute(r, self.room_analysis(2000), {})["items"][0]["status"], satisfied)
        # 双侧为墙的公共梯段要求 1.10 m，不能用无法确认的一侧临空限值判通过。
        from drawing.rules.common import Premise
        from drawing.rules.r_stairs import run_r6
        stair = self.stair_analysis(width=1050)
        premise = Premise(stair_type="公共")
        rule = self.rule("stair", "flight_width_m", 1, uncovered=["一侧临空"])
        self.assertEqual(run_r6(stair, premise)["items"][0]["status"], "问题")
        for status in ("已验收", "待验收"):
            self.assertEqual(execute({**rule, "status": status}, stair, premise)["items"][0]["status"], "需核对")

    def test_review_reasons_for_measured_items(self):
        stair = self.stair_analysis(tread=250, riser=180)
        fan = self.stair_analysis()
        fan["stairs"]["stairs"][0]["fan_or_spiral"] = True
        mismatch = self.stair_analysis()
        mismatch["stairs"]["step_dims"][0]["measurement_check"] = "不一致，图形尺寸不同"
        open_side = self.stair_analysis(width=1050)
        open_side["stairs"]["stairs"][0]["runs"][0]["walls_both_sides"] = False
        floor = {"levels": {"storey_heights_text": [{"value_m": 3.2}]}}
        tread = self.rule("stair", "tread_mm", 300, status="待验收")
        riser = self.rule("stair", "riser_mm", 175, op="≤")
        area = self.rule("room", "area_m2", 8)
        cases = [
            (tread, stair, {}, "楼梯类型不确定"),
            (riser, stair, {}, "楼梯类型不确定"),
            (tread, fan, {"stair_type": "公共"}, "扇形或螺旋踏步"),
            (riser, mismatch, {"stair_type": "公共"}, "与尺寸测量值不一致"),
            (self.rule("stair", "flight_width_m", 1), open_side, {"stair_type": "公共"}, "一侧是否临空读不出"),
            (self.rule("floor", "storey_height_m", 3, filter={"from": 1}), floor, {}, "楼层未确定"),
            (tread, self.stair_analysis(tread=280), {"stair_type": "公共"}, "规则待验收，结论最多为需核对"),
            ({**tread, "uncovered": ["南向"]}, self.stair_analysis(tread=280), {"stair_type": "公共"}, "尚未检查的适用条件：南向"),
            ({**tread, "uncovered": ["南向"]}, self.stair_analysis(tread=320), {"stair_type": "公共"}, "尚未检查的适用条件：南向"),
            ({**area, "when": {"building_height_m": {"min": 6}}}, self.room_analysis(2500), {}, "适用条件中的建筑高度未确定"),
            (area, self.room_analysis(2000), {}, "处在量取误差范围内"),
            (area, self.room_analysis(1500, "中"), {}, "房间类别为推测"),
            (self.rule("unit", "unit_area_m2", 8), self.room_analysis(1500), {"stair_type": "套内"}, "需核对套型范围"),
        ]
        for rule, analysis, premise, reason in cases:
            with self.subTest(reason=reason):
                item = execute(rule, analysis, premise)["items"][0]
                self.assertEqual(item["status"], "需核对")
                self.assertIn(reason, item["finding"])
                if reason != "规则待验收，结论最多为需核对":
                    self.assertNotIn("规则待验收", item["finding"])


from tests.unit.test_stage5_members import Stage5Base
from tests.unit.test_stage4_check_rules import _analysis_multi


class Interface(Stage5Base):
    def create(self):
        res = self.a.post("/api/my-rules", json=draft())
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["rule"]["rule_id"]

    def test_lifecycle(self):
        rid = self.create()
        tid, _ = self.upload(self.a, lambda _: _analysis_multi(), b"m1")
        original = self.a.get(f"/api/drawing/check/{tid}").json()["result"]
        self.assertNotIn("my_rules", original)
        self.assertEqual(self.a.post(f"/api/my-rules/{rid}/confirm").status_code, 409)
        self.assertEqual(self.a.post(f"/api/my-rules/{rid}/trial", json={"task_id": tid}).status_code, 200)
        self.assertEqual(self.a.post(f"/api/my-rules/{rid}/confirm").json()["status"], "已验收")
        self.a.post(f"/api/my-rules/{rid}/global", json={"value": True})
        result = self.a.post(f"/api/my-rules/tasks/{tid}/rejudge")
        self.assertEqual(result.status_code, 200, result.text)
        for field in ("rules", "issues", "issue_counts", "summary"):
            self.assertEqual(original[field], result.json()[field])
        self.assertIn("my_rules", result.json())
        self.assertEqual(self.b.get(f"/api/my-rules/{rid}").status_code, 404)
        changed = draft(value=2, source={"type": "自定义要求", "text": "卧室短边不应小于2m"})
        self.assertEqual(self.a.put(f"/api/my-rules/{rid}", json=changed).json()["rule"]["status"], "待验收")
        self.assertEqual(self.a.post(f"/api/my-rules/{rid}/confirm").status_code, 409)

    def test_expiry_and_trial_immutable(self):
        rid = self.create()
        tid, _ = self.upload(self.a, lambda _: _analysis_multi(), b"m2")
        before = self.a.get(f"/api/drawing/check/{tid}").content
        response = self.a.post(f"/api/my-rules/{rid}/trial", json={"task_id": tid})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(before, self.a.get(f"/api/drawing/check/{tid}").content)
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET created_at=? WHERE task_id=?", (time.time() - 90000, tid))
        response = self.a.post(f"/api/my-rules/{rid}/trial", json={"task_id": tid})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "analysis_expired")

    def test_snapshot_pause(self):
        src = {"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1"}
        with patch.object(M, "getter", return_value=lambda *a: {"text": "卧室短边不应小于1.8m"}):
            response = self.a.post("/api/my-rules", json=draft(source=src))
        rid = response.json()["rule"]["rule_id"]
        with patch.object(M, "getter", return_value=lambda *a: {"text": "卧室短边不应小于2m"}):
            rule = self.a.get(f"/api/my-rules/{rid}").json()
            self.assertEqual(rule["status"], "已暂停")
            self.assertEqual(self.a.post(f"/api/my-rules/{rid}/resume").status_code, 409)

    def test_snapshot_real_getter_path(self):
        for tier in ("official", "personal"):
            with self.subTest(tier=tier), patch("retrieval.clause_tools.get_clause", return_value={"text": "卧室短边不应小于1.8m", "tier": tier}):
                response = self.a.post("/api/my-rules", json=draft(source={"type": "条文", "standard_code": "TEST", "clause_id": "1.1.1", "tier": tier}))
                self.assertEqual(response.status_code, 200, response.text)
                rid = response.json()["rule"]["rule_id"]
                self.assertEqual(self.a.get(f"/api/my-rules/{rid}").json()["status"], "待验收")

    def test_form_and_legacy_rule_use_formal_standard_code(self):
        import json
        text = "卧室短边不应小于1.8m"
        source = {"type": "条文", "standard_code": "GB 55038", "clause_id": "4.1.1"}
        with patch("retrieval.clause_tools.get_clause", return_value={"standard_code": "GB 55038-2025", "text": text}):
            response = self.a.post("/api/my-rules", json=draft(source=source))
            self.assertEqual(response.status_code, 200, response.text)
            rule = response.json()["rule"]
            rid = rule["rule_id"]
            self.assertEqual(rule["source"]["standard_code"], "GB 55038-2025")
            rule["source"]["standard_code"] = "GB 55038"
            stored = json.dumps(rule, ensure_ascii=False)
            with store._lock, store._conn() as c:
                c.execute("UPDATE user_rules SET rule_json=? WHERE rule_id=?", (stored, rid))
            read = self.a.get(f"/api/my-rules/{rid}").json()
            self.assertEqual(read["source"]["standard_code"], "GB 55038-2025")
            self.assertEqual(read["source"]["snapshot"], rule["source"]["snapshot"])
            with store._lock, store._conn() as c:
                self.assertEqual(c.execute("SELECT rule_json FROM user_rules WHERE rule_id=?", (rid,)).fetchone()[0], stored)

    def test_short_codes_stable_with_same_cause_and_feedback_keys(self):
        import copy
        from drawing.revise.annotate import number_my_rule_items
        from drawing.revise.export import build_rows, merge_marks
        base = {"item": "演示", "status": "需核对", "finding": "原因", "brief": "读到数值",
                "my_rule_id": "test", "source_label": "自定义要求"}
        items = [dict(base, object_id=f"my-test-{n}") for n in range(3)]
        items[1]["status"] = "未发现问题"
        section = {"rules": [{"rule_id": "test", "name": "演示", "items": items}]}
        before = copy.deepcopy(section)
        for candidate in (section, before):
            number_my_rule_items(candidate)
        self.assertEqual(section, before)
        self.assertEqual([it.get("code") for it in items], ["M-01", None, "M-02"])
        rows = build_rows({"my_rules": section})
        self.assertEqual([r["key"] for r in rows], ["my-test|my-test-0|1", "my-test|my-test-2|1"])
        self.assertEqual([r["line2"] for r in rows], ["原因", "原因"])
        marks = [dict(r, order=n, box=[n, n, n + 10, n + 10], with_text=False, entities=[]) for n, r in enumerate(rows)]
        merged, = merge_marks(marks, min_count=2)
        self.assertEqual(merged["label"], "M-01 共 2 处")
        self.assertEqual([m["code"] for m in merged["members"]], ["M-01", "M-02"])

    def test_exports_have_section(self):
        import io
        from openpyxl import load_workbook
        from drawing.revise import export as X
        rid = self.create()
        self.a.post(f"/api/my-rules/{rid}/global", json={"value": True})
        tid, _ = self.upload(self.a, lambda _: _analysis_multi(), b"m3")
        from agent import drawing_api as D
        admin_result = D.task_payload(tid, D.ADMIN)["result"]
        self.assertNotIn("my_rules", admin_result)
        self.assertIn("my_rule_counts", admin_result)
        self.assertFalse(any(r["rule_id"].startswith("my-") for r in D.annotations_payload(tid, D.ADMIN)["rows"]))
        for name in ("annotations.dxf", "annotations.pdf", "checklist.xlsx", "checklist.pdf"):
            with self.subTest(name=name):
                response = self.a.get(f"/api/drawing/check/{tid}/export/{name}")
                self.assertEqual(response.status_code, 200, response.text[:100] if response.status_code != 200 else "")
                if name.endswith("xlsx"):
                    self.assertIn("我的规则", load_workbook(io.BytesIO(response.content)).sheetnames)
                elif name.endswith("dxf"):
                    self.assertIn("我的规则", response.content.decode())
                else:
                    import pymupdf
                    doc = pymupdf.open(stream=response.content, filetype="pdf")
                    self.assertIn("我的规则", "".join(page.get_text() for page in doc))
