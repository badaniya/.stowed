import os
import re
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
        self.assertEqual(config['format'], '$directory$fill$all${time}$cmd_duration$line_break$character')

    @unittest.skipUnless(shutil.which('starship') and shutil.which('git'), 'starship and git required')
    def test_clock_is_right_aligned_above_input_with_remote_metadata(self):
        # Static metadata avoids exposing real usernames, hostnames or paths.
        text = (ROOT / 'starship/.config/starship.toml').read_text()
        text = text.replace('[directory]', "[directory]\nformat = 'dir '")
        text += "\n[username]\nshow_always = true\nformat = 'user '\n"
        text += "\n[hostname]\nssh_only = false\nformat = 'in host '\n"
        text = text.replace("format = '[$symbol$branch(:$remote_branch)](bold mauve) '",
                            "format = 'in $branch '")
        text += "\n[env_var.PROMPT_FIXTURE_INFO]\nformat = 'via $env_value '\n"
        text += "\n[git_status]\ndisabled = true\n"
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(['git', 'init', '--initial-branch=fixture', td],
                           check=True, capture_output=True)
            config = Path(td) / 'starship.toml'
            config.write_text(text)
            env = dict(os.environ, HOME=td, PWD=td, STARSHIP_CONFIG=str(config),
                       STARSHIP_SHELL='sh', TERM='xterm-256color', PROMPT_FIXTURE_INFO='runtime')
            for width, duration in ((80, None), (120, None), (80, 65000), (120, 65000)):
                with self.subTest(width=width, duration=duration):
                    args = ['starship', 'prompt', '--terminal-width', str(width)]
                    if duration is not None:
                        args += ['--cmd-duration', str(duration)]
                    result = subprocess.run(
                        args,
                        cwd=td, env=env, capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 0)
                    plain = re.sub(r'\x1b\[[0-9;]*m', '', result.stdout)
                    lines = [line for line in plain.splitlines() if line.strip()]
                    self.assertEqual(len(lines), 2)
                    suffix = r'took 1m5s ' if duration is not None else ''
                    self.assertRegex(lines[0], r'^dir {2,}user in host in fixture via runtime 🕐 \d{2}:\d{2}:\d{2} ' + suffix + '$')
                    self.assertEqual(lines[0].count('took'), int(duration is not None))
                    # The clock emoji occupies two terminal columns.
                    self.assertEqual(len(lines[0]) + 1, width)
                    self.assertNotIn('🕐', lines[1])
                    self.assertIn('🤞', lines[1])
                    self.assertIn('❯', lines[1])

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
