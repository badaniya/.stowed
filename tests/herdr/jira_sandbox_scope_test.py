"""Sandbox Jira calls must use the pass-scoped work wrapper, never raw Jira."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'herdr-spreader/.config/herdr-spreader'


class JiraSandboxScopeTest(unittest.TestCase):
    def test_preflight_uses_explicit_work_wrapper_without_creating_state_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checker = home / '.stowed/scripts/action-tools.py'
            checker.parent.mkdir(parents=True)
            checker.write_text('raise SystemExit(0)\n')
            binary = home / '.local/bin'
            binary.mkdir(parents=True)
            raw = binary / 'jira'
            raw.write_text('#!/bin/sh\necho raw-jira-forbidden >&2\nexit 99\n')
            raw.chmod(0o700)
            wrapper = binary / 'jira-work'
            wrapper.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >"$HOME/scoped-call"\nexit 1\n')
            wrapper.chmod(0o700)
            env = dict(os.environ, HOME=str(home), PATH=str(binary) + ':/usr/bin:/bin', REVIEW_MODE='false', SANDBOX_BOOTSTRAP_WORKER='false')
            result = subprocess.run(['bash', str(SCRIPTS / 'monorepo-worktree-sandbox.sh'), 'ABC-12', 'fixture/branch'], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('raw-jira-forbidden', result.stderr)
            self.assertEqual((home / 'scoped-call').read_text().splitlines(), ['issue', 'view', 'ABC-12', '--raw'])
            self.assertFalse((home / '.local/state/herdr-spreader').exists())

    def test_missing_dependency_fails_before_jira_or_state_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checker = home / '.stowed/scripts/action-tools.py'
            checker.parent.mkdir(parents=True)
            checker.write_text('raise SystemExit(1)\n')
            binary = home / '.local/bin'
            binary.mkdir(parents=True)
            wrapper = binary / 'jira-work'
            wrapper.write_text('#!/bin/sh\ntouch "$HOME/jira-called"\nexit 1\n')
            wrapper.chmod(0o700)
            env = dict(os.environ, HOME=str(home), PATH='/usr/bin:/bin', REVIEW_MODE='false', SANDBOX_BOOTSTRAP_WORKER='false')
            result = subprocess.run(['bash', str(SCRIPTS / 'monorepo-worktree-sandbox.sh'), 'ABC-12', 'fixture/branch'], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((home / 'jira-called').exists())
            self.assertFalse((home / '.local/state/herdr-spreader').exists())
            self.assertIn('sandbox-create', result.stderr)

    def test_all_sandbox_jira_calls_use_work_wrapper(self):
        regular = (SCRIPTS / 'monorepo-worktree-sandbox.sh').read_text()
        review = (SCRIPTS / 'monorepo-review-sandbox.sh').read_text()
        self.assertNotIn('jira issue view', regular)
        self.assertNotIn('jira issue view', review)
        self.assertIn('jira-work', regular)
        self.assertIn('jira-work', review)


if __name__ == '__main__':
    unittest.main()
