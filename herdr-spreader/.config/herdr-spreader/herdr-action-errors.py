#!/usr/bin/env python3
"""Run Herdr Plus actions and retain failures in a log tab and floating popup."""
import argparse
import curses
import fcntl
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import termios
import textwrap
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

import tomllib

PLUGIN_ID = 'local.action-errors'
SCRIPT = Path(__file__).resolve()
ACTIVE = 'HERDR_ACTION_ERROR_ACTIVE'
# Remove ANSI CSI/OSC (including clipboard writes), other escape sequences,
# and control characters before displaying untrusted command output.
ESCAPES = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f-\x9f]')


def display_text(text):
    return ESCAPES.sub('', text).expandtabs(4)


# Catppuccin Mocha defaults; user-configurable semantic roles, shared by viewers.
DEFAULT_COLORS = {
    'Error': (243, 139, 168), 'Warn': (249, 226, 175), 'Info': (148, 226, 213),
    'Workspace': (203, 166, 247), 'Timestamp': (249, 226, 175),
    'ExitStatus': (249, 226, 175), 'Path': (137, 180, 250), 'Input': (166, 227, 161),
}
THEME_KEYS = {'error': 'Error', 'warn': 'Warn', 'info': 'Info', 'workspace': 'Workspace',
              'timestamp': 'Timestamp', 'exit_status': 'ExitStatus', 'path': 'Path', 'input': 'Input'}
BOLD_STYLES = {'Error', 'Warn', 'Info', 'Header'}


def load_theme(path=None):
    """Invalid themes must never prevent an action failure from being shown."""
    colors = DEFAULT_COLORS.copy()
    if path is None:
        config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
        path = Path(os.environ.get('HERDR_ACTION_ERRORS_THEME') or config / 'herdr-spreader/action-errors-theme.toml')
    try:
        with Path(path).expanduser().open('rb') as stream:
            overrides = tomllib.load(stream).get('colors', {})
        if not isinstance(overrides, dict):
            raise TypeError('colors must be a table')
        for key, value in overrides.items():
            if key not in THEME_KEYS or not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value):
                raise ValueError('invalid color role or hex color')
            colors[THEME_KEYS[key]] = (int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16))
    except FileNotFoundError:
        pass
    except (OSError, TypeError, ValueError):
        print('Warn: Notification theme is invalid or unreadable; using default colors.', file=sys.stderr)
        return DEFAULT_COLORS.copy()
    return colors


THEME = load_theme()
LEVEL_PREFIX = re.compile(r'^(\s*)((?:\[)?(error|warn(?:ing)?|info|fatal)(?:\])?[: ]+)', re.IGNORECASE)
HEADER = re.compile(r'\s*([A-Za-z][A-Za-z0-9 _/()-]{0,80}:)(?=\s|$)')
WORKSPACE_FIELD = re.compile(r'\s*Workspace:\s*([^\n]+)')
PATH_FIELD = re.compile(r'\s*(?:Full log|Path|Directory|File):\s*([^\n]+)')
WORKSPACE = re.compile(r'\b(?:HERDR-ACTION-ERRORS|(?:REVIEW-)?[A-Z][A-Z0-9]*-[0-9]+(?:-[A-Z0-9]+)*)\b')
TIMESTAMP = re.compile(r'\b(?:\d{4}-\d{2}-\d{2}[T ])?\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b')
EXIT_VALUE = re.compile(r'\b(?:exit status:\s*|exit\s+)(-?\d+)\b', re.IGNORECASE)
PATH = re.compile(r'''(?<![\w:/])(?:~?/|\.{1,2}/|[\w.-]+/)[^\s<>"']+''')
QUOTED_PATH = re.compile(r'''["']((?:~?/|\.{1,2}/)[^\n"']+)["']''')


def log_line(line):
    """Return safe text plus the label span and its canonical severity."""
    line = display_text(line)
    if not line.strip():
        return line, '', ''
    if match := LEVEL_PREFIX.match(line):
        name = match[3].lower()
        level = 'Error' if name in ('error', 'fatal') else 'Warn' if name.startswith('warn') else 'Info'
        # Align messages after the longest standard label ("Error:").
        # Leave separator whitespace outside the styled span.
        prefix = match[1] + 'Warn:' if level == 'Warn' else match[0].rstrip()
        padding = ' ' * max(1, len('Error: ') - len(prefix))
        return prefix + padding + line[match.end():], prefix, level
    return 'Info:  ' + line, 'Info:', 'Info'


