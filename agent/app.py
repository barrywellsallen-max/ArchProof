# -*- coding: utf-8 -*-
"""HTTP 接口（FastAPI）。启动：uvicorn agent.app:app --host 0.0.0.0 --port 8000

接口（除 /api/health、/api/auth/login、/api/auth/register、GET /api/auth/secq、/api/auth/reset、/api/auth/logout、/api/logout 外，所有 /api/* 与 /figures/* 都须带登录 Cookie `session_token`，见 access_control）：
- POST  /api/auth/login               用户名 + 密码登录（只登录已有账号，不再自动注册；阶段 5 任务 ①），成功后发放 httpOnly Cookie `session_token`
- POST  /api/auth/register            注册新账号（用户名已被使用 409 username_taken），成功后同样发放登录 Cookie（阶段 5 任务 ①）
- POST  /api/auth/secq                设置或修改密保问题（需已登录）
- GET   /api/auth/secq?username=      查询密保问题（无需登录；不存在或未设密保时返回固定预设问题并计入失败计数）
- POST  /api/auth/reset               凭密保答案重置密码并登录（无需登录）
- POST  /api/auth/password            修改密码（需已登录；临时密码登录后 must_change=1 时无需旧密码）
- POST  /api/auth/logout              退出登录（/api/logout 保留为同一处理的别名）
- GET   /api/me                       当前用户编号、用户名、账号设置状态与今日额度
- POST  /api/session/{id}/resolution  对话的问题解决确认：resolved / partial / unresolved / skipped（5.1 步）
- /api/admin/*                       管理后台接口（管理员账号密码登录，独立 Cookie，见 admin_api.py）
- GET   /api/sessions                 本邀请码的历史对话列表（第 5 步验收整改）
- GET   /api/session/{id}/turns       某个会话每一轮的用户消息与完整回答结果，用于恢复显示（共享项目的图纸窗口每轮多 author，阶段 5 任务 ②）
- GET   /api/projects/{pid}/events    项目操作记录（成员都能看，按时间倒序；阶段 5 任务 ②）
- DELETE /api/session/{id}            软删除会话（列表中不再显示，日志与统计保留）
- POST  /api/chat                     多轮问答（session_id 可省略，省略时新建会话）
- POST  /api/chat/stream              同上，SSE 推送真实阶段进度，最后推送完整结果（第 5 步）
- GET   /api/session/{id}/project     查看项目信息
- PATCH /api/session/{id}/project     修改项目信息（值为 null 的字段删除；{"clear": true} 全部清空；会话不存在时先建立，第 5 步）
- GET   /api/clause                   按规范与条文号取条文（直接调用 get_clause，不经调度模型）
- GET   /api/standards                已收录规范清单（第 5 步）
- POST  /api/drawing/check            图纸自查：上传 DWG 与前提参数，返回 task_id（第 6 步，agent/drawing_api.py）
- GET   /api/drawing/check/{task_id}  图纸自查进度与结果（只能查自己邀请码的任务）
- GET   /api/drawing/rules            图纸自查规则列表、前提选项、限额与隐私说明
- POST  /api/drawing/check/{task_id}/recheck  按修正项重新检查（不计额度，每任务上限 DRAWING_RECHECK_LIMIT 次）
- GET/PATCH /api/session/{sid}/drawing 会话关联的图纸任务（/api/chat 也可带 drawing_task_id）
- GET   /api/drawing/tasks            本邀请码未过期的图纸任务列表（10/22）
- POST  /api/drawing/open             开启图纸核对：新建或关联会话 + 代码排版的开场回答（不调用模型、不计问答额度，10/22）
- /api/library/*                     个人规范库：上传 PDF、处理进度、待确认、查看条文、修改信息、确认可用（只对本人可见，agent/personal_api.py）
- POST  /api/feedback                 点赞 / 点踩 + 可选原因（须带 session_id；同一轮以最后一次评价为准）
- GET   /figures/...                  条文附图、附录截图（静态文件，来自 retrieval_migration/v2/规范库/）
- GET   /api/health                   健康检查（无需登录）
限流（auth.py）：每个邀请码每天 INVITE_DAILY_LIMIT 条消息；全局同时处理 MAX_CONCURRENT_CHATS 个问答请求；登录失败按 IP 限制。
"""
import asyncio
import json
import os
from math import isfinite
from typing import Annotated, Literal
import time
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import mode
mode.enable_local_library_start()
from retrieval import config
from retrieval.clause_tools import get_clause
from retrieval.library import get_library

from . import admin, admin_api, appearance, auth, cancel, check_rules, collab, core, demo, drawing_api, drawing_tools, events, members, memory, personal_api, projects, reg_watch, regbuild_api, render, store, mode, local_api, update_api, version as app_version

mode.app_mode()  # 非法模式在启动时失败，不能意外退回无登录保护的模式。

@asynccontextmanager
async def lifespan(_app):
    """启动时预热：加载规范库与检索索引，避免第一位用户的第一个问题等待加载。"""
    await run_in_threadpool(get_library)
    if config.LIBRARY_MISSING:
        print(config.LIBRARY_MISSING_MESSAGE, flush=True)
    else:
        await run_in_threadpool(tools_warm)
    for n in drawing_api.dev_notices():  # V0.5.1：开发期关闭了额度或删除时在启动日志注明
        print(f"[drawing] 注意：{n}", flush=True)
    drawing_api.start_cleaner()          # 图纸上传残留与过期结果：启动时清理一次，之后每小时一次（保留期为 0 时不删除）
    demo.startup_log()                   # 示例数据包状态提示（无包或校验不过仅打一行日志，不报错）
    personal_api.resume()                # 个人规范库：服务重启前未处理完的文件从断点继续
    if not config.LIBRARY_MISSING:
        reg_watch.start_scheduler()          # 无库时不监测
    yield


def tools_warm():
    from retrieval.qa.pipeline import get_retriever
    get_retriever()


app = FastAPI(title="筑查 API", version="0.5.0", lifespan=lifespan)
FIGURE_DIR = config.LIB_DIR
if config.LIBRARY_MISSING:
    @app.get("/figures/{path:path}")
    def missing_figure(path: str):
        raise HTTPException(404, "规范库未生成")
else:
    app.mount("/figures", StaticFiles(directory=FIGURE_DIR), name="figures")
_started = time.time()
PUBLIC_PATHS = {"/api/health", "/api/auth/login", "/api/auth/register", "/api/auth/reset", "/api/auth/logout", "/api/logout"}

store.init()
auth.init()
admin.init()
drawing_api.init()
personal_api.init()
app.include_router(admin_api.router)
app.include_router(drawing_api.router)
from . import my_rules_api
app.include_router(my_rules_api.router)
app.include_router(personal_api.router)
app.include_router(local_api.router)
app.include_router(regbuild_api.router, include_in_schema=mode.is_local())
app.include_router(update_api.update_router)
app.include_router(update_api.local_update_router, include_in_schema=mode.is_local())


def err(status, code, message, **extra):
    return JSONResponse({"code": code, "detail": message, **extra}, status_code=status)


def owner_management_path(path):
    return path in ('/api/admin/admins', '/api/admin/audit') or path.startswith('/api/admin/admins/')


@app.exception_handler(RequestValidationError)
async def admin_management_validation(request, exc):
    # 新管理接口的校验错误不能回显请求体中的主管理员密码；现有接口保持原返回。
    if owner_management_path(request.url.path):
        return err(400, 'invalid_account', '请求格式不正确')
    return await request_validation_exception_handler(request, exc)


def client_ip(request: Request):
    """nginx 反向代理时取 X-Real-IP（应用端口不对外开放，只有 nginx 能访问）；直连时取连接地址。"""
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


