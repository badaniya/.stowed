import hashlib
import importlib.util
import io
import json
import secrets
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

FILE=Path(__file__).resolve().parents[2]/'incus/.local/lib/labctl/pass-credential-sync.py'
SPEC=importlib.util.spec_from_file_location('pass_delivery',FILE)
assert SPEC is not None and SPEC.loader is not None
MODULE=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class DeliveryTests(unittest.TestCase):
    def test_stack_restores_environment_before_template_readback(self):
        # After reboot, persistent input metadata outlives the environment socket.
        script = r'''
source "$1"
LABCTL_GIT_CREDENTIAL_NAME=git-module-token
LABCTL_LOGGO_PASS_REFERENCE=fixture/template
LABCTL_MONOREPO_ENV_SOURCE_PATH=fixture/environment
LABCTL_DRY_RUN=true
environment_ready=false
labctl_incus_set_systemd_credential() { :; }
labctl_incus_sync_monorepo_environment() { environment_ready=true; }
labctl_incus_sync_loggo_template() {
    "$environment_ready" || { printf 'environment broker missing\n' >&2; return 1; }
}
labctl_incus_stack_command fixture /fixture true
'''
        result = subprocess.run(['bash', '-c', script, 'test', str(FILE.with_name('incus.sh'))],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_subprocess_failure_is_classified_without_provider_output(self):
        token = secrets.token_urlsafe(32)
        cases = [
            (b'gpg: decryption failed: No secret key', 'missing-secret-key'),
            (b'gpg: Sorry, we are in batchmode - cannot get input', 'interaction-required'),
            (b'gpg: Permission denied', 'permission-denied'),
            (b'gpg: decryption failed: No pinentry', 'interaction-required'),
            (b'gpg: Inappropriate ioctl for device', 'tty-unavailable'),
            (b'gpg: decryption failed: No data', 'decryption-failed'),
            (b'is not in the password store.', 'missing-store-entry'),
            (b'unrecognized provider failure', 'unclassified'),
        ]
        for stderr, category in cases:
            with self.subTest(category=category), \
                    patch.object(MODULE.subprocess, 'run', return_value=SimpleNamespace(
                        returncode=2, stdout=token.encode(), stderr=stderr + token.encode())), \
                    patch.object(MODULE.sys, 'stderr', io.StringIO()) as output:
                try:
                    MODULE.run(['/usr/bin/pass', 'show', 'private/reference'])
                except ValueError as error:
                    MODULE.report_failure(error)
                message = output.getvalue()
                self.assertIn('category=' + category, message)
                self.assertIn('exit=2', message)
                self.assertNotIn(token, message)
                self.assertNotIn('private/reference', message)
                self.assertNotIn(stderr.decode(), message)

    def test_failure_diagnostic_reports_location_without_private_details(self):
        token = secrets.token_urlsafe(32)
        with patch.object(MODULE.sys, 'stderr', io.StringIO()) as output, \
                patch.object(MODULE.subprocess, 'run', side_effect=ValueError('private command: ' + token)):
            try:
                MODULE.run(['/private/command', token])
            except ValueError as error:
                reporter = getattr(MODULE, 'report_failure', None)
                self.assertTrue(callable(reporter), 'safe failure reporter is missing')
                if callable(reporter):
                    reporter(error)
        message = output.getvalue()
        self.assertIn('ValueError', message)
        self.assertIn('run:', message)
        self.assertIn('credential values suppressed', message)
        self.assertNotIn(token, message)
        self.assertNotIn('private command', message)

    def test_template_readback_checks_uid_and_digest_without_contents(self):
        value = b'synthetic-private-template'
        calls = []
        args = SimpleNamespace(instance='fixture', user='fixture-user')
        def run(command, data=None, env=None):
            calls.append(command)
            if 'pwd.getpwnam' in ' '.join(command):
                return b'1001\n'
            return json.dumps({'bytes': len(value), 'sha256': hashlib.sha256(value).hexdigest()}).encode()
        with patch.object(MODULE, 'run', side_effect=run):
            MODULE.verify_template_delivery(['incus'], args, value)
        self.assertTrue(any('--user' in command and '1001' in command for command in calls))
        self.assertNotIn(value.decode(), str(calls))
        with patch.object(MODULE, 'run', side_effect=[b'1001\n', b'{"bytes":0,"sha256":"wrong"}']), self.assertRaises(ValueError):
            MODULE.verify_template_delivery(['incus'], args, value)

    def test_empty_template_fails_before_guest_installation(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'template'
            source.write_text('  \n')
            source.chmod(0o600)
            args = SimpleNamespace(mode='blob', instance='fixture', project='agent-sandbox', name='loggo-template', user='fixture-user', format='loggo-template', pass_reference=None, source=str(source))
            with patch.object(MODULE, 'run') as runner, self.assertRaises(ValueError):
                MODULE.deliver(args)
            runner.assert_not_called()

    def test_token_only_transferred_through_stdin(self):
        with tempfile.TemporaryDirectory() as temporary:
            home=Path(temporary)
            config=home/'.private_gh_accounts.json'
            config.write_text(json.dumps({'work':{'host':'git.example.test','secret':'github/work/token'}}))
            config.chmod(0o600)
            token=secrets.token_urlsafe(32)
            calls=[]
            def run(command,data=None,env=None):
                calls.append((command,data,env))
                return (token+'\n').encode() if command[0]=='/usr/bin/pass' else b''
            args=['sync','--instance','fixture','--project','agent-sandbox','--host','git.example.test','--name','git-module-token','--user','fixture']
            with patch.object(MODULE.Path,'home',return_value=home), patch.object(MODULE.sys,'argv',[str(FILE),*args]), patch.object(MODULE,'run',side_effect=run), patch.object(MODULE,'remove_legacy'), patch.object(MODULE.sys,'stdout',io.StringIO()) as output:
                MODULE.main()
            self.assertNotIn(token,output.getvalue())
            for command,_data,env in calls:
                self.assertNotIn(token,str(command))
                self.assertNotIn(token,str(env))
            transfers=[data for command,data,env in calls if 'inject' in command]
            self.assertEqual(len(transfers),1)
            self.assertEqual(json.loads(transfers[0])['password'],token)
            code_transfers=[data for command,data,env in calls if 'sh' in command]
            self.assertTrue(code_transfers)
            self.assertNotIn(token.encode(),code_transfers[0])


if __name__=='__main__':
    unittest.main()
