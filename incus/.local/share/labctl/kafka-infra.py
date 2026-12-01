#!/usr/bin/env python3
"""Run sandbox infrastructure with host-local Kafka overrides, without editing a worktree."""
import argparse
import ipaddress
import os
import re
import shlex
import stat
import subprocess
import tempfile
from pathlib import Path


def correct_compose(text: str) -> str:
    text = text.replace('INTERNAL://localhost:9093', 'INTERNAL://kafka:9093')
    text = text.replace('--bootstrap-server kafka:9092', '--bootstrap-server kafka:9093')
    if 'INTERNAL://kafka:9093' not in text or '--bootstrap-server kafka:9093' not in text:
        raise ValueError('Unrecognized Kafka listeners/init configuration; source preserved')
    return text


def prepare(development: Path, state: Path, host_ip: str) -> Path:
    address = ipaddress.IPv4Address(host_ip)
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        raise ValueError('Expected reachable sandbox IPv4 address')
    development = development.resolve(strict=True)
    kafka = development.parent / 'kafka'
    compose = correct_compose((kafka / 'docker-compose.yaml').read_text())
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', kafka.name):
        raise ValueError('Unsafe Compose project name')
    if state.is_symlink():
        raise ValueError('Unsafe Kafka runtime state')
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = state.stat()
    if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
        raise ValueError('Unsafe Kafka runtime state ownership/permissions')
    directory = Path(tempfile.mkdtemp(prefix='kafka-', dir=state))
    command = shlex.join(['docker', 'compose', '--project-name', kafka.name,
                          '--project-directory', str(kafka), '-f', str(directory / 'docker-compose.yaml')])
    # Make expands dollars before invoking the recipe shell.
    command = command.replace('$', '$$')
    override = 'override HOST_IP := ' + str(address) + '\nstart-kafka:\n'
    override += '\t' + command + ' up -d --wait kafka\n'
    override += '\t' + command + ' up --no-deps --force-recreate --exit-code-from kafka-init kafka-init\n'
    for name, body in [('docker-compose.yaml', compose), ('override.mk', override)]:
        fd = os.open(directory / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(body)
    return directory / 'override.mk'


def make_target(value: str) -> str:
    # Project-specific targets belong to caller/private configuration, not this
    # public helper. Accept one literal target, never Make options or assignments.
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', value):
        raise argparse.ArgumentTypeError('Expected one plain Make target name')
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--development', type=Path, default=Path.cwd())
    parser.add_argument('--host-ip', required=True)
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/state/labctl/kafka-overrides')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--target', type=make_target, default='start-infra',
                        help='Literal Make target; project-specific names come from private configuration')
    args = parser.parse_args()
    try:
        override = prepare(args.development, args.state, args.host_ip)
        if args.prepare_only:
            print(override)
            return 0
        # Also required for direct/manual recovery: otherwise Make silently uses
        # image defaults (e.g. 1000 emulator threads) instead of private settings.
        return subprocess.run(['/usr/local/bin/labctl-with-inputs', 'make', '-f', 'Makefile', '-f', str(override), args.target],
                              cwd=args.development, check=False).returncode
    except (OSError, ValueError):
        parser.exit(1, 'Sandbox Kafka configuration failed; worktree source and volumes preserved.\n')


if __name__ == '__main__':
    raise SystemExit(main())
