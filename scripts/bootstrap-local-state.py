#!/usr/bin/env python3
"""Create missing local bootstrap state without replacing independent preferences."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILTER = "jq 'del(.lastChangelogVersion, .extensionChangelogVersions)'"
SMUDGE = 'cat'


def git_env():
    # Explicit -C must not be redirected by an action's inherited Git context.
    return {k: v for k, v in os.environ.items() if k not in
            {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE'}}


def config(root, key):
    result = subprocess.run(['git', '-C', str(root), 'config', '--get', key], env=git_env(), capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise RuntimeError('Could not inspect local Git configuration')
    return result.stdout.strip() if result.returncode == 0 else None


def read_object(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise ValueError('Missing or malformed bootstrap settings') from error
    if not isinstance(data, dict):
        raise ValueError('Bootstrap settings must be an object')
    return data


def live_settings(root, home):
    directory = home / '.claude'
    if directory.is_symlink() and directory.resolve() != (root / 'claude/.claude').resolve():
        raise RuntimeError('Independent Claude directory link needs explicit review')
    live = directory / 'settings.json'
    if live.is_symlink():
        raise RuntimeError('Independent Claude settings link needs explicit review')
    return live


def check_state(component, root=ROOT, home=None):
    root, home = Path(root), Path(home or Path.home())
    if component == 'git-filter':
        return (config(root, 'filter.pi-settings.clean') == FILTER
                and config(root, 'filter.pi-settings.smudge') == SMUDGE
                and config(root, 'filter.pi-settings.required') == 'true')
    if component == 'claude-settings':
        live = live_settings(root, home)
        if not live.exists():
            return False
        if not live.is_file():
            raise RuntimeError('Claude settings is not a regular file; preserved')
        # Existing settings may contain credentials: do not inspect their contents.
        return True
    raise ValueError('Unknown bootstrap state component')


def ensure_state(component, root=ROOT, home=None):
    root, home = Path(root), Path(home or Path.home())
    if check_state(component, root, home):
        return
    if component == 'git-filter':
        clean = config(root, 'filter.pi-settings.clean')
        smudge = config(root, 'filter.pi-settings.smudge')
        required = config(root, 'filter.pi-settings.required')
        if clean not in (None, FILTER) or smudge not in (None, SMUDGE) or required not in (None, 'true'):
            raise RuntimeError('Custom Git filter requires explicit consent; unchanged')
        for key, value in [('filter.pi-settings.clean', FILTER), ('filter.pi-settings.smudge', SMUDGE), ('filter.pi-settings.required', 'true')]:
            result = subprocess.run(['git', '-C', str(root), 'config', '--local', key, value], env=git_env(), capture_output=True)
            if result.returncode:
                raise RuntimeError('Could not configure required Git filter')
        return
    if component != 'claude-settings':
        raise ValueError('Unknown bootstrap state component')
    data = read_object(root / 'claude/.claude/settings.base.json')
    live = live_settings(root, home)
    live.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if live.parent.stat().st_uid != os.getuid() or live.parent.stat().st_mode & 0o022:
        raise RuntimeError('Unsafe Claude settings directory; unchanged')
    fd, temporary = tempfile.mkstemp(prefix='.bootstrap-settings-', dir=live.parent)
    try:
        with os.fdopen(fd, 'w') as writer:
            json.dump(data, writer, indent=2)
            writer.write('\n')
            writer.flush()
            os.fsync(writer.fileno())
        # Publish complete JSON only if no other process has created the live file.
        try:
            os.link(temporary, live)
        except FileExistsError:
            raise RuntimeError('Claude settings appeared concurrently; preserved') from None
    finally:
        os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('component', choices=['git-filter', 'claude-settings'])
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            return int(not check_state(args.component))
        ensure_state(args.component)
        return 0
    except (OSError, ValueError, RuntimeError):
        print('Local bootstrap state requires explicit repair; existing settings were preserved.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
