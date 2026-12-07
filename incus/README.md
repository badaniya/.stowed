# Incus development sandbox operator guide

This package provides `labctl`, a host-side controller for disposable,
ticket-scoped development sandboxes. It separates each sandbox's nested Docker
state while preserving the existing Git worktree layout. It is an operational
isolation boundary, not a safe boundary for hostile code.

All configuration values in this repository are placeholders. Keep topology,
workspace locations, image choices, service identifiers, ports, and secrets in
the owner-only active configuration; never add them to this package.

## Install and configure

Stow the package, then create the private active configuration from the
example. The active configuration path follows the standard XDG configuration
location (or the corresponding home-directory fallback).

```bash
stow -d "$HOME/.stowed" incus
install -D -m u=rw,go= incus/.config/labctl/config.example.env \
  "${XDG_CONFIG_HOME:-$HOME/.config}/labctl/config.env"
```

Replace every placeholder in the copied file before use. Store credentials only
through the approved secret mechanism; do not copy them from shell aliases,
private files, or home-directory state. Keep the active file owner-readable and
owner-writable only.

The local prerequisites are:

- `bash`, `incus`, `jq`, `flock`, `docker`, `ip`, `sysctl`, `df`, `python3`, and `pass`; these
  are the commands checked by `labctl preflight`.
- LXD and Multipass are optional coexistence inventories, not prerequisites.
  LXD is queried only when an existing daemon socket is present. If that socket
  is inaccessible, inventory may use existing noninteractive administrator access;
  no legacy daemon is installed, initialized, or reconfigured.
- `nc` for the `verify` TCP reachability checks.
- GNU Stow for package installation.
- An account that can query and manage only the intended Incus daemon. Grant
  membership in the locally designated Incus administration group (commonly
  `incus-admin`) rather than using broad elevation, then confirm `incus info`
  succeeds as that account.

## Synced private golden images

For a configured `LABCTL_INSTANCE_IMAGE=local:golden:<version>`, sandbox creation
checks the owner-only `~/.private-sandbox-images/manifest.json`. Each image record
must contain `alias`, `archive`, `fingerprint`, `sha256`, `bytes`, `architecture`
(`x86_64`) and `type` (`container`), under `schema_version: 1` and an `images` array.
The unified `.tar.gz` archive must have matching SHA256 and Incus fingerprint.
Keep directories `0700` and manifest/archive files `0600`; sync this private
directory outside public Git. Symlinks and archive path escapes are rejected.

All labctl creation paths share this check. If the alias is already installed,
its fingerprint must match the manifest. Otherwise the archive size and checksum
are verified before importing it into the configured project. Per-alias locking
prevents parallel creations from racing the import. A mismatched installed alias,
missing/corrupt asset or unavailable daemon fails creation before `incus init`;
there is no implicit Ubuntu fallback or alias replacement. Explicit non-golden
image selections remain explicit. Dry runs never import or create lock files.
Running containers are never recreated or changed by this image check.

## Runtime compatibility and credential gate

