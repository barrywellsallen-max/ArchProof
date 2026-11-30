# -*- coding: utf-8 -*-
"""V0.10 第四节（"检查不适用"口径）与第五节（删除评论）单元测试。

覆盖：
1. 门（R4 等，两侧类别组合不分先后、忽略门宽）与房间（R8/R9/R16 等，仅房间类别、忽略面积与门数）条件生成；
2. 特征取不出时置灰/422 与明确原因（一侧不确定、房间低/中可信度、非单位置规则）；
3. 预览与保存、原结论为"问题"须二次确认（422 confirm_fail_required → 传 confirm_fail=True 生效）；
4. 命中项改判为"未发现问题"并注明依据、计数变化、不扣额度、版本 "核对口径（第 n 次）"；
5. 用户逐个确认优先、单处排除/恢复、暂停/恢复、撤销恢复原判定、多条口径冲突不套用、base_version 409；
6. pending-proposals 与 apply 兼容 waive（含"问题"二次确认、规则上限、comments adopted=True）；
7. 删除评论权限（本人与共享项目所有者可删，其余成员 403 owner_only）、软删除整串、不退额度、不影响已采纳口径、管理后台保留并标"已删除"；
8. 无不适用口径且无删除评论时，判定、接口与后台日志逐字节不变。
"""
import copy
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_waive_rules_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import admin_stats, auth, check_rules, core, drawing_api, members, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402
from tests.unit.test_stage4_check_rules import _dwg, _fake_child_for, _sq, _wait  # noqa: E402

core.PREFETCH = False


def _login_user(c, username=None):
    u = username or f"wv_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"], u


