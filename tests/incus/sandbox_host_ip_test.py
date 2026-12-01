"""Monitor-IP naming survives login profiles and Makefile := assignments."""
import importlib.util
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PANE = ROOT / 'incus/.local/share/labctl/pane-shell.py'
WRAPPER = PANE.with_name('stack-wrapper.sh')
IP = '172.30.18.11'


def load_pane():
    spec = importlib.util.spec_from_file_location('sandbox_pane_ip', PANE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SandboxHostIPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.makefile = self.home / 'Makefile'
        self.makefile.write_text('export HOST_IP :=\nall:\n\t@for service in network edge system; do printf "%s-fixture-%s\\n" "$$service" "$(HOST_IP)"; done\n')
        self.env = dict(os.environ, HOME=str(self.home), USER='fixture', HOST_IP='10.1.1.1',
                        MAKEFLAGS='HOST_IP=10.2.2.2', LABCTL_PANE_CWD=str(self.home))

    def assert_service_names(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [line for line in result.stdout.splitlines() if line.startswith(('network-fixture-', 'edge-fixture-', 'system-fixture-'))]
        self.assertEqual(names, [f'{name}-fixture-{IP}' for name in ('network', 'edge', 'system')])

    def test_guest_profiles_cannot_replace_monitor_ip_or_make_override(self):
        module = load_pane()
        for shell in ('zsh', 'bash'):
            with self.subTest(shell=shell):
                (self.home / f'.{shell}rc').write_text('export HOST_IP=10.3.3.3\nexport MAKEFLAGS="HOST_IP=10.4.4.4"\n')
                dotdir = module.prepare_session(self.home, 'abc-12', 'app', ['make start-services'], False, host_ip=IP)
                if shell == 'zsh':
                    argv = ['zsh', '-dfi', '-c', 'source "$1"; make -s -f "$2"', '_', str(dotdir / '.zshrc'), str(self.makefile)]
                else:
                    rc = module.prepare_bash_session(dotdir, ['make start-services'], False, host_ip=IP)
                    argv = ['bash', '--noprofile', '--rcfile', str(rc), '-ic', 'make -s -f "$1"', '_', str(self.makefile)]
                self.assert_service_names(subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=10))

    def test_stack_startup_sets_monitor_ip_after_login_before_service_command(self):
        captured = self.home / 'stack-stdin'
        command = f'make -s -f {shlex.quote(str(self.makefile))}'
        script = 'setpriv(){ /bin/cat >"$CAPTURED"; }; export -f setpriv; stack_command=$1; export stack_command; bash "$2" "$HOME" unused git.example.com "$(id -un)" "$3"'
        result = subprocess.run(['bash', '-c', script, '_', command, str(WRAPPER), IP],
                                env=dict(self.env, CAPTURED=str(captured)), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_service_names(subprocess.run(['bash', '--noprofile', '--norc', '-s'], input=captured.read_text(),
                                                env=self.env, capture_output=True, text=True, timeout=10))

    def test_host_stack_command_passes_configured_incus_monitor_address(self):
        library = ROOT / 'incus/.local/lib/labctl/incus.sh'
        config = library.with_name('config.sh')
        arguments = self.home / 'incus-args'
        script = '''set -euo pipefail
source "$1"
source "$2"
LABCTL_GIT_CREDENTIAL_NAME=fixture-token
LABCTL_GIT_HOST=git.example.com
LABCTL_INSTANCE_USER=fixture
LABCTL_INCUS_PROJECT=fixture-project
labctl_incus_instance_ip(){ printf '%s' "$MONITOR_IP"; }
labctl_incus_set_systemd_credential(){ :; }
labctl_run(){ printf '%s\\n' "$@" >"$CAPTURED"; /bin/cat >/dev/null; }
labctl_die(){ printf '%s\\n' "$*" >&2; }
labctl_incus_stack_command abc-12 /workspace 'make start-services'
'''
        result = subprocess.run(['bash', '-c', script, '_', str(config), str(library)],
                                env=dict(self.env, MONITOR_IP=IP, CAPTURED=str(arguments)), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments.read_text().splitlines()[-1], IP)
        arguments.unlink()
        bad = subprocess.run(['bash', '-c', script, '_', str(config), str(library)],
                             env=dict(self.env, MONITOR_IP='', CAPTURED=str(arguments)), capture_output=True, text=True, timeout=10)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(arguments.exists())

    def test_auto_guest_ip_uses_only_eth0_and_rejects_ambiguous_addresses(self):
        from unittest.mock import patch
        module = load_pane()
        with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0,
                          stdout='[{"addr_info":[{"family":"inet","local":"172.30.18.11"}]}]')) as run:
            self.assertEqual(module.resolve_host_ip(None), IP)
            self.assertIn('eth0', run.call_args.args[0])
        with (patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='[]')),
              self.assertRaises(ValueError)):
            module.resolve_host_ip(None)

    def test_invalid_ip_is_refused_before_writing_guest_history(self):
        with self.assertRaises(ValueError):
            load_pane().prepare_session(self.home, 'abc-12', 'app', ['make start-services'], False, host_ip='$(touch bad)')
        self.assertFalse((self.home / '.local/state/labctl').exists())


if __name__ == '__main__':
    unittest.main()
