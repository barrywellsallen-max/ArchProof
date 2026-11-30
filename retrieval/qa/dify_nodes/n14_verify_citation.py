"""Dify HTTP版：输入 citation:Object、body:String、status_code:Number、record_id:String、lookup_error:String；输出 result:Object。"""
"""内部沿用原版引用校对算法，外部输入见第一行。
只检查引用与校对库文字的一致性，不判断答案结论、适用性或规范时效。
"""
import re


FIELDS = [
    "记录ID", "规范名称", "规范编号", "资料类型", "条文号", "PDF文件页码",
    "分段", "文字差异待复核", "表格或公式版面", "源文件状态", "状态来源",
    "实施日期", "强制性标注", "替代条文", "附图", "原文文字"
]
# 10/19 改动（本文件已不再与 Dify 原件逐字一致）：FIELDS 新增"替代条文""附图"两个字段名。
# 原因：校对库 v2 在记录头部新增这两个字段；不登记的话，parse() 会把它们并入上一个字段"强制性标注"。
# 比对算法与其余代码未改动；见 tests/unit/test_n14_fields.py。
MARKER = re.compile(r"(" + "|".join(map(re.escape, FIELDS)) + r")\s*[：:]")
# 只统一一对一的全半角字符，不使用会改变上标等数学含义的 NFKC。
WIDTH = str.maketrans({chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)})


def normalize(value):
    value = value.translate(WIDTH).replace("\u3000", " ")
    value = re.sub(r"(?m)(^|[;:])([ \t]*\d{1,2})[ \t]+(?=[A-Za-z][\u4e00-\u9fff])", r"\1\2", value)

    def space(match):
        left = value[match.start() - 1] if match.start() else ""
        right = value[match.end()] if match.end() < len(value) else ""
        # 不把 1 5 合并成 15，不把英文单词间空格全部删除。
        if re.fullmatch(r"[A-Za-z0-9]", left) and re.fullmatch(r"[A-Za-z0-9]", right):
            return " "
        return ""

    return re.sub(r"\s+", space, value).strip()


def identity(value):
    return re.sub(r"\s+", "", value.translate(WIDTH))


def flatten(value):
    if isinstance(value, list):
        for item in value:
            yield from flatten(item)
    elif isinstance(value, dict):
        yield value


def parse(content):
    # 所有元数据只在“原文文字”之前解析，兼容换行被展平成空格。
    body_marker = re.search(r"原文文字\s*[：:]", content)
    if not body_marker:
        return None
    header = content[:body_marker.start()]
    marks = list(MARKER.finditer(header))
    row = {}
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(header)
        if mark.group(1) in row:
            return None
        row[mark.group(1)] = header[mark.end():end].strip()
    row["body"] = content[body_marker.end():].strip()
    return row


def list_punctuation_positions(reference):
    """仅允许连续编号列表的引导冒号和项间分号替换为逗号等。
    保留小数点、范围、比较符号，以及普通句子内部的标点。
    """
    positions = set()
    intro = re.search(r"下列(?:规定|要求|条件|原则|措施|内容):(?=1[\u4e00-\u9fffA-Za-z])", reference)
    if not intro:
        return positions
    positions.add(intro.end() - 1)
    expected = 2
    for match in re.finditer(r";(\d{1,2})(?=[\u4e00-\u9fffA-Za-z])", reference[intro.end():]):
        if int(match.group(1)) != expected:
            break
        positions.add(intro.end() + match.start())
        expected += 1
    return positions


def safe_boundary(quote, reference, start):
    end = start + len(quote)
    # 防止通过子串匹配把 1m 放进 1mm，或把 5 放进 15/1.5。
    atom = r"[A-Za-z0-9_.²³⁰¹⁴⁵⁶⁷⁸⁹]"
    if start and re.fullmatch(atom, quote[0]) and re.fullmatch(atom, reference[start - 1]):
        return False
    if end < len(reference) and re.fullmatch(atom, quote[-1]) and re.fullmatch(atom, reference[end]):
        return False
    return True


def compare(quote, reference):
    if not quote:
        return False, "引用为空", []
    for match in re.finditer("(?=(" + re.escape(quote) + "))", reference):
        if safe_boundary(quote, reference, match.start()):
            return True, "文字一致（已归一化排版及全半角差异）", []
    allowed = list_punctuation_positions(reference)
    if not allowed:
        return False, "引用正文与对应条文不一致或不是连续摘录", []
    # 先寻找仅有逗号/分号/冒号替换的候选，再逐个位置检查是否允许。
    pattern = "".join("[,;:]" if c in ",;:" else re.escape(c) for c in quote)
    for match in re.finditer("(?=(" + pattern + "))", reference):
        if not safe_boundary(quote, reference, match.start()):
            continue
        candidate = match.group(1)
        differences = []
        valid = True
        for offset, (actual, expected) in enumerate(zip(quote, candidate)):
            if actual == expected:
                continue
            if match.start() + offset not in allowed:
                valid = False
                break
            differences.append("归一化引用第%d字符：%s → %s" % (offset + 1, actual, expected))
        if valid:
            return True, "文字一致，容忍列表边界的标点替换", differences
    return False, "引用正文存在超出排版和有限标点容错范围的差异", []


