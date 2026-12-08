#!/usr/bin/env python3
"""Shared action errors: real child commands, isolated state, fake Herdr API."""
import importlib.util
import io
import json
import os
import pty
import select
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import tomllib

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'herdr-spreader/.config/herdr-spreader'
RUNNER = SCRIPTS / 'herdr-action-errors.py'
ACTIONS = ROOT / 'herdr/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions'


def load_runner():
    spec = importlib.util.spec_from_file_location('action_errors', RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ForwardOutputTests(unittest.TestCase):
    def setUp(self):
        self.module = load_runner()

    def forward(self, payload, flags=0, tty=True):
        output = Mock(buffer=io.BytesIO())
        output.isatty.return_value = tty
        with (patch.object(self.module.sys, 'stdout', output),
              patch.object(termios, 'tcgetattr', return_value=[0, flags, 0, 0, 0, 0, []]) as attributes):
            self.module.forward_output(io.BytesIO(payload))
        return output.buffer.getvalue(), attributes

    def test_raw_tty_gets_carriage_returns_without_changing_existing_crlf(self):
        payload = b'{\n  "ready": true,\r\n  "target": "192.0.2.1"\n}\n'
        expected = b'{\r\n  "ready": true,\r\n  "target": "192.0.2.1"\r\n}\r\n'
        for flags in (0, termios.OPOST):
            with self.subTest(flags=flags):
                rendered, _ = self.forward(payload, flags)
                self.assertEqual(rendered, expected)

    def test_real_raw_pty_renders_each_json_line_at_column_zero(self):
        master, slave = pty.openpty()
        try:
            attributes = termios.tcgetattr(slave)
            attributes[1] &= ~termios.OPOST
            termios.tcsetattr(slave, termios.TCSANOW, attributes)
            with os.fdopen(os.dup(slave), 'w') as output, patch.object(self.module.sys, 'stdout', output):
                self.module.forward_output(io.BytesIO(b'{\n  "ready": true\n}\n'))
            self.assertTrue(select.select([master], [], [], 2)[0])
            self.assertEqual(os.read(master, 4096), b'{\r\n  "ready": true\r\n}\r\n')
            self.assertEqual(termios.tcgetattr(slave), attributes)
        finally:
            os.close(slave)
            os.close(master)

    def test_normal_tty_and_redirected_output_remain_unchanged(self):
        payload = b'first\nsecond\r\nprogress\rnext\n'
        rendered, _ = self.forward(payload, termios.OPOST | termios.ONLCR)
        self.assertEqual(rendered, payload)
        rendered, attributes = self.forward(payload, tty=False)
        self.assertEqual(rendered, payload)
        attributes.assert_not_called()

    def test_crlf_is_preserved_across_forwarding_calls(self):
        output = Mock(buffer=io.BytesIO())
        output.isatty.return_value = True
        with (patch.object(self.module.sys, 'stdout', output),
              patch.object(termios, 'tcgetattr', return_value=[0, 0, 0, 0, 0, 0, []])):
            previous_cr = self.module.forward_output(io.BytesIO(b'first\r'))
            self.module.forward_output(io.BytesIO(b'\nsecond\n'), previous_cr)
        self.assertEqual(output.buffer.getvalue(), b'first\r\nsecond\r\n')


class LogLevelTests(unittest.TestCase):
    def setUp(self):
        self.module = load_runner()

    def test_input_value_is_colored_without_quotes_and_overrides_path_styles(self):
        text = self.module.format_log_text('Info:  Input: release/25.17.0', color=True)
        self.assertIn('\x1b[38;2;166;227;161mrelease/25.17.0\x1b[0m', text)
        self.assertNotIn('"', text)
        self.assertEqual(self.module.format_log_text('Info:  Input: two words'), 'Info:  Input: two words')

    def test_only_level_is_bold_and_mocha_colored(self):
        for label, rgb in [('Error', '243;139;168'), ('Warn', '249;226;175'), ('Info', '148;226;213')]:
            with self.subTest(label=label):
                self.assertEqual(self.module.format_log_text(f'{label}: message', color=True),
                                 f'\x1b[1;38;2;{rgb}m{label}:\x1b[0m' + ' ' * (6 - len(label)) + 'message')

    def test_plain_output_has_levels_without_ansi(self):
        self.assertEqual(self.module.format_log_text('ordinary message\n\nWarning: caution\n', color=False),
                         'Info:  ordinary message\n\nWarn:  caution\n')

    def test_warning_aliases_use_canonical_label_in_logs_and_popups(self):
        for label in ('Warning:', 'warning:', '[WARNING]', 'WARN:', 'warn', 'Warn:'):
            with self.subTest(label=label):
                raw = label + ' caution'
                self.assertEqual(self.module.format_log_text(raw), 'Warn:  caution')
                self.assertEqual(self.module.popup_rows(raw, 80),
                                 [('Warn:  caution', [(0, 5, 'Warn')])])

    def test_default_and_shipped_theme_use_teal_info_and_yellow_warn(self):
        shipped = self.module.load_theme(SCRIPTS / 'action-errors-theme.toml')
        for theme in (self.module.DEFAULT_COLORS, shipped):
            self.assertEqual(theme['Info'], (148, 226, 213))
            self.assertEqual(theme['Warn'], (249, 226, 175))

    def test_log_messages_align_after_severity_labels(self):
        for label in ('Error', 'Info', 'Warn'):
            for separator in (' ', '  ', '    '):
                with self.subTest(label=label, separator=separator):
                    expected = f'{label}:' + ' ' * (6 - len(label)) + 'message'
                    self.assertEqual(self.module.format_log_text(f'{label}:{separator}message', color=False), expected)
                    self.assertEqual(self.module.popup_rows(f'{label}:{separator}message', 80),
                                     [(expected, [(0, len(label) + 1, label)])])

    def test_implicit_info_prefix_keeps_message_indentation_and_blank_lines(self):
        self.assertEqual(self.module.format_log_text('  indented\n\n', color=False),
                         'Info:    indented\n\n')

    def test_untrusted_ansi_is_removed_before_adding_our_styles(self):
        result = self.module.format_log_text('\x1b[1;31mError: bad\x1b[0m\x1b]52;c;evil\x07', color=True)
        self.assertEqual(result, '\x1b[1;38;2;243;139;168mError:\x1b[0m bad')

    def test_popup_wraps_without_repeating_or_coloring_message(self):
        rows = self.module.popup_rows('Error: one two three four', 16)
        self.assertEqual(rows[0], ('Error: one two', [(0, 6, 'Error')]))
        self.assertTrue(all(not spans for _, spans in rows[1:]))
        self.assertEqual(' '.join(text for text, _ in rows), 'Error: one two three four')

    def test_headers_are_bold_and_values_have_mocha_colors(self):
        text = self.module.format_log_text('Exit status: 64   2026-11-30T16:09:35.123+00:00', color=True)
        self.assertIn('\x1b[1mExit status:\x1b[0m', text)
        self.assertIn('\x1b[38;2;249;226;175m64\x1b[0m', text)
        self.assertIn('\x1b[38;2;249;226;175m2026-11-30T16:09:35.123+00:00\x1b[0m', text)

    def test_workspace_names_and_paths_have_separate_colors(self):
        text = self.module.format_log_text('Workspace: HERDR-ACTION-ERRORS', color=True)
        self.assertIn('\x1b[1mWorkspace:\x1b[0m', text)
        self.assertIn('\x1b[38;2;203;166;247mHERDR-ACTION-ERRORS\x1b[0m', text)
        text = self.module.format_log_text('Warn: No review workspace found for REVIEW-JIRA-12345.', color=True)
        self.assertIn('\x1b[38;2;203;166;247mREVIEW-JIRA-12345\x1b[0m.', text)
        text = self.module.format_log_text('Full log: ~/.local/state/herdr/failure.log', color=True)
        self.assertIn('\x1b[1mFull log:\x1b[0m', text)
        self.assertIn('\x1b[38;2;137;180;250m~/.local/state/herdr/failure.log\x1b[0m', text)

    def test_paths_take_precedence_over_workspace_tokens_inside_paths(self):
        for path in ('/home/user/JIRA-12345/failure.log', './logs/error.log', '../logs', 'logs/error.log'):
            with self.subTest(path=path):
                rendered = self.module.format_log_text('Full log: ' + path + '.', color=True)
                self.assertIn('\x1b[38;2;137;180;250m' + path + '\x1b[0m.', rendered)

    def test_popup_keeps_path_color_across_wrapped_rows(self):
        rows = self.module.popup_rows('Full log: /home/user/workspace/JIRA-12345/failure.log', 18)
        path_rows = [(text, spans) for text, spans in rows if any(style == 'Path' for _, _, style in spans)]
        self.assertGreater(len(path_rows), 1)
        self.assertTrue(all(style != 'Workspace' for _, spans in rows for _, _, style in spans))

    def test_arbitrary_workspace_labels_and_quoted_paths(self):
        rendered = self.module.format_log_text('Workspace: My Sandbox', color=True)
        self.assertIn('\x1b[38;2;203;166;247mMy Sandbox\x1b[0m', rendered)
        rendered = self.module.format_log_text('Full log: "/home/user/My Sandbox/failure.log"', color=True)
        self.assertIn('\x1b[38;2;137;180;250m/home/user/My Sandbox/failure.log\x1b[0m', rendered)

    def test_action_title_is_not_mistaken_for_a_workspace_field(self):
        _, spans = self.module.styled_line('Warn: Agent Sandbox Workspace: Delete MONOREPO-REVIEW')
        self.assertFalse(any(style == 'Workspace' for _, _, style in spans))
        self.assertTrue(any(style == 'Header' for _, _, style in spans))

    def test_full_log_field_supports_unquoted_paths_with_spaces(self):
        rendered = self.module.format_log_text('Full log: /home/user/My Sandbox/failure.log', color=True)
        self.assertIn('\x1b[38;2;137;180;250m/home/user/My Sandbox/failure.log\x1b[0m', rendered)

    def test_no_color_keeps_headers_bold_but_values_regular_in_popup(self):
        with patch.dict(os.environ, {'NO_COLOR': ''}), \
             patch.object(self.module.curses, 'start_color'), \
             patch.object(self.module.curses, 'use_default_colors'), \
             patch.object(self.module.curses, 'color_pair', return_value=0):
            attrs = self.module.configure_popup_colors(Mock())
        self.assertEqual(attrs['Header'], self.module.curses.A_BOLD)
        for role in ('Path', 'Workspace', 'Timestamp', 'ExitStatus'):
            self.assertEqual(attrs[role], self.module.curses.A_NORMAL)

    def test_terminal_palette_fallback_follows_configured_rgb(self):
        self.assertEqual(self.module.nearest_terminal_color((255, 0, 0), 256), 9)
        self.assertEqual(self.module.nearest_terminal_color((0, 95, 135), 256), 24)
        self.assertLess(self.module.nearest_terminal_color((18, 52, 86), 8), 8)

    def test_theme_can_override_colors_without_changing_python(self):
        with tempfile.TemporaryDirectory() as directory:
            theme_file = Path(directory) / 'theme.toml'
            theme_file.write_text('[colors]\nworkspace = "#123456"\npath = "#abcdef"\ntimestamp = "#112233"\nexit_status = "#445566"\n')
            theme = self.module.load_theme(theme_file)
        self.assertEqual(theme['Error'], (243, 139, 168))
        self.assertEqual(theme['Workspace'], (18, 52, 86))
        with patch.object(self.module, 'THEME', theme):
            rendered = self.module.format_log_text('Workspace: My Sandbox', color=True)
            self.assertIn('\x1b[38;2;18;52;86mMy Sandbox\x1b[0m', rendered)
            rendered = self.module.format_log_text('Full log: /tmp/log', color=True)
            self.assertIn('\x1b[38;2;171;205;239m/tmp/log\x1b[0m', rendered)
            rendered = self.module.format_log_text('Exit status: 64   08:15:32', color=True)
            self.assertIn('\x1b[38;2;68;85;102m64\x1b[0m', rendered)
            self.assertIn('\x1b[38;2;17;34;51m08:15:32\x1b[0m', rendered)

    def test_theme_uses_xdg_config_location_and_handles_bad_or_missing_files(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_CONFIG_HOME': directory}):
            os.environ.pop('HERDR_ACTION_ERRORS_THEME', None)
            theme_file = Path(directory) / 'herdr-spreader/action-errors-theme.toml'
            self.assertEqual(self.module.load_theme(), self.module.DEFAULT_COLORS)
            theme_file.parent.mkdir()
            theme_file.write_text('[colors]\nworkspace = "#123456"\n')
            self.assertEqual(self.module.load_theme()['Workspace'], (18, 52, 86))
            for invalid in ('[colors]\npath = "not-a-color"', '[colors', '[colors]\nunknown = "#123456"'):
                theme_file.write_text(invalid)
                with patch.object(sys, 'stderr', new_callable=io.StringIO) as errors:
                    self.assertEqual(self.module.load_theme(), self.module.DEFAULT_COLORS)
                self.assertIn('using default', errors.getvalue())

    def test_theme_changes_curses_colors_too(self):
        theme = self.module.DEFAULT_COLORS | {'Path': (18, 52, 86)}
        with patch.object(self.module, 'THEME', theme), \
             patch.object(self.module.curses, 'start_color'), \
             patch.object(self.module.curses, 'use_default_colors'), \
             patch.object(self.module.curses, 'can_change_color', return_value=True), \
             patch.object(self.module.curses, 'COLORS', 256, create=True), \
             patch.object(self.module.curses, 'init_color') as colors, \
             patch.object(self.module.curses, 'init_pair'), \
             patch.object(self.module.curses, 'color_pair', return_value=256):
            attrs = self.module.configure_popup_colors(Mock())
        self.assertIn(call(246, 71, 204, 337), colors.call_args_list)
        self.assertFalse(attrs['Path'] & self.module.curses.A_BOLD)
        self.assertTrue(attrs['Header'] & self.module.curses.A_BOLD)

    def test_curses_uses_exact_mocha_colors_when_supported(self):
        screen = Mock()
        with patch.object(self.module.curses, 'start_color'), \
             patch.object(self.module.curses, 'use_default_colors'), \
             patch.object(self.module.curses, 'can_change_color', return_value=True), \
             patch.object(self.module.curses, 'COLORS', 256, create=True), \
             patch.object(self.module.curses, 'init_color') as colors, \
             patch.object(self.module.curses, 'init_pair') as pairs, \
             patch.object(self.module.curses, 'color_pair', side_effect=lambda n: n * 256):
            attrs = self.module.configure_popup_colors(screen)
        self.assertEqual(colors.call_count, 8)
        self.assertIn(call(240, 953, 545, 659), colors.call_args_list)
        self.assertEqual(pairs.call_args_list[0], call(1, 240, -1))
        self.assertEqual(attrs['Error'], 256 | self.module.curses.A_BOLD)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / 'state'))
        for key in list(self.env):
            if key.startswith('HERDR_'):
                self.env.pop(key)

    def run_command(self, command, name='Fixture action', **kwargs):
        return subprocess.run([sys.executable, str(RUNNER), 'run', '--name', name, '--', *command],
                              env=self.env, capture_output=True, text=True, timeout=10, check=False, **kwargs)

    def logs(self):
        return list((self.home / 'state/herdr/action-errors').glob('*.log'))

    def test_form_input_is_retained_above_exit_status_even_for_long_logs(self):
        value = '  branch with spaces\nError: forged\x1b[31m'
        self.env['HERDR_PLUS_VALUE'] = value
        result = self.run_command([sys.executable, '-c', 'print("x" * 140000); raise SystemExit(3)'])
        self.assertEqual(result.returncode, 3)
        log = self.logs()[0]
        module = load_runner()
        header, _ = module.read_failure(log)
        lines = header.splitlines()
        self.assertEqual(lines[1], 'Info:  Input: ' + json.dumps(value, ensure_ascii=True)[1:-1].replace('\\"', '"'))
        self.assertTrue(lines[2].startswith('Exit status: 3'))
        self.assertEqual(json.loads(log.with_suffix('.json').read_text())['inputs'], [['Input', value]])

    def test_explicit_dialog_inputs_and_inherited_form_input_survive_nested_runner(self):
        self.env['HERDR_PLUS_VALUE'] = 'ABC-123'
        nested = [sys.executable, str(RUNNER), 'run', '--name', 'inner', '--input', 'Selection=--restart',
                  '--', sys.executable, '-c', 'raise SystemExit(4)']
        result = self.run_command(nested)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(len(self.logs()), 1)
        header, _ = load_runner().read_failure(self.logs()[0])
        self.assertEqual(header.count('Input: ABC-123'), 1)
        self.assertIn('Info:  Input (Selection): --restart\nExit status:', header)

    def test_notify_retains_form_and_explicit_dialog_inputs(self):
        self.env['HERDR_PLUS_VALUE'] = 'ABC-123 release/25.17.0'
        result = subprocess.run([sys.executable, str(RUNNER), 'notify', '--name', 'Background',
                                 '--status', '1', '--message', 'failed', '--input', 'Stage=build'],
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        header, _ = load_runner().read_failure(self.logs()[0])
        self.assertIn('Info:  Input: ABC-123 release/25.17.0\nInfo:  Input (Stage): build\nExit status:', header)

    def test_dialogs_forward_form_context_and_explicit_fields(self):
        control = (SCRIPTS / 'agent-sandbox-control.sh').read_text()
        exposure = (SCRIPTS / 'sandbox-exposure.sh').read_text()
        for launcher in (control, exposure):
            self.assertIn('HERDR_PLUS_VALUE=', launcher)
        for filename in ('agent-sandbox-control-dialog.sh', 'sandbox-exposure-dialog.sh'):
            self.assertIn('"${input_args[@]}"', (SCRIPTS / filename).read_text())

    def test_runner_exists(self):
        self.assertTrue(RUNNER.is_file(), 'shared error runner has not been implemented')

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_success_preserves_arguments_stdin_output_and_leaves_no_failure_log(self):
        code = 'import sys; print(repr(sys.argv[1:])); print(input()); print("stderr", file=sys.stderr)'
        result = self.run_command([sys.executable, '-c', code, "a'b", 'two words', '$(false)'], input='hello\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(repr(["a'b", 'two words', '$(false)']), result.stdout)
        self.assertIn('hello', result.stdout)
        self.assertIn('stderr', result.stdout + result.stderr)
        self.assertEqual(self.logs(), [])

    def test_actions_find_stable_local_launchers_without_login_shell(self):
        local_bin = self.home / '.local/bin'
        local_bin.mkdir(parents=True)
        binary = local_bin / 'herdr-test-spreader'
        binary.write_text('#!/bin/sh\nprintf "stable-spreader:%s\\n" "$*"\n')
        binary.chmod(0o700)
        for nested in (False, True):
            for already_present in (False, True):
                with self.subTest(nested=nested, already_present=already_present):
                    self.env.pop('HERDR_ACTION_ERROR_ACTIVE', None)
                    self.env['PATH'] = '/usr/bin:/bin'
                    if already_present:
                        self.env['PATH'] += f':{local_bin}'
                    if nested:
                        self.env['HERDR_ACTION_ERROR_ACTIVE'] = '1'
                    result = self.run_command(['herdr-test-spreader', '--help'])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stdout.strip(), 'stable-spreader:--help')
                    result = self.run_command([sys.executable, '-c', 'import os; print(os.environ["PATH"])'])
                    self.assertEqual(result.returncode, 0, result.stderr)
                    paths = result.stdout.strip().split(os.pathsep)
                    self.assertEqual(paths.count(str(local_bin)), 1)
                    self.assertEqual(paths[:2], ['/usr/bin', '/bin'])

    def test_actions_find_mise_tools_without_interactive_shell_setup(self):
        # Removing the runner's shim fallback must reproduce env: gh: not found.
        for location in ('default', 'xdg', 'mise', 'mise-over-xdg'):
            for nested in (False, True):
                with self.subTest(location=location, nested=nested):
                    self.env.pop('MISE_DATA_DIR', None)
                    self.env.pop('XDG_DATA_HOME', None)
                    self.env.pop('HERDR_ACTION_ERROR_ACTIVE', None)
                    if location in ('mise', 'mise-over-xdg'):
                        data = self.home / 'custom mise data'
                        self.env['MISE_DATA_DIR'] = str(data)
                        if location == 'mise-over-xdg':
                            self.env['XDG_DATA_HOME'] = str(self.home / 'custom data')
                    elif location == 'xdg':
                        data = self.home / 'custom data' / 'mise'
                        self.env['XDG_DATA_HOME'] = str(data.parent)
                    else:
                        data = self.home / '.local/share/mise'
                    shims = data / 'shims'
                    shims.mkdir(parents=True, exist_ok=True)
                    # Unique fixture name: a real /usr/bin/gh must not shadow it.
                    gh = shims / 'herdr-test-gh'
                    gh.write_text(f'#!/bin/sh\nprintf "mise-gh-{location}:%s\\n" "$*"\n')
                    gh.chmod(0o700)
                    self.env['PATH'] = '/usr/bin:/bin'
                    if nested:
                        self.env['HERDR_ACTION_ERROR_ACTIVE'] = '1'
                    result = self.run_command(['env', '-u', 'GH_TOKEN', '-u', 'GITHUB_TOKEN',
                                               'herdr-test-gh', '--version'])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stdout.strip(), f'mise-gh-{location}:--version')

    def test_missing_mise_shims_leave_path_unchanged(self):
        self.env['MISE_DATA_DIR'] = str(self.home / 'not-installed')
        self.env['PATH'] = '/usr/bin:/bin'
        result = self.run_command([sys.executable, '-c', 'import os; print(os.environ["PATH"])'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), self.env['PATH'])

    def test_missing_parent_path_keeps_system_defaults_before_mise(self):
        shims = self.home / 'mise/shims'
        shims.mkdir(parents=True)
        gh = shims / 'herdr-test-fallback-gh'
        gh.write_text('#!/bin/sh\necho fallback-gh\n')
        gh.chmod(0o700)
        self.env['MISE_DATA_DIR'] = str(shims.parent)
        self.env.pop('PATH', None)
        result = self.run_command(['env', 'herdr-test-fallback-gh', '--version'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'fallback-gh')
        result = self.run_command([sys.executable, '-c', 'import os; print(os.environ["PATH"])'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().split(os.pathsep),
                         [*os.defpath.split(os.pathsep), str(shims)])

    def test_mise_fallback_preserves_path_precedence_and_avoids_duplicates(self):
        shims = self.home / '.local/share/mise/shims'
        shims.mkdir(parents=True)
        binary = self.home / 'bin'
        binary.mkdir()
        for directory, output in ((binary, 'existing-gh'), (shims, 'mise-gh')):
            gh = directory / 'gh'
            gh.write_text(f'#!/bin/sh\necho {output}\n')
            gh.chmod(0o700)
        for already_present in (False, True):
            with self.subTest(already_present=already_present):
                self.env.pop('MISE_DATA_DIR', None)
                self.env.pop('XDG_DATA_HOME', None)
                self.env['PATH'] = f'{binary}:/usr/bin:/bin'
                if already_present:
                    self.env['PATH'] += f':{shims}'
                result = self.run_command(['sh', '-c', 'gh; printf "%s" "$PATH"'])
                self.assertEqual(result.returncode, 0, result.stderr)
                output, path = result.stdout.split('\n', 1)
                self.assertEqual(output, 'existing-gh')
                self.assertEqual(path.split(':').count(str(shims)), 1)
                self.assertEqual(path.split(':')[0], str(binary))

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_failure_retains_private_unique_logs_metadata_and_original_status(self):
        for _ in range(2):
            result = self.run_command(['sh', '-c', 'echo progress; echo "Error: fixture" >&2; exit 7'])
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertIn('Error: fixture', result.stdout + result.stderr)
            self.assertIn('log:', result.stderr.lower())
        logs = self.logs()
        self.assertEqual(len(logs), 2)
        for log in logs:
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(log.parent.stat().st_mode), 0o700)
            self.assertIn('progress', log.read_text())
            self.assertIn('Error: fixture', log.read_text())
            meta = json.loads(log.with_suffix('.json').read_text())
            self.assertEqual(meta['name'], 'Fixture action')
            self.assertEqual(meta['status'], 7)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_wrong_action_warning_is_preserved_in_metadata_and_heading(self):
        result = self.run_command(['sh', '-c', 'echo "Warn: Wrong deletion action"; exit 64'])
        self.assertEqual(result.returncode, 64)
        log = self.logs()[0]
        self.assertEqual(json.loads(log.with_suffix('.json').read_text())['level'], 'Warn')
        header, _ = load_runner().read_failure(log)
        self.assertTrue(header.startswith('Warn: Fixture action\n'), header)
        self.assertIn('Warn:', result.stderr)

    def test_warning_output_does_not_downgrade_real_failure(self):
        result = self.run_command(['sh', '-c', 'echo "Warn: preliminary warning"; echo "Error: destroy failed"; exit 1'])
        self.assertEqual(result.returncode, 1)
        log = self.logs()[0]
        self.assertEqual(json.loads(log.with_suffix('.json').read_text())['level'], 'Error')
        self.assertTrue(load_runner().read_failure(log)[0].startswith('Error:'))

    def test_nested_runner_reports_only_once(self):
        result = self.run_command([sys.executable, str(RUNNER), 'run', '--name', 'Inner', '--', 'sh', '-c', 'echo nested; exit 9'])
        self.assertEqual(result.returncode, 9)
        self.assertEqual(len(self.logs()), 1)
        meta = json.loads(self.logs()[0].with_suffix('.json').read_text())
        self.assertEqual(meta['name'], 'Fixture action')

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_background_failure_can_report_existing_logs_despite_inherited_marker(self):
        source = self.home / 'worker.log'
        source.write_text('Error: background build failed\n')
        self.env['HERDR_ACTION_ERROR_ACTIVE'] = '1'
        result = subprocess.run([sys.executable, str(RUNNER), 'notify', '--name', 'Background fixture',
                                 '--status', '6', '--message', 'Worker failed after launch',
                                 '--source-log', str(source)], env=self.env, capture_output=True,
                                text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.logs()), 1)
        self.assertIn('Error: background build failed', self.logs()[0].read_text())
        self.assertEqual(source.read_text(), 'Error: background build failed\n')
        self.assertEqual(json.loads(self.logs()[0].with_suffix('.json').read_text())['status'], 6)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_missing_executable_is_reported_as_127(self):
        result = self.run_command(['/nonexistent/herdr-test-command'])
        self.assertEqual(result.returncode, 127)
        self.assertEqual(len(self.logs()), 1)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_missing_socket_does_not_mask_action_status(self):
        self.env.update(HERDR_ENV='1', HERDR_SOCKET_PATH=str(self.home / 'missing.sock'))
        result = self.run_command(['sh', '-c', 'echo failure >&2; exit 23'])
        self.assertEqual(result.returncode, 23)
        self.assertEqual(len(self.logs()), 1)
        self.assertNotIn('Traceback', result.stderr)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_metadata_write_failure_does_not_replace_action_status(self):
        module = load_runner()
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(module.json, 'dump', side_effect=OSError('fixture full disk')), \
             patch.object(module, 'forward_output'):
            self.assertEqual(module.run_action('Fixture', ['sh', '-c', 'exit 19']), 19)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_background_child_does_not_hold_runner_output_pipe_open(self):
        started = time.monotonic()
        result = self.run_command(['sh', '-c', 'sleep 2 & echo done'])
        self.assertEqual(result.returncode, 0)
        self.assertLess(time.monotonic() - started, 1.5)


@unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
class ReporterTests(unittest.TestCase):
    def setUp(self):
        self.module = load_runner()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = Path(self.temp.name) / 'failure.log'
        self.log.write_text('progress\n\x1b[31mError: fixture\x1b[0m\n')
        self.meta = {'name': "Fixture ' action", 'status': 7, 'cwd': self.temp.name, 'time': '2026-11-13T00:00:00'}
        self.log.with_suffix('.json').write_text(json.dumps(self.meta))
        self.calls = []
        self.workspaces = [{'label': 'HERDR-ACTION-ERRORS', 'workspace_id': 'wError'}]
        self.focused_workspace = 'wCurrent'
        self.popup_workspaces = []

    def api(self, method, params):
        if (method == 'plugin.pane.open' and params['placement'] in ('split', 'zoomed')
                and (not params.get('target_pane_id') or params.get('workspace_id'))):
            raise RuntimeError('split and zoomed plugin panes target an existing pane; use target_pane_id')
        self.calls.append((method, params))
        if method == 'plugin.pane.open':
            # Herdr zoomed placement activates its target even with focus=False.
            if params['placement'] == 'zoomed':
                self.focused_workspace = params['target_pane_id'].split(':')[0]
            elif params['placement'] == 'popup':
                self.popup_workspaces.append(self.focused_workspace)
        if method == 'workspace.list':
            return {'workspaces': list(self.workspaces)}
        if method == 'workspace.create':
            self.workspaces.append({'label': 'HERDR-ACTION-ERRORS', 'workspace_id': 'wNew'})
            return {'workspace': {'workspace_id': 'wNew'}, 'root_pane': {'pane_id': 'wNew:p1'}}
        return {}

    def report(self):
        with patch.object(self.module, 'api', side_effect=self.api):
            self.module.report_failure(self.log)

    def test_reuses_workspace_opens_new_log_tab_and_popup_without_notification_api(self):
        self.report()
        methods = [method for method, _ in self.calls]
        self.assertNotIn('workspace.create', methods)
        popup = next(params for method, params in self.calls if method == 'plugin.pane.open' and params['placement'] == 'popup')
        self.assertEqual(popup['placement'], 'popup')
        self.assertEqual(popup['plugin_id'], 'local.action-errors')
        self.assertNotIn('target_pane_id', popup)
        self.assertNotIn('notification.show', methods)
        log_tab = next(params for method, params in self.calls if method == 'plugin.pane.open' and params['placement'] == 'tab')
        self.assertEqual(log_tab['workspace_id'], 'wError')
        self.assertEqual(log_tab['env']['HERDR_ACTION_ERROR_LOG'], str(self.log))
        self.assertFalse(log_tab['focus'])
        self.assertNotIn('pane.run', methods)
        self.assertNotIn('pane.send_input', methods)

    def test_first_report_uses_new_workspaces_initial_tab(self):
        self.workspaces = []
        self.report()
        log_views = [params for method, params in self.calls
                     if method == 'plugin.pane.open' and params['entrypoint'] == 'log']
        self.assertEqual(len(log_views), 1)
        self.assertEqual(log_views[0]['placement'], 'split')
        self.assertEqual(log_views[0]['direction'], 'down')
        self.assertEqual(log_views[0]['target_pane_id'], 'wNew:p1')
        self.assertNotIn('workspace_id', log_views[0])
        self.assertEqual(log_views[0]['env']['HERDR_ACTION_ERROR_LOG'], str(self.log))
        self.assertFalse(log_views[0]['focus'])
        methods = [method for method, _ in self.calls]
        self.assertNotIn('pane.run', methods)
        self.assertNotIn('pane.send_input', methods)
        closes = [params for method, params in self.calls if method == 'pane.close']
        self.assertEqual(closes, [{'pane_id': 'wNew:p1'}])
        self.assertLess(methods.index('plugin.pane.open'), methods.index('pane.close'))
        self.report()
        self.assertEqual(sum(method == 'pane.close' for method, _ in self.calls), 1)
        later_log = [params for method, params in self.calls
                     if method == 'plugin.pane.open' and params['entrypoint'] == 'log'][-1]
        self.assertEqual(later_log['placement'], 'tab')
        self.assertNotIn('target_pane_id', later_log)

    def test_popup_uses_current_workspace_without_log_focus_stealing(self):
        self.workspaces = []
        self.report()
        self.assertEqual(self.focused_workspace, 'wCurrent')
        self.focused_workspace = 'wElsewhere'
        self.report()
        self.assertEqual(self.focused_workspace, 'wElsewhere')
        self.assertEqual(self.popup_workspaces, ['wCurrent', 'wElsewhere'])
        for method, params in self.calls:
            if method == 'plugin.pane.open' and params['placement'] == 'popup':
                self.assertNotIn('workspace_id', params)
                self.assertNotIn('target_pane_id', params)

    def test_creates_workspace_only_once_for_successive_reports(self):
        self.workspaces = []
        self.report()
        self.report()
        self.assertEqual(sum(method == 'workspace.create' for method, _ in self.calls), 1)
        self.assertEqual(sum(method == 'plugin.pane.open' and params['placement'] == 'popup' for method, params in self.calls), 2)

    def test_first_log_failure_does_not_prevent_popup(self):
        self.workspaces = []
        original = self.api
        def fail(method, params):
            if method == 'plugin.pane.open' and params['placement'] == 'split':
                raise RuntimeError('fixture initial log failure')
            return original(method, params)
        with patch.object(self.module, 'api', side_effect=fail):
            self.module.report_failure(self.log)
        self.assertTrue(any(method == 'plugin.pane.open' and params['placement'] == 'popup'
                            for method, params in self.calls))
        self.assertNotIn('pane.close', [method for method, _ in self.calls])

    def test_error_panes_use_stable_home_instead_of_ephemeral_log_directory(self):
        home = Path(self.temp.name) / 'home'
        home.mkdir()
        self.workspaces = []
        with patch.dict(os.environ, {'HOME': str(home)}):
            self.report()
        locations = [params.get('cwd') for method, params in self.calls
                     if method in ('workspace.create', 'plugin.pane.open')]
        self.assertEqual(locations, [str(home)] * 3)

    def test_log_tab_failure_does_not_prevent_popup(self):
        original = self.api
        def fail(method, params):
            if method == 'plugin.pane.open' and params['placement'] == 'tab':
                raise RuntimeError('fixture tab failure')
            return original(method, params)
        with patch.object(self.module, 'api', side_effect=fail):
            self.module.report_failure(self.log)
        self.assertIn('plugin.pane.open', [method for method, _ in self.calls])

    def test_concurrent_reports_create_only_one_workspace(self):
        self.workspaces = []
        original = self.api
        def slow_api(method, params):
            if method == 'workspace.create':
                time.sleep(0.03)
            return original(method, params)
        with patch.object(self.module, 'api', side_effect=slow_api):
            threads = [threading.Thread(target=self.module.report_failure, args=(self.log,)) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
        self.assertEqual(sum(method == 'workspace.create' for method, _ in self.calls), 1)
        placements = [params['placement'] for method, params in self.calls
                      if method == 'plugin.pane.open' and params['entrypoint'] == 'log']
        self.assertEqual(placements.count('split'), 1)
        self.assertEqual(placements.count('tab'), 2)

    def test_deferred_report_waits_for_picker_to_disappear(self):
        with patch.object(self.module, 'api', side_effect=[{}, {}, RuntimeError('pane not found')]) as fake_api, \
             patch.object(self.module.time, 'sleep') as sleep, \
             patch.object(self.module, 'report_failure') as report:
            self.module.deferred_report(self.log, 'wPicker:p1')
        self.assertEqual(fake_api.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        report.assert_called_once_with(self.log)

    def test_log_view_labels_its_own_tab_and_prints_complete_output(self):
        with patch.dict(os.environ, {'HERDR_TAB_ID': 'wError:t2'}), \
             patch.object(self.module, 'api') as fake_api, \
             patch.object(sys, 'stdout', new_callable=io.StringIO) as output:
            self.module.show_log(self.log)
        fake_api.assert_called_once()
        self.assertEqual(fake_api.call_args.args[0], 'tab.rename')
        self.assertEqual(fake_api.call_args.args[1]['tab_id'], 'wError:t2')
        self.assertIn(self.meta['name'], fake_api.call_args.args[1]['label'])
        self.assertIn('Error: fixture', output.getvalue())
        self.assertIn('Workspace: HERDR-ACTION-ERRORS', output.getvalue())
        self.assertNotIn('\x1b', output.getvalue())

    def test_log_view_colors_labels_only_on_a_terminal(self):
        self.log.write_text('Error: broken\nWarn: caution\nInfo: details\n')
        output = io.StringIO()
        output.isatty = lambda: True
        with patch.object(self.module, 'api'), patch.object(sys, 'stdout', output), \
             patch.dict(os.environ, {'TERM': 'xterm-256color'}):
            os.environ.pop('NO_COLOR', None)
            self.module.show_log(self.log)
        rendered = output.getvalue()
        self.assertIn('\x1b[1;38;2;243;139;168mError:\x1b[0m broken', rendered)
        self.assertIn('\x1b[1;38;2;249;226;175mWarn:\x1b[0m  caution', rendered)
        self.assertIn('\x1b[1;38;2;148;226;213mInfo:\x1b[0m  details', rendered)
        self.assertEqual(self.log.read_text(), 'Error: broken\nWarn: caution\nInfo: details\n')

    def test_log_view_respects_no_color(self):
        output = io.StringIO()
        output.isatty = lambda: True
        with patch.object(self.module, 'api'), patch.object(sys, 'stdout', output), \
             patch.dict(os.environ, {'NO_COLOR': ''}):
            self.module.show_log(self.log)
        self.assertNotIn('\x1b', output.getvalue())

    def test_popup_styles_labels_but_draws_message_with_normal_attributes(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 80)
        screen.getch.return_value = ord('q')
        with patch.object(self.module.curses, 'wrapper', side_effect=lambda draw: draw(screen)), \
             patch.object(self.module.curses, 'curs_set'), \
             patch.object(self.module, 'configure_popup_colors', return_value={
                 'Error': 123, 'Info': 456, 'Header': 789, 'Workspace': 101,
                 'Path': 102, 'Timestamp': 103, 'ExitStatus': 104}):
            self.module.show_popup(self.log)
        calls = screen.addnstr.call_args_list
        self.assertTrue(any(c.args[2] == 'Error:' and c.args[4] == 123 for c in calls))
        self.assertTrue(any('Error: fixture' in c.args[2] and c.args[4] == self.module.curses.A_NORMAL for c in calls))

    def test_short_error_is_displayed_once_with_followup_lines(self):
        self.log.write_text('Error: No review target found.\nUse Delete MONOREPO-WORKTREE.\nNothing was deleted.\n')
        with patch.object(self.module, 'api'), patch.object(sys, 'stdout', new_callable=io.StringIO) as output:
            self.module.show_log(self.log)
        self.assertEqual(output.getvalue().count('Error: No review target found.'), 1)
        self.assertEqual(output.getvalue().count('Use Delete MONOREPO-WORKTREE.'), 1)

    def test_missing_log_view_has_no_python_traceback(self):
        self.log.unlink()
        env = {k: v for k, v in os.environ.items() if not k.startswith('HERDR_')}
        result = subprocess.run([sys.executable, str(SCRIPTS / 'herdr-action-errors.py'), 'log', '--log', str(self.log)],
                                env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Traceback', result.stdout + result.stderr)
        self.assertIn('unavailable', result.stdout + result.stderr)

    def test_popup_requests_terminal_default_background(self):
        screen = Mock()
        with patch.object(self.module.curses, 'start_color'), \
             patch.object(self.module.curses, 'use_default_colors') as defaults, \
             patch.object(self.module.curses, 'color_pair', return_value=0):
            self.module.configure_popup_colors(screen)
        defaults.assert_called_once_with()
        screen.bkgd.assert_called_once_with(' ', 0)
        screen.attrset.assert_called_once_with(0)

    def test_popup_color_setup_degrades_on_terminals_without_default_colors(self):
        screen = Mock()
        with patch.object(self.module.curses, 'start_color', side_effect=self.module.curses.error('unsupported')):
            self.module.configure_popup_colors(screen)
        screen.bkgd.assert_not_called()

    def test_display_strips_terminal_control_sequences(self):
        self.assertEqual(self.module.display_text('hello\x1b[31m red\x1b[0m\x1b]52;c;evil\x07\x00'), 'hello red')


@unittest.skipUnless(os.environ.get('HERDR_ACTION_ERRORS_LIVE_TEST') == '1'
                     and os.environ.get('HERDR_ENV') == '1', 'opt-in live Herdr test')
class LiveReporterTests(unittest.TestCase):
    def test_log_stays_background_and_popup_uses_current_workspace(self):
        module = load_runner()
        real_api = module.api
        workspaces = real_api('workspace.list', {})['workspaces']
        current = next(item['workspace_id'] for item in workspaces if item['focused'])
        created = []
        popups = []

        def live_api(method, params):
            if method == 'workspace.list':
                # Force a fresh, isolated log workspace without touching real logs.
                return {'workspaces': [{'label': 'HERDR-ACTION-ERRORS', 'workspace_id': workspace}
                                       for workspace in created]}
            if method == 'workspace.create':
                params = dict(params, label=f'TEST-action-errors-popup-{os.getpid()}')
            result = real_api(method, params)
            if method == 'workspace.create':
                created.append(result['workspace']['workspace_id'])
            if method == 'plugin.pane.open' and params['placement'] == 'popup':
                # Popup placement returns only OK and binds to the active workspace.
                try:
                    popups.append(next(item['workspace_id'] for item in
                                       real_api('workspace.list', {})['workspaces'] if item['focused']))
                finally:
                    # Close only the popup this test just opened.
                    real_api('popup.close', {})
            return result

        try:
            with tempfile.TemporaryDirectory() as directory:
                log = Path(directory) / 'failure.log'
                log.write_text('Error: live popup placement fixture\n')
                log.with_suffix('.json').write_text(json.dumps({
                    'name': 'TEST: popup placement', 'status': 1,
                    'cwd': directory, 'time': '2026-11-13T00:00:00',
                }))
                with patch.object(module, 'api', side_effect=live_api):
                    for report_number in (1, 2):
                        module.report_failure(log)
                        self.assertEqual(len(created), 1)
                        self.assertEqual(popups, [current] * report_number)
                        focused = next(item['workspace_id'] for item in
                                       real_api('workspace.list', {})['workspaces'] if item['focused'])
                        self.assertEqual(focused, current)
                        tabs = real_api('tab.list', {'workspace_id': created[0]})['tabs']
                        self.assertEqual(len(tabs), report_number)
                        self.assertEqual(tabs[0]['number'], 1)
                        self.assertTrue(all(tab['pane_count'] == 1 for tab in tabs))
                        panes = real_api('pane.list', {'workspace_id': created[0]})['panes']
                        self.assertEqual(len(panes), report_number)
                        for pane in panes:
                            layout = real_api('pane.layout', {'pane_id': pane['pane_id']})['layout']
                            self.assertFalse(layout['zoomed'])
                            self.assertEqual(layout['splits'], [])
                            self.assertEqual(len(layout['panes']), 1)
        finally:
            # Restore focus only if a regression moved it into our test workspace.
            if any(item['workspace_id'] in created and item['focused']
                   for item in real_api('workspace.list', {})['workspaces']):
                real_api('workspace.focus', {'workspace_id': current})
            for workspace in created:
                real_api('workspace.close', {'workspace_id': workspace})


@unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
class SocketIntegrationTests(RunnerTests):
    def test_picker_report_survives_runner_exit_and_uses_actual_socket_protocol(self):
        path = self.home / 'herdr.sock'
        self.env.update(HERDR_ENV='1', HERDR_SOCKET_PATH=str(path),
                        HERDR_PLUGIN_ENTRYPOINT_ID='quick-actions-picker', HERDR_PANE_ID='wPicker:p1')
        calls = []
        finished = threading.Event()
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen()
            server.settimeout(4)
            def serve():
                try:
                    while not finished.is_set():
                        connection, _ = server.accept()
                        with connection, connection.makefile() as stream:
                            request = json.loads(stream.readline())
                            calls.append(request)
                            method = request['method']
                            response = {'id': request['id'], 'result': {}}
                            if method == 'pane.get':
                                response = {'id': request['id'], 'error': {'message': 'pane not found'}}
                            elif method == 'workspace.list':
                                response['result'] = {'workspaces': [{'label': 'HERDR-ACTION-ERRORS', 'workspace_id': 'wError'}]}
                            connection.sendall((json.dumps(response) + '\n').encode())
                            if method == 'plugin.pane.open' and request['params']['placement'] == 'popup':
                                finished.set()
                except OSError:
                    finished.set()
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            result = self.run_command(['sh', '-c', 'echo "Error: socket fixture"; exit 17'])
            self.assertEqual(result.returncode, 17)
            self.assertTrue(finished.wait(4), 'detached reporter did not open popup')
            thread.join(timeout=4)
        self.assertTrue(any(call['method'] == 'plugin.pane.open' and call['params']['placement'] == 'tab' for call in calls))
        self.assertTrue(any(call['method'] == 'plugin.pane.open' and call['params']['placement'] == 'popup' for call in calls))


class IntegrationTests(unittest.TestCase):
    def test_review_remove_negative_fixture_never_contacts_inherited_herdr_socket(self):
        with tempfile.TemporaryDirectory() as temporary, socket.socket(socket.AF_UNIX) as server:
            path = Path(temporary) / 'herdr.sock'
            server.bind(str(path))
            server.listen()
            server.settimeout(0.1)
            requests = []
            stopped = threading.Event()

            def serve():
                while not stopped.is_set():
                    try:
                        connection, _ = server.accept()
                    except TimeoutError:
                        continue
                    except OSError:
                        return
                    with connection:
                        connection.settimeout(1)
                        with connection.makefile() as stream:
                            request = json.loads(stream.readline())
                        requests.append(request['method'])
                        # Never create UI, even if the fixture leaks its context.
                        response = {'id': request['id'], 'error': {'message': 'test socket: UI forbidden'}}
                        connection.sendall((json.dumps(response) + '\n').encode())

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            env = {key: value for key, value in os.environ.items() if not key.startswith('HERDR_')}
            env.update(HERDR_ENV='1', HERDR_SOCKET_PATH=str(path))
            try:
                result = subprocess.run([sys.executable, str(ROOT / 'tests/herdr/monorepo_review_remove_test.py')],
                                        env=env, capture_output=True, text=True, timeout=30, check=False)
            finally:
                stopped.set()
                thread.join(timeout=2)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(requests, [], 'negative cleanup tests must never contact an inherited Herdr socket')

    def test_viewer_entrypoints_find_helper_with_canonical_stow_plugin_root(self):
        manifest = ROOT / 'herdr/.config/herdr-action-errors/herdr-plugin.toml'
        panes = tomllib.loads(manifest.read_text())['panes']
        for custom_config in (False, True):
            with self.subTest(custom_config=custom_config), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                home = root / 'home'
                home.mkdir()
                config = root / 'xdg-config' if custom_config else home / '.config'
                scripts = config / 'herdr-spreader'
                scripts.mkdir(parents=True)
                # Probe both manifest commands without needing a curses terminal.
                helper = scripts / RUNNER.name
                helper.write_text('import sys\nprint("VIEWER_MODE=" + sys.argv[1])\n')
                shell = root / 'shell'
                shell.write_text('#!/bin/sh\nprintf "SHELL_CWD=%s\\n" "$PWD"\n')
                shell.chmod(0o700)
                logs = root / 'temporary-logs'
                logs.mkdir()
                env = {key: value for key, value in os.environ.items() if not key.startswith('HERDR_')}
                env.update(HOME=str(home), SHELL=str(shell), HERDR_PLUGIN_ROOT=str(manifest.parent.resolve()))
                if custom_config:
                    env['XDG_CONFIG_HOME'] = str(config)
                else:
                    env.pop('XDG_CONFIG_HOME', None)
                for pane in panes:
                    result = subprocess.run(pane['command'], env=env, cwd=logs, capture_output=True,
                                            text=True, timeout=5, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f'VIEWER_MODE={pane["id"]}', result.stdout, result.stderr)
                    if pane['id'] == 'log':
                        self.assertIn(f'SHELL_CWD={home}', result.stdout)

    def test_all_existing_actions_use_shared_runner(self):
        actions = list(ACTIONS.glob('*.toml'))
        # Private actions are optional on public-profile hosts.
        self.assertTrue({'ws-stowed.toml', 'ws-jira.toml', 'ws-vault.toml'}.issubset(
            {action.name for action in actions}))
        for action in actions:
            data = tomllib.loads(action.read_text())
            with self.subTest(action=action.name):
                command = shlex.split(data['command'])
                self.assertIn('action-bootstrap.sh', command[1])
                self.assertEqual(command[2], '--scope')
                self.assertEqual(command[4:6], ['--', 'python3'])
                self.assertIn('herdr-action-errors.py', command[6])
                self.assertEqual(command[7:9], ['run', '--name'])
                self.assertEqual(command[9], data['name'])
                self.assertIn('--', command)

    @unittest.skipUnless(RUNNER.exists(), 'runner not implemented yet')
    def test_every_configured_action_retains_a_forced_launcher_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            scripts = home / '.config/herdr-spreader'
            scripts.mkdir(parents=True)
            # Isolate setup: this test proves capture after a successful bootstrap.
            fake_repo = home / 'fixture-repo'
            fake_runner = fake_repo / 'herdr-spreader/.config/herdr-spreader' / RUNNER.name
            fake_runner.parent.mkdir(parents=True)
            fake_runner.write_text(RUNNER.read_text())
            (scripts / RUNNER.name).symlink_to(fake_runner)
            (scripts / 'action-bootstrap.sh').symlink_to(SCRIPTS / 'action-bootstrap.sh')
            engine = fake_repo / 'scripts/action-tools.py'
            engine.parent.mkdir()
            engine.write_text('import os,sys\ni=sys.argv.index("--")\nos.execvp(sys.argv[i+1],sys.argv[i+1:])\n')
            binary = home / 'bin'
            binary.mkdir()
            spreader = binary / 'herdr-spreader'
            spreader.write_text('#!/bin/sh\necho "Error: forced spreader failure" >&2\nexit 31\n')
            spreader.chmod(0o700)
            env = {key: value for key, value in os.environ.items() if not key.startswith('HERDR_')}
            env.update(HOME=str(home), XDG_STATE_HOME=str(home / 'state'), PATH=f'{binary}:{env["PATH"]}')
            for path in sorted(ACTIONS.glob('*.toml')):
                action = tomllib.loads(path.read_text())
                command = action['command']
                for argument in shlex.split(command):
                    if argument.endswith('.sh') and not argument.endswith('/action-bootstrap.sh'):
                        stub = home / argument.removeprefix('~/')
                        stub.write_text('#!/bin/sh\necho "Error: forced action failure" >&2\nexit 31\n')
                rendered = command.replace('{{.Value}}', 'fixture-value')
                if action.get('type') == 'form' and '{{.Value}}' not in command:
                    rendered += ' fixture-value'
                result = subprocess.run(['sh', '-c', rendered], env=env, capture_output=True,
                                        text=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 31, f'{path.name}: {result.stderr}')
            metadata = [json.loads(path.read_text()) for path in (home / 'state/herdr/action-errors').glob('*.json')]
            self.assertEqual({item['name'] for item in metadata}, {tomllib.loads(p.read_text())['name'] for p in ACTIONS.glob('*.toml')})

    def test_legacy_wrappers_use_shared_runner_and_never_type_into_pane(self):
        for wrapper in SCRIPTS.glob('*-notify.sh'):
            with self.subTest(wrapper=wrapper.name):
                source = wrapper.read_text()
                self.assertIn('herdr-action-errors.py', source)
                self.assertNotIn('herdr pane run', source)


if __name__ == '__main__':
    unittest.main()
