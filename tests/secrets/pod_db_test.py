import json
import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "secrets/.local/lib/dotfiles-secrets/ssh_db_pod.sh"


class PodFIFOTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(HELPER.is_file(), "pod FIFO helper is missing")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name)
        client = self.bin / "psql"
        client.write_text(
            '#!/usr/bin/python3\nimport os,sys\nassert os.environ["PGPASSWORD"] == "synthetic \' \\\\ $() ; value"\nassert os.environ["PGUSER"]=="fixture"\nassert os.environ["PGDATABASE"]=="fixture_db"\nassert "PGHOST" not in os.environ\nassert sys.argv[1:3]==["-X","-w"]\nprint("CLIENT_OK")\n'
        )
        client.chmod(0o700)
        self.env = dict(
            os.environ,
            PATH=str(self.bin) + ":/usr/bin:/bin",
            PGHOST="must-not-inherit",
            PGPASSWORD="must-not-inherit",
        )

    def receiver(self):
        p = subprocess.Popen(
            ["bash", str(HELPER), "receive"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env,
        )
        self.addCleanup(lambda: self.stop(p))
        assert p.stdin is not None and p.stdout is not None
        ready = json.loads(p.stdout.readline())
        path = Path(ready["socket"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        return p, path

    @staticmethod
    def stop(p):
        if p.poll() is None:
            assert p.stdin is not None
            if not p.stdin.closed:
                p.stdin.close()
            try:
                p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for s in (p.stdin, p.stdout, p.stderr):
            if s and not s.closed:
                s.close()

    def test_literal_delivery_no_secret_output_and_cleanup(self):
        p, path = self.receiver()
        assert p.stdin is not None and p.stdout is not None
        secret = "synthetic ' \\ $() ; value"  # noqa: S105 - synthetic injection fixture
        p.stdin.write((secret + "\nfixture\nfixture_db\n\n\n").encode())
        p.stdin.flush()
        self.assertEqual(json.loads(p.stdout.readline()), {"loaded": True})
        c = subprocess.run(
            ["bash", str(HELPER), "consume", str(path)],
            env=self.env,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(c.stdout, b"CLIENT_OK\n")
        self.assertNotIn(secret.encode(), c.stdout + c.stderr)
        p.wait(timeout=5)
        self.assertFalse(path.parent.exists())

    def test_inherited_setgid_is_cleared_on_private_directory(self):
        tool = self.bin / "mktemp"
        tool.write_text(
            '#!/bin/bash\nd=$(/usr/bin/mktemp "$@") || exit\nchmod g+s "$d"\nprintf "%s\\n" "$d"\n'
        )
        tool.chmod(0o700)
        p, path = self.receiver()
        self.assertEqual(path.parent.stat().st_mode & 0o7777, 0o700)

    def test_control_eof_removes_waiting_fifo(self):
        p, path = self.receiver()
        assert p.stdin is not None
        p.stdin.close()
        p.wait(timeout=5)
        self.assertFalse(path.parent.exists())

    def test_control_eof_after_load_stops_blocked_writer(self):
        p, path = self.receiver()
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write(b"synthetic\nfixture\nfixture_db\n\n\n")
        p.stdin.flush()
        self.assertEqual(json.loads(p.stdout.readline()), {"loaded": True})
        p.stdin.close()
        p.wait(timeout=5)
        self.assertFalse(path.parent.exists())

    def test_invalid_fifo_path_is_rejected_without_client(self):
        r = subprocess.run(
            ["bash", str(HELPER), "consume", "/tmp/not-approved"],  # noqa: S108 - intentionally rejected path
            env=self.env,
            capture_output=True,
            timeout=5,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn(b"CLIENT_OK", r.stdout)

    def test_oversized_credential_rejected_and_cleaned(self):
        p, path = self.receiver()
        assert p.stdin is not None
        p.stdin.write(b"x" * 8193 + b"\n")
        p.stdin.flush()
        p.wait(timeout=5)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(path.parent.exists())

    def test_unsafe_fifo_permissions_rejected(self):
        p, path = self.receiver()
        path.chmod(0o666)
        r = subprocess.run(
            ["bash", str(HELPER), "consume", str(path)],
            env=self.env,
            capture_output=True,
            timeout=5,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn(b"CLIENT_OK", r.stdout)

    def test_consumer_failure_still_cleans_fifo(self):
        p, path = self.receiver()
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write(b"synthetic\nfixture\nfixture_db\n\n\n")
        p.stdin.flush()
        self.assertEqual(json.loads(p.stdout.readline()), {"loaded": True})
        (self.bin / "psql").write_text("#!/bin/sh\nexit 2\n")
        r = subprocess.run(
            ["bash", str(HELPER), "consume", str(path)],
            env=self.env,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(r.returncode, 2)
        p.wait(timeout=5)
        self.assertFalse(path.parent.exists())

    def test_absent_consumer_times_out_and_cleans_fifo(self):
        p, path = self.receiver()
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write(b"synthetic\nfixture\nfixture_db\n\n\n")
        p.stdin.flush()
        self.assertEqual(json.loads(p.stdout.readline()), {"loaded": True})
        p.wait(timeout=65)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(path.parent.exists())

    def test_termination_cleans_metadata(self):
        p, path = self.receiver()
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=5)
        self.assertFalse(path.parent.exists())
