import re
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import ClassVar, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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


class ZTEOltsnmp:
    label = "ZTE / oltsnmp"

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
    def _items(rows, convert):
        if not isinstance(rows, list):
            raise TypeError("Expected a list")
        items = [convert(row) for row in rows]
        if len({item["id"] for item in items}) != len(items):
            raise ValueError("Duplicate identifiers")
        return items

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
            lambda: self._items(body["ports"], self._port),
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
            lambda: self._items(body, lambda row: self._summary(row, port)),
            timestamp,
        )

    def _offline_at(self, raw, address):
        zones = self.config.get("olt_timezones", {})
        try:
            zone = ZoneInfo(zones[address])
            local = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
            return None
        first = local.replace(tzinfo=zone, fold=0)
        if first.utcoffset() != local.replace(tzinfo=zone, fold=1).utcoffset():
            return None
        return first.isoformat()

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
            cpe.update(
                last_offline_at=self._offline_at(raw_date, device.address),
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


ADAPTERS: dict[str, type[Adapter]] = {"zte_oltsnmp": ZTEOltsnmp}
