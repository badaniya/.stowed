"""Exercise the OpenCode server hooks with an isolated, credential-free helper."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / 'opencode/.config/opencode/plugins/cbm-augment.ts'
HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const mode = process.argv[1];
let killed = false;
const payloads = [];
const context = vm.createContext({
  process,
  setTimeout: fn => setTimeout(fn, 5),
  clearTimeout,
  spawn: () => {
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stdout.destroy = () => {};
    child.stdin = new EventEmitter();
    child.kill = () => { killed = true; };
    child.stdin.end = value => {
      if (mode === 'write-throw') throw new Error('synthetic write failure');
      const payload = JSON.parse(value);
      payloads.push(payload);
      if (mode === 'timeout') return;
      process.nextTick(() => {
        if (mode === 'spawn-error') return child.emit('error', new Error('synthetic spawn failure'));
        if (mode === 'pipe-error') return child.stdin.emit('error', new Error('synthetic EPIPE'));
        const out = mode === 'malformed' ? '{broken' : JSON.stringify({
          hookSpecificOutput: { additionalContext: payload.hook_event_name }
        });
        child.stdout.emit('data', Buffer.from(out));
        child.emit('close', 0);
      });
    };
    return child;
  }
});
const source = fs.readFileSync(process.argv[2], 'utf8')
  .replace("import { spawn } from 'node:child_process';", '')
  .replace('export default {', 'globalThis.plugin = {');
new vm.Script(source).runInContext(context);
(async () => {
  if (mode === 'v2-success') {
    let registered;
    await context.plugin.setup({
      session: { get: async () => ({ location: { directory: '/fixture' } }) },
      tool: { hook: async (name, fn) => { assert.equal(name, 'execute.after'); registered = fn; } }
    });
    assert.equal(typeof registered, 'function');
    const event = { status: 'completed', sessionID: 'v2', tool: 'read', input: { filePath: '/fixture/file' },
      result: { content: [{ type: 'text', text: 'original' }] } };
    await registered(event);
    assert.equal(event.result.content[0].text, 'original\nSessionStart\nPostToolUse');
    const hooks = await context.plugin.server({ directory: '/fixture' });
    const output = { output: 'untouched' };
    await hooks['tool.execute.after']({ sessionID: 'v2', tool: 'grep' }, output);
    assert.equal(output.output, 'untouched');
    return;
  }
  const hooks = await context.plugin.server({ directory: '/fixture' });
  const output = { output: 'original' };
  const input = { tool: 'grep', sessionID: 'fixture', args: { pattern: 'fixture' } };
  const completed = hooks['tool.execute.after'](input, output);
  let watchdog;
  try {
    await Promise.race([completed, new Promise((_, reject) => {
      watchdog = setTimeout(() => reject(new Error('hook failed to settle')), 250);
    })]);
  } finally { clearTimeout(watchdog); }
  if (mode === 'success') {
    assert.equal(output.output, 'original\nSessionStart\nPreToolUse');
    assert.equal(payloads[0].cwd, '/fixture');
    const again = { output: 'second' };
    await hooks['tool.execute.after'](input, again);
    assert.equal(again.output, 'second\nPreToolUse');
    const compact = { context: [] };
    await hooks['experimental.session.compacting']({}, compact);
    assert.deepEqual(compact.context, ['SessionStart']);
  } else {
    assert.equal(output.output, 'original');
    if (mode === 'timeout') assert.equal(killed, true);
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""


@unittest.skipUnless(shutil.which('node'), 'Node.js required for OpenCode hook tests')
class AugmentTests(unittest.TestCase):
    def run_case(self, mode):
        result = subprocess.run(['node', '-e', HARNESS, mode, str(PLUGIN)],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_v2_registration_and_result_augmentation_are_preserved(self):
        self.run_case('v2-success')

    def test_context_and_compaction_are_preserved(self):
        self.run_case('success')

    def test_malformed_helper_output_fails_open(self):
        self.run_case('malformed')

    def test_spawn_error_fails_open(self):
        self.run_case('spawn-error')

    def test_broken_input_pipe_fails_open(self):
        self.run_case('pipe-error')

    def test_synchronous_write_error_fails_open(self):
        self.run_case('write-throw')

    def test_stalled_helper_is_killed_and_hook_settles(self):
        self.run_case('timeout')


if __name__ == '__main__':
    unittest.main()