@app.middleware("http")
async def access_control(request: Request, call_next):
    """所有 /api/* 与 /figures/*（公开接口除外）都要带有效的登录 Cookie；账号被停用后立即失效。"""
    path = request.url.path
    if mode.is_local():
        trusted = os.environ.get("LOCAL_TRUST_PROXY") or config.file_env().get("LOCAL_TRUST_PROXY")
        if trusted != "1" and (request.client is None or request.client.host not in ("127.0.0.1", "::1")):
            return err(403, "local_only", "本地模式只允许在本机访问")
        if path in ("/api/login", "/api/logout", "/api/admin", "/admin") or path.startswith(("/api/auth/", "/api/admin/", "/admin/")):
            return err(404, "local_mode", "本地模式没有管理员与邀请码")
        request.state.invite = await run_in_threadpool(auth.get_invite, "LOCAL")
        needs_keys = path in ("/api/chat", "/api/chat/stream", "/api/drawing/check") or (path.startswith("/api/drawing/check/") and path.endswith("/revise"))
        missing_chat = config.LIBRARY_MISSING and path in ("/api/chat", "/api/chat/stream")
        missing_drawing = config.LIBRARY_MISSING and path.startswith('/api/drawing/')
        missing_key = local_api.drawing_keys_missing if missing_drawing else local_api.keys_missing
        if request.method == "POST" and needs_keys and not missing_chat and missing_key():
            return err(400, "keys_missing", "请先在设置中填写 API Key")
        return await call_next(request)
    if path == "/api/local" or path.startswith("/api/local/"):
        return err(404, "not_local_mode", "仅本地模式提供设置")
    if path == "/api/update" or path.startswith("/api/update/"):
        if not admin.ip_allowed(client_ip(request)):
            return err(403, "ip_not_allowed", "当前网络不允许访问管理后台")
        name = await run_in_threadpool(admin.admin_for_token, request.cookies.get(admin.COOKIE_NAME))
        if name is not None:
            info = await run_in_threadpool(admin.account_info, name)
            if info is not None:
                request.state.admin = name
                request.state.admin_role = info['role']
                if info['must_change_password']:
                    return err(403, 'must_change_password', '请先修改临时密码')
                if info['role'] != 'owner':
                    return err(403, 'owner_only', '仅主管理员可操作')
                return await call_next(request)
        invite = await run_in_threadpool(auth.invite_for_token, request.cookies.get(auth.COOKIE_NAME))
        if invite is not None:
            return err(404, "not_found", "接口不存在")
        return err(401, "unauthorized", "请先登录管理后台")
    if path.startswith("/api/admin/"):
        # 管理后台：独立的管理员登录 Cookie，与用户端登录互不相通；可选的来源 IP 限制（.env 的 ADMIN_ALLOWED_IPS）
        if not admin.ip_allowed(client_ip(request)):
            return err(403, "ip_not_allowed", "当前网络不允许访问管理后台")
        if path not in ("/api/admin/login", "/api/admin/status"):
            name = await run_in_threadpool(admin.admin_for_token, request.cookies.get(admin.COOKIE_NAME))
            if name is None:
                return err(401, "unauthorized", "请先登录管理后台")
            request.state.admin = name
            info = await run_in_threadpool(admin.account_info, name)
            if info is None:
                return err(401, "unauthorized", "请先登录管理后台")
            request.state.admin_role = info['role']
            if info['must_change_password'] and path not in ('/api/admin/me', '/api/admin/account', '/api/admin/logout'):
                return err(403, 'must_change_password', '请先修改临时密码')
            if owner_management_path(path) and info['role'] != 'owner':
                return err(403, 'owner_only', '仅主管理员可操作')
        return await call_next(request)
    is_public = path in PUBLIC_PATHS or (path == "/api/auth/secq" and request.method == "GET")
    if (path.startswith("/api/") or path.startswith("/figures/")) and not is_public and path != "/api/login":
        invite = await run_in_threadpool(auth.invite_for_token, request.cookies.get(auth.COOKIE_NAME))
        if invite is None:
            return err(401, "unauthorized", "未登录或登录已过期，请重新登录。")
        request.state.invite = invite
        if path not in ("/api/me", "/api/logout", "/api/health") and not path.startswith("/api/auth/"):
            if invite.get("must_change"):
                return err(428, "must_change", "请先完成账号设置。")
            if invite.get("need_secq"):
                return err(428, "need_secq", "请先完成账号设置。")
    return await call_next(request)


ANCHOR_MAX_POINTS = 500


class AnchorIn(BaseModel):
    """评论标注 / 画笔标注在图上的位置（阶段 3 任务 ④）：坐标是整套图世界坐标（mm，与 /layout 一致）。
    view_id 为空表示画在空白处；thread_id 为空表示新开一条评论，非空表示在这条评论（第一轮的 turn_id）下继续回复（回复沿用该评论的位置）。"""
    view_id: str | None = Field(None, max_length=64)
    x: float = Field(..., allow_inf_nan=False)
    y: float = Field(..., allow_inf_nan=False)
    kind: Literal["point", "stroke"] = "point"
    stroke: list[Annotated[list[float], Field(min_length=2, max_length=2)]] | None = Field(None, max_length=ANCHOR_MAX_POINTS)
    thread_id: int | None = None


class ChatIn(BaseModel):
    session_id: str | None = Field(None, max_length=64)
    message: str = Field(..., min_length=1, max_length=500)
    drawing_task_id: str | None = Field(None, max_length=64)   # 第 6 步：关联图纸自查任务（只能关联自己邀请码的任务）
    # 个人规范库检索范围（10/28）：all 官方 + 个人 / official 仅官方 / personal 仅个人；为空时有可用文件 → all，否则 official
    scope: Literal["all", "official", "personal"] | None = None
    project_id: str | None = Field(None, max_length=64)       # 阶段 2 任务 ②：仅在会话首次创建时生效
    request_id: str | None = None                             # 阶段 2 第 12 节：前端生成的请求编号（[A-Za-z0-9_-]{8,64}）
    regenerate_of: str | None = Field(None, max_length=64)    # 阶段 2 第 12 节：被停止那一轮的 request_id
    anchor: AnchorIn | None = None                            # 阶段 3 任务 ④：评论标注 / 画笔标注的图上位置（只有图纸窗口接受）


class CancelIn(BaseModel):
    request_id: str = ""


class ProjectCreateIn(BaseModel):
    name: str = ""
    description: str = ""
    info: dict = Field(default_factory=dict)


class ProjectPatchIn(BaseModel):
    name: str | None = None
    description: str | None = None
    info: dict | None = None
    base_updated_at: float | None = None        # 阶段 5 任务 ②：改项目信息时页面上项目的 updated_at（冲突检查，可选）


class SessionMoveIn(BaseModel):
    project_id: str = Field(..., min_length=1, max_length=64)
    info_choice: str | None = None


class SessionTitleIn(BaseModel):
    title: str = ""


class DemoResetIn(BaseModel):
    confirm: bool = False


class MemoryCreateIn(BaseModel):
    category: str = ""
    text: str = ""


class MemoryPatchIn(BaseModel):
    category: str | None = None
    text: str | None = None


class MemoryImportConfirmIn(BaseModel):
    token: str = Field(..., min_length=1, max_length=128)
    project_id: str = Field(..., min_length=1, max_length=64)
    ids: list[int] = Field(default_factory=list)


