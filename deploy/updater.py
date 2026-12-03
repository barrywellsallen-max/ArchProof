"""本地 Docker 更新服务；令牌鉴权，仅替换自身 Compose 项目的 app/web。"""
import copy
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.parse import quote

try:
    # 更新镜像仅复制版本模块，不导入主程序及其依赖。
    from version import compare_versions
except ImportError:
    from agent.version import compare_versions

IMAGES = ('archproof-app', 'archproof-web', 'archproof-updater')
VERSION_RE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$')
MANUAL = '请手动执行 docker compose -f docker-compose.local.yml pull && docker compose -f docker-compose.local.yml up -d；可用 ARCHPROOF_IMAGE_REPO 更换镜像源。'


class VersionUpdateRejected(ValueError):
    """目标不是严格更新的版本，或无法确定当前版本；禁止任何镜像与容器变更。"""


VERSION_REJECTION = '只能更新到比当前更新的正式版本；无法确认当前版本时也不能更新'
SOURCE_IMAGE_REJECTION = '从源码构建的镜像不支持一键更新，请按页面上的手动命令更新'
VERSION_LABEL = 'org.opencontainers.image.version'


def parse_digests(body):
    """三行全部严格匹配，重复或残缺都拒绝；允许行首尾空白。"""
    result = {}
    for raw in str(body).splitlines():
        line = raw.strip()
        if not any(name in line for name in IMAGES):
            continue
        match = re.fullmatch(r'镜像\s+(archproof-(?:app|web|updater))\s*[：:]\s*(sha256:[0-9a-f]{64})', line)
        if not match or match[1] in result:
            raise ValueError('发布说明镜像摘要格式错误或重复')
        result[match[1]] = match[2]
    if set(result) != set(IMAGES):
        raise ValueError('发布说明缺少三行镜像摘要')
    return result


