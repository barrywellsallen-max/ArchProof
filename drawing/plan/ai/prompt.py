# -*- coding: utf-8 -*-
"""提示词与回答解析（两家模型使用相同的提示词）。

回答要求为 JSON：{"category": 固定类别之一或"不确定", "confidence": "高/中/低", "basis": 依据}。
解析失败、类别越界或置信度越界的记为"格式错误"。
"""
import base64
import json
import re

from drawing.plan.ai.categories import config

PROMPT_VERSION = "v2"          # v2（第四轮）：类别表增加"衣帽间"；第三轮的盲测与组合方案用 v1


def system_prompt():
    cfg = config()
    cats = "、".join(cfg["categories"])
    return (
        "你是建筑平面图的识别助手。任务：判断住宅或公寓平面图中一个房间的类型。\n"
        f"只能从以下类别中选择一个：{cats}；如果证据不足以判断，回答“{cfg['uncertain']}”。\n"
        "图纸来自天正建筑（T3）导出的 CAD 平面图：墙为双线；门画门扇与开启弧线；窗为墙上的几条平行细线；"
        "家具、洁具、厨具画成图块或线条，常带尺寸标注（如 1800x2000 的床、700*390 的坐便器）；房间名文字已被去除。\n"
        "只根据给你的数据或图像判断，不要凭空补充没有出现的内容。\n"
        '只输出一个 JSON 对象，不要输出其他文字：{"category": "类别", "confidence": "高|中|低", '
        '"basis": "依据：写明你看到或读到的具体内容，如块名、文字、尺寸标注、家具或洁具图形、门窗与相邻关系"}'
    )


def text_messages(feat):
    user = ("下面是平面图中一个房间的读图数据（JSON，长度单位 mm，面积单位 m²；“相邻房间”只给编号和面积，不给名称）。"
            "请判断它的房间类型。\n" + json.dumps(feat, ensure_ascii=False))
    return [{"role": "system", "content": system_prompt()}, {"role": "user", "content": user}]


def vision_messages(png_bytes, mm_per_px):
    url = "data:image/png;base64," + base64.b64encode(png_bytes).decode()
    user = (f"图中红色粗框圈出的是目标房间，四周是相邻房间，供参考。比例：1 像素 = {mm_per_px:g} mm，左下角有 1 m 比例尺。"
            "颜色：黑色为墙，蓝色为门窗（含门的开启弧线），绿色为家具、洁具与厨具，紫色为楼梯与电梯，灰色为其他线条。"
            "请判断红框内房间的类型。")
    return [{"role": "system", "content": system_prompt()},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": user}]}]


def parse(content):
    """→ {"category", "confidence", "basis", "format_error"}。"""
    cfg = config()
    allowed = set(cfg["categories"]) | {cfg["uncertain"]}
    if not content:
        return {"category": None, "confidence": None, "basis": "", "format_error": "回答为空"}
    s = content.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return {"category": None, "confidence": None, "basis": "", "format_error": "没有 JSON"}
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"category": None, "confidence": None, "basis": "", "format_error": "JSON 解析失败"}
    cat = re.sub(r"\s+", "", str(d.get("category", "")))
    conf = str(d.get("confidence", "")).strip()
    basis = str(d.get("basis", ""))
    err = None
    if cat not in allowed:
        err = f"类别越界：{cat[:20]}"
    elif conf not in ("高", "中", "低"):
        err = f"置信度越界：{conf[:10]}"
    return {"category": cat if not err else None, "confidence": conf if not err else None, "basis": basis, "format_error": err}
