# -*- coding: utf-8 -*-
"""V0.9 第五节（"重新审查"按钮）单元测试：
1. GET /api/drawing/check/{task_id}/pending-proposals：
   - 无提议/无窗口时返回空列表且不影响已有接口；
   - 返回来源评论（comment_no、author、summary）、目标位置（target_place）、类别（category）及按当前版本重算的前置校验（can_apply / reason）；
   - 已采纳（活跃口径或已按该口径确认）、已忽略（POST .../dismiss）、被停止/取消的轮次不出现；
   - 共享项目中其他成员的评论提议也出现；
   - 房型变为确定、确认未完成（confirm_pending）、达到 20 条上限时标 can_apply=False 与原因；
2. POST /api/drawing/check/{task_id}/pending-proposals/apply：
   - 勾选多条提议一次生效：跳过不能生效项并在 skipped_proposals 写原因，全部有效项处理完仅执行一次重新判定，生成一个 `"核对口径（第 n 次）"` 版本；
   - 全部不能生效时不生成新版本；
   - 不增加 recheck_count、不扣每日提问额度；
   - base_version 不一致返回 409 stale_version；
   - 共享项目里口径给出人（given_by）和版本操作人（actor）记为点击"重新审查"的人；
   - 生效后 /api/session/{sid}/comments 里对应 rule_proposal 带 adopted=True，未采纳/无提议的轮次与 main 逐字节相同。
"""
import copy
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_rejudge_prop_"))
os.environ.setdefault("AGENT_DB", str(_TMP / "test.db"))
os.environ.setdefault("DRAWING_UPLOAD_DIR", str(_TMP / "uploads"))
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, check_rules, core, drawing_api, drawing_tools, projects, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402

core.PREFETCH = False


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


def _dwg(tag=b"rj"):
    return b"AC1018" + tag[:2].ljust(2, b"0") + b"\0" * 100


def _login(c):
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"], u


