from django.urls import path

from . import views
from .api.views import DeviceTabPoll

urlpatterns = [
    path("adapters/", views.AdapterList.as_view(), name="devicetypeadapter_list"),
    path("adapters/add/", views.AdapterEdit.as_view(), name="devicetypeadapter_add"),
    path("adapters/<int:pk>/", views.AdapterDetail.as_view(), name="devicetypeadapter"),
    path(
        "adapters/<int:pk>/edit/",
        views.AdapterEdit.as_view(),
        name="devicetypeadapter_edit",
    ),
    path(
        "adapters/<int:pk>/delete/",
        views.AdapterDelete.as_view(),
        name="devicetypeadapter_delete",
    ),
    path(
        "devices/<int:pk>/<str:operation>/", DeviceTabPoll.as_view(), name="device_poll"
    ),
]
