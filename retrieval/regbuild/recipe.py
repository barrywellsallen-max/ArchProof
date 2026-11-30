# -*- coding: utf-8 -*-
"""规范库配方导出、往返自检与示例库生成。

对应设计：`docs/规范数据开源方案.md` 第 4.2、4.6、4.7 节。
命令行用法：
  python -m retrieval.regbuild.recipe export [--lib ...] [--out regulations]
  python -m retrieval.regbuild.recipe verify [--lib retrieval_migration/v2/规范库] [--recipes regulations/配方]
  python -m retrieval.regbuild.recipe example [--lib ...] [--out regulations/示例]
  python -m retrieval.regbuild.recipe readme [--lib ...] [--out regulations]
  python -m retrieval.regbuild.recipe all [--lib ...] [--out regulations]
"""
import argparse
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

import numpy as np
from PIL import Image
import pymupdf

from retrieval import config
from retrieval.v2tools import common, figures, ocr, store
from retrieval.regbuild.guide import GENERATION_GUIDE

RECIPE_VERSION = "1.2"
DEFAULT_OUT_DIR = config.ROOT / "regulations"
DEFAULT_MAE_THRESHOLD = 3.0
TEXT_LAYER_MIN_CHARS = 50
EXAMPLE_CHAPTERS = ("1", "2", "3")

# 方案第 4.7 节：数值与用词序列匹配规则（先匹配两字规范用词，避免"不应"再计作"应"；上标数字单列以免与普通数字混同）
TOKEN_RE = re.compile(
    r"[≥≤><±]?\d+(?:\.\d+)*[%‰]?"
    r"|[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
    r"|必须|严禁|不应|不得|不宜"
    r"|[〇一二三四五六七八九十百千万两甲乙丙丁戊应宜可]"
)
_PART_RE = re.compile(r"^(\d+)/(\d+)$")
_HEADING_CHAPTER_RE = re.compile(r"^([0-9]+)(?![0-9])")

_SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SUP_MAP = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_LATEX_CMDS = [
    (re.compile(r"\\(?:mathrm|text|mathbf|mathit|operatorname)\{~?([^{}]*)\}"), r"\1"),
    (re.compile(r"\\Omega(?![A-Za-z])"), "Ω"),
    (re.compile(r"\\omega(?![A-Za-z])"), "ω"),
    (re.compile(r"\\Psi(?![A-Za-z])"), "Ψ"),
    (re.compile(r"\\psi(?![A-Za-z])"), "ψ"),
    (re.compile(r"\\Xi(?![A-Za-z])"), "Ξ"),
    (re.compile(r"\\xi(?![A-Za-z])"), "ξ"),
    (re.compile(r"\\Phi(?![A-Za-z])"), "Φ"),
    (re.compile(r"\\varphi(?![A-Za-z])|\\phi(?![A-Za-z])"), "φ"),
    (re.compile(r"\\alpha(?![A-Za-z])"), "α"),
    (re.compile(r"\\beta(?![A-Za-z])"), "β"),
    (re.compile(r"\\gamma(?![A-Za-z])"), "γ"),
    (re.compile(r"\\Delta(?![A-Za-z])"), "Δ"),
    (re.compile(r"\\delta(?![A-Za-z])"), "δ"),
    (re.compile(r"\\lambda(?![A-Za-z])"), "λ"),
    (re.compile(r"\\mu(?![A-Za-z])"), "μ"),
    (re.compile(r"\\eta(?![A-Za-z])"), "η"),
    (re.compile(r"\\leqslant(?![A-Za-z])|\\leq(?![A-Za-z])|\\le(?![A-Za-z])"), "≤"),
    (re.compile(r"\\geqslant(?![A-Za-z])|\\geq(?![A-Za-z])|\\ge(?![A-Za-z])"), "≥"),
    (re.compile(r"\\times(?![A-Za-z])"), "×"),
    (re.compile(r"\\pm(?![A-Za-z])"), "±"),
    (re.compile(r"\\sim(?![A-Za-z])"), "～"),
    (re.compile(r"\\cdot(?![A-Za-z])"), "·"),
]
# ocr_clean._latex 去掉反斜杠后留下的裸希腊字母名（仅在非英文单词边界替换，避免误伤 auxiliary/exit 等）
_BARE_GREEK = [
    (re.compile(r"(?<![A-Za-z])Omega(?![A-Za-z])"), "Ω"),
    (re.compile(r"(?<![A-Za-z])Psi(?![A-Za-z])"), "Ψ"),
    (re.compile(r"(?<![A-Za-z])psi(?![a-z])"), "ψ"),
    (re.compile(r"(?<![A-Za-z])xi(?=[0-9_]|y(?![A-Za-z])|(?![A-Za-z]))"), "ξ"),
]
# ocr_clean._latex 去掉反斜杠后留下的裸字体命令（只处理不会作正文普通词的 4 个，不碰 text）
_BARE_LATEX_FONTS = re.compile(r"(?<![A-Za-z])(?:mathrm|mathbf|mathit|operatorname)(?:\{~?([^{}]*)\})?")
_CAPTION_REF_RE = re.compile(
    r"^\s*(?:续?\s*[表图]\s*(?:[A-Z](?:\.[0-9]+)*|[0-9]+(?:\.[0-9]+)*)(?:\s*-\s*[0-9]+)?"
    r"(?:\s*[、和及与]\s*[表图]\s*(?:[A-Z](?:\.[0-9]+)*|[0-9]+(?:\.[0-9]+)*)(?:\s*-\s*[0-9]+)?)*)"
    r"\s*(?:的(?:规定|要求|规定值|限值|取值|数值|标准)|中|[，。；：])"
)


