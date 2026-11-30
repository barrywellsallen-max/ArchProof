# -*- coding: utf-8 -*-
"""本机设置接口：只返回掩码，写入原子替换；连接测试不记会话或额度。"""
import asyncio
import json
import os
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from retrieval import config
from . import mode

router = APIRouter(prefix="/api/local")
PROVIDERS = {"qwen": "QWEN", "deepseek": "DEEPSEEK", "glm": "GLM"}


def error(status, code, detail):
    return JSONResponse({"code": code, "detail": detail}, status_code=status)


def key_status():
    values = config.credentials(*(prefix + "_API_KEY" for prefix in PROVIDERS.values()))
    ready = {provider: bool(values[prefix + "_API_KEY"]) for provider, prefix in PROVIDERS.items()}
    required = config.required_key_providers()
    return {"keys_ready": ready, "keys_required": required}


def keys_missing():
    status = key_status()
    return any(not status["keys_ready"][name] for name in status["keys_required"])


def drawing_keys_missing():
    """无库启动时允许关闭 AI 的纯代码图纸检查，不要求检索凭证。"""
    from . import drawing_api
    from drawing.revise import explain
    needed = set()
    if drawing_api.plan_ai_enabled():
        needed.add('glm')
    if explain.enabled():
        needed.add(explain.provider())
    ready = key_status()['keys_ready']
    return any(not ready[name] for name in needed)


def settings_payload():
    values, sources = config.local_values()
    items = {}
    for name in config.LOCAL_FIELDS:
        value, source = values.get(name, ""), sources[name]
        item = {"set": bool(value), "hint": "", "source": source, "editable": source not in ("env", "dotenv")}
        if name.endswith("_API_KEY"):
            # 短 Key 不能把完整内容当作“后四位”返回。
            item["hint"] = ("…" + value[-4:] if len(value) > 4 else "…") if value else ""
        else:
            item["value"] = value
        items[name] = item
    return {"mode": "local", "file": str(config.settings_path().resolve()), "items": items}


@router.get("/settings")
def get_settings():
    if not mode.is_local():
        return error(404, "not_local_mode", "仅本地模式提供设置")
    try:
        return settings_payload()
    except (OSError, ValueError):
        return error(503, "settings_unavailable", "无法读取本机设置文件，请检查文件与权限")


@router.put("/settings")
async def put_settings(request: Request):
    if not mode.is_local():
        return error(404, "not_local_mode", "仅本地模式提供设置")
    # 不用 Pydantic 回显 input，也不把 JSON 解码异常或用户值写入日志。
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 16384:
            return error(422, "invalid_settings", "设置内容过长")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        return error(422, "invalid_settings", "设置必须是 JSON 对象")
    if not isinstance(body, dict) or any(name not in config.LOCAL_FIELDS for name in body):
        return error(422, "invalid_settings", "仅支持三家的 Key 与地址")
    clean = {}
    for name, value in body.items():
        if not isinstance(value, str):
            return error(422, "invalid_settings", "设置值必须是字符串")
        value = value.strip()
        if value:
            if name.endswith("_API_KEY"):
                valid = len(value) <= 200 and not any(ch.isspace() for ch in value)
            else:
                try:
                    url = urlsplit(value)
                    valid = (len(value) <= 2048 and value.startswith("https://") and bool(url.hostname)
                             and not url.username and not url.password and not url.query and not url.fragment
                             and not any(ch.isspace() for ch in value))
                except ValueError:
                    valid = False
            if not valid:
                return error(422, "invalid_settings", "Key 须为 1–200 位且不含空白；地址须为不含凭证或查询参数的 HTTPS 地址")
        clean[name] = value
    try:
        with config.SECRET_LOCK:
            _, sources = config.local_values()
            if any(sources[name] in ("env", "dotenv") for name in clean):
                return error(409, "not_editable", "请在 .env / 环境变量中修改")
            values = config.read_settings()
            for name, value in clean.items():
                if value:
                    values[name] = value
                else:
                    values.pop(name, None)
            values["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            path = config.settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".local-settings-", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    if os.name == "posix":
                        os.fchmod(stream.fileno(), 0o600)
                    json.dump(values, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            config.reload_env()
            return settings_payload()
    except (OSError, ValueError):
        return error(503, "settings_unavailable", "保存失败，请检查本机设置文件与目录权限")


async def _probe(provider, values):
    prefix = PROVIDERS[provider]
    key = values.get(prefix + "_API_KEY", "")
    if not key:
        return {"ok": False, "error": "", "skipped": True}
    base = values.get(prefix + "_BASE_URL", "").rstrip("/")
    if provider == "qwen":
        endpoint, body = "/embeddings", {"model": config.EMBED_SPECS["qwen"]["model"], "input": ["测"], "encoding_format": "float"}
    else:
        default = "deepseek-flash" if provider == "deepseek" else "glm-5.3-flash"
        model = (os.environ.get(prefix + "_MODELS") or config.load_env().get(prefix + "_MODELS") or default).replace("，", ",").split(",")[0].strip()
        endpoint, body = "/chat/completions", {"model": model, "messages": [{"role": "user", "content": "你好"}], "max_tokens": 1}
        if provider == "deepseek":
            body["thinking"] = {"type": "disabled"}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.post(base + endpoint, headers={"Authorization": "Bearer " + key}, json=body)
        if response.status_code == 200:
            response.json()
            return {"ok": True, "error": "", "skipped": False}
        kind = "auth" if response.status_code in (401, 403) else "other"
    except (httpx.TimeoutException, asyncio.TimeoutError):
        kind = "timeout"
    except httpx.TransportError:
        kind = "network"
    except Exception:
        kind = "other"
    return {"ok": False, "error": kind, "skipped": False}


@router.post("/settings/test")
async def test_settings():
    if not mode.is_local():
        return error(404, "not_local_mode", "仅本地模式提供设置")
    try:
        values = config.credentials(*config.LOCAL_FIELDS)
    except (ValueError, OSError):
        return error(503, "settings_unavailable", "无法读取本机设置文件")

    async def bounded(provider):
        try:
            return await asyncio.wait_for(_probe(provider, values), timeout=15)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout", "skipped": False}

    results = await asyncio.gather(*(bounded(provider) for provider in PROVIDERS))
    return dict(zip(PROVIDERS, results))
