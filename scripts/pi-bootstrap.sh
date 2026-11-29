#!/usr/bin/env bash
# Install or repair the per-machine managed Pi runtime.
#
# The pi.dev installer owns ~/.pi/agent/install and writes a versioned release
# (releases/<version>/node_modules) on each machine. That tree is generated and
# is not tracked in this repo, so a stowed config can arrive without a working
# runtime. The installer also trusts an existing release directory and skips
# installing into it, which leaves such a host broken while reporting success.
#
# Usage:
#   pi-bootstrap.sh [--check | --dry-run]
#
#   (none)     install or repair the runtime
#   --check    change nothing; exit non-zero unless the launcher runs
#   --dry-run  change nothing; report the detected state
set -euo pipefail
# Generated runtime metadata must not become group-writable under a shell's umask.
umask 077

managed_root="${PI_MANAGED_INSTALL_ROOT:-$HOME/.pi/agent/install}"
launcher="${PI_LAUNCHER:-$HOME/.pi/agent/bin/pi}"
installer_url="${PI_INSTALLER_URL:-https://pi.dev/install.sh}"

die() {
  printf 'pi-bootstrap: %s\n' "$*" >&2
  exit 1
}

current_version=""
if [ -f "$managed_root/current-version" ]; then
  IFS= read -r current_version <"$managed_root/current-version" || true
fi
case "$current_version" in
  "" | . | .. | *[!0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._+-]*)
    [ -z "$current_version" ] || die "invalid managed version: $current_version"
    ;;
esac

release_bin=""
if [ -n "$current_version" ]; then
  release_bin="$managed_root/releases/$current_version/node_modules/.bin/pi"
fi

state=ok
if [ -z "$current_version" ] || [ ! -d "$managed_root/releases/$current_version" ]; then
  state=no-release
elif [ ! -x "$release_bin" ]; then
  state=partial-release
fi

case "${1:-}" in
  --check)
    [ "$state" = ok ] || die "managed Pi is not runnable ($state, version=${current_version:-none})"
    "$launcher" --version >/dev/null 2>&1 || die "$launcher is not runnable"
    printf 'pi-bootstrap: ok (%s)\n' "$("$launcher" --version)"
    exit 0
    ;;
  --dry-run)
    printf 'pi-bootstrap: state=%s version=%s release=%s\n' \
      "$state" "${current_version:-none}" "${release_bin:-none}"
    exit 0
    ;;
  "" | --repair) ;;
  *) die "usage: pi-bootstrap.sh [--check|--dry-run]" ;;
esac

# A release directory without node_modules is the signature of a checkout that
# carried the manifests but not the installed runtime. Remove it first, or the
# installer discards its own staged install and exits while still broken.
if [ "$state" = partial-release ]; then
  printf 'pi-bootstrap: removing incomplete release %s\n' "$current_version"
  rm -rf "${managed_root:?}/releases/${current_version:?}"
fi

if "$launcher" --version >/dev/null 2>&1; then
  printf 'pi-bootstrap: already runnable (%s)\n' "$("$launcher" --version)"
  exit 0
fi

# A Stowed declared launcher can precede all generated install metadata. The
# official installer refuses such an orphan as an unknown executable. Recover
# ownership only for the exact committed template, never an arbitrary pi file.
marker="$managed_root/managed-install.json"
[[ ! -L $marker ]] || die 'managed marker must not be a symlink'
if [[ ( -e $launcher || -L $launcher ) && ! -e $marker ]]; then
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  command -v git >/dev/null || die 'Git is required to recognize the declared launcher'
  if ! git -C "$repo_root" show HEAD:pi/.pi/agent/bin/pi 2>/dev/null | cmp -s "$launcher" -; then
    die 'unrecognized orphan launcher; preserve/reconcile it before installation'
  fi
  command -v node >/dev/null || die 'Node.js is required to recover managed launcher metadata'
  node - "$launcher" "$managed_root" <<'NODE'
const fs = require('node:fs');
const path = require('node:path');
const launcher = path.resolve(process.argv[2]);
const root = path.resolve(process.argv[3]);
const uid = process.getuid();
const info = fs.statSync(launcher);
if (!info.isFile() || info.uid !== uid || (info.mode & 0o022)) throw new Error('Unsafe declared launcher');
const agent = path.dirname(fs.realpathSync(launcher));
const expectedRoot = path.join(path.dirname(agent), 'install');
const parent = fs.realpathSync(path.dirname(root));
const parentInfo = fs.statSync(parent);
if (parentInfo.uid !== uid || (parentInfo.mode & 0o022)) throw new Error('Unsafe managed install parent');
const actualRoot = path.join(parent, path.basename(root));
if (expectedRoot !== actualRoot) throw new Error('Launcher and managed root disagree; reconcile Stow layout');
if (fs.existsSync(root)) {
  const existing = fs.lstatSync(root);
  if (!existing.isDirectory() || existing.isSymbolicLink() || existing.uid !== uid || (existing.mode & 0o022)) {
    throw new Error('Unsafe managed install directory');
  }
}
fs.mkdirSync(root, { recursive: true, mode: 0o700 });
fs.writeFileSync(path.join(root, 'managed-install.json'), JSON.stringify({
  kind: 'pi-managed-install', schemaVersion: 1, layout: 'releases-v1',
  entrypoint: { type: 'script', path: launcher },
}) + '\n', { flag: 'wx', mode: 0o600 });
NODE
  printf 'pi-bootstrap: recovered ownership of the declared managed launcher\n'
fi

[ -n "$installer_url" ] || die "installer URL is empty"
printf 'pi-bootstrap: running the managed installer\n'
curl -fsSL "$installer_url" | sh

"$launcher" --version >/dev/null 2>&1 ||
  die "installer finished but $launcher is still not runnable"
printf 'pi-bootstrap: installed %s\n' "$("$launcher" --version)"
