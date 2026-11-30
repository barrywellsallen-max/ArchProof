# -*- coding: utf-8 -*-
"""逐页取文字：有可用文字层的页直接提取，扫描页（或文字层不可用的页）走视觉 OCR。

- 文字层：与 new_docs.d12_lines 相同的做法（上标数字还原为 ²/³，norm_line 归一化，去掉"Page x of y"与单独的页码）；
- OCR：与校对库 v2 相同的模型与调用方式（qwen-vl-ocr、ocr.PROMPT_OCR、渲染到长边约 2000 像素），输出经 ocr_clean.clean 整理；
- 每页结果缓存在 <工作目录>/pages/pNNN.json，模型用量追加到 usage.jsonl，重跑（含服务重启后续跑）不重复调用。
- OCR 结果校验（11/06，check_ocr / fix_ocr）：有图片的页 OCR 返回为空、字数与该页墨迹面积不相称、或输出的是坐标数字时，
  换一个渲染尺寸用 qwen-vl-ocr 重试，再不行用 qwen3-vl-plus 补识别；整页只返回 HTML 表格时用 qwen3-vl-plus 补识别一次，
  补识别结果多出表格之外的文字行才采用。仍失败的页标"识别失败"，不写入缓存（旧缓存删除），重新处理时再试。
  已有缓存同样按此校验（缓存中记 check 字段，校验过的不再重复）。每份文件补识别的页数与调用次数有上限
  （PERSONAL_OCR_FIX_MAX_PAGES / PERSONAL_OCR_FIX_MAX_CALLS，累计存 ocr_fix.json），超出的页直接标"识别失败"。
  各阈值按扫描件实测分布标定。
"""
import json
import os
import re
import time

import numpy as np
import pymupdf

from retrieval.v2tools import new_docs, ocr, ocr_clean

OCR_MODEL = "qwen-vl-ocr"           # 与 v2 扫描版（D11）的主来源一致
FIX_MODEL = "qwen3-vl-plus"         # 补识别模型（D11、D13 交叉核对与补票所用的模型）
GLM_OCR_MODEL = "glm-ocr"           # 智谱逐页识别：文档解析专用模型（/layout_parsing，0.2 元/百万 token）
GLM_FIX_MODEL = "glm-5.3-flash"     # 智谱补识别：原生多模态模型（/chat/completions，带 PROMPT_OCR）
GLM_FIGURE_MODEL = "glm-5.3-flash"  # 智谱找图表与定位：原生多模态模型（/chat/completions，带图表清点 / 定位提示词）
OCR_MODELS = {"qwen": OCR_MODEL, "glm": GLM_OCR_MODEL}
FIX_MODELS = {"qwen": FIX_MODEL, "glm": GLM_FIX_MODEL}
RETRY_LONG_SIDE = 1600              # 重试时换一个渲染尺寸（同一张图、temperature 0 时结果通常不变）
INK_MIN = 0.01                      # 墨迹面积（深色像素比例）低于此值视为近乎空白页，不要求识别出文字
CHARS_PER_INK_MIN = 1500            # 识别字数 ÷ 墨迹面积低于此值视为"明显过少"
COORD_LINE_RE = re.compile(r"\s*-?\d+(\s*,\s*-?\d+){3,}\s*")
NEW_LINE_MIN_CJK = 6                # 补识别结果中至少有一行（≥ 6 个汉字、不是表格单元格）是原结果没有的，才算多出文字
TEXT_MIN_CHARS = 30                 # 文字层少于这么多字、且有图片或足够墨迹时，按扫描页处理
GARBLED_MAX = 0.2                   # 文字层乱码比例超过这个值时改走 OCR（字体缺少 ToUnicode 映射的 PDF）
PAGE_RULE_VERSION = 1               # 修改文字层 / 空白 / OCR 判定或文字整理规则时必须递增；旧 OCR 原始输出仍复用
PAGE_NO_RE = re.compile(r"[·\-—\s]*[0-9IVXⅠ-Ⅻ]+[·\-—\s]*")
_OK_CHARS = re.compile(r"[一-鿿㐀-䶿 -~　-〿＀-￯ -⁯℀-↏"
                       r"←-⋿①-⓿─-╿°-ÿΑ-ω⺀-⻿㈀-㋿]")


def ocr_model(provider=None):
    return OCR_MODELS[provider or ocr.get_provider()]


