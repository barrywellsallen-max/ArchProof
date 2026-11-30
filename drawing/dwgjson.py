# -*- coding: utf-8 -*-
"""读取 `dwgread -O JSON` 的输出。

LibreDWG 0.13.3 的 JSON 有几处需要容错（实测，见 docs/图纸自查模块设计.md 第 3 节）：
1. 非法数值 nan、-nan、inf：替换为 Python json 认可的 NaN / Infinity 后再解析；
2. 字符串编码：R2004 及以前的图，字符串是图纸代码页的原始字节（GBK），也有 UTF-8；
   整份文件按 latin-1 读入（字节与字符一一对应），再对每个用到的字符串先试 UTF-8、再试 GBK；
3. R2007 及以后的图（字符串为 UTF-16），两个平台的输出都有问题：
   Linux 版（print_wcquote）U+0100 起输出 UTF-8，但 U+0080–U+00FF（× ° ± ² 等）输出为单字节，同一字符串里两种混用，须用 fix_tu_str 解码；
   Windows 版（fprintf %ls）在第一个 U+0100 起的字符（中文）处截断，由调用方先 dwgrewrite 转存为 R2000 再读；
4. 句柄只保留低 16 位：图中对象超过 65535 个时会撞号（DXF 输出同样如此）。
   对策：OBJECTS 按句柄升序输出，按顺序"展开回绕"即可还原真实句柄（不单调时放弃还原）；
   相对引用（码 6/8/10/12）由本对象真实句柄推算，精确；绝对引用中长度 ≤ 2 字节的精确，
   长度 3 字节的被截断，按"目标对象类型"在候选中消歧，消不掉的记为"引用不确定"，由上层计入读取完整性。
"""
import json
import math
import re
from collections import defaultdict

UNICODE_VERSIONS = {"AC1021", "AC1024", "AC1027", "AC1032"}   # R2007 及以后：字符串为 UTF-16

_NAN_RE = re.compile(r"(?<=[\s\[,:])-?nan\b")
_INF_RE = re.compile(r"(?<=[\s\[,:])(-?)inf\b")


def load_json_text(path):
    """返回 (dict, 修正的非法数值个数)。"""
    with open(path, "rb") as f:
        raw = f.read().decode("latin-1")
    try:
        return json.loads(raw, strict=False), 0
    except json.JSONDecodeError:
        pass
    n = len(_NAN_RE.findall(raw)) + len(_INF_RE.findall(raw))
    raw = _NAN_RE.sub("NaN", raw)
    raw = _INF_RE.sub(r"\1Infinity", raw)
    return json.loads(raw, strict=False), n


def fix_str(s):
    """把按 latin-1 读入的字符串还原为正确文字；无法解码返回 None。"""
    if s is None:
        return None
    if not isinstance(s, str):
        return str(s)
    if all(ord(c) < 128 for c in s):
        return s
    if any(ord(c) > 255 for c in s):  # 来自 JSON 的 \\uXXXX 转义，已是 Unicode
        return s
    b = s.encode("latin-1")
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


# U+0100 起的字符输出的 UTF-8 序列（不含 4 字节：LibreDWG 对代理对逐个输出）。
# 不含 C2、C3（U+0080–U+00FF 不会输出为 UTF-8）与 D7（U+05C0–U+05FF 是希伯来文，这里的 D7 只会是"×"）
_TU_SEQ = re.compile("[\xc4-\xd6\xd8-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}")


def _tu_seq(m):
    try:
        return m.group().encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:   # 不是合法序列（如单独的代理码点）：保留原字节，由乱码检查发现
        return m.group()


def fix_tu_str(s):
    """R2007+ 图 JSON 的字符串还原：UTF-8 序列之外的单字节本身就是 U+0080–U+00FF，不是 GBK。
    "270×7=1890"的"×"是字节 D7，按 fix_str 解不了；"°C"是 B0 43，按 GBK 会被错解成汉字。"""
    if s is None:
        return None
    if not isinstance(s, str):
        return str(s)
    return _TU_SEQ.sub(_tu_seq, s)


_U_ESC = re.compile(r"\\U\+([0-9A-Fa-f]{4})")
_M_ESC = re.compile(r"\\M\+[0-9]([0-9A-Fa-f]{4})")


def decode_cad_escapes(s):
    """处理 CAD 文字中的 \\U+XXXX（Unicode）与 \\M+nXXXX（双字节代码页，按 GBK）。"""
    if not s or "\\" not in s:
        return s
    s = _U_ESC.sub(lambda m: chr(int(m.group(1), 16)), s)

    def _m(m):
        try:
            return bytes.fromhex(m.group(1)).decode("gbk")
        except (UnicodeDecodeError, ValueError):
            return "\ufffd"
    return _M_ESC.sub(_m, s)


