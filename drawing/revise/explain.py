# -*- coding: utf-8 -*-
"""AI 通俗说明（批注第二行，V0.4，docs/图纸自查规则_V0.4.md 第四节）。

- 每份图纸批量调用 glm-5.3-flash，输入只给检查项的结构化字段（不给图片）；内容相同的条目只生成一次。条目多时分批并发（每批 BATCH_SIZE 条），已完成的批次即使整体超时也保留；
- 代码校对：说明中的每个数字（含 m、cm、mm、m² 换算）、条文号、规范编号都必须能在该条输入中找到，不得出现规范名称、时效；
  不通过、超时、出错时该条退回代码模板（annotate.template）并记录原因；
- 缓存：按图纸文件摘要与条目内容哈希，同一份图、同一结论，说明文字不变；重新检查后结论有变化的条目才重新生成。缓存随保留时长清理；
- 整体有时间上限 DRAWING_EXPLAIN_TIMEOUT_S，超时全部退回模板，不影响检查结果返回；DRAWING_EXPLAIN_AI=0 时全部用模板；
- V0.4.1 先出结果、后台补出：规则判定完成即返回结果（attach(cached_only=True)：缓存中有的直接用，其余先用模板，status = 生成中），
  后台线程再调用 attach 生成并写回同一版本（agent/drawing_api.py _explain_later），status 变为"已完成"或"已退回模板"；
- 说明只用于解释，不参与判定、不改变档位与量值（只写 anno.line2）。
- 说明模型可切换（调度模型对比测试，docs/调度模型对比测试方案.md，2026-11-14）：DRAWING_EXPLAIN_LLM = deepseek（默认）/ glm；
  deepseek 用 DEEPSEEK_MODELS 第一个（默认 deepseek-flash），关闭思考（DEEPSEEK_PARAMS：思考 token 计入 max_tokens，开着会截断 JSON）；缓存放在缓存目录下的 deepseek/ 子目录，与 glm 的说明互不混用。
"""
import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from drawing.revise.annotate import AI_SOURCE, TEMPLATE_SOURCE, annotated_items

PROMPT_PATH = Path(__file__).with_name("prompts") / "explain_system.txt"
MODEL = "glm-5.3-flash"
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"
DEFAULT_PROVIDER = "deepseek"
PARAMS = {"temperature": 0, "reasoning_effort": "low"}
# DeepSeek 思考模式的思考 token 计入 max_tokens，按每条 110 的额度会把 JSON 截断（11/14 对比测试实测），说明改为关闭思考
DEEPSEEK_PARAMS = {"temperature": 0, "thinking": {"type": "disabled"}}
MAX_TOKENS_PER_ITEM, MIN_TOKENS, MAX_TOKENS = 110, 800, 16000
BATCH_SIZE, CONCURRENCY = 25, 4
DEFAULT_TIMEOUT_S = 120.0
MAX_TEXT = 90


def provider():
    """说明用哪个模型：deepseek（默认）/ glm。其他取值按默认处理。"""
    v = (os.environ.get("DRAWING_EXPLAIN_LLM") or DEFAULT_PROVIDER).strip().lower()
    return v if v in ("glm", "deepseek") else DEFAULT_PROVIDER


def model_name():
    if provider() == "deepseek":
        return ((os.environ.get("DEEPSEEK_MODELS") or "").replace("，", ",").split(",")[0].strip() or DEEPSEEK_DEFAULT_MODEL)
    return MODEL


def enabled():
    return (os.environ.get("DRAWING_EXPLAIN_AI") or "1").strip() not in ("0", "false", "False", "否")


