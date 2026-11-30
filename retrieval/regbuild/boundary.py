# -*- coding: utf-8 -*-
"""regbuild 专用的切分前通用行纠偏（不改变个人库与内部库路径）：
1. 借配方中公开的条文号顺序，拆开/剥离粘连在条文号前后的页码、章号、款号或句末同行的下一条文；
2. 修正双栏/跨页导致的相邻条文之间错位落入下一条开头的尾款（如第 k 款紧跟在新条文号与第 1 款之间）；
3. 修正《引用标准名录》双栏阅读导致的编号条目局部倒序。
"""
import re

from retrieval.personal import clauses
from retrieval.v2tools import new_docs

_CID_RE = r"(?:[0-9]+\.[0-9]+\.[0-9]+|[A-Z]\.[0-9]+\.[0-9]+)"
_PREFIX_SPACE_RE = re.compile(rf"^\s*\d+\s+({_CID_RE})(?![0-9.])(.*)$")
_PREFIX_DOT_RE = re.compile(rf"^\s*\d+\.({_CID_RE})(?![0-9.])(.*)$")
_MID_CLAUSE_RE = re.compile(rf"(?<=[。；？！])\s*({_CID_RE})(?![0-9.])(?:\s+|(?=[一-鿿]))")
_ITEM_NUM_RE = re.compile(r"^([0-9]+)\s*[一-鿿]")
_ITEM1_RE = re.compile(r"^1(?![0-9.])\s*[一-鿿]")
_STD_ENTRY_RE = re.compile(r"^(\d+)\s+《")


def _is_heading(line: str) -> bool:
    return bool(
        re.match(r"^#{1,6}\s+", line)
        or clauses.HEAD_RE.fullmatch(line)
        or clauses.SECTION_RE.fullmatch(line)
        or new_docs.APPENDIX_HEAD_RE.match(line)
    )


def expected_clause_order(spec: dict) -> list[str]:
    """按配方记录顺序提取去重后的期望条文号序列。"""
    order, seen = [], set()
    for entry in spec.get("记录", []):
        skel = entry.get("骨架", {})
        if skel.get("资料类型") in ("规范条文", "附录条文"):
            cid = skel.get("条文号", "")
            if cid and cid not in seen:
                order.append(cid)
                seen.add(cid)
    return order


