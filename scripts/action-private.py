#!/usr/bin/env python3
"""Read-only scoped private prerequisites; never execute private declarations."""
import argparse
import contextlib
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

DETAILS = {
    'labctl-config': 'repair the active owner-only labctl config; shell exports are not overrides',
    'db-readiness': 'set LABCTL_MONO_DB_GUARD_CONFIG to an owner-only valid readiness JSON file',
    'monorepo-env': 'repair private environment source, section, allowlist and encrypted references',
    'kafka-infra': 'use labctl-kafka-infra with --development and runtime --host-ip',
    'sandbox-work': 'repair private sandbox names, relative directories and monitor declaration',
    'loggo': 'repair configured private Loggo template or local encrypted reference',
}


def public_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError) as error:
        raise ValueError('Public requirement manifest unavailable or invalid') from error


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace('-', '_'), path)
    if spec is None or spec.loader is None:
        raise ValueError('Public validator unavailable')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def private_bytes(path, limit=131072, allow_link=False):
    """Bound reads and reject unsafe types before opening (including FIFOs)."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Absolute private file required')
    if allow_link:
        path = path.resolve(strict=True)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > limit):
            raise ValueError('Unsafe private file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError('Private file too large')
        return data
    finally:
        os.close(fd)


def private_text(path, limit=131072, allow_link=False):
    return private_bytes(path, limit, allow_link).decode('utf-8')


class PrivateRequirements:
    def __init__(self, root, home, env):
        self.root, self.home, self.env = Path(root), Path(home), dict(env)
        data = public_json(self.root / 'scripts/action-private.json')
        if (not isinstance(data, dict) or data.get('schema') != 1
                or not isinstance(data.get('scopes'), dict)):
            raise ValueError('Invalid private requirement manifest')
        self.scopes = data['scopes']
        actions = public_json(self.root / 'scripts/action-tools.json')['scopes']
        if set(self.scopes) != set(actions):
            raise ValueError('Private scope declaration mismatch')
        for scope, ids in self.scopes.items():
            if (not isinstance(scope, str) or not isinstance(ids, list)
                    or any(not isinstance(i, str) or i not in DETAILS for i in ids)
                    or len(ids) != len(set(ids))):
                raise ValueError('Invalid private requirements')

    def config(self):
        base = Path(self.env.get('XDG_CONFIG_HOME') or self.home / '.config')
        path = base / 'labctl/config.env'
        private_text(path, allow_link=True)
        # Only public code is sourced. The actual loader parses literal private
        # data, clears inherited settings and validates its own config schema.
        script = '''set +x
set -euo pipefail
source "$1/common.sh"
source "$1/config.sh"
labctl_config_load "$2" >/dev/null 2>&1 || exit 1
for name in "${labctl_config_required_vars[@]}" "${labctl_config_optional_vars[@]}"; do
  export "$name"
done
exec /usr/bin/python3 -c 'import os,json; print(json.dumps({k:v for k,v in os.environ.items() if k.startswith("LABCTL_")}))'
'''
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}
        result = subprocess.run(['/bin/bash', '-c', script, 'private-preflight',
                                 str(self.root / 'incus/.local/lib/labctl'), str(path)],
                                env=env, capture_output=True, text=True, timeout=10, check=False)
        if result.returncode or len(result.stdout) > 262144:
            raise ValueError('Invalid private labctl config')
        try:
            return json.loads(result.stdout)
        except ValueError as error:
            raise ValueError('Invalid private configuration result') from error

    def reference(self, value):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/_.-]*', value) or '..' in value:
            raise ValueError('Invalid encrypted reference')
        store = Path(self.env.get('PASSWORD_STORE_DIR') or self.home / '.password-store')
        # Encrypted GPG packets are binary; availability does not require
        # decoding, decrypting or validating their credential contents.
        private_bytes(store / (value + '.gpg'), limit=1048576)

    def db(self, values):
        path = Path(values.get('LABCTL_MONO_DB_GUARD_CONFIG', ''))
        private_text(path, limit=16384)
        # Use the canonical schema validator, not a weaker field-presence check.
        module(self.root / 'incus/.local/share/labctl/db-bootstrap.py').load_spec(path)

    def kafka(self, values):
        hook = values.get('LABCTL_MONO_STAGE_APP_INFRA_COMMAND', '')
        if not hook or len(hook) > 16384 or any(x in hook for x in [';', '\n', '\r', '`', '$(', '|', '&', '<', '>']):
            raise ValueError('Unsupported infrastructure hook')
        args = shlex.split(hook)
        # Require one recognized invocation; never execute the hook text.
        helper = '/usr/local/bin/labctl-kafka-infra'
        if args[:2] in [['python3', helper], ['/usr/bin/python3', helper]]:
            args = args[2:]
        elif args[:1] == [helper]:
            args = args[1:]
        else:
            raise ValueError('Managed infrastructure helper required')
        options = {}
        if len(args) % 2:
            raise ValueError('Invalid helper arguments')
        for name, value in zip(args[::2], args[1::2], strict=True):
            if name not in {'--development', '--host-ip', '--target', '--state'} or name in options or not value or value.startswith('-'):
                raise ValueError('Invalid helper option')
            options[name] = value
        if not options.get('--development') or options.get('--host-ip') not in {'$HOST_IP', '${HOST_IP}'}:
            raise ValueError('Runtime sandbox address required')
        development = options['--development']
        if (not re.fullmatch(r'(?:/|\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})/)[A-Za-z0-9_./-]+', development)
                or '..' in Path(development).parts):
            raise ValueError('Absolute or runtime-rooted development directory required')
        if '--target' in options:
            module(self.root / 'incus/.local/share/labctl/kafka-infra.py').make_target(options['--target'])

    def environment(self, values):
        text = private_text(Path(values.get('LABCTL_MONOREPO_ENV_SOURCE_PATH', '')))
        section = values.get('LABCTL_MONOREPO_ENV_SECTION', '')
        allowed = values.get('LABCTL_MONOREPO_ENV_ALLOWED', '').split()
        skipped = values.get('LABCTL_MONOREPO_ENV_SKIPPED', '').split()
        derived = values.get('LABCTL_MONOREPO_ENV_HOST_IP_VARS', '').split() + values.get('LABCTL_MONOREPO_ENV_INSTANCE_ID_VAR', '').split()
        names = allowed + skipped + derived
        if not section or not allowed or any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', n) for n in names):
            raise ValueError('Invalid private environment declarations')
        refs = {}
        for pair in values.get('LABCTL_MONOREPO_ENV_PASS_REFERENCES', '').split():
            name, separator, reference = pair.partition('=')
            if not separator or name not in allowed or name in skipped + derived or name in refs:
                raise ValueError('Invalid reference declaration')
            self.reference(reference)
            refs[name] = reference
        active, pending, found = False, False, False
        seen = set()
        for line in text.splitlines():
            if line == '###############################################################################':
                if active:
                    if pending:
                        pending = False
                    else:
                        break
                continue
            if line == '# ' + section:
                active, pending, found = True, True, True
                continue
            if not active or not line or line.startswith('#'):
                continue
            match = re.fullmatch(r'export\s+([A-Za-z_][A-Za-z0-9_]*)=(.*)', line)
            if not match:
                raise ValueError('Invalid private environment entry')
            name, value = match.groups()
            if name in refs or name in skipped + derived:
                continue
            if name not in allowed or name in seen or any(t in value for t in ['$(', '`', ';', '|', '&']):
                raise ValueError('Unapproved private environment entry')
            seen.add(name)
        if not found:
            raise ValueError('Missing private section')
        for pair in values.get('LABCTL_MONOREPO_ENV_FIXED', '').split():
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.:/-]*', pair):
                raise ValueError('Invalid fixed environment entry')

    def work(self):
        path = self.home / '.private_work.env'
        text = private_text(path) if path.exists() or path.is_symlink() else ''
        values = {}
        for line in text.splitlines():
            match = re.fullmatch(r'(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)', line)
            if match:
                name, value = match.groups()
                if value[:1] in {'"', "'"}:
                    if len(value) < 2 or value[-1] != value[0]:
                        raise ValueError('Invalid enclosing quotes')
                    value = value[1:-1]
                values[name] = value
        def setting(name):
            return self.env.get(name) or values.get(name, '')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', setting('MONOREPO_NAME')):
            raise ValueError('Invalid private monorepo name')
        for name in ['MONOREPO_DB_DIR', 'MONOREPO_PLATFORM_DIR', 'MONOREPO_APP_DIR']:
            value = setting(name)
            if (not value or not re.fullmatch(r'[A-Za-z0-9_./-]+', value)
                    or Path(value).is_absolute() or '..' in Path(value).parts):
                raise ValueError('Invalid private pane directory')
        module(self.root / 'herdr-spreader/.config/herdr-spreader/validate-monitor.py').validate(setting('MONOREPO_MONITOR_COMMAND'))

    def loggo(self, values):
        reference = values.get('LABCTL_LOGGO_PASS_REFERENCE', '')
        if reference:
            self.reference(reference)
        elif values.get('LABCTL_LOGGO_TEMPLATE_PATH'):
            private_text(Path(values['LABCTL_LOGGO_TEMPLATE_PATH']))

    def check(self, scope):
        if scope not in self.scopes:
            raise ValueError('Unknown action scope')
        ids = self.scopes[scope]
        if not ids:
            return []
        rows = []
        values = None
        with contextlib.suppress(OSError, ValueError, UnicodeError, subprocess.SubprocessError):
            values = self.config()
        for name in ids:
            ok = False
            try:
                if name == 'labctl-config':
                    ok = values is not None
                elif name == 'sandbox-work':
                    self.work()
                    ok = True
                elif values is not None:
                    {'db-readiness': self.db, 'kafka-infra': self.kafka,
                     'monorepo-env': self.environment, 'loggo': self.loggo}[name](values)
                    ok = True
            except (OSError, ValueError, UnicodeError, TypeError, KeyError, argparse.ArgumentTypeError, subprocess.SubprocessError):
                pass
            rows.append({'tool': 'private:' + name, 'ok': ok, 'detail': DETAILS[name]})
        return rows