def is_table_caption(line: str) -> bool:
    """区分真正的表题/图题行与换行后以表号/图号开头的引用句。"""
    if not figures.CAPTION_LINE_RE.match(line):
        return False
    if _CAPTION_REF_RE.match(line):
        return False
    if re.search(r"[。；：]", line):
        return False
    return True


def non_table_text(rec: dict, include_notes: bool = False) -> str:
    """regbuild 专用的非表格文字提取（不影响共享 figures.non_table_text 与内部库已生成清单）：
    1. 区分表题行与表号开头的引用句；
    2. 表格后数字开头的正文款允许跨行接续成完整句后再判定退出表格；
    3. 区分表格编号表注（注：1、2……）与正文后续款号；
    4. include_notes=True 时保留表注（含“注：1”本身及后续表注），仍剔除表题与表格单元行。
    """
    body = common.strip_clause_prefix(rec["原文文字"], rec["条文号"]).strip("\n")
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    keep = []
    in_table = False
    in_note = False
    note_seq = 0
    last_body_item = 0

    for i, s in enumerate(lines):
        if is_table_caption(s):
            in_table = True
            in_note = False
            note_seq = 0
            continue
        m_note = re.match(r"^注[:：]\s*([0-9]+)?", s)
        if m_note or re.match(r"^注[0-9]", s):
            in_table = False
            in_note = True
            note_seq = int(m_note.group(1)) if (m_note and m_note.group(1)) else 0
            if include_notes:
                keep.append(s)
            continue
        if in_table or in_note:
            m_item = re.match(r"^([0-9]+)\s*[一-鿿]", s)
            if m_item:
                num = int(m_item.group(1))
                if in_note and note_seq > 0:
                    if num > note_seq and not (last_body_item > 0 and num == last_body_item + 1 and num <= note_seq):
                        note_seq = num
                        if include_notes:
                            keep.append(s)
                        continue
                    if last_body_item == 0 and num >= note_seq:
                        note_seq = num
                        if include_notes:
                            keep.append(s)
                        continue
                joined = s
                j = i + 1
                while not re.search(r"[。；：]$", joined) and j < len(lines) and j <= i + 5:
                    nxt = lines[j]
                    if is_table_caption(nxt) or re.match(r"^注[:：0-9]", nxt) or re.match(r"^[0-9]+\s*[一-鿿]", nxt):
                        break
                    joined += nxt
                    j += 1
                if len(joined) >= 12 and re.search(r"[。；：]$", joined):
                    in_table = False
                    in_note = False
                    note_seq = 0
                else:
                    if in_note and include_notes:
                        keep.append(s)
                    continue
            else:
                if in_note and include_notes:
                    keep.append(s)
                continue
        if s.startswith("式中") or (re.search(r"[=＝≥≤]", s) and len(re.findall(r"[一-鿿]", s)) <= 4):
            continue
        m_body = re.match(r"^([0-9]+)\s*[一-鿿]", s)
        if m_body:
            last_body_item = int(m_body.group(1))
        keep.append(s)
    return re.sub(r"\s*\n\s*", "", "\n".join(keep)).strip()


def normalize_stored_text(text: str) -> str:
    """regbuild 写库前写法转换（不改动下标如 B1/γ0，不误伤 auxiliary/exit/text 等英文单词，不动普通数字）：
    - LaTeX 命令（\\Omega、\\psi 等）→ Unicode；
    - 裸 LaTeX 字体命令（mathrm/mathbf/mathit/operatorname，保留后续单位/字母）；
    - LaTeX 上标（^{4} / ^4）→ Unicode 上标（⁴），绝不把上标压成普通数字；
    - 裸公式希腊字母名（Omega、psi、xi 等，避开英文单词内部）→ Unicode。
    """
    out = text
    for pat, rep in _LATEX_CMDS:
        out = pat.sub(rep, out)
    out = _BARE_LATEX_FONTS.sub(lambda m: m.group(1) or "", out)
    out = re.sub(r"\^\{([0-9]+)\}", lambda m: m.group(1).translate(_SUP_MAP), out)
    out = re.sub(r"\^([0-9])", lambda m: m.group(1).translate(_SUP_MAP), out)
    for pat, rep in _BARE_GREEK:
        out = pat.sub(rep, out)
    return out


def _normalize_for_recipe(text: str, cid: str | None = "无") -> str:
    """regbuild 配方导出与重建校验共用的归一化（不改变 common.norm 对其他模块的现有行为）：
    - 先按 normalize_stored_text 统一 LaTeX、裸希腊字母与上标写法；
    - 再统一校验层下标（_{...}、₀-₉ → 普通数字/字母，写库文本本身不改下标）；
    - 最后交由 common.norm 统一全半角、标点与空白。
    """
    body = normalize_stored_text(common.strip_clause_prefix(text, cid))
    body = re.sub(r"_\{([^{}]+)\}", r"\1", body)
    body = body.translate(_SUB_MAP)
    return common.norm(body)


def fingerprint(text: str, cid: str | None = "无") -> tuple[str, int]:
    """计算条文正文指纹与归一化字数。

    处理顺序：strip_clause_prefix -> regbuild 等价归一化 -> common.norm -> SHA-256 十六进制。
    """
    normed = _normalize_for_recipe(text, cid)
    digest = hashlib.sha256(normed.encode("utf-8")).hexdigest()
    return digest, len(normed)


