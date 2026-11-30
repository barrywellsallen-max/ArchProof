# -*- coding: utf-8 -*-
"""视觉 OCR：PyMuPDF 渲染 PDF 页 → 智谱视觉模型（默认）或百炼视觉模型识别。

- 提供方配置 PERSONAL_OCR_PROVIDER：qwen（百炼 DashScope 原生多模态接口）/ glm（默认，上线值，智谱开放平台接口）；
  读取顺序：非空环境变量 > config.load_env() > 默认 glm；非法取值报错。
- 维护者原始 PDF 目录由环境变量 V2_PDF_DIR 指定；未设置时访问 PDF 会给出中文报错。
- 缓存：百炼结果缓存在 retrieval_migration/v2/ocr_cache/（按 模型/文件/页 存放）；
  智谱结果缓存在不入库的 agent_data/ocr_cache_glm/（可用环境变量 PERSONAL_OCR_GLM_CACHE_DIR 覆盖），绝不写入 retrieval_migration/。
- 调用计数写入对应缓存目录下的 usage.jsonl，供报告统计调用次数与 token 用量。API Key 只从 .env / 环境变量读取，不打印。
"""
import base64
import hashlib
import json
import os
import time
from pathlib import Path

import pymupdf
import requests

from retrieval import config

class _MissingPdfDir(type(Path())):
    def __fspath__(self):
        raise RuntimeError("请先设置环境变量 V2_PDF_DIR，指向原始规范 PDF 所在目录")


PDF_DIR = Path(os.environ["V2_PDF_DIR"]) if os.environ.get("V2_PDF_DIR", "").strip() else _MissingPdfDir("未设置PDF目录")
V2_DIR = config.MIGRATION_DIR / "v2"
CACHE_DIR = V2_DIR / "ocr_cache"
GLM_CACHE_DIR = config.ROOT / "agent_data" / "ocr_cache_glm"
GLM_CACHE_ENV = "PERSONAL_OCR_GLM_CACHE_DIR"
URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"

PROVIDER_CHOICES = ("qwen", "glm")
DEFAULT_PROVIDER = "glm"
GLM_OCR_MODEL = "glm-ocr"
GLM_VISION_MODEL = "glm-5.3-flash"
_provider_override = None


def _read_provider():
    env_val = os.environ.get("PERSONAL_OCR_PROVIDER", "").strip()
    raw = env_val or (config.load_env().get("PERSONAL_OCR_PROVIDER") or "").strip() or DEFAULT_PROVIDER
    value = str(raw).strip().lower()
    if value not in PROVIDER_CHOICES:
        raise ValueError(f"PERSONAL_OCR_PROVIDER 只能是 {' 或 '.join(PROVIDER_CHOICES)}，当前为 {value!r}")
    return value


def get_provider():
    """读取 PERSONAL_OCR_PROVIDER：set_provider 覆盖 > 非空环境变量 > config.load_env() > 默认 'glm'；非法值报错。"""
    if _provider_override is not None:
        value = str(_provider_override).strip().lower()
        if value not in PROVIDER_CHOICES:
            raise ValueError(f"PERSONAL_OCR_PROVIDER 只能是 {' 或 '.join(PROVIDER_CHOICES)}，当前为 {value!r}")
        return value
    return _read_provider()


def set_provider(provider=None):
    """运行时切换提供方（测试与对比脚本用；None 恢复按环境变量 / load_env 读取）。"""
    global _provider_override, PERSONAL_OCR_PROVIDER
    if provider is not None:
        value = str(provider).strip().lower()
        if value not in PROVIDER_CHOICES:
            raise ValueError(f"PERSONAL_OCR_PROVIDER 只能是 {' 或 '.join(PROVIDER_CHOICES)}，当前为 {value!r}")
        _provider_override = value
        PERSONAL_OCR_PROVIDER = value
    else:
        _provider_override = None
        PERSONAL_OCR_PROVIDER = _read_provider()
    return PERSONAL_OCR_PROVIDER


