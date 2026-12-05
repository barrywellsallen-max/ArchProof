# -*- coding: utf-8 -*-
"""：问题清单“已处理”条目从图上与批注导出中收起——单元测试。

覆盖：
1. 反馈接口接受 noted、清空备注回到 unresolved、备注转口径建议照常触发、复查/重判沿用 noted；
2. 批注 DXF / PDF 跳过已处理条目（含三类反馈与合成框“共 N 处”缩减及全部处理后消失、我的规则项同样跳过）；
3. 修订清单 XLSX / PDF 保留全部条目，设计师反馈列写“已核对 √”/“不认同 ×”/“已备注”，备注列照旧；
4. 导出缓存随反馈变化不取旧文件且不污染无反馈缓存；
5. 没有任何反馈时，四种导出与改前黄金文件逐字节相同；
6. 标记反馈不改变检查结论、档位、result 检查项与计数。
"""
import copy
import hashlib
import io
import json
import os
import re
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_handled.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads")

import ezdxf  # noqa: E402
import pymupdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from agent import drawing_api, note_proposals, store  # noqa: E402
from agent.app import app  # noqa: E402
from drawing.revise import export as X  # noqa: E402
from tests.unit.test_drawing_export import DWG, doc, login, model_of  # noqa: E402
from tests.unit.drawing_fixtures.builder import fake_run_in_child  # noqa: E402

# 改动前（origin/main:drawing/revise/export.py）在无反馈纯官方合成夹具下四种导出的归一化 SHA-256 黄金校验值
# （仅剔除 PDF /ID、DXF GUID/时间戳/CLASSES 集合顺序、XLSX core.xml 时间戳；不依赖私有规范库，私有与公开副本均稳定一致）
PRE_CHANGE_GOLDEN = {
    "dxf": "cf7134d7fdf815579539264fc3d8003fade185e9c7a60c23168705c377d038bb",
    "pdf": "41cdc8b1fc603e8eb14c222b8b6326efbd0ee820764b1e4a65bdf21f2b590109",
    "xlsx": "b332bcae40913525ef6da58725b4d255ab3981b4dd3fe0c1379ef13ba47fe438",
    "list_pdf": "2259333b98d76b1635fc7fd8f98ff00e00ee4af636ceba880e60a9c5ab5a74bd",
}


def _norm_pdf(data: bytes) -> bytes:
    return re.sub(rb"/ID\[<[0-9A-Fa-f]+><[0-9A-Fa-f]+>\]", b"/ID[<0><0>]", data)


