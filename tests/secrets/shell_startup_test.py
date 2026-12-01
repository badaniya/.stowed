import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[2]


class ShellStartupTests(unittest.TestCase):
    def test_native_clock_and_timeout(self):
        config = tomllib.loads((ROOT / 'starship/.config/starship.toml').read_text())
        self.assertEqual(config['command_timeout'], 600000)
        self.assertNotIn('datetime', config.get('custom', {}))
        clock = config.get('time', {})
        self.assertEqual(clock.get('disabled'), False)
        self.assertEqual(clock.get('time_format'), '%H:%M:%S')
        self.assertEqual(clock.get('format'), '[🕐 $time](yellow) ')
        self.assertEqual(config['palettes']['catppuccin_mocha']['yellow'], '#f9e2af')
        self.assertIn('$all', config['format'])
        self.assertLess(config['format'].index('${time}'), config['format'].index('$line_break'))

    @unittest.skipUnless(shutil.which('zsh'), 'zsh required')
    def test_private_profile_once_per_shell_including_children(self):
        envfile = ROOT / 'zsh/.zshenv'
        self.assertTrue(envfile.exists(), 'tracked zshenv missing')
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / '.zshenv').write_text(envfile.read_text())
            (home / '.zshrc').write_text('source "$HOME/.bash_profile"\n')
            (home / '.bash_profile').write_text((ROOT / 'bash/.bash_profile').read_text())
            (home / '.private_bash_profile').write_text(
                'print -r -- loaded >> "$HOME/loads"\nexport FIXTURE_EXPORTED=ready\n')
            env = dict(os.environ, HOME=td, ZDOTDIR=td, PATH='/usr/bin:/bin')
            command = ('source ~/.bash_profile; [[ $FIXTURE_EXPORTED == ready ]] || exit 9; '
                       'env | /usr/bin/rg -q "^_DOTFILES_PRIVATE_PROFILE_LOADED=" && exit 8; '
                       'zsh -d -c \'[[ $FIXTURE_EXPORTED == ready ]]\'')
            p = subprocess.run(['zsh', '-d', '-i', '-c', command], env=env, capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 0, 'isolated shell initialization failed')
            self.assertEqual((home / 'loads').read_text().splitlines(), ['loaded', 'loaded'])

    def test_bash_profile_can_be_sourced_repeatedly(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / '.private_bash_profile').write_text('echo loaded >> "$HOME/loads"\n')
            command = f'source "{ROOT}/bash/.bash_profile"; source "{ROOT}/bash/.bash_profile"'
            p = subprocess.run(['bash', '--noprofile', '--norc', '-c', command],
                               env=dict(os.environ, HOME=td), capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 0)
            self.assertEqual((home / 'loads').read_text().splitlines(), ['loaded'])


if __name__ == '__main__':
    unittest.main()
