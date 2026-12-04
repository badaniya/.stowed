"""Process ownership uses real UID, not effective UID or proc directory owner."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[2] / 'herdr-spreader/.config/herdr-spreader/cancel-review-bootstrap.py'


class ProcessOwnershipTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('cancel_bootstrap', HELPER)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.proc = Path(self.temp.name)
        self.pid = self.proc / '123'
        self.pid.mkdir()
        # stat fields 3..22: state, ppid, pgrp, session, ... starttime.
        fields = ['S', '1', '123', '123'] + ['0'] * 15 + ['99']
        (self.pid / 'stat').write_text('123 (worker) ' + ' '.join(fields))
        patcher = patch.object(self.module, 'Path', side_effect=lambda value: self.proc if value == '/proc' else Path(value))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_real_uid_is_used_even_when_effective_uid_is_root(self):
        (self.pid / 'status').write_text('Name:\tsg\nUid:\t1000\t0\t0\t0\n')
        self.assertEqual(self.module.process(123)['uid'], 1000)

    def test_foreign_real_uid_is_not_hidden_by_owned_proc_metadata(self):
        (self.pid / 'status').write_text('Name:\tsg\nUid:\t2000\t1000\t1000\t1000\n')
        self.assertEqual(self.module.process(123)['uid'], 2000)

    def test_missing_or_invalid_uid_does_not_invent_ownership(self):
        for status in ('Name:\tsg\n', 'Uid:\tinvalid\t0\t0\t0\n'):
            with self.subTest(status=status):
                (self.pid / 'status').write_text(status)
                self.assertIsNone(self.module.process(123))


if __name__ == '__main__':
    unittest.main()
