"""Run with NetBox's manage.py test device_access_netbox."""

import json
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock, patch

from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from device_access.models import DeviceTypeAdapter
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from ipam.models import IPAddress
from rest_framework.test import APIClient
from users.models import ObjectPermission, Token, User

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures/device_access/oltsnmp.json").read_text()
)
API = "/api/plugins/device-access/"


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
                    "olt_timezones": {"192.0.2.9": "Europe/Moscow"},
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

    def test_missing_fields_and_legacy_errors(self):
        port = "gpon-olt_1/2/7"
        self.fixture("cpe")
        body = dict(
            FIXTURES["cpe"]["body"],
            status="new-state",
            offline_reason="Other",
            last_offline="0000-00-00 00:00:00",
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
        self.assertIsNone(result["last_offline_at"])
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
        self.assertEqual(self.client.get(add).status_code, 200)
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
                edit, {"device_type": replacement.pk, "adapter": "zte_oltsnmp"}
            ),
            detail,
        )
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.device_type_id, replacement.pk)
