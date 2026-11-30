# -*- coding: utf-8 -*-
"""图纸改后复查（V0.5 / V0.5.1）单元测试：五档复查结论、类别变化按新类别判断、消失的图纸一致性出入项、汇总项、整体偏移、差异过大
（drawing/revise/recheck.py），以及接口层的版本上限、7 天保留与对比摘要（图纸删除后仍能复查）、额度判定、反馈自动写入与"不认同"不覆盖、
对话入口、开发期的额度与删除开关（V0.5.1）。
夹具用 ezdxf 构造（tests/unit/drawing_fixtures/builder.py 的 apartment），读图与判定走真实流程，不调用 LibreDWG 与模型。"""
import copy
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_recheck.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api, drawing_tools, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.pipeline import analyze  # noqa: E402
from drawing.revise import recheck as RC  # noqa: E402
from drawing.worker import judge  # noqa: E402
from tests.unit.drawing_fixtures.builder import apartment, fake_run_in_child, read_result_from_ezdxf, sample_doc  # noqa: E402

PREMISE = {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}


def flat(bed_door=700, bed_name="卧室", with_bed_door=True, dx=0):
    """起居室 + 右侧卧室、厨房，左侧次卧、书房：卧室门宽 bed_door（< 800 mm 为问题），其余门 900–1000。dx：整体平移。"""
    rooms = [("起居室", (dx, 0, dx + 4000, 4000)), (bed_name, (dx + 4000, 0, dx + 7000, 3000)), ("厨房", (dx + 4000, 3000, dx + 6500, 5000)),
             ("次卧", (dx - 3000, 0, dx, 3000)), ("书房", (dx - 3000, 3000, dx, 6000))]
    doors = [(dx + 2000, 0, 1000, "h"), (dx + 4000, 4000, 900, "v"), (dx, 1500, 900, "v"), (dx, 3500, 900, "v")]
    if with_bed_door:
        doors.append((dx + 4000, 1500, bed_door, "v"))
    return apartment(rooms, doors)


DOCS = {b"v1": lambda: flat(700), b"v2": lambda: flat(900), b"v3": lambda: flat(650), b"v4": lambda: flat(700, "储藏间"),
        b"v5": lambda: flat(with_bed_door=False), b"mv": lambda: flat(700, dx=30000), b"xx": sample_doc}


def analysis_of(doc):
    a = analyze(None, rr=read_result_from_ezdxf(doc))
    text = json.dumps(a, ensure_ascii=False, default=str)
    return json.loads(text), judge(text, PREMISE)[0]


_cache = {}


def pair(k):
    if k not in _cache:
        a, res = analysis_of(DOCS[k]())
        _cache[k] = (json.loads(RC.dumps(RC.digest(a))), res)
    return copy.deepcopy(_cache[k])


def cmp(a, b, ratio=0.5):
    pd, pr = pair(a)
    nd, nr = pair(b)
    return RC.compare(pd, pr, nd, nr, ratio)


def bed(rc):
    """卧室门（R4）的复查行。"""
    return [x for x in rc["items"] if x["rule_id"] == "R4" and "700" in x["item"]]


