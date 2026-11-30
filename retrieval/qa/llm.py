# -*- coding: utf-8 -*-
"""千问对话模型调用（百炼 OpenAI 兼容接口），带结构化输出。

- 模型：qwen3.8-flash（迁移阶段与 Dify 保持一致），temperature 0（迁移方案第五节）。
- 结构化输出：response_format = json_schema（strict），Schema 即 Dify 节点上的 Schema。
- 关闭思考模式：百炼的结构化输出不支持思考模式；Dify 节点同样只取 JSON 正文。
- 两种调用方式（10/16 Q035 排查后加入流式）：
  · 非流式：生成结束前服务端不返回任何字节，超时 = 整段生成时间上限（默认 120 秒），适合输出很短的路由节点；
  · 流式：超时按"两次数据块之间的间隔"计（默认 60 秒），长输出不会因为生成慢被误判超时，用于 Judge。
- 整题截止时间：每次请求的超时都不超过剩余时间；剩余时间不足时不再重试。
- 每次请求（含重试）都记入 call_log：耗时、结果、失败原因、输出 token 数，供流程 trace 与日志使用。
- 返回 (正文文本, 用量)；网络错误与 5xx/429 自动重试，Key 不进入任何日志。
- 模型可切换（二次模型基座选型，docs/模型基座选型方案.md；config.RETRIEVAL_LLM，默认 deepseek；显式 qwen 保留上述百炼行为）：
  · glm：glm-5.3-flash。官方文档：glm-5.3 / glm-5.3-flash 强制思考、不能关闭（thinking.type 传 disabled 会报错），
    所以用 thinking.type=enabled + reasoning_effort=low 压到最低档；其他 GLM 模型传 thinking.type=disabled；
  · deepseek：deepseek-flash，thinking.type=disabled（思考 token 计入输出上限，会截断 JSON）；
  · 智谱、DeepSeek 官方只支持 JSON 模式（response_format = json_object，不带 Schema）：代码里按同一份 Schema 校验
    （schema_check.py），不通过在 call_log 记 outcome="schema_invalid" 并重试 1 次，仍不通过抛 LLMError，
    由路由、判定节点按原有的失败路径处理（路由重试、判定降级为 FALLBACK）。提示词与 Schema 不变。
"""
import json
import time

import requests

from retrieval import config
from retrieval.deadline import NO_DEADLINE, DeadlineExceeded

from . import schema_check

_env = config.load_env()
MODEL = (_env.get("QWEN_MODELS", "") or "qwen3.8-flash").split(",")[0].strip()
TEMPERATURE = 0
CONNECT_TIMEOUT = 10
_session = requests.Session()


class LLMError(RuntimeError):
    def __init__(self, message, deadline_exceeded=False):
        super().__init__(message)
        self.deadline_exceeded = deadline_exceeded


class _Retryable(Exception):
    pass


def _headers(endpoint):
    return {"Authorization": f"Bearer {endpoint['key']}", "Content-Type": "application/json"}


def _endpoint(provider):
    """每次调用固定地址与 Key 快照（重试期间保持一致）。qwen：QWEN_*；glm：GLM_*；deepseek：DEEPSEEK_*（地址有内置默认）。"""
    prefix = provider.upper()
    c = config.credentials(prefix + "_API_KEY", prefix + "_BASE_URL")
    default = {"glm": config.GLM_DEFAULT_URL, "deepseek": config.DEEPSEEK_DEFAULT_URL}.get(provider, "")
    return {"key": c[prefix + "_API_KEY"], "key_name": prefix + "_API_KEY",
            "url": (c[prefix + "_BASE_URL"] or default).rstrip("/") + "/chat/completions"}


def model_name(provider=None):
    """当前对话节点实际使用的模型名（评测报告用）。"""
    provider = provider or config.LLM_PROVIDER
    return MODEL if provider == "qwen" else config.llm_model(provider)


