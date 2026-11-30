#!/usr/bin/env python3
"""Enforce an explicit allowlist of public Stow config leaves, never native state."""
import json
import os
import tempfile
from pathlib import Path


class Configs:
    def __init__(self, root, home, env):
        self.root = Path(root).resolve()
        self.home = Path(home).resolve()
        self.env = env
        try:
            data = json.loads((self.root / 'scripts/action-configs.json').read_text())
        except (OSError, ValueError) as error:
            raise ValueError('Missing or invalid action config manifest') from error
        if not isinstance(data, dict) or data.get('schema') != 1 or not isinstance(data.get('tools'), dict):
            raise ValueError('Invalid action config manifest')
        self.tools = data['tools']
        for entry in self.tools.values():
            if (not isinstance(entry, dict) or not isinstance(entry.get('files'), list)
                    or not isinstance(entry.get('native'), list)
                    or not all(isinstance(p, str) for p in entry['files'] + entry['native'])):
                raise ValueError('Invalid public/native config declaration')
            for source in entry['files']:
                self.paths(source)

    def paths(self, name):
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or len(relative.parts) < 3:
            raise ValueError('Unsafe Stow source path')
        parts = relative.parts[1:]
        if parts[0] == '.config':
            base = Path(self.env.get('XDG_CONFIG_HOME') or self.home / '.config')
            parts = parts[1:]
        else:
            base = self.home
        if not base.is_absolute():
            raise ValueError('Configuration base must be absolute')
        return self.root / relative, base.joinpath(*parts), base

    def entries(self, tools):
        for tool in sorted(tools):
            if tool not in self.tools:
                raise ValueError('Tool lacks public/native config declaration: ' + tool)
            for name in self.tools[tool]['files']:
                yield tool, self.paths(name)

    def validate(self, source, live, base):
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(self.root):
            raise RuntimeError('Declared public Stow config source is unavailable')
        # Parent links are allowed only when they already fold this Stow package.
        # Never detach a foreign .pi/.claude/.config directory containing native data.
        current = live.parent
        expected = source.parent
        while current != base:
            if current.is_symlink() and current.resolve() != expected.resolve():
                raise RuntimeError('Foreign config parent requires explicit migration')
            if current.exists() and (not current.is_dir() or current.stat().st_uid != os.getuid()):
                raise RuntimeError('Unsafe public config parent')
            current, expected = current.parent, expected.parent
        if base.exists() and (not base.is_dir() or base.stat().st_uid != os.getuid()):
            raise RuntimeError('Unsafe configuration base')
        if (live.exists() and not live.is_symlink()
                and (not live.is_file() or live.stat().st_uid != os.getuid())):
            raise RuntimeError('Unsafe public config leaf')

    def check(self, tools):
        rows = []
        grouped = {}
        for tool, paths in self.entries(tools):
            grouped.setdefault(tool, []).append(paths)
        for tool, entries in grouped.items():
            ok = True
            for source, live, base in entries:
                try:
                    self.validate(source, live, base)
                    ok = ok and live.exists() and live.resolve() == source.resolve()
                except (OSError, RuntimeError):
                    ok = False
            rows.append({'tool': 'config:' + tool, 'ok': ok,
                         'detail': 'declared public Stow config links; native state excluded'})
        return rows

    def ensure(self, tools):
        entries = [paths for _, paths in self.entries(tools)]
        # Validate every source/parent before changing any selected config.
        for source, live, base in entries:
            self.validate(source, live, base)
        for source, live, base in entries:
            if live.exists() and live.resolve() == source.resolve():
                continue
            live.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            self.validate(source, live, base)
            fd, name = tempfile.mkstemp(prefix='.stow-config-', dir=live.parent)
            os.close(fd)
            temporary = Path(name)
            try:
                temporary.unlink()
                temporary.symlink_to(os.path.relpath(source, live.parent))
                # Replace a conflicting leaf, without following it or adopting contents.
                os.replace(temporary, live)
            finally:
                if temporary.is_symlink() or temporary.exists():
                    temporary.unlink()
        if any(not row['ok'] for row in self.check(tools)):
            raise RuntimeError('Public Stow config verification failed')
