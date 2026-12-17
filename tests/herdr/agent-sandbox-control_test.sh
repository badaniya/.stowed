#!/usr/bin/env bash
set -euo pipefail
unset HERDR_ENV HERDR_SOCKET_PATH HERDR_ACTION_ERROR_ACTIVE

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SCRIPT="${REPO_ROOT}/herdr-spreader/.config/herdr-spreader/agent-sandbox-control.sh"
DIALOG_SCRIPT="${REPO_ROOT}/herdr-spreader/.config/herdr-spreader/agent-sandbox-control-dialog.sh"
QUICK_ACTION="${REPO_ROOT}/herdr/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions/sandbox-control.toml"

fail() {
	printf 'FAIL: %s\n' "$*" >&2
	exit 1
}

assert_equals() {
	local expected=$1 actual=$2 message=${3:-}
	[[ $actual == "$expected" ]] || fail "${message:-expected ${expected@Q}, got ${actual@Q}}"
}

assert_file_equals() {
	local expected=$1 path=$2 actual
	actual=$(<"$path")
	assert_equals "$expected" "$actual" "unexpected contents in $path"
}

TEST_ROOT=$(mktemp -d)
trap 'rm -rf "$TEST_ROOT"' EXIT
mkdir -p "$TEST_ROOT/bin" "$TEST_ROOT/home/.local/bin" "$TEST_ROOT/state/labctl"
LOG="$TEST_ROOT/commands.log"
PLAN_PATH_FILE="$TEST_ROOT/plan-path"

cat >"$TEST_ROOT/state/labctl/sandboxes.json" <<'EOF_REGISTRY'
{
  "schema_version": 1,
  "sandboxes": {
    "abc-123": {"status": "running"},
    "abc-124": {"status": "stopped"},
    "multi-10-mono": {"status": "created"},
    "multi-13-mono": {"status": "destroyed"},
    "multi-10-mono-extra": {"status": "running"},
    "review-def-42": {"status": "running"},
    "review-pr-1": {"status": "running"},
    "abc-999": {"status": "destroyed"},
    "not-a-ticket": {"status": "running"}
  }
}
EOF_REGISTRY

cat >"$TEST_ROOT/bin/herdr" <<'EOF_HERDR'
#!/usr/bin/env bash
set -euo pipefail
printf 'herdr %s\n' "$*" >>"${TEST_LOG:?}"
case "${1:-} ${2:-}" in
'pane split')
	[[ ${3:-} == "w1:p1" && ${4:-} == --direction && ${5:-} == down && ${6:-} == --focus ]] || exit 2
	split_response=${TEST_SPLIT_RESPONSE:-}
	[[ -n $split_response ]] || split_response='{"result":{"pane":{"pane_id":"w1:p2"}}}'
	printf '%s\n' "$split_response"
	;;
'pane run')
	[[ ${4:-} =~ --plan[[:space:]]([^[:space:]]+) ]] || exit 2
	printf '%s\n' "${BASH_REMATCH[1]}" >"${TEST_PLAN_PATH:?}"
	[[ ${TEST_FAIL_PANE_RUN:-} != true ]]
	;;