def _build_body(provider, system, user, schema, schema_name, temperature):
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if provider == "qwen":   # 与改动前逐字段相同
        return {"model": MODEL, "messages": messages, "temperature": temperature, "enable_thinking": False,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": schema_name, "schema": schema, "strict": True}}}
    model = model_name(provider)
    body = {"model": model, "messages": messages, "temperature": temperature}
    if provider == "glm" and model.lower().startswith("glm-5.3"):   # 官方：glm-5.3 / glm-5.3-flash 强制思考，不能关闭
        body["thinking"] = {"type": "enabled"}
        body["reasoning_effort"] = "low"
    else:
        body["thinking"] = {"type": "disabled"}
    body["response_format"] = {"type": "json_object"}   # 两家官方都只支持 JSON 模式，Schema 由代码校验
    return body


def _post_plain(body, timeout, endpoint):
    r = _session.post(endpoint["url"], json=body, headers=_headers(endpoint),
                      timeout=(CONNECT_TIMEOUT, timeout))
    if r.status_code != 200:
        return None, None, r
    d = r.json()
    return d["choices"][0]["message"].get("content") or "", d.get("usage") or {}, r


def _post_stream(body, chunk_timeout, deadline, rec, endpoint):
    t0 = time.monotonic()
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    with _session.post(endpoint["url"], json=body, headers=_headers(endpoint), stream=True,
                       timeout=(CONNECT_TIMEOUT, deadline.cap(chunk_timeout))) as r:
        if r.status_code != 200:
            r.content  # 读完错误正文
            return None, None, r
        r.encoding = "utf-8"
        parts, usage, finished = [], {}, False
        for line in r.iter_lines(decode_unicode=True):
            deadline.check("Judge 生成中")
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                finished = True
                break
            d = json.loads(data)
            if d.get("usage"):
                usage = d["usage"]
            for ch in d.get("choices") or []:
                piece = (ch.get("delta") or {}).get("content")
                if piece:
                    if rec.get("first_token_ms") is None:
                        rec["first_token_ms"] = round((time.monotonic() - t0) * 1000)
                    parts.append(piece)
                if ch.get("finish_reason"):
                    rec["finish_reason"] = ch["finish_reason"]
        if not finished:
            raise _Retryable("流式响应未正常结束（未收到 [DONE]）")
        return "".join(parts), usage, r


def _schema_problem(text, schema):
    """JSON 模式的输出检查：合法 JSON 且符合 Schema 返回 None，否则返回原因。"""
    try:
        value = json.loads(text)
    except ValueError:
        return "输出不是合法 JSON（空内容或被截断）"
    return schema_check.problem(value, schema)


def chat(system, user, schema, schema_name, temperature=TEMPERATURE, *, stream=False, deadline=None,
         call_log=None, retries=2, timeout=120, chunk_timeout=60):
    provider = config.LLM_PROVIDER
    label = config.LLM_LABELS[provider]
    endpoint = _endpoint(provider)
    if not endpoint["key"]:
        raise LLMError(f".env 中缺少 {endpoint['key_name']}")
    deadline = deadline or NO_DEADLINE
    body = _build_body(provider, system, user, schema, schema_name, temperature)
    json_mode = provider != "qwen"      # 只支持 JSON 模式的提供方：按 Schema 校验输出
    errors = []
    tries = net_fail = schema_fail = 0
    while True:
        tries += 1
        rec = {"node": schema_name, "try": tries, "stream": stream, "outcome": "", "detail": "",
               "first_token_ms": None}
        t0 = time.monotonic()
        schema_bad = False
        try:
            if stream:
                text, usage, r = _post_stream(body, chunk_timeout, deadline, rec, endpoint)
            else:
                text, usage, r = _post_plain(body, deadline.cap(timeout), endpoint)
            if text is not None:
                rec.update(completion_tokens=(usage or {}).get("completion_tokens", 0))
                bad = _schema_problem(text, schema) if json_mode else None
                if bad is None:
                    rec.update(outcome="ok")
                    return text, usage
                rec.update(outcome="schema_invalid", detail=bad[:300])
                schema_bad = retryable = True
            else:
                rec.update(outcome=f"http_{r.status_code}", detail=config.safe_error(r.text[:300]))
                retryable = r.status_code >= 500 or r.status_code == 429
        except DeadlineExceeded as e:
            rec.update(outcome="deadline", detail=str(e))
            errors.append(rec["detail"])
            raise LLMError(f"{label}调用失败：" + "；".join(errors), deadline_exceeded=True)
        except requests.Timeout as e:
            rec.update(outcome="timeout", detail=config.safe_error(f"{type(e).__name__}: {e}"[:300]))
            retryable = True
        except (requests.RequestException, _Retryable, json.JSONDecodeError) as e:
            rec.update(outcome="conn_error", detail=config.safe_error(f"{type(e).__name__}: {e}"[:300]))
            retryable = True
        finally:
            rec["ms"] = round((time.monotonic() - t0) * 1000)
            if call_log is not None:
                call_log.append(rec)
        errors.append(f"第{tries}次 {rec['outcome']}（{rec['ms']}ms）{rec['detail'][:120]}")
        if schema_bad:       # 格式不合格：重试 1 次（不占网络重试次数、不等待）；仍不合格按失败处理
            schema_fail += 1
            if schema_fail > 1:
                break
            continue
        if not retryable or net_fail == retries:
            break
        net_fail += 1
        wait = 1.5 * net_fail
        if deadline.remaining() <= wait + 5:  # 剩余时间不够再试一次，直接放弃
            raise LLMError(f"{label}调用失败：" + "；".join(errors) + "；剩余时间不足，不再重试", deadline_exceeded=True)
        time.sleep(wait)
    raise LLMError(f"{label}调用失败：" + "；".join(errors))