class TestCompare(unittest.TestCase):
    def test_fixture_has_problem(self):
        _, r = pair(b"v1")
        r4 = [i for i in next(x for x in r["rules"] if x["id"] == "R4")["items"] if i["status"] == "问题"]
        self.assertTrue(any("700" in i["item"] for i in r4), "夹具中卧室门 700 mm 应判问题")

    def test_same_drawing_all_still(self):
        rc = cmp(b"v1", b"v1")
        self.assertTrue(rc["available"])
        self.assertEqual({x["verdict"] for x in rc["items"]}, {"仍存在"})
        self.assertEqual(rc["new_items"], [])
        self.assertEqual(rc["match"]["unmatched"], 0)
        self.assertFalse(rc["match"]["too_different"])
        self.assertIn("已解决 0 条", rc["summary_text"])

    def test_solved(self):
        rc = cmp(b"v1", b"v2")
        rows = bed(rc)
        self.assertEqual([x["verdict"] for x in rows], ["已解决"])
        self.assertEqual(rc["summary"]["已解决"], 1)
        self.assertTrue(rows[0]["prev_key"].startswith("R4|"))

    def test_still_with_values(self):
        rc = cmp(b"v1", b"v3")
        rows = bed(rc)
        self.assertEqual(rows[0]["verdict"], "仍存在")
        self.assertEqual(rows[0]["values"], "门宽 0.70 → 0.65 m")
        self.assertEqual(rc["labels"][f"R4|{rows[0]['new_object_id']}"], "仍存在")

    def test_deleted_door_is_unmatched_not_solved(self):
        rc = cmp(b"v1", b"v5")
        rows = bed(rc)
        self.assertEqual([x["verdict"] for x in rows], ["无法对应"])
        self.assertNotIn("已解决", {x["verdict"] for x in rc["items"]})

    def test_new_issue(self):
        rc = cmp(b"v2", b"v1")                 # 反过来：上一版没有问题，这次出现
        self.assertTrue(any(x["rule_id"] == "R4" and "700" in x["item"] for x in rc["new_items"]))
        self.assertEqual(rc["summary"]["本次新增"], len(rc["new_items"]))
        self.assertIn("本次新增", rc["labels"].values())

    def test_offset(self):
        rc = cmp(b"v1", b"mv")
        self.assertIsNotNone(rc["offset"])
        self.assertEqual((rc["offset"]["dx_mm"], rc["offset"]["dy_mm"]), (30000, 0))
        self.assertIn("图纸位置整体变化", rc["summary_text"])
        self.assertEqual(rc["items"], [])
        self.assertFalse(rc["match"]["too_different"])          # 整体偏移不按"差异过大"计额度

    def test_too_different(self):
        rc = cmp(b"v1", b"xx")
        self.assertTrue(rc["match"]["too_different"])
        self.assertGreater(rc["match"]["ratio"], 0.5)

    def test_digest_has_no_drawing_content(self):
        d, _ = pair(b"v1")
        self.assertEqual(set(d), {"digest_version", "doors", "plan", "egress", "stairs", "tables"})
        self.assertEqual(d["digest_version"], 2)
        self.assertEqual(set(d["tables"]), {"door_window", "area", "area_texts"})      # 只有编号、户型与面积标注的坐标，不含文字内容
        self.assertNotIn('"text"', json.dumps(d))


def _room(rid, x0, cat, conf="高", w=3000):
    return {"id": rid, "name": cat, "category": cat, "confidence": conf, "area_m2": 9, "doors": ["door-1"],
            "outline": [[x0, 0], [x0 + w, 0], [x0 + w, 3000], [x0, 3000]]}


def _dg(cat, conf="高", tables=None, area_texts=()):
    return {"doors": {"doors": [{"object_id": "door-1", "width_mm": 1000, "frame": {"c": [3000, 1500], "u": [0, 1]},
                                 "opening": {"width_mm": 1000, "bounds": [-500, 500]}, "sides": [], "location": {"x": 3000, "y": 1500}}]},
            "plan": {"views": [{"title": "平面", "rooms": [_room("V01-R001", 0, cat, conf), _room("V01-R002", 3000, "公共")]}]},
            "egress": {"views": []}, "stairs": {"stairs": []},
            "tables": {"door_window": tables or [], "area": [], "area_texts": [list(p) for p in area_texts]}}


def _hand(cat_prev="楼梯间", cat_new="储藏", st_prev="问题", st_new="未发现问题", count=None, conf_new="高"):
    """手工构造的一樘门两侧房间：类别变化、汇总项、档位变化的口径测试。"""
    it = lambda st: {"item": "门 1000 mm", "status": st, "finding": "", "location": {"x": 3000, "y": 1500, "view": "平面"},
                     "object_id": "door-1", "anno": {"code": "R4-01"}, **({"count": count} if count else {})}
    res = lambda st: {"rules": [{"id": "R4", "name": "门宽", "status": st, "items": [it(st)]}]}
    return RC.compare(_dg(cat_prev), res(st_prev), _dg(cat_new, conf_new), res(st_new))


