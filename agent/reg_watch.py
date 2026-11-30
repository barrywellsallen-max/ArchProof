# -*- coding: utf-8 -*-
"""规范时效监测（阶段 6）：定期抓住建部国家标准公告、确定性识别编号与变化类型、与现库规范清单比对。

设计原则（docs/阶段6方案_规范时效监测.md）：
- 绝不自动修改规范库、规范清单与检索索引；只提醒、待确认与离线写入后标记“已写入”；
- 抓取、解析、识别、比对全部使用确定性代码，不调用大模型；
- 没有处于 checking 的公告时，/api/standards 与回答渲染（正文、结构化字段、写库）保持逐字节不变；
- 网页抓取与 HTML 解析封装在独立层（parse_list_page / parse_detail_page），方便核对官网后单独调整。
"""
import json
import os
import re
import sys
import threading
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

from retrieval import config
from retrieval.library import code_key, get_library, half

from . import mode, store

# 住建部"政务公开 → 标准公告"栏目入口与列表接口兜底常量（2026-11-26 核对，见 docs/阶段6方案_规范时效监测.md 第 3.3 节）
DEFAULT_SOURCE_URL = "https://www.mohurd.gov.cn/gongkai/fdzdgknr/bzgg/index.html"
FALLBACK_CHECKED_DATE = "2026-11-26"
FALLBACK_API_PATH = "/api-gateway/jpaas-publish-server/front/page/build/unit"
FALLBACK_API_PARAMS = {
    "parseType": "bulidstatic",
    "webId": "86ca573ec4df405db627fdc2493677f3",
    "tplSetId": "fc259c381af3496d85e61997ea7771cb",
    "pageType": "column",
    "tagId": "栏目-list",
    "editType": "null",
    "pageId": "Y53uSscFTKvrbHxaF9Cvp",
}
PAGE_SIZE = "20"
USER_AGENT = "jianzhu-agent-reg-watch/1.0"
MIN_INTERVAL_S = 2.0
MANUAL_COOLDOWN_S = 3600
LOCAL_INIT_DELAY_S = 120
SCHEDULER_POLL_S = 1800
FAILURE_RETRY_COOLDOWN_S = 3600

CHANGE_TYPES = ("新版", "局部修订", "废止", "无关", "待人工判断")
STATUSES = ("pending", "ignored", "checking", "written", "unrelated")

_DASHES_RE = re.compile(r"[-\u2010-\u2015\u2212\uff0d]+")
_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"((?:GB|JGJ|CJJ|JG|CJ|CECS)(?:\s*/\s*[TZ])?)"
    r"\s*"
    r"([0-9]{1,6}(?:\.[0-9]+)?)"
    r"(?:\s*-\s*((?:19|20)[0-9]{2})(?!\d))?"
    r"(?:\s*[（(]\s*((?:19|20)[0-9]{2})\s*年\s*版\s*[)）])?",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"((?:19|20)\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})日?")

_run_lock = threading.Lock()
_req_lock = threading.Lock()
_last_req_at = 0.0
_scheduler_lock = threading.Lock()
_scheduler_started = False


class ParseError(Exception):
    """网页结构变化或缺少关键字段时抛出，对应 error_kind='parse'。"""


class ReplayMissingDetail(Exception):
    """离线回放模式：列表里的某条详情页未包含在本地样本目录中时跳过该条。"""


class NoticeError(Exception):
    """公告状态流转或权限检查错误，映射为对应 HTTP 状态码与错误码。"""

    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


