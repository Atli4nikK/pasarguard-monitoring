#!/usr/bin/env bash
# Скачать только публичный модуль и открыть мастер установки через терминал.
set -euo pipefail
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  echo 'PasarGuard Monitoring: install.sh [--runtime docker|systemd] [--check-source | --non-interactive --config FILE | --no-start]'
  echo 'Новая установка — Docker Compose; прежние systemd-установки сохраняют свой режим.'
  exit 0
fi
command -v python3 >/dev/null || { echo 'Нужен python3 (sudo apt-get install python3).' >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
python3 - "$stage" <<'PY'
import io, pathlib, sys, urllib.request, zipfile
url = 'https://codeload.github.com/Atli4nikK/pasarguard-monitoring/zip/refs/heads/master'
request = urllib.request.Request(url, headers={'User-Agent': 'pasarguard-monitoring-installer'})
with urllib.request.urlopen(request, timeout=60) as response:
    raw = response.read(8 * 1024 * 1024 + 1)
if len(raw) > 8 * 1024 * 1024:
    raise SystemExit('Архив модуля неожиданно большой; установка остановлена')
archive = zipfile.ZipFile(io.BytesIO(raw))
prefix = 'pasarguard-monitoring-master/'
files = ('install.py', 'Dockerfile', 'compose.yaml', '.dockerignore', 'README.md', 'LICENSE', 'THIRD_PARTY.md',
         'panel/monitoring.py', 'panel/server.py', 'panel/pasarguard-monitoring.sh',
         'panel/container_entrypoint.py', 'panel/healthcheck.py',
         'panel/pasarguard-monitoring.env.example', 'panel/requirements-geoip.txt',
         'static/index.html', 'static/app.js', 'static/style.css', 'static/regions.geojson')
root = pathlib.Path(sys.argv[1])
# Не используем extractall: произвольные пути и symlink из архива не создаются.
for name in files:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(archive.read(prefix + name))
PY
case " ${*} " in
  *' --check-source '*|*' --non-interactive '*) python3 "$stage/install.py" "$@" ;;
  *)
    if [[ ! -r /dev/tty ]]; then
      echo 'Нужен интерактивный терминал (SSH с -t), либо --non-interactive --config FILE.' >&2
      exit 1
    fi
    python3 "$stage/install.py" "$@" </dev/tty
    ;;
esac
