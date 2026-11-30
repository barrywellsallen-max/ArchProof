# -*- coding: utf-8 -*-
"""账号外观只供界面使用，不进入上下文、事件或导出。"""
import json
from . import store

DEFAULT = {"palette": "xuanzhi", "mode": "light"}


def valid(value):
    return (isinstance(value, dict) and isinstance(value.get("palette"), str)
            and isinstance(value.get("mode"), str)
            and value["palette"] in ("xuanzhi", "qingzhuan", "tonglv", "zitan")
            and value["mode"] in ("light", "dark", "system"))


def get(code):
    table, key = ("invites", "code") if code == "LOCAL" else ("users", "uid")
    with store._lock, store._conn() as c:
        row = c.execute(f"SELECT appearance_json FROM {table} WHERE {key}=?", (code,)).fetchone()
    try:
        value = json.loads(row[0]) if row and row[0] else None
    except (ValueError, TypeError):
        value = None
    return {k: value[k] for k in DEFAULT} if valid(value) else dict(DEFAULT)


def save(code, value):
    result = {k: value[k] for k in DEFAULT}
    table, key = ("invites", "code") if code == "LOCAL" else ("users", "uid")
    with store._lock, store._conn() as c:
        c.execute(f"UPDATE {table} SET appearance_json=? WHERE {key}=?", (json.dumps(result), code))
    return result