def _waive_analysis():
    """构造同时触发 R4 / R8 / R9 / R16 问题与需核对，以及特征取不出位置的平面与构件数据。"""
    rooms = [
        # 确定卧室（无外窗、面积 3.8 m²）：触发 R8 问题 + R9 问题
        {
            "id": "V01-R001", "object_id": "room-bed-1", "kind": "房间",
            "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"],
            "confidence": "高", "name_status": "确定", "area_m2": 3.8, "unit": "U01",
            "windows": 0, "outline": _sq(0, 0, 2000, 1900), "doors": ["d-bed-kit-1"],
        },
        # 确定厨房（面积 6.0 m²）：触发与卧室门组合
        {
            "id": "V01-R002", "object_id": "room-kit-1", "kind": "房间",
            "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"],
            "confidence": "高", "name_status": "确定", "area_m2": 6.0, "unit": "U01",
            "windows": 1, "outline": _sq(2000, 0, 2500, 2400), "doors": ["d-bed-kit-1"],
        },
        # 确定客厅（另一户，作为门组合对调与 R8 另一类）
        {
            "id": "V01-R003", "object_id": "room-liv-1", "kind": "房间",
            "name": "起居室", "names": ["起居室"], "category": "起居室/客厅", "categories": ["起居室/客厅"],
            "confidence": "高", "name_status": "确定", "area_m2": 18.0, "unit": "U01",
            "windows": 1, "outline": _sq(4500, 0, 4500, 4000), "doors": ["d-bed-bath-unc"],
        },
        # U02 第二间无外窗确定卧室（面积 10.0 m²，R8 同类命中但面积不同）
        {
            "id": "V01-R004", "object_id": "room-bed-2", "kind": "房间",
            "name": "主卧", "names": ["主卧"], "category": "卧室", "categories": ["卧室"],
            "confidence": "高", "name_status": "确定", "area_m2": 10.0, "unit": "U02",
            "windows": 0, "outline": _sq(20000, 0, 4000, 2500), "doors": ["d-kit-bed-2"],
        },
        # U02 确定厨房
        {
            "id": "V01-R005", "object_id": "room-kit-2", "kind": "房间",
            "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"],
            "confidence": "高", "name_status": "确定", "area_m2": 5.5, "unit": "U02",
            "windows": 1, "outline": _sq(24000, 0, 2200, 2500), "doors": ["d-kit-bed-2"],
        },
        # 推测（中可信度）客厅（无外窗 -> R8 检查但特征可信度不够）：用于验证 R8 不适用特征取不出置灰
        {
            "id": "V01-R006", "object_id": "room-mid-1", "kind": "房间",
            "name": "起居室", "names": ["起居室"], "category": "起居室/客厅", "categories": ["起居室/客厅"],
            "confidence": "中", "name_status": "推测", "area_m2": 14.0, "unit": "U01",
            "windows": 0, "outline": _sq(9000, 0, 3500, 4000), "doors": ["d-bed-bath-unc"],
        },
        # 未识别（低可信度）房间
        {
            "id": "V01-R007", "object_id": "room-low-1", "kind": "房间",
            "name": None, "names": [], "category": None, "categories": [],
            "confidence": "低", "name_status": "未识别", "area_m2": 6.2, "unit": "U02",
            "windows": 0, "outline": _sq(26200, 0, 2500, 2480), "doors": [],
        },
    ]
    plan_doors = [
        # U01：卧室 ↔ 厨房，宽 650mm -> R4 强制性问题（<700mm）
        {
            "id": "d-bed-kit-1", "x": 2000, "y": 500, "width_mm": 650, "side_pts": [[1800, 500], [2200, 500]],
            "sides": [
                {"room": "V01-R001", "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"], "confidence": "高"},
                {"room": "V01-R002", "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"], "confidence": "高"},
            ],
        },
        # U02：厨房 ↔ 卧室（两侧顺序相反、门宽不同 680mm -> 仍为 R4 强制性问题 <700mm）
        {
            "id": "d-kit-bed-2", "x": 24000, "y": 500, "width_mm": 680, "side_pts": [[23800, 500], [24200, 500]],
            "sides": [
                {"room": "V01-R005", "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"], "confidence": "高"},
                {"room": "V01-R004", "name": "主卧", "names": ["主卧"], "category": "卧室", "categories": ["卧室"], "confidence": "高"},
            ],
        },
        # 一侧可信度低/中：起居室(高) ↔ 卫生间(中推测)，不能抽取出不适用口径
        {
            "id": "d-bed-bath-unc", "x": 9000, "y": 500, "width_mm": 650, "side_pts": [[8800, 500], [9200, 500]],
            "sides": [
                {"room": "V01-R003", "name": "起居室", "names": ["起居室"], "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高"},
                {"room": "V01-R006", "name": "卫生间", "names": ["卫生间"], "category": "卫生间", "categories": ["卫生间"], "confidence": "中"},
            ],
        },
    ]
    return {
        "file": "waive.dwg",
        "whole": {"status": "完成"},
        "plan": {
            "status": "完成",
            "views": [{
                "index": 0, "title": "标准层平面图", "floors": [1], "status": "可处理", "scale": "1:100",
                "box": [0, -1000, 35000, 10000],
                "rooms": rooms, "doors": plan_doors, "units": [
                    {"id": "U01", "object_id": "unit-0-u1", "rooms": ["V01-R001", "V01-R002", "V01-R003", "V01-R006"], "reliable": True},
                    {"id": "U02", "object_id": "unit-0-u2", "rooms": ["V01-R004", "V01-R005", "V01-R007"], "reliable": False},
                ],
                "unit_boundaries": [], "stairs": [], "elevators": [], "cabinets": [], "area_outlines": [],
            }],
        },
        "doors": {
            "doors": [
                {"object_id": "d-bed-kit-1", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "d-bed-kit-1", "text": "标准层平面图 / 卧室 ↔ 厨房", "x": 2000, "y": 500}},
                {"object_id": "d-kit-bed-2", "kind": "单扇平开", "width_mm": 680, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "d-kit-bed-2", "text": "标准层平面图 / 厨房 ↔ 主卧", "x": 24000, "y": 500}},
                {"object_id": "d-bed-bath-unc", "kind": "单扇平开", "width_mm": 650, "code": None, "notes": [],
                 "location": {"view": "标准层平面图", "floors": [1], "rooms": "d-bed-bath-unc", "text": "标准层平面图 / 起居室 ↔ 卫生间", "x": 9000, "y": 500}},
            ],
            "stats": {},
        },
        "windows": {"windows": [], "stats": {}},
        "levels": {"levels": [], "storey_heights": {}},
        "tables": {"door_window": [], "area": []},
        "rooms": {"rooms": []},
        "texts": [],
        "openings": [],
        "egress": {"status": "完成", "height": {"value_m": 24.0, "source": "文字", "basis": "图中文字"},
                   "views": [{"index": 0, "title": "标准层平面图", "floors": [1], "ground": True,
                              "units": [], "spaces": [], "stairs": [], "antechambers": [],
                              "paths": [], "exits": [], "unit_doors": [], "door_swings": [], "outdoor_doors": []}]},
    }


