#!/usr/bin/env python3
"""Check or repair guest review dependencies before sandbox bootstrap."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

FLOORS = {'node': '24.18.1', 'npm': '11.0.0', 'spectral': '6.13.1'}
ROOT = Path('/opt/labctl/review-dependencies')
SYSTEM_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


def version_tuple(text):
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', text.strip())
    if not match:
        raise ValueError('not a stable three-component version')
    return tuple(map(int, match.groups()))


def probe(tool):
    result = subprocess.run([tool, '--version'], capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ValueError('version command failed')
    return result.stdout.strip()


def check():
    errors = []
    for tool, floor in FLOORS.items():
        try:
            actual = probe(tool)
            if version_tuple(actual) < version_tuple(floor):
                errors.append(f'{tool}: found {actual}, require >= {floor}')
        except (OSError, ValueError, subprocess.SubprocessError):
            errors.append(f'{tool}: missing or unusable; require stable >= {floor}')
    return errors


def run(command, **kwargs):
    subprocess.run(command, check=True, timeout=600, **kwargs)


def verify_archive(archive, sums):
    expected = next((line.split()[0] for line in sums.splitlines()
                     if len(line.split()) == 2 and line.split()[1] == archive.name), '')
    if not re.fullmatch('[0-9a-f]{64}', expected) or hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('Node archive checksum verification failed')


def download(url, destination):
    with urllib.request.urlopen(url, timeout=60) as source, destination.open('wb') as target:
        shutil.copyfileobj(source, target)


def link_tool(destination, source):
    if destination.is_symlink():
        if not destination.readlink().is_relative_to(ROOT):
            raise RuntimeError(f'independent executable preserved: {destination}; adjust PATH or remove it explicitly')
        destination.unlink()
    elif destination.exists():
        raise RuntimeError(f'independent executable preserved: {destination}; adjust PATH or remove it explicitly')
    destination.symlink_to(source)


def install_locked():
    """Runs only as guest root under a lock; never executes user-owned binaries."""
    os.environ['PATH'] = SYSTEM_PATH
    os.environ.pop('NODE_OPTIONS', None)
    os.environ.pop('NODE_PATH', None)
    if not check():
        return
    arch = {'x86_64': 'x64', 'aarch64': 'arm64'}.get(platform.machine())
    if not arch:
        raise RuntimeError('unsupported Node architecture')
    node_dir = ROOT / f'node-v{FLOORS["node"]}-linux-{arch}'
    if not node_dir.exists():
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            stage = Path(temporary)
            name = node_dir.name
            archive = stage / (name + '.tar.xz')
            base = f'https://nodejs.org/dist/v{FLOORS["node"]}/'
            download(base + archive.name, archive)
            sums = stage / 'SHASUMS256.txt'
            download(base + sums.name, sums)
            verify_archive(archive, sums.read_text())
            with tarfile.open(archive) as bundle:
                # Reject path traversal and links escaping the extraction root.
                bundle.extractall(stage, filter='data')
            (stage / name).rename(node_dir)
    # npm refuses to load the same file as both user and global config.
    with tempfile.TemporaryDirectory(dir=ROOT) as config_dir:
        user_config = Path(config_dir) / 'user.npmrc'
        global_config = Path(config_dir) / 'global.npmrc'
        user_config.touch()
        global_config.touch()
        # Use bundled npm and the managed runtime even when system Node is old.
        env = dict(os.environ, PATH=str(node_dir / 'bin') + ':' + SYSTEM_PATH,
                   HOME='/root', NPM_CONFIG_USERCONFIG=str(user_config), NPM_CONFIG_GLOBALCONFIG=str(global_config))
        for key in list(env):
            if key.lower().startswith('npm_config_') and key not in ('NPM_CONFIG_USERCONFIG', 'NPM_CONFIG_GLOBALCONFIG'):
                del env[key]
        for tool in ('node', 'npm'):
            result = subprocess.run([str(node_dir / 'bin' / tool), '--version'], env=env,
                                    capture_output=True, text=True, timeout=15, check=True)
            if version_tuple(result.stdout) < version_tuple(FLOORS[tool]):
                raise RuntimeError(f'managed {tool} does not meet minimum version')
        for tool in ('node', 'npm'):
            try:
                ready = version_tuple(probe(tool)) >= version_tuple(FLOORS[tool])
            except (OSError, ValueError, subprocess.SubprocessError):
                ready = False
            if not ready:
                link_tool(Path('/usr/local/bin') / tool, node_dir / 'bin' / tool)
        try:
            spectral_ready = version_tuple(probe('spectral')) >= version_tuple(FLOORS['spectral'])
        except (OSError, ValueError, subprocess.SubprocessError):
            spectral_ready = False
        if not spectral_ready:
            prefix = ROOT / ('spectral-' + FLOORS['spectral'])
            run([str(node_dir / 'bin/npm'), 'install', '--global', '--prefix', str(prefix),
                 '--registry=https://registry.npmjs.org', '--ignore-scripts', '--no-audit', '--no-fund',
                 '@stoplight/spectral-cli@' + FLOORS['spectral']], env=env)
            link_tool(Path('/usr/local/bin/spectral'), prefix / 'bin/spectral')
    errors = check()
    if errors:
        raise RuntimeError('; '.join(errors))


def install():
    if os.geteuid() != 0 or Path('/run/systemd/container').read_text().strip() != 'lxc':
        raise RuntimeError('dependency installation is permitted only as root inside an LXC sandbox')
    # Never follow independently substituted installation directories.
    for directory in (Path('/opt'), Path('/opt/labctl'), ROOT):
        if directory.is_symlink():
            raise RuntimeError(f'unsafe installation directory: {directory}')
        directory.mkdir(exist_ok=True, mode=0o755)
        info = directory.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f'unsafe installation directory ownership: {directory}')
    with installation_lock(ROOT):
        install_locked()


@contextmanager
def installation_lock(directory, timeout=660):
    fd = os.open(directory / '.install.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('timed out waiting for dependency installation lock')
                time.sleep(0.2)
        yield


def repair():
    # sudo resets the environment; the root entry point also uses a fixed PATH.
    run(['sudo', '-n', '/usr/bin/python3', str(Path(__file__).resolve()), '_install'])


def ensure():
    errors = check()
    if errors:
        print('Preparing sandbox review tools: ' + '; '.join(errors), flush=True)
        repair()
        errors = check()
    if errors:
        raise RuntimeError('effective guest PATH still fails dependency checks: ' + '; '.join(errors))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('check', 'ensure', '_install'))
    args = parser.parse_args(argv)
    try:
        if args.mode == '_install':
            install()
        elif args.mode == 'ensure':
            ensure()
        else:
            errors = check()
            if errors:
                raise RuntimeError('; '.join(errors))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(f'Sandbox review dependencies: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