def _resolve_anchor(body: ChatIn, inv, sid, existing):
    """校验并补全评论位置 → (anchor 字典, None) 或 (None, 错误响应)。
    只有图纸窗口（会话已关联图纸，或本次请求带 drawing_task_id）接受；回复沿用评论第一轮的位置；新评论按位置找检查对象写进 anchor["object"]。"""
    a = body.anchor
    task_id = body.drawing_task_id or ((existing or {}).get("state") or {}).get("drawing_task_id")
    if not task_id:
        return None, err(400, "anchor_not_allowed", "只有图纸窗口里的评论才能带图上位置")
    if a.thread_id is not None:
        root = store.thread_root(sid, a.thread_id) if existing is not None else None
        if root is None:
            return None, err(400, "bad_thread", "要回复的评论不存在，或不在这个窗口里")
        return {**root, "thread_id": a.thread_id}, None
    pts = a.stroke or []
    if a.kind == "stroke" and len(pts) < 2:
        return None, err(400, "bad_anchor", "画笔标注至少要有两个点")
    if a.kind == "point" and pts:
        return None, err(400, "bad_anchor", "评论标注（点）不带画笔线条")
    if any(not (isfinite(p[0]) and isfinite(p[1])) for p in pts):
        return None, err(400, "bad_anchor", "画笔线条的坐标必须是有限的数字")
    anchor = {"view_id": a.view_id or None, "x": a.x, "y": a.y, "kind": a.kind}
    if a.kind == "stroke":
        anchor["stroke"] = [[p[0], p[1]] for p in pts]
    try:
        obj = drawing_tools.locate(task_id, inv["code"], anchor)
    except drawing_api.FigureRequestError as e:
        return None, err(e.status, e.code, e.message)
    anchor["object"] = {k: obj[k] for k in ("object_id", "kind", "label", "rule_codes")}
    anchor["view_title"] = obj.get("view_title") or ""
    return anchor, None


def _check_drawing(body, inv):
    if body.drawing_task_id and drawing_api.task_payload(body.drawing_task_id, inv["code"]) is None:
        return err(404, "task_not_found", "没有这个图纸任务，或任务不属于当前邀请码")
    return None


def _check_drawing_window(sid, task_id, inv):
    """同一图纸系列只一个窗口（阶段 2）：本人已有另一个未删除的同系列窗口时，不再把 sid 关联到这份图纸，
    返回 409 drawing_window_exists 并带已有窗口的 session_id；同一会话再次关联、关联同系列新版本照旧。调用前须已核对任务存在。"""
    if not task_id:
        return None
    p = drawing_api.task_payload(task_id, inv["code"])
    if p is None:
        return None
    other = projects.find_other_drawing_session(inv["code"], p.get("series_id") or task_id, sid)
    if other:
        return err(409, "drawing_window_exists", "这份图纸已有对话窗口", session_id=other)
    return None


class FeedbackIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    turn_id: int
    rating: int = Field(..., description="1 = 点赞，-1 = 点踩")
    reason: str = Field("", max_length=500)


class AuthLoginIn(BaseModel):
    username: str = ""
    password: str = ""


class SecqIn(BaseModel):
    question: str = ""
    answer: str = ""


class ResetIn(BaseModel):
    username: str = ""
    answer: str = ""
    new_password: str = ""


class PasswordIn(BaseModel):
    old_password: str | None = ""
    new_password: str = ""


# ---------- 账号与登录（阶段 2；阶段 5 任务 ① 起登录与注册分开） ----------
def _login_ok_response(row):
    inv = auth._user_identity(row)
    resp = JSONResponse({
        "ok": True,
        "created": False,
        "need_secq": inv["need_secq"],
        "must_change": inv["must_change"],
        "uid": inv["uid"],
        "username": inv["username"],
        **auth.quota(inv["uid"]),
    })
    return resp


@app.post("/api/auth/login")
async def auth_login(body: AuthLoginIn, request: Request):
    """只登录已有账号，不再自动注册（阶段 5 任务 ①）：用户名不存在与密码错误一律 401 wrong_credentials。"""
    ip = client_ip(request)
    u = auth.normalize_username(body.username)
    wait = auth.login_limiter.retry_after(ip, u)
    if wait:
        return err(429, "login_locked", f"输错次数过多，请 {max(1, wait // 60)} 分钟后再试", retry_after_s=wait)
    row = await run_in_threadpool(auth.get_user, u)
    if row is None:
        # 账号不存在时也做一次哈希，避免靠响应时间判断
        await run_in_threadpool(admin.verify_password, body.password or "", admin._dummy_hash())
        auth.login_limiter.fail(ip, u)
        return err(401, "wrong_credentials", "用户名或密码不正确")
    ok = await run_in_threadpool(admin.verify_password, body.password or "", row["pw_hash"])
    if not ok:
        auth.login_limiter.fail(ip, u)
        return err(401, "wrong_credentials", "用户名或密码不正确")
    if row["disabled"]:
        return err(403, "account_disabled", "账号已停用，请联系管理员。")
    auth.login_limiter.success(ip, u)
    await run_in_threadpool(auth.touch_user_login, row["uid"])
    await run_in_threadpool(demo.ensure_seeded, row["uid"])
    token = await run_in_threadpool(auth.issue_token, row["uid"])
    resp = _login_ok_response(row)
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=auth.TOKEN_TTL_S, httponly=True, samesite="lax", path="/")
    return resp


@app.post("/api/auth/register")
async def auth_register(body: AuthLoginIn, request: Request):
    """注册新账号（阶段 5 任务 ①）：用户名已被使用 409 username_taken；格式、密码规则、同一 IP 每天注册上限、注册后设置密保沿用原自动注册那一支。"""
    ip = client_ip(request)
    u = auth.normalize_username(body.username)
    try:
        auth.check_username(body.username)
        auth.check_user_password(body.password)
    except ValueError as e:
        return err(400, "invalid_input", str(e))
    existing = await run_in_threadpool(auth.get_user, u)
    if existing is not None:
        return err(409, "username_taken", f"用户名「{existing['username']}」已被使用，请换一个")
    if not auth.register_limiter.allow(ip):
        return err(429, "register_limited", "今天从这个网络注册的账号已达上限，请明天再试或使用已有账号。")
    try:
        inv = await run_in_threadpool(auth.create_user, body.username, body.password)
    except ValueError as e:
        if "已存在" in str(e):      # 并发注册同名：与上面同一返回
            return err(409, "username_taken", f"用户名「{u}」已被使用，请换一个")
        return err(400, "invalid_input", str(e))
    auth.register_limiter.record(ip)
    auth.login_limiter.success(ip, u)
    await run_in_threadpool(demo.ensure_seeded, inv["uid"])
    token = await run_in_threadpool(auth.issue_token, inv["uid"])
    resp = JSONResponse({
        "ok": True,
        "created": True,
        "need_secq": True,
        "must_change": False,
        "uid": inv["uid"],
        "username": inv["username"],
        **auth.quota(inv["uid"]),
    })
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=auth.TOKEN_TTL_S, httponly=True, samesite="lax", path="/")
    return resp


@app.post("/api/auth/secq")
async def auth_set_secq(body: SecqIn, request: Request):
    inv = request.state.invite
    if inv.get("must_change"):
        return err(428, "must_change", "请先完成账号设置。")
    try:
        await run_in_threadpool(auth.set_user_secq, inv["uid"], body.question, body.answer)
    except ValueError as e:
        return err(400, "invalid_secq", str(e))
    return {"ok": True}


@app.get("/api/auth/secq")
async def auth_get_secq(request: Request, username: str = ""):
    ip = client_ip(request)
    u = auth.normalize_username(username)
    if not u:
        return err(400, "invalid_username", "请输入用户名")
    wait = auth.login_limiter.retry_after(ip, u)
    if wait:
        return err(429, "login_locked", f"输错次数过多，请 {max(1, wait // 60)} 分钟后再试", retry_after_s=wait)
    question, exists = await run_in_threadpool(auth.get_user_secq, u)
    if not exists:
        auth.login_limiter.fail(ip, u)
    return {"question": question}


