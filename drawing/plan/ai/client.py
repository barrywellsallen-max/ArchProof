# -*- coding: utf-8 -*-
"""大模型调用（OpenAI 兼容接口）：本地缓存、失败重试、用量计量与费用保护。

- API Key 只从环境变量读取（QWEN_API_KEY / GLM_API_KEY / DEEPSEEK_API_KEY），不打印、不写入缓存、日志与结果文件。
- 每次请求与响应（不含 Key；图片只记摘要）缓存到 cache_dir，重复运行优先读缓存；缓存目录不入库。
- 失败（网络错误、429、5xx、超时）自动重试 retries 次，仍失败的返回 error，由调用方记为"调用失败"。
- 费用保护：Meter 记录实际调用（不含缓存命中）的次数与 token 数，超过预估的 limit_ratio 倍时抛出 BudgetExceeded。
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import httpx

PROVIDERS = {"qwen": ("QWEN_BASE_URL", "QWEN_API_KEY"), "glm": ("GLM_BASE_URL", "GLM_API_KEY"),
             "deepseek": ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY")}   # deepseek：通俗说明（DRAWING_EXPLAIN_LLM，默认）
DEFAULT_BASE = {"deepseek": "https://api.deepseek.com"}       # 只有 deepseek 有内置地址（官方 OpenAI 兼容地址）


class BudgetExceeded(RuntimeError):
    pass


class Meter:
    """实际用量（不含缓存命中）。estimate：{"calls": n, "tokens": n}；任一项超过预估的 limit_ratio 倍即停止。"""

    def __init__(self, estimate=None, limit_ratio=1.5):
        self.estimate, self.limit = estimate, limit_ratio
        self.calls = self.tokens = self.cached = self.failed = 0
        self.lock = threading.Lock()

    def check(self):
        if not self.estimate:
            return
        if self.calls > self.limit * self.estimate["calls"] or self.tokens > self.limit * self.estimate["tokens"]:
            raise BudgetExceeded(f"实际用量（调用 {self.calls} 次、token {self.tokens}）超过预估"
                                 f"（调用 {self.estimate['calls']} 次、token {self.estimate['tokens']}）的 {self.limit} 倍，自动停止")

    def add(self, usage, cached):
        with self.lock:
            if cached:
                self.cached += 1
                return
            self.calls += 1
            self.tokens += int((usage or {}).get("total_tokens") or 0)
            self.check()

    def snapshot(self):
        return {"calls": self.calls, "tokens": self.tokens, "cached": self.cached, "failed": self.failed}


def _redact(messages):
    """缓存中记录的请求：图片 data URL 换成摘要，避免缓存过大。"""
    out = []
    for m in messages:
        c = m["content"]
        if isinstance(c, list):
            c = [({"type": "image_url", "image_url": {"url": "sha256:" + hashlib.sha256(x["image_url"]["url"].encode()).hexdigest()}}
                  if x.get("type") == "image_url" else x) for x in c]
        out.append({"role": m["role"], "content": c})
    return out


class Client:
    def __init__(self, cache_dir, meter=None, retries=2, timeout_s=90, offline=False):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.meter = meter or Meter()
        self.retries, self.timeout, self.offline = retries, timeout_s, offline
        self._http = httpx.Client(timeout=timeout_s)

    def _endpoint(self, provider):
        base_env, key_env = PROVIDERS[provider]
        base, key = os.environ.get(base_env), os.environ.get(key_env)
        if not base or not key:            # 本机运行时 Key 只在 .env 文件里（Docker 部署时由 compose 注入环境变量）
            from retrieval.config import load_env
            env = load_env()
            base, key = base or env.get(base_env), key or env.get(key_env)
        base = base or DEFAULT_BASE.get(provider)
        if not base or not key:
            raise RuntimeError(f"环境变量 {base_env} / {key_env} 未设置")
        return base.rstrip("/") + "/chat/completions", key

    def chat(self, provider, model, messages, params=None, tag=""):
        """返回 {content, reasoning, usage, latency_s, cached, error, attempts}。tag 区分同一请求的重复运行（稳定性测试）。"""
        params = dict(params or {})
        body = {"model": model, "messages": messages, **params}
        key_src = json.dumps({"provider": provider, "body": body, "tag": tag}, ensure_ascii=False, sort_keys=True)
        h = hashlib.sha256(key_src.encode("utf-8")).hexdigest()
        path = self.cache_dir / provider / h[:2] / f"{h}.json"
        if path.exists():
            rec = json.loads(path.read_text(encoding="utf-8"))
            if not rec.get("error"):
                self.meter.add(rec.get("usage"), cached=True)
                return {**rec["result"], "cached": True}
        if self.offline:
            return {"content": None, "error": "离线模式，缓存中没有该请求", "cached": False, "usage": {}, "latency_s": None}
        url, api_key = self._endpoint(provider)
        last, attempts = None, 0
        for attempt in range(self.retries + 1):
            attempts += 1
            t0 = time.time()
            try:
                res = self._post(url, api_key, body)
                res["latency_s"] = round(time.time() - t0, 3)
                res["attempts"] = attempts
                res["error"] = None
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"provider": provider, "request": {**body, "messages": _redact(messages)}, "tag": tag,
                                            "usage": res.get("usage"), "result": res}, ensure_ascii=False, indent=1), encoding="utf-8")
                self.meter.add(res.get("usage"), cached=False)
                return {**res, "cached": False}
            except BudgetExceeded:
                raise
            except Exception as e:                       # noqa: BLE001  网络错误、限流、5xx、解析失败一律重试
                last = f"{type(e).__name__}: {str(e)[:200]}"
                time.sleep(2 * (2 ** attempt))
        with self.meter.lock:
            self.meter.failed += 1
        return {"content": None, "error": last, "cached": False, "usage": {}, "latency_s": None, "attempts": attempts}

    def _post(self, url, api_key, body):
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if body.get("stream"):
            content, reasoning, usage = [], [], {}
            with self._http.stream("POST", url, headers=headers, json=body) as r:
                if r.status_code != 200:
                    r.read()
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    ch = json.loads(data)
                    if ch.get("usage"):
                        usage = ch["usage"]
                    for c in ch.get("choices") or []:
                        d = c.get("delta") or {}
                        if d.get("content"):
                            content.append(d["content"])
                        if d.get("reasoning_content"):
                            reasoning.append(d["reasoning_content"])
            return {"content": "".join(content), "reasoning": "".join(reasoning), "usage": usage}
        r = self._http.post(url, headers=headers, json=body)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        msg = d["choices"][0]["message"]
        return {"content": msg.get("content") or "", "reasoning": msg.get("reasoning_content") or "", "usage": d.get("usage") or {}}