def tokens(text: str, cid: str | None = "无") -> list[str]:
    """按方案第 4.7 节规则提取正文中的数值与规范用词序列。

    配方导出与重建校验必须共用本函数。
    """
    normed = _normalize_for_recipe(text, cid)
    return TOKEN_RE.findall(normed)


def grade_figure(user_text: str, cid: str | None, figure_entry: dict) -> tuple[str, str, list[str]]:
    """按①含表注与②不含表注两套期望值比较图表记录，返回 (档位, 选用非表格文字, 对应期望序列)。

    通用取舍顺序：① 含表注"一致" → ② 不含表注"一致" → ① 含表注"数值一致" → ② 不含表注"数值一致" → 都不通过为"数值不一致"。
    """
    rec = {"原文文字": user_text, "条文号": cid}
    ntt_plain = non_table_text(rec, include_notes=False)
    exp_fp_p = figure_entry["非表格文字指纹"]
    exp_tok_p = figure_entry["非表格文字序列"]
    if "含表注非表格文字指纹" not in figure_entry:
        if fingerprint(ntt_plain, "无")[0] == exp_fp_p:
            return "一致", ntt_plain, exp_tok_p
        tier = "数值一致" if tokens(ntt_plain, "无") == exp_tok_p else "数值不一致"
        return tier, ntt_plain, exp_tok_p

    ntt_notes = non_table_text(rec, include_notes=True)
    exp_fp_n = figure_entry["含表注非表格文字指纹"]
    exp_tok_n = figure_entry["含表注非表格文字序列"]
    fp_n, _ = fingerprint(ntt_notes, "无")
    fp_p, _ = fingerprint(ntt_plain, "无")
    if fp_n == exp_fp_n:
        return "一致", ntt_notes, exp_tok_n
    if fp_p == exp_fp_p:
        return "一致", ntt_plain, exp_tok_p
    tok_n = tokens(ntt_notes, "无")
    if tok_n == exp_tok_n:
        return "数值一致", ntt_notes, exp_tok_n
    tok_p = tokens(ntt_plain, "无")
    if tok_p == exp_tok_p:
        return "数值一致", ntt_plain, exp_tok_p
    return "数值不一致", ntt_notes, exp_tok_n


def grade(user_text, cid, recipe_entry, figure_entry=None):
    """只按指纹与记号序列分档；图表记录按两套非表格文字比较，分段比较合并正文。"""
    if figure_entry is not None:
        return grade_figure(user_text, cid, figure_entry)[0]
    expected_fp = recipe_entry.get("合并正文指纹", recipe_entry["正文指纹"])
    expected_tokens = recipe_entry.get("合并数值与用词序列", recipe_entry["数值与用词序列"])
    if fingerprint(user_text, cid)[0] == expected_fp:
        return "一致"
    return "数值一致" if tokens(user_text, cid) == expected_tokens else "数值不一致"


def add_merged_fingerprints(entries, records):
    """与 Library.clause_record 相同：按 PART 记录 ID 排序，以换行连接各段。"""
    for entry in entries:
        skel = entry["骨架"]
        if entry["分段数"] <= 1:
            continue
        base = skel["记录ID"].split(".PART")[0]
        parts = sorted(k for k in records if k.startswith(base + ".PART"))
        text = "\n".join(records[k]["原文文字"] for k in parts)
        entry["合并正文指纹"], entry["合并归一化字数"] = fingerprint(text, skel["条文号"])
        entry["合并数值与用词序列"] = tokens(text, skel["条文号"])
    return entries


def _part_count(part_str: str) -> int:
    m = _PART_RE.match((part_str or "").strip())
    return int(m.group(2)) if m else 1


def _record_skeleton(rec: dict) -> dict:
    """按校对库字段顺序提取除"原文文字"外的全部头字段。"""
    skel = OrderedDict()
    for k in common.FIELDS:
        if k in rec:
            skel[k] = rec[k]
    for k, v in rec.items():
        if k not in common.FIELDS and k != "原文文字":
            skel[k] = v
    return skel


def _match_template_fft(page_arr: np.ndarray, tmpl_arr: np.ndarray) -> tuple[tuple[int, int, int, int] | None, float]:
    """用 2D FFT 互相关在渲染页灰度图上定位截图，返回 ((x0, y0, x1, y1), 平均绝对误差)。"""
    H, W = page_arr.shape
    h, w = tmpl_arr.shape
    if h <= 0 or w <= 0 or h > H or w > W:
        return None, 255.0
    # 白底为 255、墨迹接近 0；反转为墨迹能量使零填充边界等效于白底
    page_ink = 255.0 - page_arr.astype(np.float32)
    tmpl_ink = 255.0 - tmpl_arr.astype(np.float32)
    corr = np.fft.irfft2(
        np.fft.rfft2(page_ink, (H, W)) * np.conj(np.fft.rfft2(tmpl_ink, (H, W))),
        (H, W),
    )
    corr_valid = corr[: H - h + 1, : W - w + 1]
    p2 = np.pad(page_ink * page_ink, ((1, 0), (1, 0)))
    cs = p2.cumsum(axis=0).cumsum(axis=1)
    p2_sum = cs[h:, w:] - cs[:-h, w:] - cs[h:, :-w] + cs[:-h, :-w]
    t2_sum = float((tmpl_ink * tmpl_ink).sum())
    ssd = p2_sum - 2.0 * corr_valid + t2_sum
    idx = int(np.argmin(ssd))
    y, x = divmod(idx, W - w + 1)
    mae = float(np.abs(page_arr[y : y + h, x : x + w].astype(np.float32) - tmpl_arr.astype(np.float32)).mean())
    return (int(x), int(y), int(x + w), int(y + h)), mae