@app.post("/api/auth/reset")
async def auth_reset(body: ResetIn, request: Request):
    ip = client_ip(request)
    u = auth.normalize_username(body.username)
    wait = auth.login_limiter.retry_after(ip, u)
    if wait:
        return err(429, "login_locked", f"输错次数过多，请 {max(1, wait // 60)} 分钟后再试", retry_after_s=wait)
    row = await run_in_threadpool(auth.get_user, u)
    try:
        ans = auth.normalize_secq_answer(body.answer)
    except ValueError:
        ans = ""
    ok = bool(ans) and await run_in_threadpool(admin.verify_password, ans, row["secq_hash"] if (row and row.get("secq_hash")) else admin._dummy_hash())
    if not ans:
        await run_in_threadpool(admin.verify_password, "", admin._dummy_hash())
    if not row or not row.get("secq_hash") or not ok:
        auth.login_limiter.fail(ip, u)
        return err(401, "reset_failed", "用户名或答案不正确。")
    if row.get("disabled"):
        return err(403, "account_disabled", "账号已停用，请联系管理员。")
    try:
        auth.check_user_password(body.new_password)
    except ValueError as e:
        return err(400, "invalid_password", str(e))
    await run_in_threadpool(auth.change_user_password, row["uid"], None, body.new_password, None, True)
    await run_in_threadpool(auth.touch_user_login, row["uid"])
    auth.login_limiter.success(ip, u)
    token = await run_in_threadpool(auth.issue_token, row["uid"])
    resp = JSONResponse({
        "ok": True,
        "uid": row["uid"],
        "username": row["username"],
        "need_secq": False,
        "must_change": False,
        **auth.quota(row["uid"]),
    })
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=auth.TOKEN_TTL_S, httponly=True, samesite="lax", path="/")
    return resp


@app.post("/api/auth/password")
async def auth_password(body: PasswordIn, request: Request):
    inv = request.state.invite
    cur_token = request.cookies.get(auth.COOKIE_NAME)
    updated, code, msg = await run_in_threadpool(auth.change_user_password, inv["uid"], body.old_password or "", body.new_password, cur_token)
    if updated is None:
        return err(401 if code == "wrong_password" else 400, code, msg)
    return {
        "ok": True,
        "uid": updated["uid"],
        "username": updated["username"],
        "must_change": updated["must_change"],
        "need_secq": updated["need_secq"],
    }


@app.post("/api/auth/logout")
@app.post("/api/logout")
async def logout(request: Request):
    token = request.cookies.get(auth.COOKIE_NAME)
    if token:
        await run_in_threadpool(auth.revoke_token, token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@app.put("/api/me/appearance")
def put_appearance(request: Request, body: dict):
    if not appearance.valid(body):
        return err(422, "invalid_appearance", "外观取值不合法")
    return appearance.save(request.state.invite["code"], body)


@app.get("/api/me")
def me(request: Request):
    inv = request.state.invite
    if mode.is_local():
        return {"uid": inv["uid"], "username": None, "mode": "local", "appearance": appearance.get(inv["code"]), **auth.quota(inv["code"])}
    return {
        "uid": inv["uid"],
        "username": inv["username"],
        "appearance": appearance.get(inv["code"]),
        "must_change": bool(inv.get("must_change")),
        "need_secq": bool(inv.get("need_secq")),
        **auth.quota(inv["code"]),
    }


# ---------- 问答 ----------
def _check_session(sid, inv, shared=False):
    """会话属于别的邀请码时拒绝；第 5 步之前建的会话（无归属）不限制。
    阶段 5 任务 ①：项目里的图纸窗口按项目成员共享——shared=True 的接口允许成员访问别人建的图纸窗口，其余接口只认本人的窗口；
    在项目里却访问不了的窗口（别的成员的规范检索窗口、被移除 / 退出后的图纸窗口）一律当作不存在（404），不是项目里的窗口仍是 403。"""
    owner = store.session_owner(sid)
    if owner is None:
        return None
    acc = members.session_access(sid, inv["code"])
    if acc is None:
        if members.session_hidden(sid):
            return err(404, "session_not_found", "窗口不存在")
        return err(403, "forbidden_session", "这个会话不属于当前邀请码")
    if acc == "shared" and not shared:
        return err(404, "session_not_found", "窗口不存在")
    if store.is_deleted(sid):
        return err(404, "session_deleted", "这个会话已删除")
    return None


def _take_quota(inv):
    ok, used = auth.consume(inv["code"])
    if ok:
        return None
    q = auth.quota(inv["code"])
    return err(429, "daily_limit", f"今天的提问次数已用完（每个邀请码每天最多 {q['daily_limit']} 条），北京时间明天零点恢复。",
               **q)


def _prepare_chat_request(body: ChatIn, inv):
    """校验 request_id / 会话 / 图纸 / 位置 / 项目 / 重复请求与重新生成免扣，返回 (sid, pid_for_create, msg, deny_response, anchor)。"""
    if body.request_id is not None and not cancel.valid_request_id(body.request_id):
        return None, None, None, err(400, "invalid_request_id", "request_id 格式不合法"), None
    sid = body.session_id or store.new_session_id()
    existing = store.get_session(sid, create=False) if body.session_id else None
    deny = _check_session(sid, inv, shared=True) or _check_drawing(body, inv) or _check_drawing_window(sid, body.drawing_task_id, inv)
    if deny:
        return None, None, None, deny, None
    if config.LIBRARY_MISSING:
        linked = body.drawing_task_id or (existing or {}).get("drawing_task_id")
        scope_pid = (existing.get("project_id") if existing is not None else ((body.project_id or "").strip() or None)) or None
        pscope = (personal_api.scope_for(inv["code"], body.scope, project_id=scope_pid)
                  if scope_pid else personal_api.scope_for(inv["code"], body.scope))
        if not linked and not pscope.active:
            return None, None, None, err(409, "library_missing", config.LIBRARY_MISSING_MESSAGE), None
        if mode.is_local() and local_api.keys_missing():
            return None, None, None, err(400, "keys_missing", "请先在设置中填写 API Key"), None
    anchor = None
    if body.anchor is not None:
        anchor, deny = _resolve_anchor(body, inv, sid, existing)
        if deny:
            return None, None, None, deny, None
    pid = (body.project_id or "").strip() or None
    if existing is None and pid and projects.get_project(pid, inv["code"]) is None:
        return None, None, None, err(404, "project_not_found", "项目不存在"), None
    msg = body.message.strip()
    rid = body.request_id
    if rid and not cancel.register(rid, inv["code"], sid, msg):
        return None, None, None, err(409, "duplicate_request", "同一请求正在处理或已提交，请勿重复提交"), None
    free = cancel.claim_regenerate(body.regenerate_of, inv["code"], sid, msg)
    if not free and not core.my_rule_comments.enabled(anchor, msg):
        deny = _take_quota(inv)
        if deny:
            if rid:
                cancel.unreserve(rid)
            return None, None, None, deny, None
    pid_for_create = pid if existing is None else None
    return sid, pid_for_create, msg, None, anchor


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    inv = request.state.invite
    sid, pid_for_create, msg, deny, anchor = _prepare_chat_request(body, inv)
    if deny:
        return deny

    def work():
        entered = False
        try:
            entered = auth.gate.enter()
            if not entered:
                return None
            res = core.chat(sid, msg, inv["code"], drawing_task_id=body.drawing_task_id,
                            scope=body.scope, project_id=pid_for_create, request_id=body.request_id, anchor=anchor)
            return {**res, "anchor": anchor} if anchor and isinstance(res, dict) else res     # 评论位置（含后端找到的检查对象）随回答返回，前端据此显示位置
        finally:
            if entered:
                auth.gate.leave()
            if body.request_id:
                cancel.mark_done(body.request_id)

    res = await run_in_threadpool(work)
    if res is None:
        return err(503, "busy", "当前使用人数较多，排队超时，请稍后重试")
    return res


@app.post("/api/chat/cancel")
def cancel_chat_api(body: CancelIn, request: Request):
    inv = request.state.invite
    st = cancel.cancel(body.request_id, inv["code"])
    if st == "not_found":
        return err(404, "request_not_found", "请求不存在或不属于当前用户")
    if st == "already_done":
        return err(409, "already_done", "回答已生成")
    return {"ok": True, "request_id": body.request_id, "cancelled": True}


STAGES = [("understand", "理解问题"), ("retrieve", "检索条文"), ("verify", "核对原文"), ("compose", "生成回答")]
STAGE_KEYS = [k for k, _ in STAGES]


class StageTracker:
    """把流程各阶段的开始信号变成"开始 / 完成 / 跳过"事件；阶段只会向前推进（预执行等并行流程的重复信号被忽略）。"""

    def __init__(self, push):
        self.push = push
        self.cur = -1
        self.t0 = time.time()

    def __call__(self, key):
        if key not in STAGE_KEYS:
            return
        i = STAGE_KEYS.index(key)
        if i <= self.cur:
            return
        if self.cur >= 0:
            self._emit(self.cur, "done")
        for j in range(self.cur + 1, i):
            self._emit(j, "skipped")
        self.cur = i
        self._emit(i, "start")

    def finish(self):
        if self.cur >= 0:
            self._emit(self.cur, "done")
            self.cur = len(STAGE_KEYS)

    def _emit(self, i, status):
        self.push("stage", {"stage": STAGE_KEYS[i], "label": STAGES[i][1], "status": status,
                            "elapsed_s": round(time.time() - self.t0, 1)})


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_tasks = set()


@app.post("/api/chat/stream")
async def chat_stream(body: ChatIn, request: Request):
    """SSE：accepted → [queued → started] → stage（理解问题 / 检索条文 / 核对原文 / 生成回答，按实际进展推送）→ result；失败推送 error。"""
    inv = request.state.invite
    sid, pid_for_create, msg, deny, anchor = _prepare_chat_request(body, inv)
    if deny:
        return deny
    loop = asyncio.get_running_loop()
    q = asyncio.Queue()

    def push(event, data):
        loop.call_soon_threadsafe(q.put_nowait, (event, data))

    tracker = StageTracker(push)

    def work():
        got = False
        try:
            got = auth.gate.enter(on_wait=lambda pos: push("queued", {"position": pos, "message": "当前使用人数较多，请稍候"}))
            if not got:
                push("error", {"code": "busy", "message": "当前使用人数较多，排队超时，请稍后重试"})
                return
            push("started", {})
            res = core.chat(sid, msg, inv["code"], on_stage=tracker, drawing_task_id=body.drawing_task_id,
                            scope=body.scope, project_id=pid_for_create, request_id=body.request_id, anchor=anchor)
            tracker.finish()
            if anchor and not res.get("cancelled"):
                res = {**res, "anchor": anchor}
            if res.get("cancelled"):
                push("cancelled", {"session_id": sid, "request_id": body.request_id})
            else:
                push("result", res)
        except Exception as e:      # 兜底：不让连接无声中断；细节只写日志，不返回给用户
            push("error", {"code": "server_error", "message": "这一轮处理出错，请稍后重试"})
            print(f"[chat/stream] {type(e).__name__}: {str(e)[:200]}")
        finally:
            if got:
                auth.gate.leave()
            if body.request_id:
                cancel.mark_done(body.request_id)
            push(None, None)

    task = asyncio.ensure_future(run_in_threadpool(work))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)

    async def events():
        yield sse("accepted", {"session_id": sid, **auth.quota(inv["code"])})
        while True:
            try:
                event, data = await asyncio.wait_for(q.get(), 15)
            except asyncio.TimeoutError:
                yield ": ping\n\n"            # 保活，避免反向代理在长时间无输出时断开
                continue
            if event is None:
                return
            yield sse(event, data)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- 历史对话（第 5 步验收整改） ----------
