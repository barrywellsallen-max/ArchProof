# -*- coding: utf-8 -*-
"""GLM 调度模型客户端（OpenAI 兼容 /chat/completions，支持工具调用）。

- 模型：.env 的 GLM_MODELS（glm-5.3-flash），Key 只从 .env 读取，不打印、不写日志；
- temperature 0.2（测试 B 的设置）；该模型不支持关闭思考（10/20 实测返回 1210），用最低档 effort=low 降低耗时；
- 网络错误、429/5xx 自动重试（跨境网络问题按约定重试，不改业务逻辑）；
- 截止时间（回归评测修复，10/20）：传入 deadline（time.time() 时刻）时，每次请求的超时不超过剩余时间；
  一次失败后，若退避等待之后剩余时间已不足一次完整超时，就不再重试、也不等待，直接报错，由调用方兜底。
- 调度模型可切换（调度模型对比测试，docs/调度模型对比测试方案.md 第 5 节，2026-11-14）：AGENT_LLM = deepseek（默认，上线值；
  项目开发者 11/14 决定更换）/ glm（改回原调度模型）。
  glm 的请求与改动前逐字段相同；deepseek 用 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL（默认 https://api.deepseek.com）/ DEEPSEEK_MODELS（默认 deepseek-flash），
  思考开启、reasoning_effort=low（第一轮测试 B v2 选定的配置；思考模式下 temperature 不生效，不传）。
  DeepSeek 思考模式带工具时，下一次请求必须回传 reasoning_content（否则 400），由 assistant_message() 处理；GLM 不回传，保持原样。
  模块名与 GLMError 沿用旧名，调用方不用改。
"""
import json
import os
import threading
import time
from collections import Counter

import requests

from retrieval import config

_env = config.load_env()


def _get(name, default=""):
    return os.environ.get(name) or _env.get(name) or default


def _first(v, default):
    return (str(v).replace("，", ",").split(",")[0] or default).strip()


DEFAULT_PROVIDER = "deepseek"
DEEPSEEK_DEFAULT_URL = config.DEEPSEEK_DEFAULT_URL
PROVIDER = _get("AGENT_LLM", DEFAULT_PROVIDER).strip().lower()
if PROVIDER not in ("glm", "deepseek"):
    raise ValueError(f"AGENT_LLM 只能是 glm 或 deepseek，当前为 {PROVIDER!r}")
if PROVIDER == "deepseek":
    LABEL = "DeepSeek"
    MODEL = _first(_get("DEEPSEEK_MODELS", "deepseek-flash"), "deepseek-flash")
    _KEY_NAME = "DEEPSEEK_API_KEY"
else:
    LABEL = "GLM"
    MODEL = (_env.get("GLM_MODELS", "glm-5.3-flash").replace("，", ",").split(",")[0] or "glm-5.3-flash").strip()
    _KEY_NAME = "GLM_API_KEY"
_session = requests.Session()
RETRY_KINDS = frozenset({"timeout", "network", "429", "5xx"})
MIN_ATTEMPT_S = 1.0       # 剩余时间少于这个值时不再发请求
_stats = Counter()        # 请求计数（服务器端评测统计运行有效性用，见 scripts/run_eval.py）：requests、failures、各错误类型
_stats_lock = threading.Lock()


def _count(**kw):
    with _stats_lock:
        _stats.update(kw)


def _count_tokens(u):
    """累计 token（调度模型对比测试按此折算费用；只计数，不影响调用逻辑）。缓存命中：DeepSeek 为 prompt_cache_hit_tokens，
    OpenAI 兼容写法为 prompt_tokens_details.cached_tokens，取其一。"""
    hit = u.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    _count(prompt_tokens=int(u.get("prompt_tokens") or 0), completion_tokens=int(u.get("completion_tokens") or 0),
           cache_hit_tokens=int(hit or 0))


def stats():
    """当前进程累计的 GLM 请求统计（只计数，不影响调用逻辑）。"""
    with _stats_lock:
        return dict(_stats)


