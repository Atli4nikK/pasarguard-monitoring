#!/usr/bin/env bash
# Установка отдельного сервиса. Ноды и настройки PasarGuard не меняются.
set -euo pipefail
action=${1:-check}
source_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
target=/opt/pasarguard-monitoring
unit=/etc/systemd/system/pasarguard-monitoring.service
config=/etc/pasarguard-monitoring.env
if [[ $EUID -ne 0 ]]; then echo 'FAIL: нужен root'; exit 1; fi
case "$action" in
  install)
    command -v python3 >/dev/null
    python3 -c 'import sys; assert sys.version_info >= (3, 8), "Нужен Python 3.8+"'
    python3 -c 'import venv, ensurepip' || { echo 'FAIL: установите python3-venv или используйте install.sh'; exit 1; }
    # Адресный backup прежней версии и своего unit; env сохраняется на месте.
    if [[ -d "$target" || -f "$unit" ]]; then
      backup="/var/backups/pasarguard-monitoring/$(date -u +%Y%m%dT%H%M%SZ)-$$"
      install -d -m 700 "$backup"
      [[ ! -d "$target" ]] || cp -a "$target" "$backup/code"
      [[ ! -f "$unit" ]] || cp -a "$unit" "$backup/service"
      echo "Backup: $backup"
    fi
    getent passwd pasarguard-monitor >/dev/null || useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin pasarguard-monitor
    install -d -m 755 "$target/panel" "$target/static"
    if [[ "$source_dir" != "$target" ]]; then
      install -m 644 "$source_dir/install.py" "$source_dir/README.md" "$source_dir/LICENSE" "$source_dir/THIRD_PARTY.md" "$target/"
      install -m 644 "$source_dir/panel/monitoring.py" "$source_dir/panel/server.py" "$source_dir/panel/pasarguard-monitoring.sh" "$source_dir/panel/pasarguard-monitoring.env.example" "$source_dir/panel/requirements-geoip.txt" "$target/panel/"
      install -m 644 "$source_dir"/static/* "$target/static/"
    fi
    if [[ ! -x "$target/venv/bin/python" ]]; then python3 -m venv "$target/venv"; fi
    if [[ ! -f "$config" ]]; then install -m 600 "$source_dir/panel/pasarguard-monitoring.env.example" "$config"; fi
    cat > "$unit" <<'UNIT'
[Unit]
Description=Independent PasarGuard monitoring panel
After=network-online.target
Wants=network-online.target

[Service]
User=pasarguard-monitor
Group=pasarguard-monitor
EnvironmentFile=/etc/pasarguard-monitoring.env
ExecStart=/opt/pasarguard-monitoring/venv/bin/python /opt/pasarguard-monitoring/panel/server.py
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    echo "PASS: файлы установлены. Заполните $config; затем systemctl enable --now pasarguard-monitoring"
    echo 'При обновлении уже работающего сервиса выполните systemctl restart pasarguard-monitoring'
    ;;
  check)
    fail=0
    if [[ -f "$config" ]]; then echo 'PASS: конфигурация существует'; else echo 'FAIL: нет конфигурации'; fail=1; fi
    if [[ -f "$target/panel/server.py" && -f "$target/static/regions.geojson" ]]; then echo 'PASS: файлы модуля существуют'; else echo 'FAIL: не все файлы установлены'; fail=1; fi
    if systemctl is-active --quiet pasarguard-monitoring; then echo 'PASS: сервис активен'; else echo 'FAIL: сервис не активен'; fail=1; fi
    exit "$fail"
    ;;
  uninstall)
    if [[ -f "$unit" ]]; then
      systemctl disable --now pasarguard-monitoring
      rm -- "$unit"
      systemctl daemon-reload
    fi
    echo "PASS: сервис отключён; код $target, конфигурация и backup сохранены"
    ;;
  *) echo 'Использование: pasarguard-monitoring.sh install|check|uninstall'; exit 2 ;;
esac
