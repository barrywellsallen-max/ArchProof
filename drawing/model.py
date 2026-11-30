# -*- coding: utf-8 -*-
"""统一的图元模型：由 JSON 建立图元与块结构，文字由多路来源合并，块嵌套展开到世界坐标。"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from drawing import config
from drawing.dwgjson import JsonDoc, decode_cad_escapes, pt

TEXT_KINDS = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}
DIM_KINDS = {"DIMENSION_ALIGNED", "DIMENSION_LINEAR", "DIMENSION_ROTATED", "DIMENSION_ANG2LN", "DIMENSION_ANG3PT",
             "DIMENSION_RADIUS", "DIMENSION_DIAMETER", "DIMENSION_ORDINATE"}
OWNER_KINDS = {"BLOCK_HEADER", "INSERT", "MINSERT", "POLYLINE_2D", "POLYLINE_3D", "POLYLINE_PFACE", "POLYLINE_MESH"}
SKIP_KINDS = {"BLOCK", "ENDBLK", "SEQEND"}


@dataclass
class Ent:
    kind: str
    layer: str = ""
    space: str = "block"          # model / paper / block
    block: str = ""               # 所在块名（space=block 时）
    p: tuple | None = None        # 插入点 / 文字位置 / 圆心 / 尺寸文字中点
    p2: tuple | None = None       # 直线终点
    points: list = field(default_factory=list)
    closed: bool = False
    radius: float | None = None
    height: float | None = None
    rotation: float = 0.0
    text: str | None = None       # 文字内容（已解码、已去除格式码）；None = 解码失败
    text_raw: str | None = None
    text_status: str = ""         # ok / merged / empty / fail（仅文字类与尺寸）
    text_source: str = ""
    tag: str = ""                 # ATTRIB 标记
    name: str = ""                # INSERT 的块名（显示用）
    block_ref: object = None      # INSERT 指向的块定义键（真实句柄；块名可能被截断撞名，不能用名字索引）
    scale: tuple = (1.0, 1.0)
    mirror: bool = False          # 拉伸方向 z<0（镜像）
    attribs: list = field(default_factory=list)
    measurement: float | None = None
    dim_pts: tuple = ()           # 尺寸：(xline1, xline2, def_pt)
    class_name: str = ""          # 代理图元的类名
    key: tuple = ()               # 文字匹配键（块名, 类型, x, y）
    # ---- 以下只用于定位图绘制（drawing/figures.py，10/22），不参与识别 ----
    bulges: list = field(default_factory=list)   # 多段线各顶点的凸度（圆弧段）
    bulge: float = 0.0            # VERTEX 的凸度
    halign: int = 0               # TEXT / ATTRIB 水平对齐：0 左 1 中 2 右 3 对齐 4 中间 5 布满
    valign: int = 0               # 垂直对齐：0 基线 1 底 2 中 3 顶
    p_align: tuple | None = None  # 对齐点（非默认对齐时文字以此为准）
    width_factor: float = 1.0
    attach: int = 0               # MTEXT 附着点 1–9（左上 … 右下）
    xdir_rot: float = 0.0         # MTEXT 的方向角（由 x_axis_dir 计算；rotation 字段对 MTEXT 无效）
    rect_w: float = 0.0           # MTEXT 参考框宽度（自动换行）
    invisible: bool = False       # ATTRIB 不可见（属性标志 flags 第 0 位）
    hidden: str = ""              # CAD 中不显示的原因（图元不可见 / 图层关闭 / 图层冻结）；空 = 显示
    handle: str | None = None     # DWG 句柄（十六进制大写）；句柄还原失败时为 None（V0.2.5，供修订脚本对应 CAD 图元）


@dataclass
class BlockDef:
    name: str
    ref: object = None
    base: tuple = (0.0, 0.0)
    ents: list = field(default_factory=list)
    true_name: str = ""     # 动态块的原始块名（V0.2.1，洁具识别）：匿名块 *U 经 AcDbBlockRepBTag 指向的动态块定义上 AcDbDynamicBlockTrueName 的值


_FMT_RE = re.compile(r"\\[ACFHQTWfhpqtwac][^;\\]*;")


def mtext_plain(s):
    """去除多行文字格式码，\\P 换行；只做格式清理，不改动文字内容。"""
    if s is None:
        return None
    s = decode_cad_escapes(s)
    s = s.replace("\\P", "\n").replace("\\~", " ")
    s = _FMT_RE.sub("", s)
    s = re.sub(r"\\[LlOoKk]", "", s)
    s = re.sub(r"\\S([^;]*)\^([^;]*);", r"\1/\2", s)
    s = s.replace("{", "").replace("}", "")
    s = s.replace("\\\\", "\\")
    return s


def plain_text(kind, s):
    if s is None:
        return None
    if kind == "MTEXT":
        return mtext_plain(s)
    s = decode_cad_escapes(s)
    # 单行文字的特殊码：%%c 直径、%%d 度、%%p 正负
    return s.replace("%%c", "Φ").replace("%%C", "Φ").replace("%%d", "°").replace("%%D", "°").replace("%%p", "±").replace("%%P", "±")


_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _garbled(s):
    """是否含乱码迹象：替换符、控制字符（制表、换行除外）、C1 控制字符、代理码点、私用区字符。"""
    return any(c == "\ufffd" or (ord(c) < 0x20 and c not in "\t\n\r") or 0x7F <= ord(c) <= 0x9F
               or 0xD800 <= ord(c) <= 0xDFFF or 0xE000 <= ord(c) <= 0xF8FF for c in s)


def json_unicode_intact(jd, min_count=3, min_share=0.9):
    """R2007+ 原始 JSON 中的中文是否完整（10/24 修复 Linux 读图，两个平台统一按此判断）。

    Windows 版 LibreDWG 输出 R2007+ 的 JSON 时，含中文的字符串在第一个中文字符处被丢弃或截断，JSON 中没有完整的中文；
    Linux 版输出完整（D2 原图 10209 条文字与 R2004 格式的 D2-E 逐条相同，含纯 ASCII 的 8755 条）。
    判为完整须同时满足：含汉字且无乱码的字符串不少于 min_count 条（确有完整中文）；能解码且无乱码的非 ASCII 字符串
    （含"、""："等中文标点）占全部非 ASCII 字符串的 min_share 以上（防止乱码被凑巧解码成汉字）。
    返回 (是否完整, 含汉字的完整字符串数, 无乱码的非 ASCII 字符串数, 非 ASCII 字符串数)。"""
    intact = clean = nonascii = 0
    for o in jd.objects:
        k = o.get("entity") or jd.kind(o)
        if k in TEXT_KINDS:
            vals = [o.get("text") if k == "MTEXT" else o.get("text_value")]
        elif k in DIM_KINDS:
            vals = [o.get("user_text")]
        elif k in ("LAYER", "BLOCK_HEADER"):
            vals = [o.get("name")]
        else:
            continue
        for v in vals:
            if not isinstance(v, str) or v.isascii():
                continue
            nonascii += 1
            s = jd.fix(v)
            if s is None or _garbled(s):
                continue
            clean += 1
            intact += bool(_CJK.search(s))
    return intact >= min_count and clean >= min_share * nonascii, intact, clean, nonascii


def _key(block, kind, p):
    kk = "DIMENSION" if kind.startswith("DIMENSION") else kind
    if p is None:
        return ()
    return (block, kk, round(p[0], 1), round(p[1], 1))


class Doc:
    """一份 DWG 的图元集合。"""

    def __init__(self, jd: JsonDoc, trust_text=True, names=None, filter_hidden=None):
        self.jd = jd
        self.names = names or {}       # R2007+：{(类型, 截断句柄): [转存 R2000 中的完整名称...]}
        self.name_stats = {"fixed": 0, "unresolved": 0}
        self.layers = {}
        self.blocks = {}
        self.model = []
        self.paper = []
        self.unowned = 0
        self.orphans = []           # 归属解析不了的图元（只用于文字索引，不参与展开）
        self.proxies = []           # 代理图元 / 未知类
        self.trust_text = trust_text   # R2007 及以后的原始 JSON 文字不可信（中文被丢弃或截断）
        self.filter_hidden = config.FILTER_HIDDEN if filter_hidden is None else filter_hidden
        self.layer_state = {}       # 图层名 → {"frozen", "off", "noplot"}
        self.hidden = []            # 被过滤的图元：(图元, 原因, 所在块名)
        self._build()

    # ---- 建立 ----
    def _name(self, o):
        nm = self.jd.fix(o.get("name")) or ""
        if not self.names:
            return nm
        h = o.get("handle")
        cands = [q for q in self.names.get((self.jd.kind(o), h[2] if isinstance(h, list) and len(h) > 2 else None), [])
                 if q is not None and q.startswith(nm)]
        if cands and len(set(cands)) == 1:
            if cands[0] != nm:
                self.name_stats["fixed"] += 1
            return cands[0]
        self.name_stats["unresolved"] += 1
        return nm + "…（名称可能不全）"

    def _dyn_eed(self, o):
        """块记录的扩展数据 → (AcDbDynamicBlockTrueName 的字符串, AcDbBlockRepBTag 指向的块记录句柄)。读不到为 ("", None)。"""
        true, rep_h, app = "", None, None
        for x in o.get("eed") or []:
            if not isinstance(x, dict):
                continue
            h = x.get("handle")
            if isinstance(h, list) and h and isinstance(h[-1], int):
                t = self.jd.by_real.get(h[-1])
                app = t.get("name") if t is not None and self.jd.kind(t) == "APPID" else None
            v = x.get("value")
            if app == "AcDbDynamicBlockTrueName" and x.get("code") == 0 and isinstance(v, str) and not true:
                true = v
            elif app == "AcDbBlockRepBTag" and x.get("code") == 5 and isinstance(v, list) and v and isinstance(v[-1], int):
                rep_h = v[-1]
        return true, rep_h

    def _bref(self, bh):
        h = self.jd.handle_of(bh)
        return h if h is not None else ("obj", id(bh))

    def _build(self):
        jd = self.jd
        reps = {}
        for o in jd.objects:
            if jd.kind(o) == "BLOCK_HEADER":
                nm = self._name(o)
                ref = self._bref(o)
                true, rep_h = self._dyn_eed(o)
                self.blocks[ref] = BlockDef(name=nm, ref=ref, base=pt(o.get("base_pt")) or (0.0, 0.0), true_name=true)
                if rep_h is not None:
                    reps[ref] = rep_h
        for ref, h in reps.items():          # 匿名块 → 动态块定义 → 原始块名
            t = jd.by_real.get(h)
            if t is not None and jd.kind(t) == "BLOCK_HEADER":
                b = self.blocks.get(self._bref(t))
                if b is not None and not self.blocks[ref].true_name:
                    self.blocks[ref].true_name = b.true_name or ("" if b.name.startswith("*") else b.name)
        by_obj = {}
        polylines = {}
        for o in jd.objects:
            k = o.get("entity")
            if not k or k in SKIP_KINDS:
                continue
            e = self._make(o, k)
            by_obj[id(o)] = e
            if k.startswith("POLYLINE"):
                polylines[id(o)] = e
        for o in jd.objects:
            e = by_obj.get(id(o))
            if e is None:
                continue
            mode = o.get("entmode")
            if mode == 2:
                e.space = "model"
                self.model.append(e)
                continue
            if mode == 1:
                e.space = "paper"
                self.paper.append(e)
                continue
            owner = jd.resolve(o, "ownerhandle", OWNER_KINDS, "归属")
            if owner is None:
                self.unowned += 1
                e.space = "orphan"
                self.orphans.append(e)
                continue
            ok = jd.kind(owner)
            if ok == "BLOCK_HEADER":
                nm = self._name(owner)
                low = nm.lower()
                if low == "*model_space":
                    e.space = "model"
                    self.model.append(e)
                elif low.startswith("*paper_space"):
                    e.space = "paper"
                    self.paper.append(e)
                else:
                    e.block = nm
                    self.blocks[self._bref(owner)].ents.append(e)
            elif ok in ("INSERT", "MINSERT"):
                parent = by_obj.get(id(owner))
                if parent is not None:
                    e.space = "attrib"
                    parent.attribs.append(e)
            elif ok.startswith("POLYLINE"):
                parent = polylines.get(id(owner))
                if parent is not None and e.p is not None:
                    parent.points.append(e.p)
                    parent.bulges.append(e.bulge)
        for e in list(self.all_ents()) + self.orphans:
            e.key = _key(e.block if e.space == "block" else e.space, e.kind, self._keypt(e))
        self._read_layers()
        self._mark_hidden()

    def _read_layers(self):
        """图层状态。R2000 及以后 DWG 的 flag0（LibreDWG 0.13.3 src/dwg.spec LAYER）：1 冻结、2 关闭、4 新视口冻结、8 锁定、
        16 打印（为 0 即"不打印"），0x03E0 为线宽；Defpoints 层恒不打印。R13/R14 读 frozen / on 字段（颜色号为负即关闭）。"""
        jd = self.jd
        for o in jd.objects:
            if jd.kind(o) != "LAYER":
                continue
            nm = self.layers.get(id(o)) or self._name(o)
            f0 = o.get("flag0")
            if isinstance(f0, int):
                frozen, off, plot = bool(f0 & 1), bool(f0 & 2), bool(f0 & 16)
            else:
                ci = (o.get("color") or {}).get("index") if isinstance(o.get("color"), dict) else None
                frozen = bool(o.get("frozen") or (o.get("flag") or 0) & 1)
                off = o.get("on") == 0 or (isinstance(ci, int) and ci < 0)
                plot = o.get("plotflag", 1) != 0
            if nm.lower() == "defpoints":
                plot = False
            self.layer_state[nm] = {"frozen": frozen, "off": off, "noplot": not plot}

    def _hidden_reason(self, e, in_block):
        """图元自身不可见，或所在图层关闭 / 冻结。块内 0 层图元的图层随块参照，这里不按 0 层判断（块参照所在图层由外层判断）。"""
        if e.hidden:
            return e.hidden
        if in_block and e.layer == "0":
            return ""
        st = self.layer_state.get(e.layer)
        if st and st["frozen"]:
            return "图层冻结"
        if st and st["off"]:
            return "图层关闭"
        return ""

    def _mark_hidden(self):
        """把 CAD 中不显示的图元从模型空间、图纸空间、块定义与属性列表中移出（filter_hidden=False 时只标记、不移出）。
        块参照不可见或在关闭 / 冻结图层上，整块不展开，块内图元随之不参与。"""
        def keep(lst, in_block, where):
            out = []
            for e in lst:
                r = self._hidden_reason(e, in_block)
                e.hidden = r
                if r and self.filter_hidden:
                    self.hidden.append((e, r, where))
                    continue
                if e.attribs:
                    e.attribs = keep(e.attribs, in_block, where)
                out.append(e)
            return out
        self.model = keep(self.model, False, "")
        self.paper = keep(self.paper, False, "")
        for b in self.blocks.values():
            b.ents = keep(b.ents, True, b.name)

    def hidden_stats(self):
        """被过滤图元的计数：按原因、图层、块名（模型空间为"（模型空间）"）、类型。"""
        by = {"原因": Counter(), "图层": Counter(), "块名": Counter(), "类型": Counter()}
        for e, r, where in self.hidden:
            by["原因"][r] += 1
            by["图层"][e.layer] += 1
            by["块名"][where or "（模型空间 / 图纸空间）"] += 1
            by["类型"][e.kind] += 1
        return {k: dict(v.most_common()) for k, v in by.items()}

    def _keypt(self, e):
        if e.kind.startswith("DIMENSION"):
            return e.dim_pts[2] if len(e.dim_pts) == 3 else None
        return e.p

    def all_ents(self):
        for e in self.model:
            yield e
            yield from e.attribs
        for e in self.paper:
            yield e
            yield from e.attribs
        for b in self.blocks.values():
            for e in b.ents:
                yield e
                yield from e.attribs

    def _layer(self, o):
        lo = self.jd.resolve(o, "layer", {"LAYER"}, "图层")
        if lo is None:
            return "?"
        if id(lo) not in self.layers:
            self.layers[id(lo)] = self._name(lo)
        return self.layers[id(lo)] if self.layers[id(lo)] is not None else "?"

    def _make(self, o, k):
        e = Ent(kind=k, layer=self._layer(o))
        h = self.jd.handle_of(o)
        e.handle = format(h, "X") if isinstance(h, int) else None
        if isinstance(o.get("invisible"), int) and o["invisible"] & 1:      # 公共图元数据 DXF 60：第 0 位 = 不可见
            e.hidden = "图元不可见"
        ext = o.get("extrusion")
        if isinstance(ext, list) and len(ext) >= 3 and isinstance(ext[2], (int, float)) and ext[2] < 0:
            e.mirror = True
        if k in TEXT_KINDS:
            e.p = pt(o.get("ins_pt"))
            e.height = o.get("height") if k != "MTEXT" else o.get("text_height")
            e.rotation = o.get("rotation") or 0.0
            raw = o.get("text") if k == "MTEXT" else o.get("text_value")
            e.tag = self.jd.fix(o.get("tag")) or ""
            self._set_text(e, raw)
            if k == "MTEXT":
                xd = o.get("x_axis_dir")
                if isinstance(xd, list) and len(xd) >= 2 and all(isinstance(v, (int, float)) for v in xd[:2]) and (xd[0] or xd[1]):
                    e.xdir_rot = math.atan2(xd[1], xd[0])
                e.attach = o.get("attachment") if isinstance(o.get("attachment"), int) else 1
                e.rect_w = o.get("rect_width") if isinstance(o.get("rect_width"), (int, float)) else 0.0
            else:
                e.halign = o.get("horiz_alignment") if isinstance(o.get("horiz_alignment"), int) else 0
                e.valign = o.get("vert_alignment") if isinstance(o.get("vert_alignment"), int) else 0
                e.p_align = pt(o.get("alignment_pt"))
                wf = o.get("width_factor")
                e.width_factor = wf if isinstance(wf, (int, float)) and 0.05 < wf < 10 else 1.0
                e.invisible = bool((o.get("flags") or 0) & 1) if k in ("ATTRIB", "ATTDEF") else False
        elif k in ("INSERT", "MINSERT"):
            e.p = pt(o.get("ins_pt"))
            sc = o.get("scale") or [1.0, 1.0, 1.0]
            e.scale = (sc[0] if isinstance(sc[0], (int, float)) else float("nan"),
                       sc[1] if len(sc) > 1 and isinstance(sc[1], (int, float)) else float("nan"))
            e.rotation = o.get("rotation") or 0.0
            bh = self.jd.resolve(o, "block_header", {"BLOCK_HEADER"}, "块定义")
            e.name = self._name(bh) if bh is not None else ""
            e.block_ref = self._bref(bh) if bh is not None else None
        elif k == "LINE":
            e.p, e.p2 = pt(o.get("start")), pt(o.get("end"))
        elif k == "LWPOLYLINE":
            raw_pts = o.get("points") or []
            bl = o.get("bulges") or []
            e.points, e.bulges = [], []
            for i, x in enumerate(raw_pts):
                q = pt(x)
                if q:
                    e.points.append(q)
                    b = bl[i] if i < len(bl) and isinstance(bl[i], (int, float)) else 0.0
                    e.bulges.append(b if math.isfinite(b) else 0.0)
            e.closed = bool((o.get("flag") or 0) & 512) or bool((o.get("flag") or 0) & 1)
        elif k.startswith("POLYLINE"):
            e.closed = bool((o.get("flag") or 0) & 1)
        elif k.startswith("VERTEX"):
            e.p = pt(o.get("point"))
            b = o.get("bulge")
            e.bulge = b if isinstance(b, (int, float)) and math.isfinite(b) else 0.0
        elif k in ("ARC", "CIRCLE"):
            e.p = pt(o.get("center"))
            e.radius = o.get("radius")
            if k == "ARC":       # 起止角存在 points 中（弧度，逆时针），仅供绘图
                a0, a1 = o.get("start_angle"), o.get("end_angle")
                e.points = [(a0, a1)] if isinstance(a0, (int, float)) and isinstance(a1, (int, float)) else []
        elif k == "ELLIPSE":     # 仅供绘图：p 圆心，p2 长轴向量，radius 短长轴比，points [(起角, 止角)]
            e.p, e.p2 = pt(o.get("center")), pt(o.get("sm_axis"))
            e.radius = o.get("axis_ratio")
            a0, a1 = o.get("start_angle"), o.get("end_angle")
            e.points = [(a0, a1)] if isinstance(a0, (int, float)) and isinstance(a1, (int, float)) else []
        elif k in DIM_KINDS:
            e.p = pt(o.get("text_midpt"))
            e.measurement = o.get("act_measurement") if isinstance(o.get("act_measurement"), (int, float)) else None
            e.dim_pts = (pt(o.get("xline1_pt")), pt(o.get("xline2_pt")), pt(o.get("def_pt")))
            e.rotation = o.get("dim_rotation") or 0.0
            self._set_text(e, o.get("user_text"))
            bh = self.jd.resolve(o, "block", {"BLOCK_HEADER"}, "尺寸块")
            e.name = self._name(bh) if bh is not None else ""
            e.block_ref = self._bref(bh) if bh is not None else None
        elif k == "PROXY_ENTITY":
            e.class_name = self.jd.class_name(o.get("class_id"))
            self.proxies.append(e)
        elif k.startswith("UNKNOWN") or k.startswith("TCH"):
            e.class_name = o.get("dxfname") or k
            self.proxies.append(e)
        return e

    def _set_text(self, e, raw):
        if raw is None:
            e.text_raw, e.text, e.text_status = None, None, "fail"
            return
        s = self.jd.fix(raw)
        if s is None:
            e.text_raw, e.text, e.text_status = raw, None, "fail"
            return
        e.text_raw = s
        if not self.trust_text:   # R2007+ 原始 JSON：等待其他来源确认
            e.text, e.text_status = None, "untrusted"
            return
        e.text = plain_text(e.kind, s)
        e.text_status = "ok" if e.text.strip() else "empty"

    # ---- 文字合并 ----
    def merge_texts(self, sources):
        """sources：[(来源名, {key: [文字...]}, {无块key: [文字...]})]，按顺序补全失败或不可信的文字。"""
        stats = {"ok": 0, "merged": 0, "empty": 0, "fail": 0}
        for e in self.all_ents():
            if not (e.kind in TEXT_KINDS or e.kind.startswith("DIMENSION")):
                continue
            if e.text_status in ("ok", "empty"):
                stats[e.text_status] += 1
                continue
            got = None
            untrusted = e.text_status == "untrusted"
            for name, with_block, no_block in sources:
                cands = with_block.get(e.key)
                if not cands and e.key:
                    cands = no_block.get(e.key[1:])
                if not cands:
                    continue
                if untrusted:
                    # R2007+ 补充值逐条核对：不含乱码，且以原始 JSON 中残留的前缀开头（原值只可能被截断，不会被改写）；
                    # 同一位置有多条（如块参照的多个属性）时靠前缀区分。转存件会在 × ° ± 处截断，各来源取最长的
                    ok = {c for c in cands if c is not None and not _garbled(c) and c.startswith(e.text_raw or "")}
                    if len(ok) == 1:
                        c = ok.pop()
                        if got is None or len(c) > len(got[1]):
                            got = (name, c)
                elif len(set(cands)) == 1 and cands[0] is not None:
                    got = (name, cands[0])
                    break
            if got is not None:
                txt = plain_text(e.kind, got[1])
                e.text, e.text_source = txt, got[0]
                e.text_status = "merged" if txt.strip() else "empty"
                stats[e.text_status] += 1
            else:
                # 没有可靠来源：R2007+ 原始 JSON 的文字可能在第一个中文字符处被截断（"900高" → "900"），不能采用
                e.text_status = "fail"
                e.text = None
                stats["fail"] += 1
        return stats

    def text_index(self, source_name):
        """把本文档的文字导出为合并用索引（用于把转存 JSON 作为另一份文档的文字来源）。"""
        wb, nb = {}, {}
        for e in list(self.all_ents()) + self.orphans:
            if not (e.kind in TEXT_KINDS or e.kind.startswith("DIMENSION")) or not e.key:
                continue
            if e.text_status not in ("ok", "empty"):
                continue
            if e.space != "orphan":
                wb.setdefault(e.key, []).append(e.text_raw)
            nb.setdefault(e.key[1:], []).append(e.text_raw)
        return source_name, wb, nb


def dxf_text_index(scan):
    wb, nb = {}, {}
    for d in scan.entities:
        if d.type not in TEXT_KINDS and d.type != "DIMENSION":
            continue
        if d.x is None or d.y is None:
            continue
        blk = d.block if d.section == "BLOCKS" else "model"
        key = _key(blk, d.type, (d.x, d.y))
        wb.setdefault(key, []).append(d.text)
        nb.setdefault(key[1:], []).append(d.text)
    return "DXF", wb, nb


# ---- 块展开 ----
Affine = tuple  # (a, b, c, d, e, f)：x' = a x + b y + e，y' = c x + d y + f
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mul(m, n):
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + b * c2, a * b2 + b * d2, c * a2 + d * c2, c * b2 + d * d2, a * e2 + b * f2 + e, c * e2 + d * f2 + f)


def apply(m, p):
    if p is None:
        return None
    a, b, c, d, e, f = m
    x, y = a * p[0] + b * p[1] + e, c * p[0] + d * p[1] + f
    if not (math.isfinite(x) and math.isfinite(y)):
        return None           # 变换后溢出（块缩放异常等）：视为位置读不到
    return (x, y)


def vec_len(m, v):
    a, b, c, d, _, _ = m
    return math.hypot(a * v[0] + b * v[1], c * v[0] + d * v[1])


def insert_matrix(ins: Ent, base):
    sx, sy = ins.scale
    if not all(isinstance(v, float) and math.isfinite(v) for v in (sx, sy)) or ins.p is None:
        return None
    r = ins.rotation or 0.0
    cr, sr = math.cos(r), math.sin(r)
    m = (cr * sx, -sr * sy, sr * sx, cr * sy, ins.p[0], ins.p[1])
    m = mul(m, (1.0, 0.0, 0.0, 1.0, -base[0], -base[1]))
    if ins.mirror:  # OCS 拉伸方向 (0,0,-1)：X 取反
        m = mul((-1.0, 0.0, 0.0, 1.0, 0.0, 0.0), m)
    return m


@dataclass
class WorldItem:
    ent: Ent
    m: Affine
    path: tuple          # 自外向内的块名
    insert: Ent | None   # 直接所在的块参照（模型空间图元为 None）


def walk(doc: Doc, want, space="model", stats=None):
    """深度优先展开模型空间（或图纸空间）。want(ent, path) 为真的图元产出 WorldItem；INSERT 本身也会被询问。"""
    roots = doc.model if space == "model" else doc.paper
    stats = stats if stats is not None else {"depth_cut": 0, "bad_matrix": 0, "missing_block": 0}

    def rec(ents, m, path, ins):
        for e in ents:
            if want(e, path):
                yield WorldItem(e, m, path, ins)
            if e.kind in ("INSERT", "MINSERT"):
                for a in e.attribs:
                    if want(a, path + (e.name,)):
                        yield WorldItem(a, m, path + (e.name,), e)   # ATTRIB 已是外层坐标
                if len(path) >= config.MAX_INSERT_DEPTH:
                    stats["depth_cut"] += 1
                    continue
                b = doc.blocks.get(e.block_ref)
                if b is None:
                    stats["missing_block"] += 1
                    continue
                im = insert_matrix(e, b.base)
                if im is None:
                    stats["bad_matrix"] += 1
                    continue
                yield from rec(b.ents, mul(m, im), path + (e.name,), e)

    yield from rec(roots, IDENTITY, (), None)