class GLMError(Exception):
    """kind：timeout / network / 429 / 5xx / 4xx / deadline（剩余时间不足，没有发请求）/ config。"""

    def __init__(self, message, kind=""):
        super().__init__(message)
        self.kind = kind


def _backoff(attempt):
    return 2 * (attempt + 1)


def build_body(messages, tools=None, temperature=0.2, json_mode=False):
    """请求体。glm：与改动前相同；deepseek：思考开启、reasoning_effort=low，不传 temperature。"""
    if PROVIDER == "deepseek":
        body = {"model": MODEL, "messages": messages, "thinking": {"type": "enabled"}, "reasoning_effort": "low"}
    else:
        body = {"model": MODEL, "messages": messages, "temperature": temperature, "thinking": {"type": "enabled", "effort": "low"}}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    return body


def assistant_message(msg, tool_calls):
    """把模型返回的工具调用写回对话。deepseek 思考模式必须带回 reasoning_content；glm 与改动前相同（不带）。"""
    m = {"role": "assistant", "content": msg.get("content") or "", "tool_calls": tool_calls}
    if PROVIDER == "deepseek" and msg.get("reasoning_content"):
        m["reasoning_content"] = msg["reasoning_content"]
    return m


def _endpoint():
    """每次调用固定地址与 Key 快照，重试期间保持一致。"""
    prefix = "DEEPSEEK" if PROVIDER == "deepseek" else "GLM"
    credentials = config.credentials(prefix + "_API_KEY", prefix + "_BASE_URL")
    key = credentials[prefix + "_API_KEY"]
    url = (credentials[prefix + "_BASE_URL"] or (DEEPSEEK_DEFAULT_URL if PROVIDER == "deepseek" else "")).rstrip("/") + "/chat/completions"
    return url, key


def chat(messages, tools=None, temperature=0.2, timeout=60, retries=3, json_mode=False, deadline=None,
         retry_on=RETRY_KINDS):
    """返回 (message dict, usage dict, ms)。message 含 content 与可能的 tool_calls。
    retries：最多尝试次数；retry_on：哪些错误类型可以重试（如项目信息提取只在 429 时重试）；deadline：截止时刻。"""
    url, key = _endpoint()
    if not key:
        raise GLMError(f".env 中缺少 {_KEY_NAME}", "config")
    body = build_body(messages, tools, temperature, json_mode)
    last, kind = None, ""
    t0 = time.time()
    for attempt in range(retries):
        attempt_timeout = timeout
        if deadline is not None:
            left = deadline - time.time()
            if left < MIN_ATTEMPT_S:
                last, kind = last or f"剩余时间不足 {max(0.0, left):.1f} 秒，未发起请求", kind or "deadline"
                break
            attempt_timeout = min(timeout, left)
        _count(requests=1)
        try:
            r = _session.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              data=json.dumps(body, ensure_ascii=False).encode("utf-8"), timeout=attempt_timeout)
            if r.status_code == 200:
                d = r.json()
                _count_tokens(d.get("usage") or {})
                return d["choices"][0]["message"], d.get("usage", {}), round((time.time() - t0) * 1000)
            last = config.safe_error(f"HTTP {r.status_code}: {r.text[:200]}")
            kind = "429" if r.status_code == 429 else ("5xx" if r.status_code >= 500 else "4xx")
        except requests.Timeout as e:
            last, kind = config.safe_error(f"{type(e).__name__}: {e}"), "timeout"
        except requests.RequestException as e:
            last, kind = config.safe_error(f"{type(e).__name__}: {e}"), "network"
        _count(failures=1, **{kind: 1})
        if kind not in retry_on or attempt == retries - 1:
            break
        wait = _backoff(attempt)
        if deadline is not None and deadline - time.time() - wait < timeout:
            break           # 退避之后剩余时间已不足一次完整超时：不重试、不等待
        time.sleep(wait)
    raise GLMError(f"{LABEL} 调用失败：{last}", kind)
