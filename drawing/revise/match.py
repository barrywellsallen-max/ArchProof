# -*- coding: utf-8 -*-
"""改后复查（V0.5 草案）前置实验：两版图纸检查项的对应（spike/drawing-recheck-match，只用于实验，未接入接口与前端）。

输入两版的读图明细 a 与检查结果 res，输出上一版每个检查项对应到新版本的哪一项，以及对应方式：
  句柄        检查项带句柄（门块、房间名称文字等），新版同一规则中有同句柄的项；同一句柄有多个实例（块内门随块参照展开）时再按位置区分；
              整份图纸的句柄不可信（重新导出后句柄重排）时不用这一步，见 handle_trust；
  位置与类别  同一规则与对象类别，世界坐标下位置在容差内（不要求图名相同：开发集中有副本的图名文字变了而坐标不变；多个候选时优先同图名）：
              门 = 门洞在同一墙线上且有重叠（或门洞中点相近），两侧是同一批房间（按轮廓，不按名称或推断的门类别）；
              房间 / 前室 / 走道 / 户 = 一方基本包含另一方（重叠占较小者 ≥ 90%）且房间类别相同；
              R13 单元 = 同一单元名，优先同图名；只有一个点的对象（楼梯、踏步标注、面积文字）按点距；
  编号        没有位置的检查项（层高、说明语句、整体项、门窗编号）按 object_id，再按检查项名称；
  无法对应    以上都不成立；一对多（候选不止一个、分不出）与多对一（两项争同一项）单独列出，不强行对应。
容差在 match_config.json，取值说明见该文件与实验报告。
"""
import json
import math
from collections import defaultdict
from pathlib import Path

CFG = json.loads((Path(__file__).with_name("match_config.json")).read_text(encoding="utf-8"))
ISSUE = ("问题", "建议", "需核对")
LEVELS = ("问题", "需核对", "建议", "未发现问题")


# ---------- 读图明细索引 ----------

def _poly(pts):
    from shapely.geometry import Polygon
    if not pts or len(pts) < 3:
        return None
    try:
        p = Polygon(pts)
        if not p.is_valid:
            p = p.buffer(0)
        return p if p.area > 0 else None
    except Exception:  # noqa: BLE001  轮廓异常的房间不参与重叠比较
        return None


class Index:
    """一版图纸的门、房间（含疏散模型补出的空间）索引。"""

    def __init__(self, a):
        self.doors = {d["object_id"]: d for d in (a.get("doors") or {}).get("doors", [])}
        self.spaces = {}
        self.door_rooms = defaultdict(list)          # 门 → 两侧房间编号（平面模型中房间的 doors）
        for v in (a.get("plan") or {}).get("views", []):
            for r in v.get("rooms", []):
                for d in r.get("doors") or []:
                    self.door_rooms[d].append(r["id"])
                self.spaces[r["id"]] = {"outline": r.get("outline"), "category": r.get("category") or r.get("name"),
                                        "area": r.get("area_m2"), "view": v.get("title") or "", "confidence": r.get("confidence")}
        for v in (a.get("egress") or {}).get("views", []):
            for s in v.get("spaces", []):
                self.spaces.setdefault(s["id"], {"outline": s.get("outline"), "category": s.get("category") or s.get("name"),
                                                 "area": s.get("area_m2"), "view": v.get("title") or ""})
        self._polys = {}

    def poly(self, sid):
        if sid not in self._polys:
            sp = self.spaces.get(sid) or {}
            self._polys[sid] = _poly(sp.get("outline"))
        return self._polys[sid]


def door_id_of(rid, it):
    oid = it.get("object_id") or ""
    if it.get("door_id"):
        return it["door_id"]
    if oid.startswith("door-"):
        return oid
    return None


def space_ids_of(rid, it):
    """检查项对应的房间 / 空间编号（R8、R9、R11 的 room_id，R14 的前室，R16 走道，R10 户的全部房间）。"""
    if rid == "R10" and it.get("rooms"):
        return list(it["rooms"])
    if rid == "R16" and (it.get("object_id") or "").startswith("r16-V"):
        return [it["object_id"][4:]]
    if it.get("room_id") and rid in ("R8", "R9", "R12", "R14"):
        return [it["room_id"]]
    return []


