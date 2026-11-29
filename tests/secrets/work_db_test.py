import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


class WorkDBTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'secrets/.local/lib/dotfiles-secrets/work_db.py'
        self.assertTrue(path.is_file(), 'Private DB reference helper is missing')
        spec = importlib.util.spec_from_file_location('work_db_tests', path)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.folder = self.home / '.private_work_db'
        self.folder.mkdir(mode=0o700)
        self.config = self.folder / 'config.json'
        self.profile = {'transport': 'deferred-cloud', 'target': 'example', 'host': 'db.example.invalid',
                        'user': 'example', 'database': 'example', 'port': 5432,
                        'pass_entry': 'work/database/cloud-001/password'}
        self.save()

    def save(self):
        self.config.write_text(json.dumps({'schema': 1, 'profiles': {'example': self.profile}}))
        self.config.chmod(0o600)

    def test_helper_installed_outside_repository_still_reads_private_profiles(self):
        copied = self.home / '.local/lib/dotfiles-secrets/work_db.py'
        copied.parent.mkdir(parents=True)
        copied.write_text((ROOT / 'secrets/.local/lib/dotfiles-secrets/work_db.py').read_text())
        spec = importlib.util.spec_from_file_location('installed_work_db_test', copied)
        assert spec is not None and spec.loader is not None
        installed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installed)
        self.assertIn('example', installed.load_profiles(self.config, self.home))

    def test_settings_reference_only_and_strict_permissions(self):
        self.assertEqual(self.module.load_profiles(self.config, self.home)['example'], self.profile)
        self.profile['password'] = str(mock.sentinel.not_a_real_secret)
        self.save()
        with self.assertRaises(ValueError):
            self.module.load_profiles(self.config, self.home)
        self.profile.pop('password')
        self.save()
        self.config.chmod(0o644)
        with self.assertRaises(ValueError):
            self.module.load_profiles(self.config, self.home)

    def test_private_directory_link_cannot_place_metadata_in_public_checkout(self):
        self.config.unlink()
        self.folder.rmdir()
        public = self.home / '.stowed/private-data'
        public.mkdir(parents=True, mode=0o700)
        self.folder.symlink_to(public)
        self.save()
        with self.assertRaises(ValueError):
            self.module.load_profiles(self.config, self.home)

    def test_deferred_transport_does_not_fetch_credentials(self):
        fetch = mock.Mock()
        with self.assertRaises(RuntimeError):
            self.module.prepare_delivery(self.profile, fetch=fetch)
        fetch.assert_not_called()

    def test_sandbox_without_approved_delivery_does_not_fetch(self):
        self.profile['transport'] = 'sandbox'
        fetch = mock.Mock()
        with self.assertRaises(RuntimeError):
            self.module.prepare_delivery(self.profile, fetch=fetch)
        fetch.assert_not_called()

    def test_memory_payload_is_compatible_with_existing_broker(self):
        value = str(mock.sentinel.synthetic_password)
        payload = self.module.environment_blob(self.profile, value)
        path = ROOT / 'incus/.local/lib/labctl/credential-broker.py'
        spec = importlib.util.spec_from_file_location('work_db_broker_test', path)
        assert spec is not None and spec.loader is not None
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        validated = broker.validate_payload(payload)
        environment = broker.parse_environment(base64.b64decode(validated['data']).decode())
        self.assertEqual(environment['PGPASSWORD'], value)
        self.assertEqual(environment['PGHOST'], 'db.example.invalid')

    def test_unspecified_libpq_defaults_are_not_guessed(self):
        self.profile.update(host=None, port=None)
        payload = self.module.environment_blob(self.profile, str(mock.sentinel.synthetic_password))
        text = base64.b64decode(payload['data']).decode()
        self.assertNotIn('PGHOST=', text)
        self.assertNotIn('PGPORT=', text)

    def test_cli_checks_and_deferred_launch_never_invoke_pass(self):
        store = self.home / '.password-store'
        encrypted = store / (self.profile['pass_entry'] + '.gpg')
        encrypted.parent.mkdir(parents=True)
        encrypted.write_bytes(b'ciphertext-reference-fixture')
        binary = self.home / 'bin'
        binary.mkdir()
        marker = self.home / 'unexpected-pass-call'
        stub = binary / 'pass'
        stub.write_text('#!/bin/sh\ntouch "$HOME/unexpected-pass-call"\nexit 99\n')
        stub.chmod(0o700)
        env = dict(os.environ, HOME=str(self.home), PATH=str(binary) + ':/usr/bin:/bin')
        env.pop('PASSWORD_STORE_DIR', None)
        command = [sys.executable, str(ROOT / 'secrets/.local/bin/work-db'), '--profile', 'example']
        checked = subprocess.run(command + ['--check'], env=env, capture_output=True)
        deferred = subprocess.run(command, env=env, capture_output=True)
        self.assertEqual(checked.returncode, 0)
        self.assertEqual(deferred.returncode, 78)
        self.assertFalse(marker.exists())

    def test_ssh_preflight_fails_before_pass_lookup(self):
        self.profile['transport'] = 'ssh'
        self.profile['target'] = 'work/ssh/routes/example'
        self.save()
        known = self.home / 'known_hosts'
        known.write_text('synthetic-host-key-reference')
        known.chmod(0o600)
        route = {'host': 'gateway.example.invalid', 'user': 'example', 'port': 22,
                 'identity_file': None, 'known_hosts': str(known), 'sudo': True, 'jump': None}
        targets = self.home / 'synthetic-encrypted-route.json'
        targets.write_text(json.dumps({'schema': 1, 'routes': [route]}))
        route_cipher = self.home / '.password-store/work/ssh/routes/example.gpg'
        route_cipher.parent.mkdir(parents=True)
        route_cipher.write_bytes(b'encrypted-route-fixture')
        encrypted = self.home / '.password-store' / (self.profile['pass_entry'] + '.gpg')
        encrypted.parent.mkdir(parents=True)
        encrypted.write_bytes(b'ciphertext-reference-fixture')
        binary = self.home / 'bin'
        binary.mkdir()
        stub = binary / 'pass'
        stub.write_text('#!' + sys.executable + '\nimport sys,os\nfrom pathlib import Path\nh=Path(os.environ["HOME"])\nif sys.argv[-1]=="work/ssh/routes/example":\n (h/"route-called").touch()\n print((h/"synthetic-encrypted-route.json").read_text())\nelse:\n (h/"db-pass-called").touch()\n sys.exit(255)\n')
        stub.chmod(0o700)
        stub = binary / 'ssh'
        stub.write_text('#!/bin/sh\ntouch "$HOME/ssh-called"\nexit 255\n')
        stub.chmod(0o700)
        env = dict(os.environ, HOME=str(self.home), PATH=str(binary) + ':/usr/bin:/bin')
        env.pop('PASSWORD_STORE_DIR', None)
        command = [sys.executable, str(ROOT / 'secrets/.local/bin/work-db'), '--profile', 'example']
        checked = subprocess.run(command + ['--check'], env=env, capture_output=True)
        self.assertEqual(checked.returncode, 0)
        self.assertFalse((self.home / 'route-called').exists())
        result = subprocess.run(command, env=env, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.home / 'ssh-called').exists())
        self.assertTrue((self.home / 'route-called').exists())
        self.assertFalse((self.home / 'db-pass-called').exists())

    def test_deferred_opaque_route_reference_is_checked_without_decryption(self):
        self.profile['target'] = 'work/ssh/routes/example'
        self.save()
        encrypted = self.home / '.password-store' / (self.profile['pass_entry'] + '.gpg')
        encrypted.parent.mkdir(parents=True)
        encrypted.write_bytes(b'ciphertext-reference-fixture')
        result = subprocess.run([sys.executable, str(ROOT / 'secrets/.local/bin/work-db'), '--profile', 'example', '--check'],
                                env=dict(os.environ, HOME=str(self.home), PASSWORD_STORE_DIR=str(self.home / '.password-store')),
                                capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_secret_never_becomes_process_arguments(self):
        self.profile['transport'] = 'sandbox'
        value = str(mock.sentinel.synthetic_password)
        deliver = mock.Mock()
        self.module.prepare_delivery(self.profile, fetch=lambda _: value, deliver=deliver)
        deliver.assert_called_once()
        self.assertIsInstance(deliver.call_args.args[0], dict)


if __name__ == '__main__':
    unittest.main()
