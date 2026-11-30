from django.urls import path

from . import views

urlpatterns = [
    path("ports/", views.PortsView.as_view(), name="ports"),
    path("cpes/", views.CPEsView.as_view(), name="cpes"),
    path("cpe/", views.CPEView.as_view(), name="cpe"),
]
