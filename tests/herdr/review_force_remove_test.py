"""Force teardown cancels only a verified review bootstrap session."""
import importlib.util
import os
import shutil
import signal
import subprocess
import time
import unittest
from contextlib import suppress
from unittest.mock import patch

import monorepo_review_remove_test as fixtures

SCRIPT = fixtures.SCRIPT


class ForceReviewRemoveTests(fixtures.ReviewMonoRemoveTests):
    def setUp(self):
        super().setUp()
        self.scripts = self.root / 'scripts'
        self.scripts.mkdir()
        for name in ('monorepo-review-sandbox-remove.sh', 'private-env.sh', 'cancel-review-bootstrap.py'):
            source = SCRIPT.with_name(name)
            if source.exists():
                shutil.copy(source, self.scripts / name)
        self.worker = self.scripts / 'monorepo-worktree-sandbox.sh'
        self.worker.write_text('''#!/usr/bin/env bash
set -eu
exec 9>"$XDG_STATE_HOME/herdr-spreader/$1.lock"
flock 9
sleep 120 &
printf '%s' "$!" >"$XDG_STATE_HOME/$1.child"
touch "$XDG_STATE_HOME/$1.ready"
wait
''')

    def remove(self, *args, fail_destroy=False):
        return subprocess.run(['bash', str(self.scripts / SCRIPT.name), self.key, *args],
                              env=dict(self.env, TEST_FAIL_DESTROY=str(fail_destroy).lower()),
                              capture_output=True, text=True, timeout=20)

    def start_worker(self, key=None, verified=True):
        key = key or self.key
        env = dict(self.env, SANDBOX_BOOTSTRAP_WORKER='true')
        if verified:
            command = ['bash', str(self.worker), key, 'feature/review']
        else:
            command = ['bash', '-c', 'exec 9>"$1"; flock 9; touch "$2"; sleep 120', '_',
                       str(self.state / f'{key}.lock'), str(self.root / f'state/{key}.ready')]
        process = subprocess.Popen(command, env=env, start_new_session=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def cleanup():
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        self.addCleanup(cleanup)
        ready = self.root / f'state/{key}.ready'
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(ready.exists(), 'fixture worker did not acquire its lock')
        return process

    def test_force_cancels_worker_then_deletes_and_preserves_unrelated_worker(self):
        worker = self.start_worker()
        unrelated = self.start_worker('REVIEW-JIRA-99999')
        result = self.remove('--force')
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertIsNone(unrelated.poll(), 'another review worker was interrupted')
        self.assertIn('Warn:', result.stdout + result.stderr)
        self.assert_cleaned()

    def test_default_deletion_refuses_active_worker(self):
        worker = self.start_worker()
        result = self.remove()
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertEqual(self.log.read_text(), '')
        self.assertTrue(self.project.exists())

    def test_force_escalates_only_the_verified_session_when_term_is_ignored(self):
        self.worker.write_text(self.worker.read_text().replace('sleep 120 &', "trap '' TERM\nsleep 120 &"))
        worker = self.start_worker()
        result = self.remove('--keep-worktrees', '--force')
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertEqual(worker.returncode, -signal.SIGKILL)
        self.assertTrue((self.project / 'dirty-file').exists())

    def test_force_without_active_worker_keeps_normal_cleanup_checks(self):
        result = self.remove('--force')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_cleaned()

    def test_force_refuses_delete_if_a_detached_child_keeps_the_lock(self):
        self.worker.write_text(self.worker.read_text().replace('sleep 120 &', 'setsid sleep 120 &'))
        worker = self.start_worker()
        child = int((self.root / f'state/{self.key}.child').read_text())
        def cleanup_child():
            with suppress(ProcessLookupError):
                os.kill(child, signal.SIGKILL)
        self.addCleanup(cleanup_child)
        result = self.remove('--force')
        self.assertNotEqual(result.returncode, 0)
        worker.wait(timeout=5)
        self.assertIn('lock is still held', result.stderr)
        self.assertTrue(self.project.exists())
        self.assertNotIn('labctl destroy', self.log.read_text())

    def test_reused_leader_pid_is_rejected_without_signalling_new_session(self):
        helper = SCRIPT.with_name('cancel-review-bootstrap.py')
        spec = importlib.util.spec_from_file_location('cancel_bootstrap', helper)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original = {'pid': 100, 'uid': os.getuid(), 'sid': 100, 'pgid': 100, 'start': '1', 'state': 'S'}
        reused = dict(original, start='2')
        with (patch.object(module, 'processes', side_effect=[[original], [reused]]),
              patch.object(module, 'verified_worker', return_value=True),
              patch.object(module, 'process', return_value=reused),
              patch.object(module, 'send') as send):
            with self.assertRaisesRegex(RuntimeError, 'PID was reused'):
                module.cancel(self.worker, self.key, self.state / f'{self.key}.lock')
            send.assert_not_called()

    def test_force_refuses_unknown_lock_holder(self):
        worker = self.start_worker(verified=False)
        result = self.remove('--force')
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertNotIn('labctl destroy', self.log.read_text())
        self.assertTrue(self.project.exists())

    def test_force_with_keep_worktrees_keeps_files_and_branch(self):
        worker = self.start_worker()
        result = self.remove('--force', '--keep-worktrees')
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertTrue((self.project / 'dirty-file').exists())
        self.assertEqual(self.git('-C', str(self.bare), 'rev-parse', 'alice/JIRA-12345').strip(), self.commit)

    def test_force_does_not_cancel_worker_for_invalid_worktree(self):
        worker = self.start_worker()
        (self.project / '.git').write_text(f'gitdir: {self.root}/foreign/worktrees/{self.key}\n')
        result = self.remove('--force')
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertNotIn('labctl destroy', self.log.read_text())


if __name__ == '__main__':
    unittest.main()
