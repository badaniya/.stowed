import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = ROOT / 'incus/.local/share/labctl/bash/interactive.bash'
INSTALLER = ROOT / 'incus/.local/lib/labctl/install-guest-bash.py'


class GuestBashTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def shell(self, code, interactive=True):
        return subprocess.run(['bash', '--noprofile', '--norc', '-ic' if interactive else '-c', code],
                              env=dict(os.environ, HOME=str(self.home), TERM='dumb'), capture_output=True, text=True)

    def test_noninteractive_no_output(self):
        self.assertTrue(PAYLOAD.is_file())
        result = self.shell(f'source "{PAYLOAD}"; printf unchanged', False)
        self.assertEqual(result.stdout, 'unchanged')
        self.assertEqual(result.stderr, '')

    def test_vi_history_and_missing_editor_fallback(self):
        self.assertTrue(PAYLOAD.is_file())
        result = self.shell(f'source "{PAYLOAD}"; [[ -o vi ]] && [[ $HISTSIZE == 10000 ]] && [[ $HISTCONTROL == ignoreboth ]] && echo ready')
        self.assertEqual(result.stdout.strip(), 'ready')
        self.assertEqual(result.returncode, 0)

    def test_preserve_prompt_command_string_and_array(self):
        self.assertTrue(PAYLOAD.is_file())
        for declaration in ["PROMPT_COMMAND='printf original'", "PROMPT_COMMAND=('printf original')"]:
            code = declaration + f'; source "{PAYLOAD}"; source "{PAYLOAD}"; declare -p PROMPT_COMMAND'
            result = self.shell(code)
            self.assertIn('printf original', result.stdout)
            self.assertEqual(result.stdout.count('_labctl_bash_history'), 1)

    def test_shared_history_and_preserved_hook_execution(self):
        history = self.home / '.bash_history'
        history.write_text('')
        first = self.shell(f'HISTFILE="{history}"; source "{PAYLOAD}"; history -s "echo SYNTHETIC_ONE"; _labctl_bash_history')
        self.assertEqual(first.returncode, 0)
        second = self.shell(f'HISTFILE="{history}"; source "{PAYLOAD}"; history -s "echo SYNTHETIC_TWO"; _labctl_bash_history')
        self.assertEqual(second.returncode, 0)
        self.assertIn('SYNTHETIC_ONE', history.read_text())
        self.assertIn('SYNTHETIC_TWO', history.read_text())
        self.assertEqual(history.stat().st_mode & 0o777, 0o600)
        result = self.shell(f"PROMPT_COMMAND='printf original'; source \"{PAYLOAD}\"; eval \"$PROMPT_COMMAND\"")
        self.assertEqual(result.stdout, 'original')

    def installer(self):
        spec = importlib.util.spec_from_file_location('guest_installer', INSTALLER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_additive_install_and_repeat(self):
        root = self.home / 'fixture'
        for name in ['root/.bashrc', 'etc/skel/.bashrc', 'home/agent/.bashrc']:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# existing synthetic memory-input hook\n')
        (root / 'etc/passwd').write_text('agent:x:1000:1000::/home/agent:/bin/bash\n')
        module = self.installer()
        module.install(root, PAYLOAD)
        module.install(root, PAYLOAD)
        for name in ['root/.bashrc', 'etc/skel/.bashrc', 'home/agent/.bashrc']:
            text = (root / name).read_text()
            self.assertTrue(text.startswith('# existing synthetic memory-input hook\n'))
            self.assertEqual(text.count('# labctl interactive bash'), 1)

    def test_passwd_home_traversal_refused(self):
        root = self.home / 'fixture'
        (root / 'etc').mkdir(parents=True)
        (root / 'etc/passwd').write_text('agent:x:1000:1000::/home/../../escape:/bin/bash\n')
        with self.assertRaises(ValueError):
            self.installer().install(root, PAYLOAD)
        self.assertFalse((self.home / 'escape/.bashrc').exists())

    def test_additive_install_refuses_symlink(self):
        root = self.home / 'fixture'
        (root / 'root').mkdir(parents=True)
        outside = self.home / 'outside'
        outside.write_text('unchanged')
        (root / 'root/.bashrc').symlink_to(outside)
        with self.assertRaises(ValueError):
            self.installer().install(root, PAYLOAD)
        self.assertEqual(outside.read_text(), 'unchanged')


if __name__ == '__main__':
    unittest.main()
