# -*- coding: utf-8 -*-
"""阶段 5 任务 ②单元测试：冲突检查（stale_version）、"谁做的"记录、按看的人改写"你"、评论作者、操作记录、额度。
全部使用临时库与替身，不调用任何真实模型。单成员项目 / 不在项目里逐字节不变由 test_stage5_members.TestSingleMemberByteIdentical（黄金文件）证明。"""
import json
import time
from unittest import mock

from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import auth, collab, drawing_api, events, glm, mode, project, store
from agent.app import app
from tests.unit.test_stage4_check_rules import _analysis_multi, _analysis_other_drawing, _dwg, _fake_child_for, _wait
from tests.unit.test_stage5_members import Stage5Base


def _strings(node, path=""):
    """结果树里所有含"你"的字符串。"""
    if isinstance(node, str):
        if "你" in node:
            yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, f"{path}[{i}]")


def _all_text(node):
    return json.dumps(node, ensure_ascii=False)


class CollabBase(Stage5Base):
    """A 所有者、B / E 成员、C 非成员；A 在共享项目里上传了一份图纸（已跳过确认，第 0 版）。"""

    def setUp(self):
        super().setUp()
        self.pid = self.a.post("/api/projects", json={"name": "协作项目"}).json()["id"]
        self.add_member(self.a, "b")
        self.add_member(self.a, "e")
        self.tA, self.sidA = self.upload(self.a, lambda _: _analysis_multi(), b"a1", self.pid)

    # ---- 辅助
    def confirm(self, cl, tid, rooms=(), doors=(), expect=200, **extra):
        body = {"rooms": [{"object_id": o, "confirm": True, "category": c} for o, c in rooms],
                "doors": [{"object_id": d, "sides": s} for d, s in doors], **extra}
        r = cl.post(f"/api/drawing/check/{tid}/confirm", json=body)
        self.assertEqual(r.status_code, expect, r.text)
        return r

    def versions(self, tid):
        with store._lock, store._conn() as c:
            return [dict(r) for r in c.execute("SELECT version, kind, actor FROM drawing_versions WHERE task_id=? ORDER BY version", (tid,))]

    def corr(self, tid, version):
        with store._lock, store._conn() as c:
            row = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=?", (tid, version)).fetchone()
        return json.loads(row["corrections_json"])

    def events(self, cl, pid=None, expect=200, **q):
        r = cl.get(f"/api/projects/{pid or self.pid}/events", params=q)
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def kinds(self, cl=None, **q):
        return [e["kind"] for e in self.events(cl or self.a, limit=200, **q)["events"]]


