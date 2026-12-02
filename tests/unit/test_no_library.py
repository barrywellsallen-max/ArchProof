"""无规范库的应用入口、脚本严格性及个人库例外；网络与模型均用替身。"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from agent import auth, local_api, personal_api, store, tools
from agent.app import app
from retrieval import config, library
from retrieval.qa import pipeline


class TestMissingImport(unittest.TestCase):
    def test_windows_generation_command(self):
        cmd = config.library_build_command('win32', docker=False)
        self.assertEqual(cmd, '.venv\\Scripts\\python -m retrieval.regbuild --pdf "<你的规范PDF文件夹>" --out data/regulations')
        self.assertNotIn('D:\\规范PDF', cmd)

    def test_macos_and_linux_generation_command(self):
        for platform in ('darwin', 'linux'):
            with self.subTest(platform=platform):
                self.assertEqual(config.library_build_command(platform, docker=False),
                                 '.venv/bin/python -m retrieval.regbuild --pdf "<你的规范PDF文件夹>" --out data/regulations')

    def test_docker_has_no_host_generation_command(self):
        self.assertEqual(config.library_build_command('linux', docker=True), '')

    def run_import(self, entry, mode='local', explicit=False):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if k not in ('REGULATION_DIR', 'RETRIEVAL_DATA')}
            env.update(APP_MODE=mode, AGENT_DB=str(Path(tmp) / 'app.db'), PYTHONUTF8='1')
            if explicit:
                env['REGULATION_DIR'] = str(Path(tmp) / 'wrong')
            code = """
from pathlib import Path
from unittest.mock import patch
original = Path.is_file
with patch.object(Path, 'is_file', lambda p: False if p.name == '规范清单.json' else original(p)):
    %s
