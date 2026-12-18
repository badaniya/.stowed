"""Synthetic DB fixtures: strict failures, private specs, and readiness markers."""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'incus/.local/share/labctl/db-bootstrap.py'
SPEC = {'container': 'sample-db', 'database': 'sample_db', 'role': 'app_user',
        'relations': {'sample_item': 'table', 'sample_link': 'table', 'sample_item_view': 'view'},
        'migration_prefixes': ['schema', 'labels', 'settings']}


class DBBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fake = self.root / 'docker'
        self.fake.write_text('''#!/usr/bin/python3
import os,sys,pathlib,json
args=sys.argv[1:]
if args[0]=='run' and '--entrypoint' in args:
 print('#!/bin/sh\\n# public credential helper');sys.exit(0)
if args[0]=='run':
 for family in ('schema','labels','settings'):
  if family+'-liquibase:1' in args:
   with open(os.environ['CALLS'],'a') as f:f.write(family+'\\n')
   if family=='schema' and os.environ.get('FAIL_MIGRATION')=='1':sys.exit(17)
if args[0]=='run' and 'psql' in args and os.environ.get('FAIL_SQL')=='1':
 if '--set=ON_ERROR_STOP=1' in args:sys.exit(18)
if args[0]=='exec':
 pathlib.Path(os.environ['SCHEMA_ARGS']).write_text(json.dumps(args))
 sys.stdin.read()
 for name in ('sample_item','sample_link','sample_item_view'):
  print('relation|'+name+'|'+('false' if os.environ.get('MISSING_SCHEMA')=='1' else 'true'))
  print('permission|'+name+'|'+('false' if os.environ.get('MISSING_PERMISSIONS')=='1' else 'true'))
 for family in ('schema','labels','settings'):
  print('migration|'+family+'|'+('0' if os.environ.get('MISSING_MIGRATIONS')=='1' else '1'))
''')
        self.fake.chmod(0o700)
        self.helper = self.root / 'db-bootstrap.py'
        self.helper.write_text(SOURCE.read_text().replace("DOCKER = '/usr/bin/docker'", 'DOCKER = ' + repr(str(self.fake))))
        spec = importlib.util.spec_from_file_location('db_bootstrap_fixture', self.helper)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.env = dict(os.environ, CALLS=str(self.root / 'calls'), SCHEMA_ARGS=str(self.root / 'schema-args'),
                        LABCTL_DB_READINESS_JSON=json.dumps(SPEC))
        (self.root / 'Makefile').write_text('initialize-db:\n\t./legacy-db.sh\n')
        script = self.root / 'legacy-db.sh'
        script.write_text('''#!/bin/bash
docker run --rm schema-liquibase:1 /liquibase/run_schema_update.sh
docker run --rm labels-liquibase:1 /liquibase/run_labels_update.sh
printf 'AFTER_MIGRATIONS\\n'
''')
        script.chmod(0o700)

    def run_guard(self, **env):
        return subprocess.run(['python3', str(self.helper), 'run', '--', 'make', '-s', '-C', str(self.root), 'initialize-db'],
                              env=dict(self.env, **env), capture_output=True, text=True, timeout=15)

    def test_docker_failure_stops_before_later_migration(self):
        result = self.run_guard(FAIL_MIGRATION='1')
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / 'calls').read_text(), 'schema\n')
        self.assertNotIn('AFTER_MIGRATIONS', result.stdout)
        self.assertNotIn('DB schema ready', result.stdout)

    def test_real_hook_bash_make_chain_preserves_fail_fast(self):
        import shlex
        hook = 'cd ' + shlex.quote(str(self.root)) + ' && make -s initialize-db'
        result = subprocess.run(['python3', str(self.helper), 'run', '--', 'bash', '-c', hook],
                                env=dict(self.env, FAIL_MIGRATION='1'), capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / 'calls').read_text(), 'schema\n')
        self.assertNotIn('AFTER_MIGRATIONS', result.stdout)

    def test_psql_error_aborts_before_false_completion(self):
        (self.root / 'legacy-db.sh').write_text('#!/bin/bash\ndocker run --rm view-image psql -f /views.sql\necho FALSE_COMPLETE\n')
        result = self.run_guard(FAIL_SQL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('FALSE_COMPLETE', result.stdout)
        self.assertNotIn('DB schema ready', result.stdout)

    def test_missing_schema_migrations_or_permissions_never_report_ready(self):
        for env in ({'MISSING_SCHEMA': '1'}, {'MISSING_MIGRATIONS': '1'}, {'MISSING_PERMISSIONS': '1'}):
            with self.subTest(env=env):
                result = self.run_guard(**env)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('DB schema ready', result.stdout)

    def test_success_and_identical_helper_reuse(self):
        result = self.run_guard()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / 'calls').read_text(), 'schema\nlabels\n')
        self.assertIn('DB schema ready', result.stdout)

    def test_psql_error_stop_and_readonly_helper_without_image_changes(self):
        runtime = self.root / 'runtime'
        runtime.mkdir(mode=0o700)
        args = self.module.guarded_arguments(['run', '--rm', 'sample-view:1', 'psql', '-f', '/views.sql'], runtime)
        self.assertIn('--set=ON_ERROR_STOP=1', args)
        for _ in range(2):
            args = self.module.guarded_arguments(['run', '--rm', 'schema-liquibase:1', '/runner.sh'], runtime)
            self.assertIn('JAVA_HOME=', args)
            self.assertIn('SHELLOPTS=errexit:pipefail', args)
            self.assertIn('readonly', args[args.index('--mount') + 1])
        self.assertEqual(next(runtime.glob('*.sh')).stat().st_mode & 0o777, 0o444)

    def test_db_stage_uses_guard_and_installer_includes_it(self):
        network = ROOT / 'incus/.local/lib/labctl/network.sh'
        result = subprocess.run(['bash', '-c', 'source "$1"; LABCTL_MONO_STAGE_DB_COMMAND="make initialize-db"; labctl_mono_stage_command db', '_', str(network)],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('/usr/local/bin/labctl-db-bootstrap run', result.stdout)
        installer = (ROOT / 'herdr-spreader/.config/herdr-spreader/install-pane-shell.py').read_text()
        self.assertIn("ensure_helper(args.project, args.instance, 'db-bootstrap')", installer)

    def test_managed_installer_repairs_old_guest_and_preserves_independent_files(self):
        import runpy
        import shlex
        installer = runpy.run_path(str(ROOT / 'incus/.local/lib/labctl/install-guest-helper.py'))
        real_run = subprocess.run
        guest = self.root / 'guest'
        target = guest / 'bin/labctl-db-bootstrap'
        receipt = guest / 'share/labctl/db-bootstrap.sha256'

        def guest_exec(args, **kwargs):
            command = shlex.split(args[-1])
            self.assertEqual(command[:7], ['incus', '--project', 'fixture', 'exec', 'fixture', '--', 'python3'])
            code = command[-1].replace(
                "assert os.geteuid()==0 and Path('/run/systemd/container').read_text().strip()=='lxc'",
                'pass # Guest identity boundary simulated by this fixture')
            code = code.replace('/usr/local/', str(guest) + '/')
            return real_run(['python3', '-c', code], **kwargs)

        with patch('subprocess.run', side_effect=guest_exec):
            install = installer['ensure_helper']
            install('fixture', 'fixture', 'db-bootstrap')
            self.assertEqual(target.read_bytes(), SOURCE.read_bytes())
            self.assertEqual(target.stat().st_mode & 0o777, 0o755)
            before = target.stat().st_mtime_ns
            install('fixture', 'fixture', 'db-bootstrap')
            self.assertEqual(target.stat().st_mtime_ns, before)
            # A managed older version is safely upgraded using its receipt.
            import hashlib
            target.write_bytes(b'old managed helper')
            receipt.write_text(hashlib.sha256(target.read_bytes()).hexdigest() + '\n')
            install('fixture', 'fixture', 'db-bootstrap')
            self.assertEqual(target.read_bytes(), SOURCE.read_bytes())
            target.write_bytes(b'independent guest edit')
            with self.assertRaises(RuntimeError):
                install('fixture', 'fixture', 'db-bootstrap')
            self.assertEqual(target.read_bytes(), b'independent guest edit')

    def test_dry_run_does_not_invoke_installer(self):
        script = '''set -euo pipefail
source "$1/incus/.local/lib/labctl/network.sh"
LABCTL_DRY_RUN=true
python3(){ echo unexpected-installer >&2; return 99; }
labctl_incus_ensure_db_bootstrap fixture
'''
        result = subprocess.run(['bash', '-c', script, '_', str(ROOT)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('unexpected-installer', result.stderr)

    def test_existing_sandbox_provisions_db_helper_before_start_and_db_stage(self):
        for action in ('labctl_stack_up fixture', 'labctl_stack_stage fixture db'):
            for install_status in (0, 23):
                with self.subTest(action=action, install_status=install_status):
                    script = '''set -euo pipefail
source "$1/incus/.local/lib/labctl/network.sh"
LABCTL_MONO_STACK_UP_COMMAND=custom-start
LABCTL_MONO_STAGE_DB_COMMAND=custom-db
LABCTL_STACK_UP_COMMAND=legacy-start
labctl_stack_is_mono(){ return 0; }
labctl_workspace_ticket_root(){ printf /fixture; }
labctl_workspace_mono_dir(){ printf .; }
status=$2
labctl_incus_ensure_db_bootstrap(){ echo install; return "$status"; }
labctl_incus_ensure_review_dependencies(){ :; }
labctl_stack_run(){ echo execute; }
''' + action + '\n'
                    result = subprocess.run(['bash', '-c', script, '_', str(ROOT), str(install_status)],
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, install_status, result.stderr)
                    events = [line for line in result.stdout.splitlines() if line in ('install', 'execute')]
                    self.assertEqual(events, ['install', 'execute'] if install_status == 0 else ['install'])

    def test_spreader_failure_never_publishes_ready_marker(self):
        source = (ROOT / 'herdr-spreader/.config/herdr-spreader/monorepo-worktree-sandbox.sh').read_text()
        functions = source[source.index('stage_marker_path()'):source.index('run_dependent_stage()')]
        stage = self.root / 'stages'
        stage.mkdir()
        script = '''set -euo pipefail
stage_dir=$1
state_log=$2
ticket=fixture
run_labctl_stage(){ python3 "$GUARD" run -- make -s -C "$FIXTURE" initialize-db; }
''' + functions + '\nif run_stage db; then exit 99; fi\n[[ -f $stage_dir/db.failed && ! -e $stage_dir/db.ready ]]\n'
        result = subprocess.run(['bash', '-c', script, '_', str(stage), str(self.root / 'bootstrap.log')],
                                env=dict(self.env, GUARD=str(self.helper), FIXTURE=str(self.root), FAIL_MIGRATION='1'),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((stage / 'db.failed').exists())
        self.assertFalse((stage / 'db.ready').exists())

    def test_custom_check_arguments_are_parsed(self):
        result = subprocess.run(['python3', str(self.helper), 'check', '--container', 'another-db', '--database', 'another_db'],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = json.loads((self.root / 'schema-args').read_text())
        self.assertIn('another-db', args)
        self.assertEqual(args[args.index('-d') + 1], 'another_db')

    def test_missing_private_spec_fails_before_running_any_command(self):
        result = self.run_guard(LABCTL_DB_READINESS_JSON='')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'calls').exists())

    def test_private_spec_is_brokered_without_shell_trace_disclosure(self):
        import shlex
        config = self.root / 'private-spec.json'
        config.write_text(json.dumps(SPEC))
        config.chmod(0o600)
        source = self.root / 'environment.sh'
        source.write_text('###############################################################################\n# Fixture\n###############################################################################\nexport SAMPLE_VALUE=hello\n###############################################################################\n')
        source.chmod(0o600)
        payload = self.root / 'broker-payload'
        script = '''set -euo pipefail
source "$1/incus/.local/lib/labctl/incus.sh"
source "$1/incus/.local/lib/labctl/monorepo-env.sh"
LABCTL_MONOREPO_ENV_SOURCE_PATH=$2
LABCTL_MONO_DB_GUARD_CONFIG=$3
LABCTL_MONOREPO_ENV_SECTION=Fixture
LABCTL_MONOREPO_ENV_ALLOWED=SAMPLE_VALUE
LABCTL_INCUS_PROJECT=fixture-project
LABCTL_GIT_HOST=example.invalid
LABCTL_INSTANCE_USER=fixture_user
labctl_incus_instance_ip(){ printf '192.0.2.10'; }
labctl_config_is_ipv4(){ :; }
labctl_die(){ printf 'fixture validation failed\\n' >&2; return 1; }
python3(){ if [[ $1 == *pass-credential-sync.py ]]; then (umask 077; cat >"$CAPTURED_PAYLOAD"); else command python3 "$@"; fi; }
labctl_run(){ cat >/dev/null; }
set -x
labctl_incus_sync_monorepo_environment fixture fixture
'''
        result = subprocess.run(['bash', '-c', script, '_', str(ROOT), str(source), str(config)],
                                env=dict(self.env, CAPTURED_PAYLOAD=str(payload)), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, 'private broker fixture failed; output withheld')
        self.assertNotIn('sample-db', result.stderr)
        self.assertNotIn('app_user', result.stderr)
        line = next(row for row in payload.read_text().splitlines() if row.startswith('export LABCTL_DB_READINESS_JSON='))
        self.assertEqual(json.loads(shlex.split(line)[1].split('=', 1)[1]), SPEC)
        self.assertEqual(payload.stat().st_mode & 0o777, 0o600)

    def test_private_spec_rejects_credentials_and_unsafe_file_permissions(self):
        with (patch.dict(os.environ, {'LABCTL_DB_READINESS_JSON': json.dumps(dict(SPEC, password=None))}),
              self.assertRaises(ValueError)):
            self.module.load_spec()
        path = self.root / 'private-spec.json'
        path.write_text(json.dumps(SPEC))
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.module.load_spec(path)
        path.chmod(0o600)
        self.assertEqual(self.module.load_spec(path), SPEC)


if __name__ == '__main__':
    unittest.main()
