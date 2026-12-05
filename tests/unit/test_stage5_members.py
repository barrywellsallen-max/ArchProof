# -*- coding: utf-8 -*-
"""阶段 5 任务 ①单元测试：项目成员与权限、越权矩阵、共享图纸窗口、核对口径跨成员、调度上下文、退出与移除、登录与注册分开、
单成员 / 不在项目里的逐字节不变。全部使用临时库与替身，不调用任何真实模型。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import tests.unit  # noqa: F401
from agent import admin, auth, check_rules, core, drawing_api, glm, members, memory, mode, personal_api, project, store
from agent.app import app
from tests.unit import stage5_scenario
from tests.unit.test_stage4_check_rules import _analysis_multi, _analysis_other_drawing, _dwg, _fake_child_for, _wait

GOLDEN = Path(__file__).with_name("stage5_single_member_golden.json")
PW = "valid-pass-123"


def _register(username):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    assert c.post("/api/auth/secq", json={"question": "设计院名称？", "answer": "华东院"}).status_code == 200
    return c, r.json()["uid"]


class Stage5Base(unittest.TestCase):
    """四个账号：A（所有者）、B（成员）、C（非成员）、D（先加入、后被移除的成员）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for p in (
            mock.patch.object(store, "DB_PATH", root / "stage5_members.db"),
            mock.patch.dict(os.environ, {"DRAWING_UPLOAD_DIR": str(root / "uploads"), "PERSONAL_LIB_DIR": str(root / "plib"),
                                         "DRAWING_PLAN_AI": "0", "DRAWING_EXPLAIN_AI": "0"}),
            mock.patch.object(core, "PREFETCH", False),
        ):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        admin.init()
        drawing_api.init()
        personal_api.init()
        auth.login_limiter._fails.clear()
        auth.register_limiter.clear()
        self.cl, self.uid, self.name = {}, {}, {}
        for k in "abcde":
            self.name[k] = f"s5_user_{k}"
            self.cl[k], self.uid[k] = _register(self.name[k])
        self.a, self.b, self.c, self.d, self.e = (self.cl[k] for k in "abcde")

    # ---- 辅助
    def upload(self, client, factory, tag, project_id=None):
        data = {"stair_type": "公共", "project": "新建", "urban": "是", "building_type": "住宅", "plan_ai": "0"}
        if project_id:
            data["project_id"] = project_id
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = client.post("/api/drawing/check", data=data, files={"file": (f"{tag.decode()}.dwg", _dwg(tag))})
            self.assertEqual(r.status_code, 200, r.text)
            j = r.json()
            _wait(client, j["task_id"])
        client.post(f"/api/drawing/check/{j['task_id']}/confirm/skip")
        return j["task_id"], j.get("session_id")

    def add_member(self, owner, key):
        r = owner.post(f"/api/projects/{self.pid}/members", json={"username": self.name[key]})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def qa_window(self, key, pid):
        sid = store.new_session_id()
        store.get_session(sid, owner=self.uid[key], project_id=pid, kind="qa")
        store.add_turn(sid, {"user_message": "规范问题", "rewritten": "", "route": "", "answer_mode": "FULL", "answer": "回答", "tools": [],
                             "citations": [], "stages": {}, "tokens": 0, "project": {}, "result": {}, "invite_code": self.uid[key]})
        return sid

    def build_project(self):
        """A 建项目 P 并加入 B、D；A、B、D 各在 P 里上传一份图纸并各有一个规范检索窗口；最后移除 D。"""
        self.pid = self.a.post("/api/projects", json={"name": "协作项目", "info": {"建筑类型": "住宅"}}).json()["id"]
        self.add_member(self.a, "b")
        self.add_member(self.a, "d")
        self.tA, self.sidA = self.upload(self.a, lambda _: _analysis_multi(), b"a1", self.pid)
        self.tB, self.sidB = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)
        self.tD, self.sidD = self.upload(self.d, lambda _: _analysis_other_drawing(), b"d1", self.pid)
        self.qaA, self.qaB, self.qaD = (self.qa_window(k, self.pid) for k in "abd")
        r = self.a.delete(f"/api/projects/{self.pid}/members/{self.uid['d']}")
        self.assertEqual(r.status_code, 200, r.text)


