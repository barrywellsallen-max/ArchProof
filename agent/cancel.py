# -*- coding: utf-8 -*-
"""进程内问答请求登记、停止生成标记与重新生成免扣额度校验（阶段 2 第 12 节）。

uvicorn 为单进程部署，登记信息保留在内存中，TTL 为 1 小时：
- request_id 仅接受 [A-Za-z0-9_-]{8,64}；
- 同一 request_id 在有效期内重复提交返回 409 duplicate_request；
- POST /api/chat/cancel 标记 cancelled=True（未注册或非本人返回 404，已结束返回 409 already_done）；
- 重新生成（regenerate_of）满足同一用户、同一窗口、问题文字相同、确已停止、尚未使用时免扣额度一次。
"""
import re
import threading
import time

TTL_S = 3600
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

_lock = threading.Lock()
_requests: dict[str, dict] = {}


def valid_request_id(request_id):
    return isinstance(request_id, str) and bool(REQUEST_ID_RE.fullmatch(request_id))


def _purge_expired_locked(now=None):
    now = time.time() if now is None else now
    expired = [rid for rid, entry in _requests.items() if now - entry["created_at"] >= TTL_S]
    for rid in expired:
        _requests.pop(rid, None)


def register(request_id, owner, session_id, message):
    """登记新请求。若 request_id 在有效期内已存在返回 False（duplicate_request），否则登记并返回 True。"""
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        if request_id in _requests:
            return False
        _requests[request_id] = {
            "owner": owner,
            "session_id": session_id,
            "message": message,
            "cancelled": False,
            "used": False,
            "done": False,
            "created_at": now,
        }
        return True


def unreserve(request_id):
    """请求在进入执行前被前置校验（如额度不足）拒绝时撤回登记。"""
    if not request_id:
        return
    with _lock:
        _requests.pop(request_id, None)


def cancel(request_id, owner):
    """尝试停止本人的未结束请求。返回 'ok' | 'not_found' | 'already_done'。"""
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        entry = _requests.get(request_id)
        if not entry or entry["owner"] != owner:
            return "not_found"
        if entry["done"]:
            return "already_done"
        entry["cancelled"] = True
        return "ok"


def mark_done(request_id):
    if not request_id:
        return
    with _lock:
        entry = _requests.get(request_id)
        if entry is not None:
            entry["done"] = True


def is_cancelled(request_id):
    if not request_id:
        return False
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        entry = _requests.get(request_id)
        return bool(entry and entry["cancelled"])


def claim_regenerate(regenerate_of, owner, session_id, message):
    """校验是否满足重新生成免扣条件；满足则原子标记 used=True 并返回 True，否则返回 False（不报错）。"""
    if not regenerate_of:
        return False
    now = time.time()
    with _lock:
        _purge_expired_locked(now)
        entry = _requests.get(regenerate_of)
        if not entry:
            return False
        if (
            entry["owner"] != owner
            or entry["session_id"] != session_id
            or entry["message"] != message
            or not entry["cancelled"]
            or entry["used"]
        ):
            return False
        entry["used"] = True
        return True


def get_entry(request_id):
    """只读副本（供测试核对）。"""
    with _lock:
        _purge_expired_locked()
        e = _requests.get(request_id)
        return dict(e) if e else None


def clear():
    with _lock:
        _requests.clear()