def atomic_json(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


def recreation_config(inspect, image, old_defaults=None, new_defaults=None):
    """沿用容器配置与宿主机配置；网络保留别名与显式 IPAM 配置，动态 IP 重新分配。"""
    config = copy.deepcopy(inspect['Config'])
    config['Image'] = image
    # 继承自镜像的默认启动命令随版本升级；显式覆盖的命令保留。
    if old_defaults is not None and new_defaults is not None:
        for key in ('Cmd', 'Entrypoint'):
            if config.get(key) == old_defaults.get(key):
                config[key] = copy.deepcopy(new_defaults.get(key))
    config['Labels']['com.docker.compose.image'] = image
    config['HostConfig'] = copy.deepcopy(inspect['HostConfig'])
    config['NetworkingConfig'] = {'EndpointsConfig': {
        name: {'Aliases': [a for a in net.get('Aliases') or [] if a != inspect['Id'][:12]],
               **({'DriverOpts': net['DriverOpts']} if net.get('DriverOpts') else {}),
               **({'IPAMConfig': net['IPAMConfig']} if net.get('IPAMConfig') else {})}
        for name, net in inspect['NetworkSettings']['Networks'].items()
    }}
    return config


class Updater:
    def __init__(self, client, root=Path('/data/_update')):
        self.client = client
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_urlsafe(48)
        token_path = root / 'updater_token'
        # app 挂载整个更新目录为只读；令牌保持 updater 可写，兼容 Windows bind 的只读属性。
        if token_path.exists():
            token_path.chmod(0o600)
        token_path.write_text(self.token, encoding='utf-8')
        token_path.chmod(0o640)
        self.lock = threading.Lock()
        self.state = {'status': 'idle', 'phase': 'idle', 'target_version': '', 'message': '', 'error': ''}
        self.repo = os.environ.get('ARCHPROOF_IMAGE_REPO', 'ghcr.io/barrywellsallen-max').rstrip('/')

    def authorized(self, token):
        try:
            return bool(token) and hmac.compare_digest(token, self.token)
        except TypeError:
            return False

    def selected(self):
        own = self.client.containers.get(os.environ.get('HOSTNAME', ''))
        project = own.labels.get('com.docker.compose.project')
        if not project or own.labels.get('com.docker.compose.service') != 'updater':
            raise ValueError('无法确定 updater 所属 Compose 项目')
        result = {}
        for service in ('app', 'web'):
            matches = self.client.containers.list(all=True, filters={'label': [
                f'com.docker.compose.project={project}', f'com.docker.compose.service={service}']})
            # 回退容器不应误选，异常中断后需要人工检查。
            if len(matches) != 1 or matches[0].labels.get('com.docker.compose.project') != project:
                raise ValueError('项目容器不唯一，拒绝更新')
            result[service] = matches[0]
        return result

    def set_state(self, phase, **extra):
        with self.lock:
            self.state.update(status=phase, phase=phase, **extra)
            atomic_json(self.root / 'docker_status.json', self.state)

    def snapshot(self):
        with self.lock:
            data = dict(self.state)
        path = self.root / 'last_result.json'
        data['last_result'] = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        return data

    def acknowledge_result(self):
        """只在用户主动检查时确认历史结果；app 挂载只读，由 updater 持久清除。"""
        with self.lock:
            if self.state['status'] in ('downloading', 'verifying', 'preparing', 'restarting'):
                return
            path = self.root / 'docker_status.json'
            persisted = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            if persisted.get('status') in ('failed', 'completed'):
                self.state = {'status': 'idle', 'phase': 'idle', 'target_version': '', 'message': '', 'error': ''}
                atomic_json(path, self.state)
                (self.root / 'last_result.json').unlink(missing_ok=True)

    def release(self, version):
        # 自己查询，不接受请求提供的仓库、摘要或地址。测试地址只来自部署环境。
        base = os.environ.get('ARCHPROOF_UPDATE_API_URL', 'https://api.github.com/repos/barrywellsallen-max/ArchProof/releases/latest')
        url = base if os.environ.get('ARCHPROOF_UPDATE_API_URL') else base.rsplit('/', 1)[0] + '/tags/' + quote('v' + version, safe='')
        with urlopen(Request(url, headers={'User-Agent': 'ArchProof-updater'}), timeout=10) as response:
            data = json.load(response)
        if data.get('tag_name', '').removeprefix('v') != version or data.get('draft') or (data.get('prerelease') and not os.environ.get('ARCHPROOF_UPDATE_API_URL')):
            raise ValueError('目标不是指定的正式发布版本')
        return parse_digests(data.get('body', ''))

    def start(self, body):
        if set(body) != {'version'} or not isinstance(body['version'], str) or not VERSION_RE.fullmatch(body['version']):
            raise ValueError('只接受更新到语义化版本号的请求')
        with self.lock:
            if self.state['status'] in ('downloading', 'verifying', 'preparing', 'restarting'):
                raise ValueError('正在更新，请稍候')
            self.state.update(status='downloading', phase='downloading', target_version=body['version'], error='', message='正在拉取镜像…')
            (self.root / 'last_result.json').unlink(missing_ok=True)
            atomic_json(self.root / 'docker_status.json', self.state)
        threading.Thread(target=self.run, args=(body['version'],), daemon=True).start()
        return self.snapshot()

    def wait_healthy(self, container, deadline):
        end = min(deadline, time.monotonic() + 180)
        while time.monotonic() < end:
            container.reload()
            state = container.attrs['State']
            if state.get('Health', {}).get('Status') == 'healthy':
                return
            if state.get('Status') in ('exited', 'dead') or state.get('Health', {}).get('Status') == 'unhealthy':
                break
            time.sleep(2)
        raise ValueError('新 app 健康检查未通过')

    def run(self, version):
        deadline = time.monotonic() + 900
        changed = []
        images = {}
        originals = {}
        old_version = '原版本'
        try:
            containers = self.selected()
            # 按正在运行的容器的不可变镜像 ID 读取标签；不执行容器内代码，不信任容器标签或文件。
            try:
                labels = self.client.images.get(containers['app'].attrs['Image']).labels or {}
            except Exception as exc:
                raise VersionUpdateRejected(VERSION_REJECTION) from exc
            if VERSION_LABEL not in labels:
                raise VersionUpdateRejected(SOURCE_IMAGE_REJECTION)
            old_version = labels[VERSION_LABEL]
            if compare_versions(old_version, version) != -1:
                raise VersionUpdateRejected(VERSION_REJECTION)
            digests = self.release(version)
            originals = {s: copy.deepcopy(c.attrs) for s, c in containers.items()}
            for service in ('app', 'web'):
                if time.monotonic() >= deadline:
                    raise TimeoutError('拉取超时')
                repo = f'{self.repo}/archproof-{service}'
                result_queue = queue.Queue()
                def pull(repo=repo, service=service):
                    try:
                        result_queue.put(self.client.images.pull(repo, tag=digests[f'archproof-{service}'], platform='linux/amd64'))
                    except Exception as exc:
                        result_queue.put(exc)
                threading.Thread(target=pull, daemon=True).start()
                try:
                    image = result_queue.get(timeout=max(0.1, deadline - time.monotonic() - 240))
                except queue.Empty:
                    raise TimeoutError('镜像拉取超时')
                if isinstance(image, Exception):
                    raise image
                image.reload()
                if f'{repo}@{digests[f"archproof-{service}"]}' not in image.attrs.get('RepoDigests', []):
                    raise ValueError('拉取后镜像摘要不一致')
                images[service] = image
            if time.monotonic() >= deadline - 240:
                raise TimeoutError('更新剩余时间不足，保留现有容器')
            self.set_state('verifying', message='镜像摘要已核验')
            for service in ('app', 'web'):
                self.client.images.get(originals[service]['Image']).tag(f'{self.repo}/archproof-{service}', 'previous')
            self.set_state('restarting', message='正在重建服务，完成后自动刷新…')
            for service in ('app', 'web'):
                old = containers[service]
                info = originals[service]
                name = info['Name'].lstrip('/')
                changed.append((service, old, name, None))
                old.stop(timeout=10)
                old.rename(name + '-update-previous')
                for network in info['NetworkSettings']['Networks']:
                    self.client.networks.get(network).disconnect(old)
                images[service].tag(f'{self.repo}/archproof-{service}', 'latest')
                config = recreation_config(info, images[service].id,
                                           self.client.images.get(info['Image']).attrs.get('Config', {}),
                                           images[service].attrs.get('Config', {}))
                created = self.client.api.create_container_from_config(config, name=name)
                new = self.client.containers.get(created['Id'])
                changed[-1] = (service, old, name, new)
                new.start()
                if service == 'app':
                    self.wait_healthy(new, deadline)
                else:
                    new.reload()
                    if not new.attrs['State']['Running']:
                        raise ValueError('新 web 未启动')
            atomic_json(self.root / 'last_result.json', {'ok': True, 'from_version': old_version, 'to_version': version, 'message': f'已更新到 {version}'})
            self.set_state('completed', message=f'已更新到 {version}')
            for _, old, _, _ in changed:
                try:
                    old.remove()
                except Exception:
                    pass
        except Exception as exc:
            recovered = True
            for service, old, name, new in reversed(changed):
                try:
                    if new is not None:
                        new.remove(force=True)
                    old.rename(name)
                    for network, endpoint in originals[service]['NetworkSettings']['Networks'].items():
                        self.client.networks.get(network).connect(old, aliases=endpoint.get('Aliases'),
                                                                 ipv4_address=endpoint.get('IPAddress') or None,
                                                                 ipv6_address=endpoint.get('GlobalIPv6Address') or None)
                    old.start()
                except Exception:
                    recovered = False
            for service in originals:
                try:
                    self.client.images.get(originals[service]['Image']).tag(f'{self.repo}/archproof-{service}', 'latest')
                except Exception:
                    recovered = False
            message = str(exc) if isinstance(exc, VersionUpdateRejected) else (f'更新失败，已恢复为 {old_version}' if changed and recovered else ('更新失败，现有容器未替换' if not changed else '更新失败，自动恢复未完成，请手动检查'))
            atomic_json(self.root / 'last_result.json', {'ok': False, 'from_version': old_version, 'to_version': version, 'message': message, 'detail': MANUAL})
            self.set_state('failed', error=message + '。' + MANUAL, message='')


def serve(updater):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, code, payload):
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            return updater.authorized(self.headers.get('X-ArchProof-Updater-Token', ''))

        def do_GET(self):
            if not self.authorized():
                return self.respond(403, {'detail': '令牌无效'})
            if self.path not in ('/status', '/health', '/health?ack_result=1'):
                return self.respond(404, {})
            if self.path == '/health?ack_result=1':
                updater.acknowledge_result()
            self.respond(200, updater.snapshot() if self.path == '/status' else {'ok': True})

        def do_POST(self):
            if not self.authorized():
                return self.respond(403, {'detail': '令牌无效'})
            if self.path != '/start':
                return self.respond(404, {})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 512:
                    raise ValueError('请求长度无效')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('请求必须是对象')
                self.respond(200, updater.start(body))
            except (ValueError, TypeError, KeyError):
                self.respond(400, {'detail': '无效版本请求或更新正在进行'})
    ThreadingHTTPServer(('0.0.0.0', 8090), Handler).serve_forever()


if __name__ == '__main__':
    import docker
    # Docker API 每次请求也有总时限，超过时先中止，替换前再次核对总预算。
    serve(Updater(docker.from_env(timeout=600)))