class TestMembersApi(Stage5Base):
    def test_add_list_remove_leave_and_errors(self):
        self.pid = self.a.post("/api/projects", json={"name": "成员接口"}).json()["id"]
        # 单成员项目：详情与侧栏没有 shared / role / member_count
        det = self.a.get(f"/api/projects/{self.pid}").json()
        self.assertFalse({"shared", "role", "member_count"} & set(det))
        sb = self.a.get("/api/sidebar").json()["projects"][0]
        self.assertFalse({"shared", "role", "member_count"} & set(sb))
        # 用户名不存在 / 账号已停用 → 404 user_not_found
        r = self.a.post(f"/api/projects/{self.pid}/members", json={"username": "no_such_user"})
        self.assertEqual((r.status_code, r.json()["code"], r.json()["detail"]), (404, "user_not_found", "没有这个用户"))
        auth.set_disabled(self.uid["e"], True)
        r = self.a.post(f"/api/projects/{self.pid}/members", json={"username": self.name["e"]})
        self.assertEqual((r.status_code, r.json()["code"]), (404, "user_not_found"))
        auth.set_disabled(self.uid["e"], False)
        # 加入
        m = self.add_member(self.a, "b")["member"]
        self.assertEqual((m["uid"], m["username"], m["role"], m["added_by"]), (self.uid["b"], self.name["b"], "member", self.name["a"]))
        # 已是成员 / 自己（所有者）→ 409 already_member
        for who in ("b", "a"):
            r = self.a.post(f"/api/projects/{self.pid}/members", json={"username": self.name[who]})
            self.assertEqual((r.status_code, r.json()["code"]), (409, "already_member"), who)
        # 列表：成员也能看，所有者在前
        for cl in (self.a, self.b):
            items = cl.get(f"/api/projects/{self.pid}/members").json()["members"]
            self.assertEqual([(x["uid"], x["role"]) for x in items], [(self.uid["a"], "owner"), (self.uid["b"], "member")])
            self.assertEqual(set(items[1]), {"uid", "username", "role", "added_by", "created_at"})
        # 有其他成员后：侧栏与详情多 shared / role / member_count；成员的侧栏也有这个项目
        self.assertEqual({k: self.a.get(f"/api/projects/{self.pid}").json()[k] for k in ("shared", "role", "member_count")},
                         {"shared": True, "role": "owner", "member_count": 2})
        sb_b = self.b.get("/api/sidebar").json()["projects"]
        self.assertEqual([(p["id"], p["shared"], p["role"], p["member_count"]) for p in sb_b], [(self.pid, True, "member", 2)])
        self.assertEqual(self.c.get("/api/sidebar").json()["projects"], [])
        # 成员做所有者的事 → 403 owner_only；非成员 → 404
        for call in (lambda c: c.post(f"/api/projects/{self.pid}/members", json={"username": self.name["e"]}),
                     lambda c: c.delete(f"/api/projects/{self.pid}/members/{self.uid['b']}")):
            r = call(self.b)
            self.assertEqual((r.status_code, r.json()["code"]), (403, "owner_only"))
            self.assertEqual(call(self.c).status_code, 404)
        # 不能移除自己；所有者不能退出
        r = self.a.delete(f"/api/projects/{self.pid}/members/{self.uid['a']}")
        self.assertEqual(r.status_code, 400)
        r = self.a.post(f"/api/projects/{self.pid}/leave")
        self.assertEqual((r.status_code, r.json()["code"]), (400, "owner_cannot_leave"))
        # 移除不是成员的人 → 404
        self.assertEqual(self.a.delete(f"/api/projects/{self.pid}/members/{self.uid['c']}").status_code, 404)
        # 成员退出后立即失去访问；单成员项目恢复原返回体
        self.assertEqual(self.b.post(f"/api/projects/{self.pid}/leave").status_code, 200)
        self.assertEqual(self.b.get(f"/api/projects/{self.pid}").status_code, 404)
        self.assertEqual(self.b.post(f"/api/projects/{self.pid}/leave").status_code, 404)
        self.assertFalse({"shared", "role", "member_count"} & set(self.a.get(f"/api/projects/{self.pid}").json()))
        # 退出后可再被加入
        self.add_member(self.a, "b")
        self.assertEqual(self.b.get(f"/api/projects/{self.pid}").status_code, 200)

    def test_member_limit_10_including_owner(self):
        self.pid = self.a.post("/api/projects", json={"name": "人数上限"}).json()["id"]
        for i in range(9):
            auth.create_user(f"lim_user_{i}", PW, secq="问", secq_answer="答")
            r = self.a.post(f"/api/projects/{self.pid}/members", json={"username": f"lim_user_{i}"})
            self.assertEqual(r.status_code, 200, (i, r.text))
        r = self.a.post(f"/api/projects/{self.pid}/members", json={"username": self.name["b"]})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "member_limit"))

    def test_not_available_in_local_mode(self):
        with mock.patch.object(mode, "is_local", return_value=True), \
                mock.patch.object(auth, "get_invite", return_value={"code": "LOCAL", "uid": "LOCAL", "disabled": 0}):
            lc = TestClient(app, client=("127.0.0.1", 12345))
            for call in (lambda: lc.get("/api/projects/x/members"), lambda: lc.post("/api/projects/x/members", json={"username": "a"}),
                         lambda: lc.delete("/api/projects/x/members/u"), lambda: lc.post("/api/projects/x/leave")):
                r = call()
                self.assertEqual((r.status_code, r.json()["code"]), (404, "not_available"))