def verify_citation(citation, retrieved):
    result = {
        "citation_id": "", "passed": False, "reason_code": "", "reason": "",
        "standard_name": "", "standard_code": "", "clause_id": "", "quote": "",
        "record_id": "", "pdf_page": "", "reference_text": "", "notes": []
    }

    def finish(code, reason):
        result["reason_code"] = code
        result["reason"] = reason
        return {"result": result}

    if not isinstance(citation, dict):
        return finish("INVALID_CITATION", "引用输入不是对象")
    for field in ("citation_id", "standard_name", "standard_code", "clause_id", "quote"):
        value = citation.get(field)
        if not isinstance(value, str) or not value.strip():
            return finish("MISSING_FIELD", "引用缺少有效字段：" + field)
        result[field] = value.strip()
    if not isinstance(retrieved, list):
        return finish("INVALID_RETRIEVAL", "检索输入不是数组")

    matched = []
    for item in flatten(retrieved):
        content = item.get("content", "")
        if not isinstance(content, str):
            continue
        for section in content.split("<<<CLAUSE>>>"):
            row = parse(section)
            if not row or row.get("资料类型") != "规范条文":
                continue
            if all(identity(row.get(source, "")) == identity(citation[target]) for source, target in (
                ("规范名称", "standard_name"), ("规范编号", "standard_code"), ("条文号", "clause_id")
            )):
                matched.append(row)

    if not matched:
        return finish("SOURCE_NOT_RETRIEVED", "未检索到名称、规范编号及条文号均匹配的原文，不代表条文不存在")
    # 同一记录重复命中去重；不同文本或分段不静默择一放行。
    unique = {}
    for row in matched:
        key = (row.get("记录ID", ""), row.get("分段", ""), row["body"])
        unique[key] = row
    matched = list(unique.values())
    if len(matched) != 1:
        return finish("MULTIPLE_SOURCE_RECORDS", "对应条文命中多个不同记录或分段，本版不自动拼接")
    row = matched[0]
    result["record_id"] = row.get("记录ID", "")
    result["pdf_page"] = row.get("PDF文件页码", "")
    result["reference_text"] = row["body"]
    if row.get("分段") != "1/1":
        return finish("INCOMPLETE_SOURCE", "对应原文为分段记录，本版只校验完整单段条文")
    if not re.fullmatch(r"0\s*处", row.get("文字差异待复核", "")):
        return finish("SOURCE_REVIEW_PENDING", "对应原文的文字复核状态尚未确认")
    if row.get("表格或公式版面") != "普通文字":
        return finish("LAYOUT_REVIEW_REQUIRED", "对应记录标记为需结合原页，本版纯文字校对不予自动放行")
    reference = normalize(row["body"])
    quote = normalize(citation["quote"])
    if not quote:
        return finish("EMPTY_QUOTE", "归一化后的引用为空")
    passed, reason, notes = compare(quote, reference)
    result["passed"] = passed
    result["notes"] = notes
    return finish("PASS" if passed else "TEXT_MISMATCH", reason)


# HTTP 接口适配层。上述文字比对函数保持原样。
import json


def main(citation, body, status_code, record_id, lookup_error):
    def fail(code, reason):
        fields = ("citation_id", "standard_name", "standard_code", "clause_id", "quote")
        source = citation if isinstance(citation, dict) else {}
        result = {key: source.get(key, "").strip() if isinstance(source.get(key), str) else "" for key in fields}
        result.update({"passed": False, "reason_code": code, "reason": reason,
                       "record_id": "", "pdf_page": "", "reference_text": "", "notes": []})
        return {"result": result}

    if not isinstance(lookup_error, str):
        return fail("INVALID_LOOKUP_INPUT", "lookup_error 必须绑定构造记录 ID 节点的字符串输出。")
    if lookup_error:
        return fail("SOURCE_LOOKUP_INPUT_ERROR", lookup_error)
    if not isinstance(record_id, str) or not re.fullmatch(r"D[0-9]{2}\.C\.[0-9]+(?:\.[0-9]+){2,}[A-Z]?", record_id):
        return fail("INVALID_RECORD_ID", "没有有效的原文记录 ID。")
    if isinstance(status_code, bool) or status_code != 200:
        return fail("SOURCE_HTTP_ERROR", "原文接口未返回 HTTP 200，本次未完成校对。")
    if not isinstance(body, str):
        return fail("SOURCE_RESPONSE_ERROR", "HTTP body 不是字符串，请检查变量绑定。")
    try:
        payload = json.loads(body)
    except (ValueError, TypeError):
        return fail("SOURCE_RESPONSE_ERROR", "原文接口响应不是有效 JSON。")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return fail("SOURCE_RESPONSE_ERROR", "原文接口响应缺少 data 数组。")
    if payload.get("has_more") is True:
        return fail("SOURCE_RESPONSE_INCOMPLETE", "接口还有后续分页，本版不使用不完整结果放行；需完成分页查询。")
    if payload.get("has_more") is not False or payload.get("page") != 1:
        return fail("SOURCE_RESPONSE_ERROR", "分页字段异常或查询未从第 1 页开始。")
    data = payload["data"]
    if type(payload.get("total")) is not int or payload["total"] != len(data):
        return fail("SOURCE_RESPONSE_INCOMPLETE", "接口总数与返回记录数不一致，未完成完整查询。")
    matched = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            return fail("SOURCE_RESPONSE_ERROR", "原文接口记录格式异常。")
        for section in item["content"].split("<<<CLAUSE>>>"):
            row = parse(section)
            if row and row.get("记录ID") == record_id:
                matched.append((item, section))
    if not matched:
        return fail("SOURCE_NOT_FOUND", "接口返回内容中未找到记录 ID 完全一致的原文，不代表规范条文不存在。")
    if any(item.get("enabled") is not True or item.get("status") != "completed" for item, _ in matched):
        return fail("SOURCE_NOT_READY", "匹配原文包含未启用或未完成处理的记录，本次不放行。")
    # 只把记录 ID 完全相同的正文交给原有校对器，再核对名称、版本、条文号和引用文字。
    return verify_citation(citation, [{"content": section} for _, section in matched])
