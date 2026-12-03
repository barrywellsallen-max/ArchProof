# -*- coding: utf-8 -*-
"""R2 阳台与临空栏杆高度、R3 楼梯扶手与栏杆高度（读设计说明语句）。

只取 0.60–2.00 m 的高度值：语句中的"临空高度 24 m""挡水 100 mm 高"等不是栏杆高度，不能拿来判"未发现问题"。
护窗栏杆、落地窗等窗台防护语句已在读图层归为 window 类，不进入 R2。
"""
from drawing.rules.common import FAIL, PASS, UNKNOWN, clause, item, rule_result

C_BALCONY = clause("GB 55038", "4.1.15")
C_OUTER = clause("GB 55038", "4.2.8")
C_PUB_STAIR = clause("GB 55038", "4.2.2")
C_PRI_STAIR = clause("GB 55031", "6.6.1")


def _plausible(v):
    return v is not None and 0.6 <= v <= 2.0


def _uniq(rails, cat):
    seen, out = set(), []
    for r in rails:
        if r["category"] == cat and r["text"] not in seen:
            seen.add(r["text"])
            out.append(r)
    return out


def user_rails(a):
    """说明语句（含用户修正的数值）：按 object_id 用修正值替换读到的高度。"""
    uobj = (a.get("user") or {}).get("objects") or {}
    out = []
    for r in a.get("rails", []):
        u = uobj.get(r.get("object_id"))
        if u:
            r = dict(r)
            if "value_m" in u:
                r["heights"] = [{"value_m": u["value_m"], "raw": "用户提供", "pos": 0}]
            if "handrail_m" in u:
                r["handrail_m"] = u["handrail_m"]
            if "horizontal_m" in u:
                r["horizontal_m"], r["horizontal"] = u["horizontal_m"], True
        out.append(r)
    return out


def run_r2(a, premise):
    items = []
    for r in _uniq(user_rails(a), "balcony"):
        hs = [h["value_m"] for h in r["heights"] if _plausible(h["value_m"])]
        cl = C_BALCONY if "阳台" in r["text"] else C_OUTER
        quote = f"「{r['text'][:80]}」"
        if r.get("atlas") and not hs:
            items.append(item("说明语句", UNKNOWN, f"写明详见图集，图中未写高度：{quote}", cl, r["location"], object_id=r["object_id"], brief='未读到临空栏杆高度说明', notes=[]))
        elif not hs:
            items.append(item("说明语句", UNKNOWN, f"未写栏杆高度：{quote}", cl, r["location"], object_id=r["object_id"], brief='未读到临空栏杆高度说明', notes=[]))
        elif min(hs) < 1.2:
            items.append(item("说明语句", FAIL, f"栏杆高度 {min(hs):.2f} m，低于 1.20 m：{quote}", cl, r["location"], object_id=r["object_id"], brief=f'栏杆高 {min(hs):g} m，低于 1.20 m', notes=[]))
        else:
            items.append(item("说明语句", PASS, f"栏杆高度 {min(hs):.2f} m：{quote}", cl, r["location"], object_id=r["object_id"], brief=f'栏杆高 {min(hs):g} m', notes=[]))
    return rule_result("R2", "阳台与临空栏杆高度", items,
                       empty_finding="未读到阳台、外廊、上人屋面等临空栏杆高度的说明（护窗栏杆、落地窗栏杆不属本条）", empty_brief='未读到临空栏杆高度说明')


def _limits(kind):
    """→ (扶手限值, 水平段限值, 条文, 档位)。"""
    if kind == "公共":
        return 0.90, 1.20, C_PUB_STAIR
    return 1.10, 1.10, C_PRI_STAIR


def run_r3(a, premise):
    stmts = _uniq(user_rails(a), "stair")
    hand = [(r["handrail_m"], r) for r in stmts if _plausible(r.get("handrail_m"))]
    horiz = [(r["horizontal_m"], r) for r in stmts if r.get("horizontal") and _plausible(r.get("horizontal_m"))]
    kinds = ["公共", "套内"] if premise.stair_type == "不确定" else [premise.stair_type]
    items = []

    def judge(label, vals, idx):
        """每句单列一个检查项（10/22）；规则结论仍取最严重档。"""
        if not vals:
            what = "楼梯扶手高度" if idx == 0 else "楼梯水平段栏杆高度"
            atlas = any(r.get("atlas") for r in stmts)
            items.append(item(label, UNKNOWN, f"未读到{what}" + ("（说明写明详见图集）" if atlas else ""),
                              C_PUB_STAIR if kinds[0] == "公共" else C_PRI_STAIR, brief='未读到扶手高度' if idx == 0 else '未读到水平段栏杆高度', notes=['说明写详见图集'] if atlas else []))
            return
        for v, r in sorted(vals, key=lambda x: x[0]):
            res = []
            for k in kinds:
                lim = _limits(k)[idx]
                res.append((k, FAIL if v < lim else PASS, lim, _limits(k)[2]))
            quote = f"「{r['text'][:80]}」" + ("（“均为”句式，两项共用该数值）" if r.get("shared_value") else "")
            if len(res) == 1:
                k, st, lim, cl = res[0]
                items.append(item(label, st, f"{'公共' if k == '公共' else '套内'}楼梯，{v:.2f} m{'，低于' if st == FAIL else '，不低于'} {lim:.2f} m：{quote}", cl,
                                  r["location"], object_id=r["object_id"], brief=f'栏杆高 {v:g} m，低于 {lim:g} m', notes=[]))
                continue
            sts = {k: st for k, st, _, _ in res}
            lims = {k: lim for k, _, lim, _ in res}
            if all(x == PASS for x in sts.values()):
                items.append(item(label, PASS, f"楼梯类型不确定：{v:.2f} m 同时满足公共楼梯（{lims['公共']:.2f} m）与套内楼梯（{lims['套内']:.2f} m）限值：{quote}",
                                  res[0][3], r["location"], object_id=r["object_id"], brief='栏杆高度满足两套限值', notes=[]))
            elif all(x == FAIL for x in sts.values()):
                items.append(item(label, FAIL, f"楼梯类型不确定：{v:.2f} m 低于两套限值：{quote}", C_PRI_STAIR, r["location"], object_id=r["object_id"], brief='栏杆高度低于两套限值', notes=[]))
            else:
                items.append(item(label, UNKNOWN, f"楼梯类型不确定：{v:.2f} m 介于公共楼梯（{lims['公共']:.2f} m）与套内楼梯（{lims['套内']:.2f} m）限值之间：{quote}",
                                  res[0][3], r["location"], object_id=r["object_id"], brief='楼梯类型不确定，栏杆高度待核', notes=[]))
    judge("扶手高度" if kinds != ["套内"] else "梯段临空一侧栏杆高度", hand, 0)
    judge("水平段栏杆高度", horiz, 1)
    return rule_result("R3", "楼梯扶手与栏杆高度", items)
