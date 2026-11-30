# -*- coding: utf-8 -*-
"""AI 辅助识别接入图纸检查（10/29 接入；V0.4 起默认开启，DRAWING_PLAN_AI=0 关闭，上传页可按任务关闭）。

开启时，对平面模型中"推测"或"未识别"的房间，按第四轮的合成规则（规则 + 视觉模型 B，只用视觉模型）给出结果：
- 规则推测时，B 同意 → "推测（可信度高）"，不同意 → "需核对"（可信度低，不判）；
- 规则未识别时，只采纳 B 置信度为"高"的结果 → "AI 推测"（可信度中），其余仍为"未识别"；
- 疏散模型认定的公共交通空间（public_rooms）只单向使用 AI（V0.4.1）：规则推测且 B 同意 → "推测（可信度高）"；
  其余（不同意、规则未识别）一律忽略 AI，维持规则结果，不降级（combine_public）；
- 单间调用失败 → 这一间退回只用规则（ai.failed 计数）；整体超时（DRAWING_PLAN_AI_TIMEOUT_S，默认 120 秒）或渲染失败 → 全部退回只用规则，并在 ai.status 中写明原因。
带缓存（DRAWING_PLAN_AI_CACHE，默认 <上传目录>/../ai_cache，同一房间同一图片不重复调用）：同一份图两次运行结果一致。

开启后，房间局部图（PNG）会发送给智谱接口（隐私说明已相应修改，agent/drawing_api.py privacy_text）。
局部图用 PyMuPDF 由 SVG 渲染（V0.4，drawing/plan/ai/scene.py svg_to_png），部署镜像已有这个依赖，不需要 Chromium。
"""
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from drawing.plan.ai.categories import config, same
from drawing.plan.ai.prompt import PROMPT_VERSION, parse, vision_messages

PROVIDER = "glm"          # 第三轮报告的推荐：视觉识别用智谱 glm-5.3-flash


def combine_b(rule_status, rule_cat, b):
    """第四轮的合成规则（与 eval/plan_ai_experiment.combine_b 相同）。返回 (状态, 类别, 说明)。"""
    unc = config()["uncertain"]
    if b is None or b.get("status") == "调用失败":
        return (rule_status, rule_cat, "AI 调用失败，退回只用规则的结果")
    cb = b.get("category") if b.get("status") == "正常" and b.get("category") not in (None, unc) else None
    desc = f"B：{cb or b.get('category') or b.get('status')}" + (f"（置信度{b.get('confidence')}）" if b.get("confidence") else "")
    if rule_status == "推测":
        if same(cb, rule_cat):
            return ("推测（可信度高）", rule_cat, f"规则推测与 B 一致（置信度{b.get('confidence')}）")
        return ("需核对", rule_cat, f"规则：{rule_cat}；{desc}")
    if cb and b.get("confidence") == "高":
        return ("AI 推测", cb, "规则未识别，B 置信度高")
    return ("未识别", None, ("B 候选：" + desc) if cb else desc)


def combine_public(rule_status, rule_cat, b):
    """公共交通空间的合成（V0.4.1）：只在规则推测且 B 同意时提高为"推测（可信度高）"；其余返回 None（忽略 AI，维持规则结果）。"""
    if rule_status != "推测" or b is None or b.get("status") != "正常":
        return None
    cb = b.get("category")
    if cb in (None, config()["uncertain"]) or not same(cb, rule_cat):
        return None
    return ("推测（可信度高）", rule_cat, f"公共交通空间：规则推测与 B 一致（置信度{b.get('confidence')}）")


def _cache_dir():
    d = os.environ.get("DRAWING_PLAN_AI_CACHE")
    if d:
        return Path(d)
    up = os.environ.get("DRAWING_UPLOAD_DIR")
    return (Path(up).parent if up else Path(tempfile.gettempdir())) / "ai_cache"


def ai_timeout_s():
    try:
        return float(os.environ.get("DRAWING_PLAN_AI_TIMEOUT_S") or 120)
    except ValueError:
        return 120.0


def public_rooms(view):
    """疏散模型认定的公共交通空间（V0.4.1，G06）：不属于任何户、按疏散模型的口径（drawing/egress/model.py _spaces）
    归为走道、前室、连廊、门厅、楼梯间、电梯厅、未命名公共区域等的房间。这些房间只单向使用 AI（combine_public）：AI 只能确认规则推测，不能降级或改类别。"""
    from drawing.egress.model import _spaces
    in_unit = {x for u in view.get("units", []) for x in u.get("rooms", [])}
    try:
        return {rid for rid in _spaces(view) if rid not in in_unit}
    except Exception:  # noqa: BLE001  口径算不出时不排除（与改动前相同）
        return set()