def kind_of(rid, it):
    """检查项的对象类别：door / space / unit13 / point / plain。"""
    if door_id_of(rid, it):
        return "door"
    if space_ids_of(rid, it):
        return "space"
    loc = it.get("location") or {}
    if rid == "R13" and it.get("unit"):
        return "unit13"
    if loc.get("x") is not None and loc.get("y") is not None:
        return "point"
    return "plain"


def view_key(it):
    loc = it.get("location") or {}
    return loc.get("view") or loc.get("sheet") or ""


class Obj:
    """一个检查项连同比对所需的几何与属性。"""

    def __init__(self, rid, it, idx, n):
        self.rid, self.it, self.n = rid, it, n           # n：在该版检查结果中的序号（报告与定位图用）
        self.kind = kind_of(rid, it)
        self.view = view_key(it)
        self.handle = (it.get("handle") or "").upper() or None
        loc = it.get("location") or {}
        self.pt = (loc["x"], loc["y"]) if loc.get("x") is not None and loc.get("y") is not None else None
        self.door = idx.doors.get(door_id_of(rid, it)) if self.kind == "door" else None
        self.poly, self.area, self.cat = None, it.get("area_m2"), it.get("category")
        self.side_polys, self.side_cats, self.side_confs, self.conf = [], [], [], None
        if self.kind == "door" and self.door:
            # 侧房间类别含推测（不论可信度）：D2-E3 原图楼梯间旁没有名称文字，"楼梯间"是可信度中的推测，改成储物间后要拦下；
            # V0.5 时类别变化判"需确认"；V0.5.1改为按新类别判断（recheck._verdict），新类别只是推测时不记已解决
            sides = [idx.spaces.get(s) or {} for s in idx.door_rooms.get(self.door["object_id"], [])]
            self.side_cats = [sp.get("category") for sp in sides]
            self.side_confs = [sp.get("confidence") for sp in sides]        # V0.5.1：类别变化时核对新版类别的可信度
            fr = self.door.get("frame") or {}
            if fr.get("c"):
                self.pt = tuple(fr["c"])
            self.cat = it.get("category") or ""
            self.side_polys = [p for p in (idx.poly(s) for s in idx.door_rooms.get(self.door["object_id"], [])) if p is not None]
        if self.kind == "space":
            from shapely.ops import unary_union
            ps = [idx.poly(s) for s in space_ids_of(rid, it)]
            ps = [p for p in ps if p is not None]
            self.poly = unary_union(ps) if ps else None
            sp = idx.spaces.get(space_ids_of(rid, it)[0]) or {}
            if rid != "R10":
                self.cat = self.cat or sp.get("category")
                self.conf = it.get("confidence") or sp.get("confidence")
            if self.poly is not None and self.pt is None:
                c = self.poly.centroid
                self.pt = (c.x, c.y)

    @property
    def status(self):
        return self.it["status"]

    def sides(self):
        if not self.door:
            return None
        """两侧房间类别：优先取平面模型中门两侧房间的类别（含推测，D2 楼梯间旁没有名称文字时为"楼梯间"）；
        平面模型没有两侧房间时取读图明细 sides 的类别，读不出类别时用房间名称（去掉推测标记"?"）；有一侧都没有 → None（不比两侧）。"""
        if len(self.side_cats) == 2 and all(self.side_cats):
            return tuple(sorted(self.side_cats))
        cats = []
        for s in self.door.get("sides") or []:
            c = s.get("category") or (s.get("room") or "").rstrip("?？").strip()
            cats.append("" if c.startswith("（") else c)  # "（未读到）"
        if len(cats) < 2 or any(not c for c in cats):
            return None
        return tuple(sorted(cats))

    def width(self):
        if self.door:
            return (self.door.get("opening") or {}).get("width_mm") or self.door.get("width_mm")
        return self.it.get("width_mm")

    def span(self):
        """门洞所在直线：中点、方向、沿方向的起止（相对中点）。"""
        if not self.door:
            return None
        fr = self.door.get("frame") or {}
        if not fr.get("c") or not fr.get("u"):
            return None
        b = (self.door.get("opening") or {}).get("bounds")
        w = self.width() or 0
        lo, hi = (b if b else (-w / 2, w / 2))
        return tuple(fr["c"]), tuple(fr["u"]), lo, hi