'pane close')
	[[ ${3:-} == -- && ${4:-} == "${TEST_EXPECT_CLOSED_PANE:-w1:p2}" && $# -eq 4 ]] || exit 2
	;;
*) exit 2 ;;
esac
EOF_HERDR

cat >"$TEST_ROOT/bin/sg" <<'EOF_SG'
#!/usr/bin/env bash
set -euo pipefail
printf 'sg %s\n' "$*" >>"${TEST_LOG:?}"
[[ $1 == incus-admin && $2 == -c ]] || exit 2
bash -c "$3"
EOF_SG

cat >"$TEST_ROOT/home/.local/bin/labctl" <<'EOF_LABCTL'
#!/usr/bin/env bash
set -euo pipefail
printf 'labctl %s\n' "$*" >>"${TEST_LOG:?}"
if [[ $1 == instance-project ]]; then
	printf '%s\n' "${TEST_PROJECT:-test-project}"
	exit 0
fi
if [[ ${TEST_FAIL_ACTION_FOR:-} == "$2" && $1 == "${TEST_FAIL_ACTION:-}" ]]; then
	printf 'Error: fixture lifecycle failure %s\n' "$2" >&2
	exit 1
fi
if [[ ${TEST_FAIL_STOP_FOR:-} == "$2" && $1 == stop ]]; then
	printf 'Error: fixture lifecycle failure %s\n' "$2" >&2
	exit 1
fi
if [[ $1 == destroy ]]; then
	[[ $# -eq 3 && $3 == --yes ]] || exit 2
	if [[ ${TEST_FAIL_DESTROY:-} == true ]]; then
		printf 'Error: fixture destroy failure %s\n' "$2" >&2
		exit 1
	fi
fi
EOF_LABCTL

cat >"$TEST_ROOT/bin/incus" <<'EOF_INCUS'
#!/usr/bin/env bash
set -euo pipefail
printf 'incus %s\n' "$*" >>"${TEST_LOG:?}"
[[ $1 == --project && $2 == "${TEST_PROJECT:-test-project}" && $3 == snapshot ]] || exit 2
# Real labctl instances are lowercase; accepting display tickets hid a live bug.
[[ $5 == "${5,,}" ]] || {
	printf 'Error: instance not found: %s\n' "$5" >&2
	exit 1
}
action=$4
case $action in
list)
	[[ $# -eq 7 && $6 == --format && $7 == json ]] || exit 2
	printf '%s\n' "${TEST_SNAPSHOT_JSON:-[]}"
	;;
create | restore)
	[[ $# -eq 6 ]] || exit 2
	;;
*) exit 2 ;;
esac
[[ ${TEST_FAIL_INCUS_ACTION:-} != "$action" ]]
EOF_INCUS
chmod +x "$TEST_ROOT/bin/herdr" "$TEST_ROOT/bin/sg" "$TEST_ROOT/bin/incus" "$TEST_ROOT/home/.local/bin/labctl"
run_controller() {
	HOME="$TEST_ROOT/home" PATH="$TEST_ROOT/bin:$TEST_ROOT/home/.local/bin:$PATH" XDG_STATE_HOME="$TEST_ROOT/state" TEST_LOG="$LOG" TEST_PLAN_PATH="$PLAN_PATH_FILE" HERDR_PLUS_PANE_ID="${TEST_PANE_ID-w1:p1}" "$SCRIPT" "$@"
}

write_plan() {
	local scope=$1
	shift
	DIALOG_PLAN="$TEST_ROOT/state/herdr-spreader/agent-sandbox-control.dialog-test"
	mkdir -p "${DIALOG_PLAN%/*}"
	chmod 0700 "${DIALOG_PLAN%/*}"
	{
		printf 'scope=%s\n' "$scope"
		printf '%s\n' "$@"
	} >"$DIALOG_PLAN"
	chmod 0600 "$DIALOG_PLAN"
}
run_dialog() {
	PS1='fixture$ ' HOME="$TEST_ROOT/home" PATH="$TEST_ROOT/bin:$PATH" XDG_STATE_HOME="$TEST_ROOT/state" TEST_LOG="$LOG" "$DIALOG_SCRIPT" --plan "$DIALOG_PLAN"
}

# Run the real dialog and error reporter beside a synthetic Attach entrypoint.
# No live panes or sandbox commands are touched by this suite.
mkdir -p "$TEST_ROOT/dialog"
cp "$DIALOG_SCRIPT" "$TEST_ROOT/dialog/agent-sandbox-control-dialog.sh"
ln -s "$REPO_ROOT/herdr-spreader/.config/herdr-spreader/herdr-action-errors.py" "$TEST_ROOT/dialog/herdr-action-errors.py"
DIALOG_SCRIPT="$TEST_ROOT/dialog/agent-sandbox-control-dialog.sh"
cat >"$TEST_ROOT/dialog/agent-sandbox-attach.sh" <<'EOF_ATTACH'
#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 1 ]] || exit 2
printf 'attach %s\n' "$1" >>"${TEST_LOG:?}"
if [[ ${TEST_FAIL_ATTACH_FOR:-} == "$1" ]]; then
	printf 'Error: fixture attach failure\n' >&2
	exit 1
fi
EOF_ATTACH
cat >"$TEST_ROOT/dialog/monorepo-worktree-sandbox.sh" <<'EOF_RECREATE'
#!/usr/bin/env bash
set -euo pipefail
[[ ${SANDBOX_RECREATE_ONLY:-} == true && $# -eq 1 ]] || exit 2
printf 'recreate %s\n' "$1" >>"${TEST_LOG:?}"
if [[ ${TEST_FAIL_RECREATE_FOR:-} == "$1" ]]; then
	printf 'Error: fixture recreate failure %s\n' "$1" >&2
	exit 1
fi
EOF_RECREATE

# The combined action restarts each target before invoking ordinary-user Attach.
DIALOG_OUTPUT="$TEST_ROOT/dialog-output"
for scope in explicit all; do
	: >"$LOG"
	write_plan "$scope" ABC-123 ABC-124
	printf '5\n\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1
	assert_equals $'labctl stop ABC-123\nlabctl start ABC-123\nattach ABC-123\nlabctl stop ABC-124\nlabctl start ABC-124\nattach ABC-124' "$(rg '^(labctl|attach) ' "$LOG")"
	rg -q '^  4\) Restart —' "$DIALOG_OUTPUT" || fail 'Restart moved unexpectedly'
	rg -q '^  5\) Restart and Attach' "$DIALOG_OUTPUT" || fail 'combined operation is not immediately below Restart'
	[[ $(rg -c '^sg ' "$LOG") == 4 ]] || fail 'Attach inherited privileged sg execution'
	[[ ! -e $DIALOG_PLAN ]] || fail 'combined action left its plan'
	if [[ $scope == all ]]; then
		warning_line=$(rg -n 'WARNING:.*all registered sandboxes' "$DIALOG_OUTPUT" | cut -d: -f1)
		prompt_line=$(rg -n 'Press Enter to continue' "$DIALOG_OUTPUT" | cut -d: -f1)
		[[ $warning_line -lt $prompt_line ]] || fail 'combined all action omitted early warning'
	fi
done
: >"$LOG"
write_plan explicit MULTI-10-MONO
printf '5\n\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1
assert_equals $'labctl stop MULTI-10-MONO\nlabctl start MULTI-10-MONO\nattach MULTI-10-MONO' "$(rg '^(labctl|attach) ' "$LOG")"

for confirmation in eof escape nonempty; do
	: >"$LOG"
	write_plan explicit ABC-123
	case $confirmation in
	eof) printf '5\n' ;;
	escape) printf '5\n\e\n' ;;
	nonempty) printf '5\nno\n' ;;
	esac | run_dialog >"$DIALOG_OUTPUT" 2>&1
	[[ ! -s $LOG && ! -e $DIALOG_PLAN ]] || fail 'unconfirmed combined action performed work or leaked a plan'
done

for stage in stop start attach; do
	: >"$LOG"
	write_plan explicit ABC-123 ABC-124
	attach_failure=''
	if [[ $stage == attach ]]; then
		attach_failure=ABC-123
	fi
	printf '5\n\n' | TEST_FAIL_ACTION="$stage" TEST_FAIL_ACTION_FOR=ABC-123 TEST_FAIL_ATTACH_FOR="$attach_failure" run_dialog >"$DIALOG_OUTPUT" 2>&1
	first=$'labctl stop ABC-123'
	[[ $stage == stop ]] || first+=$'\nlabctl start ABC-123'
	[[ $stage != attach ]] || first+=$'\nattach ABC-123'
	assert_equals "$first"$'\nlabctl stop ABC-124\nlabctl start ABC-124\nattach ABC-124' "$(rg '^(labctl|attach) ' "$LOG")"
	rg -Fq 'Summary: 1 lifecycle action(s) failed' "$DIALOG_OUTPUT" || fail 'combined failure summary is inaccurate'
	rg -q "Sandbox Control: $stage ABC-123" "$TEST_ROOT/state/herdr/action-errors/"*.json || fail 'combined failure was not captured'
done
: >"$LOG"
write_plan explicit ABC-999 ABC-124
printf '5\n\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1
assert_equals $'labctl stop ABC-124\nlabctl start ABC-124\nattach ABC-124' "$(rg '^(labctl|attach) ' "$LOG")"

# ABC-123,ABC-124 creates one ordered plan and one focused sibling pane.
: >"$LOG"
run_controller ABC-123,ABC-124
PLAN_PATH=$(<"$PLAN_PATH_FILE")
[[ -f $PLAN_PATH ]] || fail 'controller did not create the plan file'
[[ $(stat -c '%a' "$PLAN_PATH") == 600 ]] || fail 'plan file is not owner-only'
assert_file_equals $'scope=explicit\nABC-123\nABC-124' "$PLAN_PATH"
assert_equals 1 "$(rg -c '^herdr pane split ' "$LOG")" 'expected one focused pane split'
assert_equals 1 "$(rg -c '^herdr pane run ' "$LOG")" 'expected one dialog command'

# Registered multirepo -MONO aliases pass both controller and dialog validation.
: >"$LOG"
run_controller MULTI-10-MONO
PLAN_PATH=$(<"$PLAN_PATH_FILE")
assert_file_equals $'scope=explicit\nMULTI-10-MONO' "$PLAN_PATH"
DIALOG_PLAN=$PLAN_PATH
printf '1\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'monorepo status dialog did not delete its plan'
assert_equals 1 "$(rg -c '^labctl status MULTI-10-MONO$' "$LOG")" 'monorepo target did not reach labctl'

# Every lifecycle control accepts both nested multirepo -MONO aliases and review
# monorepos. The backend is a fixture: no real sandbox state is changed.
for mono_ticket in MULTI-10-MONO REVIEW-DEF-42; do
	for operation_spec in '1 status' '2 start' '3 stop' '4 restart' '6 pause' '7 resume'; do
		read -r selection action <<<"$operation_spec"
		: >"$LOG"
		write_plan explicit "$mono_ticket"
		printf '%s\n\n' "$selection" | run_dialog >"$TEST_ROOT/mono-dialog-output"
		if [[ $action == restart ]]; then
			assert_equals "labctl stop $mono_ticket"$'\n'"labctl start $mono_ticket" "$(rg '^labctl ' "$LOG")"
		else
			assert_equals "labctl $action $mono_ticket" "$(rg '^labctl ' "$LOG")"
		fi
		[[ ! -e $DIALOG_PLAN ]] || fail "$action left a monorepo control plan"
	done
	: >"$LOG"
	write_plan explicit "$mono_ticket"
	printf '8\nBefore-Fix\n\n' | run_dialog >"$TEST_ROOT/mono-dialog-output"
	assert_equals "incus --project test-project snapshot create ${mono_ticket,,} Before-Fix" "$(rg '^incus ' "$LOG")"

	: >"$LOG"
	write_plan explicit "$mono_ticket"
	printf '9\n1\n\n' | TEST_SNAPSHOT_JSON='[{"name":"Before-Fix","created_at":"2026-10-22T12:30:00Z"}]' run_dialog >"$TEST_ROOT/mono-dialog-output"
	assert_equals "labctl instance-project"$'\n'"labctl stop $mono_ticket"$'\n'"labctl start $mono_ticket" "$(rg '^labctl ' "$LOG")"
	assert_equals "incus --project test-project snapshot list ${mono_ticket,,} --format json"$'\n'"incus --project test-project snapshot restore ${mono_ticket,,} Before-Fix" "$(rg '^incus ' "$LOG")"

	: >"$LOG"
	write_plan explicit "$mono_ticket"
	printf '11\n%s\n' "$mono_ticket" | run_dialog >"$TEST_ROOT/mono-dialog-output"
	assert_equals "labctl destroy $mono_ticket --yes" "$(rg '^labctl ' "$LOG")"
	[[ ! -e $DIALOG_PLAN ]] || fail 'delete left a monorepo control plan'
done

# Destroyed, unregistered, or malformed monorepo aliases never open a control pane.
for target in MULTI-13-MONO MULTI-99-MONO MULTI-10-MONO-extra MULTI-10-MONO-EXTRA; do
	: >"$LOG"
	if run_controller "$target"; then
		fail "ineligible monorepo target unexpectedly succeeded: $target"
	fi
	[[ ! -s $LOG ]] || fail "ineligible monorepo target invoked a command: $target"
done

# all omits destroyed and malformed records while retaining registry ticket order.
: >"$LOG"
run_controller all
PLAN_PATH=$(<"$PLAN_PATH_FILE")
assert_file_equals $'scope=all\nABC-123\nABC-124\nMULTI-10-MONO\nREVIEW-DEF-42\nREVIEW-PR-1' "$PLAN_PATH"
assert_equals 1 "$(rg -c '^herdr pane split ' "$LOG")" 'expected one focused pane split for all'

# Jira-scoped review and repo-qualified PR sandbox IDs are eligible explicitly.
: >"$LOG"
run_controller REVIEW-DEF-42
PLAN_PATH=$(<"$PLAN_PATH_FILE")
assert_file_equals $'scope=explicit\nREVIEW-DEF-42' "$PLAN_PATH"
: >"$LOG"
run_controller REVIEW-PR-1
PLAN_PATH=$(<"$PLAN_PATH_FILE")
assert_file_equals $'scope=explicit\nREVIEW-PR-1' "$PLAN_PATH"
: >"$LOG"
write_plan explicit REVIEW-PR-1
printf '2\n\n' | run_dialog
assert_equals 1 "$(rg -c '^labctl start REVIEW-PR-1$' "$LOG")"

# Invalid or duplicate targets fail before any Herdr pane mutation.
: >"$LOG"
if run_controller ABC-123,ABC-123,not-a-ticket; then
	fail 'invalid duplicate target list unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'invalid target list mutated Herdr or invoked a command'

# Empty CSV fields must fail before any Herdr pane split or dialog command.
: >"$LOG"
if run_controller 'ABC-123,'; then
	fail 'trailing empty CSV field unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'trailing empty CSV field split or ran a Herdr pane'

: >"$LOG"
if run_controller ',ABC-123'; then
	fail 'leading empty CSV field unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'leading empty CSV field split or ran a Herdr pane'

: >"$LOG"
if run_controller 'ABC-123,,ABC-124'; then
	fail 'adjacent empty CSV fields unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'adjacent empty CSV fields split or ran a Herdr pane'

# The removed operation argument is rejected before any Herdr pane mutation.
: >"$LOG"
if run_controller status ABC-123; then
	fail 'obsolete operation-and-target interface unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'obsolete operation-and-target interface split or ran a Herdr pane'

# Shell metacharacters remain one literal, invalid target and cannot run another command.
: >"$LOG"
injection_marker="$TEST_ROOT/injection-marker"
injection_target="ABC-123'; touch $injection_marker; #"
if run_controller "$injection_target"; then
	fail 'shell-metacharacter target unexpectedly succeeded'
fi
[[ ! -e $injection_marker ]] || fail 'shell-metacharacter target executed an injected command'
[[ ! -s $LOG ]] || fail 'shell-metacharacter target split or ran a Herdr pane'

# The invoking pane must be available and valid before a focused sibling can open.
: >"$LOG"
if TEST_PANE_ID='' run_controller ABC-123; then
	fail 'missing HERDR_PLUS_PANE_ID unexpectedly succeeded'
fi
[[ ! -s $LOG ]] || fail 'missing pane ID mutated Herdr or invoked a command'

# An option-shaped split response is rejected, but rollback treats it as a close target rather than a close option.
: >"$LOG"
plans_before=$(rg --files -g 'agent-sandbox-control.*' "$TEST_ROOT/state/herdr-spreader" | wc -l)
unsafe_pane_id='--all'
printf -v unsafe_split_response '{"result":{"pane":{"pane_id":"%s"}}}' "$unsafe_pane_id"
if TEST_SPLIT_RESPONSE="$unsafe_split_response" TEST_EXPECT_CLOSED_PANE="$unsafe_pane_id" run_controller ABC-123; then
	fail 'controller unexpectedly accepted an unsafe sandbox control pane ID'
fi
assert_equals 1 "$(rg -c '^herdr pane split ' "$LOG")" 'expected one focused pane split before response validation failure'
assert_equals 1 "$(rg -F -c "herdr pane close -- $unsafe_pane_id" "$LOG")" 'controller did not guard the option-shaped rollback pane ID'
assert_equals "$plans_before" "$(rg --files -g 'agent-sandbox-control.*' "$TEST_ROOT/state/herdr-spreader" | wc -l)" 'controller did not remove the response-validation-failed plan file'

# If queuing the dialog fails after a focused split, the controller closes only that new pane and removes its plan.
: >"$LOG"
if TEST_FAIL_PANE_RUN=true run_controller ABC-123; then
	fail 'controller unexpectedly succeeded when the dialog could not start'
fi
assert_equals 1 "$(rg -c '^herdr pane split ' "$LOG")" 'expected one focused pane split before pane-run failure'
assert_equals 1 "$(rg -c '^herdr pane run ' "$LOG")" 'expected one pane-run attempt'
assert_equals 1 "$(rg -c '^herdr pane close -- w1:p2$' "$LOG")" 'controller did not roll back the newly created pane'
PLAN_PATH=$(<"$PLAN_PATH_FILE")
[[ ! -e $PLAN_PATH ]] || fail 'controller did not remove the rolled-back plan file'

# Menu selection renders operational hints and status acts on every planned target without confirmation.
: >"$LOG"
DIALOG_OUTPUT="$TEST_ROOT/dialog-output"
write_plan explicit ABC-123 ABC-124
printf '1\n' | run_dialog >"$DIALOG_OUTPUT"
[[ ! -e $DIALOG_PLAN ]] || fail 'status dialog did not delete its plan'
rg -q '1\).*Status.*inspect' "$DIALOG_OUTPUT" || fail 'menu did not render the status hint'
rg -q '6\).*Pause.*memory' "$DIALOG_OUTPUT" || fail 'menu did not explain pause memory retention'
rg -q '7\).*Resume' "$DIALOG_OUTPUT" || fail 'menu did not render resume'
rg -q '8\).*snapshot' "$DIALOG_OUTPUT" || fail 'menu did not render the snapshot-create hint'
rg -q '9\).*snapshot' "$DIALOG_OUTPUT" || fail 'menu did not render the snapshot-restore hint'
assert_equals 2 "$(rg -c '^labctl status ' "$LOG")" 'status did not run once per target'
assert_equals 2 "$(rg -F -c "sg incus-admin -c $TEST_ROOT/home/.local/bin/labctl status" "$LOG")" 'status did not explicitly invoke the active labctl executable'
if rg -q '^labctl (start|stop) |^incus .*snapshot (create|restore) ' "$LOG"; then
	fail 'status ran a mutating command'
fi

# Start uses the menu and still requires an Enter confirmation before every selected target.
: >"$LOG"
write_plan explicit ABC-123 ABC-124
printf '2\n\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'start dialog did not delete its plan'
assert_equals 2 "$(rg -c '^labctl start ' "$LOG")" 'start did not run once per target'

# An all-scope lifecycle mutation visibly warns before its Enter confirmation.
: >"$LOG"
write_plan all ABC-123
printf '2\n\n' | run_dialog >"$DIALOG_OUTPUT"
[[ ! -e $DIALOG_PLAN ]] || fail 'all-scope dialog did not delete its plan'
warning_line=$(rg -n 'WARNING:.*all registered sandboxes' "$DIALOG_OUTPUT" | cut -d: -f1)
prompt_line=$(rg -n 'Press Enter to continue' "$DIALOG_OUTPUT" | cut -d: -f1)
[[ -n $warning_line && -n $prompt_line && $warning_line -lt $prompt_line ]] || fail 'all-scope warning was not visible before Enter confirmation'
assert_equals 1 "$(rg -c '^labctl start ' "$LOG")" 'all-scope start did not run after Enter confirmation'

# Menu cancellation performs no lifecycle or snapshot mutation and removes the trusted plan.
: >"$LOG"
write_plan explicit ABC-123
printf '12\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'cancelled dialog did not delete its plan'
if rg -q '^labctl (start|stop) |^incus .*snapshot (create|restore) ' "$LOG"; then
	fail 'menu cancel invoked a mutating command'
fi

# EOF before mutation confirmation is cancellation, rather than permission to proceed.
: >"$LOG"
write_plan explicit ABC-123
printf '3\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'EOF-cancelled dialog did not delete its plan'
if rg -q '^labctl (start|stop) |^incus .*snapshot (create|restore) ' "$LOG"; then
	fail 'EOF confirmation invoked a mutating command'
fi

# Restart continues independently: an earlier stop failure cannot skip a later ticket.
: >"$LOG"
write_plan explicit ABC-123 ABC-124
printf '4\n\n' | TEST_FAIL_STOP_FOR=ABC-123 run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'restart dialog did not delete its plan'
assert_equals 2 "$(rg -c '^labctl stop ' "$LOG")" 'restart did not stop every target'
assert_equals 2 "$(rg -c '^labctl start ' "$LOG")" 'restart did not start every target'

# Pause/resume delegate once per target, without stop/start or snapshot side effects.
for operation_spec in '6 pause' '7 resume'; do
	read -r selection action <<<"$operation_spec"
	: >"$LOG"
	write_plan explicit ABC-123 ABC-124
	printf '%s\n\n' "$selection" | run_dialog >"$DIALOG_OUTPUT"
	[[ ! -e $DIALOG_PLAN ]] || fail "$action left its plan"
	assert_equals 1 "$(rg -c "^labctl $action ABC-123$" "$LOG")"
	assert_equals 1 "$(rg -c "^labctl $action ABC-124$" "$LOG")"
	assert_equals 2 "$(rg -c '^labctl ' "$LOG")" "$action invoked an unrelated lifecycle hook"
	rg -q 'Summary: all selected lifecycle actions completed successfully' "$DIALOG_OUTPUT" || fail "$action success summary was absent"

	# EOF, Escape and nonempty confirmation must not authorize either action.
	for confirmation in eof escape nonempty; do
		: >"$LOG"
		write_plan explicit ABC-123
		case $confirmation in
		eof) printf '%s\n' "$selection" ;;
		escape) printf '%s\n\e\n' "$selection" ;;
		nonempty) printf '%s\nno\n' "$selection" ;;
		esac | run_dialog >"$DIALOG_OUTPUT"
		[[ ! -s $LOG ]] || fail "$action ran without Enter confirmation"
	done

	# all keeps the fleet warning before confirmation.
	: >"$LOG"
	write_plan all ABC-123 ABC-124
	printf '%s\n\n' "$selection" | run_dialog >"$DIALOG_OUTPUT"
	warning_line=$(rg -n 'WARNING:.*all registered sandboxes' "$DIALOG_OUTPUT" | cut -d: -f1)
	prompt_line=$(rg -n 'Press Enter to continue' "$DIALOG_OUTPUT" | cut -d: -f1)
	[[ -n $warning_line && -n $prompt_line && $warning_line -lt $prompt_line ]] || fail "$action omitted the fleet warning"
	assert_equals 2 "$(rg -c "^labctl $action " "$LOG")"

	# One target's failure must not skip the next, and must reach shared logs.
	: >"$LOG"
	write_plan explicit ABC-123 ABC-124
	printf '%s\n\n' "$selection" | TEST_FAIL_ACTION="$action" TEST_FAIL_ACTION_FOR=ABC-123 run_dialog >"$DIALOG_OUTPUT" 2>&1
	assert_equals 2 "$(rg -c "^labctl $action " "$LOG")"
	rg -Fq 'Summary: 1 lifecycle action(s) failed' "$DIALOG_OUTPUT" || fail "$action failure was not summarized"
	rg -q "Sandbox Control: $action ABC-123" "$TEST_ROOT/state/herdr/action-errors/"*.json || fail "$action failure was not captured"

	# Eligibility is checked again immediately before invoking the backend.
	: >"$LOG"
	write_plan explicit ABC-999
	printf '%s\n\n' "$selection" | run_dialog >"$DIALOG_OUTPUT"
	[[ ! -s $LOG ]] || fail "$action invoked the backend for a destroyed target"