def fix_model(provider=None):
    return FIX_MODELS[provider or ocr.get_provider()]


def figure_model(provider=None):
    from retrieval.v2tools import figure_scan
    return GLM_FIGURE_MODEL if (provider or ocr.get_provider()) == "glm" else figure_scan.MODEL


class Models:
    """视觉模型调用。真实实现调用百炼或智谱（由 PERSONAL_OCR_PROVIDER 决定，Key 只从 .env / 环境变量读取）；测试替换为替身。
    每个方法返回 (文字, usage 字典)。page_no 只供替身使用。"""

    def ocr(self, png, page_no):
        return ocr._call(ocr_model(), png, ocr.PROMPT_OCR)

    def ocr_plus(self, png, page_no):
        """补识别：qwen3-vl-plus（或智谱 glm-5.3-flash），提示词与 qwen-vl-ocr 相同。"""
        return ocr._call(fix_model(), png, ocr.PROMPT_OCR)

    def scan_figures(self, png, page_no):
        from retrieval.v2tools import figure_scan
        return ocr._call(figure_model(), png, figure_scan.PROMPT)

    def locate(self, png, page_no, prompt):
        """定位条文区域（v2 figures.LOCATE_PROMPT）。"""
        return ocr._call(figure_model(), png, prompt)


class Usage:
    """模型调用量：每次调用追加一行到 usage.jsonl（缓存命中不计），汇总时按模型累加。"""

    def __init__(self, path):
        self.path = path

    def add(self, model, kind, page, usage):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"model": model, "kind": kind, "page": page, "usage": usage or {},
                                "time": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")

    def summary(self):
        out = {"ocr_pages": 0, "ocr_fix_calls": 0, "figure_scan_pages": 0, "locate_calls": 0, "embed_texts": 0, "models": {}}
        if not self.path.exists():
            return out
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if x["kind"] == "ocr":
                out["ocr_pages"] += 1
            elif x["kind"] in ("ocr_retry", "ocr_plus"):
                out["ocr_fix_calls"] += 1
            elif x["kind"] == "figure_scan":
                out["figure_scan_pages"] += 1
            elif x["kind"] == "locate":
                out["locate_calls"] += 1
            elif x["kind"] == "embed":
                out["embed_texts"] += int((x.get("usage") or {}).get("texts", 0))
            m = out["models"].setdefault(x["model"], {"calls": 0})
            m["calls"] += 1
            for k, v in (x.get("usage") or {}).items():
                if isinstance(v, (int, float)) and k != "texts":
                    m[k] = m.get(k, 0) + v
        return out


def garbled_ratio(text):
    s = re.sub(r"\s+", "", text or "")
    if not s:
        return 0.0
    return round(sum(1 for ch in s if not _OK_CHARS.match(ch)) / len(s), 3)


def count_chars(lines):
    return sum(len(re.sub(r"\s+", "", t)) for t in lines)


def text_layer_lines(page):
    """单页文字层逐行（new_docs.d12_lines 的单页版）。"""
    out = []
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            t = ""
            for sp in line["spans"]:
                txt = sp["text"]
                if sp["flags"] & 1:  # 上标
                    txt = txt.translate(str.maketrans({"2": "²", "3": "³"}))
                t += txt
            t = new_docs.norm_line(t)
            if not t.strip() or re.fullmatch(r"\s*Page \d+ of \d+\s*|\s*\d+\s*", t):
                continue
            out.append(t.strip())
    return out


def _unpipe(t):
    """OCR 有时把整页按 Markdown 表格输出（"|中华人民共和国国家标准|"、"|房间|面积|"）：
    单格的行还原为普通文字（否则"条文说明"封面认不出来，条文说明会混进正文），多格的行统一为"a | b"（与 ocr_clean 处理 HTML 表格的写法一致）。"""
    s = t.strip()
    if len(s) >= 2 and s.startswith("|") and s.endswith("|"):
        cells = [c.strip() for c in s[1:-1].split("|")]
        cells = [c for c in cells if c]
        return " | ".join(cells)
    return t


def ocr_text_lines(text):
    out = []
    for t in ocr_clean.clean(text).splitlines():
        t = _unpipe(t).strip()
        t = re.sub(r"^#{1,6}\s+", "", t)  # 只去行首 Markdown 标题前缀，保留“#楼”等正文
        t = new_docs.norm_line(t)
        if not t or PAGE_NO_RE.fullmatch(t):
            continue
        out.append(t)
    return out


