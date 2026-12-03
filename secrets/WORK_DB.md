# Private database references and deferred delivery

Keep database metadata and credentials separate:

- Public Git contains `work-db`, its validation/schema logic and installer declarations only.
- `~/.private_work_db/config.json` contains private targets, account/database metadata and opaque pass references. Its directory must be mode 0700 and the file mode 0600.
- Plain `pass` holds passwords in the encrypted private vault. Entry names should be opaque, not internal hostnames or employee identifiers.
- Native agent authentication, host-specific Docker credentials, SSH keys and GPG keys are independent; this database layer does not migrate or synchronize them.

Example private configuration (replace metadata privately, never publish a real profile):

```json
{
  "schema": 1,
  "profiles": {
    "example": {
      "transport": "deferred-cloud",
      "target": "work/ssh/routes/route-example",
      "host": "db.example.invalid",
      "user": "example",
      "database": "example",
      "port": 5432,
      "pass_entry": "work/database/example/password"
    }
  }
}
```

Use `null` for `host` or `port` when the original client relied on libpq defaults.
Do not invent a hostname, address, port, tunnel or namespace to make a profile pass.
Profiles reject embedded password/token fields and live outside the public checkout.

```sh
# Validate private metadata and the encrypted reference without decrypting it.
work-db --profile example --check
```

A private configuration may later be exposed through a read-only application link,
for example `~/.config/work-db/config.json`, with `work-db --config` selecting it.
The link must resolve into the owner-only private directory, not copy data into
Stow-managed public files. Do not replace independent links or existing profiles.

## SSH runtime (explicit activation)

The SSH adapter retrieves an encrypted `pass` route record only at launch.
Private profile `target` fields contain opaque `work/ssh/routes/...` references,
not jump addresses or routing values. Do not create plaintext ssh-targets.json or
persistent environment exports. The adapter does not execute the legacy SSH
helper or inherit its host-key bypass/eval behavior. Example encrypted record
shape (all values here are synthetic; actual records belong in the private vault):

```json
{
  "schema": 1,
  "routes": [
    {
      "host": "gateway.example.invalid",
      "user": "example",
      "port": 22,
      "identity_file": null,
      "known_hosts": "/home/example/.ssh/known_hosts",
      "sudo": true,
      "jump": null
    }
  ]
}
```

An optional `jump` is an object containing `host`, `user`, `port`, and
`identity_file`. Paths reference existing host-specific keys; key material is
never copied. Routes and profile changes remain private. Both hops enforce
strict host-key checking, disable agent forwarding and avoid inherited SSH
configuration/multiplex sessions. Existing host-key trust must be verified;
there is no automatic host-key acceptance. An ordered route list may contain
primary/backup jumps, but must preserve the same target and trust policy.
Failover occurs only for availability failures before DB-password retrieval;
authentication, host-key, or remote preflight failures stop the launch.

Set a selected profile's transport to `ssh` only after its route is reviewed.
`--check` verifies encrypted reference existence without decrypting routes,
retrieving passwords, or connecting. At launch, route metadata is decrypted in
memory and placed into sealed anonymous SSH configuration descriptors. SSH argv
uses opaque aliases. The jump proxy receives its forwarding destination over
encrypted stdin, not arguments/environment. Runtime network destinations remain
observable to the OS/root; this does not promise concealment from privileged
observers. No routing values are baked into public configs or images.

A non-PTY SSH channel first verifies SSH/authentication, authorized
`sudo -n -i` if requested, and remote Python/psql availability. Only then is the
pass entry fetched and sent through encrypted stdin to a one-use UID-restricted
memory broker. A separate PTY channel consumes that broker and executes `psql`.
Secret bytes never enter the PTY stream or command arguments. The temporary
socket directory holds metadata only and is cleaned on consumption, timeout,
control-channel closure or handled termination; no permanent remote service or
password file is installed.

```sh
# Only for a selected, approved profile/route; does not perform writes.
work-db --profile example --smoke
```

Smoke mode uses a read-only transaction and statement timeout. Interactive mode
runs `psql -X -w`, avoiding startup SQL and password prompts. The default remains
deferred until explicitly activated; implementing the adapter does not activate
all profiles or authorize live database tests.

## Direct Kubernetes pod execution (no port-forward)

An SSH profile may optionally contain a private `pod` object with exactly
`namespace`, `pod`, and `container`, for example:

```json
"pod": {"namespace": "example", "pod": "postgresql-0", "container": "postgresql"}
```

Pod profiles require `transport: "ssh"` and null `host`/`port`; the database is
local to that pod, not the console or an unrelated cloud server. Existing
profiles without `pod` retain their original behavior. Keep real pod metadata
in the private profile, never in public examples.

The console needs Python and kubectl authorization. The explicit pod container
needs Bash, PostgreSQL's client, coreutils, and writable tmpfs `/dev/shm`.
No pod image changes, service changes or port-forwarding are performed.
The two exec channels select the explicit pod name/container but do not pin a
cluster context or Kubernetes pod UID across channels. Use a stable, approved
console context and avoid pod replacement during delivery; a changed context or
replacement pod requires revalidation before another connection attempt.

A non-PTY exec channel creates a random owner-only directory and FIFO on tmpfs,
then validates readiness before vault lookup. Credential values travel as
bounded literal fields through encrypted stdin. A separate exec channel reads
the FIFO and runs `psql -X -w` inside the same explicitly selected container.
No credential is shell-evaluated, put in argv, typed through PTY input, or written
to a regular file. Inherited libpq endpoint/service/options settings are cleared.
Smoke mode uses the existing read-only transaction and statement timeout.

Reads have 15-second deadlines; a loaded broker waits at most 60 seconds for
consumption. Normal consumption, control EOF, handled termination and timeout
remove FIFO metadata and stop waiting writers. SIGKILL, container replacement,
or transport loss can prevent immediate trap execution; the pod-local deadline
limits a surviving broker's lifetime. Root and the consuming UID remain trusted.
The pod UID is distinct from the console's sudo UID.

## Deliberately deferred runtime

The default `deferred-cloud` transport returns exit 78 with a clear message. It
never fetches a password or silently falls back to the old credential-bearing SSH
command. Changing a profile to `sandbox` alone does not enable transport: the CLI
still requires a separately implemented and approved adapter.

The pure `environment_blob` helper produces the existing broker's literal
`environment` blob format in memory. A future adapter must retrieve the pass
entry only at application launch, then deliver it through the sandbox's UID-bound
RAM/IPC broker. No credentials may appear in argv, terminal echo, images,
persistent guest files or plaintext temporary exports. Binary installers and
read-only dependency checks must not retrieve or inherit them.

The broker protects against other unprivileged UIDs, not root or the consuming
UID. Values already obtained by an application cannot be revoked by merely
clearing the broker. Keep delivery scoped and lifetime-limited.

Before replacing a legacy launcher: encrypt and verify its backup, verify the
password-store round trip without displaying values, validate the reference
profile, and install the public reference launcher. Preserve unrelated commands,
private settings and host-specific material. Never copy entire private launchers
into public Git, and never test migration by connecting to a live database without
separate approval.