done

# Snapshot creation accepts a conservative Incus-safe name after explicit confirmation.
: >"$LOG"
write_plan explicit ABC-123
printf '8\nrelease_2026.10-rc1\n\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'snapshot-create dialog did not delete its plan'
assert_equals 1 "$(rg -c '^incus --project test-project snapshot create abc-123 release_2026.10-rc1$' "$LOG")" 'snapshot create did not use the selected safe name'
if rg -q '^labctl (start|stop) ' "$LOG"; then
	fail 'snapshot create changed lifecycle state'
fi

# Review IDs are normalized too, but the operator's snapshot name is preserved.
: >"$LOG"
write_plan explicit REVIEW-PR-1
printf '8\nBefore-Fix\n\n' | run_dialog >"$DIALOG_OUTPUT"
assert_equals 1 "$(rg -c '^incus --project test-project snapshot create review-pr-1 Before-Fix$' "$LOG")" 'review snapshot did not normalize only the instance name'
rg -Fq 'snapshot-create REVIEW-PR-1/Before-Fix: succeeded' "$DIALOG_OUTPUT" || fail 'snapshot result lost its display ticket or snapshot name'

# Snapshot creation rejects unsafe names before constructing an Incus command.
: >"$LOG"
write_plan explicit ABC-123
printf '8\nbad name; rm -rf /\n' | run_dialog
[[ ! -e $DIALOG_PLAN ]] || fail 'invalid snapshot-name dialog did not delete its plan'
if rg -q '^incus |^labctl (start|stop) ' "$LOG"; then
	fail 'invalid snapshot name ran a state-changing command'
