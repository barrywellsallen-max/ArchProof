# -*- coding: utf-8 -*-
"""用 ezdxf 构造模仿天正 T3 导出图的小型 DXF 夹具（不依赖真实图纸）。

约定与 T3 导出图一致：门块 $DorLib2D$xxxx（块内宽 1、X 缩放 = 门宽 mm）、编号属性 A 在 WINDOW_TEXT 图层、
墙线 WALL、楼梯线 STAIR、标注 PUB_DIM（踏步写成改写文字）、文字 PUB_TEXT、图名在图下方并带比例。
"""
import ezdxf

from drawing.dxfmodel import read_result_from_ezdxf
from drawing.pipeline import analyze
from drawing.rules import run_rules
from drawing.rules.common import Premise

LAYERS = ["WALL", "WINDOW", "WINDOW_TEXT", "STAIR", "PUB_TEXT", "PUB_DIM", "AXIS", "DIM_ELEV", "EVTR"]


def new_doc():
    doc = ezdxf.new("R2010", setup=True)
    for name in LAYERS:
        doc.layers.add(name)
    # 单扇平开门：开启弧半径 0.975（与 T3 $DorLib2D$00000001 相同）
    b = doc.blocks.new("$DorLib2D$00000001")
    b.add_line((0.45, 0), (0.5, 0))
    b.add_arc((0.47, 0), 0.975, 90, 180)
    b.add_attdef("A", (0, 0.6), dxfattribs={"layer": "WINDOW_TEXT"})
    # 双扇平开门
    b = doc.blocks.new("$DorLib2D$00000002")
    b.add_arc((-0.49, 0), 0.487, 0, 90)
    b.add_arc((0.49, 0), 0.487, 90, 180)
    # 子母门：单扇宽 0.25、0.75
    b = doc.blocks.new("$DorLib2D$00000225")
    b.add_arc((-0.5, 0), 0.251, 0, 90)
    b.add_arc((0.5, 0), 0.755, 90, 180)
    w = doc.blocks.new("$WinLib2D$00000001")
    w.add_line((-0.5, 0), (0.5, 0))
    return doc


def title(msp, text, x, y, h=500):
    msp.add_text(text, height=h, dxfattribs={"layer": "PUB_TEXT", "insert": (x, y)})


def text(msp, s, x, y, h=300, layer="PUB_TEXT"):
    msp.add_text(s, height=h, dxfattribs={"layer": layer, "insert": (x, y)})


def door(msp, x, y, width, code=None, angle=0.0, block="$DorLib2D$00000001", thick=200):
    ins = msp.add_blockref(block, (x, y), dxfattribs={"xscale": width, "yscale": thick, "rotation": angle, "layer": "WINDOW"})
    if code is not None:
        ins.add_attrib("A", code, (x, y + 300), dxfattribs={"layer": "WINDOW_TEXT", "height": 250})
    return ins


def wall(msp, a, b):
    msp.add_line(a, b, dxfattribs={"layer": "WALL"})


def stair_lines(msp, x0, y0, n, spacing, length):
    """n 根竖向踏步线（沿 X 方向等距），线长 = 梯段宽图面值。"""
    for i in range(n):
        msp.add_line((x0 + i * spacing, y0), (x0 + i * spacing, y0 + length), dxfattribs={"layer": "STAIR"})


def step_dim(msp, p1, p2, override, distance=600):
    d = msp.add_aligned_dim(p1=p1, p2=p2, distance=distance, text=override, dxfattribs={"layer": "PUB_DIM"})
    d.render()
    return d


def plain_dim(msp, p1, p2, distance=600):
    d = msp.add_aligned_dim(p1=p1, p2=p2, distance=distance, dxfattribs={"layer": "PUB_DIM"})
    d.render()
    return d


def floor_table(msp, x, y, rows, h=300):
    """楼层标高表：rows = [(层号文字, 标高文字)]。"""
    text(msp, "楼层", x, y, h)
    text(msp, "标高", x + 1200, y, h)
    for i, (f, e) in enumerate(rows):
        text(msp, f, x, y - (i + 1) * 600, h)
        text(msp, e, x + 1200, y - (i + 1) * 600, h)


def run(doc, **premise):
    rr = read_result_from_ezdxf(doc)
    a = analyze(None, rr=rr)
    return a, run_rules(a, Premise(**premise))


def rule(result, rid):
    return next(r for r in result["rules"] if r["id"] == rid)


