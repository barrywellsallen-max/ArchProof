# -*- coding: utf-8 -*-
"""原文校对库内存索引：替代 Dify 的"按记录 ID 查询原文"HTTP 节点。

启动时读取原文校对库 txt，按 <<<CLAUSE>>> 切分，用 Dify 第 14 号节点自带的 parse() 取记录 ID，
建立"记录 ID → 原始记录文本"字典；按 ID 精确取值，零网络请求。
同时从"源文件状态"字段读取废止规范清单（设计文档第 6 节：不再写死在代码里）。
"""
import re
import threading

from retrieval import config
from .dify_nodes import n14_verify_citation as n14

_lock = threading.Lock()
_store = None


class SourceStore:
    def __init__(self, text):
        self.sections = {}
        self.standards = {}  # 规范编号（去空格）→ {"name", "code", "status"}
        for section in text.split("<<<CLAUSE>>>"):
            row = n14.parse(section)
            if not row or not row.get("记录ID"):
                continue
            rid = row["记录ID"]
            if rid in self.sections:
                raise ValueError(f"原文校对库记录ID重复：{rid}")
            self.sections[rid] = section
            code = row.get("规范编号", "")
            self.standards.setdefault(re.sub(r"\s+", "", code), {
                "name": row.get("规范名称", ""), "code": code, "status": row.get("源文件状态", "")})

    def get_section(self, record_id):
        return self.sections.get(record_id)

    def get_row(self, record_id):
        s = self.sections.get(record_id)
        return n14.parse(s) if s else None

    def deprecated(self):
        return [v for v in self.standards.values() if v["status"].startswith("已废止")]

    def status_of(self, code):
        v = self.standards.get(re.sub(r"\s+", "", code or ""))
        if not v:
            return ""
        return "已废止" if v["status"].startswith("已废止") else ("现行有效" if v["status"].startswith("现行有效") else v["status"])


def get_store():
    global _store
    with _lock:
        if _store is None:
            _store = SourceStore(config.SOURCE_TXT.read_text(encoding="utf-8"))
        return _store
