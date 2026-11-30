# -*- coding: utf-8 -*-
"""由 ezdxf 文档建立统一图元模型（drawing.model.Doc），供单元测试夹具使用。

线上读图走 LibreDWG JSON（drawing/reader.py）；本模块让用 ezdxf 构造的小型 DXF 夹具走同一套
展开、切分、提取与规则代码，不依赖真实图纸与 LibreDWG。
"""
import math

from drawing.model import BlockDef, Doc, Ent, plain_text
from drawing.reader import ReadResult


def _p(v):
    return (float(v[0]), float(v[1])) if v is not None else None


def _ent(e):
    x = _make(e)
    if x is not None:
        x.handle = (e.dxf.handle or None) and e.dxf.handle.upper()
        for t, a in zip(x.attribs, getattr(e, "attribs", [])):
            t.handle = (a.dxf.handle or None) and a.dxf.handle.upper()
    return x


def _make(e):
    k = e.dxftype()
    lay = e.dxf.get("layer", "0")
    if k == "TEXT":
        x = Ent(kind="TEXT", layer=lay, p=_p(e.dxf.insert), height=e.dxf.get("height", 2.5),
                rotation=math.radians(e.dxf.get("rotation", 0.0)))
        x.text_raw = e.dxf.text
        x.text = plain_text("TEXT", e.dxf.text)
        x.text_status = "ok" if x.text.strip() else "empty"
        x.halign, x.valign = e.dxf.get("halign", 0), e.dxf.get("valign", 0)
        x.p_align = _p(e.dxf.get("align_point")) if e.dxf.hasattr("align_point") else None
        x.width_factor = e.dxf.get("width", 1.0)
        return x
    if k == "MTEXT":
        x = Ent(kind="MTEXT", layer=lay, p=_p(e.dxf.insert), height=e.dxf.get("char_height", 2.5))
        x.text_raw = e.text
        x.text = plain_text("MTEXT", e.text)
        x.text_status = "ok" if x.text.strip() else "empty"
        x.attach = e.dxf.get("attachment_point", 1)
        x.xdir_rot = math.radians(e.dxf.get("rotation", 0.0))
        x.rect_w = e.dxf.get("width", 0.0)
        return x
    if k == "INSERT":
        x = Ent(kind="INSERT", layer=lay, p=_p(e.dxf.insert), name=e.dxf.name, block_ref=e.dxf.name,
                scale=(e.dxf.get("xscale", 1.0), e.dxf.get("yscale", 1.0)), rotation=math.radians(e.dxf.get("rotation", 0.0)))
        for a in e.attribs:
            t = Ent(kind="ATTRIB", layer=a.dxf.get("layer", "0"), p=_p(a.dxf.insert), height=a.dxf.get("height", 2.5),
                    tag=a.dxf.tag, space="attrib")
            t.text_raw = a.dxf.text
            t.text = a.dxf.text
            t.text_status = "ok" if a.dxf.text.strip() else "empty"
            x.attribs.append(t)
        return x
    if k == "LINE":
        return Ent(kind="LINE", layer=lay, p=_p(e.dxf.start), p2=_p(e.dxf.end))
    if k == "LWPOLYLINE":
        pts = list(e.get_points("xyb"))
        return Ent(kind="LWPOLYLINE", layer=lay, points=[(float(a), float(b)) for a, b, _ in pts], closed=e.closed,
                   bulges=[float(bg) for _, _, bg in pts])
    if k in ("ARC", "CIRCLE"):
        x = Ent(kind=k, layer=lay, p=_p(e.dxf.center), radius=e.dxf.radius)
        if k == "ARC":
            x.points = [(math.radians(e.dxf.start_angle), math.radians(e.dxf.end_angle))]
        return x
    if k == "DIMENSION":
        d2, d3 = _p(e.dxf.get("defpoint2")), _p(e.dxf.get("defpoint3"))
        mid = _p(e.dxf.get("text_midpoint")) if e.dxf.hasattr("text_midpoint") else None
        if mid is None and d2 and d3:
            mid = ((d2[0] + d3[0]) / 2, (d2[1] + d3[1]) / 2)
        x = Ent(kind="DIMENSION_ALIGNED", layer=lay, p=mid,
                dim_pts=(_p(e.dxf.get("defpoint2")), _p(e.dxf.get("defpoint3")), _p(e.dxf.get("defpoint"))),
                name=e.dxf.get("geometry", ""), block_ref=e.dxf.get("geometry", ""))
        try:
            x.measurement = float(e.get_measurement())
        except Exception:  # noqa: BLE001
            x.measurement = None
        t = e.dxf.get("text", "")
        t = "" if t == "<>" else t
        x.text_raw, x.text, x.text_status = t, t, ("ok" if t else "empty")
        return x
    return None


def doc_from_ezdxf(dxf):
    doc = Doc.__new__(Doc)
    doc.jd, doc.names, doc.name_stats = None, {}, {"fixed": 0, "unresolved": 0}
    doc.layers = {l.dxf.name: l.dxf.name for l in dxf.layers}
    doc.blocks, doc.model, doc.paper, doc.proxies, doc.orphans = {}, [], [], [], []
    doc.unowned, doc.trust_text = 0, True
    for blk in dxf.blocks:
        if blk.name.lower().startswith(("*model_space", "*paper_space")):
            continue
        b = BlockDef(name=blk.name, ref=blk.name, base=_p(blk.block.dxf.get("base_point", (0, 0))))
        for e in blk:
            x = _ent(e)
            if x is not None:
                x.block = blk.name
                b.ents.append(x)
        doc.blocks[blk.name] = b
    for e in dxf.modelspace():
        x = _ent(e)
        if x is not None:
            x.space = "model"
            doc.model.append(x)
    return doc


def read_result_from_ezdxf(dxf, name="fixture.dxf"):
    rr = ReadResult(file_name=name, version="DXF", doc=doc_from_ezdxf(dxf), path_used="ezdxf（测试夹具）")
    rr.text_stats = {"ok": 1}
    return rr
