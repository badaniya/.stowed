import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'herdr-spreader/.config/herdr-spreader/private-env.sh'
COORDINATOR = ROOT / 'herdr-spreader/.config/herdr-spreader/monorepo-worktree-sandbox.sh'


class PrivateEnvTests(unittest.TestCase):
    def get(self, line, exported=None):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / '.private_work.env').write_text(line)
            env = dict(os.environ, HOME=str(home))
            env.pop('MONOREPO_MONITOR_COMMAND', None)
            if exported is not None:
                env['MONOREPO_MONITOR_COMMAND'] = exported
            return subprocess.run(['bash', '-c', 'source "$1"; private_env MONOREPO_MONITOR_COMMAND', 'bash', str(HELPER)], env=env, capture_output=True, text=True)

    def test_inner_template_quotes_are_literal_not_missing(self):
        command = "tail -F logs | labctl-with-inputs loggo stream -t '{template}'"
        result = self.get('MONOREPO_MONITOR_COMMAND=' + command + '\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.rstrip('\n'), command)

    def test_outer_quotes_and_last_line_without_newline(self):
        command = "tail -F logs | labctl-with-inputs loggo stream -t '{template}'"
        result = self.get('export MONOREPO_MONITOR_COMMAND="' + command + '"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.rstrip('\n'), command)

    def test_values_are_never_evaluated_and_exported_value_wins(self):
        command = '$(printf unexpected) $HOME `printf unexpected`'
        result = self.get('MONOREPO_MONITOR_COMMAND=' + command + '\n')
        self.assertEqual(result.stdout.rstrip('\n'), command)
        self.assertEqual(self.get('MONOREPO_MONITOR_COMMAND=ignored\n', exported='chosen').stdout.strip(), 'chosen')

    def test_monitor_validation_precedes_base_worktree_creation(self):
        text = COORDINATOR.read_text()
        self.assertLess(text.index('validate_monitor_configuration || exit 1'), text.index('WS_DEFER_WORKSPACE=true bash'))


if __name__ == '__main__':
    unittest.main()
