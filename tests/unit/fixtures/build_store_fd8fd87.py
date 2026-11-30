"""从历史提交执行建表与启动迁移，导出无业务数据的 SQL 夹具。

仅手动重建时在仓库根目录运行：python -m tests.unit.fixtures.build_store_fd8fd87。
需要本地 Git 保留历史提交；正常单测只读 SQL，不依赖 Git 或网络。
"""
import ast
import gc
import sqlite3
import subprocess
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

import tests.unit
from agent import admin, auth, drawing_api, personal_api, store

REV = 'fd8fd87253bfc134adad13e3ccab3273f271ef84'
old = {}
for mod in (store, auth, admin, drawing_api, personal_api):
    name = mod.__name__.split('.')[-1]
    source = subprocess.check_output(['git', 'show', f'{REV}:agent/{name}.py']).decode('utf-8-sig')
    ns = dict(vars(mod))
    for dep in ('store', 'auth'):
        if dep in old:
            ns[dep] = old[dep]
    tree = ast.parse(source)
    names = {'init', 'ensure_schema', '_upgrade_legacy_names'}
    if name == 'store':
        names |= {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'SCHEMA' for t in n.targets))]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), f'{REV}:{name}', 'exec'), ns)
    old[name] = types.SimpleNamespace(**ns)

with tempfile.TemporaryDirectory() as tmp:
    db = Path(tmp) / 'old.db'
    # 各函数使用其定义命名空间；同时隔离当前辅助函数可能访问的存储路径。
    old['store'].init.__globals__['DB_PATH'] = db
    old['store'].init.__globals__['_windows_backfilled'] = set()
    with patch.object(store, 'DB_PATH', db):
        for name in ('store', 'auth', 'admin', 'drawing_api', 'personal_api'):
            old[name].init()
    with sqlite3.connect(db) as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        assert all(c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] == 0 for t in tables)
        sql = '\n'.join(c.iterdump()) + '\n'
    out = Path('tests/unit/fixtures/store_fd8fd87.sql')
    out.parent.mkdir(exist_ok=True)
    out.write_text(f'-- 来源：{REV} 的 store/auth/admin/drawing_api/personal_api 启动建表与补列。\n'
                   '-- 无业务数据；用于逐表对比升级后与新库的列定义，列顺序允许不同。\n' + sql, encoding='utf-8')
    print(f'{len(tables)} 张业务表，夹具：{out}')
    c.close()
    gc.collect()
