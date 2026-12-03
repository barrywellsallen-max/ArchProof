"""从开发集 D2 原图生成短结论界面夹具，不调用模型。容器内运行。"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from drawing.pipeline import analyze
    from drawing.rules import run_rules
    from drawing.rules.common import Premise
    from drawing.worker import compact
    from eval.drawing_eval import ORIGINALS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis-cache", type=Path, help="可选：drawing_recheck_prepare 生成的 D2-O.json")
    args = parser.parse_args()
    source = ROOT / "tests/drawing/开发集原图" / (ORIGINALS["D2"] + ".dwg")
    a = json.loads(args.analysis_cache.read_text(encoding="utf-8"))["a"] if args.analysis_cache else analyze(source, plan_ai=False)
    result = compact(a, run_rules(a, Premise()))
    rows = {}
    for rule in result["rules"] + result["consistency"]["sections"]:
        for it in rule["items"]:
            if it.get("anno"):
                rows[it["anno"]["code"]] = {k: it[k] for k in ("brief", "notes", "finding")}
    target = ROOT / "web/e2e/fixtures/finding-brief-real.json"
    target.write_text(json.dumps({"source": source.name, "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                                  "premise": result["premise"], "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"已生成 {len(rows)} 条真实短结论：{target}")


if __name__ == "__main__":
    main()