PERSONAL_OCR_PROVIDER = _read_provider()


def glm_cache_dir():
    """智谱 OCR 缓存根目录（不入库，默认 agent_data/ocr_cache_glm/，可用环境变量 PERSONAL_OCR_GLM_CACHE_DIR 覆盖）。"""
    raw = (os.environ.get(GLM_CACHE_ENV, "").strip()
           or os.environ.get("GLM_OCR_CACHE_DIR", "").strip()
           or (config.load_env().get(GLM_CACHE_ENV) or "").strip()
           or (config.load_env().get("GLM_OCR_CACHE_DIR") or "").strip())
    path = Path(raw).expanduser() if raw else GLM_CACHE_DIR
    if not path.is_absolute():
        path = config.ROOT / path
    resolved = path.resolve()
    mig = config.MIGRATION_DIR.resolve()
    if resolved == mig or mig in resolved.parents:
        raise ValueError(f"智谱 OCR 缓存目录不得位于 retrieval_migration/ 下：{path}")
    return path


def cache_dir_for(model=None, provider=None):
    """按提供方与模型名返回缓存根目录：百炼用 CACHE_DIR，智谱用不入库的 glm_cache_dir()。"""
    if provider is None:
        m = (model or "").strip().lower()
        if m.startswith("glm"):
            provider = "glm"
        elif m.startswith("qwen"):
            provider = "qwen"
        else:
            provider = get_provider()
    return glm_cache_dir() if provider == "glm" else CACHE_DIR

# 文档编号 → PDF 文件名
PDF_FILES = {
    "D01": "城乡历史文化保护利用项目规范.pdf",
    "D02": "宿舍、旅馆建筑项目规范.pdf",
    "D03": "建筑防火通用规范.pdf",
    "D04": "数据中心设计规范.pdf",
    "D05": "无障碍设计规范GB 50763-2012.pdf",
    "D06": "既有建筑鉴定与加固通用规范.pdf",
    "D07": "民用建筑设计统一标准.pdf",
    "D08": "民用建筑通用规范.pdf",
    "D09": "汽车库、修车库、停车场设计防火规范.pdf",
    "D10": "老年人居住建筑设计规范（已废止）.pdf",
    "D11": "住宅项目规范GB55038-2025.pdf",
    "D12": "住宅设计规范GB50096-2011.pdf",
    "D13": "2018年版《建筑设计防火规范》GB50016（附条文说明，在线图示）+.pdf",
}

PROMPT_OCR = ("请逐字识别图片中的全部文字，按原文的阅读顺序与换行输出纯文本。"
              "不要翻译、不要解释、不要补全、不要纠正原文。表格按行输出，单元格之间用 | 分隔。"
              "上标写成 ^ 后接上标内容（例如 m^2），下标照常输出。"
              "页面上斜向半透明的水印文字（如\"建标库浏览专用\"）不要输出。")

_session = requests.Session()


def render_png(doc_id, page_no, zoom=None, clip=None):
    """page_no 从 1 开始。默认渲染到长边约 2000 像素。"""
    doc = pymupdf.open(PDF_DIR / PDF_FILES[doc_id])
    page = doc[page_no - 1]
    if zoom is None:
        zoom = 2000 / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
    return pix.tobytes("png")