# ---------------------------------------------------------------- 配置读取
def _env_val(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    if v is not None and v.strip() != "":
        return v.strip()
    fv = config.file_env().get(name)
    if fv is not None and fv.strip() != "":
        return fv.strip()
    return default


def _env_bool(name: str, default: bool = True) -> bool:
    v = _env_val(name, "")
    if not v:
        return default
    return v.lower() in ("1", "true", "yes", "on", "是")


def _env_int(name: str, default: int, min_val: int = 1) -> int:
    try:
        return max(min_val, int(_env_val(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, min_val: float = 0.0) -> float:
    try:
        return max(min_val, float(_env_val(name, str(default))))
    except (TypeError, ValueError):
        return default


def is_enabled() -> bool:
    """后台自动监测开关；单元测试（tests/unit/__init__.py）与 eval 脚本默认关闭。"""
    explicit = os.environ.get("REG_WATCH_ENABLED")
    if explicit is not None and explicit.strip() != "":
        return explicit.strip().lower() in ("1", "true", "yes", "on", "是")
    prog = (sys.argv[0] or "").replace("\\", "/")
    if "/eval/" in prog or prog.startswith("eval/"):
        return False
    return _env_bool("REG_WATCH_ENABLED", True)


def source_url() -> str:
    return _env_val("REG_WATCH_SOURCE_URL", DEFAULT_SOURCE_URL)


def interval_days() -> int:
    return _env_int("REG_WATCH_INTERVAL_DAYS", 7, min_val=1)


def max_pages() -> int:
    return _env_int("REG_WATCH_PAGES", 2, min_val=1)


def request_interval_s() -> float:
    return _env_float("REG_WATCH_MIN_INTERVAL_S", MIN_INTERVAL_S, min_val=MIN_INTERVAL_S)


def request_timeout_s() -> int:
    return _env_int("REG_WATCH_TIMEOUT_S", 20, min_val=5)


def local_init_delay_s() -> float:
    return _env_float("REG_WATCH_LOCAL_INIT_DELAY_S", float(LOCAL_INIT_DELAY_S), min_val=0.0)


# ---------------------------------------------------------------- 独立 HTML 解析层
def _clean_text(s: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", (s or "")).strip()


def _norm_date(s: str) -> str:
    m = _DATE_RE.search(s or "")
    if not m:
        return ""
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def _attr_dict(attrs) -> dict[str, str]:
    return {k.lower(): (v or "") for k, v in attrs if k}


def _parse_query_data(raw: str) -> dict[str, str]:
    """安全解析 unitbuild.js 的 queryData 属性（支持单引号或双引号字典写法，不使用 eval）。"""
    s = (raw or "").strip()
    if not s or not (s.startswith("{") and s.endswith("}")):
        return {}
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return {str(k): ("" if v is None else str(v)) for k, v in obj.items()}
    except ValueError:
        pass
    inner = s[1:-1]
    out: dict[str, str] = {}
    i, n = 0, len(inner)

    def _skip_ws(idx: int) -> int:
        while idx < n and inner[idx].isspace():
            idx += 1
        return idx

    def _read_token(idx: int) -> tuple[str | None, int]:
        idx = _skip_ws(idx)
        if idx >= n:
            return None, idx
        ch = inner[idx]
        if ch in ("'", '"'):
            quote = ch
            idx += 1
            buf: list[str] = []
            while idx < n:
                c = inner[idx]
                if c == "\\" and idx + 1 < n:
                    nxt = inner[idx + 1]
                    esc = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}.get(nxt, nxt)
                    buf.append(esc)
                    idx += 2
                    continue
                if c == quote:
                    return "".join(buf), idx + 1
                buf.append(c)
                idx += 1
            return None, idx
        start = idx
        while idx < n and inner[idx] not in (",", ":", "}") and not inner[idx].isspace():
            idx += 1
        val = inner[start:idx]
        return (val if val else None), idx

    while i < n:
        i = _skip_ws(i)
        if i >= n:
            break
        key, i = _read_token(i)
        if key is None:
            return {}
        i = _skip_ws(i)
        if i >= n or inner[i] != ":":
            return {}
        val, i = _read_token(i + 1)
        if val is None:
            return {}
        out[str(key)] = str(val)
        i = _skip_ws(i)
        if i < n:
            if inner[i] != ",":
                return {}
            i += 1
    return out


class _UnitBuildParser(HTMLParser):
    """从栏目页 HTML 中查找 unitbuild.js 加载器脚本的 url 与 queryData。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.candidates: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "script":
            return
        ad = _attr_dict(attrs)
        src = ad.get("src", "").lower()
        api_url = ad.get("url", "").strip()
        qraw = ad.get("querydata", "").strip()
        if "unitbuild.js" in src and api_url and qraw:
            params = _parse_query_data(qraw)
            if params:
                self.candidates.append((api_url, params))


def extract_list_api(html: str, base_url: str = DEFAULT_SOURCE_URL) -> dict:
    """从标准公告栏目页提取列表接口地址与参数；未找到加载器时用 2026-11-26 实测常量兜底。"""
    if not html or not html.strip() or "<" not in html:
        raise ParseError("栏目页内容为空或不是有效 HTML")
    parser = _UnitBuildParser()
    parser.feed(html)
    parser.close()
    if parser.candidates:
        chosen = next(
            (c for c in parser.candidates if c[1].get("pageType") == "column" or c[1].get("tagId") == "栏目-list"),
            parser.candidates[0],
        )
        return {
            "api_url": urljoin(base_url, chosen[0]) if base_url else chosen[0],
            "params": chosen[1],
            "used_fallback": False,
        }
    return {
        "api_url": urljoin(base_url, FALLBACK_API_PATH) if base_url else FALLBACK_API_PATH,
        "params": dict(FALLBACK_API_PARAMS),
        "used_fallback": True,
    }


def build_list_api_url(api_url: str, params: dict[str, str], page_no: int = 1) -> str:
    """按 S3 构造列表接口 GET 地址：第 1 页不带 paramJson，第 n≥2 页带 paramJson={"pageNo":n,"pageSize":"20"}。"""
    sp = urlsplit(api_url)
    q = [(k, v) for k, v in parse_qsl(sp.query, keep_blank_values=True) if k != "paramJson"]
    seen = {k for k, _ in q}
    for k, v in (params or {}).items():
        if k not in seen:
            q.append((str(k), str(v)))
            seen.add(str(k))
    if int(page_no) >= 2:
        pj = json.dumps({"pageNo": int(page_no), "pageSize": PAGE_SIZE}, ensure_ascii=False, separators=(",", ":"))
        q.append(("paramJson", pj))
    return urlunsplit((sp.scheme, sp.netloc, sp.path, urlencode(q), sp.fragment))


class _ListHTMLParser(HTMLParser):
    """按 S4 解析 data.html 中的 li.date（a.fl 的 href 与 title，span.date-info）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.li_depth = 0
        self.cur_href = ""
        self.cur_title = ""
        self.cur_a_text: list[str] = []
        self.in_a = False
        self.cur_date_text: list[str] = []
        self.in_date = False
        self.items: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        ad = _attr_dict(attrs)
        cls_tokens = set(ad.get("class", "").lower().split())
        if t == "li":
            if self.li_depth > 0:
                self.li_depth += 1
            elif "date" in cls_tokens:
                self.li_depth = 1
                self.cur_href = ""
                self.cur_title = ""
                self.cur_a_text = []
                self.cur_date_text = []
                self.in_a = False
                self.in_date = False
            return
        if self.li_depth <= 0:
            return
        if t == "a" and ("fl" in cls_tokens or not self.cur_href):
            self.in_a = True
            self.cur_href = ad.get("href", "").strip()
            self.cur_title = ad.get("title", "").strip()
            self.cur_a_text = []
        elif t == "span" and "date-info" in cls_tokens:
            self.in_date = True
            self.cur_date_text = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "noscript") and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if t == "a" and self.in_a:
            self.in_a = False
        elif t == "span" and self.in_date:
            self.in_date = False
        elif t == "li" and self.li_depth > 0:
            self.li_depth -= 1
            if self.li_depth == 0:
                title = _clean_text(self.cur_title) or _clean_text("".join(self.cur_a_text))
                dt = _norm_date("".join(self.cur_date_text))
                if self.cur_href and title and dt:
                    self.items.append((self.cur_href, title, dt))

    def handle_data(self, data):
        if self.skip_depth or self.li_depth <= 0:
            return
        if self.in_a:
            self.cur_a_text.append(data)
        if self.in_date:
            self.cur_date_text.append(data)


class _DetailHTMLParser(HTMLParser):
    """兼容住建部两种详情页版式（信息公开文章页 / 2018 及更早普通文章页），严格按 S6/S7 解析。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.central_depth = 0
        self.in_meta_title = False
        self.in_meta_text = False
        self.meta_key = ""
        self.meta_buf: list[str] = []
        self.meta_map: dict[str, str] = {}

        self.in_h3_title = False
        self.h3_title_buf: list[str] = []

        self.in_doc_num = False
        self.doc_num_buf: list[str] = []

        self.info_depth = 0
        self.info_buf: list[str] = []

        self.content_depth = 0
        self.content_chunks: list[str] = []

        self.dl_depth = 0
        self.in_dl_a = False
        self.dl_href = ""
        self.dl_a_buf: list[str] = []
        self.attachments: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        ad = _attr_dict(attrs)
        cls_tokens = set(ad.get("class", "").lower().split())

        # div 嵌套深度跟踪
        if t == "div":
            if self.central_depth > 0:
                self.central_depth += 1
            elif "centralinfo-box" in cls_tokens:
                self.central_depth = 1

            if self.info_depth > 0:
                self.info_depth += 1
            elif "editorcontent-info" in cls_tokens:
                self.info_depth = 1

            if self.content_depth > 0:
                self.content_depth += 1
                self.content_chunks.append("\n")
            elif "editor-content" in cls_tokens:
                self.content_depth = 1

            if self.dl_depth > 0:
                self.dl_depth += 1
            elif "editorcontent-download" in cls_tokens:
                self.dl_depth = 1
            return

        if self.central_depth > 0:
            if t == "span" and "title" in cls_tokens:
                self.in_meta_title = True
                self.meta_buf = []
            elif t == "p" and "text" in cls_tokens:
                self.in_meta_text = True
                self.meta_buf = []

        if t == "h3" and "title-text" in cls_tokens:
            self.in_h3_title = True
            self.h3_title_buf = []
        elif t == "p" and "doc-num" in cls_tokens and self.content_depth == 0:
            self.in_doc_num = True
            self.doc_num_buf = []

        if self.content_depth > 0:
            if t in ("p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
                self.content_chunks.append("\n")

        if self.dl_depth > 0 and t == "a":
            self.in_dl_a = True
            self.dl_href = ad.get("href", "").strip()
            self.dl_a_buf = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "noscript") and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return

        if t == "div":
            if self.central_depth > 0:
                self.central_depth -= 1
            if self.info_depth > 0:
                self.info_depth -= 1
            if self.content_depth > 0:
                self.content_chunks.append("\n")
                self.content_depth -= 1
            if self.dl_depth > 0:
                self.dl_depth -= 1
            return

        if self.central_depth > 0:
            if t == "span" and self.in_meta_title:
                key = re.sub(r"[\s\u3000\u2002\u2003\xa0]+", "", "".join(self.meta_buf)).rstrip("：:")
                self.meta_key = key
                self.in_meta_title = False
                self.meta_buf = []
            elif t == "p" and self.in_meta_text:
                if self.meta_key:
                    self.meta_map[self.meta_key] = _clean_text("".join(self.meta_buf))
                self.in_meta_text = False
                self.meta_buf = []

        if t == "h3" and self.in_h3_title:
            self.in_h3_title = False
        elif t == "p" and self.in_doc_num:
            self.in_doc_num = False

        if self.content_depth > 0 and t in ("p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.content_chunks.append("\n")

        if self.dl_depth > 0 and t == "a" and self.in_dl_a:
            txt = _clean_text("".join(self.dl_a_buf))
            if self.dl_href:
                self.attachments.append((self.dl_href, txt))
            self.in_dl_a = False
            self.dl_href = ""
            self.dl_a_buf = []

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_meta_title or self.in_meta_text:
            self.meta_buf.append(data)
        if self.in_h3_title:
            self.h3_title_buf.append(data)
        if self.in_doc_num:
            self.doc_num_buf.append(data)
        if self.info_depth > 0:
            self.info_buf.append(data)
        if self.content_depth > 0:
            self.content_chunks.append(data)
        if self.in_dl_a:
            self.dl_a_buf.append(data)


def parse_list_html(html: str, base_url: str = DEFAULT_SOURCE_URL) -> dict:
    """解析列表接口 data.html 中的 li.date 条目，返回 {'items': [{title, published_date, url}], 'next_url': None}。"""
    if not html or not html.strip() or "<" not in html:
        raise ParseError("列表 HTML 内容为空或不是有效 HTML")
    parser = _ListHTMLParser()
    parser.feed(html)
    parser.close()

    items = []
    seen_urls = set()
    for href, title, dt in parser.items:
        if not href or href.startswith(("#", "javascript:")):
            continue
        full_url = urljoin(base_url, href) if base_url else href
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        items.append({"title": title, "published_date": dt, "url": full_url})

    if not items:
        raise ParseError("列表 HTML 中未解析到 li.date 公告条目，页面结构可能已变化")
    return {"items": items, "next_url": None}


def parse_list_api_response(raw_text: str, base_url: str = DEFAULT_SOURCE_URL) -> dict:
    """解析列表接口 JSON（须 success==true 且含 data.html，且 data.html 内至少一条 li.date）。"""
    try:
        payload = json.loads(raw_text or "")
    except ValueError as e:
        raise ParseError("列表接口返回不是有效 JSON，页面结构可能已变化") from e
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ParseError("列表接口返回 success 不为 true，页面结构可能已变化")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("html"), str) or not data["html"].strip():
        raise ParseError("列表接口缺少 data.html，页面结构可能已变化")
    return parse_list_html(data["html"], base_url=base_url)


def parse_list_page(raw_or_html: str, base_url: str = DEFAULT_SOURCE_URL) -> dict:
    """独立解析层（列表）：支持接口 JSON 或列表 HTML 片段。"""
    s = (raw_or_html or "").lstrip()
    if s.startswith("{"):
        return parse_list_api_response(raw_or_html, base_url=base_url)
    return parse_list_html(raw_or_html, base_url=base_url)


def parse_detail_page(html: str, url: str = "", *, list_title: str = "", list_date: str = "") -> dict:
    """独立解析层（详情页）：兼容信息公开页与普通文章页，返回 {'title', 'body', 'publisher', 'published_date', 'doc_num', 'attachments'}。"""
    if not html or not html.strip() or "<" not in html:
        raise ParseError("详情页内容为空或不是有效 HTML")
    parser = _DetailHTMLParser()
    parser.feed(html)
    parser.close()

    # S6：标题以列表 title 为准，没有时取 h3.title-text 去掉 <br> 并压缩空白；不用 meta ArticleTitle
    h3_title = re.sub(r"[\s\u3000\xa0]+", " ", "".join(parser.h3_title_buf)).strip()
    title = _clean_text(list_title) or h3_title

    # S6：正文取 div.editor-content 的文字
    raw_body = "".join(parser.content_chunks)
    lines = [re.sub(r"[ \t\r\f\v\u3000\xa0]+", " ", ln).strip() for ln in raw_body.splitlines()]
    body = "\n".join(ln for ln in lines if ln)
    if not body:
        raise ParseError("未解析到公告正文（div.editor-content），详情页结构可能已变化")

    # S6：发布日期取 div.editorContent-info 里"发布时间：…"的日期，没有时取列表日期；不用 meta PubDate
    info_blob = _clean_text("".join(parser.info_buf))
    m_pub = re.search(r"发布时间[：:\s]*([^\n]{6,24})", info_blob)
    published_date = _norm_date(m_pub.group(1)) if m_pub else ""
    if not published_date:
        published_date = _norm_date(list_date)

    # S6：发布单位取元数据"发文单位"，没有时写"住房和城乡建设部"
    publisher = _clean_text(parser.meta_map.get("发文单位", "")) or "住房和城乡建设部"
    doc_num = _clean_text(parser.meta_map.get("文号", "")) or _clean_text("".join(parser.doc_num_buf))

    # S7：附件取 div.editorContent-download a；名称取链接文字，没有时取 fileName 参数；地址补全为绝对地址；不请求
    attachments = []
    seen_att = set()
    for href, text in parser.attachments:
        if not href or href.startswith(("#", "javascript:")):
            continue
        full = urljoin(url, href) if url else href
        if full in seen_att:
            continue
        seen_att.add(full)
        name = _clean_text(text)
        if not name:
            qs = parse_qs(urlsplit(full).query)
            name = (qs.get("fileName") or [""])[0].strip() or "附件"
        attachments.append({"name": name, "url": full})

    return {
        "title": title,
        "body": body,
        "publisher": publisher,
        "published_date": published_date,
        "doc_num": doc_num,
        "attachments": attachments,
    }


# ---------------------------------------------------------------- 编号识别、变化类型与清单比对
def _normalize_for_code(text: str) -> str:
    return _DASHES_RE.sub("-", half(text or ""))


def _base_code_num(code: str) -> str:
    """比对编号用：GB 与 GB/T、JGJ 与 JGJ/T、CJJ 与 CJJ/T 视为同一编号（S8）。"""
    num = code_key(code)[0]
    return re.sub(r"/T(?=[0-9])", "", num)


def _clip_snippet(norm: str, start_idx: int, end_idx: int, limit: int = 60) -> str:
    """截取 ≤ 60 字的命中原文片段。"""
    if end_idx - start_idx >= limit:
        s = re.sub(r"\s+", " ", norm[start_idx:end_idx]).strip()
        return (s[: limit - 1] + "…") if len(s) > limit else s
    pad = (limit - (end_idx - start_idx)) // 2
    s0 = max(0, start_idx - pad)
    e0 = min(len(norm), s0 + limit)
    s0 = max(0, e0 - limit)
    s = re.sub(r"\s+", " ", norm[s0:e0]).strip()
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s


def extract_codes(text: str, location: str = "正文") -> list[dict]:
    """从文本中确定性识别规范编号与年份（兼容全角、无空格/中间空格、多种连字符、版次后缀；不误认 5.1.3A 一类条款号）。"""
    norm = _normalize_for_code(text)
    hits = []
    for m in _CODE_RE.finditer(norm):
        prefix = re.sub(r"\s+", "", m.group(1)).upper()
        number = m.group(2)
        year = m.group(3) or ""
        edition = m.group(4) or ""
        canonical = f"{prefix} {number}" + (f"-{year}" if year else "") + (f"（{edition}年版）" if edition else "")
        num, std_year = code_key(canonical)
        base_num = _base_code_num(canonical)
        snippet = _clip_snippet(norm, m.start(), m.end(), limit=60)
        sent_start = max(0, norm.rfind("\n", 0, m.start()) + 1, norm.rfind("。", 0, m.start()) + 1)
        sent_end_nl = norm.find("\n", m.end())
        sent_end_dot = norm.find("。", m.end())
        ends = [x for x in (sent_end_nl, sent_end_dot) if x != -1]
        sent_end = min(ends) if ends else len(norm)
        sentence = re.sub(r"\s+", " ", norm[sent_start:sent_end]).strip()
        hits.append({
            "raw": m.group(0).strip(),
            "code": canonical,
            "num": num,
            "base_num": base_num,
            "year": std_year,
            "edition": edition,
            "location": location,
            "snippet": snippet,
            "sentence": sentence,
        })
    return hits


def classify_change_type(title: str, body: str = "") -> str:
    """确定性判断公告变化类型：新版 / 局部修订 / 废止 / 无关 / 待人工判断（按 S9）。"""
    t = half(title or "")
    b = half(body or "")
    if "英文版" in t or "职业技能标准" in t:
        return "无关"
    if "局部修订" in t:
        return "局部修订"
    if "废止" in t:
        return "废止"
    if "关于发布国家标准" in t:
        return "新版"
    if t.strip():
        return "待人工判断"
    if "局部修订" in b:
        return "局部修订"
    has_publish = bool(re.search(r"(?:批准|现发布|现批准).{0,30}(?:为|作为)?国家标准", b))
    has_abolish = bool(re.search(r"(?:予以|决定|同时|自.{0,20}起)?废止", b))
    if has_abolish and not has_publish:
        return "废止"
    if has_publish:
        return "新版"
    return "待人工判断"


def _replaced_by_map(lib) -> dict[str, list[str]]:
    """从规范清单废止信息与替代对照表整理每本规范的替代规范编号。"""
    out: dict[str, list[str]] = {}
    for c in lib.catalog:
        num = _base_code_num(c["规范编号"])
        lst = out.setdefault(num, [])
        dep = c.get("废止信息") or {}
        by = (dep.get("被哪本规范废止") or "").strip()
        if by and by != "所附Word未注明" and by not in lst:
            lst.append(by)
    for (orig_num, _clause_id), entry in getattr(lib, "replacement", {}).items():
        base_orig = _base_code_num(orig_num)
        lst = out.setdefault(base_orig, [])
        basis = (entry.get("废止依据") or "").strip()
        if basis and basis not in lst:
            lst.append(basis)
        for rep in entry.get("对应条文") or []:
            rc = (rep.get("规范编号") or "").strip()
            if rc and rc not in lst:
                lst.append(rc)
    return out


def _evaluate_hit(hit: dict, std: dict, title: str, body: str, change_type: str) -> str | None:
    """按 S10 判断命中是否构成与本库有关的变化，返回关系（新版替代 / 局部修订 / 废止 / 部分废止 / 编号匹配）或 None（不算变化）。"""
    _, std_year = code_key(std["规范编号"])
    hit_year = hit.get("year") or ""
    body_h = _normalize_for_code(body or "")
    sentence = hit.get("sentence") or hit.get("snippet") or ""
    raw_esc = re.escape(_normalize_for_code(hit["raw"]))

    has_partial_ctx = bool(re.search(r"(?:相关|部分)?强制性条文(?:同时)?废止|废止[^。\n]{0,30}(?:强制性)?条文|部分[^。\n]{0,12}废止", body_h))
    hit_has_clauses = bool(re.search(rf"{raw_esc}\s*[)）]?\s*(?:第\s*\d|相关(?:强制性)?条文)", sentence))
    hit_is_abolished = bool(re.search(rf"废止[^，,。；\n]{{0,24}}{raw_esc}|{raw_esc}[)）]?[^，,。；\n]{{0,24}}(?:同时)?废止", sentence))

    if change_type == "废止":
        return "部分废止" if (has_partial_ctx and hit_has_clauses) else "废止"
    if change_type == "局部修订":
        return "局部修订"
    if has_partial_ctx and hit_has_clauses:
        if hit_year and std_year and hit_year < std_year:
            return None
        return "部分废止"
    if hit_is_abolished:
        if hit_year and std_year and hit_year < std_year:
            return None
        return "废止"
    if change_type == "新版":
        if hit_year and std_year:
            if hit_year <= std_year:
                return None  # S10：同编号、同年份（或更早）的新版公告就是已收版本，不算变化
            return "新版替代"
        return "新版"
    if "局部修订" in body_h:
        return "局部修订"
    return "编号匹配"


def analyze_notice(title: str, body: str, lib=None, doc_num: str = "") -> dict:
    """识别公告中的编号、变化类型，并与当前规范清单比对（按 S8–S10）。"""
    lib = lib or get_library()
    by_exact = {code_key(c["规范编号"])[0]: c for c in lib.catalog}
    by_base = {_base_code_num(c["规范编号"]): c for c in lib.catalog}
    rep_map = _replaced_by_map(lib)

    title_hits = extract_codes(title, location="标题")
    body_hits = extract_codes(body, location="正文")
    doc_hits = extract_codes(doc_num, location="文号") if doc_num else []
    all_hits = title_hits + body_hits + doc_hits

    codes: list[str] = []
    seen_codes = set()
    for h in all_hits:
        if h["code"] not in seen_codes:
            seen_codes.add(h["code"])
            codes.append(h["code"])

    change_type = classify_change_type(title, body)
    if change_type == "无关":
        return {
            "codes": codes,
            "change_type": "无关",
            "related": False,
            "affected": [],
            "match": [],
        }

    # S10：废止公告正文里没有编号时（目录在附件里）不得记为无关，进待确认并提示核对附件
    if change_type == "废止" and not codes:
        return {
            "codes": [],
            "change_type": "废止",
            "related": True,
            "affected": [],
            "match": [{
                "code": "",
                "text": "正文没有列出编号，目录在附件里，请打开附件核对",
                "where": "正文",
            }],
        }

    matches = []
    seen_match_keys = set()
    affected_by_base: dict[str, dict] = {}
    for h in all_hits:
        std = by_exact.get(h["num"]) or by_base.get(h["base_num"])
        if not std:
            continue
        rel = _evaluate_hit(h, std, title, body, change_type)
        if rel is None:
            continue
        std_base = _base_code_num(std["规范编号"])
        aff_rel = "新版" if rel == "新版替代" else ("待人工判断" if rel == "编号匹配" and change_type == "待人工判断" else rel)
        mk = (std_base, h["code"], h["location"])
        if mk not in seen_match_keys:
            seen_match_keys.add(mk)
            matches.append({
                "code": h["code"],
                "text": h["snippet"],
                "where": h["location"],
                "relation": rel,
            })
        if std_base not in affected_by_base:
            affected_by_base[std_base] = {
                "code": std["规范编号"],
                "name": std["规范名称"],
                "qa_enabled": bool(std.get("是否参与问答检索", True)),
                "relation": aff_rel,
                "status": std["状态"],
                "year": code_key(std["规范编号"])[1],
                "replaced_by": list(rep_map.get(std_base, [])),
            }

    affected = list(affected_by_base.values())
    related = bool(affected)
    return {
        "codes": codes,
        "change_type": change_type,
        "related": related,
        "affected": affected,
        "match": matches,
    }


# ---------------------------------------------------------------- 抓取执行与记录
class FetchHTTPError(Exception):
    def __init__(self, status_code: int, url: str):
        super().__init__(f"HTTP {status_code}: {url}")
        self.status_code = status_code
        self.url = url


class FetchNetworkError(Exception):
    pass


def default_fetcher(url: str, *, timeout: int | None = None, min_interval_s: float | None = None,
                    sleep_fn=time.sleep) -> str:
    """带固定无个人信息 User-Agent 与请求间隔（≥2 秒）的只读抓取函数。HTML 与 JSON 均按 UTF-8 解码原始字节（S5）。"""
    global _last_req_at
    gap = max(MIN_INTERVAL_S, request_interval_s() if min_interval_s is None else float(min_interval_s))
    with _req_lock:
        now = time.monotonic()
        wait = gap - (now - _last_req_at)
        if _last_req_at > 0 and wait > 0:
            sleep_fn(wait)
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout or request_timeout_s(),
            )
        except requests.RequestException as e:
            _last_req_at = time.monotonic()
            raise FetchNetworkError(f"请求失败（{type(e).__name__}）：{e}") from e
        _last_req_at = time.monotonic()
    if resp.status_code != 200:
        raise FetchHTTPError(resp.status_code, url)
    raw = resp.content
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    return str(resp.text or "")


def _url_norm_key(url: str) -> tuple[str, str, str, frozenset[tuple[str, str]]]:
    sp = urlsplit(url)
    return (sp.scheme.lower(), sp.netloc.lower(), sp.path, frozenset(parse_qsl(sp.query, keep_blank_values=True)))


def make_replay_fetcher(sample_dir: str | os.PathLike):
    """构造只读本地样本目录的离线回放抓取函数（读 manifest.jsonl 映射 URL 到本地文件，不联网）。"""
    from pathlib import Path

    root = Path(sample_dir)
    manifest_path = root / "manifest.jsonl"
    if not manifest_path.exists():
        raise FileNotFoundError(f"回放目录缺少 manifest.jsonl：{manifest_path}")
    exact_map: dict[str, tuple[int, Path]] = {}
    norm_map: dict[tuple, tuple[int, Path]] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        u = rec.get("url") or ""
        fn = rec.get("file") or ""
        st = int(rec.get("status") or 200)
        if u and fn:
            fpath = root / fn
            exact_map[u] = (st, fpath)
            norm_map[_url_norm_key(u)] = (st, fpath)

    def _replay_fetch(url: str) -> str:
        hit = exact_map.get(url) or norm_map.get(_url_norm_key(url))
        if hit is None:
            # 列表页/接口缺项按 404 处理；详情页（/art/）未在样本中采集时抛出 ReplayMissingDetail 跳过
            if "/art/" in urlsplit(url).path:
                raise ReplayMissingDetail(url)
            raise FetchHTTPError(404, url)
        st, fpath = hit
        if st != 200:
            raise FetchHTTPError(st, url)
        return fpath.read_bytes().decode("utf-8", errors="replace")

    return _replay_fetch


def _dedup_key(title: str, published_date: str) -> tuple[str, str]:
    """S11 去重键：去掉全部空白后的标题 + 发布日期。"""
    clean_title = re.sub(r"\s+", "", half(title or ""))
    return clean_title, (published_date or "").strip()


def _known_notices_index() -> tuple[set[str], set[tuple[str, str]]]:
    store.init()
    with store._lock, store._conn() as c:
        rows = c.execute("SELECT source_url, title, published_date FROM reg_notices").fetchall()
    urls = {r["source_url"] for r in rows}
    td = {_dedup_key(r["title"], r["published_date"]) for r in rows if (r["title"] or "").strip() and (r["published_date"] or "").strip()}
    return urls, td


def _record_run(started_at: float, finished_at: float, ok: bool, error_kind: str,
                message: str, new_count: int, related_count: int, trigger: str) -> dict:
    store.init()
    with store._lock, store._conn() as c:
        cur = c.execute(
            "INSERT INTO reg_watch_runs(started_at, finished_at, ok, error_kind, message, new_count, related_count, trigger) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (started_at, finished_at, 1 if ok else 0, error_kind, message, new_count, related_count, trigger),
        )
        rid = cur.lastrowid
    return {
        "id": rid,
        "started_at": started_at,
        "finished_at": finished_at,
        "ok": ok,
        "error_kind": error_kind,
        "message": message,
        "new_count": new_count,
        "related_count": related_count,
        "trigger": trigger,
    }


def _insert_notice(item: dict, detail: dict, analysis: dict, fetched_at: float, is_local_mode: bool) -> bool:
    """按 source_url 与（去空白标题 + 发布日期）双键去重写入 reg_notices；已存在返回 False，新写入返回 True。"""
    related = analysis["related"]
    if not related:
        status = "unrelated"
        status_by = ""
        status_at = None
    elif is_local_mode:
        status = "checking"
        status_by = "local"
        status_at = fetched_at
    else:
        status = "pending"
        status_by = ""
        status_at = None

    title = item.get("title") or detail.get("title") or ""
    published_date = item.get("published_date") or detail.get("published_date") or ""
    publisher = detail.get("publisher") or ""
    td = _dedup_key(title, published_date)
    store.init()
    with store._lock, store._conn() as c:
        if td[0] and td[1]:
            existing = c.execute("SELECT title, published_date FROM reg_notices WHERE published_date=?", (td[1],)).fetchall()
            if any(_dedup_key(r["title"], r["published_date"]) == td for r in existing):
                return False
        cur = c.execute(
            "INSERT OR IGNORE INTO reg_notices("
            "source_url, title, publisher, published_date, fetched_at, body, codes_json, "
            "change_type, related, affected_json, match_json, attachments_json, status, status_by, status_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                item["url"],
                title,
                publisher,
                published_date,
                fetched_at,
                detail.get("body") or "",
                json.dumps(analysis["codes"], ensure_ascii=False),
                analysis["change_type"],
                1 if related else 0,
                json.dumps(analysis["affected"], ensure_ascii=False),
                json.dumps(analysis["match"], ensure_ascii=False),
                json.dumps(detail.get("attachments") or [], ensure_ascii=False),
                status,
                status_by,
                status_at,
            ),
        )
        return cur.rowcount > 0


def run_once(
    trigger: str = "schedule",
    *,
    fetcher=None,
    url: str | None = None,
    pages: int | None = None,
    dry_run: bool = False,
    lib=None,
) -> dict:
    """执行一次监测抓取（栏目页取接口参数 → 读第 1..N 页接口 → 只对未见过公告读详情页）；dry_run=True 时不写库并返回预览明细。"""
    if trigger not in ("schedule", "manual", "script"):
        trigger = "schedule"
    fetch = fetcher or default_fetcher
    start_url = url or source_url()
    page_limit = max(1, int(pages if pages is not None else max_pages()))

    with _run_lock:
        started_at = time.time()
        known_urls, known_td = (set(), set()) if dry_run else _known_notices_index()
        lib_obj = lib or get_library()
        is_loc = mode.is_local()
        new_count = 0
        related_count = 0
        skipped_replay = 0
        seen_in_run: set[str] = set()
        seen_td_in_run: set[tuple[str, str]] = set()
        preview_items = []
        pages_fetched = 0
        used_fallback = False

        try:
            col_html = fetch(start_url)
            api_info = extract_list_api(col_html, base_url=start_url)
            used_fallback = bool(api_info.get("used_fallback"))

            for page_no in range(1, page_limit + 1):
                api_url = build_list_api_url(api_info["api_url"], api_info["params"], page_no=page_no)
                try:
                    api_raw = fetch(api_url)
                except FetchHTTPError as e:
                    if used_fallback:
                        raise ParseError(f"栏目页未找到列表加载器，且 {FALLBACK_CHECKED_DATE} 实测接口常量兜底请求失败（{e}），页面结构可能已变化") from e
                    raise
                pages_fetched += 1
                parsed_list = parse_list_api_response(api_raw, base_url=start_url)
                for it in parsed_list["items"]:
                    item_url = it["url"]
                    if item_url in seen_in_run:
                        continue
                    seen_in_run.add(item_url)
                    if not dry_run and item_url in known_urls:
                        continue
                    list_td = _dedup_key(it.get("title") or "", it.get("published_date") or "")
                    if list_td[0] and list_td[1] and (list_td in seen_td_in_run or (not dry_run and list_td in known_td)):
                        continue
                    try:
                        detail_html = fetch(item_url)
                    except ReplayMissingDetail:
                        skipped_replay += 1
                        continue
                    detail = parse_detail_page(
                        detail_html,
                        url=item_url,
                        list_title=it.get("title") or "",
                        list_date=it.get("published_date") or "",
                    )
                    title = it.get("title") or detail.get("title") or ""
                    pub_date = detail.get("published_date") or it.get("published_date") or ""
                    td = _dedup_key(title, pub_date)
                    if td[0] and td[1] and (td in seen_td_in_run or (not dry_run and td in known_td)):
                        continue
                    if td[0] and td[1]:
                        seen_td_in_run.add(td)

                    analysis = analyze_notice(title, detail.get("body") or "", lib=lib_obj, doc_num=detail.get("doc_num") or "")
                    fetched_at = time.time()
                    if dry_run:
                        new_count += 1
                        if analysis["related"]:
                            related_count += 1
                        preview_items.append({
                            "title": title,
                            "published_date": pub_date,
                            "publisher": detail.get("publisher") or "",
                            "source_url": item_url,
                            "codes": analysis["codes"],
                            "change_type": analysis["change_type"],
                            "related": analysis["related"],
                            "affected": analysis["affected"],
                            "match": analysis["match"],
                            "attachments": detail.get("attachments") or [],
                        })
                    else:
                        it_norm = {**it, "title": title, "published_date": pub_date}
                        if _insert_notice(it_norm, detail, analysis, fetched_at, is_loc):
                            new_count += 1
                            if analysis["related"]:
                                related_count += 1
                        known_urls.add(item_url)
                        if td[0] and td[1]:
                            known_td.add(td)
            finished_at = time.time()
            notes = []
            if used_fallback:
                notes.append(f"栏目页未找到列表加载器，已用 {FALLBACK_CHECKED_DATE} 实测接口常量兜底")
            if skipped_replay:
                notes.append(f"回放跳过未收录详情页 {skipped_replay} 条")
            note_suffix = f"（{'；'.join(notes)}）" if notes else ""
            msg = f"抓取完成（{pages_fetched} 页）：新公告 {new_count} 条，其中与清单相关 {related_count} 条{note_suffix}"
            if dry_run:
                return {
                    "ok": True,
                    "error_kind": "",
                    "message": msg,
                    "source_url": start_url,
                    "pages_fetched": pages_fetched,
                    "new_count": new_count,
                    "related_count": related_count,
                    "used_fallback": used_fallback,
                    "skipped_replay": skipped_replay,
                    "items": preview_items,
                }
            return _record_run(started_at, finished_at, True, "", msg, new_count, related_count, trigger)
        except ParseError as e:
            kind, err_msg = "parse", str(e)
        except FetchHTTPError as e:
            kind, err_msg = "http", str(e)
        except FetchNetworkError as e:
            kind, err_msg = "network", str(e)
        except requests.RequestException as e:
            kind, err_msg = "network", f"请求失败（{type(e).__name__}）：{e}"
        except OSError as e:
            kind, err_msg = "network", f"网络异常：{e}"

        finished_at = time.time()
        if dry_run:
            return {
                "ok": False,
                "error_kind": kind,
                "message": err_msg,
                "source_url": start_url,
                "pages_fetched": pages_fetched,
                "new_count": new_count,
                "related_count": related_count,
                "used_fallback": used_fallback,
                "skipped_replay": skipped_replay,
                "items": preview_items,
            }
        return _record_run(started_at, finished_at, False, kind, err_msg, new_count, related_count, trigger)


# ---------------------------------------------------------------- 状态查询与流转
def _format_run(r) -> dict:
    return {
        "started_at": r["started_at"],
        "finished_at": r["finished_at"],
        "ok": bool(r["ok"]),
        "error_kind": r["error_kind"] or "",
        "message": r["message"] or "",
        "new_count": int(r["new_count"] or 0),
        "related_count": int(r["related_count"] or 0),
    }


def watch_status() -> dict:
    """管理后台抓取状态摘要（对应 GET /api/admin/reg-watch）。"""
    store.init()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT id, started_at, finished_at, ok, error_kind, message, new_count, related_count, trigger "
            "FROM reg_watch_runs ORDER BY id DESC LIMIT 100"
        ).fetchall()
        ok_row = c.execute("SELECT MAX(finished_at) AS ts FROM reg_watch_runs WHERE ok=1").fetchone()
    last_run = _format_run(rows[0]) if rows else None
    last_success_at = ok_row["ts"] if ok_row and ok_row["ts"] is not None else None
    consecutive_failures = 0
    for r in rows:
        if r["ok"]:
            break
        consecutive_failures += 1
    return {
        "enabled": is_enabled(),
        "source_url": source_url(),
        "interval_days": interval_days(),
        "last_run": last_run,
        "last_success_at": last_success_at,
        "consecutive_failures": consecutive_failures,
    }


def overview_alert() -> dict | None:
    """连续失败 >= 2 次时返回概览页提示对象，否则返回 None。"""
    st = watch_status()
    if st["consecutive_failures"] < 2:
        return None
    return {
        "consecutive_failures": st["consecutive_failures"],
        "last_error": (st["last_run"] or {}).get("message", ""),
        "last_success_at": st["last_success_at"],
    }


def manual_run() -> dict:
    """管理员手动触发抓取：1 小时内重复触发抛出 NoticeError(429, 'too_frequent')。"""
    store.init()
    now = time.time()
    with store._lock, store._conn() as c:
        row = c.execute(
            "SELECT MAX(started_at) AS ts FROM reg_watch_runs WHERE trigger='manual'"
        ).fetchone()
    if row and row["ts"] is not None:
        elapsed = now - float(row["ts"])
        if elapsed < MANUAL_COOLDOWN_S:
            wait_s = max(1, int(MANUAL_COOLDOWN_S - elapsed))
            raise NoticeError(429, "too_frequent", "每小时最多手动抓取一次，请稍后再试", retry_after_s=wait_s)
    run = run_once(trigger="manual")
    return {"ok": run["ok"], "run": _format_run(run), **watch_status()}


def _loads_json(raw: str, default):
    try:
        v = json.loads(raw) if raw else default
    except ValueError:
        return default
    return v


def _format_notice(r) -> dict:
    return {
        "id": r["id"],
        "title": r["title"] or "",
        "publisher": r["publisher"] or "",
        "published_date": r["published_date"] or "",
        "source_url": r["source_url"],
        "body": r["body"] or "",
        "fetched_at": r["fetched_at"],
        "codes": _loads_json(r["codes_json"], []),
        "change_type": r["change_type"],
        "related": bool(r["related"]),
        "affected": _loads_json(r["affected_json"], []),
        "match": _loads_json(r["match_json"], []),
        "attachments": _loads_json(r["attachments_json"], []),
        "status": r["status"],
        "status_by": r["status_by"] or None,
        "status_at": r["status_at"],
    }


def list_notices(status: str = "pending") -> list[dict]:
    """后台公告列表（status=pending|done|all）。"""
    store.init()
    where = ""
    if status == "pending":
        where = "WHERE status='pending'"
    elif status == "done":
        where = "WHERE status IN ('ignored', 'checking', 'written')"
    elif status != "all":
        raise NoticeError(422, "invalid_status", "status 只能是 pending、done 或 all")
    with store._lock, store._conn() as c:
        rows = c.execute(
            f"SELECT * FROM reg_notices {where} ORDER BY published_date DESC, fetched_at DESC, id DESC"
        ).fetchall()
    return [_format_notice(r) for r in rows]


_TRANSITIONS = {
    "ignore": ({"pending"}, "ignored"),
    "confirm": ({"pending"}, "checking"),
    "written": ({"checking"}, "written"),
    "dismiss": ({"checking"}, "written"),
}


def transition_notice(notice_id: int, action: str, actor: str) -> dict:
    """管理员或本地版操作公告状态；不存在 404，状态不合法 409 bad_status。"""
    if action not in _TRANSITIONS:
        raise NoticeError(400, "invalid_action", "不支持的操作")
    allowed_from, target = _TRANSITIONS[action]
    store.init()
    now = time.time()
    with store._lock, store._conn() as c:
        row = c.execute("SELECT * FROM reg_notices WHERE id=?", (notice_id,)).fetchone()
        if row is None:
            raise NoticeError(404, "not_found", "没有这条公告")
        if row["status"] not in allowed_from:
            raise NoticeError(409, "bad_status", f"当前状态为「{row['status']}」，不能执行该操作")
        c.execute(
            "UPDATE reg_notices SET status=?, status_by=?, status_at=? WHERE id=?",
            (target, actor or "", now, notice_id),
        )
        updated = c.execute("SELECT * FROM reg_notices WHERE id=?", (notice_id,)).fetchone()
    return _format_notice(updated)


# ---------------------------------------------------------------- 用户端提示（/api/standards 与回答渲染）
def _local_still_matches(aff: dict, cur_by_num: dict) -> bool:
    """本地单用户版：本地清单里该规范的编号（含年份/版次）与状态均未变化时才继续提示。"""
    num = code_key(aff.get("code", ""))[0]
    cur = cur_by_num.get(num)
    if cur is None:
        return False
    if cur.get("规范编号") != aff.get("code"):
        return False
    cur_year = code_key(cur.get("规范编号", ""))[1]
    if cur_year != aff.get("year", cur_year):
        return False
    if cur.get("状态") != aff.get("status", cur.get("状态")):
        return False
    return True


def active_checking_notices(lib=None) -> list[dict]:
    """返回当前生效的 checking 公告（本地版自动排除编号年份或状态已变更的条目）。"""
    store.init()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT * FROM reg_notices WHERE status='checking' ORDER BY published_date DESC, fetched_at DESC, id DESC"
        ).fetchall()
    if not rows:
        return []
    is_loc = mode.is_local()
    cur_by_num = None
    if is_loc:
        lib_obj = lib or get_library()
        cur_by_num = {code_key(c["规范编号"])[0]: c for c in lib_obj.catalog}

    out = []
    for r in rows:
        item = _format_notice(r)
        if is_loc:
            kept = [a for a in item["affected"] if _local_still_matches(a, cur_by_num)]
            if not kept:
                continue
            item["affected"] = kept
        out.append(item)
    return out


def standards_notices(lib=None) -> tuple[dict[str, dict], float | None]:
    """供 GET /api/standards 使用：返回 ({标准主号: notice 摘要}, 最近一次成功抓取时间或 None)。"""
    store.init()
    with store._lock, store._conn() as c:
        ok_row = c.execute("SELECT MAX(finished_at) AS ts FROM reg_watch_runs WHERE ok=1").fetchone()
    last_checked_at = ok_row["ts"] if ok_row and ok_row["ts"] is not None else None

    by_num: dict[str, dict] = {}
    for n in active_checking_notices(lib=lib):
        summary = {
            "id": n["id"],
            "change_type": n["change_type"],
            "title": n["title"],
            "published_date": n["published_date"],
            "source_url": n["source_url"],
        }
        for aff in n["affected"]:
            num = code_key(aff.get("code", ""))[0]
            if num and num not in by_num:
                by_num[num] = summary
    return by_num, last_checked_at


def format_answer_notice_text(item: dict, is_local_mode: bool | None = None) -> str:
    """按方案第 5、10 节生成回答提示文字（不含末尾"公告原文：{链接}"，用于 reg_notices[].text）。"""
    loc = mode.is_local() if is_local_mode is None else bool(is_local_mode)
    action = "请核对后用新版 PDF 重新生成规范库" if loc else "系统正在核对"
    return (
        f"《{item['name']}》（{item['code']}）{item['published_date']}有新的官方公告（{item['change_type']}），"
        f"{action}，本回答仍按当前收录的条文。"
    )


def format_answer_notice(item: dict, is_local_mode: bool | None = None) -> str:
    """按方案第 5 节固定写法生成回答末尾的规范时效提示。"""
    txt = item.get("text") or format_answer_notice_text(item, is_local_mode=is_local_mode)
    return f"{txt}公告原文：{item['source_url']}"


def notices_for_answer(citations=None, clause=None, search=None, lib=None) -> tuple[str, list[dict]]:
    """根据回答引用的官方规范匹配 checking 公告，返回 (附在 answer 末尾的文字, reg_notices 列表)。

    没有任何匹配时返回 ("", [])，调用方不新增任何字段也不改写正文，保持逐字节不变。
    """
    checking = active_checking_notices(lib=lib)
    if not checking:
        return "", []

    by_num: dict[str, tuple[dict, dict]] = {}
    by_base: dict[str, tuple[dict, dict]] = {}
    for n in checking:
        for aff in n["affected"]:
            num = code_key(aff.get("code", ""))[0]
            base = _base_code_num(aff.get("code", ""))
            if num and num not in by_num:
                by_num[num] = (n, aff)
            if base and base not in by_base:
                by_base[base] = (n, aff)
    if not by_num and not by_base:
        return "", []

    cited_pairs: list[tuple[str, str]] = []
    for c in citations or []:
        if isinstance(c, dict) and c.get("tier") != "personal" and c.get("standard_code"):
            cited_pairs.append((c.get("standard_code", ""), c.get("standard_name", "")))
    if isinstance(clause, dict) and clause.get("tier") != "personal" and clause.get("status") in ("找到", "整本规范已废止"):
        if clause.get("standard_code"):
            cited_pairs.append((clause.get("standard_code", ""), clause.get("standard_name", "")))
    if isinstance(search, dict):
        for x in search.get("results") or []:
            if isinstance(x, dict) and x.get("tier") != "personal" and x.get("standard_code"):
                cited_pairs.append((x.get("standard_code", ""), x.get("standard_name", "")))

    is_loc = mode.is_local()
    reg_notices: list[dict] = []
    seen_nums = set()
    for std_code, std_name in cited_pairs:
        num = code_key(std_code)[0]
        base = _base_code_num(std_code)
        hit = by_num.get(num) or by_base.get(base)
        if not base or base in seen_nums or hit is None:
            continue
        seen_nums.add(base)
        n, aff = hit
        row = {
            "code": aff.get("code") or std_code,
            "name": aff.get("name") or std_name,
            "change_type": n["change_type"],
            "published_date": n["published_date"],
            "source_url": n["source_url"],
        }
        row["text"] = format_answer_notice_text(row, is_local_mode=is_loc)
        reg_notices.append(row)

    if not reg_notices:
        return "", []
    text = "\n".join(format_answer_notice(it, is_local_mode=is_loc) for it in reg_notices)
    return text, reg_notices


# ---------------------------------------------------------------- 后台定时调度
def is_due(now: float | None = None) -> bool:
    """判断当前是否需要执行一次定时抓取（按库里最近一次成功与最近一次失败时间判断）。"""
    now = time.time() if now is None else float(now)
    store.init()
    with store._lock, store._conn() as c:
        ok_row = c.execute("SELECT MAX(finished_at) AS ts FROM reg_watch_runs WHERE ok=1").fetchone()
        last_row = c.execute("SELECT started_at, ok FROM reg_watch_runs ORDER BY id DESC LIMIT 1").fetchone()
    if last_row is not None and not last_row["ok"]:
        if now - float(last_row["started_at"]) < FAILURE_RETRY_COOLDOWN_S:
            return False
    if ok_row and ok_row["ts"] is not None:
        return (now - float(ok_row["ts"])) >= interval_days() * 86400
    return True


def has_any_runs() -> bool:
    store.init()
    with store._lock, store._conn() as c:
        return c.execute("SELECT 1 FROM reg_watch_runs LIMIT 1").fetchone() is not None


def start_scheduler(force: bool = False):
    """在应用启动时起后台守护线程（在线与本地模式均适用；单元测试与 eval 环境跳过）。"""
    global _scheduler_started
    if not force and not is_enabled():
        return False
    with _scheduler_lock:
        if _scheduler_started and not force:
            return False
        _scheduler_started = True

    def loop():
        if mode.is_local() and not has_any_runs():
            delay = local_init_delay_s()
            if delay > 0:
                time.sleep(delay)
        while is_enabled():
            try:
                if is_due():
                    run_once(trigger="schedule")
            except Exception:  # noqa: BLE001  定时抓取异常不应退出后台线程
                pass
            time.sleep(SCHEDULER_POLL_S)

    threading.Thread(target=loop, daemon=True, name="reg-watch").start()
    return True