fi

# Snapshot operations reject multi-target plans before prompting or changing a sandbox.
: >"$LOG"
write_plan explicit ABC-123 ABC-124
printf '8\n' | run_dialog >"$DIALOG_OUTPUT"
rg -q 'exactly one sandbox target' "$DIALOG_OUTPUT" || fail 'multi-target snapshot request did not explain its restriction'
if rg -q '^incus |^labctl (start|stop) ' "$LOG"; then
	fail 'multi-target snapshot request changed a sandbox'
fi

# Snapshot creation never treats an all-scope plan with one eligible target as a one-target request.
: >"$LOG"
write_plan all ABC-123
printf '8\ntrue\n\n' | run_dialog >"$DIALOG_OUTPUT"
rg -q 'exactly one sandbox target' "$DIALOG_OUTPUT" || fail 'all-scope snapshot-create did not explain its restriction'
[[ ! -s $LOG ]] || fail 'all-scope snapshot-create invoked a sandbox command'

# Snapshot restore likewise rejects an all-scope plan before looking up its project or listing snapshots.
: >"$LOG"
write_plan all ABC-123
printf '9\n' | run_dialog >"$DIALOG_OUTPUT"
rg -q 'exactly one sandbox target' "$DIALOG_OUTPUT" || fail 'all-scope snapshot-restore did not explain its restriction'
[[ ! -s $LOG ]] || fail 'all-scope snapshot-restore invoked a sandbox command'

