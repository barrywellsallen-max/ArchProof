"""主管理员权限、迁移、注册与脚本边界：全部使用临时库。"""
import contextlib
import io
import os
import subprocess
import threading
import unittest
from pathlib import Path
from unittest import mock
from fastapi.testclient import TestClient
from tests.unit.test_admin import fresh_db, PASSWORD
from agent import admin, auth, store
from agent.app import app
from scripts import admin as cli

ROOT = Path(__file__).resolve().parents[2]


class OwnerTests(unittest.TestCase):
    def setUp(self):
        fresh_db(self)

    def owner(self):
        admin.create_admin('owner', PASSWORD)
        return self.client('owner', PASSWORD)

    def client(self, name, pw):
        c = TestClient(app)
        self.assertEqual(c.post('/api/admin/login', json={'username': name, 'password': pw}).status_code, 200)
        return c

    def snapshot(self):
        with store._conn() as c:
            return ([tuple(r) for r in c.execute('SELECT * FROM admin_users ORDER BY username')],
                    [tuple(r) for r in c.execute('SELECT * FROM admin_audit ORDER BY id')])

    def test_permission_matrix(self):
        owner = self.owner()
        temp = admin.manage_admin('owner', 'add', 'regular', PASSWORD)
        admin.update_account('regular', temp, new_password=PASSWORD)
        regular = self.client('regular', PASSWORD)
        temp = admin.manage_admin('owner', 'add', 'pending', PASSWORD)
        pending = self.client('pending', temp)
        temp = admin.manage_admin('owner', 'add', 'disabled', PASSWORD)
        disabled = self.client('disabled', temp)
        admin.manage_admin('owner', 'disable', 'disabled')
        auth.create_user('matrix_user', PASSWORD, secq='问题', secq_answer='答案')
        user = TestClient(app)
        user.post('/api/auth/login', json={'username':'matrix_user','password':PASSWORD})
        endpoints = [('get','/me'),('get','/admins'),('post','/admins'),('post','/admins/disable'),
                     ('post','/admins/enable'),('post','/admins/reset-password'),('post','/admins/delete'),('get','/audit')]
        for label, client, expected, code in [('anonymous',TestClient(app),401,'unauthorized'),
                ('user',user,401,'unauthorized'),('regular',regular,403,'owner_only'),
                ('pending',pending,403,'must_change_password'),('disabled',disabled,401,'unauthorized'),('owner',owner,200,None)]:
            for method, path in endpoints:
                with self.subTest(role=label, path=path):
                    before = self.snapshot()
                    args = {'json': {'username':'absent','owner_password':PASSWORD}} if method=='post' else {}
                    response = getattr(client, method)('/api/admin'+path, **args)
                    if path == '/me' and label in ('regular','pending','owner'):
                        self.assertEqual(response.status_code,200)
                    elif label=='owner' and method=='post':
                        self.assertEqual(response.status_code,200 if path=='/admins' else 404)
                        if path=='/admins':
                            admin.manage_admin('owner','delete','absent',PASSWORD)
                    else:
                        self.assertEqual(response.status_code,expected)
                        if code:
                            self.assertEqual(response.json()['code'],code)
                    if label != 'owner':
                        self.assertEqual(before,self.snapshot())
        self.assertEqual(pending.get('/api/admin/future-endpoint').json()['code'],'must_change_password')

    def test_temp_password_and_revocation(self):
        owner = self.owner()
        r = owner.post('/api/admin/admins',json={'username':'中文/同事','owner_password':PASSWORD})
        self.assertEqual(r.status_code,200)
        temp = r.json()['temp_password']
        self.assertGreaterEqual(len(temp),12)
        client = self.client('中文/同事',temp)
        self.assertEqual(client.get('/api/admin/overview').status_code,403)
        self.assertEqual(client.post('/api/admin/account',json={'old_password':temp,'new_password':temp}).status_code,400)
        self.assertEqual(client.post('/api/admin/account',json={'old_password':temp,'new_username':'renamed'}).status_code,200)
        client = self.client('renamed',temp)
        self.assertEqual(client.get('/api/admin/overview').status_code,403)
        self.assertEqual(client.post('/api/admin/account',json={'old_password':temp,'new_password':PASSWORD}).status_code,200)
        client = self.client('renamed',PASSWORD)
        self.assertEqual(client.get('/api/admin/overview').status_code,200)
        for action in ('reset-password','disable','delete'):
            if action=='disable':
                admin.manage_admin('owner','enable','renamed')
            if action=='delete':
                admin.manage_admin('owner','enable','renamed')
            token = admin.login('renamed', temp if action=='disable' else PASSWORD)
            if action=='delete':
                admin.set_password('renamed',PASSWORD)
                token=admin.login('renamed',PASSWORD)
            r=owner.post('/api/admin/admins/'+action,json={'username':'renamed','owner_password':PASSWORD})
            self.assertEqual(r.status_code,200)
            if action=='reset-password': temp=r.json()['temp_password']
            stale=TestClient(app); stale.cookies.set(admin.COOKIE_NAME,token)
            self.assertEqual(stale.get('/api/admin/me').status_code,401)
        raw=str(admin.list_admins())+str(admin.audit_log())+owner.get('/api/admin/me').text
        self.assertNotIn(temp,raw)
        self.assertNotIn('pw_hash',raw)

    def test_owner_protection_errors_and_limiter(self):
        c=self.owner()
        for action in ('disable','enable','reset-password','delete'):
            r=c.post('/api/admin/admins/'+action,json={'username':'owner','owner_password':PASSWORD})
            self.assertEqual((r.status_code,r.json()['code']),(409,'cannot_modify_owner'))
        self.assertEqual(c.post('/api/admin/admins',json={'username':'owner','owner_password':PASSWORD}).json()['code'],'username_taken')
        self.assertEqual(c.post('/api/admin/admins',json={'username':'','owner_password':PASSWORD}).json()['code'],'invalid_account')
        before=self.snapshot()
        with mock.patch.dict(os.environ,{'LOGIN_MAX_FAILS':'2'}):
            for _ in range(2):
                self.assertEqual(c.post('/api/admin/admins',json={'username':'new','owner_password':'wrong'}).status_code,401)
            self.assertEqual(c.post('/api/admin/admins',json={'username':'new','owner_password':PASSWORD}).status_code,429)
        self.assertEqual(before,self.snapshot())

    def test_invalid_body_never_echoes_password_and_cannot_bypass_role_guard(self):
        owner=self.owner()
        temp=admin.manage_admin('owner','add','regular',PASSWORD)
        admin.update_account('regular',temp,new_password=PASSWORD)
        regular=self.client('regular',PASSWORD)
        for body in ({'username':'new','owner_password':[PASSWORD]}, [PASSWORD], None):
            for client,status,code in ((owner,400,'invalid_account'),(regular,403,'owner_only')):
                with self.subTest(body_type=type(body).__name__,status=status):
                    before=self.snapshot()
                    r=client.post('/api/admin/admins',json=body)
                    self.assertEqual((r.status_code,r.json()['code']),(status,code))
                    self.assertNotIn(PASSWORD,r.text)
                    self.assertEqual(before,self.snapshot())

    def legacy(self, count, disabled=0):
        with store._conn() as c:
            c.execute('DROP TABLE admin_users')
            c.execute('CREATE TABLE admin_users(username TEXT PRIMARY KEY,pw_hash TEXT NOT NULL,disabled INTEGER DEFAULT 0,created_at REAL,last_login_at REAL)')
            for i in range(count):
                c.execute('INSERT INTO admin_users VALUES (?,?,?,?,NULL)',('drill-admin' if i==0 else 'later',admin.hash_password(PASSWORD),disabled,i))

    def test_migrations(self):
        for count, disabled in ((0,0),(1,0),(1,1),(2,0)):
            with self.subTest(count=count,disabled=disabled):
                self.legacy(count,disabled)
                admin.init(); before=self.snapshot(); admin.init()
                self.assertEqual(before,self.snapshot())
                rows=admin.list_admins()
                self.assertEqual(sum(r['role']=='owner' for r in rows), int(count==1 and not disabled))
                if count==2:
                    self.assertEqual(rows[0]['username'],'drill-admin')
                    self.assertEqual(rows[0]['role'],'admin')
                if count and not disabled:
                    self.assertIsNotNone(admin.login('drill-admin',PASSWORD))

    def test_concurrent_registration(self):
        barrier=threading.Barrier(2); results=[]
        def run(name):
            barrier.wait()
            try: admin.create_admin(name,PASSWORD); results.append(True)
            except ValueError: results.append(False)
        ts=[threading.Thread(target=run,args=(str(i),)) for i in range(2)]
        for t in ts:t.start()
        for t in ts:t.join(20)
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual([r['role'] for r in admin.list_admins()],['owner'])

    def test_reset_between_password_check_and_write_cannot_restore_access(self):
        self.owner()
        verify = admin.verify_password
        def reset_after_check(password, stored):
            result = verify(password, stored)
            admin.set_password('owner', 'replacement-password')
            return result
        for action in ('login', 'account'):
            admin.set_password('owner', PASSWORD)
            with mock.patch.object(admin, 'verify_password', side_effect=reset_after_check):
                result = (admin.login('owner', PASSWORD) if action == 'login' else
                          admin.update_account('owner', PASSWORD, new_password='another-password'))
            self.assertIsNone(result)
            self.assertIsNotNone(admin.login('owner', 'replacement-password'))

    def test_role_is_read_every_request_and_recovery_notice(self):
        self.legacy(2); admin.init()
        c=self.client('later',PASSWORD)
        self.assertEqual(c.get('/api/admin/admins').status_code,403)
        with store._conn() as conn:
            conn.execute("UPDATE admin_users SET role='owner' WHERE username='later'")
        self.assertEqual(c.get('/api/admin/admins').status_code,200)
        admin.designate_owner('later',PASSWORD,recovery=True)
        self.assertEqual(c.get('/api/admin/me').status_code,401)
        c=self.client('later',PASSWORD)
        self.assertIsNotNone(c.get('/api/admin/me').json()['owner_reset_at'])
        with mock.patch('agent.admin.time.time',return_value=__import__('time').time()+8*86400):
            self.assertIsNone(admin.account_info('later')['owner_reset_at'])

    def run_cli(self,args,**kw):
        out=io.StringIO()
        with contextlib.redirect_stdout(out):
            rc=cli.main(args,tty_checker=lambda:True,**kw)
        self.assertNotIn(PASSWORD,out.getvalue())
        return rc,out.getvalue()

    def test_self_account_audit_records_each_change_without_secrets(self):
        self.owner()
        before = len(admin.audit_log())
        self.assertIsNone(admin.update_account('owner', 'wrong', new_username='renamed'))
        self.assertEqual(len(admin.audit_log()), before)
        admin.update_account('owner', PASSWORD, new_username='renamed', new_password='new-self-password')
        entries = admin.audit_log()[:2]
        self.assertEqual([(r['actor'], r['action'], r['target'], r['detail']) for r in entries],
                         [('owner', 'change_password', 'renamed', ''),
                          ('owner', 'rename_account', 'renamed', 'owner → renamed')])
        admin.update_account('renamed', 'new-self-password', new_username='renamed-again')
        self.assertEqual(admin.audit_log()[0]['action'], 'rename_account')
        admin.update_account('renamed-again', 'new-self-password', new_password='another-self-password')
        self.assertEqual(admin.audit_log()[0]['action'], 'change_password')
        for secret in (PASSWORD, 'new-self-password', 'another-self-password', 'scrypt$'):
            self.assertNotIn(secret, str(admin.audit_log()))

    def test_cli_list_and_operation_specific_messages(self):
        rc, out = self.run_cli(['create', 'owner'], password_reader=lambda:PASSWORD)
        self.assertEqual(rc, 0)
        self.assertIn('已创建主管理员 owner', out)
        self.assertIn('网站地址/admin', out)
        admin.manage_admin('owner', 'add', 'regular', PASSWORD)
        with store._conn() as c:
            c.execute('UPDATE admin_users SET created_at=?, last_login_at=NULL', (1700000000,))
        _, out = self.run_cli(['list'])
        from datetime import datetime
        expected = datetime.fromtimestamp(1700000000).strftime('%Y-%m-%d %H:%M')
        self.assertIn(f'owner\t主管理员\t可用\t{expected}\t—', out)
        self.assertIn(f'regular\t普通管理员\t可用\t{expected}\t—', out)
        for cmd, message in (('passwd', '已修改 regular 的密码，该账号已登录的浏览器都已退出'),
                             ('disable', '已停用 regular'), ('enable', '已恢复 regular')):
            prompts=[]
            rc, out = self.run_cli([cmd, 'regular'], password_reader=lambda:'regular-new-password',
                                  current_password_reader=lambda prompt:(prompts.append(prompt) or PASSWORD))
            self.assertEqual(rc, 0)
            self.assertIn(message, out)
            self.assertNotIn('网站地址/admin', out)
            self.assertEqual(prompts, ['主管理员当前密码（输入时不显示）：'])
        _, out = self.run_cli(['reset-owner'], input_reader=lambda _:'重设主管理员密码',
                              password_reader=lambda:PASSWORD)
        self.assertIn('已重设主管理员密码', out)
        self.assertIn('网站地址/admin', out)

    def test_cli_setup_messages_password_prompt_and_gbk_fallback(self):
        rc, out = self.run_cli(['setup'], input_reader=lambda _:'first', password_reader=lambda:PASSWORD)
        self.assertEqual(rc, 0)
        self.assertIn('已创建主管理员 first', out)
        self.legacy(2); admin.init()
        prompts=[]
        rc, out = self.run_cli(['setup'], input_reader=lambda _:'later',
                              current_password_reader=lambda prompt:(prompts.append(prompt) or PASSWORD))
        self.assertEqual(rc, 0)
        self.assertIn('已将 later 设为主管理员', out)
        self.assertIn('网站地址/admin', out)
        self.assertEqual(prompts, ['该账号当前密码（输入时不显示）：'])
        with mock.patch.object(cli.getpass, 'getpass', side_effect=[PASSWORD, PASSWORD]) as reader:
            self.assertEqual(cli.ask_password(), PASSWORD)
            self.assertEqual(reader.call_args_list[0].args[0], '新密码（至少 10 位，输入时不显示）：')
        with mock.patch('builtins.print', side_effect=[UnicodeEncodeError('gbk', '😀', 0, 1, '无法编码'), None]) as printer:
            cli.say('提示😀')
            self.assertEqual(printer.call_args_list[1].args[0], '提示?')

    def test_cli_setup_retries_and_existing_owner(self):
        reads=iter(['','x','y','z','valid'])
        calls=[]
        def pw():
            calls.append(1)
            if len(calls)<5:raise ValueError('密码太短')
            return PASSWORD
        self.assertEqual(self.run_cli(['setup'],input_reader=lambda _:next(reads),password_reader=pw)[0],0)
        rc,out=self.run_cli(['setup'])
        self.assertEqual(rc,2); self.assertNotIn('valid',out)
        self.assertEqual(self.run_cli(['create','second'])[0],2)

    def test_cli_legacy_setup_and_recovery(self):
        self.legacy(2);admin.init()
        self.assertEqual(self.run_cli(['setup'],input_reader=lambda _:'drill-admin',current_password_reader=lambda _:'wrong')[0],2)
        self.assertIsNone(admin.owner_account())
        self.assertEqual(self.run_cli(['reset-owner'],input_reader=lambda _:'no')[0],2)
        reads=iter(['重设主管理员密码','later'])
        self.assertEqual(self.run_cli(['reset-owner'],input_reader=lambda _:next(reads),password_reader=lambda:PASSWORD)[0],0)
        self.assertEqual(admin.owner_account()['username'],'later')
        self.assertEqual(self.run_cli(['disable','drill-admin'],current_password_reader=lambda _:'wrong')[0],2)
        self.assertEqual(self.run_cli(['disable','drill-admin'],current_password_reader=lambda _:PASSWORD)[0],0)
        self.assertEqual(self.run_cli(['enable','drill-admin'],current_password_reader=lambda _:PASSWORD)[0],0)

    def test_cli_no_tty_and_local_mode(self):
        self.assertEqual(cli.main(['setup'],tty_checker=lambda:False),2)
        self.assertEqual(admin.list_admins(),[])
        with mock.patch.dict(os.environ,{'APP_MODE':'local'}):
            self.assertEqual(cli.main(['setup']),0)
            self.assertEqual(TestClient(app,client=('127.0.0.1',50000)).get('/api/admin/admins').status_code,404)

    def test_cli_setup_five_failures_and_legacy_password_selection(self):
        attempts=[]
        def weak():
            attempts.append(1)
            raise ValueError('两次输入的密码不一致')
        self.assertEqual(self.run_cli(['setup'],input_reader=lambda _:'new',password_reader=weak)[0],2)
        self.assertEqual(len(attempts),5)
        self.assertEqual(admin.list_admins(),[])
        self.legacy(2); admin.init()
        self.assertEqual(self.run_cli(['setup'], input_reader=lambda _:'later',
                                     current_password_reader=lambda _:PASSWORD)[0],0)
        self.assertEqual(admin.owner_account()['username'],'later')

    def test_cli_disabled_selection_and_missing_owner_commands(self):
        self.legacy(1,1); admin.init()
        self.assertEqual(self.run_cli(['setup'],input_reader=lambda _:'drill-admin',
                                     current_password_reader=lambda _:PASSWORD)[0],2)
        for cmd in ('passwd','disable','enable'):
            self.assertEqual(self.run_cli([cmd,'drill-admin'])[0],2)

    def test_launcher_static_contract(self):
        bat=(ROOT/'创建管理员账号.bat').read_bytes()
        bat.decode('ascii'); self.assertEqual(len(bat.splitlines()),1)
        self.assertTrue((ROOT/'scripts/create_admin.ps1').read_bytes().startswith(b'\xef\xbb\xbf'))
        for name in ('create_admin.sh','scripts/create_admin.ps1'):
            text=(ROOT/name).read_text('utf-8-sig')
            self.assertNotIn('.env',text)
            self.assertNotIn('--password',text)
            self.assertIn('compose ps --status running -q app',text)
            self.assertIn('compose port web 80',text)
        bash=Path('C:/Program Files/Git/bin/bash.exe')
        if bash.exists():
            p=subprocess.run([str(bash),'-n','create_admin.sh'],cwd=ROOT,capture_output=True)
            self.assertEqual(p.returncode,0,p.stderr)
