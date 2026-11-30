# -*- coding: utf-8 -*-
"""管理后台接口 /api/admin/*（阶段 2 任务 ⑥：账号制，旧邀请码数据归档不显示）。只做查看与用户账号管理；不提供修改提示词、配置、回答内容的功能。

除 /api/admin/login 外都要带管理员登录 Cookie（见 app.py 的 access_control）。查询一律分页、限制单次条数。
"""
import io
import re
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import admin, admin_stats, auth, reg_watch

router = APIRouter(prefix="/api/admin")


class ManageAdminIn(BaseModel):
    username: str = ''
    owner_password: str = ''


def owner_guard(request):
    if request.state.admin_role != 'owner':
        return err(403, 'owner_only', '仅主管理员可操作')


@router.get('/admins')
def admins(request: Request):
    denied = owner_guard(request)
    return denied if denied is not None else {'admins': admin.list_admins()}


@router.get('/audit')
def audit(request: Request, limit: int = 50):
    denied = owner_guard(request)
    return denied if denied is not None else {'audit': admin.audit_log(limit)}


def _manage(request, body, action):
    denied = owner_guard(request)
    if denied is not None:
        return denied
    sensitive = action in ('add', 'reset-password', 'delete')
    ip = client_ip(request)
    if sensitive and admin.limiter.retry_after(ip):
        return err(429, 'login_locked', '输错次数过多，请稍后再试')
    try:
        temp = admin.manage_admin(request.state.admin, action, body.username, body.owner_password)
    except admin.AdminError as e:
        if sensitive and e.code == 'invalid_credentials':
            admin.limiter.fail(ip)
        return err(e.status, e.code, str(e))
    if sensitive:
        admin.limiter.success(ip)
    return {'username': body.username.strip(), 'temp_password': temp} if temp else {'ok': True}


@router.post('/admins')
def add_admin(body: ManageAdminIn, request: Request):
    return _manage(request, body, 'add')


@router.post('/admins/disable')
def disable_admin(body: ManageAdminIn, request: Request):
    return _manage(request, body, 'disable')


@router.post('/admins/enable')
def enable_admin(body: ManageAdminIn, request: Request):
    return _manage(request, body, 'enable')


@router.post('/admins/reset-password')
def reset_admin(body: ManageAdminIn, request: Request):
    return _manage(request, body, 'reset-password')


@router.post('/admins/delete')
def delete_admin(body: ManageAdminIn, request: Request):
    return _manage(request, body, 'delete')


def err(status, code, message, **extra):
    return JSONResponse({"code": code, "detail": message, **extra}, status_code=status)


class LoginIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=40)
    password: str = Field(..., min_length=1, max_length=200)


class TagsIn(BaseModel):
    major: str = ""
    years: str = ""
    org: str = ""


class AdminAccountIn(BaseModel):
    old_password: str = ""
    new_username: str | None = None
    new_password: str | None = None


def client_ip(request: Request):
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


@router.post("/login")
async def login(body: LoginIn, request: Request):
    ip = client_ip(request)
    wait = admin.limiter.retry_after(ip)
    if wait:
        return err(429, "login_locked", f"输错次数过多，请 {max(1, wait // 60)} 分钟后再试")
    token = await run_in_threadpool(admin.login, body.username, body.password)
    if token is None:
        admin.limiter.fail(ip)
        return err(401, "invalid_credentials", "用户名或密码不正确")
    admin.limiter.success(ip)
    resp = JSONResponse({"ok": True, "username": body.username.strip()})
    resp.set_cookie(admin.COOKIE_NAME, token, max_age=admin.TOKEN_TTL_S, httponly=True, samesite="strict", path="/")
    return resp


