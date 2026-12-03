"""检查项展示字段。只接收规则分支与量值，不读取或解析 finding。"""


def room_notes(info, original_status=None):
    notes = []
    if info.get("conf") == "中" and not info.get("ai_only"):
        if original_status in ("问题", "建议"):
            notes.append(f"原判 {original_status}·推测封顶")
        notes.append("类别为推测")
    if info.get("ai_only") or info.get("ai_inferred") or info.get("ai_evidence"):
        notes.append("类别 AI 推断")
    return notes


def area_brief(r, info, units, status):
    from .r_rooms import compare, config, unit_type
    cat, area = info["cat"], r["area_m2"]
    lim = config()["limits"]
    notes = []
    if cat == "卫生间" and len([k for k in ("便器", "洗浴器", "洗面器") if k in info["fixtures"]]) < 3:
        have = [k for k in ("便器", "洗浴器", "洗面器") if k in info["fixtures"]]
        notes = ["识别到：" + "、".join(have)] if have else ["未识别到洁具"]
        near = compare(area, lim["卫生间三件_强制"], info["combined"])[0] == "near"
        return ("洁具识别不全，面积接近限值" if near else "洁具识别不全，面积可能不足"), notes + (["量取误差内"] if near else [])
    if cat == "厨房" and unit_type(info, units)[0] == "普通" and compare(area, lim["厨房_普通套型_推荐"], info["combined"])[0] == "near":
        return "厨房面积接近推荐值", ["量取误差内"]
    return f"{cat or '房间'}面积 {area:g} m²，核查使用面积", notes


def short_brief(r, info, short, lim, tol):
    from .r_batch2 import short_side
    if r.get("outlines"):
        return "跨墙合并卧室，短边量法不唯一", []
    if short < lim - tol:
        return f"短边 {short:g} m，小于 {lim:g} m", []
    if info["combined"]:
        return "量不出卧室短边净宽", ["含衣帽间等"]
    if not short_side(r)[1]:
        return "非矩形卧室，短边量法不唯一", []
    if abs(short - lim) <= tol:
        return "卧室短边接近限值", ["量取误差内"]
    return f"卧室短边 {short:g} m", []


def unit_brief(meta, area, cfg, cats, status):
    if meta["floors_apart"]:
        return "户可能跨层，本层信息不完整", []
    if meta["missing"] and not meta["waive_used"]:
        return "套内没有" + "、".join(meta["missing"]), []
    if meta["only_living_triggered"] and not meta["waive_used"]:
        return "没有卧室，可能是起居室兼卧室", ["按最小套型满足"]
    from .r_rooms import compare
    limit = cfg["normal_min_m2"] if "起居室" in cats and not meta["only_living"] else cfg["minimal_min_m2"]
    result = compare(area, limit)[0]
    if result == "near":
        return "套内面积接近限值", ["量取误差内"]
    if result == "below":
        return f"套内面积 {area:g} m²，小于 {limit:g} m²", []
    return "套型用途或面积口径待核", []


def ante_brief(x):
    from .r_egress import ante_kind, config, _area_tol, _ask_fire
    kind, lim, short_lim, unsure = ante_kind(x)
    area, short = x["area_m2"], x["short_side_m"]
    cfg, tol = config()["r14"], config()["tolerance"]
    if unsure and _ask_fire(area, short):
        return "未标注是否为消防电梯", []
    if area < lim - _area_tol(lim):
        return f"前室面积 {area:g} m²，小于 {lim:g} m²", []
    if short_lim and short < short_lim - tol["width_m"]:
        return f"{kind}短边 {short:g} m，小于 {short_lim:g} m", []
    if short_lim and (x.get("rect_ratio") or 0) < cfg["rect_ratio"]:
        return "非矩形前室，短边可能不足", []
    if abs(area - lim) <= _area_tol(lim) or (short_lim and abs(short - short_lim) <= tol["width_m"]):
        return "前室面积或短边接近限值", ["量取误差内"]
    return "前室类别或尺寸待核", []
