#!/usr/bin/env bash
# Open a PR review + agent sandbox for the monorepo (MONOREPO_NAME).
# Usage: monorepo-review-sandbox.sh '<branch>'
# The worktree is ~/workspace/<owner>/REVIEW-<JIRA|PR-#> checked out on the PR branch
# (tracking origin/<branch>; no private branch). Also sourced by the mono sandbox
# coordinator for review_create_tabs.

review_error() {
  printf 'Error: %s\n' "$*" >&2
  return 1
}

# Probe before entering the TUI: never redirect tuicr terminal I/O to detect a
# startup error. Only GitHub diff-size failures switch away from PR mode.
review_tuicr() (
  set -euo pipefail
  local work_gh="$HOME/.local/bin/gh-work" errors status metadata base head merge_base
  if [[ $# -ne 2 || $1 != pr || ! $2 =~ ^[1-9][0-9]*$ ]]; then
    exec tuicr "$@"
  fi
  errors=$(mktemp) || return 1
  trap 'rm -f -- "$errors"' EXIT
  if "$work_gh" pr diff "$2" --color never >/dev/null 2>"$errors"; then
    rm -f -- "$errors"
    trap - EXIT
    exec tuicr "$@"
  else
    status=$?
  fi
  if ! rg -q 'diff exceeded the maximum number of lines|diff too_large' "$errors"; then
    cat "$errors" >&2
    return "$status"
  fi
  printf 'Info: GitHub diff limit reached; loading the PR commit range from local Git.\n' >&2
  metadata=$("$work_gh" pr view "$2" --json baseRefOid,headRefOid) || return 1
  base=$(jq -er '.baseRefOid' <<<"$metadata") || return 1
  head=$(jq -er '.headRefOid' <<<"$metadata") || return 1
  [[ $base =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ && $head =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || {
    review_error 'PR metadata did not contain valid commit IDs'
    return 1
  }
  if ! git cat-file -e "$base^{commit}" 2>/dev/null || ! git cat-file -e "$head^{commit}" 2>/dev/null; then
    # Fetch objects only: do not checkout/reset, update branches, or persist auth.
    git -c http.extraheader= -c http.https://github.com/.extraheader= \
      -c credential.helper= -c "credential.helper=!\"$work_gh\" auth git-credential" \
      fetch --no-tags --no-write-fetch-head origin "$base" "$head" || return 1
  fi
  merge_base=$(git merge-base "$base" "$head") || {
    review_error 'could not resolve the PR merge base; check shallow history or fetch availability'
    return 1
  }
  printf 'Warn: Local revision review is not the PR-linked session; PR comments/checks/submission may be unavailable.\n' >&2
  printf 'Info: Reviewing %s..%s (excludes working-tree changes).\n' "$merge_base" "$head" >&2
  rm -f -- "$errors"
  trap - EXIT
  exec tuicr --revisions "$merge_base..$head"
)

# gh calls use the shared work wrapper. tuicr needs the same credential in its
# own process environment; never embed it in a pane command or native gh config.
review_tool_exec() {
  set +x
  local tool=${1:-} reference token
  [[ $tool == tuicr ]] || { review_error 'unsupported review tool'; return 1; }
  shift
  reference=$(python3 - <<'PY'
from pathlib import Path
import json,os,re,stat
with (Path.home()/'.private_gh_accounts.json').open() as stream:
    info=os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise SystemExit('Unsafe private account references')
    account=json.load(stream)['work']
reference=account['secret']
if account['host']!='github.com' or not isinstance(reference,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/_.-]*',reference) or '..' in reference:
    raise SystemExit('Invalid work account reference')
print(reference)
PY
  ) || return 1
  unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
  token=$("$HOME/.local/bin/pass-unlocked" show "$reference" 2>/dev/null) || { review_error 'pass could not retrieve the work credential'; return 1; }
  [[ -n $token && ${#token} -le 8192 && ! $token =~ [[:space:]] ]] || { review_error 'invalid work credential'; return 1; }
  GH_TOKEN=$token GH_HOST=github.com review_tuicr "$@"
}

# JSON is valid YAML: reuse the shared Stow config without a second YAML parser.
review_dash_config() {
  local branch=$1 destination=$2 root base temporary
  [[ ! -L $destination ]] || { review_error 'refusing a symlink dashboard config'; return 1; }
  root=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../.." && pwd -P) || return 1
  base="$root/gh-dash/.config/gh-dash/config.yml"
  temporary=$(mktemp "${destination}.XXXXXX") || return 1
  if ! jq -e --arg branch "$branch" '
    if type != "object" or (.theme.colors.text.primary | type) != "string"
       or (.theme.colors.background.selected | type) != "string" then
      error("shared dashboard theme is missing or invalid")
    else .prSections = [{title: $branch, filters: ("is:pr head:" + $branch)}] end
  ' "$base" >"$temporary"; then
    rm -f -- "$temporary"
    review_error 'could not generate the themed dashboard config'
    return 1
  fi
  mv -f -- "$temporary" "$destination"
}

review_create_tabs() {
  local workspace=$1 agent_tab=$2 agent_pane=$3 project=$4 state=$5 key=$6 jira=$7
  local tab_json pane split_json split_pane command dash_config jira_keys jira_count jira_jql
  local work_gh="$HOME/.local/bin/gh-work" review_script="$HOME/.config/herdr-spreader/monorepo-review-sandbox.sh"
  dash_config="$state/${key}.gh-dash.yml"
  review_dash_config "$REVIEW_BRANCH" "$dash_config" || return 1
  herdr tab rename "$agent_tab" '1 - Agent'
  # Explicit review-launch consent; do not persist or broaden project trust.
  printf -v command 'cd %q && pi --approve' "$project"
  herdr pane run "$agent_pane" "$command"

  if [[ ${REVIEW_JIRA_AVAILABLE:-false} == true ]]; then
    tab_json=$(herdr tab create --workspace "$workspace" --cwd "$project" --label '2 - JIRA/PR' --no-focus)
    pane=$(jq -er '.result.root_pane.pane_id' <<<"$tab_json")
    jira_keys=${REVIEW_JIRA_KEYS_JSON:-}
    [[ -n $jira_keys ]] || jira_keys=$(jq -cn --arg key "$jira" '[$key]')
    jq -e 'type == "array" and length > 0 and all(.[]; type == "string" and test("^[A-Z][A-Z0-9]+-[0-9]+$"))' >/dev/null <<<"$jira_keys" || return 1
    jira_count=$(jq 'length' <<<"$jira_keys")
    if ((jira_count == 1)); then
      printf -v command '%q issue view %q' "$HOME/.local/bin/jira-work" "$(jq -r '.[0]' <<<"$jira_keys")"
    else
      jira_jql=$(jq -r '"project IS NOT EMPTY AND key in (" + (map(@json) | join(",")) + ")"' <<<"$jira_keys")
      printf -v command '%q issue list --jql %q' "$HOME/.local/bin/jira-work" "$jira_jql"
    fi
    herdr pane run "$pane" "$command"
  else
    tab_json=$(herdr tab create --workspace "$workspace" --cwd "$project" --label '2 - PR' --no-focus)
    pane=$(jq -er '.result.root_pane.pane_id' <<<"$tab_json")
  fi
  split_json=$(herdr pane split "$pane" --direction right --ratio 0.5 --cwd "$project" --no-focus)
  split_pane=$(jq -er '.result.pane.pane_id' <<<"$split_json")
  printf -v command '%q dash --config %q' "$work_gh" "$dash_config"
  herdr pane run "$split_pane" "$command"

  tab_json=$(herdr tab create --workspace "$workspace" --cwd "$project" --label '3 - Diff' --no-focus)
  pane=$(jq -er '.result.root_pane.pane_id' <<<"$tab_json")
  printf -v command 'bash %q --tool tuicr pr %q' "$review_script" "$REVIEW_PR_NUMBER"
  herdr pane run "$pane" "$command"
  split_json=$(herdr pane split "$pane" --direction down --ratio 0.5 --cwd "$project" --no-focus)
  split_pane=$(jq -er '.result.pane.pane_id' <<<"$split_json")
  # shellcheck disable=SC2016 # Expanded by the pane's shell at runtime.
  printf -v command 'bash -c %q _ %q %q' \
    'errors=$(mktemp) || exit 1
trap "rm -f -- \"$errors\"" EXIT
if ! names=$("$2" pr diff "$1" --name-only 2>"$errors"); then
  error=$(<"$errors")
  if [[ $error != *"diff exceeded the maximum number of lines"* && $error != *"diff too_large"* ]]; then
    printf "%s\n" "$error" >&2
    exit 1
  fi
  printf "Diff exceeds GitHub limits; fetching filenames via the files API instead.\n" >&2
  names=$("$2" api --paginate "repos/{owner}/{repo}/pulls/$1/files?per_page=100" --jq ".[].filename") || exit 1
  if [[ -n $names ]]; then
    mapfile -t files <<< "$names"
    if ((${#files[@]} >= 3000)); then
      printf "Files API may be truncated at 3000 files; use a local git diff instead.\n" >&2
      exit 1
    fi
  fi
fi
[[ -n $names ]] || { printf "No changed files returned.\n" >&2; exit 1; }
mapfile -t files <<< "$names"
rm -f -- "$errors"
trap - EXIT
exec nvim -- "${files[@]}"' "$REVIEW_PR_NUMBER" "$work_gh"
  herdr pane run "$split_pane" "$command"
}

review_main() {
  local -a input
  if (($# == 1)); then read -r -a input <<<"$1"; else input=("$@"); fi
  ((${#input[@]} == 1)) || {
    review_error 'Usage: monorepo-review-sandbox.sh <branch>'
    return 1
  }
  # shellcheck source=/dev/null
  source "$HOME/.config/herdr-spreader/private-env.sh"
  REVIEW_REPO=$(monorepo_name) || return 1
  export REVIEW_BRANCH=${input[0]#origin/} REVIEW_REPO
  git check-ref-format --branch "$REVIEW_BRANCH" >/dev/null || {
    review_error 'invalid review branch'
    return 1
  }
  local jira='' jira_json='' jira_title='' key root bare pr_json base state
  if [[ $REVIEW_BRANCH =~ ([A-Z][A-Z0-9]+-[0-9]+) ]]; then
    jira=${BASH_REMATCH[1]}
  fi
  root=${WS_ROOT:-"$HOME/workspace/${WS_OWNER:-${USER:?}}"}
  root=$(cd "$root" && pwd -P) || return 1
  export WS_ROOT=$root
  bare="$root/master/$REVIEW_REPO"
  [[ -d $bare ]] || {
    review_error "shared repository is missing: $bare"
    return 1
  }
  pr_json=$(cd "$bare" && "$HOME/.local/bin/gh-work" pr list --repo "$(git config --get remote.origin.url)" --head "$REVIEW_BRANCH" --state open --json number,baseRefName,title) || return 1
  jq -e 'type == "array" and length == 1 and (.[0].number | type == "number" and . > 0 and floor == .) and (.[0].baseRefName | type == "string" and length > 0)' >/dev/null <<<"$pr_json" || {
    review_error 'expected exactly one open PR with a base branch for this review branch'
    return 1
  }
  REVIEW_PR_NUMBER=$(jq -r '.[0].number' <<<"$pr_json")
  base=$(jq -r '.[0].baseRefName' <<<"$pr_json")
  # Workspace identity stays branch/PR-based even when the title mentions Jira.
  key="REVIEW-PR-${REVIEW_PR_NUMBER}"
  [[ -z $jira ]] || key="REVIEW-$jira"
  REVIEW_JIRA_KEYS_JSON=$(python3 -c '
import json, re, sys
pr = json.load(sys.stdin)[0]
keys = [sys.argv[1]] if sys.argv[1] else re.findall(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]+-[0-9]+(?![A-Za-z0-9_])", pr.get("title") or "")
print(json.dumps(list(dict.fromkeys(keys)), separators=(",", ":")))
' "$jira" <<<"$pr_json") || return 1
  REVIEW_JIRA_AVAILABLE=false
  REVIEW_JIRA_TITLE=''
  local jira_count jira_key jira_jql
  jira_count=$(jq 'length' <<<"$REVIEW_JIRA_KEYS_JSON")
  if ((jira_count == 1)); then
    jira_key=$(jq -r '.[0]' <<<"$REVIEW_JIRA_KEYS_JSON")
    if jira_json=$("$HOME/.local/bin/jira-work" issue view "$jira_key" --raw 2>/dev/null) && jq -e 'type == "object" and (.fields | type == "object")' >/dev/null 2>&1 <<<"$jira_json"; then
      REVIEW_JIRA_AVAILABLE=true
      jira_title=$(jq -r '.fields.summary // empty' <<<"$jira_json" 2>/dev/null || true)
      REVIEW_JIRA_TITLE=${jira_title//$'\n'/ }
    fi
  elif ((jira_count > 1)); then
    jira_jql=$(jq -r '"project IS NOT EMPTY AND key in (" + (map(@json) | join(",")) + ")"' <<<"$REVIEW_JIRA_KEYS_JSON")
    if jira_json=$("$HOME/.local/bin/jira-work" issue list --jql "$jira_jql" --raw 2>/dev/null) && jira_json=$(jq -ce 'if type == "array" then . elif type == "object" and (.issues | type) == "array" then .issues else empty end' <<<"$jira_json" 2>/dev/null); then
      REVIEW_JIRA_KEYS_JSON=$(jq -c --argjson requested "$REVIEW_JIRA_KEYS_JSON" 'map(select(type == "object") | .key | select(type == "string")) as $found | $requested | map(select(. as $key | $found | index($key)))' <<<"$jira_json")
      [[ $(jq 'length' <<<"$REVIEW_JIRA_KEYS_JSON") == 0 ]] || REVIEW_JIRA_AVAILABLE=true
    fi
  fi
  export REVIEW_MODE=true MONO_REVIEW_MODE=true REVIEW_KEY="$key" REVIEW_JIRA_TICKET="$jira"
  export REVIEW_JIRA_AVAILABLE REVIEW_JIRA_TITLE REVIEW_JIRA_KEYS_JSON REVIEW_PR_NUMBER REVIEW_PR_BASE="$base"
  state="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-spreader"
  mkdir -p "$state"
  exec 9>"$state/$key.lock"
  flock -n 9 || {
    review_error "$key is already preparing/building; retry after bootstrap finishes"
    return 1
  }
  exec bash "$HOME/.config/herdr-spreader/monorepo-worktree-sandbox.sh" "$key" "$REVIEW_BRANCH"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  if [[ ${1:-} == --tool ]]; then
    shift
    review_tool_exec "$@"
  else
    review_main "$@"
  fi
fi
