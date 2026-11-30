# -*- coding: utf-8 -*-
"""单元测试包：默认关闭一切模型调用（V0.4 起 AI 辅助识别与通俗说明默认开启）；需要的测试用替身显式打开。
V0.5.1：开发期的 .env 可能关闭了图纸额度与自动删除（设为 0），单元测试一律按上线值运行，需要关闭的测试用 mock.patch.dict 显式设置。"""
import os
from pathlib import Path
import tempfile


# 公开副本没有规范原文；仅供单测导入的空目录夹具不提供任何规范结论或向量。
# 业务回归自行注入合成数据，依赖真实资料的用例仍按原有条件跳过。
_test_root = Path(__file__).resolve().parents[2]
if (not os.environ.get('REGULATION_DIR') and os.environ.get('RETRIEVAL_DATA', 'v2') == 'v2'
        and not any((p / '规范库/规范清单.json').is_file() for p in [
            _test_root / 'retrieval_migration/v2', Path('/data/regulations'),
            _test_root / 'data/regulations', _test_root / 'regulations/示例'])):
    _public_library = tempfile.TemporaryDirectory(prefix='jz-unit-empty-library-', ignore_cleanup_errors=True)
    _fixture = Path(_public_library.name)
    (_fixture / '规范库').mkdir()
    (_fixture / '规范库/规范清单.json').write_bytes(
        (_test_root / 'regulations/规范清单.json').read_bytes())
    (_fixture / '规范库/替代对照表.json').write_text('[]', encoding='utf-8')
    (_fixture / 'build').mkdir()
    (_fixture / 'build/原文校对库_合并.txt').write_text('', encoding='utf-8')
    os.environ['REGULATION_DIR'] = str(_fixture)

os.environ["DRAWING_PLAN_AI"] = "0"
os.environ["DRAWING_EXPLAIN_AI"] = "0"
os.environ["DRAWING_DAILY_LIMIT"] = "5"
os.environ["DRAWING_REVISE_QUOTA"] = "1"
os.environ["DRAWING_RETENTION_HOURS"] = "168"
os.environ["DRAWING_RESULT_RETENTION_DAYS"] = "7"
os.environ["REG_WATCH_ENABLED"] = "0"
