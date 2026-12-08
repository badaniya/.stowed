#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "$repo_root/incus/.local/lib/labctl/common.sh"
source "$repo_root/incus/.local/lib/labctl/incus.sh"

temp_dir=$(mktemp -d)
trap 'rm -rf -- "$temp_dir"' EXIT
trace=$temp_dir/trace

# Stub the Incus and stack boundaries: never contact a live sandbox.
labctl_incus_instance_query() {
  printf 'query:%s\n' "$1" >>"$trace"
  [[ $query_status == 0 ]] || return "$query_status"
  printf '{"status":"%s"}\n' "$instance_status"
}
labctl_stack_down() {
  printf 'stack-down:%s\n' "$1" >>"$trace"
  return "$hook_status"
}
labctl_run() {
  printf '%s\n' "$*" >>"$trace"
  # Match Incus: attempting to stop an already-stopped instance fails.
  [[ $instance_status != Stopped || $LABCTL_DRY_RUN == true ]] || return 1
  return "$stop_status"
}

run_case() {
  local name=$1 expected_status=$2 expected_trace=$3 actual_status=0
  : >"$trace"
  labctl_incus_stop review-test-123 /workspace || actual_status=$?
  if [[ $actual_status != "$expected_status" || $(<"$trace") != "$expected_trace" ]]; then
    printf 'FAIL: %s (status %s, expected %s)\ntrace:\n%s\n' \
      "$name" "$actual_status" "$expected_status" "$(<"$trace")" >&2
    exit 1
  fi
  printf 'PASS: %s\n' "$name"
}

LABCTL_DRY_RUN=false
query_status=0
hook_status=0
stop_status=0
instance_status=Stopped
run_case 'already stopped skips guest hook and stop' 0 'query:review-test-123'

instance_status=Running
running_trace=$'query:review-test-123\nstack-down:review-test-123\nincus stop review-test-123'
run_case 'running instance shuts down normally' 0 "$running_trace"

hook_status=1
run_case 'failed guest hook still attempts graceful stop' 0 "$running_trace"

hook_status=0
stop_status=17
run_case 'real stop failure is propagated' 17 "$running_trace"

stop_status=0
query_status=1
run_case 'inspection failure does not proceed' 1 'query:review-test-123'

LABCTL_DRY_RUN=true
instance_status=Stopped
run_case 'dry run does not inspect live instance' 0 $'stack-down:review-test-123\nincus stop review-test-123'
