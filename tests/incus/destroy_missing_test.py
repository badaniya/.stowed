"""Exercise actual destroy function with isolated registry/Incus boundaries."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DestroyMissingTest(unittest.TestCase):
    def run_destroy(self, listing='[]', query_status=0):
        source = (ROOT / 'incus/.local/bin/labctl').read_text()
        body = source[source.index('labctl_destroy() {'):source.index('labctl_credential() {')]
        harness = '''set -euo pipefail
LABCTL_LIFECYCLE_YES=true
LABCTL_INCUS_PROJECT=fixture
labctl_normalize_ticket(){ printf '%s' "$1"; }
labctl_state_init(){ return 0; }
labctl_state_lookup(){ printf null; }
labctl_die(){ printf '%s\\n' "$*" >&2; return 1; }
labctl_incus_instance_exists(){ return 1; }
labctl_state_set_status(){ echo invalid-registry-write >&2; return 5; }
incus(){ printf '%s' "$1" >/dev/null; printf '%s' "$LISTING"; return "$QUERY_STATUS"; }
'''
        env = {'PATH': '/usr/bin:/bin', 'LISTING': listing, 'QUERY_STATUS': str(query_status)}
        return subprocess.run(['bash', '-c', harness + body + '\nlabctl_destroy abc-12'], env=env, capture_output=True, text=True)

    def test_absent_registry_and_absent_instance_are_idempotent(self):
        result = self.run_destroy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('invalid-registry-write', result.stderr)

    def test_incusable_query_failure_stops_cleanup(self):
        self.assertNotEqual(self.run_destroy(query_status=1).returncode, 0)

    def test_unregistered_instance_is_not_destroyed(self):
        result = self.run_destroy('[{"name":"abc-12"}]')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('invalid-registry-write', result.stderr)


if __name__ == '__main__':
    unittest.main()