def _dist(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1]) if p and q else math.inf


# ---------- 两项是否可能是同一对象 ----------

def door_geom(a, b):
    """→ (是否相符, 说明)。门洞在同一墙线上（垂距 ≤ perp_mm、方向平行）且门洞有重叠；或门洞中点相距 ≤ center_mm。"""
    c = CFG["door"]
    sa, sb = a.span(), b.span()
    if sa and sb:
        (ca, ua, la, ha), (cb, ub, lb, hb) = sa, sb
        cross = abs(ua[0] * ub[1] - ua[1] * ub[0])
        if cross <= math.sin(math.radians(c["angle_deg"])):
            dx, dy = ca[0] - cb[0], ca[1] - cb[1]
            perp = abs(dx * ub[1] - dy * ub[0])
            along = dx * ub[0] + dy * ub[1]
            sgn = 1 if ua[0] * ub[0] + ua[1] * ub[1] >= 0 else -1
            ea = sorted((along + sgn * la, along + sgn * ha))
            ov = min(ea[1], hb) - max(ea[0], lb)
            if perp <= c["perp_mm"] and ov > 0:
                return True, f"同一墙线（垂距 {perp:.0f} mm），门洞重叠 {ov:.0f} mm"
    d = _dist(a.pt, b.pt)
    if d <= c["center_mm"]:
        return True, f"门洞中点相距 {d:.0f} mm"
    return False, f"门洞中点相距 {d:.0f} mm"


def space_geom(a, b):
    c = CFG["space"]
    if a.poly is None or b.poly is None:
        d = _dist(a.pt, b.pt)
        return d <= c["centroid_mm_no_outline"], f"无轮廓，按点距 {d:.0f} mm"
    try:
        inter = a.poly.intersection(b.poly).area
    except Exception:  # noqa: BLE001
        return False, "轮廓求交出错"
    small, big = min(a.poly.area, b.poly.area), max(a.poly.area, b.poly.area)
    r_small, r_big = inter / small if small else 0, inter / big if big else 0
    ok = r_small >= c["overlap_small"] and r_big >= c["overlap_big"]
    return ok, f"重叠占较小者 {r_small:.0%}、占较大者 {r_big:.0%}"


def point_geom(a, b):
    tol = CFG["point"].get(a.rid, CFG["point"]["default"])
    d = _dist(a.pt, b.pt)
    return d <= tol, f"点距 {d:.0f} mm（容差 {tol} mm）"


def _contains_mostly(p, q):
    """门的侧房间是否为同一间：重叠占较小者 ≥ CFG["door"]["side_overlap_small"]（前室加长、房间缩小后仍算同一间）。"""
    try:
        inter = p.intersection(q).area
    except Exception:  # noqa: BLE001
        return False
    small = min(p.area, q.area)
    return small > 0 and inter / small >= CFG["door"]["side_overlap_small"]


def same_category(a, b):
    """→ (是否相符, 原因)。
    门：两侧房间按轮廓比（每个上一版的侧房间都要与新版某个侧房间重叠，见 space 容差），不按房间名称或推断出的门类别——
    删掉房间名称后门类别、房间类别会跟着推测结果变（D4-E），门本身并没有改；任一版读不出侧房间轮廓时不比两侧。"""
    if a.kind == "door":
        if a.side_polys and b.side_polys:
            lost = [p for p in a.side_polys if not any(_contains_mostly(p, q) for q in b.side_polys)]
            if lost:
                sa, sb = a.sides(), b.sides()
                names = f"（{'/'.join(sa) if sa else '?'} → {'/'.join(sb) if sb else '?'}）"
                return False, f"两侧房间不同：{len(lost)} 个侧房间在新版中没有轮廓重叠的侧房间{names}"
        return True, ""
    if a.kind == "space" and a.rid != "R10" and a.cat and b.cat and a.cat != b.cat:
        return False, f"房间类别不同（{a.cat} → {b.cat}）"
    if a.kind == "unit13" and a.it.get("unit") != b.it.get("unit"):
        return False, "单元名不同"
    return True, ""


