import re


def flatten_items(value):
    """兼容 DIRECT 和 DECOMPOSE 可能产生的嵌套数组。"""
    result = []

    if isinstance(value, list):
        for item in value:
            result.extend(flatten_items(item))

    elif isinstance(value, dict):
        result.append(value)

    return result


def parse_child_content(content):
    """解析我们结构化知识库中的 Child 文本。"""
    if not content:
        return {
            "standard_name": None,
            "standard_code": None,
            "clause_id": None,
            "item_no": None,
            "child_content": ""
        }

    # 【规范】宿舍、旅馆建筑项目规范（GB 55025-2022）
    # 11/05 改动：规范编号允许带一层版次括号（"GB 50016-2014（2018年版）"），原规则会把编号截成"GB 50016-2014（2018年版"。
    standard_match = re.search(
        r"【规范】\s*(.*?)（\s*((?:[^（）]|（[^（）]*）)+?)\s*）",
        content
    )

    # 【条文】3.1.4
    clause_match = re.search(
        r"【条文】\s*([^｜]+)",
        content
    )

    # 【正文】……
    body_match = re.search(
        r"【正文】\s*(.*)$",
        content,
        re.S
    )

    standard_name = (
        standard_match.group(1).strip()
        if standard_match else None
    )

    standard_code = (
        standard_match.group(2).strip()
        if standard_match else None
    )

    clause_id = (
        clause_match.group(1).strip()
        if clause_match else None
    )

    child_content = (
        body_match.group(1).strip()
        if body_match else content.strip()
    )

    return {
        "standard_name": standard_name,
        "standard_code": standard_code,
        "clause_id": clause_id,
        "item_no": None,
        "child_content": child_content
    }


def main(arg1):
    normalized = []

    items = flatten_items(arg1)

    for parent_index, item in enumerate(items, start=1):

        metadata = item.get("metadata") or {}

        parent_rank = metadata.get("position", parent_index)
        parent_score = metadata.get("score")

        child_chunks = metadata.get("child_chunks") or []

        for child in child_chunks:

            content = child.get("content", "")

            parsed = parse_child_content(content)

            normalized.append({
                "rank": parent_rank,
                "score": child.get("score", parent_score),

                "standard_name": parsed["standard_name"],
                "standard_code": parsed["standard_code"],
                "clause_id": parsed["clause_id"],
                "item_no": parsed["item_no"],

                "child_content": parsed["child_content"]
            })

    return {
        "result": normalized
    }