# -*- coding: utf-8 -*-
"""旧库启动升级：历史建表夹具、口径保存、逐表列定义与幂等性。"""
import gc
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent import admin, auth, check_rules, drawing_api, personal_api, store


FIXTURE = Path(__file__).with_name('fixtures') / 'store_fd8fd87.sql'


def _columns(path):
    with closing(sqlite3.connect(path)) as c:
        tables = sorted(r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
        # ADD COLUMN 不保证与新建表的列顺序相同；比较列名、类型、非空、默认值和主键。
        return {t: {r[1]: tuple(r[2:]) for r in c.execute(f'PRAGMA table_info("{t}")')}
                for t in tables}


class StoreSchemaUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'legacy.db'
        self.fresh = Path(self.tmp.name) / 'fresh.db'
        with closing(sqlite3.connect(self.db)) as c:
            c.executescript(FIXTURE.read_text(encoding='utf-8'))
        self.patch = patch.object(store, 'DB_PATH', self.db)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(gc.collect)
        self.backfill = patch.object(store, '_windows_backfilled', set())
        self.backfill.start()
        self.addCleanup(self.backfill.stop)

    def test_startup_adds_kind_and_preserves_existing_room_rule(self):
        with closing(sqlite3.connect(self.db)) as c:
            self.assertNotIn('kind', {r[1] for r in c.execute('PRAGMA table_info(check_rules)')})
            c.execute("INSERT INTO check_rules(rule_id,code,source_series_id,category,text,conditions_json,scope,source_json) "
                      "VALUES ('old','u','s','设备/管井','旧口径','{}','series','{}')")
            c.commit()
        store.init()
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT kind,text FROM check_rules WHERE rule_id='old'").fetchone(),
                             ('room', '旧口径'))

    def test_upgraded_store_saves_room_and_door_without_proposal_endpoint(self):
        store.init()
        with closing(store._conn()) as c, c:
            for kind in ('room', 'door'):
                # 直接走 /confirm 共用的真实入库函数，不调用 ensure_schema 掩盖启动遗漏。
                check_rules._insert_rule_in_conn(c, 'u', {
                    'rule_id': kind, 'kind': kind, 'project_id': None, 'source_series_id': 's',
                    'category': '设备/管井' if kind == 'room' else '室外', 'text': '测试口径',
                    'conditions': {}, 'scope': 'series', 'source': {}, 'created_at': 1, 'updated_at': 1,
                })
        store.init()
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute('SELECT rule_id,kind FROM check_rules ORDER BY rule_id').fetchall(),
                             [('door', 'door'), ('room', 'room')])

    def test_all_historical_tables_match_fresh_startup_after_upgrade(self):
        # 与应用启动入口相同，覆盖存储、账号、后台、图纸、个人库的全部建表。
        def startup():
            for mod in (store, auth, admin, drawing_api, personal_api):
                mod.init()

        before = _columns(self.db)
        self.assertEqual(len(before), 25)
        self.assertNotIn('proposal_dismissals', before)
        self.assertNotIn('drawing_comment_changes', before)
        startup()
        upgraded = _columns(self.db)
        self.assertEqual(set(upgraded) - set(before), {'proposal_dismissals', 'drawing_comment_changes', 'admin_audit', 'personal_doc_shares'})
        self.assertEqual(
            {(table, col): spec for table in before
             for col, spec in upgraded[table].items() if col not in before[table]},
            {
                ('check_rules', 'kind'): ('TEXT', 1, "'room'", 0),
                ('drawing_item_feedback', 'proposal_dismissed'): ('INTEGER', 0, '0', 0),
                ('drawing_item_feedback', 'proposal_json'): ('TEXT', 0, None, 0),
                ('turns', 'deleted'): ('INTEGER', 0, '0', 0),
                ('users', 'appearance_json'): ('TEXT', 0, None, 0),
                ('invites', 'appearance_json'): ('TEXT', 0, None, 0),
                ('admin_users', 'role'): ('TEXT', 1, "'admin'", 0),
                ('admin_users', 'must_change_password'): ('INTEGER', 1, '0', 0),
                ('admin_users', 'owner_reset_at'): ('REAL', 0, None, 0),
                ('sessions', 'custom_title'): ('TEXT', 0, None, 0),
                ('projects', 'is_demo'): ('INTEGER', 0, '0', 0),
                ('turns', 'is_demo'): ('INTEGER', 0, '0', 0),
                ('users', 'demo_seeded'): ('INTEGER', 0, '0', 0),
                ('drawing_tasks', 'is_demo'): ('INTEGER', 0, '0', 0),
            },
        )
        # 补列不改变任何已有列的类型、默认值、非空或主键约束。
        for table, cols in before.items():
            for col, spec in cols.items():
                self.assertEqual(upgraded[table][col], spec, (table, col))
        with patch.object(store, 'DB_PATH', self.fresh):
            startup()
        fresh = _columns(self.fresh)
        self.assertEqual(len(fresh), 29)
        self.assertEqual(upgraded, fresh)
        startup()
        self.assertEqual(_columns(self.db), upgraded)


if __name__ == '__main__':
    unittest.main()