def category_change(a, b):
    """对应上的两项，对象类别（两版都读得出时）是否变了：门两侧房间类别、房间类别。→ (对象, 上一版类别, 新版类别) | None。
    不比 R4 的门类别：读不出侧房间时门类别是推测值（D4-E 删去房间名称），补回名称后类别变了是信息补全，不是对象变了。
    V0.5.1：类别变了的对象按新版（新类别）的判定给复查结论，见 recheck._verdict。"""
    if a.kind == "door":
        sa, sb = a.sides(), b.sides()
        if sa and sb and sa != sb:
            return "门两侧房间", "、".join(sa), "、".join(sb)
    if a.kind == "space" and a.rid != "R10" and a.cat and b.cat and a.cat != b.cat:
        return "房间", a.cat, b.cat
    return None


def category_changed(a, b):
    """→ 说明 | None（前置实验的写法，eval/drawing_recheck_match.py 与 recheck() 用）。"""
    c = category_change(a, b)
    if not c:
        return None
    return f"门两侧房间类别 {c[1]} → {c[2]}" if c[0] == "门两侧房间" else f"房间类别 {c[1]} → {c[2]}"


def new_category_uncertain(b):
    """新版对象的类别是否只是推测（可信度中 / 低）：门看两侧房间，房间看自身。可信度未知（疏散模型补出的空间没有可信度）时为 False。"""
    confs = b.side_confs if b.kind == "door" else [b.conf]
    return any(c in ("中", "低") for c in confs)


def geom(a, b):
    if a.kind == "door":
        return door_geom(a, b)
    if a.kind == "space":
        return space_geom(a, b)
    return point_geom(a, b)


# ---------- 整份图纸的句柄是否可信 ----------

def handle_trust(prev_a, new_a):
    """两版中都有、且只有一个实例的门块句柄：位置不变（≤ 1 mm）的比例。低于 CFG["handle"]["trust_min"] 时不按句柄对应
    （重新导出后句柄重排，同一句柄可能是另一樘门）。→ (比例, 共有句柄数)。"""
    def by_h(a):
        out = defaultdict(list)
        for d in (a.get("doors") or {}).get("doors", []):
            if d.get("handle") and d.get("instances") == 1:
                loc = d.get("location") or {}
                out[d["handle"].upper()].append((loc.get("x"), loc.get("y"), d.get("block")))
        return out
    pa, pb = by_h(prev_a), by_h(new_a)
    common = [h for h in pa if h in pb and len(pa[h]) == 1 and len(pb[h]) == 1]
    if not common:
        return 0.0, 0
    same = sum(1 for h in common if pa[h][0][0] is not None and pb[h][0][0] is not None
               and _dist(pa[h][0][:2], pb[h][0][:2]) <= 1)
    return same / len(common), len(common)


# ---------- 对应 ----------

def objects(a, res):
    idx = Index(a)
    out, n = [], 0
    for r in (res or {}).get("rules", []):
        for it in r.get("items", []):
            n += 1
            out.append(Obj(r["id"], it, idx, n))
    return out


