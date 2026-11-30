# -*- coding: utf-8 -*-
"""阶段 3 任务 ① 单元测试：两步确认流程、整套图布局与底图、确认判定、沿用上一版、保留期 7 天、删除清除与项目信息变更提示。"""
import copy
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="jz_stage3_"))
os.environ["AGENT_DB"] = str(_TMP / "test.db")
os.environ["DRAWING_UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import tests.unit  # noqa: F401, E402
from agent import auth, drawing_api, projects, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing import figures as F  # noqa: E402
from drawing.worker import judge as worker_judge  # noqa: E402
from drawing.rules import attach_clauses  # noqa: E402


def _sq(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]]


def _login(c):
    u = f"u_{secrets.token_hex(4)}"
    inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
    r = c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    return inv["uid"]


def _wait(c, tid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/drawing/check/{tid}").json()
        if d["status"] not in ("queued", "running"):
            return d
        time.sleep(0.05)
    raise AssertionError("任务超时")


def _dwg(tag=b"s3"):
    return b"AC1018" + tag[:2].ljust(2, b"0") + b"\0" * 100


def _sample_analysis(area_bedroom_guess=4.0, bath_with_toilet=True, include_unknown=True,
                     include_unreliable_unit=True, extra_door_missing_side=False, plan_ok=True,
                     dx=0, dy=0):
    """构造贴近真实 pipeline 输出的读图明细（含平面模型、疏散模型、门、标高、图框布局）。"""
    def sh(pts):
        return [[p[0] + dx, p[1] + dy] for p in pts]

    # 户 U01 房间：
    # - R1: 卧室（推测，面积 area_bedroom_guess） [0..2000, 0..area*500] -> 改为 2000 x 2000 = 4.0 m²
    h_bed = round(area_bedroom_guess * 1e6 / 2000)
    r_bed_guess = {
        "id": "V01-R001", "object_id": f"room-0-bed-guess", "name": "卧室", "names": ["卧室"],
        "name_status": "推测", "basis": "相邻房间推测", "category": "卧室", "categories": ["卧室"],
        "confidence": "中", "confidence_basis": "规则推测（未经 AI 确认）",
        "area_m2": round(area_bedroom_guess, 2), "outline": sh(_sq(0, 0, 2000, h_bed)),
        "doors": ["door-1"], "windows": 1, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": "U01",
    }
    # - R2: 卫生间（确定，3.0 m²，可带便器） [2000..4000, 0..1500]
    r_bath = {
        "id": "V01-R002", "object_id": "room-0-bath", "name": "卫生间", "names": ["卫生间"],
        "name_status": "确定", "basis": "", "category": "卫生间", "categories": ["卫生间"],
        "confidence": "高", "confidence_basis": "名称确定（面内房间名）",
        "area_m2": 3.0, "outline": sh(_sq(2000, 0, 2000, 1500)),
        "doors": ["door-1", "door-bath"], "windows": 0,
        "blocks": ([["MATONG01", 400, 700]] if bath_with_toilet else []),
        "shapes": [], "labels": (["700*390", "600*370", "870*1540"] if bath_with_toilet else []), "kind": "房间", "unit": "U01",
    }
    # - R3: 厨房（确定，5.0 m²） [2000..4500, 1500..3500]
    r_kit = {
        "id": "V01-R003", "object_id": "room-0-kit", "name": "厨房", "names": ["厨房"],
        "name_status": "确定", "basis": "", "category": "厨房", "categories": ["厨房"],
        "confidence": "高", "confidence_basis": "名称确定（面内房间名）",
        "area_m2": 5.0, "outline": sh(_sq(2000, 1500, 2500, 2000)),
        "doors": ["door-bath"], "windows": 1, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": "U01",
    }
    # - R4: 起居室（确定，18.0 m²） [4500..9000, 0..4000]
    r_liv = {
        "id": "V01-R004", "object_id": "room-0-liv", "name": "客厅", "names": ["客厅"],
        "name_status": "确定", "basis": "", "category": "起居室/客厅", "categories": ["起居室/客厅"],
        "confidence": "高", "confidence_basis": "名称确定（面内房间名）",
        "area_m2": 18.0, "outline": sh(_sq(4500, 0, 4500, 4000)),
        "doors": ["door-entry"], "windows": 1, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": "U01",
    }
    rooms = [r_bed_guess, r_bath, r_kit, r_liv]
    # - R5: 未识别房间（4.2 m²，位于卧室与客厅旁） [0..2000, 2000..4100]
    r_unk = {
        "id": "V01-R005", "object_id": "room-0-unk", "name": None, "names": [],
        "name_status": "未识别", "basis": "", "category": None, "categories": [],
        "confidence": "低", "confidence_basis": "未识别",
        "area_m2": 4.2, "outline": sh(_sq(0, h_bed, 2000, 2100)),
        "doors": ["door-unk"], "windows": 0, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": "U01",
    }
    if include_unknown:
        rooms.append(r_unk)

    # 公共走道与楼梯间（疏散相关，editable=false）
    r_corr = {
        "id": "V01-R006", "object_id": "room-0-corr", "name": "公共走道", "names": ["公共走道"],
        "name_status": "确定", "basis": "", "category": "公共走道", "categories": ["公共走道"],
        "confidence": "高", "confidence_basis": "名称确定（面内房间名）",
        "area_m2": 12.0, "outline": sh(_sq(9000, 0, 1500, 8000)),
        "doors": ["door-entry", "door-stair"], "windows": 0, "blocks": [], "shapes": [], "labels": [], "kind": "房间", "unit": None,
    }
    r_stair = {
        "id": "V01-R007", "object_id": "room-0-stair", "name": "楼梯间", "names": ["楼梯间"],
        "name_status": "确定", "basis": "", "category": "楼梯间", "categories": ["楼梯间"],
        "confidence": "高", "confidence_basis": "名称确定（面内房间名）",
        "area_m2": 16.0, "outline": sh(_sq(10500, 0, 3000, 5000)),
        "doors": ["door-stair"], "windows": 0, "blocks": [], "shapes": [], "labels": [], "kind": "楼梯间", "unit": None,
    }
    rooms.extend([r_corr, r_stair])

    # 门：
    # - door-1: 卧室与卫生间之间（x=2000, y=1000）
    # - door-bath: 卫生间与厨房之间（x=3000, y=1500），width=750
    # - door-unk: 卧室与未识别房间之间（x=1000, y=h_bed），width=850
    # - door-entry: 客厅与公共走道之间（x=9000, y=2000） -> 邻接公共走道，editable=false
    # - door-stair: 公共走道与楼梯间之间（x=10500, y=2000） -> 疏散门，editable=false
    plan_doors = [
        {"id": "door-1", "x": 2000 + dx, "y": 1000 + dy, "width_mm": 750, "kind": "单扇平开",
         "sides": [{"room": "V01-R001", "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"], "confidence": "中"},
                   {"room": "V01-R002", "name": "卫生间", "names": ["卫生间"], "category": "卫生间", "categories": ["卫生间"], "confidence": "高"}],
         "side_pts": [[1800 + dx, 1000 + dy], [2200 + dx, 1000 + dy]]},
        {"id": "door-bath", "x": 3000 + dx, "y": 1500 + dy, "width_mm": 750, "kind": "单扇平开",
         "sides": [{"room": "V01-R002", "name": "卫生间", "names": ["卫生间"], "category": "卫生间", "categories": ["卫生间"], "confidence": "高"},
                   {"room": "V01-R003", "name": "厨房", "names": ["厨房"], "category": "厨房", "categories": ["厨房"], "confidence": "高"}],
         "side_pts": [[3000 + dx, 1300 + dy], [3000 + dx, 1700 + dy]]},
        {"id": "door-entry", "x": 9000 + dx, "y": 2000 + dy, "width_mm": 900, "kind": "单扇平开",
         "sides": [{"room": "V01-R004", "name": "客厅", "names": ["客厅"], "category": "起居室/客厅", "categories": ["起居室/客厅"], "confidence": "高"},
                   {"room": "V01-R006", "name": "公共走道", "names": ["公共走道"], "category": "公共走道", "categories": ["公共走道"], "confidence": "高"}],
         "side_pts": [[8800 + dx, 2000 + dy], [9200 + dx, 2000 + dy]]},
        {"id": "door-stair", "x": 10500 + dx, "y": 2000 + dy, "width_mm": 1100, "kind": "单扇平开",
         "sides": [{"room": "V01-R006", "name": "公共走道", "names": ["公共走道"], "category": "公共走道", "categories": ["公共走道"], "confidence": "高"},
                   {"room": "V01-R007", "name": "楼梯间", "names": ["楼梯间"], "category": "楼梯间", "categories": ["楼梯间"], "confidence": "高"}],
         "side_pts": [[10300 + dx, 2000 + dy], [10700 + dx, 2000 + dy]]},
    ]
    if include_unknown:
        d_unk_sides = ([{"room": "V01-R001", "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"], "confidence": "中"},
                        {"room": None, "name": None, "category": None, "confidence": "低", "basis": "未识别"}]
                       if extra_door_missing_side else
                       [{"room": "V01-R001", "name": "卧室", "names": ["卧室"], "category": "卧室", "categories": ["卧室"], "confidence": "中"},
                        {"room": "V01-R005", "name": None, "names": [], "category": None, "categories": [], "confidence": "低"}])
        plan_doors.append({
            "id": "door-unk", "x": 1000 + dx, "y": h_bed + dy, "width_mm": 850, "kind": "单扇平开",
            "sides": d_unk_sides,
            "side_pts": [[1000 + dx, h_bed - 200 + dy], [1000 + dx, h_bed + 200 + dy]],
        })

    u_rooms = [r["id"] for r in rooms if r.get("unit") == "U01"]
    unit_reliable = not include_unreliable_unit
    units = [{"id": "U01", "object_id": "unit-0-U01", "rooms": u_rooms,
              "entry_doors": [{"door": "door-entry", "to": "公共走道"}],
              "reliable": unit_reliable,
              "reliable_basis": "找到户门，套内房间与门都已识别" if unit_reliable else "套内有类别不确定的房间"}]

    raw_doors = []
    for pd in plan_doors:
        raw_doors.append({
            "object_id": pd["id"], "id": pd["id"], "width_mm": pd["width_mm"], "kind": pd["kind"],
            "x": pd["x"], "y": pd["y"],
            "quad": sh(_sq(pd["x"] - dx - 200, pd["y"] - dy - 200, 400, 400)),
            "frame": {"c": [pd["x"], pd["y"]], "u": [1.0, 0.0]},
            "location": {"view": "标准层平面图", "floors": [2], "rooms": " ↔ ".join(s.get("name") or "未识别" for s in pd["sides"]),
                         "x": pd["x"], "y": pd["y"], "text": "标准层平面图"},
            "sides": [{"room": s.get("name"), "category": (s.get("category") or "未知"),
                       "uncertain": s.get("confidence") != "高"} for s in pd["sides"]],
        })

    box = [-500 + dx, -500 + dy, 14000 + dx, 8500 + dy]
    plan = (
        {"status": "完成", "reason": "", "seconds": 0.1,
         "views": [{"index": 0, "title": "标准层平面图", "floors": [2], "status": "可处理", "reason": "",
                    "rooms": rooms, "doors": plan_doors, "units": units, "window_blocks": 3}]}
        if plan_ok else
        {"status": "失败", "reason": "墙线闭合失败", "seconds": 0.1, "views": []}
    )
    egress = {
        "status": "完成" if plan_ok else "未建模",
        "height": {"value_m": 30.0, "source": "文字"},
        "views": [{
            "index": 0, "title": "标准层平面图", "floors": [2], "ground": False,
            "spaces": [{"id": "V01-R006", "name": "公共走道", "category": "公共走道", "area_m2": 12.0, "confidence": "高", "outline": sh(_sq(9000, 0, 1500, 8000))},
                       {"id": "V01-R007", "name": "楼梯间", "category": "楼梯间", "area_m2": 16.0, "confidence": "高", "outline": sh(_sq(10500, 0, 3000, 5000))}],
            "antechambers": [], "stairs": [{"id": "V01-R007", "object_id": "room-0-stair", "doors": ["door-stair"], "form": "封闭楼梯间"}],
            "door_swings": [{"door": "door-stair", "x": 10500 + dx, "y": 2000 + dy, "kind": "楼梯间门",
                             "door_kind": "单扇平开", "opens_to": "V01-R007", "opens_to_name": "楼梯间",
                             "direction": "朝疏散方向", "want": "V01-R007", "want_name": "楼梯间",
                             "want_pt": [10700 + dx, 2000 + dy], "ground_lobby": False}],
            "unit_doors": [], "outdoor_doors": [], "units": [], "unit_check": {"status": "按连通分组"},
            "exits": [{"id": "door-stair"}], "paths": [], "unrecognized": [],
        }] if plan_ok else [],
    }
    return {
        "whole": {"status": "正常", "issues": []},
        "supported": True,
        "extent": box,
        "layout": {
            "sheets": [{"idx": 0, "number": "示例图号", "name": "平面图", "sheet_no": "示例图号", "title": "平面图", "box": box,
                        "views": [{"title": "标准层平面图", "floors": [2], "box": box}]}],
            "views_without_sheet": [],
        },
        "read": {"dwg_version": "AC1018", "seconds_read": 0.1},
        "seconds": 0.1,
        "levels": {"top_floor": {"plan": 10, "table": 10, "text": [10]}, "floors": {}, "height_text": [{"value_m": 30.0, "text": "30.0m"}], "outdoor": {"outdoor_elev": 0.0}},
        "doors": {"doors": raw_doors, "stats": {}},
        "stairs": {"stairs": [], "step_dims": []},
        "rails": [],
        "elevators": {"by_view": [], "units": []},
        "tables": {"area": [], "door_window": [], "type_labels": [], "area_texts": []},
        "plan": plan,
        "egress": egress,
    }