def _render_zoom(doc_id: str, page_rect: pymupdf.Rect) -> float:
    """按生成截图时的参数计算缩放倍率（figures.py 与 gb50016.py 口径一致）。"""
    if doc_id == "D13":
        return 2.0
    return figures.ZOOM * (595.0 / page_rect.width)


def _locate_screenshot(
    pdf_doc: pymupdf.Document | None,
    doc_id: str,
    page_no: int,
    img_path: Path,
    page_cache: dict,
    mae_threshold: float = DEFAULT_MAE_THRESHOLD,
) -> dict:
    """反求单张截图在参考 PDF 页上的坐标；找不到或误差超阈值时标需定位=True。"""
    if pdf_doc is None or page_no < 1 or page_no > len(pdf_doc) or not img_path.exists():
        return {"截图框": None, "页面宽高": None, "匹配误差": None, "需定位": True}

    pg = pdf_doc[page_no - 1]
    zoom = _render_zoom(doc_id, pg.rect)
    cache_key = (doc_id, page_no)
    if cache_key not in page_cache:
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
        page_cache[cache_key] = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    page_arr = page_cache[cache_key]
    tmpl_arr = np.array(Image.open(img_path).convert("L"))
    px_box, mae = _match_template_fft(page_arr, tmpl_arr)
    page_wh = [round(float(pg.rect.width), 4), round(float(pg.rect.height), 4)]
    if px_box is None or mae > mae_threshold:
        return {
            "截图框": None,
            "页面宽高": page_wh,
            "匹配误差": round(float(mae), 4),
            "需定位": True,
        }
    pdf_box = [round(v / zoom, 4) for v in px_box]
    return {
        "截图框": pdf_box,
        "页面宽高": page_wh,
        "匹配误差": round(float(mae), 4),
        "需定位": False,
    }


def _ref_pdf_info(pdf_path: Path | None) -> tuple[dict, pymupdf.Document | None]:
    """读取参考 PDF 的校验元数据（不记录文件名与来源）。"""
    if pdf_path is None or not pdf_path.exists():
        return {"SHA256": None, "页数": None, "有文字层": None, "文字层页数": None, "需定位": True}, None
    sha256 = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    doc = pymupdf.open(pdf_path)
    text_pages = sum(1 for pg in doc if len(pg.get_text().strip()) > TEXT_LAYER_MIN_CHARS)
    info = {
        "SHA256": sha256,
        "页数": len(doc),
        "有文字层": text_pages > 0,
        "文字层页数": text_pages,
        "需定位": False,
    }
    return info, doc


def _copy_verified(src: Path, dst: Path) -> None:
    """逐字节复制文件并校验目标与源完全一致。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    if src.read_bytes() != dst.read_bytes():
        raise RuntimeError(f"复制校验失败：{src} -> {dst}")


def _write_recipe_schema_doc(recipe_dir: Path, mae_threshold: float) -> Path:
    """生成 regulations/配方/说明.md 字段说明表。"""
    doc = f"""# 规范配方字段说明

每本规范对应一份 `<目录>.json`（共 13 份），由 `python -m retrieval.regbuild.recipe export` 从内部校对库导出。配方**不包含任何条文正文或表格截图**，仅保存骨架、指纹、数值与用词序列、表头与截图框。

## 顶层字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `配方版本` | string | 配方格式版本号（当前 `{RECIPE_VERSION}`） |
| `规范信息` | object | 与 `规范清单.json` 中对应项一致 |
| `参考PDF` | object | 校对所用参考 PDF 的指纹与特征（不含文件名与来源） |
| `记录` | array | 按 `校对库.txt` 原顺序排列的记录骨架与校验数据 |
| `图表` | object | 以 `记录ID` 为键的图表清单（不含非表格文字原文） |

## `参考PDF` 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `SHA256` | string / null | 参考 PDF 文件的 SHA-256 十六进制摘要；无法读取原 PDF 时为 `null` |
| `页数` | int / null | PDF 总页数 |
| `有文字层` | bool / null | 是否存在有效文字层（文字层页数 > 0） |
| `文字层页数` | int / null | 提取文字去掉首尾空白后超过 {TEXT_LAYER_MIN_CHARS} 字的页数 |
| `需定位` | bool | 未读到参考 PDF 时为 `true` |

## `记录[]` 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `骨架` | object | `common.FIELDS` 中除 `原文文字` 外的全部字段，顺序与校对库相同 |
| `分段数` | int | 该条文的总分段数（由 `骨架.分段` 解析，如 `"1/2"` → `2`） |
| `正文指纹` | string | `strip_clause_prefix` + regbuild 等价归一化（下标与 LaTeX 写法统一，上标保持独立）+ `common.norm` 后正文的 SHA-256（不可还原原文） |
| `归一化字数` | int | 归一化后正文的字符数 |
| `数值与用词序列` | array[string] | 归一化正文按出现顺序提取的数值、上标数字、中文数字/类别字与规范用词序列 |
| `标题文字` | string（仅 `章节标题`） | 章节标题记录的标题原文（与清单章节目录同一性质） |
| `合并正文指纹` / `合并归一化字数` / `合并数值与用词序列` | string / int / array[string]（仅多段条文） | 按 PART 记录 ID 排序，以换行连接各段原文后计算；与 `Library.clause_record` 合并方式相同，各段都带同一份条文级校验数据 |

