#!/usr/bin/env python3
"""Мастер самостоятельной установки: API preflight → backup → service → проверка.

Секреты вводятся без эха, сохраняются в root-only EnvironmentFile. Ноды и
PasarGuard не меняются; Nginx настраивается отдельно по примеру в README.
"""
from __future__ import annotations

import argparse
import getpass
import gzip
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from panel.monitoring import MonitorError, PanelAPI, read_config

ROOT = Path(__file__).resolve().parent
TARGET = Path('/opt/pasarguard-monitoring')
CONFIG = Path('/etc/pasarguard-monitoring.env')
UNIT = Path('/etc/systemd/system/pasarguard-monitoring.service')
BACKUPS = Path('/var/backups/pasarguard-monitoring')
GEOIP = Path('/var/lib/pasarguard-monitoring/city.mmdb')
SERVICE = 'pasarguard-monitoring'
DOCKER_TARGET = Path('/opt/pasarguard-monitoring-docker')


def config_text(values):
    lines = []
    for key, value in values.items():
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*', key) or any(c in str(value) for c in '\r\n\x00'):
            raise MonitorError('Недопустимый ключ или перенос строки в конфигурации')
        value = str(value).replace('\\', '\\\\').replace('"', '\\"')
        lines.append('%s="%s"' % (key, value))
    return '\n'.join(lines) + '\n'


def backup_file(path):
    if path.exists():
        BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        destination = BACKUPS / ('%s-%s-%s.bak' % (path.name, stamp, time.time_ns()))
        shutil.copy2(path, destination)
        destination.chmod(0o600)


