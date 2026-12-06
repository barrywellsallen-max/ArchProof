# -*- coding: utf-8 -*-
"""管理后台的统计与查询（阶段 2 任务 ⑥：按账号汇总，旧邀请码数据归档不显示）。只读统计为主，用户一律以用户编号（U001……）标识（用户管理列表另含用户名）。

指标口径（概览页，所有比例都同时返回分子与分母，分母 < SMALL_SAMPLE 时标记 small）：
- 提问数 / 回答数：时间范围内的轮数（每轮提问都有一个回答，出错时也有兜底回答）；参与用户数 = 范围内至少提过一次问的用户；
- 好评率 = 👍 ÷（👍 + 👎），按每轮最新评价（turns.feedback）；反馈覆盖率 = 有评价的回答 ÷ 全部回答；
- 对话 = 范围内至少有一轮的会话；问题解决率 = 已解决对话 ÷ 已确认对话（已解决 + 部分解决 + 未解决，不含跳过）；
  解决确认率 = 已确认对话 ÷ 有回答的对话；跳过单独显示；
- 规定任务 = 每个用户（邀请码）的前 TASK_QUESTION_COUNT（默认 5）条提问，之后是自主提问；
  人均自主提问数 = 范围内自主提问数 ÷ 参与用户数；人均活跃天数 = 各用户有提问的天数（北京时间）之和 ÷ 参与用户数；
  规定任务完成人数 = 累计提问数 ≥ TASK_QUESTION_COUNT 的用户 ÷ 全部用户；
- 异常：整轮超时失败（is_timeout）、regulation_qa 出错改用条文列表（is_fallback）、调度降级（is_degraded，degraded 非空）；
- 耗时：整轮 P50 / P90（最近秩法）/ 最大值，单位秒。
- 图纸自查（10/22）：上传次数 = 范围内的图纸任务；完成数 = 状态为完成（含整图问题）；整图问题数 = 完成且整图检查不是"正常"；
  平均耗时 = 完成任务的处理耗时；图纸对话轮数 = 关联了图纸任务的对话轮（不含开场回答），及其点赞 / 点踩。
  上面的提问数、好评率、问题解决率、规定任务等都是规范检索口径：不含图纸自查模块的对话轮（它们不占规定任务序号，seq = 0）。

日志（10/22 起合并图纸自查）：GET /api/admin/logs?module=all|qa|drawing，见 logs()。
"""
import json
from datetime import datetime, timedelta

from . import auth, personal_api, reg_watch, store

SMALL_SAMPLE = 20
MAX_PAGE_SIZE = 100
EXPORT_LIMIT = 20000
MODES = ("FULL", "LIMITED", "FALLBACK", "CLARIFY", "OUTLINE", "DEPRECATED", "GET_CLAUSE", "SEARCH", "CHAT", "DRAWING")
RESOLUTION_LABEL = {"resolved": "已解决", "partial": "部分解决", "unresolved": "未解决", "skipped": "跳过"}


def task_count():
    return auth.env_int("TASK_QUESTION_COUNT", 5)


def ratio(num, den):
    return {"num": num, "den": den, "rate": (num / den) if den else None, "small": den < SMALL_SAMPLE}


def day_start(offset_days=0):
    d = datetime.now(auth.BJ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=offset_days)
    return d.timestamp()


def parse_date(s, end=False):
    """'2026-10-21'（北京时间）→ 当天零点（end=True 时为次日零点）的时间戳；不合法返回 None。"""
    try:
        d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=auth.BJ)
    except (TypeError, ValueError):
        return None
    return (d + timedelta(days=1 if end else 0)).timestamp()


def range_start(name):
    return {"today": day_start(0), "7d": day_start(6)}.get(name, 0.0)


def bj_day(ts):
    return datetime.fromtimestamp(ts, auth.BJ).strftime("%Y-%m-%d")


