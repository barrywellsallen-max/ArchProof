# -*- coding: utf-8 -*-
"""启动模式的唯一判断入口；读取模式时不触碰本地设置文件。"""
import os

_library_optional = False
_library_build = False


def enable_library_build():
    """自备 PDF 生成入口只需配置；不允许它查询不存在的库。"""
    global _library_build
    _library_build = True


def library_config_optional():
    return _library_build or library_optional()


def enable_local_library_start():
    """仅应用入口与图纸子进程启用；命令行脚本仍严格要求规范库。"""
    global _library_optional
    _library_optional = True


def library_optional():
    return _library_optional and is_local()

_dotenv_cache = {}  # (.env 路径, 修改时间) -> APP_MODE；每个请求都会判断模式，不能每次重读 .env


def _dotenv_mode():
    from retrieval import config
    path = config.ROOT / ".env"
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return ""
    if key not in _dotenv_cache:
        _dotenv_cache.clear()
        _dotenv_cache[key] = config.file_env().get("APP_MODE", "")
    return _dotenv_cache[key]


def app_mode():
    value = (os.environ.get("APP_MODE") or _dotenv_mode() or "online").strip()
    if value not in ("online", "local"):
        raise ValueError("APP_MODE 只能是 online 或 local")
    return value


def is_local():
    return app_mode() == "local"
