"""公开 README 与配方导出器共用的生成说明。"""

GENERATION_GUIDE = r'''把自备 PDF 放在一个目录中（可只准备部分规范，子目录也会搜索）。一条命令会认出规范、识别文字、校验并生成 `<根>/规范库/` 与 `<根>/build/`；同一本有多份 PDF 时按命令参数顺序、目录内文件名排序，只使用第一份。

Windows（在项目根目录，先按仓库 README 安装依赖）：

```powershell
.venv\Scripts\python -m retrieval.regbuild --pdf "D:\规范PDF" --out data/regulations
```

macOS / Linux（在项目根目录，将 PDF 路径换成自己的目录）：

```sh
.venv/bin/python -m retrieval.regbuild --pdf "/path/to/规范PDF" --out data/regulations
```

Docker（把 PDF 放进宿主机的 `data/regulation_pdfs/`，该目录挂载为容器 `/data/regulation_pdfs/`）：

```sh
docker compose exec app python -m retrieval.regbuild --pdf /data/regulation_pdfs
# 本地单用户部署改用下面这条
docker compose -f docker-compose.local.yml exec app python -m retrieval.regbuild --pdf /data/regulation_pdfs
```

完整参数：

```sh
python -m retrieval.regbuild --pdf <PDF文件或目录>... [--out <根目录>] [--only <目录名>] [--verify-only] [--no-embed]
```

- `--out` 默认：Docker `/data/regulations`，其他环境 `<项目根>/data/regulations`。禁止指向内部 `retrieval_migration/` 或公开 `regulations/`（包括子目录）；重跑保留此前生成的其他规范。
- `--only GB50016-2014` 只处理这本。`--pdf` 可重复，例如 `--pdf a.pdf b.pdf --pdf ./其他PDF`。
- **只需智谱 Key**：程序从部署配置或环境变量读取 `GLM_API_KEY`，不写报告。扫描件用于视觉识别、图表定位与嵌入；文字层 PDF 不需 OCR，但不同于参考 PDF 的图表可能仍需视觉定位。只有参考 PDF 的截图框可直接复用。费用不估算，按报告中的实际调用次数与 token 核对。
- `--no-embed` 只生成文字与分块，不生成向量；有图表需定位或是扫描件时仍可能调用视觉模型。参考版 D12、D13 可全程离线生成文本与截图。完整问答检索需正常建索引。
- 缓存在 `<根>/_work/<目录>/`（逐页文字在 `pages/`）；同一 PDF 断点续跑复用已有结果。换 PDF 时旧缓存移到 `_work/_previous/`，不把旧 PDF 页码或截图当成新结果。
- 识别规则升级后，旧“文字页 / 空白页”缓存会自动重判，无需手动删除；新判为需要识别的页正常计费。已有 `ocr` 页沿用模型原始输出并按现行规则整理，不因规则升级重复付费；识别失败页仍按原有补识别流程处理。
- 整页附录：只有 SHA-256 与配方一致的参考 PDF，才按配方的单页页码补齐未对齐的“附录或文后资料”，文字取切分前的识别页并去掉页眉页码，截图按配方页码与整页 / 截图框裁剪；仍按指纹分档。无法确定页码、该页识别失败时保持缺失；普通正文残段不按整页补齐。非参考 PDF 单列“整页附录（非参考 PDF 无法按页对应）”。

生成后把 `REGULATION_DIR` 指向数据根目录再启动应用，例如 Windows：

```powershell
$env:REGULATION_DIR = (Resolve-Path data/regulations).Path
```

内部仓库默认优先读取内部库，因此本地生成后需显式指定这个变量；公开仓库没有内部库，会自动查找生成位置。

### 人工修正与离线复核

在 `<根>/规范库/<目录>/人工修正.json` 中填写“条文号 → 对照 PDF 改正的完整正文”，例如（以下为虚构内容）：

```json
{"1.0.1": "1.0.1 虚构构件应设识别标记。"}
```

程序只读此文件，不创建或覆盖它。可以补上缺失条文；没有识别记录的条文无法确认用户 PDF 页码，页码保留为空。分段条文填合并后的整条正文。含图表的条文只校验非表格文字，写库不保留识别出的表格数值，引用以附图为准。

```sh
python -m retrieval.regbuild --out data/regulations --verify-only --no-embed
python -m retrieval.regbuild --out data/regulations --only GB50016-2014 --verify-only
```

`--verify-only` 仅用已有识别缓存与人工修正重新分档、写库、建索引，不调用 OCR、二次识别或图表定位；默认仍会为有变化的分块调用嵌入，完全离线时同时加 `--no-embed`。没有缓存会报错；缓存的截图文件丢失时列为失败，不补调识别。正常生成时，首次校验为“数值不一致”或“缺失”的 OCR 条文会自动用补识别模型再识别一次（每条最多一次），仅新结果通过校验才采用。

### 报告怎么看

`<根>/生成报告_<时间戳>.md` 按规范列出认定方式、四档条文数、缺失 / 多出记录、截图直接裁剪 / 模型定位 / 失败数以及模型用量。四档按规范条文与附录条文统计，分段合并计一条，配方提供的章节标题不计入“一致”比例；低于一半时首行提示可能不是配方对应的版次。

每本另列整页附录的补齐与缺失数（补齐数含此前已对齐的整页记录），不计入四档条文分母，也不与普通缺失记录合计。XLSX 增加“记录类别”列；参考 PDF 按配方直接截取的整页附录计入“直接截”，与模型定位失败后退回整页的情况分别处理。

同名 `.xlsx` 逐条列出非“一致”的编号、档位、用户 PDF 页码与不匹配的配方记号，不复制识别出的正文。只有普通文字或标点不同、记号序列相同时，不匹配记号列可为空；有额外记号但配方没有对应记号时也不展示额外值，请按档位回看 PDF。识别用量为该 PDF 的缓存累计量，建索引用量是全库本次值。截图定位失败的图表不显示失效链接，也不会把整页截图当作定位成功。
'''
