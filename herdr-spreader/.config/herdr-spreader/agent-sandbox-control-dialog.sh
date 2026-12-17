#!/usr/bin/env bash
# agent-sandbox-control-dialog — choose and execute a validated sandbox control plan.
set -uo pipefail

usage() {
	printf 'Usage: agent-sandbox-control-dialog.sh --plan <owner-only-plan-path>\n' >&2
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

[[ $# -eq 2 && $1 == --plan ]] || {
	usage
	exit 1
}

plan_file=$2
plan_dir="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-spreader"
plan_name=${plan_file##*/}
[[ ${plan_file%/*} == "$plan_dir" && $plan_name == agent-sandbox-control.* ]] || die 'plan path is invalid'
[[ -f $plan_file && ! -L $plan_file && -O $plan_file ]] || die 'plan file is unavailable or unsafe'
[[ $(stat -c '%a' "$plan_file") == 600 ]] || die 'plan file is not owner-only'

cleanup() {
	rm -f -- "$plan_file"
}
open_result_shell() {
	cleanup
	trap - EXIT
	exec bash -i
}
trap cleanup EXIT

mapfile -t plan_lines <"$plan_file" || die 'unable to read plan file'
((${#plan_lines[@]} >= 2)) || die 'plan file has no targets'

case ${plan_lines[0]} in
scope=explicit) scope=explicit ;;
scope=all) scope=all ;;
*) die 'plan scope is invalid' ;;
esac

declare -A seen=()
declare -a tickets=()
for ticket in "${plan_lines[@]:1}"; do
	valid_sandbox_id "$ticket" || die "plan ticket is invalid: $ticket"
	[[ ! ${seen[$ticket]+x} ]] || die "plan ticket is duplicated: $ticket"
	seen[$ticket]=1
	tickets+=("$ticket")
done

state_file="${XDG_STATE_HOME:-$HOME/.local/state}/labctl/sandboxes.json"
validate_target() {
	local ticket=$1 normalized_ticket
	normalized_ticket=${ticket,,}
	[[ -f $state_file ]] && jq -e --arg ticket "$normalized_ticket" \
		'.schema_version == 1 and (.sandboxes | type == "object") and .sandboxes[$ticket] != null and .sandboxes[$ticket].status != "destroyed"' \
		"$state_file" >/dev/null
}

input_args=()
read_response() {
	local prompt=$1
	printf '%s' "$prompt"
	if [[ -t 0 ]]; then
		IFS= read -r response </dev/tty || return 1
	else
		IFS= read -r response || return 1
	fi
	input_args+=(--input "$prompt=$response")
}

confirm_enter() {
	local message=$1
	printf '%s\n' "$message"
	if ! read_response 'Press Enter to continue or Escape to cancel. '; then
		printf 'Cancelled. Confirmation input was unavailable. No sandbox lifecycle commands were run.\n'
		return 1
	fi
	if [[ $response == $'\e' ]]; then
		printf 'Cancelled. No sandbox lifecycle commands were run.\n'
		return 1
	fi
	if [[ -n $response ]]; then
		printf 'Cancelled. Use Enter to confirm.\n'
		return 1
	fi
	return 0
}

# Dialogs outlive their quick-action launcher. Each backend operation owns its
# own capture, independent of any inherited launcher nesting/picker context.
run_reported() {
	local label=$1
	shift
	HERDR_ACTION_ERROR_ACTIVE=0 HERDR_PLUGIN_ENTRYPOINT_ID=dialog \
		python3 "$(dirname "${BASH_SOURCE[0]}")/herdr-action-errors.py" run \
		--name "Sandbox Control: $label" "${input_args[@]}" -- "$@"
}

failures=0
run_action() {
	local action=$1 ticket=$2 lifecycle_command
	if ! validate_target "$ticket"; then
		printf '%s %s: FAILED (sandbox is no longer eligible)\n' "$action" "$ticket"
		failures=$((failures + 1))
		return 1
	fi
	printf -v lifecycle_command '%q %q %q' "$HOME/.local/bin/labctl" "$action" "$ticket"
	if [[ $action == destroy ]]; then
		lifecycle_command+=' --yes'
	fi
	if run_reported "$action $ticket" sg incus-admin -c "$lifecycle_command"; then
		printf '%s %s: succeeded\n' "$action" "$ticket"
		return 0
	fi
	printf '%s %s: FAILED\n' "$action" "$ticket"
	failures=$((failures + 1))
	return 1
}

restart_and_attach() {
	local ticket=$1
	# Unlike legacy Restart, never proceed after an unsuccessful lifecycle step.
	run_action stop "$ticket" || return 1
	run_action start "$ticket" || return 1
	# Reuse Attach's workspace discovery and busy-pane safeguards as the user.
	if run_reported "attach $ticket" bash "$(dirname "${BASH_SOURCE[0]}")/agent-sandbox-attach.sh" "$ticket"; then
		printf 'attach %s: succeeded\n' "$ticket"
		return 0
	fi
	printf 'attach %s: FAILED\n' "$ticket"
	failures=$((failures + 1))
	return 1
}

project_for_snapshots() {
	local project
	project=$("$HOME/.local/bin/labctl" instance-project) || {
		printf 'Unable to determine the Incus project for snapshots.\n' >&2
		return 1
	}
	[[ $project =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || {
		printf 'The configured Incus project is invalid.\n' >&2
		return 1
	}
	printf '%s\n' "$project"
}

run_snapshot_command() {
	local project=$1 action=$2 ticket=$3 snapshot=${4:-} snapshot_command
	case $action in
	create | restore)
		[[ $snapshot =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || return 1
		# labctl lowercases instance names; keep display tickets and snapshot names intact.
		printf -v snapshot_command '%q %q %q %q %q %q %q' incus --project "$project" snapshot "$action" "${ticket,,}" "$snapshot"
		;;
	*) return 1 ;;
	esac
	run_reported "snapshot $action $ticket" sg incus-admin -c "$snapshot_command"
}

require_single_snapshot_target() {
	if [[ $scope != explicit ]] || ((${#tickets[@]} != 1)); then
		printf 'Snapshot operations require exactly one sandbox target selected explicitly; "all" is not supported. No sandbox was changed.\n'
		return 1
	fi
	return 0
}

create_snapshot() {
	local ticket=${tickets[0]} snapshot project
	if ! read_response 'Snapshot name: '; then
		printf 'Cancelled. No snapshot was created.\n'
		return
	fi
	if [[ ! $response =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
		printf 'Invalid snapshot name. Use letters, digits, periods, underscores, and hyphens; the first character must be alphanumeric.\n'
		return
	fi
	snapshot=$response
	if ! confirm_enter "Create snapshot '$snapshot' for $ticket?"; then
		return
	fi
	if ! validate_target "$ticket"; then
		printf 'snapshot-create %s: FAILED (sandbox is no longer eligible)\n' "$ticket"
		return
	fi
	project=$(project_for_snapshots) || return
	if run_snapshot_command "$project" create "$ticket" "$snapshot"; then
		printf 'snapshot-create %s/%s: succeeded\n' "$ticket" "$snapshot"
	else
		printf 'snapshot-create %s/%s: FAILED\n' "$ticket" "$snapshot"
	fi
}

restore_snapshot() {
	local ticket=${tickets[0]} project snapshot_json selected_snapshot selected_timestamp selection snapshot_count
	local -a snapshot_rows=()
	if ! validate_target "$ticket"; then
		printf 'snapshot-restore %s: FAILED (sandbox is no longer eligible)\n' "$ticket"
		return
	fi
	project=$(project_for_snapshots) || return
	local snapshot_list_command
	printf -v snapshot_list_command '%q %q %q %q %q %q %q %q' incus --project "$project" snapshot list "${ticket,,}" --format json
	if ! snapshot_json=$(sg incus-admin -c "$snapshot_list_command"); then
		printf 'Unable to list snapshots for %s. No sandbox was changed.\n' "$ticket"
		return
	fi
	if ! jq -e \
		--arg name_pattern '^[A-Za-z0-9][A-Za-z0-9._-]*$' \
		--arg timestamp_pattern '^[0-9][0-9T:.+Z-]*$' \
		'type == "array" and all(.[]; type == "object" and (.name | type == "string" and test($name_pattern)) and (.created_at | type == "string" and test($timestamp_pattern)))' \
		<<<"$snapshot_json" >/dev/null; then
		printf 'Snapshot list was malformed. No sandbox was changed.\n' >&2
		return
	fi
	mapfile -t snapshot_rows < <(jq -r '.[] | [.name, .created_at] | @tsv' <<<"$snapshot_json")
	if ((${#snapshot_rows[@]} == 0)); then
		printf 'No snapshots are available for %s. No sandbox was changed.\n' "$ticket"
		return
	fi

	printf 'Snapshots for %s:\n' "$ticket"
	local index=1 row snapshot_name snapshot_timestamp
	for row in "${snapshot_rows[@]}"; do
		IFS=$'\t' read -r snapshot_name snapshot_timestamp <<<"$row"
		printf '  %d) %s — %s\n' "$index" "$snapshot_name" "$snapshot_timestamp"
		index=$((index + 1))
	done
	if ! read_response 'Select a snapshot number: '; then
		printf 'Cancelled. No snapshot was restored.\n'
		return
	fi
	selection=$response
	snapshot_count=${#snapshot_rows[@]}
	# Bound the decimal string before arithmetic so oversized input cannot wrap.
	if [[ ! $selection =~ ^[1-9][0-9]*$ ]] ||
		((${#selection} > ${#snapshot_count})) ||
		{ ((${#selection} == ${#snapshot_count})) && [[ $selection > $snapshot_count ]]; }; then
		printf 'Cancelled. Select a listed snapshot number.\n'
		return
	fi
	selection=$((10#$selection))
	IFS=$'\t' read -r selected_snapshot selected_timestamp <<<"${snapshot_rows[selection - 1]}"
	if ! confirm_enter "WARNING: Restore snapshot '$selected_snapshot' from $selected_timestamp to $ticket? The sandbox will be stopped and restarted."; then
		return
	fi
	if ! run_action stop "$ticket"; then
		printf 'Snapshot restore was not attempted because stopping %s failed.\n' "$ticket"
		return
	fi
	if ! run_snapshot_command "$project" restore "$ticket" "$selected_snapshot"; then
		printf 'snapshot-restore %s/%s: FAILED; %s was not restarted.\n' "$ticket" "$selected_snapshot" "$ticket"
		return
	fi
	printf 'snapshot-restore %s/%s: succeeded\n' "$ticket" "$selected_snapshot"
	if ! run_action start "$ticket"; then
		printf 'Snapshot restore completed, but restarting %s failed.\n' "$ticket"
	fi
}

delete_sandbox() {
	if [[ $scope != explicit ]] || ((${#tickets[@]} != 1)); then
		printf 'Deletion requires exactly one sandbox target selected explicitly; "all" is not supported. No sandbox was changed.\n'
		return
	fi
	local ticket=${tickets[0]}
	printf 'WARNING: Deleting %s stops it and permanently removes its container-local data and snapshots. The host workspace and worktrees are retained.\n' "$ticket"
	if ! read_response "Type $ticket to confirm deletion (anything else cancels): "; then
		printf 'Cancelled. Confirmation input was unavailable. No sandbox was deleted.\n'
		return
	fi
	if [[ $response != "$ticket" ]]; then
		printf 'Cancelled. The ticket did not match. No sandbox was deleted.\n'
		return
	fi
	# run_action revalidates the target after confirmation, before invoking labctl.
	if run_action destroy "$ticket"; then
		printf 'Summary: all selected lifecycle actions completed successfully.\n'
	fi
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

recreate_target_info() {
	local ticket=$1 normalized_ticket
	normalized_ticket=${ticket,,}
	[[ -f $state_file ]] && jq -er --arg ticket "$normalized_ticket" \
		'select(.schema_version == 1 and (.sandboxes | type == "object") and (.sandboxes[$ticket] | type == "object")) | .sandboxes[$ticket] | select((.status | type == "string") and (.mount_roots.workspace | type == "string" and length > 0)) | [.status, .mount_roots.workspace] | @tsv' \
		"$state_file"
}

recreate_sandbox() {
	if [[ $scope != explicit ]] || ((${#tickets[@]} != 1)); then
		printf 'Recreation requires exactly one sandbox target selected explicitly; "all" is not supported. No sandbox was changed.\n'
		return
	fi
	local ticket=${tickets[0]} info status recorded_workspace workspace_dir
	if ! info=$(recreate_target_info "$ticket"); then
		printf 'recreate %s: FAILED (sandbox has no registered host workspace)\n' "$ticket"
		failures=$((failures + 1))
		return
	fi
	IFS=$'\t' read -r status recorded_workspace <<<"$info"
	if ! workspace_dir=$(resolve_existing_workspace_dir "$recorded_workspace"); then
		printf 'recreate %s: FAILED (host workspace does not exist: %s)\n' "$ticket" "$recorded_workspace"
		failures=$((failures + 1))
		return
	fi
	if [[ $status == destroyed ]]; then
		printf 'Recreate %s with full bootstrap using the retained host workspace (%s)?\n' "$ticket" "$workspace_dir"
		if ! confirm_enter "Sandbox operation: recreate $ticket"; then
			return
		fi
	else
		printf 'WARNING: Recreating %s destroys the existing container and its container-local data and snapshots, then rebuilds it with full bootstrap. The host workspace and worktrees are retained.\n' "$ticket"
		if ! read_response "Type $ticket to confirm recreation (anything else cancels): "; then
			printf 'Cancelled. Confirmation input was unavailable. No sandbox was changed.\n'
			return
		fi
		if [[ $response != "$ticket" ]]; then
			printf 'Cancelled. The ticket did not match. No sandbox was changed.\n'
			return
		fi
	fi
	if ! info=$(recreate_target_info "$ticket"); then
		printf 'recreate %s: FAILED (sandbox is no longer eligible)\n' "$ticket"
		failures=$((failures + 1))
		return
	fi
	IFS=$'\t' read -r status recorded_workspace <<<"$info"
	if ! workspace_dir=$(resolve_existing_workspace_dir "$recorded_workspace"); then
		printf 'recreate %s: FAILED (host workspace does not exist: %s)\n' "$ticket" "$recorded_workspace"
		failures=$((failures + 1))
		return
	fi
	if [[ $status != destroyed ]]; then
		if ! run_action destroy "$ticket"; then
			printf 'recreate %s: FAILED (destroying existing sandbox failed)\n' "$ticket"
			return
		fi
	fi
	if ! run_reported "recreate $ticket" env SANDBOX_RECREATE_ONLY=true bash "$(dirname "${BASH_SOURCE[0]}")/monorepo-worktree-sandbox.sh" "$ticket"; then
		printf 'recreate %s: FAILED\n' "$ticket"
		failures=$((failures + 1))
		return
	fi
	printf 'recreate %s: succeeded\n' "$ticket"
	if run_reported "attach $ticket" bash "$(dirname "${BASH_SOURCE[0]}")/agent-sandbox-attach.sh" "$ticket"; then
		printf 'attach %s: succeeded\n' "$ticket"
	else
		printf 'attach %s: FAILED\n' "$ticket"
		failures=$((failures + 1))
		return
	fi
	printf 'Summary: all selected lifecycle actions completed successfully.\n'
}

printf 'Sandbox targets:\n'
printf '  %s\n' "${tickets[@]}"
printf '%s\n' 'Choose an operation:'
printf '%s\n' '  1) Status — inspect current sandbox state'
printf '%s\n' '  2) Start — start the selected sandbox target(s)'
printf '%s\n' '  3) Stop — stop the selected sandbox target(s)'
printf '%s\n' '  4) Restart — stop then start the selected sandbox target(s)'
printf '%s\n' '  5) Restart and Attach — stop, start, then reconnect Build panes'
printf '%s\n' '  6) Pause — freeze processes; retain memory'
printf '%s\n' '  7) Resume — unfreeze processes without restarting the stack'
printf '%s\n' '  8) Create snapshot — save one sandbox with a typed name'
printf '%s\n' '  9) Restore snapshot — restore one saved snapshot and restart it'
printf '%s\n' '  10) Recreate sandbox — recreate one sandbox with full bootstrap; keep host workspace'
printf '%s\n' '  11) Delete sandbox — permanently delete one sandbox; keep host workspace'
printf '%s\n' '  12) Cancel — make no changes'

if ! read_response 'Selection: '; then
	printf 'Cancelled. Menu input was unavailable. No sandbox lifecycle commands were run.\n'
	open_result_shell
fi

case $response in
1) operation=status ;;
2) operation=start ;;
3) operation=stop ;;
4) operation=restart ;;
5) operation=restart-attach ;;
6) operation=pause ;;
7) operation=resume ;;
8) operation='snapshot-create' ;;
9) operation='snapshot-restore' ;;
10) operation=recreate ;;
11) operation=destroy ;;
12 | $'\e')
	printf 'Cancelled. No sandbox lifecycle commands were run.\n'
	open_result_shell
	;;
*)
	printf 'Cancelled. Select a numbered operation. No sandbox lifecycle commands were run.\n'
	open_result_shell
	;;
esac

case $operation in
status)
	for ticket in "${tickets[@]}"; do
		run_action status "$ticket"
	done
	;;
start | stop | restart | restart-attach | pause | resume)
	if [[ $scope == all ]]; then
		printf 'WARNING: This action applies to all registered sandboxes shown above.\n'
	fi
	if confirm_enter "Sandbox operation: $operation"; then
		for ticket in "${tickets[@]}"; do
			case $operation in
			start | stop | pause | resume) run_action "$operation" "$ticket" ;;
			restart-attach) restart_and_attach "$ticket" ;;
			restart)
				run_action stop "$ticket"
				run_action start "$ticket"
				;;
			esac
		done
	fi
	;;
snapshot-create)
	if require_single_snapshot_target; then
		create_snapshot
	fi
	;;
snapshot-restore)
	if require_single_snapshot_target; then
		restore_snapshot
	fi
	;;
destroy)
	delete_sandbox
	;;
recreate)
	recreate_sandbox
	;;
esac

if [[ $operation == status || $operation == start || $operation == stop || $operation == restart || $operation == restart-attach || $operation == pause || $operation == resume ]]; then
	if ((failures == 0)); then
		printf 'Summary: all selected lifecycle actions completed successfully.\n'
	else
		printf 'Summary: %s lifecycle action(s) failed; remaining lifecycle targets were still attempted.\n' "$failures"
	fi
elif [[ ($operation == destroy || $operation == recreate) ]] && ((failures > 0)); then
	printf 'Summary: %s lifecycle action(s) failed.\n' "$failures"
fi

open_result_shell
