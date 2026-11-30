# -*- coding: utf-8 -*-
"""三方文字对齐：把 A（校对库）中的一个区间映射到 B（知识库）或 C（OCR）中的对应区间。"""
import difflib


class Alignment:
    """a、b 为归一化文字。记录 a 中每个处于 equal 块内的位置对应的 b 位置。"""

    def __init__(self, a, b):
        self.a, self.b = a, b
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        self.ops = sm.get_opcodes()
        self.map = [None] * len(a)
        for tag, i1, i2, j1, j2 in self.ops:
            if tag == "equal":
                for k in range(i2 - i1):
                    self.map[i1 + k] = j1 + k
        self.diffs = [op for op in self.ops if op[0] != "equal"]

    def span(self, i1, i2, anchor=2):
        """a[i1:i2] 在 b 中的对应文字。两侧需各有 anchor 个连续对齐字符作锚点，否则返回 None（未定位）。
        区间位于文本开头或结尾时，该侧不要求锚点。"""
        a = self.a
        if i1 > 0:
            left = [self.map[k] for k in range(max(0, i1 - anchor), i1)]
            if any(x is None for x in left) or any(left[t + 1] != left[t] + 1 for t in range(len(left) - 1)):
                return None
            j1 = left[-1] + 1
        else:
            j1 = None
        if i2 < len(a):
            right = [self.map[k] for k in range(i2, min(len(a), i2 + anchor))]
            if any(x is None for x in right) or any(right[t + 1] != right[t] + 1 for t in range(len(right) - 1)):
                return None
            j2 = right[0]
        else:
            j2 = None
        if j1 is None and j2 is None:
            return self.b
        if j1 is None:  # 开头：向左取与 a 区间等长的文字
            j1 = max(0, j2 - (i2 - i1))
        if j2 is None:
            j2 = min(len(self.b), j1 + (i2 - i1))
        if j2 < j1:
            return None
        return self.b[j1:j2]

    def span_idx(self, i1, i2, anchor=2):
        """同 span，但返回 b 中的下标区间 (j1, j2)。"""
        s = self.span(i1, i2, anchor)
        if s is None:
            return None
        if i1 > 0:
            j1 = self.map[i1 - 1] + 1
        elif i2 < len(self.a):
            j1 = self.map[i2] - len(s)
        else:
            j1 = 0
        return j1, j1 + len(s)

    def ratio_window(self):
        """a 中被对齐字符的比例。"""
        return sum(1 for x in self.map if x is not None) / max(1, len(self.a))
