import re
from dataclasses import dataclass
from datetime import datetime
from ipaddress import ip_address
from math import isfinite
from typing import ClassVar, Protocol
from urllib.parse import quote, urlsplit

import requests

from .errors import AccessError


@dataclass(frozen=True)
class Target:
    address: str


class Adapter(Protocol):
    label: ClassVar[str]

    def initial_ports(self, interfaces): ...
    def get_ports(self, device: Target, refresh: bool): ...
    def get_cpes(self, device: Target, port: str, refresh: bool): ...
    def get_cpe(self, device: Target, port: str, cpe_id: str, refresh: bool): ...


PORT = re.compile(r"(?:gpon-olt_|epon-olt_)?([0-9]{1,3})/([0-9]{1,3})/([0-9]{1,3})")
ONU = re.compile(r"[1-9][0-9]{0,8}")
STATUS = {
    "online": "online",
    "offline": "offline",
    "los": "offline",
    "dying gasp": "offline",
    "auth failed": "offline",
}


def port_coordinates(value):
    match = PORT.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    coordinates = tuple(map(int, match.groups()))
    shelf, slot, port = coordinates
    if 1 <= shelf <= 255 and 1 <= slot <= 255 and 1 <= port <= 255:
        return coordinates
    return None


def observed(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("Missing source timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Missing source offset")
    return value


def text_value(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("Invalid text field")
    normalized = value.strip().lower()
    if normalized in {"", "unknown", "n/a", "none"} or normalized.startswith(
        ("no such object", "no such instance")
    ):
        return None
    return value


def measurement(value):
    # The legacy executor uses the string "0" for missing measurement OIDs.
    if isinstance(value, bool) or value == "0":
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if isfinite(number) else None


def unique_items(rows, convert):
    if not isinstance(rows, list):
        raise TypeError("Expected a list")
    items = [convert(row) for row in rows]
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("Duplicate identifiers")
    return items


class ZTEOltsnmp:
    label = "ZTE / oltsnmp"
    vendor_profile: ClassVar[str | None] = None

    def __init__(self, config):
        self.config = config

    def initial_ports(self, interfaces):
        ports = [
            {"id": name, "name": name}
            for name in interfaces
            if name.startswith(("gpon-olt_", "epon-olt_")) and port_coordinates(name)
        ]
        return sorted(ports, key=lambda port: port_coordinates(port["id"]))

    def _request(self, route, device, refresh, **params):
        url = self.config.get("oltsnmp_url")
        try:
            if not isinstance(url, str):
                raise TypeError
            url = url.strip()
            parsed = urlsplit(url)
            timeout = float(self.config.get("oltsnmp_timeout", 10))
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.query
                or parsed.fragment
                or not isfinite(timeout)
                or timeout <= 0
            ):
                raise ValueError
        except (TypeError, ValueError):
            raise AccessError(
                409, "executor_not_configured", "Настройте URL и таймаут oltsnmp."
            ) from None
        params["olt_ip"] = device.address
        if self.vendor_profile is not None:
            params["vendor"] = self.vendor_profile
        if refresh:
            params["nocache"] = "true"
        try:
            response = requests.get(
                f"{url.rstrip('/')}/{route}",
                params=params,
                timeout=timeout,
                allow_redirects=False,
            )
            if response.status_code == 504:
                raise requests.Timeout
            if response.status_code == 404 and route == "onup":
                body = response.json()
                detail = body.get("detail") if isinstance(body, dict) else None
                if isinstance(detail, dict) and detail.get("code") == "cpe_not_found":
                    raise AccessError(404, "cpe_not_found", "CPE не найден.")
            if response.status_code != 200:
                raise requests.HTTPError
            return response.json(), response.headers.get("X-Observed-At")
        except requests.Timeout:
            raise AccessError(
                504, "executor_timeout", "Истекло время ожидания oltsnmp."
            ) from None
        except (requests.RequestException, ValueError):
            raise AccessError(502, "executor_error", "Ошибка ответа oltsnmp.") from None

    def _result(self, key, data, timestamp):
        try:
            return {"observed_at": observed(timestamp), key: data()}
        except (TypeError, ValueError, KeyError):
            raise AccessError(
                502,
                "invalid_executor_response",
                "Некорректные данные или время наблюдения oltsnmp.",
            ) from None

    @staticmethod
    def _port(row):
        if not isinstance(row, dict) or not port_coordinates(row.get("id")):
            raise ValueError("Invalid port")
        name = text_value(row["name"])
        if name is None:
            raise ValueError("Missing port name")
        result = {"id": row["id"], "name": name}
        if row.get("ifindex") is not None:
            if type(row["ifindex"]) is not int or row["ifindex"] <= 0:
                raise ValueError("Invalid ifindex")
            result["ifindex"] = row["ifindex"]
        return result

    def get_ports(self, device, refresh):
        body, _ = self._request("ports", device, refresh)
        if not isinstance(body, dict):
            body = {}
        return self._result(
            "ports",
            lambda: unique_items(body["ports"], self._port),
            body.get("observed_at"),
        )

    @staticmethod
    def _validate_port(port):
        if not port_coordinates(port):
            raise AccessError(
                400, "invalid_port", "Некорректный идентификатор порта ZTE."
            )

    @staticmethod
    def _summary(row, port):
        if not isinstance(row, dict) or type(row.get("onu_id")) not in {str, int}:
            raise ValueError("Missing ONU identifier")
        onu_id = str(row["onu_id"])
        if not ONU.fullmatch(onu_id):
            raise ValueError("Invalid ONU identifier")
        _, slot, pon = port_coordinates(port)
        if row.get("board", slot) != slot or row.get("pon", pon) != pon:
            raise ValueError("Unexpected ONU coordinates")
        status = text_value(row.get("status")) or ""
        return {
            "id": onu_id,
            "status": STATUS.get(status.strip().lower(), "unknown"),
            "status_raw": row.get("status") or None,
            "serial_number": text_value(row.get("serial_number")),
            "type": text_value(row.get("onu_type")),
            "model": text_value(row.get("model")),
            "vendor": text_value(row.get("vendor")),
        }

    def get_cpes(self, device, port, refresh):
        self._validate_port(port)
        body, timestamp = self._request("onus-new", device, refresh, port=port)
        return self._result(
            "cpes",
            lambda: unique_items(body, lambda row: self._summary(row, port)),
            timestamp,
        )

    def get_cpe(self, device, port, cpe_id, refresh):
        self._validate_port(port)
        if not isinstance(cpe_id, str) or not ONU.fullmatch(cpe_id):
            raise AccessError(400, "invalid_cpe_id", "Некорректный идентификатор ONU.")
        body, timestamp = self._request(
            "onup", device, refresh, port=port, onu_id=cpe_id
        )

        def detail():
            cpe = self._summary(body, port)
            if cpe["id"] != cpe_id:
                raise ValueError("Unexpected ONU identifier")
            reason = text_value(body.get("offline_reason"))
            raw_date = body.get("last_offline")
            if raw_date is not None and not isinstance(raw_date, str):
                raise TypeError("Invalid last offline value")
            event_time = body.get("last_offline_at")
            cpe.update(
                last_offline_at=observed(event_time)
                if event_time is not None
                else None,
                last_offline_raw=raw_date,
                last_offline_reason=(
                    "power_loss"
                    if reason and reason.strip().lower() == "poweroff"
                    else "unknown"
                    if body.get("offline_reason")
                    else None
                ),
                last_offline_reason_raw=body.get("offline_reason") or None,
                distance_m=measurement(body.get("gpon_optical_distance")),
                olt_rx_dbm=measurement(body.get("olt_rx_power")),
                onu_rx_dbm=measurement(body.get("rx_power")),
                onu_tx_dbm=measurement(body.get("tx_power")),
            )
            return cpe

        return self._result("cpe", detail, timestamp)


OLT_MAN_TIMEOUT = 90
GPON_PORT = re.compile(r"(?:gpon-olt_|gpon_olt-)([0-9]{1,3}/[0-9]{1,3}/[0-9]{1,3})")
OLT_MAN_PHASES = {
    "working": "online",
    **dict.fromkeys(
        (
            "offline",
            "los",
            "dyinggasp",
            "sfi",
            "lofi",
            "losi",
            "roguedyinggasp",
            "disabled",
            "authfailed",
        ),
        "offline",
    ),
}
ONU_NOT_FOUND = re.compile(
    r"OLT error: %(?:Error|Code)\s*\d*\s*[:：]?\s*(?:"
    r"ONU (?:does not exist|not exist|is not found|not found)|No such ONU)\.?\s*",
    re.IGNORECASE,
)


def gpon_port(value):
    match = GPON_PORT.fullmatch(value) if isinstance(value, str) else None
    coordinates = port_coordinates(match[1]) if match else None
    if coordinates:
        return "gpon-olt_" + "/".join(map(str, coordinates))
    return None


def optional_raw_text(value):
    if value is not None and not isinstance(value, str):
        raise TypeError("Invalid text field")
    return value if value and value.strip() else None


def olt_man_cpe(cpe_id, phase, serial, *, onu_type=None, model=None, vendor=None):
    phase = optional_raw_text(phase)
    return {
        "id": cpe_id,
        "status": OLT_MAN_PHASES.get((phase or "").strip().lower(), "unknown"),
        "status_raw": phase,
        "serial_number": text_value(serial),
        "type": text_value(onu_type),
        "model": text_value(model),
        "vendor": text_value(vendor),
    }


def latest_offline(history):
    if not isinstance(history, list):
        raise TypeError("Invalid history")
    events = []
    for row in history:
        if not isinstance(row, dict):
            raise TypeError("Invalid history row")
        raw = optional_raw_text(row.get("OfflineTime"))
        if not raw or raw.strip() in {"0000-00-00 00:00:00", "0000-00-00T00:00:00"}:
            continue
        try:
            if not re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:", raw):
                raise ValueError("Invalid event time")
            event = datetime.fromisoformat(raw)
        except ValueError:
            return None, None
        events.append((event, raw, optional_raw_text(row.get("Cause"))))
    if not events or len({event.utcoffset() is None for event, _, _ in events}) > 1:
        return None, None
    latest = max(event for event, _, _ in events)
    rows = {(raw, reason) for event, raw, reason in events if event == latest}
    return rows.pop() if len(rows) == 1 else (None, None)


class OltMan:
    label = "ZTE GPON / OLT Manager"

    def __init__(self, config):
        self.config = config

    def initial_ports(self, interfaces):
        ports = {port for name in interfaces if (port := gpon_port(name))}
        return [
            {"id": port, "name": port} for port in sorted(ports, key=port_coordinates)
        ]

    def _request(self, route, **params):
        try:
            url = self.config.get("olt_man_url")
            key = self.config.get("olt_man_api_key")
            if not isinstance(url, str) or not isinstance(key, str):
                raise TypeError
            url, key = url.strip().rstrip("/"), key.strip()
            parsed = urlsplit(url)
            timeout = float(self.config.get("olt_man_timeout", OLT_MAN_TIMEOUT))
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or not parsed.path.endswith("/api/v1")
                or parsed.query
                or parsed.fragment
                or not key
                or not isfinite(timeout)
                or timeout <= 0
            ):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise AccessError(
                409,
                "executor_not_configured",
                "Настройте URL API v1, ключ и таймаут OLT Manager.",
            ) from None
        try:
            response = requests.get(
                f"{url}/{route}",
                params=params,
                headers={"X-API-Key": key},
                timeout=timeout,
                allow_redirects=False,
            )
            status = response.status_code
            if status == 504:
                raise requests.Timeout
            if route == "olt/lookup" and status == 404:
                raise AccessError(
                    404, "olt_not_found", "OLT с таким IP не найдена в OLT Manager."
                )
            if route == "olt/lookup" and status == 409:
                raise AccessError(
                    409,
                    "ambiguous_olt",
                    "IP соответствует нескольким OLT в OLT Manager.",
                )
            if status in {401, 403}:
                raise AccessError(
                    502,
                    "executor_error",
                    "OLT Manager отклонил API-ключ или доступ к операции.",
                )
            if status == 503:
                raise AccessError(
                    502, "executor_error", "OLT недоступна через OLT Manager."
                )
            if status == 404 and route == "onu/info":
                body = response.json()
                error = body.get("error") if isinstance(body, dict) else None
                if isinstance(error, str) and ONU_NOT_FOUND.fullmatch(error):
                    raise AccessError(404, "cpe_not_found", "CPE не найден.")
            if status != 200:
                raise requests.HTTPError
            body = response.json()
        except requests.Timeout:
            raise AccessError(
                504, "executor_timeout", "Истекло время ожидания OLT Manager."
            ) from None
        except (requests.RequestException, ValueError):
            raise AccessError(
                502, "executor_error", "Ошибка ответа OLT Manager."
            ) from None
        if isinstance(body, dict) and body.get("ok") is False:
            raise AccessError(
                502, "executor_error", "OLT Manager вернул ошибку опроса."
            )
        if (
            not isinstance(body, dict)
            or body.get("ok") is not True
            or not isinstance(body.get("data"), dict)
        ):
            raise self._invalid_response()
        return body["data"], response.headers.get("X-Observed-At")

    @staticmethod
    def _invalid_response():
        return AccessError(
            502,
            "invalid_executor_response",
            "Некорректные данные или время наблюдения OLT Manager.",
        )

    def _lookup(self, device):
        data, _ = self._request("olt/lookup", ip=device.address)
        try:
            name, address = data["olt"], data["ip"]
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[\w.\- ]{1,128}", name)
                or name != name.strip()
                or name in {"", ".", ".."}
                or not isinstance(address, str)
                or ip_address(address) != ip_address(device.address)
            ):
                raise ValueError
        except (TypeError, ValueError, KeyError):
            raise self._invalid_response() from None
        return name

    def _poll(self, operation, device, route, convert, **params):
        # All three routes in API v1 perform an observation on every call.
        olt = self._lookup(device)
        if route == "onu/info":
            params["olt"] = olt
        data, timestamp = self._request(route.format(olt=quote(olt, safe="")), **params)
        try:
            if data["olt"] != olt:
                raise ValueError("Unexpected OLT")
            return {"observed_at": observed(timestamp), operation: convert(data)}
        except (TypeError, ValueError, KeyError, OverflowError):
            raise self._invalid_response() from None

    @staticmethod
    def _port(row):
        if not isinstance(row, dict):
            raise TypeError("Invalid port")
        port, ifindex = row["id"], row["ifindex"]
        if (
            not port
            or gpon_port(port) != port
            or type(ifindex) is not int
            or ifindex <= 0
        ):
            raise ValueError("Invalid GPON port")
        name = text_value(row["name"])
        if name is None:
            raise ValueError("Missing port name")
        return {"id": port, "name": name, "ifindex": ifindex}

    @staticmethod
    def _validate_port(port):
        canonical = gpon_port(port)
        if canonical is None:
            raise AccessError(
                400, "invalid_port", "Некорректный идентификатор порта GPON."
            )
        return canonical

    def get_ports(self, device, refresh):
        def convert(data):
            ports = unique_items(data["ports"], self._port)
            if len({port["ifindex"] for port in ports}) != len(ports):
                raise ValueError("Duplicate ifIndex")
            return ports

        return self._poll("ports", device, "olt/{olt}/ports", convert)

    def get_cpes(self, device, port, refresh):
        port = self._validate_port(port)
        prefix = f"gpon-onu_{port.removeprefix('gpon-olt_')}:"

        def summary(row):
            if not isinstance(row, dict):
                raise TypeError("Invalid ONU")
            address = row["onu_addr"]
            if not isinstance(address, str) or not address.startswith(prefix):
                raise ValueError("Unexpected ONU coordinates")
            cpe_id = address[len(prefix) :]
            if not ONU.fullmatch(cpe_id):
                raise ValueError("Invalid ONU identifier")
            return olt_man_cpe(
                cpe_id,
                row.get("phase"),
                row.get("sn"),
                onu_type=row.get("type"),
                model=row.get("model"),
                vendor=row.get("vendor"),
            )

        def convert(data):
            if data["port"] != port:
                raise ValueError("Unexpected GPON port")
            return unique_items(data["states"], summary)

        return self._poll("cpes", device, "port/{olt}/state", convert, port=port)

    def get_cpe(self, device, port, cpe_id, refresh):
        port = self._validate_port(port)
        if not isinstance(cpe_id, str) or not ONU.fullmatch(cpe_id):
            raise AccessError(400, "invalid_cpe_id", "Некорректный идентификатор ONU.")
        address = f"gpon-onu_{port.removeprefix('gpon-olt_')}:{cpe_id}"

        def convert(data):
            if data["onu"] != address:
                raise ValueError("Unexpected ONU coordinates")
            info, signals = data["info"], data["signals"]
            if not isinstance(info, dict) or not isinstance(signals, dict):
                raise TypeError("Invalid ONU details")
            info = {key.casefold(): value for key, value in info.items()}
            cpe = olt_man_cpe(
                cpe_id,
                info.get("phase state"),
                info.get("serial number"),
                onu_type=info.get("type"),
                model=info.get("model"),
                vendor=info.get("vendor"),
            )
            distance = text_value(info.get("onu distance"))
            metres = re.fullmatch(
                r"([0-9]+(?:\.[0-9]+)?)\s*m", distance or "", re.IGNORECASE
            )
            raw, cause = latest_offline(data["history"])
            event_time = data["last_offline_at"]
            normalized_cause = (cause or "").strip().lower()
            cpe.update(
                last_offline_at=observed(event_time)
                if event_time is not None
                else None,
                last_offline_raw=raw,
                last_offline_reason=(
                    "power_loss"
                    if normalized_cause in {"dyinggasp", "dying gasp", "poweroff"}
                    else "unknown"
                    if cause
                    else None
                ),
                last_offline_reason_raw=cause,
                distance_m=measurement(float(metres[1])) if metres else None,
                olt_rx_dbm=measurement(signals.get("olt_rx")),
                onu_rx_dbm=measurement(signals.get("onu_rx")),
                onu_tx_dbm=measurement(signals.get("onu_tx")),
            )
            return cpe

        return self._poll("cpe", device, "onu/info", convert, onu=address)


class ZTEC300Oltsnmp(ZTEOltsnmp):
    label = "ZTE C300 / oltsnmp"
    vendor_profile = "zte300"


ADAPTERS: dict[str, type[Adapter]] = {
    "zte_oltsnmp": ZTEOltsnmp,
    "olt_man": OltMan,
    "zte300_oltsnmp": ZTEC300Oltsnmp,
}