def _save_geom_from_analysis(a, path):
    """构造最小 Geometry 缓存供底图 SVG 渲染。"""
    lines = []
    for v in (a.get("plan") or {}).get("views", []):
        for r in v.get("rooms", []):
            pts = r.get("outline") or []
            if len(pts) >= 2:
                flat = [0] + [c for p in (pts + [pts[0]]) for c in p]
                lines.append(flat)
    F.save_geometry({"lines": lines}, path)


def _fake_child_for(analysis_factory):
    def _run(dwg_path, premise, work, timeout, plan_ai=False):
        data = Path(dwg_path).read_bytes()
        tag = data[6:8]
        a = analysis_factory(tag)
        work = Path(work)
        text = json.dumps(a, ensure_ascii=False, default=str)
        (work / "analysis.json").write_text(text, encoding="utf-8")
        _save_geom_from_analysis(a, work / F.GEOM_FILE)
        res, _ = worker_judge(text, premise)
        return {"ok": True, "whole_status": "正常", "seconds": 0.1, "result": res}
    return _run


class TestStage3Confirm(unittest.TestCase):
    def test_display_view_mapping_uses_identity_not_plan_ordinal(self):
        a = _sample_analysis()
        pv = a['plan']['views'][0]
        pv['index'] = 1
        raw = a['layout']['sheets'][0]['views']
        raw.append({'title': '楼层标高表', 'type': '表', 'floors': []})
        raw.append({'title': '立面图', 'type': '立面', 'floors': []})
        views = drawing_api._collect_views(a)
        self.assertIs(views[0]['plan_view'], pv)
        self.assertIsNone(views[1]['plan_view'])
        self.assertIsNone(views[2]['plan_view'])

    def test_confirm_counts_match_layout_with_interleaved_non_plan_views(self):
        """同一读图明细中，表格不能重复贡献待确认房间与门，整套与分视图计数均与 layout 一致。"""
        a = _sample_analysis(extra_door_missing_side=True)
        pv = a['plan']['views'][0]
        pv['index'] = 1
        pv['rooms'][1]['name_status'] = 'AI 推测'
        pv['rooms'][1]['confidence'] = '中'
        a['layout']['sheets'][0]['views'].extend([
            {'title': '楼层标高表', 'type': '表', 'floors': []},
            {'title': '立面图', 'type': '立面', 'floors': []},
        ])
        task = self._upload(lambda _: a)
        layout = self.c.get(f"/api/drawing/check/{task['task_id']}/layout").json()
        # 与接口读取完全相同的已保存明细，避免分别构造数据造成假一致。
        saved = json.loads((drawing_api._task_dir(task['task_id']) / 'analysis.json').read_text(encoding='utf-8'))
        meta = drawing_api._build_confirm_meta(saved)

        def counts(view_id=None):
            rooms = [r for r in layout['rooms'] if view_id is None or r['view_id'] == view_id]
            doors = [d for d in layout['doors'] if view_id is None or d['view_id'] == view_id]
            return {
                'rooms_total': len(rooms),
                'rooms_guess': sum(r['state'] == '推测' for r in rooms),
                'rooms_ai': sum(r['state'] == 'AI 推测' for r in rooms),
                'rooms_unknown': sum(r['state'] == '未识别' for r in rooms),
                'doors_uncertain': sum(d['uncertain'] for d in doors),
            }

        self.assertEqual(meta['counts'], counts())
        self.assertEqual(task['confirm']['counts'], counts())
        self.assertEqual(len(meta['by_view']), 1)
        for view in meta['by_view']:
            self.assertEqual({k: view[k] for k in meta['counts']}, counts(view['view_id']))
        for key in ('rooms_guess', 'rooms_ai', 'rooms_unknown', 'doors_uncertain'):
            self.assertGreater(meta['counts'][key], 0, key)

    def test_layout_side_pts_present(self):
        a = _sample_analysis()
        d = self._upload(lambda _: a)
        out = self.c.get(f"/api/drawing/check/{d['task_id']}/layout").json()
        expected = {x['id']: x['side_pts'] for x in a['plan']['views'][0]['doors']}
        self.assertEqual({x['object_id']: x['side_pts'] for x in out['doors']}, expected)

    def test_layout_side_pts_absent_preserves_old_fields(self):
        a = _sample_analysis()
        for door in a['plan']['views'][0]['doors']:
            door.pop('side_pts', None)
        d = self._upload(lambda _: a)
        out = self.c.get(f"/api/drawing/check/{d['task_id']}/layout").json()
        self.assertTrue(out['doors'])
        self.assertTrue(all('side_pts' not in x for x in out['doors']))

    def setUp(self):
        auth.init()
        drawing_api.init()
        self.c = TestClient(app)
        self.uid = _login(self.c)

    def _upload(self, factory, tag=b"s3", name="sample.dwg", **extra_data):
        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(factory)):
            r = self.c.post("/api/drawing/check", files={"file": (name, _dwg(tag))},
                            data={"stair_type": "公共", **extra_data})
            self.assertEqual(r.status_code, 200, r.text)
            return _wait(self.c, r.json()["task_id"])

    def test_1_version0_byte_identical_without_confirm(self):
        """第 1 条：没有确认时 version 0 结果 JSON 与直接调 judge 逐字节相同；GET 原有字段不变。"""
        d = self._upload(lambda _: _sample_analysis())
        tid = d["task_id"]
        text = (drawing_api._task_dir(tid) / "analysis.json").read_text(encoding="utf-8")
        premise = json.loads(drawing_api._task(tid)["premise_json"])
        direct = attach_clauses(worker_judge(text, premise)[0])
        direct = drawing_api.explain_result(direct, drawing_api._task(tid), drawing_api._task_dir(tid), later=True)
        direct.update(version=0, version_kind="原始识别", corrections=[])
        stored_v0 = drawing_api._version_result(tid, 0)
        self.assertEqual(
            json.dumps(stored_v0, ensure_ascii=False, sort_keys=True),
            json.dumps(direct, ensure_ascii=False, sort_keys=True),
        )
        # confirm 状态为 pending，包含计数且带旧有字段
        self.assertEqual(d["confirm"]["status"], "pending")
        self.assertEqual(d["confirm"]["counts"]["rooms_total"], 7)
        self.assertEqual(d["confirm"]["counts"]["rooms_guess"], 1)
        self.assertEqual(d["confirm"]["counts"]["rooms_unknown"], 1)
        self.assertIn("revisions", d)
        self.assertIn("info_used", d)
        self.assertEqual(d["info_changed"], [])
        # GET /api/drawing/tasks 键集合不变
        trow = next(x for x in self.c.get("/api/drawing/tasks").json()["tasks"] if x["task_id"] == tid)
        self.assertEqual(set(trow), {"task_id", "filename", "status", "created_at", "expires_at",
                                      "files_expire_at", "overall", "summary", "revision", "series_id"})

    def test_2_one_click_empty_confirm_identical(self):
        """第 2 条：一键确认（空列表）生成新版本，检查项与 version 0 逐条相同，confirm_diff 为空。"""
        d0 = self._upload(lambda _: _sample_analysis())
        tid = d0["task_id"]
        v0_rules = {r["id"]: [(it["item"], it["status"], it["finding"]) for it in r["items"]] for r in d0["result"]["rules"]}
        r = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []})
        self.assertEqual(r.status_code, 200, r.text)
        d1 = r.json()
        self.assertEqual(d1["confirm"]["status"], "confirmed")
        self.assertEqual(d1["version"], 1)
        self.assertEqual(d1["versions"][-1]["kind"], "依据你的确认（第 1 次）")
        self.assertEqual(d1["confirm_diff"]["items"], [])
        v1_rules = {r["id"]: [(it["item"], it["status"], it["finding"]) for it in r["items"]] for r in d1["result"]["rules"]}
        self.assertEqual(v1_rules, v0_rules)

    def test_3_confirm_paths_rules_and_cancel(self):
        """第 3 条：推测确认、未识别选类、改类、name不参与判定、门两侧、opens_to、户归组、取消确认、避免重复依据提示。"""
        d0 = self._upload(lambda _: _sample_analysis(area_bedroom_guess=4.0, bath_with_toilet=True,
                                                   include_unknown=True, include_unreliable_unit=True,
                                                   extra_door_missing_side=True))
        tid = d0["task_id"]
        # version 0 校验：卧室(推测 4.0m²)被 _cap 为需核对；R10 户归组不可靠；未识别房间进 R8-uncertain；门 door-bath(卫↔厨)为问题
        r8_v0 = {it["object_id"]: it for it in next(r for r in d0["result"]["rules"] if r["id"] == "R8")["items"]}
        self.assertEqual(r8_v0["room-0-bed-guess"]["status"], "需核对")
        self.assertIn("R8-uncertain", r8_v0)
        r10_v0 = {it["object_id"]: it for it in next(r for r in d0["result"]["rules"] if r["id"] == "R10")["items"]}
        self.assertIn("R10-unreliable", r10_v0)

        # (1) 确认推测卧室、为未识别房间指定类别为卧室、把门 door-unk 两侧设成 [卧室, 未识别房间]、门 door-bath 开向设成卫生间内开
        payload = {
            "rooms": [
                {"object_id": "room-0-bed-guess", "confirm": True},
                {"object_id": "room-0-unk", "confirm": True, "category": "卧室", "name": "次卧"},
            ],
            "doors": [
                {"object_id": "door-unk", "sides": ["room-0-bed-guess", "room-0-unk"]},
                {"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"], "opens_to": "room-0-bath"},
            ],
        }
        d1 = self.c.post(f"/api/drawing/check/{tid}/confirm", json=payload).json()
        r8_v1 = {it["object_id"]: it for it in next(r for r in d1["result"]["rules"] if r["id"] == "R8")["items"]}
        # 推测卧室确认后变为高可信度，4.0 < 5 判问题并注明"依据你确认的功能分区"
        self.assertEqual(r8_v1["room-0-bed-guess"]["status"], "问题")
        self.assertIn("（依据你确认的功能分区）", r8_v1["room-0-bed-guess"]["finding"])
        self.assertEqual((r8_v1["room-0-bed-guess"]["user_provided"], r8_v1["room-0-bed-guess"]["user_basis"]), (True, "功能分区"))
        # 未识别房间选卧室后参与 R8 判定（4.2 < 5 判问题），R8-uncertain 消失
        self.assertEqual(r8_v1["room-0-unk"]["status"], "问题")
        self.assertNotIn("R8-uncertain", r8_v1)
        # 户归组随确认变为可靠，R10 正常判定（不再是 R10-unreliable）
        r10_v1 = {it["object_id"]: it for it in next(r for r in d1["result"]["rules"] if r["id"] == "R10")["items"]}
        self.assertNotIn("R10-unreliable", r10_v1)
        self.assertIn("unit-0-U01", r10_v1)
        self.assertIn("（依据你确认的功能分区）", r10_v1["unit-0-U01"]["finding"])
        # opens_to = 卫生间内开只校验保存、不用于 R11 判定 -> R11 结论与仅确认 sides 时一致（仍为"问题"），注明"依据你确认的门的两侧"
        r11_v1 = {it["object_id"]: it for it in next(r for r in d1["result"]["rules"] if r["id"] == "R11")["items"]}
        self.assertEqual(r11_v1["r11-door-bath"]["status"], "问题")
        self.assertIn("（依据你确认的门的两侧）", r11_v1["r11-door-bath"]["finding"])
        d1_sides_only = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
            **payload,
            "doors": [
                {"object_id": "door-unk", "sides": ["room-0-bed-guess", "room-0-unk"]},
                {"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"]},
            ],
        }).json()
        r11_sides = {it["object_id"]: it for it in next(r for r in d1_sides_only["result"]["rules"] if r["id"] == "R11")["items"]}
        self.assertEqual(r11_v1["r11-door-bath"]["status"], r11_sides["r11-door-bath"]["status"])
        self.assertEqual(r11_v1["r11-door-bath"]["finding"], r11_sides["r11-door-bath"]["finding"])
        # 还原带 opens_to 的提交供后续测试校验
        d1 = self.c.post(f"/api/drawing/check/{tid}/confirm", json=payload).json()
        # confirm_diff 列出变化项与汇总
        self.assertTrue(d1["confirm_diff"]["items"])
        self.assertEqual(d1["confirm_diff"]["summary"]["需核对"][0], d0["result"]["issue_counts"]["需核对"])
        # layout 与 overview 显示用户改的名称 "次卧"
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        unk_lay = next(r for r in lay["rooms"] if r["object_id"] == "room-0-unk")
        self.assertEqual((unk_lay["state"], unk_lay["name"], unk_lay["category"]), ("你已确认", "次卧", "卧室"))
        ov_rooms = d1["result"]["overview"]["views"][0]["units"][0]["rooms"]
        self.assertEqual(next(r["name"] for r in ov_rooms if r["object_id"] == "room-0-unk"), "次卧")

        # (2) 改类别为储物间（name 故意写"主卧室"测试 name 不参与判定）+ opens_to 改回厨房 + 门两侧改为 [客厅, 次卧] -> R4 类别变化
        payload2 = {
            "rooms": [
                {"object_id": "room-0-bed-guess", "confirm": True, "category": "储物间", "name": "主卧室"},
                {"object_id": "room-0-unk", "confirm": True, "category": "起居室"},  # 起居室 ≡ 起居室/客厅
            ],
            "doors": [
                {"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"], "opens_to": "room-0-kit"},
                {"object_id": "door-1", "sides": ["room-0-bed-guess", "room-0-bath"]},
            ],
        }
        d2 = self.c.post(f"/api/drawing/check/{tid}/confirm", json=payload2).json()
        r8_v2 = {it["object_id"]: it for it in next(r for r in d2["result"]["rules"] if r["id"] == "R8")["items"]}
        r9_v2 = {it["object_id"]: it for it in next(r for r in d2["result"]["rules"] if r["id"] == "R9")["items"]}
        # room-0-bed-guess 改为储物间后不再判卧室面积和短边（即使 name 叫"主卧室"）
        self.assertNotIn("room-0-bed-guess", r8_v2)
        self.assertNotIn("room-0-bed-guess", r9_v2)
        # room-0-unk 改为起居室（等价 起居室/客厅），4.2 m² 判建议
        self.assertEqual(r8_v2["room-0-unk"]["category"], "起居室")
        self.assertEqual(r8_v2["room-0-unk"]["status"], "建议")
        # door-bath opens_to 改为厨房 -> R11 变回"问题"
        r11_v2 = {it["object_id"]: it for it in next(r for r in d2["result"]["rules"] if r["id"] == "R11")["items"]}
        self.assertEqual(r11_v2["r11-door-bath"]["status"], "问题")
        # door-1 原为 卧室↔卫生间（750 mm，卧室门推荐800建议 / 卫生间门700未发现问题，取更严格或仅卫生间门？确认储物间↔卫生间后变为卫生间门未发现问题）
        r4_v2 = {it["object_id"]: it for it in next(r for r in d2["result"]["rules"] if r["id"] == "R4")["items"]}
        self.assertEqual(r4_v2["door-1"]["category"], "卫生间门")
        self.assertEqual(r4_v2["door-1"]["status"], "未发现问题")
        self.assertIn("依据你确认的门的两侧", r4_v2["door-1"]["finding"])
        self.assertEqual(r4_v2["door-1"]["finding"].count("依据你确认的门的两侧"), 1)

        # (3) 取消确认（confirm: false）回到识别结果，且同时有 /recheck 修正时不重复写"（依据用户提供的信息）"在末尾
        self.c.post(f"/api/drawing/check/{tid}/recheck", json={"objects": [{"object_id": "room-0-bath", "category": "其他"}, {"object_id": "room-0-bed-guess", "fixtures": []}]})
        d3 = self.c.post(f"/api/drawing/check/{tid}/confirm", json={
            "rooms": [
                {"object_id": "room-0-bed-guess", "confirm": False},
                {"object_id": "room-0-bath", "confirm": True, "category": "卫生间"},
            ],
            "doors": [],
        }).json()
        r8_v3 = {it["object_id"]: it for it in next(r for r in d3["result"]["rules"] if r["id"] == "R8")["items"]}
        self.assertEqual(r8_v3["room-0-bed-guess"]["status"], "需核对")
        self.assertNotIn("依据你确认", r8_v3["room-0-bed-guess"]["finding"])
        # 既有 /recheck 改过同一房间又有确认：确认优先，只写更具体的"依据你确认的功能分区"，不写"依据用户提供的信息"
        self.assertTrue(r8_v3["room-0-bath"]["finding"].endswith("（依据你确认的功能分区）"))
        self.assertNotIn("依据用户提供的信息", r8_v3["room-0-bath"]["finding"])

    def test_4_validation_skip_layout_svg_and_limits(self):
        """第 4 条：疏散对象已开放编辑、阳台/平台与室外校验、非法类别、非相邻门、opens_to 不在两侧、到期 410、次数上限、skip 状态码与 SVG 底图。"""
        d0 = self._upload(lambda _: _sample_analysis())
        tid = d0["task_id"]

        # layout 检查：全部视图、疏散对象开放编辑、底图 SVG
        lay = self.c.get(f"/api/drawing/check/{tid}/layout").json()
        self.assertEqual(len(lay["categories"]), 16)
        by_oid = {r["object_id"]: r for r in lay["rooms"]}
        self.assertTrue(by_oid["room-0-corr"]["editable"])
        self.assertTrue(by_oid["room-0-stair"]["editable"])
        self.assertNotIn("not_editable_reason", by_oid["room-0-corr"])
        self.assertTrue(by_oid["room-0-bed-guess"]["editable"])
        doors_by_oid = {d["object_id"]: d for d in lay["doors"]}
        self.assertTrue(doors_by_oid["door-entry"]["editable"])
        self.assertTrue(doors_by_oid["door-stair"]["editable"])
        self.assertIn("R15", doors_by_oid["door-stair"]["depends_rules"])
        self.assertTrue(doors_by_oid["door-bath"]["editable"])

        vid = lay["views"][0]["view_id"]
        svg = self.c.get(f"/api/drawing/check/{tid}/layout/{vid}.svg")
        self.assertEqual(svg.status_code, 200)
        self.assertEqual(svg.headers["content-type"], "image/svg+xml")
        self.assertIn("script-src 'none'", svg.headers["content-security-policy"])
        self.assertIn("<svg ", svg.text)

        # 422 校验错误
        bad_payloads = [
            {"rooms": [{"object_id": "room-0-bed-guess", "confirm": True, "category": "储藏室"}], "doors": []},  # 非法类别
            {"rooms": [{"object_id": "room-0-unk", "confirm": True}], "doors": []},                     # 未识别房间未指定类别
            {"rooms": [], "doors": [{"object_id": "door-1", "sides": ["room-0-bed-guess", "room-0-liv"]}]},   # 不相邻房间
            {"rooms": [], "doors": [{"object_id": "door-1", "sides": ["室外", "室外"]}]},                     # 两侧不能同为室外
            {"rooms": [], "doors": [{"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"], "opens_to": "room-0-liv"}]},  # opens_to 不在两侧
            {"rooms": [], "doors": [], "limits": {"R8": 3.0}},                                          # 非法字段
        ]
        for bp in bad_payloads:
            r = self.c.post(f"/api/drawing/check/{tid}/confirm", json=bp)
            self.assertEqual((r.status_code, r.json()["code"]), (422, "invalid_confirm"), bp)

        # 跳过 → 再跳过（200）；确认后 → 再跳过（409 already_confirmed）
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid}/confirm/skip").status_code, 200)
        sk2 = self.c.post(f"/api/drawing/check/{tid}/confirm/skip")
        self.assertEqual((sk2.status_code, sk2.json()["confirm"]["status"]), (200, "skipped"))

        # 次数上限（与重新检查共用 DRAWING_RECHECK_LIMIT）
        with mock.patch.dict(os.environ, {"DRAWING_RECHECK_LIMIT": "1"}):
            self.assertEqual(self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []}).status_code, 200)
            lim = self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []})
            self.assertEqual((lim.status_code, lim.json()["code"]), (429, "recheck_limit"))
        sk_after = self.c.post(f"/api/drawing/check/{tid}/confirm/skip")
        self.assertEqual((sk_after.status_code, sk_after.json()["code"]), (409, "already_confirmed"))

        # 无平面模型的任务自动记 skipped + reason
        d_no_plan = self._upload(lambda _: _sample_analysis(plan_ok=False), tag=b"np")
        self.assertEqual(d_no_plan["confirm"]["status"], "skipped")
        self.assertTrue(d_no_plan["confirm"]["reason"])

        # 文件到期 410
        with mock.patch.object(drawing_api, "expired", return_value=True):
            self.assertEqual((self.c.get(f"/api/drawing/check/{tid}/layout").status_code), 410)
            self.assertEqual((self.c.get(f"/api/drawing/check/{tid}/layout/{vid}.svg").status_code), 410)
            self.assertEqual((self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [], "doors": []}).status_code), 410)

    def test_5_carry_over_on_revise(self):
        """第 5 条：第 N 版按几何与面积容差沿用第 N−1 版确认（只预填、不改 version 0），超容差或门一侧未对上不沿用。"""
        d1 = self._upload(lambda _: _sample_analysis(area_bedroom_guess=4.0))
        tid1 = d1["task_id"]
        self.assertEqual(self.c.post(f"/api/drawing/check/{tid1}/confirm", json={
            "rooms": [
                {"object_id": "room-0-bed-guess", "confirm": True},
                {"object_id": "room-0-unk", "confirm": True, "category": "储物间", "name": "小储藏"},
            ],
            "doors": [
                {"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"], "opens_to": "room-0-bath"},
                {"object_id": "door-unk", "sides": ["room-0-bed-guess", "room-0-unk"]},
            ],
        }).status_code, 200)

        # 第 2 版：
        # - 卧室面积变为 4.05（在 ±max(0.10, 2%*4)=0.10 误差带内）→ 应沿用
        # - 未识别房间面积仍为 4.2（对应上），但把 door-unk 的未识别房间删掉（include_unknown=False）测试"门一侧对不上不沿用"！
        def rev2_factory(_):
            a2 = _sample_analysis(area_bedroom_guess=4.05, include_unknown=False, include_unreliable_unit=False)
            return a2

        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(rev2_factory)):
            r = self.c.post(f"/api/drawing/check/{tid1}/revise", files={"file": ("v2.dwg", _dwg(b"r2"))})
            self.assertEqual(r.status_code, 200, r.text)
            d2 = _wait(self.c, r.json()["task_id"])

        tid2 = d2["task_id"]
        self.assertEqual(d2["confirm"]["status"], "pending")
        self.assertEqual(d2["confirm"]["carried"], {"from_revision": 1, "rooms": 1, "doors": 1})
        # version 0 不受沿用影响：卧室仍按推测判需核对，不带"依据你确认"
        r8_v0 = {it["object_id"]: it for it in next(r for r in d2["result"]["rules"] if r["id"] == "R8")["items"]}
        self.assertEqual(r8_v0["room-0-bed-guess"]["status"], "需核对")
        self.assertNotIn("依据你确认", r8_v0["room-0-bed-guess"]["finding"])

        # layout 里沿用项标 carried=true（room-0-bed-guess 与 door-bath），door-unk 已不存在不沿用
        lay2 = self.c.get(f"/api/drawing/check/{tid2}/layout").json()
        bed2 = next(r for r in lay2["rooms"] if r["object_id"] == "room-0-bed-guess")
        self.assertTrue(bed2.get("carried"))
        self.assertEqual(bed2["carried_from"], 1)
        self.assertEqual(bed2["state"], "你已确认")
        dbath2 = next(d for d in lay2["doors"] if d["object_id"] == "door-bath")
        self.assertTrue(dbath2.get("carried"))
        self.assertEqual(dbath2.get("opens_to"), "room-0-bath")

        # 面积超过误差带（4.0 → 4.5 m²）时不沿用
        def rev3_factory(_):
            return _sample_analysis(area_bedroom_guess=4.5, include_unknown=False, include_unreliable_unit=False)

        # 在第 2 版提交确认（沿用第 1 版的确认），核对规则注明"（沿用第 1 版）"
        d2_cfm = self.c.post(f"/api/drawing/check/{tid2}/confirm", json={
            "rooms": [{"object_id": "room-0-bed-guess", "confirm": True, "category": "卧室"}],
            "doors": [{"object_id": "door-bath", "sides": ["room-0-bath", "room-0-kit"], "opens_to": "room-0-bath"}],
        }).json()
        r8_v2c = {it["object_id"]: it for it in next(r for r in d2_cfm["result"]["rules"] if r["id"] == "R8")["items"]}
        self.assertIn("（依据你确认的功能分区）（沿用第 1 版）", r8_v2c["room-0-bed-guess"]["finding"])

        with mock.patch.object(drawing_api, "run_in_child", side_effect=_fake_child_for(rev3_factory)):
            d3 = _wait(self.c, self.c.post(f"/api/drawing/check/{tid2}/revise", files={"file": ("v3.dwg", _dwg(b"r3"))}).json()["task_id"])
        self.assertEqual(d3["confirm"]["carried"], {"from_revision": 2, "rooms": 0, "doors": 1})

    def test_6_retention_168_sidebar_purge_and_info_changed(self):
        """第 6 条：保留期默认 168 小时、开发期 0、左栏/项目首页 pending_confirm、删除清除确认数据、项目信息变更提示。"""
        env = {k: v for k, v in os.environ.items() if k != "DRAWING_RETENTION_HOURS"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(drawing_api.rconfig, "load_env", return_value={}):
            self.assertEqual(drawing_api.retention_hours(), 168)
            self.assertEqual(drawing_api._format_retention_hours(168), "7 天")
            self.assertEqual(drawing_api._format_retention_hours(48), "2 天")
            self.assertEqual(drawing_api._format_retention_hours(24), "24 小时")
            self.assertEqual(drawing_api._format_retention_hours(36), "36 小时")
            self.assertIn("上传后保留 7 天", drawing_api.privacy_text())

        # 建项目并上传图纸，检查 sidebar 与 project_detail 的 pending_confirm 与 info_changed
        proj = self.c.post("/api/projects", json={"name": "阶段3测试项目", "info": {"建筑类型": "住宅", "建筑高度": 30}}).json()
        pid = proj["id"]
        d = self._upload(lambda _: _sample_analysis(), project_id=pid)
        tid = d["task_id"]
        self.assertEqual(d["info_changed"], [])
        self.assertEqual(d["info_used"]["building_height_m"], 30.0)
        self.assertEqual(d["info_used"]["storeys"], 10)

        sb = self.c.get("/api/sidebar").json()
        p_wins = next(p["windows"] for p in sb["projects"] if p["id"] == pid)
        self.assertTrue(p_wins[0]["pending_confirm"])
        pdet = self.c.get(f"/api/projects/{pid}").json()
        self.assertTrue(pdet["drawings"][0]["pending_confirm"])

        # 修改项目建筑高度与层数 → info_changed 返回差异
        self.c.patch(f"/api/projects/{pid}", json={"info": {"建筑类型": "住宅", "建筑高度": 54, "层数": 18}})
        d_chg = self.c.get(f"/api/drawing/check/{tid}").json()
        self.assertEqual(
            {(x["field"], x["used"], x["now"]) for x in d_chg["info_changed"]},
            {("building_height_m", 30.0, 54.0), ("storeys", 10, 18)},
        )

        # 48 小时不删文件；提交确认后 pending_confirm 消失
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, tid))
        drawing_api.cleanup()
        self.assertTrue((drawing_api._task_dir(tid) / "analysis.json").exists())
        self.c.post(f"/api/drawing/check/{tid}/confirm", json={"rooms": [{"object_id": "room-0-bed-guess", "confirm": True}], "doors": []})
        sb2 = self.c.get("/api/sidebar").json()
        p_wins2 = next(p["windows"] for p in sb2["projects"] if p["id"] == pid)
        self.assertNotIn("pending_confirm", p_wins2[0])

        # 删除项目后确认数据一并清除
        self.assertEqual(self.c.delete(f"/api/projects/{pid}").status_code, 200)
        row = drawing_api._task(tid)
        self.assertEqual(row["purged"], 1)
        self.assertIsNone(row["confirm_json"])
        self.assertIsNone(row["confirm_meta_json"])
        self.assertIsNone(row["carried_json"])

    def test_7_category_overrides_name_regex_only_when_confirmed(self):
        """补充：plan_side_spaces / unit_area / midline_area 有用户确认时按类别判断，无确认时按原名称逻辑不变。"""
        from drawing.rules.r_batch2 import midline_area, unit_area
        from drawing.rules.r_doors import plan_side_spaces

        # 1. plan_side_spaces：无确认时即使 category 与 name 不一致仍读 name；有确认时读 category（不受 name 干扰）
        unconfirmed = {"room": "R1", "name": "卧室", "names": ["卧室"], "category": "设备/管井", "confidence": "高"}
        self.assertEqual(plan_side_spaces(unconfirmed, "公共"), {("户内", "卧室")})
        confirmed = {**unconfirmed, "confirmed": True}
        self.assertEqual(plan_side_spaces(confirmed, "公共"), {("户内", "管井")})
        confirmed_outdoor = {"room": "R2", "name": "客厅", "names": ["客厅"], "category": "庭院/室外", "confidence": "高", "confirmed": True}
        self.assertEqual(plan_side_spaces(confirmed_outdoor, "公共"), {"室外"})

        # 2. unit_area：无确认时按 name 排除阳台；有确认时按确认类别（如把"阳台"改为"储物间"计入、把"卧室"改为"阳台"排除）
        r_bal_as_stor = {"id": "R1", "name": "阳台", "area_m2": 4.0, "midline_outline": _sq(0, 0, 2000, 2000)}
        r_bed_as_bal = {"id": "R2", "name": "卧室", "area_m2": 10.0, "midline_outline": _sq(2000, 0, 2000, 5000)}
        self.assertEqual(unit_area([r_bal_as_stor, r_bed_as_bal])[0], 10.0)
        self.assertEqual(midline_area([r_bal_as_stor, r_bed_as_bal]), 10.0)

        infos = {
            "R1": {"confirmed": True, "plan_cat": "储物间", "cat": None},
            "R2": {"confirmed": True, "plan_cat": "阳台", "cat": None},
        }
        self.assertEqual(unit_area([r_bal_as_stor, r_bed_as_bal], infos)[0], 4.0)
        # 3. midline_area：同上，确认后的类别优先，不按 name="阳台" 排除
        self.assertEqual(midline_area([r_bal_as_stor, r_bed_as_bal], infos), 4.0)


if __name__ == "__main__":
    unittest.main()
