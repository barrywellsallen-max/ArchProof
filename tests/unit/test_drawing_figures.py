# -*- coding: utf-8 -*-
"""定位图（规则文档第八部分"定位以图上标注为主"，10/22）单元测试。

覆盖：块嵌套、镜像、旋转后的几何与文字位置；SVG 安全（只含白名单元素与属性，无脚本、无外部引用）；
开发集原图上抽查门、梯段、踏步标注、楼层的标注范围与截取范围；接口的按需生成与缓存命中、越权、过期、到期删除。
开发集原图的测试只在本机有 LibreDWG 与开发集原图时运行。
"""
import math
import os
import re
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("AGENT_DB", str(Path(_tmp) / "agent_figures.db"))
os.environ["DRAWING_UPLOAD_DIR"] = str(Path(_tmp) / "uploads_fig")

import ezdxf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent import auth, drawing_api  # noqa: E402
from agent.app import app  # noqa: E402
from drawing import figures as F  # noqa: E402
from drawing import libredwg  # noqa: E402
from drawing.dxfmodel import doc_from_ezdxf  # noqa: E402
from drawing.world import build_world  # noqa: E402
from tests.unit.drawing_fixtures.builder import fake_run_in_child, new_doc  # noqa: E402

DEV = Path(__file__).resolve().parents[1] / "drawing" / "开发集原图"
SVG_NS = "{http://www.w3.org/2000/svg}"
ALLOWED_TAGS = {"svg", "title", "rect", "path", "g", "text", "circle"}
ALLOWED_ATTRS = {"xmlns", "width", "height", "viewBox", "fill", "stroke", "stroke-width", "d", "transform", "font-size",
                 "text-anchor", "font-family", "x", "y", "cx", "cy", "r", "textLength", "lengthAdjust"}


def assert_safe_svg(tc, svg):
    markup = re.sub(r">[^<]*<", "><", svg)          # 只检查标记本身（文字内容已转义，不会被解释）
    tc.assertNotRegex(markup, r"(?i)<script|javascript:|xlink:href|href=|url\(|@import|<image|<foreignObject|<use|<style")
    root = ET.fromstring(svg)
    for el in root.iter():
        tag = el.tag.replace(SVG_NS, "")
        tc.assertIn(tag, ALLOWED_TAGS)
        for k in el.attrib:
            tc.assertIn(k, ALLOWED_ATTRS, f"{tag} 上出现了不允许的属性 {k}")
            tc.assertFalse(k.lower().startswith("on"))


def near(a, b, tol=1.0):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


