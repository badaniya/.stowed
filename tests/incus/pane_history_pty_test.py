"""Explicit disposable-guest Up Arrow checks; never run real stack commands."""
import fcntl
import os
import pty
import re
import select
import signal
import struct
import tempfile
import termios
import time
import unittest
from pathlib import Path


@unittest.skipUnless(os.environ.get('GUEST_PANE_HISTORY_TEST') == '1', 'Disposable guest only')
class PaneHistoryPTYTests(unittest.TestCase):
    def read(self, seconds=0.3):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if select.select([self.fd], [], [], 0.02)[0]:
                try:
                    self.buffer += os.read(self.fd, 65536).decode(errors='replace')
                except OSError:
                    break

    def clean(self):
        text = re.sub(r'\x1b\][^\x07]*(?:\x07|\x1b\\)', '', self.buffer)
        return re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)

    def exercise(self, pane, commands, startup=False):
        with tempfile.TemporaryDirectory(prefix='pane-history-pty-') as temporary:
            home = Path(temporary)
            for name in ['.zshrc', '.zprofile']:
                (home / name).write_bytes((Path('/etc/skel') / name).read_bytes())
            with (home / '.zshrc').open('a') as rc:
                rc.write("\n_dump_pane_buffer(){ printf '\\nPANE_BUFFER=%s\\n' \"$BUFFER\"; }; zle -N _dump_pane_buffer; bindkey -M viins '^G' _dump_pane_buffer; bindkey -M vicmd '^G' _dump_pane_buffer\n")
            binary = home / 'bin'
            binary.mkdir()
            fake = binary / 'lazydocker'
            fake.write_text('#!/bin/sh\necho SYNTHETIC_TOOL_READY\ntrap "exit 0" INT TERM\nwhile :; do sleep 0.2; done\n')
            fake.chmod(0o700)
            args = ['/usr/local/bin/labctl-pane-shell', '--ticket', 'fixture-12', '--pane', pane, '--cwd', str(home)]
            for command in commands:
                args.extend(['--history', command])
            if startup:
                args.append('--startup')
            pid, self.fd = pty.fork()
            if pid == 0:
                env = {'HOME': str(home), 'PATH': str(binary) + ':/usr/local/bin:/usr/bin:/bin', 'TERM': 'xterm-256color', 'COLORTERM': 'truecolor', 'LANG': 'C.UTF-8', 'USER': 'fixture'}
                os.execve(args[0], args, env)  # noqa: S606 -- fixed installed helper and synthetic argv
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 140, 0, 0))
            self.buffer = ''
            try:
                deadline = time.monotonic() + 30
                expected = 'SYNTHETIC_TOOL_READY' if startup else '❯'
                while expected not in self.clean() and time.monotonic() < deadline:
                    self.read(0.2)
                self.assertIn(expected, self.clean())
                if startup:
                    os.write(self.fd, b'\x03')
                    deadline = time.monotonic() + 5
                    while '❯' not in self.clean() and time.monotonic() < deadline:
                        self.read(0.2)
                    self.assertIn('❯', self.clean())
                self.buffer = ''
                for command in reversed(commands):
                    os.write(self.fd, b'\x1b[A')
                    self.read(0.2)
                    os.write(self.fd, b'\x07')
                    self.read(0.2)
                    self.assertIn('PANE_BUFFER=' + command, self.clean())
                    self.buffer = ''
                os.write(self.fd, b'\x15')
                self.read(0.2)
                history = home / '.local/state/labctl/pane-history/fixture-12' / pane / 'history'
                self.assertTrue(history.is_file())
                self.assertEqual(history.stat().st_mode & 0o777, 0o600)
                for command in commands:
                    self.assertIn(command, history.read_text())
            finally:
                try:
                    group = os.tcgetpgrp(self.fd)
                    if group > 0 and group != os.getpgrp():
                        os.killpg(group, signal.SIGHUP)
                except ProcessLookupError:
                    pass
                with __import__('contextlib').suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGHUP)
                os.close(self.fd)
                os.waitpid(pid, 0)

    def test_database(self):
        self.exercise('db', ['make setup-config-db'])

    def test_platform(self):
        self.exercise('platform', ['make build-tagging', 'make start-tagging'])

    def test_app(self):
        self.exercise('app', ['make start-infra', 'make build-services', 'make start-services', 'make print-sessions'])

    def test_lazydocker_returns_to_guest_shell(self):
        self.exercise('lazydocker', ['lazydocker'], True)

    def test_monitor_returns_to_guest_shell(self):
        self.exercise('monitor', ["printf 'SYNTHETIC_TOOL_READY\\n'; while :; do sleep 0.2; done"], True)


if __name__ == '__main__':
    unittest.main()
