from ipaddress import ip_address

from dcim.choices import InterfaceTypeChoices
from dcim.models import Device, Interface
from django.apps import apps
from django.conf import settings

from .adapters import ADAPTERS, Target
from .errors import AccessError
from .models import DeviceTypeAdapter

OPERATIONS = {"ports": (), "cpes": ("port",), "cpe": ("port", "cpe_id")}
SELECT = ("primary_ip4", "primary_ip6")


def query_value(params, key):
    values = params.getlist(key)
    if len(values) > 1 or (values and not values[0].strip()):
        raise AccessError(400, "invalid_parameter", f"Некорректный параметр {key}.")
    return values[0] if values else None


def find_by_name(queryset, name):
    device = queryset.filter(name=name).order_by("pk").first()
    if device is not None or not apps.is_installed("netbox_oxidized_sync"):
        return device

    from netbox_oxidized_sync.models import DeviceAlias, normalize_alias

    aliases = DeviceAlias.objects.filter(normalized_value=normalize_alias(name))
    return queryset.filter(pk__in=aliases.values("device_id")).order_by("pk").first()


def resolve_device(user, params):
    name, ip = (query_value(params, key) for key in ("name", "ip"))
    if (name is None) == (ip is None):
        raise AccessError(
            400, "invalid_selector", "Укажите ровно один селектор name или ip."
        )
    queryset = Device.objects.restrict(user, "view").select_related(*SELECT)
    if name is not None:
        device = find_by_name(queryset, name)
    else:
        try:
            address = ip_address(ip)
            if "%" in ip:
                raise ValueError
        except ValueError:
            raise AccessError(
                400, "invalid_ip", "Укажите IP-адрес без маски и зоны."
            ) from None
        ip = str(address)
        field = f"primary_ip{address.version}__address__net_host"
        devices = list(queryset.filter(**{field: ip})[:2])
        if len(devices) > 1:
            raise AccessError(
                409, "ambiguous_device", "IP соответствует нескольким устройствам."
            )
        device = devices[0] if devices else None
    if device is None:
        raise AccessError(404, "device_not_found", "Устройство не найдено.")
    return device, ip


def can_poll(user, device):
    return (
        user.has_perm("dcim.poll_device")
        and Device.objects.restrict(user, "poll").filter(pk=device.pk).exists()
    )


def adapter_for(device):
    mapping = DeviceTypeAdapter.objects.filter(
        device_type_id=device.device_type_id
    ).first()
    if mapping is None or mapping.adapter not in ADAPTERS:
        raise AccessError(
            409, "adapter_not_configured", "Для модели устройства требуется адаптер."
        )
    return ADAPTERS[mapping.adapter](settings.PLUGINS_CONFIG["device_access"])


def initial_ports(device):
    adapter = adapter_for(device)
    interfaces = (
        Interface.objects.filter(device=device)
        .exclude(
            type__in=(
                InterfaceTypeChoices.TYPE_VIRTUAL,
                InterfaceTypeChoices.TYPE_BRIDGE,
                InterfaceTypeChoices.TYPE_LAG,
            )
        )
        .values_list("name", flat=True)
    )
    return adapter.initial_ports(interfaces)


def poll(user, device, operation, params, matched_ip=None):
    if not can_poll(user, device):
        raise AccessError(403, "poll_forbidden", "Нет права опроса устройства.")
    refresh = query_value(params, "refresh")
    if refresh not in {None, "true", "false"}:
        raise AccessError(
            400, "invalid_refresh", "Параметр refresh принимает true или false."
        )
    arguments = {}
    for key in OPERATIONS[operation]:
        value = query_value(params, key)
        if value is None:
            raise AccessError(400, "missing_parameter", f"Укажите {key}.")
        arguments[key] = value
    if matched_ip is None:
        primary = device.primary_ip
        if primary is None:
            raise AccessError(
                409, "missing_primary_ip", "У устройства отсутствует primary IP."
            )
        matched_ip = str(primary.address.ip)

    adapter = adapter_for(device)
    return getattr(adapter, f"get_{operation}")(
        Target(matched_ip), refresh=refresh == "true", **arguments
    )
