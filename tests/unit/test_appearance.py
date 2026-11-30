# -*- coding: utf-8 -*-
"""外观账号隔离、服务端校验、本地模式与旧库升级；不调用模型。"""
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from tests.unit.test_accounts import fresh_db
from agent import auth, appearance, store
from agent.app import app


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        fresh_db(self)
        self.user = auth.create_user('appearance_user', 'password-123', secq='问题', secq_answer='答案')
        self.client = TestClient(app)
        self.client.post('/api/auth/login', json={'username': 'appearance_user', 'password': 'password-123'})

    def test_default(self):
        self.assertEqual(self.client.get('/api/me').json()['appearance'], appearance.DEFAULT)

    def test_all_values_save_and_read_without_quota_or_events(self):
        before = self.client.get('/api/me').json()['used_today']
        with store._conn() as c:
            events = c.execute('SELECT count(*) FROM project_events').fetchone()[0]
        for palette in ('xuanzhi', 'qingzhuan', 'tonglv', 'zitan'):
            for mode in ('light', 'dark', 'system'):
                value = dict(palette=palette, mode=mode)
                r = self.client.put('/api/me/appearance', json=value)
                self.assertEqual((r.status_code, r.json()), (200, value))
                self.assertEqual(self.client.get('/api/me').json()['appearance'], value)
        self.assertEqual(self.client.get('/api/me').json()['used_today'], before)
        with store._conn() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM project_events').fetchone()[0], events)

    def test_invalid_and_missing_values(self):
        for body in ({}, {'palette': 'zitan'}, {'mode': 'dark'}, {'palette': 'other', 'mode': 'dark'}, {'palette': 'xuanzhi', 'mode': 'auto'}, {'palette': [], 'mode': 'light'}, {'palette': None, 'mode': 'light'}):
            r = self.client.put('/api/me/appearance', json=body)
            self.assertEqual((r.status_code, r.json()['code']), (422, 'invalid_appearance'))
        self.assertEqual(self.client.get('/api/me').json()['appearance'], appearance.DEFAULT)

    def test_account_isolation_and_relogin(self):
        self.client.put('/api/me/appearance', json={'palette': 'zitan', 'mode': 'dark'})
        other = auth.create_user('appearance_other', 'password-123')
        self.assertEqual(appearance.get(other['code']), appearance.DEFAULT)
        self.client.post('/api/logout')
        self.client.post('/api/auth/login', json={'username': 'appearance_user', 'password': 'password-123'})
        self.assertEqual(self.client.get('/api/me').json()['appearance'], {'palette': 'zitan', 'mode': 'dark'})

    def test_local_user(self):
        with patch('agent.mode.is_local', return_value=True):
            auth.init()
            client = TestClient(app, client=('127.0.0.1', 50000))
            self.assertEqual(client.get('/api/me').json()['appearance'], appearance.DEFAULT)
            value = {'palette': 'tonglv', 'mode': 'system'}
            self.assertEqual(client.put('/api/me/appearance', json=value).json(), value)
            self.assertEqual(client.get('/api/me').json()['appearance'], value)

    def test_unauthenticated(self):
        self.assertEqual(TestClient(app).put('/api/me/appearance', json=appearance.DEFAULT).status_code, 401)
