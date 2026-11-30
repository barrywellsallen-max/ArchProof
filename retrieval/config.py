# -*- coding: utf-8 -*-
"""路径与参数配置。API Key 只从 .env 读取，绝不打印、绝不写入日志。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATION_DIR = ROOT / "retrieval_migration"
KB_MD = MIGRATION_DIR / "知识库_父子分段.md"
SOURCE_TXT = MIGRATION_DIR / "原文校对库.txt"

DATA_DIR = ROOT / "retrieval" / "data"

# 数据版本：默认 v2（10/19 验收通过）：build_kb 由规范库生成的数据（retrieval_migration/v2/build/）。
# 设环境变量 RETRIEVAL_DATA=v1 可切回原数据（retrieval_migration/ 下的知识库与校对库、retrieval/data/），供对比或回退。
import os  # noqa: E402
import math  # noqa: E402
import sys  # noqa: E402


def file_env():
    """只读取文件配置；模式入口也使用它，避免设置合并循环依赖。"""
    env = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class LibraryMissingError(ValueError):
    """自动查找未发现规范清单；显式路径错误不属于此类。"""


def resolve_regulation_dir(root=ROOT, env=None, docker_dir=Path("/data/regulations"), version=None):
    """规范库根目录统一入口；显式配置有误时立即报错，不悄悄退回示例库。"""
    env = {**file_env(), **os.environ} if env is None else env
    version = version or env.get("RETRIEVAL_DATA", "v2").strip().lower()
    if version not in ("v1", "v2"):
        raise ValueError(f"RETRIEVAL_DATA 只能是 v1 或 v2，当前为 {version!r}")
    raw = env.get("REGULATION_DIR", "").strip()
    if version == "v1":
        if raw:
            raise ValueError("RETRIEVAL_DATA=v1 不能同时设置 REGULATION_DIR")
        return None
    if raw:
        path = root / Path(raw).expanduser()
        if not (path / "规范库" / "规范清单.json").is_file():
            raise ValueError(f"REGULATION_DIR={path} 缺少 规范库/规范清单.json；生成方法见 regulations/README.md")
        return path
    candidates = [root / "retrieval_migration" / "v2", docker_dir,
                  root / "data" / "regulations", root / "regulations" / "示例"]
    for path in candidates:
        if (path / "规范库" / "规范清单.json").is_file():
            return path
    raise LibraryMissingError("未找到规范库（各目录须含 规范库/规范清单.json）；查找位置：REGULATION_DIR → "
                     + " → ".join(map(str, candidates)) + "；生成方法见 regulations/README.md")


DATA_VERSION = os.environ.get("RETRIEVAL_DATA", "v2").strip().lower()
LIBRARY_MISSING = False
try:
    REGULATION_DIR = resolve_regulation_dir(version=DATA_VERSION)
except LibraryMissingError:
    from agent.mode import library_config_optional
    if not library_config_optional():
        raise
    REGULATION_DIR = None
    LIBRARY_MISSING = True

def library_build_command(platform=None, docker=None):
    """首次生成命令按服务运行平台选择；容器只指向部署文档。"""
    in_docker = Path('/.dockerenv').exists() if docker is None else docker
    if in_docker:
        return ''
    python, pdf = (('.venv\\Scripts\\python', 'D:\\规范PDF') if (platform or sys.platform) == 'win32'
                   else ('.venv/bin/python', '/path/to/规范PDF'))
    return f'{python} -m retrieval.regbuild --pdf "{pdf}" --out data/regulations'


LIBRARY_BUILD_COMMAND = library_build_command()
LIBRARY_MISSING_MESSAGE = ("还没有规范库。请用自己的规范 PDF 生成：" + LIBRARY_BUILD_COMMAND
                           + "，生成后重新启动程序。详见 regulations/README.md" if LIBRARY_BUILD_COMMAND else
                           "还没有规范库。请用自己的规范 PDF 生成，生成后重新启动程序。详见 regulations/README.md")
LIB_DIR = (REGULATION_DIR or MIGRATION_DIR / "v2") / "规范库"
REGULATION_BUILD_DIR = (REGULATION_DIR or MIGRATION_DIR / "v2") / "build"
if DATA_VERSION == "v2":
    _V2_BUILD = REGULATION_BUILD_DIR
    KB_MD = _V2_BUILD / "知识库_父子分段.md"
    SOURCE_TXT = _V2_BUILD / "原文校对库_合并.txt"
    DATA_DIR = _V2_BUILD / "data"
elif DATA_VERSION != "v1":
    raise ValueError(f"RETRIEVAL_DATA 只能是 v1 或 v2，当前为 {DATA_VERSION!r}")
CHUNKS_JSON = DATA_DIR / "chunks.json"            # 父块与子块
SOURCE_JSON = DATA_DIR / "source_records.json"    # 原文记录：记录 ID → 记录
VECTORS_NPY = DATA_DIR / "child_vectors.npy"      # 子块向量（与 chunks.json 中 children 顺序一致）
VECTORS_META = DATA_DIR / "child_vectors.meta.json"

# 以下为百炼兼容常量，启动后由底部的提供方配置设置实际模型；
# 二次模型基座选型（docs/模型基座选型方案.md）可用 RETRIEVAL_EMBED / RETRIEVAL_RERANK / RETRIEVAL_LLM 切换，见下方"检索流程模型"。
EMBED_MODEL = "text-embedding-v4"
RERANK_MODEL = "qwen3-rerank"
RERANK_URL = "https://dashscope.aliyuncs.com/compatible-api/v1/reranks"
TOP_K = 6                 # 重排序后保留的子块数
DECOMPOSE_TOP8 = False    # 拆分路由（DECOMPOSE）子问题保留 8 条开关（默认关闭，不改变默认 TOP_K=6 行为）
DECOMPOSE_TOP_K = 8
VECTOR_CANDIDATES = 18    # 纯向量上线候选数；显式 6 可复现百炼对照
KEYWORD_CANDIDATES = 0    # BM25 候选数；0 = 不用。第 1 步验收决定：与 Dify 实际行为对齐
EMBED_BATCH = 10          # 百炼 text-embedding-v4 单次最多 10 条（随嵌入提供方变化，见 EMBED_SPECS）
EMBED_DIM = 1024          # 向量维度：百炼 text-embedding-v4 默认 1024，智谱 embedding-3 请求 dimensions=1024，与官方索引一致

# 检索模式（混合检索实验，10/18）：
#   vector         纯向量：子块向量 Top VECTOR_CANDIDATES → rerank → Top TOP_K（第 1 步验收版本）
#   hybrid         向量 Top HYBRID_N + 字级 BM25 Top HYBRID_N → RRF 融合取前 HYBRID_RERANK_CANDIDATES → rerank → Top TOP_K
#   hybrid_rewrite 同 hybrid，关键词路的检索词 = 原问题 + 大模型改写出的规范用语；改写失败时退回 hybrid 并标记
# 默认仍为 vector，等项目开发者确认实验结论后再改。
RETRIEVAL_MODE = "vector"
RERANK_CANDIDATES = VECTOR_CANDIDATES  # 纯向量模式候选数，启动时按配置设置
HYBRID_RERANK_CANDIDATES = 6           # 混合模式保持原实验参数，不随纯向量候选数变化
HYBRID_N = 6                           # 混合模式下向量路、BM25 路各取前 N
RRF_K = 60
BM25_K1 = 1.5
BM25_B = 0.75
REWRITE_TIMEOUT_S = 30                 # 改写调用单次超时（输出很短）

# 大模型节点使用的系统提示词版本："dify" = Dify 原版逐字照搬；其他版本见 retrieval/qa/prompts/ 与 docs/提示词改动_*.md
# 第 4 步（10/20）：router v4 = v3 + 规则 F（已知项目信息不再追问）；验收整改 judge v3 = v2 + 项目条件与适用条件不得推断等同，见 docs/提示词改动_第4步_20261020.md
# 第 3 步（10/19）：router v3 新增 OUTLINE（宽泛问题先给目录），judge v2 增加废止条文与表格条文的写法，见 docs/提示词改动_第3步_20261019.md
# router v2（10/16）：规则 B 补充"项目背景不等于具体项目判断"及 4 个示例；经项目开发者决定直接作为默认，待项目开发者审阅
# GB 50016 入库（11/05）：router v5 = v4 + 第四节 E"当前已收录的规范"加入《建筑设计防火规范》，其余逐字不变；
#   设 PROMPT_VERSIONS["router"] = "v4" 可切回，见 docs/提示词改动_GB50016入库_20261105.md
PROMPT_VERSIONS = {"router": "v5", "judge": "v3", "rewrite": "v1"}  # rewrite：混合检索实验 B 组的关键词改写（本项目新写）

# 整题时间上限（秒）：路由、检索、Judge 的每次请求都不超过剩余时间。
# 依据：Q035 单次 Judge 生成 100～150 秒（输出 5,000～6,900 token），其余题 P90 约 27 秒
QA_TIME_LIMIT_S = 180
JUDGE_CHUNK_TIMEOUT_S = 60  # Judge 流式调用：两次数据块之间最长等待


def load_env():
    """在线模式保留原合并规则；本地模式额外合并三家设置与默认地址。"""
    env = file_env()
    for k, v in os.environ.items():
        if v and (k in env or k.startswith(("QWEN_", "GLM_", "DIFY_", "BANGTU_"))):
            env[k] = v
    from agent.mode import is_local
    if is_local():
        values, _ = local_values()
        env.update(values)
    return env


# DeepSeek 地址由原 agent.glm 常量迁至此处，两个调用方共享同一定义。
DEEPSEEK_DEFAULT_URL = "https://api.deepseek.com"
LOCAL_DEFAULTS = {"QWEN_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  "DEEPSEEK_BASE_URL": DEEPSEEK_DEFAULT_URL,
                  "GLM_BASE_URL": "https://open.bigmodel.cn/api/paas/v4"}
LOCAL_FIELDS = tuple(prefix + suffix for prefix in ("QWEN", "DEEPSEEK", "GLM") for suffix in ("_API_KEY", "_BASE_URL"))

import json  # noqa: E402
import threading  # noqa: E402

SECRET_LOCK = threading.RLock()
_secret_cache = {}


def settings_path():
    raw = os.environ.get("LOCAL_SETTINGS_FILE") or file_env().get("LOCAL_SETTINGS_FILE")
    if raw:
        return Path(raw).expanduser()
    return Path(os.environ.get("AGENT_DB") or ROOT / "agent_data" / "agent.db").parent / "local_settings.json"


def read_settings():
    """只在本地模式读；损坏时保留原文件，不默默覆盖。"""
    from agent.mode import is_local
    if not is_local():
        return {}
    path = settings_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(not isinstance(v, str) for k, v in data.items() if k in LOCAL_FIELDS):
            raise ValueError()
        return {k: v for k, v in data.items() if k in LOCAL_FIELDS and v}
    except (ValueError, UnicodeError):
        raise ValueError("本地设置文件格式不正确") from None


def local_values():
    file, saved = file_env(), read_settings()
    values, sources = {}, {}
    for name in LOCAL_FIELDS:
        for source, value in (("env", os.environ.get(name)), ("dotenv", file.get(name)),
                              ("settings", saved.get(name)), ("default", LOCAL_DEFAULTS.get(name))):
            if value:
                values[name], sources[name] = value, source
                break
        else:
            values[name], sources[name] = "", "none"
    return values, sources


def secret(name):
    """调用时取 Key / 地址；保存设置后清缓存，绝不打印值。"""
    with SECRET_LOCK:
        if name not in _secret_cache:
            env = load_env()
            # DeepSeek 原调度客户端已单独支持环境变量，在线 load_env 的字段集合保持不变。
            _secret_cache[name] = (os.environ.get(name) if name.startswith("DEEPSEEK_") else "") or env.get(name, "")
        return _secret_cache[name]


def credentials(*names):
    """同一请求的凭证快照；保存设置不会让正在重试的请求中途换 Key。"""
    with SECRET_LOCK:
        return {name: secret(name) for name in names}


def reload_env():
    with SECRET_LOCK:
        _secret_cache.clear()


# ---------- 检索流程模型（二次模型基座选型，docs/模型基座选型方案.md 第 7 节） ----------
# 三个开关读法与 AGENT_LLM 相同（非空环境变量 > .env），默认嵌入、重排序为 glm，对话为 deepseek（11/16 决定）；显式 qwen 保留原请求。
#   RETRIEVAL_EMBED  嵌入：qwen（百炼 text-embedding-v4）/ glm（智谱 embedding-3，dimensions=1024）
#   RETRIEVAL_RERANK 重排序：qwen（百炼 qwen3-rerank）/ glm（智谱 rerank）
#   RETRIEVAL_LLM    路由与证据判定两个对话节点：qwen（qwen3.8-flash）/ glm（glm-5.3-flash）/ deepseek（deepseek-flash）
# Key 与地址沿用 QWEN_* / GLM_* / DEEPSEEK_*（经 credentials() 调用时读取），不新增 Key 变量。
# 接口细节与官方文档来源见 docs/检索模块设计.md "模型可切换（选型用）"。
EMBED_CHOICES = ("qwen", "glm")
RERANK_CHOICES = ("qwen", "glm")
LLM_CHOICES = ("qwen", "glm", "deepseek")
# batch：单次请求最多条数（百炼 10；智谱 embedding-3 数组最多 64 条，单条最多 3072 token）
EMBED_SPECS = {"qwen": {"model": "text-embedding-v4", "batch": 10},
               "glm": {"model": "embedding-3", "batch": 64}}
RERANK_SPECS = {"qwen": {"model": "qwen3-rerank"},
                "glm": {"model": "rerank"}}      # 智谱 /rerank：model 只有 rerank；候选最多 128 条、单条与 query 最长 4096 字符
LLM_DEFAULT_MODELS = {"qwen": "qwen3.8-flash", "glm": "glm-5.3-flash", "deepseek": "deepseek-flash"}
LLM_LABELS = {"qwen": "千问", "glm": "智谱", "deepseek": "DeepSeek"}
GLM_DEFAULT_URL = "https://open.bigmodel.cn/api/paas/v4"   # GLM_BASE_URL 未填时的官方地址（嵌入、重排序、对话共用）
DEFAULT_RETRIEVAL_PROVIDERS = {"RETRIEVAL_EMBED": "glm", "RETRIEVAL_RERANK": "glm", "RETRIEVAL_LLM": "deepseek"}


# 实验用索引目录：设 RETRIEVAL_BUILD_DIR 时，检索读取 <目录>/data/{chunks.json, child_vectors.npy, child_vectors.meta.json}
# 与 <目录>/toc_vectors.*（目录向量缓存）；子块文件名由当前嵌入模型决定。
# 智谱索引由 `RETRIEVAL_EMBED=glm python -m retrieval.build_kb --out <目录>` 生成。
BUILD_DIR = None
TOC_CACHE_DIR = REGULATION_BUILD_DIR


def vector_paths(data_dir, model=None):
    """官方子块索引按模型命名；百炼保留历史文件名。"""
    model = model or EMBED_MODEL
    stem = "child_vectors" if model == EMBED_SPECS["qwen"]["model"] else f"child_vectors.{model}"
    return Path(data_dir) / (stem + ".npy"), Path(data_dir) / (stem + ".meta.json")


def set_build_dir(raw):
    """设置索引目录；切换目录与提供方都会更新当前模型的文件路径。"""
    global BUILD_DIR, TOC_CACHE_DIR, CHUNKS_JSON, VECTORS_NPY, VECTORS_META
    BUILD_DIR = ROOT / Path(raw).expanduser() if raw else None
    TOC_CACHE_DIR = BUILD_DIR or REGULATION_BUILD_DIR
    data = BUILD_DIR / "data" if BUILD_DIR else DATA_DIR
    CHUNKS_JSON = data / "chunks.json"
    VECTORS_NPY, VECTORS_META = vector_paths(data)


def _choice(name, allowed):
    value = (os.environ.get(name) or file_env().get(name) or DEFAULT_RETRIEVAL_PROVIDERS[name]).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} 只能是 {' 或 '.join(allowed)}，当前为 {value!r}")
    return value


def positive_candidates(raw):
    """候选数只接受正整数；命令行和运行时切换共用校验。"""
    if isinstance(raw, bool) or not str(raw).strip().isascii() or not str(raw).strip().isdecimal() or int(raw) <= 0:
        raise ValueError("RETRIEVAL_RERANK_CANDIDATES 必须是正整数")
    return int(raw)


def set_candidates(raw):
    """切换纯向量与个人库候选数，保留 TOP_K 和混合模式参数。"""
    global RETRIEVAL_RERANK_CANDIDATES, VECTOR_CANDIDATES, RERANK_CANDIDATES
    value = positive_candidates(raw)
    RETRIEVAL_RERANK_CANDIDATES = VECTOR_CANDIDATES = RERANK_CANDIDATES = value


def outline_min_score_glm():
    """调用时读取智谱目录门槛；默认 15.5（采纳第二轮标定）。"""
    raw = os.environ.get("OUTLINE_MIN_SCORE_GLM") or file_env().get("OUTLINE_MIN_SCORE_GLM")
    if not raw or not raw.strip():
        return 15.5
    try:
        value = float(raw)
    except (ValueError, TypeError):
        raise ValueError("OUTLINE_MIN_SCORE_GLM 必须是有限数值") from None
    if not math.isfinite(value):
        raise ValueError("OUTLINE_MIN_SCORE_GLM 必须是有限数值")
    return value


def candidates_from_env():
    """非空环境变量优先于文件，未配置时使用上线值 18。"""
    return positive_candidates(os.environ.get("RETRIEVAL_RERANK_CANDIDATES") or file_env().get("RETRIEVAL_RERANK_CANDIDATES") or "18")


def decompose_top8_enabled():
    """拆分路由（DECOMPOSE）每个子问题保留 8 条的实验开关；默认关闭（False）。"""
    raw = os.environ.get("RETRIEVAL_DECOMPOSE_TOP8") or file_env().get("RETRIEVAL_DECOMPOSE_TOP8")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() in ("1", "true", "yes", "on", "是")
    return bool(DECOMPOSE_TOP8)


set_candidates(candidates_from_env())


EMBED_PROVIDER = _choice("RETRIEVAL_EMBED", EMBED_CHOICES)
RERANK_PROVIDER = _choice("RETRIEVAL_RERANK", RERANK_CHOICES)
LLM_PROVIDER = _choice("RETRIEVAL_LLM", LLM_CHOICES)
EMBED_MODEL = EMBED_SPECS[EMBED_PROVIDER]["model"]
EMBED_BATCH = EMBED_SPECS[EMBED_PROVIDER]["batch"]
RERANK_MODEL = RERANK_SPECS[RERANK_PROVIDER]["model"]


def set_providers(embed=None, rerank=None, llm=None):
    """运行时切换提供方（评测脚本按组设置；测试也用它）。取值非法时报错，None 表示不改。"""
    global EMBED_PROVIDER, RERANK_PROVIDER, LLM_PROVIDER, EMBED_MODEL, EMBED_BATCH, RERANK_MODEL
    for name, value, allowed in (("RETRIEVAL_EMBED", embed, EMBED_CHOICES), ("RETRIEVAL_RERANK", rerank, RERANK_CHOICES),
                                 ("RETRIEVAL_LLM", llm, LLM_CHOICES)):
        if value is not None and value not in allowed:
            raise ValueError(f"{name} 只能是 {' 或 '.join(allowed)}，当前为 {value!r}")
    if DATA_VERSION == "v1" and (embed or EMBED_PROVIDER) != "qwen":
        raise ValueError("v1 数据只有百炼向量，请同时设 RETRIEVAL_EMBED=qwen")
    if embed is not None:
        EMBED_PROVIDER = embed
        EMBED_MODEL, EMBED_BATCH = EMBED_SPECS[embed]["model"], EMBED_SPECS[embed]["batch"]
        set_build_dir(BUILD_DIR)
    if rerank is not None:
        RERANK_PROVIDER, RERANK_MODEL = rerank, RERANK_SPECS[rerank]["model"]
    if llm is not None:
        LLM_PROVIDER = llm


# 启动时也校验 v1 与嵌入模型的组合，再计算当前索引路径。
set_providers()
set_build_dir(os.environ.get("RETRIEVAL_BUILD_DIR") or file_env().get("RETRIEVAL_BUILD_DIR"))


def required_key_providers():
    """按实际启用的能力计算 Key，返回设置页顺序；不读取或返回 Key 内容。"""
    from retrieval.v2tools import ocr
    from agent import glm
    from drawing.revise import explain
    env = load_env()

    def enabled(name):
        value = str(os.environ.get(name) or env.get(name) or "1").strip()
        # 与图纸两种开关各自的现行解析一致，避免少要求实际会调用的 Key。
        if name == "DRAWING_EXPLAIN_AI":
            return value not in ("0", "false", "False", "否")
        return value in ("1", "true", "True", "是")

    needed = {EMBED_PROVIDER, RERANK_PROVIDER, LLM_PROVIDER, ocr.get_provider(), glm.PROVIDER}
    if enabled("DRAWING_EXPLAIN_AI"):
        needed.add(explain.provider())
    if enabled("DRAWING_PLAN_AI"):
        needed.add("glm")
    return [p for p in ("qwen", "deepseek", "glm") if p in needed]


def first_model(value, default):
    """模型列表（逗号分隔，兼容全角逗号）取第一个，空则用默认。"""
    return (str(value or "").replace("，", ",").split(",")[0] or default).strip() or default


def llm_model(provider=None):
    """对话节点的模型名：qwen 取 QWEN_MODELS 第一个，glm 取 GLM_MODELS，deepseek 取 DEEPSEEK_MODELS（均有内置默认）。"""
    provider = provider or LLM_PROVIDER
    return first_model(secret(provider.upper() + "_MODELS"), LLM_DEFAULT_MODELS[provider])


def model_summary():
    """评测报告开头写出的实际模型（取自运行时配置，不写死文字）。"""
    return {"embed": f"{EMBED_PROVIDER}:{EMBED_MODEL}（{EMBED_DIM} 维）", "rerank": f"{RERANK_PROVIDER}:{RERANK_MODEL}",
            "llm_nodes": f"{LLM_PROVIDER}:{llm_model()}"}


def safe_error(message):
    """本地设置可指向自定义服务，不能信任其错误正文不回显凭证。"""
    from agent.mode import is_local
    return "外部接口调用失败，请检查设置与连接" if is_local() else message