def _match_one(p, cands, use_handle, recategorize=False):
    """→ (新版对象 | None, 方式, 说明, 候选列表)。方式：句柄 / 位置与类别 / 编号 / 一对多 / 无法对应。"""
    if p.kind == "plain":
        same = [q for q in cands if q.it.get("object_id") == p.it.get("object_id")]
        if len(same) == 1:
            return same[0], "编号", "object_id 相同", same
        same = same or [q for q in cands if q.it["item"] == p.it["item"]]
        if len(same) == 1:
            return same[0], "编号", "检查项名称相同", same
        if len(same) > 1:
            return None, "一对多", f"同编号 / 同名称的项有 {len(same)} 个", same
        return None, "无法对应", "新版没有同编号、同名称的项", []
    # 不要求图名相同：开发集中有副本的图名文字变了而坐标不变（D3-E"一层平面图"→"首层平面图"），以世界坐标为准；图名只在多个候选中优先
    pool = [q for q in cands if q.kind == p.kind]
    if not pool:
        return None, "无法对应", "新版没有同类检查项", []
    if use_handle and p.handle:
        hs = [q for q in pool if q.handle == p.handle]
        if len(hs) == 1 and (p.it.get("instances") or 1) == 1 and (hs[0].it.get("instances") or 1) == 1:
            ok, why = same_category(p, hs[0])
            d = _dist(p.pt, hs[0].pt)
            if ok and d <= CFG["handle"]["max_move_mm"]:
                return hs[0], "句柄", f"句柄 {p.handle} 相同（位移 {d:.0f} mm）", hs
        if hs:
            near = [q for q in hs if geom(p, q)[0] and same_category(p, q)[0]]
            if len(near) == 1:
                return near[0], "句柄", f"句柄 {p.handle} 相同（{len(hs)} 个实例，按位置区分：{geom(p, near[0])[1]}）", near
    if p.kind == "unit13":                             # R13 单元的位置点随楼梯增删移动（D2-E3 删楼梯后移了 20 m），按单元名对应
        same = [q for q in pool if q.it.get("unit") == p.it.get("unit")]
        sv = [q for q in same if q.view == p.view]
        if len(sv) == 1:
            return sv[0], "位置与类别", f"同一图名、同一单元名（{p.it.get('unit')}）", sv
        near = [q for q in (sv or same) if point_geom(p, q)[0]]
        if len(near) == 1:
            return near[0], "位置与类别", f"同一单元名，{point_geom(p, near[0])[1]}", near
        if len(sv or same) > 1:
            return None, "一对多", f"同名单元 {len(sv or same)} 个，位置分不出", sv or same
        return None, "无法对应", "新版没有同名单元", []
    hits, misses, recat = [], [], []
    for q in pool:
        ok, why = geom(p, q)
        if not ok:
            misses.append((q, why))
            continue
        ok2, why2 = same_category(p, q)
        if ok2:
            hits.append((q, why))
        else:
            misses.append((q, why2))
            if p.kind == "space":
                recat.append((q, why))
    if not hits and recat and recategorize:
        # V0.5.1：房间位置对应、只是类别变了（如楼梯间改成储物间）→ 仍是同一对象，按新类别判断；
        # 只在同类别没有候选、且位置对应唯一（多个时优先同图名）时采用，一对多不对应
        sv = [h for h in recat if h[0].view == p.view]
        recat = sv if len(sv) == 1 else recat
        if len(recat) == 1:
            q, why = recat[0]
            return q, "位置（类别已变化）", f"{why}，房间类别 {p.cat} → {q.cat}" + ("" if q.view == p.view else f"（图名不同：{p.view} → {q.view}）"), [q]
        return None, "一对多", f"位置对应、类别已变化的候选 {len(recat)} 个：" + "；".join(f"#{q.n} {w}" for q, w in recat[:4]), [q for q, _ in recat]
    if len(hits) > 1:                                   # 多个候选时优先同图名
        sv = [h for h in hits if h[0].view == p.view]
        hits = sv if len(sv) == 1 else hits
    if len(hits) == 1:
        q, why = hits[0]
        return q, "位置与类别", why + ("" if q.view == p.view else f"（图名不同：{p.view} → {q.view}）"), [q]
    if len(hits) > 1:
        return None, "一对多", f"容差内同类候选 {len(hits)} 个：" + "；".join(f"#{q.n} {w}" for q, w in hits[:4]), [q for q, _ in hits]
    if misses:
        q, why = min(misses, key=lambda m: _dist(p.pt, m[0].pt))
        return None, "无法对应", f"最近的同类项 #{q.n} {q.it['item'][:30]}：{why}", []
    return None, "无法对应", "没有候选", []