# ======================================================================
# 冲突检查
# ======================================================================
class TestStaleVersion(CollabBase):
    def test_confirm_stale_then_retry_and_legacy_requests(self):
        rooms_a = [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")]
        self.assertEqual(self.confirm(self.a, self.tA, rooms_a, base_version=0).json()["latest_version"], 1)
        n_events = len(self.events(self.a)["events"])
        # B 也基于第 0 版：已有第 1 版 → 409 stale_version，带 A 的用户名、时间、latest_version；不写库、不计次数
        r = self.confirm(self.b, self.tA, [("room-0-src", "储物间")], expect=409, base_version=0)
        j = r.json()
        self.assertEqual((j["code"], j["by"], j["latest_version"]), ("stale_version", self.name["a"], 1))
        self.assertIsInstance(j["at"], float)
        hhmm = collab._hhmm(j["at"])
        self.assertEqual(j["detail"], f"这份图纸已被 {self.name['a']} 在 {hhmm} 修改，请刷新后再提交")
        self.assertEqual([v["version"] for v in self.versions(self.tA)], [0, 1])             # 库里只有 A 的第 1 版
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (self.tA,)).fetchone()[0], 1)
        self.assertEqual(len(self.events(self.a)["events"]), n_events)                       # 失败的提交不进操作记录
        # 带上最新版本号重新提交成功，版本记在 B 名下
        r = self.confirm(self.b, self.tA, rooms_a + [("room-0-liv", "起居室")], base_version=1)
        self.assertEqual(r.json()["latest_version"], 2)
        self.assertEqual([v["actor"] for v in self.versions(self.tA)], [self.uid["a"], self.uid["a"], self.uid["b"]])
        # 不带 base_version 的旧请求照旧成功；base_version 不是整数（布尔、文字）按没带处理
        self.assertEqual(self.confirm(self.a, self.tA, rooms_a).json()["latest_version"], 3)
        self.assertEqual(self.confirm(self.a, self.tA, rooms_a, base_version="abc").json()["latest_version"], 4)
        self.assertEqual(self.confirm(self.a, self.tA, rooms_a, base_version=True).json()["latest_version"], 5)

    def test_recheck_stale(self):
        r = self.a.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "套内"}, "base_version": 0})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.b.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "公共"}, "base_version": 0})
        self.assertEqual((r.status_code, r.json()["code"], r.json()["by"], r.json()["latest_version"]), (409, "stale_version", self.name["a"], 1))
        self.assertEqual([v["version"] for v in self.versions(self.tA)], [0, 1])
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT recheck_count FROM drawing_tasks WHERE task_id=?", (self.tA,)).fetchone()[0], 1)     # 不计次数
        r = self.b.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "公共"}, "base_version": 1})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([v["actor"] for v in self.versions(self.tA)][-1], self.uid["b"])
        # base_version 不进修正项校验（旧请求不带也成功）
        self.assertEqual(self.b.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "套内"}}).status_code, 200)

    def test_create_rule_stale_and_rejudge_not_checked(self):
        self.confirm(self.a, self.tA, [("room-0-same", "储物间")], base_version=0)
        body = {"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}
        r = self.b.post(f"/api/drawing/check/{self.tA}/check-rules", json={**body, "base_version": 0})
        self.assertEqual((r.status_code, r.json()["code"], r.json()["by"], r.json()["latest_version"]), (409, "stale_version", self.name["a"], 1))
        self.assertEqual(self.b.get(f"/api/projects/{self.pid}/check-rules").json()["total"], 0)           # 没有写口径
        r = self.b.post(f"/api/drawing/check/{self.tA}/check-rules", json={**body, "base_version": 1})
        self.assertEqual(r.status_code, 200, r.text)
        # 口径引起的自动重新判定记给出口径的人；跳过确认、口径引起的重新判定本身不做冲突检查（B 的口径套到 A 的图纸新增版本，A 仍可带旧版本号以外的方式提交）
        self.assertEqual(self.versions(self.tA)[-1]["actor"], self.uid["b"])
        self.assertEqual(self.versions(self.tA)[-1]["kind"], "核对口径（第 1 次）")

    def test_project_info_stale(self):
        d = self.a.get(f"/api/projects/{self.pid}").json()
        u0 = d["updated_at"]
        r = self.b.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 79.5}, "base_updated_at": u0})
        self.assertEqual(r.status_code, 200, r.text)
        u1 = r.json()["updated_at"]
        # A 也基于旧的 updated_at → 409，写明 B 与时间；库里仍是 B 的值
        r = self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 80}, "base_updated_at": u0})
        j = r.json()
        self.assertEqual((r.status_code, j["code"], j["by"]), (409, "stale_version", self.name["b"]))
        self.assertTrue(j["detail"].startswith(f"项目信息已被 {self.name['b']} 在 "))
        self.assertTrue(j["detail"].endswith("修改，请刷新后再提交"))
        self.assertEqual(self.a.get(f"/api/projects/{self.pid}").json()["info"]["建筑高度"], 79.5)
        # 带最新的 updated_at 成功；不带照旧成功
        r = self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 80}, "base_updated_at": u1})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 81}}).status_code, 200)
        # 窗口新建、对话落库也会刷新项目的 updated_at，但不算项目信息被改：不误报
        u2 = self.a.get(f"/api/projects/{self.pid}").json()["updated_at"]
        self.qa_window("b", self.pid)
        with store._lock, store._conn() as c:
            c.execute("UPDATE projects SET updated_at=? WHERE id=?", (time.time() + 5, self.pid))
        r = self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 82}, "base_updated_at": u2})
        self.assertEqual(r.status_code, 200, r.text)
        # 只改名称 / 说明不查项目信息的版本
        self.assertEqual(self.a.patch(f"/api/projects/{self.pid}", json={"name": "改名了", "base_updated_at": u0}).status_code, 200)

    def test_session_project_patch_stale(self):
        u0 = self.a.get(f"/api/projects/{self.pid}").json()["updated_at"]
        r = self.b.patch(f"/api/session/{self.sidA}/project", json={"层数": 18, "base_updated_at": u0})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["project_info"]["层数"], 18)           # base_updated_at 不是项目信息字段，不写进项目信息
        self.assertNotIn("base_updated_at", r.json()["project_info"])
        r = self.a.patch(f"/api/session/{self.sidA}/project", json={"层数": 20, "base_updated_at": u0})
        self.assertEqual((r.status_code, r.json()["code"], r.json()["by"]), (409, "stale_version", self.name["b"]))
        self.assertEqual(self.a.get(f"/api/session/{self.sidA}/project").json()["project_info"]["层数"], 18)
        self.assertEqual(self.a.patch(f"/api/session/{self.sidA}/project", json={"层数": 20}).status_code, 200)

    def test_busy_task_keeps_existing_409(self):
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET status='running' WHERE task_id=?", (self.tA,))
        r = self.b.post(f"/api/drawing/check/{self.tA}/confirm", json={"rooms": [], "doors": [], "base_version": 0})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "not_done"))


