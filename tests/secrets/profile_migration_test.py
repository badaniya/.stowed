import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ProfileMigrationTests(unittest.TestCase):
    def migrate(self, text):
        path = ROOT / 'secrets/.local/lib/dotfiles-secrets/profile_migration.py'
        self.assertTrue(path.exists(), 'profile migration helper is missing')
        spec = importlib.util.spec_from_file_location('profile_migration', path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.migrate_profile(text)

    def test_new_profile_keeps_content_and_adds_alias(self):
        text = 'export FIXTURE=value\n'
        result = self.migrate(text)
        self.assertTrue(result.startswith(text))
        self.assertIn('alias pass="$HOME/.local/bin/pass-unlocked"', result)
        self.assertNotIn('pass-auto-unlock', result)
        self.assertEqual(self.migrate(result), result)

    def test_legacy_block_replaced_without_changing_surroundings(self):
        block = ('# BEGIN DOTFILES PASS AUTO UNLOCK\n'
                 'if [ -x "$HOME/.local/bin/pass-auto-unlock" ]; then\n'
                 '  "$HOME/.local/bin/pass-auto-unlock" --quiet || true\nfi\n'
                 'alias pass="$HOME/.local/bin/pass-unlocked"\n'
                 '# END DOTFILES PASS AUTO UNLOCK')
        result = self.migrate('before\n' + block + '\nafter\n')
        self.assertTrue(result.startswith('before\n'))
        self.assertTrue(result.endswith('\nafter\n'))
        self.assertNotIn('pass-auto-unlock', result)
        self.assertEqual(self.migrate(result), result)

    def test_ambiguous_blocks_refused(self):
        begin = '# BEGIN DOTFILES PASS AUTO UNLOCK\n'
        end = '# END DOTFILES PASS AUTO UNLOCK\n'
        for text in (begin, end, end + begin, begin + end + begin + end):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.migrate(text)


if __name__ == '__main__':
    unittest.main()