""" % entry
            return subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, encoding='utf-8', timeout=40)

    def test_local_app_import(self):
        r = self.run_import("import agent.app; assert agent.app.config.LIBRARY_MISSING; from fastapi.testclient import TestClient; c=TestClient(agent.app.app, client=('127.0.0.1', 1)); assert c.get('/figures/anything.png').status_code == 404")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_online_app_stays_strict(self):
        r = self.run_import('import agent.app', 'online')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('未找到规范库', r.stderr)

    def test_local_script_stays_strict(self):
        r = self.run_import('import retrieval.config')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('未找到规范库', r.stderr)

    def test_explicit_local_path_stays_strict(self):
        r = self.run_import('import agent.app', explicit=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('REGULATION_DIR=', r.stderr)

    def test_pdf_generation_command_reaches_validation_without_library(self):
        r = self.run_import("import runpy, sys; sys.argv=['regbuild', '--pdf', '不存在的PDF目录']; runpy.run_module('retrieval.regbuild', run_name='__main__')")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('PDF 路径不存在', r.stderr)
        self.assertNotIn('未找到规范库', r.stderr)


class TestNoLibrary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for p in (
            mock.patch.dict(os.environ, {'APP_MODE': 'local', 'DRAWING_PLAN_AI': '0', 'DRAWING_EXPLAIN_AI': '0'}),
            mock.patch.object(config, 'LIBRARY_MISSING', True),
            mock.patch.object(store, 'DB_PATH', Path(tmp.name) / 'app.db'),
            mock.patch.object(library, '_lib', None),
            mock.patch.object(local_api, 'keys_missing', return_value=False),
        ):
            p.start()
            self.addCleanup(p.stop)
        store.init()
        auth.init()
        self.client = TestClient(app, client=('127.0.0.1', 1234))
        self.addCleanup(self.client.close)

    def test_health_and_standards(self):
        health = self.client.get('/api/health').json()
        self.assertEqual(health['regulations']['source'], '未生成')
        self.assertEqual(health['library_build_command'], config.LIBRARY_BUILD_COMMAND)
        self.assertEqual(self.client.get('/api/standards').json(), {'count': 0, 'standards': []})

    def test_standards_openapi_description_retained(self):
        self.assertIn('已收录规范清单', self.client.get('/openapi.json').json()['paths']['/api/standards']['get']['description'])

    def test_drawing_without_ai_does_not_require_retrieval_key(self):
        with mock.patch.object(local_api, 'keys_missing', return_value=True):
            self.assertFalse(self.client.get('/api/health').json()['drawing_keys_missing'])
            r = self.client.post('/api/drawing/check')
            self.assertEqual((r.status_code, r.json()['code']), (422, 'no_file'))

    def test_chat_and_stream_no_side_effects_even_without_key(self):
        with mock.patch.object(local_api, 'keys_missing', return_value=True), mock.patch.object(auth, 'consume') as quota, mock.patch.object(store, 'add_turn') as write, mock.patch('agent.core.chat') as model:
            for path in ('/api/chat', '/api/chat/stream'):
                r = self.client.post(path, json={'message': '测试'})
                self.assertEqual((r.status_code, r.json()['code']), (409, 'library_missing'))
                self.assertEqual(r.json()['detail'], config.LIBRARY_MISSING_MESSAGE)
            quota.assert_not_called()
            write.assert_not_called()
            model.assert_not_called()

    def test_clause_readable(self):
        r = self.client.get('/api/clause', params={'standard': '测试', 'clause_id': '1.1.1'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('还没有规范库', r.json()['answer'])

    def test_tools_return_code_notice(self):
        for name, args in [('regulation_qa', {'question': '测试'}), ('get_clause', {'standard': '测试', 'clause_id': '1.1.1'}), ('search_clauses', {'query': '测试'})]:
            r = tools.execute(name, args)
            self.assertTrue(tools.is_terminal(name, r))
            self.assertIn('规范库未生成', r['message'])

    def test_personal_scope_all_can_answer_without_official_index(self):
        from tests.unit.test_personal_library_qa import build_doc, mixed_judge
        from tests.unit.personal_fixtures import builder as B, official_scenario as S
        from retrieval import clients
        from retrieval.personal.search import Scope
        from retrieval.qa import router, llm
        with mock.patch.object(config, 'EMBED_MODEL', 'text-embedding-v4'):
            doc, work = build_doc()
            scope = Scope('U001', [(doc, work)], 'all')
            with mock.patch.object(clients, 'embed', B.fake_embed), mock.patch.object(clients, 'rerank', S.fake_rerank), mock.patch.object(router, 'route', return_value=({'route': 'DIRECT_RETRIEVAL', 'normalized_query': '楼梯宽度', 'sub_queries': [], 'routing_reason': ''}, {'ms': 0, 'tokens': 0})), mock.patch.object(llm, 'chat', mixed_judge([])), mock.patch.object(pipeline, 'get_retriever', side_effect=AssertionError('不得读取官方索引')):
                result = pipeline.regulation_qa('楼梯宽度', personal=scope)
            self.assertEqual(result['status'], 'ok', result['error'])
            self.assertTrue(result['citations'], result)

    def test_personal_exception_at_http_gate(self):
        with mock.patch.object(personal_api, 'scope_for', return_value=mock.Mock(active=True)), mock.patch('agent.core.chat', return_value={'answer': '个人库替身'}) as chat:
            for path in ('/api/chat', '/api/chat/stream'):
                self.assertEqual(self.client.post(path, json={'message': '测试', 'scope': 'all'}).status_code, 200)
            self.assertEqual(chat.call_count, 2)

    def test_drawing_decisions_unchanged_when_attaching_text(self):
        from drawing.rules import attach_clauses
        result = {'rules': [{'id': 'R1', 'status': '需核对', 'items': [{'status': '需核对', 'finding': '测试', 'location': {'x': 1, 'y': 2}, 'clause': {'standard_code': 'TEST', 'clause_id': '1.1.1'}}]}], 'issues': []}
        original = copy.deepcopy(result)
        attach_clauses(result)
        self.assertEqual(result['rules'][0]['items'][0]['clause']['text'], '条文原文暂不可用')
        result['rules'][0]['items'][0]['clause'] = original['rules'][0]['items'][0]['clause']
        self.assertEqual(result, original)

    def test_warmup_and_monitor_skipped(self):
        with mock.patch('agent.app.tools_warm', side_effect=AssertionError()), mock.patch('agent.app.reg_watch.start_scheduler') as watch, mock.patch('agent.app.drawing_api.start_cleaner'), mock.patch('agent.app.personal_api.resume'):
            with TestClient(app, client=('127.0.0.1', 1234)) as c:
                self.assertEqual(c.get('/api/health').status_code, 200)
            watch.assert_not_called()

    def test_existing_library_missing_index_stays_error(self):
        from retrieval.retriever import Retriever
        with mock.patch.object(config, 'LIBRARY_MISSING', False), mock.patch.object(config, 'VECTORS_NPY', Path(tempfile.gettempdir()) / 'missing-no-library-test.npy'):
            with self.assertRaises(FileNotFoundError):
                Retriever()

    def test_existing_library_corrupt_index_stays_error(self):
        from retrieval.retriever import Retriever
        with tempfile.TemporaryDirectory() as tmp:
            vector, meta = Path(tmp) / 'v.npy', Path(tmp) / 'v.json'
            vector.write_bytes(b'broken')
            meta.write_text(json.dumps({'model': config.EMBED_MODEL, 'count': 0}))
            with mock.patch('retrieval.kb.load_chunks', return_value={'parents': {}, 'children': []}), mock.patch.object(config, 'VECTORS_NPY', vector), mock.patch.object(config, 'VECTORS_META', meta):
                with self.assertRaises(ValueError):
                    Retriever()

    def test_existing_library_model_mismatch_stays_error(self):
        from retrieval.retriever import Retriever
        with tempfile.TemporaryDirectory() as tmp:
            vector, meta = Path(tmp) / 'v.npy', Path(tmp) / 'v.json'
            vector.write_bytes(b'broken')
            meta.write_text(json.dumps({'model': 'wrong-model', 'count': 0}))
            with mock.patch('retrieval.kb.load_chunks', return_value={'parents': {}, 'children': []}), mock.patch.object(config, 'VECTORS_NPY', vector), mock.patch.object(config, 'VECTORS_META', meta):
                with self.assertRaises(RuntimeError):
                    Retriever()