@app.get("/api/sessions")
def sessions(request: Request):
    """本邀请码的会话列表（不含已删除、没有任何一轮的），按最后更新时间倒序。标题 = 第一条用户消息的前 30 字。"""
    code = request.state.invite["code"]
    items = store.list_sessions(code)
    ok = members.visible_session_ids(code, [x["id"] for x in items])       # 被移除 / 退出项目的成员看不到自己上传的图纸窗口
    return {"sessions": [x for x in items if x["id"] in ok]}


def _turn_item(t, code, project_id=None):
    """恢复显示用的一轮（/turns 与 /comments 共用）。个人规范库（10/28）：引用的上传文件已删除时，引用卡片标注"来源文件已删除"、不再提供原文与截图。"""
    result = (personal_api.mark_deleted_sources(t["result"], code, project_id=project_id)
              if project_id else personal_api.mark_deleted_sources(t["result"], code))
    return {"turn_id": t["id"], "turn_index": t["idx"], "created_at": t["created_at"], "user_message": t["user_message"],
            "answer": t["answer"], "answer_mode": t["answer_mode"], "result": result, "legacy": t["result"] is None,
            "feedback": ({"rating": t["feedback"], "reason": t["feedback_reason"] or ""} if t["feedback"] is not None else None)}


def _decorate_turn_items(sid, s, items, code):
    """阶段 5 任务 ②：只在"有其他成员的项目里的图纸窗口"里，每轮多 author {uid, username}（发言人，Agent 的回复归提问的人）；
    别人的轮次里存的"你"指的是发言人，换成他的用户名。账号被停用 / 改名按当前用户名显示，查不到时 username 为空串。
    单成员项目、规范检索窗口、不在项目里的窗口原样（返回体逐字节不变）。"""
    if not s or not collab.shared_drawing_window(s):
        return
    speakers = store.turn_speakers(sid)
    names = collab.names_for(set(speakers.values()))
    for it in items:
        spk = speakers.get(it["turn_id"], "")
        it["author"] = collab.author_of(spk, names)
        if spk and spk != code:
            it["answer"] = collab.other_voice(it["answer"], spk, code, names)
            it["result"] = collab.other_voice(it["result"], spk, code, names)
            rule = (it["result"] or {}).get("my_rule")
            if rule and core.my_rule_comments.MEMBER_MESSAGE in rule.get("message", ""):
                old = core.my_rule_comments.MEMBER_MESSAGE
                speaker = collab.display_name(spk, names)
                message = f"{speaker} 不是这个项目的所有者，这条规则不会在本项目生效，可由 {speaker} 在「我的规则」里打开'应用到全局图纸自查'用于自己的其他图纸"
                rule["message"] = rule["message"].replace(old, message)
                it["answer"] = it["answer"].replace(old, message)
                result = it["result"]
                result["answer"] = result["answer"].replace(old, message)
                if result.get("structured") and "text" in result["structured"]:
                    result["structured"]["text"] = result["structured"]["text"].replace(old, message)


@app.get("/api/session/{sid}/turns")
def session_turns(sid: str, request: Request):
    """会话每一轮的用户消息与完整回答结果（与 /api/chat 的返回结构相同），用于恢复显示。
    早期记录（第 5 步验收整改之前）没有完整结果：result 为 null、legacy 为 true，只有纯文本 answer。"""
    if store.session_owner(sid) is None:
        raise HTTPException(404, "会话不存在")
    deny = _check_session(sid, request.state.invite, shared=True)
    if deny:
        return deny
    s = store.get_session(sid, create=False)
    pid = (s or {}).get("project_id") or None
    turns = [_turn_item(t, request.state.invite["code"], project_id=pid) for t in store.turns_for_restore(sid)]
    _decorate_turn_items(sid, s, turns, request.state.invite["code"])
    ap = projects.active_project_for_session(s)
    return {"session_id": sid, "project_info": ap["info"] if ap else s["project"], "turns": turns,
            "resolution": store.get_resolution(sid)[0]}


@app.get("/api/session/{sid}/comments")
def session_comments(sid: str, request: Request):
    """图纸窗口的全部评论串（阶段 3 任务 ④）：[{thread_id, anchor, created_at, turns: [{turn_id, turn_index, created_at, user_message, answer,
    answer_mode, result, legacy, feedback}]}]（每轮字段与 /turns 相同）。只含本人未删除窗口里没有被停止的轮次（被停止的在 cancelled_turns，不出现）。"""
    if store.session_owner(sid) is None:
        raise HTTPException(404, "会话不存在")
    inv = request.state.invite
    deny = _check_session(sid, inv, shared=True)
    if deny:
        return deny
    from . import apply_change
    s = store.get_session(sid, create=False)
    pid = (s or {}).get("project_id") or None
    threads = apply_change.load_decorated_comment_threads(sid, inv["code"], lambda t, c: _turn_item(t, c, project_id=pid))
    _decorate_turn_items(sid, s, [t for th in threads for t in th["turns"]], inv["code"])
    check_rules.annotate_comment_proposals(sid, threads, inv["code"])
    return {"session_id": sid, "threads": threads}