# ======================================================================
# "谁做的"记录
# ======================================================================
class TestConfirmBy(CollabBase):
    def test_actor_and_by_recorded_and_unchanged_entries_keep_owner(self):
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])
        self.assertEqual(self.corr(self.tA, 1)["confirm_by"], {"rooms": {"room-0-src": self.uid["a"], "room-0-gbed": self.uid["a"]},
                                                              "doors": {}, "polygons": {}})
        # B 提交完整集合：没动的两项保留 A，B 新加 / 改动的记 B
        self.confirm(self.b, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "起居室"), ("room-0-liv", "起居室")],
                     doors=[("d-bed", ["room-0-gbed", "room-0-liv"])])
        by = self.corr(self.tA, 2)["confirm_by"]
        self.assertEqual(by["rooms"], {"room-0-src": self.uid["a"], "room-0-gbed": self.uid["b"], "room-0-liv": self.uid["b"]})
        self.assertEqual(by["doors"], {"d-bed": self.uid["b"]})
        vs = self.versions(self.tA)
        self.assertEqual([v["actor"] for v in vs], [self.uid["a"], self.uid["a"], self.uid["b"]])      # 第 0 版是上传人
        # 确认集合本身（confirm）里没有 by：判定输入不变
        self.assertNotIn("by", json.dumps(self.corr(self.tA, 2)["confirm"]))
        # 口径引起的重新判定沿用上一版的确认人、记给出口径的人
        r = self.b.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        v3 = self.versions(self.tA)[-1]
        self.assertEqual((v3["actor"], v3["kind"]), (self.uid["b"], "核对口径（第 1 次）"))
        self.assertEqual(self.corr(self.tA, 3)["confirm_by"]["rooms"]["room-0-gbed"], self.uid["b"])
        self.assertEqual(self.corr(self.tA, 3)["confirm_by"]["rooms"]["room-0-src"], self.uid["a"])

    def test_carried_confirmation_keeps_original_owner(self):
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _analysis_multi())):
            r = self.b.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("a2.dwg", _dwg(b"a2"))})
            self.assertEqual(r.status_code, 200, r.text)
            t2 = r.json()["task_id"]
            self.assertEqual(_wait(self.b, t2)["status"], "done")
        with store._lock, store._conn() as c:
            car = json.loads(c.execute("SELECT carried_json FROM drawing_tasks WHERE task_id=?", (t2,)).fetchone()[0])
        self.assertEqual(car["by"]["rooms"], {"room-0-src": self.uid["a"], "room-0-gbed": self.uid["a"]})
        # B 在待确认页看到：沿用的确认是 A 做的（confirmed_by 与"沿用第 1 版 X 的确认"）
        lay = self.b.get(f"/api/drawing/check/{t2}/layout").json()
        gbed = next(r for r in lay["rooms"] if r["object_id"] == "room-0-gbed")
        self.assertEqual(gbed["state"], "你已确认")
        self.assertEqual(gbed["confirmed_by"], self.name["a"])
        self.assertIn(self.name["a"], gbed["why"])
        self.assertNotIn("你", gbed["why"])
        # B 提交时沿用项保留 A；B 新加的记 B
        self.confirm(self.b, t2, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室"), ("room-0-liv", "起居室")])
        by = self.corr(t2, 1)["confirm_by"]["rooms"]
        self.assertEqual(by, {"room-0-src": self.uid["a"], "room-0-gbed": self.uid["a"], "room-0-liv": self.uid["b"]})


# ======================================================================
# 按看的人改写"你"
# ======================================================================
class TestRewriteYou(CollabBase):
    def test_confirm_texts_follow_viewer(self):
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")],
                     doors=[("d-bed", ["room-0-gbed", "room-0-liv"])])
        na = self.name["a"]
        # 存库内容不改：仍是"依据你确认的…"
        with store._lock, store._conn() as c:
            stored = c.execute("SELECT result_json, kind FROM drawing_versions WHERE task_id=? AND version=1", (self.tA,)).fetchone()
        self.assertIn("依据你确认的功能分区", stored["result_json"])
        self.assertEqual(stored["kind"], "依据你的确认（第 1 次）")
        # A 看：原文，不出现任何用户名
        pa = self.a.get(f"/api/drawing/check/{self.tA}").json()
        ta = _all_text(pa["result"])
        self.assertIn("依据你确认的功能分区", ta)
        self.assertIn("依据你确认的门的两侧", ta)
        self.assertNotIn(na, ta)
        self.assertEqual(pa["versions"][1]["kind"], "依据你的确认（第 1 次）")
        self.assertEqual(pa["result"]["version_kind"], "依据你的确认（第 1 次）")
        # B、E 看：改成"依据 A 确认的…"，结果里不再有"依据你"
        for cl in (self.b, self.e):
            pb = cl.get(f"/api/drawing/check/{self.tA}").json()
            tb = _all_text(pb["result"])
            self.assertIn(f"依据 {na} 确认的功能分区", tb)
            self.assertIn(f"依据 {na} 确认的门的两侧", tb)
            self.assertNotIn("依据你", tb)
            self.assertEqual(pb["versions"][1]["kind"], f"依据 {na} 的确认（第 1 次）")
            self.assertEqual(pb["versions"][0]["kind"], "原始识别")
            self.assertEqual(pb["result"]["version_kind"], f"依据 {na} 的确认（第 1 次）")
            self.assertEqual([p for p, s in _strings(pb["result"]) if "依据你" in s or "你确认" in s], [])
        # 结构、数量与 A 看到的完全一致（只有文字不同）
        pb = self.b.get(f"/api/drawing/check/{self.tA}").json()
        self.assertEqual(pb["result"]["summary"], pa["result"]["summary"])
        self.assertEqual(len(pb["result"]["issues"]), len(pa["result"]["issues"]))
        # 版本 0 的任务详情按版本取时同样处理
        self.assertEqual(self.b.get(f"/api/drawing/check/{self.tA}?version=0").json()["result"]["version_kind"], "原始识别")
        # /layout：状态枚举不改，why 改写，多 confirmed_by（用户名）
        lb = self.b.get(f"/api/drawing/check/{self.tA}/layout").json()
        gb = next(r for r in lb["rooms"] if r["object_id"] == "room-0-gbed")
        self.assertEqual((gb["state"], gb["why"], gb["confirmed_by"]), ("你已确认", f"依据 {na} 确认的功能分区", na))
        la = self.a.get(f"/api/drawing/check/{self.tA}/layout").json()
        ga = next(r for r in la["rooms"] if r["object_id"] == "room-0-gbed")
        self.assertEqual((ga["state"], ga["why"], ga["confirmed_by"]), ("你已确认", "依据你确认的功能分区", na))      # confirmed_by 是用户名，本人也写
        dbd = next(d for d in lb["doors"] if d["object_id"] == "d-bed")
        self.assertEqual(dbd["confirmed_by"], na)
        unconfirmed = next(r for r in lb["rooms"] if r["object_id"] == "room-0-kit")
        self.assertNotIn("confirmed_by", unconfirmed)
        # 批注页（行文字）同样处理
        self.assertNotIn("依据你", _all_text(self.b.get(f"/api/drawing/check/{self.tA}/annotations").json()))

    def test_several_people_confirm_listed_and_unknown_is_project_member(self):
        self.confirm(self.a, self.tA, [("room-0-gbed", "卧室")])
        self.confirm(self.b, self.tA, [("room-0-gbed", "卧室"), ("room-0-liv", "起居室")], doors=[("d-bed", ["room-0-gbed", "room-0-liv"])])
        na, nb = self.name["a"], self.name["b"]
        # 门的确认人是 B、两侧房间 gbed 是 A、liv 是 B：E 看到两个人都列出，A 看到"你"与 B，B 看到"你"与 A
        te = _all_text(self.e.get(f"/api/drawing/check/{self.tA}").json()["result"])
        self.assertRegex(te, f"依据 ({nb}、{na}|{na}、{nb}) 确认的门的两侧")
        ta = _all_text(self.a.get(f"/api/drawing/check/{self.tA}").json()["result"])
        self.assertIn(f"依据 {nb}、你 确认的门的两侧", ta)
        # 旧数据没有记录确认人：写"项目成员"（对任何看的人，包括当事人）
        with store._lock, store._conn() as c:
            row = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=2", (self.tA,)).fetchone()
            corr = json.loads(row["corrections_json"])
            corr.pop("confirm_by")
            c.execute("UPDATE drawing_versions SET corrections_json=?, actor=NULL WHERE task_id=? AND version=2",
                      (json.dumps(corr, ensure_ascii=False), self.tA))
        for cl in (self.a, self.b, self.e):
            p = cl.get(f"/api/drawing/check/{self.tA}").json()
            t = _all_text(p["result"])
            self.assertIn("依据项目成员确认的功能分区", t)
            self.assertNotIn("依据你", t)
            self.assertEqual(p["versions"][2]["kind"], "依据项目成员的确认（第 2 次）")
            lay = cl.get(f"/api/drawing/check/{self.tA}/layout").json()
            self.assertEqual(next(r for r in lay["rooms"] if r["object_id"] == "room-0-gbed")["confirmed_by"], "项目成员")

    def test_single_member_project_untouched(self):
        pid2 = self.a.post("/api/projects", json={"name": "单人"}).json()["id"]
        t2, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s1", pid2)
        self.confirm(self.a, t2, [("room-0-gbed", "卧室")])
        p = self.a.get(f"/api/drawing/check/{t2}").json()
        self.assertIn("依据你确认的功能分区", _all_text(p["result"]))
        self.assertEqual(p["versions"][1]["kind"], "依据你的确认（第 1 次）")
        lay = self.a.get(f"/api/drawing/check/{t2}/layout").json()
        self.assertFalse(any("confirmed_by" in r for r in lay["rooms"]) or any("confirmed_by" in d for d in lay["doors"]))
        # 成员加入再移除：单成员后恢复原样（不再改写、不再有 confirmed_by）
        self.a.post(f"/api/projects/{pid2}/members", json={"username": self.name["c"]})
        self.assertIn(f"依据 {self.name['a']} 确认", _all_text(self.c.get(f"/api/drawing/check/{t2}").json()["result"]))
        self.assertEqual(self.a.delete(f"/api/projects/{pid2}/members/{self.uid['c']}").status_code, 200)
        self.assertEqual(self.a.get(f"/api/drawing/check/{t2}").json(), p | {"quota": self.a.get(f"/api/drawing/check/{t2}").json()["quota"]})
        self.assertFalse(any("confirmed_by" in r for r in self.a.get(f"/api/drawing/check/{t2}/layout").json()["rooms"]))

    def test_check_rule_texts_follow_viewer(self):
        na = self.name["a"]
        r = self.a.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()["rule"]["rule_id"]
        self.assertEqual(r.json()["rule"]["given_by"], {"uid": self.uid["a"], "username": na})        # 共享项目里口径多 given_by
        tB, _ = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)           # 跳过确认时按口径套用
        # A 的图纸 / B 的图纸：A 看原文，B 看"按 A 在「…」的核对口径"
        ta = _all_text(self.a.get(f"/api/drawing/check/{self.tA}").json()["result"])
        self.assertIn("按你在「", ta)
        pb = self.b.get(f"/api/drawing/check/{tB}").json()
        tb = _all_text(pb["result"])
        self.assertIn(f"按 {na} 在「", tb)
        self.assertNotIn("按你在", tb)
        self.assertNotIn("你在这里给出的口径", tb)
        # B 的图纸上 A 自己看：仍是"你"
        self.assertIn("按你在「", _all_text(self.a.get(f"/api/drawing/check/{tB}").json()["result"]))
        # /layout 与口径位置清单、口径列表
        lb = self.b.get(f"/api/drawing/check/{tB}/layout").json()
        room = next(r for r in lb["rooms"] if r["object_id"] == "room-o-same")
        self.assertEqual(room["state"], "你已确认")
        self.assertTrue(room["why"].startswith(f"按 {na} 在「"), room["why"])
        self.assertEqual(room["confirmed_by"], na)
        places = self.b.get(f"/api/drawing/check-rules/{rid}/places").json()
        self.assertTrue(places["applied"])
        self.assertTrue(all(f"按 {na} 在「" in it["note"] or f"{na} 在这里给出的口径" in it["note"] for it in places["applied"]))
        self.assertNotIn("你", "".join(it["note"] for it in places["applied"]))
        self.assertEqual(places["rule"]["given_by"]["username"], na)
        self.assertTrue(all("given_by" in x for x in self.b.get(f"/api/projects/{self.pid}/check-rules").json()["rules"]))
        self.assertNotIn("你排除", _all_text(self.b.get(f"/api/projects/{self.pid}/check-rules").json()))      # 共享项目里排除的可能是别的成员
        pa = self.a.get(f"/api/drawing/check-rules/{rid}/places").json()
        self.assertTrue(any("你" in it["note"] for it in pa["applied"]))
        # B 排除 A 的口径在 B 图纸上的一处：A 看到"B 排除了这处"，B 自己看到"你排除了这处"
        r = self.b.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": tB, "object_id": "room-o-same"})
        self.assertEqual(r.status_code, 200, r.text)
        ex_a = self.a.get(f"/api/drawing/check-rules/{rid}/places").json()["excluded"]
        ex_b = self.b.get(f"/api/drawing/check-rules/{rid}/places").json()["excluded"]
        self.assertTrue(ex_a and all(it["reason"] == f"{self.name['b']} 排除了这处" for it in ex_a))
        self.assertTrue(all(it["reason"] == "你排除了这处" for it in ex_b))

    def test_unit_rewrite_helpers(self):
        names = {"U1": "甲", "U2": "乙"}
        ctx = collab.AttrCtx("U1", names)
        sc = {"c": ["U2"], "e": ["U2", "U1"], "r": ["U2"], "x": ["U2"], "v": ["U2"]}
        cases = {
            "（依据你确认的功能分区）": "（依据 乙 确认的功能分区）",
            "沿用第 2 版你的确认": "沿用第 2 版 乙 的确认",
            "沿用上一版你的确认": "沿用上一版 乙 的确认",
            "你已逐个确认，优先按你的确认": "乙 已逐个确认，优先按 乙 的确认",
            "原识别 3.00 m² → 你修改后 4.00 m²（依据你修改的边界）": "原识别 3.00 m² → 乙、你 修改后 4.00 m²（依据 乙、你 修改的边界）",
            "按你画的边界计算": "按 乙、你 画的边界计算",
            "按你在「二层 / 储物间」的核对口径：本层储物间": "按 乙 在「二层 / 储物间」的核对口径：本层储物间",
            "按你的核对口径": "按 乙 的核对口径",
            "你在这里给出的口径 · 按你在「A」的核对口径": "乙 在这里给出的口径 · 按 乙 在「A」的核对口径",
            "你排除了这处": "乙 排除了这处",
            "依据你的确认（第 1 次）": "依据 乙 的确认（第 1 次）",
            "状态：你已确认": "状态：你已确认",       # 状态枚举不是"谁确认的"，不改
            "没有相关文字": "没有相关文字",
        }
        for src, want in cases.items():
            self.assertEqual(ctx.text(src, sc), want, src)
        # 看的人本人 / 全是本人 → 原样
        self.assertEqual(ctx.text("依据你确认的功能分区", {"c": ["U1"]}), "依据你确认的功能分区")
        # 别人的轮次：存的"你"是发言人，换成他的用户名
        self.assertEqual(collab.other_voice("依据你确认的功能分区，按你在「X」的核对口径", "U2", "U1", names), "依据 乙 确认的功能分区，按 乙 在「X」的核对口径")
        self.assertEqual(collab.other_voice("依据你确认的功能分区", "U1", "U1", names), "依据你确认的功能分区")
        # 已经列出多人名字的，再按发言人换"你"
        self.assertEqual(collab.other_voice("依据 你、甲 确认的门的两侧", "U2", "U1", names), "依据 乙、甲 确认的门的两侧")
        # 版本号 / 动作人输入
        self.assertEqual(collab.parse_base_version(3), 3)
        self.assertEqual(collab.parse_base_version("4"), 4)
        for bad in (None, True, "x", -1, 1.5 and "1.5"):
            self.assertIsNone(collab.parse_base_version(bad), bad)


