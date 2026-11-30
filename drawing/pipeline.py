# -*- coding: utf-8 -*-
"""读图层总入口：读取 → 整图检查 → 展开 → 切分 → 结构化提取。输出可 JSON 序列化的字典。"""
import time

from drawing.extract.doors import extract_doors
from drawing.extract.elevators import extract_elevators
from drawing.extract.levels import extract_levels
from drawing.extract.notes import extract_facts, extract_rails
from drawing.extract.stairs import extract_stairs
from drawing.reader import read_dwg
from drawing.scale import view_scales
from drawing.sheets import build_layout
from drawing.texts import build_paragraphs
from drawing.whole import whole_checks
from drawing.world import build_world


def read_summary(rr):
    return {"file": rr.file_name, "dwg_version": rr.version, "path_used": rr.path_used, "seconds_read": rr.seconds,
            "counts": rr.counts, "text_stats": rr.text_stats, "ref_stats": rr.ref_stats,
            "json_bad_numbers": rr.json_bad_numbers, "handles_restored": rr.handles_restored,
            "issues": rr.issues, "notes": rr.notes, "hidden_stats": rr.hidden_stats,
            "tools": [{"tool": r.tool, "ok": r.ok, "seconds": r.seconds, "timeout": r.timeout,
                       "block_header_errors": r.log_counts.get("block_header_errors", 0),
                       "error_lines": r.log_counts.get("error_lines", 0)} for r in rr.runs]}


def _view(v, scales):
    sc = scales.get(id(v), {})
    return {"title": v.title, "type": v.type, "kind": v.kind, "floors": v.floors, "detail": v.detail,
            "scale": v.scale, "k": sc.get("k"), "k_source": sc.get("source", ""), "k_note": sc.get("note", "")}


def analyze(path, rr=None, geometry_out=None, plan=True, plan_ai=None, on_stage=None, overrides=None):
    """on_stage(key)：阶段钩子（前端打磨 11/08，等待页的分步进度用，只用于显示、不改流程）：平面模型开始前调用 on_stage("plan")。
    geometry_out：给出时把绘图几何写入该文件（定位图用，drawing/figures.py；10/22）。
    plan：读图完成后运行平面模型（drawing/plan/，10/29 接入），复用已读取的图元，结果写进 out["plan"]；
    超时或出错时 out["plan"]["status"] 为"超时""出错"，不影响其他读图结果。
    平面模型之后运行疏散模型（drawing/egress/，V0.3 接入），复用已读图元与平面模型结果，写进 out["egress"]；超时或出错同样只影响 R13–R16。"""
    t0 = time.time()
    rr = rr or read_dwg(path)
    out = {"read": read_summary(rr)}
    if rr.doc is None:
        out["whole"] = whole_checks(rr, None)
        out["seconds"] = round(time.time() - t0, 2)
        return out
    world = build_world(rr.doc)
    out["whole"] = whole_checks(rr, world)
    out["extent"] = [round(v) for v in world.extent] if world.extent else None
    if geometry_out:
        from drawing.figures import collect_geometry, save_geometry
        tg = time.time()
        geom = collect_geometry(rr.doc)
        save_geometry(geom, geometry_out)
        out["geometry"] = {"seconds": round(time.time() - tg, 2), "lines": len(geom["lines"]), "arcs": len(geom["arcs"]),
                           "circles": len(geom["circles"]), "texts": len(geom["texts"]), "stats": geom["stats"]}
    layout = build_layout(world)
    scales = view_scales(world, layout)
    out["layout"] = {"note": layout.note,
                     "sheets": [{"idx": s.idx, "name": s.name, "number": s.number, "source": s.source,
                                 "box": [round(v) for v in s.box],
                                 "views": [_view(v, scales) for v in s.views]}
                                for s in layout.sheets],
                     "views_without_sheet": [_view(v, scales) for v in layout.views if v.sheet is None]}
    paras = build_paragraphs(world.texts)
    facts = extract_facts(paras, layout.where)
    out["levels"] = extract_levels(world, layout, facts)
    out["doors"] = extract_doors(world, layout, rr.doc.blocks)
    out["stairs"] = extract_stairs(world, layout, scales)
    out["elevators"] = extract_elevators(world, layout, out["stairs"]["stairs"])
    out["rails"] = extract_rails(paras, layout.where, world)
    from drawing.extract.tables import extract_tables
    out["tables"] = extract_tables(world, layout, out["doors"])      # 门窗表、面积表、房间面积文字、平面门窗编号（图纸一致性，10/30）
    if plan:
        if on_stage:
            on_stage("plan")
        from drawing.plan.integrate import run_plan
        from drawing.egress.integrate import run_egress
        keep = {}
        out["plan"] = run_plan(path, rr, world, layout, out["doors"], keep=keep, ai=plan_ai, overrides=overrides)
        if out["plan"].get("boundary_errors"):               # 边界修改不合规（任务 ⑤b）：不再建疏散模型，由调用方返回 422
            out["egress"] = {"status": "未建模", "reason": "边界修改不合规", "views": []}
        else:
            out["egress"] = run_egress(out, keep.get("drawings") or [], overrides=overrides)
    out["world_stats"] = {"texts": len(world.texts), "inserts": len(world.inserts), "doors": len(world.doors),
                          "windows": len(world.windows), "dims": len(world.dims), "wall_segments": len(world.wall_segs),
                          "stair_segments": len(world.stair_segs), "evtr_segments": len(world.evtr_segs),
                          "paragraphs": len(paras), **world.walk_stats}
    out["seconds"] = round(time.time() - t0, 2)
    return out
