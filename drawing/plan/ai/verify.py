# -*- coding: utf-8 -*-
"""依据的真实性：模型在依据中提到的块名、文字、尺寸、家具洁具等，是否确实存在于该房间的读图数据中。

三类引用：
1. 尺寸（如 1800x2000、700*390）：须在该房间的文字或尺寸标注中出现；
2. 西文 / 数字名称（如块名 SOFA、图层 EVTR）：须在该房间的块名、图层名或文字中出现；
3. 家具、洁具、厨具、楼梯电梯等物件：须有对应类别的图块或图层图元（家具 / 洁具 / 楼梯 / 电梯）或含关键词的块名、文字。
   前面带"无、没有、未见、缺少、不含"等否定词的提及不算引用；
   所在分句说的是相邻房间（紧邻、旁边、上方为、通向……）或图例颜色（"紫色为楼梯与电梯"）的物件提及不算本房间的引用。
核对分两级：
- 不在本房间：引用在该房间的读图数据中找不到；
- 编造：在本房间和整张局部图（B 看到的范围，文字模型只看本房间数据）中都找不到——这是幻觉率的口径；
  在局部图中有、本房间没有的记为"引用错位"（多为把相邻房间的标注说成本房间的）。
"""
import re

SIZE = re.compile(r"(\d{3,4})\s*[xX×*＊]\s*(\d{3,4})")
LATIN = re.compile(r"[A-Za-z$][A-Za-z0-9_$\-]{2,}")
STOP = {"json", "cad", "dwg", "t3", "category", "confidence", "basis", "mm", "m2", "png"}
NEG = re.compile(r"(无|没有|未见|未|不含|缺少|没|并非|不是|非)[^，。；,;]{0,3}$")
OBJECTS = {
    "床": ("家具",), "沙发": ("家具",), "餐桌": ("家具",), "衣柜": ("家具",), "书桌": ("家具",), "茶几": ("家具",),
    "电视": ("家具",), "椅": ("家具",),
    "坐便": ("洁具", "家具"), "马桶": ("洁具", "家具"), "蹲便": ("洁具", "家具"), "洗手盆": ("洁具", "家具"),
    "洗脸盆": ("洁具", "家具"), "台盆": ("洁具", "家具"), "面盆": ("洁具", "家具"), "浴缸": ("洁具", "家具"),
    "淋浴": ("洁具", "家具"), "洗衣机": ("洁具", "家具"), "地漏": ("洁具", "家具"),
    "灶": ("洁具", "家具"), "洗菜盆": ("洁具", "家具"), "水槽": ("洁具", "家具"), "冰箱": ("洁具", "家具"),
    "油烟机": ("洁具", "家具"), "橱柜": ("洁具", "家具"),
    "踏步": ("楼梯",), "楼梯": ("楼梯",), "梯段": ("楼梯",),
    "轿厢": ("电梯", "楼梯"), "电梯": ("电梯", "楼梯"),
}


NEIGHBOR = re.compile(r"紧邻|相邻|邻近|旁边|旁|隔壁|一侧|两侧|上方|下方|左侧|右侧|前方|后方|对面|外侧|通向|连接|相连|连通|另一|并列|对称|附近|周边|颜色|色为|色线|绿色|紫色|蓝色|黑色|灰色|红色")
PROSE = re.compile(r"^[A-Z][a-z]+$")          # 首字母大写的英文单词（如 Water Closet 的解释），视为行文


def _norm(s):
    return re.sub(r"\s+", "", s or "").lower()


def references(basis):
    """依据中的引用：[(类型, 内容)]。"""
    out = []
    for m in SIZE.finditer(basis or ""):
        out.append(("尺寸", f"{m.group(1)}x{m.group(2)}"))
    for m in LATIN.finditer(SIZE.sub(" ", basis or "")):          # 尺寸已单独核对，先去掉以免"x1600"被当作名称
        t = m.group(0)
        if t.lower() in STOP or sum(ch.isalpha() for ch in t) < 2 or (t.isalpha() and t.islower()) or PROSE.match(t):
            continue                                              # 全小写的英文单词（如回答中夹杂的 likely）视为行文
        out.append(("名称", t))
    clauses = [c for c in re.split(r"[，。；;,、（）()\n]", basis or "") if c]
    for kw in OBJECTS:
        for c in clauses:
            m = re.search(kw, c)
            if m and not NEG.search(c[:m.start()][-8:]) and not NEIGHBOR.search(c):
                out.append(("物件", kw))
                break
    return out


def _found(kind, val, ev, extra=""):
    if kind == "尺寸":
        sizes = {f"{a}x{b}" for t in ev["texts"] + ev["dims"] for a, b in SIZE.findall(t)}
        return val in sizes or "x".join(reversed(val.split("x"))) in sizes
    hay = _norm(" ".join(ev["texts"] + ev["blocks"] + ev["dims"] + ev["layers"]) + " " + extra)
    if kind == "名称":
        return _norm(val) in hay
    return any(ev["classes"].get(c, 0) > 0 for c in OBJECTS[val]) or val in hay


def check(basis, ev, extra="", ev_crop=None):
    """ev：本房间的读图数据（Scene.evidence）；extra：给模型的输入文本（A 的特征 JSON），其中出现的名称也算存在；
    ev_crop：整张局部图范围的读图数据（只对 B）。返回 (引用, 不在本房间的引用, 编造的引用)。"""
    refs = references(basis)
    missing = [(k, v) for k, v in refs if not _found(k, v, ev, extra)]
    fabricated = [(k, v) for k, v in missing if ev_crop is None or not _found(k, v, ev_crop)]
    return refs, missing, fabricated
