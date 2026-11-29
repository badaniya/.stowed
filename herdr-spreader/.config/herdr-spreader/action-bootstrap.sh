#!/usr/bin/env bash
# Shared interpreter front door; all setup/launch output stays in the existing error runner.
set -euo pipefail
scope=''
check=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --scope) [[ $# -ge 2 ]] || exit 2; scope=$2; shift 2 ;;
    --check) check=true; shift ;;
    --) shift; break ;;
    *) printf 'action-bootstrap: usage: --scope ID [--check] -- COMMAND...\n' >&2; exit 2 ;;
  esac
done
[[ -n $scope ]] || { printf 'action-bootstrap: an explicit scope is required\n' >&2; exit 2; }
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  printf 'action-bootstrap: Python 3.11+ is required. Install the OS prerequisite with explicit consent; no action was launched.\n' >&2
  exit 127
fi
source_dir=${BASH_SOURCE[0]%/*}
if $check; then
  root=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve().parents[3])' "${BASH_SOURCE[0]}")
  exec python3 "$root/scripts/action-tools.py" --scope "$scope" --check
fi
[[ $# -gt 0 ]] || { printf 'action-bootstrap: missing command\n' >&2; exit 2; }
if [[ $# -ge 3 && $1 == python3 && ${2##*/} == herdr-action-errors.py && $3 == run ]]; then
  runner=$2
  shift 3
  exec python3 "$runner" run --bootstrap-scope "$scope" "$@"
fi
exec python3 "$source_dir/herdr-action-errors.py" run --bootstrap-scope "$scope" --name 'Scoped action' -- "$@"