class TestVerdictRules(unittest.TestCase):
    def test_category_change_judged_by_new(self):
        """V0.5.1：类别变了按新版判定给结论，注明类别变化；不再有"需确认"。"""
        rc = _hand()
        row = rc["items"][0]
        self.assertEqual(row["verdict"], "已解决")
        self.assertTrue(row["category_changed"])
        self.assertIn("对象类别已变化：", row["note"])
        self.assertIn("楼梯间", row["note"])
        self.assertIn("储藏", row["note"])
        self.assertIn("按新类别判断", row["note"])
        self.assertEqual(rc["summary"]["已解决"], 1)
        self.assertEqual(rc["summary"]["category_changed"], 1)
        self.assertNotIn("需确认", rc["summary"])
        self.assertNotIn("需确认", rc["summary_text"])

    def test_category_change_still(self):
        row = _hand(st_new="问题")["items"][0]
        self.assertEqual(row["verdict"], "仍存在")
        self.assertIn("按新类别判断", row["note"])

    def test_category_change_level(self):
        self.assertEqual(_hand(st_new="建议")["items"][0]["verdict"], "档位变化")

    def test_category_change_uncertain_new_not_solved(self):
        """新类别只是推测（可信度中 / 低）时不记已解决（现有规则本来不会据此判未发现问题，这里是兜底）。"""
        for conf in ("中", "低"):
            row = _hand(conf_new=conf)["items"][0]
            self.assertEqual(row["verdict"], "档位变化", conf)
            self.assertIn("新类别为推测", row["note"])

    def test_room_category_change_matched(self):
        """房间位置对应、类别变了（如卧室改成书房）：对应上，按新类别判断。"""
        def res(cat, st):
            return {"rules": [{"id": "R8", "name": "面积", "status": st, "items": [
                {"item": f"{cat}（V01-R001）使用面积", "status": st, "finding": "", "location": {"x": 1500, "y": 1500, "view": "平面"},
                 "object_id": "room-1", "room_id": "V01-R001", "category": cat, "confidence": "高", "area_m2": 9, "anno": {"code": "R8-01"}}]}]}
        rc = RC.compare(_dg("卧室"), res("卧室", "问题"), _dg("书房"), res("书房", "未发现问题"))
        row = rc["items"][0]
        self.assertEqual((row["verdict"], row["how"]), ("已解决", "位置（类别已变化）"))
        self.assertIn("卧室 → 书房", row["note"])
        rc = RC.compare(_dg("卧室"), res("卧室", "问题"), _dg("书房", "中"), {"rules": [{"id": "R8", "name": "面积", "status": "未发现问题", "items": [
            {**res("书房", "未发现问题")["rules"][0]["items"][0], "confidence": "中"}]}]})
        self.assertEqual(rc["items"][0]["verdict"], "档位变化")

    def test_same_category_solved(self):
        self.assertEqual(_hand(cat_new="楼梯间")["items"][0]["verdict"], "已解决")

    def test_unknown_to_pass_is_level_change(self):
        rc = _hand(cat_new="楼梯间", st_prev="需核对")
        self.assertEqual(rc["items"][0]["verdict"], "档位变化")
        self.assertEqual(rc["summary"]["prev_problems"], 0)        # 摘要只数上一版的问题与建议
        self.assertEqual(rc["summary"]["unknown_settled"], 1)

    def test_problem_to_suggest_is_level_change(self):
        self.assertEqual(_hand(cat_new="楼梯间", st_new="建议")["items"][0]["verdict"], "档位变化")

    def test_aggregate_never_solved(self):
        rc = _hand(cat_new="楼梯间", count=3)
        self.assertEqual(rc["items"][0]["verdict"], "档位变化")
        self.assertEqual(rc["items"][0]["note"], "汇总项不判已解决")


