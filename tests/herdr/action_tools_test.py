import hashlib
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


class ActionToolTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'scripts/action-tools.py'
        self.assertTrue(path.is_file(), 'Scoped dependency engine is missing')
        spec = importlib.util.spec_from_file_location('action_tools_test_module', path)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.engine = self.module.ActionTooling(home=self.home, env={'PATH': '/usr/bin', 'GH_TOKEN': 'fixture-token'}, root=ROOT)

    def test_runnable_pi_with_config_drift_restores_links_without_reinstall(self):
        self.engine.manifest['scopes']['pi-workspace']['state'] = []
        directory = self.home / '.pi/agent'
        directory.mkdir(parents=True)
        (directory / 'settings.json').write_text('{}')
        with mock.patch.object(self.engine, 'requirements', return_value={'pi'}), \
                mock.patch.object(self.engine.tooling, 'check', return_value=[{'tool': 'pi', 'ok': True}]), \
                mock.patch.object(self.engine, 'install_missing') as install:
            self.assertTrue(any(not r['ok'] for r in self.engine.check('pi-workspace') if r['tool'] == 'config:pi'))
            self.engine.ensure('pi-workspace')
            install.assert_not_called()
        self.assertEqual((directory / 'settings.json').resolve(), (ROOT / 'pi/.pi/agent/settings.json').resolve())

    def test_tuicr_config_drift_does_not_trigger_legacy_installer(self):
        self.engine.manifest['scopes']['review']['state'] = []
        with mock.patch.object(self.engine, 'requirements', return_value={'tuicr'}), \
                mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/tuicr'), \
                mock.patch.object(self.engine.tooling, 'probe', return_value=(True, 'tuicr ' + self.engine.tooling.manifest['tuicr']['version'])), \
                mock.patch.object(self.engine, 'install_missing') as install:
            self.engine.ensure('review')
            install.assert_not_called()
        self.assertTrue(self.engine.tooling.tuicr_config_ready())

    def test_action_dependencies_use_shared_minimum_policy(self):
        self.engine.tooling.manifest['minimum_versions'] = {'herdr': '0.20.0'}
        with mock.patch.object(self.engine, 'requirements', return_value={'herdr'}), \
                mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/herdr'):
            for version, expected in [('0.19.0', False), ('0.20.0', True), ('0.100.0', True), ('unknown', False)]:
                with self.subTest(version=version), mock.patch.object(
                        self.engine.tooling, 'probe', return_value=(True, 'herdr ' + version)):
                    row = next(r for r in self.engine.check('sandbox-create') if r['tool'] == 'herdr')
                    self.assertEqual(row['ok'], expected)

    def test_every_action_tool_has_an_explicit_config_classification(self):
        for scope in self.engine.manifest['scopes']:
            self.assertTrue(self.engine.requirements(scope) <= self.engine.configs.tools.keys())
        for entry in self.engine.configs.tools.values():
            for path in entry['files']:
                self.assertNotIn('/auth.json', path)
                self.assertNotIn('/install/', path)
                self.assertNotIn('/sessions/', path)
                self.assertNotIn('/node_modules/', path)
                self.assertNotEqual(path, 'claude/.claude/settings.json')

    def test_readonly_config_drift_does_not_mutate_or_launch(self):
        with mock.patch.object(self.engine, 'requirements', return_value={'pi'}), \
                mock.patch.object(self.engine.tooling, 'check', return_value=[{'tool': 'pi', 'ok': True}]), \
                mock.patch.object(self.engine, 'install_missing') as install:
            with self.assertRaises(RuntimeError):
                self.engine.ensure('sandbox-menu')
            install.assert_not_called()
        self.assertFalse((self.home / '.pi').exists())

    def test_regular_sandbox_requires_claude_and_declared_installer(self):
        required = self.engine.requirements('sandbox-create')
        self.assertTrue({'claude', 'node', 'npm', 'jira-work'} <= required)
        key = self.engine.manifest['mise']['claude']
        self.assertEqual(key, 'npm:@anthropic-ai/claude-code')
        self.assertRegex(str(self.engine.mise_versions()[key]), r'^\d+\.\d+\.\d+$')

    def test_native_claude_does_not_require_node_installation(self):
        with mock.patch.object(self.engine.tooling, 'executable', side_effect=lambda name: '/fixture/claude' if name == 'claude' else None), mock.patch.object(self.engine.tooling, 'probe', return_value=(True, 'Claude fixture')):
            required = self.engine.requirements('sandbox-create')
        self.assertIn('claude', required)
        self.assertNotIn('node', required)
        self.assertNotIn('npm', required)

    def test_claude_native_hook_is_hash_checked_before_execution(self):
        install = self.home / 'install'
        package = install / 'node_modules/@anthropic-ai/claude-code'
        package.mkdir(parents=True)
        version = self.engine.manifest['npm_hooks']['claude']['version']
        (package / 'package.json').write_text(json.dumps({'name': '@anthropic-ai/claude-code', 'version': version}))
        script = package / 'install.cjs'
        script.write_text('synthetic hook')
        with mock.patch.object(self.engine.tooling, 'probe', return_value=(True, str(install))), mock.patch.object(self.engine, 'execute') as execute:
            with self.assertRaises(RuntimeError):
                self.engine.finish_claude_install('/fixture/mise', 'npm:@anthropic-ai/claude-code', version)
            execute.assert_not_called()
        self.engine.manifest['npm_hooks']['claude']['sha256'] = hashlib.sha256(script.read_bytes()).hexdigest()
        with mock.patch.object(self.engine.tooling, 'probe', return_value=(True, str(install))), mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/node'), mock.patch.object(self.engine, 'execute') as execute:
            self.engine.finish_claude_install('/fixture/mise', 'npm:@anthropic-ai/claude-code', version)
            self.assertEqual(execute.call_args.args[0], ['/fixture/node', str(script)])
            self.assertEqual(execute.call_args.kwargs['cwd'], package)

    def test_jira_private_profile_readiness_is_distinct_from_wrapper_presence(self):
        with mock.patch.object(self.engine, 'requirements', return_value={'jira-work'}), \
                mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/jira-work'), \
                mock.patch.object(self.engine.tooling, 'probe', return_value=(False, 'profile unavailable')) as probe:
            rows = self.engine.check('jira')
        self.assertTrue(any(r['tool'] == 'jira-work' and r['ok'] for r in rows))
        self.assertTrue(any(r['tool'] == 'jira-work-profile' and not r['ok'] for r in rows))
        probe.assert_called_once_with(['/fixture/jira-work', '--check'])

    def test_non_agent_check_does_not_probe_review_tools(self):
        with mock.patch.object(self.engine.tooling, 'probe', return_value=(True, 'fixture')) as probe:
            self.engine.check('notes')
            self.assertFalse(any('extension' in str(call) for call in probe.call_args_list))

    def test_installer_error_body_is_not_exposed(self):
        with mock.patch.object(self.module.subprocess, 'Popen') as popen:
            process = popen.return_value
            process.communicate.return_value = ('fixture-private-output', 'fixture-private-error')
            process.returncode = 1
            with self.assertRaises(RuntimeError) as raised:
                self.engine.execute(['fixture-program'])
            self.assertNotIn('fixture-private', str(raised.exception))
            self.assertTrue(popen.call_args.kwargs['start_new_session'])

    def test_provider_environment_does_not_inherit_tracing_secrets(self):
        self.engine.tooling.env['LANGFUSE_SECRET_KEY'] = str(mock.sentinel.tracing_value)
        with mock.patch.object(self.module.subprocess, 'Popen') as popen:
            popen.return_value.communicate.return_value = ('', '')
            popen.return_value.returncode = 0
            self.engine.execute(['fixture-program'])
            self.assertNotIn('LANGFUSE_SECRET_KEY', popen.call_args.kwargs['env'])

    def test_remote_cloud_scope_does_not_require_host_kubernetes_tools(self):
        tools = self.engine.requirements('cloud')
        self.assertNotIn('k9s', tools)
        self.assertNotIn('kubectl', tools)
        self.assertIn('ssh', tools)

    def test_missing_spreader_uses_declared_plugin_pin(self):
        destination = self.home / '.local/bin/herdr-spreader'
        destination.parent.mkdir(parents=True)
        destination.symlink_to(ROOT / self.engine.manifest['wrappers']['herdr-spreader'])
        with mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/herdr'), \
                mock.patch.object(self.engine, 'execute') as execute:
            self.engine.install_missing('notes', [{'tool': 'herdr-spreader', 'ok': False}])
        args = execute.call_args.args[0]
        self.assertIn('--ref', args)
        self.assertIn('yuk1ty/herdr-spreader', args)

    def test_tuxedo_uses_readme_source_and_immutable_revision(self):
        with mock.patch.object(self.engine.tooling, 'executable', return_value='/fixture/cargo'), \
                mock.patch.object(self.engine, 'execute') as execute:
            self.engine.install_missing('todo', [{'tool': 'tuxedo', 'ok': False}])
        command = execute.call_args.args[0]
        self.assertIn('https://github.com/webstonehq/tuxedo', command)
        self.assertIn('--rev', command)
        self.assertIn('--locked', command)
        env = execute.call_args.kwargs['env']
        self.assertNotEqual(env['CARGO_HOME'], str(self.home / '.cargo'))
        self.assertEqual(env['GIT_CONFIG_GLOBAL'], os.devnull)

    def test_unknown_scope_fails_closed(self):
        with self.assertRaises(ValueError):
            self.engine.check('unregistered')

    def test_environment_clears_token_without_changing_precedence(self):
        self.assertNotIn('GH_TOKEN', self.engine.tooling.env)
        self.assertTrue(self.engine.tooling.env['PATH'].startswith('/usr/bin'))
        self.assertEqual(self.engine.tooling.env['MISE_AUTO_INSTALL'], '0')

    def test_exposure_action_declares_dialog_in_shared_bootstrap_scope(self):
        scope = self.engine.scope('exposure-menu')
        self.assertIn('dialog', scope['tools'])
        self.assertTrue(scope['readonly'])
        self.assertIn({'pattern': 'sandbox-exposure.toml', 'scope': 'exposure-menu'},
                      self.engine.manifest['routes'])
        action = ROOT / 'herdr/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions/sandbox-exposure.toml'
        config = self.module.tomllib.loads(action.read_text())
        self.assertIn('action-bootstrap.sh --scope exposure-menu --', config['command'])

    def test_exposure_checks_dialog_executable_and_version(self):
        for binary, runnable in [(None, False), ('/fixture/dialog', False), ('/fixture/dialog', True)]:
            with self.subTest(binary=binary, runnable=runnable), \
                    mock.patch.object(self.engine, 'requirements', return_value={'dialog'}), \
                    mock.patch.object(self.engine.tooling, 'check', return_value=[]), \
                    mock.patch.object(self.engine.tooling, 'executable', return_value=binary), \
                    mock.patch.object(self.engine.tooling, 'probe', return_value=(runnable, 'fixture')) as probe:
                rows = self.engine.check('exposure-menu')
                row = next(row for row in rows if row['tool'] == 'dialog')
                self.assertEqual(row['ok'], bool(binary) and runnable)
                if binary:
                    probe.assert_called_once_with([binary, '--version'])
                else:
                    probe.assert_not_called()

    def test_readonly_missing_is_reported_without_lock_install_or_launch(self):
        with mock.patch.object(self.engine, 'check', return_value=[{'tool': 'dialog', 'ok': False}]), \
                mock.patch.object(self.engine, 'install_missing') as install, \
                mock.patch.object(self.module.os, 'execvpe') as launch:
            with self.assertRaisesRegex(RuntimeError, 'dialog'):
                self.engine.run('exposure-menu', ['bash', 'sandbox-exposure.sh', 'list'])
            install.assert_not_called()
            launch.assert_not_called()
        self.assertFalse((self.home / '.local/state').exists())

    def test_setup_rechecks_and_is_noop_when_healthy(self):
        with mock.patch.object(self.engine, 'check', return_value=[]), \
                mock.patch.object(self.engine, 'install_missing') as install:
            self.engine.ensure('notes')
            install.assert_not_called()

    def test_missing_install_rechecked_before_success(self):
        missing = [{'tool': 'pi', 'ok': False}]
        with mock.patch.object(self.engine, 'check', side_effect=[missing, missing, []]), \
                mock.patch.object(self.engine, 'install_missing') as install:
            self.engine.ensure('pi-workspace')
            install.assert_called_once()

    def test_failed_setup_never_launches_command(self):
        with mock.patch.object(self.engine, 'ensure', side_effect=RuntimeError('missing prerequisite')), \
                mock.patch('os.execvpe') as launch:
            with self.assertRaises(RuntimeError):
                self.engine.run('notes', ['printf', 'fixture'])
            launch.assert_not_called()

    def test_argv_is_not_reparsed(self):
        with mock.patch.object(self.engine, 'ensure'), mock.patch('os.execvpe') as launch:
            self.engine.run('notes', ['printf', 'space and $(not-executed)'])
            self.assertEqual(launch.call_args.args[:2], ('printf', ['printf', 'space and $(not-executed)']))

    def test_parallel_setup_installs_once(self):
        ready = threading.Event()
        calls = []
        def check(scope):
            return [] if ready.is_set() else [{'tool': 'pi', 'ok': False}]
        def install(scope, rows):
            calls.append(scope)
            time.sleep(0.05)
            ready.set()
        with mock.patch.object(self.engine, 'check', side_effect=check), \
                mock.patch.object(self.engine, 'install_missing', side_effect=install):
            threads = [threading.Thread(target=self.engine.ensure, args=('pi-workspace',)) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1)

    def test_cancelled_wait_does_not_install(self):
        with mock.patch.object(self.engine, 'check', return_value=[{'tool': 'pi', 'ok': False}]), \
                mock.patch.object(self.module.fcntl, 'flock', side_effect=BlockingIOError), \
                mock.patch.object(self.module.time, 'sleep', side_effect=KeyboardInterrupt), \
                mock.patch.object(self.engine, 'install_missing') as install:
            with self.assertRaises(KeyboardInterrupt):
                self.engine.ensure('pi-workspace')
            install.assert_not_called()


if __name__ == '__main__':
    unittest.main()
