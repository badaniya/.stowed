"""Keep remote broker cleanup compatible with older console Python APIs."""
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


class RemoteCleanupTests(unittest.TestCase):
    def test_control_eof_cleans_metadata_with_python36_unlink_signature(self):
        source = ROOT / 'secrets/.local/lib/dotfiles-secrets/ssh_db_remote.py'
        spec = importlib.util.spec_from_file_location('remote_db_compat', source)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original_unlink = Path.unlink

        # Python 3.6 does not accept the missing_ok keyword added in Python 3.8.
        def python36_unlink(path):
            return original_unlink(path)

        with tempfile.TemporaryDirectory() as folder:
            stdin = SimpleNamespace(buffer=io.BytesIO(b''))
            with patch.object(module.shutil, 'which', return_value='/fixture/psql'), \
                    patch.object(module.os, 'geteuid', return_value=1000), \
                    patch.object(module.tempfile, 'gettempdir', return_value=folder), \
                    patch.object(module.sys, 'stdin', stdin), \
                    patch.object(module.sys, 'stdout', io.StringIO()), \
                    patch.object(module.select, 'select', return_value=([stdin], [], [])), \
                    patch.object(Path, 'unlink', python36_unlink), \
                    self.assertRaises(ValueError):
                module.receive()
            self.assertEqual(list(Path(folder).glob('work-db-*')), [])


if __name__ == '__main__':
    unittest.main()