class TestGeometry(unittest.TestCase):
    """块嵌套、镜像（负缩放）与旋转：线、圆弧、文字的世界坐标。"""

    def doc(self):
        d = ezdxf.new("R2010")
        b = d.blocks.new("B")
        b.add_line((0, 0), (1000, 0))
        b.add_arc((0, 0), 500, 0, 90)
        b.add_text("AB", height=100, dxfattribs={"insert": (0, 200)})
        c = d.blocks.new("C")
        c.add_blockref("B", (100, 0))
        m = d.modelspace()
        m.add_blockref("B", (10000, 5000), dxfattribs={"rotation": 90, "xscale": -1})       # 镜像 + 旋转
        m.add_blockref("C", (0, 0), dxfattribs={"rotation": 30, "xscale": 2, "yscale": 2})   # 嵌套 + 旋转 + 缩放
        return d

    def test_mirror_rotation(self):
        g = F.collect_geometry(doc_from_ezdxf(self.doc()))
        lines = [ln[1:] for ln in g["lines"]]
        # 镜像 + 旋转 90°：局部 (1000, 0) → (-1000, 0) → (0, -1000) → 平移 (10000, 4000)
        self.assertIn([10000, 5000, 10000, 4000], lines)
        arc = next(a for a in g["arcs"] if a[1] == 10000 and a[2] == 5000)
        self.assertAlmostEqual(arc[3], 500)
        # 镜像后逆时针方向取反：世界坐标中从 180° 逆时针到 270°
        self.assertAlmostEqual(arc[4] % 360, 180, places=3)
        self.assertAlmostEqual((arc[5] - arc[4]) % 360, 90, places=3)
        t = next(t for t in g["texts"] if t[5] == "AB" and abs(t[0] - 9800) < 2)
        self.assertTrue(near(t[:2], (9800, 5000), 2))                 # 局部 (0, 200) → (0, 200) 镜像不变 → 旋转 90° 得 (-200, 0)
        self.assertAlmostEqual(t[3] % 360, 270, places=3)            # 文字方向：x 轴经镜像、旋转后指向 -y

    def test_nested(self):
        g = F.collect_geometry(doc_from_ezdxf(self.doc()))
        a = math.radians(30)
        p = lambda x, y: (round(2 * (x * math.cos(a) - y * math.sin(a))), round(2 * (x * math.sin(a) + y * math.cos(a))))  # noqa: E731
        want = [*p(100, 0), *p(1100, 0)]
        self.assertTrue(any(all(abs(u - v) <= 1 for u, v in zip(ln[1:], want)) for ln in g["lines"]))
        t = next(t for t in g["texts"] if t[5] == "AB" and abs(t[3] - 30) < 0.01)
        self.assertTrue(near(t[:2], p(100, 200), 2))
        self.assertAlmostEqual(t[2], 200, places=1)                  # 字高随块缩放

    def test_door_quad_mirrored(self):
        d = new_doc()
        d.modelspace().add_blockref("$DorLib2D$00000001", (5000, 0), dxfattribs={"xscale": -900, "yscale": 200, "layer": "WINDOW"})
        w = build_world(doc_from_ezdxf(d))
        q = w.doors[0].quad
        xs, ys = [c[0] for c in q], [c[1] for c in q]
        self.assertLessEqual(max(xs), 5000 + 1000)
        self.assertGreaterEqual(min(xs), 5000 - 1000)
        self.assertLess(max(xs) - 5000, 500)                          # 负缩放：门向 -x 方向展开
        self.assertGreater(5000 - min(xs), 400)

    def test_mtext_and_alignment(self):
        d = ezdxf.new("R2010")
        m = d.modelspace()
        m.add_mtext("第一行\\P第二行", dxfattribs={"insert": (0, 0), "char_height": 100, "attachment_point": 1})
        t = m.add_text("中", height=100)
        t.set_placement((500, 0), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
        g = F.collect_geometry(doc_from_ezdxf(d))
        rows = sorted((x for x in g["texts"] if x[5] in ("第一行", "第二行")), key=lambda x: -x[1])
        self.assertEqual([r[5] for r in rows], ["第一行", "第二行"])     # 格式码去除、按行拆分
        self.assertTrue(near(rows[0][:2], (0, -100), 1))               # 左上附着：首行基线在顶边下一个字高
        self.assertTrue(rows[1][1] < rows[0][1] - 150)
        mid = next(x for x in g["texts"] if x[5] == "中")
        self.assertEqual(mid[4], 1)                                     # 居中对齐


class TestTextLayout(unittest.TestCase):
    """10/22：同一基线上的分段 TEXT 拼成一句，并以 textLength 限定在 CAD 宽度内（浏览器字体比 CAD 字体宽时不再重叠）。"""

    def test_merge_segments_and_keep_columns(self):
        d = ezdxf.new("R2010")
        m = d.modelspace()
        h, x = 300, 0.0
        for seg in ("9、阳台栏杆净高", "1.10m", "。"):          # 天正把一行拆成几段，紧挨着排布
            m.add_text(seg, height=h, dxfattribs={"insert": (x, 0), "width": 0.8})
            x += F.cad_text_width(seg, h, 0.8)
        m.add_text("楼层", height=h, dxfattribs={"insert": (0, -2000)})       # 表格两列：间距大，不拼
        m.add_text("标高", height=h, dxfattribs={"insert": (3000, -2000)})
        g = F.Geometry(F.collect_geometry(doc_from_ezdxf(d)))
        svg = F.render_detail(g, {"bbox": [-500, -3000, 6000, 1000], "marks": []})
        texts = re.findall(r"<text [^>]*>([^<]*)</text>", svg)
        self.assertIn("9、阳台栏杆净高1.10m。", texts)
        self.assertIn("楼层", texts)
        self.assertIn("标高", texts)
        self.assertEqual(len(texts), 3)
        el = re.search(r'<text [^>]*textLength="([\d.]+)" lengthAdjust="spacingAndGlyphs">9、', svg)
        s = F.DETAIL_PX / 6500
        self.assertAlmostEqual(float(el.group(1)), x * s, delta=1.0)        # 整句宽度 = 各段 CAD 宽度之和
        assert_safe_svg(self, svg)


class TestSvgSafety(unittest.TestCase):
    def test_no_script_or_external(self):
        d = ezdxf.new("R2010")
        m = d.modelspace()
        m.add_line((0, 0), (1000, 1000))
        for s in ('<script>alert(1)</script>', '" onload="alert(1)', "javascript:alert(1)", "<image href='http://x/a.png'/>", "&amp; ]]>"):
            m.add_text(s, height=50, dxfattribs={"insert": (100, 100)})
        g = F.Geometry(F.collect_geometry(doc_from_ezdxf(d)))
        svg = F.render_detail(g, {"bbox": [-100, -100, 1100, 1100], "marks": [{"rect": [0, 0, 500, 500]}, {"circle": [800, 800, 50]},
                                                                             {"poly": [[0, 0], [100, 0], [100, 100]]}], "title": "<b>标题</b>"})
        assert_safe_svg(self, svg)
        self.assertIn("&lt;script&gt;", svg)
        base = F.render_sheet_base(g, (-100, -100, 1100, 1100), "全图")
        assert_safe_svg(self, F.overlay_sheet(base, (-100, -100, 1100, 1100), [{"rect": [0, 0, 500, 500]}]))

    def test_size_limit(self):
        d = ezdxf.new("R2010")
        m = d.modelspace()
        for i in range(4000):
            m.add_line((i, 0), (i + 0.5, 0.5))
            m.add_text("文字" * 5, height=0.3, dxfattribs={"insert": (i, 1)})
        g = F.Geometry(F.collect_geometry(doc_from_ezdxf(d)))
        svg = F.render(g, (0, -10, 4000, 10), 900, [], "", 0.0, 0.0, max_bytes=60_000)   # 超限时去掉细小图元与小字
        self.assertLessEqual(len(svg.encode("utf-8")), 60_000)
        with self.assertRaises(F.FigureError) as cm:
            F.render(g, (0, -10, 4000, 10), 900, [{"rect": [0, 0, 1, 1]}] * 3000, "", 0.0, 0.0, max_bytes=20_000)
        self.assertEqual(cm.exception.code, "figure_too_large")


def _inside(box, p, tol=0.0):
    return box[0] - tol <= p[0] <= box[2] + tol and box[1] - tol <= p[1] <= box[3] + tol


def _in_poly(poly, p, tol=60.0):
    xs, ys = [c[0] for c in poly], [c[1] for c in poly]
    return min(xs) - tol <= p[0] <= max(xs) + tol and min(ys) - tol <= p[1] <= max(ys) + tol


@unittest.skipUnless(libredwg.available() and DEV.exists(), "本机没有 LibreDWG 或开发集原图")
class TestDevDrawings(unittest.TestCase):
    """开发集原图：抽查门、梯段、踏步标注、楼层的标注与截取范围（标注取对象实际坐标）。"""

    @classmethod
    def setUpClass(cls):
        from drawing.pipeline import analyze
        from drawing.rules import run_rules
        from drawing.rules.common import Premise
        from drawing.worker import compact
        cls.cases = {}
        for name in ("示例图纸 D3", "示例图纸 D1"):
            src = DEV / name
            if not src.exists():
                continue
            gp = Path(_tmp) / f"{src.stem}.geom.json.gz"
            a = analyze(str(src), geometry_out=str(gp))
            res = compact(a, run_rules(a, Premise(stair_type="公共")))
            cls.cases[name] = (a, res, F.load_geometry(gp))

    def items(self, res, prefix):
        return [it for r in res["rules"] for it in r["items"] if it.get("figures") and (it.get("object_id") or "").startswith(prefix)]

    def check_figs(self, it, g, point_in_mark):
        det, sh = it["figures"]
        self.assertEqual((det["kind"], sh["kind"]), ("detail", "sheet"))
        mb = F._mark_box(det["marks"])
        self.assertTrue(_inside(det["bbox"], (mb[0], mb[1])) and _inside(det["bbox"], (mb[2], mb[3])), "局部图应包含标注范围")
        self.assertEqual(sh["marks"][0]["rect"], det["bbox"])                       # 全图上的红框 = 局部图范围
        if sh["bbox"]:
            c = ((det["bbox"][0] + det["bbox"][2]) / 2, (det["bbox"][1] + det["bbox"][3]) / 2)
            self.assertTrue(_inside(sh["bbox"], c), "局部图应位于所在图纸内")
        loc = it.get("location") or {}
        if point_in_mark and loc.get("x") is not None:
            self.assertTrue(point_in_mark(det["marks"], (loc["x"], loc["y"])), f"{it['item']} 的对象坐标不在标注范围内")
        svg = F.render_detail(g, det)
        assert_safe_svg(self, svg)
        self.assertIn('stroke="#e60000"', svg)
        base = F.render_sheet_base(g, sh["bbox"] or g.extent(), sh["title"])
        ov = F.overlay_sheet(base, sh["bbox"] or g.extent(), sh["marks"])
        m = re.search(r'<rect x="([\d.-]+)" y="([\d.-]+)" width="([\d.]+)" height="([\d.]+)" fill="none" stroke="#e60000"', ov)
        box = sh["bbox"] or g.extent()
        s = F.SHEET_PX / max(box[2] - box[0], box[3] - box[1])
        self.assertAlmostEqual(float(m.group(1)), (det["bbox"][0] - box[0]) * s, delta=0.2)   # 红框换算到 SVG（y 轴翻转）
        self.assertAlmostEqual(float(m.group(2)), (box[3] - det["bbox"][3]) * s, delta=0.2)

    def test_doors(self):
        for name, (a, res, g) in self.cases.items():
            its = self.items(res, "door-")
            self.assertTrue(its, name)
            for it in its[:5]:
                self.check_figs(it, g, lambda marks, p: any(_in_poly(mk["poly"], p) for mk in marks if "poly" in mk))

    def test_stairs_and_step_dims(self):
        seen = set()
        for name, (a, res, g) in self.cases.items():
            for pre in ("stair-", "stepdim-"):
                for it in self.items(res, pre)[:3]:
                    seen.add(pre)
                    self.check_figs(it, g, (lambda marks, p: any(_inside(mk["rect"], p, 50) for mk in marks if "rect" in mk))
                                    if pre == "stepdim-" else None)
                    if pre == "stair-":       # 梯段：标注为踏步线范围，且位于楼梯线段组范围内
                        st = next(s for s in a["stairs"]["stairs"] if s["object_id"] == it["object_id"])
                        for mk in it["figures"][0]["marks"]:
                            self.assertTrue(_inside(st["box"], mk["rect"][:2], 1) and _inside(st["box"], mk["rect"][2:], 1))
        self.assertEqual(seen, {"stair-", "stepdim-"})

    def test_floors(self):
        a, res, g = self.cases["示例图纸 D3"]
        its = self.items(res, "floor-")
        self.assertTrue(its)
        for it in its:
            anc = a["levels"]["floor_anchors"][it["object_id"].split("-")[1]]
            self.check_figs(it, g, None)
            if anc["basis"] == "楼层标高表":
                self.assertTrue(_inside(anc["box"], (anc["location"]["x"], anc["location"]["y"]), 1))


class TestFloorMarks(unittest.TestCase):
    """R1 层高的局部图同时圈出参与相减的本层与上一层标高（顶层为屋面）（10/22）。"""

    def test_two_rows(self):
        from tests.unit.drawing_fixtures.builder import floor_table, run, title
        d = new_doc()
        m = d.modelspace()
        title(m, "一层平面图 1:100", 0, -4000)
        floor_table(m, 30000, 0, [("1", "±0.000"), ("2", "2.900"), ("3", "5.800"), ("屋面", "8.700")])
        a, _ = run(d)
        anc = a["levels"]["floor_anchors"]
        loc = F.Locator(a)
        for f, up in (("1", "2"), ("2", "3"), ("3", "roof")):
            sp = loc.spec({"object_id": f"floor-{f}", "item": f"{f} 层", "location": {}})
            rects = [mk["rect"] for mk in sp["detail"]["marks"]]
            self.assertEqual(rects, [anc[f]["box"], anc[up]["box"]], f)
            mb = F._mark_box(sp["detail"]["marks"])
            box = sp["detail"]["bbox"]
            self.assertTrue(box[0] <= mb[0] and box[1] <= mb[1] and box[2] >= mb[2] and box[3] >= mb[3])
        self.assertEqual(anc["roof"]["basis"], "楼层标高表（屋面）")


class TestFigureApi(unittest.TestCase):
    def setUp(self):
        auth.init()
        drawing_api.init()
        drawing_api._geom_cache.clear()
        self.c = TestClient(app)
        import secrets
        u = f"u_{secrets.token_hex(4)}"
        inv = auth.create_user(u, "test-pass-123", secq="问题", secq_answer="答案")
        self.c.post("/api/auth/login", json={"username": u, "password": "test-pass-123"})
        self.code = inv["uid"]
        with mock.patch.object(drawing_api, "run_in_child", side_effect=fake_run_in_child):
            self.tid = self.c.post("/api/drawing/check", files={"file": ("a.dwg", b"AC1018" + b"\0" * 200)},
                                   data={"stair_type": "公共"}).json()["task_id"]
            t0 = time.time()
            while time.time() - t0 < 10:
                d = self.c.get(f"/api/drawing/check/{self.tid}").json()
                if d["status"] == "done":
                    break
                time.sleep(0.05)
        self.d = d

    def figs(self):
        return [f for r in self.d["result"]["rules"] for it in r["items"] for f in it.get("figures") or []]

    def test_fields_and_svg(self):
        res = self.d["result"]
        r4 = next(r for r in res["rules"] if r["id"] == "R4")
        it = r4["items"][0]
        self.assertEqual([f["kind"] for f in it["figures"]], ["detail", "sheet"])
        f = it["figures"][0]
        self.assertEqual(f["url"], f"/api/drawing/check/{self.tid}/figures/{f['figure_id']}.svg")
        self.assertEqual(set(f) >= {"figure_id", "kind", "url", "title", "bbox"}, True)
        iss = next(i for i in res["issues"] if i["rule_id"] == "R4")
        self.assertEqual(iss["members"][0]["figures"][0]["figure_id"], f["figure_id"])          # 合并项成员各有定位图
        every = [g for x in [i for r_ in res["rules"] for i in r_["items"]] + res["issues"]
                 + [m for i in res["issues"] for m in i.get("members") or []] for g in x.get("figures") or []]
        self.assertTrue(every)
        for g in every:                                         # 10/22：每一处 figures（含合并项成员）都带 url
            self.assertEqual(g.get("url"), f"/api/drawing/check/{self.tid}/figures/{g['figure_id']}.svg")
        nothing = next(i for r in res["rules"] for i in r["items"] if i["item"] == "整体" and i["status"] == "需核对")
        self.assertEqual((nothing["figures"], nothing["figure_error"]), ([], "该项没有可在图上标出的对象"))
        r = self.c.get(f["url"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/svg+xml")
        self.assertIn("script-src 'none'", r.headers["content-security-policy"])
        assert_safe_svg(self, r.text)

    def test_on_demand_and_cache(self):
        figdir = drawing_api._task_dir(self.tid) / "figures"
        self.assertFalse(figdir.exists())                              # 检查完成时只记录参数，不生成图片
        det = [f for f in self.figs() if f["kind"] == "detail"][0]
        svg1, hit1 = drawing_api.figure_svg(self.tid, self.code, det["figure_id"])
        svg2, hit2 = drawing_api.figure_svg(self.tid, self.code, det["figure_id"])
        self.assertEqual((hit1, hit2, svg1 == svg2), (False, True, True))
        sheets = list({f["figure_id"]: f for f in self.figs() if f["kind"] == "sheet"}.values())
        self.assertGreaterEqual(len(sheets), 2)
        drawing_api.figure_svg(self.tid, self.code, sheets[0]["figure_id"])
        bases = list(figdir.glob("sheet-*.base"))
        self.assertEqual(len(bases), 1)                                # 每张图纸的底图只生成一次
        mt = bases[0].stat().st_mtime_ns
        s2, hit = drawing_api.figure_svg(self.tid, self.code, sheets[1]["figure_id"])
        self.assertFalse(hit)
        self.assertEqual(bases[0].stat().st_mtime_ns, mt)              # 其他检查项只叠加自己的红框
        self.assertIn('stroke="#e60000"', s2)
        # 重新检查：几何不变，定位图编号不变、沿用缓存
        corr = {"building": {"storey_heights": {"2": 3.0}}}
        d2 = self.c.post(f"/api/drawing/check/{self.tid}/recheck", json=corr).json()
        ids2 = {f["figure_id"] for r in d2["result"]["rules"] for it in r["items"] for f in it.get("figures") or []}
        self.assertIn(det["figure_id"], ids2)
        self.assertTrue(drawing_api.figure_svg(self.tid, self.code, det["figure_id"])[1])

    def test_owner_expired_and_cleanup(self):
        det = [f for f in self.figs() if f["kind"] == "detail"][0]
        import secrets
        other = TestClient(app)
        u2 = f"u_{secrets.token_hex(4)}"
        auth.create_user(u2, "test-pass-123", secq="问题", secq_answer="答案")
        other.post("/api/auth/login", json={"username": u2, "password": "test-pass-123"})
        r = other.get(det["url"])
        self.assertEqual((r.status_code, r.json()["code"]), (404, "task_not_found"))
        self.assertEqual(self.c.get(f"/api/drawing/check/{self.tid}/figures/zzz.svg").status_code, 404)
        self.assertEqual(TestClient(app).get(det["url"]).status_code, 401)
        self.assertEqual(self.c.get(det["url"]).status_code, 200)
        figdir = drawing_api._task_dir(self.tid) / "figures"
        self.assertTrue(figdir.exists())
        from agent import store
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, self.tid))
            drawing_api.cleanup()
            self.assertFalse(figdir.exists())                              # 到期：缓存随图纸一起删除
            self.assertNotIn(self.tid, drawing_api._geom_cache)
            r = self.c.get(det["url"])
            self.assertEqual((r.status_code, r.json()["code"]), (410, "expired"))

    def test_missing_geometry(self):
        det = [f for f in self.figs() if f["kind"] == "detail"][0]
        (drawing_api._task_dir(self.tid) / F.GEOM_FILE).unlink()
        drawing_api._geom_cache.clear()
        r = self.c.get(det["url"])
        self.assertEqual((r.status_code, r.json()["code"]), (404, "figure_unavailable"))


if __name__ == "__main__":
    unittest.main()


class TestAdminDrawingView(TestFigureApi):
    """管理员只读查看图纸结果与定位图（10/22）：结构同用户接口、仅管理员可用、到期 410。"""

    def admin(self):
        from agent import admin
        admin.init()
        name = f"boss{time.time_ns()}"
        admin.create_admin(name, "correct-horse-1")
        c = TestClient(app)
        self.assertEqual(c.post("/api/admin/login", json={"username": name, "password": "correct-horse-1"}).status_code, 200)
        return c

    def test_admin_view(self):
        a = self.admin()
        d = a.get(f"/api/admin/drawing/check/{self.tid}").json()
        user = self.c.get(f"/api/drawing/check/{self.tid}").json()
        self.assertEqual(set(d) | {"quota"}, set(user))                               # 结构同用户接口（不含额度）
        self.assertEqual(d["result"]["summary"], user["result"]["summary"])
        figs = [f for r in d["result"]["rules"] for it in r["items"] for f in it.get("figures") or []]
        self.assertTrue(all(f["url"].startswith(f"/api/admin/drawing/check/{self.tid}/figures/") for f in figs))
        r = a.get(figs[0]["url"])
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/svg+xml"))
        self.assertIn("script-src 'none'", r.headers["content-security-policy"])
        self.assertEqual(a.get(f"/api/admin/drawing/check/{self.tid}?version=0").json()["version"], 0)
        self.assertEqual(a.get("/api/admin/drawing/check/nope").status_code, 404)
        # 仅管理员可用：用户的登录 Cookie 与未登录都不行
        self.assertIn(self.c.get(f"/api/admin/drawing/check/{self.tid}").status_code, (401, 403))
        self.assertIn(TestClient(app).get(figs[0]["url"]).status_code, (401, 403))
        # 到期删除后 410，附说明与统计信息
        from agent import store
        with mock.patch.dict(os.environ, {"DRAWING_RETENTION_HOURS": "24"}):
            with store._lock, store._conn() as c:
                c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 48 * 3600, self.tid))
            drawing_api.cleanup()
            r = a.get(f"/api/admin/drawing/check/{self.tid}")          # V0.5：图纸文件已删，检查结果保留 7 天，仍可查看
            self.assertEqual((r.status_code, r.json()["files_expired"]), (200, True))
            r = a.get(figs[0]["url"])
            self.assertEqual((r.status_code, r.json()["detail"]), (410, "图纸已按保留期删除，仅保留统计信息"))
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET finished_at=? WHERE task_id=?", (time.time() - 8 * 86400, self.tid))
        drawing_api.cleanup()
        r = a.get(f"/api/admin/drawing/check/{self.tid}")
        self.assertEqual(r.status_code, 410)
        self.assertEqual((r.json()["code"], r.json()["detail"]), ("expired", "图纸已按保留期删除，仅保留统计信息"))
        self.assertEqual(r.json()["file_name"], "a.dwg")
