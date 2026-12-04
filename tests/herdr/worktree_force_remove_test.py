"""Ordinary mono/multirepo deletion shares explicit, scoped build cancellation."""
import fcntl
import grp
import json
import os
import shlex
import shutil
import signal
import subprocess
import time
from contextlib import suppress

import multirepo_remove_test as fixtures
import review_force_remove_test as worker_fixtures


class WorktreeForceRemoveTests(fixtures.MultirepoMonoRemoveTests):
    def setUp(self):
        super().setUp()
        self.key = 'MULTI-12-MONO'
        self.env['XDG_STATE_HOME'] = str(self.root / 'state')
        self.state = self.root / 'state/herdr-spreader'
        self.state.mkdir(parents=True)
        self.scripts = self.root / 'scripts'
        self.scripts.mkdir()
        for name in ('monorepo-worktree-sandbox-remove.sh', 'multirepo-worktree-sandbox-remove.sh',
                     'private-env.sh', 'multirepo-worktree.sh', 'cancel-review-bootstrap.py'):
            shutil.copy(fixtures.SCRIPTS / name, self.scripts / name)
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
        self.normal = self.workspace / 'ABC-123'
        self.git('-C', str(self.workspace / 'master/mono-repo'), 'worktree', 'add', '-q',
                 '-b', 'tester/ABC-123', str(self.normal), 'master')
        (self.normal / 'local-edits').write_text('preserve when requested')

    start_worker = worker_fixtures.ForceReviewRemoveTests.start_worker

    def remove(self, *args, shared=False, fail_destroy=False):
        name = 'monorepo-worktree-sandbox-remove.sh' if shared else 'multirepo-worktree-sandbox-remove.sh'
        return subprocess.run(['bash', str(self.scripts / name), *args],
                              env=dict(self.env, TEST_FAIL_DESTROY=str(fail_destroy).lower()),
                              capture_output=True, text=True, timeout=20)

    def test_multirepo_default_never_implicitly_cancels_active_worker(self):
        worker = self.start_worker()
        result = self.remove(self.key)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertEqual(self.log.read_text(), '')
        self.assert_preserved(self.key)

    def test_multirepo_force_can_combine_with_keep_worktrees(self):
        worker = self.start_worker()
        unrelated = self.start_worker('MULTI-12')
        result = self.remove(f'{self.key} --force --keep-worktrees')
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertIsNone(unrelated.poll())
        self.assert_preserved(self.key)
        self.assert_preserved('MULTI-12')

    def test_normal_force_cancels_then_removes_ticket_branch(self):
        worker = self.start_worker('ABC-123')
        result = self.remove('ABC-123', '--force', shared=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertFalse(self.normal.exists())
        self.assertEqual(self.git('-C', str(self.workspace / 'master/mono-repo'), 'branch', '--list', 'tester/ABC-123'), '')
        self.assert_preserved('MULTI-12')

    def test_normal_force_cancels_user_launched_setuid_sg_child(self):
        # sg retains effective root while waiting, even for the user's own group.
        # Using /proc directory ownership must not reject this owned descendant.
        sg = shutil.which('sg', path=os.environ['PATH'])
        if sg is None or os.getuid() == 0 or not (os.stat(sg).st_mode & 0o4000):
            self.skipTest('requires a setuid sg binary and an unprivileged caller')
        group = shlex.quote(grp.getgrgid(os.getgid()).gr_name)
        self.worker.write_text(self.worker.read_text().replace(
            'sleep 120 &', f"{shlex.quote(sg)} {group} -c 'exec sleep 120' &"))
        worker = self.start_worker('ABC-123')
        child = int((self.root / 'state/ABC-123.child').read_text())
        proc = fixtures.Path(f'/proc/{child}')
        deadline = time.monotonic() + 5
        while proc.stat().st_uid != 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(proc.stat().st_uid, 0, 'fixture must reproduce root-owned /proc metadata')
        result = self.remove('ABC-123', '--force', '--keep-worktrees', shared=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertTrue((self.normal / 'local-edits').exists())

    def test_normal_default_and_unknown_lock_holder_remain_blocked(self):
        worker = self.start_worker('ABC-123', verified=False)
        for flags in ([], ['--force']):
            with self.subTest(flags=flags):
                result = self.remove('ABC-123', *flags, shared=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(worker.poll())
                self.assertEqual(self.log.read_text(), '')
                self.assertTrue(self.normal.exists())

    def test_legacy_unlocked_worker_requires_explicit_force_and_log_identity(self):
        self.worker.write_text(self.worker.read_text().replace(
            'exec 9>"$XDG_STATE_HOME/herdr-spreader/$1.lock"\nflock 9',
            'exec >>"$XDG_STATE_HOME/herdr-spreader/$1.log" 2>&1'))
        worker = self.start_worker('ABC-123')
        result = self.remove('ABC-123', '--keep-worktrees', shared=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertEqual(self.log.read_text(), '')
        result = self.remove('ABC-123', '--force', '--keep-worktrees', shared=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        worker.wait(timeout=5)
        self.assertTrue((self.normal / 'local-edits').exists())

    def test_shared_cancellation_helper_is_declared_for_provisioning(self):
        manifest = json.loads((fixtures.SCRIPTS.parents[2] / 'scripts/action-configs.json').read_text())
        self.assertIn('herdr-spreader/.config/herdr-spreader/cancel-review-bootstrap.py',
                      manifest['tools']['herdr-spreader']['files'])

    def test_creation_lock_is_held_by_detached_worker_after_launcher_exits(self):
        source = (fixtures.SCRIPTS / 'monorepo-worktree-sandbox.sh').read_text()
        block = source.split('# Review launches already inherit fd 9', 1)[1].split('# Validate private launch inputs', 1)[0]
        block = '# Review launches already inherit fd 9' + block
        marker = self.root / 'inherited-ready'
        code = ('set -euo pipefail\nreview_mode=false\nstate_dir=$1\nticket=$2\n' + block +
                '\nsetsid bash -c \'touch "$1"; exec sleep 120\' _ "$3" >/dev/null 2>&1 &\nprintf "%s" "$!"\n')
        result = subprocess.run(['bash', '-c', code, '_', str(self.state), 'ABC-123', str(marker)],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        child = int(result.stdout)
        def cleanup():
            with suppress(ProcessLookupError):
                os.killpg(child, signal.SIGKILL)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(marker.exists())
        with (self.state / 'ABC-123.lock').open() as lock, self.assertRaises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        retry = subprocess.run(['bash', '-c', 'set -euo pipefail; review_mode=false; state_dir=$1; ticket=$2;\n' + block,
                                '_', str(self.state), 'ABC-123'], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(retry.returncode, 0)
        self.assertIn('already preparing/building or being deleted', retry.stderr)

    def test_unlocked_pre_worker_launcher_is_not_bypassed_or_signalled(self):
        marker = self.root / 'pre-worker-ready'
        self.worker.write_text('touch "$READY_FILE"\nsleep 120\n')
        parent = subprocess.Popen(['bash', str(self.worker), 'ABC-123', 'feature/test'],
                                  env=dict(self.env, READY_FILE=str(marker), SANDBOX_BOOTSTRAP_WORKER='false'),
                                  start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def cleanup():
            with suppress(ProcessLookupError):
                os.killpg(parent.pid, signal.SIGKILL)
            parent.wait(timeout=5)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(marker.exists())
        result = self.remove('ABC-123', '--force', '--keep-worktrees', shared=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(parent.poll())
        self.assertEqual(self.log.read_text(), '')

    def test_force_refuses_foreign_normal_worktree_before_cancelling(self):
        worker = self.start_worker('ABC-123')
        (self.normal / '.git').write_text(f'gitdir: {self.root}/foreign/worktrees/ABC-123\n')
        result = self.remove('ABC-123', '--force', shared=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(worker.poll())
        self.assertEqual(self.log.read_text(), '')