# Restore renders Incus JSON names and timestamps, then stops, restores, and starts in order.
: >"$LOG"
export TEST_SNAPSHOT_JSON='[{"name":"before-upgrade","created_at":"2026-10-22T12:30:00Z"},{"name":"after-upgrade","created_at":"2026-10-23T12:30:00Z"}]'
write_plan explicit ABC-123
printf '9\n2\n\n' | run_dialog >"$DIALOG_OUTPUT"
unset TEST_SNAPSHOT_JSON
[[ ! -e $DIALOG_PLAN ]] || fail 'snapshot-restore dialog did not delete its plan'
rg -q 'before-upgrade.*2026-10-22T12:30:00Z' "$DIALOG_OUTPUT" || fail 'restore menu did not show the first snapshot timestamp'
rg -q 'after-upgrade.*2026-10-23T12:30:00Z' "$DIALOG_OUTPUT" || fail 'restore menu did not show the second snapshot timestamp'
assert_equals 1 "$(rg -c '^incus --project test-project snapshot list abc-123 --format json$' "$LOG")" 'restore did not list snapshots on the normalized instance'
stop_line=$(rg -n '^labctl stop ABC-123$' "$LOG" | cut -d: -f1)
restore_line=$(rg -n '^incus --project test-project snapshot restore abc-123 after-upgrade$' "$LOG" | cut -d: -f1)
start_line=$(rg -n '^labctl start ABC-123$' "$LOG" | cut -d: -f1)
[[ -n $stop_line && -n $restore_line && -n $start_line && $stop_line -lt $restore_line && $restore_line -lt $start_line ]] || fail 'restore did not run stop, Incus restore, then start in order'

