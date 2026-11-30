# -*- coding: utf-8 -*-
"""阶段 3 批次一三处小修正单元测试：
1. info_changed 只比对当前项目信息与本版项目信息快照、且本版确实用到的字段（含无快照旧版与不在项目里的窗口）；
2. R4 门类别来源已写明"依据你确认的…"时末尾不重复追加同一句，无确认时与改前逐字一致；
3. 管理后台三个只读画布/布局路由（/canvas、/tiles、/layout）：管理员 200、普通用户/未登录 401/403、归档任务 404、到期 410。
"""
import copy
import json
import unittest
from unittest import mock

import tests.unit  # noqa: F401
from tests.unit.test_stage3_canvas import _fake_child as _canvas_fake_child  # noqa: E402
from tests.unit.test_stage3_confirm import _dwg, _fake_child_for, _login, _sample_analysis, _wait  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from agent import admin, auth, drawing_api, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.rules.common import Premise  # noqa: E402
from drawing.rules.r_doors import run_r4  # noqa: E402


def _analysis_no_storeys():
    """没有层数识别结果的平面模型（对应批次一走查：检查只用了建筑高度、层数为空）。"""
    a = _sample_analysis()
    a["levels"]["top_floor"] = {}
    return a


class TestInfoChangedSnapshot(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)

    def _upload(self, factory, tag=b"s3f", name="sample.dwg", **extra_data):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg(tag))},
                            data={"stair_type": "公共", **extra_data})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_1_walkthrough_used_vs_unused_fields(self):
        """批次一走查场景：项目有建筑高度与层数，检查只用了建筑高度（层数为空）→ 只改层数不提示，只改建筑高度只列建筑高度。"""
        proj = self.c.post("/api/projects", json={
            "name": "走查项目", "info": {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 27},
        }).json()
        pid = proj["id"]
        d = self._upload(lambda _: _analysis_no_storeys(), project_id=pid,
                         building_height_m="79.8", building_height_source="项目信息")
        tid = d["task_id"]
        self.assertIsNone(d["info_used"]["storeys"])
        self.assertEqual(d["info_used"]["building_height_m"], 79.8)
        self.assertEqual(d["info_used"]["building_height_source"], "项目信息")
        # 刚上传完（虽然项目里有层数 27 而检查未识别出层数）不得误报层数已改
        self.assertEqual(d["info_changed"], [])

        # 只改层数（27 → 18）：本版未用到层数 → 不提示
        self.c.patch(f"/api/projects/{pid}", json={"info": {"建筑类型": "住宅", "建筑高度": 79.8, "层数": 18}})
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"], [])

        # 只改建筑高度（79.8 → 54）：只列建筑高度
        self.c.patch(f"/api/projects/{pid}", json={"info": {"建筑类型": "住宅", "建筑高度": 54, "层数": 18}})
        chg = self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"]
        self.assertEqual(len(chg), 1)
        self.assertEqual((chg[0]["field"], chg[0]["used"], chg[0]["now"]), ("building_height_m", 79.8, 54.0))

        # 提交确认后也会存当前项目信息快照；按新高度重新检查后最新版不再提示，?version=0 仍提示
        cfm = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []}).json()
        self.assertEqual(cfm["info_changed"], [])
        self.c.patch(f"/api/projects/{pid}", json={"info": {"建筑类型": "住宅", "建筑高度": 60, "层数": 18}})
        rc = self.c.post(f"/api/drawing/check/{tid}/recheck", json={"building": {"building_height_m": 60}}).json()
        self.assertEqual(rc["info_changed"], [])
        v0 = self.c.get(f"/api/drawing/check/{tid}?version=0").json()
        self.assertEqual([(x["field"], x["now"]) for x in v0["info_changed"]], [("building_height_m", 60.0)])

    def test_2_legacy_version_without_snapshot(self):
        """没有快照的旧版本（project_info_json 为 NULL）：按"来源为项目信息且值不同"判断。"""
        proj = self.c.post("/api/projects", json={
            "name": "旧版测试", "info": {"建筑类型": "住宅", "建筑高度": 30, "层数": 27},
        }).json()
        pid = proj["id"]
        d = self._upload(lambda _: _sample_analysis(), project_id=pid,
                         building_height_m="30", building_height_source="项目信息")
        tid = d["task_id"]
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_versions SET project_info_json=NULL WHERE task_id=?", (tid,))
        # 层数在旧版里来源是"图纸识别"（10 层），不是"项目信息"，即使项目里是 27 层也不列；建筑高度来源是"项目信息"，改后才列
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"], [])
        self.c.patch(f"/api/projects/{pid}", json={"info": {"建筑类型": "住宅", "建筑高度": 54, "层数": 27}})
        chg = self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"]
        self.assertEqual([(x["field"], x["used"], x["now"]) for x in chg], [("building_height_m", 30.0, 54.0)])

    def test_3_non_project_window(self):
        """不在项目里的独立窗口：读/比窗口自身 project_json，只列用到且真正改了的字段。"""
        sid = store.new_session_id()
        store.get_session(sid, owner=self.uid)
        s = store.get_session(sid)
        s["project"] = {"建筑类型": "住宅", "建筑高度": 30, "层数": 27}
        store.save_session(s)
        d = self._upload(lambda _: _analysis_no_storeys(), session_id=sid, tag=b"npw")
        tid = d["task_id"]
        self.assertEqual(d["info_changed"], [])

        # 只改窗口 project_json 里的层数（本版未用到）→ 不提示
        s = store.get_session(sid)
        s["project"] = {"建筑类型": "住宅", "建筑高度": 30, "层数": 18}
        store.save_session(s)
        self.assertEqual(self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"], [])

        # 改窗口 project_json 里的建筑高度（本版用到了 79.8）→ 只列建筑高度
        s = store.get_session(sid)
        s["project"] = {"建筑类型": "住宅", "建筑高度": 54, "层数": 18}
        store.save_session(s)
        chg = self.c.get(f"/api/drawing/check/{tid}").json()["info_changed"]
        self.assertEqual([(x["field"], x["used"], x["now"]) for x in chg], [("building_height_m", 30.0, 54)])


class TestR4ConfirmNoteDedup(unittest.TestCase):
    def test_1_door_sides_note_appears_once_and_unconfirmed_unchanged(self):
        """确认门的两侧（或仅房间）后，R4 结论里"依据你确认的…"只出现一次；未确认时与改前逐字相同；status/user_provided/user_basis 不变。"""
        a0 = _sample_analysis()
        premise = Premise(stair_type="公共")
        r4_plain = {it["object_id"]: it for it in run_r4(copy.deepcopy(a0), premise)["items"]}
        for it in r4_plain.values():
            self.assertNotIn("依据你确认", it["finding"])
            self.assertFalse(it.get("user_provided"))

        # (1) 确认门的两侧（door-1: 储物间 ↔ 卫生间）
        a_door = copy.deepcopy(a0)
        a_door["user"] = {
            "objects": {},
            "confirm": {
                "rooms": {"room-0-bed-guess": {"confirm": True, "category": "储物间"}},
                "doors": {"door-1": {"sides": ["room-0-bed-guess", "room-0-bath"]}},
            },
        }
        r4_door = {it["object_id"]: it for it in run_r4(a_door, premise)["items"]}
        d1 = r4_door["door-1"]
        self.assertEqual(d1["status"], "未发现问题")
        self.assertTrue(d1["user_provided"])
        self.assertEqual(d1["user_basis"], "门的两侧")
        self.assertEqual(d1["finding"].count("依据你确认的门的两侧"), 1)
        self.assertTrue(d1["finding"].endswith("门类别来源：依据你确认的门的两侧"))
        # 未被确认影响的门（door-bath）与未确认时逐字相同
        self.assertEqual(r4_door["door-bath"]["finding"], r4_plain["door-bath"]["finding"])

        # (2) 沿用第 1 版门两侧确认：保留"（沿用第 1 版）"且仍不重复"依据你确认的门的两侧"
        a_car = copy.deepcopy(a_door)
        a_car["user"]["confirm"]["doors"]["door-1"]["carried_from"] = 1
        d1_car = {it["object_id"]: it for it in run_r4(a_car, premise)["items"]}["door-1"]
        self.assertEqual(d1_car["finding"].count("依据你确认的门的两侧"), 1)
        self.assertTrue(d1_car["finding"].endswith("门类别来源：依据你确认的门的两侧（沿用第 1 版）"))

        # (3) 仅确认房间（门类别来源为"平面模型（依据你确认的功能分区）"）同样不重复追加"（依据你确认的功能分区）"
        a_room = copy.deepcopy(a0)
        a_room["user"] = {"objects": {}, "confirm": {"rooms": {"room-0-bed-guess": {"confirm": True, "category": "储物间"}}, "doors": {}}}
        d1_room = {it["object_id"]: it for it in run_r4(a_room, premise)["items"]}["door-1"]
        self.assertEqual(d1_room["user_basis"], "功能分区")
        self.assertEqual(d1_room["finding"].count("依据你确认的功能分区"), 1)
        self.assertTrue(d1_room["finding"].endswith("门类别来源：平面模型（依据你确认的功能分区）"))


class TestAdminCanvasLayoutTiles(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        admin.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_canvas_fake_child(_sample_analysis)):
            r = self.c.post("/api/drawing/check", files={"file": ("sample.dwg", _dwg(b"adm"))}, data={"stair_type": "公共"})
            self.assertEqual(r.status_code, 200, r.text)
            self.tid = _wait(self.c, r.json()["task_id"])["task_id"]
        self.a = TestClient(app)
        name = f"boss_{id(self)}"
        if admin.list_admins():
            owner = admin.owner_account()['username']
            temp = admin.manage_admin(owner, 'add', name, 'correct-horse-1')
            admin.update_account(name, temp, new_password='correct-horse-1')
        else:
            admin.create_admin(name, "correct-horse-1")
        self.assertEqual(self.a.post("/api/admin/login", json={"username": name, "password": "correct-horse-1"}).status_code, 200)

    def test_1_admin_routes_ok_and_auth_checks(self):
        """三个后台路由需管理员；普通用户/未登录 401/403；旧邀请码归档任务 404；到期 410。"""
        # 1. 管理员正常访问，内容与用户接口一致
        ucv = self.c.get(f"/api/drawing/check/{self.tid}/canvas").json()
        acv = self.a.get(f"/api/admin/drawing/check/{self.tid}/canvas")
        self.assertEqual(acv.status_code, 200, acv.text)
        self.assertEqual(acv.json(), ucv)

        ulay = self.c.get(f"/api/drawing/check/{self.tid}/layout").json()
        alay = self.a.get(f"/api/admin/drawing/check/{self.tid}/layout")
        self.assertEqual(alay.status_code, 200, alay.text)
        self.assertEqual(alay.json(), ulay)
        self.assertTrue(alay.json()["zones"])
        # 支持 ?version=0
        alay0 = self.a.get(f"/api/admin/drawing/check/{self.tid}/layout?version=0")
        self.assertEqual(alay0.status_code, 200)

        atile = self.a.get(f"/api/admin/drawing/check/{self.tid}/tiles/0/0/0.svg")
        self.assertEqual(atile.status_code, 200, atile.text)
        self.assertTrue(atile.headers["content-type"].startswith("image/svg+xml"))
        self.assertIn("script-src 'none'", atile.headers["content-security-policy"])
        # 越界 404、空块 204
        self.assertEqual(self.a.get(f"/api/admin/drawing/check/{self.tid}/tiles/9/0/0.svg").status_code, 404)
        self.assertEqual(self.a.get(f"/api/admin/drawing/check/{self.tid}/tiles/a/0/0.svg").status_code, 404)
        statuses = {self.a.get(f"/api/admin/drawing/check/{self.tid}/tiles/3/{x}/{y}.svg").status_code for x in range(8) for y in range(8)}
        self.assertIn(204, statuses)

        # 2. 普通用户与未登录均被拒（401 / 403）
        anon = TestClient(app)
        for path in (
            f"/api/admin/drawing/check/{self.tid}/canvas",
            f"/api/admin/drawing/check/{self.tid}/tiles/0/0/0.svg",
            f"/api/admin/drawing/check/{self.tid}/layout",
        ):
            self.assertIn(self.c.get(path).status_code, (401, 403), path)
            self.assertIn(anon.get(path).status_code, (401, 403), path)

        # 3. 旧邀请码归档任务（code 不在 users 表）→ 404
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET code='LEGACY_INVITE' WHERE task_id=?", (self.tid,))
        try:
            for path in (
                f"/api/admin/drawing/check/{self.tid}/canvas",
                f"/api/admin/drawing/check/{self.tid}/tiles/0/0/0.svg",
                f"/api/admin/drawing/check/{self.tid}/layout",
            ):
                self.assertEqual(self.a.get(path).status_code, 404, path)
        finally:
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET code=? WHERE task_id=?", (self.uid, self.tid))

        # 4. 到期后返回 410
        drawing_api._canvas_cache.pop(self.tid, None)
        drawing_api._update(self.tid, files_purged=1)
        (drawing_api._task_dir(self.tid) / "analysis.json").unlink()
        for path in (
            f"/api/admin/drawing/check/{self.tid}/canvas",
            f"/api/admin/drawing/check/{self.tid}/tiles/0/0/0.svg",
            f"/api/admin/drawing/check/{self.tid}/layout",
        ):
            r = self.a.get(path)
            self.assertEqual(r.status_code, 410, path)
            self.assertEqual(r.json()["detail"], "图纸已按保留期删除，仅保留统计信息")


if __name__ == "__main__":
    unittest.main()
