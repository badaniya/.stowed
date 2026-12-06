# Machine-bound automatic pass unlock

This opt-in mode replaces a second interactive GPG-password step with trust in the machine and authenticated OS account. It does not remove GPG key passphrases or export private keys.

## Security boundary

- A root-owned helper stores the unlock payload only as a `systemd-creds` encrypted credential under `/var/lib/dotfiles-secrets-auto-unlock/`.
- TPM-capable hosts require `host+tpm2`; other hosts use a root-owned host key. There is no silent TPM-to-host fallback.
- Without TPM or underlying disk encryption, a complete disk/VM snapshot can expose both the host key and encrypted credential. Root compromise permits automatic unlock by design.
- The narrowly authorized helper presets only the enrolled user's encryption-key grips. It never prints the unlock passphrase. Enrollment passes it through memory and stdin pipes, never argv, environment, or plaintext files.
- On classic sudo, the restricted rule disables input/output logging for this helper. Ubuntu 26.04's sudo-rs ignores those `NOLOG_*` tags, so setup omits them there; do not assume this provides an equivalent logging exemption. OS-level privileged tracing remains outside this protection.
- A PAM **optional session** hook unlocks after login; it does not authenticate users or deny login if unlock fails. Shell profiles install only the interactive `pass` alias; they never run unlock operations. Hosts without PAM sessions rely on the on-demand wrappers.
- GitHub, Jira and Docker launchers refill the cache on demand. Interactive `pass` is routed through `pass-unlocked` by a shell alias.
- GPG has no documented forever-TTL setting. Enrollment sets both TTLs to 2,147,483,647 seconds, exceeding a practical agent lifetime; on-demand refill also covers agent restarts.

## Install and enroll

Install the `secrets` package's entrypoints, then run:

```bash
~/.local/bin/setup-pass-auto-unlock --fingerprint YOUR_PRIMARY_FINGERPRINT
~/.local/bin/enroll-pass-auto-unlock --fingerprint YOUR_PRIMARY_FINGERPRINT
```

Installation requires administrative permission. Enrollment must run in an interactive terminal. Enter the existing GPG passphrase privately once. It validates decryption of the shared Jira ciphertext without printing the token, seals the unlock payload, clears the prior cache and verifies automatic refill.

Enrollment requires the shared `jira/work/token` ciphertext and Python 3. It does not synchronize GPG private keys or host-bound unlock credentials.

## Shell startup and SSH

With `UsePAM yes` and the session hook included by the SSH PAM configuration, SSH key and password logins can both populate the per-user GPG-agent cache without a desktop session. Reattaching to a persistent terminal session does not itself guarantee a new PAM session; on-demand wrappers cover cache loss after an agent restart. Each host requires its own enrollment. Setup migrates the old marked shell block to an alias-only block and makes an encrypted backup before changing the private profile.

## Ubuntu upgrades

Setup installs `/usr/share/pam-configs/00-dotfiles-secrets-auto-unlock` and runs `pam-auth-update --package`. The optional hook belongs inside the generated `common-session` block, after `pam_systemd`; it is excluded from `common-session-noninteractive`. This avoids relying on a hand-appended PAM line. Setup removes only the legacy hook outside the generated block, backs up that file before migration, and preserves unrelated administrator edits.

After an OS upgrade, rerun **setup** with the existing public fingerprint, then verify the hook and sudo policy. This refreshes the root-owned helper and detects the active sudo implementation; it does not require re-enrollment or a passphrase. Do not use `pam-auth-update --force` to overwrite administrator changes. If package regeneration refuses local changes, inspect the diff instead.

This handles PAM regeneration and the known sudo implementation change, not every future OS change. TPM policy, systemd credential formats, GnuPG paths, or PAM behavior can still change and require verification. The upgrade-time failures observed on this host occurred in transient `login` sessions; the transcript does not establish their precise cause. SSH unlock subsequently succeeded with the shell wrapper disabled.

## Verify

```bash
sudo -n /usr/local/libexec/dotfiles-secrets-auto-unlock --status
~/.local/bin/pass-auto-unlock
```

Test agent-cache loss or reboot only during an approved maintenance window. Do not kill another person's agent processes to test this.

Credential commands fail closed if an enrolled machine credential cannot be decrypted. Firmware/TPM policy changes, machine-key loss or encryption-key rotation may require deliberate re-enrollment. Signing/certification key grips are not preset.

## Rollback

Disable the profile with `sudo pam-auth-update --remove 00-dotfiles-secrets-auto-unlock` before removing `/usr/share/pam-configs/00-dotfiles-secrets-auto-unlock`. Verify that the generated PAM hook is gone; remove any legacy hand-appended hook separately. Remove the enrolled user's root credential through an administrator, that user's restricted sudo rule, and the marked shell-profile block, and restore the backed-up GPG agent configuration. Existing encrypted recovery bundles and original key protection remain necessary.