## `图表.<记录ID>` 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `记录ID` / `条文号` / `资料类型` / `页码` / `需结合原页` / `版面` | 同 `图表清单.json` | 原样保留图表条目元信息 |
| `非表格文字指纹` | string | ② 不含表注版本（剔除表题、表格行与表注后的非表格文字）经同一归一化后的 SHA-256 |
| `非表格文字归一化字数` | int | ② 不含表注非表格文字归一化后的字符数 |
| `非表格文字序列` | array[string] | ② 不含表注非表格文字提取的数值与规范用词序列 |
| `含表注非表格文字指纹` | string | ① 含表注版本（正文款 + 完整表注 `注：1…n`，仍剔除表题与表格行）归一化后的 SHA-256 |
| `含表注非表格文字归一化字数` | int | ① 含表注非表格文字归一化后的字符数 |
| `含表注非表格文字序列` | array[string] | ① 含表注非表格文字提取的数值与规范用词序列 |
| `图表[]` | array | 含 `编号`、`名称`、`类型`、`所属条文`、`列表头`、`行表头`、`截图[]` |
| `截图[].路径` / `页` / `整页` | 同 `图表清单.json` | 截图文件名、PDF 页码（从 1 开始）与是否整页截图 |
| `截图[].截图框` | array[float] / null | 参考 PDF 页面坐标系 `[x0, y0, x1, y1]`（单位 pt）；定位失败或未读到 PDF 时为 `null` |
| `截图[].页面宽高` | array[float] / null | 对应 PDF 页面的 `[width, height]`（单位 pt） |
| `截图[].匹配误差` | float / null | 渲染页模板匹配的平均绝对误差（0–255 灰度，阈值 `{mae_threshold}`） |
| `截图[].需定位` | bool | 匹配误差超阈值或无法读取 PDF 时为 `true`（重建时改用视觉模型定位） |
"""
    path = recipe_dir / "说明.md"
    path.write_text(doc, encoding="utf-8")
    return path


def export_recipes(
    lib_dir: Path | None = None,
    out_dir: Path | None = None,
    pdf_dir: Path | None = ocr.PDF_DIR,
    mae_threshold: float = DEFAULT_MAE_THRESHOLD,
) -> dict:
    """从内部规范库导出 规范清单.json、替代对照表.json 及 13 份配方 JSON。"""
    lib = Path(lib_dir) if lib_dir else store.LIB
    out = Path(out_dir) if out_dir else DEFAULT_OUT_DIR
    recipe_dir = out / "配方"
    recipe_dir.mkdir(parents=True, exist_ok=True)

    _copy_verified(lib / "规范清单.json", out / "规范清单.json")
    _copy_verified(lib / "替代对照表.json", out / "替代对照表.json")

    catalog, records = store.load_library(lib=lib)
    by_doc: dict[str, list[dict]] = {}
    for rid, rec in records.items():
        by_doc.setdefault(rid[:3], []).append(rec)

    pdf_root = Path(pdf_dir) if pdf_dir else None
    pdf_accessible = bool(pdf_root and pdf_root.exists())

    total_records = 0
    unique_shots: dict[tuple[str, str], bool] = {}
    shot_refs_total = 0
    shot_refs_ok = 0

    for std in catalog:
        doc_id = std["记录ID前缀"]
        dirname = std.get("目录") or store.dir_name(std["规范编号"])
        pdf_path = (pdf_root / ocr.PDF_FILES[doc_id]) if (pdf_accessible and doc_id in ocr.PDF_FILES) else None
        ref_pdf, pdf_doc = _ref_pdf_info(pdf_path)

        rec_entries = []
        for rec in by_doc.get(doc_id, []):
            text = rec["原文文字"]
            cid = rec["条文号"]
            fp, n_chars = fingerprint(text, cid)
            entry = {
                "骨架": _record_skeleton(rec),
                "分段数": _part_count(rec.get("分段", "1/1")),
                "正文指纹": fp,
                "归一化字数": n_chars,
                "数值与用词序列": tokens(text, cid),
            }
            if rec.get("资料类型") == "章节标题":
                entry["标题文字"] = text.strip()
            rec_entries.append(entry)
        add_merged_fingerprints(rec_entries, records)
        total_records += len(rec_entries)

        fig_manifest = figures.load_figures(std["规范编号"], lib=lib, dirname=dirname)
        page_cache: dict = {}
        shot_cache: dict[str, dict] = {}
        fig_out = OrderedDict()
        std_dir = store.std_path(std, lib=lib)
        for rid, ent in fig_manifest.items():
            if rid in records:
                ntt_plain = non_table_text(records[rid], include_notes=False)
                ntt_notes = non_table_text(records[rid], include_notes=True)
            else:
                ntt_plain = non_table_text({"原文文字": ent.get("非表格文字", ""), "条文号": "无"}, include_notes=False)
                ntt_notes = non_table_text({"原文文字": ent.get("非表格文字", ""), "条文号": "无"}, include_notes=True)
            ntt_fp, ntt_len = fingerprint(ntt_plain, "无")
            ntt_notes_fp, ntt_notes_len = fingerprint(ntt_notes, "无")
            charts_out = []
            for ch in ent.get("图表", []):
                shots_out = []
                for s in ch.get("截图", []):
                    rel_path = s["路径"]
                    if rel_path not in shot_cache:
                        shot_cache[rel_path] = _locate_screenshot(
                            pdf_doc,
                            doc_id,
                            int(s["页"]),
                            std_dir / rel_path,
                            page_cache,
                            mae_threshold=mae_threshold,
                        )
                    loc = shot_cache[rel_path]
                    unique_shots[(doc_id, rel_path)] = not loc["需定位"]
                    shot_refs_total += 1
                    if not loc["需定位"]:
                        shot_refs_ok += 1
                    shots_out.append({
                        "路径": rel_path,
                        "页": s["页"],
                        "整页": s["整页"],
                        **loc,
                    })
                charts_out.append({
                    "编号": ch.get("编号", ""),
                    "名称": ch.get("名称", ""),
                    "类型": ch.get("类型", ""),
                    "所属条文": ch.get("所属条文", ""),
                    "列表头": list(ch.get("列表头") or []),
                    "行表头": list(ch.get("行表头") or []),
                    "截图": shots_out,
                })
            fig_out[rid] = {
                "记录ID": ent["记录ID"],
                "条文号": ent["条文号"],
                "资料类型": ent["资料类型"],
                "页码": ent["页码"],
                "需结合原页": ent["需结合原页"],
                "版面": ent["版面"],
                "非表格文字指纹": ntt_fp,
                "非表格文字归一化字数": ntt_len,
                "非表格文字序列": tokens(ntt_plain, "无"),
                "含表注非表格文字指纹": ntt_notes_fp,
                "含表注非表格文字归一化字数": ntt_notes_len,
                "含表注非表格文字序列": tokens(ntt_notes, "无"),
                "图表": charts_out,
            }

        if pdf_doc is not None:
            pdf_doc.close()

        recipe_obj = {
            "配方版本": RECIPE_VERSION,
            "规范信息": std,
            "参考PDF": ref_pdf,
            "记录": rec_entries,
            "图表": fig_out,
        }
        (recipe_dir / f"{dirname}.json").write_text(
            json.dumps(recipe_obj, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    _write_recipe_schema_doc(recipe_dir, mae_threshold=mae_threshold)
    unique_ok = sum(1 for ok in unique_shots.values() if ok)
    return {
        "规范数": len(catalog),
        "记录数": total_records,
        "唯一截图数": len(unique_shots),
        "唯一截图反求成功数": unique_ok,
        "截图引用总数": shot_refs_total,
        "截图引用反求成功数": shot_refs_ok,
        "误差阈值": mae_threshold,
        "参考PDF可读": pdf_accessible,
    }


def verify_library(lib_dir: Path | None = None, recipe_dir: Path | None = None) -> dict:
    """用配方对规范库做往返校验，返回四档计数（一致 / 数值一致 / 数值不一致 / 缺失）。"""
    lib = Path(lib_dir) if lib_dir else store.LIB
    rdir = Path(recipe_dir) if recipe_dir else (DEFAULT_OUT_DIR / "配方")
    catalog = store.load_catalog(lib)
    records = {}
    for std in catalog:
        if std.get("本地已生成") is False:
            continue
        txt_path = store.std_path(std, lib=lib) / "校对库.txt"
        if txt_path.exists():
            records.update(common.kb.build_source_records(txt_path.read_text(encoding="utf-8")))

    counts = {"一致": 0, "数值一致": 0, "数值不一致": 0, "缺失": 0}
    fig_counts = {"一致": 0, "数值一致": 0, "数值不一致": 0, "缺失": 0}
    per_std = {}

    for std in catalog:
        dirname = std.get("目录") or store.dir_name(std["规范编号"])
        recipe_path = rdir / f"{dirname}.json"
        if not recipe_path.exists():
            continue
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        sc = {"一致": 0, "数值一致": 0, "数值不一致": 0, "缺失": 0}
        for entry in recipe["记录"]:
            rid = entry["骨架"]["记录ID"]
            rec = records.get(rid)
            if rec is None:
                tier = "缺失"
            else:
                fp, _ = fingerprint(rec["原文文字"], rec["条文号"])
                if fp == entry["正文指纹"]:
                    tier = "一致"
                elif tokens(rec["原文文字"], rec["条文号"]) == entry["数值与用词序列"]:
                    tier = "数值一致"
                else:
                    tier = "数值不一致"
            sc[tier] += 1
            counts[tier] += 1
        per_std[std["记录ID前缀"]] = sc

        fig_manifest = figures.load_figures(std["规范编号"], lib=lib, dirname=dirname)
        rank = {"一致": 0, "数值一致": 1, "数值不一致": 2}
        for rid, fig_entry in recipe.get("图表", {}).items():
            actual = fig_manifest.get(rid)
            if actual is None:
                fig_counts["缺失"] += 1
            else:
                if (
                    std.get("生成方式") != "本地生成"
                    and rid in records
                    and "（见附图）" not in records[rid]["原文文字"]
                ):
                    ntt_plain = non_table_text(records[rid], include_notes=False)
                    if fingerprint(ntt_plain, "无")[0] == fig_entry["非表格文字指纹"]:
                        t_plain = "一致"
                    elif tokens(ntt_plain, "无") == fig_entry["非表格文字序列"]:
                        t_plain = "数值一致"
                    else:
                        t_plain = "数值不一致"
                    if "含表注非表格文字指纹" in fig_entry:
                        ntt_notes = non_table_text(records[rid], include_notes=True)
                        if fingerprint(ntt_notes, "无")[0] == fig_entry["含表注非表格文字指纹"]:
                            t_notes = "一致"
                        elif tokens(ntt_notes, "无") == fig_entry["含表注非表格文字序列"]:
                            t_notes = "数值一致"
                        else:
                            t_notes = "数值不一致"
                        tier = t_plain if rank[t_plain] >= rank[t_notes] else t_notes
                    else:
                        tier = t_plain
                else:
                    ntt = actual.get("非表格文字", "")
                    tier, _, _ = grade_figure(ntt, "无", fig_entry)
                fig_counts[tier] += 1

    return {
        "四档计数": counts,
        "总条数": sum(counts.values()),
        "各规范": per_std,
        "图表非表格文字四档计数": fig_counts,
    }


def _is_example_record(rec: dict) -> bool:
    """判断 D13 记录是否属于第 1–3 章（规范条文号首段为 1/2/3，或章节标题编号首段为 1/2/3）。"""
    rtype = rec.get("资料类型")
    if rtype == "规范条文":
        return rec.get("条文号", "").split(".")[0] in EXAMPLE_CHAPTERS
    if rtype == "章节标题":
        first = rec.get("原文文字", "").strip().splitlines()[0].strip() if rec.get("原文文字") else ""
        m = _HEADING_CHAPTER_RE.match(first)
        return bool(m and m.group(1) in EXAMPLE_CHAPTERS)
    return False


def export_example(lib_dir: Path | None = None, out_dir: Path | None = None) -> dict:
    """从内部规范库导出 D13 第 1–3 章示例库到 regulations/示例/规范库/（不生成 build/）。"""
    lib = Path(lib_dir) if lib_dir else store.LIB
    example_root = Path(out_dir) if out_dir else (DEFAULT_OUT_DIR / "示例")
    out_lib = example_root / "规范库"
    d13_dir = out_lib / "GB50016-2014"
    fig_out_dir = d13_dir / "图表"
    if fig_out_dir.exists():
        shutil.rmtree(fig_out_dir)
    fig_out_dir.mkdir(parents=True, exist_ok=True)

    _copy_verified(lib / "替代对照表.json", out_lib / "替代对照表.json")

    src_d13 = lib / "GB50016-2014"
    d13_records = common.kb.build_source_records((src_d13 / "校对库.txt").read_text(encoding="utf-8"))
    selected = OrderedDict((rid, rec) for rid, rec in d13_records.items() if _is_example_record(rec))
    (d13_dir / "校对库.txt").write_text(store.merged_text(selected), encoding="utf-8")

    src_fig_manifest = json.loads((src_d13 / "图表" / "图表清单.json").read_text(encoding="utf-8"))
    selected_figs = OrderedDict((rid, ent) for rid, ent in src_fig_manifest.items() if rid in selected)
    (fig_out_dir / "图表清单.json").write_text(
        json.dumps(selected_figs, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    copied_pngs = set()
    for ent in selected_figs.values():
        for ch in ent.get("图表", []):
            for s in ch.get("截图", []):
                rel = s["路径"]
                if rel not in copied_pngs:
                    _copy_verified(src_d13 / rel, d13_dir / rel)
                    copied_pngs.add(rel)

    catalog = store.load_catalog(lib)
    example_catalog = []
    for item in catalog:
        item_copy = json.loads(json.dumps(item, ensure_ascii=False))
        if item_copy["记录ID前缀"] == "D13":
            item_copy["生成方式"] = "示例"
            item_copy["记录数"] = len(selected)
        else:
            item_copy["本地已生成"] = False
        example_catalog.append(item_copy)
    (out_lib / "规范清单.json").write_text(
        json.dumps(example_catalog, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    clauses = [r for r in selected.values() if r["资料类型"] == "规范条文"]
    headings = [r for r in selected.values() if r["资料类型"] == "章节标题"]
    fig_clauses = [r for r in clauses if r.get("附图", "无") != "无"]
    abolished_clauses = [r for r in clauses if "已废止" in r.get("强制性标注", "")]
    return {
        "总记录数": len(selected),
        "规范条文数": len(clauses),
        "章节标题数": len(headings),
        "附图条文数": len(fig_clauses),
        "强制性已废止条文数": len(abolished_clauses),
        "截图数": len(copied_pngs),
    }


def write_readme(
    lib_dir: Path | None = None,
    out_dir: Path | None = None,
    example_stats: dict | None = None,
) -> Path:
    """生成面向下载用户的 regulations/README.md 草稿。"""
    lib = Path(lib_dir) if lib_dir else store.LIB
    out = Path(out_dir) if out_dir else DEFAULT_OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    catalog = store.load_catalog(lib)

    rows = []
    for std in catalog:
        edition = "、".join(std["版次年份"]) + "年版" if std.get("版次年份") else "现行对应版次"
        if std["记录ID前缀"] == "D10":
            note = "已整本废止（不参与问答检索，**可不准备**）"
        else:
            note = std["状态"]
        rows.append(
            f"| {std['记录ID前缀']} | 《{std['规范名称']}》 | {std['规范编号']} | {edition} | {note} |"
        )
    pdf_table = "\n".join(rows)

    ex_desc = (
        f"共 {example_stats['总记录数']} 条记录（{example_stats['规范条文数']} 条规范条文、"
        f"{example_stats['章节标题数']} 条章节标题），其中 {example_stats['附图条文数']} 条含图表/附图"
        f"（附 {example_stats['截图数']} 张截图）、{example_stats['强制性已废止条文数']} 条强制性已废止"
        if example_stats
        else "第 1–3 章规范条文与章节标题，含对应表格/附图截图"
    )

    content = f"""# 规范数据说明（公开仓库）