def _dw(new_items=None, new_status="未发现问题", codes=("M1",), table_status="读出", prev_code="M1"):
    """门窗表核对（DW）：上一版 M1 行有出入（需核对），新版该项消失。"""
    prev_it = {"item": prev_code, "status": "需核对", "finding": "数量不一致", "location": {"x": 3000, "y": 1500, "view": "平面"},
               "object_id": "door-1", "code": prev_code, "anno": {"code": "DW-01"}}
    prev = {"rules": [], "consistency": {"sections": [{"id": "DW", "name": "门窗表核对", "status": "需核对", "items": [prev_it]}]}}
    items = new_items if new_items is not None else [{"item": "整体", "status": "未发现问题", "finding": "一致"}]
    new = {"rules": [], "consistency": {"sections": [{"id": "DW", "name": "门窗表核对", "status": new_status, "items": items, "notes": []}]}}
    tabs = [{"status": table_status, "codes": list(codes)}]
    return RC.compare(_dg("卧室", tables=tabs), prev, _dg("卧室", tables=tabs), new)


class TestGoneConsistency(unittest.TestCase):
    """V0.5.1：只在有出入时出项的检查，消失的项满足前提才记已解决。"""

    def test_dw_gone_solved(self):
        rc = _dw()
        row = rc["items"][0]
        self.assertEqual((row["verdict"], row["how"], row["gone"]), ("已解决", "不再出现", True))
        self.assertIn(RC.GONE_NOTE, row["note"])
        self.assertEqual((rc["summary"]["consistency_prev"], rc["summary"]["consistency_resolved"]), (1, 1))
        self.assertIn("1 条本次核对一致", rc["summary_text"])

    def test_dw_preconditions(self):
        cases = {
            "表没读出": _dw(new_status="不适用", new_items=[{"item": "整体", "status": "不适用", "object_id": "DW-整体"}]),
            "表结构读不出": _dw(table_status="未读出", new_items=[{"item": "门窗表", "status": "需核对", "object_id": "dw-table-1-2"}], new_status="需核对"),
            "编号读不全": _dw(new_items=[{"item": "图上门窗编号读不全", "status": "需核对", "object_id": "dw-code-read-low"}], new_status="需核对"),
            "格子读不出": _dw(new_items=[{"item": "门窗表中读不出的格子", "status": "需核对", "object_id": "dw-unread-cells", "codes": ["M1"]}], new_status="需核对"),
            "表中没有该编号": _dw(codes=("M2",)),
            "仍有出入": _dw(new_items=[{"item": "M1", "status": "需核对", "object_id": "dw-M1", "code": "M1", "location": {"text": "门窗表 M1 行"}}], new_status="需核对"),
        }
        for why, rc in cases.items():
            row = rc["items"][0]
            self.assertEqual(row["verdict"], "无法对应", why)
            self.assertFalse(row["gone"], why)
            self.assertIn("不能确认已改好", row["note"], why)

    def test_old_digest_without_tables_not_solved(self):
        prev_it = {"item": "M1", "status": "需核对", "location": {"x": 3000, "y": 1500, "view": "平面"}, "object_id": "door-1", "code": "M1"}
        prev = {"rules": [], "consistency": {"sections": [{"id": "DW", "status": "需核对", "items": [prev_it]}]}}
        new = {"rules": [], "consistency": {"sections": [{"id": "DW", "status": "未发现问题", "items": [{"item": "整体", "status": "未发现问题"}]}]}}
        nd = _dg("卧室")
        del nd["tables"]
        self.assertEqual(RC.compare(_dg("卧室"), prev, nd, new)["items"][0]["verdict"], "无法对应")

    def test_r12_area_text_gone(self):
        prev_it = {"item": "卧室（V01-R001）面积标注", "status": "需核对", "finding": "相差 1.2 m²", "location": {"x": 1500, "y": 1500, "view": "平面"},
                   "object_id": "room-1", "room_id": "V01-R001"}
        prev = {"rules": [], "consistency": {"sections": [{"id": "R12", "status": "需核对", "items": [prev_it], "notes": []}]}}
        new = {"rules": [], "consistency": {"sections": [{"id": "R12", "status": "未发现问题", "items": [{"item": "整体", "status": "未发现问题"}], "notes": []}]}}
        rc = RC.compare(_dg("卧室"), prev, _dg("卧室", area_texts=[(1500, 1500)]), new)
        self.assertEqual(rc["items"][0]["verdict"], "已解决")
        rc = RC.compare(_dg("卧室"), prev, _dg("卧室"), new)                        # 新版该房间没有面积标注：没有核对
        self.assertEqual(rc["items"][0]["verdict"], "无法对应")

    def test_read_fail_items_are_not_discrepancies(self):
        self.assertFalse(RC.is_discrepancy("DW", {"item": "图上门窗编号读不全", "object_id": "dw-code-read-low"}))
        self.assertFalse(RC.is_discrepancy("R12", {"item": "面积表", "object_id": "area-table-1-2"}))
        self.assertFalse(RC.is_discrepancy("R4", {"item": "门", "object_id": "door-1"}))
        self.assertTrue(RC.is_discrepancy("DW", {"item": "M1", "object_id": "door-1", "code": "M1"}))


