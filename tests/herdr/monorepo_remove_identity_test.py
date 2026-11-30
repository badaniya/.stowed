"""Wrong-action deletion must fail visibly before destructive commands."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / 'herdr-spreader/.config/herdr-spreader'


class NormalRemoveIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.workspace = self.home / 'workspace'
        self.workspace.mkdir()
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.log = self.home / 'mutations'
        self.log.touch()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_') and k not in
                    ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR')}
        self.env.update(HOME=str(self.home), WS_ROOT=str(self.workspace), WS_OWNER='fixture',
                        MONOREPO_NAME='mono-repo', XDG_STATE_HOME=str(self.home / 'state'),
                        PATH=str(self.bin) + ':/usr/bin:/bin', TEST_MUTATIONS=str(self.log))
        (self.home / '.local/bin').mkdir(parents=True)
        self.command(self.home / '.local/bin/labctl', 'printf "labctl %s\\n" "$*" >>"$TEST_MUTATIONS"')
        self.command(self.bin / 'sg', 'bash -c "$3"')
        self.command(self.bin / 'sudo', 'printf "sudo %s\\n" "$*" >>"$TEST_MUTATIONS"')
        self.workspaces = self.home / 'workspaces.json'
        self.workspaces.write_text(json.dumps({'result': {'workspaces': [
            {'label': 'REVIEW-ABC-123 - Review', 'workspace_id': 'wReview'}]}}))
        self.command(self.bin / 'herdr', 'if [[ $1 == workspace && $2 == list ]]; then cat "' + str(self.workspaces) + '"; else printf "herdr %s\\n" "$*" >>"$TEST_MUTATIONS"; fi')
        (self.workspace / 'REVIEW-ABC-123').mkdir()
        (self.workspace / 'REVIEW-ABC-123/user-data').write_text('preserve')

    def command(self, path, body):
        path.write_text('#!/bin/bash\nset -euo pipefail\n' + body + '\n')
        path.chmod(0o700)

    def remove(self, *args):
        return subprocess.run(['bash', str(SCRIPTS / 'monorepo-worktree-sandbox-remove.sh'), *args],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def assert_review_preserved(self):
        self.assertEqual(self.log.read_text(), '')
        self.assertEqual((self.workspace / 'REVIEW-ABC-123/user-data').read_text(), 'preserve')

    def test_explicit_review_identity_points_to_correct_action(self):
        result = self.remove('REVIEW-ABC-123')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Delete MONOREPO-REVIEW', result.stderr)
        self.assertIn('Nothing was deleted', result.stderr)
        self.assertEqual(result.returncode, 64)
        self.assertTrue(result.stderr.startswith('Warn:'), result.stderr)
        self.assert_review_preserved()

    def test_plain_ticket_with_only_review_target_never_succeeds_or_destroys(self):
        for args in [('ABC-123',), ('ABC-123 --keep-worktrees',), ('ABC-123', '--force')]:
            with self.subTest(args=args):
                result = self.remove(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Delete MONOREPO-REVIEW', result.stderr)
                self.assertIn('Nothing was deleted', result.stderr)
                self.assertEqual(result.returncode, 64)
                self.assertTrue(result.stderr.startswith('Warn:'), result.stderr)
                self.assert_review_preserved()

    def test_registry_only_review_not_confused_with_normal_ticket(self):
        self.workspaces.write_text('{"result":{"workspaces":[]}}')
        registry = self.home / 'state/labctl/sandboxes.json'
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({'schema_version': 1, 'sandboxes': {'review-abc-123': {'status': 'created'}}}))
        result = self.remove('ABC-123')
        self.assertEqual(result.returncode, 64)
        self.assertTrue(result.stderr.startswith('Warn:'), result.stderr)
        self.assertIn('Delete MONOREPO-REVIEW', result.stderr)
        self.assert_review_preserved()

    def test_genuinely_missing_target_remains_an_error(self):
        import shutil
        shutil.rmtree(self.workspace / 'REVIEW-ABC-123')
        self.workspaces.write_text('{"result":{"workspaces":[]}}')
        result = self.remove('ABC-123')
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith('Error:'), result.stderr)
        self.assertEqual(self.log.read_text(), '')

    def test_workspace_only_wrong_action_is_a_warning(self):
        import shutil
        shutil.rmtree(self.workspace / 'REVIEW-ABC-123')
        result = self.remove('ABC-123')
        self.assertEqual(result.returncode, 64)
        self.assertTrue(result.stderr.startswith('Warn:'), result.stderr)
        self.assertEqual(self.log.read_text(), '')

    def test_registry_only_normal_target_is_still_supported(self):
        registry = self.home / 'state/labctl/sandboxes.json'
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({'schema_version': 1, 'sandboxes': {'abc-123': {'status': 'created'}}}))
        result = self.remove('ABC-123 --keep-worktrees')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('labctl destroy ABC-123 --yes', self.log.read_text())
        self.assertNotIn('REVIEW', self.log.read_text())

    def test_both_types_can_coexist_without_normal_action_touching_review(self):
        ordinary = self.workspace / 'ABC-123'
        ordinary.mkdir()
        (ordinary / 'user-data').write_text('ordinary')
        result = self.remove('ABC-123 --keep-worktrees')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('labctl destroy ABC-123 --yes', self.log.read_text())
        self.assertNotIn('REVIEW', self.log.read_text())
        self.assertEqual((self.workspace / 'REVIEW-ABC-123/user-data').read_text(), 'preserve')

    def test_workspace_only_exact_normal_target_is_supported(self):
        self.workspaces.write_text(json.dumps({'result': {'workspaces': [
            {'label': 'ABC-123 - Ordinary', 'workspace_id': 'wNormal'},
            {'label': 'REVIEW-ABC-123 - Review', 'workspace_id': 'wReview'}]}}))
        result = self.remove('ABC-123 --keep-worktrees')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('herdr workspace close wNormal', self.log.read_text())
        self.assertNotIn('wReview', self.log.read_text())

    def test_destroyed_normal_record_does_not_authorize_review_deletion(self):
        registry = self.home / 'state/labctl/sandboxes.json'
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({'schema_version': 1, 'sandboxes': {'abc-123': {'status': 'destroyed'}}}))
        result = self.remove('ABC-123 --keep-worktrees')
        self.assertNotEqual(result.returncode, 0)
        self.assert_review_preserved()

    def test_missing_target_failure_is_recorded_by_notify_wrapper(self):
        result = subprocess.run(['bash', str(SCRIPTS / 'monorepo-worktree-sandbox-remove-notify.sh'), 'ABC-123'],
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        logs = list((self.home / 'state/herdr/action-errors').glob('*.log'))
        self.assertTrue(any('Delete MONOREPO-REVIEW' in p.read_text() for p in logs))
        self.assertEqual(result.returncode, 64)
        self.assertEqual(json.loads(logs[0].with_suffix('.json').read_text())['level'], 'Warn')
        self.assert_review_preserved()

    def test_malformed_registry_fails_closed(self):
        registry = self.home / 'state/labctl/sandboxes.json'
        registry.parent.mkdir(parents=True)
        registry.write_text('broken')
        result = self.remove('ABC-123')
        self.assertNotEqual(result.returncode, 0)
        self.assert_review_preserved()


if __name__ == '__main__':
    unittest.main()
