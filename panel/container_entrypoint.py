#!/usr/bin/env python3
"""Прочитать root-only конфигурацию и запустить процесс с UID/GID 10001.

Секреты не проходят через Compose env_file и не попадают в конфигурацию образа.
После смены UID стартовые SETUID/SETGID capabilities сбрасываются ядром Linux.
"""
import os
import sys

from monitoring import MonitorError, read_config


def main():
    try:
        values = read_config('/run/secrets/monitoring.env')
        if any(not key.startswith(('PASARGUARD_', 'ADMIN_PANEL_', 'ADMIN_MONITORING_')) for key in values):
            raise MonitorError('В Docker-конфигурации разрешены только настройки мониторинга')
        os.environ.update(values)
        if os.geteuid() == 0:
            os.setgroups([])
            os.setgid(10001)
            os.setuid(10001)
        if not sys.argv[1:]:
            raise MonitorError('Не задана команда контейнера')
        os.execvp(sys.argv[1], sys.argv[1:])
    except (MonitorError, OSError):
        print('Не удалось прочитать конфигурацию или запустить процесс мониторинга', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