def _num(v, default=None):
    if isinstance(v, (int, float)) and not (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return float(v)
    return default


def pt(v):
    """坐标 → (x, y)；含 nan/inf 或缺失返回 None。"""
    if not isinstance(v, list) or len(v) < 2:
        return None
    x, y = _num(v[0]), _num(v[1])
    if x is None or y is None:
        return None
    return (x, y)


class JsonDoc:
    """对 JSON 对象建索引（还原真实句柄），提供引用解析。"""

    def __init__(self, data):
        self.data = data
        self.objects = data.get("OBJECTS") or []
        self.version = (data.get("FILEHEADER") or {}).get("version", "")
        self.fix = fix_tu_str if self.version in UNICODE_VERSIONS else fix_str   # 本文件字符串的解码方式
        self.header = data.get("HEADER") or {}
        self.classes = data.get("CLASSES") or []
        self.real = {}          # id(obj) -> 真实句柄
        self.by_real = {}
        self.handles_restored = self._restore_handles()
        self.max_handle = max(self.by_real) if self.by_real else 0
        self.ref_stats = defaultdict(lambda: {"ok": 0, "missing": 0, "ambiguous": 0})
        self._class_by_number = {c.get("number"): c for c in self.classes}

    def _restore_handles(self):
        prev, wrap, ok = -1, 0, True
        for o in self.objects:
            h = o.get("handle")
            if not (isinstance(h, list) and len(h) >= 3 and isinstance(h[2], int)):
                continue
            v = h[2]
            if h[1] >= 3:
                cand = v + 65536 * max(wrap, 1)
                if cand <= prev:
                    wrap = max(wrap, 1) + 1
                    cand = v + 65536 * wrap
            else:
                cand = v
            if cand <= prev:
                ok = False
            prev = max(prev, cand)
            self.real[id(o)] = cand
            self.by_real.setdefault(cand, o)
        if not ok:  # 不单调：放弃还原，按原值建索引（撞号的引用一律按类型消歧或判不确定）
            self.real.clear()
            self.by_real.clear()
            multi = defaultdict(list)
            for o in self.objects:
                h = o.get("handle")
                if isinstance(h, list) and len(h) >= 3:
                    multi[h[2]].append(o)
            self._multi = multi
        return ok

    @staticmethod
    def kind(o):
        return o.get("entity") or o.get("object") or ""

    def handle_of(self, o):
        return self.real.get(id(o))

    def _candidates(self, o, r):
        """引用的候选真实句柄列表。"""
        if not isinstance(r, list) or len(r) < 3:
            return []
        code, size, val = r[0], r[1], r[2]
        absval = r[3] if len(r) >= 4 else val
        if not self.handles_restored:
            v = absval if isinstance(absval, int) else None
            return [("multi", v)] if v else []
        own = self.handle_of(o)
        if code in (6, 8, 10, 12):
            if own is None:
                return []
            if code in (6, 8):
                return [own + 1 if code == 6 else own - 1]
            sign = 1 if code == 10 else -1
            if size <= 2:
                return [own + sign * val]
            # 偏移量同样被截断为低 16 位：真实偏移 = val + 65536k（k ≥ 1，长度 3 字节说明偏移 ≥ 65536）
            out = []
            for k in range(1, (self.max_handle >> 16) + 2):
                t = own + sign * (val + 65536 * k)
                if 0 < t <= self.max_handle:
                    out.append(t)
            return out
        if not isinstance(absval, int) or absval <= 0 or absval >= 1 << 40:
            return []
        if size <= 2:
            return [absval]
        base = absval & 0xFFFF
        return [base + 65536 * k for k in range(1, (self.max_handle >> 16) + 2)]

    def resolve(self, o, key, kinds, purpose):
        """解析对象 o 的引用字段 key，目标类型须在 kinds 内；返回对象或 None，并记统计。"""
        r = o.get(key)
        if r is None or (isinstance(r, list) and len(r) >= 3 and r[-1] == 0 and r[2] == 0):
            self.ref_stats[purpose]["missing"] += 1
            return None
        cands = []
        for c in self._candidates(o, r):
            if isinstance(c, tuple):
                cands.extend(x for x in self._multi.get(c[1], ()) if self.kind(x) in kinds)
            else:
                t = self.by_real.get(c)
                if t is not None and self.kind(t) in kinds:
                    cands.append(t)
        if len(cands) == 1:
            self.ref_stats[purpose]["ok"] += 1
            return cands[0]
        self.ref_stats[purpose]["ambiguous" if cands else "missing"] += 1
        return None

    def class_name(self, class_id):
        c = self._class_by_number.get(class_id)
        return (c or {}).get("dxfname") or ""
