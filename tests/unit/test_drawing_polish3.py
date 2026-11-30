# -*- coding: utf-8 -*-
"""前端打磨第三轮（11/08）后端部分：
- Q4 同一编号组中相距很近的多处在图上合成一个框 + 一个标签"编号 共 N 处"（阈值在 revise_config.json merge_marks），批注 DXF / PDF 同样合并显示；
- Q5 批注第一行与导出文件中推测的类别写作"电梯井（推测）"，接口另给结构化分段（line1_parts / item_parts）。只改写法，不改结论与量值。

运行（项目根目录）：.venv\\Scripts\\python -m unittest tests.unit.test_drawing_polish3 -v
"""
import io
import unittest

import ezdxf

from drawing.revise import export as X
from drawing.revise.annotate import guess_parts, guess_text, line_one


def mark(code, group, box, status="问题", order=0, line1="问题｜层高 2.90 m < 3.00 m｜GB 55038-2025 第 4.2.1 条"):
    return {"code": code, "group": group, "status": status, "rule_id": group.split("-")[0], "box": list(box), "frame": X.frame_vertices(box), "line1": line1,
            "line2": "将层高增加至不小于 3.00 m", "with_text": order == 0, "entities": [], "label": code, "order": order}


def stack(n, group="R1-01", x=0, y=0, step=300, status="问题"):
    """楼层标高表上的一列：每行一个 800 mm 见方的批注框，行距 step（框互相重叠）。"""
    return [mark(f"{group}-{i + 1}", group, (x, y + i * step, x + 800, y + i * step + 800), status, order=i) for i in range(n)]


