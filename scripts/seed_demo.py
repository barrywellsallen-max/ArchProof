# -*- coding: utf-8 -*-
"""造一批演示 / 测试用的假数据到指定的演示数据库：管理员账号、若干演示账号（`users` 表，带画像标签，随机密码只在终端打印一次）、近 10 天的对话、反馈、解决确认和几条异常轮次。
回答内容取自 web/e2e/fixtures/smoke.json（第 4 步冒烟的真实接口返回），不调用任何模型。
用途：管理后台的端到端测试与截图；在本机演示后台。**只在本机使用，不进部署镜像**（.dockerignore 与 Dockerfile.app 都排除了它）。

用法（管理员用户名与密码必须自己指定，脚本里没有任何默认账号或密码）：
    python scripts/seed_demo.py --db agent_data/demo.db --admin-user 用户名 --admin-password "至少10位的密码"
安全限制（不满足就拒绝运行，说明原因，不写任何东西）：
  1. 目标文件名必须是 demo*.db（例如 demo.db、demo-example.db），不能是 agent.db 这样的正式库；
  2. 目标库已存在且里面已有用户、会话或问答记录时，必须已带演示标记（meta 表 demo = 1），否则拒绝——不会往有真实数据的库里混入假数据；
  3. 写入时在库的 meta 表加演示标记（demo = 1）；管理后台看到这个标记后，每个页面顶部固定显示"演示数据：非真实使用记录"，导出的 xlsx 第一行也注明。
然后用 AGENT_DB=agent_data/demo.db 启动后端即可查看。除演示账号随机密码外，数据采用固定随机种子，每次生成分布一致。
"""
import argparse
import json
import os
import random
import secrets
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FIXTURE = ROOT / "web" / "e2e" / "fixtures" / "smoke.json"
USERS = [("建筑", "5–10 年", "设计院"), ("建筑", "3–5 年", "设计院"), ("结构", "10 年以上", "设计院"), ("给排水", "3 年以下", "施工"),
         ("暖通", "5–10 年", "咨询"), ("电气", "3–5 年", "设计院"), ("建筑", "3 年以下", "咨询"), ("其他", "10 年以上", "施工"), ("", "", "")]
QUESTIONS = ["电梯有什么要求", "住宅公共楼梯梯段净宽最小是多少", "消防电梯前室的使用面积最小是多少", "汽车库和民用建筑的防火间距", "数据中心供配电有什么要求",
             "建筑防火有哪些要求", "查一下 GB 50096 第 6.3.2 条", "无障碍坡道的坡度要求", "疏散楼梯的净宽度", "旅馆建筑的客房净高"]


