#!/usr/bin/env bash
# Exercise the Pi runtime bootstrap without touching the real install or network.
set -euo pipefail
umask 077

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BOOTSTRAP="$REPO_ROOT/scripts/pi-bootstrap.sh"

TEST_ROOT=$(mktemp -d)
trap 'rm -rf "$TEST_ROOT"' EXIT

export PI_MANAGED_INSTALL_ROOT="$TEST_ROOT/home/.pi/agent/install"
export PI_LAUNCHER="$TEST_ROOT/home/.pi/agent/bin/pi"
export PI_INSTALLER_URL="file://$TEST_ROOT/fake-installer.sh"
export INSTALLER_LOG="$TEST_ROOT/installer.log"
export FAKE_VERSION=1.9.9

fail() {
	printf 'FAIL: %s\n' "$*" >&2
	exit 1
}

installer_runs() {
	if [ -f "$INSTALLER_LOG" ]; then
		wc -l <"$INSTALLER_LOG" | tr -d ' '
	else
		printf '0\n'
	fi
}

assert_eq() {
	[ "$1" = "$2" ] || fail "$3 (got '$1', want '$2')"
}

# Stand-in for https://pi.dev/install.sh: writes the same release layout and a
# launcher that refuses to run when the release payload is missing.
cat >"$TEST_ROOT/fake-installer.sh" <<'EOF'
#!/bin/sh
printf 'run\n' >>"$INSTALLER_LOG"
if [ "${FAKE_EXPECT_MARKER:-0}" = 1 ]; then
  [ -f "$PI_MANAGED_INSTALL_ROOT/managed-install.json" ] || exit 37
fi
release="$PI_MANAGED_INSTALL_ROOT/releases/$FAKE_VERSION"
mkdir -p "$release/node_modules/.bin" "$(dirname "$PI_LAUNCHER")"
printf '%s\n' "$FAKE_VERSION" >"$PI_MANAGED_INSTALL_ROOT/current-version"
printf '{"kind":"pi-managed-install","schemaVersion":1,"layout":"releases-v1","entrypoint":{"type":"script","path":"%s"}}\n' "$PI_LAUNCHER" >"$PI_MANAGED_INSTALL_ROOT/managed-install.json"
cat >"$release/node_modules/.bin/pi" <<NESTED
#!/bin/sh
printf '%s\n' "$FAKE_VERSION"
NESTED
chmod +x "$release/node_modules/.bin/pi"
cat >"$PI_LAUNCHER" <<NESTED
#!/bin/sh
version=\$(cat "$PI_MANAGED_INSTALL_ROOT/current-version") || exit 1
[ -x "$PI_MANAGED_INSTALL_ROOT/releases/\$version/node_modules/.bin/pi" ] || exit 1
printf '%s\n' "$FAKE_VERSION"
NESTED
chmod +x "$PI_LAUNCHER"
EOF

# Fresh machine: nothing installed yet.
bash "$BOOTSTRAP" >/dev/null
assert_eq "$(installer_runs)" 1 'fresh install should run the installer once'
assert_eq "$("$PI_LAUNCHER" --version)" "$FAKE_VERSION" 'fresh install should produce a runnable launcher'

# Healthy machine: repair must not reinstall.
bash "$BOOTSTRAP" >/dev/null
assert_eq "$(installer_runs)" 1 'healthy runtime should not reinstall'

# Config-only checkout: release manifests exist, node_modules does not.
rm -rf "$PI_MANAGED_INSTALL_ROOT/releases/$FAKE_VERSION/node_modules"
dry_run=$(bash "$BOOTSTRAP" --dry-run)
case "$dry_run" in
*state=partial-release*) ;;
*) fail "partial release was not detected: $dry_run" ;;
esac
if bash "$BOOTSTRAP" --check >/dev/null 2>&1; then
	fail '--check passed on a partial release'
fi
bash "$BOOTSTRAP" >/dev/null
assert_eq "$(installer_runs)" 2 'partial release should be removed and reinstalled'
[ -x "$PI_MANAGED_INSTALL_ROOT/releases/$FAKE_VERSION/node_modules/.bin/pi" ] ||
	fail 'repaired release has no executable'

# Stale current-version pointing at a release that was never installed.
printf '2.0.0\n' >"$PI_MANAGED_INSTALL_ROOT/current-version"
bash "$BOOTSTRAP" >/dev/null
assert_eq "$(installer_runs)" 3 'missing release should trigger an install'

# Corrupt version file must fail loudly instead of being used in a path.
printf '../../evil\n' >"$PI_MANAGED_INSTALL_ROOT/current-version"
if bash "$BOOTSTRAP" >/dev/null 2>&1; then
	fail 'invalid version was accepted'
fi

printf '%s\n' "$FAKE_VERSION" >"$PI_MANAGED_INSTALL_ROOT/current-version"
bash "$BOOTSTRAP" --check >/dev/null || fail '--check failed on a healthy runtime'

# Stowed declared launcher, with generated install metadata missing.
rm -rf "$PI_MANAGED_INSTALL_ROOT"
git -C "$REPO_ROOT" show HEAD:pi/.pi/agent/bin/pi >"$PI_LAUNCHER"
chmod +x "$PI_LAUNCHER"
export FAKE_EXPECT_MARKER=1
umask 002  # The bootstrap must not inherit group-writable install permissions.
chmod 0755 "$PI_LAUNCHER"
if bash "$BOOTSTRAP" --check >/dev/null 2>&1; then fail 'orphan launcher check must fail'; fi
bash "$BOOTSTRAP" --dry-run >/dev/null
[ ! -e "$PI_MANAGED_INSTALL_ROOT/managed-install.json" ] || fail 'read-only checks created a marker'
bash "$BOOTSTRAP" >/dev/null
[ -f "$PI_MANAGED_INSTALL_ROOT/managed-install.json" ] || fail 'declared launcher ownership was not recovered'
assert_eq "$("$PI_LAUNCHER" --version)" "$FAKE_VERSION" 'orphan declared launcher repaired'
assert_eq "$(stat -c '%a' "$PI_MANAGED_INSTALL_ROOT")" 700 'new managed root must be private'
umask 077

# Never claim an independently modified executable as a managed launcher.
rm -rf "$PI_MANAGED_INSTALL_ROOT"
git -C "$REPO_ROOT" show HEAD:pi/.pi/agent/bin/pi >"$PI_LAUNCHER"
printf '\n# independently modified\n' >>"$PI_LAUNCHER"
if bash "$BOOTSTRAP" >/dev/null 2>&1; then fail 'unknown launcher was adopted'; fi
[ ! -e "$PI_MANAGED_INSTALL_ROOT/managed-install.json" ] || fail 'unknown executable received a marker'

# Existing marker symlinks must not redirect installer writes.
rm -rf "$PI_MANAGED_INSTALL_ROOT"
mkdir -p "$PI_MANAGED_INSTALL_ROOT"
git -C "$REPO_ROOT" show HEAD:pi/.pi/agent/bin/pi >"$PI_LAUNCHER"
printf 'preserve borrowed file\n' >"$TEST_ROOT/borrowed-marker"
ln -s "$TEST_ROOT/borrowed-marker" "$PI_MANAGED_INSTALL_ROOT/managed-install.json"
if bash "$BOOTSTRAP" >/dev/null 2>&1; then fail 'symlink marker accepted'; fi
assert_eq "$(<"$TEST_ROOT/borrowed-marker")" 'preserve borrowed file' 'borrowed marker overwritten'

printf 'pi-bootstrap tests passed\n'