class TestMerge(unittest.TestCase):
    def test_config_present(self):
        self.assertGreater(X.MERGE["gap_mm"], 0)
        self.assertGreater(X.MERGE["max_span_mm"], X.MERGE["gap_mm"])
        self.assertGreaterEqual(X.MERGE["min_count"], 2)

    def test_close_marks_merge_into_one(self):
        out = X.merge_marks(stack(29), gap_mm=1000, max_span_mm=20000)
        self.assertEqual(len(out), 1)
        m = out[0]
        self.assertEqual(m["code"], "R1-01")
        self.assertEqual(m["label"], "R1-01 共 29 处")
        self.assertEqual(m["count"], 29)
        self.assertEqual([x["code"] for x in m["members"]], [f"R1-01-{i + 1}" for i in range(29)])
        self.assertEqual(m["box"], [0, 0, 800, 28 * 300 + 800])          # 外包矩形
        self.assertTrue(m["with_text"])

    def test_far_apart_stay_separate(self):
        a = stack(2, x=0)
        b = [{**m, "order": m["order"] + 2} for m in stack(2, x=50_000)]
        b[0]["code"], b[1]["code"] = "R1-01-3", "R1-01-4"
        out = X.merge_marks(a + b, gap_mm=1000, max_span_mm=20000)
        self.assertEqual([m["label"] for m in out], ["R1-01 共 2 处", "R1-01 共 2 处"])

    def test_threshold(self):
        two = [mark("R4-01-1", "R4-01", (0, 0, 800, 800)), mark("R4-01-2", "R4-01", (1800, 0, 2600, 800), order=1)]       # 间距 1000 mm
        self.assertEqual(len(X.merge_marks(two, gap_mm=1000, max_span_mm=20000)), 1)
        self.assertEqual(len(X.merge_marks(two, gap_mm=999, max_span_mm=20000)), 2)
        self.assertEqual(len(X.merge_marks(two, gap_mm=1000, max_span_mm=2000)), 2)               # 合成后超过最大边长不合
        self.assertEqual(len(X.merge_marks(two, gap_mm=1000, max_span_mm=20000, min_count=3)), 2)

    def test_different_group_or_status_not_merged(self):
        a = mark("R4-01", "R4-01", (0, 0, 800, 800))
        b = mark("R4-02", "R4-02", (100, 0, 900, 800), order=1)
        c = mark("R4-03", "R4-03", (200, 0, 1000, 800), status="需核对", order=2)
        out = X.merge_marks([a, b, c], gap_mm=1000, max_span_mm=20000)
        self.assertEqual([m["code"] for m in out], ["R4-01", "R4-02", "R4-03"])
        self.assertTrue(all("members" not in m for m in out))

    def test_page_payload_members(self):
        pg = {"page_id": "p1", "title": "标准层", "floors": [], "box": [-1000, -1000, 5000, 10000], "marks": X.merge_marks(stack(5))}
        p = X.page_payload(pg)
        self.assertEqual(len(p["marks"]), 1)
        mk = p["marks"][0]
        self.assertEqual((mk["code"], mk["label"], mk["count"]), ("R1-01", "R1-01 共 5 处", 5))
        self.assertEqual(len(mk["members"]), 5)
        for m in mk["members"]:
            self.assertTrue(m["d"].startswith("M") and m["d"].endswith("Z"))
            self.assertTrue(0 <= m["cx"] <= p["width"] and 0 <= m["cy"] <= p["height"])
        single = X.page_payload({**pg, "marks": [mark("R4-01", "R4-01", (0, 0, 800, 800))]})["marks"][0]
        self.assertEqual(single["label"], "R4-01")
        self.assertNotIn("members", single)

    def _model(self):
        return {"pages": [{"page_id": "p1", "title": "标准层", "floors": [3], "box": [-1000, -1000, 5000, 10000], "marks": X.merge_marks(stack(29))}], "rows": [], "unplaced": 0}

    def test_dxf_one_frame_one_label(self):
        doc = ezdxf.read(io.StringIO(X.to_dxf(self._model())))
        msp = doc.modelspace()
        frames = [e for e in msp.query("LWPOLYLINE") if e.dxf.layer == X.LAYERS["问题"]]
        self.assertEqual(len(frames), 1)
        texts = [e.dxf.text for e in msp.query("TEXT")]
        self.assertIn("R1-01 共 29 处", texts)
        self.assertFalse(any(t.startswith("R1-01-") for t in texts))
        self.assertIn("共 29 处", msp.query("MTEXT")[0].text)

    def test_pdf_label(self):
        import pymupdf
        pdf = pymupdf.open(stream=X.to_pdf(self._model(), None, {"file_name": "x.dwg"}), filetype="pdf")
        text = pdf[0].get_text()
        self.assertIn("R1-01 共 29 处", text)
        self.assertNotIn("R1-01-2", text)


