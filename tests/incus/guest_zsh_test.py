import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / 'incus/.local/lib/labctl/install-guest-zsh.py'
PAYLOAD = ROOT / 'incus/.local/share/labctl/zsh'
STARSHIP = ROOT / 'starship/.config/starship.toml'


class GuestZshTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('guest_zsh_installer', INSTALLER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_starship_arrows_only_and_source_unchanged(self):
        source = STARSHIP.read_text()
        output = self.module().render_starship(source)
        self.assertIn('success_symbol = "[❯](peach)"', output)
        self.assertIn('error_symbol = "[❯](peach)"', output)
        self.assertIn('vimcmd_symbol = "[❮](rosewater)"', output)
        for emoji in ['🤞', '🫵', '💪']:
            self.assertNotIn(emoji, output)
        config = tomllib.loads(output)
        self.assertEqual(config['format'], '$directory$fill$all$container${time}$cmd_duration$line_break$character')
        container = config['container']
        self.assertEqual(container['format'], 'via [$symbol Incus]($style) ')
        self.assertEqual(container['symbol'], '󰆧')
        self.assertEqual(container['style'], 'bold maroon')
        self.assertNotIn('${custom.datetime}', config['format'])
        self.assertEqual(config['time'], tomllib.loads(source)['time'])
        self.assertFalse(config['time']['disabled'])
        self.assertEqual(STARSHIP.read_text(), source)

    def test_prompt_layout_preserves_other_host_modules(self):
        source = tomllib.loads(STARSHIP.read_text())
        output = tomllib.loads(self.module().render_starship(STARSHIP.read_text()))
        source.pop('format')
        output.pop('format')
        output.pop('container')
        for key in ['success_symbol', 'error_symbol', 'vimcmd_symbol']:
            source['character'].pop(key)
            output['character'].pop(key)
        self.assertEqual(source, output)

    def test_container_override_is_idempotent(self):
        source = STARSHIP.read_text() + '\n[container]\nsymbol = "old"\nstyle = "blue"\n'
        module = self.module()
        output = module.render_starship(source)
        self.assertEqual(module.render_starship(output), output)
        container = tomllib.loads(output)['container']
        self.assertEqual(container['symbol'], '󰆧')
        self.assertEqual(container['style'], 'bold maroon')
        self.assertEqual(container['format'], 'via [$symbol Incus]($style) ')

    def test_additive_install_and_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ['root/.bashrc', 'etc/skel/.bashrc', 'home/agent/.bashrc']:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('# original synthetic memory hook\n')
            (root / 'etc/passwd').write_text('agent:x:1000:1000::/home/agent:/bin/bash\n')
            module = self.module()
            module.install(root, PAYLOAD, STARSHIP)
            module.install(root, PAYLOAD, STARSHIP)
            for home in [root/'root', root/'etc/skel', root/'home/agent']:
                text = (home/'.bashrc').read_text()
                self.assertTrue(text.startswith('# original synthetic memory hook\n'))
                self.assertEqual(text.count('# labctl default interactive shell'), 1)
                self.assertIn('LABCTL_FORCE_BASH', text)
                self.assertTrue((home/'.zshrc').is_file())
                self.assertTrue((home/'.zprofile').is_file())

    def test_handoff_noninteractive_and_forced_bash_are_silent(self):
        block = self.module().BASH_BLOCK
        for flags in [['-c'], ['-ic']]:
            result = subprocess.run(['bash', '--noprofile', '--norc', *flags, 'export LABCTL_FORCE_BASH=1; '+block+'; printf unchanged'], capture_output=True, text=True)
            self.assertEqual(result.stdout, 'unchanged')

    def test_symlink_target_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'root').mkdir()
            outside = root/'untouched'
            outside.write_text('unchanged')
            (root/'root/.bashrc').symlink_to(outside)
            with self.assertRaises(ValueError):
                self.module().install(root, PAYLOAD, STARSHIP)
            self.assertEqual(outside.read_text(), 'unchanged')

    def test_payload_contains_no_host_private_hooks_or_ble(self):
        self.assertTrue((PAYLOAD/'zshrc').is_file())
        text = (PAYLOAD/'zshrc').read_text()
        for value in ['.private', '.bash_profile', 'ble.sh', 'tmux-xpanes', 'ZSH_DISABLE_COMPFIX=true']:
            self.assertNotIn(value, text)
        for value in ['zsh-vi-mode', 'zsh-autosuggestions', 'zsh-syntax-highlighting', 'starship init zsh', 'FZF_DEFAULT_OPTS']:
            self.assertIn(value, text)


if __name__ == '__main__':
    unittest.main()
