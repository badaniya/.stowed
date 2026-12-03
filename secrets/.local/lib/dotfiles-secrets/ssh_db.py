"""Two-channel SSH DB transport with explicit private routes and strict host trust."""
import base64
import fcntl
import json
import os
import re
import select
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path


class ControlProcess(subprocess.Popen):
    _route_fds: list[int]
    _ssh_config: str


def validate_endpoint(endpoint):
    if not isinstance(endpoint, dict) or set(endpoint) != {'host', 'user', 'port', 'identity_file'}:
        raise ValueError('Invalid private SSH endpoint')
    for field in ['host', 'user']:
        if not isinstance(endpoint[field], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,252}', endpoint[field]):
            raise ValueError('Invalid private SSH destination')
    if type(endpoint['port']) is not int or not 1 <= endpoint['port'] <= 65535:
        raise ValueError('Invalid SSH port')
    key = endpoint['identity_file']
    if key is not None:
        path = Path(key).expanduser()
        info = path.stat()
        if not path.is_file() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('SSH identity requires owner-only permissions')


def validate_route(route):
    if not isinstance(route, dict) or set(route) != {'host', 'user', 'port', 'identity_file', 'known_hosts', 'sudo', 'jump'}:
        raise ValueError('Invalid private SSH route')
    validate_endpoint({k: route[k] for k in ['host', 'user', 'port', 'identity_file']})
    if type(route['sudo']) is not bool:
        raise ValueError('Explicit execution privilege is required')
    known = Path(route['known_hosts']).expanduser()
    info = known.stat()
    if not known.is_file() or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
        raise ValueError('Trusted host-key file is unavailable or unsafe')
    if route['jump'] is not None:
        validate_endpoint(route['jump'])


def validate_reference(target):
    if not isinstance(target, str) or not re.fullmatch(r'work/ssh/routes/[a-z0-9][a-z0-9_-]*', target):
        raise ValueError('SSH routes require an opaque encrypted reference')


def reference_exists(home, target):
    validate_reference(target)
    store = Path(os.environ.get('PASSWORD_STORE_DIR', Path(home) / '.password-store')).resolve()
    path = store / (target + '.gpg')
    return not path.is_symlink() and path.is_file() and store in path.resolve().parents


def normalize_routes(routes):
    routes = [routes] if isinstance(routes, dict) else routes
    if not isinstance(routes, list) or not 1 <= len(routes) <= 4:
        raise ValueError('Invalid ordered route set')
    for route in routes:
        validate_route(route)
    target = {k: v for k, v in routes[0].items() if k != 'jump'}
    if any({k: v for k, v in route.items() if k != 'jump'} != target for route in routes):
        raise ValueError('Failover must preserve the same target and trust policy')
    return routes