本目录不包含受版权保护的规范全文或全量表格截图，仅提供**规范清单**、**替代对照表**、13 本规范的**配方**，不提供示例库。

## 1. 需要准备的 13 本规范 PDF

本地生成完整规范库前，请自行准备以下规范的官方 PDF（共 {len(catalog)} 本；其中 **D10《老年人居住建筑设计规范》已整本废止，不参与问答检索，可不准备**；仅准备部分规范也可以正常使用，未提供的规范在精确查询时会提示缺本）：

| 编号前缀 | 规范名称 | 规范编号 | 版次 | 状态与说明 |
|---|---|---|---|---|
{pdf_table}

## 2. 什么是配方？为什么指纹不能还原原文？

- **配方（`配方/<目录>.json`）**：保存了每本规范的条文骨架（记录 ID、条文号、页码、强制性标注、替代条文、附图字段）、章节标题、表格名称与行列表头、参考 PDF 截图框坐标，以及每条正文的**正文指纹**与**数值与用词序列**，**不保存任何条文正文**。
- **指纹（SHA-256）**：对去除了条文号并归一化后的正文计算单向密码学哈希摘要。只要两个文本一字不差，指纹就完全相同；只要相差一个字或一个数字，指纹就会完全不同。SHA-256 是单向不可逆哈希，无法从指纹反推出原始条文文字。
- **数值与用词序列**：按顺序记录正文中出现的阿拉伯数字串（含 `≥ ≤ > < ±` 与 `% ‰`）、上标数字（如 `² ³ ⁴`，与普通数字分开比对）、中文数字与类别字（如甲/乙/丙/丁/戊、一/二/三）以及规范用词（必须/严禁/不应/不得/不宜/应/宜/可），用于发现 OCR 把关键数字或要求严格程度识别错的情况。下标与 LaTeX 命令按对应等价写法统一；上标不压成普通数字。

