#!/usr/bin/env bash
# agent-sandbox-control — validate registered sandbox targets and open its dialog.
set -euo pipefail

usage() {
	printf 'Usage: agent-sandbox-control.sh <ticket[,ticket...]|all>\n' >&2
}

die() {
	printf 'Error: %s\n' "$*" >&2
	exit 1
}

valid_sandbox_id() {
	[[ $1 =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ||
		$1 =~ ^[A-Z][A-Z0-9]+-[0-9]+-MONO$ ||
		$1 =~ ^REVIEW-[A-Z][A-Z0-9]+-[0-9]+$ ||
		$1 =~ ^REVIEW-([A-Z][A-Z0-9]*-)?PR-[1-9][0-9]*$ ]]
}

resolve_existing_workspace_dir() {
	local recorded=$1 parent base entry candidate='' matches=0
	[[ -n $recorded ]] || return 1
	if [[ -d $recorded ]]; then
		printf '%s\n' "$recorded"
		return 0
	fi
	parent=${recorded%/*}
	base=${recorded##*/}
	[[ -n $parent && -d $parent && -n $base ]] || return 1
	while IFS= read -r -d '' entry; do
		[[ ${entry,,} == "${base,,}" ]] || continue
		matches=$((matches + 1))
		candidate="$parent/$entry"
	done < <(find "$parent" -mindepth 1 -maxdepth 1 -type d -printf '%f\0')
	[[ $matches -eq 1 ]] || return 1
	printf '%s\n' "$candidate"
}

[[ $# -eq 1 ]] || {
	usage
	exit 1
}

target_input=$1

pane_id=${HERDR_PLUS_PANE_ID:-}
[[ $pane_id =~ ^w[A-Za-z0-9]+:p[A-Za-z0-9]+$ ]] || die 'HERDR_PLUS_PANE_ID is missing or invalid'

state_file="${XDG_STATE_HOME:-$HOME/.local/state}/labctl/sandboxes.json"
[[ -f $state_file ]] || die "sandbox registry is unavailable: $state_file"
jq -e '.schema_version == 1 and (.sandboxes | type == "object")' "$state_file" >/dev/null || die 'sandbox registry is invalid'

declare -a tickets=()
declare -A seen=()
if [[ $target_input == all ]]; then
	scope=all
	mapfile -t tickets < <(jq -er '.sandboxes | to_entries[] | select((.key | test("^(review-)?[a-z][a-z0-9]+-[0-9]+$|^[a-z][a-z0-9]+-[0-9]+-mono$|^review-([a-z][a-z0-9]*-)?pr-[1-9][0-9]*$")) and .value.status != "destroyed") | .key | ascii_upcase' "$state_file") || die 'unable to resolve sandbox targets'
else
	scope=explicit
	[[ $target_input != ,* && $target_input != *, && $target_input != *,,* ]] || die 'sandbox target list contains an empty value'
	IFS=',' read -r -a tickets <<<"$target_input"
	((${#tickets[@]} > 0)) || die 'at least one sandbox target is required'
	for ticket in "${tickets[@]}"; do
		valid_sandbox_id "$ticket" || die "invalid sandbox ticket: $ticket"
		[[ ! ${seen[$ticket]+x} ]] || die "duplicate sandbox ticket: $ticket"
		seen[$ticket]=1
		normalized_ticket=${ticket,,}
		if jq -e --arg ticket "$normalized_ticket" '.sandboxes[$ticket] != null and .sandboxes[$ticket].status != "destroyed"' "$state_file" >/dev/null; then
			continue
		fi
		# A single destroyed sandbox whose host workspace still exists is eligible
		# for Sandbox Control so the user can recreate just the sandbox container.
		if ((${#tickets[@]} == 1)); then
			workspace_dir=$(jq -r --arg ticket "$normalized_ticket" \
				'select(.sandboxes[$ticket] != null and .sandboxes[$ticket].status == "destroyed") | .sandboxes[$ticket].mount_roots.workspace // empty' \
				"$state_file")
			if resolve_existing_workspace_dir "$workspace_dir" >/dev/null; then
				continue
			fi
		fi
		die "sandbox is not eligible: $ticket"
	done
fi

((${#tickets[@]} > 0)) || die 'no eligible sandbox targets were found'

plan_dir="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-spreader"
mkdir -p "$plan_dir"
chmod 0700 "$plan_dir"
plan_file=$(mktemp "${plan_dir}/agent-sandbox-control.XXXXXX")
chmod 0600 "$plan_file"
cleanup_plan=true
cleanup() {
	if [[ $cleanup_plan == true ]]; then
		rm -f -- "$plan_file"
	fi
}
trap cleanup EXIT

{
	printf 'scope=%s\n' "$scope"
	printf '%s\n' "${tickets[@]}"
} >"$plan_file"

dialog_script="$HOME/.config/herdr-spreader/agent-sandbox-control-dialog.sh"
dialog_pane_id=''
rollback_dialog_pane() {
	[[ -n $dialog_pane_id ]] || return 0
	herdr pane close -- "$dialog_pane_id" >/dev/null 2>&1 || true
}
split_json=$(herdr pane split "$pane_id" --direction down --focus) || die 'unable to open sandbox control pane'
dialog_pane_id=$(jq -er '.result.pane.pane_id' <<<"$split_json") || die 'Herdr returned an invalid sandbox control pane'
if [[ ! $dialog_pane_id =~ ^w[A-Za-z0-9]+:p[A-Za-z0-9]+$ ]]; then
	rollback_dialog_pane
	die 'Herdr returned an unsafe sandbox control pane ID'
fi
printf -v dialog_command '%q ' env "HERDR_PLUS_VALUE=${HERDR_PLUS_VALUE:-$target_input}" bash "$dialog_script" --plan "$plan_file"
dialog_command=${dialog_command% }
if ! herdr pane run "$dialog_pane_id" "$dialog_command"; then
	rollback_dialog_pane
	die 'unable to start sandbox control dialog'
fi
cleanup_plan=false
