import importlib.util
import os
import pty
import select
import shlex
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'herdr-spreader/.config/herdr-spreader'


class PaneLaunchTests(unittest.TestCase):
    def module(self):
        path = SCRIPTS / 'pane-launch.py'
        self.assertTrue(path.is_file(), 'Private startup publisher is missing')
        spec = importlib.util.spec_from_file_location('pane_launch', path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_private_literal_unique_files(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state with 'quotes"
            body = "printf '%s\\n' 'literal $value'\n"
            commands = [module.publish(state, 'app', body) for _ in range(2)]
            self.assertNotEqual(*commands)
            for command in commands:
                verb, path = shlex.split(command)
                self.assertEqual(verb, 'source')
                file = Path(path)
                self.assertEqual(file.read_text(), body)
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(file.parent.stat().st_mode & 0o777, 0o700)
                self.assertLess(len(command.encode()), 1024)
                self.assertEqual(subprocess.check_output(['zsh', '-f', '-c', command], text=True), 'literal $value\n')

    def test_unsafe_state_is_rejected(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'real').mkdir()
            (root / 'link').symlink_to(root / 'real', target_is_directory=True)
            for state in (root / 'link', root / 'link' / 'nested'):
                with self.assertRaises((ValueError, OSError)):
                    module.publish(state, 'app', 'true')
            (root / 'unsafe').mkdir(mode=0o777)
            (root / 'unsafe').chmod(0o777)
            with self.assertRaises((ValueError, OSError)):
                module.publish(root / 'unsafe', 'app', 'true')

    def test_shared_writable_group_is_rejected_but_private_group_is_allowed(self):
        module = self.module()
        info = SimpleNamespace(st_mode=0o40770, st_uid=os.getuid(), st_gid=os.getgid())
        owner = SimpleNamespace(pw_name='owner', pw_uid=os.getuid(), pw_gid=os.getgid())
        other = SimpleNamespace(pw_name='other', pw_uid=os.getuid() + 1, pw_gid=os.getgid())
        with patch.object(module.grp, 'getgrgid', return_value=SimpleNamespace(gr_mem=[])), \
             patch.object(module.pwd, 'getpwall', return_value=[owner]), \
             patch.object(module.pwd, 'getpwnam', side_effect=lambda name: owner if name == 'owner' else other):
            self.assertTrue(module.safe_directory(info))
            with patch.object(module.pwd, 'getpwall', return_value=[owner, other]):
                self.assertFalse(module.safe_directory(info))

    def test_publication_failure_has_no_invocation_or_partial_launch(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            with patch.object(module.os, 'fsync', side_effect=OSError('fixture write failure')), self.assertRaises(OSError):
                module.publish(state, 'app', 'true')
            self.assertEqual(list(state.iterdir()), [])
            result = subprocess.run(['python3', str(SCRIPTS / 'pane-launch.py'), '--state', str(state), '--pane', 'app'],
                                    input='GH_TOKEN=secret true', text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertNotIn('secret', result.stderr)

    def test_bad_pane_and_body_rejected(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            for pane, body in [('../escape', 'true'), ('app', ''), ('app', 'bad\x00body'), ('app', 'GH_TOKEN=secret true')]:
                with self.assertRaises(ValueError):
                    module.publish(Path(temporary), pane, body)

    def test_canonical_input_executes_full_body_and_preserves_history(self):
        module = self.module()
        spec = importlib.util.spec_from_file_location('history', SCRIPTS / 'pane-history.py')
        assert spec is not None and spec.loader is not None
        history = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(history)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reconnect = history.host_command('abc-12', 'agent-sandbox', history.guest_command('abc-12', 'app', root))
            body = '# ' + 'padding' * 1000 + '\n' + history.host_setup(root / 'history', 'ABC-12', 'app', reconnect) + '\n' + reconnect + '\nprintf "BODY_END\\n"\n'
            invocation = module.publish(root / 'state', 'app', body)
            # Queue input before starting zsh: reproduce the canonical startup window deterministically.
            master, slave = pty.openpty()
            attrs = termios.tcgetattr(slave)
            attrs[3] |= termios.ICANON
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            prefix = "exec_agent_sandbox(){ return 7; }; "
            os.write(master, (prefix + invocation + '\n').encode())
            process = subprocess.Popen(['zsh', '-f', '-i'], stdin=slave, stdout=slave, stderr=slave,
                                       env=dict(os.environ, HOME=temporary, TERM='xterm-256color',
                                                ZDOTDIR=str(root / 'config')), start_new_session=True)
            output = b''
            def read_until(marker):
                nonlocal output
                deadline = time.monotonic() + 5
                while marker not in output and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.05)[0]:
                        output += os.read(master, 65536)
                self.assertIn(marker, output)
            try:
                read_until(b'BODY_END')
                file = root / 'history/ABC-12.pane-history/app.zsh_history'
                self.assertIn(reconnect, file.read_text())
                os.write(master, b"_buf(){ printf '\\nRECALLED=%s\\n' \"$BUFFER\"; }; zle -N _buf; bindkey '^G' _buf\n")
                time.sleep(0.1)
                os.write(master, b'\x1b[A\x07')
                # The last typed setup command is newer than reconnect; go back once more.
                os.write(master, b'\x1b[A\x07')
                read_until(('RECALLED=' + reconnect).encode())
            finally:
                process.kill()
                process.wait(timeout=5)
                os.close(master)
                os.close(slave)

    def test_all_build_commands_are_published(self):
        source = (SCRIPTS / 'monorepo-worktree-sandbox.sh').read_text()
        for name in ('monitor', 'lazydocker', 'db', 'platform', 'app'):
            self.assertIn(f'{name}=$(publish_pane_command {name} "${name}") || return 1', source)


if __name__ == '__main__':
    unittest.main()
