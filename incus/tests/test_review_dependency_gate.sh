#!/usr/bin/env bash
set -euo pipefail
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "$repo_root/incus/.local/lib/labctl/network.sh"
temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
export TRACE="$temporary/trace"
LABCTL_STACK_UP_COMMAND='unused'
# shellcheck disable=SC2016 # Expanded by the simulated guest, not this shell.
LABCTL_MONO_STAGE_SHARED_COMMAND='printf "custom\n" >> "$TRACE"'
LABCTL_MONO_STACK_UP_COMMAND=$LABCTL_MONO_STAGE_SHARED_COMMAND
labctl_workspace_ticket_root() { printf '%s\n' "$temporary"; }
labctl_workspace_mono_dir() { printf '.\n'; }
labctl_stack_is_mono() { return 0; }
labctl_incus_ensure_db_bootstrap() { :; }
labctl_stack_run() {
  local hook=${3:-$2}
  printf '%s\n' "$hook" > "$temporary/command"
  # Replace only the installed guest helper call, retaining real shell gating.
  local command=${hook//\/usr\/bin\/python3 \/usr\/local\/bin\/labctl-review-dependencies ensure/guest_gate}
  bash -euo pipefail -c "$command"
}
labctl_incus_ensure_review_dependencies() { printf 'delivered\n' >> "$TRACE"; }
guest_gate() { printf 'checked\n' >> "$TRACE"; return "${FAIL_GATE:-0}"; }
export -f guest_gate
labctl_stack_stage ticket shared
[[ $(<"$TRACE") == $'delivered\nchecked\ncustom' ]] || { printf 'FAIL: shared stage bypassed gate\n'; exit 1; }
: > "$TRACE"
export FAIL_GATE=1
if labctl_stack_stage ticket shared; then printf 'FAIL: failed gate accepted\n'; exit 1; fi
[[ $(<"$TRACE") == $'delivered\nchecked' ]]
: > "$TRACE"
unset FAIL_GATE
labctl_stack_up ticket
[[ $(<"$TRACE") == $'delivered\nchecked\ncustom' ]] || { printf 'FAIL: full-stack override bypassed gate\n'; exit 1; }
# Reload the actual delivery function and prove dry runs never run Python.
source "$repo_root/incus/.local/lib/labctl/network.sh"
LABCTL_DRY_RUN=true
python3() { printf 'FAIL: dry-run installer invoked\n' >&2; return 99; }
labctl_incus_ensure_review_dependencies ticket
printf 'PASS: mandatory guest gate, overrides, failure propagation, dry run\n'