def timeout_s():
    try:
        return float(os.environ.get("DRAWING_EXPLAIN_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
    except ValueError:
        return DEFAULT_TIMEOUT_S


# ---------------------------------------------------------------- 输入
_FINDING_CUT = re.compile(r"(?:门类别来源|按门块|按门块与墙洞的较小值).*$")


def entry_of(rid, name, it):
    """检查项 → 给模型的结构化字段（不含坐标、句柄、编号）。内容相同的条目哈希相同。"""
    loc = it.get("location") or {}
    finding = _FINDING_CUT.sub("", it.get("finding") or "").strip("。；， ")
    out = {"rule": f"{rid} {name}", "status": it.get("status"), "object": loc.get("rooms") or it.get("category") or it.get("item"), "finding": finding}
    cl = it.get("clause") or {}
    if cl.get("clause_id"):
        out["clause"] = f"{cl.get('standard_code')} 第 {cl.get('clause_id')} 条"
    if it.get("status") != "需核对":
        q = _compare(finding)
        if q:
            out.update(q)
        s = it.get("suggestion") or {}
        if s.get("available") and s.get("schemes"):
            out["suggestion"] = [{k: sc[k] for k in ("direction", "distance_mm", "summary") if sc.get(k) is not None} for sc in s["schemes"]]
        elif s.get("reason"):
            out["suggestion_reason"] = s["reason"]
        if it.get("should_open_to"):
            out["should_open_to"] = it["should_open_to"]
    return out


_CMP = re.compile(r"([\d.]+)\s*(m²|mm|m)[\s，,（）已]*(?:<|低于|小于)\s*([\d.]+)\s*(m²|mm|m)")


def _compare(finding):
    """说明中的"量值 < 限值" → value、limit、diff（带单位）。多组时取限值最大的一组。"""
    got = [(float(a), u, float(b)) for a, u, b, _ in _CMP.findall(finding or "")]
    if not got:
        return None
    a, u, b = max(got, key=lambda x: x[2])
    fmt = (lambda v: f"{v:g} {u}") if u == "mm" else (lambda v: f"{v:.2f} {u}")
    return {"value": fmt(a), "limit": fmt(b), "diff": fmt(round(b - a, 3))}


def entry_key(entry, drawing_id):
    return hashlib.sha256((drawing_id + json.dumps(entry, ensure_ascii=False, sort_keys=True)).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 代码校对
_NUM = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(平方米|平米|m²|㎡|厘米|公分|cm|毫米|mm|米|m(?![²a-zA-Z])|%|％)?")
_CN_NUM = re.compile(r"([零一二两三四五六七八九十百千]+(?:点[零一二三四五六七八九]+)?)\s*(平方米|平米|厘米|公分|毫米|米)")
_CLAUSE = re.compile(r"\d+\.\d+\.\d+(?:\.\d+)?")
_CODE = re.compile(r"(?:GB|JGJ|CJJ|DB|DGJ|T/|CECS)\s*/?\s*T?\s*\d+(?:[-—.]\d+)*", re.I)
_NAME = re.compile(r"《|》|(?:住宅|建筑|民用|防火|消防|项目|通用|无障碍|设计|工程|技术|疏散|国家|行业|地方)+(?:规范|标准|规程|条例)")
_TIME = re.compile(r"废止|现行|修订|施行|实施|有效期|生效|失效|新版|旧版|\d{4}\s*年")
_FIX = re.compile(r"加宽|移动|移到|外移|内移|改为|改成|改到|增加至|增加到|加大|扩大|调整|更换|换成|外扩|应改|建议改")
_VERDICT = re.compile(r"合格|通过|没有问题|没问题")
# V0.4.1：坐标方向词（图面上下左右）。说明须写相邻房间或对象（"向卧室一侧"），出现这些词视为不通过。"以上""以下""上述"不算。
_COORD_DIR = re.compile(r"(?:向|往|朝)\s*(?:上|下|左|右|东|西|南|北)|(?<![以之])(?:上|下|左|右)(?:侧|方|边|面)(?!积)|(?:上|下|左|右)方向")
_CN_D = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_value(s):
    if "点" in s:
        a, b = s.split("点", 1)
        return _cn_value(a or "零") + float("0." + "".join(str(_CN_D[c]) for c in b))
    total, cur = 0, 0
    for c in s:
        if c in _CN_D:
            cur = _CN_D[c]
        else:
            total += max(cur, 1) * {"十": 10, "百": 100, "千": 1000}[c]
            cur = 0
    return float(total + cur)


def _to_base(v, unit):
    """数量 → (量纲, 基本单位的值)：长度为 mm，面积为 m²，其他为原值。"""
    if unit in ("mm", "毫米"):
        return "len", v
    if unit in ("cm", "厘米", "公分"):
        return "len", v * 10
    if unit in ("m", "米"):
        return "len", v * 1000
    if unit in ("m²", "㎡", "平方米", "平米"):
        return "area", v
    if unit in ("%", "％"):
        return "pct", v
    return "raw", v


def allowed_numbers(entry):
    """输入字段中的数字：{量纲: {值}}。带单位的按单位归一；不带单位的进 raw。条文号、规范编号不算数字。"""
    text = json.dumps(entry, ensure_ascii=False)
    text = _CLAUSE.sub(" ", _CODE.sub(" ", text))
    out = {"len": set(), "area": set(), "pct": set(), "raw": set()}
    for s, u in _NUM.findall(text):
        v = float(s)
        dim, b = _to_base(v, u)
        out[dim].add(b)
        out["raw"].add(v)
    return out


def _decimals(s):
    return len(s.split(".", 1)[1]) if "." in s else 0


def _matches(token, dim, unit, allowed):
    """说明中的一个数字能否在输入中找到。允许换算单位与四舍五入到 1 位以上小数（0.42 m² 写成 0.4 平方米）；整数必须精确相等。"""
    v = float(token)
    _, base = _to_base(v, unit)
    pool = allowed.get(dim) or ()
    if dim == "raw":
        pool = allowed["raw"]
    scale = {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "公分": 10, "m": 1000, "米": 1000}.get(unit, 1)
    tol = 0.5 * 10 ** (-_decimals(token)) * scale if _decimals(token) >= 1 else 1e-6
    return any(abs(base - x) <= tol + 1e-9 for x in pool)


def verify(text, entry):
    """校对一条说明。→ 不通过的原因；通过时 None。"""
    if not text or not isinstance(text, str) or not text.strip():
        return "说明为空"
    t = text.strip()
    if len(t) > MAX_TEXT or "\n" in t:
        return "说明过长或含换行"
    raw_input = json.dumps(entry, ensure_ascii=False)
    for c in _CODE.findall(t):
        if re.sub(r"\s+", "", c).upper() not in re.sub(r"\s+", "", raw_input).upper():
            return f"规范编号 {c} 不在输入中"
    t2 = _CODE.sub(" ", t)
    for c in _CLAUSE.findall(t2):
        if c not in (entry.get("clause") or ""):
            return f"条文号 {c} 不在输入中"
    t2 = _CLAUSE.sub(" ", t2)
    for m in _NAME.finditer(t):
        if m.group(0) not in raw_input:
            return f"出现规范名称：{m.group(0)}"
    if _TIME.search(t):
        return f"出现时效用语：{_TIME.search(t).group(0)}"
    if _VERDICT.search(t):
        return f"出现结论用语：{_VERDICT.search(t).group(0)}"
    if _COORD_DIR.search(t):
        return f"出现坐标方向词：{_COORD_DIR.search(t).group(0)}"
    if entry.get("status") == "需核对":
        for m in _FIX.finditer(t):
            if m.group(0) not in raw_input:        # 系统原话里有这个词（"推测的一侧换成其他房间时"）不算修改建议
                return f"需核对条目给了修改建议：{m.group(0)}"
    allowed = allowed_numbers(entry)
    for s, u in _NUM.findall(t2):
        dim = _to_base(0.0, u)[0]
        if not _matches(s, dim, u, allowed):
            return f"数字 {s}{u} 不在输入中"
    for s, u in _CN_NUM.findall(t2):
        v = _cn_value(s)
        dim = _to_base(0.0, u)[0]
        if not _matches(f"{v:g}", dim, u, allowed):
            return f"数字 {s}{u} 不在输入中"
    return None


# ---------------------------------------------------------------- 调用
def _cache_dir():
    d = os.environ.get("DRAWING_EXPLAIN_CACHE")
    if d:
        p = Path(d)
    else:
        up = os.environ.get("DRAWING_UPLOAD_DIR")
        import tempfile
        p = (Path(up).parent if up else Path(tempfile.gettempdir())) / "explain_cache"
    if provider() == "deepseek":         # 对比测试：DeepSeek 的说明单独缓存，不与 glm 的混用
        p = p / "deepseek"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_get(key):
    f = _cache_dir() / key[:2] / f"{key}.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cache_put(key, rec):
    f = _cache_dir() / key[:2] / f"{key}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")


def cleanup_cache(max_age_s):
    """删除超过保留时长的说明缓存（与图纸同样到期）。"""
    cutoff = time.time() - max_age_s
    n = 0
    for f in _cache_dir().glob("*/*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            continue
    return n


def call_model(entries, timeout):
    """一批条目 → {key: 文字}。出错抛异常（由调用方退回模板）。"""
    from drawing.plan.ai.client import Client
    payload = [{"key": k, **e} for k, e in entries]
    msgs = [{"role": "system", "content": PROMPT_PATH.read_text(encoding="utf-8")},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    params = {**(DEEPSEEK_PARAMS if provider() == "deepseek" else PARAMS), "max_tokens": min(MAX_TOKENS, max(MIN_TOKENS, MAX_TOKENS_PER_ITEM * len(entries)))}
    client = Client(_cache_dir() / "calls", retries=0, timeout_s=timeout)
    res = client.chat(provider(), model_name(), msgs, params, tag="explain|v1")
    if res.get("error"):
        raise RuntimeError(res["error"])
    return parse_reply(res.get("content"))


def parse_reply(content):
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        raise ValueError("回答不是 JSON")
    d = json.loads(m.group(0))
    return {str(x.get("key")): x.get("text") for x in d.get("items", []) if isinstance(x, dict)}


def generate(entries, deadline, caller=None):
    """需要生成的条目 [(key, entry)] → ({key: 文字}, {key: 原因}, {统计})。分批并发，每批一次调用；校对结果写缓存（同一回答校对结果不变），调用出错的不缓存，下次重试。"""
    caller = caller or call_model
    texts, reasons = {}, {}
    stats = {"calls": 0, "seconds": 0.0}
    t0 = time.time()
    batches = [entries[i:i + BATCH_SIZE] for i in range(0, len(entries), BATCH_SIZE)]

    def one(batch):
        remain = deadline - time.time()
        if remain <= 1:
            for k, _ in batch:
                reasons[k] = "超时"
            return
        try:
            stats["calls"] += 1
            got = caller(batch, remain)
        except Exception as ex:  # noqa: BLE001  模型调用的任何错误都退回模板
            for k, _ in batch:
                reasons[k] = f"调用出错（{type(ex).__name__}）"
            return
        for k, e in batch:
            why = verify(got[k], e) if k in got else "模型没有返回这一条"
            if why:
                reasons[k] = f"校对不通过：{why}" if k in got else why
                _cache_put(k, {"text": None, "reason": reasons[k]})
            else:
                texts[k] = got[k].strip()
                _cache_put(k, {"text": texts[k], "reason": ""})
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        list(pool.map(one, batches))
    stats["seconds"] = round(time.time() - t0, 2)
    return texts, reasons, stats


GENERATING, DONE, FALLBACK = "生成中", "已完成", "已退回模板"      # V0.4.1：explain.status 的三种状态（另有"关闭"）
PENDING_REASON = "说明生成中"


def final_status(info):
    """生成结束后的状态：至少一条用上 AI 说明为"已完成"（部分退回模板时 detail 注明），一条都没有为"已退回模板"。"""
    return DONE if info.get("ai") else FALLBACK


def attach(result, drawing_id, caller=None, log=None, cached_only=False):
    """把 AI 说明写进 anno.line2（通过校对的）；其余保持代码模板并记原因。结果写 result["explain"]。不改档位与量值。
    cached_only（V0.4.1，先出结果）：只用缓存中已有的说明，需要调用模型的条目先用模板，info["pending"] 为待生成的条数，
    有待生成的条目时 status 为"生成中"，由调用方在后台再调用一次 attach（不带 cached_only）补出。"""
    rows = annotated_items(result)
    info = {"enabled": enabled(), "items": len(rows), "unique": 0, "ai": 0, "template": 0, "cached": 0, "calls": 0, "seconds": 0.0, "status": "关闭",
            "detail": "", "pending": 0, "reasons": {}}
    if not rows or not enabled():
        info["template"] = len(rows)
        info["detail"] = "没有需要说明的条目" if enabled() else "DRAWING_EXPLAIN_AI=0，全部用代码模板"
        result["explain"] = info
        return result
    by_key, pending = {}, []
    for rid, name, it in rows:
        e = entry_of(rid, name, it)
        k = entry_key(e, drawing_id)
        it["anno"]["_key"] = k
        if k not in by_key:
            by_key[k] = e
            rec = _cache_get(k)
            if rec is None:
                pending.append((k, e))
    info["unique"] = len(by_key)
    info["cached"] = len(by_key) - len(pending)
    texts, reasons = {}, {}
    if pending and cached_only:
        info["pending"] = len(pending)
        for k, _ in pending:
            reasons[k] = PENDING_REASON
    elif pending:
        limit = timeout_s()
        result_box = {}

        def work():
            result_box["r"] = generate(pending, time.time() + limit, caller)
        th = threading.Thread(target=work, daemon=True)       # 整体时间上限：线程超时后全部未完成的条目退回模板
        th.start()
        th.join(limit + 1)
        if "r" in result_box:
            texts, reasons, st = result_box["r"]
            info.update(calls=st["calls"], seconds=st["seconds"])
        else:                                                 # 整体超时：已完成的批次在缓存里，下面读出来；其余退回模板
            info["seconds"] = limit
            for k, _ in pending:
                if _cache_get(k) is None:
                    reasons[k] = "超时"
    for k in by_key:
        if k in texts or k in reasons:
            continue
        rec = _cache_get(k) or {}
        why = verify(rec["text"], by_key[k]) if rec.get("text") else None      # V0.4.1：缓存的说明按当前校对规则再查一遍（如新增的坐标方向词）
        if rec.get("text") and not why:
            texts[k] = rec["text"]
        else:
            reasons[k] = f"校对不通过：{why}" if why else (rec.get("reason") or "没有结果")
    for rid, _, it in rows:
        a = it["anno"]
        k = a.pop("_key")
        if k in texts:
            a["line2"], a["line2_source"] = texts[k], AI_SOURCE
            a.pop("line2_reason", None)
            info["ai"] += 1
        else:
            a["line2"], a["line2_source"], a["line2_reason"] = a["line2_template"], TEMPLATE_SOURCE, reasons.get(k, "")
            info["template"] += 1
            info["reasons"][_reason_class(reasons.get(k, ""))] = info["reasons"].get(_reason_class(reasons.get(k, "")), 0) + 1
    info["detail"] = "完成" if info["template"] == 0 else ("全部退回模板" if info["ai"] == 0 else "部分退回模板")
    info["status"] = GENERATING if info["pending"] else final_status(info)
    if info["pending"]:
        info["reasons"].pop(PENDING_REASON, None)
    _sync_issues(result)
    if log:
        log(info)
    result["explain"] = info
    return result


def _reason_class(r):
    return re.sub(r"[：（].*$", "", r) or "未知"


def _sync_issues(result):
    by = {a["anno"]["code"]: a["anno"] for _, _, a in annotated_items(result)}
    for iss in result.get("issues", []):
        for m in iss.get("members") or []:
            if (m.get("anno") or {}).get("code") in by:
                m["anno"] = dict(by[m["anno"]["code"]])
        if (iss.get("anno") or {}).get("code") in by:
            iss["anno"] = dict(by[iss["anno"]["code"]])


def file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
