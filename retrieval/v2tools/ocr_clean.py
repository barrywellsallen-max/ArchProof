# -*- coding: utf-8 -*-
"""把视觉模型输出整理为纯文本：去 HTML 标签、LaTeX 转普通字符、去水印残字、有序列表补回款号。"""
import html
import re

LATEX = [(r"\\mathrm\{~?([^{}]*)\}", r"\1"), (r"\\text\{([^{}]*)\}", r"\1"), (r"\\mathbf\{([^{}]*)\}", r"\1"),
         (r"\\operatorname\{([^{}]*)\}", r"\1"),
         (r"\^\{\\circ\}\s*\\?C", "℃"), (r"\^\{\\circ\}", "°"), (r"\\circ", "°"),
         (r"\^\{?2\}?", "²"), (r"\^\{?3\}?", "³"), (r"_\{([^{}]*)\}", r"\1"),
         (r"\\leqslant|\\leq|\\le\b", "≤"), (r"\\geqslant|\\geq|\\ge\b", "≥"), (r"\\times", "×"),
         (r"\\pm", "±"), (r"\\%", "%"), (r"\\sim", "～"), (r"\\cdot", "·"), (r"\\varphi|\\phi", "φ"),
         (r"\\Phi", "Φ"), (r"\\alpha", "α"), (r"\\beta", "β"), (r"\\gamma", "γ"), (r"\\lambda", "λ"),
         (r"\\mu", "μ"), (r"\\eta", "η"), (r"\\Delta", "Δ"), (r"\\left|\\right", ""),
         (r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2"), (r"\\sqrt\{([^{}]*)\}", r"√\1"),
         (r"\\,|\\;|\\!|\\quad|~", "")]
WATERMARK = ["住房城乡建设部信息公开", "住房和城乡建设部信息公开", "建标库浏览专用", "浏览专用", "建标库"]


def _latex(m):
    s = m.group(1)
    for _ in range(3):
        for pat, rep in LATEX:
            s = re.sub(pat, rep, s)
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    return re.sub(r"\s+", "", s)


def clean(text):
    t = re.sub(r"^```\w*\s*|\s*```\s*$", "", text.strip())
    t = re.sub(r"<style.*?</style>", "", t, flags=re.S)
    t = re.sub(r"(?m)^\s*[\w.#\-]+\s*\{[^{}]*\}\s*$", "", t)                 # 游离的 CSS 规则
    t = re.sub(r"(?m)^\d+,\d+,\d+,\d+,-?\d+,", "", t)                         # 偶发的"坐标,文字"行格式
    t = re.sub(r"(?m)^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$", "", t)  # Markdown 表格分隔行
    t = re.sub(r"\$\$?(.+?)\$\$?", _latex, t, flags=re.S)
    t = re.sub(r"\^\{?([23])\}?", lambda m: {"2": "²", "3": "³"}[m.group(1)], t)

    def ol(m):  # 有序列表补回款号
        s = re.search(r'start="(\d+)"', m.group(1))
        start = int(s.group(1)) if s else 1
        items = re.findall(r"<li[^>]*>(.*?)</li>", m.group(2), flags=re.S)
        return "\n" + "\n".join(f"{start + i} {x}" for i, x in enumerate(items)) + "\n"
    t = re.sub(r"<ol([^>]*)>(.*?)</ol>", ol, t, flags=re.S)
    t = re.sub(r"</t[dh]>\s*<t[dh][^>]*>", " | ", t)
    t = re.sub(r"</(p|h\d|li|tr|div|table)>|<br\s*/?>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    for w in WATERMARK:
        t = t.replace(w, "")
    t = re.sub(r"(?m)^[\s·\-—]*\d{1,3}[\s·\-—]*$", "", t)  # 单独成行的页码
    t = re.sub(r"[ \t]+\n", "\n", t)
    return re.sub(r"\n{2,}", "\n", t).strip()