def classify(path, model, rr=None, drawings=None, deadline=None):
    """→ ({房间 id: {status, category, note}}, ai 信息)。任何失败都退回只用规则（返回空结果并写明原因）。"""
    from drawing.plan.ai.categories import category_of
    t0 = time.time()
    deadline = deadline or (t0 + ai_timeout_s())
    info = {"enabled": True, "status": "", "provider": PROVIDER, "rooms": 0, "calls": 0, "cached": 0, "failed": 0, "public_rooms": 0, "public_confirmed": 0}
    targets, public = [], set()
    for v in model.get("views", []):
        if v.get("status") != "可处理":
            continue
        pub = public_rooms(v)
        for r in v.get("rooms", []):
            if r.get("name_status") not in ("推测", "未识别"):
                continue
            if r["id"] in pub:
                info["public_rooms"] += 1
                public.add(id(r))
            targets.append((v, r))
    info["rooms"] = len(targets)
    if not targets:
        info["status"] = "无需识别（没有推测或未识别的房间）"
        return {}, info
    work = None
    try:
        from drawing.plan.ai.client import Client
        from drawing.plan.ai.scene import Scene, svg_to_png
        sc = Scene(path, "P", rr=rr, model=model, drawings=drawings)
        work = Path(tempfile.mkdtemp(prefix="plan_ai_"))
        pairs, metas = [], {}
        for v, r in targets:
            rid = f"P-{r['id']}"
            if rid not in sc.polys:
                continue
            svg = work / f"{r['id']}.svg"
            metas[r["id"]] = sc.render_svg(rid, svg, blind=False)
            pairs.append((svg, svg.with_suffix(".png")))
        try:
            svg_to_png(pairs)
        except Exception as ex:  # noqa: BLE001
            info["status"] = f"渲染失败（{type(ex).__name__}），退回只用规则"
            return {}, info
        cfg = config()
        client = Client(_cache_dir(), retries=1, timeout_s=min(cfg["timeout_s"], max(5.0, deadline - time.time())))

        def one(pair):
            v, r = pair
            png = work / f"{r['id']}.png"
            if r["id"] not in metas or not png.exists() or time.time() > deadline:
                return r, None
            msgs = vision_messages(png.read_bytes(), metas[r["id"]]["mm_per_px"])
            return r, client.chat(PROVIDER, cfg["models"][PROVIDER]["vision"], msgs, cfg["params"][PROVIDER], tag=f"{PROMPT_VERSION}|")
        out = {}
        with ThreadPoolExecutor(max_workers=cfg["concurrency"][PROVIDER]) as pool:
            results = list(pool.map(one, targets))          # 结果按房间顺序，与并发次序无关
        if time.time() > deadline or any(res is None and r["id"] in metas for r, res in results):
            info["status"] = f"超时（超过 {ai_timeout_s():g} 秒），退回只用规则"
            info["seconds"] = round(time.time() - t0, 2)
            return {}, info
        for r, res in results:
            if res is None:
                continue
            info["cached" if res.get("cached") else "calls"] += 1
            if res.get("error"):
                info["failed"] += 1
                b = {"status": "调用失败"}
            else:
                p = parse(res.get("content"))
                b = {"status": "正常" if not p["format_error"] else "格式错误", "category": p["category"], "confidence": p["confidence"]}
            if id(r) in public:
                res_p = combine_public(r["name_status"], category_of(r.get("name")), b)
                if res_p is None:
                    continue                                  # 不一致或规则未识别：忽略 AI，维持规则结果
                info["public_confirmed"] += 1
                st, cat, note = res_p
            else:
                st, cat, note = combine_b(r["name_status"], category_of(r.get("name")), b)
            out[r["id"]] = {"status": st, "category": cat, "note": note}
        info["status"] = "完成"
        info["seconds"] = round(time.time() - t0, 2)
        return out, info
    except Exception as ex:  # noqa: BLE001  AI 的任何错误都退回只用规则
        info["status"] = f"出错（{type(ex).__name__}: {str(ex)[:120]}），退回只用规则"
        return {}, info
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)    # 局部图不留在临时目录