class TestGuess(unittest.TestCase):
    def test_text_and_parts(self):
        s = "需核对｜门 1100 mm（电梯井? ↔ 公共走道?）"
        t = guess_text(s)
        self.assertEqual(t, "需核对｜门 1100 mm（电梯井（推测） ↔ 公共走道（推测））")
        self.assertNotIn("?", t)
        self.assertEqual(guess_parts(t), [{"text": "需核对｜门 1100 mm（"}, {"text": "电梯井", "guess": True}, {"text": " ↔ "}, {"text": "公共走道", "guess": True}, {"text": "）"}])
        self.assertEqual(guess_parts(s), guess_parts(t))                # 旧写法（"?"）与新写法分段相同
        self.assertEqual(guess_text("（未读到）? ↔ 卧室"), "（未读到）（推测） ↔ 卧室")
        self.assertEqual(guess_text("问题｜层高 2.90 m < 3.00 m"), "问题｜层高 2.90 m < 3.00 m")      # 没有推测时原样
        self.assertEqual(guess_text(t), t)                              # 不重复加

    def test_line_one_has_no_question_mark(self):
        it = {"status": "需核对", "item": "门 1100 mm（电梯井? ↔ 公共走道?）", "clause": {"standard_code": "GB 55037-2022", "clause_id": "7.1.4"}}
        self.assertEqual(line_one(it), "需核对｜门 1100 mm（电梯井（推测） ↔ 公共走道（推测））｜GB 55037-2022 第 7.1.4 条")

    def _result(self):
        """旧结果：anno.line1 仍带"?"（V0.4 写法），接口层同样改写。"""
        it = {"status": "需核对", "object_id": "D1", "item": "门 1100 mm（电梯井? ↔ 公共走道?）", "finding": "门两侧房间为推测",
              "location": {"rooms": "电梯井? ↔ 公共走道?", "text": "标准层 电梯井? ↔ 公共走道?"},
              "anno": {"code": "R16-01", "group": "R16-01", "line1": "需核对｜门 1100 mm（电梯井? ↔ 公共走道?）", "line2": "请核对", "line2_source": "模板"}}
        return {"rules": [{"id": "R16", "name": "疏散走道与首层疏散外门净宽", "items": [it]}], "issues": []}

    def test_rows_structured_and_export_text(self):
        rows = X.build_rows(self._result(), None)
        r = rows[0]
        self.assertNotIn("?", r["line1"])
        self.assertIn("电梯井（推测）", r["line1"])
        self.assertIn({"text": "电梯井", "guess": True}, r["line1_parts"])
        self.assertEqual(r["item_parts"], [{"text": "门 1100 mm"}])           # 括号内房间与位置重复，首行去掉（P7）
        res = self._result()
        res["rules"][0]["items"][0]["location"]["rooms"] = "前室"                # 括号内与位置不同：保留，推测段结构化
        r2 = X.build_rows(res, None)[0]
        self.assertEqual("".join(p["text"] for p in r2["item_parts"]), "门 1100 mm（电梯井 ↔ 公共走道）")
        self.assertIn({"text": "公共走道", "guess": True}, r2["item_parts"])
        self.assertNotIn("?", r2["item"])
        self.assertEqual(r["object"], "电梯井（推测） ↔ 公共走道（推测）")
        self.assertEqual(r["status"], "需核对")                         # 结论不变
        out = X.list_rows(rows)[0]
        self.assertNotIn("?", out["place"] + out["line1"])
        self.assertIn("电梯井（推测）", out["place"])

    def test_issue_fallback_fields(self):
        """图纸文件已删除时问题清单退回 issues[]：接口同样给结构化分段，检查项本身不改"""
        from agent.drawing_api import guess_fields
        res = self._result()
        it = res["rules"][0]["items"][0]
        res["issues"] = [{"rule_id": "R16", "item": it["item"], "status": "需核对", "anno": dict(it["anno"]), "members": [{"item": it["item"], "anno": dict(it["anno"])}]}]
        guess_fields(res)
        iss = res["issues"][0]
        self.assertIn({"text": "电梯井", "guess": True}, iss["item_parts"])
        self.assertIn({"text": "公共走道", "guess": True}, iss["members"][0]["item_parts"])
        self.assertNotIn("?", iss["anno"]["line1"])
        self.assertIn({"text": "电梯井", "guess": True}, iss["anno"]["line1_parts"])
        self.assertEqual(it["item"], "门 1100 mm（电梯井? ↔ 公共走道?）")            # 检查项原样
        self.assertEqual(iss["status"], "需核对")

    def test_xlsx_and_list_pdf(self):
        import pymupdf
        from openpyxl import load_workbook
        rows = X.build_rows(self._result(), None)
        ws = load_workbook(io.BytesIO(X.to_xlsx(rows, {"file_name": "x.dwg"}))).active
        cells = [str(c.value or "") for row in ws.iter_rows() for c in row]
        self.assertTrue(any("电梯井（推测）" in c for c in cells))
        self.assertFalse(any("电梯井?" in c for c in cells))
        text = pymupdf.open(stream=X.list_pdf(rows, {"file_name": "x.dwg"}), filetype="pdf")[0].get_text()
        self.assertNotIn("电梯井?", text)


if __name__ == "__main__":
    unittest.main()