def percentile(sorted_vals, p):
    if not sorted_vals:
        return None
    k = max(1, -(-len(sorted_vals) * p // 100))        # 最近秩法：ceil(n * p / 100)
    return sorted_vals[int(k) - 1]


def _tags(tags_json):
    """解析 users.tags_json → (major, years, org)。"""
    try:
        d = json.loads(tags_json or "{}")
    except ValueError:
        d = {}
    if not isinstance(d, dict):
        return "", "", ""
    return d.get("major") or "", d.get("years") or "", d.get("org") or ""


# ---------- 概览 ----------
def overview(range_name="7d"):
    since = range_start(range_name)
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT t.id, t.created_at, t.session_id, t.answer_mode, t.feedback, t.total_ms, t.is_timeout, t.is_fallback, t.is_degraded, "
            "t.seq, u.uid, u.tags_json, s.resolution, COALESCE(t.uses_personal, 0) AS uses_personal FROM turns t JOIN users u ON u.uid = t.invite_code "
            "LEFT JOIN sessions s ON s.id = t.session_id WHERE t.created_at >= ? AND " + store.OPENING_FILTER + " AND " + store.QA_FILTER + " AND " + store.DEMO_FILTER,
            (since,)).fetchall()
        total_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        n_task = task_count()
        done_users = c.execute("SELECT COUNT(*) FROM (SELECT t.invite_code FROM turns t JOIN users u ON u.uid = t.invite_code "
                               "WHERE " + store.DEMO_FILTER + " GROUP BY t.invite_code HAVING MAX(t.seq) >= ?)", (n_task,)).fetchone()[0]
    turns = len(rows)
    users = {r["uid"] for r in rows}
    up = sum(1 for r in rows if r["feedback"] == 1)
    down = sum(1 for r in rows if r["feedback"] == -1)
    sessions = {}
    for r in rows:
        sessions.setdefault(r["session_id"], r["resolution"])
    res_count = {k: sum(1 for v in sessions.values() if v == k) for k in RESOLUTION_LABEL}
    confirmed = res_count["resolved"] + res_count["partial"] + res_count["unresolved"]
    self_turns = sum(1 for r in rows if (r["seq"] or 0) > n_task)
    days_by_user = {}
    for r in rows:
        days_by_user.setdefault(r["uid"], set()).add(bj_day(r["created_at"]))
    lat = sorted(r["total_ms"] / 1000 for r in rows if r["total_ms"])
    modes = {m: sum(1 for r in rows if r["answer_mode"] == m) for m in MODES if m != "DRAWING"}
    # 趋势：按北京时间的天
    trend = {}
    for r in rows:
        d = trend.setdefault(bj_day(r["created_at"]), {"turns": 0, "up": 0, "down": 0})
        d["turns"] += 1
        d["up"] += r["feedback"] == 1
        d["down"] += r["feedback"] == -1
    trend_list = [{"day": k, "turns": v["turns"], "up": v["up"], "down": v["down"], "good_rate": ratio(v["up"], v["up"] + v["down"])}
                  for k, v in sorted(trend.items())]
    # 按专业
    majors = {}
    for r in rows:
        m = majors.setdefault(_tags(r["tags_json"])[0] or "未填写", {"turns": 0, "up": 0, "down": 0, "users": set()})
        m["turns"] += 1
        m["up"] += r["feedback"] == 1
        m["down"] += r["feedback"] == -1
        m["users"].add(r["uid"])
    by_major = [{"major": k, "turns": v["turns"], "users": len(v["users"]), "up": v["up"], "down": v["down"],
                 "good_rate": ratio(v["up"], v["up"] + v["down"])} for k, v in sorted(majors.items(), key=lambda kv: -kv[1]["turns"])]
    out = {
        "range": range_name, "since": since, "task_question_count": n_task,
        "participants": len(users), "total_users": total_users, "sessions": len(sessions), "turns": turns, "answers": turns,
        "good_rate": ratio(up, up + down), "up": up, "down": down, "unrated": turns - up - down,
        "feedback_coverage": ratio(up + down, turns),
        "resolution": {"rate": ratio(res_count["resolved"], confirmed), "resolved": res_count["resolved"], "partial": res_count["partial"],
                       "unresolved": res_count["unresolved"], "skipped": res_count["skipped"], "confirmed": confirmed,
                       "unconfirmed": len(sessions) - confirmed - res_count["skipped"]},
        "confirm_rate": ratio(confirmed, len(sessions)),
        "willingness": {"avg_self_turns": {"num": self_turns, "den": len(users), "value": (self_turns / len(users)) if users else None,
                                           "small": len(users) < SMALL_SAMPLE},
                        "avg_active_days": {"num": sum(len(v) for v in days_by_user.values()), "den": len(users),
                                            "value": (sum(len(v) for v in days_by_user.values()) / len(users)) if users else None,
                                            "small": len(users) < SMALL_SAMPLE},
                        "task_done": ratio(done_users, total_users)},
        "modes": modes,
        "abnormal": {"timeout": sum(1 for r in rows if r["is_timeout"]), "fallback": sum(1 for r in rows if r["is_fallback"]),
                     "degraded": sum(1 for r in rows if r["is_degraded"])},
        "latency": {"p50": percentile(lat, 50), "p90": percentile(lat, 90), "max": lat[-1] if lat else None, "n": len(lat)},
        "trend": trend_list, "by_major": by_major, "drawing": drawing_overview(since),
        "by_source": {"personal": _source_stats([r for r in rows if r["uses_personal"]]),
                      "official": _source_stats([r for r in rows if not r["uses_personal"]],
                                                {r["session_id"] for r in rows if r["uses_personal"]})},
    }
    alert = reg_watch.overview_alert()
    if alert is not None:
        out["reg_watch_alert"] = alert
    return out


def _source_stats(rows, exclude_sessions=frozenset()):
    """个人规范库（10/28）：引用了个人库的回答与其余回答分开统计好评率、问题解决率。
    问题解决率按会话计：会话中有任一轮引用了个人库，该会话的确认结果计入"个人库"一侧（另一侧按其余会话计）。"""
    up = sum(1 for r in rows if r["feedback"] == 1)
    down = sum(1 for r in rows if r["feedback"] == -1)
    sessions = {}
    for r in rows:
        if r["session_id"] not in exclude_sessions:
            sessions.setdefault(r["session_id"], r["resolution"])
    res = {k: sum(1 for v in sessions.values() if v == k) for k in RESOLUTION_LABEL}
    confirmed = res["resolved"] + res["partial"] + res["unresolved"]
    return {"answers": len(rows), "up": up, "down": down, "good_rate": ratio(up, up + down), "sessions": len(sessions),
            "resolution": {"rate": ratio(res["resolved"], confirmed), "resolved": res["resolved"], "partial": res["partial"],
                           "unresolved": res["unresolved"], "skipped": res["skipped"], "confirmed": confirmed}}


def drawing_overview(since):
    """概览页的图纸自查统计（10/22；按账号过滤，旧邀请码归档不计入）。"""
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        rows = c.execute("SELECT d.status, d.whole_status, d.seconds, d.feedback_counts_json, d.parent_task_id, d.converted_from "
                         "FROM drawing_tasks d JOIN users u ON u.uid = d.code WHERE d.created_at >= ? AND COALESCE(d.is_demo, 0) = 0", (since,)).fetchall()
        trows = c.execute("SELECT t.feedback FROM turns t JOIN users u ON u.uid = t.invite_code "
                          "WHERE t.created_at >= ? AND COALESCE(t.drawing_task_id, '') != '' AND " + store.OPENING_FILTER + " AND " + store.DEMO_FILTER, (since,)).fetchall()
    turns = len(trows)
    up, down = sum(1 for r in trows if r["feedback"] == 1), sum(1 for r in trows if r["feedback"] == -1)
    done = [r for r in rows if r["status"] == "done"]
    secs = [r["seconds"] for r in done if r["seconds"]]
    # 逐条设计师反馈（V0.4）：单独统计，不并入规范检索的问题解决率；V0.5 起复查确认写入的"已解决"另计 resolved_by_recheck，
    # resolved_manual = 设计师手动选的已解决（resolved 含两者）
    fb = {"resolved": 0, "unresolved": 0, "disagree": 0, "noted": 0, "resolved_by_recheck": 0}
    for r in rows:
        for k, v in json.loads(r["feedback_counts_json"] or "{}").items():
            fb[k] = fb.get(k, 0) + v
    fb["resolved_manual"] = fb["resolved"] - fb["resolved_by_recheck"]
    revise = [r for r in rows if r["parent_task_id"] or r["converted_from"]]
    return {"item_feedback": fb, "uploads": len(rows), "done": len(done), "whole_problems": sum(1 for r in done if (r["whole_status"] or "正常") != "正常"),
            "revisions": len(revise), "revise_converted": sum(1 for r in revise if r["converted_from"]),     # V0.5：复查上传、因差异过大转为新检查
            "failed": sum(1 for r in rows if r["status"] in ("failed", "timeout")),
            "avg_seconds": round(sum(secs) / len(secs), 1) if secs else None, "chat_turns": turns,
            "chat_up": up, "chat_down": down, "chat_good_rate": ratio(up, up + down)}


def drawing_stats():
    """后台图纸任务汇总（按账号过滤，旧邀请码归档不计入）。"""
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        rows = c.execute("SELECT d.status, d.whole_status, d.overall, d.counted, d.day, d.seconds, d.code, d.recheck_count, "
                         "d.parent_task_id, d.converted_from FROM drawing_tasks d JOIN users u ON u.uid = d.code "
                         "WHERE COALESCE(d.is_demo, 0) = 0").fetchall()
    out = {"total": len(rows), "by_status": {}, "by_whole": {}, "by_overall": {}, "counted": 0, "by_day": {}, "users": 0,
           "rechecks": sum(r["recheck_count"] or 0 for r in rows),
           "revisions": sum(1 for r in rows if r["parent_task_id"] or r["converted_from"]),
           "revise_converted": sum(1 for r in rows if r["converted_from"])}
    secs = [r["seconds"] for r in rows if r["seconds"]]
    for r in rows:
        out["by_status"][r["status"]] = out["by_status"].get(r["status"], 0) + 1
        if r["whole_status"]:
            out["by_whole"][r["whole_status"]] = out["by_whole"].get(r["whole_status"], 0) + 1
        if r["overall"]:
            out["by_overall"][r["overall"]] = out["by_overall"].get(r["overall"], 0) + 1
        out["counted"] += r["counted"] or 0
        out["by_day"][r["day"]] = out["by_day"].get(r["day"], 0) + 1
    out["users"] = len({r["code"] for r in rows})
    out["avg_seconds"] = round(sum(secs) / len(secs), 1) if secs else None
    return out


def has_user_drawing_task(task_id):
    """图纸任务是否属于 users 表中的有效账号（排除已归档的旧邀请码任务）。"""
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        return bool(c.execute("SELECT 1 FROM drawing_tasks d JOIN users u ON u.uid = d.code WHERE d.task_id = ? AND COALESCE(d.is_demo, 0) = 0", (task_id,)).fetchone())


# ---------- 日志（规范检索 + 图纸自查，10/22 合并） ----------
FEEDBACK_FILTER = {"up": "t.feedback = 1", "down": "t.feedback = -1", "none": "t.feedback IS NULL"}
MODULES = ("all", "qa", "drawing")
QA_ONLY = ("mode", "feedback", "resolution", "kind")           # 只适用于问答的筛选项：module=drawing 时忽略
DRAWING_STATUS = {"queued": "排队中", "running": "处理中", "done": "完成", "failed": "失败", "timeout": "超时",
                  "unsupported": "格式不支持", "incomplete": "导出不完整", "partial": "读取不全", "expired": "已过期"}
DRAWING_STATUS_SQL = ("CASE WHEN COALESCE(d.purged, 0) = 1 THEN 'expired' "
                      "WHEN d.status = 'done' AND d.whole_status = '格式不支持' THEN 'unsupported' "
                      "WHEN d.status = 'done' AND d.whole_status = '导出不完整' THEN 'incomplete' "
                      "WHEN d.status = 'done' AND d.whole_status = '读取不全' THEN 'partial' ELSE d.status END")
# 图纸记录的"异常"：失败、超时、读取不全
DRAWING_ABNORMAL_SQL = "(d.status IN ('failed', 'timeout') OR COALESCE(d.whole_status, '') = '读取不全')"


def _ensure_drawing(c):
    from . import drawing_api
    drawing_api.ensure_schema(c)


def _module(f):
    m = (f.get("module") or "all").lower()
    return m if m in MODULES else "all"


def _status_code(v):
    """图纸状态筛选值：英文代码或中文名称均可。"""
    v = (v or "").strip()
    if v in DRAWING_STATUS:
        return v
    return next((k for k, lab in DRAWING_STATUS.items() if lab == v), None)


def _qa_filtered(f):
    """是否设置了只适用于问答的筛选项。"""
    return bool(f.get("mode") in MODES or f.get("feedback") in FEEDBACK_FILTER or f.get("kind") in ("task", "self")
                or f.get("resolution") == "none" or f.get("resolution") in RESOLUTION_LABEL)


def _common(f, sql, args, ts):
    if f.get("uid"):
        sql.append("u.uid = ?"); args.append(f["uid"].upper())
    if f.get("major"):
        sql.append("CASE WHEN json_valid(u.tags_json) THEN COALESCE(NULLIF(json_extract(u.tags_json, '$.major'), ''), '未填写') ELSE '未填写' END = ?")
        args.append(f["major"])
    t0, t1 = parse_date(f.get("date_from")), parse_date(f.get("date_to"), end=True)
    if t0 is not None:
        sql.append(f"{ts} >= ?"); args.append(t0)
    if t1 is not None:
        sql.append(f"{ts} < ?"); args.append(t1)


def _where(f):
    """对话轮的筛选 → (SQL, 参数)。f：uid、major、date_from、date_to、mode、feedback（up/down/none）、abnormal、resolution、kind（task/self）、
    module（all/qa/drawing）。module=drawing 时只看关联了图纸任务的对话轮，问答专用筛选项忽略。"""
    module = _module(f)
    sql, args = [store.OPENING_FILTER, store.DEMO_FILTER], []     # 不含图纸核对的开场回答与示例导入轮次
    if module == "qa":
        sql.append("COALESCE(t.drawing_task_id, '') = ''")
    elif module == "drawing":
        sql.append("COALESCE(t.drawing_task_id, '') != ''")
    _common(f, sql, args, "t.created_at")
    if f.get("abnormal") in (True, 1, "1", "true"):
        sql.append("(t.is_timeout = 1 OR t.is_fallback = 1 OR t.is_degraded = 1)")
    if module != "drawing":
        if f.get("mode") in MODES:
            sql.append("t.answer_mode = ?"); args.append(f["mode"])
        if f.get("feedback") in FEEDBACK_FILTER:
            sql.append(FEEDBACK_FILTER[f["feedback"]])
        if f.get("resolution") == "none":
            sql.append("s.resolution IS NULL")
        elif f.get("resolution") in RESOLUTION_LABEL:
            sql.append("s.resolution = ?"); args.append(f["resolution"])
        if f.get("kind") == "task":           # 规定任务 / 自主只对规范检索对话轮有意义
            sql.append("t.seq <= ? AND " + store.QA_FILTER + " AND t.seq > 0"); args.append(task_count())
        elif f.get("kind") == "self":
            sql.append("t.seq > ? AND " + store.QA_FILTER); args.append(task_count())
    return " AND ".join(sql), args


def _task_where(f):
    """图纸上传记录的筛选 → (SQL, 参数)；不应出现时返回 None：module=qa，或全部模块下设置了问答专用筛选项（图纸记录不满足）。"""
    module = _module(f)
    if module == "qa" or (module == "all" and _qa_filtered(f)):
        return None
    sql, args = ["COALESCE(d.is_demo, 0) = 0"], []
    _common(f, sql, args, "d.created_at")
    if f.get("abnormal") in (True, 1, "1", "true"):
        sql.append(DRAWING_ABNORMAL_SQL)
    if f.get("drawing_status"):
        sql.append(f"{DRAWING_STATUS_SQL} = ?"); args.append(_status_code(f["drawing_status"]) or "__none__")
    return " AND ".join(sql), args


def _turns_wanted(f):
    return not f.get("drawing_status")           # 按图纸状态筛选时只看图纸上传记录


FROM = "FROM turns t JOIN users u ON u.uid = t.invite_code LEFT JOIN sessions s ON s.id = t.session_id"
DFROM = "FROM drawing_tasks d JOIN users u ON u.uid = d.code"
FILE_OF_TURN = "(SELECT dt.file_name FROM drawing_tasks dt WHERE dt.task_id = t.drawing_task_id) AS dt_file"


def _item(r):
    keys = r.keys()
    tid = (r["drawing_task_id"] if "drawing_task_id" in keys else "") or ""
    major, years, org = _tags(r["tags_json"]) if "tags_json" in keys else (r["major"] or "", r["years"] or "", r["org"] or "")
    return {"module": "drawing" if tid else "qa", "record": "turn",
            "turn_id": r["id"], "session_id": r["session_id"], "created_at": r["created_at"], "uid": r["uid"] or "", "major": major,
            "years": years, "org": org, "question": r["user_message"], "mode": r["answer_mode"], "feedback": r["feedback"],
            "feedback_reason": r["feedback_reason"] or "", "total_s": round(r["total_ms"] / 1000, 1) if r["total_ms"] else None,
            "abnormal": bool(r["is_timeout"] or r["is_fallback"] or r["is_degraded"]),
            "flags": {"timeout": bool(r["is_timeout"]), "fallback": bool(r["is_fallback"]), "degraded": bool(r["is_degraded"])},
            "resolution": r["resolution"], "seq": (r["seq"] or None) if not tid else None,
            "kind": None if tid else ("task" if (r["seq"] or 0) <= task_count() else "self"),
            "drawing_task_id": tid or None, "filename": (r["dt_file"] if "dt_file" in keys else None) if tid else None,
            "uses_personal": bool(r["uses_personal"]) if "uses_personal" in keys else False,
            **({"deleted": True} if "deleted" in keys and r["deleted"] else {}),
            **_comment_of(r["anchor_json"] if "anchor_json" in keys else None)}


def _comment_of(raw):
    """图纸对话轮若是图上的评论（阶段 3 任务 ④，turns.anchor_json）：{"comment": "图上评论：视图图名 · 位置"}，只写图名与可读位置，不显示坐标；否则没有这个字段。"""
    try:
        a = json.loads(raw) if raw else None
    except ValueError:
        a = None
    if not isinstance(a, dict):
        return {}
    obj = a.get("object") or {}
    place = obj.get("label") or ("空白处" if obj.get("kind") in (None, "", "空白") else "")
    return {"comment": "图上评论：" + " · ".join(x for x in (a.get("view_title") or "", place) if x)}


def _task_item(r):
    code = r["st"]
    try:
        counts = json.loads(r["item_counts_json"]) if r["item_counts_json"] else None
    except ValueError:
        counts = None
    major, years, org = _tags(r["tags_json"]) if "tags_json" in r.keys() else (r["major"] or "", r["years"] or "", r["org"] or "")
    return {"module": "drawing", "record": "task", "task_id": r["task_id"], "created_at": r["created_at"], "uid": r["uid"] or "",
            "major": major, "years": years, "org": org, "filename": r["file_name"] or "",
            "drawing_status": code, "drawing_status_label": DRAWING_STATUS.get(code, code), "overall": r["overall"] or None,
            "counts": counts, "seconds": r["seconds"], "counted": bool(r["counted"]), "recheck_count": r["recheck_count"] or 0,
            "chat_turns": r["chat_turns"], "abnormal": bool(r["abn"]), "error": r["error"] or ""}


COLS = ("t.id, t.session_id, t.created_at, u.uid, u.tags_json, t.user_message, t.answer_mode, t.feedback, t.feedback_reason, "
        "t.total_ms, t.is_timeout, t.is_fallback, t.is_degraded, s.resolution, t.seq, t.drawing_task_id, t.uses_personal, t.anchor_json, t.deleted, " + FILE_OF_TURN)
DCOLS = ("d.task_id, d.created_at, d.file_name, d.status, d.whole_status, d.overall, d.seconds, d.counted, d.recheck_count, d.error, "
         "d.item_counts_json, u.uid, u.tags_json, " + DRAWING_STATUS_SQL + " AS st, " + DRAWING_ABNORMAL_SQL + " AS abn, "
         "(SELECT COUNT(*) FROM turns x WHERE x.drawing_task_id = d.task_id AND COALESCE(x.opening, 0) = 0 AND COALESCE(x.is_demo, 0) = 0) AS chat_turns")


def logs(f, page=1, page_size=20):
    """分页查询日志：规范检索的对话轮 + 图纸自查的上传记录与图纸对话轮，按时间倒序合并分页，每页最多 MAX_PAGE_SIZE 条。"""
    page, page_size = max(1, int(page or 1)), min(MAX_PAGE_SIZE, max(1, int(page_size or 20)))
    parts, args, total = [], [], 0
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        if _turns_wanted(f):
            where, a = _where(f)
            total += c.execute(f"SELECT COUNT(*) {FROM} WHERE {where}", a).fetchone()[0]
            parts.append(f"SELECT 'turn' AS rec, CAST(t.id AS TEXT) AS k, t.created_at AS ts, t.id AS n {FROM} WHERE {where}")
            args += a
        tw = _task_where(f)
        if tw:
            total += c.execute(f"SELECT COUNT(*) {DFROM} WHERE {tw[0]}", tw[1]).fetchone()[0]
            parts.append(f"SELECT 'task' AS rec, d.task_id AS k, d.created_at AS ts, 0 AS n {DFROM} WHERE {tw[0]}")
            args += tw[1]
        keys = []
        if parts:
            keys = c.execute(" UNION ALL ".join(parts) + " ORDER BY ts DESC, n DESC, k DESC LIMIT ? OFFSET ?",
                             args + [page_size, (page - 1) * page_size]).fetchall()
        tids = [int(r["k"]) for r in keys if r["rec"] == "turn"]
        dids = [r["k"] for r in keys if r["rec"] == "task"]
        trows = {r["id"]: r for r in c.execute(f"SELECT {COLS} {FROM} WHERE t.id IN ({','.join('?' * len(tids))})", tids)} if tids else {}
        drows = ({r["task_id"]: r for r in c.execute(f"SELECT {DCOLS} {DFROM} WHERE d.task_id IN ({','.join('?' * len(dids))})", dids)}
                 if dids else {})
    items = [_item(trows[int(r["k"])]) if r["rec"] == "turn" else _task_item(drows[r["k"]]) for r in keys]
    return {"total": total, "page": page, "page_size": page_size, "module": _module(f), "items": items}


def log_detail(turn_id):
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        r = c.execute(f"SELECT t.*, u.uid, u.tags_json, s.resolution, {FILE_OF_TURN} "
                      f"{FROM} WHERE t.id = ? AND {store.DEMO_FILTER}", (turn_id,)).fetchone()
    if not r:
        return None
    loads = lambda x, d: json.loads(x) if x else d   # noqa: E731
    item = _item(r)
    result = loads(r["full_json"], None)
    answer = r["answer"]
    if r["uses_personal"]:
        # 个人规范库（10/28 产品决定）：引用了用户上传文件的回答，官方库部分照常显示，个人库要点、引文与条文内容替换为提示语
        answer, result = _redact_turn(r["answer"], result, loads(r["citations_json"], []))
    return {**item, "rewritten": r["rewritten"] or "", "route": r["route"] or "", "answer": answer, "tools": loads(r["tools_json"], []),
            "stages": loads(r["stages_json"], {}), "tokens": r["tokens"], "project": loads(r["project_json"], {}),
            "result": result, "legacy": result is None}


def _redact_turn(answer, result, citations):
    """引用了个人库的一轮：返回 (遮住个人库部分的回答正文, 遮住个人库部分的完整结果)。
    回答正文按完整结果中的个人库来源（引用、条文直查、条文列表）遮挡；早期记录没有完整结果时按问答日志里的引用遮挡。"""
    if isinstance(result, dict):
        red = personal_api.redact_for_admin({**result, "answer": answer})
        return red["answer"], personal_api.redact_for_admin(result)
    return personal_api.redact_answer(answer, citations), result


def rows_for_export(f):
    """导出用：按筛选条件取最多 EXPORT_LIMIT 条 → (对话轮行, 图纸上传记录)；只含用户编号与画像标签，没有用户名或邀请码。"""
    rows, tasks = [], []
    with store._lock, store._conn() as c:
        _ensure_drawing(c)
        if _turns_wanted(f):
            where, args = _where(f)
            rows = [dict(r) for r in c.execute(f"SELECT t.*, u.uid, u.tags_json, s.resolution, {FILE_OF_TURN} "
                                               f"{FROM} WHERE {where} ORDER BY t.created_at, t.id LIMIT ?", args + [EXPORT_LIMIT])]
            for r in rows:
                r["major"], r["years"], r["org"] = _tags(r.pop("tags_json", None))
                if r.get("uses_personal"):     # 个人规范库（10/28）：导出时同样只遮住个人库部分
                    try:
                        cites = json.loads(r.get("citations_json") or "[]")
                        full = json.loads(r["full_json"]) if r.get("full_json") else None
                    except ValueError:
                        cites, full = [], None
                    r["answer"], full = _redact_turn(r["answer"], full, cites)
                    r["full_json"] = json.dumps(full, ensure_ascii=False) if full is not None else None
                    r["citations_json"] = json.dumps(personal_api.redact_for_admin({"citations": cites})["citations"],
                                                     ensure_ascii=False)
        tw = _task_where(f)
        if tw:
            tasks = [_task_item(r) for r in c.execute(f"SELECT {DCOLS} {DFROM} WHERE {tw[0]} ORDER BY d.created_at LIMIT ?",
                                                      tw[1] + [EXPORT_LIMIT])]
    return rows, tasks


# ---------- 用户账号 ----------
def _user_status(disabled, must_change):
    if disabled:
        return "已停用"
    if must_change:
        return "待改密"
    return "正常"


def _latest_ts(*vals):
    ts = [v for v in vals if v is not None]
    return max(ts) if ts else None


def update_user_tags(uid, major="", years="", org=""):
    """编辑账号画像标签（存 users.tags_json）；找不到该 uid 返回 False。"""
    auth.check_tags(major, years, org)
    key = (uid or "").strip().upper()
    if not key:
        return False
    tags = json.dumps({"major": major, "years": years, "org": org}, ensure_ascii=False)
    with store._lock, store._conn() as c:
        return c.execute("UPDATE users SET tags_json=? WHERE uid=?", (tags, key)).rowcount > 0


def users():
    """全部账号：用户名、用户编号、画像标签、注册时间、最近使用、项目数、状态、今日用量、对话与好评差评数、个人规范库（不含任何哈希与密保）。"""
    day = auth.today()
    with store._lock, store._conn() as c:
        rows = c.execute(
            "SELECT u.uid, u.username, u.tags_json, u.disabled, u.must_change, u.created_at, u.last_login_at, "
            "COALESCE(d.count, 0) AS used_today, "
            "(SELECT COUNT(*) FROM projects p WHERE p.owner = u.uid AND COALESCE(p.deleted, 0) = 0) AS projects_count, "
            "(SELECT COUNT(*) FROM turns t WHERE t.invite_code = u.uid AND COALESCE(t.opening, 0) = 0 AND " + store.QA_FILTER + " AND " + store.DEMO_FILTER + ") AS turns, "
            "(SELECT COUNT(*) FROM turns t WHERE t.invite_code = u.uid AND t.feedback = 1 AND COALESCE(t.opening, 0) = 0 AND " + store.QA_FILTER + " AND " + store.DEMO_FILTER + ") AS up, "
            "(SELECT COUNT(*) FROM turns t WHERE t.invite_code = u.uid AND t.feedback = -1 AND COALESCE(t.opening, 0) = 0 AND " + store.QA_FILTER + " AND " + store.DEMO_FILTER + ") AS down, "
            "(SELECT COUNT(*) FROM turns t WHERE t.invite_code = u.uid AND COALESCE(t.opening, 0) = 0 AND NOT " + store.QA_FILTER + " AND " + store.DEMO_FILTER + ") AS drawing_turns, "
            "(SELECT MAX(created_at) FROM turns t WHERE t.invite_code = u.uid AND " + store.DEMO_FILTER + ") AS last_turn_at "
            "FROM users u LEFT JOIN usage_daily d ON d.code = u.uid AND d.day = ? ORDER BY u.created_at, u.rowid", (day,)).fetchall()
    lib = personal_api.admin_user_stats()       # 个人规范库（10/28）：文件数、总页数、处理状态、OCR 页数（不含文件内容）
    empty = {"docs": 0, "pages": 0, "ocr_pages": 0, "by_status": {}}
    out = []
    for r in rows:
        major, years, org = _tags(r["tags_json"])
        disabled = bool(r["disabled"])
        must_change = bool(r["must_change"])
        out.append({
            "uid": r["uid"],
            "username": r["username"],
            "major": major,
            "years": years,
            "org": org,
            "disabled": disabled,
            "must_change": must_change,
            "status": _user_status(disabled, must_change),
            "projects_count": r["projects_count"],
            "created_at": r["created_at"],
            "last_login_at": r["last_login_at"],
            "last_active": _latest_ts(r["last_login_at"], r["last_turn_at"]),
            "used_today": r["used_today"],
            "turns": r["turns"],
            "up": r["up"],
            "down": r["down"],
            "good_rate": ratio(r["up"], r["up"] + r["down"]),
            "drawing_turns": r["drawing_turns"],
            "personal_library": lib.get(r["uid"], empty),
        })
    return out
