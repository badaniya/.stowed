"""Opaque SSH proxy: route details arrive through RAM config/stdin, never argv or environment."""
import argparse
import base64
import json
import os
import select
import shlex
import socket
import subprocess
import sys
from pathlib import Path


def pump(sources, closers):
    buffers = {destination: bytearray() for destination in sources.values()}
    active = dict(sources)
    closing = set()
    for fd in set(active) | set(buffers):
        os.set_blocking(fd, False)
    while active or any(buffers.values()):
        readers = [fd for fd, dest in active.items() if len(buffers[dest]) < 1024 * 1024]
        writers = [fd for fd, buf in buffers.items() if buf]
        readable, writable, _ = select.select(readers, writers, [])
        for fd in readable:
            try:
                data = os.read(fd, 65536)
            except BlockingIOError:
                continue
            dest = active[fd]
            if data:
                buffers[dest].extend(data)
            else:
                del active[fd]
                closing.add(dest)
        for fd in writable:
            try:
                count = os.write(fd, buffers[fd])
                del buffers[fd][:count]
            except BlockingIOError:
                pass
        for fd in list(closing):
            if not buffers[fd]:
                closers[fd]()
                closing.remove(fd)
    for fd in list(closing):
        closers[fd]()


def relay():
    line = bytearray()
    while len(line) <= 8192:
        value = os.read(0, 1)
        if not value:
            raise ValueError('Missing route metadata')
        line += value
        if value == b'\n':
            break
    try:
        data = json.loads(line)
    except (ValueError, UnicodeError) as error:
        raise ValueError('Invalid forwarding metadata') from error
    if set(data) != {'host', 'port'} or not isinstance(data['host'], str) or type(data['port']) is not int:
        raise ValueError('Invalid destination metadata')
    with socket.create_connection((data['host'], data['port']), timeout=15) as connection:
        fd = connection.fileno()
        pump({0: fd, fd: 1}, {fd: lambda: connection.shutdown(socket.SHUT_WR), 1: lambda: os.close(1)})


def proxy(route_path, config_path):
    try:
        route = json.loads(Path(route_path).read_text())
    except (OSError, ValueError) as error:
        raise ValueError('Private forwarding route unavailable') from error
    encoded = base64.b64encode(Path(__file__).read_bytes()).decode()
    code = 'import base64;exec(compile(base64.b64decode(' + repr(encoded) + '),"<work-db-proxy>","exec"))'
    command = ['ssh', '-F', config_path, '-T', 'db-jump', shlex.join(['python3', '-I', '-u', '-c', code, 'relay'])]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write((json.dumps({'host': route['host'], 'port': route['port']}) + '\n').encode())
        process.stdin.flush()
        pump({0: process.stdin.fileno(), process.stdout.fileno(): 1},
             {process.stdin.fileno(): process.stdin.close, 1: lambda: os.close(1)})
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['proxy', 'relay'])
    parser.add_argument('--route')
    parser.add_argument('--config')
    args = parser.parse_args()
    try:
        if args.mode == 'relay':
            relay()
            return 0
        return proxy(args.route, args.config)
    except (OSError, ValueError, KeyError, TypeError):
        print('Private SSH forwarding failed; route details were not exposed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
