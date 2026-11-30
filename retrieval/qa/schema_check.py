# -*- coding: utf-8 -*-
"""按 JSON Schema 校验模型输出（只实现本项目 Schema 用到的关键字）。

用于只支持 JSON 模式（不带 Schema）的对话模型（智谱、DeepSeek）：接口只保证"是合法 JSON"，字段是否齐全、类型与取值
是否合格由这里按同一份 Schema 检查（retrieval/qa/prompts/*schema*.json 用到的关键字：type、enum、required、properties、
additionalProperties、items、minItems、maxItems、maxLength、minimum、maximum、description）。不引入 jsonschema 依赖。
"""

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value, name):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def problem(value, schema, path="$"):
    """返回第一处不符合 Schema 的说明；全部符合返回 None。"""
    t = schema.get("type")
    if t is not None:
        names = t if isinstance(t, list) else [t]
        if not any(_is_type(value, n) for n in names):
            return f"{path} 类型应为 {'/'.join(names)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path} 取值不在枚举内"
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                return f"{path} 缺少必填字段 {k}"
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = [k for k in value if k not in props]
            if extra:
                return f"{path} 含有 Schema 之外的字段 {extra[0]}"
        for k, sub in props.items():
            if k in value:
                p = problem(value[k], sub, f"{path}.{k}")
                if p:
                    return p
    elif isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path} 元素少于 {schema['minItems']} 个"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path} 元素多于 {schema['maxItems']} 个"
        if "items" in schema:
            for i, item in enumerate(value):
                p = problem(item, schema["items"], f"{path}[{i}]")
                if p:
                    return p
    elif isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return f"{path} 长度超过 {schema['maxLength']}"
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path} 小于 {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path} 大于 {schema['maximum']}"
    return None
