#!/usr/bin/env python3
"""Open a guest Zsh session with private, pane-local, preloaded command history."""
import argparse
import ipaddress
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
from pathlib import Path

PANES = ('monitor', 'lazydocker', 'db', 'platform', 'app')


def safe_directory(home, target):
    for path in reversed([target, *target.parents]):
        if path == home or home not in path.parents:
            continue
        if path.is_symlink() or path.exists() and not path.is_dir():
            raise ValueError('Unsafe pane history directory')
        path.mkdir(mode=0o700, exist_ok=True)
        if path.stat().st_uid != os.getuid():
            raise ValueError('Pane history directory must be owned by this user')
    target.chmod(0o700)


def atomic_private(path, text):
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ValueError('Unsafe pane session file')
    fd, name = tempfile.mkstemp(prefix='.pane-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def host_ip_exports(host_ip):
    if host_ip is None:
        return []
    address = str(ipaddress.IPv4Address(host_ip))
    return ['export LABCTL_SANDBOX_IP=' + address, 'export HOST_IP=' + address,
            'export MAKEFLAGS="${MAKEFLAGS:+$MAKEFLAGS }HOST_IP=$HOST_IP"']


def resolve_host_ip(host_ip):
    if host_ip is not None:
        return str(ipaddress.IPv4Address(host_ip))
    # The routed eth0 address is also the source of the host's Monitor label.
    result = subprocess.run(['/usr/sbin/ip', '-j', '-4', 'address', 'show', 'dev', 'eth0', 'scope', 'global'],
                            check=True, capture_output=True, text=True, timeout=5)
    try:
        addresses = {entry['local'] for interface in json.loads(result.stdout)
                     for entry in interface.get('addr_info', []) if entry.get('family') == 'inet'}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError('Invalid sandbox interface address response') from error
    if len(addresses) != 1:
        raise ValueError('Expected exactly one sandbox eth0 IPv4 address')
    return str(ipaddress.IPv4Address(addresses.pop()))


def prepare_session(home, ticket, pane, commands, startup=False, host_ip=None):
    exports = host_ip_exports(host_ip)
    home = Path(home).resolve(strict=True)
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,127}', ticket) or pane not in PANES:
        raise ValueError('Invalid pane session identity')
    if startup and pane not in ('monitor', 'lazydocker'):
        raise ValueError('Service setup/build/start seeds must not run automatically')
    limit = 4 if pane == 'app' else 3
    if not 1 <= len(commands) <= limit:
        raise ValueError('Invalid number of pane history commands')
    for command in commands:
        if (not isinstance(command, str) or not command or len(command) > 8192
                or any(c in command for c in '\x00\r\n')
                or re.search(r'(?:GH_TOKEN|GITHUB_TOKEN|JIRA_API_TOKEN|PGPASSWORD|PASSWORD)\s*=', command)):
            raise ValueError('Invalid or credential-bearing history command')
    base = home / '.local/state/labctl/pane-history' / ticket / pane
    dotdir = base / 'zsh'
    safe_directory(home, dotdir)
    history = base / 'history'
    if history.exists() or history.is_symlink():
        info = history.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Unsafe existing pane history file')
        history.chmod(0o600)
    else:
        fd = os.open(history, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    rc = [
        '[[ ! -r "$HOME/.zshrc" ]] || source "$HOME/.zshrc"',
        '[[ -z ${LABCTL_PANE_CWD:-} ]] || builtin cd -- "$LABCTL_PANE_CWD"',
        'HISTSIZE=10000',
        'SAVEHIST=20000',
        'HISTFILE=' + shlex.quote(str(history)),
        'fc -p "$HISTFILE"',
        'setopt APPEND_HISTORY INC_APPEND_HISTORY EXTENDED_HISTORY',
        'unsetopt SHARE_HISTORY',
    ]
    rc.extend(exports)
    rc.extend('print -rs -- ' + shlex.quote(command) for command in commands)
    rc.append('fc -W "$HISTFILE"')
    if startup:
        rc.extend([
            'if [[ ${_LABCTL_PANE_STARTED:-0} != 1 ]]; then',
            '  export _LABCTL_PANE_STARTED=1',
            '  /usr/bin/zsh -c ' + shlex.quote(commands[0]),
            'fi',
        ])
    atomic_private(dotdir / '.zshrc', '\n'.join(rc) + '\n')
    atomic_private(dotdir / '.zprofile', '[[ ! -r "$HOME/.zprofile" ]] || source "$HOME/.zprofile"\n')
    return dotdir


def prepare_bash_session(dotdir, commands, startup, host_ip=None):
    # Legacy Bash guests and explicit Bash debugging keep their existing shell.
    history = dotdir.parent / 'bash-history'
    if history.is_symlink() or history.exists() and not history.is_file():
        raise ValueError('Unsafe Bash pane history')
    if history.exists() and history.stat().st_uid != os.getuid():
        raise ValueError('Bash history must be owned by this user')
    fd = os.open(history, os.O_WRONLY | os.O_CREAT, 0o600)
    os.close(fd)
    history.chmod(0o600)
    rc = [
        '[[ ! -r "$HOME/.bashrc" ]] || source "$HOME/.bashrc"',
        'builtin cd -- "$LABCTL_PANE_CWD"',
        'HISTFILE=' + shlex.quote(str(history)),
        'HISTSIZE=10000', 'HISTFILESIZE=20000',
        'history -c', 'history -r "$HISTFILE"',
    ]
    rc.extend(host_ip_exports(host_ip))
    rc.extend('history -s -- ' + shlex.quote(command) for command in commands)
    rc.extend(['history -w "$HISTFILE"',
               'if [[ $(declare -p PROMPT_COMMAND 2>/dev/null) == "declare -a "* ]]; then PROMPT_COMMAND+=("history -a"); else PROMPT_COMMAND=("${PROMPT_COMMAND:-:}" "history -a"); fi'])
    if startup:
        rc.append('/bin/bash -c ' + shlex.quote(commands[0]))
    atomic_private(dotdir / '.bashrc', '\n'.join(rc) + '\n')
    return dotdir / '.bashrc'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ticket', required=True)
    parser.add_argument('--pane', required=True, choices=PANES)
    parser.add_argument('--cwd', required=True, type=Path)
    parser.add_argument('--history', required=True, action='append')
    parser.add_argument('--startup', action='store_true')
    parser.add_argument('--host-ip', help='Monitor IPv4; defaults to the sandbox eth0 address')
    args = parser.parse_args()
    try:
        directory = args.cwd.resolve(strict=True)
        if not directory.is_dir() or directory == Path(directory.anchor):
            raise ValueError('Expected a guest workspace directory')
        host_ip = resolve_host_ip(args.host_ip)
        dotdir = prepare_session(Path.home(), args.ticket, args.pane, args.history, args.startup, host_ip)
        os.chdir(directory)
        env = dict(os.environ, ZDOTDIR=str(dotdir), LABCTL_PANE_CWD=str(directory))
        env.pop('_LABCTL_PANE_STARTED', None)
        executable, argv = '/usr/bin/zsh', ['zsh', '-il']
        if not Path(executable).is_file() or env.get('LABCTL_FORCE_BASH') == '1':
            rc = prepare_bash_session(dotdir, args.history, args.startup, host_ip)
            env['LABCTL_FORCE_BASH'] = '1'
            executable, argv = '/bin/bash', ['bash', '--noprofile', '--rcfile', str(rc), '-i']
        # Fixed shell executables/argv; never interpolate input into a shell invocation.
        os.execve(executable, argv, env)  # noqa: S606
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        parser.exit(1, 'Pane shell setup failed; existing history and private settings preserved.\n')


if __name__ == '__main__':
    main()