def match(prev_a, prev_res, new_a, new_res, use_handle=None, recategorize=False):
    """→ {"pairs": [{prev, new, how, why, cands}], "trust": (比例, 共有数), "use_handle": bool, "new_objs": [...]}。
    prev / new 为 Obj；new 为 None 表示无法对应（how = 无法对应 / 一对多 / 多对一）。
    recategorize：房间位置对应、类别变了时也对应（产品复查用，V0.5.1）；前置实验与其报告保持原口径（False）。"""
    trust = handle_trust(prev_a, new_a)
    if use_handle is None:
        use_handle = trust[1] >= CFG["handle"]["trust_min_common"] and trust[0] >= CFG["handle"]["trust_min"]
    P, N = objects(prev_a, prev_res), objects(new_a, new_res)
    by_rule = defaultdict(list)
    for q in N:
        by_rule[q.rid].append(q)
    pairs = []
    for p in P:
        q, how, why, cands = _match_one(p, by_rule.get(p.rid, []), use_handle, recategorize)
        pairs.append({"prev": p, "new": q, "how": how, "why": why, "cands": cands})
    claimed = defaultdict(list)
    for x in pairs:
        if x["new"] is not None:
            claimed[id(x["new"])].append(x)
    for xs in claimed.values():                         # 多对一：都不对应
        if len(xs) > 1:
            for x in xs:
                x["why"] = f"与另外 {len(xs) - 1} 项争同一新版项 #{x['new'].n}（{x['how']}：{x['why']}）"
                x["new"], x["how"] = None, "多对一"
    return {"pairs": pairs, "trust": trust, "use_handle": use_handle, "new_objs": N,
            "rule_status": {r["id"]: r.get("status") for r in (new_res or {}).get("rules", [])}}


def recheck(m):
    """按草案第三节试算复查结论：上一版的问题 / 建议 / 需核对项 → 已解决 / 仍存在 / 档位变化 / 无法对应；新版中没有对应上一版问题项的问题项 → 本次新增。
    本实验另加两条（建议写进草案，见报告第 4 节）：
    - 对应上、新版为未发现问题、但对象类别变了（category_changed）→ "需确认（对象类别变化）"，不算已解决；
    - 没有位置的项（门窗表编号、面积对账等只在有出入时出项的规则）对应不上、且新版整条规则为未发现问题 → 已解决（gone）；
      汇总项（带 count，如"未建出平面模型的平面""类别不确定的卧室"）除外：它们是读图覆盖面的说明，不是对象。"""
    rows, matched_new = [], set()
    rule_status = m.get("rule_status") or {}
    for x in m["pairs"]:
        p, q = x["prev"], x["new"]
        if q is not None:
            matched_new.add(id(q))
        if p.status not in ISSUE:
            continue
        if q is None:
            v = "无法对应"
            nr = rule_status.get(p.rid)
            if p.kind == "plain" and x["how"] == "无法对应" and nr == "未发现问题" and p.it.get("count") is None:
                v, x = "已解决", {**x, "why": f"该项不再出现，新版 {p.rid} 整条规则为未发现问题（{x['why']}）", "gone": True}
        elif q.status == "未发现问题" and category_changed(p, q):
            v, x = "需确认（对象类别变化）", {**x, "why": f"{category_changed(p, q)}；{x['why']}"}
        elif q.status == "未发现问题":
            v = "已解决"
        elif q.status == p.status:
            v = "仍存在"
        else:
            v = "档位变化"
        rows.append({**x, "verdict": v})
    prev_ok = {id(x["new"]) for x in m["pairs"] if x["new"] is not None and x["prev"].status not in ISSUE}
    for q in m["new_objs"]:
        if q.status in ISSUE and (id(q) not in matched_new or id(q) in prev_ok):
            rows.append({"prev": None, "new": q, "how": "（新版）", "why": "上一版无对应项" if id(q) not in matched_new else "上一版对应项为未发现问题",
                         "cands": [], "verdict": "本次新增"})
    return rows