def render_png(page, long_side=2000):
    zoom = long_side / max(page.rect.width, page.rect.height)
    return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")


def page_ink(page, zoom=0.5):
    """墨迹面积：灰度图中比背景（中位灰度）深 60 以上的像素比例（扫描件背景偏灰时也适用）。"""
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8)
    if not a.size:
        return 0.0
    med = int(np.median(a))
    return round(float((a < med - 60).mean()), 4)


# ---------------- OCR 结果校验与补识别（11/06） ----------------
def _env_int(name, default):
    from retrieval import config as rconfig
    try:
        return int(os.environ.get(name) or rconfig.load_env().get(name) or default)
    except (TypeError, ValueError):
        return default


def fix_limits():
    """每份文件自动补识别的页数与调用次数上限（.env 可配置）。"""
    return _env_int("PERSONAL_OCR_FIX_MAX_PAGES", 60), _env_int("PERSONAL_OCR_FIX_MAX_CALLS", 120)


def _table_only(raw):
    """模型只输出了 HTML 表格（表格之外没有文字）。"""
    if "<table" not in (raw or ""):
        return False
    rest = re.sub(r"<table.*?</table>", "", raw, flags=re.S)
    return count_chars(ocr_text_lines(rest)) == 0


def check_ocr(raw, lines, ink):
    """校验一页 OCR 结果，返回 (结论, 说明)。结论：ok / empty / few / coords / table_only。
    empty、few、coords 是坏结果（须重识别）；table_only 是可疑结果（补识别一次，多出文字才采用）。"""
    rl = [x for x in (raw or "").splitlines() if x.strip()]
    if rl and sum(1 for x in rl if COORD_LINE_RE.fullmatch(x)) >= max(3, len(rl) // 2):
        return "coords", "模型输出的是坐标数字，不是文字"
    chars = count_chars(_drop_coords(lines))
    if ink >= INK_MIN:
        if chars == 0:
            return "empty", "没有识别出文字"
        if chars < ink * CHARS_PER_INK_MIN:
            return "few", f"识别出的文字明显过少（{chars} 字）"
    if _table_only(raw):
        return "table_only", "只识别出了表格"
    return "ok", ""


def _drop_coords(lines):
    return [t for t in lines if not COORD_LINE_RE.fullmatch(t)]


def _cjk(s):
    return re.sub(r"[^一-鿿]", "", s)


def _adds_text(new_lines, old_lines):
    """新结果中是否有原结果没有的文字行（不是表格单元格、≥ NEW_LINE_MIN_CJK 个汉字）。"""
    old = _cjk("".join(old_lines))
    for t in new_lines:
        if " | " in t:
            continue
        c = _cjk(t)
        if len(c) >= NEW_LINE_MIN_CJK and c not in old:
            return True
    return False


class FixBudget:
    """自动补识别用量（每份文件累计，存 <工作目录>/ocr_fix.json；重新处理时接着算，不无限重试）。"""

    def __init__(self, path):
        self.path = path
        self.max_pages, self.max_calls = fix_limits()
        try:
            d = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
        except ValueError:
            d = {}
        self.pages, self.calls = list(d.get("pages", [])), int(d.get("calls", 0))

    def allows(self, page_no):
        return (page_no in self.pages or len(self.pages) < self.max_pages) and self.calls < self.max_calls

    def use(self, page_no):
        if page_no not in self.pages:
            self.pages.append(page_no)
        self.calls += 1
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"pages": self.pages, "calls": self.calls}, ensure_ascii=False), encoding="utf-8")


FAIL_REASONS = {"empty": "这一页没有识别出文字", "few": "这一页识别出的文字明显过少，可能漏识别",
                "coords": "这一页没有识别出文字（模型输出的是坐标）"}


