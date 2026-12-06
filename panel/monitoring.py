"""Независимый мониторинг PasarGuard: API → снимок без секретов → веб-панель.

Только чтение официального API. В браузер передаются агрегаты и выбранные поля
пользователей, без IP, HWID, ключей и подписок. Бот и его БД не нужны.
"""
from __future__ import annotations

import ipaddress
import json
import re
import shlex
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path


class MonitorError(Exception):
    """Безопасная для отображения ошибка, без тела ответа и учётных данных."""


def read_config(path):
    """EnvironmentFile без shell/Compose-подстановок: пароль остаётся буквальным."""
    values = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, raw = line.partition('=')
        if not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            raise MonitorError('Неверный формат конфигурации; используйте пример env')
        try:
            parts = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            raise MonitorError('Неверные кавычки в конфигурации') from None
        if len(parts) > 1:
            raise MonitorError('Значения с пробелами должны быть в двойных кавычках')
        values[key] = parts[0] if parts else ''
    return values


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Не отправляем Bearer на другой адрес даже при ошибке reverse proxy.
        return None


class PanelAPI:
    def __init__(self, url, token="", username="", password="", rate=5, timeout=15):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise MonitorError("PASARGUARD_URL: нужен HTTP(S) адрес без пароля и query")
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise MonitorError("Для удалённой PasarGuard нужен HTTPS")
        if not token and not (username and password):
            raise MonitorError("Задайте PASARGUARD_TOKEN либо логин и пароль PasarGuard")
        self.url = url.rstrip("/")
        self.token, self.username, self.password = token, username, password
        self.rate, self.timeout = max(float(rate), .1), timeout
        self.next_request = 0.0
        self.opener = urllib.request.build_opener(NoRedirect())
        self.request_lock = threading.RLock()

    def _request(self, path, form=None):
        delay = self.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_request = time.monotonic() + 1 / self.rate
        headers = {"Accept": "application/json"}
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif self.token:
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(self.url + path, data=body, headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise MonitorError("Слишком большой ответ PasarGuard")
            return json.loads(raw)
        except urllib.error.HTTPError as exc:
            raise MonitorError("PasarGuard HTTP %s" % exc.code) from None
        except (OSError, ValueError):
            raise MonitorError("PasarGuard недоступна или вернула некорректный JSON") from None

    def get(self, path):
        with self.request_lock:
            return self._get(path)

    def _get(self, path):
        if not self.token:
            self.login()
        try:
            return self._request(path)
        except MonitorError as exc:
            if str(exc) != "PasarGuard HTTP 401" or not self.username or not self.password:
                raise
            self.login()
            return self._request(path)

    def login(self):
        data = self._request("/api/admin/token", {"username": self.username, "password": self.password})
        self.token = data.get("access_token", "") if isinstance(data, dict) else ""
        if not self.token:
            raise MonitorError("PasarGuard не выдала access_token")


def point_in_ring(lon, lat, ring):
    """Проверка попадания в кольцо; Чукотка продолжается за 180° долготы."""
    lon = lon if lon >= 0 else lon + 360
    inside = False
    previous = ring[-1]
    for current in ring:
        x1, y1 = previous
        x2, y2 = current
        x1 = x1 if x1 >= 0 else x1 + 360
        x2 = x2 if x2 >= 0 else x2 + 360
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
        previous = current
    return inside


class RegionMap:
    """Сопоставление координат GeoIP с ISO-регионом для баз без iso_code."""
    def __init__(self):
        data = json.loads((Path(__file__).resolve().parents[1] / "static" / "regions.geojson").read_text(encoding="utf-8"))
        self.names = {f["properties"]["code"]: f["properties"]["name"] for f in data["features"]}
        self.polygons = []
        for feature in data["features"]:
            geometry = feature["geometry"]
            polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
            for polygon in polygons:
                xs = [p[0] if p[0] >= 0 else p[0] + 360 for p in polygon[0]]
                ys = [p[1] for p in polygon[0]]
                self.polygons.append((min(xs), min(ys), max(xs), max(ys), feature["properties"]["code"], polygon))

    def locate(self, lat, lon):
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            return None
        lon = lon if lon >= 0 else lon + 360
        for left, bottom, right, top, code, polygon in self.polygons:
            if left <= lon <= right and bottom <= lat <= top and point_in_ring(lon, lat, polygon[0]):
                if not any(point_in_ring(lon, lat, hole) for hole in polygon[1:]):
                    return code
        return None


class GeoLookup:
    def __init__(self, filename="", ignored_networks=""):
        self.reader = None
        self.provider = None
        self.regions = None
        self.ignored = [ipaddress.ip_network(value.strip()) for value in ignored_networks.split(",") if value.strip()]
        if filename:
            try:
                import maxminddb
                self.reader = maxminddb.open_database(filename)
                self.provider = "dbip" if "dbip" in self.reader.metadata().database_type.lower().replace("-", "") else "maxmind"
                self.regions = RegionMap()
            except ImportError:
                raise MonitorError("Для GeoIP установите maxminddb") from None
            except (OSError, ValueError):
                raise MonitorError("Не удалось открыть локальную GeoIP MMDB") from None

    def lookup(self, value):
        address = ipaddress.ip_address(value)
        if not self.reader or not address.is_global or any(address in net for net in self.ignored):
            return ("unknown", "Регион не определён", None, None)
        record = self.reader.get(str(address)) or {}
        country = record.get("country", {}).get("iso_code", "")
        if country != "RU":
            return ("outside", "За пределами России", None, None) if country else ("unknown", "Регион не определён", None, None)
        divisions = record.get("subdivisions") or []
        division = divisions[0] if divisions else {}
        code = division.get("iso_code")
        location = record.get("location") or {}
        code = "RU-" + code if code and not code.startswith("RU-") else code
        if not code and self.regions:
            code = self.regions.locate(location.get("latitude"), location.get("longitude"))
        if not code:
            return ("unknown", "Регион не определён", None, None)
        names = division.get("names") or {}
        name = self.regions.names.get(code) if self.regions else None
        return (code, name or names.get("ru") or names.get("en") or code,
                location.get("latitude"), location.get("longitude"))

    def city(self, value):
        """Приблизительный город соединения; адрес и координаты не возвращаем."""
        address = ipaddress.ip_address(value)
        if not self.reader or not address.is_global or any(address in net for net in self.ignored):
            return {"city": None, "region": None, "country": None}
        record = self.reader.get(str(address)) or {}
        names = record.get("city", {}).get("names") or {}
        divisions = record.get("subdivisions") or [{}]
        regions = divisions[0].get("names") or {}
        return {"city": safe_text(names.get("ru") or names.get("en")) or None,
                "region": safe_text(regions.get("ru") or regions.get("en")) or None,
                "country": safe_text(record.get("country", {}).get("iso_code")) or None}


def safe_text(value, limit=100):
    return " ".join(str(value or "").split())[:limit]


def client_from_agent(value):
    """Только известное имя/версия клиента, без сырого User-Agent и его секретов."""
    agent = str(value or "")[:1024]
    names = {"happ": "Happ", "incy": "Incy", "v2rayng": "v2rayNG", "v2rayn": "v2rayN",
             "hiddify": "Hiddify", "streisand": "Streisand", "shadowrocket": "Shadowrocket",
             "nekobox": "NekoBox", "nekoray": "NekoRay", "clash": "Clash", "clash-verge": "Clash Verge",
             "mihomo": "Mihomo", "sing-box": "sing-box", "singbox": "sing-box", "flclash": "FlClash",
             "karing": "Karing", "v2box": "V2Box", "fo xray": "FoXray", "foxray": "FoXray",
             "rabbit hole": "RabbitHole", "rabbithole": "RabbitHole", "dodo": "Dodo"}
    for key in sorted(names, key=len, reverse=True):
        match = re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?:[/ v]+(\d+(?:\.\d+){0,4}))?(?![a-z])", agent, re.I)
        if match:
            return {"name": names[key], "version": match.group(1) or None}
    browser = bool(re.search(r"Mozilla/|Chrome/|Safari/|Firefox/|Edg/", agent, re.I))
    return {"name": "Браузер" if browser else "Неизвестный клиент", "version": None}


