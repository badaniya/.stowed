import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ConfigTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'scripts/action-configs.py'
        self.assertTrue(path.is_file(), 'Missing public config gate')
        spec = importlib.util.spec_from_file_location('configs', path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / 'home'
        self.home.mkdir()
        self.root = Path(self.temp.name) / 'repo'
        (self.root / 'scripts').mkdir(parents=True)
        (self.root / 'pi/.pi/agent').mkdir(parents=True)
        (self.root / 'pi/.pi/agent/settings.json').write_text('{}')
        (self.root / 'dash/.config/dash').mkdir(parents=True)
        (self.root / 'dash/.config/dash/config.yml').write_text('theme: mocha')
        manifest = {'schema': 1, 'tools': {
            'pi': {'files': ['pi/.pi/agent/settings.json'], 'native': ['auth.json', 'install', 'sessions']},
            'dash': {'files': ['dash/.config/dash/config.yml'], 'native': []},
            'ssh': {'files': [], 'native': ['Private keys and routes']}}}
        (self.root / 'scripts/action-configs.json').write_text(json.dumps(manifest))
        self.gate = module.Configs(self.root, self.home, {})

    def test_regular_settings_replaced_but_auth_install_sessions_untouched(self):
        directory = self.home / '.pi/agent'
        directory.mkdir(parents=True)
        (directory / 'settings.json').write_text('independent')
        (directory / 'auth.json').write_text('fixture-native')
        (directory / 'install').mkdir()
        (directory / 'sessions').mkdir()
        self.assertFalse(self.gate.check({'pi'})[0]['ok'])
        self.gate.ensure({'pi'})
        live = directory / 'settings.json'
        self.assertTrue(live.is_symlink())
        self.assertTrue(self.gate.check({'pi'})[0]['ok'])
        self.assertEqual((directory / 'auth.json').read_text(), 'fixture-native')
        self.assertTrue((directory / 'install').is_dir())
        self.assertTrue((directory / 'sessions').is_dir())
        self.assertEqual((self.root / 'pi/.pi/agent/settings.json').read_text(), '{}')

    def test_custom_xdg_and_scope_isolation(self):
        self.gate.env['XDG_CONFIG_HOME'] = str(self.home / 'custom')
        self.gate.ensure({'dash'})
        self.assertTrue((self.home / 'custom/dash/config.yml').is_symlink())
        self.assertFalse((self.home / '.pi').exists())

    def test_check_never_changes_files(self):
        self.gate.check({'pi', 'dash'})
        self.assertEqual(list(self.home.iterdir()), [])

    def test_foreign_leaf_link_replaced_without_changing_its_target(self):
        other = self.home / 'independent'
        other.write_text('preserved')
        directory = self.home / '.pi/agent'
        directory.mkdir(parents=True)
        (directory / 'settings.json').symlink_to(other)
        self.gate.ensure({'pi'})
        self.assertEqual(other.read_text(), 'preserved')

    def test_foreign_parent_symlink_refused_to_protect_native_data(self):
        other = self.home / 'native'
        other.mkdir()
        (self.home / '.pi').symlink_to(other)
        with self.assertRaises(RuntimeError):
            self.gate.ensure({'pi'})
        self.assertEqual(list(other.iterdir()), [])

    def test_folded_stow_directory_is_healthy(self):
        (self.home / '.pi').symlink_to(self.root / 'pi/.pi')
        self.assertTrue(self.gate.check({'pi'})[0]['ok'])
        self.gate.ensure({'pi'})
        self.assertFalse((self.root / 'pi/.pi/agent/settings.json').is_symlink())

    def test_missing_source_preflight_has_no_partial_links(self):
        (self.root / 'pi/.pi/agent/settings.json').unlink()
        with self.assertRaises(RuntimeError):
            self.gate.ensure({'pi', 'dash'})
        self.assertEqual(list(self.home.iterdir()), [])

    def test_directory_at_declared_file_is_not_recursively_deleted(self):
        live = self.home / '.pi/agent/settings.json'
        live.mkdir(parents=True)
        (live / 'native-data').write_text('preserved')
        with self.assertRaises(RuntimeError):
            self.gate.ensure({'pi'})
        self.assertEqual((live / 'native-data').read_text(), 'preserved')

    def test_unknown_tool_not_silently_treated_as_configured(self):
        with self.assertRaises(ValueError):
            self.gate.check({'unknown'})


if __name__ == '__main__':
    unittest.main()