def styled_line(line):
    """Classify safe text once, shared by ANSI and curses renderers."""
    line, prefix, level = log_line(line)
    styles = [''] * len(line)

    def mark(start, end, style):
        styles[start:end] = [style] * (end - start)

    if match := HEADER.match(line, len(prefix)):
        mark(*match.span(1), 'Header')
    for match in WORKSPACE.finditer(line):
        mark(*match.span(), 'Workspace')
    # Explicit labels also support workspace names containing spaces.
    if match := WORKSPACE_FIELD.match(line, len(prefix)):
        mark(*match.span(1), 'Workspace')
    for match in TIMESTAMP.finditer(line):
        mark(*match.span(), 'Timestamp')
    for match in EXIT_VALUE.finditer(line):
        mark(*match.span(1), 'ExitStatus')
    # A workspace identity within a filesystem path is part of the blue path.
    for match in PATH.finditer(line):
        end = match.end()
        while end > match.start() and line[end - 1] in '.,;:!?)]}':
            end -= 1
        mark(match.start(), end, 'Path')
    for match in QUOTED_PATH.finditer(line):
        mark(*match.span(1), 'Path')
    if match := PATH_FIELD.match(line, len(prefix)):
        start, end = match.span(1)
        if line[start] in '\"\'' and line[end - 1] == line[start]:
            start, end = start + 1, end - 1
        else:
            end = start + len(line[start:end].rstrip('.,;:!?)]}'))
        mark(start, end, 'Path')
    if match := re.match(r'\s*Input(?: \([^\n]*?\))?: ', line[len(prefix):]):
        mark(len(prefix) + match.end(), len(line.rstrip('\n')), 'Input')
    if prefix:
        mark(0, len(prefix), level)
    spans = []
    start = 0
    while start < len(line):
        end = start + 1
        while end < len(line) and styles[end] == styles[start]:
            end += 1
        if styles[start]:
            spans.append((start, end, styles[start]))
        start = end
    return line, spans


def format_log_text(text, color=False):
    rows = []
    for raw in text.splitlines(keepends=True):
        line, spans = styled_line(raw)
        if color:
            for start, end, style in reversed(spans):
                codes = ['1'] if style in BOLD_STYLES else []
                if rgb := THEME.get(style):
                    codes.extend(['38', '2', *map(str, rgb)])
                line = line[:start] + f'\x1b[{";".join(codes)}m' + line[start:end] + '\x1b[0m' + line[end:]
        rows.append(line)
    return ''.join(rows)


def popup_rows(content, width):
    rows = []
    for raw in content.splitlines():
        line, spans = styled_line(raw)
        cursor = 0
        for wrapped in textwrap.wrap(line, max(1, width), replace_whitespace=False) or ['']:
            start = line.find(wrapped, cursor)
            end = start + len(wrapped)
            clipped = [(max(a, start) - start, min(b, end) - start, style)
                       for a, b, style in spans if a < end and b > start]
            rows.append((wrapped, clipped))
            cursor = end
    return rows


def api(method, params):
    request = {'jsonrpc': '2.0', 'id': 'action-errors', 'method': method, 'params': params}
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(4)
        connection.connect(os.environ['HERDR_SOCKET_PATH'])
        connection.sendall((json.dumps(request) + '\n').encode())
        try:
            with connection.makefile() as stream:
                response = json.loads(stream.readline(4 * 1024 * 1024))
        except (OSError, ValueError) as error:
            raise RuntimeError(f'invalid Herdr API response: {error}') from error
    if 'error' in response:
        raise RuntimeError(response['error'].get('message', str(response['error'])))
    return response['result']


def warn(message, level='Warn'):
    color = sys.stderr.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    print(format_log_text(f'{level}: Herdr action errors: {message}', color=color), file=sys.stderr)


def read_metadata(log):
    try:
        return json.loads(log.with_suffix('.json').read_text())
    except (OSError, ValueError) as error:
        raise RuntimeError(f'cannot read error metadata for {log}: {error}') from error


