#!/usr/bin/env python3
"""Самостоятельный HTTP-сервер мониторинга без бота и базы данных.

По умолчанию слушает localhost; Docker задаёт адрес явно. TLS обеспечивает reverse proxy.
Basic Auth проверяется здесь для каждого файла и JSON; пароль API остаётся на сервере.
"""
from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import re
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from monitoring import GeoLookup, MonitorError, PanelAPI, SnapshotStore, utc_now

STATIC = Path(__file__).resolve().parents[1] / "static"
MODULE_VERSION = "0.1.0"
API_VERSION = 1
CAPABILITIES = ("monitoring.snapshot", "monitoring.user-details", "ui.embed", "history.memory")
HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'self'",
}
FILES = {"index.html": "text/html; charset=utf-8", "assets/app.js": "application/javascript; charset=utf-8",
         "assets/style.css": "text/css; charset=utf-8", "assets/regions.geojson": "application/geo+json; charset=utf-8"}


def demo_snapshot():
    regions = [("RU-MOW", "Москва", 2440, 2998), ("RU-SPE", "Санкт-Петербург", 723, 839),
               ("RU-ROS", "Ростовская область", 602, 713), ("RU-KDA", "Краснодарский край", 533, 654),
               ("RU-SAM", "Самарская область", 290, 343), ("RU-NIZ", "Нижегородская область", 268, 311),
               ("RU-NVS", "Новосибирская область", 264, 311), ("RU-YAR", "Ярославская область", 249, 262),
               ("RU-SVE", "Свердловская область", 244, 286), ("unknown", "Регион не определён", 42, 51)]
    return {"started_at": utc_now(), "updated_at": utc_now(), "scan_seconds": 14.2, "partial": False,
            "geo_enabled": True, "users_total": 8200, "users_scanned": 8200, "users_failed": 0,
            "truncated": False, "nodes_unavailable": 0, "observed_users": 5613, "observed_ips": 6768,
            "regions": [{"code": code, "name": name, "users": users, "ips": ips} for code, name, users, ips in regions],
            "users": [{"id": 1001, "username": "demo_alex", "status": "active", "online": True,
                       "online_at": utc_now(), "expire": None, "used_traffic": 1250000000, "data_limit": 100000000000,
                       "ips_count": 2, "connections_partial": False, "nodes": ["1", "2"],
                       "cities": [{"city": "Москва", "region": "Москва", "country": "RU"}]},
                      {"id": 1002, "username": "demo_maria", "status": "active", "online": True,
                       "online_at": utc_now(), "expire": None, "used_traffic": 420000000, "data_limit": 100000000000,
                       "ips_count": 1, "connections_partial": False, "nodes": ["3"],
                       "cities": [{"city": "Санкт-Петербург", "region": "Санкт-Петербург", "country": "RU"}]}],
            "nodes": [{"id": index + 1, "name": name, "status": status, "core_version": "26.11.9",
                       "node_version": "0.5.6", "observed_users": users, "partial": False}
                      for index, (name, status, users) in enumerate([
                          ("Германия · Основная", "connected", 2294), ("Финляндия · Север", "connected", 1382),
                          ("Нидерланды · Запад", "connected", 1024), ("Швеция · Резерв", "connected", 584),
                          ("Франция · Европа", "connected", 329), ("Австрия · Резерв", "disabled", 0)])]}


def demo_metadata(user_id):
    app = {"name": "Happ" if user_id == 1001 else "v2rayNG", "version": "3.3.8", "last_seen": utc_now()}
    return {"devices": [{"os": "iOS" if user_id == 1001 else "Android", "os_version": "18.2" if user_id == 1001 else "15",
                         "model": "iPhone" if user_id == 1001 else "Pixel", "type": "Телефон", "last_seen": utc_now(),
                         "created_at": utc_now(), "apps": [app]}],
            "apps": [app], "errors": [], "updated_at": utc_now(), "updates_loaded": 1,
            "updates_total": 1, "devices_truncated": False}


