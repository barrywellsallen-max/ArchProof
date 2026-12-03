"""Docker 更新边界测试；Docker 与发布接口全部使用替身。"""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from deploy.updater import Updater, parse_digests, recreation_config, IMAGES, VERSION_LABEL, SOURCE_IMAGE_REJECTION


def notes():
    return '\n'.join(f'镜像 {n}：sha256:' + 'a' * 64 for n in IMAGES)


def info(service):
    return {'Id': service * 12, 'Name': '/' + service, 'Image': 'old-' + service,
            'Config': {'Image': 'old', 'Labels': {'com.docker.compose.project': 'ours', 'com.docker.compose.service': service}, 'Env': ['X=y'], 'Cmd': ['run'], 'Healthcheck': {'Test': ['CMD', 'true']}, 'ExposedPorts': {'80/tcp': {}}},
            'HostConfig': {'Binds': ['/host:/data'], 'RestartPolicy': {'Name': 'unless-stopped'}, 'PortBindings': {'80/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '18080'}]}},
            'NetworkSettings': {'Networks': {'ours': {'Aliases': [service], 'IPAddress': '1.2.3.4'}}}}


class TestDockerUpdater(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.client = MagicMock()
        self.up = Updater(self.client, Path(self.temp.name))

    def test_token_regenerated_after_restart(self):
        old = self.up.token
        new = Updater(self.client, Path(self.temp.name))
        self.assertNotEqual(new.token, old)
        self.assertEqual((Path(self.temp.name)/'updater_token').read_text(), new.token)

    def test_auth_missing_and_wrong_token(self):
        self.assertFalse(self.up.authorized(''))
        self.assertFalse(self.up.authorized('wrong'))
        self.assertTrue(self.up.authorized(self.up.token))

    def test_parse_valid_whitespace(self):
        self.assertEqual(len(parse_digests(' \n ' + notes().replace('\n', ' \n '))), 3)

    def test_parse_missing(self):
        with self.assertRaises(ValueError):
            parse_digests(notes().splitlines()[0])

    def test_parse_bad(self):
        with self.assertRaises(ValueError):
            parse_digests(notes().replace('sha256:', 'sha512:'))

    def test_parse_duplicate(self):
        with self.assertRaises(ValueError):
            parse_digests(notes() + '\n' + notes().splitlines()[0])

    def test_request_only_version(self):
        for body in ({'version': 'latest'}, {'version': '../evil'}, {'version': '1.2.3', 'digest': 'evil'}, {}, {'version': 3}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.up.start(body)

    def test_select_project(self):
        own = MagicMock(labels={'com.docker.compose.project': 'ours', 'com.docker.compose.service': 'updater'})
        self.client.containers.get.return_value = own
        self.client.containers.list.return_value = [MagicMock(labels={'com.docker.compose.project': 'ours'})]
        self.up.selected()
        self.assertEqual(self.client.containers.list.call_args_list[0].kwargs['filters']['label'], ['com.docker.compose.project=ours', 'com.docker.compose.service=app'])

    def test_reject_other_project(self):
        self.client.containers.get.return_value.labels = {'com.docker.compose.project': 'ours', 'com.docker.compose.service': 'updater'}
        self.client.containers.list.return_value = [MagicMock(labels={'com.docker.compose.project': 'other'})]
        with self.assertRaises(ValueError):
            self.up.selected()

    def test_config_preserved(self):
        old = info('app')
        before = copy.deepcopy(old)
        new = recreation_config(old, 'new')
        self.assertEqual(new['HostConfig'], old['HostConfig'])
        for key in ('Env', 'Cmd', 'Healthcheck', 'ExposedPorts'):
            self.assertEqual(new[key], old['Config'][key])
        self.assertNotIn('IPAddress', new['NetworkingConfig']['EndpointsConfig']['ours'])
        self.assertEqual(old, before)

    def test_image_default_command_changes_but_custom_command_stays(self):
        old = info('app')
        defaults = {'Cmd': ['run'], 'Entrypoint': None}
        updated = recreation_config(old, 'new', defaults, {'Cmd': ['broken']})
        self.assertEqual(updated['Cmd'], ['broken'])
        old['Config']['Cmd'] = ['custom']
        self.assertEqual(recreation_config(old, 'new', defaults, {'Cmd': ['broken']})['Cmd'], ['custom'])

    def setup_run(self):
        containers = {s: MagicMock(attrs=info(s)) for s in ('app', 'web')}
        self.client.images.get.return_value = MagicMock(labels={VERSION_LABEL: '0.1.0'})
        self.up.selected = MagicMock(return_value=containers)
        self.up.release = MagicMock(return_value=parse_digests(notes()))
        image = MagicMock(id='new', attrs={'RepoDigests': [f'{self.up.repo}/archproof-{s}@sha256:' + 'a' * 64 for s in ('app', 'web')]})
        self.client.images.pull.return_value = image
        return containers

    def test_digest_mismatch_leaves_containers(self):
        cs = self.setup_run()
        self.client.images.pull.return_value.attrs['RepoDigests'] = []
        self.up.run('0.1.1')
        self.assertEqual(self.up.state['status'], 'failed')
        cs['app'].stop.assert_not_called()
        self.client.api.create_container_from_config.assert_not_called()

    def test_release_failure_leaves_containers(self):
        cs = self.setup_run()
        self.up.release.side_effect = ValueError('缺摘要')
        self.up.run('0.1.1')
        cs['app'].stop.assert_not_called()

    def assert_version_refused_without_mutation(self, target, labels=None, message='只能更新到比当前更新的正式版本'):
        cs = self.setup_run()
        if labels is not None:
            self.client.images.get.return_value.labels = labels
        self.up.run(target)
        self.assertEqual(self.up.state['status'], 'failed')
        self.assertIn(message, self.up.state['error'])
        self.up.release.assert_not_called()
        self.client.images.pull.assert_not_called()
        self.client.images.get.assert_called_once_with('old-app')
        self.client.api.create_container_from_config.assert_not_called()
        for container in cs.values():
            container.exec_run.assert_not_called()
            container.stop.assert_not_called()
            container.rename.assert_not_called()
        return cs

    def test_downgrade_refused_before_pull(self):
        self.assert_version_refused_without_mutation('0.0.9')

    def test_same_version_refused_before_pull(self):
        self.assert_version_refused_without_mutation('0.1.0')

    def test_invalid_image_version_label_refused_before_pull(self):
        for value in ('', 'unknown', '01.0.0', '1.0.0-01', None, 1):
            with self.subTest(label=value):
                self.client.reset_mock()
                self.assert_version_refused_without_mutation('0.1.1', {VERSION_LABEL: value})

    def test_missing_image_version_label_refused_before_pull(self):
        self.assert_version_refused_without_mutation('0.1.1', {}, SOURCE_IMAGE_REJECTION)

    def test_container_file_and_container_label_cannot_spoof_image_version(self):
        cs = self.setup_run()
        self.client.images.get.return_value.labels = {VERSION_LABEL: '0.2.0'}
        cs['app'].exec_run.return_value = MagicMock(exit_code=0, output=b'0.0.0\n')
        cs['app'].labels = {VERSION_LABEL: '0.0.0'}
        cs['app'].attrs['Config']['Labels'][VERSION_LABEL] = '0.0.0'
        self.up.run('0.1.1')
        self.assertEqual(self.up.state['status'], 'failed')
        self.assertIn('只能更新到比当前更新的正式版本', self.up.state['error'])
        cs['app'].exec_run.assert_not_called()
        cs['app'].stop.assert_not_called()
        cs['web'].stop.assert_not_called()
        self.up.release.assert_not_called()
        self.client.images.pull.assert_not_called()
        self.client.images.get.assert_called_once_with('old-app')

    def test_failed_result_acknowledged_persistently_on_next_check(self):
        self.up.set_state('failed', target_version='0.1.1', error='失败')
        (self.up.root / 'last_result.json').write_text('{"ok":false}', encoding='utf-8')
        self.assertFalse(self.up.snapshot()['last_result']['ok'])
        self.up.acknowledge_result()
        restarted = Updater(self.client, self.up.root)
        self.assertIsNone(restarted.snapshot()['last_result'])
        self.assertEqual(json.loads((self.up.root / 'docker_status.json').read_text())['status'], 'idle')

    def test_check_during_active_job_does_not_acknowledge_result(self):
        self.up.set_state('restarting', target_version='0.1.1')
        self.up.acknowledge_result()
        self.assertEqual(self.up.snapshot()['status'], 'restarting')

    def test_unhealthy_rolls_back(self):
        cs = self.setup_run()
        self.up.wait_healthy = MagicMock(side_effect=ValueError('不健康'))
        self.up.run('0.1.1')
        cs['app'].start.assert_called_once()
        cs['web'].stop.assert_not_called()
        self.assertIn('已恢复为 0.1.0', self.up.state['error'])
        self.client.images.get.assert_any_call('old-app')

    def test_publisher_version_mismatch(self):
        try:
            from scripts.publish_images import publish
        except ImportError:
            self.skipTest("公开副本不含发版脚本")
        src = Path(self.temp.name)
        (src / 'agent').mkdir()
        (src / 'agent/version.py').write_text('VERSION="1.0.0"', encoding='utf-8')
        with patch('scripts.publish_images.subprocess.run') as run, self.assertRaises(ValueError):
            publish(src, '2.0.0')
        run.assert_not_called()

    def test_publisher_labels_all_three_images(self):
        try:
            from scripts import publish_images as publisher
        except ImportError:
            self.skipTest('公开副本不含发版脚本')
        src = Path(self.temp.name)
        (src / 'agent').mkdir()
        (src / 'deploy').mkdir()
        (src / 'agent/version.py').write_text('VERSION="1.0.0"', encoding='utf-8')
        (src / 'deploy/Dockerfile.app').write_bytes((publisher.ROOT / 'public/overlay/deploy/Dockerfile.app').read_bytes())
        with patch.object(publisher.subprocess, 'run') as run:
            publisher.publish(src, '1.0.0', no_push=True)
        builds = [c.args[0] for c in run.call_args_list if c.args[0][0] == 'docker']
        self.assertEqual(len(builds), 3)
        for command, name in zip(builds, ('app', 'web', 'updater')):
            self.assertEqual(command[command.index('--label') + 1], 'org.opencontainers.image.version=1.0.0')
            self.assertIn(f'deploy/Dockerfile.{name}', command)


class TestDockerAppBridge(unittest.TestCase):
    def test_runtime_combinations(self):
        from agent import update_api as u
        for mode, runtime, expected in [('local','release',True), ('local','docker',True), ('local','source',False), ('online','docker',False)]:
            with self.subTest(mode=mode,runtime=runtime), patch.object(u, '_docker_reachable', return_value=True) as probe:
                data = u._build_check_payload({'tag_name':'v0.1.1'}, runtime, mode)
                self.assertEqual(data['can_auto_update'], expected)
                self.assertEqual(probe.call_count, int(mode=='local' and runtime=='docker'))

    def test_docker_disabled_no_probe(self):
        from agent import update_api as u
        with patch.object(u, '_docker_updater_enabled', return_value=False), patch.object(u, '_docker_request') as request:
            self.assertFalse(u._docker_reachable())
            request.assert_not_called()

    def test_status_reads_disk_without_network(self):
        from agent import update_api as u
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'AGENT_DB':tmp+'/agent.db'}), patch.object(u.mode,'is_local',return_value=True), patch.object(u,'_docker_updater_enabled',return_value=True), patch.object(u,'_docker_request') as request:
            u.update_status()
            request.assert_not_called()

    def test_completed_target_running_shows_idle_without_network(self):
        from agent import update_api as u
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'AGENT_DB':tmp+'/agent.db'}), patch.object(u.mode,'is_local',return_value=True), patch.object(u,'_docker_updater_enabled',return_value=True), patch.object(u,'_docker_request') as request:
            root = Path(tmp) / '_update'
            root.mkdir()
            (root/'docker_status.json').write_text(json.dumps({'status':'completed','phase':'completed','target_version':u.app_version.VERSION}), encoding='utf-8')
            (root/'last_result.json').write_text('{"ok":true}', encoding='utf-8')
            for _ in range(2):
                result = u.update_status()
                self.assertEqual(result['status'], 'idle')
                self.assertIsNone(result['last_result'])
                self.assertEqual(result['target_version'], '')
            request.assert_not_called()

    def test_failed_result_stays_until_check(self):
        from agent import update_api as u
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'AGENT_DB':tmp+'/agent.db'}), patch.object(u.mode,'is_local',return_value=True), patch.object(u,'_docker_updater_enabled',return_value=True), patch.object(u,'_docker_request') as request:
            root = Path(tmp) / '_update'
            root.mkdir()
            (root/'docker_status.json').write_text(json.dumps({'status':'failed','phase':'failed','target_version':'0.1.1','error':'失败'}), encoding='utf-8')
            (root/'last_result.json').write_text('{"ok":false}', encoding='utf-8')
            self.assertEqual(u.update_status()['status'], 'failed')
            self.assertFalse(u.update_status()['last_result']['ok'])
            request.assert_not_called()

    def test_explicit_check_acknowledges_result_even_if_release_check_fails(self):
        from agent import update_api as u
        with patch.object(u.mode,'app_mode',return_value='local'), patch.object(u.app_version,'runtime_kind',return_value='docker'), patch.object(u,'_docker_updater_enabled',return_value=True), patch.object(u,'_http_get_release',side_effect=ValueError('offline')), patch.object(u,'_docker_request',return_value={'ok':True}) as request:
            self.assertFalse(u.check_for_updates()['ok'])
            request.assert_called_once_with('/health?ack_result=1')