def _find_item(task, rule_id, object_id):
    for ru in (task.get("result") or {}).get("rules") or []:
        if ru.get("id") != rule_id:
            continue
        for it in ru.get("items") or []:
            if it.get("object_id") == object_id:
                return it
    return None


class TestWaiveCheckRulesAndDeleteComments(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        self.uid, self.uname = _login_user(self.c)

    def _upload(self, factory, project_id=None, name="waive.dwg", tag=b"wv", client=None):
        cl = client or self.c
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            data = {"premise_json": json.dumps({"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}, ensure_ascii=False)}
            if project_id:
                data["project_id"] = project_id
            r = cl.post("/api/drawing/check", files={"file": (name, _dwg(tag))}, data=data)
            self.assertEqual(r.status_code, 200, r.text)
            done = _wait(cl, r.json()["task_id"])
            if (done.get("confirm") or {}).get("status") == "pending":
                sk = cl.post(f"/api/drawing/check/{done['task_id']}/confirm/skip")
                self.assertEqual(sk.status_code, 200, sk.text)
                done = cl.get(f"/api/drawing/check/{done['task_id']}").json()
            return done

    def test_1_conditions_preview_and_unextractable_422(self):
        """1. 门（两侧组合不分先后、忽略门宽）与房间条件生成、预览、不可抽取时置灰 422 原因。"""
        proj = self.c.post("/api/projects", json={"name": "不适用条件测试"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _waive_analysis(), project_id=pid, name="1号楼.dwg", tag=b"w1")
        tid = t1["task_id"]

        # 确认 d-bed-kit-1 在 R4 原结论为"问题"
        it_r4 = _find_item(t1, "R4", "d-bed-kit-1")
        self.assertIsNotNone(it_r4)
        self.assertEqual(it_r4["status"], "问题")

        # 1) 门不适用预览：两侧 [卧室, 厨房] 排序后应命中 d-bed-kit-1 与反向且不同宽度的 d-kit-bed-2
        pv = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-bed-kit-1", "scope": "project",
        })
        self.assertEqual(pv.status_code, 200, pv.text)
        pvd = pv.json()
        self.assertEqual(pvd["kind"], "waive")
        self.assertEqual(pvd["rule_id"], "R4")
        self.assertEqual(pvd["conditions"]["target_type"], "door")
        self.assertEqual(sorted(pvd["conditions"]["side_categories"]), ["卧室", "厨房"])
        self.assertNotIn("width_mm", pvd["conditions"])
        self.assertEqual(pvd["counts"]["total"], 2)
        self.assertEqual(pvd["counts"]["other"], 1)
        self.assertEqual(pvd["fail_count"], 2)
        self.assertIn("强制性条文问题", pvd["fail_warning"])

        # 2) 房间不适用预览（R8）：应忽略面积（3.8 vs 10.0）命中 room-bed-1 与 room-bed-2
        pv_r8 = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R8", "object_id": "room-bed-1", "scope": "view",
        })
        self.assertEqual(pv_r8.status_code, 200, pv_r8.text)
        r8d = pv_r8.json()
        self.assertEqual(r8d["conditions"]["target_type"], "room")
        self.assertEqual(r8d["conditions"]["room_category"], "卧室")
        self.assertNotIn("max_area_m2", r8d["conditions"])
        self.assertEqual({x["object_id"] for x in r8d["applied"]}, {"room-bed-1", "room-bed-2"})

        # 3) 特征取不出时置灰/422：门一侧中可信度（未确认）
        bad_door = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-bed-bath-unc",
        })
        self.assertEqual(bad_door.status_code, 422)
        self.assertIn("不确定", bad_door.json()["detail"])

        # 4) 房间中可信度（推测）在 R8 下不可作为不适用源
        bad_room = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R8", "object_id": "room-mid-1",
        })
        self.assertEqual(bad_room.status_code, 422)
        self.assertIn("可信度", bad_room.json()["detail"])

        # 5) 整图/非单位置规则（如 R1）不可设为不适用
        bad_rule = self.c.post(f"/api/drawing/check/{tid}/check-rules/preview", json={
            "kind": "waive", "rule_id": "R1", "object_id": "room-bed-1",
        })
        self.assertEqual(bad_rule.status_code, 422)

    def test_2_confirm_fail_rejudge_verdict_and_lifecycle(self):
        """2. 问题二次确认、改判未发现问题、计数字与版本、单处排除/暂停/撤销/冲突与版本 409。"""
        proj = self.c.post("/api/projects", json={"name": "不适用全生命周期"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _waive_analysis(), project_id=pid, name="1号楼.dwg", tag=b"w2")
        tid = t1["task_id"]
        orig_fail = t1["result"]["issue_counts"]["问题"]
        orig_pass = sum((ru.get("counts") or {}).get("未发现问题", 0) for ru in t1["result"]["rules"])
        quota_before = auth.quota(self.uid)

        # 未传 confirm_fail 时保存含"问题"的不适用口径 -> 422 confirm_fail_required
        r_no_cf = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-bed-kit-1", "scope": "project",
        })
        self.assertEqual(r_no_cf.status_code, 422)
        self.assertEqual(r_no_cf.json()["code"], "confirm_fail_required")

        # 传入 confirm_fail=True -> 200，立即重判，版本名 "核对口径（第 1 次）"，不扣额度
        r_ok = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R4", "object_id": "d-bed-kit-1", "scope": "project", "confirm_fail": True,
        })
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        res_ok = r_ok.json()
        rule_id = res_ok["rule"]["rule_id"]
        self.assertEqual(res_ok["rule"]["kind"], "waive")
        self.assertEqual(res_ok["result"]["version_kind"], "核对口径（第 1 次）")
        self.assertEqual(res_ok["recheck_count"], 0)
        self.assertEqual(auth.quota(self.uid), quota_before)

        # 检查两樘命中的 R4 门均变为"未发现问题"，带核对口径注明与 check_rule_* 字段
        for oid in ("d-bed-kit-1", "d-kit-bed-2"):
            it = _find_item(res_ok, "R4", oid)
            self.assertEqual(it["status"], "未发现问题")
            self.assertTrue(it["user_provided"])
            self.assertEqual(it["user_basis"], "核对口径")
            self.assertEqual(it["check_rule_id"], rule_id)
            self.assertEqual(it["check_rule_kind"], "waive")
            self.assertIn("核对口径：", it["finding"])
        # 总结计数的"问题"应恰好减少 2、"未发现问题"增加 2
        self.assertEqual(res_ok["result"]["issue_counts"]["问题"], orig_fail - 2)
        new_pass = sum((ru.get("counts") or {}).get("未发现问题", 0) for ru in res_ok["result"]["rules"])
        self.assertEqual(new_pass, orig_pass + 2)

        # 冲突检查：base_version 传旧版本 0 -> 409 stale_version
        r_stale = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R8", "object_id": "room-bed-1", "scope": "project",
            "confirm_fail": True, "base_version": 0,
        })
        self.assertEqual(r_stale.status_code, 409)
        self.assertEqual(r_stale.json()["code"], "stale_version")

        # 单处排除 d-kit-bed-2 -> 该处恢复为"问题"，d-bed-kit-1 仍为"未发现问题"
        ex = self.c.post(f"/api/drawing/check-rules/{rule_id}/exclude", json={
            "task_id": tid, "object_id": "d-kit-bed-2", "base_version": res_ok["result"]["version"],
        })
        self.assertEqual(ex.status_code, 200, ex.text)
        ex_task = ex.json()["task"]
        self.assertEqual(_find_item(ex_task, "R4", "d-kit-bed-2")["status"], "问题")
        self.assertEqual(_find_item(ex_task, "R4", "d-bed-kit-1")["status"], "未发现问题")

        # 恢复单处排除 -> 再次变为"未发现问题"
        unex = self.c.post(f"/api/drawing/check-rules/{rule_id}/unexclude", json={
            "task_id": tid, "object_id": "d-kit-bed-2", "base_version": ex_task["result"]["version"],
        })
        self.assertEqual(unex.status_code, 200, unex.text)
        self.assertEqual(_find_item(unex.json()["task"], "R4", "d-kit-bed-2")["status"], "未发现问题")

        # 暂停口径 -> 两樘门均回到原判定"问题"
        paused = self.c.patch(f"/api/drawing/check-rules/{rule_id}", json={"status": "paused"})
        self.assertEqual(paused.status_code, 200, paused.text)
        after_pause = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(_find_item(after_pause, "R4", "d-bed-kit-1")["status"], "问题")
        self.assertEqual(_find_item(after_pause, "R4", "d-kit-bed-2")["status"], "问题")

        # 恢复口径 -> 回到"未发现问题"
        resumed = self.c.patch(f"/api/drawing/check-rules/{rule_id}", json={"status": "active", "text": "自定义不检查说明"})
        self.assertEqual(resumed.status_code, 200, resumed.text)
        after_resume = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(_find_item(after_resume, "R4", "d-bed-kit-1")["status"], "未发现问题")
        self.assertIn("自定义不检查说明", _find_item(after_resume, "R4", "d-bed-kit-1")["finding"])

        # 验证房间逐个确认或用户门类别覆盖时优先级高（不被不适用覆盖）；先测试 R8 房间口径 + 撤销恢复
        r8_ok = self.c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "kind": "waive", "rule_id": "R8", "object_id": "room-bed-1", "scope": "project", "confirm_fail": True,
        })
        self.assertEqual(r8_ok.status_code, 200, r8_ok.text)
        r8_id = r8_ok.json()["rule"]["rule_id"]
        self.assertEqual(_find_item(r8_ok.json(), "R8", "room-bed-1")["status"], "未发现问题")

        # 冲突验证：若两条房间口径对同一低可信度房间结论冲突（储物间 vs 卧室），则房间保持未确认状态，R8 卧室不适用口径不套用到它
        room_cond = {"name": {"type": "exact_name", "name": "起居室"}, "states": ["推测", "AI 推测", "未识别"]}
        with store._lock, store._conn() as conn:
            check_rules.ensure_schema(conn)
            for rid_cf, cat_cf in (("cr_cf_1", "起居室/客厅"), ("cr_cf_2", "卧室")):
                conn.execute(
                    "INSERT INTO check_rules(rule_id, code, project_id, source_series_id, kind, category, text, "
                    "conditions_json, source_json, scope, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid_cf, self.uid, pid, t1["series_id"], "room", cat_cf, f"冲突-{cat_cf}",
                     json.dumps(room_cond, ensure_ascii=False),
                     json.dumps({"series_id": t1["series_id"], "task_id": tid, "revision": 1, "version": 1,
                                 "file_name": "1号楼.dwg", "view_id": "view-0", "view_title": "标准层平面图",
                                 "room_object_id": "room-mid-1", "location_text": "标准层平面图 · room-mid-1"}, ensure_ascii=False),
                     "project", "active", 9999999998.0, 9999999998.0),
                )
        places = self.c.get(f"/api/drawing/check-rules/{r8_id}/places").json()
        na_oids = {x["object_id"]: x["reason"] for x in places["not_applied"]}
        self.assertIn("room-mid-1", na_oids)
        # 清理冲突口径并撤销 R4/R8，撤销后 R4 回到"问题"
        self.c.delete("/api/drawing/check-rules/cr_cf_1")
        self.c.delete("/api/drawing/check-rules/cr_cf_2")
        self.c.delete(f"/api/drawing/check-rules/{r8_id}")
        del_r4 = self.c.delete(f"/api/drawing/check-rules/{rule_id}")
        self.assertEqual(del_r4.status_code, 200, del_r4.text)
        after_del = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(_find_item(after_del, "R4", "d-bed-kit-1")["status"], "问题")
        self.assertEqual(_find_item(after_del, "R4", "d-kit-bed-2")["status"], "问题")

    def test_3_user_override_priority_and_pending_proposals_waive(self):
        """3. 用户逐个确认的门优先于不适用口径；pending-proposals 与 apply 兼容 waive。"""
        proj = self.c.post("/api/projects", json={"name": "提议与优先级"}).json()
        pid = proj["id"]
        t1 = self._upload(lambda _: _waive_analysis(), project_id=pid, name="2号楼.dwg", tag=b"w3")
        tid = t1["task_id"]
        sid = store.new_session_id()
        store.get_session(sid, create=True, owner=self.uid, project_id=pid, kind="drawing")
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE sessions SET drawing_series_id=? WHERE id=?", (t1["series_id"], sid))

        # 给 d-bed-kit-1 做用户逐个确认门类别（recheck objects）-> 用户明确改定的门，不适用口径不再覆盖它
        sub = self.c.post(f"/api/drawing/check/{tid}/recheck", json={
            "objects": [{"object_id": "d-bed-kit-1", "category": "厨房门"}],
        })
        self.assertEqual(sub.status_code, 200, sub.text)
        t_after_sub = sub.json()

        def _seed_waive(oid, rule_id, msg, prop_text):
            anchor = {"x": 0.2, "y": 0.3, "object": {"kind": "问题", "object_id": oid, "label": rule_id}}
            prop = {"kind": "waive", "rule_id": rule_id, "task_id": tid, "object_id": oid, "category": rule_id, "text": prop_text}
            turn_id, idx = store.add_turn(sid, {
                "user_message": msg, "rewritten": "", "route": "", "answer_mode": "DRAWING", "answer": "好的",
                "tools": [], "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {},
                "anchor": anchor, "invite_code": self.uid, "drawing_task_id": tid,
            })
            store.save_full_result(turn_id, {
                "session_id": sid, "turn_id": turn_id, "turn_index": idx, "original_question": msg,
                "answer": "好的", "answer_mode": "DRAWING", "route": "drawing_chat",
                "anchor": anchor, "rule_proposal": prop,
            })
            return turn_id

        # 构造两条 waive 提议直接入库（模拟任务 64 产出的 rule_proposal）
        turn_door = _seed_waive("d-kit-bed-2", "R4", "卧室门通向厨房的门宽以后都不按 R4 检查", "R4 对卧室↔厨房门不检查")
        turn_room = _seed_waive("room-bed-1", "R8", "无外窗的卧室 R8 先不检查", "R8 对卧室不检查")

        pend = self.c.get(f"/api/drawing/check/{tid}/pending-proposals")
        self.assertEqual(pend.status_code, 200, pend.text)
        items = {x["id"]: x for x in pend.json()["proposals"]}
        self.assertIn(str(turn_door), items)
        self.assertIn(str(turn_room), items)
        self.assertEqual(items[str(turn_door)]["kind"], "waive")
        self.assertEqual(items[str(turn_door)]["rule_id"], "R4")
        self.assertEqual(items[str(turn_door)]["original_status"], "问题")
        self.assertGreaterEqual(items[str(turn_door)]["fail_count"], 1)
        self.assertTrue(items[str(turn_door)]["can_apply"])

        # 不传 confirm_fail_ids / confirm_fail 时 apply -> 422 confirm_fail_required
        ap_fail = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": [str(turn_door), str(turn_room)],
            "base_version": t_after_sub["result"]["version"],
        })
        self.assertEqual(ap_fail.status_code, 422)
        self.assertEqual(ap_fail.json()["code"], "confirm_fail_required")

        # 传 confirm_fail_ids 应用两条 waive 提议 -> 200，合并生成一次 "核对口径（第 n 次）"
        ap_ok = self.c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": [str(turn_door), str(turn_room)],
            "confirm_fail_ids": [str(turn_door), str(turn_room)],
            "base_version": t_after_sub["result"]["version"],
        })
        self.assertEqual(ap_ok.status_code, 200, ap_ok.text)
        ap_data = ap_ok.json()
        self.assertEqual(len(ap_data["applied_proposals"]), 2)
        self.assertIn("核对口径（第", ap_data["result"]["version_kind"])
        # d-kit-bed-2 变为未发现问题；d-bed-kit-1 因用户逐个确认过，不适用口径不覆盖它，仍保持用户确认判定（问题）
        self.assertEqual(_find_item(ap_data, "R4", "d-kit-bed-2")["status"], "未发现问题")
        self.assertEqual(_find_item(ap_data, "R4", "d-bed-kit-1")["status"], "问题")
        self.assertEqual(_find_item(ap_data, "R8", "room-bed-1")["status"], "未发现问题")

        # comments 接口返回对应 rule_proposal.adopted=True
        cm = self.c.get(f"/api/session/{sid}/comments").json()
        adopted_flags = [
            t.get("result", {}).get("rule_proposal", {}).get("adopted")
            for th in cm["threads"] for t in th["turns"]
        ]
        self.assertEqual(adopted_flags, [True, True])

    def test_4_delete_comment_permissions_soft_delete_and_admin_logs(self):
        """4. 删除评论权限（本人/共享所有者可删，非作者普通成员 403 owner_only）、软删除、不退额度、不影响已采纳口径、后台标已删除。"""
        # 准备 Owner(u1), Author(u2), OtherMember(u3) 三人共享项目
        c_owner = self.c
        uid_owner = self.uid
        c_author = TestClient(app)
        uid_author, uname_author = _login_user(c_author)
        c_other = TestClient(app)
        uid_other, uname_other = _login_user(c_other)

        proj = c_owner.post("/api/projects", json={"name": "共享删评论"}).json()
        pid = proj["id"]
        for un in (uname_author, uname_other):
            add_r = c_owner.post(f"/api/projects/{pid}/members", json={"username": un})
            self.assertEqual(add_r.status_code, 200, add_r.text)

        t1 = self._upload(lambda _: _waive_analysis(), project_id=pid, name="共享楼.dwg", tag=b"w4", client=c_owner)
        tid = t1["task_id"]
        sid = store.new_session_id()
        store.get_session(sid, create=True, owner=uid_owner, project_id=pid, kind="drawing")
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE sessions SET drawing_series_id=? WHERE id=?", (t1["series_id"], sid))

        def _seed_comment(uid, oid, rule_id, msg, answer, *, thread_id=None, with_prop=False):
            anchor = {"x": 0.1, "y": 0.1, "object": {"kind": "问题", "object_id": oid, "label": rule_id}}
            if thread_id is not None:
                anchor["thread_id"] = thread_id
            turn_id, idx = store.add_turn(sid, {
                "user_message": msg, "rewritten": "", "route": "", "answer_mode": "DRAWING",
                "answer": answer, "tools": [], "citations": [], "stages": {"total_ms": 10}, "tokens": 0,
                "project": {}, "result": {}, "anchor": anchor, "invite_code": uid, "drawing_task_id": tid,
            })
            full = {
                "session_id": sid, "turn_id": turn_id, "turn_index": idx, "original_question": msg,
                "answer": answer, "answer_mode": "DRAWING", "route": "drawing_chat", "anchor": anchor,
            }
            if with_prop:
                full["rule_proposal"] = {"kind": "waive", "rule_id": rule_id, "task_id": tid, "object_id": oid, "category": rule_id}
            store.save_full_result(turn_id, full)
            return turn_id

        # Author 发起评论串 1（含未采纳提议）+ 回复；Author 发起评论串 2（已采纳口径）
        th1 = _seed_comment(uid_author, "room-bed-1", "R8", "这条评论要被删", "回复 1", with_prop=True)
        th1_rep = _seed_comment(uid_author, "room-bed-1", "R8", "追问一条", "回复 2", thread_id=th1)
        th2 = _seed_comment(uid_author, "d-kit-bed-2", "R4", "这条采纳口径后再由所有者删", "好的", with_prop=True)
        # 先采纳 th2
        ap2 = c_owner.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={
            "proposal_ids": [str(th2)], "confirm_fail": True,
        })
        self.assertEqual(ap2.status_code, 200, ap2.text)
        self.assertEqual(_find_item(ap2.json(), "R4", "d-kit-bed-2")["status"], "未发现问题")

        # 记录额度，确认待采纳提议里有 th1
        quota_author_before = auth.quota(uid_author)
        pend_before = c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"]
        self.assertEqual([p["id"] for p in pend_before], [str(th1)])

        # 1) 非作者非所有者 Member 3 删 th1 -> 403 owner_only
        r403 = c_other.delete(f"/api/session/{sid}/comments/{th1}")
        self.assertEqual(r403.status_code, 403)
        self.assertEqual(r403.json()["code"], "owner_only")

        # 2) Author 删除自己发起的评论串 th1 -> 200，不退额度，未采纳提议 th1 从 pending-proposals 消失
        r_del1 = c_author.delete(f"/api/session/{sid}/comments/{th1}")
        self.assertEqual(r_del1.status_code, 200, r_del1.text)
        self.assertTrue(r_del1.json()["ok"])
        self.assertEqual(r_del1.json()["thread_id"], th1)
        self.assertEqual(auth.quota(uid_author), quota_author_before)
        self.assertEqual(c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()["proposals"], [])

        # 3) 共享项目所有者删 Author 的 th2 -> 200，comments / turns 均不可见，但已采纳的 R4 口径仍然生效
        r_del2 = c_owner.delete(f"/api/session/{sid}/comments/{th2}")
        self.assertEqual(r_del2.status_code, 200, r_del2.text)
        self.assertEqual(c_owner.get(f"/api/session/{sid}/comments").json()["threads"], [])
        self.assertEqual(c_owner.get(f"/api/session/{sid}/turns").json()["turns"], [])
        self.assertEqual(_find_item(c_owner.get(f"/api/drawing/check/{tid}").json(), "R4", "d-kit-bed-2")["status"], "未发现问题")

        # 4) 管理后台 logs 与 log_detail 照常保留已删除轮次并带 deleted=True
        logs = admin_stats.logs({"module": "drawing"}, 1, 50)["items"]
        by_tid = {x.get("turn_id"): x for x in logs if x.get("turn_id")}
        self.assertTrue(by_tid[th1].get("deleted"))
        self.assertTrue(by_tid[th1_rep].get("deleted"))
        self.assertTrue(by_tid[th2].get("deleted"))
        detail = admin_stats.log_detail(th1)
        self.assertTrue(detail["deleted"])

    def test_5_byte_identical_when_no_waive_and_no_deleted(self):
        """5. 无不适用口径与无删除评论时，judge、接口返回与后台日志字段与 main 一致。"""
        txt = json.dumps(_waive_analysis(), ensure_ascii=False)
        r1, _ = worker_judge(txt, {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"})
        r2, _ = worker_judge(txt, {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}, merged={"waive_check_rules": {}})
        self.assertEqual(r1, r2)
        for ru in r1["rules"]:
            for it in ru.get("items") or []:
                self.assertNotIn("check_rule_kind", it)

        # 未删评论时后台日志项不含 deleted 字段
        sid = f"clean-{secrets.token_hex(4)}"
        store.get_session(sid, owner=self.uid)
        tid_clean, _ = store.add_turn(sid, {
            "user_message": "正常提问", "rewritten": "", "route": "", "answer_mode": "FULL",
            "answer": "正常回答", "tools": [], "citations": [], "stages": {"total_ms": 50}, "tokens": 0,
            "project": {}, "result": {}, "invite_code": self.uid,
        })
        items = {x.get("turn_id"): x for x in admin_stats.logs({"module": "qa"}, 1, 50)["items"] if x.get("turn_id")}
        self.assertNotIn("deleted", items[tid_clean])


if __name__ == "__main__":
    unittest.main()
