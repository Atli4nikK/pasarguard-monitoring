"""Проверки мастера без root, systemd, сети и настоящих учётных данных."""
import io
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('monitoring_installer', ROOT/'install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def settings():
    return {'PASARGUARD_URL': 'https://panel.example.com', 'PASARGUARD_TOKEN': 'synthetic-token',
            'ADMIN_PANEL_USERNAME': 'admin', 'ADMIN_PANEL_PASSWORD': 'synthetic-test-password'}


class ConfigTests(unittest.TestCase):
    def test_roundtrip_special_characters_without_shell_expansion(self):
        values = settings()
        values['ADMIN_PANEL_PASSWORD'] = 'quotes " slash \\ dollar $ tick ` hash # spaces'
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/'input.env'
            path.write_text(installer.config_text(values), encoding='utf-8')
            self.assertEqual(installer.read_config(path), values)

    def test_reject_newline_and_invalid_key(self):
        for values in [{'PASSWORD': 'one\ntwo'}, {'INVALID KEY': 'value'}]:
            with self.assertRaises(installer.MonitorError):
                installer.config_text(values)

    def test_atomic_config_preserves_backup(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = root/'monitoring.env'
            config.write_text('OLD="value"\n', encoding='utf-8')
            with patch.object(installer, 'CONFIG', config), patch.object(installer, 'BACKUPS', root/'backups'):
                installer.write_config(settings())
            self.assertEqual(installer.read_config(config), settings())
            self.assertEqual(next((root/'backups').iterdir()).read_text(), 'OLD="value"\n')
            if os.name == 'posix':
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_invalid_config_does_not_call_api(self):
        with patch.object(installer, 'PanelAPI') as api:
            with self.assertRaises(installer.MonitorError):
                installer.validate_api(dict(settings(), ADMIN_PANEL_PASSWORD='short'))
            with self.assertRaises(installer.MonitorError):
                installer.validate_api(dict(settings(), ADMIN_MONITORING_RATE='invalid'))
            api.assert_not_called()


class GeoTests(unittest.TestCase):
    def test_download_metadata_requires_official_host_and_checksum(self):
        html = '<dd>MMDB</dd><dt>SHA1SUM</dt><dd class="small">'+'a'*40+'</dd><a href="https://download.db-ip.com/free/dbip-city-lite-2026-12.mmdb.gz">'
        self.assertEqual(installer.dbip_release(html), ('https://download.db-ip.com/free/dbip-city-lite-2026-12.mmdb.gz', 'a'*40))
        for bad in [html.replace('download.db-ip.com', 'other.example.com'), html.replace('a'*40, 'invalid')]:
            with self.assertRaises(installer.MonitorError):
                installer.dbip_release(bad)

    def test_stream_limit(self):
        with self.assertRaises(installer.MonitorError):
            installer.copy_stream(io.BytesIO(b'too large'), io.BytesIO(), 2)

    def test_local_geoip_replacement_keeps_old_database(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            source, target = root/'source.mmdb', root/'installed.mmdb'
            source.write_bytes(b'new database')
            target.write_bytes(b'old database')
            with patch.object(installer, 'GEOIP', target), patch.object(installer, 'BACKUPS', root/'backups'), patch.object(installer.subprocess, 'run'):
                self.assertEqual(installer.prepare_geoip(str(source), Path('python')), str(target))
            self.assertEqual(target.read_bytes(), b'new database')
            self.assertEqual(next((root/'backups').iterdir()).read_bytes(), b'old database')


class MainTests(unittest.TestCase):
    def test_interactive_requires_terminal_before_reading_secrets(self):
        with patch.object(installer.sys, 'platform', 'linux'), patch.object(installer.os, 'geteuid', return_value=0, create=True), \
             patch.object(installer.shutil, 'which', return_value='/mock/bin/systemctl'), \
             patch.object(installer.sys.stdin, 'isatty', return_value=False), patch.object(installer, 'validate_api') as api:
            with self.assertRaises(installer.MonitorError):
                installer.main([])
            api.assert_not_called()

    def invoke(self, args, config, run):
        with patch.object(installer.sys, 'platform', 'linux'), patch.object(installer.os, 'geteuid', return_value=0, create=True), \
             patch.object(installer.shutil, 'which', return_value='/mock/bin/systemctl'), \
             patch.object(installer, 'validate_api') as api, patch.object(installer, 'ensure_venv'), \
             patch.object(installer, 'write_config') as write, patch.object(installer.subprocess, 'run', side_effect=run):
            installer.main(['--runtime', 'systemd', '--non-interactive', '--config', str(config)]+args)
            return api, write

    def test_missing_config_stops_before_api_or_installation(self):
        with tempfile.TemporaryDirectory() as name:
            commands = []
            with self.assertRaises(installer.MonitorError):
                self.invoke([], Path(name)/'missing.env', lambda command, **kw: commands.append(command))
            self.assertEqual(commands, [])

    def test_no_start_does_not_enable_or_restart_service(self):
        with tempfile.TemporaryDirectory() as name:
            config = Path(name)/'input.env'
            config.write_text(installer.config_text(settings()), encoding='utf-8')
            commands = []
            def run(command, **kwargs):
                commands.append(command)
                return SimpleNamespace(returncode=0)
            api, write = self.invoke(['--no-start'], config, run)
            api.assert_called_once()
            write.assert_called_once_with(settings())
            self.assertTrue(any(command[0]=='bash' and command[-1]=='install' for command in commands))
            self.assertFalse(any('enable' in command or 'restart' in command for command in commands))

    def test_start_requires_authenticated_http_server(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as name:
            config = Path(name)/'input.env'
            config.write_text(installer.config_text(settings()), encoding='utf-8')
            commands = []
            def run(command, **kwargs):
                commands.append(command)
                return SimpleNamespace(returncode=0)
            with patch.object(installer.urllib.request, 'urlopen', side_effect=urllib.error.HTTPError('http://localhost:8091', 401, 'Unauthorized', {}, None)):
                self.invoke([], config, run)
            self.assertEqual(sum('restart' in command for command in commands), 1)
            self.assertTrue(any(command[-1]=='check' for command in commands))


class DockerTests(unittest.TestCase):
    def test_docker_does_not_accept_localhost_api(self):
        with patch.object(installer.subprocess, 'run') as command:
            with self.assertRaises(installer.MonitorError):
                installer.install_docker(dict(settings(), PASARGUARD_URL='http://localhost:8000'), '', True)
            command.assert_not_called()

    def test_docker_no_start_builds_and_keeps_secret_in_file(self):
        with tempfile.TemporaryDirectory() as name:
            target = Path(name)/'docker'
            commands = []
            def run(command, **kwargs):
                commands.append(command)
                return SimpleNamespace(returncode=0)
            with patch.object(installer, 'DOCKER_TARGET', target), patch.object(installer, 'BACKUPS', Path(name)/'backups'), \
                 patch.object(installer.subprocess, 'run', side_effect=run):
                installer.install_docker(settings(), '', no_start=True)
            self.assertEqual(installer.read_config(target/'monitoring.env'), settings())
            self.assertTrue((target/'compose.yaml').exists())
            self.assertTrue((target/'data').is_dir())
            self.assertTrue(any('build' in command for command in commands))
            self.assertFalse(any('up' in command for command in commands))
            self.assertNotIn(settings()['ADMIN_PANEL_PASSWORD'], str(commands))

    def test_geoip_docker_validation_does_not_install_host_packages(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            source = root/'source.mmdb'
            source.write_bytes(b'checked database')
            with patch.object(installer.subprocess, 'run') as command:
                validated = []
                installer.prepare_geoip(str(source), destination=root/'data/city.mmdb', validator=lambda path: validated.append(path.read_bytes()))
                command.assert_not_called()
            self.assertEqual(validated, [b'checked database'])


if __name__ == '__main__':
    unittest.main()
