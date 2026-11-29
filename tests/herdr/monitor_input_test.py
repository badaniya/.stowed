import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / 'herdr-spreader/.config/herdr-spreader/validate-monitor.py'


class MonitorInputTests(unittest.TestCase):
    def check(self, command):
        return subprocess.run(['python3', str(FILE)], input=command, capture_output=True, text=True)

    def test_legacy_file_command_fails_without_exposing_path(self):
        result = self.check('loggo stream -t /home/fixture/private-template.tpl')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('/home/fixture', result.stdout + result.stderr)
        self.assertIn('labctl-with-inputs', result.stderr)

    def test_memory_wrapper_and_generic_monitor_are_accepted(self):
        for command in ["labctl-with-inputs loggo stream -t '{template}'", 'tail -F service.log', "tail -F service.log | labctl-with-inputs loggo stream --template='{template}'"]:
            result = self.check(command)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_placeholder_and_unwrapped_loggo_rejected(self):
        for command in ['loggo stream', 'labctl-with-inputs loggo stream -t other', "bash -c 'loggo stream -t other'", "labctl-with-inputs loggo stream -t other | printf -t '{template}'"]:
            self.assertNotEqual(self.check(command).returncode, 0)

    def test_monitor_preflight_precedes_workspace_and_worker_creation(self):
        source = FILE.with_name('monorepo-worktree-sandbox.sh').read_text()
        self.assertIn('validate_monitor_configuration', source)
        self.assertLess(source.rindex('validate_monitor_configuration'), source.rindex('\nprepare_state\n'))


if __name__ == '__main__':
    unittest.main()
