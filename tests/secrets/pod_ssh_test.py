import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "secrets/.local/lib/dotfiles-secrets"


class PodSSHTests(unittest.TestCase):
    def setUp(self):
        def load(name):
            spec = importlib.util.spec_from_file_location(name, LIB / (name + ".py"))
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        self.db = load("work_db")
        self.ssh = load("ssh_db")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        known = self.home / "known_hosts"
        known.write_text("fixture")
        known.chmod(0o600)
        self.route = {
            "host": "example.invalid",
            "user": "fixture",
            "port": 22,
            "identity_file": None,
            "known_hosts": str(known),
            "sudo": False,
            "jump": None,
        }
        self.pod = {
            "namespace": "fixture",
            "pod": "postgres-0",
            "container": "postgresql",
        }
        self.profile = {
            "transport": "ssh",
            "target": "work/ssh/routes/fixture",
            "host": None,
            "port": None,
            "user": "fixture",
            "database": "fixture_db",
            "pass_entry": "work/database/fixture/password",
            "pod": self.pod,
        }
        self.secret = "synthetic ' \\ $() ; value"  # noqa: S105 - synthetic injection fixture
        self.env = dict(
            os.environ, HOME=str(self.home), PATH=str(self.bin) + ":/usr/bin:/bin"
        )
        ssh = self.bin / "ssh"
        ssh.write_text(
            '#!/usr/bin/python3\nimport os,sys\nos.execv("/bin/sh",["sh","-c",sys.argv[-1]])\n'
        )
        ssh.chmod(0o700)
        kube = self.bin / "kubectl"
        kube.write_text(
            '#!/usr/bin/python3\nimport os,sys,json\nfrom pathlib import Path\na=sys.argv[1:]\nassert a[:4]==["-n","fixture","exec","-i"] or a[:4]==["-n","fixture","exec","-it"]\nassert a[4:8]==["postgres-0","-c","postgresql","--"]\nwith (Path(os.environ["HOME"])/"kube-argv").open("a") as f:f.write(json.dumps(a)+"\\n")\nos.execvp(a[8],a[8:])\n'
        )
        kube.chmod(0o700)
        psql = self.bin / "psql"
        psql.write_text(
            '#!/usr/bin/python3\nimport os,sys\nassert os.environ["PGPASSWORD"]=="synthetic \' \\\\ $() ; value"\nassert os.environ["PGUSER"]=="fixture" and os.environ["PGDATABASE"]=="fixture_db"\nassert "PGHOST" not in os.environ\nassert sys.argv[1:]==["-X","-w","-v","ON_ERROR_STOP=1","-c","BEGIN READ ONLY; SELECT 1; ROLLBACK;"]\n'
        )
        psql.chmod(0o700)

    def test_pod_schema_and_no_host_override(self):
        try:
            self.db.validate_profile(self.profile)
        except ValueError:
            self.fail("Valid pod profile must be accepted")
        for changes in (
            {"host": "wrong.invalid"},
            {"port": 5432},
            {"pod": dict(self.pod, container="bad;command")},
        ):
            with self.assertRaises(ValueError):
                self.db.validate_profile(dict(self.profile, **changes))

    def test_two_channel_pod_smoke_literal_credentials_without_argv(self):
        with mock.patch.dict(os.environ, self.env):
            result = self.ssh.launch(
                self.route, self.profile, lambda _: self.secret, True
            )
        self.assertEqual(result, 0)
        self.assertTrue(
            (self.home / "kube-argv").is_file(), "Pod backend must invoke kubectl"
        )
        log = (self.home / "kube-argv").read_text()
        self.assertEqual(len(log.splitlines()), 2)
        self.assertNotIn(self.secret, log)

    def test_pod_preflight_failure_never_fetches(self):
        (self.bin / "kubectl").write_text("#!/bin/sh\nexit 1\n")
        fetch = mock.Mock(return_value=self.secret)
        with mock.patch.dict(os.environ, self.env), self.assertRaises(RuntimeError):
            self.ssh.launch(self.route, self.profile, fetch, True)
        fetch.assert_not_called()
