from dcim.models import DeviceType
from django import forms
from netbox.forms import NetBoxModelForm

from .models import DeviceTypeAdapter


class DeviceTypeChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, device_type):
        return f"{device_type.manufacturer} / {device_type.model}"


class DeviceTypeAdapterForm(NetBoxModelForm):
    device_type = DeviceTypeChoiceField(
        queryset=DeviceType.objects.select_related("manufacturer"),
        label="Модель устройства",
    )

    class Meta:
        model = DeviceTypeAdapter
        fields = ("device_type", "adapter")
