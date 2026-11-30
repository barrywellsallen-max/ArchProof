# -*- coding: utf-8 -*-
"""管理后台日志合并规范检索与图纸自查（10/22）：模块筛选、合并排序与分页、图纸状态筛选、异常筛选、导出列、
图纸对话轮的归类（含旧库补记）与概览统计。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_admin_drawing_logs -v
"""
import io
import json
import time
import unittest

from fastapi.testclient import TestClient

from agent import admin_stats, auth, drawing_api, store
from agent.app import app
from tests.unit.test_admin import add_turn, admin_client, fresh_db


def add_task(code, task_id, at, status="done", whole="正常", file_name="a.dwg", counts=None, seconds=12.5, counted=1, rechecks=0,
             purged=0, error=""):
    with store._lock, store._conn() as c:
        drawing_api.ensure_schema(c)
        c.execute("INSERT INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, finished_at, seconds, "
                  "whole_status, overall, summary_json, counted, purged, day, recheck_count, item_counts_json, error) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (task_id, code, file_name, 100, "{}", status, "", at, at + 5, seconds if status == "done" else None, whole if status == "done" else None,
                   "问题" if status == "done" else "", "{}", counted, purged, "2026-10-22", rechecks,
                   json.dumps(counts, ensure_ascii=False) if counts else None, error))


def drawing_turn(code, sid, task_id, message, mode="DRAWING", at=None, opening=False):
    store.get_session(sid, owner=code)
    tid, _ = store.add_turn(sid, {"user_message": message, "rewritten": "", "route": "", "answer_mode": mode, "answer": "回答", "tools": [],
                                  "citations": [], "stages": {"total_ms": 1000}, "tokens": 0, "project": {}, "result": {},
                                  "invite_code": code, "drawing_task_id": task_id, "opening": opening})
    if at is not None:
        with store._lock, store._conn() as c:
            c.execute("UPDATE turns SET created_at=? WHERE id=?", (at, tid))
    return tid


class Mixed(unittest.TestCase):
    def setUp(self):
        fresh_db(self)
        self.u1 = auth.create_user("draw_u1", "test-pass-123", secq="问题", secq_answer="答案")
        self.u2 = auth.create_user("draw_u2", "test-pass-123", secq="问题", secq_answer="答案")
        admin_stats.update_user_tags(self.u1["uid"], "建筑")
        admin_stats.update_user_tags(self.u2["uid"], "结构")
        c1, c2 = self.u1["uid"], self.u2["uid"]
        now = self.now = time.time()
        # 规范检索：3 轮
        self.q1 = add_turn(c1, "s-q", "防火间距", "FULL", 1, at=now - 600)
        self.q2 = add_turn(c1, "s-q", "疏散宽度", "FALLBACK", None, total_ms=61000, result={"degraded": ["整轮超出时间预算"]}, at=now - 300)
        self.q3 = add_turn(c2, "s-q2", "层高", "LIMITED", -1, "答非所问", at=now - 100)
        # 图纸自查：4 次上传（完成、失败、读取不全、已过期）
        counts = {"问题": 29, "建议": 6, "需核对": 61, "未发现问题": 10}
        add_task(c1, "task-done", now - 500, counts=counts, rechecks=2, file_name="D2.dwg")
        add_task(c1, "task-fail", now - 400, status="failed", error="RuntimeError", counted=0, file_name="坏图.dwg")
        add_task(c2, "task-part", now - 200, whole="读取不全", counted=1, file_name="不全.dwg")
        add_task(c2, "task-exp", now - 50, purged=1, file_name="旧图.dwg")
        # 图纸对话：开场回答（不计）+ 图纸回答 + 图纸对话里的普通问题
        self.o = drawing_turn(c1, "s-d", "task-done", "图纸核对：D2.dwg", at=now - 450, opening=True)
        self.d1 = drawing_turn(c1, "s-d", "task-done", "这樘门为什么判为问题", at=now - 440)
        self.d2 = drawing_turn(c1, "s-d", "task-done", "卫生间门最小宽度是多少", mode="FULL", at=now - 430)

    def keys(self, **f):
        return [i.get("turn_id") or i.get("task_id") for i in admin_stats.logs(f, 1, 100)["items"]]


