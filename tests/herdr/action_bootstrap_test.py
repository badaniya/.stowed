import fnmatch
import importlib.util
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tomllib

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / 'herdr-spreader/.config/herdr-spreader/action-bootstrap.sh'


class FrontDoorTests(unittest.TestCase):
    def test_public_and_present_private_actions_have_correct_front_door(self):
        manifest = json.loads((ROOT / 'scripts/action-tools.json').read_text())
        files = list((ROOT / 'herdr/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions').glob('*.toml'))
        self.assertEqual(sum(not path.is_symlink() for path in files), 13)
        for path in files:
            argv = shlex.split(tomllib.loads(path.read_text())['command'])
            self.assertEqual(argv[0], 'bash', path.name)
            self.assertTrue(argv[1].endswith('/action-bootstrap.sh'), path.name)
            expected = [r['scope'] for r in manifest['routes'] if fnmatch.fnmatchcase(path.name, r['pattern'])]
            self.assertEqual(argv[2:5], ['--scope', expected[0], '--'])
            self.assertEqual(argv[5], 'python3')
            self.assertEqual(argv[7], 'run')

    def test_missing_python_reports_explicit_prerequisite(self):
        self.assertTrue(FRONT.is_file(), 'Shared Bash front door is missing')
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(['/bin/bash', str(FRONT), '--scope', 'notes', '--', 'printf', 'fixture'],
                                    env={'PATH': directory, 'HOME': directory}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Python', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_existing_runner_captures_bootstrap_failure_before_child(self):
        path = ROOT / 'herdr-spreader/.config/herdr-spreader/herdr-action-errors.py'
        spec = importlib.util.spec_from_file_location('scoped_error_runner_test', path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'action.log'
            fd = os.open(log, os.O_CREAT | os.O_WRONLY, 0o600)
            with mock.patch.object(module, 'create_log', return_value=(fd, log)), \
                    mock.patch.object(module, 'finish_failure'), \
                    mock.patch.object(module.subprocess, 'Popen') as popen:
                process = popen.return_value
                process.poll.return_value = 1
                process.wait.return_value = 1
                code = module.run_action('fixture', ['printf', 'literal argument'], bootstrap_scope='notes')
                self.assertEqual(code, 1)
                command = popen.call_args.args[0]
                self.assertIn('--scope', command)
                self.assertEqual(command[-2:], ['printf', 'literal argument'])


if __name__ == '__main__':
    unittest.main()