@router.post("/logout")
async def logout(request: Request):
    token = request.cookies.get(admin.COOKIE_NAME)
    if token:
        await run_in_threadpool(admin.revoke_token, token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(admin.COOKIE_NAME, path="/")
    return resp


@router.get("/status")
def status():
    """无需登录：库是否带演示标记（meta 表 demo = 1）。登录页也要显示"演示数据"横幅，所以单独开放；不返回任何其他信息。"""
    return {"demo": auth.is_demo()}


@router.get("/me")
def me(request: Request):
    from . import drawing_api
    info = admin.account_info(request.state.admin)
    return {"username": request.state.admin, **{k: info[k] for k in ('role', 'must_change_password', 'has_owner', 'owner_reset_at')}, "demo": auth.is_demo(), "task_question_count": admin_stats.task_count(),
            "choices": {"major": list(auth.MAJORS), "years": list(auth.YEARS), "org": list(auth.ORGS)},
            "drawing_notices": drawing_api.dev_notices()}       # V0.5.1：开发期关闭额度 / 删除时，图纸页顶部提示


@router.get("/overview")
def overview(range: str = Query("7d", pattern="^(today|7d|all)$")):
    return admin_stats.overview(range)


@router.get("/reg-watch")
def get_reg_watch():
    """规范时效监测状态与最近抓取记录（阶段 6）。"""
    return reg_watch.watch_status()


@router.post("/reg-watch/run")
async def run_reg_watch():
    """管理员手动触发一次抓取（同步执行；1 小时内重复触发返回 429 too_frequent）。"""
    try:
        return await run_in_threadpool(reg_watch.manual_run)
    except reg_watch.NoticeError as e:
        return err(e.status, e.code, e.message, **e.extra)


@router.get("/reg-notices")
def get_reg_notices(status: str = Query("pending", pattern="^(pending|done|all)$")):
    """规范时效公告列表（pending 待确认 / done 已处理 / all 全部含无关）。"""
    return {"notices": reg_watch.list_notices(status)}


def _transition_reg_notice(notice_id: int, action: str, request: Request):
    try:
        notice = reg_watch.transition_notice(notice_id, action, request.state.admin)
    except reg_watch.NoticeError as e:
        return err(e.status, e.code, e.message, **e.extra)
    return {"ok": True, "notice": notice}


@router.post("/reg-notices/{notice_id}/ignore")
def ignore_reg_notice(notice_id: int, request: Request):
    return _transition_reg_notice(notice_id, "ignore", request)


@router.post("/reg-notices/{notice_id}/confirm")
def confirm_reg_notice(notice_id: int, request: Request):
    return _transition_reg_notice(notice_id, "confirm", request)


@router.post("/reg-notices/{notice_id}/written")
def written_reg_notice(notice_id: int, request: Request):
    return _transition_reg_notice(notice_id, "written", request)


ADMIN_EXPIRED = "图纸已按保留期删除，仅保留统计信息"


@router.get("/drawing/check/{task_id}")
def drawing_check(task_id: str, version: int | None = None):
    """管理员只读查看图纸结果（10/22）：结构同用户接口 GET /api/drawing/check/{task_id}（不含额度）；定位图地址为后台路径。
    图纸到期删除后返回 410，附任务的统计信息；旧邀请码归档任务不返回。"""
    from . import drawing_api
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    p = drawing_api.task_payload(task_id, drawing_api.ADMIN, version)
    if p is None:
        return err(404, "task_not_found", "没有这个图纸任务")
    if p["status"] == "expired":
        keep = {k: p.get(k) for k in ("task_id", "file_name", "created_at", "finished_at", "seconds", "counted", "premise", "recheck_count",
                                      "versions")}
        return JSONResponse({"code": "expired", "detail": ADMIN_EXPIRED, **keep}, status_code=410)
    return p


@router.get("/drawing/check/{task_id}/figures/{name}")
def drawing_figure(task_id: str, name: str):
    """管理员取定位图（结构与安全头同用户接口）。"""
    from . import drawing_api
    if not name.endswith(".svg"):
        return err(404, "figure_not_found", "没有这张定位图")
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        svg, _ = drawing_api.figure_svg(task_id, drawing_api.ADMIN, name[:-4])
    except drawing_api.FigureRequestError as e:
        return err(e.status, e.code, ADMIN_EXPIRED if e.code == "expired" else e.message)
    return Response(svg, media_type="image/svg+xml", headers=drawing_api.SVG_HEADERS)


@router.get("/drawing/check/{task_id}/annotations")
def drawing_annotations(task_id: str, version: int | None = None):
    """管理员只读查看审图批注与修订清单（含各条设计师反馈，V0.4）。"""
    from . import drawing_api
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        return drawing_api.annotations_payload(task_id, drawing_api.ADMIN, version)
    except drawing_api.FigureRequestError as e:
        return JSONResponse({"code": e.code, "detail": e.message}, status_code=e.status)


@router.get("/drawing/check/{task_id}/annotations/{name}")
def drawing_annotation_base(task_id: str, name: str):
    from . import drawing_api
    if not name.endswith(".svg"):
        return JSONResponse({"code": "page_not_found", "detail": "没有这一页"}, status_code=404)
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        svg = drawing_api.page_base_svg(task_id, drawing_api.ADMIN, name[:-4])
    except drawing_api.FigureRequestError as e:
        return JSONResponse({"code": e.code, "detail": e.message}, status_code=e.status)
    return Response(svg, media_type="image/svg+xml", headers=drawing_api.SVG_HEADERS)


@router.get("/drawing/check/{task_id}/plan/{name}")
def drawing_plan_figure(task_id: str, name: str, version: int | None = None):
    """管理员取平面功能格局图（前端打磨第二轮 P5；结构与安全头同用户接口）。"""
    from . import drawing_api
    if not name.endswith(".svg"):
        return JSONResponse({"code": "plan_not_found", "detail": "没有这张平面"}, status_code=404)
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        svg = drawing_api.plan_svg(task_id, drawing_api.ADMIN, name[:-4], version)
    except drawing_api.FigureRequestError as e:
        return JSONResponse({"code": e.code, "detail": ADMIN_EXPIRED if e.code == "expired" else e.message}, status_code=e.status)
    return Response(svg, media_type="image/svg+xml", headers=drawing_api.SVG_HEADERS)


@router.get("/drawing/check/{task_id}/canvas")
def drawing_canvas(task_id: str):
    """管理员只读取整套图画布范围与分块参数（阶段 3 批次一修正；结构同用户接口）。"""
    from . import drawing_api
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        return drawing_api.canvas_payload(task_id, drawing_api.ADMIN)
    except drawing_api.FigureRequestError as e:
        return err(e.status, e.code, ADMIN_EXPIRED if e.code == "expired" else e.message)


@router.get("/drawing/check/{task_id}/tiles/{z}/{x}/{name}")
def drawing_tile(task_id: str, z: str, x: str, name: str):
    """管理员只读取整套图分块底图（阶段 3 批次一修正；空块 204、越界 404、到期 410）。"""
    from . import drawing_api
    m = re.fullmatch(r"(\d{1,6})\.svg", name or "")
    if not (m and re.fullmatch(r"\d{1,3}", z or "") and re.fullmatch(r"\d{1,6}", x or "")):
        return err(404, "tile_not_found", "没有这一块底图")
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        svg = drawing_api.tile_svg(task_id, drawing_api.ADMIN, int(z), int(x), int(m.group(1)))
    except drawing_api.FigureRequestError as e:
        return err(e.status, e.code, ADMIN_EXPIRED if e.code == "expired" else e.message)
    if svg is None:
        return Response(status_code=204, headers={"Cache-Control": drawing_api.SVG_HEADERS["Cache-Control"]})
    return Response(svg, media_type="image/svg+xml", headers=drawing_api.SVG_HEADERS)


@router.get("/drawing/check/{task_id}/layout")
def drawing_layout(task_id: str, version: int | None = None):
    """管理员只读取整套图功能格局布局与功能分区汇总（阶段 3 批次一修正；支持 ?version=n）。"""
    from . import drawing_api
    if not admin_stats.has_user_drawing_task(task_id):
        return err(404, "task_not_found", "没有这个图纸任务")
    try:
        return drawing_api.layout_payload(task_id, drawing_api.ADMIN, version)
    except drawing_api.FigureRequestError as e:
        return err(e.status, e.code, ADMIN_EXPIRED if e.code == "expired" else e.message)


@router.get("/drawing/stats")
def drawing_stats():
    """图纸自查任务统计（第 6 步；按账号过滤，不含旧邀请码归档与图纸内容）。"""
    return admin_stats.drawing_stats()


def filters(uid="", major="", date_from="", date_to="", mode="", feedback="", abnormal=False, resolution="", kind="",
            module="all", drawing_status=""):
    return {"uid": uid, "major": major, "date_from": date_from, "date_to": date_to, "mode": mode, "feedback": feedback,
            "abnormal": abnormal, "resolution": resolution, "kind": kind, "module": module, "drawing_status": drawing_status}


MODULE_Q = Query("all", pattern="^(all|qa|drawing)$", description="all（默认）/ qa 规范检索 / drawing 图纸自查")


@router.get("/logs")
def logs(uid: str = "", major: str = "", date_from: str = "", date_to: str = "", mode: str = "", feedback: str = "",
         abnormal: bool = False, resolution: str = "", kind: str = "", module: str = MODULE_Q, drawing_status: str = "",
         page: int = 1, page_size: int = 20):
    """日志（10/22 起合并规范检索与图纸自查，按时间倒序合并分页）。字段见 docs/图纸自查_前端待后端补充.md 第 7 节。"""
    return admin_stats.logs(filters(uid, major, date_from, date_to, mode, feedback, abnormal, resolution, kind, module, drawing_status),
                            page, page_size)


@router.get("/logs/export")
def export_logs(uid: str = "", major: str = "", date_from: str = "", date_to: str = "", mode: str = "", feedback: str = "",
                abnormal: bool = False, resolution: str = "", kind: str = "", module: str = MODULE_Q, drawing_status: str = ""):
    """当前筛选结果导出 xlsx（最多 EXPORT_LIMIT 条）；用户一律以用户编号与画像标签标识。含"模块"列与图纸自查各列。"""
    from scripts import report
    rows, tasks = admin_stats.rows_for_export(filters(uid, major, date_from, date_to, mode, feedback, abnormal, resolution, kind,
                                                      module, drawing_status))
    buf = io.BytesIO()
    report.export_xlsx(buf, rows, demo=auth.is_demo(), tasks=tasks)
    name = f"问答日志_{datetime.now(auth.BJ):%Y%m%d_%H%M}.xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=export.xlsx; filename*=UTF-8''" + quote(name)})


