"""Run with NetBox's manage.py test device_access_netbox."""

import json
import logging
from copy import deepcopy
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock, patch

from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from ipam.models import IPAddress
from requests import Timeout
from rest_framework.test import APIClient
from users.models import ObjectPermission, Token, User

from device_access.models import DeviceTypeAdapter

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures/device_access/oltsnmp.json").read_text()
)
API = "/api/plugins/device-access/"
OLT_MAN_FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures/device_access/olt_man.json").read_text()
)
OBSERVED = "2026-12-08T11:00:00Z"


def olt_man_response(data=None, *, status=200, observed=OBSERVED, body=None):
    return Mock(
        status_code=status,
        json=Mock(
            return_value=body if body is not None else {"ok": True, "data": data}
        ),
        headers={"X-Observed-At": observed} if observed is not None else {},
    )


class DeviceAccessTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        manufacturer = Manufacturer.objects.create(name="ZTE", slug="zte")
        cls.model = DeviceType.objects.create(
            manufacturer=manufacturer, model="C320", slug="c320"
        )
        cls.second_model = DeviceType.objects.create(
            manufacturer=manufacturer, model="C300", slug="c300"
        )
        site = Site.objects.create(name="Test site", slug="test-site")
        role = DeviceRole.objects.create(name="OLT", slug="olt")
        cls.device = Device.objects.create(
            name="OLT", device_type=cls.model, site=site, role=role
        )
        cls.hidden = Device.objects.create(
            name="Hidden", device_type=cls.model, site=site, role=role
        )
        cls.interface = Interface.objects.create(
            device=cls.device, name="gpon-olt_1/2/7", type="1000base-x-sfp"
        )
        Interface.objects.create(
            device=cls.device, name="gpon-onu_1/2/7:2", type="virtual"
        )
        cls.device.primary_ip4 = IPAddress.objects.create(
            address="192.0.2.9/24", assigned_object=cls.interface
        )
        cls.device.primary_ip6 = IPAddress.objects.create(
            address="2001:db8::9/64", assigned_object=cls.interface
        )
        cls.device.save()
        cls.mapping = DeviceTypeAdapter.objects.create(
            device_type=cls.model, adapter="zte_oltsnmp"
        )
        cls.operator = User.objects.create_user(username="operator")
        cls.viewer = User.objects.create_user(username="viewer")
        cls.admin = User.objects.create_superuser(
            username="admin", password="test-password"
        )
        for action, users in (
            ("view", (cls.operator, cls.viewer)),
            ("poll", (cls.operator,)),
        ):
            permission = ObjectPermission.objects.create(
                name=action,
                actions=[action],
                constraints={"pk": cls.device.pk},
            )
            permission.object_types.add(ContentType.objects.get_for_model(Device))
            permission.users.add(*users)
        cls.token = Token.objects.create(
            user=cls.operator, version=1, plaintext="a" * 40, write_enabled=False
        )
        viewer_token = Token.objects.create(user=cls.viewer, write_enabled=False)
        cls.viewer_auth = f"{viewer_token.get_auth_header_prefix()}{viewer_token.token}"

    def setUp(self):
        config = patch.dict(
            "device_access.service.settings.PLUGINS_CONFIG",
            {
                "device_access": {
                    "oltsnmp_url": "http://example.test",
                    "oltsnmp_timeout": 2,
                }
            },
        )
        config.start()
        self.addCleanup(config.stop)
        transport = patch("device_access.adapters.requests.get")
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    def fixture(self, name):
        entry = FIXTURES[name]
        self.transport.return_value = Mock(
            status_code=entry["status"],
            json=Mock(return_value=entry["body"]),
            headers=entry.get("headers", {}),
        )

    def api(self, operation, **params):
        return APIClient().get(
            f"{API}{operation}/",
            params,
            HTTP_AUTHORIZATION=f"Token {self.token.plaintext}",
        )

    def test_token_ipv4_ipv6_refresh_and_timeout(self):
        self.fixture("ports")
        expected = FIXTURES["ports"]["body"]
        self.assertEqual(self.api("ports", name="OLT").json(), expected)
        self.assertEqual(self.api("ports", ip="192.0.2.9").json(), expected)
        self.assertEqual(
            self.transport.call_args.kwargs["params"], {"olt_ip": "192.0.2.9"}
        )
        self.assertEqual(
            self.api("ports", ip="2001:0db8::9", refresh="true").json(), expected
        )
        self.assertEqual(
            self.transport.call_args.kwargs["params"],
            {"olt_ip": "2001:db8::9", "nocache": "true"},
        )
        self.fixture("ports_empty")
        self.assertEqual(self.api("ports", name="OLT").json()["ports"], [])
        self.fixture("timeout")
        failed = self.api("ports", name="OLT", refresh="true")
        self.assertEqual(failed.status_code, 504)
        self.assertNotIn("observed_at", failed.json())

    def test_cpe_mapping_and_cache_timestamp(self):
        port = "gpon-olt_1/2/7"
        self.fixture("cpes")
        data = self.api("cpes", name="OLT", port=port).json()
        self.assertEqual(
            data["observed_at"], FIXTURES["cpes"]["headers"]["X-Observed-At"]
        )
        self.assertEqual(
            data["cpes"],
            [
                {
                    "id": "2",
                    "serial_number": "GPON1D94C76B",
                    "status": "online",
                    "status_raw": "Online",
                    "type": None,
                    "model": None,
                    "vendor": None,
                }
            ],
        )
        self.fixture("cpes_empty")
        self.assertEqual(
            self.api("cpes", name="OLT", port="gpon-olt_1/2/8").json()["cpes"], []
        )
        self.fixture("cpe")
        result = self.api("cpe", ip="192.0.2.9", port=port, cpe_id="2").json()["cpe"]
        self.assertEqual(result["last_offline_at"], "2026-10-16T16:11:55+03:00")
        self.assertEqual(result["last_offline_reason"], "power_loss")
        self.assertEqual(result["status"], "online")
        self.assertEqual(result["distance_m"], 115)
        self.assertEqual(result["olt_rx_dbm"], -24.12)
        self.fixture("missing_cpe")
        self.assertEqual(
            self.api("cpe", name="OLT", port=port, cpe_id="2").status_code, 404
        )
        self.fixture("cpes")
        self.transport.return_value.headers = {}
        self.assertEqual(self.api("cpes", name="OLT", port=port).status_code, 502)

    def test_c300_oltsnmp_profile_on_all_operations(self):
        self.mapping.adapter = "zte300_oltsnmp"
        self.mapping.save()
        port = "gpon-olt_1/2/7"
        for operation, route, query, upstream in (
            ("ports", "ports", {}, {}),
            ("cpes", "onus-new", {"port": port}, {"port": port}),
            ("cpe", "onup", {"port": port, "cpe_id": "2"}, {"port": port, "onu_id": "2"}),
        ):
            with self.subTest(operation=operation):
                self.fixture(operation)
                response = self.api(operation, name="OLT", refresh="true", **query)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(self.transport.call_args.args[0].endswith(f"/{route}"))
                self.assertEqual(
                    self.transport.call_args.kwargs["params"],
                    {"olt_ip": "192.0.2.9", "vendor": "zte300", "nocache": "true", **upstream},
                )

    def test_missing_fields_and_legacy_errors(self):
        port = "gpon-olt_1/2/7"
        self.fixture("cpe")
        body = dict(
            FIXTURES["cpe"]["body"],
            status="new-state",
            offline_reason="Other",
            last_offline="2026-10-16 16:11:55",
            last_offline_at=None,
            rx_power="0",
            onu_type="No Such Object available on this agent at this OID",
        )
        self.transport.return_value.json.return_value = body
        result = self.api("cpe", name="OLT", port=port, cpe_id="2").json()["cpe"]
        self.assertIsNone(result["type"])
        self.assertIsNone(result["last_offline_at"])
        self.assertEqual(result["last_offline_raw"], body["last_offline"])
        self.assertEqual(result["last_offline_reason"], "unknown")
        self.assertEqual(result["last_offline_reason_raw"], "Other")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["status_raw"], "new-state")
        self.assertIsNone(result["onu_rx_dbm"])
        self.fixture("cpe")
        result = self.api("cpe", ip="2001:db8::9", port=port, cpe_id="2").json()["cpe"]
        self.assertEqual(result["last_offline_at"], "2026-10-16T16:11:55+03:00")
        self.transport.return_value.status_code = 404
        self.transport.return_value.json.return_value = {
            "detail": "ONU not found for port=..."
        }
        self.assertEqual(
            self.api("cpe", name="OLT", port=port, cpe_id="2").status_code, 502
        )
        self.transport.reset_mock()
        with patch.dict(
            "device_access.service.settings.PLUGINS_CONFIG", {"device_access": {}}
        ):
            response = self.api("ports", name="OLT")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "executor_not_configured")
        self.transport.assert_not_called()

    def test_tab_and_object_permissions(self):
        tab = reverse("dcim:device_device_access", args=[self.device.pk])
        endpoint = reverse(
            "plugins:device_access:device_poll", args=[self.device.pk, "ports"]
        )
        self.client.force_login(self.viewer)
        page = self.client.get(tab)
        self.assertContains(page, "gpon-olt_1/2/7")
        self.assertNotContains(page, "gpon-onu_1/2/7:2")
        self.assertNotContains(page, "Обновить порты")
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.assertEqual(
            self.client.get(f"{API}ports/", {"name": "OLT"}).status_code, 403
        )
        self.client.force_login(self.admin)
        token_response = self.client.get(
            f"{API}ports/", {"name": "OLT"}, HTTP_AUTHORIZATION=self.viewer_auth
        )
        self.assertEqual(token_response.status_code, 403)
        self.client.force_login(self.operator)
        self.assertContains(self.client.get(tab), "Обновить порты")
        self.assertEqual(
            self.client.get(
                reverse("plugins:device_access:devicetypeadapter_list")
            ).status_code,
            403,
        )
        self.assertEqual(self.api("ports", name="Hidden").status_code, 404)
        self.transport.assert_not_called()
        self.fixture("ports")
        self.assertEqual(
            self.client.get(endpoint, {"refresh": "true"}).status_code, 200
        )
        self.assertEqual(self.transport.call_args.kwargs["params"]["nocache"], "true")
        self.assertEqual(Interface.objects.filter(device=self.device).count(), 2)

    def test_validation_and_ambiguity(self):
        for params in (
            {},
            {"name": "OLT", "ip": "192.0.2.9"},
            {"ip": "192.0.2.9/24"},
            {"name": "OLT", "refresh": "yes"},
            {"name": ["OLT", "Hidden"]},
        ):
            self.assertEqual(self.api("ports", **params).status_code, 400)
        self.assertEqual(
            self.api("cpes", name="OLT", port="gpon-onu_1/2/7:2").status_code, 400
        )
        self.client.force_login(self.admin)
        self.hidden.name = "OLT"
        self.hidden.site = Site.objects.create(name="Other site", slug="other-site")
        self.hidden.primary_ip4 = IPAddress.objects.create(address="192.0.2.9/32")
        self.hidden.save()
        self.fixture("ports")
        self.assertEqual(
            self.client.get(f"{API}ports/", {"name": "OLT"}).status_code, 200
        )
        self.assertEqual(
            self.transport.call_args.kwargs["params"]["olt_ip"], "192.0.2.9"
        )
        self.assertEqual(
            self.client.get(f"{API}ports/", {"ip": "192.0.2.9"}).json()["code"],
            "ambiguous_device",
        )
        self.fixture("ports")
        self.assertEqual(self.api("ports", name="OLT").status_code, 200)
        self.transport.reset_mock()
        self.hidden.name = "Hidden"
        self.hidden.primary_ip4 = None
        self.hidden.save()
        self.assertEqual(
            self.client.get(f"{API}ports/", {"name": "Hidden"}).json()["code"],
            "missing_primary_ip",
        )
        self.mapping.delete()
        self.assertEqual(
            self.api("ports", name="OLT").json()["code"], "adapter_not_configured"
        )
        self.transport.assert_not_called()

    @skipUnless(apps.is_installed("netbox_oxidized_sync"), "Requires Oxidized Sync")
    def test_name_and_alias_lookup(self):
        aliases = apps.get_model("netbox_oxidized_sync", "DeviceAlias").objects
        aliases.create(device=self.device, source="manual", value="Shared Alias")
        aliases.create(device=self.hidden, source="oxidized", value="Shared Alias")
        aliases.create(device=self.device, source="manual", value="Hidden")
        aliases.create(device=self.hidden, source="oxidized", value="Private Alias")
        self.hidden.primary_ip4 = IPAddress.objects.create(address="192.0.2.10/24")
        self.hidden.save()

        self.assertEqual(self.api("ports", name="Private Alias").status_code, 404)
        self.transport.assert_not_called()
        self.fixture("ports")
        self.assertEqual(self.api("ports", name="  ShAREd    ALIAS ").status_code, 200)
        self.assertEqual(self.api("ports", name="Hidden").status_code, 200)
        self.assertEqual(
            self.transport.call_args.kwargs["params"]["olt_ip"], "192.0.2.9"
        )

        self.client.force_login(self.admin)
        self.assertEqual(
            self.client.get(f"{API}ports/", {"name": "shared alias"}).status_code, 200
        )
        self.assertEqual(
            self.transport.call_args.kwargs["params"]["olt_ip"], "192.0.2.9"
        )
        self.assertEqual(
            self.client.get(f"{API}ports/", {"name": "Hidden"}).status_code, 200
        )
        self.assertEqual(
            self.transport.call_args.kwargs["params"]["olt_ip"], "192.0.2.10"
        )

    def test_mapping_forms(self):
        self.client.force_login(self.admin)
        listing = reverse("plugins:device_access:devicetypeadapter_list")
        add = reverse("plugins:device_access:devicetypeadapter_add")
        edit = reverse(
            "plugins:device_access:devicetypeadapter_edit", args=[self.mapping.pk]
        )
        self.assertContains(self.client.get(listing), "C320")
        self.assertContains(self.client.get(add), "ZTE C300 / oltsnmp")
        self.assertContains(self.client.get(edit), "ZTE / C320")
        detail = reverse(
            "plugins:device_access:devicetypeadapter", args=[self.mapping.pk]
        )
        self.assertContains(self.client.get(detail), "ZTE / C320")
        self.assertEqual(
            self.client.post(
                add, {"device_type": self.model.pk, "adapter": "zte_oltsnmp"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                add, {"device_type": self.second_model.pk, "adapter": "zte_oltsnmp"}
            ).status_code,
            302,
        )
        self.assertEqual(DeviceTypeAdapter.objects.count(), 2)
        replacement = DeviceType.objects.create(
            manufacturer=self.model.manufacturer, model="C620", slug="c620"
        )
        self.assertRedirects(
            self.client.post(
                edit, {"device_type": replacement.pk, "adapter": "olt_man"}
            ),
            detail,
        )
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.device_type_id, replacement.pk)
        self.assertEqual(self.mapping.adapter, "olt_man")

    def use_olt_man(self):
        DeviceTypeAdapter.objects.filter(pk=self.mapping.pk).update(adapter="olt_man")
        config = patch.dict(
            "device_access.service.settings.PLUGINS_CONFIG",
            {
                "device_access": {
                    "olt_man_url": "https://olt.example.test/api/v1/",
                    "olt_man_api_key": "test-key-not-for-clients",
                    "olt_man_timeout": 90,
                }
            },
        )
        config.start()
        self.addCleanup(config.stop)

    def serve_olt_man(self, fixture, *, ip=None, payload=None, **options):
        lookup = OLT_MAN_FIXTURES["lookup"]
        if ip is not None:
            lookup = dict(lookup, ip=ip)
        if payload is None:
            payload = OLT_MAN_FIXTURES[fixture]
        self.transport.side_effect = [
            olt_man_response(lookup, observed=None),
            olt_man_response(payload, **options),
        ]

    def test_olt_man_ports_both_selectors_and_tab_permissions(self):
        self.use_olt_man()
        tab = reverse("dcim:device_device_access", args=[self.device.pk])
        endpoint = reverse(
            "plugins:device_access:device_poll", args=[self.device.pk, "ports"]
        )
        self.client.force_login(self.viewer)
        page = self.client.get(tab)
        self.assertContains(page, 'data-adapter-label="ZTE GPON / OLT Manager"')
        self.assertContains(page, "gpon-olt_1/2/7")
        self.assertNotContains(page, "Обновить порты")
        self.assertNotContains(page, "test-key-not-for-clients")
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.assertEqual(self.api("ports", name="Hidden").status_code, 404)
        self.transport.assert_not_called()

        self.client.force_login(self.operator)
        for endpoint_call, lookup_ip in (
            (lambda: self.api("ports", name="OLT"), "192.0.2.9"),
            (lambda: self.api("ports", ip="192.0.2.9"), "192.0.2.9"),
            (lambda: self.api("ports", ip="2001:0db8::9"), "2001:db8::9"),
            (lambda: self.client.get(endpoint, {"refresh": "true"}), "192.0.2.9"),
        ):
            self.transport.reset_mock()
            returned_ip = "2001:0db8:0:0:0:0:0:9" if ":" in lookup_ip else lookup_ip
            self.serve_olt_man("ports", ip=returned_ip)
            response = endpoint_call()
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(
                response.json(),
                {"observed_at": OBSERVED, "ports": OLT_MAN_FIXTURES["ports"]["ports"]},
            )
            self.assertEqual(self.transport.call_count, 2)
            lookup, poll = self.transport.call_args_list
            self.assertEqual(
                lookup.args, ("https://olt.example.test/api/v1/olt/lookup",)
            )
            self.assertEqual(lookup.kwargs["params"], {"ip": lookup_ip})
            self.assertEqual(
                poll.args,
                (
                    "https://olt.example.test/api/v1/olt/OLT%20%D0%A2%D0%B5%D1%81%D1%82/ports",
                ),
            )
            self.assertEqual(
                poll.kwargs,
                {
                    "params": {},
                    "headers": {"X-API-Key": "test-key-not-for-clients"},
                    "timeout": 90.0,
                    "allow_redirects": False,
                },
            )
        self.assertEqual(Interface.objects.filter(device=self.device).count(), 2)
        if apps.is_installed("netbox_oxidized_sync"):
            aliases = apps.get_model("netbox_oxidized_sync", "DeviceAlias").objects
            aliases.create(device=self.device, source="manual", value="NetBox alias")
            self.serve_olt_man("ports")
            self.assertEqual(self.api("ports", name="NetBox alias").status_code, 200)

    def test_olt_man_cpes_and_switching_to_empty_port(self):
        self.use_olt_man()
        self.client.force_login(self.operator)
        endpoint = reverse(
            "plugins:device_access:device_poll", args=[self.device.pk, "cpes"]
        )
        port = OLT_MAN_FIXTURES["cpes"]["port"]
        self.serve_olt_man("cpes")
        response = self.client.get(endpoint, {"port": port, "refresh": "true"})
        self.assertEqual(response.status_code, 200, response.content)
        cpes = response.json()["cpes"]
        self.assertEqual(response.json()["observed_at"], OBSERVED)
        self.assertEqual(
            [
                (cpe["id"], cpe["status"], cpe["status_raw"], cpe["serial_number"])
                for cpe in cpes
            ],
            [
                ("70", "online", "working", "TEST00000070"),
                ("71", "offline", "DyingGasp", "TEST00000071"),
                ("72", "unknown", "Experimental", None),
            ],
        )
        self.assertTrue(
            all(
                cpe[field] is None
                for cpe in cpes
                for field in ("type", "model", "vendor")
            )
        )
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual(self.transport.call_args.kwargs["params"], {"port": port})
        self.assertTrue(self.transport.call_args.args[0].endswith("/state"))
        empty_port = "gpon-olt_1/2/10"
        empty = dict(OLT_MAN_FIXTURES["cpes"], port=empty_port, states=[], count=0)
        self.serve_olt_man("cpes", payload=empty)
        response = self.client.get(endpoint, {"port": empty_port})
        self.assertEqual(response.json(), {"observed_at": OBSERVED, "cpes": []})
        empty_ports = dict(OLT_MAN_FIXTURES["ports"], ports=[], count=0)
        self.serve_olt_man("ports", payload=empty_ports)
        self.assertEqual(self.api("ports", name="OLT").json()["ports"], [])

    def test_olt_man_details_and_history(self):
        self.use_olt_man()
        port = OLT_MAN_FIXTURES["cpes"]["port"]
        self.serve_olt_man("cpe")
        response = self.api("cpe", ip="192.0.2.9", port=port, cpe_id="70")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json(),
            {
                "observed_at": OBSERVED,
                "cpe": {
                    "id": "70",
                    "status": "online",
                    "status_raw": "working",
                    "serial_number": "TEST00000070",
                    "type": "Example ONU",
                    "model": None,
                    "vendor": None,
                    "distance_m": 3362.0,
                    "last_offline_at": None,
                    "last_offline_raw": "2026-11-30 23:04:51",
                    "last_offline_reason": "power_loss",
                    "last_offline_reason_raw": "DyingGasp",
                    "olt_rx_dbm": -18.2,
                    "onu_rx_dbm": -20.5,
                    "onu_tx_dbm": 2.0,
                },
            },
        )
        self.assertTrue(self.transport.call_args.args[0].endswith("/onu/info"))
        self.assertEqual(
            self.transport.call_args.kwargs["params"],
            {
                "olt": "OLT Тест",
                "onu": "gpon-onu_1/2/9:70",
            },
        )

        details = deepcopy(OLT_MAN_FIXTURES["cpe"])
        timestamp = "2026-11-30T23:04:51+03:00"
        details.update(
            info={
                "Phase state": "LOS",
                "ONU Distance": "2 km",
                "Model": "Model A",
                "Vendor": "ONU Inc",
            },
            history=[
                {"OfflineTime": timestamp, "Cause": "LOS"},
                {"OfflineTime": "2026-11-30T22:04:51+04:00", "Cause": "DyingGasp"},
            ],
            last_offline_at=timestamp,
            signals={"olt_rx": 0.0, "onu_rx": "not available"},
        )
        self.serve_olt_man("cpe", payload=details)
        cpe = self.api("cpe", name="OLT", port=port, cpe_id="70").json()["cpe"]
        self.assertEqual(cpe["status"], "offline")
        self.assertIsNone(cpe["serial_number"])
        self.assertIsNone(cpe["distance_m"])
        self.assertEqual(cpe["model"], "Model A")
        self.assertEqual(cpe["vendor"], "ONU Inc")
        self.assertEqual(cpe["olt_rx_dbm"], 0.0)
        self.assertIsNone(cpe["onu_rx_dbm"])
        self.assertIsNone(cpe["onu_tx_dbm"])
        self.assertEqual(cpe["last_offline_at"], timestamp)
        self.assertEqual(cpe["last_offline_raw"], timestamp)
        self.assertEqual(cpe["last_offline_reason_raw"], "LOS")

        details["history"].append({"OfflineTime": timestamp, "Cause": "Shutdown"})
        self.serve_olt_man("cpe", payload=details)
        cpe = self.api("cpe", name="OLT", port=port, cpe_id="70").json()["cpe"]
        self.assertEqual(cpe["last_offline_at"], timestamp)
        self.assertIsNone(cpe["last_offline_raw"])
        self.assertIsNone(cpe["last_offline_reason_raw"])

    def test_olt_man_errors_and_validation(self):
        self.use_olt_man()
        port = OLT_MAN_FIXTURES["cpes"]["port"]

        def verify(response, status, code):
            self.assertEqual(response.status_code, status, response.content)
            self.assertEqual(response.json()["code"], code)
            self.assertNotContains(
                response, "test-key-not-for-clients", status_code=status
            )

        verify(self.api("cpes", name="OLT", port="epon-olt_1/2/9"), 400, "invalid_port")
        verify(
            self.api("cpe", name="OLT", port=port, cpe_id="70:71"),
            400,
            "invalid_cpe_id",
        )
        self.transport.assert_not_called()
        for status, code in ((404, "olt_not_found"), (409, "ambiguous_olt")):
            with self.subTest(lookup_status=status):
                self.transport.reset_mock()
                self.transport.side_effect = [olt_man_response(status=status)]
                verify(self.api("ports", name="OLT"), status, code)
                self.transport.assert_called_once()

        self.serve_olt_man("ports", ip="192.0.2.10")
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        self.serve_olt_man("ports", observed=None)
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        self.serve_olt_man("ports", observed="2026-12-08T11:00:00")
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        wrong_olt = dict(OLT_MAN_FIXTURES["ports"], olt="Different OLT")
        self.serve_olt_man("ports", payload=wrong_olt)
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        duplicate = [OLT_MAN_FIXTURES["ports"]["ports"][0]] * 2
        self.serve_olt_man(
            "ports", payload=dict(OLT_MAN_FIXTURES["ports"], ports=duplicate)
        )
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        repeated_ifindex = deepcopy(OLT_MAN_FIXTURES["ports"])
        repeated_ifindex["ports"][1]["ifindex"] = repeated_ifindex["ports"][0][
            "ifindex"
        ]
        self.serve_olt_man("ports", payload=repeated_ifindex)
        verify(self.api("ports", name="OLT"), 502, "invalid_executor_response")
        wrong_port = dict(OLT_MAN_FIXTURES["cpes"], port="gpon-olt_1/2/10")
        self.serve_olt_man("cpes", payload=wrong_port)
        verify(
            self.api("cpes", name="OLT", port=port), 502, "invalid_executor_response"
        )
        wrong_onu = dict(
            OLT_MAN_FIXTURES["cpes"], states=[{"onu_addr": "gpon-onu_1/2/10:70"}]
        )
        self.serve_olt_man("cpes", payload=wrong_onu)
        verify(
            self.api("cpes", name="OLT", port=port), 502, "invalid_executor_response"
        )
        wrong_detail = dict(OLT_MAN_FIXTURES["cpe"], onu="gpon-onu_1/2/9:71")
        self.serve_olt_man("cpe", payload=wrong_detail)
        verify(
            self.api("cpe", name="OLT", port=port, cpe_id="70"),
            502,
            "invalid_executor_response",
        )

        for upstream, status, code in (
            (olt_man_response(status=401), 502, "executor_error"),
            (olt_man_response(status=403), 502, "executor_error"),
            (olt_man_response(status=502), 502, "executor_error"),
            (olt_man_response(status=503), 502, "executor_error"),
            (olt_man_response(status=504), 504, "executor_timeout"),
            (Timeout("test-key-not-for-clients"), 504, "executor_timeout"),
            (
                olt_man_response(
                    body={"ok": False, "error": "test-key-not-for-clients"}
                ),
                502,
                "executor_error",
            ),
            (
                olt_man_response(
                    status=404,
                    body={
                        "ok": False,
                        "error": "OLT error: %Error 20202: Invalid input detected at '^' marker.Invalid parameter",
                    },
                ),
                502,
                "executor_error",
            ),
            (
                olt_man_response(
                    status=404,
                    body={
                        "ok": False,
                        "error": "OLT error: %Error 100: ONU does not exist.",
                    },
                ),
                404,
                "cpe_not_found",
            ),
        ):
            self.transport.side_effect = [
                olt_man_response(OLT_MAN_FIXTURES["lookup"]),
                upstream,
            ]
            request_logger = logging.getLogger("django.request")
            with (
                patch.object(request_logger, "disabled", False),
                self.assertLogs(request_logger, "WARNING") as logs,
            ):
                verify(
                    self.api("cpe", name="OLT", port=port, cpe_id="70"), status, code
                )
            self.assertNotIn("test-key-not-for-clients", "\n".join(logs.output))

        with patch.dict(
            "device_access.service.settings.PLUGINS_CONFIG", {"device_access": {}}
        ):
            self.transport.reset_mock()
            verify(self.api("ports", name="OLT"), 409, "executor_not_configured")
            self.transport.assert_not_called()