def sample_doc():
    """接口与对话测试用的样例图：楼层标高表（层高 2.90 m，R1 问题）、一樘 700 宽卧室门（R4 问题）、一部公共楼梯。"""
    d = new_doc()
    m = d.modelspace()
    title(m, "一层平面图 1:100", 0, -4000)
    door(m, 0, 0, 700)
    text(m, "卧室", 0, 1500)
    text(m, "起居室", 0, -1500)
    stair_lines(m, 10000, 0, 9, 260, 1300)
    step_dim(m, (10000, 1300), (10000 + 260 * 8, 1300), "260X8=2080")
    floor_table(m, 30000, 0, [("1", "±0.000"), ("2", "2.900"), ("3", "5.800"), ("屋面", "8.700")])
    return d


def fake_run_in_child(dwg_path, premise, work, timeout, plan_ai=False, doc_factory=sample_doc):
    """替代 agent.drawing_api.run_in_child：用 ezdxf 样例图走真实的读图、规则与结果精简流程，并像子进程一样保存读图明细。"""
    import json
    from pathlib import Path
    from drawing.figures import GEOM_FILE
    from drawing.worker import judge
    a = analyze(None, rr=read_result_from_ezdxf(doc_factory()), geometry_out=str(Path(work) / GEOM_FILE))
    text = json.dumps(a, ensure_ascii=False, default=str)
    (Path(work) / "analysis.json").write_text(text, encoding="utf-8")
    return {"ok": True, "result": judge(text, premise)[0], "whole_status": a["whole"]["status"], "seconds": 0.1}   # 与子进程同一判定入口


# ---------------- 平面模型夹具（10/29，R8 / R11 / R4 接入平面模型）----------------
def wall2(msp, a, b, done, t=200, piece=500):
    """双线墙（墙厚 t，按中心线），每条线切成 piece 长的小段（平面模型要求墙线 ≥ 50 段）。done：已画的边，避免重复。"""
    key = tuple(sorted((tuple(a), tuple(b))))
    if key in done:
        return
    done.add(key)
    (x0, y0), (x1, y1) = a, b
    L = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    nx, ny = -uy * t / 2, ux * t / 2
    n = max(1, round(L / piece))
    for s in (1, -1):
        for i in range(n):
            p = (x0 + ux * L * i / n + s * nx, y0 + uy * L * i / n + s * ny)
            q = (x0 + ux * L * (i + 1) / n + s * nx, y0 + uy * L * (i + 1) / n + s * ny)
            msp.add_line(p, q, dxfattribs={"layer": "WALL"})


def fixture_block(doc, name, w=400, l=700):
    if name not in doc.blocks:
        b = doc.blocks.new(name)
        b.add_lwpolyline([(0, 0), (w, 0), (w, l), (0, l)], close=True)
    return name


def apartment(rooms, doors, fixtures=(), title_text="标准层平面图 1:100", labels=(), door_thick=200):
    """rooms：[(名称或 None, (x0, y0, x1, y1))]，按墙中心线；doors：[(x, y, 宽 mm, "h" | "v")]（门中心在墙中心线上，
    h = 门在水平墙上）；fixtures：[(块名, x, y)]；labels：[(文字, x, y)]（家具图层上的标注，如尺寸标注"1800x2000"）。"""
    d = new_doc()
    d.layers.add("A-家具")
    m = d.modelspace()
    done = set()
    for _, (x0, y0, x1, y1) in rooms:
        for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x0, y1), (x1, y1)), ((x0, y0), (x0, y1))):
            wall2(m, a, b, done)
    for name, (x0, y0, x1, y1) in rooms:
        for i, s in enumerate((name or "").split("/")):        # "客厅/餐厅"：同一房间内的两个房间名（开敞空间）
            if s:
                text(m, s, (x0 + x1) / 2 - 300, (y0 + y1) / 2 - i * 600)
    for x, y, w, o in doors:
        door(m, x, y, w, angle=0.0 if o == "h" else 90.0, thick=door_thick)
    for name, x, y in fixtures:
        m.add_blockref(fixture_block(d, name), (x, y), dxfattribs={"layer": "A-家具"})
    for s, x, y in labels:
        text(m, s, x, y, h=150, layer="A-家具")
    ys = [r[1][1] for r in rooms]
    title(m, title_text, min(r[1][0] for r in rooms), min(ys) - 2500)
    return d
