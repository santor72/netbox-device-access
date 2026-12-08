from dcim.models import Device
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from .errors import AccessError
from .forms import DeviceTypeAdapterForm
from .models import DeviceTypeAdapter
from .service import adapter_for, can_poll, initial_ports
from .tables import DeviceTypeAdapterTable


@register_model_view(Device, name="device_access", path="ports-and-cpe")
class DeviceAccessTab(generic.ObjectView):
    queryset = Device.objects.all()
    template_name = "device_access/device_tab.html"
    tab = ViewTab(label="Порты и CPE", permission="dcim.view_device")
    actions = ()

    def get_extra_context(self, request, instance):
        context = {"can_poll": can_poll(request.user, instance), "ports": []}
        try:
            adapter = adapter_for(instance)
            context["ports"] = initial_ports(instance, adapter)
            context["adapter_label"] = adapter.label
        except AccessError as exc:
            context["configuration_error"] = str(exc)
        return context


class AdapterList(generic.ObjectListView):
    queryset = DeviceTypeAdapter.objects.select_related("device_type__manufacturer")
    table = DeviceTypeAdapterTable


class AdapterDetail(generic.ObjectView):
    queryset = DeviceTypeAdapter.objects.all()
    template_name = "device_access/adapter_detail.html"


class AdapterEdit(generic.ObjectEditView):
    queryset = DeviceTypeAdapter.objects.all()
    form = DeviceTypeAdapterForm


class AdapterDelete(generic.ObjectDeleteView):
    queryset = DeviceTypeAdapter.objects.all()
