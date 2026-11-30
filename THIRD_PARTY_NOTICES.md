# 第三方组件、许可证与数据来源声明（Third-Party Notices）

本项目以 **GNU Affero General Public License v3.0（[AGPL-3.0](LICENSE)）** 许可证开源发布。以下列出随本仓库分发的第三方组件、项目直接依赖包及其许可证信息，以及开发集图纸与建筑规范数据的版权与来源说明。

---

## 一、随仓库分发或核心依赖的第三方组件

### 1. LibreDWG 0.13.3
- **用途**：图纸自查模块通过独立子进程调用 `dwgread`、`dwg2dxf`、`dwgrewrite` 命令行工具解析天正 T3 格式导出的 DWG 文件（不作动态或静态库链接）。
- **随附文件**：`deploy/vendor/libredwg-0.13.3.tar.xz`（官方源码包，供 Docker 镜像构建与 Linux 环境离线编译；SHA-256：`83f1f6e78a744777a481ff4520e4cef3f8ac4b2c1c25671077ca12fe81e8816e`）。
- **许可证**：GNU General Public License v3.0 or later（**GPL-3.0-or-later**）。完整许可证文本包含于上述源码包内的 `COPYING` 文件中，亦可见 <https://www.gnu.org/licenses/gpl-3.0.html>。
- **官方来源网址**：
  - GNU 项目主页：<https://www.gnu.org/software/libredwg/>
  - 官方发布页：<https://github.com/LibreDWG/libredwg/releases/tag/0.13.3>

### 2. PyMuPDF（`pymupdf==1.28.2`）
- **用途**：规范 PDF 页面渲染、文字层与矢量墨迹提取、图表截图裁剪，以及图纸局部辅助识别图渲染。
- **许可证**：**AGPL-3.0**（包元数据：`Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License`）。
- **说明**：本项目整体采用 AGPL-3.0 开源发布，与 PyMuPDF 的开源许可证要求保持兼容。

---

## 二、Python 直接依赖（`requirements.txt`）

以下许可证信息核对自项目 Python 3.12 环境中各安装包的元数据（`pip show` 及 `*.dist-info/METADATA`）：

| 包名 | 版本 | 许可证（按包元数据） | 用途简述 |
|---|---|---|---|
| `numpy` | `2.5.4` | `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0` | 向量检索余弦相似度计算、图纸几何与图像数组运算 |
| `jieba` | `0.42.1` | `MIT` | 规范检索中文分词（BM25 检索用） |
| `rank-bm25` | `0.2.2` | `Apache2.0`（Apache-2.0） | 规范条文 BM25 关键词检索 |
| `requests` | `2.34.2` | `Apache-2.0` | 模型接口与外部 HTTP 请求 |
| `pyyaml`（`PyYAML`） | `6.0.3` | `MIT` | YAML 配置文件解析 |
| `openpyxl` | `3.1.5` | `MIT` | 评测标注表、修订清单、问答日志及建库报告 `.xlsx` 读写 |
| `pymupdf` | `1.28.2` | `Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License` | PDF 解析、页面渲染与截图裁剪 |
| `python-docx` | `1.2.0` | `MIT` | Word 文档读取辅助 |
| `fastapi` | `0.149.0` | `MIT` | 后端 HTTP 接口服务框架 |
| `uvicorn` | `0.54.0` | `BSD-3-Clause` | ASGI 服务运行容器 |
| `httpx` | `0.28.1` | `BSD-3-Clause` | HTTP 客户端与 FastAPI 测试客户端依赖 |
| `ezdxf` | `1.4.5` | `MIT`（`Classifier: License :: OSI Approved :: MIT License`） | DXF 文件扫描核对、批注 DXF 导出与单元测试夹具构造 |
| `shapely` | `2.1.2` | `BSD 3-Clause`（BSD-3-Clause） | 平面模型房间多边形围合、布尔运算与边界校验 |
| `python-multipart` | `0.0.32` | `Apache-2.0` | FastAPI 文件与表单上传解析 |
| `pillow` | `13.0.0` | `MIT-CMU` | 图像裁剪与尺寸处理 |

（注：`requirements-app.txt` 为 Docker 运行镜像精简依赖清单，为 `requirements.txt` 的子集。）

---

## 三、前端直接依赖（`web/package.json`）

以下许可证信息核对自 `web/node_modules/<包名>/package.json` 的 `license` 字段：

### 运行时依赖（`dependencies`）

| 包名 | `package.json` 声明版本 | 许可证 | 用途简述 |
|---|---|---|---|
| `react` | `^19.3.1` | `MIT` | 前端视图组件库 |
| `react-dom` | `^19.3.1` | `MIT` | React DOM 渲染绑定 |

### 开发与测试依赖（`devDependencies`）

| 包名 | `package.json` 声明版本 | 许可证 | 用途简述 |
|---|---|---|---|
| `@playwright/test` | `^1.64.1` | `Apache-2.0` | 浏览器端到端（e2e）自动化测试框架 |
| `@types/react` | `^19.3.0` | `MIT` | React TypeScript 类型定义 |
| `@types/react-dom` | `^19.3.0` | `MIT` | React DOM TypeScript 类型定义 |
| `@vitejs/plugin-react` | `^6.1.2` | `MIT` | Vite 的 React 构建插件 |
| `typescript` | `^7.0.2` | `Apache-2.0` | TypeScript 编译器与类型检查 |
| `vite` | `^8.3.4` | `MIT` | 前端开发服务器与打包构建工具 |

---

## 五、建筑规范文本版权与用户自备 PDF 说明

1. **不随仓库分发规范全文**：中华人民共和国国家标准及工程建设标准规范的出版发行权归相应出版社与标准制定机构所有。为尊重版权，**本公开仓库不分发任何规范的完整正文与全量原表截图**。
2. **校验配方**：
   - `regulations/配方/` 仅包含 13 本规范的条文骨架元数据、单向不可逆的 SHA-256 正文指纹（无法从指纹反推或还原条文文字）以及数值与规范用词校验序列；
3. **用户自备 PDF 本地生成**：使用者在本地或自有服务器使用完整规范检索功能时，请自行通过合法渠道准备规范官方 PDF，并运行 `python -m retrieval.regbuild --pdf <PDF文件或目录>` 在本地生成规范知识库与向量索引（详见 [`regulations/README.md`](regulations/README.md)）。用户自行生成的规范库文件及通过“个人规范库”上传的 PDF 仅保存在用户本机或自有部署环境的数据目录中，切勿提交或上传至公开代码仓库。
