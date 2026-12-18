import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


class LocalStateTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'scripts/bootstrap-local-state.py'
        self.assertTrue(path.is_file(), 'Safe local bootstrap state helper is missing')
        spec = importlib.util.spec_from_file_location('local_state_tests', path)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'repo'
        self.home = Path(self.temp.name) / 'home'
        self.root.mkdir()
        self.home.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.base = self.root / 'claude/.claude/settings.base.json'
        self.base.parent.mkdir(parents=True)
        self.base.write_text(json.dumps({'theme': 'dark'}))

    def test_git_filter_missing_then_idempotent(self):
        self.assertFalse(self.module.check_state('git-filter', self.root, self.home))
        self.module.ensure_state('git-filter', self.root, self.home)
        self.assertTrue(self.module.check_state('git-filter', self.root, self.home))
        self.assertEqual(subprocess.check_output(['git', '-C', str(self.root), 'config', '--get', 'filter.pi-settings.smudge']).strip(), b'cat')
        before = (self.root / '.git/config').read_bytes()
        self.module.ensure_state('git-filter', self.root, self.home)
        self.assertEqual((self.root / '.git/config').read_bytes(), before)
        subprocess.run(['git', '-C', str(self.root), 'config', '--unset', 'filter.pi-settings.smudge'], check=True)
        self.assertFalse(self.module.check_state('git-filter', self.root, self.home))

    def test_inherited_git_directory_cannot_redirect_configuration(self):
        other = self.home / 'other-repo'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        before = (other / '.git/config').read_bytes()
        with mock.patch.dict(os.environ, {'GIT_DIR': str(other / '.git')}):
            self.module.ensure_state('git-filter', self.root, self.home)
        self.assertEqual((other / '.git/config').read_bytes(), before)
        self.assertTrue(self.module.check_state('git-filter', self.root, self.home))

    def test_custom_filter_requires_consent(self):
        subprocess.run(['git', '-C', str(self.root), 'config', 'filter.pi-settings.clean', 'custom-filter'], check=True)
        with self.assertRaises(RuntimeError):
            self.module.ensure_state('git-filter', self.root, self.home)
        self.assertEqual(subprocess.check_output(['git', '-C', str(self.root), 'config', '--get', 'filter.pi-settings.clean']).strip(), b'custom-filter')

    def test_custom_smudge_filter_requires_consent(self):
        subprocess.run(['git', '-C', str(self.root), 'config', 'filter.pi-settings.smudge', 'custom-smudge'], check=True)
        with self.assertRaises(RuntimeError):
            self.module.ensure_state('git-filter', self.root, self.home)
        self.assertEqual(subprocess.check_output(['git', '-C', str(self.root), 'config', '--get', 'filter.pi-settings.smudge']).strip(), b'custom-smudge')

    def test_missing_claude_created_privately(self):
        self.assertFalse(self.module.check_state('claude-settings', self.root, self.home))
        self.module.ensure_state('claude-settings', self.root, self.home)
        live = self.home / '.claude/settings.json'
        self.assertEqual(json.loads(live.read_text()), {'theme': 'dark'})
        self.assertEqual(live.stat().st_mode & 0o777, 0o600)

    def test_existing_preferences_and_private_env_preserved(self):
        live = self.home / '.claude/settings.json'
        live.parent.mkdir()
        live.write_text('{"theme":"light","env":{"PRIVATE_SETTING":"fixture-only"}}\n')
        before = live.read_bytes()
        self.module.ensure_state('claude-settings', self.root, self.home)
        self.assertEqual(live.read_bytes(), before)

    def test_unknown_symlink_and_invalid_base_fail_closed(self):
        folder = self.home / '.claude'
        folder.mkdir()
        other = self.home / 'independent'
        other.write_text('preserve')
        (folder / 'settings.json').symlink_to(other)
        with self.assertRaises(RuntimeError):
            self.module.ensure_state('claude-settings', self.root, self.home)
        self.assertEqual(other.read_text(), 'preserve')
        (folder / 'settings.json').unlink()
        self.base.write_text('invalid JSON')
        with self.assertRaises(ValueError):
            self.module.ensure_state('claude-settings', self.root, self.home)
        self.assertFalse((folder / 'settings.json').exists())


if __name__ == '__main__':
    unittest.main()