def fix_ocr(page, page_no, raw, verdict, ink, models, usage, budget):
    """对坏结果 / 可疑结果自动补识别。返回 (采用的 raw, check)。check：status = fixed / kept / failed，
    was（原结论）、attempts（[{model, verdict, chars}]，超出上限时 verdict = limit）、model（采用结果的模型）、reason（失败时给用户看的话）。
    坏结果：先换渲染尺寸用 qwen-vl-ocr 重试，再用 qwen3-vl-plus；可疑结果（只有表格）：qwen3-vl-plus 一次，多出文字才采用。"""
    attempts = []
    best_raw, best_lines = raw, _drop_coords(ocr_text_lines(raw or ""))
    steps = ["plus"] if verdict == "table_only" else ["retry", "plus"]
    for step in steps:
        if not budget.allows(page_no):
            attempts.append({"model": None, "verdict": "limit"})
            break
        budget.use(page_no)
        if step == "retry":
            model = ocr_model()
            text, u = models.ocr(render_png(page, RETRY_LONG_SIDE), page_no)
            usage.add(model, "ocr_retry", page_no, u)
        else:
            model = fix_model()
            text, u = models.ocr_plus(render_png(page), page_no)
            usage.add(model, "ocr_plus", page_no, u)
        lines = ocr_text_lines(text or "")
        v, _ = check_ocr(text, lines, ink)
        attempts.append({"model": model, "verdict": v, "chars": count_chars(_drop_coords(lines))})
        if verdict == "table_only":
            if v in ("ok", "table_only") and _adds_text(lines, best_lines) \
                    and count_chars(lines) >= 0.8 * count_chars(best_lines):
                return text, {"status": "fixed", "was": verdict, "attempts": attempts, "model": model}
            break
        if v in ("ok", "table_only"):
            return text, {"status": "fixed", "was": verdict, "attempts": attempts, "model": model}
        if count_chars(_drop_coords(lines)) > count_chars(best_lines):
            best_raw, best_lines = text, _drop_coords(lines)
    if verdict == "table_only":
        return raw, {"status": "kept", "was": verdict, "attempts": attempts, "model": ocr_model()}
    reason = FAIL_REASONS.get(verdict, "这一页识别失败")
    if any(a["verdict"] == "limit" for a in attempts):
        reason += "（本文件自动补识别的次数已用完）"
    return best_raw, {"status": "failed", "was": verdict, "attempts": attempts, "reason": reason}


def _finalize(out, raw, lines):
    lines = _drop_coords(lines)
    out.update(lines=lines, chars=count_chars(lines), garbled=garbled_ratio("".join(lines)), raw=raw)
    return out


def extract_page(doc, page_no, models, cache_dir, usage, budget=None, defer_few=False):
    """返回 {"page", "source": text/ocr/blank, "lines", "chars", "garbled", "raw", "check"}；page_no 从 1 开始。
    OCR 页的 check：{"status": ok / fixed / kept / failed, "ink", ...}。failed 的页不写缓存（旧缓存删除，
    另存 pNNN.fail.json 供单页重新识别与报告使用），lines 为能用的部分（坐标行已去掉）。
    defer_few（11/07）：判为"文字过少"的页先不补识别，返回 check.status = deferred（不写缓存），
    由 settle_deferred 在知道正文范围后处理——正文范围以外的页（目次之前、条文说明起点之后）不做"过少"判定。"""
    path = cache_dir / f"p{page_no:03d}.json"
    page = doc[page_no - 1]
    cached = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    stale = (cached is not None and cached.get("source") in ("text", "blank") and
             cached.get("rule_version", 0) < PAGE_RULE_VERSION)
    if cached is not None and not stale:
        out = cached
        if out.get("raw") is None:
            return out
        lines = ocr_text_lines(out["raw"])          # 缓存模型原始输出，整理规则改进后不必重新调用模型
        if out.get("check"):                        # 已按校验规则检查过
            return _finalize(out, out["raw"], lines)
        raw = out["raw"]                            # 旧缓存（11/06 之前）：按校验规则重新检查
    elif not stale and (cache_dir / f"p{page_no:03d}.fail.json").exists():
        # 上次识别失败的页：以上次的输出为起点直接补识别（受上限约束），不再重复首次调用
        raw = json.loads((cache_dir / f"p{page_no:03d}.fail.json").read_text(encoding="utf-8")).get("raw") or ""
        lines = ocr_text_lines(raw)
    else:
        lines = text_layer_lines(page)
        chars, garbled = count_chars(lines), garbled_ratio("".join(lines))
        has_images = bool(page.get_images(full=False))
        source = "ocr"
        if chars >= TEXT_MIN_CHARS and garbled <= GARBLED_MAX:
            source = "text"
        elif not has_images and garbled <= GARBLED_MAX and page_ink(page) < INK_MIN:
            source = "text" if chars else "blank"      # 近乎空白页保留；有墨迹的矢量正文页送识别
        if source != "ocr":
            out = {"page": page_no, "source": source, "lines": lines, "chars": chars, "garbled": garbled,
                   "raw": None, "rule_version": PAGE_RULE_VERSION}
            cache_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            return out
        raw, u = models.ocr(render_png(page), page_no)
        usage.add(ocr_model(), "ocr", page_no, u)
        lines = ocr_text_lines(raw)
    ink = page_ink(page)
    verdict, _ = check_ocr(raw, lines, ink)
    if verdict == "few" and defer_few:
        out = _finalize({"page": page_no, "source": "ocr"}, raw, lines)
        out["check"] = {"status": "deferred", "was": "few", "ink": ink}
        return out
    return _settle(doc, page_no, raw, lines, verdict, ink, models, usage, budget, cache_dir)