class TestAccessMatrix(Stage5Base):
    """越权矩阵（方案第 9.1 节）：A 所有者、B 成员、C 非成员、D 被移除的成员；"=A" 表示与 A 相同且不是 404。"""

    def rows(self):
        P, tA, tB, tD = self.pid, self.tA, self.tB, self.tD
        ub = self.uid["b"]
        return [
            # (名称, 方法, 路径, 请求体或 callable(who), (A, B, C, D) 期望)
            ("项目详情", "get", f"/api/projects/{P}", None, (200, 200, 404, 404)),
            ("改项目信息", "patch", f"/api/projects/{P}", {"info": {"建筑类型": "住宅", "层数": 12}}, (200, 200, 404, 404)),
            ("改项目名称", "patch", f"/api/projects/{P}", {"name": "协作项目改名"}, (200, 403, 404, 404)),
            ("改项目说明", "patch", f"/api/projects/{P}", {"description": "说明"}, (200, 403, 404, 404)),
            ("成员列表", "get", f"/api/projects/{P}/members", None, (200, 200, 404, 404)),
            ("添加成员（已是成员）", "post", f"/api/projects/{P}/members", {"username": self.name["b"]}, (409, 403, 404, 404)),
            ("移除成员", "delete", f"/api/projects/{P}/members/{ub}", None, (None, 403, 404, 404)),
            ("退出项目", "post", f"/api/projects/{P}/leave", None, (400, None, 404, 404)),
            ("删除项目", "delete", f"/api/projects/{P}", None, (None, 403, 404, 404)),
            ("项目核对口径列表", "get", f"/api/projects/{P}/check-rules", None, (200, 200, 404, 404)),
            ("项目记忆列表", "get", f"/api/projects/{P}/memories", None, (200, 200, 404, 404)),
            ("项目记忆添加", "post", f"/api/projects/{P}/memories", lambda w: {"category": "项目事实", "text": f"{w}写入的项目记忆内容"}, (200, 200, 404, 404)),
            ("项目记忆导出", "get", f"/api/projects/{P}/memories/export", None, (200, 200, 404, 404)),
            # 图纸窗口（共享）
            ("A 的图纸窗口：对话", "get", f"/api/session/{self.sidA}/turns", None, (200, 200, 404, 404)),
            ("A 的图纸窗口：评论串", "get", f"/api/session/{self.sidA}/comments", None, (200, 200, 404, 404)),
            ("A 的图纸窗口：项目信息", "get", f"/api/session/{self.sidA}/project", None, (200, 200, 404, 404)),
            ("A 的图纸窗口：关联图纸", "get", f"/api/session/{self.sidA}/drawing", None, (200, 200, 404, 404)),
            ("B 的图纸窗口：对话", "get", f"/api/session/{self.sidB}/turns", None, (200, 200, 404, 404)),
            ("D（已移除）上传的图纸窗口：对话", "get", f"/api/session/{self.sidD}/turns", None, (200, 200, 404, 404)),
            ("A 的图纸窗口：解决确认（只认本人）", "post", f"/api/session/{self.sidA}/resolution", {"value": "resolved"}, (409, 404, 404, 404)),
            # 规范检索窗口（仍归个人）
            ("A 的规范检索窗口", "get", f"/api/session/{self.qaA}/turns", None, (200, 404, 404, 404)),
            ("B 的规范检索窗口", "get", f"/api/session/{self.qaB}/turns", None, (404, 200, 404, 404)),
            ("D 的规范检索窗口（已移出项目，仍归 D）", "get", f"/api/session/{self.qaD}/turns", None, (403, 403, 403, 200)),
            # 图纸任务与图上资源
            ("A 的图纸任务详情", "get", f"/api/drawing/check/{tA}", None, (200, 200, 404, 404)),
            ("B 的图纸任务详情", "get", f"/api/drawing/check/{tB}", None, (200, 200, 404, 404)),
            ("D（已移除）上传的图纸任务详情", "get", f"/api/drawing/check/{tD}", None, (200, 200, 404, 404)),
            ("图纸所在窗口", "get", f"/api/drawing/window/{tA}", None, (200, 200, 404, 404)),
            ("功能格局 layout", "get", f"/api/drawing/check/{tA}/layout", None, (200, 200, 404, 404)),
            ("整套图画布 canvas", "get", f"/api/drawing/check/{tA}/canvas", None, (200, 200, 404, 404)),
            ("墙线 walls", "get", f"/api/drawing/check/{tA}/walls?view_id=view-0", None, (200, 200, 404, 404)),
            ("审图批注 annotations", "get", f"/api/drawing/check/{tA}/annotations", None, (200, 200, 404, 404)),
            ("导出文件", "get", f"/api/drawing/check/{tA}/export/annotations.dxf", None, ("=A", "=A", 404, 404)),
            ("逐条反馈", "post", f"/api/drawing/check/{tA}/items/room-0-src/feedback", {"rule_id": "R1", "value": "resolved"}, ("=A?", "=A?", 404, 404)),
            ("重新检查", "post", f"/api/drawing/check/{tA}/recheck", {}, ("=A", "=A", 404, 404)),
            ("跳过确认", "post", f"/api/drawing/check/{tA}/confirm/skip", None, (200, 200, 404, 404)),
            ("提交确认", "post", f"/api/drawing/check/{tA}/confirm", {"rooms": [], "doors": []}, ("=A", "=A", 404, 404)),
            ("核对口径任务列表", "get", f"/api/drawing/check/{tA}/check-rules", None, (200, 200, 404, 404)),
            ("核对口径预览", "post", f"/api/drawing/check/{tA}/check-rules/preview", {"object_id": "room-0-src", "category": "设备/管井", "scope": "project"}, (200, 200, 404, 404)),
        ]

    def call(self, who, method, path, body):
        cl = self.cl[who]
        if callable(body):
            body = body(who)
        kw = {"json": body} if body is not None else {}
        return getattr(cl, method)(path, **kw)

    def test_matrix(self):
        self.build_project()
        table = []
        for name, method, path, body, exp in self.rows():
            got, a_status = [], None
            for who, e in zip("abcd", exp):
                if e is None:
                    got.append(None)
                    continue
                r = self.call(who, method, path, body)
                if who == "a":
                    a_status = r.status_code
                want = a_status if e in ("=A", "=A?") else e
                if e == "=A":
                    self.assertNotEqual(a_status, 404, f"{name}: A 自己的东西不应是 404")
                if e in (404,) and exp[0] == "=A?":
                    self.assertEqual(r.json().get("code"), "task_not_found", name)      # 与"任务不存在"同一返回，不泄露任务的存在
                self.assertEqual(r.status_code, want, f"{name} · {who.upper()}：{r.text[:200]}")
                got.append(r.status_code)
            table.append((name, got))
        # 被表驱动测试覆盖的行数（PR 描述附这张表）
        self.assertGreaterEqual(len(table), 35)

    def test_matrix_core_credentials_mutations(self):
        """矩阵里会改变状态的几项（核对口径给出 / 改措辞 / 暂停 / 排除 / 撤销、记忆改与忘记、窗口删除）。"""
        self.build_project()
        # A 给口径
        r = self.a.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()["rule"]["rule_id"]
        # 创建口径：C、D → 404
        for cl in (self.c, self.d):
            self.assertEqual(cl.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井"}).status_code, 404)
        paths = {
            "places": ("get", f"/api/drawing/check-rules/{rid}/places", None),
            "text": ("patch", f"/api/drawing/check-rules/{rid}", {"text": "改措辞"}),
            "pause": ("patch", f"/api/drawing/check-rules/{rid}", {"status": "paused"}),
            "resume": ("patch", f"/api/drawing/check-rules/{rid}", {"status": "active"}),
            "exclude": ("post", f"/api/drawing/check-rules/{rid}/exclude", {"task_id": self.tB, "object_id": "room-o-same"}),
            "unexclude": ("post", f"/api/drawing/check-rules/{rid}/unexclude", {"task_id": self.tB, "object_id": "room-o-same"}),
        }
        for name, (method, path, body) in paths.items():
            for who, want in (("a", 200), ("b", 200), ("c", 404), ("d", 404)):
                kw = {"json": body} if body is not None else {}
                r = getattr(self.cl[who], method)(path, **kw)
                self.assertEqual(r.status_code, want, f"{name} · {who}：{r.text[:200]}")
        # 撤销：非成员 404、成员（不是给出人）403 owner_only
        self.assertEqual(self.c.delete(f"/api/drawing/check-rules/{rid}").status_code, 404)
        self.assertEqual(self.d.delete(f"/api/drawing/check-rules/{rid}").status_code, 404)
        r = self.b.delete(f"/api/drawing/check-rules/{rid}")
        self.assertEqual((r.status_code, r.json()["code"]), (403, "owner_only"))
        # 项目记忆：A 写入、B 改 / 忘记（成员都能），C、D → 404
        m = self.a.post(f"/api/projects/{self.pid}/memories", json={"category": "项目事实", "text": "外墙采用幕墙体系的项目记忆"}).json()
        for who in ("c", "d"):
            self.assertEqual(self.cl[who].patch(f"/api/memories/{m['id']}", json={"text": "外墙采用单元式幕墙体系"}).status_code, 404)
            self.assertEqual(self.cl[who].delete(f"/api/memories/{m['id']}").status_code, 404)
        self.assertEqual(self.b.patch(f"/api/memories/{m['id']}", json={"text": "外墙采用单元式幕墙体系"}).status_code, 200)
        self.assertEqual(self.b.delete(f"/api/memories/{m['id']}").status_code, 200)
        # 窗口记忆仍只归本人：B 读 A 的窗口记忆 404
        self.assertEqual(self.b.get(f"/api/session/{self.sidA}/memories").status_code, 404)
        # 删除图纸窗口：成员（不是所有者、不是第 1 版上传人）403；C、D 404；上传人 B 可删自己的；所有者可删别人上传的
        r = self.b.delete(f"/api/session/{self.sidA}")
        self.assertEqual((r.status_code, r.json()["code"]), (403, "owner_only"))
        self.assertEqual(self.c.delete(f"/api/session/{self.sidA}").status_code, 404)
        self.assertEqual(self.d.delete(f"/api/session/{self.sidA}").status_code, 404)
        self.assertEqual(self.a.delete(f"/api/session/{self.sidB}").status_code, 200)       # 所有者删成员上传的
        self.assertEqual(self.a.get(f"/api/session/{self.sidB}/turns").status_code, 404)
        # 删除项目：成员 403、非成员 404、所有者 200（含成员上传的图纸窗口与记忆、口径一起删除）
        self.assertEqual(self.b.delete(f"/api/projects/{self.pid}").status_code, 403)
        self.assertEqual(self.c.delete(f"/api/projects/{self.pid}").status_code, 404)
        r = self.a.delete(f"/api/projects/{self.pid}")
        self.assertEqual(r.status_code, 200, r.text)
        with store._lock, store._conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM check_rules WHERE project_id=?", (self.pid,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM memories WHERE project_id=?", (self.pid,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions WHERE project_id=? AND COALESCE(deleted,0)=0", (self.pid,)).fetchone()[0], 0)
        self.assertEqual(self.b.get(f"/api/drawing/check/{self.tB}").json()["status"], "expired")   # 记录保留；文件与结果已清除
        # 窗口：D 的规范检索窗口（移出项目后）不受项目删除影响
        self.assertEqual(self.d.get(f"/api/session/{self.qaD}/turns").status_code, 200)

    def test_member_uploads_into_project_and_new_revision(self):
        self.build_project()
        # B 在 A 的项目里上传了图纸（setUp 已做）；A 能在侧栏与项目详情看到 B 上传的图纸窗口，看不到 B 的规范检索窗口
        det = self.a.get(f"/api/projects/{self.pid}").json()
        ids = {w["id"] for w in det["windows"]}
        self.assertIn(self.sidB, ids)
        self.assertNotIn(self.qaB, ids)
        self.assertEqual({d["task_id"] for d in det["drawings"]}, {self.tA, self.tB, self.tD})
        det_b = self.b.get(f"/api/projects/{self.pid}").json()
        self.assertEqual({w["id"] for w in det_b["windows"]}, {self.sidA, self.sidB, self.sidD, self.qaB} - set())
        # B 给 A 的图纸上传新版：任务记在 B 名下，仍属同一系列、同一窗口
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(lambda _: _analysis_multi())):
            r = self.b.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("a2.dwg", _dwg(b"a2"))})
            self.assertEqual(r.status_code, 200, r.text)
            new_tid = r.json()["task_id"]
            self.assertEqual(_wait(self.b, new_tid)["status"], "done")
        self.assertEqual(r.json()["series_id"], self.tA)
        with store._lock, store._conn() as conn:
            row = conn.execute("SELECT code, series_id, revision FROM drawing_tasks WHERE task_id=?", (new_tid,)).fetchone()
            self.assertEqual((row["code"], row["revision"]), (self.uid["b"], 2))
            wins = conn.execute("SELECT id FROM sessions WHERE drawing_series_id=? AND COALESCE(deleted,0)=0", (self.tA,)).fetchall()
        self.assertEqual([w["id"] for w in wins], [self.sidA])
        # 新版对 A、B 可见，C、D 404
        self.assertEqual(self.a.get(f"/api/drawing/check/{new_tid}").status_code, 200)
        self.assertEqual(self.c.get(f"/api/drawing/check/{new_tid}").status_code, 404)
        self.assertEqual(self.d.get(f"/api/drawing/check/{new_tid}").status_code, 404)
        self.assertEqual(self.c.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("x.dwg", _dwg(b"x1"))}).status_code, 404)
        self.assertEqual(self.d.post(f"/api/drawing/check/{self.tA}/revise", files={"file": ("x.dwg", _dwg(b"x2"))}).status_code, 404)
        # 任务列表：A 看到 B 上传的任务，C 看不到
        self.assertIn(new_tid, {t["task_id"] for t in self.a.get("/api/drawing/tasks").json()["tasks"]})
        self.assertNotIn(new_tid, {t["task_id"] for t in self.c.get("/api/drawing/tasks").json()["tasks"]})
        # C、D 不能往别人的项目里上传
        for cl in (self.c, self.d):
            r = cl.post("/api/drawing/check", data={"project_id": self.pid, "plan_ai": "0"}, files={"file": ("z.dwg", _dwg(b"zz"))})
            self.assertEqual(r.status_code, 404)

    def test_sidebar_and_sessions_lists(self):
        self.build_project()
        ids = lambda cl: {p["id"] for p in cl.get("/api/sidebar").json()["projects"]}      # noqa: E731
        self.assertEqual((ids(self.a), ids(self.b), ids(self.c), ids(self.d)), ({self.pid}, {self.pid}, set(), set()))
        # D 被移除后：自己上传的图纸窗口不再出现在历史列表，规范检索窗口移出项目、出现在"未放入项目"里（有对话才显示，这里补一轮）
        self.assertNotIn(self.sidD, {s["id"] for s in self.d.get("/api/sessions").json()["sessions"]} | {w["id"] for w in self.d.get("/api/sidebar").json()["windows"]})
        self.assertNotIn(self.sidD, {w["id"] for p in self.d.get("/api/sidebar").json()["projects"] for w in p["windows"]})
        # 项目里 A 看不到 B 的规范检索窗口：构造一轮后 sidebar 里的窗口 ids 不含
        win_a = {w["id"] for p in self.a.get("/api/sidebar").json()["projects"] for w in p["windows"]}
        self.assertIn(self.sidA, win_a)
        self.assertIn(self.sidB, win_a)
        self.assertNotIn(self.qaB, win_a)


