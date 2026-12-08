from dcim.models import Device
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    inline_serializer,
)
from netbox.api.authentication import TokenAuthentication
from rest_framework import serializers
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..errors import AccessError
from ..service import OPERATIONS, SELECT, poll, resolve_device


class PortSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()
    ifindex = serializers.IntegerField(required=False)


class CPESerializer(serializers.Serializer):
    id = serializers.CharField()
    status = serializers.ChoiceField(choices=("online", "offline", "unknown"))
    status_raw = serializers.CharField(allow_null=True)
    serial_number = serializers.CharField(allow_null=True)
    type = serializers.CharField(allow_null=True)
    model = serializers.CharField(allow_null=True)
    vendor = serializers.CharField(allow_null=True)


class CPEDetailSerializer(CPESerializer):
    last_offline_at = serializers.DateTimeField(allow_null=True)
    last_offline_raw = serializers.CharField(allow_null=True)
    last_offline_reason = serializers.CharField(allow_null=True)
    last_offline_reason_raw = serializers.CharField(allow_null=True)
    distance_m = serializers.FloatField(allow_null=True)
    olt_rx_dbm = serializers.FloatField(allow_null=True)
    onu_rx_dbm = serializers.FloatField(allow_null=True)
    onu_tx_dbm = serializers.FloatField(allow_null=True)


class ErrorSerializer(serializers.Serializer):
    code = serializers.CharField()
    detail = serializers.CharField()


def schema(operation, payload):
    return extend_schema(
        operation_id=f"device_access_{operation}",
        tags=["device-access"],
        description="Укажите ровно один из name и ip. Для опроса требуется действие poll на устройстве.",
        parameters=[
            # NetBox adds serializer field controls for GET operations by default.
            *(
                OpenApiParameter(key, exclude=True)
                for key in ("fields", "omit", "brief")
            ),
            OpenApiParameter(
                "name",
                str,
                description="Точное имя устройства, затем алиас при включённом netbox-oxidized-sync. "
                "На каждом этапе выбирается первое видимое устройство по ID.",
            ),
            OpenApiParameter("ip", str, description="Primary IPv4 или IPv6 без маски."),
            OpenApiParameter(
                "refresh", bool, default=False, description="Запросить свежие данные."
            ),
            *(
                OpenApiParameter(key, str, required=True)
                for key in OPERATIONS[operation]
            ),
        ],
        responses={
            200: inline_serializer(
                f"DeviceAccess{operation.title()}Result",
                {"observed_at": serializers.DateTimeField(), operation: payload},
            ),
            400: OpenApiResponse(ErrorSerializer, "Неверные параметры"),
            403: OpenApiResponse(ErrorSerializer, "Нет права опроса"),
            404: OpenApiResponse(
                ErrorSerializer, "Устройство, OLT в сервисе опроса или CPE не найдены"
            ),
            409: OpenApiResponse(
                ErrorSerializer, "Неоднозначный селектор или отсутствует настройка"
            ),
            502: OpenApiResponse(ErrorSerializer, "Ошибка сервиса опроса оборудования"),
            504: OpenApiResponse(
                ErrorSerializer, "Таймаут сервиса опроса оборудования"
            ),
        },
    )


class PollView(APIView):
    authentication_classes = (TokenAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)

    @staticmethod
    def run(request, operation, pk=None):
        try:
            if operation not in OPERATIONS:
                raise AccessError(404, "operation_not_found", "Операция не найдена.")
            if pk is None:
                device, ip = resolve_device(request.user, request.query_params)
            else:
                device = (
                    Device.objects.restrict(request.user, "view")
                    .select_related(*SELECT)
                    .filter(pk=pk)
                    .first()
                )
                if device is None:
                    raise AccessError(404, "device_not_found", "Устройство не найдено.")
                ip = None
            result = poll(
                request.user, device, operation, request.query_params, matched_ip=ip
            )
            return Response(result, headers={"Cache-Control": "no-store"})
        except AccessError as exc:
            return Response(
                {"code": exc.code, "detail": str(exc)},
                status=exc.status,
                headers={"Cache-Control": "no-store"},
            )


class PortsView(PollView):
    @schema("ports", PortSerializer(many=True))
    def get(self, request):
        return self.run(request, "ports")


class CPEsView(PollView):
    @schema("cpes", CPESerializer(many=True))
    def get(self, request):
        return self.run(request, "cpes")


class CPEView(PollView):
    @schema("cpe", CPEDetailSerializer())
    def get(self, request):
        return self.run(request, "cpe")


class DeviceTabPoll(PollView):
    authentication_classes = (SessionAuthentication,)

    @extend_schema(exclude=True)
    def get(self, request, pk, operation):
        return self.run(request, operation, pk=pk)
