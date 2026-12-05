"""我的规则接口，账号身份由现有访问控制中间件注入。"""
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from drawing.rules.my_rules import CATALOG, METRIC_LABELS, rule_scope_warnings
from retrieval import clause_tools
from retrieval.deadline import Deadline, DeadlineExceeded
from . import my_rules as M
from . import personal_api
from .my_rule_comments import CALL_ERRORS, RETRIEVAL_FAILED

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
    from drawing.rules.corrections import PLAN_CATEGORIES
    return {"objects": CATALOG, "categories": PLAN_CATEGORIES}


@router.post("/find-clause")
def find_clause(body: dict, request: Request):
    owner = uid(request)
    library = body.get("library")
    if library not in ("official", "personal"):
        return JSONResponse(status_code=400, content={"detail": "请选择条文库"})

    objects = {"room": "房间", "door": "门", "unit": "户", "floor": "楼层", "stair": "楼梯梯段"}
    metrics = {**METRIC_LABELS, "tread_mm": "踏步宽度", "riser_mm": "踏步高度"}
    obj, metric, name = (
        body[key].strip() if isinstance(body.get(key), str) else ""
        for key in ("object", "metric", "name")
    )
    # 名称是自由文本，也可能写入限值和比较方向。
    name = re.sub(
        r"(?:不[得应]|至少|至多|大于等于|小于等于|不小于|不大于|大于|小于|[≥≤><=＋+−-])"
        r"|\d+(?:[.,．]\d+)*\s*(?:mm|cm|m²|m2|m|毫米|厘米|米|%)?",
        " ", name[:120], flags=re.I,
    )
    query = " ".join(" ".join(filter(None, (objects.get(obj), metrics.get(metric), name))).split())
    if not query:
        return {"candidates": [], "message": "请先填写名称、对象或指标"}

    deadline = Deadline(15)
    try:
        scope = personal_api.scope_for(owner, library)
        # 空个人库会让通用检索回退到官方库，本入口的范围由下拉选择固定。
        if library == "personal" and not scope.active:
            return {"candidates": []}
        deadline.check("加载条文库")
        found = clause_tools.search_clauses(query, top_k=5, deadline=deadline, personal=scope)["results"]
        deadline.check("候选条文")
        candidates = [
            {"standard_code": hit["standard_code"], "clause_id": hit["clause_id"],
             "tier": hit["tier"], "snippet": hit["text"][:60]}
            for hit in found if hit.get("tier") == library and hit.get("text")
            and hit.get("standard_code") and hit.get("clause_id")
            and not (hit.get("deprecation") or {}).get("deprecated")
        ]
        return {"candidates": candidates[:5]}
    except DeadlineExceeded:
        return {"candidates": [], "message": "查找条文超时，请稍后再试"}
    except CALL_ERRORS:
        return {"candidates": [], "message": RETRIEVAL_FAILED}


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