def report_failure(log):
    """Best-effort reporting; no input is ever sent to an existing pane."""
    log = Path(log).resolve()
    meta = read_metadata(log)
    env = {'HERDR_ACTION_ERROR_LOG': str(log)}
    # Log directories may be removed by cleanup; never strand an interactive shell there.
    cwd = str(Path.home())
    # Serialize lookup/create across simultaneous action failures.
    lock_fd = os.open(log.parent / '.workspace.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        with os.fdopen(lock_fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            workspaces = api('workspace.list', {}).get('workspaces', [])
            workspace = next((item for item in workspaces if item.get('label') == 'HERDR-ACTION-ERRORS'), None)
            initial_pane = None
            if workspace is None:
                created = api('workspace.create', {'label': 'HERDR-ACTION-ERRORS', 'cwd': cwd, 'focus': False})
                initial_pane = created['root_pane']['pane_id']
                # Zoomed placement steals workspace focus even with focus=False.
                # Split in the first tab, then remove only our new empty shell.
                placement = {'placement': 'split', 'target_pane_id': initial_pane, 'direction': 'down'}
            else:
                placement = {'placement': 'tab', 'workspace_id': workspace['workspace_id']}
            api('plugin.pane.open', {
                'plugin_id': PLUGIN_ID, 'entrypoint': 'log', **placement,
                'focus': False, 'cwd': cwd, 'env': env,
            })
            if initial_pane is not None:
                api('pane.close', {'pane_id': initial_pane})
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        warn(f'could not open log tab: {error}; log: {log}')
    # Popup has no workspace/pane selector: show over the current workspace.
    # Do not let a log-tab error prevent the summary popup.
    try:
        api('plugin.pane.open', {
            'plugin_id': PLUGIN_ID, 'entrypoint': 'popup', 'placement': 'popup',
            'width': '70%', 'height': '55%', 'focus': True, 'cwd': cwd, 'env': env,
        })
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        warn(f'could not open popup: {error}; {meta["name"]} failed; log: {log}')


def deferred_report(log, picker):
    """Wait for the action picker to close so its teardown cannot hide the popup."""
    if picker:
        for _ in range(100):
            try:
                api('pane.get', {'pane_id': picker})
            except RuntimeError:
                break  # The picker exited.
            time.sleep(0.1)
    report_failure(log)


def launch_report(log):
    if os.environ.get('HERDR_ENV') != '1' or not os.environ.get('HERDR_SOCKET_PATH'):
        return
    if os.environ.get('HERDR_PLUGIN_ENTRYPOINT_ID') == 'quick-actions-picker':
        # The picker exits immediately after the command. Do not block it or
        # leave the reporter connected to its dying terminal.
        with log.with_suffix('.report.log').open('ab') as errors:
            os.chmod(errors.name, 0o600)
            subprocess.Popen(
                [sys.executable, str(SCRIPT), 'report', '--log', str(log),
                 '--picker', os.environ.get('HERDR_PANE_ID', '')],
                stdin=subprocess.DEVNULL, stdout=errors, stderr=errors,
                start_new_session=True,
            )
    else:
        report_failure(log)


def exit_status(code):
    return 128 - code if code < 0 else code


def create_log():
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'herdr/action-errors'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(state, 0o700)
    fd, filename = tempfile.mkstemp(prefix=datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-'), suffix='.log', dir=state)
    return fd, Path(filename)


def action_inputs(explicit=()):
    """Only explicitly designated action fields, never arbitrary environment/stdin."""
    try:
        inherited = json.loads(os.environ.get('HERDR_ACTION_INPUTS', '[]'))
    except ValueError:
        inherited = []
    entries = inherited if isinstance(inherited, list) else []
    value = os.environ.get('HERDR_PLUS_VALUE', '')
    result = []
    for entry in [*entries, *([['Input', value]] if value else []), *explicit]:
        if (isinstance(entry, (list, tuple)) and len(entry) == 2
                and all(isinstance(part, str) for part in entry)):
            entry = list(entry)
            if entry not in result:
                result.append(entry)
    return result


def input_rows(inputs):
    def safe(value):
        return json.dumps(value, ensure_ascii=True)[1:-1].replace('\\"', '"')
    return ''.join(f'Info:  Input{(" (" + safe(label) + ")") if label != "Input" else ""}: {safe(value)}\n'
                   for label, value in inputs)


def notify_failure(name, status, message, sources, inputs=()):
    """Snapshot a background job's logs, regardless of inherited nesting markers."""
    fd, log = create_log()
    with os.fdopen(fd, 'wb') as output:
        output.write((message + '\n').encode())
        for source in sources:
            output.write(f'\n--- {source} ---\n'.encode())
            try:
                with source.open('rb') as stream:
                    remaining = os.fstat(stream.fileno()).st_size
                    while remaining > 0:
                        chunk = stream.read(min(65536, remaining))
                        if not chunk:
                            break
                        output.write(chunk)
                        remaining -= len(chunk)
            except OSError as error:
                output.write(f'Unable to read log: {error}\n'.encode())
    finish_failure(log, name, status, action_inputs(inputs))


def run_action(name, command, bootstrap_scope=None, inputs=()):
    inputs = action_inputs(inputs)
    env = dict(os.environ, **{ACTIVE: '1', 'HERDR_ACTION_INPUTS': json.dumps(inputs)})
    if bootstrap_scope:
        engine = Path(__file__).resolve().parents[3] / 'scripts/action-tools.py'
        command = ['python3', str(engine), '--scope', bootstrap_scope, '--run', '--', *command]
    # Persistent servers can predate shell setup. Supply stable user launchers
    # and mise shims without sourcing profiles or overriding inherited precedence.
    data = Path(env.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    shims = Path(env.get('MISE_DATA_DIR') or data / 'mise') / 'shims'
    path = env.get('PATH', os.defpath).split(os.pathsep)
    for directory in (Path.home() / '.local/bin', shims):
        if directory.is_dir() and str(directory) not in path:
            path.append(str(directory))
    env['PATH'] = os.pathsep.join(path)
    if os.environ.get(ACTIVE) == '1':
        # An outer runner owns the capture, status, and single notification.
        if context := os.environ.get('HERDR_ACTION_INPUT_FILE'):
            try:
                context_fd = os.open(context, os.O_WRONLY | os.O_APPEND)
                with os.fdopen(context_fd, 'w') as stream:
                    stream.write(json.dumps(inputs) + '\n')
            except OSError:
                pass  # The outer action may already have finished.
        try:
            return exit_status(subprocess.call(command, env=env))
        except FileNotFoundError as error:
            warn(str(error))
            return 127
    fd, log = create_log()
    context = log.with_suffix('.inputs')
    context_fd = os.open(context, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(context_fd)
    env['HERDR_ACTION_INPUT_FILE'] = str(context)
    # Use a regular file, not a pipe: detached descendants must not keep the
    # launcher waiting forever after its immediate action exits.
    previous_cr = False
    with os.fdopen(fd, 'wb') as capture, log.open('rb') as reader:
        try:
            process = subprocess.Popen(command, stdout=capture, stderr=subprocess.STDOUT, env=env)
        except OSError as error:
            capture.write(f'Error: {error}\n'.encode())
            capture.flush()
            status = 127 if isinstance(error, FileNotFoundError) else 126
        else:
            try:
                while process.poll() is None:
                    previous_cr = forward_output(reader, previous_cr)
                    time.sleep(0.03)
                status = exit_status(process.wait())
            except KeyboardInterrupt:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                status = 130
        forward_output(reader, previous_cr)
    try:
        with context.open() as stream:
            for row in stream:
                with suppress(ValueError):
                    for entry in json.loads(row):
                        if entry not in inputs:
                            inputs.append(entry)
        context.unlink()
    except OSError:
        pass  # Input bookkeeping must not replace the action's exit status.
    if status == 0:
        log.unlink()
        return 0
    finish_failure(log, name, status, inputs)
    return status


def failure_level(log, status):
    # Deletion guards use EX_USAGE plus an explicit Warn diagnostic for a wrong
    # action. Never downgrade an actual failure just because it emitted warnings.
    if status == 64:
        with suppress(OSError):
            with log.open('rb') as stream:
                output = display_text(stream.read(65536).decode(errors='replace'))
            if re.search(r'^Warn:', output, re.MULTILINE) and not re.search(r'^(?:Error|Fatal):', output, re.MULTILINE | re.IGNORECASE):
                return 'Warn'
    return 'Error'


def finish_failure(log, name, status, inputs=()):
    level = failure_level(log, status)
    metadata = {'name': name, 'status': status, 'level': level, 'cwd': os.getcwd(), 'time': datetime.now(timezone.utc).isoformat(), 'inputs': list(inputs)}
    warn(f'{name} failed (exit {status}); log: {log}', level=level)
    try:
        meta_fd = os.open(log.with_suffix('.json'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(meta_fd, 'w') as stream:
            json.dump(metadata, stream)
        launch_report(log)
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        warn(f'could not report failure: {error}; log: {log}')


def forward_output(reader, previous_cr=False):
    # sudo's PTY can disable output processing on our shared terminal while
    # its child runs. Plain LF then moves down without returning to column 0.
    # Fix terminal display only: captured logs and redirected output stay raw.
    translate = False
    if sys.stdout.isatty():
        with suppress(OSError, ValueError):
            flags = termios.tcgetattr(sys.stdout.fileno())[1]
            translate = not (flags & termios.OPOST and flags & termios.ONLCR)
    while chunk := reader.read(65536):
        prefix = b'\r' if previous_cr else b''
        previous_cr = chunk.endswith(b'\r')
        rendered = re.sub(rb'(?<!\r)\n', b'\r\n', prefix + chunk)[len(prefix):] if translate else chunk
        try:
            sys.stdout.buffer.write(rendered)
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            return previous_cr
    return previous_cr


def read_failure(log):
    log = Path(log)
    meta = read_metadata(log)
    # Bound popup memory for very large build logs; the complete log stays on disk.
    with log.open('rb') as stream:
        stream.seek(max(0, log.stat().st_size - 128 * 1024))
        output = display_text(stream.read().decode(errors='replace'))
    errors = [line for line in output.splitlines() if re.search(r'error|failed|fatal|exception|refusing', line, re.IGNORECASE)]
    summary = errors[-1] if errors else next((line for line in reversed(output.splitlines()) if line.strip()), 'Command exited without output.')
    if len(output.splitlines()) <= 8 and output.strip():
        summary = output.strip()
    level = 'Warn' if meta.get('level') == 'Warn' else 'Error'
    header = f'{level}: {display_text(meta["name"])}\n{input_rows(meta.get("inputs", []))}Exit status: {meta["status"]}   {meta["time"]}\n\n{summary}\n\nFull log: {log}\nWorkspace: HERDR-ACTION-ERRORS\n\n'
    return header, output


def show_log(log):
    header, output = read_failure(log)
    meta = read_metadata(log)
    if tab := os.environ.get('HERDR_TAB_ID'):
        try:
            label = f'{meta["time"][11:19]} · {display_text(meta["name"])[:64]}'
            api('tab.rename', {'tab_id': tab, 'label': label})
        except (OSError, KeyError, ValueError, RuntimeError) as error:
            warn(f'could not label log tab: {error}')
    color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    print(format_log_text(header, color=color), end='')
    if not output.strip() or output.strip() in header:
        return
    print(format_log_text('--- Command output ---\n', color=color))
    with log.open(errors='replace') as stream:
        for line in stream:
            print(format_log_text(line, color=color), end='')


def nearest_terminal_color(rgb, count):
    """Approximate the configured RGB, not a hard-coded Mocha fallback."""
    palette = [(0, 0, 0), (128, 0, 0), (0, 128, 0), (128, 128, 0),
               (0, 0, 128), (128, 0, 128), (0, 128, 128), (192, 192, 192),
               (128, 128, 128), (255, 0, 0), (0, 255, 0), (255, 255, 0),
               (0, 0, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255)]
    if count >= 256:
        steps = (0, 95, 135, 175, 215, 255)
        palette.extend((r, g, b) for r in steps for g in steps for b in steps)
        palette.extend((v, v, v) for v in range(8, 239, 10))
    return min(range(min(count, len(palette))),
               key=lambda index: sum((a - b) ** 2 for a, b in zip(rgb, palette[index], strict=True)))


def configure_popup_colors(screen):
    # Keep messages and background terminal-default, including transparency.
    palette = THEME
    attrs = {style: curses.A_BOLD if style in BOLD_STYLES else curses.A_NORMAL for style in palette}
    attrs['Header'] = curses.A_BOLD
    with suppress(curses.error):
        curses.start_color()
        curses.use_default_colors()
        screen.bkgd(' ', curses.color_pair(0))
        screen.attrset(curses.color_pair(0))
        if 'NO_COLOR' in os.environ:
            return attrs
        colors = getattr(curses, 'COLORS', 0)
        if colors <= 0:
            return attrs
        mutable = colors >= 256 and curses.can_change_color()
        for pair, (level, rgb) in enumerate(palette.items(), 1):
            with suppress(curses.error):
                if mutable:
                    foreground = 239 + pair
                    curses.init_color(foreground, *(round(value * 1000 / 255) for value in rgb))
                else:
                    foreground = nearest_terminal_color(rgb, colors)
                curses.init_pair(pair, foreground, -1)
                attrs[level] |= curses.color_pair(pair)
    return attrs


def show_popup(log):
    header, output = read_failure(log)
    content = header if not output.strip() or output.strip() in header else header + '--- Command output ---\n' + output

    def draw(screen):
        curses.curs_set(0)
        level_attrs = configure_popup_colors(screen)
        screen.keypad(True)
        offset = 0
        while True:
            height, width = screen.getmaxyx()
            rows = popup_rows(content, max(1, width - 4))
            available = max(1, height - 2)
            offset = min(offset, max(0, len(rows) - available))
            screen.erase()
            for row, (text, spans) in enumerate(rows[offset:offset + available]):
                with suppress(curses.error):
                    screen.addnstr(row, 2, text, max(0, width - 4), curses.A_NORMAL)
                    for start, end, style in spans:
                        screen.addnstr(row, 2 + start, text[start:end], max(0, width - 4 - start), level_attrs[style])
            footer = 'Enter/Esc/q: close   Up/Down/PgUp/PgDn: scroll'
            with suppress(curses.error):
                screen.addnstr(height - 1, 1, footer, max(0, width - 2), curses.A_DIM)
            screen.refresh()
            key = screen.getch()
            if key in (10, 13, 27, ord('q')):
                return
            if key in (curses.KEY_DOWN, ord('j')):
                offset += 1
            elif key in (curses.KEY_UP, ord('k')):
                offset = max(0, offset - 1)
            elif key == curses.KEY_NPAGE:
                offset += available
            elif key == curses.KEY_PPAGE:
                offset = max(0, offset - available)
    curses.wrapper(draw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    run = modes.add_parser('run')
    run.add_argument('--name', required=True)
    run.add_argument('--bootstrap-scope')
    run.add_argument('--input', action='append', default=[], metavar='LABEL=VALUE')
    run.add_argument('command', nargs=argparse.REMAINDER)
    notify = modes.add_parser('notify')
    notify.add_argument('--name', required=True)
    notify.add_argument('--input', action='append', default=[], metavar='LABEL=VALUE')
    notify.add_argument('--status', type=int, required=True)
    notify.add_argument('--message', required=True)
    notify.add_argument('--source-log', action='append', type=Path, default=[])
    report = modes.add_parser('report')
    report.add_argument('--log', required=True, type=Path)
    report.add_argument('--picker', default='')
    for mode in ('popup', 'log'):
        viewer = modes.add_parser(mode)
        viewer.add_argument('--log', default=os.environ.get('HERDR_ACTION_ERROR_LOG'), type=Path)
    args = parser.parse_args()
    if args.mode in ('run', 'notify'):
        if any('=' not in entry for entry in args.input):
            parser.error('--input requires LABEL=VALUE')
        args.input = [entry.split('=', 1) for entry in args.input]
    if args.mode == 'run':
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        if not command:
            parser.error('run requires a command after --')
        return run_action(args.name, command, args.bootstrap_scope, args.input)
    if args.mode == 'notify':
        if not 1 <= args.status <= 255:
            parser.error('notify requires a failure status from 1 to 255')
        notify_failure(args.name, args.status, args.message, args.source_log, args.input)
        return 0
    if not args.log:
        parser.error('a log path is required')
    try:
        if args.mode == 'report':
            deferred_report(args.log, args.picker)
        elif args.mode == 'popup':
            show_popup(args.log)
        else:
            show_log(args.log)
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        # Old tabs can outlive retained logs; show a concise stale-view message.
        # Do not expose raw exception/provider output in the terminal.
        if args.mode in ('log', 'popup'):
            print('Action error log is unavailable (it may have been removed).\n'
                  'Retry the action to capture a fresh failure.', file=sys.stderr)
            return 1
        raise error
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
