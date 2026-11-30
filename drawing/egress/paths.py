# -*- coding: utf-8 -*-
"""公共空间内的最短可走路径：每个房间多边形内建可见性图（门的取样点 + 多边形凹角），门处用一条穿墙边连接两侧，Dijkstra 求最短路。
只走公共空间与门洞；路径长度是折线长度。可见性判断用多边形本身（外扩 1 mm 容差），不考虑家具。"""
import heapq
import math

from shapely.geometry import LineString, MultiLineString, Point, Polygon


def reflex_vertices(poly):
    """多边形的凹角顶点（内角 > 180°）。路径只可能在这些点转弯。"""
    coords = list(poly.exterior.coords)[:-1]
    if not poly.exterior.is_ccw:
        coords = coords[::-1]
    out = []
    n = len(coords)
    for i in range(n):
        a, b, c = coords[i - 1], coords[i], coords[(i + 1) % n]
        if (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) < 0:
            out.append((round(b[0], 1), round(b[1], 1)))
    return sorted(out)


class Graph:
    """节点：(x, y) 取整到 mm；边：无向带长度。结果确定：节点与邻接都按坐标排序。"""

    def __init__(self):
        self.adj = {}

    def add_edge(self, a, b, weight=None):
        w = math.dist(a, b) if weight is None else weight
        self.adj.setdefault(a, {})
        self.adj.setdefault(b, {})
        if b not in self.adj[a] or w < self.adj[a][b]:
            self.adj[a][b] = self.adj[b][a] = w

    def shortest(self, start, targets):
        """→ (终点, 路径点列, 长度)；到不了时 None。距离相同时按坐标取最小的终点，保证结果一致。"""
        if start not in self.adj:
            return None
        targets = set(targets)
        dist, prev = {start: 0.0}, {}
        heap = [(0.0, start)]
        done = set()
        while heap:
            d, u = heapq.heappop(heap)
            if u in done:
                continue
            done.add(u)
            if u in targets:
                path = [u]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                return u, path[::-1], d
            for v in sorted(self.adj[u]):
                nd = d + self.adj[u][v]
                if v not in dist or nd < dist[v] - 1e-9:
                    dist[v], prev[v] = nd, u
                    heapq.heappush(heap, (nd, v))
        return None


def add_room(graph, poly, points):
    """把一个房间内的取样点与凹角连成可见性图。poly 为 shapely 多边形（可带洞），points 为落在房间内的门取样点。"""
    verts = sorted(set(points) | set(reflex_vertices(poly)))
    area = poly.buffer(1.0)
    for i, a in enumerate(verts):
        for b in verts[i + 1:]:
            if area.covers(LineString([a, b])):
                graph.add_edge(a, b)


def _main_axis(poly):
    """房间的主方向：最长边的单位向量。"""
    cs = list(poly.exterior.coords)
    a, b = max(zip(cs, cs[1:]), key=lambda e: math.dist(e[0], e[1]))
    ln = math.dist(a, b) or 1.0
    return (b[0] - a[0]) / ln, (b[1] - a[1]) / ln


def _extent(p, d, poly):
    total = 0.0
    for sgn in (1, -1):
        hit = LineString([(p.x, p.y), (p.x + sgn * d[0] * 60000, p.y + sgn * d[1] * 60000)]).intersection(poly.boundary)
        if hit.is_empty:
            return None
        total += min(p.distance(g) for g in getattr(hit, "geoms", [hit]))
    return total


def narrowest(path_points, polys, step, skip):
    """路径经过这些房间处的最窄净宽（mm）：沿路径每 step 取一点，沿房间主方向与其垂直方向量到边界，取较小的一个，再在各点中取最小；
    离路径两端 skip 以内不量（门洞附近）。不沿路径法线量：路径常是斜线，法线会量到墙角，得到假的窄值。→ (净宽, 位置) 或 None。"""
    line = LineString(path_points)
    if line.length <= 2 * skip:
        return None
    best = None
    d = skip
    while d <= line.length - skip:
        p = line.interpolate(d)
        d += step
        poly = next((g for g in polys if g.contains(p)), None)
        if poly is None:
            continue
        ux, uy = _main_axis(poly)
        ws = [_extent(p, (ux, uy), poly), _extent(p, (-uy, ux), poly)]
        if None in ws:
            continue
        w = min(ws)
        if best is None or w < best[0]:
            best = (w, (round(p.x), round(p.y)))
    return best


