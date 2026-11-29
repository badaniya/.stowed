"""Run inside a disposable guest; input/history are synthetic, never host secrets."""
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


@unittest.skipUnless(os.environ.get('GUEST_BASH_UI_TEST') == '1', 'Run explicitly inside the disposable image guest')
class GuestPTYTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bash-ui-test-')
        home = Path(self.temp.name)
        payload = os.environ.get('GUEST_BASH_PAYLOAD', '/usr/local/share/labctl/bash/interactive.bash')
        (home / '.bashrc').write_text('source ' + payload + '\nprintf "\\nUI_STARTUP_READY\\n"\n')
        (home / 'select-me').write_text('synthetic\n')
        (home / 'picked-dir').mkdir()
        self.home = home
        (home / 'tmp').mkdir()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(home)
            os.environ.update(HOME=str(home), TMPDIR=str(home / 'tmp'), TERM='xterm-256color', FZF_CTRL_T_COMMAND='printf select-me')
            result = subprocess.run(['/bin/bash', '--noprofile', '-i'], shell=False, check=False)
            os._exit(result.returncode)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 100, 0, 0))
        self.buffer = ''
        deadline = time.monotonic() + 30
        while 'UI_STARTUP_READY' not in self.buffer and time.monotonic() < deadline:
            self.read(0.2)
        self.assertIn('UI_STARTUP_READY', self.buffer)
        self.read(0.5)
        self.command("printf '\\nREADY_OK\\n'")
        self.expect('READY_OK')

    def stop_shell(self, pid, fd):
        try:
            foreground = os.tcgetpgrp(fd)
            if foreground > 0 and foreground != os.getpgrp():
                os.killpg(foreground, signal.SIGHUP)
        except ProcessLookupError:
            pass
        os.close(fd)
        os.waitpid(pid, 0)

    def tearDown(self):
        self.stop_shell(self.pid, self.fd)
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
        self.assertRegex(text, r'[\r\n]' + re.escape(value) + r'\r?\n')

    def test_two_open_shells_share_history(self):
        original = self.fd
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.home)
            os.environ.update(HOME=str(self.home), TMPDIR=str(self.home / 'tmp'), TERM='xterm-256color')
            result = subprocess.run(['/bin/bash', '--noprofile', '-i'], shell=False, check=False)
            os._exit(result.returncode)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 100, 0, 0))
        try:
            self.fd = fd
            self.read(3)
            self.fd = original
            self.command('echo SHARED_ONE')
            self.fd = fd
            self.command('true')
            self.command('history')
            self.assertIn('echo SHARED_ONE', self.buffer)
            self.command('echo SHARED_TWO')
            self.fd = original
            self.command('true')
            self.command('history')
            self.assertIn('echo SHARED_TWO', self.buffer)
        finally:
            self.fd = original
            self.stop_shell(pid, fd)

    def test_editor_and_theme(self):
        self.command("[[ ${BLE_VERSION:-} ]] && bleopt color_scheme && printf '\\nEDITOR_OK\\n'")
        self.expect('EDITOR_OK')
        self.assertIn('catppuccin_mocha', self.buffer)

    def test_ctrl_bracket_word_delete_and_insert(self):
        self.buffer = ''
        self.send('echo VI_OK junk')
        self.read(0.3)
        self.send('\x1bbdw\r')
        self.expect('VI_OK')
        self.command("printf '\\nINSERT_RETURN_OK\\n'")
        self.expect('INSERT_RETURN_OK')

    def test_completion_suggestion_and_undo(self):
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
        text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', self.read(2))
        self.assertIn('SUGGESTION_SYNTHETIC_OK', text)
        self.send('\x15')
        self.read(0.3)
        self.send('echo VI_UNDO junk')
        self.read(0.3)
        self.send('\x1bbdwu\r')
        self.expect('VI_UNDO junk')

    def test_fzf_directory_selection(self):
        self.send('\x1bc')
        self.read(0.8)
        self.send('\r')
        self.read(0.8)
        self.command('pwd')
        self.expect(str(self.home / 'picked-dir'))

    def test_fzf_history_accept_and_cancel(self):
        self.command('echo HISTORY_SYNTHETIC_OK')
        self.expect('HISTORY_SYNTHETIC_OK')
        self.buffer = ''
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

    def test_fzf_file_selection(self):
        self.send('echo ')
        self.send('\x14')
        self.read(0.8)
        self.send('\r')
        self.read(0.5)
        self.send('\r')
        self.expect('select-me')


if __name__ == '__main__':
    unittest.main()