def preprocess_lines(
    lines: list[tuple[int, int, str]],
    spec: dict,
    allow_any_start: bool = False,
) -> list[tuple[int, int, str]]:
    """按配方条文号顺序对识别行做通用边界纠偏，返回新的 (页码, 行号, 文字) 列表。"""
    expected = expected_clause_order(spec)
    if not expected:
        return lines
    valid_cids = set(expected)
    cid_pos = {c: idx for idx, c in enumerate(expected)}

    cur_pos = -1
    seen_actual: set[str] = set()

    def is_plausible_next(cid: str) -> bool:
        if cid not in valid_cids or cid in seen_actual:
            return False
        pos = cid_pos[cid]
        if cur_pos < 0 and allow_any_start:
            return True
        return cur_pos < pos <= cur_pos + 15

    # 第一步：剥离前缀粘连、拆分尾随数字粘连、拆开句末同行的下一条文号
    stage1: list[tuple[int, int, str]] = []
    for pno, ln, raw_t in lines:
        t = clauses.norm_ids(raw_t)
        m_p1 = _PREFIX_SPACE_RE.match(t)
        if m_p1 and is_plausible_next(m_p1.group(1)):
            t = m_p1.group(1) + m_p1.group(2)
        else:
            m_p2 = _PREFIX_DOT_RE.match(t)
            if m_p2 and is_plausible_next(m_p2.group(1)):
                t = m_p2.group(1) + m_p2.group(2)

        m_head = new_docs.CLAUSE_RE.match(t)
        if m_head:
            mcid = m_head.group(1)
            if mcid not in valid_cids:
                head_prefix, tail_num = mcid.rsplit(".", 1)
                for cut in range(len(tail_num) - 1, 0, -1):
                    cand = f"{head_prefix}.{tail_num[:cut]}"
                    if is_plausible_next(cand):
                        t = f"{cand} {tail_num[cut:]}{m_head.group(2)}"
                        break

        while True:
            m_c = new_docs.CLAUSE_RE.match(t)
            if m_c and m_c.group(1) in valid_cids:
                c = m_c.group(1)
                seen_actual.add(c)
                cur_pos = max(cur_pos, cid_pos[c])
            split_done = False
            for m_mid in _MID_CLAUSE_RE.finditer(t):
                cand = m_mid.group(1)
                if m_mid.start() > 0 and is_plausible_next(cand):
                    stage1.append((pno, ln, t[:m_mid.start()].rstrip()))
                    t = t[m_mid.start():].lstrip()
                    split_done = True
                    break
            if not split_done:
                stage1.append((pno, ln, t))
                break

    # 第二步：同节相邻两条文间，若下一条开头先出现 k = 上一条末款号 + 1 再出现第 1 款，把第 k 款归回上一条末尾
    reordered = list(stage1)
    clause_idxs = [i for i, (_, _, t) in enumerate(reordered) if new_docs.CLAUSE_RE.match(t)]
    for idx_pos in range(len(clause_idxs) - 1):
        c_start = clause_idxs[idx_pos]
        c_next = clause_idxs[idx_pos + 1]
        cid_prev = new_docs.CLAUSE_RE.match(reordered[c_start][2]).group(1)
        cid_next = new_docs.CLAUSE_RE.match(reordered[c_next][2]).group(1)
        if cid_prev.rsplit(".", 1)[0] != cid_next.rsplit(".", 1)[0]:
            continue
        if c_next > 0 and _is_heading(reordered[c_next - 1][2]):
            continue
        prev_last_item = 0
        for i in range(c_start + 1, c_next):
            m_it = _ITEM_NUM_RE.match(reordered[i][2])
            if m_it:
                prev_last_item = int(m_it.group(1))
        if prev_last_item < 1:
            continue
        c_after = clause_idxs[idx_pos + 2] if idx_pos + 2 < len(clause_idxs) else len(reordered)
        if c_next + 2 >= c_after:
            continue
        m_k = _ITEM_NUM_RE.match(reordered[c_next + 1][2])
        if m_k and int(m_k.group(1)) == prev_last_item + 1:
            item1_idx = None
            for j in range(c_next + 2, c_after):
                if _ITEM1_RE.match(reordered[j][2]):
                    item1_idx = j
                    break
                if _is_heading(reordered[j][2]):
                    break
            if item1_idx is not None:
                moved = reordered[c_next + 1:item1_idx]
                del reordered[c_next + 1:item1_idx]
                for offset, item in enumerate(moved):
                    reordered.insert(c_next + offset, item)
                clause_idxs[idx_pos + 1] += len(moved)

    # 第三步：《引用标准名录》内连续编号条目（1..N）若因双栏局部倒序，按编号恢复顺序
    in_std_list = False
    std_start = None
    for i, (_, _, t) in enumerate(reordered):
        if "引用标准名录" in t.replace(" ", ""):
            in_std_list = True
            std_start = i + 1
            continue
        if in_std_list:
            is_entry = bool(_STD_ENTRY_RE.match(t))
            if not is_entry or i == len(reordered) - 1:
                end = i + 1 if (is_entry and i == len(reordered) - 1) else i
                if std_start is not None and end - std_start >= 3:
                    block = reordered[std_start:end]
                    nums = [int(_STD_ENTRY_RE.match(x[2]).group(1)) for x in block]
                    if sorted(nums) == list(range(1, len(nums) + 1)) and nums != sorted(nums):
                        reordered[std_start:end] = [x for _, x in sorted(zip(nums, block), key=lambda p: p[0])]
                in_std_list = False

    return reordered