# ======================================================================
# 评论作者
# ======================================================================
class TestCommentAuthor(CollabBase):
    def setUp(self):
        super().setUp()

        def fake_glm(messages, **kw):
            return {"content": "好的。"}, {"total_tokens": 5}, 1

        from agent import memory
        orig = fake_glm

        def routed(messages, **kw):
            if messages and messages[0].get("role") == "system" and messages[0].get("content") == memory.SYSTEM:
                return {"content": '{"items": []}'}, {"total_tokens": 1}, 1
            return orig(messages, **kw)

        for p in (mock.patch.object(glm, "chat", side_effect=routed), mock.patch.object(project, "extract", return_value=({}, None))):
            p.start()
            self.addCleanup(p.stop)

    def chat(self, cl, sid, text, **extra):
        r = cl.post("/api/chat", json={"session_id": sid, "message": text, **extra})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_turns_and_comments_carry_author_only_in_shared_drawing_window(self):
        o1 = self.chat(self.a, self.sidA, "甲的评论", anchor={"x": 10.0, "y": 10.0, "kind": "point"})
        o2 = self.chat(self.b, self.sidA, "乙回复", anchor={"x": 0.0, "y": 0.0, "thread_id": o1["turn_id"]})
        o3 = self.chat(self.b, self.sidA, "乙的另一句")
        for cl in (self.a, self.b):
            turns = cl.get(f"/api/session/{self.sidA}/turns").json()["turns"]
            self.assertEqual([(t["turn_id"], t["author"]) for t in turns],
                             [(o1["turn_id"], {"uid": self.uid["a"], "username": self.name["a"]}),
                              (o2["turn_id"], {"uid": self.uid["b"], "username": self.name["b"]}),
                              (o3["turn_id"], {"uid": self.uid["b"], "username": self.name["b"]})])
            th = cl.get(f"/api/session/{self.sidA}/comments").json()["threads"]
            self.assertEqual([[(t["turn_id"], t["author"]["username"]) for t in x["turns"]] for x in th],
                             [[(o1["turn_id"], self.name["a"]), (o2["turn_id"], self.name["b"])]])
        # Agent 的回复归提问的人：回复所在的那一轮就是提问人的一轮（author 同轮）；其余字段不变
        t0 = self.a.get(f"/api/session/{self.sidA}/turns").json()["turns"][0]
        self.assertEqual(set(t0) - {"author"}, {"turn_id", "turn_index", "created_at", "user_message", "answer", "answer_mode", "result", "legacy", "feedback"})
        # 用户名改了 / 账号被停用：按当前用户名；查不到时 username 为空串
        with store._lock, store._conn() as c:
            c.execute("UPDATE users SET username=? WHERE uid=?", ("renamed_b", self.uid["b"]))
            c.execute("UPDATE turns SET invite_code='U-GONE' WHERE id=?", (o3["turn_id"],))
        turns = self.a.get(f"/api/session/{self.sidA}/turns").json()["turns"]
        self.assertEqual(turns[1]["author"]["username"], "renamed_b")
        self.assertEqual(turns[2]["author"], {"uid": "U-GONE", "username": ""})
        auth.set_disabled(self.uid["b"], True)
        self.assertEqual(self.a.get(f"/api/session/{self.sidA}/turns").json()["turns"][1]["author"]["username"], "renamed_b")
        auth.set_disabled(self.uid["b"], False)

    def test_no_author_in_single_member_qa_and_outside_windows(self):
        # 规范检索窗口（项目里）：不共享，无 author
        qa = self.qa_window("a", self.pid)
        self.assertNotIn("author", self.a.get(f"/api/session/{qa}/turns").json()["turns"][0])
        # 单成员项目里的图纸窗口
        pid2 = self.a.post("/api/projects", json={"name": "单人"}).json()["id"]
        _, sid2 = self.upload(self.a, lambda _: _analysis_multi(), b"s2", pid2)
        o = self.chat(self.a, sid2, "我自己评论", anchor={"x": 1.0, "y": 1.0, "kind": "point"})
        turns = self.a.get(f"/api/session/{sid2}/turns").json()["turns"]
        self.assertTrue(turns and all("author" not in t for t in turns))
        self.assertTrue(all("author" not in t for th in self.a.get(f"/api/session/{sid2}/comments").json()["threads"] for t in th["turns"]))
        # 不在项目里的窗口
        free = self.chat(self.a, None, "随便问问")["session_id"]
        self.assertTrue(all("author" not in t for t in self.a.get(f"/api/session/{free}/turns").json()["turns"]))
        self.assertTrue(o["turn_id"])

    def test_others_replies_say_speaker_instead_of_you(self):
        sid = self.sidA
        tid, _ = store.add_turn(sid, {"user_message": "这间卧室怎么认定的？", "rewritten": "", "route": "", "answer_mode": "FULL",
                                      "answer": "按依据你确认的功能分区判定，另外依据你确认的门的两侧。", "tools": [], "citations": [], "stages": {},
                                      "tokens": 0, "project": {}, "result": {}, "invite_code": self.uid["a"], "drawing_task_id": self.tA})
        store.save_full_result(tid, {"answer": "按依据你确认的功能分区判定", "structured": {"text": "（依据你确认的功能分区）"}})
        for cl, expect_you in ((self.a, True), (self.b, False)):
            t = next(x for x in cl.get(f"/api/session/{sid}/turns").json()["turns"] if x["turn_id"] == tid)
            if expect_you:
                self.assertIn("依据你确认的功能分区", t["answer"])
                self.assertIn("依据你确认的功能分区", _all_text(t["result"]))
            else:
                self.assertIn(f"依据 {self.name['a']} 确认的功能分区", t["answer"])
                self.assertIn(f"依据 {self.name['a']} 确认的功能分区", _all_text(t["result"]))
                self.assertEqual(t["user_message"], "这间卧室怎么认定的？")


