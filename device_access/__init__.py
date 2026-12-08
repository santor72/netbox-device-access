from typing import ClassVar

from netbox.plugins import PluginConfig

from .adapters import OLT_MAN_TIMEOUT


class DeviceAccessConfig(PluginConfig):
    name = "device_access"
    verbose_name = "Device Access"
    description = "Опрос портов и CPE из карточки устройства"
    version = "0.1.0"
    base_url = "device-access"
    min_version = "4.6.0"
    max_version = "4.6.99"
    default_settings: ClassVar = {
        "oltsnmp_url": None,
        "oltsnmp_timeout": 10,
        "olt_man_url": None,
        "olt_man_api_key": None,
        "olt_man_timeout": OLT_MAN_TIMEOUT,
    }

    def ready(self):
        super().ready()
        from dcim.models import Device
        from utilities.permissions import ModelAction, register_model_actions

        register_model_actions(Device, [ModelAction("poll", "Опрос оборудования")])
        from . import views  # noqa: F401  Registers the Device tab.


config = DeviceAccessConfig
