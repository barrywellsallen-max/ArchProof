# -*- coding: utf-8 -*-
"""图纸自查子进程入口：读图 + 规则判定，结果写 JSON 文件。

接口层（agent/drawing_api.py）为每份图纸起一个子进程（spawn），整份超时后直接终止子进程，
避免读图卡住占用服务；子进程不加载规范库，条文原文由主进程在完成后附上。
"""
import json
import time
import traceback
from pathlib import Path

DISCLAIMER = "AI 可能会犯错，结果仅供参考。"
WIDTH_NOTE = "门宽按门块宽度判定，未扣除门框与门扇"


def building_info(a):
    """识别出的建筑信息（供结果页展示、用户核对；含用户修正值，修正过的字段列在 user_fields）。"""
    lv = a.get("levels") or {}
    ub = ((a.get("user") or {}).get("building")) or {}
    top = lv.get("top_floor") or {}
    floors = {k: v["elev"] for k, v in (lv.get("floors") or {}).items()}
    floors.update(ub.get("floor_elevs") or {})
    storeys = ub.get("storeys") or max([x for x in (top.get("plan"), top.get("table")) if x], default=None) or \
        (top.get("text")[0] if len(top.get("text") or []) == 1 else None)
    heights = [x["value_m"] for x in lv.get("height_text", []) if x.get("value_m")]
    sh = {str(h["floor"]): h["height_m"] for h in lv.get("storey_heights_by_elev", [])}
    sh.update(ub.get("storey_heights") or {})
    od = lv.get("outdoor") or {}
    top_elev = ub.get("top_entry_elev_m")
    if top_elev is None and storeys:
        top_elev = floors.get(str(storeys))
    outdoor = ub["outdoor_elev_m"] if ub.get("outdoor_elev_m") is not None else od.get("outdoor_elev")
    # 建筑高度（10/22）：用户提供 > 图中文字（唯一值）> 屋面标高（唯一值）− 室外地坪标高；缺任一项仍为未识别（None）。仅供展示与核对，规则判定不用推算值
    roof = sorted(set(lv.get("roof_elev_table") or []))
    if ub.get("building_height_m"):
        bh, bh_src = ub["building_height_m"], "用户提供"
    elif len(set(heights)) == 1:
        bh, bh_src = heights[0], "图中文字"
    elif len(roof) == 1 and outdoor is not None:
        bh = round(roof[0] - outdoor, 3)
        bh_src = f"由标高推算（屋面 {roof[0]:g} m − 室外地坪 {outdoor:g} m）"
    else:
        bh, bh_src = None, ""
    return {"storeys": storeys, "storeys_text": top.get("text") or [],
            "building_height_m": bh, "building_height_source": bh_src,
            "storey_heights": [{"floor": int(k), "height_m": v} for k, v in sorted(sh.items(), key=lambda kv: int(kv[0]))],
            "floor_elevs": [{"floor": int(k), "elev_m": v} for k, v in sorted(floors.items(), key=lambda kv: int(kv[0]))],
            "top_entry_elev_m": top_elev,
            "outdoor_elev_m": outdoor,
            "user_fields": sorted(ub)}


def plan_ai_note(a):
    """本次是否使用了 AI 辅助识别（结果中注明，V0.4）。"""
    info = (a.get("plan") or {}).get("ai") or {}
    if not info.get("enabled"):
        return {"used": False, "note": "本次未使用 AI 辅助识别，没有向外部发送图纸内容", "status": info.get("status") or "关闭"}
    st = info.get("status") or ""
    if st.startswith(("完成", "无需识别")):
        extra = f"，其中 {info['failed']} 间调用失败，这几间只用规则" if info.get("failed") else ""
        return {"used": True, "note": f"本次使用了 AI 辅助识别（共 {info.get('rooms', 0)} 间房间）{extra}", "status": st}
    return {"used": False, "note": f"AI 辅助识别未完成（{st}），本次结果只用规则", "status": st}


