# -*- coding: utf-8 -*-
"""阶段 2 任务 ③：项目记忆与窗口记忆的提取、注入、管理与导出导入。

口径见 docs/阶段2方案_项目制与项目记忆.md 第 3.2、6 节与 docs/提示词改动_阶段2记忆提取_20261121.md：
- 只在用户消息命中 CUE_RE 时调用一次模型提取；不改变任何规则判定，也不进检索内部节点与 regulation_qa 参数；
- 在项目里的窗口（project_id 非空、项目未删除，不论 info_mismatch）共用项目记忆；其余使用窗口记忆；
- 没有生效记忆时，注入段落整段不出现，调度模型收到的消息与改动前逐字节相同。
"""
import io
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import uuid
import zipfile
from datetime import datetime

from . import auth, events, glm, members, project, store

CATEGORIES = ("项目事实", "检查范围", "回答偏好")
PROJECT_LIMIT = 50
SESSION_LIMIT = 20
INJECT_LIMIT = 20
EXTRACT_EXISTING_LIMIT = 30
MAX_ITEMS_PER_EXTRACT = 5
TEXT_MIN_LEN = 2
TEXT_MAX_LEN = 60
TIMEOUT_S = 15
MIN_LEFT_S = 5.0
IMPORT_MAX_BYTES = 200 * 1024
IMPORT_MAX_ITEMS = 200
IMPORT_TOKEN_TTL_S = 30 * 60
PRODUCT_NAMES = ("筑查", "建筑规范智能检索助手")   # 导入兼容新旧两个产品名

CUE_RE = re.compile(project.CUE_RE.pattern + r"|一梯|两梯|梯[一二两三四五六]户|楼梯|前室|阳台|电梯|人防|地下室|户型|套型|只查|只看|只要|不查|不看|不考虑|不用管|优先|引用|原文|先给结论|以后|今后|记住|一直|都按")

SYSTEM = """你从建筑设计咨询对话的一句用户消息中，找出用户明确陈述、以后的提问还会用到的长期信息，写成"项目记忆"。只输出一个 JSON 对象：{"items": [...]}；没有可记的内容时输出 {"items": []}。
每个条目：{"category": "项目事实" | "检查范围" | "回答偏好", "text": "不超过 60 字的一句话", "replaces": ["已有记忆的编号"]}，replaces 可省略。
三类：
- 项目事实：用户自己项目的具体设计条件，以后提问会用到，如"标准层为一梯四户，设两部剪刀楼梯，前室共用""地下一层设人防，战时为二等人员掩蔽所""阳台为封闭阳台"。
- 检查范围：用户明确限定或排除的规范、专业或内容，如"只看住宅设计相关规范，不看公共建筑""暂不考虑人防"。
- 回答偏好：用户明确提出、要求以后都这样做的回答方式，如"回答先给结论再列条文""引用规范时附条文原文"。
规则：
1. 只记用户在这条消息里明确说的，不推测、不补充、不换算。问题本身不是项目事实（"住宅楼梯梯段净宽是多少"是提问，什么都不记）。
2. 以下六项属于"项目信息"，由系统另行记录，不要写进记忆：建筑类型、建筑高度、层数、用地性质、所在地区、耐火等级（如"18 层住宅""建筑高度 54 m""项目在上海""耐火等级二级"都不记）。同一句里还有其他可记内容时，只记其他内容。
3. 不记规范条文、条文编号、限值和规范结论；不记对系统回答的评价（如"这个回答不对"）；不记与项目无关的闲谈。
4. 只针对这一次的要求不记（如"这次简短点"）；用户说"以后""都""一直""这个项目"等表示长期的，才记为回答偏好或检查范围。
5. text 用陈述句，去掉"我""我们"，不超过 60 字；与已有记忆意思相同的，不要重复输出。
6. 用户改了说法、与已有记忆矛盾时，输出新的条目，并在 replaces 里写被替代的已有记忆编号（只能用下面列出的编号）。"""

_INFO_FIELD_RE = re.compile(
    r"\d+\s*层"
    r"|\d+(?:\.\d+)?\s*(?:m|米)"
    r"|耐火等级"
    r"|[一二三四]级"
    r"|(?:住宅|宿舍|旅馆|办公楼|商场|汽车库|数据中心)$"
    r"|[\u4e00-\u9fff]{2,6}(?:省|市|自治区)"
    r"|用地",
    re.IGNORECASE,
)
_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")

_import_lock = threading.Lock()
_import_tokens = {}


class MemoryStoreError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def has_cue(message):
    return bool(CUE_RE.search(message or ""))


def _norm_text(s):
    """用于去重比较：NFKC 后去掉空白与标点并转小写。"""
    t = unicodedata.normalize("NFKC", s or "")
    return "".join(
        ch for ch in t
        if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    ).lower()


def _is_duplicate(norm_candidate, existing_norms):
    if not norm_candidate:
        return True
    for norm_old in existing_norms:
        if not norm_old:
            continue
        if norm_candidate == norm_old or norm_candidate in norm_old or norm_old in norm_candidate:
            return True
    return False


