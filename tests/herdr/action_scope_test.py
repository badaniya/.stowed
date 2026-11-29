import fnmatch
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ScopeTests(unittest.TestCase):
    def test_manifest_covers_all_43_without_default(self):
        path = ROOT / 'scripts/action-tools.json'
        self.assertTrue(path.is_file(), 'Scoped dependency manifest is missing')
        data = json.loads(path.read_text())
        directory = ROOT / 'herdr/.config/herdr/plugins/config/cloudmanic.herdr-plus/quick-actions'
        names = [p.name for p in directory.glob('*.toml') if not p.is_symlink()]
        self.assertEqual(len(names), 13)
        # Private assets are optional in public clones; exercise their generic shapes.
        names += [f'ws-vm-testbed-example-{i}.toml' for i in range(11)]
        names += [f'ws-cloud-testbed-example-{i}.toml' for i in range(15)]
        names += ['ws-rack1-topology.toml', 'ws-example-ci-topology.toml', 'ws-example-local-topology.toml']
        names += ['import-vm-testbed.toml']
        self.assertEqual(len(names), 43)
        for name in names:
            matches = [r['scope'] for r in data['routes'] if fnmatch.fnmatchcase(name, r['pattern'])]
            self.assertEqual(len(matches), 1, name)
            self.assertIn(matches[0], data['scopes'])
        self.assertFalse(any(fnmatch.fnmatchcase('unregistered.toml', r['pattern']) for r in data['routes']))

    def test_delete_and_readonly_scopes_are_minimal(self):
        path = ROOT / 'scripts/action-tools.json'
        self.assertTrue(path.is_file(), 'Scoped dependency manifest is missing')
        data = json.loads(path.read_text())
        for name in ['sandbox-delete', 'sandbox-menu', 'exposure-menu']:
            scope = data['scopes'][name]
            self.assertFalse({'pi', 'tuicr', 'gh-dash', 'claude'} & set(scope['tools']))
            self.assertEqual(scope['state'], [])
        self.assertTrue(data['scopes']['exposure-menu']['readonly'])
        self.assertTrue(data['scopes']['sandbox-menu']['readonly'])


if __name__ == '__main__':
    unittest.main()