def compact(a, rules):
    """返回给前端的结果：规则结论 + 整图检查 + 建筑信息 + 图纸概况（V0.2，不判定）；不含完整读图明细（体积大、含大量图纸文字）。
    检查项带定位图参数 figures（drawing/figures.py；图片在首次请求时才生成）。"""
    from drawing.figures import attach_figures
    from drawing.revise.annotate import attach_annotations
    from drawing.revise.suggest import attach_suggestions
    from drawing.rules.r_batch2 import consistency
    from drawing.rules.r_egress import egress_overview
    from drawing.rules.r_rooms import overview
    # 名称仅在判定结束后改显示标签，不进入规则输入、同类匹配或结论正文。
    names = {}
    user = a.get("user") or {}
    for v in (a.get("plan") or {}).get("views", []):
        for room in v.get("rooms", []):
            oid = room.get("object_id")
            entry = (user.get("confirm") or {}).get("rooms", {}).get(oid) or (user.get("check_rules") or {}).get(oid) or {}
            if entry.get("name"):
                names[oid] = (room.get("name") or "", entry["name"], room.get("id"))
    if names:
        import copy
        rules = copy.deepcopy(rules)
        seen = set()
        def labels(obj):
            if isinstance(obj, list):
                for x in obj:
                    labels(x)
            elif isinstance(obj, dict):
                if id(obj) in seen:
                    return
                seen.add(id(obj))
                match = names.get(obj.get("object_id"))
                if match:
                    old, new, rid = match
                    for key in ("item",):
                        if isinstance(obj.get(key), str):
                            obj[key] = obj[key].replace(old, new, 1) if old else new + " · " + obj[key]
                    loc = obj.get("location")
                    if isinstance(loc, dict) and id(loc) not in seen and isinstance(loc.get("rooms"), str):
                        loc["rooms"] = loc["rooms"].replace(old, new, 1) if old else new + " · " + loc["rooms"]
                for val in obj.values():
                    if isinstance(val, (dict, list)):
                        labels(val)
        labels(rules)
    w = a.get("whole") or {}
    ov = overview(a)
    ov["egress"] = egress_overview(a, rules.get("premise"))      # 疏散概况（V0.3）
    return attach_annotations(attach_suggestions(attach_figures({"disclaimer": DISCLAIMER, "width_note": WIDTH_NOTE,
            "whole": {"status": w.get("status"), "issues": w.get("issues", [])},
            "supported": rules.get("supported", True), "message": rules.get("message", ""),
            "premise": rules.get("premise"), "overall": rules.get("overall"), "summary": rules.get("summary", {}),
            "issues": rules.get("issues", []), "issue_counts": rules.get("issue_counts") or {},
            "issue_counts_merged": rules.get("issue_counts_merged") or {}, "rules": rules.get("rules", []), "building_info": building_info(a),
            "overview": ov, "plan_ai": plan_ai_note(a),
            **({"deleted_rooms": [d for v in (a.get("plan") or {}).get("views", []) for d in v.get("deleted_rooms", [])]}
               if any(v.get("deleted_rooms") for v in (a.get("plan") or {}).get("views", [])) else {}),
            "consistency": consistency(a) if (w.get("status") or "正常") != "格式不支持" else None,
            "read": {"dwg_version": (a.get("read") or {}).get("dwg_version"), "seconds": a.get("seconds"),
                     "read_seconds": (a.get("read") or {}).get("seconds_read")}}, a), a))


def judge(analysis_text, premise, merged=None, on_stage=None):
    """统一的判定入口（10/23）：原始判定与重新检查都从保存的读图明细（analysis.json 的文本）出发，走同一条路径——
    解析 JSON → 套用修正项（merged，可为空）→ 规则判定 → 精简结果。避免原始判定用内存中的读图结果、重新检查用 JSON 往返后的结果，
    两次判定的输入不一致。premise：上传时的前提（dict）；修正项中的前提覆盖它。返回 (精简结果, 读图明细)。
    on_stage(key)：阶段钩子（等待页进度用，只用于显示）：规则判定完成、开始生成定位图与批注时调用 on_stage("annotate")。"""
    from drawing.rules import run_rules
    from drawing.rules.common import Premise
    from drawing.rules.corrections import apply
    a = json.loads(analysis_text)
    merged = merged or {}
    p = Premise(**{**premise, **(merged.get("premise") or {})})
    if p.building_height_m is not None and "building_height_m" not in (merged.get("building") or {}):
        # 上传时填写的建筑高度（V0.3）与重新检查的修正走同一处；重新检查再次修正时以修正值为准
        merged = {**merged, "building": {**(merged.get("building") or {}), "building_height_m": p.building_height_m}}
    a2 = apply(a, merged) if merged else a
    rules = run_rules(a2, p)
    if on_stage:
        on_stage("annotate")
    return compact(a2, rules), a