def _wait(c, tid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/drawing/check/{tid}").json()
        if d["status"] not in ("queued", "running"):
            return d
        time.sleep(0.05)
    raise AssertionError("任务超时")


def _room(rid, oid, x0, y0, w, h, *, name=None, name_status="推测", category=None, confidence="中",
          kind="房间", unit=None):
    return {
        "id": rid,
        "object_id": oid,
        "name": name,
        "names": [name] if name else [],
        "name_status": name_status,
        "basis": "相邻房间推测" if name_status == "推测" else "",
        "category": category,
        "categories": [category] if category else [],
        "confidence": confidence,
        "confidence_basis": "名称确定" if name_status == "确定" else "规则推测",
        "area_m2": round(w * h / 1e6, 2),
        "outline": _sq(x0, y0, w, h),
        "doors": [],
        "windows": 0,
        "blocks": [],
        "shapes": [],
        "labels": [],
        "kind": kind,
        "unit": unit,
    }


def _analysis_sample():
    r_unk = _room("V01-R001", "room-unk", 0, 0, 2000, 1800, name=None, name_status="未识别", category=None, confidence="低")
    r_guess = _room("V01-R002", "room-guess", 2200, 0, 2000, 1900, name="卧室", name_status="推测", category="卧室", confidence="中")
    r_ai = _room("V01-R003", "room-ai", 4400, 0, 2000, 2000, name=None, name_status="AI 推测", category="储物间", confidence="中")
    r_det = _room("V01-R004", "room-det", 6600, 0, 4000, 4000, name="客厅", name_status="确定", category="起居室/客厅", confidence="高", unit="U01")
    r_stair = _room("V01-R005", "room-evac", 11000, 0, 3000, 4000, name="楼梯间", name_status="确定", category="楼梯间", confidence="高", kind="楼梯间")
    return {
        "whole": {"status": "正常", "issues": []},
        "levels": {
            "top_floor": {"plan": 10, "table": None, "text": [10]},
            "floors": {"1": {"elev": 0.0}},
            "height_text": [{"value_m": 30.0}],
            "outdoor": {"outdoor_elev": -0.3},
        },
        "doors": {"doors": [], "stats": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "layout": {
            "sheets": [{
                "idx": 0, "number": "JS-01", "name": "标准层",
                "sheet_no": "JS-01", "title": "标准层", "box": [-1000, -1000, 20000, 5000],
                "views": [{"title": "标准层平面", "floors": [3], "box": [-1000, -1000, 20000, 5000]}],
            }],
            "views_without_sheet": [],
        },
        "plan": {
            "status": "完成",
            "views": [{
                "index": 0, "title": "标准层平面", "floors": [3], "status": "可处理",
                "rooms": [r_unk, r_guess, r_ai, r_det, r_stair],
                "doors": [], "units": [], "wall_segs": [], "cols": [], "window_quads": [],
            }],
        },
        "egress": {"status": "完成", "views": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
    }


def _fake_child(premise, *, mutator=None):
    def _run(dwg_path, prem, work, timeout, plan_ai=False):
        a = _analysis_sample()
        if mutator:
            mutator(a)
        text = json.dumps(a, ensure_ascii=False, default=str)
        (Path(work) / "analysis.json").write_text(text, encoding="utf-8")
        res, _ = worker_judge(text, prem)
        return {"ok": True, "result": res, "whole_status": "正常", "seconds": 0.1}
    return _run


def _upload_and_finish(client, *, uid=None, tag=b"rj", project_id="", skip_confirm=True):
    data = {"premise_json": json.dumps({"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}, ensure_ascii=False)}
    if project_id:
        data["project_id"] = project_id
    with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child(None)):
        up = client.post("/api/drawing/check", files={"file": ("样本.dwg", _dwg(tag), "application/octet-stream")}, data=data)
        assert up.status_code == 200, up.text
        tid = up.json()["task_id"]
        done = _wait(client, tid)
    assert done["status"] == "done", done
    if skip_confirm and (done.get("confirm") or {}).get("status") == "pending":
        sk = client.post(f"/api/drawing/check/{tid}/confirm/skip")
        assert sk.status_code == 200, sk.text
    win = client.get(f"/api/drawing/window/{tid}").json()
    sid = win.get("session_id")
    if not sid and uid:
        sid = store.new_session_id()
        store.get_session(sid, create=True, owner=uid, project_id=project_id or None, kind="drawing")
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE sessions SET drawing_series_id=? WHERE id=?", (done.get("series_id") or tid, sid))
    return tid, sid


def _seed_comment_turn(sid, uid, tid, oid, message, prop_cat=None, *, thread_id=None, label="未识别房间"):
    """往图纸窗口插入一条带位置的评论，必要时由真实 detect_rule_proposal 生成提议并写入 full_json。"""
    anchor = {
        "kind": "point",
        "view_id": "V01",
        "view_title": "标准层平面",
        "x": 1000,
        "y": 900,
        "object": {"object_id": oid, "kind": "房间", "label": label, "rule_codes": []},
    }
    if thread_id is not None:
        anchor["thread_id"] = thread_id
    if prop_cat is None:
        prop = drawing_tools.detect_rule_proposal(anchor, message, tid, uid)
    else:
        prop = {"task_id": tid, "object_id": oid, "category": prop_cat, "label": label}

    turn_id, idx = store.add_turn(sid, {
        "user_message": message,
        "rewritten": message,
        "answer": "收到。",
        "answer_mode": "CHAT",
        "route": "drawing_chat",
        "tools": [],
        "citations": [],
        "stages": {},
        "tokens": 0,
        "project": {},
        "result": {},
        "anchor": anchor,
        "drawing_task_id": tid,
        "invite_code": uid,
    })
    full = {
        "session_id": sid,
        "turn_id": turn_id,
        "turn_index": idx,
        "original_question": message,
        "rewritten_question": message,
        "answer": "收到。",
        "answer_mode": "CHAT",
        "route": "drawing_chat",
        "lead": "",
        "structured": None,
        "citations": [],
        "deprecation_notices": [],
        "outline": [],
        "folded_groups": [],
        "folded_items": [],
        "used_sources": [],
        "followups": [],
        "project_info": {},
        "updates": [],
        "anchor": anchor,
    }
    if prop:
        full["rule_proposal"] = prop
    store.save_full_result(turn_id, full)
    return turn_id, prop


class TestRejudgePendingAndApply(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._p_db = mock.patch.object(store, "DB_PATH", _TMP / "rejudge_prop.db")
        cls._p_up = mock.patch.object(drawing_api, "upload_dir", return_value=_TMP / "uploads_rp")
        cls._p_db.start()
        cls._p_up.start()
        store.init()
        auth.init()
        drawing_api.init()
        with store._lock, store._conn() as conn:
            check_rules.ensure_schema(conn)

    @classmethod
    def tearDownClass(cls):
        cls._p_up.stop()
        cls._p_db.stop()

    def test_empty_and_non_proposal_turns_byte_identical(self):
        c = TestClient(app)
        uid, _ = _login(c)
        tid, sid = _upload_and_finish(c, uid=uid, tag=b"e1")

        res0 = c.get(f"/api/drawing/check/{tid}/pending-proposals")
        self.assertEqual(res0.status_code, 200)
        self.assertEqual(res0.json(), {"task_id": tid, "proposals": [], "total": 0})

        # 普通评论（无提议）不进待生效列表，/comments 返回体不带任何多余字段
        _seed_comment_turn(sid, uid, tid, "room-unk", "这里面积看起来有点小")
        res1 = c.get(f"/api/drawing/check/{tid}/pending-proposals")
        self.assertEqual(res1.json()["total"], 0)
        threads = c.get(f"/api/session/{sid}/comments").json()["threads"]
        self.assertEqual(len(threads), 1)
        self.assertNotIn("rule_proposal", threads[0]["turns"][0]["result"])

    def test_pending_adopted_dismissed_and_shared_author(self):
        c_owner = TestClient(app)
        uid_a, name_a = _login(c_owner)
        c_mem = TestClient(app)
        uid_b, name_b = _login(c_mem)

        pr = c_owner.post("/api/projects", json={"name": "共享提议项目", "info": {"城市": "北京"}})
        self.assertEqual(pr.status_code, 200, pr.text)
        pid = pr.json()["id"]
        add = c_owner.post(f"/api/projects/{pid}/members", json={"username": name_b})
        self.assertEqual(add.status_code, 200, add.text)

        tid, sid = _upload_and_finish(c_owner, uid=uid_a, tag=b"sh", project_id=pid)

        # 成员 A 提议 room-unk -> 设备/管井；成员 B 回复中提议 room-guess -> 储物间；成员 A 另提议 room-ai -> 衣帽间
        t1, p1 = _seed_comment_turn(sid, uid_a, tid, "room-unk", "这种小房间都是管井")
        self.assertIsNotNone(p1)
        t2, p2 = _seed_comment_turn(sid, uid_b, tid, "room-guess", "同类空间一律按储物间", thread_id=t1, label="卧室")
        self.assertIsNotNone(p2)
        t3, p3 = _seed_comment_turn(sid, uid_a, tid, "room-ai", "这种以后都是衣帽间", label="储物间")
        self.assertIsNotNone(p3)

        # 模拟一个被停止（已删）的轮次不会出现
        t_stop, _ = _seed_comment_turn(sid, uid_a, tid, "room-unk", "这种都是阳台")
        with store._lock, store._conn() as conn:
            conn.execute("DELETE FROM turns WHERE id=?", (t_stop,))

        pend = c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual(pend["total"], 3)
        by_oid = {it["object_id"]: it for it in pend["proposals"]}
        self.assertEqual(by_oid["room-unk"]["author"]["username"], name_a)
        self.assertEqual(by_oid["room-unk"]["category"], "设备/管井")
        self.assertEqual(by_oid["room-unk"]["comment_no"], 1)
        self.assertTrue(by_oid["room-unk"]["can_apply"])
        self.assertIn("标准层平面", by_oid["room-unk"]["target_place"])

        self.assertEqual(by_oid["room-guess"]["author"]["username"], name_b)
        self.assertEqual(by_oid["room-guess"]["comment_no"], 1)
        self.assertEqual(by_oid["room-guess"]["category"], "储物间")

        # 成员 B 也可在共享项目里看到全部 3 条
        pend_b = c_mem.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual(pend_b["total"], 3)

        # 忽略 t3（room-ai -> 衣帽间）后不再出现在列表
        dis = c_owner.post(f"/api/drawing/check/{tid}/pending-proposals/{t3}/dismiss")
        self.assertEqual(dis.status_code, 200, dis.text)
        pend2 = c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual([x["turn_id"] for x in pend2["proposals"]], [t1, t2])

        # 通过确认（confirm）把 room-unk 确认成 设备/管井 -> 视为已采纳，列表自动剔除，且评论卡片标 adopted
        cfm = c_owner.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [{"object_id": "room-unk", "category": "设备/管井"}],
            "doors": [],
        })
        self.assertEqual(cfm.status_code, 200, cfm.text)
        pend3 = c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual([x["turn_id"] for x in pend3["proposals"]], [t2])

        threads = c_owner.get(f"/api/session/{sid}/comments").json()["threads"]
        # thread 1 的第 1 轮已采纳，第 2 轮未采纳不应标 adopted
        th1_turns = threads[0]["turns"]
        self.assertTrue(th1_turns[0]["result"]["rule_proposal"].get("adopted"))
        self.assertNotIn("adopted", th1_turns[1]["result"]["rule_proposal"])

    def test_preconditions_recomputed_for_confirm_pending_and_deterministic_and_limit(self):
        c = TestClient(app)
        uid, _ = _login(c)
        tid, sid = _upload_and_finish(c, uid=uid, tag=b"pc", skip_confirm=False)

        t1, _ = _seed_comment_turn(sid, uid, tid, "room-unk", "这种小房间都是管井", prop_cat="设备/管井")
        # 提议刚写库时处于 confirm_pending 状态
        pend_wait = c.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual(pend_wait["total"], 1)
        self.assertFalse(pend_wait["proposals"][0]["can_apply"])
        self.assertIn("确认", pend_wait["proposals"][0]["reason"])

        # 跳过确认后，变为可生效
        c.post(f"/api/drawing/check/{tid}/confirm/skip")
        pend_ok = c.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertTrue(pend_ok["proposals"][0]["can_apply"])

        # 插入一条指向已"确定"房间或不存在房间的提议 -> can_apply=False 且写明原因
        t_det, _ = _seed_comment_turn(sid, uid, tid, "room-det", "这种都改成书房", prop_cat="起居室/客厅")
        t_miss, _ = _seed_comment_turn(sid, uid, tid, "room-missing", "这种都是管井", prop_cat="设备/管井")
        pend_mix = c.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        by_id = {x["turn_id"]: x for x in pend_mix["proposals"]}
        self.assertTrue(by_id[t1]["can_apply"])
        self.assertFalse(by_id[t_det]["can_apply"])
        self.assertIn("确定", by_id[t_det]["reason"])
        self.assertFalse(by_id[t_miss]["can_apply"])
        self.assertTrue(bool(by_id[t_miss]["reason"]))

    def test_apply_batch_single_version_skips_invalid_quota_stale_and_shared_actor(self):
        c_owner = TestClient(app)
        uid_a, name_a = _login(c_owner)
        c_mem = TestClient(app)
        uid_b, name_b = _login(c_mem)

        pr = c_owner.post("/api/projects", json={"name": "批量生效项目", "info": {"城市": "上海"}})
        pid = pr.json()["id"]
        c_owner.post(f"/api/projects/{pid}/members", json={"username": name_b})

        tid, sid = _upload_and_finish(c_owner, uid=uid_a, tag=b"ap", project_id=pid)

        # 先确认一条非目标房间，使版本升到 v1，以便后面用 base_version=0 验证 409 stale_version
        cfm0 = c_owner.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [{"object_id": "room-guess", "category": "卧室"}],
            "doors": [],
        })
        self.assertEqual(cfm0.status_code, 200, cfm0.text)

        # 成员 A 在评论里提出两条有效提议 + 一条不能生效的提议（指向确定房间）
        t1, _ = _seed_comment_turn(sid, uid_a, tid, "room-unk", "这种小房间都是管井")
        t2, _ = _seed_comment_turn(sid, uid_a, tid, "room-ai", "这类房间一律是储物间")
        t_bad, _ = _seed_comment_turn(sid, uid_a, tid, "room-det", "这种都是储物间", prop_cat="储物间")

        before_task = c_owner.get(f"/api/drawing/check/{tid}").json()
        before_ver = before_task["latest_version"]
        self.assertGreaterEqual(before_ver, 1)
        before_recheck_cnt = before_task.get("recheck_count", 0)
        with store._lock, store._conn() as conn:
            used_before = conn.execute("SELECT COUNT(*) AS n FROM turns WHERE invite_code=?", (uid_b,)).fetchone()["n"]

        # 1) base_version 过期返回 409 stale_version
        stale_res = c_mem.post(
            f"/api/drawing/check/{tid}/pending-proposals/apply",
            json={"proposal_ids": [str(t1)], "base_version": before_ver - 1},
        )
        self.assertEqual(stale_res.status_code, 409, stale_res.text)
        self.assertEqual(stale_res.json()["code"], "stale_version")

        # 2) 全部不能生效时，不生成新版本
        only_bad = c_mem.post(
            f"/api/drawing/check/{tid}/pending-proposals/apply",
            json={"proposal_ids": [str(t_bad)], "base_version": before_ver},
        )
        self.assertEqual(only_bad.status_code, 200, only_bad.text)
        self.assertEqual(only_bad.json()["applied_proposals"], [])
        self.assertEqual(len(only_bad.json()["skipped_proposals"]), 1)
        self.assertEqual(c_mem.get(f"/api/drawing/check/{tid}").json()["latest_version"], before_ver)

        # 3) 成员 B 点击"重新审查"一次生效 [t1, t2, t_bad]
        ap = c_mem.post(
            f"/api/drawing/check/{tid}/pending-proposals/apply",
            json={"proposal_ids": [str(t1), str(t2), str(t_bad)], "base_version": before_ver},
        )
        self.assertEqual(ap.status_code, 200, ap.text)
        body = ap.json()
        self.assertEqual(len(body["applied_proposals"]), 2)
        self.assertEqual(len(body["skipped_proposals"]), 1)
        self.assertEqual(body["skipped_proposals"][0]["id"], str(t_bad))

        # 仅生成一个版本且标题为 "核对口径（第 1 次）"，版本号操作人记为成员 B
        self.assertEqual(body["latest_version"], before_ver + 1)
        vers = body["versions"]
        new_v = [v for v in vers if v["version"] == before_ver + 1][0]
        self.assertEqual(new_v["kind"], "核对口径（第 1 次）")
        with store._lock, store._conn() as conn:
            v_actor = conn.execute(
                "SELECT actor FROM drawing_versions WHERE task_id=? AND version=?",
                (tid, before_ver + 1),
            ).fetchone()["actor"]
        self.assertEqual(v_actor, uid_b)

        # 口径范围默认为 project（在项目中），给出人（given_by）是点击按钮的成员 B
        rules = body["rules"]
        self.assertEqual(len(rules), 2)
        for ru in rules:
            self.assertEqual(ru["scope"], "project")
            self.assertEqual((ru.get("given_by") or {}).get("username"), name_b)

        # 不计重新检查次数、不扣每日提问额度
        self.assertEqual(body.get("recheck_count", 0), before_recheck_cnt)
        with store._lock, store._conn() as conn:
            used_after = conn.execute("SELECT COUNT(*) AS n FROM turns WHERE invite_code=?", (uid_b,)).fetchone()["n"]
        self.assertEqual(used_after, used_before)

        # 原评论卡片上 t1, t2 已标 adopted=True，t_bad 未标
        threads = c_owner.get(f"/api/session/{sid}/comments").json()["threads"]
        prop_by_tid = {
            th["turns"][0]["turn_id"]: th["turns"][0]["result"]["rule_proposal"]
            for th in threads
        }
        self.assertTrue(prop_by_tid[t1].get("adopted"))
        self.assertTrue(prop_by_tid[t2].get("adopted"))
        self.assertNotIn("adopted", prop_by_tid[t_bad])

        # t1、t2 已从待生效列表移除，只剩 t_bad
        pend_after = c_owner.get(f"/api/drawing/check/{tid}/pending-proposals").json()
        self.assertEqual([x["turn_id"] for x in pend_after["proposals"]], [t_bad])

    def test_rule_limit_mid_batch_skips_overflow(self):
        c = TestClient(app)
        uid, _ = _login(c)
        tid, sid = _upload_and_finish(c, uid=uid, tag=b"lm")
        # 填满 PROJECT_RULE_LIMIT - 1 条已存口径，使下一条可进、第 2 条触及上限
        limit = check_rules.PROJECT_RULE_LIMIT
        with store._lock, store._conn() as conn:
            now = time.time()
            for i in range(limit - 1):
                conn.execute(
                    "INSERT INTO check_rules(rule_id, code, project_id, source_series_id, scope, kind, "
                    "category, text, conditions_json, source_json, status, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"rl_{tid}_{i}", uid, "", tid, "series", "room", "储物间", f"测试口径{i}", "{}", "{}", "active", now, now),
                )
        t1, _ = _seed_comment_turn(sid, uid, tid, "room-unk", "这种小房间都是管井")
        t2, _ = _seed_comment_turn(sid, uid, tid, "room-guess", "这种都是衣帽间")

        ap = c.post(f"/api/drawing/check/{tid}/pending-proposals/apply", json={"proposal_ids": [str(t1), str(t2)]})
        self.assertEqual(ap.status_code, 200, ap.text)
        body = ap.json()
        self.assertEqual(len(body["applied_proposals"]), 1)
        self.assertEqual(body["applied_proposals"][0]["id"], str(t1))
        self.assertEqual(len(body["skipped_proposals"]), 1)
        self.assertIn(str(limit), body["skipped_proposals"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
