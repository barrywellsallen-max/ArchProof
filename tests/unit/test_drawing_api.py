# -*- coding: utf-8 -*-
"""图纸自查接口（第 6 步第三阶段）单元测试：上传校验、额度（不计次的整图问题）、任务归属、超时、清理、规则列表。

读图与规则判定用替身（不调用 LibreDWG）；另有一个真实子进程冒烟测试，本机有 LibreDWG 与开发集原图时才运行。
数据库与上传目录写到临时目录。
"""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_drawing.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing import libredwg  # noqa: E402
from tests.unit.drawing_fixtures.builder import fake_run_in_child  # noqa: E402

DWG = b"AC1018" + b"\0" * 200
DEV_D6 = Path(__file__).resolve().parents[1] / "drawing" / "开发集原图" / "示例图纸 D6"


def fake_result(whole="正常", overall="需核对"):
    return {"ok": True, "whole_status": whole, "seconds": 0.1,
            "result": {"disclaimer": "结果仅供自查参考，不替代审图意见", "whole": {"status": whole, "issues": []},
                       "supported": True, "overall": overall, "summary": {"需核对": 7},
                       "rules": [{"id": "R4", "name": "门宽", "status": "未发现问题", "items": [
                           {"item": "门", "status": "未发现问题", "finding": "卧室门 900 mm",
                            "clause": {"standard_code": "GB 50096", "clause_id": "5.8.7"}, "location": {}}]}]}}


def login(c):
    import secrets
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    assert c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"}).status_code == 200
    return inv["uid"]


