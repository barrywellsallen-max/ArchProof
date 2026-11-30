"""Dify 输入 citation:Object；输出 record_id:String、lookup_error:String。
映射来自本项目 source_manifest.json，版本年份必须匹配。
未知规范或无效条文使用非空保留查询词，避免空关键词扫描全库。
"""
import re

STANDARD_IDS = {
    "GB55035-2023": "D01",
    "GB55025-2022": "D02",
    "GB55037-2022": "D03",
    "GB50174-2017": "D04",
    "GB50763-2012": "D05",
    "GB55021-2021": "D06",
    "GB50352-2019": "D07",
    "GB55031-2022": "D08",
    "GB50067-2014": "D09",
    "GB50340-2016": "D10",
    # 10/19 新增（校对库 v2 的两本住宅规范）。须与 retrieval_migration/v2/规范库/规范清单.json 一致，
    # 见 tests/unit/test_n14_fields.py 的 test_n13_ids_match_catalog。
    "GB55038-2025": "D11",
    "GB50096-2011": "D12",
    # 11/05 新增 D13《建筑设计防火规范》GB 50016-2014（2018 年版）。规范清单中的编号带版次"（2018年版）"，
    # 常见写法都映射到 D13（全角括号已由 WIDTH 转成半角）。
    "GB50016-2014": "D13",
    "GB50016-2014(2018年版)": "D13",
    "GB50016-2014(2018版)": "D13",
    "GB50016-2018": "D13",
}
WIDTH = str.maketrans({chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)})


def main(citation):
    def fail(reason):
        return {"record_id": "__NO_VALID_CITATION_RECORD__", "lookup_error": reason}

    if not isinstance(citation, dict):
        return fail("当前引用不是对象，请检查迭代输入。")
    code = citation.get("standard_code")
    clause = citation.get("clause_id")
    if not isinstance(code, str) or not isinstance(clause, str):
        return fail("引用缺少规范编号或条文号。")
    code = re.sub(r"\s+", "", code.translate(WIDTH))
    clause = re.sub(r"\s+", "", clause.translate(WIDTH))
    source_id = STANDARD_IDS.get(code)
    if not source_id:
        return fail("该规范编号及版本未在当前校对库映射表中登记，未进行原文校对。")
    # 11/05：允许末尾一个字母后缀（GB 50016 2018 年局部修订新增的 5.1.3A 等），小写转大写
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,}[A-Za-z]?", clause):
        return fail("条文号不是本版支持的单个数字条文号；章节、附录或合并引用需单独处理。")
    clause = clause[:-1] + clause[-1].upper()
    return {"record_id": source_id + ".C." + clause, "lookup_error": ""}
