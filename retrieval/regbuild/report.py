"""生成仅含编号、档位、页码与配方记号的报告，不复制识别出的条文正文。"""
from datetime import datetime
import json

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill


def write(out, books, skipped, embedding=None):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    stem = out / f"生成报告_{stamp}"
    warning = any(b["四档"]["一致"] * 2 < b["条文数"] for b in books)
    lines = (["可能不是配方对应的版次：至少一本规范的条文“一致”占比不到一半。", ""] if warning else [])
    lines += ["# 规范库生成报告", "", "四档按配方中的规范条文与附录条文计数；分段条文合并计一条，章节标题不计入一致率。",
              "识别用量为该 PDF 缓存累计值（含断点续跑）；建索引用量单列全库本次值，不分摊到单本。", ""]
    for b in books:
        rc = b.get("二次识别") or {}
        rc_line = (
            f"二次识别：触发 {rc.get('触发条数', 0)} 条；调用 {rc.get('调用次数', 0)} 次；"
            f"采用 {rc.get('采用条数', 0)} 条；未采用 {rc.get('未采用条数', 0)} 条；"
            f"失败 {rc.get('失败次数', 0)} 次；用量 `{json.dumps(rc.get('用量', {}), ensure_ascii=False)}`"
        )
        lines += [f"## {b['目录']}（{b['认定方式']}）", "",
                  f"条文数：{b['条文数']}；实际写入记录：{b['记录数']}；" +
                  "；".join(f"{g} {n}" for g, n in b["四档"].items()),
                  "截图（去重成功文件数）：" + "；".join(f"{g} {n}" for g, n in b["截图"].items()),
                  b["整页附录说明"] + "：" + "；".join(f"{g} {n}" for g, n in b["整页附录"].items()),
                  "整页附录缺失记录：" + ("、".join(b["整页附录缺失"]) or "无"),
                  f"缺失记录 {len(b['缺失'])} 条：" + "、".join(b["缺失"]),
                  f"多出记录 {len(b['多出'])} 条：" + "、".join(b["多出"]),
                  "截图失败：" + ("；".join(b["截图失败"]) or "无"),
                  rc_line,
                  "模型用量：`" + json.dumps(b["用量"], ensure_ascii=False) + "`", ""]
    lines += ["## 跳过与错误", ""] + (skipped or ["无"])
    if embedding is not None:
        lines += ["", "全库本次建索引用量：`" + json.dumps(embedding, ensure_ascii=False) + "`"]
    lines += ["", "在 规范库/<目录>/人工修正.json 中按条文号填写正文，再用 --verify-only 复核。",
              "缺失条文没有可确认的用户 PDF 页码，补写后页码仍为空；请按原 PDF 核对。"]
    stem.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    wb = Workbook()
    ws = wb.active
    ws.title = "非一致条文"
    ws.append(["规范目录", "条文号或记录ID", "档位", "用户PDF页码", "对不上的配方记号", "记录类别"])
    for b in books:
        for row in b["逐条"]:
            if row["档位"] != "一致":
                ws.append([b["目录"], row["条文号"], row["档位"], row["页码"], "、".join(row["记号"]),
                           b["整页附录说明"] if row["是整页附录"] else "条文" if row["是条文"] else "其他记录"])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col, width in zip("ABCDEF", (24, 42, 16, 20, 70, 45)):
        ws.column_dimensions[col].width = width
    for c in ws[1]:
        c.font = Font(color="FFFFFF", bold=True)
        c.fill = PatternFill("solid", fgColor="24445C")
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.data_type = "s"
            c.alignment = Alignment(vertical="top", wrap_text=True)
    wb.save(stem.with_suffix(".xlsx"))
    wb.close()
    return stem.with_suffix(".md"), stem.with_suffix(".xlsx")