def run_job(dwg_path, premise, out_path, progress_path, plan_ai=None):
    """子进程主函数。premise：dict（Premise 字段）。plan_ai：这个任务是否允许 AI 辅助识别（None 按环境变量）。结果 / 错误写 out_path。"""
    from agent.mode import enable_local_library_start
    enable_local_library_start()
    prog = Path(progress_path)

    def stage(s):
        """进度文件写阶段键（read / plan / rules / annotate / done，前端打磨 11/08）；接口层换成步骤列表（agent/drawing_api.py progress_payload）。"""
        try:
            prog.write_text(s, encoding="utf-8")
        except OSError:
            pass
    t0 = time.time()
    try:
        from drawing.pipeline import analyze
        stage("read")
        from drawing.figures import GEOM_FILE
        a = analyze(dwg_path, geometry_out=str(Path(out_path).parent / GEOM_FILE), plan_ai=plan_ai, on_stage=stage)
        stage("rules")
        # 读图明细保留到期：重新检查时直接用它重新判定，不再解析 DWG；原始判定也从同一份文本出发（judge）
        text = json.dumps(a, ensure_ascii=False, default=str)
        (Path(out_path).parent / "analysis.json").write_text(text, encoding="utf-8")
        result, _ = judge(text, premise, on_stage=stage)
        out = {"ok": True, "result": result, "whole_status": (a.get("whole") or {}).get("status"),
               "seconds": round(time.time() - t0, 2)}
    except Exception as ex:  # noqa: BLE001  子进程内的任何错误都写回，由主进程标记任务失败
        out = {"ok": False, "error": f"{type(ex).__name__}: {str(ex)[:300]}", "trace": traceback.format_exc()[-2000:],
               "seconds": round(time.time() - t0, 2)}
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8")
    stage("done")


def run_rebuild_job(dwg_path, premise, overrides, merged, out_path, analysis_out_path, plan_ai=None):
    """阶段 3 重建子进程入口：按用户修改重读 DWG 重建平面与疏散模型并判定，读图明细写 analysis_out_path（不覆盖原 analysis.json）。"""
    from agent.mode import enable_local_library_start
    enable_local_library_start()
    t0 = time.time()
    try:
        from drawing.pipeline import analyze
        a = analyze(dwg_path, plan_ai=plan_ai, overrides=overrides)
        if (a.get("plan") or {}).get("boundary_errors"):      # 边界修改不合规：不写读图明细，由接口层返回 422 invalid_boundary
            out = {"ok": False, "invalid_boundary": a["plan"]["boundary_errors"], "error": "边界修改不合规",
                   "seconds": round(time.time() - t0, 2)}
            Path(out_path).write_text(json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8")
            return
        p_st = (a.get("plan") or {}).get("status")
        e_st = (a.get("egress") or {}).get("status")
        if p_st in ("超时", "出错"):
            raise RuntimeError((a.get("plan") or {}).get("reason") or f"平面模型{p_st}")
        if e_st in ("超时", "出错"):
            raise RuntimeError((a.get("egress") or {}).get("reason") or f"疏散模型{e_st}")
        text = json.dumps(a, ensure_ascii=False, default=str)
        Path(analysis_out_path).write_text(text, encoding="utf-8")
        result, _ = judge(text, premise, merged=merged)
        out = {"ok": True, "result": result, "whole_status": (a.get("whole") or {}).get("status"),
               "seconds": round(time.time() - t0, 2)}
    except Exception as ex:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(ex).__name__}: {str(ex)[:300]}", "trace": traceback.format_exc()[-2000:],
               "seconds": round(time.time() - t0, 2)}
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8")
