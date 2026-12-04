"""Готовность HTTP и обязательной авторизации, без передачи пароля в healthcheck."""
import sys
import urllib.error
import urllib.request

try:
    urllib.request.urlopen('http://localhost:8091/monitoring/', timeout=2).close()
except urllib.error.HTTPError as error:
    sys.exit(0 if error.code == 401 else 1)
except OSError:
    sys.exit(1)
sys.exit(1)