def check_target(path):
    """目标库是否允许写入演示数据；允许返回 None，否则返回拒绝的原因。只读检查，不创建、不修改任何文件。"""
    import fnmatch
    import sqlite3
    if not fnmatch.fnmatch(path.name.lower(), "demo*.db"):
        return f"目标文件名必须是 demo*.db（现在是 {path.name}），演示数据只能写进专门的演示库，不能写进正式库"
    if not path.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        return f"打不开 {path.name}：{e}"
    try:
        def count(table):
            try:
                return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:        # 表不存在
                return 0
        try:
            demo = c.execute("SELECT value FROM meta WHERE key='demo'").fetchone()
        except sqlite3.Error:
            demo = None
        if demo and demo[0] == "1":
            return None
        have = {name: count(table) for name, table in (("用户账号", "users"), ("用户（邀请码）", "invites"), ("会话", "sessions"), ("问答记录", "turns"))}
        if any(have.values()):
            what = "、".join(f"{n} {v} 条" for n, v in have.items() if v)
            return f"{path.name} 里已有 {what}，而且没有演示标记（meta 表 demo = 1），不是演示库；为避免把假数据混进真实数据，拒绝写入"
        return None
    finally:
        c.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="造演示数据")
    ap.add_argument("--db", required=True, help="目标数据库路径，文件名必须是 demo*.db")
    ap.add_argument("--admin-user", required=True, help="演示库的管理员用户名（必填）")
    ap.add_argument("--admin-password", required=True, help="演示库的管理员密码（必填，至少 10 位）")
    ap.add_argument("--days", type=int, default=10)
    a = ap.parse_args(argv)
    problem = check_target(Path(a.db))
    if problem:
        print(f"拒绝运行：{problem}", file=sys.stderr)
        return 2
    os.environ["AGENT_DB"] = str(Path(a.db).resolve())
    from agent import admin, admin_stats, auth, store     # 必须在设置 AGENT_DB 之后导入

    store.DB_PATH = Path(a.db).resolve()      # 在同一个进程里被多次调用（或已导入过 agent）时也写到这个库
    try:
        admin.check_password_strength(a.admin_password)
        if not a.admin_user.strip() or len(a.admin_user.strip()) > 40:
            raise ValueError("管理员用户名不能为空，且不超过 40 个字符")
    except ValueError as e:
        print(f"拒绝运行：{e}", file=sys.stderr)
        return 2
    admin.init()
    auth.set_demo()                           # 先打演示标记，再写任何数据
    try:
        admin.create_admin(a.admin_user, a.admin_password)
    except ValueError:
        pass
    fixtures = [d["response"] for d in json.loads(FIXTURE.read_text(encoding="utf-8"))]
    rnd = random.Random(20261021)
    now = time.time()
    accounts = []
    created_passwords = []
    idx_user = 1
    for tags in USERS:
        while auth.get_user(f"demo_{idx_user:02d}"):
            idx_user += 1
        uname = f"demo_{idx_user:02d}"
        idx_user += 1
        pw = "".join(secrets.choice(auth.ALPHABET) for _ in range(12))
        u = auth.create_user(uname, pw, secq="你第一份工作所在的设计院叫什么？", secq_answer="演示设计院")
        admin_stats.update_user_tags(u["uid"], *tags)
        accounts.append(u)
        created_passwords.append((u["username"], u["uid"], pw))
    for u, pname in zip(accounts[:2], ("滨江 3# 楼 · 一类高层住宅", "城西小学教学楼")):
        with store._lock, store._conn() as c:
            if not c.execute("SELECT 1 FROM projects WHERE owner=? AND name=?", (u["uid"], pname)).fetchone():
                c.execute(
                    "INSERT INTO projects(id, owner, name, description, info_json, created_at, updated_at, deleted) VALUES (?,?,?,?,?,?,?,0)",
                    (uuid.uuid4().hex, u["uid"], pname, "", "{}", now - 86400, now - 3600),
                )
    plan = [14, 11, 9, 8, 7, 6, 4, 3, 1]                     # 每个用户的提问数（U001 最活跃；U009 只问了 1 条）
    for u, n in zip(accounts, plan):
        sid, left = None, 0
        for k in range(n):
            if left == 0:
                sid, left = f"demo-{u['uid']}-{k}", rnd.choice([1, 2, 2, 3])
            left -= 1
            idx = rnd.choice([1, 1, 5, 5, 6, 8, 9, 12, 13, 10, 11, 2, 0, 3])
            resp = json.loads(json.dumps(fixtures[idx]))
            mode = resp["answer_mode"]
            result = {"degraded": resp.get("degraded") or []}
            total_ms = rnd.randint(6000, 48000)
            roll = rnd.random()
            if roll < 0.05:                                                   # 整轮超时失败
                mode, total_ms = "FALLBACK", 61500
                resp = json.loads(json.dumps(fixtures[1]))
                resp.update(answer_mode="FALLBACK", citations=[], deprecation_notices=[], structured={"kind": "qa", "points": [], "plain": "本次规范检索超出时间上限，暂无法给出确定性的规范回答，请稍后重试。", "error": True,
                            "unconfirmed": {"missing": [], "failed": [], "limited_note": False}, "reasons": []}, answer="【回答】\n\n本次规范检索超出时间上限")
                result["degraded"] = ["整轮超出时间预算，停止调度"]
            elif roll < 0.1:                                                  # regulation_qa 出错，改用条文列表
                resp = json.loads(json.dumps(fixtures[10]))
                mode = "SEARCH"
                resp.update(notice="完整回答暂时无法生成，以下是检索到的相关条文原文，未作结论，可稍后重试", fallback_from="regulation_qa", fallback_error="超时")
                result.update(fallback_from="regulation_qa", fallback_error="超时", degraded=["regulation_qa 超时，已由代码改用条文列表"])
            elif roll < 0.14:
                result["degraded"] = ["调度模型调用失败，按规则选择工具：ReadTimeout"]
            question = QUESTIONS[idx % len(QUESTIONS)] if idx not in (0, 3) else ("这个前室的面积要求是多少" if idx == 0 else "安全疏散")
            store.get_session(sid, owner=u["uid"])
            tid, ti = store.add_turn(sid, {"user_message": question, "rewritten": resp.get("rewritten_question", ""), "route": resp.get("route", ""),
                                           "answer_mode": mode, "answer": resp.get("answer", ""), "tools": resp.get("tools", []),
                                           "citations": resp.get("citations", []), "stages": {"total_ms": total_ms, "agent_ms": 3000, "tool_ms": total_ms - 4000},
                                           "tokens": rnd.randint(3000, 15000), "project": resp.get("project_info", {}), "result": result, "invite_code": u["uid"]})
            resp.update(session_id=sid, turn_id=tid, turn_index=ti, original_question=question)
            if u["uid"] != accounts[-1]["uid"]:                               # 最后一个用户的回答不存完整结果，模拟"早期记录"
                store.save_full_result(tid, resp)
            when = now - rnd.uniform(0, a.days * 86400) if (n > 4 or k < 3) else now - rnd.uniform(0, 2 * 86400)
            with store._lock, store._conn() as c:
                c.execute("UPDATE turns SET created_at=? WHERE id=?", (when, tid))
                c.execute("UPDATE sessions SET updated_at=? WHERE id=?", (when, sid))
            r = rnd.random()
            if r < 0.45:
                store.add_feedback(sid, tid, 1, "")
            elif r < 0.6:
                store.add_feedback(sid, tid, -1, rnd.choice(["引用不准确", "答非所问", "不够完整", "其他：想要更具体的数值"]))
        with store._lock, store._conn() as c:
            sessions = [r[0] for r in c.execute("SELECT DISTINCT session_id FROM turns WHERE invite_code=?", (u["uid"],))]
        for s_id in sessions:
            v = rnd.choices(["resolved", "partial", "unresolved", "skipped", None], [5, 2, 1, 1, 2])[0]
            if v:
                store.set_resolution(s_id, v)
    n_tasks = seed_drawing(accounts, now)
    print(f"已写入 {a.db}：管理员 {a.admin_user}，账号 {len(accounts)} 个（{accounts[0]['uid']}–{accounts[-1]['uid']}），图纸记录 {n_tasks} 条")
    print("演示账号随机密码（只显示这一次）：" + "，".join(f"{uname}({uid})={pw}" for uname, uid, pw in created_passwords))
    return 0