def _norm_dxf(data: bytes) -> bytes:
    lines = data.decode("utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.strip() in {"$TDCREATE", "$TDUPDATE", "$TDUCREATE", "$TDUUPDATE"} and i + 2 < len(lines):
            lines[i + 2] = "<TIME>"
    keep = [ln for ln in lines if not (ln.startswith("{") and ln.endswith("}")) and " @ 20" not in ln]
    # ezdxf 写 CLASSES 段按 set 迭代，顺序随 PYTHONHASHSEED 变化；只对该段内 CLASS 块排序以保证跨进程确定性
    out, i = [], 0
    while i < len(keep):
        if i + 2 < len(keep) and keep[i].strip() == "SECTION" and keep[i + 2].strip() == "CLASSES":
            out.extend(keep[i:i + 3])
            i += 3
            blocks, cur = [], []
            while i < len(keep) and keep[i].strip() != "ENDSEC":
                if keep[i].strip() == "CLASS" and cur:
                    blocks.append(cur)
                    cur = [keep[i]]
                else:
                    cur.append(keep[i])
                i += 1
            if cur:
                blocks.append(cur)
            for blk in sorted(blocks):
                out.extend(blk)
        else:
            out.append(keep[i])
            i += 1
    return "\n".join(out).encode("utf-8")


def _norm_xlsx(data: bytes) -> bytes:
    z = zipfile.ZipFile(io.BytesIO(data))
    out = []
    for name in sorted(z.namelist()):
        content = z.read(name)
        if name == "docProps/core.xml":
            content = re.sub(rb"<dcterms:(created|modified)[^>]*>[^<]*</dcterms:\1>", rb"<dcterms:\1>T</dcterms:\1>", content)
        out.append(name.encode("utf-8") + b"\0" + content)
    return b"\x01".join(out)


def _dxf_texts(dxf_bytes: bytes) -> list[str]:
    doc_dxf = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    out = []
    for e in doc_dxf.modelspace():
        if e.dxftype() == "TEXT":
            out.append(e.dxf.text)
        elif e.dxftype() == "MTEXT":
            out.append(e.text)
    return out


def _dxf_frames(dxf_bytes: bytes) -> list:
    doc_dxf = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    return [e for e in doc_dxf.modelspace() if e.dxftype() == "LWPOLYLINE" and e.closed and e.dxf.layer in set(X.LAYERS.values()) | {"我的规则"}]


def _pdf_text(pdf_bytes: bytes) -> str:
    with pymupdf.open("pdf", pdf_bytes) as pdf:
        return "\n".join(p.get_text() for p in pdf)


def _merged_fixture():
    """构造含 3 处同组紧邻检查项（会合成“R4-01 共 3 处”）与 1 处独立项（R8-01）的合成结果。"""
    items_r4 = []
    for idx in range(1, 4):
        cx = 1000 + (idx - 1) * 400
        items_r4.append({
            "object_id": f"d-{idx}",
            "item": f"门 700 mm（卧室 ↔ 过道）",
            "status": "问题",
            "finding": "卧室门净宽 700 mm < 800 mm",
            "location": {"view": "一层平面图", "floors": [1], "rooms": "卧室 ↔ 过道", "text": f"轴 {idx}"},
            "clause": {"standard_code": "GB 55038-2025", "clause_id": "4.1.14", "text": "条文原文"},
            "figures": [{"marks": [{"rect": [cx - 200, 800, cx + 200, 1200]}]}],
            "anno": {
                "code": f"R4-01-{idx}",
                "group": "R4-01",
                "line1": "问题｜净宽 700 mm < 800 mm｜GB 55038-2025 第 4.1.14 条",
                "line2": "将门净宽增加至不小于 0.80 m",
                "line2_template": "将门净宽增加至不小于 0.80 m",
                "line2_source": "模板",
            },
        })
    item_r8 = {
        "object_id": "rm-1",
        "item": "卧室",
        "status": "建议",
        "finding": "卧室面积 8.00 m² < 9.00 m²",
        "location": {"view": "一层平面图", "floors": [1], "rooms": "卧室", "text": "主卧"},
        "clause": {"standard_code": "GB 55038-2025", "clause_id": "4.1.2", "text": "条文原文"},
        "figures": [{"marks": [{"rect": [8000, 4000, 10000, 6000]}]}],
        "anno": {
            "code": "R8-01",
            "group": "R8-01",
            "line1": "建议｜面积 8.00 m² < 9.00 m²｜GB 55038-2025 第 4.1.2 条",
            "line2": "将卧室面积增加至不小于 9 m²",
            "line2_template": "将卧室面积增加至不小于 9 m²",
            "line2_source": "模板",
        },
    }
    res = {
        "rules": [
            {"id": "R4", "name": "门宽", "status": "问题", "items": items_r4},
            {"id": "R8", "name": "房间面积", "status": "建议", "items": [item_r8]},
        ],
        "my_rules": {
            "counts": {"问题": 1, "建议": 0, "需核对": 0, "未发现问题": 0},
            "rules": [{
                "rule_id": "mr1",
                "name": "自定义踏步宽",
                "status": "已验收",
                "source_label": "自定义要求",
                "counts": {"问题": 1, "建议": 0, "需核对": 0, "未发现问题": 0},
                "items": [{
                    "code": "M-01",
                    "object_id": "my-mr1-stair1",
                    "my_rule_id": "mr1",
                    "item": "楼梯 1",
                    "status": "问题",
                    "finding": "踏步宽 250 mm < 260 mm",
                    "brief": "踏步宽 250 mm，要求 ≥ 260 mm",
                    "location": {"view": "一层平面图", "floors": [1], "text": "楼梯间"},
                    "figures": [{"marks": [{"rect": [12000, 1000, 13000, 2000]}]}],
                    "anno": {
                        "code": "M-01",
                        "group": "M-01",
                        "line1": "我的规则｜问题｜踏步宽 250 mm，要求 ≥ 260 mm｜自定义要求",
                        "line2": "踏步宽 250 mm < 260 mm",
                        "line2_template": "踏步宽 250 mm < 260 mm",
                        "line2_source": "模板",
                    },
                }],
            }],
        },
    }
    analysis = {"plan": {"views": []}, "layout": {"sheets": []}}
    return res, analysis


class TestGoldenAndExport(unittest.TestCase):
    def test_no_feedback_four_exports_byte_identical_to_golden(self):
        """没有任何反馈时，四种导出与改前黄金文件逐字节相同。"""
        res_all, analysis = _merged_fixture()
        res_official = {"rules": res_all["rules"]}
        m = X.build_model(res_official, analysis)
        meta = {"file_name": "样例.dwg", "checked_at": "2026-12-05 00:00"}
        for fb in (None, {}):
            m_fb = X.build_model(res_official, analysis, feedback=fb)
            self.assertEqual(m_fb, m)
            got = {
                "dxf": hashlib.sha256(_norm_dxf(X.to_dxf(m_fb).encode("utf-8"))).hexdigest(),
                "pdf": hashlib.sha256(_norm_pdf(X.to_pdf(m_fb, None, meta))).hexdigest(),
                "xlsx": hashlib.sha256(_norm_xlsx(X.to_xlsx(m_fb["rows"], meta, fb))).hexdigest(),
                "list_pdf": hashlib.sha256(_norm_pdf(X.list_pdf(m_fb["rows"], meta, fb))).hexdigest(),
            }
            self.assertEqual(got, PRE_CHANGE_GOLDEN)
        # 完整 DWG 合成模型在 feedback=None / {} 时页面模型与四种导出同样完全一致
        res2, a2, m2 = model_of()
        m2_empty = X.build_model(res2, a2, feedback={})
        self.assertEqual(m2_empty, m2)
        self.assertEqual(_norm_dxf(X.to_dxf(m2_empty).encode("utf-8")), _norm_dxf(X.to_dxf(m2).encode("utf-8")))
        self.assertEqual(_norm_pdf(X.to_pdf(m2_empty, None, meta)), _norm_pdf(X.to_pdf(m2, None, meta)))
        self.assertEqual(_norm_xlsx(X.to_xlsx(m2_empty["rows"], meta, {})), _norm_xlsx(X.to_xlsx(m2["rows"], meta, None)))
        self.assertEqual(_norm_pdf(X.list_pdf(m2_empty["rows"], meta, {})), _norm_pdf(X.list_pdf(m2["rows"], meta, None)))

    def test_annotations_skip_handled_and_shrink_merged_box(self):
        """批注 DXF / PDF 跳过已处理条目（含合成框计数变化、剩 1 处退单框、全处理后消失、我的规则项跳过）。"""
        res, analysis = _merged_fixture()
        meta = {"file_name": "合成.dwg", "checked_at": "2026-12-05 00:00"}

        # 0) 初始无反馈：R4-01 共 3 处 + R8-01 + M-01
        m0 = X.build_model(res, analysis)
        dxf0 = X.to_dxf(m0).encode("utf-8")
        pdf0 = _pdf_text(X.to_pdf(m0, None, meta))
        self.assertIn("R4-01 共 3 处", "\n".join(_dxf_texts(dxf0)))
        self.assertIn("R4-01 共 3 处", pdf0)
        self.assertIn("R8-01", pdf0)
        self.assertIn("M-01", pdf0)
        self.assertEqual(len(_dxf_frames(dxf0)), 3)

        # 1) 处理 R4-01-1（resolved）+ M-01（noted）：合成框变为“R4-01 共 2 处”，M-01 不再画框
        fb1 = {
            "R4|d-1|1": {"value": "resolved", "note": ""},
            "my-mr1|my-mr1-stair1|1": {"value": "noted", "note": "已核对踏步"},
        }
        m1 = X.build_model(res, analysis, feedback=fb1)
        dxf1 = X.to_dxf(m1).encode("utf-8")
        pdf1 = _pdf_text(X.to_pdf(m1, None, meta))
        self.assertIn("R4-01 共 2 处", "\n".join(_dxf_texts(dxf1)))
        self.assertNotIn("R4-01 共 3 处", "\n".join(_dxf_texts(dxf1)))
        self.assertIn("R4-01 共 2 处", pdf1)
        self.assertNotIn("M-01", "\n".join(_dxf_texts(dxf1)))
        self.assertEqual(len(_dxf_frames(dxf1)), 2)

        # 2) 再处理 R4-01-2（disagree）：R4-01 只剩 1 处（R4-01-3），退为单框、不再写“共 N 处”
        fb2 = {**fb1, "R4|d-2|1": {"value": "disagree", "note": "门宽够用"}}
        m2 = X.build_model(res, analysis, feedback=fb2)
        dxf2 = X.to_dxf(m2).encode("utf-8")
        pdf2 = _pdf_text(X.to_pdf(m2, None, meta))
        self.assertIn("R4-01-3", "\n".join(_dxf_texts(dxf2)))
        self.assertNotIn("共 2 处", "\n".join(_dxf_texts(dxf2)))
        self.assertIn("R4-01-3", pdf2)
        self.assertNotIn("共 2 处", pdf2)

        # 3) 全部处理完：批注页为空，DXF 0 个批注框，PDF 显示无批注提示页
        fb3 = {
            **fb2,
            "R4|d-3|1": {"value": "noted", "note": "已记录"},
            "R8|rm-1|1": {"value": "resolved", "note": ""},
        }
        m3 = X.build_model(res, analysis, feedback=fb3)
        self.assertEqual(m3["pages"], [])
        self.assertEqual(len(m3["rows"]), 5)  # 修订清单 rows 仍列全部条目
        dxf3 = X.to_dxf(m3).encode("utf-8")
        pdf3 = _pdf_text(X.to_pdf(m3, None, meta))
        self.assertEqual(len(_dxf_frames(dxf3)), 0)
        self.assertIn("没有可在图上标出的批注", pdf3)

    def test_checklist_feedback_labels_and_notes(self):
        """修订清单 XLSX / PDF 保留全部条目，设计师反馈列写“已核对 √”/“不认同 ×”/“已备注”，备注列照旧。"""
        res, analysis = _merged_fixture()
        m = X.build_model(res, analysis)
        fb = {
            "R4|d-1|1": {"value": "resolved", "note": "已加宽"},
            "R4|d-2|1": {"value": "disagree", "note": "净宽够用"},
            "R4|d-3|1": {"value": "noted", "note": "现场复核"},
            "my-mr1|my-mr1-stair1|1": {"value": "noted", "note": "楼梯已确认"},
        }
        meta = {"file_name": "清单.dwg", "checked_at": "2026-12-05 00:00", "my_rules": res["my_rules"]}
        xlsx_data = X.to_xlsx(m["rows"], meta, fb)
        wb = load_workbook(io.BytesIO(xlsx_data))
        ws = wb["修订清单"]
        by_code = {ws.cell(row=r, column=1).value: (ws.cell(row=r, column=8).value, ws.cell(row=r, column=9).value) for r in range(4, ws.max_row + 1)}
        self.assertEqual(by_code["R4-01-1"], ("已核对 √", "已加宽"))
        self.assertEqual(by_code["R4-01-2"], ("不认同 ×", "净宽够用"))
        self.assertEqual(by_code["R4-01-3"], ("已备注", "现场复核"))
        self.assertEqual(by_code["R8-01"], (None, None))
        ws_my = wb["我的规则"]
        my_rows = [[c.value for c in ws_my[r]] for r in range(1, ws_my.max_row + 1)]
        m01_row = next(row for row in my_rows if row and row[0] == "M-01")
        self.assertEqual((m01_row[7], m01_row[8]), ("已备注", "楼梯已确认"))

        pdf_txt = _pdf_text(X.list_pdf(m["rows"], meta, fb))
        for want in ("已核对 √", "已加宽", "不认同 ×", "净宽够用", "已备注", "现场复核", "R8-01", "M-01", "楼梯已确认"):
            self.assertIn(want, pdf_txt)


class TestHandledItemsApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init()
        drawing_api.init()

    def setUp(self):
        self.client = TestClient(app)
        self.code = login(self.client)
        self.patch = mock.patch.object(
            drawing_api, "run_in_child",
            side_effect=lambda p, pr, w, t, plan_ai=False: fake_run_in_child(p, pr, w, t, plan_ai, doc_factory=doc),
        )
        self.patch.start()
        r = self.client.post("/api/drawing/check", files={"file": ("样例.dwg", DWG, "application/octet-stream")}, data={"stair_type": "不确定"})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = r.json()["task_id"]
        for _ in range(200):
            if self.client.get(f"/api/drawing/check/{self.tid}").json()["status"] == "done":
                break
            time.sleep(0.05)

    def tearDown(self):
        self.patch.stop()

    def _ann(self):
        r = self.client.get(f"/api/drawing/check/{self.tid}/annotations")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _send(self, row, value, note=""):
        return self.client.post(
            f"/api/drawing/check/{self.tid}/items/{row['object_id']}/feedback",
            json={"rule_id": row["rule_id"], "nth": row["nth"], "value": value, "note": note},
        )

    def test_noted_feedback_and_clear_to_unresolved_and_judge_unchanged(self):
        """反馈接口接受 noted、清空备注回到 unresolved；检查结论与 result 完全不变。"""
        before_res = copy.deepcopy(self.client.get(f"/api/drawing/check/{self.tid}").json()["result"])
        rows = self._ann()["rows"]
        row = rows[0]

        r1 = self._send(row, "noted", "已现场复核，按此记录")
        self.assertEqual(r1.status_code, 200, r1.text)
        b1 = r1.json()
        self.assertEqual(b1["value"], "noted")
        self.assertEqual(b1["note"], "已现场复核，按此记录")
        self.assertEqual(b1["counts"]["noted"], 1)

        # 清空备注且未选 √/×（传 noted + 空串或空格）→ 自动回到 unresolved
        r2 = self._send(row, "noted", "   ")
        self.assertEqual(r2.status_code, 200, r2.text)
        b2 = r2.json()
        self.assertEqual(b2["value"], "unresolved")
        self.assertEqual(b2["note"], "")
        self.assertEqual(b2["counts"]["noted"], 0)
        self.assertEqual(b2["counts"]["unresolved"], 1)

        # 再次写 noted、resolved、disagree 后，检查结论与 result 逐字段不变
        self.assertEqual(self._send(row, "noted", "保留备注").status_code, 200)
        if len(rows) > 1:
            self.assertEqual(self._send(rows[1], "resolved").status_code, 200)
        after_res = self.client.get(f"/api/drawing/check/{self.tid}").json()["result"]
        self.assertEqual(after_res, before_res)

    def test_noted_cue_triggers_proposal_and_recheck_keeps_noted(self):
        """单独备注命中线索词照常触发口径建议；重新检查结论未变时保留 noted。"""
        rows = self._ann()["rows"]
        row = next(r for r in rows if r["rule_id"] == "R4" and r["status"] == "问题")
        with mock.patch.object(note_proposals, "call_model", return_value=json.dumps({"type": "none"})):
            r = self._send(row, "noted", "按不检查处理但无法归类")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["value"], "noted")
        self.assertEqual(r.json()["proposal_status"], "none")

        # 重新检查（不改变 R4 问题结论）：noted 沿用保留
        rc = self.client.post(f"/api/drawing/check/{self.tid}/recheck", json={"building": {"building_height_m": 20}})
        self.assertEqual(rc.status_code, 200, rc.text)
        fb = drawing_api.feedback_map(self.tid)
        self.assertEqual(fb[row["key"]]["value"], "noted")
        self.assertEqual(fb[row["key"]]["note"], "按不检查处理但无法归类")

        # _auto_feedback：仍存在/无法对应的 noted 同样保留不被清空
        drawing_api._auto_feedback(self.tid, {"items": [{"prev_key": row["key"], "verdict": "仍存在"}]})
        fb2 = drawing_api.feedback_map(self.tid)
        self.assertEqual(fb2[row["key"]]["value"], "noted")

    def test_export_cache_respects_feedback_changes(self):
        """导出缓存随反馈变化不取旧文件：无反馈写缓存、有已处理反馈不读写缓存、撤销后恢复完整导出。"""
        rows = self._ann()["rows"]
        placed = [r for r in rows if r["page_id"]]
        self.assertGreaterEqual(len(placed), 2)
        target = placed[0]

        # 1) 无反馈时导出并写入缓存
        dxf_full = self.client.get(f"/api/drawing/check/{self.tid}/export/annotations.dxf").content
        pdf_full = self.client.get(f"/api/drawing/check/{self.tid}/export/annotations.pdf").content
        cache_dxf = drawing_api._task_dir(self.tid) / "exports" / "v0_annotations.dxf"
        cache_pdf = drawing_api._task_dir(self.tid) / "exports" / "v0_annotations.pdf"
        self.assertTrue(cache_dxf.exists())
        self.assertTrue(cache_pdf.exists())
        cached_dxf_bytes = cache_dxf.read_bytes()
        n_frames_full = len(_dxf_frames(dxf_full))
        self.assertIn(target["code"], "\n".join(_dxf_texts(dxf_full)))
        self.assertIn(target["code"], _pdf_text(pdf_full))

        # 2) 标记为 noted 后再导出：不读旧缓存，DXF / PDF 跳过该条目，且不覆盖无反馈缓存
        self.assertEqual(self._send(target, "noted", "已核对").status_code, 200)
        dxf_after = self.client.get(f"/api/drawing/check/{self.tid}/export/annotations.dxf").content
        pdf_after = self.client.get(f"/api/drawing/check/{self.tid}/export/annotations.pdf").content
        self.assertEqual(len(_dxf_frames(dxf_after)), n_frames_full - 1)
        self.assertNotIn(target["code"], "\n".join(_dxf_texts(dxf_after)))
        self.assertNotIn(target["code"], _pdf_text(pdf_after))
        self.assertEqual(cache_dxf.read_bytes(), cached_dxf_bytes)

        # 3) 清单仍列出该条目并标“已备注”
        xl = self.client.get(f"/api/drawing/check/{self.tid}/export/checklist.xlsx").content
        ws = load_workbook(io.BytesIO(xl)).active
        by_code = {ws.cell(row=r, column=1).value: (ws.cell(row=r, column=8).value, ws.cell(row=r, column=9).value) for r in range(4, ws.max_row + 1)}
        self.assertEqual(by_code[target["code"]], ("已备注", "已核对"))

        # 4) 撤销回 unresolved 后再导出：恢复全部批注框
        self.assertEqual(self._send(target, "unresolved", "").status_code, 200)
        dxf_restored = self.client.get(f"/api/drawing/check/{self.tid}/export/annotations.dxf").content
        self.assertEqual(len(_dxf_frames(dxf_restored)), n_frames_full)
        self.assertIn(target["code"], "\n".join(_dxf_texts(dxf_restored)))


if __name__ == "__main__":
    unittest.main()