@app.delete("/api/session/{sid}/comments/{thread_id}")
def delete_comment_thread(sid: str, thread_id: int, request: Request):
    """软删除一条图上评论串（V0.10 第五节、第 76 条 A）：第一轮及回复从画布与 /comments 移除，不退问答次数，后台保留并标已删除。
    评论作者本人可删；共享项目里项目所有者也可删；其他人返回 403 owner_only。"""
    if store.session_owner(sid) is None:
        return err(404, "session_not_found", "窗口不存在")
    inv = request.state.invite
    deny = _check_session(sid, inv, shared=True)
    if deny:
        return deny
    info = store.comment_thread_info(sid, thread_id)
    if not info or info["deleted"]:
        return err(404, "comment_not_found", "没有找到这条评论")
    s = store.get_session(sid, create=False)
    is_owner = False
    if s and s.get("project_id"):
        with store._lock, store._conn() as c:
            is_owner = members.access_in_conn(c, inv["code"], s["project_id"]) == "owner"
    author = info["author"]
    if author and author != inv["code"] and not is_owner:
        return err(403, "owner_only", "只有评论作者或项目所有者可以删除评论")
    store.soft_delete_comment_thread(sid, thread_id)
    return {"ok": True, "thread_id": thread_id}


@app.get("/api/drawing/window/{task_id}")
def drawing_window(task_id: str, request: Request):
    """这份图纸（按图纸系列）所在的图纸窗口编号；还没有窗口时 session_id 为 null（第一次评论时由 /api/chat 带 drawing_task_id 新建）。"""
    inv = request.state.invite
    p = drawing_api.task_payload(task_id, inv["code"])
    if p is None:
        return err(404, "task_not_found", "没有这个图纸任务，或任务不属于当前邀请码")
    return {"task_id": task_id, "session_id": projects.find_drawing_session(inv["code"], p.get("series_id") or task_id)}


class ResolutionIn(BaseModel):
    value: str


@app.post("/api/session/{sid}/resolution")
def set_resolution(sid: str, body: ResolutionIn, request: Request):
    """对话的问题解决确认（已解决 / 部分解决 / 未解决 / 跳过）。只能确认本邀请码的会话；对话至少要有一轮回答；
    修改时保留历史（resolutions 表），以最后一次为准。"""
    if body.value not in store.RESOLUTIONS:
        raise HTTPException(422, "value 只能是 " + " / ".join(store.RESOLUTIONS))
    if store.session_owner(sid) is None:
        raise HTTPException(404, "会话不存在")
    deny = _check_session(sid, request.state.invite)
    if deny:
        return deny
    if store.count_turns(sid) == 0:
        return err(409, "no_answer", "这个对话还没有回答，无需确认")
    at = store.set_resolution(sid, body.value)
    return {"ok": True, "resolution": body.value, "resolution_at": at}


@app.delete("/api/session/{sid}")
def delete_session(sid: str, request: Request):
    """软删除：列表中不再显示，日志与统计保留；图纸窗口一并按系列立即清除结果与文件。"""
    if store.session_owner(sid) is None:
        raise HTTPException(404, "会话不存在")
    inv = request.state.invite
    if members.session_access(sid, inv["code"]) == "shared":
        # 共享的图纸窗口：项目所有者，或这个系列第 1 版的上传人才能删除
        s0 = store.get_session(sid, create=False)
        with store._lock, store._conn() as c:
            role = members.access_in_conn(c, inv["code"], s0.get("project_id"))
            first = members.first_uploader_in_conn(c, s0.get("drawing_series_id"))
        if role != "owner" and first != inv["code"]:
            return err(403, "owner_only", "只有项目所有者或这份图纸的上传人可以删除图纸窗口")
        if store.is_deleted(sid):
            return err(404, "session_deleted", "这个会话已删除")
    else:
        deny = _check_session(sid, inv)
        if deny:
            return deny
    s = store.get_session(sid, create=False)
    del_event = None
    if s and s.get("kind") == "drawing" and s.get("drawing_series_id"):
        with store._lock, store._conn() as c:        # 先记下图纸名与项目（清除之后就查不到了）；清除成功才写操作记录
            frow = c.execute("SELECT file_name FROM drawing_tasks WHERE COALESCE(series_id, task_id)=? ORDER BY revision DESC, created_at DESC LIMIT 1",
                             (s["drawing_series_id"],)).fetchone()
            pid_ev = members.project_of_series_in_conn(c, s["drawing_series_id"])
        if pid_ev:
            fname = (frow["file_name"] if frow else "") or s.get("title") or "图纸"
            del_event = (pid_ev, f"删除图纸窗口《{fname}》", {"series_id": s["drawing_series_id"], "file_name": fname})
        st, _ = drawing_api.purge_series(s["drawing_series_id"], inv["code"])
        if st == "running":
            return err(409, "drawing_running", "这个窗口的图纸还在检查中，请等检查结束后再删除。")
    store.delete_session(sid)
    if del_event:
        events.record(del_event[0], inv["code"], "drawing_delete", del_event[1], del_event[2], series_id=del_event[2]["series_id"])
    if s and s.get("project_id"):
        projects.touch_project(s["project_id"])
    memory.delete_session_memories(sid, inv["code"])
    return {"ok": True}


# ---------- 项目与左栏（阶段 2 任务 ②） ----------
@app.get("/api/sidebar")
def get_sidebar(request: Request):
    uid = request.state.invite["code"]
    demo.ensure_seeded(uid)
    return projects.sidebar(uid)


@app.post("/api/projects")
def create_project_api(body: ProjectCreateIn, request: Request):
    try:
        return projects.create_project(request.state.invite["code"], body.name, body.description, body.info)
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.get("/api/projects/{project_id}")
def get_project_api(project_id: str, request: Request):
    d = projects.project_detail(project_id, request.state.invite["code"])
    if d is None:
        return err(404, "project_not_found", "项目不存在")
    return d


@app.patch("/api/projects/{project_id}")
def patch_project_api(project_id: str, body: ProjectPatchIn, request: Request):
    fields = body.model_fields_set
    if "name" in fields and body.name is None:
        return err(400, "invalid_input", "项目名称需为 1–40 个字")
    try:
        updated = projects.update_project(
            project_id,
            request.state.invite["code"],
            name=body.name if "name" in fields else None,
            description=(body.description or "") if "description" in fields else None,
            info=body.info,
            update_info=("info" in fields and body.info is not None),
            base_updated_at=body.base_updated_at,
        )
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)
    if updated is None:
        return err(404, "project_not_found", "项目不存在")
    return updated


@app.get("/api/projects/{project_id}/events")
def list_project_events_api(project_id: str, request: Request, uid: str = "", series_id: str = "", before: str = "", limit: int = events.DEFAULT_LIMIT):
    """项目操作记录：成员都能看（非成员 404），按时间倒序；uid / series_id 筛选，before = 上一页最后一条的 id。本地单用户模式没有。"""
    deny = _members_unavailable()
    if deny:
        return deny
    out = events.list_events(project_id, request.state.invite["code"], uid=uid or None, series_id=series_id or None, before=before or None, limit=limit)
    if out is None:
        return err(404, "project_not_found", "项目不存在")
    return out


@app.delete("/api/projects/{project_id}")
def delete_project_api(project_id: str, request: Request):
    try:
        res = projects.delete_project(project_id, request.state.invite["code"])
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)
    if res is None:
        return err(404, "project_not_found", "项目不存在")
    return res


