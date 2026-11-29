import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


class SSHDBTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'secrets/.local/lib/dotfiles-secrets/ssh_db.py'
        self.assertTrue(path.is_file(), 'SSH DB adapter is missing')
        spec = importlib.util.spec_from_file_location('ssh_db_tests', path)
        assert spec and spec.loader
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        remote_bin = self.home / 'remote-bin'
        remote_bin.mkdir()
        fake_client = remote_bin / 'psql'
        fake_client.write_text('#!/bin/sh\nexit 0\n')
        fake_client.chmod(0o700)
        self.remote_env = dict(os.environ, PATH=str(remote_bin) + ':/usr/bin:/bin')
        self.known = self.home / 'known_hosts'
        self.known.write_text('synthetic-host-key-reference')
        self.known.chmod(0o600)
        self.route = {'host': 'db-gateway.example.invalid', 'user': 'example', 'port': 22,
                      'identity_file': None, 'known_hosts': str(self.known), 'sudo': True, 'jump': None}

    def test_encrypted_reference_check_does_not_decrypt(self):
        entry = 'work/ssh/routes/example'
        encrypted = self.home / '.password-store' / (entry + '.gpg')
        encrypted.parent.mkdir(parents=True)
        encrypted.write_bytes(b'ciphertext-fixture')
        with mock.patch.object(self.module.subprocess, 'run') as command:
            self.assertTrue(self.module.reference_exists(self.home, entry))
            command.assert_not_called()

    def test_encrypted_route_load_fetches_only_on_launch(self):
        fetch = mock.Mock(return_value=json.dumps({'schema': 1, 'routes': [self.route]}))
        routes = self.module.load_route(self.home, 'work/ssh/routes/example', fetch=fetch)
        self.assertEqual(routes, [self.route])
        fetch.assert_called_once_with('work/ssh/routes/example')

    def test_failover_only_for_availability_before_db_password_fetch(self):
        first = self.route.copy()
        second = self.route.copy()
        second['jump'] = {'host': 'backup.example.invalid', 'user': 'example', 'port': 22, 'identity_file': None}
        process = mock.Mock()
        profile = {'pass_entry': 'work/database/example/password', 'host': None, 'port': None, 'user': 'example', 'database': 'example'}
        fetch = mock.Mock(return_value=str(mock.sentinel.synthetic_password))
        with mock.patch.object(self.module, 'start_control', side_effect=[self.module.TransportFailure(True), (process, str(self.home / 'credential.sock'))]) as start, \
                mock.patch.object(self.module, 'read_message', return_value={'loaded': True}), \
                mock.patch.object(self.module, 'close_control'), \
                mock.patch.object(self.module.subprocess, 'run') as command:
            command.return_value.returncode = 0
            self.assertEqual(self.module.launch([first, second], profile, fetch), 0)
            self.assertEqual(start.call_count, 2)
            fetch.assert_called_once()
        fetch.reset_mock()
        with mock.patch.object(self.module, 'start_control', side_effect=self.module.TransportFailure(False)) as start, \
                mock.patch.object(self.module, 'close_control'), self.assertRaises(RuntimeError):
            self.module.launch([first, second], profile, fetch)
        self.assertEqual(start.call_count, 1)
        fetch.assert_not_called()

    def test_real_ssh_reads_sealed_parent_config_without_endpoint_argv(self):
        config = self.module.render_config(self.route, 'unused').encode()
        fd = self.module.sealed_file('fixture-config', config)
        try:
            path = '/proc/' + str(os.getpid()) + '/fd/' + str(fd)
            command = ['ssh', '-G', '-F', path, 'db-target']
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('hostname ' + self.route['host'], result.stdout)
            self.assertNotIn(self.route['host'], command)
        finally:
            os.close(fd)

    def test_private_proxy_relays_without_destination_in_ssh_argv(self):
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        port = server.getsockname()[1]
        def echo():
            with server.accept()[0] as connection:
                value = bytearray()
                while True:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    value += chunk
                connection.sendall(value)
            server.close()
        thread = threading.Thread(target=echo)
        thread.start()
        binary = self.home / 'proxy-bin'
        binary.mkdir()
        ssh = binary / 'ssh'
        ssh.write_text('#!' + sys.executable + '\nimport os,sys,json\nfrom pathlib import Path\nPath(os.environ["HOME"],"proxy-argv").write_text(json.dumps(sys.argv))\nos.execv("/bin/sh",["sh","-c",sys.argv[-1]])\n')
        ssh.chmod(0o700)
        fd = self.module.sealed_file('fixture-route', json.dumps({'host': '127.0.0.1', 'port': port}).encode())
        try:
            command = [sys.executable, str(ROOT / 'secrets/.local/lib/dotfiles-secrets/ssh_db_proxy.py'),
                       'proxy', '--route', '/proc/' + str(os.getpid()) + '/fd/' + str(fd), '--config', 'fixture']
            result = subprocess.run(command, input=b'opaque-ssh-wire-data', env=dict(os.environ, HOME=str(self.home), PATH=str(binary) + ':/usr/bin:/bin'), capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b'opaque-ssh-wire-data')
            self.assertNotIn('127.0.0.1', (self.home / 'proxy-argv').read_text())
        finally:
            os.close(fd)
            thread.join(timeout=5)

    def test_direct_and_jump_ssh_are_strict_without_eval(self):
        self.route['jump'] = {'host': 'jump.example.invalid', 'user': 'example', 'port': 22, 'identity_file': None}
        argv = self.module.ssh_arguments(self.route, tty=False)
        self.assertIn('StrictHostKeyChecking=yes', argv)
        self.assertIn('ForwardAgent=no', argv)
        self.assertIn('-T', argv)
        self.assertNotIn(self.route['host'], ' '.join(argv))
        self.assertNotIn(self.route['jump']['host'], ' '.join(argv))
        config = self.module.render_config(self.route, '/proc/self/fd/fixture')
        self.assertIn('StrictHostKeyChecking yes', config)
        self.assertNotIn('StrictHostKeyChecking no', config)
        self.assertNotIn('eval', config)
        proxy = next(line for line in config.splitlines() if line.startswith(' ProxyCommand'))
        self.assertNotIn(self.route['host'], proxy)
        self.assertNotIn(self.route['jump']['host'], proxy)

    def test_untrusted_route_is_rejected_before_password_lookup(self):
        self.route['host'] = 'bad; command'
        fetch = mock.Mock()
        with self.assertRaises(ValueError):
            self.module.launch(self.route, {}, fetch)
        fetch.assert_not_called()

    def test_remote_preflight_failure_does_not_fetch_password(self):
        fetch = mock.Mock()
        with mock.patch.object(self.module, 'start_control', side_effect=RuntimeError('preflight')), \
                self.assertRaises(RuntimeError):
            self.module.launch(self.route, {}, fetch)
        fetch.assert_not_called()

    def test_two_channels_launch_fake_client_without_secret_arguments(self):
        binary = self.home / 'bin'
        binary.mkdir()
        ssh = binary / 'ssh'
        ssh.write_text('#!' + sys.executable + '\nimport os,sys,json\nfrom pathlib import Path\np=Path(os.environ["HOME"])/"ssh-argv.log"\nwith p.open("a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\nos.execv("/bin/sh",["sh","-c",sys.argv[-1]])\n')
        ssh.chmod(0o700)
        psql = binary / 'psql'
        psql.write_text('#!' + sys.executable + '\nimport os,sys\nfrom pathlib import Path\nassert os.environ["PGPASSWORD"].startswith("sentinel.")\nPath(os.environ["HOME"],"client-ok").write_text("authenticated fixture")\n')
        psql.chmod(0o700)
        self.route['sudo'] = False
        profile = {'pass_entry': 'work/database/example/password', 'host': None, 'port': None,
                   'user': 'example', 'database': 'example'}
        value = str(mock.sentinel.synthetic_password)
        with mock.patch.dict(os.environ, {'HOME': str(self.home), 'PATH': str(binary) + ':/usr/bin:/bin'}):
            result = self.module.launch(self.route, profile, lambda _: value)
        self.assertEqual(result, 0)
        self.assertTrue((self.home / 'client-ok').exists())
        lines = (self.home / 'ssh-argv.log').read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn('-T', json.loads(lines[0]))
        self.assertIn('-tt', json.loads(lines[1]))
        self.assertNotIn(value, '\n'.join(lines))

    def test_malformed_delivery_is_redacted_and_socket_cleaned(self):
        remote = ROOT / 'secrets/.local/lib/dotfiles-secrets/ssh_db_remote.py'
        process = subprocess.Popen([sys.executable, '-I', '-u', str(remote), 'receive'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.remote_env)
        try:
            assert process.stdout and process.stdin and process.stderr
            ready = json.loads(process.stdout.readline())
            value = str(mock.sentinel.synthetic_password)
            process.stdin.write((json.dumps({'PGPASSWORD': value, 'unexpected': 'field'}) + '\n').encode())
            process.stdin.flush()
            self.assertEqual(process.wait(timeout=5), 1)
            self.assertNotIn(value.encode(), process.stderr.read())
            self.assertFalse(Path(ready['socket']).exists())
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            for stream in [process.stdin, process.stdout, process.stderr]:
                if stream:
                    stream.close()

    def test_remote_broker_roundtrip_is_one_use_and_cleans_socket(self):
        remote = ROOT / 'secrets/.local/lib/dotfiles-secrets/ssh_db_remote.py'
        process = subprocess.Popen([sys.executable, '-I', '-u', str(remote), 'receive'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=self.remote_env)
        try:
            assert process.stdout and process.stdin
            ready = json.loads(process.stdout.readline())
            socket_path = Path(ready['socket'])
            value = str(mock.sentinel.synthetic_password)
            process.stdin.write((json.dumps({'PGPASSWORD': value, 'PGUSER': 'example', 'PGDATABASE': 'example'}) + '\n').encode())
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline()), {'loaded': True})
            self.assertEqual(socket_path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(all(p.is_socket() for p in socket_path.parent.iterdir()))
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(socket_path))
                client.sendall(b'take\n')
                data = client.recv(65536)
            self.assertEqual(json.loads(data)['PGPASSWORD'], value)
            self.assertEqual(process.wait(timeout=5), 0)
            self.assertFalse(socket_path.exists())
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            for stream in [process.stdin, process.stdout, process.stderr]:
                if stream:
                    stream.close()


if __name__ == '__main__':
    unittest.main()
