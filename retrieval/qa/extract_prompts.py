# -*- coding: utf-8 -*-
"""从 Dify DSL 原样导出两个大模型节点的提示词、Schema 与模型参数到 retrieval/qa/prompts/。

只读 DSL，不做任何文字改动；导出后与 retrieval_migration/dify_export/ 下的 txt 逐字比对。
用法（项目根目录）：.venv\\Scripts\\python -m retrieval.qa.extract_prompts
"""
import json
import sys

import yaml

from retrieval import config

DSL = config.ROOT / "建筑规范智能检索助手.yml"
OUT = config.ROOT / "retrieval" / "qa" / "prompts"
NODES = {"Query Understanding LLM": ("router", "01_Query_Understanding_LLM_prompt.txt"),
         "Evidence Judge LLM": ("judge", "03_Evidence_Judge_LLM_prompt.txt")}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    dsl = yaml.safe_load(DSL.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    found = 0
    for node in dsl["workflow"]["graph"]["nodes"]:
        d = node["data"]
        if d.get("title") not in NODES:
            continue
        name, export_file = NODES[d["title"]]
        system = next(p["text"] for p in d["prompt_template"] if p["role"] == "system")
        user = next(p["text"] for p in d["prompt_template"] if p["role"] == "user")
        (OUT / f"{name}_system.txt").write_text(system, encoding="utf-8")
        (OUT / f"{name}_user.txt").write_text(user, encoding="utf-8")
        (OUT / f"{name}_schema.json").write_text(
            json.dumps(d["structured_output"]["schema"], ensure_ascii=False, indent=2), encoding="utf-8")
        (OUT / f"{name}_dify_model.json").write_text(
            json.dumps({"node_id": node["id"], **d["model"], "reasoning_format": d.get("reasoning_format")},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        # 与 dify_export 中的导出文本逐字比对（导出文件为 system + "=====" + user）
        exported = (config.MIGRATION_DIR / "dify_export" / export_file).read_text(encoding="utf-8")
        same = exported.strip() == (system.strip() + "\n\n=====\n" + user.strip()) or \
            (system.strip() in exported and user.strip() in exported)
        print(f"{d['title']}：system {len(system)} 字，user {len(user)} 字；与 dify_export 一致：{same}")
        found += 1
    if found != len(NODES):
        sys.exit("DSL 中未找到全部大模型节点")


if __name__ == "__main__":
    main()