# ======================================================================
# 操作记录
# ======================================================================
class TestProjectEvents(CollabBase):
    def test_every_kind_is_recorded_with_readable_summary(self):
        na, nb = self.name["a"], self.name["b"]
        ev = {e["kind"]: e for e in reversed(self.events(self.a, limit=200)["events"])}
        self.assertEqual(ev["member_add"]["summary"] if "member_add" in ev else None, f"{self.name['e']} 被 {na} 加入项目")      # 最后一次（e）
        self.assertEqual(ev["drawing_upload"]["summary"], "上传《a1.dwg》第 1 版")
        self.assertEqual(ev["drawing_upload"]["target"]["task_id"], self.tA)
        self.assertEqual(ev["drawing_upload"]["target"]["series_id"], self.tA)
        self.assertEqual(ev["drawing_upload"]["target"]["session_id"], self.sidA)         # 能跳转的窗口
        self.assertEqual(ev["drawing_upload"]["target"]["file_name"], "a1.dwg")
        self.assertEqual((ev["drawing_upload"]["uid"], ev["drawing_upload"]["username"]), (self.uid["a"], na))
        self.assertIn("confirm_skip", ev)
        self.assertEqual(ev["confirm_skip"]["summary"], "跳过确认功能格局")
        # 确认功能格局
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")], doors=[("d-bed", ["room-0-gbed", "room-0-liv"])])
        self.confirm(self.b, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "起居室")], doors=[("d-bed", ["room-0-gbed", "room-0-liv"])])
        confirms = [e for e in self.events(self.a, limit=200)["events"] if e["kind"] == "confirm"]
        self.assertEqual([e["summary"] for e in reversed(confirms)],
                         ["确认功能格局：改 2 处房间类别、1 处门（第 1 次）", "确认功能格局：改 1 处房间类别（第 2 次）"])
        self.assertEqual(confirms[0]["username"], nb)
        # 重新检查
        self.assertEqual(self.b.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "套内"}}).status_code, 200)
        rc = next(e for e in self.events(self.a, limit=200)["events"] if e["kind"] == "recheck")
        self.assertTrue(rc["summary"].startswith("重新检查：") and "（第 3 版）" in rc["summary"], rc["summary"])
        # 核对口径：给出 / 改措辞 / 暂停 / 恢复 / 单处排除 / 取消排除 / 撤销
        r = self.a.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        rid = r.json()["rule"]["rule_id"]
        self.assertEqual(self.b.patch(f"/api/drawing/check-rules/{rid}", json={"text": "本层的设备间"}).status_code, 200)
        self.assertEqual(self.b.patch(f"/api/drawing/check-rules/{rid}", json={"status": "paused"}).status_code, 200)
        self.assertEqual(self.b.patch(f"/api/drawing/check-rules/{rid}", json={"status": "active"}).status_code, 200)
        self.assertEqual(self.b.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": self.tA, "object_id": "room-0-same"}).status_code, 200)
        self.assertEqual(self.b.post(f"/api/drawing/check-rules/{rid}/unexclude", json={"task_id": self.tA, "object_id": "room-0-same"}).status_code, 200)
        self.assertEqual(self.a.delete(f"/api/drawing/check-rules/{rid}").status_code, 200)
        by_kind = {}
        for e in self.events(self.a, limit=200)["events"]:
            by_kind.setdefault(e["kind"], e)
        create = by_kind["rule_create"]
        self.assertRegex(create["summary"], r"^给出核对口径：标注「.+」的房间是设备/管井（本项目）$")
        self.assertEqual((create["target"]["rule_id"], create["username"]), (rid, na))
        self.assertTrue(by_kind["rule_edit"]["summary"].startswith("改核对口径措辞：") and "本层的设备间" in by_kind["rule_edit"]["summary"])
        self.assertTrue(by_kind["rule_pause"]["summary"].startswith("暂停核对口径："))
        self.assertTrue(by_kind["rule_resume"]["summary"].startswith("恢复核对口径："))
        self.assertTrue(by_kind["rule_exclude"]["summary"].startswith("单处排除核对口径："))
        self.assertTrue(by_kind["rule_unexclude"]["summary"].startswith("取消单处排除核对口径："))
        self.assertTrue(by_kind["rule_delete"]["summary"].startswith("撤销核对口径："))
        self.assertEqual(by_kind["rule_pause"]["username"], nb)
        # 项目信息：只写变了的字段
        self.assertEqual(self.b.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 79.5, "层数": 20}}).status_code, 200)
        self.assertEqual(self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 79.8, "层数": 20}}).status_code, 200)
        infos = [e["summary"] for e in self.events(self.a, limit=200)["events"] if e["kind"] == "project_info"]
        self.assertEqual(infos, ["项目信息：建筑高度 79.5 m → 79.8 m", "项目信息：建筑高度 79.5 m；层数 20"])
        self.assertEqual(self.a.patch(f"/api/projects/{self.pid}", json={"info": {"建筑高度": 79.8, "层数": 20}}).status_code, 200)       # 没变的不记
        self.assertEqual(len([e for e in self.events(self.a, limit=200)["events"] if e["kind"] == "project_info"]), 2)
        # 项目记忆
        m = self.b.post(f"/api/projects/{self.pid}/memories", json={"category": "项目事实", "text": "外墙采用幕墙体系"}).json()
        self.assertEqual(self.a.patch(f"/api/memories/{m['id']}", json={"text": "外墙采用单元式幕墙"}).status_code, 200)
        self.assertEqual(self.a.delete(f"/api/memories/{m['id']}").status_code, 200)
        mem = [e["summary"] for e in reversed(self.events(self.a, limit=200)["events"]) if e["kind"].startswith("memory_")]
        self.assertEqual(mem, ["添加项目记忆：外墙采用幕墙体系", "编辑项目记忆：外墙采用单元式幕墙", "忘记项目记忆：外墙采用单元式幕墙"])
        # 上传新版、删除图纸窗口、成员移除 / 退出
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _analysis_multi())):
            r = self.b.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("a2.dwg", _dwg(b"a2"))})
            self.assertEqual(_wait(self.b, r.json()["task_id"])["status"], "done")
        rev = next(e for e in self.events(self.a, limit=200)["events"] if e["kind"] == "drawing_revise")
        self.assertEqual((rev["summary"], rev["username"], rev["target"]["revision"]), ("上传《a2.dwg》第 2 版", nb, 2))
        tB, sidB = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)
        self.assertEqual(self.b.delete(f"/api/session/{sidB}").status_code, 200)
        dl = next(e for e in self.events(self.a, limit=200)["events"] if e["kind"] == "drawing_delete")
        self.assertEqual((dl["summary"], dl["target"]["series_id"], dl["target"]["session_id"]), ("删除图纸窗口《b1.dwg》", tB, None))   # 窗口已删，session_id 为 null
        self.assertEqual(self.a.delete(f"/api/projects/{self.pid}/members/{self.uid['e']}").status_code, 200)
        self.assertEqual(self.b.post(f"/api/projects/{self.pid}/leave").status_code, 200)
        tail = [e for e in self.events(self.a, limit=200)["events"] if e["kind"] in ("member_remove", "member_leave")]
        self.assertEqual({e["kind"]: e["summary"] for e in tail},
                         {"member_remove": f"{self.name['e']} 被 {na} 移出项目", "member_leave": f"{nb} 退出项目"})

    def test_filter_paging_access_and_isolation(self):
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井")])
        tB, _ = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)
        self.confirm(self.b, tB, [("room-o-same", "设备/管井")])
        all_ev = self.events(self.a, limit=200)["events"]
        self.assertEqual([e["id"] for e in all_ev], sorted((e["id"] for e in all_ev), reverse=True))        # 时间倒序
        self.assertEqual(self.events(self.b, limit=200)["events"], all_ev)                                 # 成员看到同样的内容
        # 筛选
        only_b = self.events(self.a, uid=self.uid["b"])["events"]
        self.assertTrue(only_b and all(e["uid"] == self.uid["b"] for e in only_b))
        self.assertEqual({e["uid"] for e in all_ev} >= {self.uid["a"], self.uid["b"]}, True)
        ser = self.events(self.a, series_id=tB)["events"]
        self.assertTrue(ser and all(e["target"].get("series_id") == tB for e in ser))
        self.assertEqual({e["kind"] for e in ser}, {"drawing_upload", "confirm_skip", "confirm"})
        self.assertEqual(self.events(self.a, uid=self.uid["a"], series_id=tB)["events"], [])
        # 翻页：limit=2 → next_before；用它取下一页，合起来与全量一致
        got, before = [], None
        for _ in range(40):
            page = self.events(self.a, limit=2, **({"before": before} if before else {}))
            got += page["events"]
            before = page["next_before"]
            if before is None:
                break
        self.assertEqual([e["id"] for e in got], [e["id"] for e in all_ev])
        self.assertEqual(len(self.events(self.a)["events"]), min(50, len(all_ev)))                         # 默认 50 条
        # 非成员 404（包括不存在的项目、没有加入的 C）
        self.assertEqual(self.events(self.c, expect=404)["code"], "project_not_found")
        self.assertEqual(self.events(self.a, pid="no-such-project", expect=404)["code"], "project_not_found")
        # 不记对话与评论内容、不记规范检索窗口里的任何事
        n = len(self.events(self.a, limit=200)["events"])
        qa = self.qa_window("a", self.pid)
        with mock.patch.object(glm, "chat", return_value=({"content": "好的。"}, {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            self.assertEqual(self.a.post("/api/chat", json={"session_id": self.sidA, "message": "评论一句", "anchor": {"x": 1.0, "y": 1.0, "kind": "point"}}).status_code, 200)
            self.assertEqual(self.a.post("/api/chat", json={"session_id": qa, "message": "规范问题"}).status_code, 200)
        self.assertEqual(len(self.events(self.a, limit=200)["events"]), n)
        self.assertNotIn("评论一句", json.dumps(self.events(self.a, limit=200), ensure_ascii=False))
        # 成员退出后记录保留，用户名照常显示
        self.assertEqual(self.b.post(f"/api/projects/{self.pid}/leave").status_code, 200)
        left = self.events(self.a, uid=self.uid["b"], limit=200)["events"]
        self.assertTrue(left and all(e["username"] == self.name["b"] for e in left))
        self.assertEqual(self.events(self.b, expect=404)["code"], "project_not_found")

    def test_single_member_project_also_records_and_delete_clears(self):
        pid2 = self.a.post("/api/projects", json={"name": "单人记录"}).json()["id"]
        t2, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s9", pid2)
        self.confirm(self.a, t2, [("room-0-gbed", "卧室")])
        ev = self.events(self.a, pid=pid2, limit=200)["events"]
        self.assertEqual([e["kind"] for e in reversed(ev)], ["drawing_upload", "confirm_skip", "confirm"])
        with store._lock, store._conn() as c:
            self.assertGreater(c.execute("SELECT COUNT(*) FROM project_events WHERE project_id=?", (pid2,)).fetchone()[0], 0)
        self.assertEqual(self.a.delete(f"/api/projects/{pid2}").status_code, 200)
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM project_events WHERE project_id=?", (pid2,)).fetchone()[0], 0)
        self.assertEqual(self.events(self.a, pid=pid2, expect=404)["code"], "project_not_found")
        # 不在项目里的图纸什么也不记
        with store._lock, store._conn() as c:
            n = c.execute("SELECT COUNT(*) FROM project_events").fetchone()[0]
        t3, _ = self.upload(self.e, lambda _: _analysis_multi(), b"s8")
        self.confirm(self.e, t3, [("room-0-gbed", "卧室")])
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM project_events").fetchone()[0], n)

    def test_not_available_in_local_mode_and_record_failure_is_harmless(self):
        with mock.patch.object(mode, "is_local", return_value=True), \
                mock.patch.object(auth, "get_invite", return_value={"code": "LOCAL", "uid": "LOCAL", "disabled": 0}):
            lc = TestClient(app, client=("127.0.0.1", 12345))
            r = lc.get("/api/projects/x/events")
            self.assertEqual((r.status_code, r.json()["code"]), (404, "not_available"))
            events.record(self.pid, "LOCAL", "confirm", "不会写入")           # 本地模式不记
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM project_events WHERE summary='不会写入'").fetchone()[0], 0)
        # 写记录出错不影响业务
        with mock.patch.object(events, "_insert", side_effect=RuntimeError("boom")):
            self.assertEqual(self.confirm(self.a, self.tA, [("room-0-src", "设备/管井")]).status_code, 200)


# ======================================================================
# 额度
# ======================================================================
class TestQuotaByActor(CollabBase):
    def test_upload_counts_uploader_chat_counts_speaker_rechecks_do_not_count(self):
        ua, ub = self.uid["a"], self.uid["b"]
        self.assertEqual((drawing_api.used_today(ua), drawing_api.used_today(ub)), (1, 0))           # A 上传了一份
        tB, _ = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)
        self.assertEqual((drawing_api.used_today(ua), drawing_api.used_today(ub)), (1, 1))           # 成员上传计上传人
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT code FROM drawing_tasks WHERE task_id=?", (tB,)).fetchone()[0], ub)
        # 上传新版：任务记在上传人名下；复查不预占、不计所有者的额度
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _analysis_multi())):
            r = self.b.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("a2.dwg", _dwg(b"a2"))})
            self.assertEqual(_wait(self.b, r.json()["task_id"])["status"], "done")
        with store._lock, store._conn() as c:
            self.assertEqual(c.execute("SELECT code FROM drawing_tasks WHERE task_id=?", (r.json()["task_id"],)).fetchone()[0], ub)
        self.assertEqual(drawing_api.used_today(ua), 1)
        used_b = drawing_api.used_today(ub)
        # 重新检查、确认、口径引起的重新判定：不计额度
        self.confirm(self.b, self.tA, [("room-0-gbed", "卧室")])
        self.assertEqual(self.b.post(f"/api/drawing/check/{self.tA}/recheck", json={"premise": {"stair_type": "套内"}}).status_code, 200)
        self.assertEqual(self.b.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}).status_code, 200)
        self.assertEqual((drawing_api.used_today(ua), drawing_api.used_today(ub)), (1, used_b))
        # 问答计发言人（共享窗口里 B 提问扣 B 的额度）
        used_chat = (auth.used_today(ua), auth.used_today(ub))
        with mock.patch.object(glm, "chat", return_value=({"content": "好的。"}, {"total_tokens": 5}, 1)), \
                mock.patch.object(project, "extract", return_value=({}, None)):
            self.assertEqual(self.b.post("/api/chat", json={"session_id": self.sidA, "message": "乙问一句"}).status_code, 200)
        self.assertEqual((auth.used_today(ua), auth.used_today(ub)), (used_chat[0], used_chat[1] + 1))
        # B 的额度用完不影响 A
        with mock.patch.dict("os.environ", {"DRAWING_DAILY_LIMIT": "1"}):
            r = self.b.post("/api/drawing/check", data={"project_id": self.pid, "plan_ai": "0"}, files={"file": ("z.dwg", _dwg(b"zz"))})
            self.assertEqual((r.status_code, r.json()["code"]), (429, "drawing_daily_limit"))
            self.assertEqual(drawing_api.quota(ua)["used_today"], 1)
