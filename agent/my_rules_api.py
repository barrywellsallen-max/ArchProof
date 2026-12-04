"""我的规则接口，账号身份由现有访问控制中间件注入。"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from drawing.rules.my_rules import rule_scope_warnings
from . import my_rules as M

router = APIRouter(prefix="/api/my-rules", tags=["我的规则"])


def call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except M.RuleError as e:
        return JSONResponse(status_code=e.status, content={"code": e.code, "detail": e.message})


def uid(request):
    return request.state.invite["code"]


def with_scope_warnings(rule):
    return {**rule, "warnings": rule_scope_warnings(rule)}


def saved_view(result):
    if isinstance(result, dict):
        result["rule"] = with_scope_warnings(result["rule"])
    return result


@router.get("")
def listing(request: Request):
    return {"rules": [with_scope_warnings(rule) for rule in M.list_rules(uid(request))]}


@router.post("/validate")
def validate(body: dict, request: Request):
    return call(M.check, body, uid(request))


@router.get("/catalog")
def catalog(request: Request):
    from drawing.rules.my_rules import CATALOG
    from drawing.rules.corrections import PLAN_CATEGORIES
    return {"objects": CATALOG, "categories": PLAN_CATEGORIES}


@router.post("")
def create(body: dict, request: Request):
    return saved_view(call(M.save, body, uid(request)))


@router.get("/projects/{project_id}")
def project_get(project_id: str, request: Request):
    return call(M.project_rules, project_id, uid(request))


@router.put("/projects/{project_id}")
def project_put(project_id: str, body: dict, request: Request):
    return call(M.project_rules, project_id, uid(request), body.get("rule_ids"))


@router.post("/tasks/{task_id}/rejudge")
def rejudge(task_id: str, request: Request):
    return call(M.rejudge, task_id, uid(request))


@router.get("/{rule_id}")
def detail(rule_id: str, request: Request):
    result = call(M.get, rule_id, uid(request))
    return with_scope_warnings(result) if isinstance(result, dict) else result


@router.put("/{rule_id}")
def update(rule_id: str, body: dict, request: Request):
    return saved_view(call(M.save, body, uid(request), rule_id))


@router.delete("/{rule_id}")
def delete(rule_id: str, request: Request):
    return call(M.action, rule_id, uid(request), "delete")


@router.post("/{rule_id}/trial")
def trial(rule_id: str, body: dict, request: Request):
    return call(M.trial, rule_id, uid(request), body.get("task_id"))


@router.post("/{rule_id}/{action}")
def action(rule_id: str, action: str, request: Request, body: dict = {}):
    result = call(M.action, rule_id, uid(request), action, body.get("value"))
    return with_scope_warnings(result) if isinstance(result, dict) and "rule_id" in result else result