class TestCheckRulesAcrossMembers(Stage5Base):
    def test_rule_applies_across_members_but_not_across_projects(self):
        self.build_project()
        # C 另建项目，上传一份同类图纸
        pc = self.c.post("/api/projects", json={"name": "C 的项目"}).json()["id"]
        tC, _ = self.upload(self.c, lambda _: _analysis_other_drawing(), b"c1", pc)
        r = self.a.post(f"/api/drawing/check/{self.tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()["rule"]["rule_id"]
        affected = {x["task_id"] for x in r.json()["affected_tasks"]}
        self.assertIn(self.tB, affected)                    # A 给的口径套到 B 上传的图纸
        self.assertNotIn(tC, affected)
        pb = self.b.get(f"/api/drawing/check/{self.tB}").json()
        self.assertEqual(pb["result"]["check_rules"]["applied_count"], 1)
        self.assertNotIn("check_rules", self.c.get(f"/api/drawing/check/{tC}").json()["result"])      # 不在同一项目的 C 不受影响
        # 口径记录保留给出人 A；项目口径列表 A、B 都能看
        with store._lock, store._conn() as conn:
            self.assertEqual(conn.execute("SELECT code FROM check_rules WHERE rule_id=?", (rid,)).fetchone()["code"], self.uid["a"])
        self.assertEqual(self.b.get(f"/api/projects/{self.pid}/check-rules").json()["total"], 1)
        # B 不能撤销 A 的口径（403），能单处排除；A 可以取消排除；排除后 B 的图纸恢复原判定（口径不再套用到该房间）
        r = self.b.delete(f"/api/drawing/check-rules/{rid}")
        self.assertEqual((r.status_code, r.json()["code"]), (403, "owner_only"))
        r = self.b.post(f"/api/drawing/check-rules/{rid}/exclude", json={"task_id": self.tB, "object_id": "room-o-same"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.b.get(f"/api/drawing/check/{self.tB}").json()["result"]["check_rules"]["applied_count"], 0)
        self.assertEqual(self.a.post(f"/api/drawing/check-rules/{rid}/unexclude", json={"task_id": self.tB, "object_id": "room-o-same"}).status_code, 200)
        self.assertEqual(self.b.get(f"/api/drawing/check/{self.tB}").json()["result"]["check_rules"]["applied_count"], 1)
        # B 给的口径：给出人 B 与所有者 A 都能撤销；其他成员（D 已移除）404
        r = self.b.post(f"/api/drawing/check/{self.tB}/check-rules", json={"object_id": "room-o-same", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        rid_b = r.json()["rule"]["rule_id"]
        self.assertEqual(self.d.delete(f"/api/drawing/check-rules/{rid_b}").status_code, 404)
        self.assertEqual(self.a.delete(f"/api/drawing/check-rules/{rid_b}").status_code, 200)        # 所有者可撤销别人给的
        # B 撤销自己再给的口径
        r = self.b.post(f"/api/drawing/check/{self.tB}/check-rules", json={"object_id": "room-o-same", "category": "设备/管井", "scope": "project"})
        rid_b2 = r.json()["rule"]["rule_id"]
        self.assertEqual(self.b.delete(f"/api/drawing/check-rules/{rid_b2}").status_code, 200)
        # C 看不到 A 的口径
        self.assertEqual(self.c.get(f"/api/drawing/check-rules/{rid}/places").status_code, 404)
        # 非项目里的图纸口径：只有上传人
        tN, _ = self.upload(self.e, lambda _: _analysis_multi(), b"e1")
        r = self.e.post(f"/api/drawing/check/{tN}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井"})
        self.assertEqual(r.status_code, 200, r.text)
        rid_n = r.json()["rule"]["rule_id"]
        for cl in (self.a, self.b, self.c):
            self.assertEqual(cl.get(f"/api/drawing/check-rules/{rid_n}/places").status_code, 404)
            self.assertEqual(cl.get(f"/api/drawing/check/{tN}/check-rules").status_code, 404)

    def test_uploaded_after_rule_is_judged_by_rule_on_skip(self):
        """口径先于图纸存在：B 之后上传的图纸，在 B 跳过确认时按项目内全体成员给出的口径套用（保留 version 0）。"""
        self.pid = self.a.post("/api/projects", json={"name": "先有口径"}).json()["id"]
        self.add_member(self.a, "b")
        tA, _ = self.upload(self.a, lambda _: _analysis_multi(), b"r1", self.pid)
        r = self.a.post(f"/api/drawing/check/{tA}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project"})
        self.assertEqual(r.status_code, 200, r.text)
        tB, _ = self.upload(self.b, lambda _: _analysis_other_drawing(), b"r2", self.pid)    # upload 里已跳过确认
        res = self.b.get(f"/api/drawing/check/{tB}").json()["result"]
        self.assertEqual(res["check_rules"]["applied_count"], 1)
        self.assertEqual(res["version_kind"], "核对口径（第 1 次）")


class TestSharedWindowContext(Stage5Base):
    def setUp(self):
        super().setUp()
        self.build_project()
        self.calls = []

        def fake_glm(messages, **kw):
            if messages and messages[0].get("role") == "system" and messages[0].get("content") == memory.SYSTEM:
                return {"content": '{"items": []}'}, {"total_tokens": 1}, 1
            self.calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
            return {"content": "好的。"}, {"total_tokens": 5}, 1

        for p in (mock.patch.object(glm, "chat", side_effect=fake_glm), mock.patch.object(project, "extract", return_value=({}, None))):
            p.start()
            self.addCleanup(p.stop)

    def chat(self, cl, sid, text):
        r = cl.post("/api/chat", json={"session_id": sid, "message": text})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    @staticmethod
    def state_of(call):
        return call[1]["content"]

    def test_member_can_chat_and_context_only_has_own_turns(self):
        self.chat(self.a, self.sidA, "甲的第一句关于疏散")
        self.chat(self.a, self.sidA, "甲的第二句关于楼梯")
        a_only = self.state_of(self.calls[-1])
        self.assertIn("甲的第一句关于疏散", a_only)         # 窗口里只有本人发言：与原来一样带着本人的历史
        # B 在 A 的窗口发言：允许；调度输入里没有 A 的轮次与会话摘要
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE sessions SET summary='甲的旧摘要', summarized_turns=1 WHERE id=?", (self.sidA,))
        n_before = len(self.calls)
        out = self.chat(self.b, self.sidA, "乙的第一句关于门宽")
        self.assertEqual(out["session_id"], self.sidA)
        b_ctx = self.state_of(self.calls[n_before])
        self.assertNotIn("甲的", b_ctx)
        self.assertNotIn("较早对话的摘要", b_ctx)
        self.chat(self.b, self.sidA, "乙的第二句")
        b_ctx2 = self.state_of(self.calls[-1])
        self.assertIn("乙的第一句关于门宽", b_ctx2)
        self.assertNotIn("甲的", b_ctx2)
        # A 再发言：看不到 B 的轮次；摘要只含 A 自己的发言（压缩的是 idx 0 的 A 的轮次）时仍可用
        self.chat(self.a, self.sidA, "甲的第三句")
        a_ctx = self.state_of(self.calls[-1])
        self.assertNotIn("乙的", a_ctx)
        self.assertIn("甲的第二句关于楼梯", a_ctx)
        self.assertIn("较早对话的摘要：甲的旧摘要", a_ctx)
        # 摘要覆盖到 B 的发言之后就不再给任何人用
        with store._lock, store._conn() as conn:
            conn.execute("UPDATE sessions SET summary='混合摘要', summarized_turns=3 WHERE id=?", (self.sidA,))
        self.chat(self.a, self.sidA, "甲的第四句")
        self.assertNotIn("混合摘要", self.state_of(self.calls[-1]))
        self.chat(self.b, self.sidA, "乙的第三句")
        self.assertNotIn("混合摘要", self.state_of(self.calls[-1]))
        # 写库：发言人是 B；额度按发言人计
        with store._lock, store._conn() as conn:
            speakers = [r["invite_code"] for r in conn.execute("SELECT invite_code FROM turns WHERE session_id=? ORDER BY idx", (self.sidA,))]
        self.assertEqual(speakers, [self.uid["a"]] * 2 + [self.uid["b"]] * 2 + [self.uid["a"]] + [self.uid["a"]] + [self.uid["b"]])
        self.assertEqual(auth.used_today(self.uid["b"]), 3)
        self.assertEqual(auth.used_today(self.uid["a"]), 4)
        # 评论串与对话：A、B 都读到全部成员的轮次；C、D 404
        turns = self.a.get(f"/api/session/{self.sidA}/turns").json()["turns"]
        self.assertEqual(len(turns), 7)
        self.assertEqual(self.c.post("/api/chat", json={"session_id": self.sidA, "message": "外人"}).status_code, 404)
        self.assertEqual(self.d.post("/api/chat", json={"session_id": self.sidA, "message": "被移除的人"}).status_code, 404)

    def test_pending_confirmation_not_shared(self):
        """A 留下的待确认状态不能由 B 说一句"确认"来执行。"""
        self.chat(self.a, self.sidA, "你好")
        s = store.get_session(self.sidA)
        s["state"]["pending"] = {"type": "DRAWING_REVISE", "task_id": self.tA, "revision": 2, "turn_index": 0}
        store.save_session(s)
        self.chat(self.b, self.sidA, "确认")
        self.assertNotIn("pending", store.get_session(self.sidA)["state"])
        self.assertNotIn("drawing_revise", json.dumps(store.turns(self.sidA)[-1]["tools_json"]))

    def test_comment_reply_to_others_thread_and_feedback(self):
        anchor = {"x": 100.0, "y": 100.0, "kind": "point"}
        r = self.a.post("/api/chat", json={"session_id": self.sidA, "message": "这里有问题", "anchor": anchor})
        self.assertEqual(r.status_code, 200, r.text)
        turn_a = r.json()["turn_id"]
        r = self.b.post("/api/chat", json={"session_id": self.sidA, "message": "同意", "anchor": {"x": 0.0, "y": 0.0, "thread_id": turn_a}})
        self.assertEqual(r.status_code, 200, r.text)               # 回复别人的评论：允许
        turn_b = r.json()["turn_id"]
        threads = self.b.get(f"/api/session/{self.sidA}/comments").json()["threads"]
        self.assertEqual([[t["turn_id"] for t in th["turns"]] for th in threads], [[turn_a, turn_b]])      # 全部成员的评论与回复都在
        # 反馈：共享窗口里只能评价自己的回答
        self.assertEqual(self.b.post("/api/feedback", json={"session_id": self.sidA, "turn_id": turn_b, "rating": 1}).status_code, 200)
        self.assertEqual(self.b.post("/api/feedback", json={"session_id": self.sidA, "turn_id": turn_a, "rating": 1}).status_code, 404)
        self.assertEqual(self.c.post("/api/feedback", json={"session_id": self.sidA, "turn_id": turn_a, "rating": 1}).status_code, 404)

    def test_member_project_memory_in_dispatch_context_from_all_members(self):
        for cl, text in ((self.a, "甲写的项目记忆：外墙采用幕墙"), (self.b, "乙写的项目记忆：屋面为平屋面")):
            self.assertEqual(cl.post(f"/api/projects/{self.pid}/memories", json={"category": "项目事实", "text": text}).status_code, 200)
        self.chat(self.b, self.sidA, "说一下")
        ctx = self.state_of(self.calls[-1])
        self.assertIn("甲写的项目记忆", ctx)
        self.assertIn("乙写的项目记忆", ctx)
        with store._lock, store._conn() as conn:
            owners = {r["text"][:3]: r["owner"] for r in conn.execute("SELECT owner, text FROM memories WHERE project_id=?", (self.pid,))}
        self.assertEqual(owners, {"甲写的": self.uid["a"], "乙写的": self.uid["b"]})        # 每条保留来源账号


class TestLeaveAndRemove(Stage5Base):
    def test_after_leave_or_remove(self):
        self.pid = self.a.post("/api/projects", json={"name": "退出与移除"}).json()["id"]
        self.add_member(self.a, "b")
        self.add_member(self.a, "d")
        tB, sidB = self.upload(self.b, lambda _: _analysis_other_drawing(), b"l1", self.pid)
        tD, sidD = self.upload(self.d, lambda _: _analysis_other_drawing(), b"l2", self.pid)
        qaB, qaD = self.qa_window("b", self.pid), self.qa_window("d", self.pid)
        mem = self.b.post(f"/api/projects/{self.pid}/memories", json={"category": "项目事实", "text": "乙写入的项目记忆内容"}).json()
        rule = self.b.post(f"/api/drawing/check/{tB}/check-rules", json={"object_id": "room-o-same", "category": "设备/管井", "scope": "project"}).json()["rule"]["rule_id"]
        self.assertEqual(self.b.post(f"/api/projects/{self.pid}/leave").status_code, 200)             # B 退出
        self.assertEqual(self.a.delete(f"/api/projects/{self.pid}/members/{self.uid['d']}").status_code, 200)      # D 被移除
        for key, tid, sid, qa in (("b", tB, sidB, qaB), ("d", tD, sidD, qaD)):
            cl = self.cl[key]
            # 他上传的图纸窗口留在项目里（A 仍能访问），他自己对项目内一切 404
            self.assertEqual(self.a.get(f"/api/drawing/check/{tid}").status_code, 200)
            self.assertEqual(self.a.get(f"/api/session/{sid}/turns").status_code, 200)
            for path in (f"/api/projects/{self.pid}", f"/api/projects/{self.pid}/members", f"/api/projects/{self.pid}/memories",
                         f"/api/projects/{self.pid}/check-rules", f"/api/drawing/check/{tid}", f"/api/drawing/check/{tid}/layout",
                         f"/api/drawing/check/{tid}/canvas", f"/api/session/{sid}/turns", f"/api/session/{sid}/comments",
                         f"/api/drawing/window/{tid}", f"/api/drawing/check/{self.pid}x"):
                self.assertEqual(cl.get(path).status_code, 404, (key, path))
            self.assertEqual(cl.post(f"/api/drawing/check/{tid}/confirm/skip").status_code, 404)
            self.assertEqual(cl.delete(f"/api/session/{sid}").status_code, 404)
            self.assertEqual(cl.post("/api/chat", json={"session_id": sid, "message": "还在吗"}).status_code, 404)
            self.assertNotIn(tid, {t["task_id"] for t in cl.get("/api/drawing/tasks").json()["tasks"]})
            self.assertEqual(cl.get("/api/sidebar").json()["projects"], [])
            # 他在项目里的规范检索窗口移出项目、仍归他自己
            s = store.get_session(qa, create=False)
            self.assertIsNone(s["project_id"])
            self.assertEqual(s["invite_code"], self.uid[key])
            self.assertEqual(cl.get(f"/api/session/{qa}/turns").status_code, 200)
        # 他写入的项目记忆、给出的口径留在项目里
        self.assertEqual(self.a.get(f"/api/projects/{self.pid}/memories").json()["memories"][0]["id"], mem["id"])
        self.assertEqual([r["rule_id"] for r in self.a.get(f"/api/projects/{self.pid}/check-rules").json()["rules"]], [rule])
        # 他不能再改项目里的记忆与口径
        self.assertEqual(self.b.patch(f"/api/memories/{mem['id']}", json={"text": "不应成功的修改内容"}).status_code, 404)
        self.assertEqual(self.b.delete(f"/api/drawing/check-rules/{rule}").status_code, 404)
        # 所有者可以删除他上传的图纸窗口
        self.assertEqual(self.a.delete(f"/api/session/{sidB}").status_code, 200)


class TestAuthRegisterLogin(Stage5Base):
    def test_register_duplicate_login_unknown_and_wrong_password(self):
        c = TestClient(app)
        r = c.post("/api/auth/register", json={"username": self.name["a"], "password": PW})
        self.assertEqual((r.status_code, r.json()), (409, {"code": "username_taken", "detail": f"用户名「{self.name['a']}」已被使用，请换一个"}))
        r = c.post("/api/auth/register", json={"username": self.name["a"].upper(), "password": "other-pass-123"})      # 大小写 / 全角视为同名
        self.assertEqual((r.status_code, r.json()["code"]), (409, "username_taken"))
        # 注册成功：沿用原自动注册那一支的返回体并下发 Cookie
        r = c.post("/api/auth/register", json={"username": "brand_new", "password": PW})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["ok"], body["created"], body["need_secq"], body["must_change"], body["username"]), (True, True, True, False, "brand_new"))
        self.assertIn(auth.COOKIE_NAME, r.cookies)
        # 不存在的用户名与错误密码：同一 401 与同一返回体；不再自动注册
        r1 = TestClient(app).post("/api/auth/login", json={"username": "never_registered", "password": PW})
        r2 = TestClient(app).post("/api/auth/login", json={"username": self.name["a"], "password": "wrong-password"})
        self.assertEqual((r1.status_code, r1.json()), (401, {"code": "wrong_credentials", "detail": "用户名或密码不正确"}))
        self.assertEqual((r2.status_code, r2.json()), (r1.status_code, r1.json()))
        self.assertIsNone(auth.get_user("never_registered"))
        # 已有账号登录：返回体不变（created False，带额度）
        r3 = TestClient(app).post("/api/auth/login", json={"username": self.name["a"], "password": PW})
        self.assertEqual(r3.status_code, 200)
        b3 = r3.json()
        self.assertEqual((b3["ok"], b3["created"], b3["need_secq"], b3["must_change"], b3["uid"], b3["username"]),
                         (True, False, False, False, self.uid["a"], self.name["a"]))
        self.assertIn("daily_limit", b3)
        # 登录失败计数仍生效（不存在的用户名也计数）
        with mock.patch.dict(os.environ, {"LOGIN_MAX_FAILS": "3"}):
            auth.login_limiter._fails.clear()
            cc = TestClient(app)
            for _ in range(3):
                self.assertEqual(cc.post("/api/auth/login", json={"username": "ghost_user", "password": "x"}).status_code, 401)
            self.assertEqual(cc.post("/api/auth/login", json={"username": "ghost_user", "password": "x"}).json()["code"], "login_locked")


