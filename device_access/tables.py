import django_tables2 as tables
from netbox.tables import NetBoxTable
from netbox.tables.columns import ActionsColumn

from .models import DeviceTypeAdapter


class DeviceTypeAdapterTable(NetBoxTable):
    actions = ActionsColumn(actions=("edit", "delete"))
    manufacturer = tables.Column(
        accessor="device_type__manufacturer", verbose_name="Производитель"
    )
    device_type = tables.Column(linkify=True)
    adapter = tables.Column(linkify=True)

    class Meta(NetBoxTable.Meta):
        model = DeviceTypeAdapter
        fields = ("pk", "manufacturer", "device_type", "adapter", "actions")
        default_columns = ("manufacturer", "device_type", "adapter", "actions")
