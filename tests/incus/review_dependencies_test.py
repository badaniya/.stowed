import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / 'incus/.local/share/labctl/review-dependencies.py'


class ReviewDependenciesTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SOURCE.exists(), 'guest dependency helper must exist')
        spec = importlib.util.spec_from_file_location('dependencies', SOURCE)
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        import os
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)

    def test_strict_stable_versions(self):
        for text, expected in [('v24.18.1\n', (24, 18, 1)), ('6.13.1', (6, 13, 1)), ('11.0.0', (11, 0, 0))]:
            self.assertEqual(self.module.version_tuple(text), expected)
        for text in ['6.13', '6.13.1-rc.1', 'unknown', 'warning\n6.13.1', '6.13.1+build']:
            with self.assertRaises(ValueError):
                self.module.version_tuple(text)

    def test_floors_and_numeric_comparison(self):
        for versions, count in [(['v24.18.1', '11.0.0', '6.13.1'], 0), (['v25.0.0', '12.0.0', '6.100.0'], 0), (['v24.18.0', '10.9.9', '6.9.0'], 3)]:
            with patch.object(self.module, 'probe', side_effect=versions):
                self.assertEqual(len(self.module.check()), count)

    def test_failed_or_unparseable_probe_is_not_ready(self):
        for error in [FileNotFoundError(), subprocess.TimeoutExpired('node', 10), ValueError('bad')]:
            with patch.object(self.module, 'probe', side_effect=error):
                self.assertEqual(len(self.module.check()), 3)

    def test_probe_rejects_nonzero_exit(self):
        with patch.object(self.module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '24.18.1', '')):
            with self.assertRaises(ValueError):
                self.module.probe('node')

    def test_ensure_is_idempotent(self):
        with patch.object(self.module, 'check', return_value=[]), patch.object(self.module, 'repair') as repair:
            self.module.ensure()
            repair.assert_not_called()

    def test_ensure_rechecks_effective_path(self):
        with patch.object(self.module, 'check', side_effect=[['spectral missing'], []]), patch.object(self.module, 'repair') as repair:
            self.module.ensure()
            repair.assert_called_once()
        with patch.object(self.module, 'check', return_value=['spectral shadowed']), patch.object(self.module, 'repair'):
            with self.assertRaisesRegex(RuntimeError, 'PATH'):
                self.module.ensure()

    def test_failed_repair_propagates(self):
        with patch.object(self.module, 'check', return_value=['missing']), patch.object(self.module, 'repair', side_effect=RuntimeError('install failed')):
            with self.assertRaisesRegex(RuntimeError, 'install failed'):
                self.module.ensure()

    def test_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'node.tar.xz'
            archive.write_bytes(b'wrong')
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                self.module.verify_archive(archive, '0' * 64 + '  node.tar.xz\n')

    def test_independent_links_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / 'spectral'
            destination.write_text('independent')
            with self.assertRaisesRegex(RuntimeError, 'independent'):
                self.module.link_tool(destination, Path('/opt/labctl/spectral/bin/spectral'))
            self.assertEqual(destination.read_text(), 'independent')

    def test_real_effective_path_probes(self):
        import os
        with tempfile.TemporaryDirectory() as directory:
            for name, version in [('node', 'v24.18.1'), ('npm', '11.0.0'), ('spectral', '6.13.1')]:
                path = Path(directory) / name
                path.write_text('#!/bin/sh\nprintf "%s\\n" "' + version + '"\n')
                path.chmod(0o755)
            with patch.dict(os.environ, {'PATH': directory}):
                self.assertEqual(self.module.check(), [])
                (Path(directory) / 'spectral').write_text('#!/bin/sh\necho 6.9.0\n')
                self.assertEqual(len(self.module.check()), 1)

    def test_managed_link_can_be_updated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'spectral'
            path.symlink_to(self.module.ROOT / 'old/bin/spectral')
            target = self.module.ROOT / 'new/bin/spectral'
            self.module.link_tool(path, target)
            self.assertEqual(path.readlink(), target)

    def test_checksum_accepts_only_matching_filename_and_digest(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'node.tar.xz'
            archive.write_bytes(b'archive')
            digest = hashlib.sha256(b'archive').hexdigest()
            self.module.verify_archive(archive, digest + '  node.tar.xz\n')
            with self.assertRaises(RuntimeError):
                self.module.verify_archive(archive, digest + '  other.tar.xz\n')

    def test_root_install_noop_preserves_newer_tools(self):
        with patch.object(self.module, 'check', return_value=[]), patch.object(self.module, 'download') as download:
            self.module.install_locked()
            download.assert_not_called()

    def test_root_install_failure_propagates_without_linking(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(self.module, 'ROOT', Path(directory)), patch.object(self.module, 'check', return_value=['missing']), patch.object(self.module.platform, 'machine', return_value='x86_64'), patch.object(self.module, 'download', side_effect=OSError('offline')), patch.object(self.module, 'link_tool') as link:
            with self.assertRaisesRegex(OSError, 'offline'):
                self.module.install_locked()
            link.assert_not_called()

    def test_verified_archive_install_uses_pinned_spectral_and_bundled_npm(self):
        import hashlib
        import tarfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name = 'node-v24.18.1-linux-x64'
            build = root / 'build' / name / 'bin'
            build.mkdir(parents=True)
            for tool, version in [('node', 'v24.18.1'), ('npm', '11.0.0')]:
                path = build / tool
                path.write_text('#!/bin/sh\necho ' + version + '\n')
                path.chmod(0o755)
            archive = root / (name + '.tar.xz')
            with tarfile.open(archive, 'w:xz') as bundle:
                bundle.add(build.parent, arcname=name)
            payload = archive.read_bytes()
            managed = root / 'managed'
            managed.mkdir()

            def download(url, destination):
                if destination.suffix == '.xz':
                    destination.write_bytes(payload)
                else:
                    destination.write_text(hashlib.sha256(payload).hexdigest() + '  ' + archive.name + '\n')

            with patch.object(self.module, 'ROOT', managed), patch.object(self.module.platform, 'machine', return_value='x86_64'), patch.object(self.module, 'download', side_effect=download), patch.object(self.module, 'check', side_effect=[['missing'], []]), patch.object(self.module, 'probe', side_effect=ValueError()), patch.object(self.module, 'link_tool') as link, patch.object(self.module, 'run') as run:
                self.module.install_locked()
                self.assertTrue((managed / name / 'bin/node').is_file())
                self.assertEqual(link.call_count, 3)
                command = run.call_args.args[0]
                self.assertIn('@stoplight/spectral-cli@6.13.1', command)
                self.assertIn('--ignore-scripts', command)
                self.assertEqual(command[0], str(managed / name / 'bin/npm'))

    def test_install_uses_distinct_empty_npm_config_files(self):
        # npm rejects loading the same config path as both user and global.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / 'node-v24.18.1-linux-x64/bin'
            bin_dir.mkdir(parents=True)
            (bin_dir / 'node').write_text('#!/bin/sh\necho v24.18.1\n')
            (bin_dir / 'npm').write_text(
                '#!/bin/sh\n'
                '[ "$NPM_CONFIG_USERCONFIG" != "$NPM_CONFIG_GLOBALCONFIG" ] || exit 1\n'
                'for config in "$NPM_CONFIG_USERCONFIG" "$NPM_CONFIG_GLOBALCONFIG"; do\n'
                '  [ ! -s "$config" ] || exit 2\n'
                'done\n'
                'echo 11.16.0\n')
            for executable in bin_dir.iterdir():
                executable.chmod(0o755)
            with patch.object(self.module, 'ROOT', root), \
                    patch.object(self.module.platform, 'machine', return_value='x86_64'), \
                    patch.object(self.module, 'check', side_effect=[['missing'], []]), \
                    patch.object(self.module, 'probe', side_effect=['v24.18.1', '11.16.0', '6.13.1']):
                self.module.install_locked()

    def test_host_install_is_refused(self):
        with patch.object(self.module.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(RuntimeError, 'LXC'):
                self.module.install()

    def test_lock_excludes_concurrent_installer(self):
        import fcntl
        with tempfile.TemporaryDirectory() as directory:
            with self.module.installation_lock(Path(directory), timeout=0.01):
                with self.assertRaisesRegex(RuntimeError, 'lock'):
                    with self.module.installation_lock(Path(directory), timeout=0.01):
                        self.fail('second installer acquired held lock')
            with self.module.installation_lock(Path(directory), timeout=0.01):
                pass

    def test_receipt_delivery_and_independent_helper_preservation(self):
        import runpy
        import shlex
        installer = runpy.run_path(str(SOURCE.parents[2] / 'lib/labctl/install-guest-helper.py'))
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as directory:
            guest = Path(directory)
            target = guest / 'bin/labctl-review-dependencies'

            def guest_exec(args, **kwargs):
                command = shlex.split(args[-1])
                code = command[-1].replace("assert os.geteuid()==0 and Path('/run/systemd/container').read_text().strip()=='lxc'", 'pass')
                code = code.replace('/usr/local/', str(guest) + '/')
                return real_run(['/usr/bin/python3', '-c', code], **kwargs)

            with patch('subprocess.run', side_effect=guest_exec):
                installer['ensure_helper']('fixture', 'fixture', 'review-dependencies')
                self.assertEqual(target.read_bytes(), SOURCE.read_bytes())
                before = target.stat().st_mtime_ns
                installer['ensure_helper']('fixture', 'fixture', 'review-dependencies')
                self.assertEqual(target.stat().st_mtime_ns, before)
                target.write_text('independent')
                with self.assertRaises(RuntimeError):
                    installer['ensure_helper']('fixture', 'fixture', 'review-dependencies')
                self.assertEqual(target.read_text(), 'independent')

    def test_check_cli_never_repairs(self):
        with patch.object(self.module, 'check', return_value=['node too old']), patch.object(self.module, 'repair') as repair, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(self.module.main(['check']), 1)
            repair.assert_not_called()


if __name__ == '__main__':
    unittest.main()
