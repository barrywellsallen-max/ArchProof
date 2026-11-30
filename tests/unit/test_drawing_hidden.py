# -*- coding: utf-8 -*-
"""读图过滤 CAD 中不显示的内容（10/26）：图层位定义、图元不可见、关闭 / 冻结图层、块内 0 层继承、动态块可见性。"""
import unittest

from drawing.dwgjson import JsonDoc
from drawing.model import Doc, walk


def _obj(kind, val, **kw):
    o = {"handle": [0, 2, val]}
    o["entity" if kind not in ("LAYER", "BLOCK_HEADER") else "object"] = kind
    o.update(kw)
    return o


def lay(h):
    return [5, 2, h, h]


def owner(h):
    return [4, 2, h, h]


# 图层（R2000+ flag0，含线宽位 0x03E0）：1 冻结、2 关闭、16 打印
LAYERS = [_obj("LAYER", 100, name="0", flag0=1008), _obj("LAYER", 101, name="墙", flag0=16 | 0x3E0),
          _obj("LAYER", 102, name="家具", flag0=178), _obj("LAYER", 103, name="冻结层", flag0=17),
          _obj("LAYER", 104, name="辅助线-不打印", flag0=0), _obj("LAYER", 105, name="Defpoints", flag0=992)]


def line(h, layer, x, owner_h=None, **kw):
    o = _obj("LINE", h, layer=lay(layer), start=[x, 0.0, 0.0], end=[x, 100.0, 0.0], **kw)
    if owner_h:
        o["ownerhandle"] = owner(owner_h)
        o["entmode"] = 0
    else:
        o["entmode"] = 2
    return o


def build(filter_hidden=True):
    objs = list(LAYERS)
    objs.append(_obj("BLOCK_HEADER", 200, name="椅子", base_pt=[0.0, 0.0, 0.0]))
    objs += [line(301, 100, 1.0, 200),                       # 块内 0 层：随块参照的图层
             line(302, 101, 2.0, 200),                       # 块内"墙"层
             line(303, 100, 3.0, 200, invisible=1),          # 块内自身不可见
             line(304, 102, 4.0, 200)]                       # 块内在关闭的"家具"层
    objs.append(_obj("BLOCK_HEADER", 201, name="*U7", base_pt=[0.0, 0.0, 0.0]))   # 动态块：可见性状态之外的图形带不可见标志
    objs += [line(311, 100, 11.0, 201), line(312, 100, 12.0, 201, invisible=1), line(313, 100, 13.0, 201, invisible=1)]

    def ins(h, block, layer, x, **kw):
        return _obj("INSERT", h, entmode=2, layer=lay(layer), block_header=[5, 2, block, block], ins_pt=[x, 0.0, 0.0],
                    scale=[1.0, 1.0, 1.0], rotation=0.0, **kw)
    objs += [ins(401, 200, 101, 1000.0),                     # 墙层上的块参照：块内 0 层与墙层图元显示
             ins(402, 200, 102, 2000.0),                     # 关闭图层上的块参照：整块不参与
             ins(403, 200, 101, 3000.0, invisible=1),        # 不可见的块参照：整块不参与
             ins(404, 201, 101, 4000.0),
             line(501, 103, 5000.0),                         # 冻结图层
             line(502, 104, 6000.0),                         # 不打印图层：照常读取
             line(503, 101, 7000.0, invisible=1),            # 模型空间不可见
             _obj("TEXT", 504, entmode=2, layer=lay(101), ins_pt=[8000.0, 0.0], text_value="卧室", invisible=1)]
    return Doc(JsonDoc({"OBJECTS": objs}), trust_text=True, filter_hidden=filter_hidden)


def world_lines(doc):
    return sorted(round(it.m[4] + it.ent.p[0]) for it in walk(doc, lambda e, p: e.kind == "LINE"))


class TestLayerFlags(unittest.TestCase):
    def test_flag_bits(self):
        st = build().layer_state
        self.assertEqual(st["家具"], {"frozen": False, "off": True, "noplot": False})       # 178 & 0x1F = 18：关闭、打印
        self.assertEqual(st["冻结层"], {"frozen": True, "off": False, "noplot": False})
        self.assertTrue(st["辅助线-不打印"]["noplot"])
        self.assertTrue(st["Defpoints"]["noplot"])                                          # Defpoints 恒不打印
        self.assertEqual(st["墙"], {"frozen": False, "off": False, "noplot": False})        # 线宽位不影响


class TestFilter(unittest.TestCase):
    def test_visible_lines_only(self):
        d = build()
        # 401：块内 0 层（1001）与墙层（1002）；404 动态块只剩可见状态（4011）；不打印层照常（6000）
        self.assertEqual(world_lines(d), [1001, 1002, 4011, 6000])
        self.assertFalse([e for e in d.model if e.kind == "TEXT"])

    def test_stats(self):
        hs = build().hidden_stats()
        self.assertEqual(hs["原因"], {"图元不可见": 6, "图层关闭": 2, "图层冻结": 1})
        self.assertEqual(hs["块名"]["*U7"], 2)
        self.assertEqual(hs["块名"]["椅子"], 2)                  # 块内不可见 1、关闭图层 1（块定义中各计一次）

    def test_switch_off(self):
        d = build(filter_hidden=False)
        self.assertEqual(d.hidden, [])
        self.assertEqual(len(world_lines(d)), 4 * 3 + 3 + 3)   # 3 个椅子块参照各 4 条 + 动态块 3 条 + 模型空间 3 条
        self.assertEqual(sum(1 for e in d.model if e.hidden), 5)   # 只标记、不移出


if __name__ == "__main__":
    unittest.main()
