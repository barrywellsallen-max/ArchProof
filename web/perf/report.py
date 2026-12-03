"""把独立 Playwright 测量的完整请求数据与三次中位数整理入库。"""
import json
import shutil
import statistics
import sys
from pathlib import Path

source, target = map(Path, sys.argv[1:3])
prefix = target.with_suffix("")
lines = ["# 图纸窗口耗时：改前与改后", "",
         "环境：Windows、Chromium 无头浏览器、1440×900；前端 Vite 开发模式 18786，真实隔离后端 18785。数据库、上传、设置位置均在仓库外临时目录，AI 识别与说明关闭。仅在后端进程环境注入假凭证并将模型地址指向不可连接的本机 9 端口；不写设置文件。",
         "", "基线 origin/main 3df1059。同一后端、同一两份开发集任务，原始识别与空集合确认得到判定版本 0、1。改前恢复主线前端源文件后完整测量，再恢复最终实现测改后；每个场景三次。后端生成缓存已经预热，A 为新浏览器上下文首次进入图纸，不是后端冷启动；B 为同页面切走再回；C 从版本 1 切到 0；D 是缩放、拖动。同机同时运行 e2e，存在负载噪声，不把毫秒级差异解释为稳定收益。",
         "", "复现：从 web 运行 `PERF_DIR=<仓库外目录> PERF_LABEL=before node perf/drawing-window.mjs`，改后用 after。已有 tasks.json 时复用任务。脚本只允许本机 18786。",
         "", "口径：网络列为该场景最慢资源的浏览器总时长，并非各请求相加；完整逐请求 TTFB、下载字节和时长见附属 JSON。后端列为相同 URL 逐个直接重放 GET 的最长往返时长，含本机代理、传输和读取响应体，是服务耗时的上界参考，不能与浏览器总时长直接相减解释为纯绘制。0 表示没有新资源或没有可重放的请求，不表示服务执行必然只花 0 ms。首批图块列从路由或操作开始到当前图块全部加载、完成解码并提交两帧；204 空图块也算完成，是绘制就绪代理。交互列增加一次实际放大按钮点击与两帧，是可交互代理。long task 与首批图块不是独立可相加的阶段。后台日志未发现模型调用或连接本机 9 端口的报错；没有做独立套接字审计。", ""]

data = {}
for label, title in [("before", "改前"), ("after", "改后")]:
    rows = json.loads((source / f"{label}.json").read_text(encoding="utf-8"))
    assert len(rows) == 24
    data[label] = rows
    artifact = Path(str(prefix) + f"_{label}.json")
    shutil.copyfile(source / f"{label}.json", artifact)
    lines += [f"## {title}", "", f"原始记录：[{artifact.name}]({artifact.name})。", "",
              "| 图纸 | 场景 | 网络最长 ms | 重放 GET 最长 ms | 首批图块 ms | 交互代理 ms | 最长 long task ms |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for file in dict.fromkeys(r["file"] for r in rows):
        for scene in "ABCD":
            group = [r for r in rows if r["file"] == file and r["scene"] == scene]
            values = [statistics.median([f(r) for r in group]) for f in (
                lambda r: max((e["duration"] for e in r["resources"]), default=0),
                lambda r: max((e["duration"] for e in r["backend"]), default=0),
                lambda r: r["firstTiles"], lambda r: r["interactive"],
                lambda r: max((e["duration"] for e in r["long"]), default=0))]
            lines.append(f"| {file} | {scene} | " + " | ".join(f"{v:.1f}" for v in values) + " |")
    slow = sorted((e for r in rows for e in r["resources"]), key=lambda e: e["duration"], reverse=True)[:5]
    lines += ["", "最慢五个请求（跨场景，可含同 URL 的不同观测）：", "", "| URL | TTFB ms | 下载字节 | 总时长 ms |", "|---|---:|---:|---:|"]
    for e in slow:
        lines.append(f'| {e["url"].replace("http://127.0.0.1:18786", "")} | {e["ttfb"]:.1f} | {e["bytes"]} | {e["duration"]:.1f} |')
    longest = max(((e["duration"], r["file"], r["scene"]) for r in rows for e in r["long"]), default=(0, "无", "无"))
    lines += ["", f"最长 long task：{longest[0]:.1f} ms，{longest[1]}，场景 {longest[2]}。", ""]

lines += ["## 切回对比", "", "| 图纸 | 改前首批图块 ms | 改后首批图块 ms | 下降 |", "|---|---:|---:|---:|"]
for file in dict.fromkeys(r["file"] for r in data["before"]):
    b, a = [statistics.median(r["firstTiles"] for r in data[label] if r["file"] == file and r["scene"] == "B") for label in ("before", "after")]
    lines.append(f"| {file} | {b:.1f} | {a:.1f} | {(b-a)/b*100:.1f}% |")
lines += ["", "## 缓存前提核查", "",
          "请求数核对：两份图纸三次切回（B）的浏览器资源记录中，改前 canvas 与 layout 各 2 次、改后均 0 次；改前重复请求包含开发模式 StrictMode 的影响，不能直接当作生产首开请求数。生产构建的请求计数另由 e2e 覆盖。", "",
          "同 task_id + version 的 JSON 并非全部不变：collab.build_ctx 根据当前成员数决定是否改写 layout / annotations；成员加入、退出不生成判定版本。agent/drawing_api.py 的 annotations_payload 还实时合入 feedback_map，并带 explain 后台说明。相关既有单测 test_single_member_project_untouched 在隔离临时库运行 1 项通过。",
          "", "因此单人布局按版本复用，共享布局每次切回重验证；批注无论单人或共享均先显缓存再重验证。canvas_payload 不经过协作文字改写；底图几何可复用，但文件保留期由每次切回重新读取的任务 files_expired 控制。写操作保守清空全部内存缓存，新版本与共享状态变化清对应任务。口径操作及说明补出相关不确定性均不按 immutable 批注处理。",
          "", "## 主要慢在哪", "",
          "本机测量的切回开销来自卸载后重挂载带来的整条数据读取与画布重建链路，保留实例能明显缩短切回；首开仍需接口与图块，不能用切回提速推断首开也提速。单个后端接口的独立重放只是暖缓存上界测量，无法据此断言纯后端 CPU、浏览器网络或绘制各占百分之多少；long task 提供主线程阻塞证据。此任务没有改后端或判定，未覆盖公网、低性能设备、模型开启和后端冷缓存；不能据此承诺所有用户相同比例提速。"]
target.write_text("\n".join(lines) + "\n", encoding="utf-8")