def device_os(value):
    value = safe_text(value).lower()
    for pattern, name in [("openwrt", "OpenWrt"), ("routeros", "RouterOS"), ("android", "Android"),
                          ("ipados", "iPadOS"), ("ios", "iOS"), ("mac", "macOS"),
                          ("windows", "Windows"), ("linux", "Linux")]:
        if pattern in value:
            return name
    return "Не определена"


def load_user_metadata(api, user_id):
    """HWID сопоставляет клиент с устройством только внутри этой функции."""
    errors = []
    try:
        payload = api.get("/api/user/%d/hwids" % user_id)
        hwids = payload.get("hwids") if isinstance(payload, dict) else None
        if not isinstance(hwids, list):
            raise MonitorError("Некорректный список устройств")
    except MonitorError:
        hwids = []
        errors.append("Список устройств недоступен")
    try:
        payload = api.get("/api/user/by-id/%d/sub_update?offset=0&limit=50" % user_id)
        updates = payload.get("updates") if isinstance(payload, dict) else None
        if not isinstance(updates, list):
            raise MonitorError("Некорректный список обновлений подписки")
        updates_total = payload.get("count")
    except MonitorError:
        updates, updates_total = [], None
        errors.append("История VPN-клиентов недоступна")
    apps, by_hwid = {}, {}
    for update in sorted((u for u in updates if isinstance(u, dict)), key=lambda u: str(u.get("created_at") or ""), reverse=True)[:50]:
        app = client_from_agent(update.get("user_agent"))
        app["last_seen"] = update.get("created_at")
        key = (app["name"], app["version"])
        apps.setdefault(key, app)
        hwid = update.get("hwid")
        if isinstance(hwid, str) and hwid:
            by_hwid.setdefault(hwid, {}).setdefault(key, app)
    devices = []
    for item in hwids[:100]:
        if not isinstance(item, dict):
            continue
        os_name = device_os(item.get("device_os"))
        model = safe_text(item.get("device_model"))
        if os_name in {"OpenWrt", "RouterOS"} or re.search(r"router|роутер", model, re.I):
            kind = "Роутер"
        elif "ipad" in model.lower() or os_name == "iPadOS":
            kind = "Планшет"
        elif os_name == "iOS":
            kind = "Телефон"
        elif os_name == "Android":
            kind = "Телефон / планшет"
        elif os_name in {"Windows", "macOS"}:
            kind = "Компьютер"
        else:
            kind = "Не определён"
        devices.append({"os": os_name, "os_version": safe_text(item.get("os_version")), "model": model,
                        "type": kind, "last_seen": item.get("last_used_at"), "created_at": item.get("created_at"),
                        "apps": list(by_hwid.get(item.get("hwid"), {}).values())})
    return {"devices": devices, "apps": list(apps.values()), "errors": errors,
            "updated_at": utc_now(), "updates_loaded": min(len(updates), 50), "updates_total": updates_total,
            "devices_truncated": len(hwids) > 100}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def collect(api, geo, max_users=2000, stop=None, on_nodes=None, excluded_users=()):
    """Один ограниченный проход. Отсутствие ответа не считается нулём онлайн."""
    started = time.monotonic()
    started_at = utc_now()
    node_data = api.get("/api/nodes")
    raw_nodes = node_data.get("nodes") if isinstance(node_data, dict) else None
    if not isinstance(raw_nodes, list):
        raise MonitorError("PasarGuard: неверный формат списка нод")
    nodes = []
    node_users = {}
    failed_nodes = set()
    infrastructure_ips = set()
    for node in raw_nodes:
        try:
            infrastructure_ips.add(str(ipaddress.ip_address(node.get("address", ""))))
        except ValueError:
            pass
        node_id = str(node["id"])
        node_users[node_id] = set()
        # Белый список: address, api_key, server_ca и message не покидают сборщик.
        nodes.append({"id": node["id"], "name": str(node.get("name") or "Нода"),
                      "status": str(node.get("status") or "unknown"),
                      "core_version": node.get("core_version") or node.get("xray_version"),
                      "node_version": node.get("node_version"),
                      "uplink": node.get("uplink", 0), "downlink": node.get("downlink", 0)})
    if on_nodes:
        on_nodes({"started_at": started_at, "updated_at": utc_now(), "scan_seconds": 0,
                  "partial": True, "geo_enabled": bool(geo.reader), "geo_provider": geo.provider, "users_total": None,
                  "users_scanned": 0, "users_failed": 0, "truncated": False, "nodes_unavailable": 0,
                  "observed_users": None, "observed_ips": None, "regions": [],
                  "users": [],
                  "nodes": [dict(node, observed_users=None, partial=True) for node in nodes]})
    users = []
    offset = 0
    total = None
    while len(users) < max_users:
        if stop and stop.is_set():
            raise MonitorError("Сбор остановлен")
        limit = min(200, max_users - len(users))
        page = api.get("/api/users?" + urllib.parse.urlencode({
            "offset": offset, "limit": limit, "load_sub": "false", "is_protocol": "false"}))
        batch = page.get("users") if isinstance(page, dict) else None
        if not isinstance(batch, list):
            raise MonitorError("PasarGuard: неверный формат списка пользователей")
        if isinstance(page.get("total"), int):
            total = page["total"]
        users.extend(batch[:limit])
        offset += len(batch)
        if len(batch) < limit or (total is not None and offset >= total):
            break
    truncated = (total is None and len(users) >= max_users) or (total is not None and total > len(users))
    regions = {}
    observed_users, observed_ips, seen_users = set(), set(), set()
    failures = 0
    successful = 0
    excluded = 0
    user_rows = []
    for user in users:
        if stop and stop.is_set():
            raise MonitorError("Сбор остановлен")
        user_id = user.get("id")
        if not isinstance(user_id, int) or user_id in seen_users:
            continue
        seen_users.add(user_id)
        if user.get("username") in excluded_users:
            excluded += 1
            continue
        user_row = {"id": user_id, "username": safe_text(user.get("username")),
                    "status": safe_text(user.get("status")), "online_at": user.get("online_at"),
                    "expire": user.get("expire"), "used_traffic": user.get("used_traffic"),
                    "data_limit": user.get("data_limit"), "online": None, "ips_count": None,
                    "cities": [], "nodes": [], "connections_partial": False}
        user_rows.append(user_row)
        try:
            result = api.get("/api/node/online_stats/%s/ip" % user_id)
            stats = result.get("nodes") if isinstance(result, dict) else None
            if not isinstance(stats, dict):
                raise MonitorError("Некорректная статистика IP")
        except MonitorError:
            failures += 1
            continue
        successful += 1
        user_ips, user_cities, user_nodes = set(), {}, set()
        for node_id, item in stats.items():
            if item is None or not isinstance(item, dict) or not isinstance(item.get("ips"), dict):
                failed_nodes.add(str(node_id))
                user_row["connections_partial"] = True
                continue
            for value, count in item["ips"].items():
                if not isinstance(count, (int, float)) or count <= 0:
                    continue
                try:
                    ip = str(ipaddress.ip_address(value))
                except ValueError:
                    continue
                node_users.setdefault(str(node_id), set()).add(user_id)
                observed_users.add(user_id)
                observed_ips.add(ip)
                user_ips.add(ip)
                user_nodes.add(str(node_id))
                if ip not in infrastructure_ips and hasattr(geo, "city"):
                    city = geo.city(ip)
                    user_cities[(city["country"], city["region"], city["city"])] = city
                code, name, lat, lon = ("unknown", "Регион не определён", None, None) if ip in infrastructure_ips else geo.lookup(ip)
                region = regions.setdefault(code, {"code": code, "name": name, "users": set(),
                                                   "ips": set(), "latitude": lat, "longitude": lon})
                region["users"].add(user_id)
                region["ips"].add(ip)
        user_row.update(online=bool(user_ips) if user_ips or not user_row["connections_partial"] else None,
                        ips_count=len(user_ips), cities=list(user_cities.values()), nodes=sorted(user_nodes))
    partial = bool(truncated or failures or failed_nodes or len(seen_users) != len(users))
    counts_known = bool(successful or len(users) == excluded)
    for node in nodes:
        node["observed_users"] = len(node_users[str(node["id"])]) if counts_known else None
        node["partial"] = partial
    rows = [dict(row, users=len(row["users"]), ips=len(row["ips"])) for row in regions.values()]
    rows.sort(key=lambda row: (-row["users"], row["name"]))
    return {"started_at": started_at, "updated_at": utc_now(),
            "scan_seconds": round(time.monotonic() - started, 1), "partial": partial,
            "geo_enabled": bool(geo.reader), "geo_provider": geo.provider, "users_total": total,
            "users_scanned": successful, "users_failed": failures, "users_excluded": excluded, "truncated": truncated,
            "nodes_unavailable": len(failed_nodes),
            "observed_users": len(observed_users) if counts_known else None,
            "observed_ips": len(observed_ips) if counts_known else None,
            "nodes": nodes, "regions": rows, "users": user_rows}