class TestModules(Mixed):
    def test_module_filter_and_merged_order(self):
        allk = self.keys()
        self.assertEqual(allk, ["task-exp", self.q3, "task-part", self.q2, "task-fail", self.d2, self.d1, "task-done", self.q1])  # 时间倒序合并
        self.assertNotIn(self.o, allk)                                                  # 开场回答不计入
        self.assertEqual(self.keys(module="qa"), [self.q3, self.q2, self.q1])
        self.assertEqual(self.keys(module="drawing"), ["task-exp", "task-part", "task-fail", self.d2, self.d1, "task-done"])
        items = {i.get("turn_id") or i.get("task_id"): i for i in admin_stats.logs({}, 1, 100)["items"]}
        self.assertEqual((items[self.q1]["module"], items[self.q1]["record"], items[self.q1]["drawing_task_id"]), ("qa", "turn", None))
        self.assertEqual((items[self.d2]["module"], items[self.d2]["drawing_task_id"], items[self.d2]["filename"]), ("drawing", "task-done", "D2.dwg"))
        self.assertEqual(items[self.d1]["mode"], "DRAWING")
        t = items["task-done"]
        self.assertEqual((t["module"], t["record"], t["filename"], t["drawing_status"], t["drawing_status_label"]),
                         ("drawing", "task", "D2.dwg", "done", "完成"))
        self.assertEqual(t["counts"], {"问题": 29, "建议": 6, "需核对": 61, "未发现问题": 10})
        self.assertEqual((t["seconds"], t["counted"], t["recheck_count"], t["chat_turns"], t["uid"]), (12.5, True, 2, 2, "U001"))
        self.assertEqual(items["task-exp"]["drawing_status_label"], "已过期")
        self.assertEqual(items["task-part"]["drawing_status"], "partial")
        self.assertNotIn("code", t)

    def test_paging_across_modules(self):
        d = admin_stats.logs({}, 1, 4)
        self.assertEqual((d["total"], len(d["items"])), (9, 4))
        page2 = admin_stats.logs({}, 2, 4)["items"]
        page3 = admin_stats.logs({}, 3, 4)["items"]
        seen = [i.get("turn_id") or i.get("task_id") for i in d["items"] + page2 + page3]
        self.assertEqual(seen, self.keys())                                             # 分页拼起来与一次取全部一致
        self.assertEqual(admin_stats.logs({"module": "drawing"}, 1, 4)["total"], 6)

    def test_qa_only_filters(self):
        # module=drawing：档位 / 解决状态 / 规定任务等问答专用筛选项忽略
        self.assertEqual(self.keys(module="drawing", mode="FULL", feedback="down", kind="self"), self.keys(module="drawing"))
        # 全部模块下用问答专用条件筛选：图纸上传记录不出现，图纸对话轮照常按条件筛
        self.assertEqual(self.keys(mode="FULL"), [self.d2, self.q1])
        self.assertEqual(self.keys(feedback="down"), [self.q3])

    def test_drawing_status_and_abnormal(self):
        self.assertEqual(self.keys(drawing_status="failed"), ["task-fail"])
        self.assertEqual(self.keys(drawing_status="读取不全"), ["task-part"])           # 中文名称也可以
        self.assertEqual(self.keys(drawing_status="expired", module="drawing"), ["task-exp"])
        self.assertEqual(self.keys(drawing_status="done"), ["task-done"])
        self.assertEqual(self.keys(drawing_status="xxx"), [])
        self.assertEqual(self.keys(abnormal=True), ["task-part", self.q2, "task-fail"])  # 图纸：失败、超时、读取不全算异常
        self.assertEqual(self.keys(abnormal=True, module="drawing"), ["task-part", "task-fail"])
        self.assertEqual(self.keys(uid="U002", module="drawing"), ["task-exp", "task-part"])
        self.assertEqual(self.keys(major="建筑", module="drawing"), ["task-fail", self.d2, self.d1, "task-done"])

    def test_api_and_export(self):
        from openpyxl import load_workbook
        c = admin_client()
        r = c.get("/api/admin/logs?module=drawing&drawing_status=done")
        self.assertEqual([i["task_id"] for i in r.json()["items"]], ["task-done"])
        self.assertEqual(c.get("/api/admin/logs?module=xx").status_code, 422)
        r = c.get("/api/admin/logs/export")
        self.assertEqual(r.status_code, 200)
        wb = load_workbook(io.BytesIO(r.content))
        ws = wb["问答日志"]
        header = [x.value for x in ws[1]]
        for col in ("模块", "图纸任务", "文件名", "图纸状态", "问题项", "建议项", "需核对项", "未发现问题项", "是否计入额度", "重新检查次数", "关联对话轮数"):
            self.assertIn(col, header)
        rows = [dict(zip(header, [x.value for x in row])) for row in ws.iter_rows(min_row=2)]
        self.assertEqual(len(rows), 9)
        self.assertEqual([x["时间"] for x in rows], sorted(x["时间"] for x in rows))        # 按时间合并
        task = next(x for x in rows if x["图纸任务"] == "task-done" and x["模块"] == "图纸自查" and x["问题"] is None)
        self.assertEqual((task["文件名"], task["图纸状态"], task["问题项"], task["未发现问题项"], task["是否计入额度"], task["重新检查次数"],
                          task["关联对话轮数"], task["用户编号"]), ("D2.dwg", "完成", 29, 10, "是", 2, 2, "U001"))
        self.assertTrue(all(task[k] is None for k in ("档位", "反馈", "对话解决状态", "规定任务/自主")))   # 不适用的列留空
        turn = next(x for x in rows if x["问题"] == "卫生间门最小宽度是多少")
        self.assertEqual((turn["模块"], turn["图纸任务"], turn["文件名"], turn["图纸状态"]), ("图纸自查", "task-done", "D2.dwg", None))
        qa = next(x for x in rows if x["问题"] == "防火间距")
        self.assertEqual((qa["模块"], qa["图纸任务"]), ("规范检索", None))
        self.assertEqual(next(x for x in rows if x["图纸任务"] == "task-part")["异常"], "读取不全")
        # 按当前筛选导出
        wb = load_workbook(io.BytesIO(c.get("/api/admin/logs/export?module=qa").content))
        self.assertEqual({x.value for x in wb["问答日志"]["B"][1:]}, {"规范检索"})
        flat = json.dumps([[str(v) for v in row] for ws_ in wb for row in ws_.iter_rows(values_only=True)], ensure_ascii=False)
        self.assertNotIn(self.u1["username"], flat)

    def test_overview(self):
        o = admin_stats.overview("all")
        d = o["drawing"]
        self.assertEqual({k: d[k] for k in ("uploads", "done", "whole_problems", "failed", "avg_seconds", "chat_turns", "chat_up", "chat_down")},
                         {"uploads": 4, "done": 3, "whole_problems": 1, "failed": 1, "avg_seconds": 12.5, "chat_turns": 2, "chat_up": 0, "chat_down": 0})
        self.assertNotIn("DRAWING", o["modes"])
        self.assertEqual(o["turns"], 3)                     # 10/22：规范检索口径，不含图纸对话轮（单独计数）与开场回答

    def test_drawing_turns_do_not_take_task_numbers(self):
        # 图纸自查模块的对话轮不占规定任务序号，不计入规范检索的好评率等；规定任务 / 自主筛选只看规范检索
        with store._lock, store._conn() as c:
            seq = {r["id"]: r["seq"] for r in c.execute("SELECT id, seq FROM turns")}
        self.assertEqual((seq[self.d1], seq[self.d2], seq[self.o]), (0, 0, 0))
        self.assertEqual((seq[self.q1], seq[self.q2], seq[self.q3]), (1, 2, 1))          # U001 的两条规范检索为 1、2
        nxt = add_turn(self.u1["uid"], "s-q", "再问一条")
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT seq FROM turns WHERE id=?", (nxt,)).fetchone()[0], 3)
        items = {i.get("turn_id"): i for i in admin_stats.logs({}, 1, 100)["items"] if i.get("turn_id")}
        self.assertEqual((items[self.d2]["kind"], items[self.d2]["seq"]), (None, None))
        self.assertEqual(items[self.q2]["kind"], "task")
        task_ids = [i.get("turn_id") for i in admin_stats.logs({"kind": "task"}, 1, 100)["items"]]
        self.assertNotIn(self.d1, task_ids)
        u = {x["uid"]: x for x in admin_stats.users()}
        self.assertEqual((u["U001"]["turns"], u["U001"]["drawing_turns"]), (3, 2))
        store.add_feedback("s-d", self.d1, 1, "")
        self.assertEqual(store.feedback_stats()["likes"], 1)                            # q1 的 👍；图纸对话轮的 👍 不计
        self.assertEqual(admin_stats.overview("all")["drawing"]["chat_up"], 1)

    def test_recompute_old_database(self):
        # 旧库：图纸对话轮曾占用序号，启动时按新口径重算
        with store._lock, store._conn() as c:
            c.execute("UPDATE turns SET seq = 99")
        store.init()
        with store._lock, store._conn() as c:
            seq = {r["id"]: r["seq"] for r in c.execute("SELECT id, seq FROM turns")}
        self.assertEqual((seq[self.q1], seq[self.q2], seq[self.q3], seq[self.d1], seq[self.d2], seq[self.o]), (1, 2, 1, 0, 0, 0))


class TestBackfill(unittest.TestCase):
    """旧库：drawing_task_id 为空的轮次按图纸回答与会话关联补记。"""

    def setUp(self):
        fresh_db(self)

    def test_backfill(self):
        code = auth.create_user("backfill_u", "test-pass-123", secq="问题", secq_answer="答案")["uid"]
        q = add_turn(code, "s-x", "普通问题")
        s = store.get_session("s-y", owner=code)
        s["state"]["drawing_task_id"] = "task-1"
        store.save_session(s)
        before = add_turn(code, "s-y", "关联前的问题")
        d = add_turn(code, "s-y", "图纸问题", "DRAWING", full={"drawing": {"task_id": "task-1"}})
        after = add_turn(code, "s-y", "之后的普通问题")
        with store._lock, store._conn() as c:
            c.execute("UPDATE turns SET drawing_task_id = NULL")
        store.init()
        with store._lock, store._conn() as c:
            got = {r["id"]: r["drawing_task_id"] for r in c.execute("SELECT id, drawing_task_id FROM turns")}
        self.assertEqual((got[q], got[before], got[d], got[after]), ("", "", "task-1", "task-1"))


if __name__ == "__main__":
    unittest.main()
