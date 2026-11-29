"""Explicit disposable-guest PTY acceptance with synthetic histories/files only."""
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path


@unittest.skipUnless(os.environ.get('GUEST_ZSH_UI_TEST') == '1', 'Run explicitly inside a prepared disposable guest')
class GuestZshPTYTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='zsh-ui-test-')
        self.home = Path(self.temp.name)
        for name in ['.bashrc', '.zshrc', '.zprofile']:
            (self.home / name).write_bytes((Path('/etc/skel') / name).read_bytes())
        with (self.home / '.zshrc').open('a') as startup:
            startup.write('\nprintf "\\nZSH_STARTUP_READY\\n"\n')
        (self.home / 'select-me').write_text('synthetic\n')
        (self.home / 'picked-dir').mkdir()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(self.home)
            env = {'HOME': str(self.home), 'PATH': '/usr/local/bin:/usr/bin:/bin', 'TERM': 'xterm-256color', 'COLORTERM': 'truecolor', 'LANG': 'C.UTF-8', 'USER': 'fixture', 'SHELL': '/bin/bash', 'FZF_CTRL_T_COMMAND': 'printf select-me'}
            result = subprocess.run(['/bin/bash', '--noprofile', '-i'], env=env, shell=False, check=False)
            os._exit(result.returncode)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 110, 0, 0))
        self.buffer = ''
        deadline = time.monotonic() + 30
        while 'ZSH_STARTUP_READY' not in self.buffer and time.monotonic() < deadline:
            self.read(0.2)
        self.assertIn('ZSH_STARTUP_READY', self.buffer)
        self.read(0.3)
        self.command("printf '\\nREADY_OK\\n'")
        self.expect('READY_OK')

    def stop_shell(self):
        try:
            foreground = os.tcgetpgrp(self.fd)
            if foreground > 0 and foreground != os.getpgrp():
                os.killpg(foreground, signal.SIGHUP)
        except ProcessLookupError:
            pass
        os.close(self.fd)
        os.waitpid(self.pid, 0)

    def tearDown(self):
        self.stop_shell()
        self.temp.cleanup()

    def read(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    break
                if b'\x1b[6n' in data:
                    os.write(self.fd, b'\x1b[1;1R')
                self.buffer += data.decode(errors='replace')
        return self.buffer

    def send(self, value):
        os.write(self.fd, value.encode())

    def command(self, value):
        self.buffer = ''
        self.send(value + '\r')
        self.read(0.8)

    def expect(self, value):
        text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', self.read(1))
        text = re.sub(r'\x1b\].*?(?:\x07|\x1b\\)', '', text, flags=re.S)
        self.assertRegex(text, r'[\r\n]' + re.escape(value) + r'\r?\n')

    def test_bash_entrypoint_hands_off_to_zsh_and_plugins_load(self):
        self.command("[[ -n $ZSH_VERSION && -n $ZVM_VERSION ]] && (( ${+functions[_zsh_autosuggest_start]} )) && (( ${+functions[forgit::log]} )) && (( ${+functions[_carapace_boot]} )) && (( ${+functions[__zoxide_z]} )) && printf '\\nPLUGINS_OK\\n'")
        self.expect('PLUGINS_OK')
        self.assertNotIn('🤞', self.buffer)
        self.assertNotIn('🫵', self.buffer)
        self.assertNotIn('💪', self.buffer)

    def test_arrows_vi_editing_and_colors(self):
        self.command('echo ARROWS_READY')
        self.expect('ARROWS_READY')
        self.assertIn('❯', self.buffer)
        self.assertIn('38;2;250;179;135', self.buffer)
        self.buffer = ''
        self.send('echo VI_OK junk')
        self.read(0.3)
        self.send('\x1b')
        self.read(0.5)
        self.assertIn('❮', self.buffer)
        self.assertIn('38;2;245;224;220', self.buffer)
        self.send('bdwi\r')
        self.expect('VI_OK')
        self.command("printf '\\nINSERT_OK\\n'")
        self.expect('INSERT_OK')

    def test_completion_and_suggestions(self):
        self.buffer = ''
        self.send('cat select-m')
        self.read(0.3)
        self.send('\t')
        self.read(1)
        self.send('\r')
        self.expect('synthetic')
        self.command('echo SUGGESTION_SYNTHETIC_OK')
        self.buffer = ''
        self.send('echo SUGGESTION_SYN')
        text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', self.read(1))
        self.assertIn('SUGGESTION_SYNTHETIC_OK', text)
        self.send('\x15')

    def test_directory_selection_and_zoxide(self):
        self.send('\x1bc')
        self.read(0.8)
        self.send('\r')
        self.read(0.5)
        self.command('pwd')
        self.expect(str(self.home / 'picked-dir'))
        self.command('cd ..; zoxide add "$HOME/picked-dir"; z picked-dir; pwd')
        self.expect(str(self.home / 'picked-dir'))

    def test_fzf_history_accept_cancel_and_file_pick(self):
        self.command('echo HISTORY_SYNTHETIC_OK')
        self.send('\x12')
        self.read(0.5)
        self.send('HISTORY_SYNTHETIC_OK')
        self.read(0.5)
        self.send('\r')
        self.read(0.5)
        self.send('\r')
        self.expect('HISTORY_SYNTHETIC_OK')
        self.send('\x12')
        self.read(0.5)
        self.send('\x03')
        self.read(0.5)
        self.command("printf '\\nFZF_CANCEL_OK\\n'")
        self.expect('FZF_CANCEL_OK')
        self.buffer = ''
        self.send('echo ')
        self.send('\x14')
        self.read(0.8)
        self.send('\r')
        self.read(0.5)
        self.send('\r')
        self.expect('select-me')


if __name__ == '__main__':
    unittest.main()
