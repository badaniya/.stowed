import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'incus/.local/share/labctl/kafka-infra.py'


class KafkaInfraTests(unittest.TestCase):
    def module(self):
        self.assertTrue(HELPER.is_file(), 'Sandbox Kafka helper missing')
        spec = importlib.util.spec_from_file_location('kafka_infra', HELPER)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_corrects_both_listener_branches_and_init_without_source_mutation(self):
        module = self.module()
        original = 'INTERNAL://localhost:9093\nINTERNAL://localhost:9093\n--bootstrap-server kafka:9092\n'
        self.assertEqual(module.correct_compose(original), 'INTERNAL://kafka:9093\nINTERNAL://kafka:9093\n--bootstrap-server kafka:9093\n')
        self.assertEqual(module.correct_compose(module.correct_compose(original)), module.correct_compose(original))

    def test_unknown_compose_fails_closed(self):
        with self.assertRaises(ValueError):
            self.module().correct_compose('services: {}')

    def test_host_local_generation_is_private_and_preserves_volumes(self):
        module = self.module()
        for ip in ['192.0.2.11', '198.51.100.11', '203.0.113.11']:
            with self.subTest(ip=ip), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                development = root / 'repo with spaces/scripts/development'
                development.mkdir(parents=True)
                kafka = development.parent / 'kafka'
                kafka.mkdir()
                source = kafka / 'docker-compose.yaml'
                body = 'INTERNAL://localhost:9093\n--bootstrap-server kafka:9092\n'
                source.write_text(body)
                override = module.prepare(development, root / 'state', ip)
                self.assertEqual(source.read_text(), body)
                text = override.read_text()
                self.assertIn('override HOST_IP := ' + ip, text)
                self.assertNotIn('down', text)
                self.assertNotIn('-v', text)
                self.assertIn('--exit-code-from kafka-init', text)
                self.assertEqual(override.stat().st_mode & 0o777, 0o600)
                self.assertIn('INTERNAL://kafka:9093', override.with_name('docker-compose.yaml').read_text())

    def test_make_propagates_topic_initialization_failure(self):
        module = self.module()
        for exit_code in [0, 19]:
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                development = root / 'scripts/development'
                development.mkdir(parents=True)
                (development.parent / 'kafka').mkdir()
                (development.parent / 'kafka/docker-compose.yaml').write_text(
                    'INTERNAL://localhost:9093\n--bootstrap-server kafka:9092\n')
                (development / 'Makefile').write_text('start-kafka:\n\t@false\nstart-infra: start-kafka\n\t@echo INFRA_READY\n')
                override = module.prepare(development, root / 'state', '192.0.2.13')
                bin_dir = root / 'bin'
                bin_dir.mkdir()
                docker = bin_dir / 'docker'
                docker.write_text('#!/bin/sh\ncase "$*" in *kafka-init*) exit ' + str(exit_code) + ';; esac\n')
                docker.chmod(0o755)
                result = subprocess.run(['make', '-f', 'Makefile', '-f', str(override), 'start-infra'],
                                        cwd=development, env=dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH']),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, exit_code == 0, result.stderr)
                self.assertEqual('INFRA_READY' in result.stdout, exit_code == 0)

    def test_execution_loads_private_inputs_before_make(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            override = directory / 'override.mk'
            args = ['kafka-infra', '--development', str(directory), '--host-ip', '192.0.2.13']
            with patch('sys.argv', args), patch.object(module, 'prepare', return_value=override), \
                 patch.object(module.subprocess, 'run') as run:
                run.return_value.returncode = 17
                self.assertEqual(module.main(), 17)
                self.assertEqual(run.call_args.args[0], ['/usr/local/bin/labctl-with-inputs', 'make', '-f', 'Makefile', '-f', str(override), 'start-infra'])
                self.assertEqual(run.call_args.kwargs['cwd'], directory)

    def test_private_project_target_is_passed_as_literal_make_argument(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            args = ['kafka-infra', '--host-ip', '192.0.2.13', '--target', 'start-extra-kafka']
            with patch('sys.argv', args), patch.object(module, 'prepare', return_value=directory / 'override.mk'), \
                 patch.object(module.subprocess, 'run') as run:
                run.return_value.returncode = 0
                self.assertEqual(module.main(), 0)
                self.assertEqual(run.call_args.args[0][-1], 'start-extra-kafka')
                self.assertNotIn('shell', run.call_args.kwargs)

    def test_unsafe_make_targets_rejected_before_private_files_or_commands(self):
        import contextlib
        import io
        module = self.module()
        for target in ['--eval=bad', 'NAME=value', '../outside', 'start;bad', 'start bad', 'bad\\ntarget', '']:
            with self.subTest(target=target), patch('sys.argv', ['kafka-infra', '--host-ip', '192.0.2.13', '--target', target]), \
                 patch.object(module, 'prepare') as prepare, patch.object(module.subprocess, 'run') as run, \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                module.main()
            self.assertEqual(raised.exception.code, 2)
            prepare.assert_not_called()
            run.assert_not_called()

    def test_installer_includes_kafka_helper(self):
        source = (ROOT / 'herdr-spreader/.config/herdr-spreader/install-pane-shell.py').read_text()
        self.assertIn("ensure_helper(args.project, args.instance, 'kafka-infra')", source)

    def test_invalid_ip_rejected(self):
        with tempfile.TemporaryDirectory() as temporary, self.assertRaises(ValueError):
            self.module().prepare(Path(temporary), Path(temporary), '$(touch bad)')


if __name__ == '__main__':
    unittest.main()
