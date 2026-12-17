#!/usr/bin/env bash
# monorepo-worktree-sandbox — create/reuse a monorepo (MONOREPO_NAME)
# worktree and open an asynchronous, dependency-aware Incus sandbox Build workspace.
# MULTIREPO_WORKSPACE=true selects the multirepo parent layout (monorepo + extra repo).
# Project-specific pane directories and the monitor command come from
# ~/.private_work.env (see private-env.sh).
set -euo pipefail

if [[ $# -lt 1 ]]; then
	printf 'Usage: monorepo-worktree-sandbox.sh <JIRA#> <branch>\n' >&2
	exit 1
fi

if [[ $# -ge 2 ]]; then
	args=("$@")
else
	read -r -a args <<<"$1"
fi

ticket=${args[0]:-}
bootstrap_worker=${SANDBOX_BOOTSTRAP_WORKER:-false}
recreate_only=${SANDBOX_RECREATE_ONLY:-false}
review_mode=${REVIEW_MODE:-false}
jira_ticket=${REVIEW_JIRA_TICKET:-}
if [[ $recreate_only == true ]]; then
	[[ $ticket =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ||
		$ticket =~ ^[A-Z][A-Z0-9]+-[0-9]+-MONO$ ||
		$ticket =~ ^REVIEW-[A-Z][A-Z0-9]+-[0-9]+$ ||
		$ticket =~ ^REVIEW-([A-Z][A-Z0-9]*-)?PR-[1-9][0-9]*$ ]] || {
		printf 'Error: invalid sandbox ticket for recreate: %s\n' "$ticket" >&2
		exit 1
	}
elif [[ $review_mode == true ]]; then
	[[ ${REVIEW_KEY:-} == "$ticket" && -n ${REVIEW_BRANCH:-} ]] || {
		printf 'Error: review sandbox metadata is incomplete or inconsistent\n' >&2
		exit 1
	}
	if [[ -n $jira_ticket ]]; then
		[[ $jira_ticket =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ]] || {
			printf 'Error: review Jira key is invalid\n' >&2
			exit 1
		}
	else
		[[ $ticket =~ ^REVIEW-PR-[1-9][0-9]*$ ]] || {
			printf 'Error: review sandbox identity is invalid\n' >&2
			exit 1
		}
	fi
else
	jira_ticket=$ticket
	[[ $jira_ticket =~ ^[A-Z][A-Z0-9]+-[0-9]+$ ]] || {
		printf 'Error: ticket must use a Jira key such as ABC-123\n' >&2
		exit 1
	}
fi
# Ordinary workspaces still prove Jira availability before creating any state;
# review launches already treated Jira as optional enrichment in the review action.
if [[ $bootstrap_worker != true && $review_mode != true && $recreate_only != true ]]; then
	python3 "$HOME/.stowed/scripts/action-tools.py" --scope sandbox-create --check || {
		printf 'Sandbox tools incomplete: run python3 ~/.stowed/scripts/action-tools.py --scope sandbox-create --setup\n' >&2
		exit 1
	}
	"$HOME/.local/bin/jira-work" issue view "$jira_ticket" --raw >/dev/null || {
		printf 'Error: Jira ticket is unavailable: %s\n' "$jira_ticket" >&2
		exit 1
	}
fi
normalized_ticket=${ticket,,}

spreader_dir="${HOME}/.config/herdr-spreader"
# Check host programs before creating state, worktrees, panes or a sandbox.
# Worker processes inherit the already-checked parent launch.
if [[ $review_mode == true && $bootstrap_worker != true && $recreate_only != true ]]; then
	python3 "$HOME/.stowed/scripts/review-tools.py" --check || {
		printf 'Review tools incomplete: run DOTFILES_PROFILE=work bash ~/.stowed/scripts/bootstrap.sh\n' >&2
		exit 1
	}
fi
if [[ $review_mode == true && $recreate_only != true ]]; then
	# shellcheck source=/dev/null
	source "${spreader_dir}/monorepo-review-sandbox.sh"
fi
labctl="${HOME}/.local/bin/labctl"
workspace_owner=${WS_OWNER:-${USER:?}}
workspace_root=${WS_ROOT:-"${HOME}/workspace/${workspace_owner}"}
project_dir="${workspace_root}/${ticket}"
mono_dir=$project_dir
# shellcheck source=/dev/null
source "${spreader_dir}/private-env.sh"
if [[ ${MULTIREPO_WORKSPACE:-false} == true ]]; then
	mono_dir="${project_dir}/$(monorepo_name)"
fi
state_dir="${XDG_STATE_HOME:-${HOME}/.local/state}/herdr-spreader"
state_log="${state_dir}/${ticket}.log"
stage_dir="${state_dir}/${ticket}.stages"
bootstrap_ready_file="${state_log}.worker-ready"
monitor_pane_file="${state_log}.monitor-pane"

[[ -x $labctl ]] || {
	printf 'Error: labctl is unavailable at %s; stow the incus package first\n' "$labctl" >&2
	exit 1
}

run_labctl() {
	local command
	printf -v command '%q ' "$labctl" "$@" "$ticket"
	sg incus-admin -c "$command"
}

run_labctl_without_ticket() {
	local command
	printf -v command '%q ' "$labctl" "$@"
	sg incus-admin -c "$command"
}

run_labctl_stage() {
	local stage=$1 command
	printf -v command '%q %q %q %q' "$labctl" stage "$ticket" "$stage"
	sg incus-admin -c "$command"
}

stage_marker_path() {
	printf '%s/%s.%s\n' "$stage_dir" "$1" "$2"
}

stage_log_path() {
	printf '%s/%s.log\n' "$stage_dir" "$1"
}

write_stage_marker() {
	local stage=$1 result=$2 marker temporary
	marker=$(stage_marker_path "$stage" "$result")
	temporary=$(mktemp "${stage_dir}/.${stage}.${result}.XXXXXX")
	printf '%s\n' "$(date -Is) stage=${stage} result=${result}" >"$temporary"
	mv -- "$temporary" "$marker"
}

stage_is_ready() { [[ -f $(stage_marker_path "$1" ready) ]]; }
stage_is_failed() { [[ -f $(stage_marker_path "$1" failed) ]]; }

wait_for_stage() {
	local stage=$1
	until stage_is_ready "$stage"; do
		if stage_is_failed "$stage"; then
			printf 'stage prerequisite failed: %s\n' "$stage" >&2
			return 1
		fi
		sleep 0.2
	done
}

finalize_stage_output() {
	local stage=$1 raw=$2 output binary
	output=$(stage_log_path "$stage")
	binary="${stage_dir}/${stage}.binary-output"
	if ! cmp -s "$raw" "$output"; then
		mv -- "$raw" "$binary"
		printf '[%s] non-text output was saved to %s\n' "$stage" "$binary" >>"$output"
	else
		rm -f -- "$raw"
	fi
}

run_stage() {
	local stage=$1 raw output
	raw=$(mktemp "${stage_dir}/.${stage}.raw.XXXXXX")
	output=$(stage_log_path "$stage")
	printf '→ Starting stage %s for %s…\n' "$stage" "$ticket" >>"$state_log"
	if run_labctl_stage "$stage" 2>&1 | tee "$raw" | LC_ALL=C stdbuf -oL tr -cd '\11\12\15\40-\176' >"$output"; then
		finalize_stage_output "$stage" "$raw"
		write_stage_marker "$stage" ready
		printf '→ Stage %s completed.\n' "$stage" >>"$state_log"
		return 0
	fi
	finalize_stage_output "$stage" "$raw"
	write_stage_marker "$stage" failed
	printf '→ Stage %s failed; inspect %s.\n' "$stage" "$output" >>"$state_log"
	return 1
}

run_dependent_stage() {
	local stage=$1 prerequisite
	shift
	for prerequisite in "$@"; do
		if ! wait_for_stage "$prerequisite"; then
			printf 'stage %s skipped because prerequisite %s failed\n' "$stage" "$prerequisite" >"$(stage_log_path "$stage")"
			write_stage_marker "$stage" failed
			return 1
		fi
	done
	run_stage "$stage"
}

wait_for_workers() {
	local pid result=0
	for pid in "$@"; do
		wait "$pid" || result=1
	done
	return "$result"
}

validate_monitor_configuration() {
	local guest_command
	guest_command=$(private_env MONOREPO_MONITOR_COMMAND) || return 1
	printf '%s' "$guest_command" | python3 "${spreader_dir}/validate-monitor.py"
}

validate_pane_configuration() {
	local key directory
	for key in MONOREPO_DB_DIR MONOREPO_PLATFORM_DIR MONOREPO_APP_DIR; do
		directory=$(private_env "$key") || return 1
		[[ $directory != /* && /$directory/ != */../* && /$directory/ != */./* && $directory != *$'\n'* && $directory != *$'\r'* ]] || {
			printf 'Error: %s must be a relative pane directory without traversal\n' "$key" >&2
			return 1
		}
	done
}

bootstrap_sandbox() {
	local instance_user db_pid platform_build_pid app_build_pid app_infra_pid platform_start_pid app_services_pid

	validate_monitor_configuration || return 1
	printf '%s\n' 'SANDBOX_BOOTSTRAP_STARTED'
	printf '→ Creating sandbox %s…\n' "$ticket"
	run_labctl create || return 1
	python3 "${spreader_dir}/install-pane-shell.py" --project "$(run_labctl_without_ticket instance-project)" --instance "$normalized_ticket" || return 1
	if [[ $recreate_only != true ]]; then
		publish_monitor_label || return 1
	fi
	instance_user=$(run_labctl_without_ticket instance-user) || return 1
	[[ $instance_user =~ ^[a-z_][a-z0-9_-]*$ ]] || {
		printf 'Error: labctl returned an unsafe sandbox user name\n' >&2
		return 1
	}
	printf 'SANDBOX_INSTANCE_USER=%s\n' "$instance_user"
	printf '→ Syncing the host Git credential into sandbox %s…\n' "$ticket"
	run_labctl credential sync || return 1
	printf '→ Syncing private monorepo environment into sandbox %s…\n' "$ticket"
	run_labctl monorepo-env sync || return 1
	printf '→ Validating private Loggo template delivery for %s…\n' "$ticket"
	run_labctl template sync || return 1
	printf '→ Running shared sandbox preparation for %s…\n' "$ticket"
	run_stage shared || return 1

	run_stage db &
	db_pid=$!
	run_stage platform-build &
	platform_build_pid=$!
	run_stage app-build &
	app_build_pid=$!
	run_stage app-infra &
	app_infra_pid=$!
	run_dependent_stage platform-start db platform-build &
	platform_start_pid=$!
	run_dependent_stage app-services db platform-start &
	app_services_pid=$!
	wait_for_workers "$db_pid" "$platform_build_pid" "$app_build_pid" "$app_infra_pid" "$platform_start_pid" "$app_services_pid" || return 1

	printf '→ Syncing private Loggo template into sandbox %s…\n' "$ticket"
	run_labctl template sync || return 1
	printf '%s\n' 'SANDBOX_BOOTSTRAP_SUCCESS'
}

prepare_state() {
	mkdir -p "$state_dir"
	: >"$state_log"
	rm -f -- "$bootstrap_ready_file" "$monitor_pane_file"
	# Keep pane-local reconnect histories across sandbox/workspace retries.
	rm -rf -- "$stage_dir"
	mkdir -m 0700 "$stage_dir"
	local stage
	for stage in shared db platform-build platform-start app-build app-infra app-services; do
		: >"$(stage_log_path "$stage")"
	done
}

start_bootstrap() {
	local attempts=100
	SANDBOX_BOOTSTRAP_WORKER=true setsid "$BASH" "$0" "${args[@]}" </dev/null >>"$state_log" 2>&1 &
	until [[ -f $bootstrap_ready_file ]]; do
		((attempts-- > 0)) || {
			printf '%s\n' 'SANDBOX_BOOTSTRAP_FAILED' >>"$state_log"
			printf '%s\n' 'Sandbox bootstrap worker did not detach' >&2
			return 1
		}
		sleep 0.05
	done
}

instance_user_setup() {
	local setup
	# shellcheck disable=SC2016 # Build pane expands this only after bootstrap writes its state log.
	printf -v setup 'until instance_user=$(awk -F= %q %q) && [[ $instance_user =~ ^[a-z_][a-z0-9_-]*$ ]]; do if rg -Fxq %q %q; then printf %q >&2; exit 1; fi; sleep 0.2; done; instance_project=$(sg incus-admin -c %q) && [[ $instance_project =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || { printf %q >&2; exit 1; }' \
		'/^SANDBOX_INSTANCE_USER=/{print $2; exit}' "$state_log" 'SANDBOX_BOOTSTRAP_FAILED' "$state_log" 'Sandbox bootstrap did not provide a safe instance user\n' "$labctl instance-project" 'Sandbox bootstrap did not provide a safe instance project\n'
	printf '%s\n' "$setup"
}

pane_session_command() {
	python3 "$(dirname "${BASH_SOURCE[0]}")/pane-history.py" --emit guest \
		--ticket "$normalized_ticket" --pane "$1" --cwd "$2" --monitor "${3:-}"
}

pane_history_command() {
	local guest_command=$1 project
	project=$("$labctl" instance-project) || return 1
	python3 "$(dirname "${BASH_SOURCE[0]}")/pane-history.py" --emit host \
		--ticket "$normalized_ticket" --pane db --project "$project" --command "$guest_command"
}

pane_history_setup_command() {
	python3 "$(dirname "${BASH_SOURCE[0]}")/pane-history.py" --emit setup \
		--ticket "$ticket" --pane "$1" --state "$state_dir" --command "$2"
}

# Publish on the same host as this coordinator and its panes. Only the short
# source invocation crosses the PTY; sourcing preserves zsh functions/history.
publish_pane_command() {
	printf '%s\n' "$2" | python3 "${spreader_dir}/pane-launch.py" --state "$state_dir" --pane "$1"
}

bootstrap_ready_command() {
	local command
	# A failed bootstrap intentionally opens a local debug shell without
	# seeding a reconnect command into history.
	printf -v command 'until rg -Fxq %q %q; do if rg -Fxq %q %q; then printf %q >&2; exec zsh; fi; sleep 1; done' \
		'SANDBOX_BOOTSTRAP_SUCCESS' "$state_log" 'SANDBOX_BOOTSTRAP_FAILED' "$state_log" 'Sandbox bootstrap failed; inspect the log above.\n'
	printf '%s\n' "$command"
}

ready_guest_command() {
	local pane_name=$1 guest_command=$2 readiness history_command history_setup bootstrap_ready setup command
	# shellcheck disable=SC2016 # The generated pane expands its resolved project at runtime.
	printf -v readiness 'incus --project "$instance_project" exec %q -- true' "$normalized_ticket"
	history_command=$(pane_history_command "$guest_command") || return 1
	history_setup=$(pane_history_setup_command "$pane_name" "$history_command") || return 1
	bootstrap_ready=$(bootstrap_ready_command)
	setup=$(instance_user_setup)
	# Each Build pane gets an isolated zsh history context. The raw seed is written only
	# after complete bootstrap success, so Up Arrow reconnects the same pane.
	printf -v command '%s; export instance_user instance_project; until sg incus-admin -c %q; do sleep 0.2; done; %s; %s && %s || printf %q >&2' \
		"$setup" "$readiness" "$bootstrap_ready" "$history_setup" "$history_command" 'Sandbox attachment or history setup failed; inspect the output above.\n'
	printf '%s\n' "$command"
}

monitor_command() {
	local guest_command pane_command command
	# The guest log stream is project-specific: MONOREPO_MONITOR_COMMAND runs in
	# the sandbox (e.g. tail -F of service logs piped to a formatter).
	guest_command=$(private_env MONOREPO_MONITOR_COMMAND) || return 1
	pane_command=$(ready_guest_command monitor "$(pane_session_command monitor "$mono_dir" "$guest_command")") || return 1
	# shellcheck disable=SC2016 # The generated Build-pane command owns its tail process.
	printf -v command 'tail -n +1 -F %q & log_pid=$!; trap %q EXIT; until rg -Fxq %q %q; do if rg -Fxq %q %q; then kill "$log_pid" 2>/dev/null || true; wait "$log_pid" 2>/dev/null || true; printf %q >&2; exec zsh; fi; sleep 1; done; %s' \
		"$state_log" 'kill "$log_pid" 2>/dev/null || true' 'SANDBOX_BOOTSTRAP_SUCCESS' "$state_log" 'SANDBOX_BOOTSTRAP_FAILED' "$state_log" 'Sandbox bootstrap failed; inspect the log above.\n' "$pane_command"
	printf '%s\n' "$command"
}

stage_pane_command() {
	local pane_name=$1 final_stage=$2 directory=$3 stage pane_command command logs='' ready failed
	shift 3
	for stage in "$@"; do
		printf -v logs '%s %q' "$logs" "$(stage_log_path "$stage")"
	done
	ready=$(stage_marker_path "$final_stage" ready)
	failed=$(stage_marker_path "$final_stage" failed)
	pane_command=$(ready_guest_command "$pane_name" "$(pane_session_command "$pane_name" "$directory")") || return 1
	# shellcheck disable=SC2016 # Pane tails all owned stage logs, then opens the guest directory after the final stage succeeds.
	printf -v command 'tail -q -n +1 -F%s & stage_log_pid=$!; trap %q EXIT; until [[ -f %q || -f %q ]]; do sleep 0.2; done; if [[ -f %q ]]; then printf %q >&2; exec zsh; fi; kill "$stage_log_pid" 2>/dev/null || true; wait "$stage_log_pid" 2>/dev/null || true; %s' \
		"$logs" 'kill "$stage_log_pid" 2>/dev/null || true' "$ready" "$failed" "$failed" "Stage ${final_stage} failed; inspect the stage logs above.\n" "$pane_command"
	printf '%s\n' "$command"
}

workspace_label() {
	local title
	if [[ $review_mode == true ]]; then
		title=${REVIEW_JIRA_TITLE:-}
		[[ -n $title ]] || title=${REVIEW_BRANCH}
	else
		title=$("$HOME/.local/bin/jira-work" issue view "$jira_ticket" --raw 2>/dev/null | jq -r '.fields.summary // empty' 2>/dev/null || true)
		[[ -n $title ]] || title='Workspace'
	fi
	title=${title//$'\n'/ }
	printf '%s - %s\n' "$ticket" "$title"
}

monitor_label() {
	local instance_project command ip
	instance_project=$(run_labctl_without_ticket instance-project)
	[[ $instance_project =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || {
		printf '%s\n' 'Sandbox bootstrap did not provide a safe instance project' >&2
		return 1
	}
	printf -v command 'incus --project %q list %q --format json | jq -er --arg name %q %q' \
		"$instance_project" "$normalized_ticket" "$normalized_ticket" '[.[] | select(.name == $name and .status == "Running") | .state.network.eth0.addresses[]? | select(.family == "inet" and .scope == "global") | .address] | first'
	ip=$(sg incus-admin -c "$command") || {
		printf '%s\n' 'Sandbox has no accessible external IPv4 address' >&2
		return 1
	}
	[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || {
		printf '%s\n' 'Sandbox did not provide a safe external IPv4 address' >&2
		return 1
	}
	printf '%s\n' "$ip"
}

publish_monitor_label() {
	local pane_id ip
	pane_id=$(<"$monitor_pane_file")
	[[ $pane_id =~ ^w[A-Za-z0-9]+:p[A-Za-z0-9]+$ ]] || {
		printf '%s\n' 'Sandbox bootstrap did not receive a safe Monitor pane ID' >&2
		return 1
	}
	ip=$(monitor_label) || return 1
	herdr pane rename "$pane_id" "Monitor - $ip"
}

create_workspace() {
	local workspace_json workspace_id agent_tab_id agent_pane_id build_json build_pane_id label
	label=$(workspace_label)
	if [[ $review_mode != true ]]; then
		# Trust only this canonical launch directory, not every workspace or
		# tool operation. Preserve the existing Claude permission policy.
		python3 "$(dirname "${BASH_SOURCE[0]}")/claude-workspace-trust.py" "$project_dir"
	fi
	workspace_json=$(herdr workspace create --cwd "$project_dir" --label "$label" --focus)
	workspace_id=$(jq -er '.result.workspace.workspace_id' <<<"$workspace_json")
	agent_tab_id=$(jq -er '.result.tab.tab_id' <<<"$workspace_json")
	agent_pane_id=$(jq -er '.result.root_pane.pane_id' <<<"$workspace_json")
	local build_label='2 - Build'
	if [[ $review_mode == true ]]; then
		review_create_tabs "$workspace_id" "$agent_tab_id" "$agent_pane_id" "$project_dir" "$state_dir" "$ticket" "$jira_ticket"
		build_label='4 - Build'
	else
		herdr tab rename "$agent_tab_id" '1 - Agent'
		herdr pane run "$agent_pane_id" 'claude'
	fi

	build_json=$(herdr tab create --workspace "$workspace_id" --cwd "$project_dir" --label "$build_label" --no-focus)
	build_pane_id=$(jq -er '.result.root_pane.pane_id' <<<"$build_json")

	local monitor lazydocker db platform app db_dir platform_dir app_dir
	db_dir=$(private_env MONOREPO_DB_DIR) || return 1
	platform_dir=$(private_env MONOREPO_PLATFORM_DIR) || return 1
	app_dir=$(private_env MONOREPO_APP_DIR) || return 1
	monitor=$(monitor_command) || return 1
	lazydocker=$(ready_guest_command lazydocker "$(pane_session_command lazydocker "$mono_dir")") || return 1
	db=$(stage_pane_command db db "${mono_dir}/${db_dir}" db) || return 1
	platform=$(stage_pane_command platform platform-start "${mono_dir}/${platform_dir}" platform-build platform-start) || return 1
	app=$(stage_pane_command app app-services "${mono_dir}/${app_dir}" app-build app-infra app-services) || return 1
	# Publish every body before submitting any Build startup command. Never
	# fall back to inline input if publication fails (canonical input is 4095B).
	monitor=$(publish_pane_command monitor "$monitor") || return 1
	lazydocker=$(publish_pane_command lazydocker "$lazydocker") || return 1
	db=$(publish_pane_command db "$db") || return 1
	platform=$(publish_pane_command platform "$platform") || return 1
	app=$(publish_pane_command app "$app") || return 1

	herdr pane rename "$build_pane_id" Monitor
	printf '%s\n' "$build_pane_id" >"$monitor_pane_file"
	herdr pane run "$build_pane_id" "$monitor"
	lazy_json=$(herdr pane split "$build_pane_id" --direction down --ratio 0.42 --cwd "$project_dir" --no-focus)
	lazy_pane_id=$(jq -er '.result.pane.pane_id' <<<"$lazy_json")
	herdr pane rename "$lazy_pane_id" LazyDocker
	herdr pane run "$lazy_pane_id" "$lazydocker"
	db_json=$(herdr pane split "$lazy_pane_id" --direction right --ratio 0.65 --cwd "$project_dir" --no-focus)
	db_pane_id=$(jq -er '.result.pane.pane_id' <<<"$db_json")
	herdr pane rename "$db_pane_id" Database
	herdr pane run "$db_pane_id" "$db"
	platform_json=$(herdr pane split "$db_pane_id" --direction down --ratio 0.33 --cwd "$project_dir" --no-focus)
	platform_pane_id=$(jq -er '.result.pane.pane_id' <<<"$platform_json")
	herdr pane rename "$platform_pane_id" Platform
	herdr pane run "$platform_pane_id" "$platform"
	app_json=$(herdr pane split "$platform_pane_id" --direction down --ratio 0.5 --cwd "$project_dir" --focus)
	app_pane_id=$(jq -er '.result.pane.pane_id' <<<"$app_json")
	herdr pane rename "$app_pane_id" App
	herdr pane run "$app_pane_id" "$app"
}

if [[ $recreate_only == true ]]; then
	validate_monitor_configuration || exit 1
	[[ ! -L $state_dir && ! -L $state_dir/$ticket.lock ]] || {
		printf 'Error: workspace state/lock must not be symlinks\n' >&2
		exit 1
	}
	mkdir -p "$state_dir"
	exec 9>"$state_dir/$ticket.lock"
	flock -n 9 || {
		printf 'Error: %s is already preparing/building or being deleted\n' "$ticket" >&2
		exit 1
	}
	prepare_state
	if ! bootstrap_sandbox 2>&1 | tee -a "$state_log"; then
		printf '%s\n' 'SANDBOX_BOOTSTRAP_FAILED' | tee -a "$state_log"
		exit 1
	fi
	exit 0
fi

if [[ $bootstrap_worker == true ]]; then
	: >"$bootstrap_ready_file"
	if ! bootstrap_sandbox; then
		printf '%s\n' 'SANDBOX_BOOTSTRAP_FAILED'
		# The action launcher already returned. Snapshot this worker's logs and
		# failed stages explicitly; do not inherit its duplicate-report guard.
		failure_logs=(--source-log "$state_log")
		for stage in shared db platform-build platform-start app-build app-infra app-services; do
			if stage_is_failed "$stage"; then
				failure_logs+=(--source-log "$(stage_log_path "$stage")")
			fi
		done
		python3 "$(dirname "${BASH_SOURCE[0]}")/herdr-action-errors.py" notify \
			--name "Sandbox bootstrap: $ticket" --status 1 \
			--message "Error: sandbox bootstrap failed for $ticket; see the attached worker and stage logs." \
			"${failure_logs[@]}" || printf 'Warning: unable to report bootstrap failure; log: %s\n' "$state_log" >&2
		exit 1
	fi
	exit 0
fi

# Make state available before the Build top pane starts tailing it. Tabs are
# usable immediately while the detached worker records the stage outcomes.
validate_monitor_configuration || exit 1
validate_pane_configuration || exit 1
# Review launches already inherit fd 9 from review_main. Ordinary launches must
# hold the same per-ticket lock, inherited by their detached bootstrap session.
if [[ $review_mode != true ]]; then
	[[ ! -L $state_dir && ! -L $state_dir/$ticket.lock ]] || {
		printf 'Error: workspace state/lock must not be symlinks\n' >&2
		exit 1
	}
	mkdir -p "$state_dir"
	exec 9>"$state_dir/$ticket.lock"
	flock -n 9 || {
		printf 'Error: %s is already preparing/building or being deleted\n' "$ticket" >&2
		exit 1
	}
fi
# Validate private launch inputs before touching any worktree/context trees.
# The base creator safely resumes an existing branch/worktree without reset.
WS_DEFER_WORKSPACE=true bash "${spreader_dir}/monorepo-worktree-sandbox-base.sh" "${args[@]}"
prepare_state
create_workspace
start_bootstrap