def write_config(values, destination=None):
    # Сначала формируем/проверяем текст, затем атомарно заменяем файл с правами 0600.
    text = config_text(values)
    destination = destination or CONFIG
    backup_file(destination)
    fd, filename = tempfile.mkstemp(prefix='.pasarguard-monitoring-', dir=str(destination.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.chmod(filename, 0o600)
        os.replace(filename, destination)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


def prompt(label, default=''):
    value = input(label + (' [%s]' % default if default else '') + ': ').strip()
    return value or default


def wizard(values):
    if values.get('ADMIN_PANEL_PASSWORD') and prompt('Сохранить существующие настройки? Y/n', 'Y').lower() != 'n':
        return values, ''
    values['PASARGUARD_URL'] = prompt('URL API PasarGuard (для удалённой панели HTTPS)', values.get('PASARGUARD_URL', ''))
    auth = prompt('Авторизация API: 1 — логин/пароль, 2 — Bearer token', '1')
    if auth not in {'1', '2'}:
        raise MonitorError('Выберите способ авторизации 1 или 2')
    if auth == '2':
        values['PASARGUARD_TOKEN'] = getpass.getpass('Bearer token API (ввод скрыт): ')
        values['PASARGUARD_USERNAME'] = values['PASARGUARD_PASSWORD'] = ''
    else:
        values['PASARGUARD_USERNAME'] = prompt('Логин PasarGuard', values.get('PASARGUARD_USERNAME', ''))
        values['PASARGUARD_PASSWORD'] = getpass.getpass('Пароль PasarGuard (ввод скрыт): ')
        values['PASARGUARD_TOKEN'] = ''
    values['ADMIN_PANEL_USERNAME'] = prompt('Логин панели мониторинга', values.get('ADMIN_PANEL_USERNAME', 'admin'))
    password = getpass.getpass('Новый пароль мониторинга (не менее 16 символов): ')
    if password != getpass.getpass('Повторите пароль мониторинга: '):
        raise MonitorError('Пароли мониторинга не совпадают')
    values['ADMIN_PANEL_PASSWORD'] = password
    print('GeoIP: 1 — бесплатная DB-IP Lite City (CC BY 4.0), 2 — своя MMDB, 3 — подключить позже.')
    print('Условия DB-IP: https://db-ip.com/db/download/ip-to-city-lite; источник указывается на экране.')
    geo = prompt('GeoIP', '3')
    if geo not in {'1', '2', '3'}:
        raise MonitorError('Выберите вариант GeoIP 1, 2 или 3')
    if geo == '1':
        if prompt('Согласны с лицензией DB-IP и загрузкой базы? y/N', 'N').lower() != 'y':
            raise MonitorError('Загрузка GeoIP не согласована; выберите свою базу или подключение позже')
        return values, 'download'
    if geo == '2':
        return values, prompt('Абсолютный путь к локальной City MMDB')
    values['ADMIN_MONITORING_GEOIP'] = ''
    return values, ''


def validate_api(values):
    if len(values.get('ADMIN_PANEL_PASSWORD', '')) < 16 or not values.get('ADMIN_PANEL_USERNAME') or ':' in values.get('ADMIN_PANEL_USERNAME', ''):
        raise MonitorError('Нужен пароль мониторинга от 16 символов и логин без двоеточия')
    # Проверяем сериализацию до любых изменений системы.
    config_text(values)
    try:
        if not .1 <= float(values.get('ADMIN_MONITORING_RATE') or '5') <= 20:
            raise ValueError()
        if int(values.get('ADMIN_MONITORING_INTERVAL') or '120') < 30:
            raise ValueError()
        if not 1 <= int(values.get('ADMIN_MONITORING_MAX_USERS') or '5000') <= 100000:
            raise ValueError()
        for network in values.get('ADMIN_MONITORING_PROXY_NETWORKS', '').split(','):
            if network.strip():
                ipaddress.ip_network(network.strip())
    except ValueError:
        raise MonitorError('Проверьте RATE (0.1–20), INTERVAL (от 30), MAX_USERS (1–100000) и CIDR прокладок') from None
    api = PanelAPI(values.get('PASARGUARD_URL', ''), values.get('PASARGUARD_TOKEN', ''),
                   values.get('PASARGUARD_USERNAME', ''), values.get('PASARGUARD_PASSWORD', ''))
    nodes = api.get('/api/nodes')
    if not isinstance(nodes, dict) or not isinstance(nodes.get('nodes'), list):
        raise MonitorError('PasarGuard вернула неверный формат списка нод')
    print('PASS: авторизация и чтение API PasarGuard')


def dbip_release(html):
    match = re.search(r'<dd>MMDB</dd>(.*?)href=[\'"](https://download\.db-ip\.com/free/dbip-city-lite-\d{4}-\d{2}\.mmdb\.gz)', html, re.S)
    checksum = re.search(r'SHA1SUM</dt>\s*<dd[^>]*>\s*([a-f0-9]{40})\s*</dd>', match.group(1), re.I) if match else None
    if not match or not checksum:
        raise MonitorError('Не найдены ссылка или checksum DB-IP; подключите MMDB вручную')
    return match.group(2), checksum.group(1).lower()


def copy_stream(source, target, maximum):
    count = 0
    while True:
        block = source.read(1024 * 1024)
        if not block:
            return
        count += len(block)
        if count > maximum:
            raise MonitorError('GeoIP-база превысила ожидаемый размер')
        target.write(block)


def prepare_geoip(source, python=None, destination=None, validator=None):
    destination = destination or GEOIP
    if validator is None:
        subprocess.run([str(python), '-m', 'pip', 'install', '--disable-pip-version-check', '-r', str(ROOT/'panel/requirements-geoip.txt')], check=True)
    destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='pasarguard-geoip-') as temporary:
        data = Path(temporary)/'city.mmdb'
        if source == 'download':
            headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://db-ip.com/db/download/ip-to-city-lite'}
            request = urllib.request.Request(headers['Referer'], headers=headers)
            with urllib.request.urlopen(request, timeout=60) as response:
                url, expected = dbip_release(response.read(2*1024*1024).decode('utf-8'))
            zipped = Path(temporary)/'city.mmdb.gz'
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as response, zipped.open('wb') as stream:
                copy_stream(response, stream, 256*1024*1024)
            with gzip.open(zipped, 'rb') as compressed, data.open('wb') as stream:
                copy_stream(compressed, stream, 512*1024*1024)
            digest = hashlib.sha1()
            with data.open('rb') as stream:
                for block in iter(lambda: stream.read(1024*1024), b''):
                    digest.update(block)
            if digest.hexdigest() != expected:
                raise MonitorError('Checksum DB-IP не совпала; база не установлена')
            print('PASS: checksum распакованной DB-IP MMDB совпала с поставщиком')
        else:
            path = Path(source).expanduser().resolve()
            if not path.is_file():
                raise MonitorError('Локальная MMDB не найдена')
            shutil.copyfile(path, data)
        if validator:
            validator(data)
        else:
            subprocess.run([str(python), '-c', 'import maxminddb,sys; db=maxminddb.open_database(sys.argv[1]); db.metadata(); db.close()', str(data)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        backup_file(destination)
        fd, filename = tempfile.mkstemp(prefix='.city-', suffix='.mmdb', dir=str(destination.parent))
        try:
            with os.fdopen(fd, 'wb') as stream, data.open('rb') as source_file:
                shutil.copyfileobj(source_file, stream)
            os.chmod(filename, 0o644)
            os.replace(filename, destination)
        finally:
            if os.path.exists(filename):
                os.unlink(filename)
    return str(destination)


def ensure_venv():
    if importlib.util.find_spec('venv') is None or importlib.util.find_spec('ensurepip') is None:
        if shutil.which('apt-get') is None:
            raise MonitorError('Установите venv/ensurepip для Python 3 и повторите команду')
        subprocess.run(['apt-get', 'update', '-qq'], check=True)
        subprocess.run(['apt-get', 'install', '-y', 'python3-venv'], check=True)


def compose_command(*args):
    return ['docker', 'compose', '-p', SERVICE, '-f', str(DOCKER_TARGET/'compose.yaml'), *args]


def install_docker(values, geo_source, no_start=False):
    """Своя Compose-площадка; конфигурация и база остаются вне контейнера."""
    from urllib.parse import urlsplit
    if urlsplit(values.get('PASARGUARD_URL', '')).hostname in {'localhost', '127.0.0.1', '::1'}:
        raise MonitorError('Для Docker укажите HTTPS-адрес панели, доступный из контейнера; localhost внутри контейнера указывает на него самого')
    subprocess.run(['docker', 'compose', 'version'], check=True, stdout=subprocess.DEVNULL)
    old_id = ''
    if (DOCKER_TARGET/'compose.yaml').exists():
        old_id = subprocess.check_output(compose_command('ps', '-q', 'monitoring'), text=True).strip()
    if not old_id and not no_start:
        with socket.socket() as check:
            try:
                check.bind(('localhost', 8091))
            except OSError:
                raise MonitorError('Порт 8091 занят. Для миграции сначала подготовьте Docker с --no-start, затем остановите старый сервис по README') from None
    DOCKER_TARGET.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(DOCKER_TARGET.iterdir()):
        BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = BACKUPS/('docker-'+str(time.time_ns()))
        # GeoIP и конфигурация сохраняются отдельно при замене, не копируем их дважды.
        shutil.copytree(DOCKER_TARGET, backup, ignore=shutil.ignore_patterns('data', 'monitoring.env', '__pycache__'))
        backup.chmod(0o700)
        if old_id:
            image = subprocess.check_output(['docker', 'inspect', '--format', '{{.Image}}', old_id], text=True).strip()
            tag = 'pasarguard-monitoring-rollback:'+str(time.time_ns())
            subprocess.run(['docker', 'image', 'tag', image, tag], check=True)
            (backup/'image-before.txt').write_text(tag+'\n')
        print('Backup Docker: '+str(backup))
    if ROOT.resolve() != DOCKER_TARGET.resolve():
        for name in ['Dockerfile', '.dockerignore', 'compose.yaml', 'README.md', 'LICENSE', 'THIRD_PARTY.md']:
            shutil.copyfile(ROOT/name, DOCKER_TARGET/name)
        for name in ['panel', 'static']:
            shutil.copytree(ROOT/name, DOCKER_TARGET/name, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    data_dir = DOCKER_TARGET/'data'
    data_dir.mkdir(mode=0o755, exist_ok=True)
    subprocess.run(compose_command('build', 'monitoring'), check=True)
    if geo_source or values.get('ADMIN_MONITORING_GEOIP'):
        source = geo_source or values['ADMIN_MONITORING_GEOIP']
        if not geo_source and source == '/var/lib/pasarguard-monitoring/city.mmdb':
            source = str(data_dir/'city.mmdb') if (data_dir/'city.mmdb').exists() else source
        def validate_geoip(path):
            subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python',
                            '--mount', 'type=bind,source='+str(path)+',target=/check.mmdb,readonly',
                            'pasarguard-monitoring:local', '-c',
                            'import maxminddb; db=maxminddb.open_database("/check.mmdb"); db.metadata(); db.close()'],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        prepare_geoip(source, destination=data_dir/'city.mmdb', validator=validate_geoip)
        values['ADMIN_MONITORING_GEOIP'] = '/var/lib/pasarguard-monitoring/city.mmdb'
    write_config(values, destination=DOCKER_TARGET/'monitoring.env')
    subprocess.run(compose_command('config', '--quiet'), check=True)
    if no_start:
        print('PASS: Docker подготовлен; запуск: cd '+str(DOCKER_TARGET)+' && docker compose -p '+SERVICE+' up -d')
        return
    subprocess.run(compose_command('up', '-d', '--no-build', 'monitoring'), check=True)
    wait_ready()
    print('PASS: Docker-мониторинг готов; конфигурация и GeoIP сохранены отдельно от контейнера.')


def wait_ready():
    for _ in range(20):
        try:
            urllib.request.urlopen('http://localhost:8091/monitoring/', timeout=2).close()
        except urllib.error.HTTPError as error:
            if error.code == 401:
                return
        except OSError:
            pass
        time.sleep(1)
    raise MonitorError('Сервис не подтвердил готовность; проверьте его логи')


def check_source():
    for name in ['install.py', 'panel/monitoring.py', 'panel/server.py', 'panel/container_entrypoint.py', 'panel/healthcheck.py']:
        compile((ROOT/name).read_text(encoding='utf-8'), name, 'exec')
    for name in ['Dockerfile', 'compose.yaml', '.dockerignore', 'panel/pasarguard-monitoring.env.example', 'static/index.html', 'static/app.js', 'static/style.css', 'static/regions.geojson', 'LICENSE']:
        if not (ROOT/name).is_file():
            raise MonitorError('В архиве отсутствует обязательный файл модуля')
    json.loads((ROOT/'static/regions.geojson').read_text(encoding='utf-8'))
    subprocess.run(['bash', '-n', str(ROOT/'panel/pasarguard-monitoring.sh')], check=True)
    print('PASS: исходники, карта и установщик модуля проверены; система не изменена')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-source', action='store_true', help='Проверить скачанные файлы без установки')
    parser.add_argument('--non-interactive', action='store_true', help='Использовать существующий env без вопросов')
    parser.add_argument('--config', type=Path, help='Готовый env; секреты не передаются аргументами')
    parser.add_argument('--no-start', action='store_true', help='Установить файлы, не запускать сервис')
    parser.add_argument('--runtime', choices=['docker', 'systemd'], help='По умолчанию Docker; старые systemd-установки обновляются в прежнем режиме')
    args = parser.parse_args(argv)
    if args.check_source:
        check_source()
        return
    if sys.platform != 'linux' or os.geteuid() != 0:
        raise MonitorError('Запустите установщик от root на Linux')
    runtime = args.runtime or ('docker' if (DOCKER_TARGET/'monitoring.env').exists() else 'systemd' if CONFIG.exists() and UNIT.exists() else 'docker')
    if runtime == 'systemd' and not shutil.which('systemctl'):
        raise MonitorError('Для установки нужен systemd')
    if not args.non_interactive and not sys.stdin.isatty():
        raise MonitorError('Нужен интерактивный терминал (SSH с -t), либо --non-interactive --config FILE')
    default_config = DOCKER_TARGET/'monitoring.env' if runtime == 'docker' else CONFIG
    path = args.config or (default_config if default_config.exists() else CONFIG if runtime == 'docker' and CONFIG.exists() else default_config)
    values = read_config(path) if path.exists() else {}
    if args.non_interactive and not path.exists():
        raise MonitorError('Для --non-interactive нужен готовый env: --config FILE')
    geo_source = ''
    if not args.non_interactive:
        values, geo_source = wizard(values)
    validate_api(values)
    if runtime == 'docker':
        install_docker(values, geo_source, args.no_start)
        return
    own_active = subprocess.run(['systemctl', 'is-active', '--quiet', SERVICE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not own_active:
        with socket.socket() as check:
            try:
                check.bind(('localhost', 8091))
            except OSError:
                raise MonitorError('Порт 8091 уже занят другим сервисом; освободите его перед установкой') from None
    ensure_venv()
    subprocess.run(['bash', str(ROOT/'panel/pasarguard-monitoring.sh'), 'install'], check=True)
    python = TARGET/'venv/bin/python'
    if geo_source or values.get('ADMIN_MONITORING_GEOIP'):
        values['ADMIN_MONITORING_GEOIP'] = prepare_geoip(geo_source or values['ADMIN_MONITORING_GEOIP'], python)
    write_config(values)
    if args.no_start:
        print('PASS: установка завершена; запуск: systemctl enable --now pasarguard-monitoring')
        return
    subprocess.run(['systemctl', 'enable', SERVICE], check=True)
    subprocess.run(['systemctl', 'restart', SERVICE], check=True)
    wait_ready()
    subprocess.run(['bash', str(ROOT/'panel/pasarguard-monitoring.sh'), 'check'], check=True)
    print('PASS: мониторинг готов на http://localhost:8091/monitoring/ (доступ защищён паролем).')
    print('Для внешнего доступа настройте HTTPS reverse proxy по README. Ноды и PasarGuard не менялись.')


if __name__ == '__main__':
    try:
        main()
    except (MonitorError, EOFError, KeyboardInterrupt) as error:
        print('Установка остановлена: '+(str(error) if isinstance(error, MonitorError) else 'ввод прерван'), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, subprocess.CalledProcessError):
        print('Установка остановлена: проверьте файлы/сеть и вывод системной команды. Существующие backup не удалены.', file=sys.stderr)
        sys.exit(1)
