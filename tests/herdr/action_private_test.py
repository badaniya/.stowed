import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class PrivateTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'scripts/action-private.py'
        self.assertTrue(path.is_file(), 'Private preflight validator is missing')
        spec = importlib.util.spec_from_file_location('action_private_tests', path)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.engine = self.module.PrivateRequirements(ROOT, self.home, {'HOME': str(self.home)})
        self.values = self.fixture()
        self.save_config()

    def private(self, name, data):
        p = self.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
        p.chmod(0o600)
        return p

    def fixture(self):
        config = {
            'LABCTL_WORKSPACE_ROOT': str(self.home / 'workspace'),
            'LABCTL_MASTER_ROOT': str(self.home / 'workspace/master'),
            'LABCTL_AGENT_BRIDGE': 'agentbr0', 'LABCTL_AGENT_CIDR': '10.42.0.0/24',
            'LABCTL_AGENT_GATEWAY': '10.42.0.1', 'LABCTL_IP_POOL_START': '10.42.0.10',
            'LABCTL_IP_POOL_END': '10.42.0.11', 'LABCTL_LAB_ROUTE_GATEWAY': '10.1.1.1',
            'LABCTL_INSTANCE_IMAGE': 'images:ubuntu/24.04', 'LABCTL_INCUS_PROJECT': 'agent-sandbox',
            'LABCTL_INSTANCE_USER': 'ubuntu', 'LABCTL_GO_VERSION': '1.25.11',
            'LABCTL_INTERNAL_INSECURE_REGISTRIES': 'registry.example.test:5000',
            'LABCTL_DOCKER_DNS_SERVERS': '192.0.2.53', 'LABCTL_DEVICE_TCP_PORTS': '10001',
            'LABCTL_HARNESS_REPO_NAMES': 'one,two', 'LABCTL_GIT_HOST': 'git.example.test',
        }
        for name in ['STACK_UP', 'STACK_DOWN', 'STACK_HEALTH', 'STAGE_SHARED', 'STAGE_DB',
                     'STAGE_PLATFORM_BUILD', 'STAGE_PLATFORM_START', 'STAGE_APP_BUILD',
                     'STAGE_APP_INFRA', 'STAGE_APP_SERVICES']:
            config['LABCTL_' + name + '_COMMAND'] = '/bin/true'
        config.update(LABCTL_WORKTREE_CREATE_HOOK='/bin/true', LABCTL_WORKTREE_REMOVE_HOOK='/bin/true')
        db = self.private('db.json', json.dumps({'container': 'sample-db', 'database': 'sample_db',
                           'role': 'app_user', 'relations': {'sample': 'table'}, 'migration_prefixes': ['schema']}))
        env = self.private('source.env', '###############################################################################\n# Fixture\n###############################################################################\nexport SAMPLE=value\n')
        config.update(LABCTL_MONO_DB_GUARD_CONFIG=str(db), LABCTL_MONOREPO_ENV_SOURCE_PATH=str(env),
                      LABCTL_MONOREPO_ENV_SECTION='Fixture', LABCTL_MONOREPO_ENV_ALLOWED='SAMPLE',
                      LABCTL_MONO_STAGE_APP_INFRA_COMMAND='python3 /usr/local/bin/labctl-kafka-infra --development "$HOME/workspace/sample/scripts/development" --host-ip "$HOST_IP"')
        self.private('.private_work.env', 'MONOREPO_NAME=sample\nMONOREPO_DB_DIR=db\nMONOREPO_PLATFORM_DIR=platform\nMONOREPO_APP_DIR=app\nMONOREPO_MONITOR_COMMAND=tail -F /var/log/sample.log\n')
        return config

    def save_config(self):
        self.private('.config/labctl/config.env', ''.join(k + '=' + v + '\n' for k, v in self.values.items()))

    def rows(self, scope='sandbox-create'):
        return {r['tool']: r for r in self.engine.check(scope)}

    def test_valid_fixture_passes_without_mutation(self):
        before = {p: (p.read_bytes(), p.stat().st_mode) for p in self.home.rglob('*') if p.is_file()}
        self.assertTrue(all(r['ok'] for r in self.rows().values()))
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mode) for p in self.home.rglob('*') if p.is_file()})

    def test_missing_guard_ignores_inherited_value(self):
        del self.values['LABCTL_MONO_DB_GUARD_CONFIG']
        self.save_config()
        self.engine.env['LABCTL_MONO_DB_GUARD_CONFIG'] = str(self.home / 'db.json')
        self.assertFalse(self.rows()['private:db-readiness']['ok'])

    def test_guard_rejects_invalid_schema_permissions_and_symlink(self):
        p = self.home / 'db.json'
        for data in ['not json SENTINEL', '{"password":"SENTINEL"}', 'x' * 16385]:
            p.write_text(data)
            self.assertFalse(self.rows()['private:db-readiness']['ok'])
        p.chmod(0o644)
        self.assertFalse(self.rows()['private:db-readiness']['ok'])
        p.unlink()
        p.symlink_to('/dev/null')
        self.assertFalse(self.rows()['private:db-readiness']['ok'])

    def test_hook_spoofing_and_legacy_paths_rejected(self):
        valid = self.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND']
        for hook in ['make start-infra', 'echo ' + valid, valid + '; touch /tmp/SENTINEL',
                     '# ' + valid, valid.replace('--host-ip', '--wrong'),
                     valid + ' --target --eval=bad', valid + ' --target ../bad',
                     valid.replace('$HOST_IP', '192.0.2.1'), valid.replace('$HOME/workspace/sample/scripts/development', '../bad')]:
            self.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND'] = hook
            self.save_config()
            self.assertFalse(self.rows()['private:kafka-infra']['ok'], hook)
        self.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND'] = valid + ' --target start-custom'
        self.save_config()
        self.assertTrue(self.rows()['private:kafka-infra']['ok'])

    def test_unrelated_and_lifecycle_scopes_do_not_require_bootstrap_inputs(self):
        (self.home / 'db.json').unlink()
        self.assertEqual(self.engine.check('notes'), [])
        for scope in ['sandbox-attach', 'sandbox-delete', 'sandbox-menu']:
            self.assertEqual(list(self.rows(scope)), ['private:labctl-config'])
            self.assertTrue(all(r['ok'] for r in self.rows(scope).values()))

    def test_config_syntax_duplicates_and_permissions_fail_safely(self):
        path = self.home / '.config/labctl/config.env'
        for extra in ['export BAD=SENTINEL\n', 'LABCTL_GO_VERSION=SENTINEL\n']:
            self.save_config()
            with path.open('a') as f:
                f.write(extra)
            rows = self.rows()
            self.assertFalse(rows['private:labctl-config']['ok'])
            self.assertNotIn('SENTINEL', json.dumps(rows))
        self.save_config()
        path.chmod(0o644)
        self.assertFalse(self.rows()['private:labctl-config']['ok'])

    def test_environment_and_private_work_validation(self):
        source = self.home / 'source.env'
        source.write_text(source.read_text() + 'export UNAPPROVED=SENTINEL\n')
        self.assertFalse(self.rows()['private:monorepo-env']['ok'])
        self.private('.private_work.env', 'MONOREPO_NAME=../bad\n')
        self.assertFalse(self.rows()['private:sandbox-work']['ok'])

    def test_loggo_requires_safe_local_reference_without_decryption(self):
        # An encrypted-store entry name, not a password.
        self.values['LABCTL_LOGGO_PASS_REFERENCE'] = 'sample/template'  # noqa: S105
        self.save_config()
        self.assertFalse(self.rows()['private:loggo']['ok'])
        encrypted = self.private('.password-store/sample/template.gpg', 'encrypted fixture')
        encrypted.write_bytes(b'\xff\x00\x80encrypted fixture')
        self.assertTrue(self.rows()['private:loggo']['ok'])

    def test_xdg_resolution_and_safe_config_link(self):
        original = self.home / '.config/labctl/config.env'
        other = self.home / 'xdg/labctl/config.env'
        other.parent.mkdir(parents=True)
        other.symlink_to(original)
        self.engine.env['XDG_CONFIG_HOME'] = str(self.home / 'xdg')
        self.assertTrue(self.rows()['private:labctl-config']['ok'])

    def test_private_work_environment_precedence_without_file(self):
        self.engine.env.update({
            'MONOREPO_NAME': 'sample', 'MONOREPO_DB_DIR': 'db',
            'MONOREPO_PLATFORM_DIR': 'platform', 'MONOREPO_APP_DIR': 'app',
            'MONOREPO_MONITOR_COMMAND': 'tail -F /var/log/sample.log',
        })
        (self.home / '.private_work.env').unlink()
        self.assertTrue(self.rows()['private:sandbox-work']['ok'])

    def test_nonregular_and_wrong_owner_private_file_rejected(self):
        from unittest import mock
        p = self.home / 'db.json'
        p.unlink()
        p.mkdir()
        self.assertFalse(self.rows()['private:db-readiness']['ok'])
        p.rmdir()
        self.private('db.json', '{}')
        with mock.patch.object(self.module.os, 'getuid', return_value=-1):
            self.assertFalse(self.rows()['private:labctl-config']['ok'])

    def test_missing_manifest_fails_with_safe_validation_error(self):
        root = self.home / 'public-root'
        root.mkdir()
        with self.assertRaises(ValueError) as raised:
            self.module.PrivateRequirements(root, self.home, {})
        self.assertNotIn(str(root), str(raised.exception))

    def test_unknown_scope_fails_closed(self):
        with self.assertRaises(ValueError):
            self.engine.check('unregistered')


if __name__ == '__main__':
    unittest.main()
