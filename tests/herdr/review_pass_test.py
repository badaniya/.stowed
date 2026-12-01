import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "herdr-spreader/.config/herdr-spreader/monorepo-review-sandbox.sh"
)


class ReviewPassTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.config = self.home / ".config/herdr-spreader"
        self.config.mkdir(parents=True)
        self.work = self.home / "workspace/master/fixture"
        self.work.mkdir(parents=True)
        (self.config / "private-env.sh").write_text(
            'monorepo_name(){ echo fixture; }; private_env_name(){ echo fixture-user; }; WS_ROOT="$HOME/workspace"\n'
        )
        (self.config / "monorepo-worktree-sandbox.sh").write_text(
            'printf "coordinator %s %s\\n" "$1" "$2"\n'
        )
        (self.home / ".private_gh_accounts.json").write_text(
            json.dumps({"work": {"host": "github.com", "secret": "github/work/token"}})
        )
        (self.home / ".private_gh_accounts.json").chmod(0o600)
        self.tool(
            "git",
            "if [[ $1 == config ]]; then echo https://github.com/fixture/repo.git; fi",
        )
        self.tool("gh", 'echo "native gh authentication forbidden" >&2; exit 99')
        self.tool("gh-work", 'printf \'[{"number":12,"baseRefName":"main"}]\\n\'')
        self.tool("jira", "exit 1")
        self.tool("pass-unlocked", "echo synthetic-review-fixture")
        self.tool(
            "tuicr",
            "[[ $GH_TOKEN == synthetic-review-fixture && -z ${GITHUB_TOKEN:-} && -z ${GH_ENTERPRISE_TOKEN:-} ]]; echo scoped-tool-ok",
        )

    def tool(self, name, body):
        p = self.bin / name
        p.write_text("#!/bin/bash\nset -euo pipefail\n" + body + "\n")
        p.chmod(0o755)

    def run_script(self, *args):
        stale = os.urandom(8).hex()
        env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=str(self.bin) + ":" + os.environ["PATH"],
            GH_TOKEN=stale,
            GITHUB_TOKEN=stale,
            GH_ENTERPRISE_TOKEN=stale,
            XDG_STATE_HOME=str(self.home / "state"),
        )
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env=env, text=True, capture_output=True
        )

    def test_discovery_uses_work_wrapper(self):
        r = self.run_script("fixture/NVO-12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("coordinator REVIEW-NVO-12 fixture/NVO-12", r.stdout)

    def test_title_jira_discovery_preserves_pr_identity_and_deduplicates_keys(self):
        self.tool('gh-work', '''printf '%s' '[{"number":12,"baseRefName":"main","title":"XCP-12, XCP-34 and XCP-12: feature"}]' ''')
        self.tool('jira-work', '''
printf '%s\\n' "$@" >"$HOME/jira-call"
printf '%s' '[{"key":"XCP-12","fields":{}},{"key":"XCP-34","fields":{}}]'
''')
        (self.config / 'monorepo-worktree-sandbox.sh').write_text('''
python3 - <<'PY_ENV'
import json, os, pathlib
(pathlib.Path(os.environ['HOME']) / 'review-env').write_text(json.dumps({k:v for k,v in os.environ.items() if k.startswith('REVIEW_')}))
PY_ENV
''')
        result = self.run_script('feature/no-ticket')
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads((self.home / 'review-env').read_text())
        self.assertEqual(context['REVIEW_KEY'], 'REVIEW-PR-12')
        self.assertEqual(json.loads(context.get('REVIEW_JIRA_KEYS_JSON', '[]')), ['XCP-12', 'XCP-34'])
        self.assertEqual(context['REVIEW_JIRA_TICKET'], '')
        self.assertEqual(context['REVIEW_JIRA_AVAILABLE'], 'true')
        self.assertIn('key in ("XCP-12","XCP-34")', (self.home / 'jira-call').read_text())

    def test_single_title_ticket_opens_directly_without_renaming_pr_workspace(self):
        self.tool('gh-work', '''printf '%s' '[{"number":12,"baseRefName":"main","title":"XCP-12: feature"}]' ''')
        self.tool('jira-work', '''printf '%s' '{"fields":{"summary":"Ticket summary"}}' ''')
        (self.config / 'monorepo-worktree-sandbox.sh').write_text('''printf '%s\\n' "$1" "$REVIEW_JIRA_KEYS_JSON" "$REVIEW_JIRA_AVAILABLE"''')
        result = self.run_script('feature/no-ticket')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['REVIEW-PR-12', '["XCP-12"]', 'true'])

    def test_branch_jira_key_takes_precedence_over_pr_title(self):
        self.tool('gh-work', '''printf '%s' '[{"number":12,"baseRefName":"main","title":"XCP-12: feature"}]' ''')
        self.tool('jira-work', '''printf '%s\\n' "$@" >"$HOME/jira-call"; printf '%s' '{"fields":{"summary":"Branch ticket"}}' ''')
        result = self.run_script('feature/NVO-12')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('coordinator REVIEW-NVO-12', result.stdout)
        self.assertEqual((self.home / 'jira-call').read_text().splitlines(), ['issue', 'view', 'NVO-12', '--raw'])

    def test_jira_pane_uses_native_ticket_list_or_single_issue_view(self):
        project = self.home / 'review-tree'
        project.mkdir()
        state = self.home / 'review-state'
        state.mkdir()
        self.tool('herdr', '''
if [[ $1 == pane && $2 == run && $4 == *'issue '* ]]; then
  printf '%s' "$4" >"$HOME/jira-command"
fi
printf '%s\\n' '{"result":{"root_pane":{"pane_id":"fixture-pane"},"pane":{"pane_id":"fixture-split"}}}'
''')
        self.tool('jira-work', 'printf "%s\\n" "$@" >"$HOME/opened-jira"')
        for keys in (['XCP-12', 'XCP-34'], ['XCP-12']):
            with self.subTest(keys=keys):
                env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin) + ':' + os.environ['PATH'],
                           REVIEW_JIRA_KEYS_JSON=json.dumps(keys), REVIEW_JIRA_AVAILABLE='true')
                result = subprocess.run(['bash', '-c', 'source "$1"; REVIEW_BRANCH=fixture/branch; REVIEW_PR_NUMBER=12; review_create_tabs workspace agent-tab agent-pane "$2" "$3" REVIEW-PR-12 ""', '_', str(SCRIPT), str(project), str(state)], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                launched = subprocess.run(['bash', '-c', (self.home / 'jira-command').read_text()], env=env, capture_output=True, text=True)
                self.assertEqual(launched.returncode, 0, launched.stderr)
                expected = ['issue', 'view', 'XCP-12'] if len(keys) == 1 else ['issue', 'list', '--jql', 'project IS NOT EMPTY AND key in ("XCP-12","XCP-34")']
                self.assertEqual((self.home / 'opened-jira').read_text().splitlines(), expected)

    def test_title_jira_lookup_failure_or_empty_list_never_blocks_review(self):
        self.tool('gh-work', '''printf '%s' '[{"number":12,"baseRefName":"main","title":"XCP-12 and XCP-34"}]' ''')
        (self.config / 'monorepo-worktree-sandbox.sh').write_text('''printf '%s\\n' "$1" "$REVIEW_JIRA_AVAILABLE"''')
        for body in ('exit 1', 'echo "[]"', 'echo malformed-json', "echo '[1,null]'"):
            with self.subTest(response=body):
                self.tool('jira-work', body)
                result = self.run_script('feature/no-ticket')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ['REVIEW-PR-12', 'false'])

    def test_tuicr_large_pr_uses_pinned_merge_base_range_without_checkout(self):
        repo = self.home / 'real-review'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['/usr/bin/git', '-C', str(repo), *args], text=True).strip()
        git('init', '-q')
        git('config', 'user.email', 'fixture@example.com')
        git('config', 'user.name', 'Fixture')
        (repo / 'base').write_text('base')
        git('add', '.')
        git('commit', '-qm', 'base')
        merge_base = git('rev-parse', 'HEAD')
        (repo / 'head').write_text('head')
        git('add', '.')
        git('commit', '-qm', 'head')
        head = git('rev-parse', 'HEAD')
        git('checkout', '-qb', 'advanced-base', merge_base)
        (repo / 'later').write_text('later base change')
        git('add', '.')
        git('commit', '-qm', 'advance base')
        base = git('rev-parse', 'HEAD')
        (repo / 'dirty').write_text('keep uncommitted content')
        self.tool('git', 'exec /usr/bin/git "$@"')
        self.tool('tuicr', 'printf "%s\\n" "$@" >"$HOME/tuicr-args"')
        metadata = json.dumps({'baseRefOid': base, 'headRefOid': head})
        self.tool('gh-work', f'''
if [[ $1 == pr && $2 == diff ]]; then
  echo 'HTTP 406: diff exceeded the maximum number of lines' >&2
  exit 1
fi
printf '%s' '{metadata}'
''')
        env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin) + ':' + os.environ['PATH'])
        result = subprocess.run(['bash', str(SCRIPT), '--tool', 'tuicr', 'pr', '12'], cwd=repo, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home / 'tuicr-args').read_text().splitlines(), ['--revisions', f'{merge_base}..{head}'])
        self.assertIn('Info:', result.stdout + result.stderr)
        self.assertIn('Warn:', result.stdout + result.stderr)
        self.assertEqual(git('rev-parse', 'HEAD'), base)
        self.assertEqual((repo / 'dirty').read_text(), 'keep uncommitted content')

        # A separate object database exercises the exact-SHA fetch path, without
        # depending on network access, credentials, or an existing checkout head.
        fetched = self.home / 'fetched-review'
        fetched.mkdir()
        subprocess.run(['/usr/bin/git', '-C', str(fetched), 'init', '-q'], check=True)
        subprocess.run(['/usr/bin/git', '-C', str(fetched), 'remote', 'add', 'origin', str(repo)], check=True)
        self.tool('git', 'printf "%s\\n" "$*" >>"$HOME/git-calls"; exec /usr/bin/git "$@"')
        result = subprocess.run(['bash', str(SCRIPT), '--tool', 'tuicr', 'pr', '12'], cwd=fetched, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home / 'tuicr-args').read_text().splitlines(), ['--revisions', f'{merge_base}..{head}'])
        calls = (self.home / 'git-calls').read_text()
        self.assertIn(f'fetch --no-tags --no-write-fetch-head origin {base} {head}', calls)
        self.assertIn('auth git-credential', calls)
        self.assertNotIn('synthetic-review-fixture', calls)
        self.assertFalse((fetched / '.git/FETCH_HEAD').exists())
        self.assertEqual(subprocess.check_output(['/usr/bin/git', '-C', str(fetched), 'for-each-ref'], text=True), '')

    def test_tuicr_fallback_refuses_bad_metadata_and_failed_fetch(self):
        self.tool('tuicr', 'echo unexpectedly-opened')
        self.tool('git', 'exit 1')
        for metadata in ('{}', '{"baseRefOid":"--bad","headRefOid":"head"}',
                         json.dumps({'baseRefOid': 'a' * 40, 'headRefOid': 'b' * 40})):
            with self.subTest(metadata=metadata):
                self.tool('gh-work', f'''
if [[ $1 == pr && $2 == diff ]]; then echo 'diff too_large' >&2; exit 1; fi
printf '%s' '{metadata}'
''')
                result = self.run_script('--tool', 'tuicr', 'pr', '12')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('unexpectedly-opened', result.stdout)

    def test_tuicr_does_not_fallback_or_open_editor_for_unrelated_diff_errors(self):
        self.tool('gh-work', 'echo "HTTP 401: authentication failed" >&2; exit 23')
        self.tool('tuicr', 'echo unexpectedly-opened')
        result = self.run_script('--tool', 'tuicr', 'pr', '12')
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn('authentication failed', result.stderr)
        self.assertNotIn('unexpectedly-opened', result.stdout)

    def test_tuicr_uses_scoped_pass_without_secret_output(self):
        r = self.run_script("--tool", "tuicr", "pr", "12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "scoped-tool-ok")
        self.assertNotIn("synthetic-review-fixture", r.stdout + r.stderr)

    def test_review_agent_approves_only_its_launch_with_quoted_directory(self):
        project = self.home / "review worktree's $(touch injected)"
        project.mkdir()
        state = self.home / 'review-state'
        state.mkdir()
        self.tool('herdr', '''
if [[ $1 == pane && $2 == run && $3 == agent-pane ]]; then
  printf '%s' "$4" >"$HOME/agent-command"
fi
printf '%s\\n' '{"result":{"root_pane":{"pane_id":"fixture-pane"},"pane":{"pane_id":"fixture-split"}}}'
''')
        self.tool('pi', 'printf "%s\\n" "$PWD" "$@" >"$HOME/pi-launch"')
        env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin) + ':' + os.environ['PATH'])
        result = subprocess.run(['bash', '-c', 'source "$1"; REVIEW_BRANCH=fixture/branch; REVIEW_PR_NUMBER=12; REVIEW_JIRA_AVAILABLE=false; review_create_tabs workspace agent-tab agent-pane "$2" "$3" REVIEW-PR-12 ""', '_', str(SCRIPT), str(project), str(state)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = (self.home / 'agent-command').read_text()
        self.assertTrue(command.endswith('&& pi --approve'), command)
        launched = subprocess.run(['bash', '-c', command], env=env, capture_output=True, text=True)
        self.assertEqual(launched.returncode, 0, launched.stderr)
        self.assertEqual((self.home / 'pi-launch').read_text().splitlines(), [str(project), '--approve'])
        self.assertFalse((project / 'injected').exists())
        self.assertFalse((self.home / '.pi/agent/trust.json').exists())
        self.assertNotIn('--approve', SCRIPT.with_name('monorepo-worktree-sandbox.sh').read_text())
        self.assertNotIn('defaultProjectTrust', SCRIPT.read_text())

    def test_nvim_changed_files_falls_back_only_for_oversized_diffs(self):
        project = self.home / "review worktree"
        project.mkdir()
        state = self.home / 'review-state'
        state.mkdir()
        self.tool('herdr', '''
if [[ $1 == pane && $2 == run && $4 == *nvim* ]]; then
  printf '%s' "$4" >"$HOME/nvim-command"
fi
printf '%s\\n' '{"result":{"root_pane":{"pane_id":"fixture-pane"},"pane":{"pane_id":"fixture-split"}}}'
''')
        self.tool('nvim', '''
python3 - "$@" <<'PY_ARGS'
import json, os, pathlib, sys
(pathlib.Path(os.environ['HOME']) / 'nvim-args').write_text(json.dumps(sys.argv[1:]))
PY_ARGS
''')
        env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin) + ':' + os.environ['PATH'])
        launch = subprocess.run(['bash', '-c', 'source "$1"; REVIEW_BRANCH=fixture/branch; REVIEW_PR_NUMBER=12; REVIEW_JIRA_AVAILABLE=false; review_create_tabs workspace agent-tab agent-pane "$2" "$3" REVIEW-PR-12 ""', '_', str(SCRIPT), str(project), str(state)], env=env, capture_output=True, text=True)
        self.assertEqual(launch.returncode, 0, launch.stderr)
        command = (self.home / 'nvim-command').read_text()
        cases = [
            ('normal', '', 0, 0, ['src/two words.go', "src/quote'file.go"]),
            ('oversized', 'diff exceeded the maximum number of lines', 1, 0, ['src/two words.go', "src/quote'file.go"]),
            ('too_large', 'diff too_large', 1, 0, ['src/two words.go', "src/quote'file.go"]),
            ('auth', 'authentication failed', 1, 0, None),
            ('api_failure', 'diff too_large', 1, 1, None),
            ('empty', '', 0, 0, None),
            ('truncated', 'diff too_large', 1, 0, None),
        ]
        for name, error, diff_status, api_status, expected in cases:
            with self.subTest(case=name):
                output = self.home / 'nvim-args'
                output.unlink(missing_ok=True)
                calls = self.home / 'gh-calls'
                calls.unlink(missing_ok=True)
                filenames = '' if name == 'empty' else ''.join(f'file-{i}.go\n' for i in range(3000)) if name == 'truncated' else "src/two words.go\nsrc/quote'file.go\n"
                (self.home / 'filenames').write_text(filenames)
                (self.home / 'diff-error').write_text(error)
                self.tool('gh-work', f'''
printf '%s\\n' "$*" >>"$HOME/gh-calls"
if [[ $1 == pr ]]; then
  if (({diff_status})); then /bin/cat "$HOME/diff-error" >&2; exit {diff_status}; fi
else
  (({api_status} == 0)) || exit {api_status}
fi
/bin/cat "$HOME/filenames"
''')
                result = subprocess.run(['bash', '-c', command], cwd=project, env=env, capture_output=True, text=True)
                if expected is not None:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(output.exists(), result.stderr)
                    self.assertEqual(json.loads(output.read_text()), ['--', *expected])
                else:
                    self.assertNotEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(output.exists(), 'must not open an empty or incomplete editor')
                gh_calls = calls.read_text()
                if diff_status and name != 'auth':
                    self.assertIn('api --paginate repos/{owner}/{repo}/pulls/12/files?per_page=100 --jq .[].filename', gh_calls)
                else:
                    self.assertNotIn('api ', gh_calls)

    def test_review_dash_preserves_shared_theme_and_literal_branch(self):
        destination = self.home / 'review.json'
        branch = "fixture/branch'$(touch injected)"
        r = subprocess.run(['bash', '-c', 'source "$1"; review_dash_config "$2" "$3"', '_', str(SCRIPT), branch, str(destination)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        base = json.loads((SCRIPT.parents[3] / 'gh-dash/.config/gh-dash/config.yml').read_text())
        result = json.loads(destination.read_text())
        self.assertEqual(result['theme'], base['theme'])
        self.assertEqual(result['defaults'], base['defaults'])
        self.assertEqual(result['keybindings'], base['keybindings'])
        self.assertEqual(result['prSections'], [{'title': branch, 'filters': 'is:pr head:' + branch}])
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / 'injected').exists())

    def test_review_dash_invalid_base_preserves_existing_output(self):
        root = self.home / 'checkout'
        script = root / 'herdr-spreader/.config/herdr-spreader/review.sh'
        script.parent.mkdir(parents=True)
        script.write_text(SCRIPT.read_text())
        base = root / 'gh-dash/.config/gh-dash/config.yml'
        base.parent.mkdir(parents=True)
        base.write_text('{}')
        destination = self.home / 'review.json'
        destination.write_text('preserved')
        r = subprocess.run(['bash', '-c', 'source "$1"; review_dash_config fixture "$2"', '_', str(script), str(destination)], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(destination.read_text(), 'preserved')
        self.assertEqual(list(self.home.glob('review.json.*')), [])

    def test_review_dash_refuses_output_symlink(self):
        original = self.home / 'independent'
        original.write_text('preserved')
        destination = self.home / 'review.json'
        destination.symlink_to(original)
        r = subprocess.run(['bash', '-c', 'source "$1"; review_dash_config fixture "$2"', '_', str(SCRIPT), str(destination)], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(original.read_text(), 'preserved')

    def test_git_setup_has_no_native_token_or_secret_header(self):
        source = SCRIPT.with_name("monorepo-worktree-sandbox-base.sh").read_text()
        self.assertNotIn("gh auth token", source)
        self.assertNotIn("Authorization: basic", source)
        self.assertIn("gh-work", source)

    def test_tool_fails_closed_on_pass_error(self):
        self.tool("pass-unlocked", "exit 1")
        r = self.run_script("--tool", "tuicr", "pr", "12")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("scoped-tool-ok", r.stdout)


if __name__ == "__main__":
    unittest.main()