# An overflowing restore selection cancels rather than wrapping to a listed snapshot.
: >"$LOG"
export TEST_SNAPSHOT_JSON='[{"name":"before-upgrade","created_at":"2026-10-22T12:30:00Z"},{"name":"after-upgrade","created_at":"2026-10-23T12:30:00Z"}]'
write_plan explicit ABC-123
printf '9\n18446744073709551617\n\n' | run_dialog >"$DIALOG_OUTPUT"
unset TEST_SNAPSHOT_JSON
[[ ! -e $DIALOG_PLAN ]] || fail 'overflow-selection dialog did not delete its plan'
rg -Fq 'Cancelled. Select a listed snapshot number.' "$DIALOG_OUTPUT" || fail 'overflowing snapshot selection was not cancelled'
if rg -q '^labctl (start|stop) |^incus .*snapshot restore ' "$LOG"; then
	fail 'overflowing snapshot selection changed a sandbox'
fi

# An empty snapshot list clearly declines restore without lifecycle changes.
: >"$LOG"
export TEST_SNAPSHOT_JSON='[]'
write_plan explicit ABC-123
printf '9\n' | run_dialog >"$DIALOG_OUTPUT"
unset TEST_SNAPSHOT_JSON
rg -q 'No snapshots are available' "$DIALOG_OUTPUT" || fail 'empty snapshot list was not reported'
if rg -q '^incus .*snapshot restore |^labctl (start|stop) ' "$LOG"; then
	fail 'empty snapshot list changed a sandbox'
fi

# A malformed snapshot-list response likewise does not offer or run a restore.
: >"$LOG"
export TEST_SNAPSHOT_JSON='not-json'
write_plan explicit ABC-123
printf '9\n' | run_dialog >"$DIALOG_OUTPUT"
unset TEST_SNAPSHOT_JSON
if rg -q '^incus .*snapshot restore |^labctl (start|stop) ' "$LOG"; then
	fail 'malformed snapshot list changed a sandbox'
fi

# A failed stop blocks both Incus restore and start.
: >"$LOG"
export TEST_SNAPSHOT_JSON='[{"name":"before-upgrade","created_at":"2026-10-22T12:30:00Z"}]'
write_plan explicit ABC-123
printf '9\n1\n\n' | TEST_FAIL_STOP_FOR=ABC-123 run_dialog
unset TEST_SNAPSHOT_JSON
if rg -q '^incus .*snapshot restore |^labctl start ' "$LOG"; then
	fail 'restore continued after labctl stop failed'
fi

# A failed Incus restore must never restart the sandbox.
: >"$LOG"
export TEST_SNAPSHOT_JSON='[{"name":"before-upgrade","created_at":"2026-10-22T12:30:00Z"}]'
write_plan explicit ABC-123
printf '9\n1\n\n' | TEST_FAIL_INCUS_ACTION=restore run_dialog
unset TEST_SNAPSHOT_JSON
assert_equals 1 "$(rg -c '^labctl stop ABC-123$' "$LOG")" 'restore failure did not first stop the sandbox'
assert_equals 1 "$(rg -c '^incus --project test-project snapshot restore abc-123 before-upgrade$' "$LOG")" 'restore failure did not invoke Incus restore'
if rg -q '^labctl start ' "$LOG"; then
	fail 'restore failure restarted the sandbox'