# ---------------- 接口 ----------------
def fake_child(dwg_path, premise, work, timeout, plan_ai=False):
    """按上传内容（文件头后的标记）选夹具；"unsup" 模拟格式不支持。"""
    data = Path(dwg_path).read_bytes()
    key = data[6:8]
    if key == b"un":
        return {"ok": True, "whole_status": "格式不支持", "seconds": 0.1,
                "result": {"disclaimer": "", "whole": {"status": "格式不支持", "issues": []}, "supported": True, "overall": "不适用", "summary": {}, "rules": []}}
    return fake_run_in_child(dwg_path, premise, work, timeout, plan_ai, doc_factory=DOCS[key])


def dwg(key):
    return b"AC1018"[:6] + key + b"\0" * 100


def login(c):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv["uid"]


def wait(c, tid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/drawing/check/{tid}").json()
        if d["status"] not in ("queued", "running"):
            return d
        time.sleep(0.05)
    raise AssertionError("任务没有完成")


class TestReviseApi(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = login(self.c)
        self.p = mock.patch.object(drawing_api, "run_in_child", side_effect=fake_child)
        self.p.start()
        self.addCleanup(self.p.stop)

    def up(self, key, name="a.dwg"):
        tid = self.c.post("/api/drawing/check", files={"file": (name, dwg(key))}, data={"stair_type": "公共"}).json()["task_id"]
        return wait(self.c, tid)

    def revise(self, tid, key, name="b.dwg"):
        r = self.c.post(f"/api/drawing/check/{tid}/revise", files={"file": (name, dwg(key))})
        return r

    def test_revise_flow_not_counted_and_feedback(self):
        d1 = self.up(b"v1")
        used = self.c.get("/api/drawing/rules").json()["quota"]["used_today"]
        r = self.revise(d1["task_id"], b"v2")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["revision"], r.json()["parent_task_id"]), (2, d1["task_id"]))
        d2 = wait(self.c, r.json()["task_id"])
        self.assertEqual(d2["status"], "done")
        self.assertFalse(d2["counted"])
        self.assertEqual(self.c.get("/api/drawing/rules").json()["quota"]["used_today"], used)       # 复查不计额度
        rc = d2["result"]["recheck"]
        self.assertTrue(rc["available"])
        self.assertEqual(rc["prev"]["task_id"], d1["task_id"])
        self.assertGreaterEqual(rc["summary"]["已解决"], 1)
        self.assertEqual([x["revision"] for x in d2["revisions"]], [1, 2])
        self.assertTrue(d2["can_revise"])
        self.assertFalse(self.c.get(f"/api/drawing/check/{d1['task_id']}").json()["can_revise"])       # 只有最新一版能再上传
        # 已解决 → 上一版的反馈自动写"已解决"（复查确认）
        fb = drawing_api.feedback_map(d1["task_id"])
        solved = [x["prev_key"] for x in rc["items"] if x["verdict"] == "已解决"]
        self.assertTrue(solved)
        self.assertTrue(all(fb[k]["value"] == "resolved" and fb[k]["source"] == "recheck" for k in solved))
        counts = json.loads(drawing_api._task(d1["task_id"])["feedback_counts_json"])
        self.assertEqual(counts["resolved_by_recheck"], len(solved))

    def test_disagree_kept_when_still(self):
        d1 = self.up(b"v1")
        ann = self.c.get(f"/api/drawing/check/{d1['task_id']}/annotations").json()
        row = next(x for x in ann["rows"] if x["rule_id"] == "R4" and "700" in x["line1"])
        r = self.c.post(f"/api/drawing/check/{d1['task_id']}/items/{row['object_id']}/feedback", json={"rule_id": "R4", "nth": row["nth"], "value": "disagree"})
        self.assertEqual(r.status_code, 200, r.text)
        d2 = wait(self.c, self.revise(d1["task_id"], b"v3").json()["task_id"])
        self.assertIn("仍存在", {x["verdict"] for x in d2["result"]["recheck"]["items"]})
        self.assertEqual(drawing_api.feedback_map(d1["task_id"])[row["key"]]["value"], "disagree")

    def test_unmatched_not_written(self):
        d1 = self.up(b"v1")
        d2 = wait(self.c, self.revise(d1["task_id"], b"v5").json()["task_id"])
        rc = d2["result"]["recheck"]
        gone = [x for x in rc["items"] if x["verdict"] == "无法对应"]
        self.assertTrue(gone)
        fb = drawing_api.feedback_map(d1["task_id"])
        self.assertTrue(all(x["prev_key"] not in fb for x in gone))

    def test_revision_limit_and_latest(self):
        d1 = self.up(b"v1")
        d2 = wait(self.c, self.revise(d1["task_id"], b"v1").json()["task_id"])
        r = self.revise(d1["task_id"], b"v1")
        self.assertEqual((r.status_code, r.json()["code"]), (409, "not_latest"))
        with mock.patch.dict(os.environ, {"DRAWING_REVISION_LIMIT": "2"}):
            r = self.revise(d2["task_id"], b"v1")
            self.assertEqual((r.status_code, r.json()["code"]), (409, "revision_limit"))
            self.assertFalse(self.c.get(f"/api/drawing/check/{d2['task_id']}").json()["can_revise"])

    def test_recheck_after_files_deleted_and_result_expiry(self):
        d1 = self.up(b"v1")
        tid = d1["task_id"]
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 30 * 3600, tid))
            drawing_api.cleanup()
            self.assertFalse(drawing_api._task_dir(tid).exists())                 # 图纸文件已删除
            d = self.c.get(f"/api/drawing/check/{tid}").json()
            self.assertTrue(d["files_expired"])
            self.assertTrue(d["can_revise"])
            d2 = wait(self.c, self.revise(tid, b"v2").json()["task_id"])
            self.assertTrue(d2["result"]["recheck"]["available"])                   # 只用对比摘要，仍能逐条对比
            self.assertGreaterEqual(d2["result"]["recheck"]["summary"]["已解决"], 1)
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 8 * 86400, d2["task_id"]))
        drawing_api.cleanup()
        r = self.revise(d2["task_id"], b"v2")
        self.assertEqual((r.status_code, r.json()["code"]), (410, "expired"))

    def test_too_different_counted_as_new(self):
        d1 = self.up(b"v1")
        used = self.c.get("/api/drawing/rules").json()["quota"]["used_today"]
        d2 = wait(self.c, self.revise(d1["task_id"], b"xx").json()["task_id"])
        self.assertTrue(d2["counted"])
        self.assertEqual(self.c.get("/api/drawing/rules").json()["quota"]["used_today"], used + 1)
        self.assertEqual((d2["revision"], d2["converted_from"], d2["parent_task_id"]), (1, d1["task_id"], None))
        self.assertIn("已作为新的检查", d2["revise_note"])
        self.assertTrue(d2["result"]["recheck"]["converted"])
        self.assertTrue(self.c.get(f"/api/drawing/check/{d1['task_id']}").json()["can_revise"])     # 上一版仍是它那份图纸的最新一版

    def test_too_different_without_quota_fails(self):
        d1 = self.up(b"v1")
        with mock.patch.dict(os.environ, {"DRAWING_DAILY_LIMIT": "1"}):
            d2 = wait(self.c, self.revise(d1["task_id"], b"xx").json()["task_id"])
        self.assertEqual(d2["status"], "failed")
        self.assertIn("差异过大", d2["error"])
        self.assertIn("今日额度已用完，请明天再上传", d2["error"])          #
        self.assertFalse(d2["counted"])

    def test_unsupported_revision_not_counted(self):
        d1 = self.up(b"v1")
        used = self.c.get("/api/drawing/rules").json()["quota"]["used_today"]
        d2 = wait(self.c, self.revise(d1["task_id"], b"un").json()["task_id"])
        self.assertFalse(d2["counted"])
        self.assertFalse(d2["result"]["recheck"]["available"])
        self.assertEqual(self.c.get("/api/drawing/rules").json()["quota"]["used_today"], used)

    def test_revise_does_not_need_quota(self):
        d1 = self.up(b"v1")
        with mock.patch.dict(os.environ, {"DRAWING_DAILY_LIMIT": "1"}):            # 今日额度已用完
            r = self.revise(d1["task_id"], b"v2")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(wait(self.c, r.json()["task_id"])["status"], "done")

    def test_chat_entry_confirm_enforced(self):
        d1 = self.up(b"v1")
        s = {"state": {"drawing_task_id": d1["task_id"]}}
        r = drawing_tools.execute("drawing_revise", {}, s, self.code, "我改好了，再查一下")
        self.assertEqual(r["status"], "confirm")
        self.assertIn("第 2 版复查吗", r["text"])
        self.assertNotIn("upload", r)
        r = drawing_tools.execute("drawing_revise", {}, s, self.code, "确认")
        self.assertEqual(r["status"], "upload")
        self.assertEqual(r["upload"], {"task_id": d1["task_id"], "revision": 2})
        r = drawing_tools.execute("drawing_revise", {}, s, self.code, "确认")          # 待确认已用掉：重新复述
        self.assertEqual(r["status"], "confirm")