def wait(c, tid, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/drawing/check/{tid}").json()
        if d["status"] not in ("queued", "running"):
            return d
        time.sleep(0.05)
    raise AssertionError("任务没有完成")


def upload(c, data=DWG, name="a.dwg", **form):
    return c.post("/api/drawing/check", files={"file": (name, data)}, data=form)


class TestDrawingApi(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = login(self.c)

    def test_requires_login(self):
        c = TestClient(app)
        self.assertEqual(c.get("/api/drawing/rules").status_code, 401)
        self.assertEqual(c.post("/api/drawing/check").status_code, 401)
        self.assertEqual(c.get("/api/drawing/check/abc").status_code, 401)

    def test_rules_info(self):
        d = self.c.get("/api/drawing/rules").json()
        self.assertEqual([r["id"] for r in d["rules"]], ["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R13", "R14", "R15", "R16"])
        self.assertEqual((d["retention_hours"], d["result_retention_days"]), (24, 7))
        self.assertEqual(d["auto_delete"], {"files": True, "results": True})
        self.assertIn("上传后保留 24 小时", d["privacy"])
        self.assertIn("检查结果（不含图纸）保留 7 天", d["privacy"])
        self.assertIn(f"上传后保留 {drawing_api._format_retention_hours(d['retention_hours'])}", d["privacy"])
        self.assertIn("可与助手核对识别信息并重新检查", d["privacy"])
        self.assertIn("不发送给第三方", d["privacy"])
        self.assertEqual(d["quota"]["remaining"], d["daily_limit"])
        h = d["premise_help"]                                                # 10/22：前提选项说明，键与选项一一对应
        self.assertEqual(set(h["stair_type"]), set(d["premise_options"]["stair_type"]))
        self.assertEqual(set(h["project"]), set(d["premise_options"]["project"]))
        self.assertEqual(set(h["urban"]), {"true", "false"})
        self.assertIn("GB 55038 只适用于城镇住宅项目", h["urban"]["false"])

    def test_files_gone_reason_online_unchanged(self):
        """在线版图片缺失原因与改前逐字相同（有、无括号两种写法）。"""
        self.assertEqual(drawing_api.files_gone_reason(), "图纸文件已超过保留时长被删除")
        self.assertEqual(drawing_api.files_gone_reason(hours=True), "图纸文件已超过保留时长（24 小时）被删除")
        self.assertEqual(drawing_api.files_gone_reason(subject="图纸"), "图纸已超过保留时长被删除")
        self.assertEqual(drawing_api.files_gone_reason(subject="原 DWG 图纸文件", tail="或不存在"),
                         "原 DWG 图纸文件已超过保留时长或不存在")

    def test_upload_validation(self):
        before = set(drawing_api.upload_dir().iterdir())
        self.assertEqual(self.c.post("/api/drawing/check").json()["code"], "no_file")
        self.assertEqual(upload(self.c, name="a.pdf").status_code, 415)
        self.assertEqual(upload(self.c, data=b"PK\x03\x04xxxx").status_code, 415)
        r = upload(self.c, building_type="宿舍")
        self.assertEqual((r.status_code, r.json()["detail"]), (422, "V0.1 只支持住宅"))
        self.assertEqual(upload(self.c, stair_type="别墅").status_code, 422)
        with mock.patch.dict(os.environ, {"DRAWING_MAX_MB": "1"}):
            r = upload(self.c, data=b"AC1018" + b"\0" * (1024 * 1024 + 10))
            self.assertEqual((r.status_code, r.json()["code"]), (413, "file_too_large"))
        self.assertEqual(set(drawing_api.upload_dir().iterdir()), before)    # 被拒绝的上传不留文件

    def test_done_counted_and_files_kept(self):
        with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result()):
            r = upload(self.c, stair_type="公共", urban="否")
            self.assertEqual(r.status_code, 200, r.text)
            d = wait(self.c, r.json()["task_id"])
        self.assertEqual(d["status"], "done")
        self.assertTrue(d["counted"])
        self.assertEqual(d["premise"], {"stair_type": "公共", "project": "新建", "urban": False, "building_type": "住宅"})
        cl = d["result"]["rules"][0]["items"][0]["clause"]
        self.assertIn("text", cl)                                            # 条文原文由主进程附上
        self.assertEqual(d["quota"]["used_today"], 1)
        self.assertTrue((drawing_api._task_dir(d["task_id"]) / "input.dwg").exists())   # 图纸保留到期（10/21：保留 24 小时）
        self.assertEqual(d["version"], 0)
        self.assertEqual([v["kind"] for v in d["versions"]], ["原始识别"])
        self.assertIsNotNone(d["expires_at"])

    def test_whole_problem_not_counted(self):
        for whole in ("格式不支持", "导出不完整"):
            with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result(whole)):
                d = wait(self.c, upload(self.c).json()["task_id"])
            self.assertEqual(d["status"], "done")
            self.assertFalse(d["counted"])
        self.assertEqual(drawing_api.used_today(self.code), 0)

    def test_timeout_and_failure_not_counted(self):
        with mock.patch.object(drawing_api, "run_in_child", return_value={"ok": False, "timeout": True, "error": "处理超时"}):
            d = wait(self.c, upload(self.c).json()["task_id"])
        self.assertEqual((d["status"], d["error"]), ("timeout", "处理超时"))
        with mock.patch.object(drawing_api, "run_in_child", return_value={"ok": False, "error": "RuntimeError: x"}):
            d = wait(self.c, upload(self.c).json()["task_id"])
        self.assertEqual(d["status"], "failed")
        self.assertEqual(drawing_api.used_today(self.code), 0)

    def test_daily_limit_with_pending(self):
        gate = threading.Event()

        def slow(*a, **k):
            gate.wait(5)
            return fake_result()
        with mock.patch.dict(os.environ, {"DRAWING_DAILY_LIMIT": "2"}), mock.patch.object(drawing_api, "run_in_child", side_effect=slow):
            t1 = upload(self.c).json()["task_id"]
            t2 = upload(self.c).json()["task_id"]
            r = upload(self.c)                                               # 处理中的 2 份已占满额度
            self.assertEqual((r.status_code, r.json()["code"]), (429, "drawing_daily_limit"))
            gate.set()
            wait(self.c, t1)
            wait(self.c, t2)
            self.assertEqual(upload(self.c).status_code, 429)               # 已用 2 份

    def test_progress_steps(self):
        """前端打磨 11/08：排队中、处理中的任务带分步进度（读图 → 识别房间与疏散 → 规则判定 → 生成批注）与"通常需要 N 秒"。"""
        gate, started = threading.Event(), threading.Event()

        def slow(dwg_path, premise, work, timeout, plan_ai=False):
            (Path(work) / "progress.txt").write_text("plan", encoding="utf-8")
            started.set()
            gate.wait(5)
            return fake_result()
        with mock.patch.dict(os.environ, {"DRAWING_TYPICAL_S": "25", "DRAWING_TYPICAL_S_AI": "50"}), \
                mock.patch.object(drawing_api, "run_in_child", side_effect=slow), mock.patch.object(drawing_api, "typical_seconds", wraps=drawing_api.typical_seconds):
            t1 = upload(self.c, plan_ai="0").json()["task_id"]
            t2 = upload(self.c, plan_ai="0").json()["task_id"]
            self.assertTrue(started.wait(5))
            d1 = self.c.get(f"/api/drawing/check/{t1}").json()
            d2 = self.c.get(f"/api/drawing/check/{t2}").json()
            gate.set()
            wait(self.c, t1)
            done = wait(self.c, t2)
        self.assertEqual(d1["status"], "running")
        self.assertEqual([s["label"] for s in d1["progress"]["steps"]], ["读图", "识别房间与疏散", "规则判定", "生成批注"])
        self.assertEqual([s["status"] for s in d1["progress"]["steps"]], ["done", "now", "todo", "todo"])
        self.assertEqual((d1["progress"]["current"], d1["stage"]), ("plan", "识别房间与疏散"))
        self.assertIsInstance(d1["progress"]["typical_seconds"], int)
        self.assertEqual(d2["status"], "queued")
        self.assertEqual([s["status"] for s in d2["progress"]["steps"]], ["todo"] * 4)
        self.assertIsNone(d2["progress"]["current"])
        self.assertNotIn("progress", done)                                  # 完成后不再给进度

    def test_progress_keys_and_typical(self):
        """进度文件的阶段键 → 步骤；子进程已结束（done）时最后一步仍为进行中；旧版中文写法兼容。典型耗时取最近同一 AI 开关的中位数。"""
        row = {"task_id": "不存在的任务", "status": "running", "plan_ai": 0}
        for key, want in (("read", ["now", "todo", "todo", "todo"]), ("rules", ["done", "done", "now", "todo"]), ("annotate", ["done", "done", "done", "now"]),
                          ("done", ["done", "done", "done", "now"]), ("规则判定", ["done", "done", "now", "todo"]), ("", ["now", "todo", "todo", "todo"])):
            with mock.patch.object(drawing_api, "progress_of", return_value=key):
                self.assertEqual([s["status"] for s in drawing_api.progress_payload(row)["steps"]], want, key)
        with mock.patch.dict(os.environ, {"DRAWING_TYPICAL_S": "25"}), mock.patch.object(store, "_conn") as conn:
            conn.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [{"seconds": 12.0}, {"seconds": 31.0}]
            self.assertEqual(drawing_api.typical_seconds(False), 25)          # 不足 3 份：默认值
            conn.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [{"seconds": x} for x in (12.0, 31.0, 18.2, 40.0)]
            self.assertEqual(drawing_api.typical_seconds(False), 25)          # 中位数 24.6 → 25

    def test_task_owner(self):
        with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result()):
            tid = upload(self.c).json()["task_id"]
            wait(self.c, tid)
        other = TestClient(app)
        login(other)
        self.assertEqual(other.get(f"/api/drawing/check/{tid}").status_code, 404)
        self.assertEqual(self.c.get("/api/drawing/check/nope").status_code, 404)

    def test_cleanup_purges_old_results(self):
        with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result()):
            tid = upload(self.c).json()["task_id"]
            wait(self.c, tid)
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, tid))
            stale = drawing_api.upload_dir() / "old"
            stale.mkdir()
            os.utime(stale, (time.time() - 48 * 3600,) * 2)
            n_dir, n_res = drawing_api.cleanup()
            self.assertEqual(n_res, 0)                                       # V0.5：24 小时只删图纸文件，检查结果保留 7 天
            self.assertFalse(stale.exists())
            self.assertFalse(drawing_api._task_dir(tid).exists())           # 到期：图纸与读图明细删除
            d = self.c.get(f"/api/drawing/check/{tid}").json()
            self.assertEqual((d["status"], d["files_expired"]), ("done", True))
            self.assertIn("result", d)
            r = self.c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"storeys": 3}})
            self.assertEqual((r.status_code, r.json()["code"]), (410, "expired"))
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 8 * 86400, tid))
        n_dir, n_res = drawing_api.cleanup()
        self.assertGreaterEqual(n_res, 1)
        d = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(d["status"], "expired")
        self.assertNotIn("result", d)

    def test_task_list(self):
        # 10/22 补充：GET /api/drawing/tasks 只列本邀请码、未过期的任务，按上传时间倒序
        with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result(overall="问题")):
            old = upload(self.c, name="旧图.dwg").json()["task_id"]
            wait(self.c, old)
            done = upload(self.c, name="一层.dwg").json()["task_id"]
            wait(self.c, done)
        with mock.patch.object(drawing_api, "run_in_child", return_value={"ok": False, "error": "RuntimeError: x"}):
            failed = upload(self.c, name="坏图.dwg").json()["task_id"]
            wait(self.c, failed)
        other = TestClient(app)
        login(other)
        with mock.patch.object(drawing_api, "run_in_child", return_value=fake_result()):
            wait(other, upload(other, name="别人的.dwg").json()["task_id"])
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 8 * 86400, old))   # V0.5：结果保留 7 天
        ts = self.c.get("/api/drawing/tasks").json()["tasks"]
        self.assertEqual([t["task_id"] for t in ts], [failed, done])     # 已过期的不列（不必等清理线程），别人的不列
        self.assertEqual(set(ts[0]), {"task_id", "filename", "status", "created_at", "expires_at", "files_expire_at", "overall", "summary",
                                      "revision", "series_id"})
        d = ts[1]
        self.assertEqual((d["filename"], d["status"], d["overall"], d["summary"]), ("一层.dwg", "done", "问题", {"需核对": 7}))
        self.assertAlmostEqual(d["expires_at"], self.c.get(f"/api/drawing/check/{done}").json()["results_expire_at"], places=3)
        self.assertAlmostEqual(d["files_expire_at"], self.c.get(f"/api/drawing/check/{done}").json()["expires_at"], places=3)
        self.assertEqual((ts[0]["status"], ts[0]["overall"], ts[0]["summary"]), ("failed", None, None))
        self.assertEqual([t["filename"] for t in other.get("/api/drawing/tasks").json()["tasks"]], ["别人的.dwg"])
        drawing_api.cleanup()
        self.assertEqual(len(self.c.get("/api/drawing/tasks").json()["tasks"]), 2)
        self.assertEqual(TestClient(app).get("/api/drawing/tasks").status_code, 401)

    def test_task_list_pending(self):
        gate = threading.Event()

        def slow(*a, **k):
            gate.wait(5)
            return fake_result()
        with mock.patch.object(drawing_api, "run_in_child", side_effect=slow):
            tid = upload(self.c).json()["task_id"]
            ts = self.c.get("/api/drawing/tasks").json()["tasks"]
            gate.set()
            wait(self.c, tid)
        self.assertEqual(ts[0]["task_id"], tid)
        self.assertIn(ts[0]["status"], ("queued", "running"))
        self.assertIsNone(ts[0]["expires_at"])
        self.assertIsNone(ts[0]["overall"])

    def test_admin_stats_no_content(self):
        s = drawing_api.stats()
        self.assertIn("by_whole", s)
        self.assertNotIn("result_json", str(s))