def _passes_project_info_filter(text):
    """防模型漏掉规则 2：去掉六字段模式命中部分后，剩余汉字不足 4 个则丢弃。"""
    stripped = _INFO_FIELD_RE.sub("", text or "")
    return len(_HANZI_RE.findall(stripped)) >= 4


def _active_scope_project(c, owner, project_id):
    """只要 project_id 非空且所属项目存在且未删除（不论 info_mismatch），记忆即按项目共用。
    阶段 5 任务 ① 起 owner（访问人）是项目所有者或成员即可；不是成员（含被移除、退出）按不在项目里处理。"""
    if not project_id:
        return None
    if owner:
        if members.access_in_conn(c, owner, project_id) is None:
            return None
        row = c.execute(
            "SELECT id, name FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
    else:
        row = c.execute(
            "SELECT id, name FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
            (project_id,),
        ).fetchone()
    return dict(row) if row else None


def _row_to_item(row, window_titles=None, include_forgotten=False):
    try:
        src = json.loads(row["source_json"] or "{}")
        if not isinstance(src, dict):
            src = {}
    except ValueError:
        src = {}
    sid = src.get("session_id") or row["session_id"] or ""
    wtitle = src.get("window_title") or src.get("窗口标题") or ""
    if not wtitle and sid and window_titles is not None:
        wtitle = window_titles.get(sid, "")
    source = {"session_id": sid, "window_title": wtitle}
    if row["origin"] == "import":
        if src.get("file_name"):
            source["file_name"] = src["file_name"]
        if src.get("exported_by"):
            source["exported_by"] = src["exported_by"]
    item = {
        "id": row["id"],
        "category": row["category"],
        "text": row["text"],
        "origin": row["origin"],
        "source": source,
        "uses": int(row["uses"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_forgotten:
        item["forgotten_at"] = row["forgotten_at"]
    return item


def _load_window_titles(c, rows):
    sids = set()
    for r in rows:
        if r["session_id"]:
            sids.add(r["session_id"])
        try:
            src = json.loads(r["source_json"] or "{}")
            if isinstance(src, dict) and src.get("session_id"):
                sids.add(src["session_id"])
        except ValueError:
            pass
    if not sids:
        return {}
    placeholders = ",".join("?" for _ in sids)
    trows = c.execute(
        f"SELECT s.id, s.title, s.custom_title, (SELECT user_message FROM turns t WHERE t.session_id=s.id ORDER BY idx LIMIT 1) AS first_msg "
        f"FROM sessions s WHERE s.id IN ({placeholders})",
        tuple(sids),
    ).fetchall()
    return {
        tr["id"]: (tr["custom_title"] if tr["custom_title"] else (tr["title"] if tr["title"] else (tr["first_msg"] or "")[:30]))
        for tr in trows
    }


def list_for_extract(owner, project_id=None, session_id=None):
    """提取提示词使用的当前生效记忆列表（按 updated_at 倒序最多 30 条）。"""
    with store._lock, store._conn() as c:
        if project_id:
            rows = c.execute(
                "SELECT id, category, text FROM memories "
                "WHERE project_id=? AND forgotten_at IS NULL "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?",
                (project_id, EXTRACT_EXISTING_LIMIT),
            ).fetchall()
        elif session_id:
            rows = c.execute(
                "SELECT id, category, text FROM memories "
                "WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?",
                (owner, session_id, EXTRACT_EXISTING_LIMIT),
            ).fetchall()
        else:
            rows = []
    return [dict(r) for r in rows]


def _build_user_message(message, existing):
    items = (existing or [])[:EXTRACT_EXISTING_LIMIT]
    lines = ["已有记忆（编号：类别｜内容）："]
    alias_map = {}
    if not items:
        lines.append("无")
    else:
        for i, item in enumerate(items, 1):
            alias = f"m{i}"
            alias_map[alias] = item["id"]
            lines.append(f"{alias}：{item['category']}｜{item['text']}")
    lines.append(f"用户消息：{(message or '')[:500]}")
    return "\n".join(lines), alias_map


def extract(message, existing, deadline=None, timeout=TIMEOUT_S):
    """从用户消息提取记忆候选。返回 (candidates, call_record)；不命中线索词时不调用模型，返回 ([], None)。"""
    if not has_cue(message):
        return [], None
    user_msg, alias_map = _build_user_message(message, existing)
    try:
        msg, usage, ms = glm.chat(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_msg}],
            temperature=0,
            json_mode=True,
            timeout=timeout,
            retries=2,
            retry_on={"429"},
            deadline=deadline,
        )
        raw_text = re.sub(r"^```(?:json)?|```$", "", (msg.get("content") or "").strip()).strip() or "{}"
        out = json.loads(raw_text)
    except glm.GLMError as e:
        return [], {"ms": 0, "tokens": 0, "error": str(e)[:200], "kind": e.kind}
    except ValueError as e:
        return [], {"ms": 0, "tokens": 0, "error": str(e)[:200], "kind": "parse"}
    if not isinstance(out, dict) or not isinstance(out.get("items"), list):
        return [], {"ms": ms, "tokens": usage.get("total_tokens", 0), "error": "schema: missing items list", "kind": "schema"}
    candidates = []
    for raw_item in out["items"][:MAX_ITEMS_PER_EXTRACT]:
        if not isinstance(raw_item, dict):
            continue
        replaces = []
        raw_rep = raw_item.get("replaces")
        if isinstance(raw_rep, list):
            seen = set()
            for r in raw_rep:
                if isinstance(r, str) and r in alias_map:
                    real_id = alias_map[r]
                    if real_id not in seen:
                        seen.add(real_id)
                        replaces.append(real_id)
        candidates.append({
            "category": raw_item.get("category"),
            "text": raw_item.get("text"),
            "replaces": replaces,
        })
    return candidates, {"ms": ms, "tokens": usage.get("total_tokens", 0), "error": ""}


def _notice_for_writes(is_project, added_texts, updated_texts, hit_limit, limit):
    scope_name = "项目记忆" if is_project else "窗口记忆"
    parts = []
    if updated_texts:
        parts.append(f"已更新{scope_name}：" + "；".join(updated_texts))
    if added_texts:
        parts.append(f"已记入{scope_name}：" + "；".join(added_texts))
    if hit_limit:
        parts.append(f"{scope_name}已满 {limit} 条，请在{scope_name}里整理")
    return "。".join(parts)


def apply(candidates, owner, project_id=None, session_id=None, turn_id=None, window_title="", alias_map=None):
    """对候选记忆做代码校验、去重、替代、上限检查并写库。返回 {updates, notice}。"""
    if not candidates:
        return {"updates": [], "notice": ""}
    is_project = bool(project_id)
    limit = PROJECT_LIMIT if is_project else SESSION_LIMIT
    now = time.time()
    updates = []
    added_texts = []
    updated_texts = []
    hit_limit = False

    with store._lock, store._conn() as c:
        if is_project:
            rows = c.execute(       # 项目记忆全体成员共用：每条的 owner 是写入人（来源账号）
                "SELECT id, text FROM memories WHERE project_id=? AND forgotten_at IS NULL",
                (project_id,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, text FROM memories WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL",
                (owner, session_id),
            ).fetchall()
        active = {r["id"]: _norm_text(r["text"]) for r in rows}

        for cand in candidates[:MAX_ITEMS_PER_EXTRACT]:
            if not isinstance(cand, dict):
                continue
            cat = cand.get("category")
            if cat not in CATEGORIES:
                continue
            raw_text = cand.get("text")
            if not isinstance(raw_text, str):
                continue
            text = raw_text.strip()
            if not (TEXT_MIN_LEN <= len(text) <= TEXT_MAX_LEN):
                continue
            if not _passes_project_info_filter(text):
                continue

            rep_ids = []
            seen_rep = set()
            for r in (cand.get("replaces") or []):
                if not isinstance(r, str):
                    continue
                real_id = alias_map[r] if (alias_map and r in alias_map) else r
                if real_id in active and real_id not in seen_rep:
                    seen_rep.add(real_id)
                    rep_ids.append(real_id)

            norm_new = _norm_text(text)
            other_norms = [norm_val for mid, norm_val in active.items() if mid not in seen_rep]
            if _is_duplicate(norm_new, other_norms):
                continue

            if len(active) - len(rep_ids) >= limit:
                hit_limit = True
                continue

            for rid in rep_ids:
                c.execute("UPDATE memories SET forgotten_at=? WHERE id=?", (now, rid))     # rid 来自上面按本范围查出的 active
                active.pop(rid, None)

            mid = uuid.uuid4().hex
            src_obj = {"session_id": session_id or "", "turn_id": turn_id, "window_title": window_title or ""}
            c.execute(
                "INSERT INTO memories(id, owner, project_id, session_id, category, text, origin, source_json, uses, created_at, updated_at, forgotten_at, last_used_at) "
                "VALUES (?,?,?,?,?,?,?,?,0,?,?,NULL,NULL)",
                (
                    mid,
                    owner,
                    project_id if is_project else None,
                    session_id,
                    cat,
                    text,
                    "auto",
                    json.dumps(src_obj, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            active[mid] = norm_new
            updates.append({"id": mid, "category": cat, "text": text, "replaced": rep_ids})
            if rep_ids:
                updated_texts.append(text)
            else:
                added_texts.append(text)

    notice = _notice_for_writes(is_project, added_texts, updated_texts, hit_limit, limit)
    return {"updates": updates, "notice": notice}


def context_block(session_dict, actor=None):
    """组装注入调度模型上下文的记忆段（最多 20 条）；无生效记忆时返回空字符串且不写库。
    actor（阶段 5 任务 ①）：本轮发言人；成员在共享图纸窗口里发言时项目记忆按发言人的成员身份判断，不给时用窗口所有人（与原来相同）。"""
    if not session_dict or not session_dict.get("id"):
        return ""
    sid = session_dict["id"]
    owner = actor or session_dict.get("invite_code") or ""
    pid = session_dict.get("project_id")

    with store._lock, store._conn() as c:
        proj = _active_scope_project(c, owner, pid)
        if proj:
            rows = c.execute(       # 项目记忆取全体成员写入的（单成员项目与原来相同）
                "SELECT id, category, text FROM memories "
                "WHERE project_id=? AND forgotten_at IS NULL "
                "ORDER BY MAX(COALESCE(updated_at, 0), COALESCE(last_used_at, 0)) DESC, created_at DESC, rowid DESC LIMIT ?",
                (proj["id"], INJECT_LIMIT),
            ).fetchall()
            header = "项目记忆（用户此前明确说过的，供理解提问与改写检索问题；不改变规范结论）："
        else:
            if owner:
                rows = c.execute(
                    "SELECT id, category, text FROM memories "
                    "WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL "
                    "ORDER BY MAX(COALESCE(updated_at, 0), COALESCE(last_used_at, 0)) DESC, created_at DESC, rowid DESC LIMIT ?",
                    (owner, sid, INJECT_LIMIT),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT id, category, text FROM memories "
                    "WHERE COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL "
                    "ORDER BY MAX(COALESCE(updated_at, 0), COALESCE(last_used_at, 0)) DESC, created_at DESC, rowid DESC LIMIT ?",
                    (sid, INJECT_LIMIT),
                ).fetchall()
            header = "窗口记忆（用户此前明确说过的，供理解提问与改写检索问题；不改变规范结论）："

        if not rows:
            return ""
        now = time.time()
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in ids)
        c.execute(
            f"UPDATE memories SET uses = COALESCE(uses, 0) + 1, last_used_at = ? WHERE id IN ({placeholders})",
            (now, *ids),
        )
    lines = [header]
    lines.extend(f"- [{r['category']}] {r['text']}" for r in rows)
    return "\n".join(lines)


# ---------- 查看 / 添加 / 编辑 / 忘记 ----------
def _require_project(c, project_id, owner):
    """owner（访问人）须是项目所有者或成员；否则 404。"""
    row = c.execute(
        "SELECT * FROM projects WHERE id=? AND COALESCE(deleted, 0)=0",
        (project_id,),
    ).fetchone()
    if not row or members.access_in_conn(c, owner, project_id) is None:
        raise MemoryStoreError(404, "project_not_found", "项目不存在")
    return row


def _require_session(c, sid, owner):
    row = c.execute(
        "SELECT * FROM sessions WHERE id=? AND invite_code=? AND COALESCE(deleted, 0)=0",
        (sid, owner),
    ).fetchone()
    if not row:
        raise MemoryStoreError(404, "session_not_found", "窗口不存在")
    return row


def _validate_manual_fields(category, text):
    if category not in CATEGORIES:
        raise MemoryStoreError(400, "invalid_input", "类别只能是：项目事实、检查范围、回答偏好")
    if not isinstance(text, str):
        raise MemoryStoreError(400, "invalid_input", f"记忆内容需为 {TEXT_MIN_LEN}–{TEXT_MAX_LEN} 个字")
    clean_text = text.strip()
    if not (TEXT_MIN_LEN <= len(clean_text) <= TEXT_MAX_LEN):
        raise MemoryStoreError(400, "invalid_input", f"记忆内容需为 {TEXT_MIN_LEN}–{TEXT_MAX_LEN} 个字")
    return category, clean_text


def list_project_memories(project_id, owner, include_forgotten=False, limit=None):
    with store._lock, store._conn() as c:
        _require_project(c, project_id, owner)
        sql = "SELECT * FROM memories WHERE project_id=?"
        if not include_forgotten:
            sql += " AND forgotten_at IS NULL"
        sql += " ORDER BY updated_at DESC, created_at DESC, rowid DESC"
        args = [project_id]
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        rows = c.execute(sql, tuple(args)).fetchall()
        titles = _load_window_titles(c, rows)
    return [_row_to_item(r, window_titles=titles, include_forgotten=include_forgotten) for r in rows]


def list_session_memories(sid, owner, include_forgotten=False):
    with store._lock, store._conn() as c:
        srow = _require_session(c, sid, owner)
        if _active_scope_project(c, owner, srow["project_id"]):
            raise MemoryStoreError(409, "in_project", "这个窗口已在项目中，请查看项目记忆")
        sql = "SELECT * FROM memories WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=?"
        if not include_forgotten:
            sql += " AND forgotten_at IS NULL"
        sql += " ORDER BY updated_at DESC, created_at DESC, rowid DESC"
        rows = c.execute(sql, (owner, sid)).fetchall()
        titles = _load_window_titles(c, rows)
    return [_row_to_item(r, window_titles=titles, include_forgotten=include_forgotten) for r in rows]


def add_project_memory(project_id, owner, category, text):
    cat, clean_text = _validate_manual_fields(category, text)
    norm_new = _norm_text(clean_text)
    now = time.time()
    with store._lock, store._conn() as c:
        _require_project(c, project_id, owner)
        existing = c.execute(
            "SELECT text FROM memories WHERE project_id=? AND forgotten_at IS NULL",
            (project_id,),
        ).fetchall()
        if len(existing) >= PROJECT_LIMIT:
            raise MemoryStoreError(409, "memory_limit", f"项目记忆已满 {PROJECT_LIMIT} 条，请在项目记忆里整理")
        if _is_duplicate(norm_new, [_norm_text(r["text"]) for r in existing]):
            raise MemoryStoreError(409, "duplicate_memory", "已有相同或包含此内容的记忆")
        mid = uuid.uuid4().hex
        c.execute(
            "INSERT INTO memories(id, owner, project_id, session_id, category, text, origin, source_json, uses, created_at, updated_at, forgotten_at, last_used_at) "
            "VALUES (?,?,?,NULL,?,?,'manual','{}',0,?,?,NULL,NULL)",
            (mid, owner, project_id, cat, clean_text, now, now),
        )
        events.record_in_conn(c, project_id, owner, "memory_add", f"添加项目记忆：{clean_text}", {"memory_id": mid}, now=now)
        row = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
    return _row_to_item(row)


def add_session_memory(sid, owner, category, text):
    cat, clean_text = _validate_manual_fields(category, text)
    norm_new = _norm_text(clean_text)
    now = time.time()
    with store._lock, store._conn() as c:
        srow = _require_session(c, sid, owner)
        if _active_scope_project(c, owner, srow["project_id"]):
            raise MemoryStoreError(409, "in_project", "这个窗口已在项目中，请添加到项目记忆")
        existing = c.execute(
            "SELECT text FROM memories WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL",
            (owner, sid),
        ).fetchall()
        if len(existing) >= SESSION_LIMIT:
            raise MemoryStoreError(409, "memory_limit", f"窗口记忆已满 {SESSION_LIMIT} 条，请在窗口记忆里整理")
        if _is_duplicate(norm_new, [_norm_text(r["text"]) for r in existing]):
            raise MemoryStoreError(409, "duplicate_memory", "已有相同或包含此内容的记忆")
        titles = _load_window_titles(c, [])
        trow = c.execute(
            "SELECT s.title, s.custom_title, (SELECT user_message FROM turns t WHERE t.session_id=s.id ORDER BY idx LIMIT 1) AS first_msg "
            "FROM sessions s WHERE s.id=?",
            (sid,),
        ).fetchone()
        wtitle = (trow["custom_title"] if trow and trow["custom_title"] else (trow["title"] if trow and trow["title"] else ((trow["first_msg"] or "")[:30] if trow else "")))
        mid = uuid.uuid4().hex
        src_json = json.dumps({"session_id": sid, "window_title": wtitle}, ensure_ascii=False)
        c.execute(
            "INSERT INTO memories(id, owner, project_id, session_id, category, text, origin, source_json, uses, created_at, updated_at, forgotten_at, last_used_at) "
            "VALUES (?,?,NULL,?,?,?,'manual',?,0,?,?,NULL,NULL)",
            (mid, owner, sid, cat, clean_text, src_json, now, now),
        )
        row = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
        titles = {sid: wtitle}
    return _row_to_item(row, window_titles=titles)


def _active_memory_row(c, mid, owner):
    """项目记忆：项目所有者与成员都能编辑 / 忘记（owner 字段是写入人，不限制）；窗口记忆只有本人。"""
    row = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
    if not row:
        raise MemoryStoreError(404, "memory_not_found", "记忆不存在")
    if not row["project_id"] and row["owner"] != owner:
        raise MemoryStoreError(404, "memory_not_found", "记忆不存在")
    if row["project_id"]:
        if not _active_scope_project(c, owner, row["project_id"]):
            raise MemoryStoreError(404, "memory_not_found", "记忆不存在")
    elif row["session_id"]:
        srow = c.execute(
            "SELECT COALESCE(deleted, 0) AS deleted FROM sessions WHERE id=? AND invite_code=?",
            (row["session_id"], owner),
        ).fetchone()
        if not srow or srow["deleted"]:
            raise MemoryStoreError(404, "memory_not_found", "记忆不存在")
    return row


def update_memory(mid, owner, category=None, text=None):
    now = time.time()
    with store._lock, store._conn() as c:
        row = _active_memory_row(c, mid, owner)
        if row["forgotten_at"] is not None:
            raise MemoryStoreError(409, "memory_forgotten", "已忘记的记忆不能编辑")
        new_cat = row["category"] if category is None else category
        new_text = row["text"] if text is None else text
        new_cat, clean_text = _validate_manual_fields(new_cat, new_text)
        norm_new = _norm_text(clean_text)
        if row["project_id"]:
            others = c.execute(
                "SELECT text FROM memories WHERE project_id=? AND id != ? AND forgotten_at IS NULL",
                (row["project_id"], mid),
            ).fetchall()
        else:
            others = c.execute(
                "SELECT text FROM memories WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND id != ? AND forgotten_at IS NULL",
                (owner, row["session_id"], mid),
            ).fetchall()
        if _is_duplicate(norm_new, [_norm_text(r["text"]) for r in others]):
            raise MemoryStoreError(409, "duplicate_memory", "已有相同或包含此内容的记忆")
        c.execute(
            "UPDATE memories SET category=?, text=?, updated_at=? WHERE id=?",
            (new_cat, clean_text, now, mid),
        )
        if row["project_id"]:
            events.record_in_conn(c, row["project_id"], owner, "memory_edit", f"编辑项目记忆：{clean_text}", {"memory_id": mid}, now=now)
        updated = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
        titles = _load_window_titles(c, [updated])
    return _row_to_item(updated, window_titles=titles)


def forget_memory(mid, owner):
    now = time.time()
    with store._lock, store._conn() as c:
        row = _active_memory_row(c, mid, owner)
        if row["forgotten_at"] is not None:
            return {"ok": True, "id": mid, "forgotten_at": row["forgotten_at"]}
        c.execute("UPDATE memories SET forgotten_at=? WHERE id=?", (now, mid))
        if row["project_id"]:
            events.record_in_conn(c, row["project_id"], owner, "memory_forget", f"忘记项目记忆：{row['text']}", {"memory_id": mid}, now=now)
    return {"ok": True, "id": mid, "forgotten_at": now}


# ---------- 挂接点（任务 ② 留的三个接口 / 逻辑） ----------
def project_summary(c, project_id, owner, limit=5):
    """供 GET /api/projects/{id} 返回前 limit 条生效记忆与总数（在已有连接内调用）。"""
    rows = c.execute(
        "SELECT * FROM memories WHERE project_id=? AND forgotten_at IS NULL "
        "ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?",
        (project_id, int(limit)),
    ).fetchall()
    total = c.execute(
        "SELECT COUNT(*) FROM memories WHERE project_id=? AND forgotten_at IS NULL",
        (project_id,),
    ).fetchone()[0]
    titles = _load_window_titles(c, rows)
    return [_row_to_item(r, window_titles=titles) for r in rows], int(total)


def merge_session_to_project_in_conn(c, owner, sid, project_id, now=None):
    """移入项目时将生效窗口记忆改挂到项目；重复标 forgotten_at；超出项目上限的保持为窗口记忆不动。"""
    now = now or time.time()
    win_rows = c.execute(
        "SELECT id, text FROM memories "
        "WHERE owner=? AND COALESCE(project_id, '')='' AND session_id=? AND forgotten_at IS NULL "
        "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
        (owner, sid),
    ).fetchall()
    if not win_rows:
        return 0, 0
    proj_rows = c.execute(
        "SELECT text FROM memories WHERE project_id=? AND forgotten_at IS NULL",
        (project_id,),
    ).fetchall()
    proj_norms = [_norm_text(r["text"]) for r in proj_rows]
    proj_count = len(proj_rows)
    moved = 0
    kept = 0
    for wr in win_rows:
        nw = _norm_text(wr["text"])
        if _is_duplicate(nw, proj_norms):
            c.execute("UPDATE memories SET forgotten_at=? WHERE id=?", (now, wr["id"]))
        elif proj_count >= PROJECT_LIMIT:
            kept += 1
        else:
            c.execute("UPDATE memories SET project_id=? WHERE id=?", (project_id, wr["id"]))
            proj_norms.append(nw)
            proj_count += 1
            moved += 1
    return moved, kept


def delete_session_memories(sid, owner):
    """删除窗口时物理删除本窗口的窗口记忆；项目记忆中来源于本窗口的条目保留。"""
    with store._lock, store._conn() as c:
        return c.execute(
            "DELETE FROM memories WHERE owner=? AND session_id=? AND COALESCE(project_id, '')=''",
            (owner, sid),
        ).rowcount


def delete_project_memories_in_conn(c, project_id, owner):
    """删除项目时物理删除该项目下的全部记忆。"""
    return c.execute(       # 项目里全体成员写入的记忆一起删
        "DELETE FROM memories WHERE project_id=?",
        (project_id,),
    ).rowcount


# ---------- 导出 / 导入 ----------
def _md_escape(text):
    return (text or "").replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("|", r"\|")


def _export_source_label(row, kind_by_sid, title_by_sid):
    mmdd = datetime.fromtimestamp(row["created_at"] or time.time(), auth.BJ).strftime("%m/%d")
    origin = row["origin"]
    if origin == "manual":
        return f"手动添加 · {mmdd}"
    if origin == "import":
        return f"导入 · {mmdd}"
    try:
        src = json.loads(row["source_json"] or "{}")
        if not isinstance(src, dict):
            src = {}
    except ValueError:
        src = {}
    sid = src.get("session_id") or row["session_id"] or ""
    wtitle = src.get("window_title") or src.get("窗口标题") or title_by_sid.get(sid, "")
    wkind = kind_by_sid.get(sid, "qa")
    prefix = "图纸自查窗口" if wkind == "drawing" else "规范检索窗口"
    return f"{prefix}「{wtitle}」· {mmdd}"


def export_project_memories(project_id, owner, exported_by):
    """导出项目生效记忆为标准 Markdown 文本。返回 (filename, markdown_text)。"""
    with store._lock, store._conn() as c:
        prow = _require_project(c, project_id, owner)
        rows = c.execute(
            "SELECT * FROM memories WHERE project_id=? AND forgotten_at IS NULL "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC",
            (project_id,),
        ).fetchall()
        title_by_sid = _load_window_titles(c, rows)
        sids = set(title_by_sid.keys())
        kind_by_sid = {}
        if sids:
            placeholders = ",".join("?" for _ in sids)
            for sr in c.execute(f"SELECT id, COALESCE(kind, 'qa') AS kind FROM sessions WHERE id IN ({placeholders})", tuple(sids)):
                kind_by_sid[sr["id"]] = sr["kind"]

    now_bj = datetime.now(auth.BJ)
    date_iso = now_bj.strftime("%Y-%m-%d")
    date_ymd = now_bj.strftime("%Y%m%d")
    proj_name = (prow["name"] or "").replace("\r", " ").replace("\n", " ").strip()
    safe_proj = re.sub(r'[\\/:*?"<>|\r\n]+', "_", proj_name) or "项目"
    who = (exported_by or "local").strip()

    lines = [
        f"<!-- 筑查 · 项目记忆 · format=1 · exported_by={who} · {date_iso} -->",
        f"# {proj_name}",
        "",
        "| 类别 | 内容 | 来源 |",
        "|---|---|---|",
    ]
    for r in rows:
        src_label = _export_source_label(r, kind_by_sid, title_by_sid)
        lines.append(f"| {_md_escape(r['category'])} | {_md_escape(r['text'])} | {_md_escape(src_label)} |")
    lines.append("")
    return f"{safe_proj}_项目记忆_{date_ymd}.md", "\n".join(lines)


def export_all_project_memories(owner, exported_by):
    """导出用户全部有生效记忆的项目为 zip（每个项目复用单项目导出格式，重名加序号）。返回 (zip_filename, zip_bytes)。"""
    with store._lock, store._conn() as c:
        prows = c.execute(
            "SELECT p.id FROM projects p "
            "WHERE p.owner=? AND COALESCE(p.deleted, 0)=0 "
            "AND EXISTS (SELECT 1 FROM memories m WHERE m.project_id=p.id AND m.forgotten_at IS NULL) "
            "ORDER BY p.updated_at DESC, p.created_at DESC, p.rowid DESC",
            (owner,),
        ).fetchall()
    if not prows:
        raise MemoryStoreError(404, "no_memories", "还没有可导出的项目记忆")

    used_names = set()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for pr in prows:
            filename, md_text = export_project_memories(pr["id"], owner, exported_by)
            candidate = filename
            if candidate.lower() in used_names:
                stem, ext = os.path.splitext(filename)
                n = 2
                while f"{stem}_{n}{ext}".lower() in used_names:
                    n += 1
                candidate = f"{stem}_{n}{ext}"
            used_names.add(candidate.lower())
            zf.writestr(candidate, md_text.encode("utf-8"))

    date_ymd = datetime.now(auth.BJ).strftime("%Y%m%d")
    return f"全部项目记忆_{date_ymd}.zip", buf.getvalue()


_COMMENT_RE = re.compile(r"^<!--\s*(.+?)\s*-->$")
_FORMAT_RE = re.compile(r"(?:^|[·\s])format\s*=\s*1(?=$|[·\s])")
_EXPORTER_RE = re.compile(r"(?:^|[·\s])exported_by\s*=\s*([^\s·]+)")
_DATE_RE = re.compile(r"(?:^|[·\s])(20\d{2}-\d{2}-\d{2})(?=$|[·\s])")
_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _split_md_row(line):
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|")):
        return None
    inner = s[1:-1]
    cells = []
    cur = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner) and inner[i + 1] in ("|", "\\"):
            cur.append(inner[i + 1])
            i += 2
        elif ch == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
        else:
            cur.append(ch)
            i += 1
    cells.append("".join(cur).strip())
    return cells


def _purge_expired_tokens_locked(now):
    expired = [tok for tok, v in _import_tokens.items() if v["expires_at"] <= now]
    for tok in expired:
        _import_tokens.pop(tok, None)


def preview_import(owner, raw_bytes, file_name=""):
    """校验导入 Markdown 文件格式并返回预览 {token, title, file_name, exported_by, exported_at, items}。"""
    if len(raw_bytes) > IMPORT_MAX_BYTES:
        raise MemoryStoreError(400, "file_too_large", "记忆文件不能超过 200 KB")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")

    lines = text.splitlines()
    if not lines:
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")

    # 1. 第一行注释：以产品名开头，"项目记忆"、format=1、exported_by、日期
    m_cmt = _COMMENT_RE.match(lines[0].strip())
    if not m_cmt:
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    cmt = m_cmt.group(1)
    m_exp = _EXPORTER_RE.search(cmt)
    m_dt = _DATE_RE.search(cmt)
    if (
        not cmt.startswith(PRODUCT_NAMES)
        or "项目记忆" not in cmt
        or not _FORMAT_RE.search(cmt)
        or not m_exp
        or not m_dt
    ):
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    exported_by = m_exp.group(1).strip()
    exported_at = m_dt.group(1).strip()

    # 2. 一级标题与表头
    idx = 1
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines):
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    h1_line = lines[idx].strip()
    if not h1_line.startswith("# ") or h1_line.startswith("##"):
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    title = h1_line[2:].strip()
    if not title:
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    idx += 1

    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx + 1 >= len(lines):
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")

    header = _split_md_row(lines[idx])
    sep = _split_md_row(lines[idx + 1])
    if header != ["类别", "内容", "来源"] or not sep or len(sep) != 3 or not all(_SEP_CELL_RE.match(x) for x in sep):
        raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
    idx += 2

    # 3. 逐行解析表格数据
    items = []
    saw_trailing_blank = False
    for line in lines[idx:]:
        stripped = line.strip()
        if not stripped:
            saw_trailing_blank = True
            continue
        if saw_trailing_blank:
            raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
        cells = _split_md_row(stripped)
        if not cells or len(cells) != 3:
            raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
        cat, item_text, src = cells[0].strip(), cells[1].strip(), cells[2].strip()
        if cat not in CATEGORIES or not item_text:
            raise MemoryStoreError(400, "invalid_memory_file", "不是本产品导出的记忆文件，或格式不对。")
        items.append({"idx": len(items) + 1, "category": cat, "text": item_text, "source": src})
        if len(items) > IMPORT_MAX_ITEMS:
            raise MemoryStoreError(400, "too_many_items", f"单次最多导入 {IMPORT_MAX_ITEMS} 条记忆")

    now = time.time()
    token = secrets.token_urlsafe(24)
    payload = {
        "owner": owner,
        "token": token,
        "title": title,
        "file_name": file_name or "",
        "exported_by": exported_by,
        "exported_at": exported_at,
        "items": items,
        "expires_at": now + IMPORT_TOKEN_TTL_S,
    }
    with _import_lock:
        _purge_expired_tokens_locked(now)
        _import_tokens[token] = payload
    return {
        "token": token,
        "title": title,
        "file_name": payload["file_name"],
        "exported_by": exported_by,
        "exported_at": exported_at,
        "items": items,
    }


def confirm_import(owner, token, project_id, ids):
    """把预览中选中的条目写入目标项目；去重与上限照常。返回 {imported, skipped}。"""
    now = time.time()
    with _import_lock:
        _purge_expired_tokens_locked(now)
        entry = _import_tokens.get(token)
    if not entry or entry["owner"] != owner:
        raise MemoryStoreError(404, "invalid_import_token", "导入预览已过期或不存在，请重新上传文件")

    by_idx = {it["idx"]: it for it in entry["items"]}
    seen_idx = set()
    ordered_ids = []
    for raw_id in (ids or []):
        if isinstance(raw_id, int) and raw_id not in seen_idx:
            seen_idx.add(raw_id)
            ordered_ids.append(raw_id)

    imported = 0
    skipped = []
    src_json = json.dumps(
        {"file_name": entry["file_name"], "exported_by": entry["exported_by"]},
        ensure_ascii=False,
    )

    with store._lock, store._conn() as c:
        _require_project(c, project_id, owner)
        existing = c.execute(
            "SELECT text FROM memories WHERE project_id=? AND forgotten_at IS NULL",
            (project_id,),
        ).fetchall()
        active_norms = [_norm_text(r["text"]) for r in existing]
        active_count = len(existing)

        for idx in ordered_ids:
            it = by_idx.get(idx)
            if not it:
                skipped.append({"idx": idx, "reason": "条目不存在"})
                continue
            text = (it["text"] or "").strip()
            if not (TEXT_MIN_LEN <= len(text) <= TEXT_MAX_LEN):
                skipped.append({"idx": idx, "reason": f"长度需为 {TEXT_MIN_LEN}–{TEXT_MAX_LEN} 字"})
                continue
            norm_new = _norm_text(text)
            if _is_duplicate(norm_new, active_norms):
                skipped.append({"idx": idx, "reason": "与已有记忆重复"})
                continue
            if active_count >= PROJECT_LIMIT:
                skipped.append({"idx": idx, "reason": f"项目记忆已满 {PROJECT_LIMIT} 条"})
                continue
            mid = uuid.uuid4().hex
            c.execute(
                "INSERT INTO memories(id, owner, project_id, session_id, category, text, origin, source_json, uses, created_at, updated_at, forgotten_at, last_used_at) "
                "VALUES (?,?,?,NULL,?,?,'import',?,0,?,?,NULL,NULL)",
                (mid, owner, project_id, it["category"], text, src_json, now, now),
            )
            active_norms.append(norm_new)
            active_count += 1
            imported += 1
        if imported > 0:
            c.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))

    return {"imported": imported, "skipped": skipped}