class TestSingleMemberByteIdentical(Stage5Base):
    @unittest.skipUnless(GOLDEN.is_file(), "公开副本不含真实规范正文快照")
    @unittest.skipUnless((Path(__file__).resolve().parents[2] / "retrieval_migration/v2/build/原文校对库_合并.txt").is_file(), "公开仓库不含规范全文；内部库批注快照不能用于示例库")
    def test_matches_golden_from_unmodified_main(self):
        """只有所有者一人的项目与不在项目里的窗口：常用接口的返回体、调度输入、写库内容与阶段 5 之前（origin/main）逐字节相同。"""
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        got = stage5_scenario.capture()
        # 外观只增加 /me 字段，其他字段仍与既有 golden 逐项比较。
        self.assertEqual(got['me']['body'].pop('appearance'), {'palette': 'xuanzhi', 'mode': 'light'})
        # 11/27 接口新增 side_pts 与口径资格；旧字段继续与原 golden 比较，不重新生成 golden。
        for door in got['layout']['body']['doors']:
            door.pop('side_pts', None)
            self.assertIsInstance(door.pop('check_rule_eligible'), bool)
        # 12/05 ：feedback_counts 新增 noted；旧字段继续与原 golden 比较，不重新生成 golden。
        self.assertEqual(got['annotations']['body']['feedback_counts'].pop('noted'), 0)
        self.assertEqual(sorted(got), sorted(golden))
        for k in golden:
            self.assertEqual(got[k], golden[k], k)

    def test_member_keys_appear_only_with_other_members(self):
        pid = self.a.post("/api/projects", json={"name": "单人"}).json()["id"]
        before = (self.a.get("/api/sidebar").json(), self.a.get(f"/api/projects/{pid}").json())
        self.add_member_to(pid, "b")
        self.assertEqual(self.a.post(f"/api/projects/{pid}/leave").status_code, 400)
        self.assertEqual(self.a.delete(f"/api/projects/{pid}/members/{self.uid['b']}").status_code, 200)
        after = (self.a.get("/api/sidebar").json(), self.a.get(f"/api/projects/{pid}").json())
        strip = lambda x: json.loads(json.dumps(x, sort_keys=True))      # noqa: E731
        self.assertEqual(strip(after[0])["projects"][0]["windows"], strip(before[0])["projects"][0]["windows"])
        self.assertEqual(set(after[1]), set(before[1]))
        self.assertFalse({"shared", "role", "member_count"} & set(after[1]))

    def add_member_to(self, pid, key):
        r = self.a.post(f"/api/projects/{pid}/members", json={"username": self.name[key]})
        self.assertEqual(r.status_code, 200, r.text)


class TestMembersUnit(unittest.TestCase):
    def test_members_module_pure_helpers(self):
        self.assertEqual(members.MEMBER_LIMIT, 10)
        self.assertIsNone(members.access("", "x"))
        self.assertFalse(members.task_access(None, "U001"))


if __name__ == "__main__":
    unittest.main()