def inner_walls(poly, wall_lines, min_mm, inset_mm):
    """房间轮廓内部没有围合的墙线（墙端留缺口时，墙体两线之间的夹缝会并入房间，靠走道一侧的墙线就落在轮廓内，V0.3.1）。
    只取落在轮廓内缩 inset_mm 之后、长度不小于 min_mm 的部分；轮廓边界上的墙线不算。→ 几何对象或 None。"""
    core = poly.buffer(-inset_mm, join_style="mitre")
    if core.is_empty:
        return None
    out = []
    for a, b in wall_lines:
        inside = LineString([a, b]).intersection(core)
        for g in getattr(inside, "geoms", [inside]):
            if g.geom_type == "LineString" and g.length >= min_mm:
                out.append(list(g.coords))
    return MultiLineString(out) if out else None


def _probe(p, d, poly, inner=None):
    """过点 p、沿方向 d 量到房间边界（inner：轮廓内没有围合的墙线，同样算边界）→ (总宽, 一端, 另一端)；有一侧碰不到边界时 None。"""
    bound = poly.boundary if inner is None else poly.boundary.union(inner)
    ends = []
    for sgn in (1, -1):
        ray = LineString([(p.x, p.y), (p.x + sgn * d[0] * 60000, p.y + sgn * d[1] * 60000)])
        hit = ray.intersection(bound)
        if hit.is_empty:
            return None
        ends.append(p.distance(min(getattr(hit, "geoms", [hit]), key=p.distance)))
    return ends[0] + ends[1], (p.x + d[0] * ends[0], p.y + d[1] * ends[0]), (p.x - d[0] * ends[1], p.y - d[1] * ends[1])


def clearances(path_points, spaces, step, skip, doors=(), door_skip=0.0, inner=None):
    """路线在每个公共空间内的最窄净宽（R16）：量法同 narrowest，按空间分别取最小，并给出量取线段。
    doors：路线经过的门洞中心，door_skip 以内不量（门洞处不按走道量）。spaces：[(编号, 多边形)]。inner：{编号: 轮廓内没有围合的墙线}。
    → {编号: {width_mm, at, seg, inner_wall}}；inner_wall：最窄处是否量到了这种墙线。"""
    inner = inner or {}
    line = LineString(path_points)
    out = {}
    d = skip
    while d <= line.length - skip:
        p = line.interpolate(d)
        d += step
        if any(p.distance(Point(c)) <= door_skip for c in doors):
            continue
        hit = next(((rid, g) for rid, g in spaces if g.contains(p)), None)
        if hit is None:
            continue
        ux, uy = _main_axis(hit[1])
        extra = inner.get(hit[0])
        got = [x for x in (_probe(p, (ux, uy), hit[1], extra), _probe(p, (-uy, ux), hit[1], extra)) if x]
        if len(got) < 2:
            continue
        w, a, b = min(got, key=lambda x: x[0])
        if hit[0] not in out or w < out[hit[0]]["width_mm"]:
            out[hit[0]] = {"width_mm": w, "at": [round(p.x), round(p.y)], "seg": [[round(a[0]), round(a[1])], [round(b[0]), round(b[1])]],
                           "inner_wall": extra is not None and any(extra.distance(Point(q)) < 1 for q in (a, b))}
    return out


def to_poly(outline):
    g = Polygon(outline).buffer(0)
    if g.geom_type == "MultiPolygon":
        g = max(g.geoms, key=lambda x: x.area)
    return g


__all__ = ["Graph", "add_room", "clearances", "inner_walls", "narrowest", "reflex_vertices", "to_poly", "Point"]