fi
# Lifecycle and snapshot failures in the separate dialog must reach shared logs.
rg -q 'Sandbox Control: stop ABC-123' "$TEST_ROOT/state/herdr/action-errors/"*.json || fail 'lifecycle failure was not reported'
rg -q 'Sandbox Control: snapshot restore ABC-123' "$TEST_ROOT/state/herdr/action-errors/"*.json || fail 'snapshot failure was not reported'
python3 - "$TEST_ROOT/state/herdr/action-errors" <<'EOF_INPUTS'
import json, pathlib, sys
metadata = [json.loads(p.read_text()) for p in pathlib.Path(sys.argv[1]).glob('*.json')]
restore = next(item for item in metadata if item['name'] == 'Sandbox Control: snapshot restore ABC-123')
assert ['Selection: ', '9'] in restore['inputs'], restore
assert ['Select a snapshot number: ', '1'] in restore['inputs'], restore
EOF_INPUTS
rg -q 'Error: fixture lifecycle failure ABC-123' "$TEST_ROOT/state/herdr/action-errors/"*.log || fail 'lifecycle failure output was not retained'
logs_before=$(find "$TEST_ROOT/state/herdr/action-errors" -name '*.json' | wc -l)
write_plan explicit ABC-123
printf '12\n' | run_dialog >"$TEST_ROOT/cancel-output" 2>&1
logs_after=$(find "$TEST_ROOT/state/herdr/action-errors" -name '*.json' | wc -l)
assert_equals "$logs_before" "$logs_after" 'normal cancellation generated an error notification'
# Delete delegates exactly one confirmed target to labctl, not workspace cleanup.
: >"$LOG"
write_plan explicit ABC-123
printf '11\nABC-123\n' | run_dialog >"$DIALOG_OUTPUT" || fail 'Delete sandbox operation is unavailable or failed'
[[ ! -e $DIALOG_PLAN ]] || fail 'delete dialog did not remove its plan'
rg -q '10\).*Recreate sandbox' "$DIALOG_OUTPUT" || fail 'menu did not expose Recreate sandbox'
rg -q '11\).*Delete sandbox' "$DIALOG_OUTPUT" || fail 'menu did not expose Delete sandbox'
assert_equals '  12) Cancel — make no changes' "$(rg '^  [0-9]+\)' "$DIALOG_OUTPUT" | tail -n 1)" 'Cancel was not the last menu option'
rg -q 'container-local data and snapshots' "$DIALOG_OUTPUT" || fail 'delete did not warn about data loss'
rg -q 'host workspace.*retained' "$DIALOG_OUTPUT" || fail 'delete did not explain workspace preservation'
assert_equals 1 "$(rg -c '^labctl destroy ABC-123 --yes$' "$LOG")" 'delete did not pass the explicit confirmation flag once'
assert_equals 1 "$(rg -c '^labctl ' "$LOG")" 'delete invoked another labctl action such as workspace cleanup'
rg -q 'destroy ABC-123: succeeded' "$DIALOG_OUTPUT" || fail 'delete success was not reported'
rg -q 'Summary: all selected lifecycle actions completed successfully' "$DIALOG_OUTPUT" || fail 'delete success summary was absent'

# Blank, different-ticket, lowercase, Escape, injected, and EOF confirmations cancel.
for confirmation in '' ABC-124 abc-123 $'\e' 'ABC-123; touch /tmp/should-not-exist'; do
	: >"$LOG"
	write_plan explicit ABC-123
	printf '11\n%s\n' "$confirmation" | run_dialog >"$DIALOG_OUTPUT"
	[[ ! -s $LOG ]] || fail 'nonmatching delete confirmation invoked a command'
	[[ ! -e $DIALOG_PLAN ]] || fail 'cancelled delete left its plan'
	rg -q 'Cancelled' "$DIALOG_OUTPUT" || fail 'delete cancellation was not reported'
done
: >"$LOG"
write_plan explicit ABC-123
printf '11\n' | run_dialog >"$DIALOG_OUTPUT"
[[ ! -s $LOG ]] || fail 'EOF delete confirmation invoked a command'
[[ ! -e $DIALOG_PLAN ]] || fail 'EOF delete confirmation left its plan'

# Bulk deletion is prohibited, even with only one target in an all-scope plan.
for scope in explicit all; do
	: >"$LOG"
	if [[ $scope == explicit ]]; then
		write_plan explicit ABC-123 ABC-124
	else
		write_plan all ABC-123
	fi
	printf '11\n' | run_dialog >"$DIALOG_OUTPUT"
	[[ ! -s $LOG ]] || fail 'bulk delete invoked a command'
	rg -q 'exactly one.*explicitly' "$DIALOG_OUTPUT" || fail 'bulk delete restriction was not explained'
	if rg -q 'Type .* to confirm deletion' "$DIALOG_OUTPUT"; then
		fail 'bulk delete prompted for confirmation instead of rejecting the scope'
	fi
done

# Eligibility must still hold when deletion reaches the backend.
: >"$LOG"
write_plan explicit ABC-999
printf '11\nABC-999\n' | run_dialog >"$DIALOG_OUTPUT"
[[ ! -s $LOG ]] || fail 'delete invoked a command for a destroyed target'
rg -q 'no longer eligible' "$DIALOG_OUTPUT" || fail 'stale delete target was not reported'

# Failed deletion is surfaced in the dialog and shared action-error capture.
: >"$LOG"
write_plan explicit ABC-123
printf '11\nABC-123\n' | TEST_FAIL_DESTROY=true run_dialog >"$DIALOG_OUTPUT" 2>&1
assert_equals 1 "$(rg -c '^labctl destroy ABC-123 --yes$' "$LOG")" 'failed delete was not attempted exactly once'
assert_equals 1 "$(rg -c '^labctl ' "$LOG")" 'failed delete continued with another action'
rg -q 'destroy ABC-123: FAILED' "$DIALOG_OUTPUT" || fail 'delete failure was not reported'
rg -q 'Summary: 1 lifecycle action.*failed' "$DIALOG_OUTPUT" || fail 'delete failure summary was absent'
rg -q 'Sandbox Control: destroy ABC-123' "$TEST_ROOT/state/herdr/action-errors/"*.json || fail 'delete failure was not captured'
rg -q 'fixture destroy failure' "$TEST_ROOT/state/herdr/action-errors/"*.log || fail 'delete failure output was not retained'

