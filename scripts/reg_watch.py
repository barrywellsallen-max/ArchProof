# -*- coding: utf-8 -*-
"""规范时效监测命令行入口（供部署机定时器或离线样本回放使用）。

用法：
  python scripts/reg_watch.py --once                                          # 抓取并写入数据库 reg_notices / reg_watch_runs
  python scripts/reg_watch.py --once --dry-run                                # 仅抓取与识别比对，不写库，打印摘要
  python scripts/reg_watch.py --once --dry-run --replay tests/unit/reg_watch_samples/real   # 离线回放本地样本目录，不联网
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import reg_watch  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="抓取住建部国家标准公告并与已收录规范清单比对")
    ap.add_argument("--once", action="store_true", help="执行一次抓取后退出")
    ap.add_argument("--dry-run", action="store_true", help="只打印识别与比对摘要，不写入数据库")
    ap.add_argument("--replay", default=None, help="只读本地样本目录离线回放（含 manifest.jsonl），不联网")
    ap.add_argument("--pages", type=int, default=None, help="最多抓取列表页数（默认读 REG_WATCH_PAGES 或 2）")
    ap.add_argument("--url", default=None, help="覆盖来源列表页 URL（默认读 REG_WATCH_SOURCE_URL）")
    args = ap.parse_args(argv)

    if not args.once:
        ap.print_help()
        return 2

    fetcher = reg_watch.make_replay_fetcher(args.replay) if args.replay else None
    res = reg_watch.run_once(trigger="script", fetcher=fetcher, url=args.url, pages=args.pages, dry_run=args.dry_run)
    print(f"来源: {res.get('source_url') or reg_watch.source_url()}")
    print(f"结果: {'成功' if res['ok'] else '失败'} | {res['message']}")
    if args.dry_run:
        for i, it in enumerate(res.get("items") or [], 1):
            codes = "、".join(it["codes"]) or "（未识别出规范编号）"
            rel = "相关" if it["related"] else "无关"
            aff = "、".join(f"{a['code']}[{a.get('relation', '')}]" if a.get("relation") else a["code"] for a in it["affected"]) if it["affected"] else "-"
            print(f"  {i}. [{it['published_date']}] {it['title']} | 编号: {codes} | 类型: {it['change_type']} | {rel}({aff})")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main())
