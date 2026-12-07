import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest import mock

import action_private_test

ROOT = Path(__file__).resolve().parents[2]


class PrivateLaunchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = action_private_test.PrivateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        spec = importlib.util.spec_from_file_location('private_launch_engine', ROOT / 'scripts/action-tools.py')
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.engine = self.module.ActionTooling(home=self.fixture.home, env={'PATH': '/usr/bin'}, root=ROOT)

    def test_private_failures_block_public_repair_and_child_execution(self):
        (self.fixture.home / 'db.json').unlink()
        self.fixture.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND'] = 'make start-infra'
        self.fixture.save_config()
        with mock.patch.object(self.engine, 'requirements', return_value={'pi'}), \
                mock.patch.object(self.engine.tooling, 'check', return_value=[{'tool': 'pi', 'ok': False}]), \
                mock.patch.object(self.engine.configs, 'ensure', side_effect=AssertionError('Public mutation attempted')), \
                mock.patch.object(self.engine, 'execute', side_effect=AssertionError('Installer attempted')), \
                mock.patch.object(self.module.os, 'execvpe', side_effect=AssertionError('Child launched')), \
                self.assertRaises(RuntimeError) as raised:
            self.engine.run('sandbox-create', ['/bin/true'])
        self.assertIn('private:db-readiness', str(raised.exception))
        self.assertIn('private:kafka-infra', str(raised.exception))
        self.assertFalse((self.fixture.home / '.local/state').exists())

    def test_valid_private_config_allows_child_handoff(self):
        def child(_binary, _args, _env):
            (self.fixture.home / 'child-launched').touch()
        with mock.patch.object(self.engine, 'requirements', return_value=set()), \
                mock.patch.object(self.engine.tooling, 'check', return_value=[]), \
                mock.patch.object(self.module.os, 'execvpe', side_effect=child):
            self.engine.run('sandbox-create', ['/bin/true'])
        self.assertTrue((self.fixture.home / 'child-launched').exists())

    def test_private_input_changed_after_ensure_blocks_handoff(self):
        def changed(_scope):
            (self.fixture.home / 'db.json').unlink()
        with mock.patch.object(self.engine, 'ensure', side_effect=changed), \
                mock.patch.object(self.module.os, 'execvpe', side_effect=AssertionError('Child launched')), \
                self.assertRaises(RuntimeError):
            self.engine.run('sandbox-create', ['/bin/true'])

    def test_private_values_and_hook_text_never_reach_cli_or_execute(self):
        marker = self.fixture.home / 'must-not-execute'
        self.fixture.values['LABCTL_MONO_DB_GUARD_CONFIG'] = str(self.fixture.home / 'private-person@example.invalid')
        self.fixture.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND'] = 'touch ' + str(marker) + '; echo PRIVATE_HOOK_SENTINEL'
        self.fixture.values['LABCTL_MONOREPO_ENV_SECTION'] = 'PRIVATE_SECTION_SENTINEL'
        self.fixture.save_config()
        for mode in ['--check', '--run']:
            with self.subTest(mode=mode):
                output, errors = io.StringIO(), io.StringIO()
                argv = ['action-tools', '--scope', 'sandbox-create', mode]
                if mode == '--run':
                    argv += ['--', '/bin/true']
                with mock.patch.object(self.module, 'ActionTooling', return_value=self.engine), \
                        mock.patch.object(self.module.sys, 'argv', argv), \
                        mock.patch.object(self.engine, 'requirements', return_value=set()), \
                        mock.patch.object(self.engine.tooling, 'check', return_value=[]), \
                        contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(self.module.main(), 1)
                combined = output.getvalue() + errors.getvalue()
                for private in ['private-person@example.invalid', 'PRIVATE_HOOK_SENTINEL',
                                'PRIVATE_SECTION_SENTINEL', str(marker), 'Traceback']:
                    self.assertNotIn(private, combined)
                self.assertIn('private:db-readiness', combined)
                self.assertIn('private:kafka-infra', combined)
                self.assertFalse(marker.exists())

    def test_cli_check_exposes_remediation_not_private_values(self):
        self.fixture.values['LABCTL_MONO_STAGE_APP_INFRA_COMMAND'] = 'echo SENTINEL'
        self.fixture.save_config()
        output = io.StringIO()
        with mock.patch.object(self.module, 'ActionTooling', return_value=self.engine), \
                mock.patch.object(self.module.sys, 'argv', ['action-tools', '--scope', 'sandbox-create', '--check']), \
                mock.patch.object(self.engine, 'requirements', return_value=set()), \
                mock.patch.object(self.engine.tooling, 'check', return_value=[]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(self.module.main(), 1)
        self.assertIn('private:kafka-infra', output.getvalue())
        self.assertIn('runtime --host-ip', output.getvalue())
        self.assertNotIn('SENTINEL', output.getvalue())


if __name__ == '__main__':
    unittest.main()
