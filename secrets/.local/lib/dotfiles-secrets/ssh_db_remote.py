"""Ephemeral SSH DB memory broker/consumer. This public code is executed remotely, not installed."""
import argparse
import json
import os
import select
import shutil
import signal
import socket
import struct
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

LIMIT = 65536
ALLOWED = {'PGHOST', 'PGUSER', 'PGDATABASE', 'PGPORT', 'PGPASSWORD'}


def receive():
    if not shutil.which('psql'):
        raise ValueError('Client unavailable')
    base = '/run' if os.geteuid() == 0 else tempfile.gettempdir()
    directory = Path(tempfile.mkdtemp(prefix='work-db-', dir=base))
    path = directory / 'credential.sock'
    listener = socket.socket(socket.AF_UNIX)
    environment = {}
    try:
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen(1)
        print(json.dumps({'socket': str(path), 'uid': os.getuid()}), flush=True)
        if not select.select([sys.stdin], [], [], 30)[0]:
            raise ValueError('Input timeout')
        line = sys.stdin.buffer.readline(LIMIT + 1)
        environment = json.loads(line)
        if len(line) > LIMIT or not isinstance(environment, dict) or set(environment) - ALLOWED or not environment.get('PGPASSWORD'):
            raise ValueError('Invalid environment')
        if any(not isinstance(v, str) or any(c in v for c in '\0\r\n') for v in environment.values()):
            raise ValueError('Invalid environment value')
        print(json.dumps({'loaded': True}), flush=True)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready = select.select([listener, sys.stdin], [], [], max(0, deadline - time.monotonic()))[0]
            if sys.stdin in ready:
                raise ValueError('Control channel closed')
            if listener not in ready:
                break
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(5)
                peer = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
                if peer != os.getuid():
                    continue
                if connection.recv(16) != b'take\n':
                    continue
                connection.sendall(json.dumps(environment).encode() + b'\n')
                environment.clear()
                return
        raise ValueError('Consumer timeout')
    finally:
        environment.clear()
        listener.close()
        # Older cloud consoles run Python 3.6; missing_ok requires Python 3.8.
        with suppress(FileNotFoundError):
            path.unlink()
        directory.rmdir()


def consume(path, smoke=False):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(path)
        client.sendall(b'take\n')
        with client.makefile('rb') as stream:
            data = stream.readline(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('Oversized response')
    try:
        environment = json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise ValueError('Invalid broker response') from error
    if not isinstance(environment, dict) or set(environment) - ALLOWED or not environment.get('PGPASSWORD'):
        raise ValueError('Invalid response')
    env = dict(os.environ, **environment)
    command = ['psql', '-X', '-w']
    if smoke:
        env['PGOPTIONS'] = '-c default_transaction_read_only=on -c statement_timeout=5000'
        command += ['-v', 'ON_ERROR_STOP=1', '-c', 'BEGIN READ ONLY; SELECT 1; ROLLBACK;']
    os.execvpe(command[0], command, env)  # noqa: S606 -- literal argv, no shell


def cancel(_signum, _frame):
    raise SystemExit(130)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['receive', 'consume'])
    parser.add_argument('socket', nargs='?')
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    try:
        if args.mode == 'receive':
            receive()
        else:
            consume(args.socket, args.smoke)
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        print('Remote DB transport failed; no credential output exposed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    for event in [signal.SIGHUP, signal.SIGTERM, signal.SIGINT]:
        signal.signal(event, cancel)
    sys.exit(main())