def handler_class(store, username, password, demo=False, api=None):
    expected = "Basic " + base64.b64encode((username + ":" + password).encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # URL может содержать ошибочно вставленный токен — access-log не ведём.
            pass

        def send_body(self, status, body, content_type, extra=None):
            self.send_response(status)
            for name, value in HEADERS.items():
                self.send_header(name, value)
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not demo and not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected.encode()):
                self.send_body(401, b"Authentication required", "text/plain",
                               {"WWW-Authenticate": 'Basic realm="VPN monitoring", charset="UTF-8"'})
                return
            path = urlsplit(self.path).path
            if path == "/api/v1/module":
                with store.lock:
                    state = {"ready": store.snapshot is not None and store.snapshot.get("observed_users") is not None,
                             "collecting": store.collecting, "error": bool(store.error)}
                data = {"module": "pasarguard-monitoring", "version": MODULE_VERSION,
                        "api_version": API_VERSION, "capabilities": CAPABILITIES,
                        "health": state, "demo": demo}
                self.send_body(200, json.dumps(data).encode(), "application/json; charset=utf-8")
                return
            if path == "/monitoring":
                self.send_body(302, b"", "text/plain", {"Location": "/monitoring/"})
                return
            if path == "/api/v1/admin/monitoring":
                payload = store.read()
                payload["demo"] = demo
                self.send_body(200, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")
                return
            detail = re.fullmatch(r"/api/v1/admin/monitoring/users/(\d+)", path)
            if detail:
                try:
                    user_id = int(detail.group(1))
                    if demo:
                        row = next(r for r in store.snapshot["users"] if r["id"] == user_id)
                        data = {"user": row, **demo_metadata(user_id)}
                    else:
                        data = store.user_details(api, user_id)
                except (KeyError, StopIteration):
                    self.send_body(404, b'{"error":{"code":"user_not_found"}}', "application/json")
                    return
                self.send_body(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
                return
            relative = path[len("/monitoring/"):] if path.startswith("/monitoring/") else "!"
            # Строгий список, без преобразования пользовательского пути в путь на диске.
            relative = relative or "index.html"
            if relative not in FILES:
                self.send_body(404, b"Not found", "text/plain")
                return
            filename = relative.replace("assets/", "", 1)
            self.send_body(200, (STATIC / filename).read_bytes(), FILES[relative])

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--host", default="localhost", help="Адрес прослушивания; Docker использует 0.0.0.0")
    parser.add_argument("--demo", action="store_true", help="Локальный пример без запросов к PasarGuard и без авторизации")
    args = parser.parse_args()
    if args.demo and args.host not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("Демонстрация без авторизации разрешена только на localhost")
    username, password = os.getenv("ADMIN_PANEL_USERNAME", "admin"), os.getenv("ADMIN_PANEL_PASSWORD", "")
    if not args.demo and (len(password) < 16 or ":" in username):
        parser.error("Задайте ADMIN_PANEL_PASSWORD длиной от 16 символов и логин без двоеточия")
    store, stop = SnapshotStore(), threading.Event()
    geo = None
    worker = None
    api = None
    if args.demo:
        store.publish(demo_snapshot())
        import time
        store.metadata = {row["id"]: (time.monotonic(), demo_metadata(row["id"])) for row in store.snapshot["users"]}
    else:
        try:
            api = PanelAPI(os.getenv("PASARGUARD_URL", ""), os.getenv("PASARGUARD_TOKEN", ""),
                           os.getenv("PASARGUARD_USERNAME", ""), os.getenv("PASARGUARD_PASSWORD", ""),
                           rate=min(20, max(.1, float(os.getenv("ADMIN_MONITORING_RATE", "5")))))
            geo = GeoLookup(os.getenv("ADMIN_MONITORING_GEOIP", ""), os.getenv("ADMIN_MONITORING_PROXY_NETWORKS", ""))
            interval = max(30, int(os.getenv("ADMIN_MONITORING_INTERVAL", "120")))
            max_users = min(100000, max(1, int(os.getenv("ADMIN_MONITORING_MAX_USERS", "5000"))))
        except (MonitorError, ValueError) as exc:
            parser.error(str(exc) if isinstance(exc, MonitorError) else "Некорректные настройки мониторинга")
        excluded = frozenset(name.strip() for name in os.getenv("ADMIN_MONITORING_EXCLUDED_USERS", "").split(",") if name.strip())
        worker = threading.Thread(target=store.run, args=(api, geo, interval, max_users, stop, excluded), daemon=True)
    server = ThreadingHTTPServer((args.host, args.port), handler_class(store, username, password, args.demo, api))
    server.timeout = 1
    def finish(*_):
        stop.set()
    signal.signal(signal.SIGTERM, finish)
    signal.signal(signal.SIGINT, finish)
    if worker:
        worker.start()
    print("Панель мониторинга готова; маршрут /monitoring/" + (" (демонстрация)" if args.demo else ""), flush=True)
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()
        if worker:
            worker.join(timeout=20)
        if geo and geo.reader and (not worker or not worker.is_alive()):
            geo.reader.close()


if __name__ == "__main__":
    main()