@app.post("/api/projects/{project_id}/demo/reset")
def reset_demo_project_api(project_id: str, request: Request, body: DemoResetIn | None = None):
    if mode.is_local():
        return err(404, "not_available", "本地单用户模式没有示例项目")
    try:
        new_pid = demo.reset_demo_project(project_id, request.state.invite["code"], confirm=bool(body and body.confirm))
    except demo.DemoError as e:
        return err(e.status, e.code, e.message, **e.extra)
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return {"ok": True, "project_id": new_pid}


class MemberAddIn(BaseModel):
    username: str = ""


def _members_unavailable():
    if mode.is_local():
        return err(404, "not_available", "本地单用户模式没有项目成员")
    return None


@app.get("/api/projects/{project_id}/members")
def list_members_api(project_id: str, request: Request):
    deny = _members_unavailable()
    if deny:
        return deny
    items = members.list_members(project_id, request.state.invite["code"])
    if items is None:
        return err(404, "project_not_found", "项目不存在")
    return {"members": items, "limit": members.MEMBER_LIMIT}


@app.post("/api/projects/{project_id}/members")
def add_member_api(project_id: str, body: MemberAddIn, request: Request):
    deny = _members_unavailable()
    if deny:
        return deny
    try:
        return {"ok": True, "member": members.add_member(project_id, request.state.invite["code"], body.username)}
    except members.MemberError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.delete("/api/projects/{project_id}/members/{uid}")
def remove_member_api(project_id: str, uid: str, request: Request):
    deny = _members_unavailable()
    if deny:
        return deny
    try:
        return members.remove_member(project_id, request.state.invite["code"], uid)
    except members.MemberError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.post("/api/projects/{project_id}/leave")
def leave_project_api(project_id: str, request: Request):
    deny = _members_unavailable()
    if deny:
        return deny
    try:
        return members.leave(project_id, request.state.invite["code"])
    except members.MemberError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.patch("/api/session/{sid}")
def move_session_api(sid: str, body: SessionMoveIn, request: Request):
    try:
        return projects.move_session_to_project(sid, request.state.invite["code"], body.project_id, body.info_choice)
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.patch("/api/session/{sid}/title")
def rename_session_api(sid: str, body: SessionTitleIn, request: Request):
    try:
        return projects.rename_session(sid, request.state.invite["code"], body.title)
    except projects.ProjectError as e:
        return err(e.status, e.code, e.message, **e.extra)


# ---------- 记忆（阶段 2 任务 ③） ----------
def _truthy_flag(v: str) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes")


@app.get("/api/projects/{project_id}/check-rules")
def list_project_check_rules_api(project_id: str, request: Request):
    try:
        return check_rules.list_project_rules(project_id, request.state.invite["code"])
    except check_rules.CheckRuleError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.get("/api/projects/{project_id}/memories")
def list_project_memories_api(project_id: str, request: Request, include_forgotten: str = ""):
    try:
        items = memory.list_project_memories(project_id, request.state.invite["code"], include_forgotten=_truthy_flag(include_forgotten))
        return {"memories": items}
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.post("/api/projects/{project_id}/memories")
def create_project_memory_api(project_id: str, body: MemoryCreateIn, request: Request):
    try:
        return memory.add_project_memory(project_id, request.state.invite["code"], body.category, body.text)
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.get("/api/projects/{project_id}/memories/export")
def export_project_memories_api(project_id: str, request: Request):
    inv = request.state.invite
    exported_by = inv.get("username") or ("local" if inv.get("code") == "LOCAL" else inv.get("uid") or inv.get("code") or "")
    try:
        filename, content = memory.export_project_memories(project_id, inv["code"], exported_by)
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return Response(
        content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=memories.md; filename*=UTF-8''" + quote(filename)},
    )


@app.get("/api/session/{sid}/memories")
def list_session_memories_api(sid: str, request: Request, include_forgotten: str = ""):
    try:
        items = memory.list_session_memories(sid, request.state.invite["code"], include_forgotten=_truthy_flag(include_forgotten))
        return {"memories": items}
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.post("/api/session/{sid}/memories")
def create_session_memory_api(sid: str, body: MemoryCreateIn, request: Request):
    try:
        return memory.add_session_memory(sid, request.state.invite["code"], body.category, body.text)
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.get("/api/memories/export-all")
def export_all_memories_api(request: Request):
    inv = request.state.invite
    exported_by = inv.get("username") or ("local" if inv.get("code") == "LOCAL" else inv.get("uid") or inv.get("code") or "")
    try:
        filename, data = memory.export_all_project_memories(inv["code"], exported_by)
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=memories.zip; filename*=UTF-8''" + quote(filename)},
    )


@app.post("/api/memories/import")
async def import_memories_api(request: Request, file: UploadFile = File(...)):
    raw = await file.read(memory.IMPORT_MAX_BYTES + 1)
    try:
        return memory.preview_import(request.state.invite["code"], raw, file_name=file.filename or "")
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.post("/api/memories/import/confirm")
def confirm_import_memories_api(body: MemoryImportConfirmIn, request: Request):
    try:
        return memory.confirm_import(request.state.invite["code"], body.token, body.project_id, body.ids)
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.patch("/api/memories/{memory_id}")
def patch_memory_api(memory_id: str, body: MemoryPatchIn, request: Request):
    fields = body.model_fields_set
    if "category" in fields and body.category is None:
        return err(400, "invalid_input", "类别只能是：项目事实、检查范围、回答偏好")
    if "text" in fields and body.text is None:
        return err(400, "invalid_input", f"记忆内容需为 {memory.TEXT_MIN_LEN}–{memory.TEXT_MAX_LEN} 个字")
    try:
        return memory.update_memory(
            memory_id,
            request.state.invite["code"],
            category=body.category if "category" in fields else None,
            text=body.text if "text" in fields else None,
        )
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


@app.delete("/api/memories/{memory_id}")
def delete_memory_api(memory_id: str, request: Request):
    try:
        return memory.forget_memory(memory_id, request.state.invite["code"])
    except memory.MemoryStoreError as e:
        return err(e.status, e.code, e.message, **e.extra)


# ---------- 项目信息 ----------
@app.get("/api/session/{sid}/project")
def get_project(sid: str, request: Request):
    s = store.get_session(sid, create=False)
    if s is None:
        raise HTTPException(404, "会话不存在")
    deny = _check_session(sid, request.state.invite, shared=True)
    if deny:
        return deny
    ap = projects.active_project_for_session(s)
    return {"session_id": sid, "project_info": ap["info"] if ap else s["project"]}


@app.patch("/api/session/{sid}/project")
def patch_project(sid: str, patch: dict, request: Request):
    inv = request.state.invite
    deny = _check_session(sid, inv, shared=True)
    if deny:
        return deny
    s = store.get_session(sid, owner=inv["code"])    # 会话还不存在时先建一个：允许在第一条消息之前填写项目信息
    base_updated_at = None
    if isinstance(patch, dict) and "base_updated_at" in patch:      # 阶段 5 任务 ②：冲突检查用，不是项目信息字段
        base_updated_at = patch["base_updated_at"]
        patch = {k: v for k, v in patch.items() if k != "base_updated_at"}
    ap = projects.active_project_for_session(s)
    if ap:
        try:
            info, changes = projects.patch_project_info(ap["id"], inv["code"], patch, base_updated_at=base_updated_at)
        except projects.ProjectError as e:
            return err(e.status, e.code, e.message, **e.extra)
        return {"session_id": sid, "project_info": info, "project_updates": changes}
    if patch.get("clear"):
        patch = {k: None for k in store.get_session(sid)["project"]}
    info, changes = core.update_project(sid, patch)
    return {"session_id": sid, "project_info": info, "project_updates": changes}


class DrawingLinkIn(BaseModel):
    drawing_task_id: str | None = Field(None, max_length=64)


@app.get("/api/session/{sid}/drawing")
def get_session_drawing(sid: str, request: Request):
    inv = request.state.invite
    deny = _check_session(sid, inv, shared=True)
    if deny:
        return deny
    s = store.get_session(sid, create=False)
    return {"session_id": sid, "drawing_task_id": ((s or {}).get("state") or {}).get("drawing_task_id")}


