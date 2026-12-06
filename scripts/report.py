# -*- coding: utf-8 -*-
"""测试期统计：按用户编号（账号制，旧邀请码数据归档不计）统计提问数、点赞 / 点踩数、好评率，并导出全部问答日志为 xlsx（供每周复盘）。
网页上的管理后台（/admin）提供同样的查看与导出；这个脚本留给不方便登录后台时使用。

用法（项目根目录；Docker 部署时在 app 容器内执行，见 docs/部署说明.md）：
    python scripts/report.py                       打印统计，并导出 agent_data/问答日志_日期.xlsx
    python scripts/report.py --out D:/x.xlsx       指定导出文件
    python scripts/report.py --since 2026-11-01    只统计该日期（北京时间）及之后的问答
    python scripts/report.py --no-xlsx             只打印统计
口径：好评率 = 点赞轮数 / 有评价的轮数，同一轮多次评价以最新一次为准（turns.feedback）；
降级轮数 = regulation_qa 出错、改用 search_clauses 给条文列表的轮次；
规定任务 = 每个用户的前 TASK_QUESTION_COUNT（.env，默认 5）条提问，之后为自主提问；
问题解决状态 = 该轮所在对话的最终确认（已解决 / 部分解决 / 未解决 / 跳过 / 未确认）。
用户一律以用户编号（U001……）和画像标签标识；导出文件里没有用户名、密码与邀请码，也没有任何备注。
"""
import argparse
import json
import sqlite3
import sys
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import admin_stats, auth, store  # noqa: E402

BJ = timezone(timedelta(hours=8))
KIND_LABEL = {"task": "规定任务", "self": "自主提问"}
LOG_COLUMNS = ["时间", "模块", "用户编号", "专业", "从业年限", "单位类型", "会话", "轮次", "该用户第几条", "规定任务/自主", "问题", "改写后的问题",
               "档位", "路由", "引用", "反馈", "反馈原因", "对话解决状态", "耗时(秒)", "token", "项目信息", "降级", "异常",
               "图纸任务", "文件名", "图纸状态", "问题项", "建议项", "需核对项", "未发现问题项", "是否计入额度", "重新检查次数", "关联对话轮数"]
MODULE_LABEL = {"qa": "规范检索", "drawing": "图纸自查"}
N_DRAWING_COLS = 10           # 末尾的图纸自查列（图纸任务 … 关联对话轮数）


def load(db_path, since=None):
    """读取全部账号轮次（含用户编号、画像标签、所在对话的解决状态；旧邀请码数据归档不计）。"""
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT t.*, u.uid, u.tags_json, s.resolution FROM turns t JOIN users u ON u.uid = t.invite_code "
            "LEFT JOIN sessions s ON s.id = t.session_id ORDER BY t.created_at, t.id")]
    except sqlite3.OperationalError:       # 还没建过 users 表（旧库归档）
        rows = []
    try:                                   # 图纸对话轮的文件名（10/22，日志"文件名"列）
        files = dict(c.execute("SELECT task_id, file_name FROM drawing_tasks").fetchall())
    except sqlite3.OperationalError:
        files = {}
    for r in rows:
        r["major"], r["years"], r["org"] = admin_stats._tags(r.pop("tags_json", None))
        r["dt_file"] = files.get(r.get("drawing_task_id") or "", "")
    c.close()
    rows = [r for r in rows if not r.get("opening") and not r.get("is_demo")]       # 图纸核对的开场回答与示例导入轮次不计入统计与导出
    if since:
        t0 = datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=BJ).timestamp()
        rows = [r for r in rows if r["created_at"] >= t0]
    return rows


def cite_text(citations_json):
    try:
        cites = json.loads(citations_json or "[]")
    except ValueError:
        return ""
    # 个人规范库的引用不导出规范编号与条文号（只对上传者本人可见，10/28）
    return "；".join("个人库条文" if c.get("tier") == "personal" else f"{c.get('standard_code', '')} 第 {c.get('clause_id', '')} 条"
                    for c in cites if c.get("used", True) and (c.get("standard_code") or c.get("tier") == "personal"))