Use a maintained Incus release with the nested-runc AppArmor fix. The maintained
6.0 LTS packages (6.0.7 tested) support current runc without disabling confinement.
See [upstream issue 2623](https://github.com/lxc/incus/issues/2623).
Do not downgrade security-patched runc or use privileged/unconfined containers
as a workaround.

WSL mirrored networking may reserve Windows-owned DHCP ports. A Linux-side
socket inventory alone cannot rule out a Windows UDP 67 conflict. Review WSL
port settings and schedule a WSL restart rather than stopping existing Windows
network services.

Git credentials now use the host's plain pass store and a sandbox-local
in-memory broker. The host selects only the configured work/enterprise account
from owner-only account references, transfers the token through Incus stdin,
and installs a user-restricted Unix socket. Tokens are not written to temporary
files, Git configuration, command arguments, or persistent Incus configuration.
The sandbox user and host administrators can access the credential. This remains
an operational isolation boundary, not a hostile-code boundary.

Stack operations refresh the broker before execution. Credential unset removes
its memory state; container restart loses that state until the next host sync.
Guest Git receives tokens only for the configured HTTPS host. Command-scoped Git
settings override host-only helper references in mounted worktree metadata.

Loggo templates and monorepo environments use the same memory-only delivery.
Environment rendering completes and validates in host memory before the live
broker input is replaced. Guest login hooks load literal exports from IPC;
there is no generated `sandbox.env`. Templates are inherited through sealed
anonymous `memfd` descriptors, not copied into a guest credential file. Existing
controller-generated plaintext copies and matching legacy Incus keys are removed
only after the replacement broker input is ready.

Optional `LABCTL_LOGGO_PASS_REFERENCE` selects a template from pass instead of an
owner-only host file. `LABCTL_MONOREPO_ENV_PASS_REFERENCES` maps allowlisted variable
names to pass references; mapped names override their old profile values without
copying those values. Skipped/host-derived variables cannot be overridden this way.

For a file-based Loggo consumer, run as the sandbox user:

```bash
labctl-with-inputs loggo stream --template '{template}'
```

The wrapper preserves stdin and passes the anonymous descriptor to the child.
The template is read-only; edit the authoritative host/pass source instead.
Environment values exist in the consuming process environment. The sandbox user
and administrators can inspect them. Unset prevents future retrieval but cannot
revoke values or descriptors already held by running processes.

Private application-stack startup, health and external-device reachability remain
separate acceptance gates; transport proofs do not establish those workloads.

## Host prerequisites and proof

Before any setup, inventory the host's existing container, virtualization,
bridge, storage, and route resources. `labctl preflight` is read-only and must
succeed without conflicts. Do not migrate, stop, reconfigure, or delete
pre-existing resources.

An operator must complete these manual prerequisites outside `labctl`:

- Add a static route from the device or lab network to the configured sandbox
  subnet through the approved host gateway.
- Allow only the approved device-facing TCP contract through the host firewall;
  keep management endpoints and unrelated services private.
- Confirm forwarding and the chosen network do not overlap an existing route or
  bridge.

Before creating a real ticket sandbox, prove nested Docker in a disposable,
unprivileged test instance using the selected image and storage/network drivers.
If it needs host compatibility changes, review and apply them explicitly at the
host profile level. Do not solve a failed proof by enabling privileged Docker,
host networking, a host Docker socket, or broad device passthrough.

## Docker registry and private stack bootstrap

The generic cloud-init installs and readies Docker only. Set
`LABCTL_INTERNAL_INSECURE_REGISTRIES` to a comma-separated list of internal
`host:port` registry endpoints and `LABCTL_DOCKER_DNS_SERVERS` to a
comma-separated list of Docker DNS server IPv4 addresses. The controller rejects
invalid or duplicate entries, renders both Docker `dns` and
`insecure-registries` arrays, and restarts Docker. Keep endpoint and DNS values
solely in the owner-only active configuration: they are not represented in the
example or documentation, and cloud-init payloads are passed to Incus on
standard input rather than logged.

For a direct-Docker private stack setup, set the private stack-up command with
an explicit `IMAGE_IMPORT=false` prefix, for example:

```bash
LABCTL_STACK_UP_COMMAND='IMAGE_IMPORT=false ./private-stack-setup.sh'
```

Use a command appropriate to the mounted workspace; do not add ticket, project,
or repository identifiers to this documentation. `labctl` transfers the hook to
the guest on standard input rather than placing its contents on an `incus exec`
command line, so private hook text is not included in controller command logs.
Store credentials through the approved credential mechanism, not in stack hook
values.

Stack hook selection is workspace-aware. Harness and single-repository
workspaces retain `LABCTL_STACK_UP_COMMAND`, `LABCTL_STACK_DOWN_COMMAND`, and
`LABCTL_STACK_HEALTH_COMMAND` unchanged. A detected monorepo (at the ticket root
or under the `MONOREPO_NAME` subdirectory named in `~/.private_work.env`) instead uses the existing monorepo stages
for startup, in this order: shared preparation, database setup, tagging build,
tagging start, infrastructure, application build, and services. Each stage has
its own working directory, and a failed stage prevents later stages from running.
Startup still uses one guest hook invocation and honors the
`LABCTL_MONO_STAGE_*_COMMAND` overrides used by `labctl stage`.

### Database bootstrap integrity

Herdr installs the managed `labctl-db-bootstrap` helper before bootstrap.
`labctl start` and the monorepo `db` stage also ensure the helper is installed,
so existing sandboxes receive it without recreation. Both entry points use the
same receipt-managed installer as Herdr, preserving independently edited guest
files and refusing to run the stack if installation fails. Dry runs do not install.
The monorepo `db` stage always runs its configured hook through that helper, without
editing the application checkout or Dockerfiles. The guard forces Bash recipes
and propagates `errexit`/`pipefail` through Make and the legacy database runner.
Docker migration failures and direct `psql` view/index errors therefore stop the
stage instead of being hidden by later successful commands.

For Liquibase images, a private runtime directory holds a byte-identical copy of
the image's public decryption helper, mounted read-only and readable by the image's
non-root user. Original image permissions and tags are unchanged; no `chmod 777`
is used. Migration shells receive fail-fast options and a defined empty
`JAVA_HOME`, allowing the Liquibase launcher to discover Java safely under
`nounset`. Credential values are not copied into these runtime helper files.

Exit zero is not sufficient for readiness. Deployment-specific container, DB,
role, required table/view names and migration prefixes must be supplied through
private configuration; the public helper has no deployment-specific defaults.
Missing relations, wrong object kinds, missing migration families or missing
role privileges fails the DB stage before Spreader can publish `db.ready`.

Set `LABCTL_MONO_DB_GUARD_CONFIG` in the private host labctl config to an absolute
path to an owner-only (`0600`) JSON file. For example, using **synthetic names**:

```json
{
  "container": "sample-db",
  "database": "sample_db",
  "role": "app_user",
  "relations": {"sample_item": "table", "sample_item_view": "view"},
  "migration_prefixes": ["schema", "labels"]
}
```

Only these identifier fields are accepted; credential fields are rejected.
The existing private environment renderer validates this file and transports
`LABCTL_DB_READINESS_JSON` through the in-memory guest broker. No private schema
file is installed in the guest or committed. Broker synchronization disables
shell tracing, and readiness errors withhold raw provider output.

The following is read-only when run in the broker-backed guest environment:

```sh
python3 /usr/local/bin/labctl-db-bootstrap check
```

Without a valid private specification, the guard fails **before** invoking the
bootstrap command. Do not copy real deployment JSON into this repository.

**Do not run the full bootstrap hook to repair an existing partial DB.** The
upstream `setup-config-db` runner recreates its database container. Back up the
existing database and roles first, then perform explicitly scoped migrations,
view creation with `ON_ERROR_STOP`, and the original permission-grant step.
A passing schema check is not a substitute for application regression tests.

### Sandbox service HOST_IP

Sandbox stack hooks use the configured Incus `eth0` IPv4 address—the same address
shown in the Herdr Monitor label—as `HOST_IP`. Assignments run inside the guest
**after** login profiles, with a matching `HOST_IP=<ip>` assignment appended to
`MAKEFLAGS`. This preserves existing Make options while overriding legacy
Makefile `HOST_IP := ...` interface detection, including addresses outside `10.*`
and `134.*`. Service `ApplicationName` log identities therefore include the
sandbox IP rather than an empty suffix or the controller's address.

Attach passes the registered sandbox IP explicitly to `labctl-pane-shell`.
Startup-created pane shells resolve their guest `eth0` global IPv4 address at
launch; ambiguous or missing addresses fail instead of guessing. Bash and Zsh
pane rc files restore `HOST_IP` and its Make override **after** user rc files.
The host attachment helper's environment reset cannot discard this guest-side
binding. Host credentials and secret values are not copied into history.

Existing services and attached shells are not restarted or rewritten by a host
update. The corrected environment applies on the next startup or idle-pane
attachment; already-running services need an explicitly approved service restart
to change their log identities. Physical log filenames are unchanged.

### Private dependency preflight at action start

The shared action bootstrap validates private prerequisites alongside binaries,
using `scripts/action-private.json` to declare requirements per scope. Creation
and review sandbox actions require the active owner-only labctl config, valid
DB readiness JSON, monorepo environment source/section and encrypted references,
a managed Kafka infrastructure hook, private pane settings, and configured Loggo
inputs. Attach, delete and sandbox-menu actions only require the labctl config;
unrelated scopes do not acquire sandbox dependencies.

Check without launching or repairing anything:

```sh
python3 ~/.stowed/scripts/action-tools.py --scope sandbox-create --check
```

Missing inputs report requirement names and fixed remediation, never private
values or hook strings. For example:

```text
MISSING private:db-readiness — set LABCTL_MONO_DB_GUARD_CONFIG to an owner-only valid readiness JSON file
MISSING private:kafka-infra — use labctl-kafka-infra with --development and runtime --host-ip
```

Private failures block public config repairs, installers and action execution.
Fix the active private config explicitly; preflight never copies configuration
from another machine, changes permissions, decrypts credentials or runs hooks.
`config.env` may be the existing symlink to an owner-only private file. Labctl
configuration uses literal `KEY=value` entries without shell expansion; inherited
labctl exports do not override that file. Runtime guards still apply if inputs
change after preflight.

Wire `LABCTL_MONO_STAGE_APP_INFRA_COMMAND` to one invocation of the managed
helper, for example (synthetic directory name):

```ini
LABCTL_MONO_STAGE_APP_INFRA_COMMAND=python3 /usr/local/bin/labctl-kafka-infra --development "$HOME/workspace/sample/scripts/development" --host-ip "$HOST_IP"
```

Optional `--target` must be one plain Make target. Shell chains and legacy direct
Make/Compose hooks are rejected rather than guessed. Local encrypted-reference
availability is not proof of credential usability, and host preflight does not
prove guest helper installation or service health.

### Sandbox Kafka listener overrides

Herdr sandbox bootstrap installs `/usr/local/bin/labctl-kafka-infra` alongside
`labctl-pane-shell`. A private infrastructure hook can run it from its development
directory instead of invoking `make start-infra` directly:

```sh
python3 /usr/local/bin/labctl-kafka-infra \
  --development <development-directory> --host-ip <sandbox-ip>
```

Pass the current sandbox IPv4 address from the rendered private environment,
not the controller's address. The same helper works for local and SSH-hosted
sandboxes. Existing guests need the public helpers installed before adopting
this hook; the shared `install-pane-shell.py --project <project> --instance
<instance>` installer handles both and preserves independently installed files.

The helper always runs Make through `labctl-with-inputs`, including direct/manual
recovery, so private emulator resource settings are retained instead of falling
back to image defaults.

The helper leaves application worktrees unchanged. It creates private runtime
Compose/Make files, overrides Make's legacy `HOST_IP` detection, advertises Kafka's
internal listener as `kafka:9093`, and uses that listener for topic initialization.
It waits for broker health and propagates topic-init failure to the infrastructure
stage. It preserves the `kafka` Compose project and named volumes; it never runs
`compose down -v`. Normal infrastructure targets can still recreate the emulator
and its external broker. PostgreSQL/Redis behavior is unchanged.

Use `--prepare-only` to generate overrides without starting containers. The
`--target start-kafka` option allows targeted broker recovery without rerunning
the database or application stages. Other project-specific targets can be passed
as `--target <make-target>` from private configuration; do not hardcode internal
product or service names in this public helper. Only one plain target name is
accepted (no Make options, assignments, paths or shell expressions). Generated files
remain under the guest user's private runtime state for diagnosis; no private
configuration or credentials should be committed.

Monorepo shutdown stops the application stack and then tagging using monorepo
paths. Its default health hook checks Docker daemon availability only, not
application readiness. Optional private `LABCTL_MONO_STACK_UP_COMMAND`,
`LABCTL_MONO_STACK_DOWN_COMMAND`, and `LABCTL_MONO_STACK_HEALTH_COMMAND` values
replace the corresponding monorepo defaults; they run relative to the detected
monorepo directory. A full startup override takes precedence over stage overrides.
Start, bootstrap, stop, restart, snapshot restore, and sandbox deletion share
this hook selection through `labctl`; pause/resume never run stack hooks.

Use `labctl bootstrap <ticket>` as the idempotent entry point for reproducible
sandbox startup. It validates the ticket and workspace, creates or reuses the
named sandbox, starts it only when it is stopped, waits for guest and Docker
readiness, and then runs the workspace-selected stack-up hook exactly once.
`create` deliberately does not run the hook; `bootstrap` owns the ordered
create/reuse → ready → private-stack-up flow. Repeating bootstrap for a running
sandbox does not issue a duplicate start, but intentionally performs one fresh
stack-up hook invocation after readiness.

K3s installation, service configuration, readiness checks, and registry mirror
configuration are intentionally outside the generic bootstrap. K3s remains a
deferred, opt-in workload scope that needs a separately reviewed design.

## Command reference

Run `labctl help` for the installed interface. Use `<ticket>` and `<repo>` as
placeholders below; never put private identifiers in committed documentation.

| Command | Purpose and safety boundary |
| --- | --- |
| `labctl preflight` | Read-only dependency, access, forwarding, conflict, and route validation. |
| `labctl setup-host --yes` | Creates or reconciles only controller-owned Incus resources; `--yes` is required. |
| `labctl create <ticket> [--repo <repo>] [--ensure-worktree]` | Creates or reuses the sandbox for an existing workspace without running the private stack-up hook. |
| `labctl bootstrap <ticket> [--repo <repo>] [--ensure-worktree]` | Idempotent startup entry point: validates or creates/reuses the sandbox, starts it when needed, waits for readiness, then runs the private stack-up hook once. |
| `labctl start <ticket>` | Starts only the named sandbox and its private runtime. |
| `labctl stop <ticket>` | Stops only the named sandbox; source worktrees remain intact. |
| `labctl pause <ticket>` | Freezes the named sandbox's processes, retaining memory and runtime state; no stack hooks run. |
| `labctl resume <ticket>` | Unfreezes the named sandbox without rerunning stack hooks. |
| `labctl status <ticket>` | Reports controller state, workspace validity, and instance state. |
| `labctl verify <ticket>` | Checks isolation, private Docker, stack health, and configured TCP reachability. |
| `labctl destroy <ticket> --yes` | Removes the named sandbox and private runtime state, not source worktrees. |
| `labctl cleanup-worktree <ticket> --yes` | Separately delegates source-worktree removal after explicit confirmation. |
| `labctl credential sync <ticket>` | Reads the configured work/enterprise token from pass and refreshes the sandbox memory broker without displaying it. |
| `labctl credential unset <ticket>` | Removes the configured broker's in-memory credential and any matching legacy Incus credential key. |

Use `--dry-run` before every state-changing action, including host setup,
creation, destruction, and worktree cleanup. The global form places it before
the command, for example `labctl --dry-run setup-host --yes` and
`labctl --dry-run create <ticket>`. `--yes` is deliberately required for
host setup, destruction, and separate worktree cleanup; inspect the target
before confirming it.

## Workspace and Git safety

`labctl` recognizes both a single-repository ticket workspace and a harness
workspace containing multiple repositories and generated context. In either
case it mounts the ticket root together with the shared bare Git metadata so
linked-worktree `.git` indirection remains valid.

Continue using the existing worktree creation and removal scripts. The
controller does not replace, move, rename, clone, or restructure worktrees.
It preserves shared bare repositories, existing absolute Git metadata paths,
and root-level harness context. Do not run broad automatic worktree pruning
against the shared metadata. If Git needs an ownership exception for an
idmapped mount, scope it to the required mounted worktree inside that sandbox;
never disable ownership checks globally.

## State, recovery, and lifecycle

The controller registry is stored under the XDG state location. It records the
sandbox identity, persistent address reservation, workspace type, mount roots,
and lifecycle status. Back up that registry before destructive maintenance.

If a lifecycle action is interrupted, first preserve the registry copy and
inspect `labctl status <ticket>` plus the Incus instance. Reconcile only the
named sandbox: retain or restore its recorded address reservation, verify the
workspace mounts, then use `start`, `stop`, or `destroy` deliberately. Do not
reconstruct state by deleting shared Git metadata or by running broad cleanup.
Escalate conflicting state or missing worktrees for operator review.

`pause` freezes sandbox processes, including nested Docker workloads, and records
`paused` in the registry. It retains allocated memory; it is not a shutdown or a
snapshot. Host-side processes can still modify mounted worktrees, and external
connections or leases can time out. `resume` unfreezes the sandbox and records
`running` without rerunning stack-up hooks. Resume a paused sandbox before using
stack-oriented operations such as stop, restart, or snapshot restore, whose
hooks need executing guest processes.

Herdr's **Agent Sandbox: Control** menu offers **Restart and Attach** immediately
after Restart. It stops and starts each selected sandbox, then invokes the existing
Attach helper to reconnect its Build panes. If stopping fails, that target is not
started or attached; if starting fails, it is not attached. Attach failures are
reported without preventing other selected targets from being attempted. Existing
busy-pane and coding-agent safeguards remain in force. Plain Restart and the
standalone **Agent Sandbox: Attach** action keep the same lifecycle semantics.

Attach now checks for guest Zsh, Starship on the guest PATH, and the managed
Zsh/profile/prompt payload before any pane layout or input changes. Older guests
must have this public shell setup provisioned first; an Incus connection no longer
counts as success when the required setup is missing. This check is read-only:
it does not install packages, restart applications, or interrupt busy panes.
The low-level pane helper retains its Bash fallback for explicit debugging.

Pause and Resume follow Restart and Attach, before snapshot operations. These
lifecycle controls support single, multiple, or all registered targets, with the
existing Enter confirmation and an additional warning for `all`.

`stop` preserves the sandbox, its IP reservation, and its private runtime for
later `start`. `destroy --yes` removes the sandbox and its private runtime,
then atomically marks its registry record destroyed and clears its IP so the
address can be reused. Failed deletion and dry runs preserve the reservation.
Legacy destroyed records with an IP are also excluded from allocation checks;
no manual registry cleanup is needed to recover that capacity. Recreating a
destroyed ticket obtains a fresh reservation rather than reusing its historical
address. Source worktrees and shared Git metadata are preserved.
`cleanup-worktree --yes` is a separate action because removing a source
worktree is not an incidental effect of sandbox destruction.

## Capacity and rollout gate

Treat five concurrent sandboxes as the initial maximum. Before enabling a
larger fleet or changing resource limits, measure one complete sandbox stack:
CPU, memory, process count, disk use, and host headroom under representative
load. Record the measurement and obtain an operator decision before scaling.

Kubernetes workload classes, CI agent registration, GitOps control planes,
application-configuration repository access, and DNS naming are explicitly
deferred. They are not part of this package's initial rollout.

## Private Git credential delivery

Set `LABCTL_GIT_HOST` to the Git HTTPS host. `LABCTL_GIT_CREDENTIAL_NAME` is
optional and defaults to `git-module-token`. Do not place a credential value or
username in active configuration. `labctl credential sync <ticket>` uses the
configured pass reference and transfers the credential to a user-restricted
in-memory broker over Incus stdin. It never prints the returned credential or
writes it to a temporary file, Git config, or persistent Incus key. Use
`labctl credential unset <ticket>` to clear future broker retrieval.

Stack hooks refresh the broker before execution. Per-sandbox delivery locking
serializes public helper installation, broker updates and guest configuration
when multiple stages start concurrently. Command-scoped Git settings use the
broker only for its configured HTTPS host; already-running consumers retain any
values they previously retrieved until those processes exit.