class TestDevSwitches(unittest.TestCase):
    """V0.5.1（产品 11/08）：开发期可关闭额度与删除；代码默认为上线值。"""

    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = login(self.c)
        self.p = mock.patch.object(drawing_api, "run_in_child", side_effect=fake_child)
        self.p.start()
        self.addCleanup(self.p.stop)

    def up(self, key):
        r = self.c.post("/api/drawing/check", files={"file": ("a.dwg", dwg(key))}, data={"stair_type": "公共"})
        return r

    def test_defaults_are_production(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DRAWING_DAILY_LIMIT", "DRAWING_REVISE_QUOTA", "DRAWING_RETENTION_HOURS", "DRAWING_RESULT_RETENTION_DAYS"))}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(drawing_api.rconfig, "load_env", return_value={}):
            self.assertEqual((drawing_api.daily_limit(), drawing_api.retention_hours(), drawing_api.result_retention_days()), (5, 24, 7))
            self.assertTrue(drawing_api.quota_enabled() and drawing_api.revise_quota_enabled())
            self.assertTrue(drawing_api.files_auto_delete() and drawing_api.results_auto_delete())
            self.assertEqual(drawing_api.dev_notices(), [])
            self.assertIn("上传后保留 24 小时", drawing_api.privacy_text())
            self.assertIn("检查结果（不含图纸）保留 7 天", drawing_api.privacy_text())
            self.assertNotIn(drawing_api.DEV_PRIVACY, drawing_api.privacy_text())

    def test_quota_off(self):
        with mock.patch.dict(os.environ, {"DRAWING_DAILY_LIMIT": "0"}):
            for _ in range(3):
                r = self.up(b"v1")
                self.assertEqual(r.status_code, 200, r.text)
                wait(self.c, r.json()["task_id"])
            q = self.c.get("/api/drawing/rules").json()["quota"]
            self.assertTrue(q["unlimited"])
            self.assertEqual(q["daily_limit"], 0)
            self.assertGreater(q["remaining"], 0)
            self.assertGreaterEqual(q["used_today"], 3)                 # 用量照常统计
            self.assertIn("图纸每日额度已关闭（仅限开发）", drawing_api.dev_notices())
        with mock.patch.dict(os.environ, {"DRAWING_DAILY_LIMIT": "1"}):  # 打开后照常限额
            r = self.up(b"v1")
            self.assertEqual((r.status_code, r.json()["code"]), (429, "drawing_daily_limit"))

    def test_revise_quota_off(self):
        d1 = wait(self.c, self.up(b"v1").json()["task_id"])
        used = self.c.get("/api/drawing/rules").json()["quota"]["used_today"]
        with mock.patch.dict(os.environ, {"DRAWING_REVISE_QUOTA": "0", "DRAWING_DAILY_LIMIT": "1"}):     # 额度已用完也不失败
            d2 = wait(self.c, self.c.post(f"/api/drawing/check/{d1['task_id']}/revise", files={"file": ("b.dwg", dwg(b"xx"))}).json()["task_id"])
            self.assertEqual(d2["status"], "done")
            self.assertFalse(d2["counted"])
            self.assertEqual(d2["converted_from"], d1["task_id"])            # 差异过大的判断与提示照常
            self.assertIn("差异过大", d2["revise_note"])
            self.assertIn("复查不计额度", d2["revise_note"])
            self.assertFalse(d2["revise_quota"])
            self.assertEqual(self.c.get("/api/drawing/rules").json()["quota"]["used_today"], used)

    def test_retention_off(self):
        d1 = wait(self.c, self.up(b"v1").json()["task_id"])
        tid = d1["task_id"]
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 30 * 86400, tid))
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "0", "DRAWING_RESULT_RETENTION_DAYS": "0"}):
            drawing_api.cleanup()
            self.assertTrue((drawing_api._task_dir(tid) / "analysis.json").exists())       # 30 天前的图纸也不删除
            d = self.c.get(f"/api/drawing/check/{tid}").json()
            self.assertEqual(d["status"], "done")
            self.assertFalse(d["files_expired"])
            self.assertIsNone(d["expires_at"])
            self.assertIsNone(d["results_expire_at"])
            self.assertEqual(d["auto_delete"], {"files": False, "results": False})
            self.assertIn(tid, [t["task_id"] for t in self.c.get("/api/drawing/tasks").json()["tasks"]])
            rules = self.c.get("/api/drawing/rules").json()
            self.assertIn(drawing_api.DEV_PRIVACY, rules["privacy"])
            self.assertNotIn("7 天", rules["privacy"])
            self.assertIn("图纸与结果不自动删除（仅限开发）", drawing_api.dev_notices())
            with mock.patch("agent.app.get_library", return_value=mock.Mock(catalog=[], records=[], regulations={})):
                h = self.c.get("/api/health").json()
            self.assertIn("图纸与结果不自动删除（仅限开发）", h["drawing"]["notices"])
            self.assertFalse(h["drawing"]["delete_files"])
        drawing_api.cleanup()                                                               # 打开后照常删除
        self.assertFalse(drawing_api._task_dir(tid).exists())
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["status"], "expired")

    def test_only_files_retention_off(self):
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "0"}):
            self.assertEqual(drawing_api.dev_notices(), ["图纸文件不自动删除（仅限开发）"])
            t = drawing_api.privacy_text()
            self.assertIn(drawing_api.DEV_PRIVACY, t)
            self.assertIn("保留 7 天", t)


if __name__ == "__main__":
    unittest.main()
