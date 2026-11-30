from django.db import models
from django.urls import reverse
from netbox.models import NetBoxModel

from .adapters import ADAPTERS


class DeviceTypeAdapter(NetBoxModel):
    device_type = models.OneToOneField(
        "dcim.DeviceType",
        on_delete=models.CASCADE,
        related_name="access_adapter",
        verbose_name="модель устройства",
    )
    adapter = models.CharField(
        max_length=64,
        choices=[(key, adapter.label) for key, adapter in ADAPTERS.items()],
        verbose_name="адаптер",
    )

    class Meta:
        ordering = ("device_type",)
        verbose_name = "соответствие модели и адаптера"
        verbose_name_plural = "соответствия моделей и адаптеров"

    def __str__(self):
        return f"{self.device_type} / {self.get_adapter_display()}"

    def get_absolute_url(self):
        return reverse("plugins:device_access:devicetypeadapter", args=[self.pk])
