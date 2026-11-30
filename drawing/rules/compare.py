# -*- coding: utf-8 -*-
"""两个版本的检查结果比对（10/23）：重新检查后的"问题数变化"与"结论发生变化的检查项"都由这里算出，保证两者逐项相加能对上。

检查项的比对键 = (规则, 检查项名称, object_id, 同名同对象中的第几项)。object_id 不能单独作键：同一句说明可同时产生
"扶手高度"与"水平段栏杆高度"两个检查项（object_id 相同，便于按句修正数值），只按 object_id 比对会把两项错配
（10/23 截图 13c：只改 2 层层高，却显示 R3"通过 → 问题"）。
"""
from collections import Counter

COUNT_KEYS = ("问题", "建议", "需核对", "未发现问题")


def item_counts(res):
    """四档计数（按检查项计；"未纳入检查""不检查""不适用"不计）。"""
    out = {k: 0 for k in COUNT_KEYS}
    for r in (res or {}).get("rules", []):
        for it in r.get("items", []):
            if it.get("status") in out:
                out[it["status"]] += 1
    return out


def keyed_items(res):
    """{比对键: (规则编号, 检查项)}。"""
    seen, out = Counter(), {}
    for r in (res or {}).get("rules", []):
        for it in r.get("items", []):
            base = (r["id"], it["item"], it.get("object_id") or "")
            seen[base] += 1
            out[base + (seen[base],)] = (r["id"], it)
    return out


def diff(prev, new):
    """→ {"counts": (旧四档, 新四档), "changed": [{rule_id, key, item, location, old, new}]}。
    changed 只列结论不同的检查项（含新增 / 消失的项，old 或 new 为 None）；按四档计的变化与 changed 逐项相加一致。"""
    a, b = keyed_items(prev), keyed_items(new)
    # 名称变了的同一对象（如楼梯改为检修后"楼梯踏步线（…）"→"楼梯（…）"）：同规则内 object_id 唯一对应时按同一项比对
    only_a = [k for k in a if k not in b]
    only_b = [k for k in b if k not in a]
    pair = {}
    for k in only_a:
        cands = [x for x in only_b if x[0] == k[0] and k[2] and x[2] == k[2]]
        if len(cands) == 1 and sum(1 for y in only_a if y[0] == k[0] and y[2] == k[2]) == 1:
            pair[k] = cands[0]
    paired_b = set(pair.values())
    changed = []
    for k in list(a) + [k for k in b if k not in a and k not in paired_b]:
        o, n = a.get(k), b.get(pair.get(k, k))
        so, sn = (o[1]["status"] if o else None), (n[1]["status"] if n else None)
        if so != sn:
            it = (n or o)[1]
            changed.append({"rule_id": k[0], "key": k, "item": it["item"], "location": (it.get("location") or {}).get("text", ""),
                            "old": so, "new": sn})
    return {"counts": (item_counts(prev), item_counts(new)), "changed": changed}


def counts_from_changes(before, changed):
    """由旧计数与逐项变化推出新计数（用于核对"问题数变化"与"结论变化的检查项"是否一致）。"""
    out = dict(before)
    for c in changed:
        if c["old"] in out:
            out[c["old"]] -= 1
        if c["new"] in out:
            out[c["new"]] += 1
    return out