class TestRecheck(unittest.TestCase):
    """重新检查（10/21 产品决定，规则文档第八部分）：用保存的读图明细重新判定，版本保留，只能修正输入信息。"""

    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.code = login(self.c)
        with mock.patch.object(drawing_api, "run_in_child", side_effect=fake_run_in_child):
            self.tid = upload(self.c, stair_type="公共").json()["task_id"]
            self.d = wait(self.c, self.tid)
        self.door = next(i["members"][0]["object_id"] for i in self.d["result"]["issues"] if i["rule_id"] == "R4")

    def rule(self, d, rid):
        return next(r for r in d["result"]["rules"] if r["id"] == rid)

    def test_original_result_has_issues_and_locations(self):
        res = self.d["result"]
        self.assertEqual([i["rule_id"] for i in res["issues"]][:1], ["R1"])        # 按规则、楼层排序
        door = next(i for i in res["issues"] if i["rule_id"] == "R4")
        self.assertIn("卧室 ↔ 起居室", door["location"]["text"])
        self.assertTrue(door["object_id"].startswith("door-"))
        self.assertIn("text", door["clause"])                                      # 问题清单也附条文原文

    def test_group_id_not_correctable(self):
        # 10/22：合并项的 object_id 只用于展示，重新检查须用成员的 object_id
        r = self.c.post(f"/api/drawing/check/{self.tid}/recheck",
                        json={"objects": [{"object_id": "group-R4-0000abcd", "category": "卫生间门"}]})
        self.assertEqual((r.status_code, r.json()["code"]), (422, "invalid_correction"))

    def test_recheck_creates_version_and_marks_user_info(self):
        r = self.c.post(f"/api/drawing/check/{self.tid}/recheck",
                        json={"building": {"storey_heights": {"1": 3.0, "2": 3.0, "3": 3.0}},
                              "objects": [{"object_id": self.door, "category": "卫生间门"}]})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["version"], d["latest_version"]), (1, 1))
        self.assertEqual([v["kind"] for v in d["versions"]], ["原始识别", "重新检查"])
        self.assertEqual(self.rule(d, "R1")["status"], "未发现问题")
        self.assertEqual(self.rule(d, "R4")["status"], "未发现问题")
        it = self.rule(d, "R4")["items"][0]
        self.assertTrue(it["user_provided"])
        self.assertIn("依据用户提供的信息", it["finding"])
        chg = {c["field"]: c for c in d["result"]["corrections"]}
        self.assertEqual(chg["storey_heights"]["original"]["2"], 2.9)              # 原识别值 → 修正值
        self.assertEqual(chg["category"]["corrected"], "卫生间门")
        orig = self.c.get(f"/api/drawing/check/{self.tid}?version=0").json()       # 原始结果仍可查
        self.assertEqual(self.rule(orig, "R1")["status"], "问题")
        self.assertEqual(drawing_api.used_today(self.code), 1)                     # 重新检查不计额度

    def test_cumulative_corrections(self):
        self.c.post(f"/api/drawing/check/{self.tid}/recheck", json={"objects": [{"object_id": self.door, "category": "卫生间门"}]})
        d = self.c.post(f"/api/drawing/check/{self.tid}/recheck", json={"premise": {"stair_type": "套内"}}).json()
        self.assertEqual(d["version"], 2)
        self.assertEqual(self.rule(d, "R4")["status"], "未发现问题")                     # 上一次的修正仍然有效
        self.assertEqual(d["result"]["premise"]["stair_type"], "套内")

    def test_forbidden_corrections_rejected(self):
        for body in ({"limits": {"R1": 2.8}}, {"building": {"r1_limit": 2.8}},
                     {"objects": [{"object_id": self.door, "status": "未发现问题"}]},
                     {"objects": [{"object_id": self.door, "width_mm": 900}]},
                     {"objects": [{"object_id": "door-00000000", "category": "卧室门"}]},
                     {"building": {"storeys": "很多"}}, {}):
            r = self.c.post(f"/api/drawing/check/{self.tid}/recheck", json=body)
            self.assertEqual(r.status_code, 422, body)
        r = self.c.post(f"/api/drawing/check/{self.tid}/recheck", json={"limits": {"R1": 2.8}})
        self.assertIn("不能修改限值或直接改判结论", r.json()["detail"])
        self.assertEqual(self.c.get(f"/api/drawing/check/{self.tid}").json()["recheck_count"], 0)   # 被拒绝的不计次数

    def test_owner_and_limit(self):
        other = TestClient(app)
        login(other)
        r = other.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"storeys": 3}})
        self.assertEqual(r.status_code, 404)
        with mock.patch.dict(os.environ, {"DRAWING_RECHECK_LIMIT": "1"}):
            self.assertEqual(self.c.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"storeys": 3}}).status_code, 200)
            r = self.c.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"storeys": 3}})
            self.assertEqual((r.status_code, r.json()["code"]), (429, "recheck_limit"))


@unittest.skipUnless(libredwg.available() and DEV_D6.exists(), "本机没有 LibreDWG 或开发集原图")
class TestRealSubprocess(unittest.TestCase):
    def test_real_dwg(self):
        auth.init()
        drawing_api.init()
        c = TestClient(app)
        login(c)
        r = upload(c, data=DEV_D6.read_bytes(), name=DEV_D6.name, stair_type="不确定")
        d = wait(c, r.json()["task_id"], timeout=180)
        self.assertEqual(d["status"], "done", d.get("error"))
        self.assertEqual(len(d["result"]["rules"]), 15)
        self.assertEqual([x["id"] for x in d["result"]["consistency"]["sections"]], ["R12", "DW"])       # 图纸一致性单列（10/30）
        self.assertEqual(d["result"]["whole"]["status"], "正常")
        self.assertTrue(d["result"]["overview"]["available"])                  # 平面模型接入读图流程（10/29）
        self.assertTrue(any(i["clause"] and i["clause"].get("text") for r_ in d["result"]["rules"] for i in r_["items"]))


if __name__ == "__main__":
    unittest.main()