def fallback_of(row):
    """regulation_qa 出错后改用 search_clauses 的轮次：返回 (fallback_from, 错误类型)，否则 ("", "")。"""
    try:
        res = json.loads(row.get("result_json") or "{}")
    except ValueError:
        return "", ""
    return res.get("fallback_from") or "", res.get("fallback_error") or ""


def kind_of(row):
    if row.get("drawing_task_id"):
        return None
    return "task" if (row.get("seq") or 0) <= admin_stats.task_count() else "self"


def stats(rows):
    """按用户编号汇总：提问数、规定任务 / 自主提问数、点赞、点踩、好评率、降级轮数。"""
    out = OrderedDict()
    for r in rows:
        uid = r.get("uid") or ""
        s = out.setdefault(uid, {"uid": uid or "（无账号）", "major": r.get("major") or "", "turns": 0, "task": 0, "self": 0,
                                 "likes": 0, "dislikes": 0, "fallbacks": 0, "drawing": 0})
        if r.get("drawing_task_id"):        # 图纸自查模块的对话轮：单独计数，不计入规范检索的提问、规定任务与好评率（10/22）
            s["drawing"] += 1
            continue
        s["turns"] += 1
        s[kind_of(r)] += 1
        s["likes"] += r["feedback"] == 1
        s["dislikes"] += r["feedback"] == -1
        s["fallbacks"] += bool(fallback_of(r)[0])
    for s in out.values():
        rated = s["likes"] + s["dislikes"]
        s["rated"] = rated
        s["good_rate"] = s["likes"] / rated if rated else None
    return list(out.values())


def total(items):
    t = {"uid": "合计", "major": "", "turns": sum(s["turns"] for s in items), "task": sum(s["task"] for s in items),
         "self": sum(s["self"] for s in items), "likes": sum(s["likes"] for s in items), "dislikes": sum(s["dislikes"] for s in items),
         "fallbacks": sum(s["fallbacks"] for s in items), "drawing": sum(s.get("drawing", 0) for s in items)}
    t["rated"] = t["likes"] + t["dislikes"]
    t["good_rate"] = t["likes"] / t["rated"] if t["rated"] else None
    return t


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def log_rows(rows):
    out = []
    for r in rows:
        try:
            total_ms = json.loads(r["stages_json"] or "{}").get("total_ms")
        except ValueError:
            total_ms = None
        total_ms = r.get("total_ms") or total_ms
        fb_from, fb_err = fallback_of(r)
        abnormal = [n for n, k in (("整轮超时失败", "is_timeout"), ("改用条文列表", "is_fallback"), ("调度降级", "is_degraded")) if r.get(k)]
        tid = r.get("drawing_task_id") or ""
        out.append([datetime.fromtimestamp(r["created_at"], BJ).strftime("%Y-%m-%d %H:%M:%S"), MODULE_LABEL["drawing" if tid else "qa"],
                    r.get("uid") or "", r.get("major") or "",
                    r.get("years") or "", r.get("org") or "", r["session_id"], r["idx"] + 1, (r.get("seq") or None) if not tid else None,
                    KIND_LABEL.get(kind_of(r), ""),
                    r["user_message"], r["rewritten"] or "", r["answer_mode"] or "", r["route"] or "", cite_text(r["citations_json"]),
                    {1: "👍", -1: "👎"}.get(r["feedback"], ""), r["feedback_reason"] or "",
                    admin_stats.RESOLUTION_LABEL.get(r.get("resolution"), "未确认"),
                    round(total_ms / 1000, 1) if total_ms else None, r["tokens"], r["project_json"] or "",
                    f"{fb_from} → search_clauses（{fb_err}）" if fb_from else "", "、".join(abnormal),
                    tid or "", (r.get("dt_file") or "") if tid else ""] + [None] * (N_DRAWING_COLS - 2))
    return out


