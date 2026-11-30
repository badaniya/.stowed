import importlib.util
import os
import pty
import select
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'herdr-spreader/.config/herdr-spreader/pane-history.py'


class HostPaneHistoryTests(unittest.TestCase):
    def module(self):
        self.assertTrue(SOURCE.is_file(), 'Shared pane history generator is missing')
        spec = importlib.util.spec_from_file_location('pane_history', SOURCE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_host_history_is_written_immediately_and_preserves_previous_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            state = home / 'state'
            module = self.module()
            guest = module.guest_command('abc-12', 'app', home, '')
            command = module.host_command('abc-12', 'agent-sandbox', guest)
            file = state / 'ABC-12.pane-history/app.zsh_history'
            file.parent.mkdir(parents=True)
            file.write_text('previous\n')
            setup = module.host_setup(state, 'ABC-12', 'app', command)
            env = dict(os.environ, HOME=str(home))
            result = subprocess.run(['zsh', '-dfi', '-c', 'exec_agent_sandbox(){ return 1; }; ' + setup + '; fc -l -1'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            file = state / 'ABC-12.pane-history/app.zsh_history'
            self.assertIn(command, file.read_text())
            self.assertIn('previous', file.read_text())
            self.assertIn(command, result.stdout)
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_up_arrow_after_attachment_exit_recalls_exact_host_command(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            module = self.module()
            command = module.host_command('abc-12', 'agent-sandbox', module.guest_command('abc-12', 'platform', home, ''))
            setup = module.host_setup(home / 'state', 'ABC-12', 'platform', command)
            pid, fd = pty.fork()
            if pid == 0:
                os.execve('/usr/bin/zsh', ['zsh', '-f'], dict(os.environ, HOME=str(home), TERM='xterm-256color'))  # noqa: S606
            buffer = ''
            def read(seconds):
                nonlocal buffer
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    if select.select([fd], [], [], 0.02)[0]:
                        buffer += os.read(fd, 65536).decode(errors='replace')
            try:
                read(0.2)
                script = "PS1='HOST_READY> '; exec_agent_sandbox(){ printf '\\nATTACH_ENDED\\n'; return 7; }; _buf(){ printf '\\nBUFFER=%s\\n' \"$BUFFER\"; }; zle -N _buf; bindkey '^G' _buf; " + setup + ' && ' + command
                os.write(fd, (script + '\r').encode())
                read(0.8)
                self.assertIn('ATTACH_ENDED', buffer)
                buffer = ''
                os.write(fd, b'\x1b[A\x07')
                read(0.5)
                self.assertIn('BUFFER=' + command, buffer)
            finally:
                os.kill(pid, signal.SIGHUP)
                os.close(fd)
                os.waitpid(pid, 0)

    def test_attach_private_monitor_quotes_are_preserved_as_data(self):
        from unittest.mock import patch
        path = SOURCE.with_name('agent-sandbox-attach.py')
        spec = importlib.util.spec_from_file_location('attach', path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            command = "tail -F logs | labctl-with-inputs --loggo '{template}'"
            (home / '.private_work.env').write_text('MONOREPO_MONITOR_COMMAND="' + command + '"\n')
            with patch.dict(os.environ, {'HOME': directory, 'MONOREPO_MONITOR_COMMAND': ''}):
                self.assertEqual(module.private_work('MONOREPO_MONITOR_COMMAND'), command)

    def test_app_print_sessions_is_the_newest_seed_without_startup(self):
        import shlex
        args = shlex.split(self.module().guest_command('abc-12', 'app', Path('/workspace')))
        seeds = [args[i + 1] for i, value in enumerate(args) if value == '--history']
        self.assertEqual(seeds, ['make start-infra', 'make build-services', 'make start-services', 'make print-sessions'])
        self.assertNotIn('--startup', args)

    def test_credentials_are_rejected_before_host_history_generation(self):
        module = self.module()
        with self.assertRaises(ValueError):
            module.guest_command('abc-12', 'monitor', Path('/workspace'), 'GH_TOKEN=synthetic-secret command')
        with self.assertRaises(ValueError):
            module.host_command('abc-12', 'agent-sandbox', 'PGPASSWORD=synthetic-secret command')

    def test_explicit_project_and_guest_directory_are_literal(self):
        import shlex
        module = self.module()
        guest = module.guest_command('abc-12', 'platform', Path("/workspace/a b's"), '')
        host = shlex.split(module.host_command('abc-12', 'my-project', guest))
        self.assertEqual(host[:4], ['exec_agent_sandbox', 'abc-12', 'my-project', '--command'])
        args = shlex.split(host[4])
        self.assertIn("/workspace/a b's", args)
        self.assertEqual(args[args.index('--history')+1], 'make build-tagging')
        self.assertIn('make start-tagging', args)


if __name__ == '__main__':
    unittest.main()
