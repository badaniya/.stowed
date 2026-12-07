#!/usr/bin/env python3
"""Local scoped dependency checks and user-level setup; never source private profiles."""
import argparse
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]


def load_module(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace('-', '_'), path)
    if spec is None or spec.loader is None:
        raise ValueError('Missing bootstrap module')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ActionTooling:
    def __init__(self, home=None, env=None, root=ROOT):
        self.root = Path(root)
        self.home = Path(home or Path.home())
        try:
            self.manifest = json.loads((self.root / 'scripts/action-tools.json').read_text())
        except (OSError, ValueError) as error:
            raise ValueError('Missing or invalid action manifest') from error
        if not isinstance(self.manifest, dict) or self.manifest.get('schema') != 1:
            raise ValueError('Unsupported action manifest')
        scopes = self.manifest.get('scopes')
        if not isinstance(scopes, dict):
            raise ValueError('Missing action scopes')
        for name, scope in scopes.items():
            if not isinstance(name, str) or not re.fullmatch('[a-z][a-z-]*', name) or not isinstance(scope, dict):
                raise ValueError('Invalid action scope')
            if not isinstance(scope.get('readonly'), bool):
                raise ValueError('Invalid read-only scope flag')
            for key in ['tools', 'state']:
                if not isinstance(scope.get(key), list) or not all(isinstance(v, str) for v in scope[key]):
                    raise ValueError('Invalid scope requirements')
        self.tooling = load_module(self.root / 'scripts/review-tools.py').Tooling(self.home, env, self.root)
        self.tooling.execute = self.execute
        self.configs = load_module(self.root / 'scripts/action-configs.py').Configs(
            self.root, self.home, self.tooling.env)
        self.private = load_module(self.root / 'scripts/action-private.py').PrivateRequirements(
            self.root, self.home, self.tooling.env)

    def execute(self, command, env=None, cwd=None):
        allowed = {'HOME', 'PATH', 'USER', 'LOGNAME', 'SHELL', 'TERM', 'LANG', 'LC_ALL', 'TMPDIR',
                   'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'MISE_DATA_DIR', 'MISE_CACHE_DIR',
                   'MISE_CONFIG_DIR', 'MISE_AUTO_INSTALL', 'CARGO_HOME', 'RUSTUP_HOME', 'GH_PROMPT_DISABLED',
                   'GH_NO_UPDATE_NOTIFIER', 'GH_NO_EXTENSION_UPDATE_NOTIFIER', 'PASSWORD_STORE_DIR',
                   'GPG_TTY', 'SSH_AUTH_SOCK', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy',
                   'https_proxy', 'no_proxy', 'PI_LAUNCHER', 'PI_MANAGED_INSTALL_ROOT', 'PI_INSTALLER_URL',
                   'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_TERMINAL_PROMPT',
                   'CARGO_NET_GIT_FETCH_WITH_CLI', 'MISE_CONFIG_FILE'}
        provider_env = {k: v for k, v in (env or self.tooling.env).items() if k in allowed}
        # Isolate the installer process group; cancellation must not leave builds running.
        process = subprocess.Popen(command, env=provider_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True, cwd=cwd)
        try:
            process.communicate()
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=3)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise
        if process.returncode:
            raise RuntimeError('Declared installer failed; provider output was not exposed')

    def scope(self, name):
        if name not in self.manifest['scopes']:
            raise ValueError('Unknown action scope')
        return self.manifest['scopes'][name]

    def requirements(self, scope):
        tools = set(self.scope(scope)['tools'])
        if 'review-tools' in tools:
            tools.remove('review-tools')
            tools.update(self.tooling.manifest['prerequisites'])
            tools.update(self.tooling.manifest['wrappers'])
            tools.update(['pi', 'tuicr', 'gh-dash'])
        if 'pi' in tools:
            tools.update(['node', 'npm', 'bash', 'curl', 'git'])
        if 'claude' in tools:
            binary = self.tooling.executable('claude')
            runnable = bool(binary) and self.tooling.probe([binary, '--version'])[0]
            if not runnable:
                tools.update(['node', 'npm'])
        if 'git-filter' in self.scope(scope)['state']:
            tools.update(['git', 'jq'])
        return tools

    def check(self, scope):
        tools = self.requirements(scope)
        managed = tools & (set(self.tooling.manifest['prerequisites']) | set(self.tooling.manifest['wrappers']) | {'pi', 'tuicr', 'gh-dash'})
        rows = list(self.tooling.check(selected=managed))
        arguments = {'herdr': ['--version'], 'herdr-spreader': ['--help'], 'ssh': ['-V'], 'kubectl': ['version', '--client'],
                     'ip': ['-V'], 'dialog': ['--version'], 'jira': ['version'], 'claude': ['--version'],
                     'k9s': ['version'], 'lazydocker': ['--version'], 'docker': ['--version']}
        for name in sorted(tools - managed):
            if name == 'private-shell':
                available = any((self.home / p).is_file() for p in
                                ['.private_bash_functions', '.private_bash_functions.sh',
                                 '.private_zsh_functions', '.private_zsh_functions.zsh'])
                rows.append({'tool': name, 'ok': available, 'detail': 'private shell declarations must already exist'})
                continue
            binary = self.tooling.executable(name)
            args = arguments.get(name)
            ok = bool(binary)
            if binary and args:
                ok = self.tooling.probe([binary, *args])[0]
            rows.append({'tool': name, 'ok': ok, 'detail': 'local executable prerequisite'})
        if 'jira-work' in tools:
            binary = self.tooling.executable('jira-work')
            ready = bool(binary) and self.tooling.probe([binary, '--check'])[0]
            rows.append({'tool': 'jira-work-profile', 'ok': ready,
                         'detail': 'owner-only scoped Jira profile and encrypted reference; availability only, no login'})
        if self.scope(scope)['state']:
            state = load_module(self.root / 'scripts/bootstrap-local-state.py')
            for component in self.scope(scope)['state']:
                rows.append({'tool': component, 'ok': state.check_state(component, self.root, self.home), 'detail': 'local bootstrap state'})
        rows.extend(self.configs.check(tools))
        rows.extend(self.private.check(scope))
        return rows

    def require_private(self, rows):
        failures = [row for row in rows if row['tool'].startswith('private:') and not row['ok']]
        if failures:
            details = '; '.join(row['tool'] + ': ' + row['detail'] for row in failures)
            raise RuntimeError('Private prerequisites invalid; no action was launched. ' + details)

    @contextlib.contextmanager
    def setup_lock(self):
        directory = self.home / '.local/state/dotfiles/action-tools'
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o022:
            raise RuntimeError('Unsafe setup state directory')
        flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
        fd = os.open(directory / 'setup.lock', flags, 0o600)
        try:
            if os.fstat(fd).st_uid != os.getuid() or os.fstat(fd).st_mode & 0o077:
                raise RuntimeError('Unsafe setup lock')
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.1)
            yield
        finally:
            os.close(fd)

    def mise_versions(self):
        try:
            data = tomllib.loads((self.root / 'mise/.config/mise/config.toml').read_text())['tools']
        except (OSError, ValueError, KeyError) as error:
            raise ValueError('Missing or invalid tool declarations') from error
        return {k: v.get('version') if isinstance(v, dict) else v for k, v in data.items()}

    def install_tuxedo(self):
        entry = self.manifest['cargo']['tuxedo']
        if entry['repository'] != 'https://github.com/webstonehq/tuxedo' or not re.fullmatch('[0-9a-f]{40}', entry['revision']):
            raise RuntimeError('Tuxedo requires its declared public source and immutable revision')
        cargo = self.tooling.executable('cargo')
        if not cargo:
            raise RuntimeError('Install the declared Rust toolchain before Tuxedo')
        cache = self.home / '.local/share/dotfiles/bootstrap/tuxedo'
        cache.mkdir(parents=True, mode=0o700, exist_ok=True)
        if cache.is_symlink() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o022:
            raise RuntimeError('Unsafe public build cache')
        env = dict(self.tooling.env)
        for key in ['PASSWORD_STORE_DIR', 'GPG_TTY', 'SSH_AUTH_SOCK']:
            env.pop(key, None)
        env.update(CARGO_HOME=str(cache / 'cargo'), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', CARGO_NET_GIT_FETCH_WITH_CLI='true',
                   MISE_CONFIG_FILE=str(self.root / 'mise/.config/mise/config.toml'))
        print('Installing Tuxedo from the declared public commit', flush=True)
        self.execute([cargo, 'install', '--git', entry['repository'], '--rev', entry['revision'],
                      '--locked', '--root', str(self.home / '.local')], env=env, cwd=cache)

    def finish_claude_install(self, mise, key, version):
        # Some npm backends intentionally skip hooks, leaving the native-binary stub.
        hook = self.manifest['npm_hooks']['claude']
        if key != 'npm:@anthropic-ai/claude-code' or str(version) != hook['version']:
            raise RuntimeError('Claude native hook requires its declared version')
        ok, location = self.tooling.probe([mise, 'where', key + '@' + str(version)])
        if not ok:
            raise RuntimeError('Declared Claude package directory unavailable')
        package = Path(location.strip()) / 'node_modules/@anthropic-ai/claude-code'
        script = package / 'install.cjs'
        try:
            metadata = json.loads((package / 'package.json').read_text())
            script_hash = hashlib.sha256(script.read_bytes()).hexdigest()
        except (OSError, ValueError) as error:
            raise RuntimeError('Claude native installer files missing or invalid') from error
        if (not isinstance(metadata, dict) or metadata.get('name') != '@anthropic-ai/claude-code'
                or metadata.get('version') != str(version)
                or script_hash != hook['sha256']):
            raise RuntimeError('Claude native installer identity/hash mismatch')
        node = self.tooling.executable('node')
        if not node:
            raise RuntimeError('Node required to finish the declared Claude install')
        env = dict(self.tooling.env)
        env.pop('NODE_OPTIONS', None)
        self.execute([node, str(script)], env=env, cwd=package)

    def install_missing(self, scope, rows):
        missing = {row['tool'] for row in rows if not row['ok']}
        states = set(self.scope(scope)['state'])
        wrappers = self.manifest['wrappers']
        versions = self.mise_versions()
        mise_tools = {name: self.manifest['mise'][name] for name in missing
                      if name in self.manifest['mise'] and self.manifest['mise'][name] in versions}
        supported = set(mise_tools) | set(wrappers) | states | {'pi', 'tuicr', 'gh-dash', 'tuxedo'}
        unsupported = missing - supported
        if unsupported:
            raise RuntimeError('Install/fix OS or private prerequisites with explicit consent: ' + ', '.join(sorted(unsupported)))
        for name in sorted(missing & set(wrappers)):
            destination = self.home / '.local/bin' / name
            source = self.root / wrappers[name]
            if destination.exists() or destination.is_symlink():
                if name == 'herdr-spreader' and destination.resolve() == source.resolve():
                    continue
                raise RuntimeError('Independently managed or unusable wrapper: ' + name)
            try:
                if not source.is_file() or not os.access(source, os.X_OK):
                    raise RuntimeError('Declared public wrapper unavailable: ' + name)
                destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                destination.symlink_to(source)
            except OSError as error:
                raise RuntimeError('Could not create public wrapper safely: ' + name) from error
        if 'herdr-spreader' in missing:
            declarations = (self.root / 'herdr/.config/herdr/plugins.txt').read_text().splitlines()
            matches = [line.split() for line in declarations if line.startswith('github yuk1ty/herdr-spreader ')]
            if len(matches) != 1 or len(matches[0]) != 3:
                raise RuntimeError('No unique trusted Spreader plugin declaration')
            _, repository, reference = matches[0]
            if not re.fullmatch('[0-9a-f]{40}', reference):
                raise RuntimeError('Spreader requires the declared immutable commit pin')
            herdr = self.tooling.executable('herdr')
            if not herdr:
                raise RuntimeError('Herdr must be installed explicitly first')
            config = Path(self.tooling.env.get('XDG_CONFIG_HOME') or self.home / '.config')
            registry = config / 'herdr/plugins.json'
            if registry.exists():
                try:
                    entries = json.loads(registry.read_text())
                except (OSError, ValueError) as error:
                    raise RuntimeError('Plugin registry needs explicit repair') from error
                if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
                    raise RuntimeError('Plugin registry shape needs explicit repair')
                if any(e.get('plugin_id') == 'herdr-spreader' and not e.get('enabled') for e in entries):
                    raise RuntimeError('Spreader was disabled; enabling it requires explicit consent')
            print('Setting up declared Spreader plugin', flush=True)
            self.execute([herdr, 'plugin', 'install', '--yes', '--ref', reference, repository])
        if mise_tools:
            mise = self.tooling.executable('mise')
            if not mise:
                raise RuntimeError('Install mise explicitly before managed tools')
            for name, key in sorted(mise_tools.items()):
                print('Setting up declared tool: ' + name, flush=True)
                self.tooling.execute([mise, 'install', key + '@' + str(versions[key])])
                if name == 'claude':
                    self.finish_claude_install(mise, key, versions[key])
            self.tooling.execute([mise, 'reshim'])
        if 'tuxedo' in missing:
            self.install_tuxedo()
        special = missing & {'pi', 'tuicr', 'gh-dash'}
        if special:
            # The closure includes installer prerequisites; never use unrelated review tools.
            prerequisites = self.requirements(scope) & set(self.tooling.manifest['prerequisites'])
            self.tooling.install(selected=special | prerequisites)
        if missing & states:
            state = load_module(self.root / 'scripts/bootstrap-local-state.py')
            for component in sorted(missing & states):
                state.ensure_state(component, self.root, self.home)

    def ensure(self, scope):
        rows = self.check(scope)
        # Reject private drift before setup state, public repair or installers.
        self.require_private(rows)
        if self.scope(scope)['readonly']:
            if any(not row['ok'] for row in rows):
                missing = ', '.join(row['tool'] for row in rows if not row['ok'])
                raise RuntimeError('Read-only prerequisites missing; repair explicitly without probing: ' + missing)
            return
        if all(row['ok'] for row in rows):
            self.require_private(self.private.check(scope))
            return
        print('Preparing action scope: ' + scope, flush=True)
        with self.setup_lock():
            # Public configs are authoritative independently of binary health.
            # Repair before installers (including legacy Tuicr checks), then again
            # afterward in case a vendor installer generated an independent config.
            self.configs.ensure(self.requirements(scope))
            checked = self.check(scope)
            self.require_private(checked)
            rows = [row for row in checked if not row['tool'].startswith(('config:', 'private:'))]
            if any(not row['ok'] for row in rows):
                self.install_missing(scope, rows)
            self.configs.ensure(self.requirements(scope))
            remaining = [row['tool'] for row in self.check(scope) if not row['ok']]
            if remaining:
                raise RuntimeError('Setup incomplete or PATH conflict: ' + ', '.join(remaining))

    def run(self, scope, command):
        if not command:
            raise ValueError('Missing action command')
        self.ensure(scope)
        self.require_private(self.private.check(scope))
        # No shell: preserve literal arguments and the action's process/exit status.
        os.execvpe(command[0], command, self.tooling.env)  # noqa: S606


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--setup', action='store_true')
    modes.add_argument('--run', action='store_true')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        tooling = ActionTooling()
        if args.run:
            command = args.command[1:] if args.command[:1] == ['--'] else args.command
            tooling.run(args.scope, command)
        elif args.setup:
            tooling.ensure(args.scope)
        else:
            rows = tooling.check(args.scope)
            for row in rows:
                detail = ' — ' + row['detail'] if not row['ok'] and row['tool'].startswith('private:') else ''
                print(('OK ' if row['ok'] else 'MISSING ') + row['tool'] + detail)
            return int(any(not row['ok'] for row in rows))
        return 0
    except KeyboardInterrupt:
        return 130
    except RuntimeError as error:
        # Our providers use fixed safe diagnostics, never subprocess error bodies.
        print('action-bootstrap: ' + str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError):
        # Provider/config exceptions can carry private data. Emit only safe diagnoses.
        print('Action bootstrap failed; dependencies/state require explicit repair. No action was launched.', file=sys.stderr)
        return 1


def cancel(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, cancel)
    sys.exit(main())