class SnapshotStore:
    """Атомарная замена снимка; неудачный опрос сохраняет предыдущие данные."""
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = None
        self.error = None
        self.collecting = False
        self.metadata = {}
        self.metadata_lock = threading.Lock()
        # Ограниченная история процесса: только агрегаты и безопасные статусы нод.
        self.history = deque(maxlen=720)
        self.events = deque(maxlen=100)
        self.node_states = {}

    def publish(self, snapshot):
        """Зафиксировать завершённый проход и переходы состояний под одним lock."""
        with self.lock:
            stamp = snapshot["updated_at"]
            if not self.history:
                self.events.append({"time": stamp, "kind": "started"})
            states = {str(n["id"]): n["status"] for n in snapshot.get("nodes", [])}
            for node in snapshot.get("nodes", []):
                previous = self.node_states.get(str(node["id"]))
                if previous is not None and previous != node["status"]:
                    self.events.append({"time": stamp, "kind": "node", "name": node["name"],
                                        "before": previous, "after": node["status"]})
            if self.error:
                self.events.append({"time": stamp, "kind": "recovered"})
            self.node_states = states
            self.history.append({"time": stamp, "users": snapshot.get("observed_users"),
                                 "ips": snapshot.get("observed_ips"), "partial": snapshot.get("partial", True),
                                 "connected": sum(n["status"] == "connected" for n in snapshot.get("nodes", [])),
                                 "nodes": len(states), "scan_seconds": snapshot.get("scan_seconds")})
            self.snapshot, self.error = snapshot, None

    def failed(self, message):
        """В журнал пишем факт сбоя, без исключений и тела ответа API."""
        with self.lock:
            if not self.error:
                self.events.append({"time": utc_now(), "kind": "failed"})
            self.error = message

    def read(self):
        with self.lock:
            snapshot = self.snapshot
            if snapshot and "users" in snapshot:
                users = []
                for row in snapshot["users"]:
                    meta = self.metadata.get(row["id"])
                    users.append(dict(row, metadata_updated_at=meta[1]["updated_at"] if meta else None,
                                      metadata_errors=meta[1]["errors"] if meta else [],
                                      devices_count=len(meta[1]["devices"]) if meta and not meta[1]["errors"] else None,
                                      oses=sorted({d["os"] for d in meta[1]["devices"]}) if meta else [],
                                      apps=sorted({a["name"] for a in meta[1]["apps"]}) if meta else []))
                snapshot = dict(snapshot, users=users,
                                metadata_loaded=sum(bool(row["metadata_updated_at"]) and not row["metadata_errors"] for row in users),
                                metadata_failed=sum(bool(row["metadata_errors"]) for row in users))
            return {"snapshot": snapshot, "error": self.error, "collecting": self.collecting,
                    "history": list(self.history), "events": list(self.events)}

    def user_details(self, api, user_id):
        with self.lock:
            row = next((r for r in (self.snapshot or {}).get("users", []) if r["id"] == user_id), None)
        if row is None:
            raise KeyError(user_id)
        meta = self._metadata(api, user_id, ttl=300)
        return {"user": row, **meta}

    def _metadata(self, api, user_id, ttl=3600):
        # Один запрос карточки не создаёт дубликаты фонового запроса того же HWID.
        with self.metadata_lock:
            with self.lock:
                cached = self.metadata.get(user_id)
            if cached and time.monotonic() - cached[0] < ttl:
                return cached[1]
            meta = load_user_metadata(api, user_id)
            with self.lock:
                self.metadata[user_id] = (time.monotonic(), meta)
            return meta

    def run(self, api, geo, interval, max_users, stop, excluded_users=()):
        def first_nodes(snapshot):
            with self.lock:
                # Последующие проходы не обнуляют уже показанные счётчики.
                if self.snapshot is None or self.snapshot.get("observed_users") is None:
                    self.snapshot = snapshot
        while not stop.is_set():
            with self.lock:
                self.collecting = True
            try:
                snapshot = collect(api, geo, max_users, stop, first_nodes, excluded_users)
                self.publish(snapshot)
                with self.lock:
                    live_ids = {row["id"] for row in snapshot["users"]}
                    self.metadata = {key: value for key, value in self.metadata.items() if key in live_ids}
                # Постепенно обогащаем список, не делая два лишних запроса на каждый
                # аккаунт в каждом проходе. Карточка запрашивает сведения сразу.
                candidates = sorted(snapshot["users"], key=lambda r: (not r["online"], not bool(r["online_at"])))
                refreshed = 0
                for row in candidates:
                    if stop.is_set() or refreshed >= 25:
                        break
                    with self.lock:
                        cached = self.metadata.get(row["id"])
                    if cached and time.monotonic() - cached[0] < (60 if cached[1]["errors"] else 3600):
                        continue
                    self._metadata(api, row["id"], ttl=60 if cached and cached[1]["errors"] else 3600)
                    refreshed += 1
            except MonitorError as exc:
                self.failed(str(exc))
            except Exception:
                # Ни тела API, ни секретов из исключения в HTTP и логи не пишем.
                self.failed("Ошибка сбора; проверьте совместимость API и GeoIP")
            finally:
                with self.lock:
                    self.collecting = False
            stop.wait(interval)
