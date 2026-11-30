#!/usr/bin/env python3
"""Publish host-local zsh startup bodies without sending them through a PTY."""
import argparse
import grp
import os
import pwd
import re
import secrets
import shlex
import stat
import sys
from contextlib import suppress
from pathlib import Path

PANES = {'monitor', 'lazydocker', 'db', 'platform', 'app'}


def safe_directory(info: os.stat_result) -> bool:
    # Existing dotfile state can be group-writable in a user-private group.
    # Reject shared write access, but do not require changing HOME permissions.
    if info.st_mode & 0o002:
        return info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
    if info.st_uid not in (0, os.getuid()):
        return False
    if info.st_mode & 0o020:
        group = grp.getgrgid(info.st_gid)
        writers = set(group.gr_mem)
        writers.update(user.pw_name for user in pwd.getpwall() if user.pw_gid == info.st_gid)
        return all(pwd.getpwnam(name).pw_uid in (0, os.getuid()) for name in writers)
    return True


def state_directory(path: Path) -> int:
    """Open/create an absolute directory without following any symlink component."""
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Expected absolute state directory without traversal')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if not safe_directory(info):
                raise ValueError('Unsafe writable state directory ancestor')
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not safe_directory(info):
            raise ValueError('Unsafe state directory ownership or permissions')
        return fd
    except BaseException:
        os.close(fd)
        raise


def publish(state: Path, pane: str, body: str) -> str:
    if pane not in PANES or not body or '\x00' in body:
        raise ValueError('Invalid pane or startup body')
    if re.search(r'(?:GH_TOKEN|GITHUB_TOKEN|JIRA_API_TOKEN|PGPASSWORD|PASSWORD)\s*=', body):
        raise ValueError('Credential-bearing startup body rejected')
    if any(c in str(state) for c in '\x00\r\n'):
        raise ValueError('Unsafe state path')
    directory = 'pane-launch-' + secrets.token_hex(12)
    file = pane + '.zsh'
    command = 'source ' + shlex.quote(str(state / directory / file))
    if len(command.encode()) >= 1024:
        raise ValueError('Startup invocation exceeds safe terminal input budget')
    state_fd = state_directory(state)
    launch_fd = None
    created = False
    try:
        os.mkdir(directory, 0o700, dir_fd=state_fd)
        created = True
        launch_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=state_fd)
        os.fchmod(launch_fd, 0o700)
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=launch_fd)
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        return command
    except BaseException:
        if launch_fd is not None:
            with suppress(FileNotFoundError):
                os.unlink(file, dir_fd=launch_fd)
        if created:
            os.rmdir(directory, dir_fd=state_fd)
        raise
    finally:
        if launch_fd is not None:
            os.close(launch_fd)
        os.close(state_fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--pane', choices=sorted(PANES), required=True)
    args = parser.parse_args()
    try:
        print(publish(args.state, args.pane, sys.stdin.read()))
    except (OSError, ValueError):
        print('Unable to publish private pane startup; no command submitted', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