def _call_glm(model, png, prompt, retries=5):
    """智谱视觉调用：
    - glm-ocr：走文档解析接口 POST {GLM_BASE_URL}/layout_parsing，请求 {"model": "glm-ocr", "file": data_uri}，取 md_results；
    - 通用视觉模型（glm-5.3-flash、glm-4.6v 等）：走 POST {GLM_BASE_URL}/chat/completions，messages 传 image_url + text；
      glm-5.3* 强制思考不能关闭，传 thinking.type=enabled + reasoning_effort=low；其余 GLM 模型传 thinking.type=disabled。
    """
    creds = config.credentials("GLM_API_KEY", "GLM_BASE_URL")
    key = creds["GLM_API_KEY"]
    if not key:
        raise RuntimeError(".env 中缺少 GLM_API_KEY")
    base = (creds["GLM_BASE_URL"] or config.GLM_DEFAULT_URL).rstrip("/")
    data_uri = "data:image/png;base64," + base64.b64encode(png).decode()
    m_low = model.strip().lower()
    is_layout_ocr = m_low == "glm-ocr"
    if is_layout_ocr:
        url = f"{base}/layout_parsing"
        body = {"model": model, "file": data_uri}
    else:
        url = f"{base}/chat/completions"
        body = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": data_uri}},
                {"type": "text", "text": prompt},
            ]}],
            "temperature": 0,
        }
        if m_low.startswith("glm-5.3"):
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = "low"
        else:
            body["thinking"] = {"type": "disabled"}
    last = None
    for attempt in range(retries):
        try:
            r = _session.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              json=body, timeout=180)
            if r.status_code == 200:
                d = r.json()
                if is_layout_ocr and "md_results" in d:
                    text = d.get("md_results") or ""
                elif is_layout_ocr and "layout_details" in d and "choices" not in d:
                    text = "\n".join(
                        it.get("content", "")
                        for pg in (d.get("layout_details") or [])
                        for it in (pg if isinstance(pg, list) else [pg])
                        if isinstance(it, dict) and it.get("content")
                    )
                else:
                    content = d["choices"][0]["message"].get("content") or ""
                    text = "".join(c.get("text", "") for c in content) if isinstance(content, list) else content
                return text, d.get("usage", {})
            last = config.safe_error(f"HTTP {r.status_code}: {r.text[:300]}")
            if r.status_code < 500 and r.status_code != 429:
                break
        except requests.RequestException as e:
            last = config.safe_error(f"{type(e).__name__}: {e}")
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"OCR 调用失败（{model}）：{last}")


def _call(model, png, prompt, retries=5, provider=None):
    prov = provider if provider is not None else get_provider()
    if prov not in PROVIDER_CHOICES:
        raise ValueError(f"PERSONAL_OCR_PROVIDER 只能是 {' 或 '.join(PROVIDER_CHOICES)}，当前为 {prov!r}")
    if prov == "glm":
        return _call_glm(model, png, prompt, retries=retries)
    key = config.secret("QWEN_API_KEY")
    body = {"model": model,
            "input": {"messages": [{"role": "user", "content": [
                {"image": "data:image/png;base64," + base64.b64encode(png).decode()},
                {"text": prompt}]}]},
            "parameters": {"temperature": 0}}
    if "ocr" in model:
        body["parameters"].update({"max_tokens": 8192})
    last = None
    for attempt in range(retries):
        try:
            r = _session.post(URL, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              json=body, timeout=180)
            if r.status_code == 200:
                d = r.json()
                content = d["output"]["choices"][0]["message"]["content"]
                text = "".join(c.get("text", "") for c in content) if isinstance(content, list) else content
                return text, d.get("usage", {})
            last = config.safe_error(f"HTTP {r.status_code}: {r.text[:300]}")
            if r.status_code < 500 and r.status_code != 429:
                break
        except requests.RequestException as e:  # 跨境网络错误：重试，不计入结果
            last = config.safe_error(f"{type(e).__name__}: {e}")
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"OCR 调用失败（{model}）：{last}")


def ocr_page(doc_id, page_no, model, prompt=PROMPT_OCR, provider=None):
    m_low = (model or "").strip().lower()
    prov = provider or ("glm" if m_low.startswith("glm") else ("qwen" if m_low.startswith("qwen") else get_provider()))
    base_dir = cache_dir_for(model, provider=prov)
    key = hashlib.md5(prompt.encode()).hexdigest()[:6]
    path = base_dir / model / doc_id / f"p{page_no:03d}_{key}.txt"
    if path.exists():
        return path.read_text(encoding="utf-8")
    text, usage = _call(model, render_png(doc_id, page_no), prompt, provider=prov)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    with open(base_dir / "usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"model": model, "doc": doc_id, "page": page_no, "usage": usage,
                            "time": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
    return text