def task_rows(tasks):
    """图纸自查的上传记录（admin_stats._task_item）→ 日志表的行：通用列与图纸列填写，只适用于问答的列留空。"""
    out = []
    for t in tasks:
        row = [None] * len(LOG_COLUMNS)

        def put(col, v):
            row[LOG_COLUMNS.index(col)] = v
        put("时间", datetime.fromtimestamp(t["created_at"], BJ).strftime("%Y-%m-%d %H:%M:%S"))
        put("模块", MODULE_LABEL["drawing"])
        for col, k in (("用户编号", "uid"), ("专业", "major"), ("从业年限", "years"), ("单位类型", "org"), ("图纸任务", "task_id"),
                       ("文件名", "filename"), ("图纸状态", "drawing_status_label"), ("重新检查次数", "recheck_count"),
                       ("关联对话轮数", "chat_turns")):
            put(col, t.get(k))
        put("耗时(秒)", round(t["seconds"], 1) if t.get("seconds") else None)
        put("是否计入额度", "是" if t.get("counted") else "否")
        put("异常", t["drawing_status_label"] if t.get("abnormal") else "")
        for k in ("问题", "建议", "需核对", "未发现问题"):      # 列名加"项"：避免与问答日志的"问题"列重名（10/29 档位改名）
            put(f"{k}项", (t.get("counts") or {}).get(k))
        out.append((t["created_at"], row))
    return out


DEMO_NOTE = "演示数据：非真实使用记录"


def export_xlsx(path, rows, demo=False, tasks=()):
    """path 可以是文件路径，也可以是 BytesIO（管理后台导出用）。demo = True（演示库）时每张表第一行注明"演示数据：非真实使用记录"，表头顺延到第 2 行。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    items = stats(rows)
    wb = Workbook()
    ws = wb.active
    ws.title = "汇总"
    if demo:
        ws.append([DEMO_NOTE])
    ws.append(["用户编号", "专业", "提问数", "规定任务", "自主提问", "点赞", "点踩", "有评价轮数", "好评率", "降级轮数", "图纸对话轮数"])
    for s in items + [total(items)]:
        ws.append([s["uid"], s["major"], s["turns"], s["task"], s["self"], s["likes"], s["dislikes"], s["rated"], pct(s["good_rate"]), s["fallbacks"],
                   s.get("drawing", 0)])
    ws2 = wb.create_sheet("问答日志")
    if demo:
        ws2.append([DEMO_NOTE])
    ws2.append(LOG_COLUMNS)
    merged = [(r["created_at"], row) for r, row in zip(rows, log_rows(rows))] + task_rows(tasks)
    for _, row in sorted(merged, key=lambda x: x[0]):      # 对话轮与图纸上传记录按时间合并
        ws2.append(row)
    widths = {"问题": 40, "改写后的问题": 40, "引用": 50, "反馈原因": 30, "项目信息": 30, "时间": 20, "会话": 14, "降级": 28, "异常": 20,
              "图纸任务": 26, "文件名": 30}
    head = 2 if demo else 1
    for sheet in (ws, ws2):
        for cell in sheet[head]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = f"A{head + 1}"
        if demo:
            sheet["A1"].font = Font(bold=True, color="B22222")
    for i, name in enumerate(LOG_COLUMNS, 1):
        ws2.column_dimensions[get_column_letter(i)].width = widths.get(name, 12)
    wb.save(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="按用户编号统计提问与反馈，并导出问答日志")
    ap.add_argument("--out", help="xlsx 导出路径（默认 agent_data/问答日志_日期.xlsx）")
    ap.add_argument("--since", help="只统计该日期（北京时间，YYYY-MM-DD）及之后")
    ap.add_argument("--no-xlsx", action="store_true", help="只打印统计，不导出")
    a = ap.parse_args(argv)
    rows = load(store.DB_PATH, a.since)
    items = stats(rows)
    print(f"{'用户编号':<10}{'专业':<8}{'提问数':>6}{'规定':>6}{'自主':>6}{'点赞':>6}{'点踩':>6}{'好评率':>9}{'降级':>6}")
    for s in items + [total(items)]:
        print(f"{s['uid']:<12}{s['major']:<8}{s['turns']:>6}{s['task']:>6}{s['self']:>6}{s['likes']:>6}{s['dislikes']:>6}"
              f"{pct(s['good_rate']):>9}{s['fallbacks']:>6}")
    if not a.no_xlsx:
        out = Path(a.out) if a.out else store.DB_PATH.parent / f"问答日志_{datetime.now(BJ):%Y%m%d}.xlsx"
        out.parent.mkdir(parents=True, exist_ok=True)
        export_xlsx(out, rows, demo=auth.is_demo())
        print(f"已导出 {len(rows)} 条问答日志：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
