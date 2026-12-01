#!/usr/bin/env python3
"""Shared, literal pane reconnect/history commands for create and attach."""
import argparse
import ipaddress
import re
import shlex
from pathlib import Path

SEEDS = {
    'lazydocker': ('lazydocker',),
    'db': ('make setup-config-db',),
    'platform': ('make build-tagging', 'make start-tagging'),
    'app': ('make start-infra', 'make build-services', 'make start-services', 'make print-sessions'),
}


def identity(ticket, pane):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,127}', ticket) or pane not in (*SEEDS, 'monitor'):
        raise ValueError('Invalid pane history identity')


def validate_command(command):
    if (not isinstance(command, str) or not command or len(command) > 8192
            or any(c in command for c in '\x00\r\n')
            or re.search(r'(?:GH_TOKEN|GITHUB_TOKEN|JIRA_API_TOKEN|PGPASSWORD|PASSWORD)\s*=', command)):
        raise ValueError('Unsafe or credential-bearing pane history command')


def guest_command(ticket, pane, directory, monitor='', host_ip=None):
    identity(ticket, pane)
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError('Expected absolute guest pane directory')
    commands = (monitor,) if pane == 'monitor' else SEEDS[pane]
    if not all(commands):
        raise ValueError('Monitor command is required')
    args = ['/usr/local/bin/labctl-pane-shell', '--ticket', ticket.lower(), '--pane', pane, '--cwd', str(directory)]
    if host_ip is not None:
        args.extend(['--host-ip', str(ipaddress.IPv4Address(host_ip))])
    for command in commands:
        validate_command(command)
        args.extend(['--history', command])
    if pane in ('monitor', 'lazydocker'):
        args.append('--startup')
    return shlex.join(args)


def host_command(ticket, project, guest):
    validate_command(guest)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', project):
        raise ValueError('Invalid Incus project')
    return shlex.join(['exec_agent_sandbox', ticket.lower(), project, '--command', guest])


def host_setup(state, ticket, pane, command):
    identity(ticket, pane)
    validate_command(command)
    if not Path(state).is_absolute():
        raise ValueError('Host state directory must be absolute')
    directory = Path(state) / (ticket + '.pane-history')
    file = directory / (pane + '.zsh_history')
    d, f, c = map(shlex.quote, [str(directory), str(file), command])
    return ('whence exec_agent_sandbox >/dev/null 2>&1 && [[ ! -L ' + d + ' && ( ! -e ' + d + ' || -O ' + d + ' ) ]] && '
            '(umask 077; mkdir -p ' + d + ' && { [[ -e ' + f + ' || -L ' + f + ' ]] || : >' + f + '; }) && '
            '[[ -f ' + f + ' && ! -L ' + f + ' && -O ' + f + ' ]] && '
            'chmod 700 ' + d + ' && chmod 600 ' + f + ' && '
            'fc -p ' + f + ' 10000 20000 && print -rs -- ' + c + ' && fc -W ' + f)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ticket', required=True)
    parser.add_argument('--pane', required=True, choices=(*SEEDS, 'monitor'))
    parser.add_argument('--cwd', type=Path)
    parser.add_argument('--monitor', default='')
    parser.add_argument('--host-ip')
    parser.add_argument('--project')
    parser.add_argument('--state', type=Path)
    parser.add_argument('--command')
    parser.add_argument('--emit', choices=('guest', 'host', 'setup'), required=True)
    args = parser.parse_args()
    try:
        if args.emit == 'setup':
            if args.state is None or args.command is None:
                raise ValueError('Host setup requires state and command')
            print(host_setup(args.state, args.ticket, args.pane, args.command))
        elif args.emit == 'host' and args.command is not None:
            if args.project is None:
                raise ValueError('Incus project required')
            print(host_command(args.ticket, args.project, args.command))
        else:
            if args.cwd is None:
                raise ValueError('Guest directory is required')
            guest = guest_command(args.ticket, args.pane, args.cwd, args.monitor, args.host_ip)
            if args.emit == 'host':
                if args.project is None:
                    raise ValueError('Incus project required')
                print(host_command(args.ticket, args.project, guest))
            else:
                print(guest)
    except ValueError:
        parser.exit(1, 'Invalid pane history configuration; no command executed.\n')


if __name__ == '__main__':
    main()
