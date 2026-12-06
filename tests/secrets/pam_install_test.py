"""Exercise the installer's PAM migration without touching system PAM files."""
import ast
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / 'secrets/.local/bin/setup-pass-auto-unlock'
HOOK = 'session optional pam_exec.so quiet /usr/local/libexec/dotfiles-secrets-auto-unlock --pam\n'
HEADER = '# here are more per-package modules (the "Additional" block)\n'
END = '# end of pam-auth-update config\n'


class PamInstallTests(unittest.TestCase):
    def migrate(self, text):
        tree = ast.parse(SCRIPT.read_text())
        code = next(ast.literal_eval(node.value) for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == 'pam_installer' for t in node.targets))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'common-session'
            path.write_text(text)
            # Redirect filesystem paths; only the external PAM regeneration is mocked.
            def redirect(name):
                return Path(folder) / Path(name).name
            migration = Path(folder) / 'migration.py'
            migration.write_text(code)
            with patch('pathlib.Path', side_effect=redirect), patch('subprocess.run'):
                runpy.run_path(str(migration))
            return path.read_text()

    def test_rerun_preserves_hook_inside_generated_block(self):
        text = HEADER + 'session optional pam_systemd.so\n' + HOOK + END
        self.assertEqual(self.migrate(text), text)

    def test_only_legacy_hook_outside_generated_block_is_removed(self):
        managed = HEADER + HOOK + END
        text = managed + '\n# Optional machine-bound GPG unlock after the OS session opens.\n' + HOOK
        self.assertEqual(self.migrate(text), managed + '\n')

    def test_unrelated_admin_lines_are_preserved_byte_for_byte(self):
        text = HEADER + END + '# custom dotfiles-secrets-auto-unlock note\n\n\n'
        self.assertEqual(self.migrate(text), text)


if __name__ == '__main__':
    unittest.main()
