"""Pane-local shell history preparation uses data, never executes service seeds."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'incus/.local/share/labctl/pane-shell.py'


class PaneHistoryTests(unittest.TestCase):
    def module(self):
        self.assertTrue(SOURCE.is_file(), 'Guest pane shell helper is missing')
        spec = importlib.util.spec_from_file_location('pane_shell', SOURCE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_ordered_platform_history_is_private_and_not_auto_run(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            commands = ['make build-tagging', 'make start-tagging']
            dotdir = self.module().prepare_session(home, 'abc-12', 'platform', commands, False)
            rc = (dotdir / '.zshrc').read_text()
            self.assertLess(rc.index('make build-tagging'), rc.index('make start-tagging'))
            self.assertIn('print -rs --', rc)
            self.assertIn('fc -W', rc)
            self.assertNotIn('zsh -c', rc)
            self.assertEqual(dotdir.stat().st_mode & 0o777, 0o700)
            self.assertEqual((dotdir / '.zshrc').stat().st_mode & 0o777, 0o600)

    def test_symlink_history_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            base = home / '.local/state/labctl/pane-history'
            base.mkdir(parents=True)
            outside = home / 'outside'
            outside.mkdir()
            (base / 'abc-12').symlink_to(outside)
            with self.assertRaises(ValueError):
                self.module().prepare_session(home, 'abc-12', 'app', ['make start-services'], False)
            self.assertEqual(list(outside.iterdir()), [])

    def test_explicit_bash_history_keeps_legacy_shell_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            module = self.module()
            seeds = ['make build-tagging', 'make start-tagging']
            dotdir = module.prepare_session(home, 'abc-12', 'platform', seeds, False)
            rc = module.prepare_bash_session(dotdir, seeds, False)
            result = subprocess.run(['bash', '--noprofile', '--rcfile', str(rc), '-ic', 'history'], env=dict(os.environ, HOME=str(home), LABCTL_PANE_CWD=str(home)), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('make build-tagging', result.stdout)
            self.assertIn('make start-tagging', result.stdout)

    def test_four_app_seeds_recall_print_sessions_first_without_running_make(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            commands = ['make start-infra', 'make build-services', 'make start-services', 'make print-sessions']
            module = self.module()
            dotdir = module.prepare_session(home, 'abc-12', 'app', commands, False)
            rc = (dotdir / '.zshrc').read_text()
            result = subprocess.run(['zsh', '-dfi', '-c', 'make(){ print UNEXPECTED_EXECUTION; }; source "$1"; fc -l -1', 'zsh', str(dotdir / '.zshrc')],
                                    env=dict(os.environ, HOME=str(home)), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('make print-sessions', result.stdout)
            self.assertNotIn('UNEXPECTED_EXECUTION', result.stdout)
            self.assertNotIn('zsh -c', rc)
            self.assertLess(rc.index('make start-services'), rc.index('make print-sessions'))
            with self.assertRaises(ValueError):
                module.prepare_session(home, 'abc-12', 'app', commands + ['extra'], False)

    def test_app_seed_list_and_monitor_have_separate_contexts(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            module = self.module()
            app = module.prepare_session(home, 'abc-12', 'app', ['make start-infra', 'make build-services', 'make start-services'], False)
            monitor = module.prepare_session(home, 'abc-12', 'monitor', ['printf synthetic'], True)
            self.assertNotEqual(app, monitor)
            self.assertIn('make build-services', (app / '.zshrc').read_text())
            self.assertNotIn('make build-services', (monitor / '.zshrc').read_text())
            self.assertIn('zsh -c', (monitor / '.zshrc').read_text())


if __name__ == '__main__':
    unittest.main()