@router.get("/logs/{turn_id}")
def log_detail(turn_id: int):
    d = admin_stats.log_detail(turn_id)
    if d is None:
        return err(404, "not_found", "没有这一轮")
    return d


@router.get("/users")
def users():
    return {"users": admin_stats.users(), "choices": {"major": list(auth.MAJORS), "years": list(auth.YEARS), "org": list(auth.ORGS)}}


@router.post("/users")
def create_user():
    """旧邀请码新建接口已退役：已改为账号制，用户在登录页自行注册。"""
    return err(410, "invites_retired", "已改为账号制，用户在登录页自行注册。")


@router.patch("/users/{uid}")
def edit_user(uid: str, body: TagsIn):
    try:
        found = admin_stats.update_user_tags(uid, body.major, body.years, body.org)
    except ValueError as e:
        return err(422, "invalid_tags", str(e))
    return {"ok": True} if found else err(404, "not_found", "没有这个用户账号")


@router.post("/users/{uid}/disable")
def disable_user(uid: str):
    return {"ok": True} if auth.set_user_disabled(uid, True) else err(404, "not_found", "没有这个用户账号")


@router.post("/users/{uid}/enable")
def enable_user(uid: str):
    return {"ok": True} if auth.set_user_disabled(uid, False) else err(404, "not_found", "没有这个用户账号")


@router.post("/users/{uid}/temp-password")
def user_temp_password(uid: str):
    """为 users 表里的账号生成 12 位一次性临时密码（只在响应里出现一次），置 must_change=1、清空密保、撤销令牌。"""
    target = uid.strip().upper()
    temp_pw = auth.issue_temp_password(target)
    if temp_pw is None:
        return err(404, "not_found", "没有这个用户账号")
    return {"uid": target, "temp_password": temp_pw}


@router.post("/account")
async def update_admin_account(body: AdminAccountIn, request: Request):
    """当前管理员修改自己的用户名或密码（至少给一项）；改完后该管理员所有 admin_tokens 失效，需重新登录。"""
    try:
        updated = await run_in_threadpool(
            admin.update_account,
            request.state.admin,
            body.old_password,
            body.new_username,
            body.new_password,
        )
    except ValueError as e:
        return err(400, "invalid_account", str(e))
    if updated is None:
        return err(401, "invalid_credentials", "当前密码不正确")
    resp = JSONResponse({"ok": True, "username": updated})
    resp.delete_cookie(admin.COOKIE_NAME, path="/")
    return resp