## 3. 四档校验结果的含义

由本地 PDF 生成规范库时，每条条文都会与配方逐条比对并标出校验档位：

| 档位 | 含义 | 运行时处理 |
|---|---|---|
| `一致` | 正文指纹与配方完全一致 | 与内部已校对版相同 |
| `数值一致` | 指纹不同，但数值与用词序列完全一致 | 正常入库；每条引用旁提示“本条文字由机器识别，未逐字校对” |
| `数值不一致` | 数值或规范用词与配方存在差异 | 不进问答检索；精确查询时提示对照原 PDF 第 N 页核对 |
| `缺失` | 本次 PDF 中未识别到该条文 | 不入库；精确查询时提示本地未识别到该条 |

## 4. 规范库准备

本仓库没有示例库，请用自己的规范 PDF 生成规范库；完整命令见根目录 README。
## 5. 生成命令

{GENERATION_GUIDE}
"""
    readme_path = out / "README.md"
    readme_path.write_text(content, encoding="utf-8")
    return readme_path


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="规范库配方导出、往返自检与示例库生成")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="导出 13 份配方、规范清单与替代对照表")
    p_exp.add_argument("--lib", type=Path, default=store.LIB)
    p_exp.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    p_exp.add_argument("--pdf-dir", type=Path, default=ocr.PDF_DIR)
    p_exp.add_argument("--mae-threshold", type=float, default=DEFAULT_MAE_THRESHOLD)

    p_ver = sub.add_parser("verify", help="用配方对规范库做往返自检")
    p_ver.add_argument("--lib", type=Path, default=store.LIB)
    p_ver.add_argument("--recipes", type=Path, default=DEFAULT_OUT_DIR / "配方")

    p_ex = sub.add_parser("example", help="导出 D13 第 1–3 章示例库")
    p_ex.add_argument("--lib", type=Path, default=store.LIB)
    p_ex.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR / "示例")

    p_rd = sub.add_parser("readme", help="生成 regulations/README.md 草稿")
    p_rd.add_argument("--lib", type=Path, default=store.LIB)
    p_rd.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)

    p_all = sub.add_parser("all", help="依次执行 export、example、readme 与 verify")
    p_all.add_argument("--lib", type=Path, default=store.LIB)
    p_all.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    p_all.add_argument("--pdf-dir", type=Path, default=ocr.PDF_DIR)
    p_all.add_argument("--mae-threshold", type=float, default=DEFAULT_MAE_THRESHOLD)

    args = parser.parse_args(argv)
    if args.cmd == "export":
        res = export_recipes(args.lib, args.out, pdf_dir=args.pdf_dir, mae_threshold=args.mae_threshold)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "verify":
        res = verify_library(args.lib, args.recipes)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "example":
        res = export_example(args.lib, args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "readme":
        path = write_readme(args.lib, args.out)
        print(str(path))
    elif args.cmd == "all":
        exp = export_recipes(args.lib, args.out, pdf_dir=args.pdf_dir, mae_threshold=args.mae_threshold)
        ex = export_example(args.lib, args.out / "示例")
        write_readme(args.lib, args.out, example_stats=ex)
        ver = verify_library(args.lib, args.out / "配方")
        print(json.dumps({"export": exp, "example": ex, "verify": ver}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
