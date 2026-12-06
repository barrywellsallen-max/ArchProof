# -*- coding: utf-8 -*-
"""单元测试：核对口径套用位置统计缓存、失效、LRU 上限、锁外并发与逐字节一致。"""
from __future__ import annotations

import copy
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import auth, check_rules, core, drawing_api, members, mode, projects, store
from agent.app import app
from drawing.worker import judge as worker_judge
from tests.unit.test_stage4_check_rules import _analysis_multi, _dwg, _fake_child_for, _wait


def _register_client(username: str | None = None) -> tuple[TestClient, str]:
    c = TestClient(app)
    u = username or f"crp_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return c, inv["uid"]


def _raw_bytes(resp) -> bytes:
    assert resp.status_code == 200, resp.text
    return resp.content


class CheckRulePlacesCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "test.db"
        self.uploads_dir = self.root / "uploads"
        check_rules.clear_places_cache()
        self.addCleanup(check_rules.clear_places_cache)
        self.patches = [
            mock.patch.object(store, "DB_PATH", self.db_path),
            mock.patch.dict(os.environ, {
                "DRAWING_UPLOAD_DIR": str(self.uploads_dir),
                "DRAWING_PLAN_AI": "0",
                "DRAWING_EXPLAIN_AI": "0",
                "DRAWING_RETENTION_HOURS": "0",
                "DRAWING_RESULT_RETENTION_DAYS": "0",
                "DRAWING_DAILY_LIMIT": "0",
                "APP_MODE": "online",
            }),
            mock.patch.object(core, "PREFETCH", False),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        drawing_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()

    def _upload_and_skip(self, c: TestClient, pid: str, *, fname="plan.dwg", factory=None, skip=True):
        fac = factory or (lambda _prem: _analysis_multi())
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(fac)):
            r = c.post(
                "/api/drawing/check",
                files={"file": (fname, _dwg(fname.encode("utf-8")[:2]), "application/octet-stream")},
                data={"project_id": pid, "stair_type": "公共", "project": "新建", "urban": "是"},
            )
            self.assertEqual(r.status_code, 200, r.text)
            tid = r.json()["task_id"]
            sid = r.json()["session_id"]
            done = _wait(c, tid)
            self.assertEqual(done["status"], "done")
        if skip:
            sr = c.post(f"/api/drawing/check/{tid}/confirm/skip")
            self.assertEqual(sr.status_code, 200, sr.text)
        return tid, sid

    def _create_project_with_rules(self, c: TestClient):
        pr = c.post("/api/projects", json={"name": f"缓存测试_{secrets.token_hex(3)}"})
        self.assertEqual(pr.status_code, 200, pr.text)
        pid = pr.json()["id"]
        tid, sid = self._upload_and_skip(c, pid, fname="a1.dwg")

        # 房间口径 1（scope=project）
        r1 = c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "object_id": "room-0-src", "category": "设备/管井", "scope": "project",
        })
        self.assertEqual(r1.status_code, 200, r1.text)
        rid1 = r1.json()["rule"]["rule_id"]

        # 房间口径 2（scope=series，卧室）
        r2 = c.post(f"/api/drawing/check/{tid}/check-rules", json={
            "object_id": "room-0-gbed", "category": "卧室", "scope": "series",
        })
        self.assertEqual(r2.status_code, 200, r2.text)
        rid2 = r2.json()["rule"]["rule_id"]

        # 不适用口径（R4 门宽或 R8 房间，挑一条可建立的不适用口径；若无则仅用两条房间口径）
        chk = c.get(f"/api/drawing/check/{tid}").json()
        rid3 = None
        for rblk in (chk.get("result") or {}).get("rules") or []:
            if rblk.get("id") not in ("R4", "R8", "R9", "R11", "R15", "R16"):
                continue
            for it in rblk.get("items") or []:
                oid = it.get("object_id")
                if not oid or it.get("status") in ("未纳入检查", "不检查"):
                    continue
                rw = c.post(f"/api/drawing/check/{tid}/check-rules", json={
                    "kind": "waive", "rule_id": rblk["id"], "object_id": oid,
                    "scope": "project", "confirm_fail": True,
                })
                if rw.status_code == 200:
                    rid3 = rw.json()["rule"]["rule_id"]
                    break
            if rid3:
                break
        return pid, tid, sid, [x for x in (rid1, rid2, rid3) if x]

    def test_cache_shared_across_rules_and_byte_identical(self):
        c, _ = _register_client()
        pid, tid, _sid, rids = self._create_project_with_rules(c)
        self.assertGreaterEqual(len(rids), 2)

        # 1. 首次冷启动：一次 list_project_rules 对所有口径只调用 1 次 evaluate_rules_for_analysis
        check_rules.clear_places_cache()
        orig_eval = check_rules.evaluate_rules_for_analysis
        with mock.patch.object(check_rules, "evaluate_rules_for_analysis", wraps=orig_eval) as spy:
            b_proj_cold = _raw_bytes(c.get(f"/api/projects/{pid}/check-rules"))
            self.assertEqual(spy.call_count, 1)
            # 后续所有接口全部命中缓存，不再触发 evaluate_rules_for_analysis
            b_proj_warm = _raw_bytes(c.get(f"/api/projects/{pid}/check-rules"))
            b_task_rules_warm = _raw_bytes(c.get(f"/api/drawing/check/{tid}/check-rules"))
            b_task_warm = _raw_bytes(c.get(f"/api/drawing/check/{tid}"))
            b_places_warm = {rid: _raw_bytes(c.get(f"/api/drawing/check-rules/{rid}/places")) for rid in rids}
            self.assertEqual(spy.call_count, 1)

        st = check_rules.places_cache_stats()
        self.assertEqual(st["entries"], 1)
        self.assertEqual(st["items_entries"], 1)
        self.assertEqual(st["misses"], 1)
        self.assertGreater(st["hits"], 0)
        self.assertEqual(b_proj_cold, b_proj_warm)

        # 2. 每次清空缓存实时重算，与缓存命中结果逐字节一致
        check_rules.clear_places_cache()
        self.assertEqual(_raw_bytes(c.get(f"/api/projects/{pid}/check-rules")), b_proj_warm)
        check_rules.clear_places_cache()
        self.assertEqual(_raw_bytes(c.get(f"/api/drawing/check/{tid}/check-rules")), b_task_rules_warm)
        check_rules.clear_places_cache()
        self.assertEqual(_raw_bytes(c.get(f"/api/drawing/check/{tid}")), b_task_warm)
        for rid in rids:
            check_rules.clear_places_cache()
            self.assertEqual(_raw_bytes(c.get(f"/api/drawing/check-rules/{rid}/places")), b_places_warm[rid])

        # 3. 篡改返回值不会污染缓存
        res_places = check_rules.get_rule_places(rids[0], auth.get_user(c.get("/api/me").json()["username"])["uid"])
        if res_places["applied"]:
            res_places["applied"][0]["place"] = "MUTATED"
        self.assertEqual(_raw_bytes(c.get(f"/api/drawing/check-rules/{rids[0]}/places")), b_places_warm[rids[0]])

    def test_no_active_rules_byte_unchanged(self):
        c, _ = _register_client()
        pr = c.post("/api/projects", json={"name": "无口径项目"})
        pid = pr.json()["id"]
        tid, _ = self._upload_and_skip(c, pid, fname="empty.dwg")
        check_rules.clear_places_cache()
        orig_eval = check_rules.evaluate_rules_for_analysis
        with mock.patch.object(check_rules, "evaluate_rules_for_analysis", wraps=orig_eval) as spy:
            chk = c.get(f"/api/drawing/check/{tid}").json()
            pr_rules = c.get(f"/api/projects/{pid}/check-rules").json()
            tk_rules = c.get(f"/api/drawing/check/{tid}/check-rules").json()
            self.assertEqual(spy.call_count, 0)
        self.assertNotIn("in_project", chk)
        self.assertNotIn("check_rules", chk["result"])
        self.assertEqual(pr_rules, {"project_id": pid, "rules": [], "total": 0})
        self.assertEqual(tk_rules["rules"], [])
        self.assertEqual(check_rules.places_cache_stats()["entries"], 0)

    def test_cache_invalidation_all_mutations(self):
        c, _ = _register_client()
        pid, tid, _sid, rids = self._create_project_with_rules(c)
        rid1 = rids[0]

        # 预热缓存
        r_init = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        init_applied = r_init["rule"]["stats"]["applied_count"]
        self.assertGreaterEqual(init_applied, 2)

        # (1) 改口径措辞
        new_text = "改后措辞：电梯井旁小间均为管井"
        ur = c.patch(f"/api/drawing/check-rules/{rid1}", json={"text": new_text})
        self.assertEqual(ur.status_code, 200, ur.text)
        p_after_text = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        self.assertEqual(p_after_text["rule"]["text"], new_text)
        self.assertTrue(all(it["rule_text"] == new_text for it in p_after_text["applied"]))
        t_after_text = c.get(f"/api/drawing/check/{tid}").json()
        rm1 = next(x for x in t_after_text["result"]["check_rules"]["rules"] if x["rule_id"] == rid1)
        self.assertEqual(rm1["text"], new_text)

        # (2) 暂停 / 恢复
        pr_pause = c.patch(f"/api/drawing/check-rules/{rid1}", json={"status": "paused"})
        self.assertEqual(pr_pause.status_code, 200, pr_pause.text)
        self.assertEqual(c.get(f"/api/drawing/check-rules/{rid1}/places").json()["rule"]["stats"]["applied_count"], 0)
        pr_resume = c.patch(f"/api/drawing/check-rules/{rid1}", json={"status": "active"})
        self.assertEqual(pr_resume.status_code, 200, pr_resume.text)
        self.assertEqual(c.get(f"/api/drawing/check-rules/{rid1}/places").json()["rule"]["stats"]["applied_count"], init_applied)

        # (3) 单处排除 / 取消排除
        target_oid = next(it["room_object_id"] for it in r_init["applied"] if not it.get("is_source"))
        ex = c.post(f"/api/drawing/check-rules/{rid1}/exclude", json={"task_id": tid, "object_id": target_oid})
        self.assertEqual(ex.status_code, 200, ex.text)
        after_ex = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        self.assertEqual(after_ex["rule"]["stats"]["applied_count"], init_applied - 1)
        self.assertEqual(after_ex["rule"]["stats"]["excluded_count"], 1)
        unex = c.post(f"/api/drawing/check-rules/{rid1}/unexclude", json={"task_id": tid, "object_id": target_oid})
        self.assertEqual(unex.status_code, 200, unex.text)
        after_unex = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        self.assertEqual(after_unex["rule"]["stats"]["applied_count"], init_applied)
        self.assertEqual(after_unex["rule"]["stats"]["excluded_count"], 0)

        # (4) 新判定版本（recheck）
        before_misses = check_rules.places_cache_stats()["misses"]
        rc = c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"building_height_m": 50}})
        self.assertEqual(rc.status_code, 200, rc.text)
        c.get(f"/api/projects/{pid}/check-rules")
        self.assertGreater(check_rules.places_cache_stats()["misses"], before_misses)

        # (5) 确认后（把原先命中的房间逐个确认 -> 不再由口径套用）
        cfm = c.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [{"object_id": target_oid, "confirm": True, "category": "储物间"}],
            "doors": [],
        })
        self.assertEqual(cfm.status_code, 200, cfm.text)
        after_cfm = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        self.assertEqual(after_cfm["rule"]["stats"]["applied_count"], init_applied - 1)
        self.assertTrue(any(it["room_object_id"] == target_oid for it in after_cfm["not_applied"]))

        # (6) 上传新版（revise）
        def _rev2_analysis(_prem):
            a = _analysis_multi()
            # 去掉二层同名无名小间，令第 2 版套用处数明确变化
            a["plan"]["views"][1]["rooms"] = [r for r in a["plan"]["views"][1]["rooms"] if r["object_id"] != "room-1-same"]
            return a

        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(_rev2_analysis)):
            rv = c.post(
                f"/api/drawing/check/{tid}/revise",
                files={"file": ("a2.dwg", _dwg(b"r2"), "application/octet-stream")},
            )
            self.assertEqual(rv.status_code, 200, rv.text)
            tid2 = rv.json()["task_id"]
            self.assertEqual(_wait(c, tid2)["status"], "done")
        # 第 2 版仍在待确认态也会立刻反映在口径统计中（新任务替代旧版）
        after_rev = c.get(f"/api/drawing/check-rules/{rid1}/places").json()
        self.assertTrue(all(it["task_id"] == tid2 for it in after_rev["applied"]))

        # (7) 撤销口径
        dl = c.delete(f"/api/drawing/check-rules/{rid1}")
        self.assertEqual(dl.status_code, 200, dl.text)
        self.assertEqual(c.get(f"/api/drawing/check-rules/{rid1}/places").status_code, 404)
        proj_after_del = c.get(f"/api/projects/{pid}/check-rules").json()
        self.assertFalse(any(x["rule_id"] == rid1 for x in proj_after_del["rules"]))

    def test_lock_not_held_during_computation_and_concurrent_requests_unblocked(self):
        c1, _ = _register_client("conc_u1")
        c2, uid2 = _register_client("conc_u2")
        pid1, tid1, _sid1, rids1 = self._create_project_with_rules(c1)

        # 给 c2 建一个会话，用来并发测试 /api/sidebar 与 PATCH /api/session/{sid}/title
        s2 = f"conc_s_{secrets.token_hex(4)}"
        store.get_session(s2, create=True, owner=uid2)

        check_rules.clear_places_cache()
        entered = threading.Event()
        release = threading.Event()
        lock_was_free = []
        orig_eval = check_rules.evaluate_rules_for_analysis

        def slow_eval(*args, **kwargs):
            # 断言此时全站数据库锁未被占用
            got = store._lock.acquire(blocking=False)
            lock_was_free.append(got)
            if got:
                store._lock.release()
            entered.set()
            release.wait(timeout=5.0)
            return orig_eval(*args, **kwargs)

        heavy_err = []
        heavy_res = []

        def run_heavy():
            try:
                heavy_res.append(c1.get(f"/api/projects/{pid1}/check-rules"))
            except Exception as e:
                heavy_err.append(e)

        with mock.patch.object(check_rules, "evaluate_rules_for_analysis", side_effect=slow_eval):
            th = threading.Thread(target=run_heavy)
            th.start()
            self.assertTrue(entered.wait(timeout=5.0), "未进入 evaluate_rules_for_analysis")
            try:
                # 在重计算卡住（release 尚未触发）期间，另一账号的 sidebar 与 rename 必须立即返回
                t0 = time.perf_counter()
                rs = c2.get("/api/sidebar")
                rr = c2.patch(f"/api/session/{s2}/title", json={"title": "并发重命名成功"})
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(rs.status_code, 200, rs.text)
                self.assertEqual(rr.status_code, 200, rr.text)
                self.assertLess(dt_ms, 500.0)
            finally:
                release.set()
                th.join(timeout=10.0)

        self.assertFalse(heavy_err, heavy_err)
        self.assertEqual(heavy_res[0].status_code, 200)
        self.assertEqual(lock_was_free, [True], "evaluate_rules_for_analysis 执行期间不得持有 store._lock")

        # 验证并发同键去重（single-flight）：两个线程同时冷查只评估一次
        check_rules.clear_places_cache()
        entered2 = threading.Event()
        release2 = threading.Event()
        call_cnt = [0]

        def slow_eval2(*args, **kwargs):
            call_cnt[0] += 1
            entered2.set()
            release2.wait(timeout=5.0)
            return orig_eval(*args, **kwargs)

        out_a, out_b = [], []
        with mock.patch.object(check_rules, "evaluate_rules_for_analysis", side_effect=slow_eval2):
            t1 = threading.Thread(target=lambda: out_a.append(c1.get(f"/api/drawing/check/{tid1}/check-rules").content))
            t2 = threading.Thread(target=lambda: out_b.append(c1.get(f"/api/projects/{pid1}/check-rules").content))
            t1.start()
            self.assertTrue(entered2.wait(timeout=5.0))
            t2.start()
            time.sleep(0.08)
            release2.set()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)
        self.assertEqual(call_cnt[0], 1, "并发同键冷查应合并为一次评估")
        self.assertEqual(len(out_a), 1)
        self.assertEqual(len(out_b), 1)

    def test_lru_cap_entries_and_bytes(self):
        check_rules.clear_places_cache()
        with (
            mock.patch.object(check_rules, "PLACES_STATS_CACHE_MAX_ENTRIES", 3),
            mock.patch.object(check_rules, "PLACES_ITEMS_CACHE_MAX_ENTRIES", 2),
            mock.patch.object(check_rules, "PLACES_ITEMS_CACHE_MAX_BYTES", 5000),
        ):
            for i in range(5):
                s = {"r1": (i, 0, 0, 0, ())}
                it = {"by_rule": {"r1": {"applied": [{"p": "x" * 100}], "not_applied": [], "excluded": []}}, "conflicts": []}
                check_rules._places_cache_put(
                    ("k", i), s, check_rules._estimate_obj_bytes(s),
                    it, check_rules._estimate_obj_bytes(it),
                )
            st = check_rules.places_cache_stats()
            self.assertEqual(st["entries"], 3)
            self.assertLessEqual(st["items_entries"], 2)
            self.assertLessEqual(st["items_est_bytes"], 5000)
            self.assertGreater(st["evictions"], 0)
            with check_rules._PLACES_CACHE_LOCK:
                self.assertEqual(list(check_rules._PLACES_STATS_CACHE.keys()), [("k", 2), ("k", 3), ("k", 4)])

            # 超出单条字节上限的明细直接跳过存储，不抛错也不超限
            huge = {"by_rule": {"r1": {"applied": [{"p": "y" * 20000}], "not_applied": [], "excluded": []}}, "conflicts": []}
            check_rules._places_cache_put(("k", 99), {"r1": (1, 0, 0, 0, ())}, 100, huge, check_rules._estimate_obj_bytes(huge))
            st2 = check_rules.places_cache_stats()
            self.assertLessEqual(st2["items_est_bytes"], 5000)

    def test_shared_project_and_local_mode_consistency(self):
        # 1. 共享项目：两成员共用缓存，但 given_by 与“你”改写互不串台
        c_owner, uid_owner = _register_client("sh_owner")
        c_mem, uid_mem = _register_client("sh_member")
        pid, tid, _sid, rids = self._create_project_with_rules(c_owner)
        add_r = c_owner.post(f"/api/projects/{pid}/members", json={"username": "sh_member"})
        self.assertEqual(add_r.status_code, 200, add_r.text)

        check_rules.clear_places_cache()
        orig_eval = check_rules.evaluate_rules_for_analysis
        with mock.patch.object(check_rules, "evaluate_rules_for_analysis", wraps=orig_eval) as spy:
            po = c_owner.get(f"/api/drawing/check-rules/{rids[0]}/places").json()
            pm = c_mem.get(f"/api/drawing/check-rules/{rids[0]}/places").json()
            lo = c_owner.get(f"/api/projects/{pid}/check-rules").json()
            lm = c_mem.get(f"/api/projects/{pid}/check-rules").json()
            self.assertEqual(spy.call_count, 1)

        self.assertEqual(po["rule"]["given_by"]["uid"], uid_owner)
        self.assertEqual(pm["rule"]["given_by"]["uid"], uid_owner)
        self.assertIn("· 排除", lo["rules"][0]["stats"]["usage_text"])
        self.assertIn("· 排除", lm["rules"][0]["stats"]["usage_text"])
        # 本人看到“按你在…”，另一成员看到“按 sh_owner 在…”
        self.assertTrue(any("按你在" in it["note"] for it in po["applied"]))
        self.assertTrue(any("sh_owner" in it["note"] for it in pm["applied"]))

        # 2. 本地单用户模式行为一致
        with mock.patch.dict(os.environ, {
            "APP_MODE": "local",
            "GLM_API_KEY": "test-dummy-glm",
            "DEEPSEEK_API_KEY": "test-dummy-ds",
        }):
            self.assertTrue(mode.is_local())
            auth.init()
            cl = TestClient(app, client=("127.0.0.1", 12345))
            p_loc = cl.post("/api/projects", json={"name": "本地项目"}).json()["id"]
            t_loc, _ = self._upload_and_skip(cl, p_loc, fname="loc.dwg")
            rl = cl.post(f"/api/drawing/check/{t_loc}/check-rules", json={
                "object_id": "room-0-src", "category": "设备/管井", "scope": "project",
            })
            self.assertEqual(rl.status_code, 200, rl.text)
            check_rules.clear_places_cache()
            with mock.patch.object(check_rules, "evaluate_rules_for_analysis", wraps=orig_eval) as spy_loc:
                b1 = _raw_bytes(cl.get(f"/api/projects/{p_loc}/check-rules"))
                b2 = _raw_bytes(cl.get(f"/api/projects/{p_loc}/check-rules"))
                self.assertEqual(spy_loc.call_count, 1)
            self.assertEqual(b1, b2)


if __name__ == "__main__":
    unittest.main()
