# -*- coding: utf-8 -*-
"""几何小工具：包围盒、线段相交、网格索引。坐标单位按毫米（天正图多未设单位，默认毫米）。"""
import math
from collections import defaultdict


def bbox(points):
    pts = [p for p in points if p is not None]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def contains(box, p, tol=0.0):
    return box[0] - tol <= p[0] <= box[2] + tol and box[1] - tol <= p[1] <= box[3] + tol


def box_inside(inner, outer, tol=1.0):
    return inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def seg_intersect(p1, p2, q1, q2):
    """两线段是否相交（含端点接触视为相交）。"""
    d1, d2 = _orient(q1, q2, p1), _orient(q1, q2, p2)
    d3, d4 = _orient(p1, p2, q1), _orient(p1, p2, q2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 and d2 and d3 and d4:
        return True
    return False


class SegIndex:
    """线段网格索引：用于"两点之间是否隔着墙线"的查询。"""

    def __init__(self, segs, cell=2000.0):
        self.cell = cell
        self.grid = defaultdict(list)
        self.segs = segs
        for i, (a, b) in enumerate(segs):
            for key in self._cells(a, b):
                self.grid[key].append(i)

    def _cells(self, a, b):
        c = self.cell
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for i in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for j in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                yield (i, j)

    def crosses(self, a, b, skip=None):
        seen = {skip} if skip is not None else set()
        for key in self._cells(a, b):
            for i in self.grid.get(key, ()):
                if i in seen:
                    continue
                seen.add(i)
                q1, q2 = self.segs[i]
                if seg_intersect(a, b, q1, q2):
                    return True
        return False

    def near_segs(self, p, r):
        """网格上落在 p 周围 r 范围内的线段（按序号去重排序，结果与线段顺序无关）。"""
        c = self.cell
        found = set()
        for i in range(int((p[0] - r) // c), int((p[0] + r) // c) + 1):
            for j in range(int((p[1] - r) // c), int((p[1] + r) // c) + 1):
                found.update(self.grid.get((i, j), ()))
        return [self.segs[i] for i in sorted(found)]


class PointIndex:
    """点网格索引：半径查询。"""

    def __init__(self, items, cell=3000.0):
        self.cell = cell
        self.grid = defaultdict(list)
        for it in items:
            p = it[0]
            self.grid[(int(p[0] // cell), int(p[1] // cell))].append(it)

    def near(self, p, r):
        c = self.cell
        out = []
        for i in range(int((p[0] - r) // c), int((p[0] + r) // c) + 1):
            for j in range(int((p[1] - r) // c), int((p[1] + r) // c) + 1):
                for it in self.grid.get((i, j), ()):
                    if math.dist(it[0], p) <= r:
                        out.append(it)
        return out


def object_id(kind, *parts):
    """稳定的对象编号：类别前缀 + 由类别与位置等算出的 8 位摘要。同一份图纸重复读取、重新检查时不变。"""
    import hashlib
    raw = kind + "|" + "|".join(str(round(p) if isinstance(p, float) else p) for p in parts)
    return f"{kind}-{hashlib.md5(raw.encode('utf-8')).hexdigest()[:8]}"
