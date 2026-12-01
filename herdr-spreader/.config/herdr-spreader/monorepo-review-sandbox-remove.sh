#!/usr/bin/env bash
# Destroy a monorepo review sandbox and force-remove its worktree.
# The local PR branch (incl. unpushed commits) and the remote branch are retained.
# Usage: monorepo-review-sandbox-remove.sh '<JIRA#|REVIEW-JIRA#|REVIEW-PR-#>[-SUFFIX] [--keep-worktrees] [--force]'
set -euo pipefail

error() { printf 'Error: %s\n' "$*" >&2; exit 1; }
if (($# == 1)); then read -r -a args <<<"$1"; else args=("$@"); fi
((${#args[@]} >= 1 && ${#args[@]} <= 3)) || error 'Usage: monorepo-review-sandbox-remove.sh <JIRA#|REVIEW-PR-#> [--keep-worktrees] [--force]'
ticket=${args[0]#REVIEW-}
# Preserve optional safe suffixes so test sandboxes target their own resources.
[[ $ticket =~ ^[A-Z][A-Z0-9]+-[0-9]+(-[A-Z0-9]+)*$ || $ticket =~ ^PR-[1-9][0-9]*(-[A-Z0-9]+)*$ ]] ||
  error 'invalid review identity; use a Jira key or REVIEW-PR-<number>, optionally followed by -SUFFIX'
keep=false
force=false
for option in "${args[@]:1}"; do
  case $option in
    --keep-worktrees) keep=true ;;
    --force) force=true ;;
    *) error 'Usage: monorepo-review-sandbox-remove.sh <JIRA#|REVIEW-PR-#> [--keep-worktrees] [--force]' ;;
  esac
done
key="REVIEW-$ticket"
root=${WS_ROOT:-"$HOME/workspace/${WS_OWNER:-${USER:?}}"}
root=$(cd "$root" && pwd -P)
project="$root/$key"
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/private-env.sh"
mono_repo=$(monorepo_name)
bare="$root/master/$mono_repo"
state="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-spreader"
labctl="$HOME/.local/bin/labctl"
[[ -x $labctl ]] || error "labctl is unavailable at $labctl; stow the incus package first"
[[ ! -L $project && ! -L $state && ! -L $state/$key.lock ]] || error 'review project/state must not be symlinks'
mkdir -p "$state"
exec 9>"$state/$key.lock"

validate_worktree() {
  registered=false
  if [[ $keep == false && -e $project ]]; then
    [[ -d $bare && -f $project/.git && ! -L $project/.git ]] || error "not a monorepo review worktree: $project"
    gitfile=$(<"$project/.git")
    [[ $gitfile == 'gitdir: '* ]] || error "not a monorepo review worktree: $project"
    gitdir=${gitfile#gitdir: }
    [[ $gitdir == /* ]] || gitdir="$project/$gitdir"
    if [[ -d $gitdir ]]; then
      common=$(git -C "$project" rev-parse --path-format=absolute --git-common-dir)
      [[ $(realpath -- "$common") == "$(realpath -- "$bare")" ]] || error "worktree belongs to another repository: $project"
      registered=true
    else
      # Lost registration: the checkout survives but its admin dir is gone.
      # Only accept it when the gitfile still names this bare repo's worktrees.
      [[ $(realpath -m -- "${gitdir%/*}") == "$(realpath -- "$bare")/worktrees" ]] ||
        error "worktree gitfile points outside $bare: $project"
    fi
  fi
}

if ! flock -n 9; then
  [[ $force == true ]] || error "$key is already preparing/building; retry after bootstrap finishes or use --force to cancel it"
  # Prove the checkout identity before stopping anything, then revalidate under
  # the lock. Never unlink the lock file or delete beneath a live worker.
  validate_worktree
  python3 "$(dirname "${BASH_SOURCE[0]}")/cancel-review-bootstrap.py" \
    --worker-script "$(dirname "${BASH_SOURCE[0]}")/monorepo-worktree-sandbox.sh" \
    --ticket "$key" --lock "$state/$key.lock" || error 'could not safely cancel bootstrap; no deletion attempted'
  flock -w 5 9 || error 'bootstrap lock is still held; no deletion attempted'
fi
validate_worktree
idle_check=(--check-idle)
[[ $force == false ]] || idle_check=(--if-running --allow-log-proof)
python3 "$(dirname "${BASH_SOURCE[0]}")/cancel-review-bootstrap.py" "${idle_check[@]}" \
  --worker-script "$(dirname "${BASH_SOURCE[0]}")/monorepo-worktree-sandbox.sh" \
  --ticket "$key" --lock "$state/$key.lock" || error 'bootstrap is still active; no deletion attempted'
workspace_inventory=$(herdr workspace list)
workspace_ids=$(jq -r --arg key "$key" \
  '.result.workspaces[] | select(.label == $key or (.label | startswith($key + " "))) | .workspace_id' <<<"$workspace_inventory")
# A nonexistent review target must not look like a successful deletion of an
# ordinary workspace. Never fall back from REVIEW-<ticket> to <ticket>.
if [[ ! -e $project && -z $workspace_ids ]]; then
  registry="${XDG_STATE_HOME:-$HOME/.local/state}/labctl/sandboxes.json"
  active_review=false
  if [[ -e $registry || -L $registry ]]; then
    [[ -f $registry ]] || error 'sandbox registry unavailable; no deletion attempted'
    jq -e '.schema_version == 1 and (.sandboxes | type == "object")' "$registry" >/dev/null ||
      error 'sandbox registry invalid; no deletion attempted'
    if jq -e --arg key "${key,,}" '.sandboxes[$key] | type == "object" and .status != "destroyed"' "$registry" >/dev/null; then
      active_review=true
    fi
  fi
  if [[ $active_review != true ]]; then
    level=Error
    status=1
    if [[ -e $root/$ticket ]] ||
      { [[ -f $registry ]] && jq -e --arg key "${ticket,,}" '.sandboxes[$key] | type == "object" and .status != "destroyed"' "$registry" >/dev/null; } ||
      jq -e --arg key "$ticket" 'any(.result.workspaces[]; .label == $key or (.label | startswith($key + " ")))' <<<"$workspace_inventory" >/dev/null; then
      level=Warn
      status=64 # EX_USAGE: the ordinary workspace exists; no deletion attempted.
    fi
    printf '%s: No review sandbox/worktree/workspace found for %s.\n' "$level" "$key" >&2
    printf '%s\n' "For the non-review $ticket workspace, use:" \
      '  Agent Sandbox Workspace: Delete MONOREPO-WORKTREE' 'Nothing was deleted.' >&2
    exit "$status"
  fi
fi
printf -v command '%q %q %q %q' "$labctl" destroy "$key" --yes
printf '→ Destroying review sandbox %s…\n' "$key"
sg incus-admin -c "$command"

if [[ $keep == false ]]; then
  if [[ -d $project ]]; then
    sudo chown -R --no-dereference "$(id -un):$(id -gn)" "$project"
    printf '→ Removing review worktree %s (preserving local branch)…\n' "$project"
    if [[ $registered == true ]]; then
      git -C "$bare" worktree remove --force "$project"
    else
      # No global "worktree prune": other missing checkouts may be unmounted.
      rm -rf --one-file-system -- "$project"
    fi
  fi
  rm -rf --one-file-system -- "$state/$key.stages" "$state/$key.pane-history"
  rm -f -- "$state/$key.log" "$state/$key.log.worker-ready" "$state/$key.log.monitor-pane" "$state/$key.gh-dash.yml"
else
  printf '→ Keeping review worktree, branch and state at %s.\n' "$project"
fi
while IFS= read -r workspace_id; do
  [[ -n $workspace_id ]] || continue
  herdr workspace close "$workspace_id" >/dev/null
done <<<"$workspace_ids"