# A single destroyed sandbox whose retained host workspace still exists is eligible
# for explicit Sandbox Control so the user can recreate just the sandbox container.
# Match real labctl state where mount_roots.workspace is lowercase while the host
# directory on disk uses uppercase ticket casing.
RETAINED_WS_DISK="$TEST_ROOT/retained-ws/REVIEW-NVO-21846"
RETAINED_WS_RECORDED="$TEST_ROOT/retained-ws/review-nvo-21846"
ACTIVE_WS="$TEST_ROOT/retained-ws/ABC-123"
mkdir -p "$RETAINED_WS_DISK" "$ACTIVE_WS"
jq --arg ws "$RETAINED_WS_RECORDED" --arg active_ws "$TEST_ROOT/retained-ws/abc-123" \
	'.sandboxes["review-nvo-21846"] = {"status": "destroyed", "mount_roots": {"workspace": $ws}} | .sandboxes["abc-123"].mount_roots = {"workspace": $active_ws}' \
	"$TEST_ROOT/state/labctl/sandboxes.json" >"$TEST_ROOT/state/labctl/sandboxes.json.tmp"
mv "$TEST_ROOT/state/labctl/sandboxes.json.tmp" "$TEST_ROOT/state/labctl/sandboxes.json"

: >"$LOG"
run_controller REVIEW-NVO-21846
PLAN_PATH=$(<"$PLAN_PATH_FILE")
assert_file_equals $'scope=explicit\nREVIEW-NVO-21846' "$PLAN_PATH"

# Multi-target explicit lists and "all" still reject/omit destroyed targets.
: >"$LOG"
if run_controller ABC-123,REVIEW-NVO-21846; then
	fail 'multi-target controller unexpectedly accepted a destroyed target'
fi
[[ ! -s $LOG ]] || fail 'multi-target destroyed rejection invoked a command'
: >"$LOG"
run_controller all
PLAN_PATH=$(<"$PLAN_PATH_FILE")
if rg -q '^REVIEW-NVO-21846$' "$PLAN_PATH"; then
	fail 'all scope unexpectedly included a destroyed target'
fi

# Recreating a destroyed target runs full bootstrap and attaches Build panes without destroy.
: >"$LOG"
write_plan explicit REVIEW-NVO-21846
printf '10\n\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1 || fail 'Recreate destroyed sandbox failed'
assert_equals $'recreate REVIEW-NVO-21846\nattach REVIEW-NVO-21846' "$(rg '^(labctl|recreate|attach) ' "$LOG")"
rg -q 'recreate REVIEW-NVO-21846: succeeded' "$DIALOG_OUTPUT" || fail 'recreate success was not reported'
rg -q 'attach REVIEW-NVO-21846: succeeded' "$DIALOG_OUTPUT" || fail 'recreate attach success was not reported'
rg -q 'Summary: all selected lifecycle actions completed successfully' "$DIALOG_OUTPUT" || fail 'recreate summary was absent'

# Recreating an active target requires ticket confirmation, destroys first, then recreates and attaches.
: >"$LOG"
write_plan explicit ABC-123
printf '10\nABC-123\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1 || fail 'Recreate active sandbox failed'
assert_equals $'labctl destroy ABC-123 --yes\nrecreate ABC-123\nattach ABC-123' "$(rg '^(labctl|recreate|attach) ' "$LOG")"

# Wrong confirmation cancels active recreate without running any command.
: >"$LOG"
write_plan explicit ABC-123
printf '10\nwrong\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1
[[ ! -s $LOG ]] || fail 'cancelled recreate invoked a command'
rg -q 'Cancelled' "$DIALOG_OUTPUT" || fail 'recreate cancellation was not reported'

# Bulk recreation is prohibited.
for scope in explicit all; do
	: >"$LOG"
	if [[ $scope == explicit ]]; then
		write_plan explicit ABC-123 ABC-124
	else
		write_plan all ABC-123
	fi
	printf '10\n' | run_dialog >"$DIALOG_OUTPUT" 2>&1
	[[ ! -s $LOG ]] || fail 'bulk recreate invoked a command'
	rg -q 'exactly one.*explicitly' "$DIALOG_OUTPUT" || fail 'bulk recreate restriction was not explained'
done

# Failed destroy aborts recreate; failed recreate aborts attach.
: >"$LOG"
write_plan explicit ABC-123
printf '10\nABC-123\n' | TEST_FAIL_DESTROY=true run_dialog >"$DIALOG_OUTPUT" 2>&1
assert_equals 'labctl destroy ABC-123 --yes' "$(rg '^(labctl|recreate|attach) ' "$LOG")"
rg -q 'recreate ABC-123: FAILED' "$DIALOG_OUTPUT" || fail 'failed destroy did not report recreate failure'

: >"$LOG"
write_plan explicit REVIEW-NVO-21846
printf '10\n\n' | TEST_FAIL_RECREATE_FOR=REVIEW-NVO-21846 run_dialog >"$DIALOG_OUTPUT" 2>&1
assert_equals 'recreate REVIEW-NVO-21846' "$(rg '^(labctl|recreate|attach) ' "$LOG")"
rg -q 'recreate REVIEW-NVO-21846: FAILED' "$DIALOG_OUTPUT" || fail 'failed recreate was not reported'

# The unified Herdr-plus action invokes the controller with only the target form value.
assert_file_equals $'name = "Agent Sandbox: Control"\ntype = "form"\ncommand = "bash ~/.config/herdr-spreader/action-bootstrap.sh --scope sandbox-menu -- python3 ~/.config/herdr-spreader/herdr-action-errors.py run --name \'Agent Sandbox: Control\' -- bash ~/.config/herdr-spreader/agent-sandbox-control.sh"\n\n[form]\nprompt = "Sandbox target (ticket, comma-separated tickets, or all; choose lifecycle, snapshot, or single-target deletion next)"\nplaceholder = "ABC-123,ABC-124 or all"' "$QUICK_ACTION"

printf '%s\n' 'PASS: agent-sandbox-control'