EXAMPLES = ROOT / "docs" / "图纸自查接口示例"


def seed_drawing(accounts, now):
    """图纸自查的演示记录（10/22，供后台截图与 e2e）：完成（带 1 次重新检查和图纸对话轮）、整图问题（导出不完整）、失败、超时各一条。
    结果取自 docs/图纸自查接口示例/ 中真实处理的 D2、S1（10、21、11 号示例）；演示库没有图纸文件，定位图取图返回 figure_unavailable。
    完成时间设为最近几小时内：后端启动时的清理任务会把超过保留时长（默认 24 小时）的记录标为已过期。"""
    from agent import drawing_api, store
    if not (EXAMPLES / '10_完成_四档齐全_D2.json').is_file():
        return 0  # 公开副本不含真实图纸结果，不生成图纸演示记录。
    d2 = json.loads((EXAMPLES / "10_完成_四档齐全_D2.json").read_text(encoding="utf-8"))
    d2v1 = json.loads((EXAMPLES / "21_重新检查_结果.json").read_text(encoding="utf-8"))
    s1 = json.loads((EXAMPLES / "11_完成_导出不完整_S1.json").read_text(encoding="utf-8"))
    premise = {"stair_type": "公共", "project": "新建", "urban": True, "building_type": "住宅"}
    rows = [  # (task_id, 用户, 文件名, 状态, 整图检查, 结果, 计入额度, 耗时, 距今小时, 错误)
        ("demo-drawing-done", accounts[0], d2.get("file_name") or "D2.dwg", "done", "正常", d2["result"], 1, 21.6, 3.0, ""),
        ("demo-drawing-export", accounts[1], s1.get("file_name") or "S1.dwg", "done", "导出不完整", s1["result"], 0, 9.8, 5.0, ""),
        ("demo-drawing-failed", accounts[2], "损坏的图纸.dwg", "failed", None, None, 0, 1.2, 7.0, "处理进程异常退出（返回码 1）"),
        ("demo-drawing-timeout", accounts[3], "超大图纸.dwg", "timeout", None, None, 0, 120.0, 9.0, "处理超时（超过 120 秒）"),
    ]
    with store._lock, store._conn() as c:
        drawing_api.ensure_schema(c)
    for tid, u, name, status, whole, res, counted, secs, hours, error in rows:
        at = now - hours * 3600
        res_last = d2v1["result"] if tid == "demo-drawing-done" else res
        with store._lock, store._conn() as c:
            c.execute("INSERT OR REPLACE INTO drawing_tasks(task_id, code, file_name, size, premise_json, status, stage, created_at, started_at, "
                      "finished_at, seconds, whole_status, overall, summary_json, counted, purged, day, recheck_count, item_counts_json, error) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (tid, u["uid"], name, 2_000_000, json.dumps(premise, ensure_ascii=False), status, "完成" if status == "done" else "",
                       at, at + 1, at + 1 + secs, secs, whole, (res_last or {}).get("overall") or "",
                       json.dumps((res_last or {}).get("summary", {}), ensure_ascii=False), counted, 0,
                       time.strftime("%Y-%m-%d", time.localtime(at)), 1 if tid == "demo-drawing-done" else 0,
                       json.dumps(drawing_api.item_counts(res_last), ensure_ascii=False) if res_last else None, error))
        if res is not None:
            drawing_api._save_version(tid, 0, "原始识别", res)
        if tid == "demo-drawing-done":
            drawing_api._save_version(tid, 1, "重新检查", d2v1["result"], {}, d2v1["result"].get("corrections") or [])
            sid = "demo-drawing-chat"
            if store.count_turns(sid):           # 再次运行（追加演示数据）时不重复写这段对话
                continue
            store.get_session(sid, owner=u["uid"])
            for k, (msg, mode, opening) in enumerate((("图纸核对：" + name, "DRAWING", True), ("2 层层高是多少", "DRAWING", False),
                                                       ("卫生间门最小宽度是多少", "FULL", False))):
                t_id, _ = store.add_turn(sid, {"user_message": msg, "rewritten": "", "route": "", "answer_mode": mode, "answer": "（演示回答）",
                                               "tools": [], "citations": [], "stages": {"total_ms": 800 + 3000 * k}, "tokens": 0, "project": {},
                                               "result": {}, "invite_code": u["uid"], "drawing_task_id": tid, "opening": opening,
                                               # 阶段 3 任务 ④：第二轮是图上的评论标注（管理后台日志显示"图上评论：视图图名 · 位置"）
                                               **({"anchor": {"view_id": "view-0", "x": 4800, "y": 2200, "kind": "point", "view_title": "标准层平面图",
                                                              "object": {"object_id": "room-liv", "kind": "房间", "label": "U01 客厅", "rule_codes": []}}} if k == 1 else {})})
                with store._lock, store._conn() as c:
                    c.execute("UPDATE turns SET created_at=? WHERE id=?", (at + 60 + 30 * k, t_id))
            s = store.get_session(sid)
            s["state"]["drawing_task_id"] = tid
            store.save_session(s)
    return len(rows)


if __name__ == "__main__":
    sys.exit(main())