def _settle(doc, page_no, raw, lines, verdict, ink, models, usage, budget, cache_dir, outside_body=False):
    """按校验结论补识别（outside_body 且结论为"过少"时不补识别、按正常页接受），写缓存或 fail.json。"""
    page = doc[page_no - 1]
    if verdict == "ok":
        check = {"status": "ok"}
    elif verdict == "few" and outside_body:
        check = {"status": "ok", "was": "few", "note": "正文范围以外（目次之前或条文说明起点之后），不做文字过少判定"}
    else:
        budget = budget or FixBudget(cache_dir.parent / "ocr_fix.json")
        raw, check = fix_ocr(page, page_no, raw, verdict, ink, models, usage, budget)
        lines = ocr_text_lines(raw or "")
    check["ink"] = ink
    out = _finalize({"page": page_no, "source": "ocr"}, raw, lines)
    out["check"] = check
    path = cache_dir / f"p{page_no:03d}.json"
    cache_dir.mkdir(parents=True, exist_ok=True)
    fail = cache_dir / f"p{page_no:03d}.fail.json"
    if check["status"] == "failed":
        path.unlink(missing_ok=True)
        fail.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out
    fail.unlink(missing_ok=True)
    out["rule_version"] = PAGE_RULE_VERSION
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def settle_deferred(doc, out, models, cache_dir, usage, budget, in_body):
    """处理 extract_page(defer_few=True) 推迟的"过少"页：正文范围内照常补识别，范围以外按正常页接受（11/07）。"""
    lines = ocr_text_lines(out["raw"] or "")
    return _settle(doc, out["page"], out["raw"], lines, "few", out["check"]["ink"], models, usage, budget, cache_dir,
                   outside_body=not in_body)


def reocr_page(doc, page_no, models, cache_dir, usage):
    """单页重新识别（结果页"重新识别这一页"）：直接用补识别模型，不占自动补识别的额度（每文件另有上限，由接口检查）。
    新结果不是坏结果、且字数不少于原结果或有原结果没有的文字行时采用并写入缓存。
    返回 {"page", "before", "after", "adopted", "verdict"}。"""
    page = doc[page_no - 1]
    path = cache_dir / f"p{page_no:03d}.json"
    fail = cache_dir / f"p{page_no:03d}.fail.json"
    old = next((json.loads(f.read_text(encoding="utf-8")) for f in (path, fail) if f.exists()), None) or {}
    before, old_lines = old.get("chars", 0), old.get("lines", [])
    fmodel = fix_model()
    text, u = models.ocr_plus(render_png(page), page_no)
    usage.add(fmodel, "ocr_plus", page_no, u)
    lines = ocr_text_lines(text or "")
    ink = page_ink(page)
    verdict, _ = check_ocr(text, lines, ink)
    after = count_chars(_drop_coords(lines))
    adopted = verdict in ("ok", "table_only") and (after >= before or _adds_text(lines, old_lines))
    if adopted:
        out = _finalize({"page": page_no, "source": "ocr"}, text, lines)
        out["check"] = {"status": "fixed", "was": (old.get("check") or {}).get("was") or "manual", "ink": ink,
                        "model": fmodel, "manual": True, "attempts": [{"model": fmodel, "verdict": verdict, "chars": after}]}
        cache_dir.mkdir(parents=True, exist_ok=True)
        out["rule_version"] = PAGE_RULE_VERSION
        path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        fail.unlink(missing_ok=True)
    return {"page": page_no, "before": before, "after": after, "adopted": adopted, "verdict": verdict}