def load_route(home, target, fetch=None):
    validate_reference(target)
    if fetch is None:
        result = subprocess.run(['pass', 'show', target], capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError('Encrypted route retrieval failed; no private output exposed')
        value = result.stdout.decode()
    else:
        value = fetch(target)
    try:
        data = json.loads(value)
    except (ValueError, UnicodeError) as error:
        raise ValueError('Encrypted private route record needs repair') from error
    if not isinstance(data, dict) or set(data) != {'schema', 'routes'} or data['schema'] != 1:
        raise ValueError('Unsupported encrypted private route record')
    return normalize_routes(data['routes'])


class TransportFailure(RuntimeError):
    def __init__(self, retryable, category=None):
        self.retryable = retryable
        self.category = category or ('availability' if retryable else 'trust-or-preflight')
        super().__init__('SSH route unavailable' if retryable else 'SSH trust/authentication/preflight failed')


def base_arguments(endpoint, known):
    args = ['ssh', '-F', '/dev/null', '-o', 'StrictHostKeyChecking=yes', '-o',
            'UserKnownHostsFile=' + shlex.quote(str(Path(known).expanduser())),
            '-o', 'ForwardAgent=no', '-o', 'BatchMode=yes', '-o', 'ControlMaster=no',
            '-o', 'ControlPath=none', '-o', 'ConnectTimeout=15', '-p', str(endpoint['port']), '-l', endpoint['user']]
    if endpoint['identity_file'] is not None:
        args += ['-i', str(Path(endpoint['identity_file']).expanduser()), '-o', 'IdentitiesOnly=yes']
    return args


def render_config(route, route_path, config_path='<RAM-config>'):
    validate_route(route)
    lines = ['Host *', ' StrictHostKeyChecking yes', ' UserKnownHostsFile ' + json.dumps(route['known_hosts']),
             ' GlobalKnownHostsFile /dev/null', ' ForwardAgent no', ' BatchMode yes', ' ControlMaster no',
             ' ControlPath none', ' ConnectTimeout 15', ' SendEnv -*', ' LogLevel ERROR']
    for alias, endpoint in [('db-target', route), ('db-jump', route['jump'])]:
        if endpoint is None:
            continue
        host_alias = endpoint['host'] if endpoint['port'] == 22 else '[' + endpoint['host'] + ']:' + str(endpoint['port'])
        lines += ['Host ' + alias, ' HostName ' + endpoint['host'], ' HostKeyAlias ' + host_alias,
                  ' User ' + endpoint['user'], ' Port ' + str(endpoint['port'])]
        if endpoint['identity_file'] is not None:
            lines += [' IdentityFile ' + json.dumps(endpoint['identity_file']), ' IdentitiesOnly yes']
        if alias == 'db-target' and route['jump'] is not None:
            proxy = [sys.executable, str(Path(__file__).with_name('ssh_db_proxy.py')),
                     'proxy', '--route', route_path, '--config', config_path]
            lines += [' ProxyCommand ' + shlex.join(proxy)]
    return '\n'.join(lines) + '\n'


def sealed_file(name, data):
    fd = os.memfd_create(name, os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fchmod(fd, 0o600)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        return fd
    except BaseException:
        os.close(fd)
        raise


def ssh_arguments(route, tty, config_path='<RAM-config>'):
    validate_route(route)
    return ['ssh', '-F', config_path, '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no',
            '-tt' if tty else '-T', 'db-target']


def remote_command(route, mode, socket_path=None, smoke=False, pod=None):
    source = Path(__file__).with_name('ssh_db_remote.py').read_bytes()
    if pod is not None:
        helper = Path(__file__).with_name('ssh_db_pod.sh').read_text()
        source = ('BASH_SOURCE = ' + repr(helper) + '\n').encode() + Path(__file__).with_name('ssh_db_pod.py').read_bytes()
    encoded = base64.b64encode(source).decode()
    code = 'import base64;exec(compile(base64.b64decode(' + repr(encoded) + '),"<work-db>","exec"))'
    args = ['python3', '-I', '-u', '-c', code, mode]
    if pod is not None:
        args += ['--pod', json.dumps(pod, separators=(',', ':'))]
    if socket_path is not None:
        args += ['--socket', socket_path] if pod is not None else [socket_path]
    if smoke:
        args.append('--smoke')
    if route['sudo']:
        args = ['sudo', '-n', '-i', *args]
    return shlex.join(args)


def client_environment():
    return {k: v for k, v in os.environ.items() if k in
            {'HOME', 'PATH', 'USER', 'LOGNAME', 'TERM', 'LANG', 'LC_ALL', 'SSH_AUTH_SOCK'}}


def read_message(process, timeout=30):
    deadline = time.monotonic() + timeout
    buffer = bytearray()
    while time.monotonic() < deadline:
        if not select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            break
        data = os.read(process.stdout.fileno(), 1)
        if not data:
            break
        buffer += data
        if len(buffer) > 65536:
            break
        if data == b'\n':
            try:
                message = json.loads(buffer)
            except (ValueError, UnicodeError):
                buffer.clear()
                continue  # Login banners are not forwarded or treated as broker data.
            if isinstance(message, dict):
                return message
            buffer.clear()
    raise RuntimeError('SSH trust/authentication/remote preflight failed; no credential output exposed')


def close_control(process):
    if process is None:
        return
    if process.poll() is None:
        if process.stdin:
            process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
    for stream in [process.stdin, process.stdout, process.stderr]:
        if stream and not stream.closed:
            stream.close()
    for fd in getattr(process, '_route_fds', []):
        os.close(fd)
    process._route_fds = []


def start_control(route, pod=None):
    route_fd = sealed_file('db-route', json.dumps(route).encode())
    config_fd = os.memfd_create('db-ssh-config', os.MFD_ALLOW_SEALING)
    config_path = '/proc/' + str(os.getpid()) + '/fd/' + str(config_fd)
    route_path = '/proc/' + str(os.getpid()) + '/fd/' + str(route_fd)
    try:
        config = render_config(route, route_path, config_path).encode()
        view = memoryview(config)
        while view:
            view = view[os.write(config_fd, view):]
        os.fchmod(config_fd, 0o600)
        fcntl.fcntl(config_fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        process = ControlProcess(ssh_arguments(route, False, config_path) + [remote_command(route, 'receive', pod=pod)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=client_environment(), start_new_session=True)
    except BaseException:
        os.close(route_fd)
        os.close(config_fd)
        raise
    process._route_fds = [route_fd, config_fd]
    process._ssh_config = config_path
    try:
        try:
            ready = read_message(process)
        except RuntimeError as error:
            ended = process.poll() is not None
            details = ''
            if process.stderr is not None and select.select([process.stderr], [], [], 0)[0]:
                details = os.read(process.stderr.fileno(), 65536).decode(errors='replace')
            forbidden = any(v in details for v in ['Host key verification failed', 'REMOTE HOST IDENTIFICATION HAS CHANGED', 'Permission denied'])
            unavailable = any(v in details for v in ['Connection timed out', 'No route to host', 'Connection refused', 'Connection reset'])
            category = 'host-key' if any(v in details for v in ['Host key verification failed', 'REMOTE HOST IDENTIFICATION HAS CHANGED']) else 'authentication' if 'Permission denied' in details else 'availability' if unavailable or not ended else 'remote-preflight'
            raise TransportFailure(not forbidden and (unavailable or not ended), category) from error
        path = ready.get('socket', '')
        # Validate a broker-created private FIFO; this regex does not create a temporary path.
        pattern = r'/dev/shm/work-db-[A-Za-z0-9]{8}/credential\.fifo' if pod is not None else r'/(?:run|tmp)/work-db-[A-Za-z0-9_-]+/credential\.sock'  # noqa: S108 - validates a broker-created random FIFO, not file creation
        if not isinstance(path, str) or not re.fullmatch(pattern, path):
            raise RuntimeError('Unexpected remote broker identity')
        if route['sudo'] and ready.get('uid') != 0:
            raise RuntimeError('Original root execution context is unavailable')
        return process, path
    except BaseException:
        close_control(process)
        raise


def launch(route, profile, fetch, smoke=False):
    pod = profile.get('pod')
    if pod is not None and (profile.get('host') is not None or profile.get('port') is not None):
        raise ValueError('Pod profiles cannot override the database endpoint')
    routes = normalize_routes(route)
    process = None
    try:
        for index, route in enumerate(routes):
            try:
                process, path = start_control(route, pod=pod) if pod is not None else start_control(route)
                break
            except TransportFailure as error:
                if not error.retryable or index == len(routes) - 1:
                    raise
                print('Primary route unavailable; trying configured backup before DB credential retrieval.', flush=True)
        else:
            raise RuntimeError('No route passed preflight')
        if process.stdin is None:
            raise RuntimeError('Remote input channel is unavailable')
        # Only after verified SSH + remote Python/client/UID preflight succeeds.
        password = fetch(profile['pass_entry'])
        if not isinstance(password, str) or not password or len(password) > 8192 or any(c in password for c in '\0\r\n'):
            raise ValueError('Unsupported password format')
        environment = {'PGPASSWORD': password, 'PGUSER': profile['user'], 'PGDATABASE': profile['database']}
        if profile['host'] is not None:
            environment['PGHOST'] = profile['host']
        if profile['port'] is not None:
            environment['PGPORT'] = str(profile['port'])
        process.stdin.write((json.dumps(environment) + '\n').encode())
        process.stdin.flush()
        if read_message(process) != {'loaded': True}:
            raise RuntimeError('Remote memory delivery failed')
        # Secret bytes never enter this PTY channel or command arguments.
        result = subprocess.run(ssh_arguments(route, not smoke, process._ssh_config) + [remote_command(route, 'consume', path, smoke, pod=pod)],
                                env=client_environment())
        return result.returncode
    finally:
        close_control(process)