@app.patch("/api/session/{sid}/drawing")
def patch_session_drawing(sid: str, body: DrawingLinkIn, request: Request):
    """会话关联 / 取消关联图纸自查任务（第 6 步）；只能关联自己邀请码的任务。drawing_task_id 为空表示取消关联。"""
    inv = request.state.invite
    deny = _check_session(sid, inv) or _check_drawing(body, inv) or _check_drawing_window(sid, body.drawing_task_id, inv)
    if deny:
        return deny
    s = store.get_session(sid, owner=inv["code"])
    drawing_tools.link(s, body.drawing_task_id, inv["code"])
    if not body.drawing_task_id and (s["state"].get("pending") or {}).get("type") in core.DRAWING_PENDING:
        s["state"].pop("pending", None)        # 取消关联时，待确认的图纸修正一并作废
    store.save_session(s)
    return {"session_id": sid, "drawing_task_id": s["state"].get("drawing_task_id")}


# ---------- 条文与规范清单 ----------
class DrawingOpenIn(BaseModel):
    drawing_task_id: str = Field(..., min_length=1, max_length=64)
    session_id: str | None = Field(None, max_length=64)       # 省略时新建会话


@app.post("/api/drawing/open")
def open_drawing(body: DrawingOpenIn, request: Request):
    """开启图纸核对（10/22）：新建或复用同系列会话 + 一条由代码排版的助手开场回答（识别信息与问题清单摘要），写入会话历史。
    不调用调度模型，不计入问答额度。任务须属于本邀请码、已完成且未过期。"""
    inv = request.state.invite
    if body.session_id:
        deny = _check_session(body.session_id, inv, shared=True)
        if deny:
            return deny
    deny = _check_drawing(body, inv)
    if deny:
        return deny
    p = drawing_api.task_payload(body.drawing_task_id, inv["code"])
    if p["status"] == "expired":
        return err(410, "expired", p.get("detail") or f"{drawing_api.files_gone_reason(subject='图纸')}，请重新上传")
    if p["status"] != "done":
        return err(409, "not_done", "图纸检查尚未完成，完成后再与助手核对", status=p["status"])
    deny = _check_drawing_window(body.session_id, body.drawing_task_id, inv) if body.session_id else None
    if deny:
        return deny
    sid = body.session_id or projects.find_drawing_session(inv["code"], p["series_id"]) or store.new_session_id()
    return core.open_drawing(sid, inv["code"], body.drawing_task_id)


@app.get("/api/clause")
def clause(standard: str, clause_id: str, request: Request, scope: str | None = None, session_id: str | None = None):
    """条文直查。scope（个人规范库，10/28）：all / official / personal，为空时有可用文件 → all；
    编号只在本人上传或当前项目窗口共享的文件中存在时返回个人库条文（tier = personal）。
    session_id 可选，由服务端核对访问权限并从会话行取所属项目，不接受前端直接传 project_id。"""
    if scope is not None and scope not in ("all", "official", "personal"):
        return err(422, "invalid_scope", "scope 只能是 all、official、personal")
    inv = request.state.invite
    scope_pid = None
    if session_id:
        deny = _check_session(session_id, inv, shared=True)
        if deny:
            return deny
        s = store.get_session(session_id, create=False)
        if s:
            scope_pid = s.get("project_id") or None
    personal = (personal_api.scope_for(inv["code"], scope, project_id=scope_pid)
                if scope_pid else personal_api.scope_for(inv["code"], scope))
    r = get_clause(standard, clause_id, personal=personal)
    return {**r, "figure_urls": [render.figure_url(p) for p in r["figures"]], "answer": render.render_clause(r)}


@app.get("/api/standards")
def standards():
    """已收录规范清单（来自规范清单.json）：名称、编号、状态、实施日期、是否整本废止、是否参与问答检索、部分废止信息。"""
    if config.LIBRARY_MISSING:
        return {"count": 0, "standards": []}
    from retrieval.library import code_key
    notices_by_num, last_checked_at = reg_watch.standards_notices()
    out = []
    for c in get_library().catalog:
        dep = c.get("废止信息") or {}
        whole = c["状态"] == "已废止" or dep.get("范围") == "整本"
        partial = None if whole or not dep else {"by": dep.get("被哪本规范废止", ""), "since": dep.get("自何日起", ""),
                                                  "count": dep.get("废止条款数", 0)}
        item = {"code": c["规范编号"], "name": c["规范名称"], "status": c["状态"], "effective_date": c.get("实施日期", ""),
                "whole_abolished": whole, "qa_enabled": bool(c.get("是否参与问答检索", True)),
                "partial_deprecation": partial}
        notice = notices_by_num.get(code_key(c["规范编号"])[0])
        if notice is not None:
            item["notice"] = notice
        out.append(item)
    res = {"count": len(out), "standards": out}
    if last_checked_at is not None:
        res["last_checked_at"] = last_checked_at
    return res


@app.post("/api/reg-notices/{notice_id}/dismiss")
def dismiss_reg_notice(notice_id: int):
    """本地单用户模式：标记该规范时效提醒已处理，不再提示（在线模式返回 404 not_available）。"""
    if not mode.is_local():
        return err(404, "not_available", "仅本地单用户模式提供此功能")
    try:
        notice = reg_watch.transition_notice(notice_id, "dismiss", "local")
    except reg_watch.NoticeError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return {"ok": True, "id": notice["id"], "status": notice["status"]}


# ---------- 反馈与健康检查 ----------
@app.post("/api/feedback")
def feedback(body: FeedbackIn, request: Request):
    if body.rating not in (1, -1):
        raise HTTPException(422, "rating 只能是 1 或 -1")
    code = request.state.invite["code"]
    owner = store.session_owner(body.session_id)
    if owner is not None:
        acc = members.session_access(body.session_id, code)
        if acc is None:
            if members.session_hidden(body.session_id):
                return err(404, "session_not_found", "窗口不存在")
            return err(403, "forbidden_session", "这个会话不属于当前邀请码")
        if acc == "shared" and members.turn_speaker(body.turn_id) != code:
            raise HTTPException(404, "turn_id 不存在")      # 共享图纸窗口里只能评价自己的回答
    status, fid = store.add_feedback(body.session_id, body.turn_id, body.rating, body.reason.strip())
    if status == "turn_not_found":
        raise HTTPException(404, "turn_id 不存在")
    if status == "wrong_session":
        raise HTTPException(403, "该轮不属于这个会话")
    return {"ok": True, "feedback_id": fid}


@app.get("/api/health")
def health():
    lib = get_library()
    out = {"status": "ok", "version": app_version.VERSION, "uptime_s": round(time.time() - _started), "data_version": config.DATA_VERSION,
           "standards": len(lib.catalog), "records": len(lib.records), "regulations": lib.regulations}
    # V0.5.1：图纸额度与删除两组开关（true = 上线值）；有关闭的开关时 notices 写明（如"图纸与结果不自动删除（仅限开发）"）
    out["drawing"] = drawing_api.dev_flags()
    out.update(mode=mode.app_mode(), **local_api.key_status())
    if config.LIBRARY_MISSING:
        out['drawing_keys_missing'] = local_api.drawing_keys_missing()
        out['library_build_command'] = config.LIBRARY_BUILD_COMMAND
    if mode.is_local():
        update_api.cleanup_on_healthy(out)
    return out


# API 与条文附图先注册；前端只在本地模式提供，未知 API 不退回 index.html。
if mode.is_local() and (config.ROOT / "web" / "dist" / "index.html").is_file():
    from fastapi.responses import FileResponse

    _dist = config.ROOT / "web" / "dist"
    if (_dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="local-assets")

    @app.get("/{path:path}", include_in_schema=False)
    def local_frontend(path: str):
        if path == "api" or path.startswith("api/") or path == "figures" or path.startswith("figures/"):
            return err(404, "not_found", "接口不存在")
        return FileResponse(_dist / "index.html")
