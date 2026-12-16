# Portable deployment and private profiles

## Ownership

- Stow owns shared preferences, scripts and plugin declarations.
- Herdr owns installed plugins and runtime state; never link commands to installation-ID paths.
- `herdr-spreader/.local/bin/herdr-spreader` resolves Herdr's registered plugin binary on each invocation.
- Herdr Plus uses `~/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions`. The standalone fallback is one directory symlink to this canonical directory.
- Existing `~/.private_*` files stay outside Git. The private-links compatibility layer exposes selected files to applications without copying their contents into tracked configuration.

## New Linux host

Install prerequisites with your distribution package manager: GNU Stow, Git, Python 3, jq and ripgrep. Install Herdr using its official installer; make it available in PATH. Install the Rust/Go toolchains required by declared plugin builds (see the repository's mise configuration). Do not grant automatic sudo access to dotfiles scripts.

```sh
git clone https://github.com/badaniya/.stowed "$HOME/.stowed"
# Deploy shell/editor packages after reviewing Stow's conflict preview.
bash "$HOME/.stowed/scripts/setup-host.sh"
bash "$HOME/.stowed/scripts/bootstrap.sh"
bash "$HOME/.stowed/scripts/setup-host.sh" --check --profile public
```

Setup refuses conflicts instead of adopting/deleting files. The old generated standalone action mirror is renamed to a backup only after every entry is verified to resolve to the canonical action. The obsolete broken Spreader link is repaired only when its old target matches the known previous layout.

`setup-host.sh` deploys the three Herdr packages, not every editor/tool in the repository. Other packages remain opt-in. This is not a distribution-wide package installer.

## Private/work profile

Provision your existing private directories by encrypted transfer or from a separate encrypted private bundle before enabling work actions. Preserve their filenames; scripts never fetch credentials or choose an encryption identity for you. Use directory mode 0700 and secret file mode 0600. Never put SSH private keys or API tokens in the public checkout, command arguments, shell history or logs.

```sh
bash "$HOME/.stowed/scripts/private-links.sh"
DOTFILES_PROFILE=work bash "$HOME/.stowed/scripts/bootstrap.sh" --check
bash "$HOME/.stowed/scripts/setup-host.sh" --check --profile work
```

Public allows absent work data. Work requires the private launcher/action directories and private work environment; it validates permissions without displaying values. Missing dependencies and broken links fail checks. Credentials must be provisioned separately; a public Git clone cannot restore them.

Native per-file overlays remain preferred for Herdr actions and layouts. For applications that support native includes or merged configuration, use those contracts and document precedence. For other structured settings, generate an effective file outside the repository from public defaults and private overrides; use an atomic write, mode 0600, recursive object merge and explicit array replacement. Never concatenate JSON/YAML text or export effective secret-bearing files back to Git. A generic cross-application merge/encryption system is not installed by these scripts.

`.git/info/exclude` is convenience, not a security boundary: force-add bypasses it. Run a secret scanner before publishing changes and review staged filenames/diffs. Prefer an encrypted private repository or age-encrypted archive backed up separately. Do not assume ignored files are excluded from tar, rsync, or backups.

## Review workspace host tools

`scripts/review-tools.json` declares the host dependencies for review workspaces.
Ordinary monorepo creation uses the separate `sandbox-create` scope, including
Claude and scoped Jira. The quick action sets up missing declared user-level
tools; direct launches check the same scope before Jira calls or workspace
creation. Repair with `python3 ~/.stowed/scripts/action-tools.py --scope sandbox-create --setup`.
An existing runnable native Claude does not require Node; its npm installer does.
The pinned npm setup hook is hash-verified before finishing native-binary setup
on backends that skip package hooks. Installation never supplies Claude login,
automatically accepts first-run onboarding, or changes permission mode.
Workspace-creation dependencies use minimum-version or runnable/capability checks,
not exact installer-version matches. `scripts/review-tools.json` centralizes
`minimum_versions`: Node >= 22.19.0, Tuicr >= 0.30.0 and gh-dash >= 4.26.3.
The shared action checker applies declared floors to other dependencies too;
tools without an established floor retain their existing capability checks.
Stable newer versions are accepted (including build metadata); prereleases and
unparseable version output are rejected where a floor is declared.
Installer targets remain separate: Tuicr 0.31.0 and gh-dash 4.26.3. A supported
selected binary is never downgraded to match these targets. gh-dash registration
may be pinned or unpinned; a supported binary with broken registration requires
explicit registration repair rather than binary replacement. Pi launcher metadata
consistency and installer source/hash checks remain integrity requirements, not
compatibility pins. Checks never decrypt credentials or log in.
Review dashboards derive their effective config from the shared
`gh-dash/.config/gh-dash/config.yml`, replacing only the branch PR section.
That file uses JSON syntax (valid YAML) so the existing jq dependency can preserve
Mocha colors, defaults and keybindings without a second parser. Generated review
configs are atomically written with mode 0600; independent host configs are not
overwritten. Reopen an existing dashboard to load an upgraded binary/config.
Pi reuses its managed `install/current-version` and launcher: its existing
installer selects the initial release and locks dependencies; this is not a
second repository-wide Pi version pin. Bootstrap enables this toolset automatically
when `~/.private_work.env` exists (without sourcing it). Set `DOTFILES_PROFILE=work`
to require it explicitly, or `DOTFILES_PROFILE=public` to opt out.

```sh
# Install/repair only the review tools, then verify them.
python3 "$HOME/.stowed/scripts/review-tools.py" --install
# Read-only checks; no installation, network or credential lookup.
python3 "$HOME/.stowed/scripts/review-tools.py" --check
# Full work bootstrap also installs and checks the review toolset.
DOTFILES_PROFILE=work bash "$HOME/.stowed/scripts/bootstrap.sh"
DOTFILES_PROFILE=work bash "$HOME/.stowed/scripts/bootstrap.sh" --check
```

Checks run version probes, verify the Node minimum (22.19.0), require the managed
Pi launcher's version to match its version file, and verify both gh-dash's local
registration and binary version. Missing OS/toolchain prerequisites are reported;
these scripts do not acquire sudo or install the entire optional mise catalog.
Tuicr uses mise. Its check also requires the live config to resolve to
`tuicr/.config/tuicr/config.toml`, which declares the bundled Catppuccin Mocha
scheme and shared review preferences. Setup dry-runs GNU Stow before linking
that package; a missing link is repaired without reinstalling a healthy binary.
Independent config files or links are preserved and require explicit migration;
setup never uses `stow --adopt`. Custom `XDG_CONFIG_HOME` locations are respected.
No theme download or runtime copy of the config is needed.

Gh-dash installation uses the existing pass-scoped gh-work
wrapper, not native-token fallback. An existing official gh-dash installation is
backed up under `~/.local/state/dotfiles/review-tools` before replacement.

Review creation checks these host dependencies before creating worktrees, panes
or a sandbox. The worker skips the parent check. Check mode does not test provider
login or Kubernetes access. Build-pane guest tools remain the golden image and
labctl's responsibility; no image is rebuilt by host-tool provisioning.

## Cancelling an in-progress sandbox for deletion

All three **Delete MONOREPO-REVIEW**, **Delete MONOREPO-WORKTREE** and
**Delete MULTI-REPO-WORKTREE** actions use the same explicit cancellation policy:
normal deletion refuses an active bootstrap; `--force` cancels only the verified
target bootstrap before normal deletion. For example, enter
`REVIEW-PR-10789 --force`, `ABC-123 --force`, or `MULTI-10 --force` in the matching
action. `--force --keep-worktrees` retains local files and branches. MULTI-REPO
deletion never implicitly adds `--force`; existing force-removal of worktrees is
separate from permission to cancel an active build.

Without `--keep-worktrees`, uncommitted worktree files are removed. Review deletion
preserves local/remote PR branches; ordinary mono/multirepo deletion retains its
existing local ticket-branch cleanup. These options do not change remote branches.

Creation and deletion share a per-ticket lock, inherited by the detached worker.
Force cancellation requires Linux pidfd support and verifies the current user's
bootstrap script, exact ticket identity, detached session and inherited lock file
before signalling. For ordinary workers started before locking was introduced,
explicit force also accepts the exact state-log inode on both stdout and stderr
as ownership evidence; unverified workers still block deletion. It tries TERM,
then KILL if needed, and must hold the original lock before deleting anything.
Unknown lock holders, foreign worktrees and workers that cannot be stopped remain
errors. The lock file is never removed to bypass an active build.

## Build-pane reconnect history

Creation and Attach share a pane-session command generator. Each host pane gets
an immediately flushed, owner-only history under
`~/.local/state/herdr-spreader/<TICKET>.pane-history/<pane>.zsh_history`.
Up Arrow recalls the exact `exec_agent_sandbox` command with an explicit Incus
project and guest working directory. Returning from an attachment keeps the
original host shell/history context; creation retries do not erase these files.

Guest histories are separate under
`~/.local/state/labctl/pane-history/<ticket>/<pane>/history` (or `bash-history`
for legacy Bash/debug sessions). The latest seeded command is recalled first:

| Pane | Seeds, oldest to newest |
| --- | --- |
| Monitor | Configured all-service tail/Loggo command with the RAM-template wrapper |
| LazyDocker | `lazydocker` |
| Database | `make setup-config-db` |
| Platform | `make build-tagging`, `make start-tagging` |
| App | `make start-infra`, `make build-services`, `make start-services` |

Monitor/LazyDocker retain their startup behavior and return to a guest shell
when exited. Build/setup/start seeds are **not** automatically executed.
Existing history is preserved. Token assignments and template contents must not
be written to history. A small validated public helper is installed at guest
setup/attach time; this does not rebuild the golden image. Busy panes are not
interrupted to apply new history settings—activation occurs on safe reattach.

## Scoped quick-action setup

All configured quick actions enter `action-bootstrap.sh` before the existing error
runner launches their command. `scripts/action-tools.json` gives each action an
explicit scope; the public configurations and optional private overlays share the
same contract. Missing declared user-level tools are installed and checked again
before persistent workspaces, panes or sandboxes are created. Concurrent setup is
serialized per user; cancellation does not queue a later action launch.

Binary readiness alone is insufficient. `scripts/action-configs.json` explicitly
lists public configuration leaves for each tool, including Pi settings/themes,
Tuicr, gh-dash, Neovim, Tuxedo and shared Herdr/Spreader resources. Setup restores
these leaves to their Stow-package sources even when the binary already works;
conflicting regular files or leaf links are **replaced, not adopted or merged**.
This authoritative policy can discard independent preferences at declared public
paths. It does not create automatic backups. Checks report `config:<tool>` drift
without writing; read-only actions never repair configuration.

Only declared leaves are managed, with custom XDG paths and folded Stow links
supported. Foreign parent links, directory-at-file conflicts and unavailable
sources fail closed; whole directories are never replaced. Native installations,
authentication, trust, sessions, package caches, private profiles and unlisted
files remain untouched. Credential-bearing Claude `settings.json` remains native;
its public base template, hooks and keybindings are managed separately. Tools
with no action-managed public config have an explicit native/system exemption.

```sh
# Local, read-only dependency/state check (no installs, credentials or network probes).
python3 "$HOME/.stowed/scripts/action-tools.py" --scope review --check
# Explicit scoped user-level setup, not the full host bootstrap.
python3 "$HOME/.stowed/scripts/action-tools.py" --scope review --setup
```

Cleanup uses a minimal scope, not review GUIs. Exposure and sandbox menus use
read-only checks; selecting detection/status never installs DHCP tools or probes
leases. OS/private prerequisites and disabled or independently managed components
require explicit repair/consent, never silent sudo. Services, host networking,
private keys and the shared image are not provisioned by the action gate.

Scope checks distinguish local tools from commands executed on remote hosts or in
guests. Private shell declarations are checked for presence only, not sourced or
authenticated. Readiness does not prove SSH/Kubernetes/provider authentication or
live device compatibility. Tools without a trusted install declaration are
reported as prerequisites rather than installed from guessed sources.

The Git filter can be created when absent; a custom filter is preserved and
requires consent. Missing Claude settings are generated from the declared base
with mode 0600, but existing settings and secret-bearing environment entries are
not read or replaced by scoped setup. Taking the base wholesale remains an
explicit `scripts/claude-settings.sh apply` operation.

## Runtime migration (offline only)

The current folded Stow link remains valid. To move Herdr's sessions, plugin builds, caches and registry out of the checkout, quit Herdr yourself first. This will interrupt its sessions: plan downtime and save important work.

```sh
python3 "$HOME/.stowed/scripts/migrate-herdr-runtime.py"          # preview
python3 "$HOME/.stowed/scripts/migrate-herdr-runtime.py" --apply  # offline migration
bash "$HOME/.stowed/scripts/setup-host.sh" --check --profile work
```

Migration refuses a reachable Herdr server (and uncertain socket errors), copies state, retains the original top-level link as a backup, rewrites registry checkout prefixes to their new runtime location, preserves private symlinks and links only tracked shared configuration. Original runtime files stay in the checkout for recovery; remove them only after verifying the migrated installation. Do not run the server during migration.

`herdr/.stow-local-ignore` excludes runtime paths from later Stow operations. Do not use `stow --adopt` or whole-directory replacement after migration. Herdr-app runtime separation is not performed by this migration.

## Verification

```sh
python3 -m unittest discover -s tests/herdr -p portability_test.py
python3 -m unittest discover -s tests/herdr -p action_errors_test.py
bash scripts/bootstrap.sh --check
bash scripts/setup-host.sh --check --profile work
```

Checks do not install/update plugins or create private links. Herdr integration status can be reviewed with `herdr integration status`; install only integrations for agents you use. Bootstrap checks plugin pins and will reinstall declared GitHub plugins whose requested pin or enabled state differs. It does not stop or restart Herdr.
