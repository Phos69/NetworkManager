from __future__ import annotations

import re
from urllib.parse import urlparse

import pytest
import requests

import network_manager.clients.technicolor_agmy2020 as technicolor
from network_manager.clients import RouterAddress, SessionError
from network_manager.clients.registry import make_client
from network_manager.clients.technicolor_agmy2020 import (
    TechnicolorAgmy2020Client,
    _TechnicolorSrpHandshake,
    build_broadband_switch_payload,
    build_direct_dhcp_payload,
)
from network_manager.parser_agmy2020 import (
    build_dhcp_save_payload,
    build_line_edit_payload,
    extract_csrf_token,
    find_reservation_table,
    parse_device_overview_leases,
    parse_dhcp_config,
    parse_dhcp_leases,
    parse_internet_status,
    parse_lan_gateway,
    parse_static_reservations,
    parse_table_domain,
)


@pytest.mark.parametrize(
    ("description", "connected"),
    [("PPP connesso", True), ("PPP disconnesso", False), ("IPv6 disabilitato", None)],
)
def test_parse_internet_status(description, connected):
    card = f'<span class="simple-desc"><div class="light green"></div>{description}</span>'
    assert parse_internet_status(card) is connected


DASHBOARD = """
<!DOCTYPE HTML>
<html>
  <head><meta name="CSRFtoken" content="abc123"></head>
  <body>
    <span id="LAN_DHCP_Status">DHCP abilitato</span>
    <strong id="Gateway_Ip">192.168.1.1</strong>
    <strong id="Netmask_Ip">255.255.255.0</strong>
  </body>
</html>
"""

ETHERNET_MODAL = """
<form action="/modals/ethernet-modal.lp">
  <input type="hidden" name="dhcp_server_enable" value="1">
  <input name="dhcp_pool_start_ip" value="192.168.1.20">
  <input name="dhcp_pool_end_ip" value="192.168.1.200">
  <input name="dhcp_lease_time" value="86400">
  <input name="dhcp_domain_name" value="lan">
  <table id="dhcpStaticLease" data-stateid="state-1">
    <tr><th>Host</th><th>MAC</th><th>IP</th></tr>
    <tr><td>nas</td><td>AA:BB:CC:DD:EE:FF</td><td>192.168.1.50</td></tr>
    <tr class="line-edit">
      <td><input name="host_name" value=""></td>
      <td><input name="host_mac" value=""></td>
      <td><input name="host_ip" value=""></td>
    </tr>
  </table>
  <a class="btn-table-new" data-listid="static-hosts"></a>
</form>
"""

TECHNICOLOR_DHCP_MODAL = """
<form action="/modals/ethernet-modal.lp">
  <div class="switch switchOn">
    <div class="switcher switcherOn" valOn="server" valOff="disabled"></div>
  <input value="server" type="hidden" name="dhcpv4State" id="dhcpv4State">
  </div>
  <input value="" type="hidden" name="ipChanged">
  <input value="server" type="hidden" name="dhcpv6State" id="dhcpv6State">
  <input type="text" name="localdevIP" value="192.168.1.1" id="localdevIP">
  <input type="text" name="localdevmask" value="255.255.255.0" id="localdevmask">
  <input type="text" name="dhcpStartAddresslan" value="192.168.1.2" id="dhcpStartAddresslan">
  <input type="text" name="dhcpEndAddresslan" value="192.168.1.254" id="dhcpEndAddresslan">
  <input type="text" name="leaseTimelan" value="21600s" id="leaseTimelan">
  <input type="text" name="dnsServer" value="192.168.1.1" id="dnsServer">
</form>
"""

SLEASES_MODAL = """
<form action="modals/ethernet-modal.lp">
  <table id="sleases" class="table table-striped" data-stateid="">
    <thead><tr><th>Hostname</th><th>Indirizzo MAC</th><th>IP</th><th></th><th></th></tr></thead>
    <tbody>
      <tr>
        <td data-title="Hostname">DesktopPC</td>
        <td data-title="Indirizzo MAC">02:00:00:aa:00:0102:00:00:aa:00:01</td>
        <td data-title="IP">192.168.1.90</td>
        <td data-title=""></td>
        <td><div class="btn btn-mini btn-table-edit"></div></td>
      </tr>
    </tbody>
  </table>
</form>
"""

SLEASES_EMPTY_MODAL = """
<form action="modals/ethernet-modal.lp">
  <table id="sleases" class="table table-striped" data-stateid="">
    <thead><tr><th>Hostname</th><th>Indirizzo MAC</th><th>IP</th><th></th><th></th></tr></thead>
    <tbody></tbody>
  </table>
  <a class="btn-table-new" data-listid=""></a>
</form>
"""

SLEASES_NEW_MODAL = """
<form action="modals/ethernet-modal.lp">
  <table id="sleases" class="table table-striped" data-stateid="">
    <thead><tr><th>Hostname</th><th>Indirizzo MAC</th><th>IP</th><th></th><th></th></tr></thead>
    <tbody>
      <tr class="line-edit">
        <td data-title="Hostname"><input type="text" name="sleases_name" value=""></td>
        <td data-title="Indirizzo MAC">
          <select id="sleases_mac" name="sleases_mac">
            <option value="02:00:00:aa:00:01">02:00:00:aa:00:01</option>
          </select>
        </td>
        <td data-title="IP"><input type="text" name="sleases_ip" value=""></td>
        <td></td><td></td>
      </tr>
    </tbody>
  </table>
</form>
"""

IPV6_DEVICES_MODAL = """
<form class="form-horizontal" method="post" action="modals/ipv6devices-modal.lp">
  <table id="ipv6Devices" class="table table-striped" data-stateid="">
    <thead>
      <tr>
        <th>Stato</th><th>Device Type</th><th>Hostname</th><th>IPv4</th>
        <th>Indirizzo MAC</th><th>Interfaccia</th><th>Connected Time</th>
        <th>Scadenza entro</th><th>IPv6</th><th>IPv6 Link Local Addr</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td data-title="Stato"><span class="simple-desc"><div class="light green"></div></span></td>
        <td data-title="Device Type">Smartphone</td>
        <td data-title="Hostname">Pixel</td>
        <td data-title="IPv4">192.168.1.77</td>
        <td data-title="Indirizzo MAC">02:00:00:AA:00:05</td>
        <td data-title="Interfaccia">wireless - 2.4GHz</td>
        <td data-title="Connected Time">3 ore</td>
        <td data-title="Scadenza entro">5 ore 45 minuti</td>
        <td data-title="IPv6"></td>
        <td data-title="IPv6 Link Local Addr"></td>
      </tr>
    </tbody>
  </table>
</form>
"""

DEVICE_OVERVIEW_MODAL = """
<form class="form-horizontal" method="post" action="modals/device-modal.lp">
<script>
var ethernet_data = [{"HostName":"DesktopPC","DhcpLeaseIP":"192.168.1.149","Port":"2",
"InterfaceType":"ethernet","Speed":"1000","SSID":"","Radio":"","FriendlyName":"DesktopPC",
"IPAddress":"192.168.1.149","MACAddress":"02:00:00:aa:00:02","LeaseType":"DHCP",
"IPv4":"192.168.1.149","LeaseTimeRemaining":"19738","ConnectedTime":"1778596171"}];
var wifi2_data = [{"HostName":"Pixel","DhcpLeaseIP":"192.168.1.77","InterfaceType":"wireless",
"Speed":"162.5","SSID":"DemoLAN","Radio":"radio_2G","FriendlyName":"Pixel",
"IPAddress":"192.168.1.77","MACAddress":"02:00:00:aa:00:05","LeaseType":"DHCP",
"IPv4":"192.168.1.77","LeaseTimeRemaining":"20714","ConnectedTime":"1778607119"}];
var wifi5_data = [{"HostName":"Laptop","DhcpLeaseIP":"192.168.1.80","InterfaceType":"wireless",
"Speed":"325","SSID":"DemoLAN5G","Radio":"radio_5G","FriendlyName":"Laptop",
"IPAddress":"192.168.1.149 192.168.1.80","MACAddress":"02:00:00:aa:00:01","LeaseType":"Static",
"IPv4":"192.168.1.149 192.168.1.80","LeaseTimeRemaining":"0","ConnectedTime":"1778596171"}];
var guest_wifi2_data = [];
var guest_wifi5_data = [];
</script>
</form>
"""


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "", json_data: dict | None = None):
        self.status_code = status_code
        self.text = text
        self._json_data = json_data
        self.headers = {"Content-Type": "text/html" if text else "application/json"}
        self.content = text.encode("utf-8")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)

    def json(self):
        if self._json_data is None:
            raise ValueError("not json")
        return self._json_data


class _FakeSrpHandshake:
    A_hex = "aa"
    expected_server_proof = "server-proof"
    session_key_hex = "session-key"

    def __init__(self, username: str, password: str):
        self.username = username
        self.password = password

    def process_challenge(self, salt_hex: str, server_b_hex: str) -> str:
        return "client-proof"


class _FakeLoginSession:
    def __init__(self):
        self.headers = {}
        self.cookies = {}
        self.get_paths: list[str] = []
        self.post_payloads: list[dict[str, str]] = []
        self.logged_in = False

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path)
        if path == "/login.lp":
            return _FakeResponse(403, "forbidden")
        if self.logged_in:
            return _FakeResponse(200, "<html><body>dashboard</body></html>")
        return _FakeResponse(
            200,
            '<html><head><meta name="CSRFtoken" content="csrf"></head>'
            '<body><input id="srp_username"><button id="sign-me-in"></button></body></html>',
        )

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        payload = dict(data or {})
        self.post_payloads.append(payload)
        if "A" in payload:
            return _FakeResponse(200, json_data={"s": "01", "B": "02"})
        self.logged_in = True
        return _FakeResponse(200, json_data={"M": "server-proof"})


class _FakeConfigSession:
    def __init__(
        self,
        *,
        first_post_status: int = 200,
        gateway_ip: str = "192.168.1.1",
        apply_posts: bool = True,
    ):
        self.headers = {}
        self.cookies = {}
        self.first_post_status = first_post_status
        self.gateway_ip = gateway_ip
        self.apply_posts = apply_posts
        self.get_paths: list[str] = []
        self.post_payloads: list[dict[str, str]] = []
        self._root_gets = 0
        self.dhcp_enable = "1"
        self.dhcp_start = "192.168.1.20"
        self.dhcp_end = "192.168.1.200"
        self.dhcp_lease = "86400"

    def _modal_html(self) -> str:
        return (
            ETHERNET_MODAL.replace('name="dhcp_server_enable" value="1"', f'name="dhcp_server_enable" value="{self.dhcp_enable}"')
            .replace('name="dhcp_pool_start_ip" value="192.168.1.20"', f'name="dhcp_pool_start_ip" value="{self.dhcp_start}"')
            .replace('name="dhcp_pool_end_ip" value="192.168.1.200"', f'name="dhcp_pool_end_ip" value="{self.dhcp_end}"')
            .replace('name="dhcp_lease_time" value="86400"', f'name="dhcp_lease_time" value="{self.dhcp_lease}"')
        )

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path)
        if path == "/":
            self._root_gets += 1
            token = "fresh-token" if self._root_gets > 1 else "abc123"
            return _FakeResponse(
                200,
                DASHBOARD.replace("abc123", token).replace("192.168.1.1", self.gateway_ip),
            )
        if path == "/modals/ethernet-modal.lp":
            return _FakeResponse(200, self._modal_html())
        return _FakeResponse(404, "not found")

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        payload = dict(data or {})
        self.post_payloads.append(payload)
        if len(self.post_payloads) == 1 and self.first_post_status >= 400:
            return _FakeResponse(self.first_post_status, "forbidden")
        if self.apply_posts:
            self.dhcp_enable = payload.get("dhcp_server_enable", self.dhcp_enable)
            self.dhcp_start = payload.get("dhcp_pool_start_ip", self.dhcp_start)
            self.dhcp_end = payload.get("dhcp_pool_end_ip", self.dhcp_end)
            self.dhcp_lease = payload.get("dhcp_lease_time", self.dhcp_lease)
        return _FakeResponse(200, "<html><body>ok</body></html>")


class _FakeReservationSession:
    def __init__(self, *, persist: bool = True):
        self.headers = {}
        self.cookies = {}
        self.persist = persist
        self.modal = SLEASES_EMPTY_MODAL
        self.get_paths: list[str] = []
        self.post_payloads: list[dict[str, str]] = []

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path)
        if path == "/":
            return _FakeResponse(200, DASHBOARD)
        if path == "/modals/ethernet-modal.lp":
            return _FakeResponse(200, self.modal)
        return _FakeResponse(404, "not found")

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        payload = dict(data or {})
        self.post_payloads.append(payload)
        if payload.get("action") == "TABLE-NEW":
            return _FakeResponse(200, SLEASES_NEW_MODAL)
        if payload.get("action") == "TABLE-ADD":
            if self.persist:
                self.modal = (
                    SLEASES_MODAL.replace("DesktopPC", payload.get("sleases_name", ""))
                    .replace("02:00:00:aa:00:0102:00:00:aa:00:01", payload.get("sleases_mac", ""))
                    .replace("192.168.1.90", payload.get("sleases_ip", ""))
                )
            return _FakeResponse(200, self.modal)
        return _FakeResponse(200, "<html><body>ok</body></html>")


class _FakeLeaseSession:
    def __init__(self):
        self.headers = {}
        self.cookies = {}
        self.get_paths: list[str] = []

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path)
        if path == "/modals/ipv6devices-modal.lp":
            return _FakeResponse(200, IPV6_DEVICES_MODAL)
        if path == "/modals/device-modal.lp":
            return _FakeResponse(200, "<form><p>summary only</p></form>")
        return _FakeResponse(404, "not found")

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        return _FakeResponse(200, "<html><body>ok</body></html>")


class _FakeBroadbandSession:
    def __init__(self):
        self.headers = {}
        self.cookies = {}
        self.get_paths: list[str] = []
        self.post_payloads: list[dict[str, str]] = []

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path)
        if path == "/gateway.lp":
            return _FakeResponse(200, DASHBOARD)
        return _FakeResponse(404, "not found")

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        self.post_payloads.append(dict(data or {}))
        return _FakeResponse(200, "<html><body>saved</body></html>")


class _FakeRebootSession:
    def __init__(self):
        self.headers = {}
        self.cookies = {}
        self.get_paths: list[str] = []

    def get(self, url: str, headers=None, timeout=None, **kwargs):
        path = urlparse(url).path or "/"
        self.get_paths.append(path + (f"?{urlparse(url).query}" if urlparse(url).query else ""))
        if path == "/gateway.lp" and urlparse(url).query == "action=scheduleReboot":
            return _FakeResponse(
                200,
                json_data={
                    "systemTime": "2025-06-01T03:36:18Z",
                    "rebootTime": "0001-01-01T23:58:00Z",
                    "alertMsg": "Gateway is going to reboot within 2 minutes",
                    "popupHeader": "Reboot Schedule",
                },
            )
        return _FakeResponse(404, "not found")

    def post(self, url: str, data=None, headers=None, timeout=None, **kwargs):
        return _FakeResponse(200, "<html><body>ok</body></html>")


def test_parse_technicolor_dhcp_config_and_gateway():
    cfg = parse_dhcp_config(DASHBOARD, ETHERNET_MODAL)
    gw = parse_lan_gateway(DASHBOARD)

    assert cfg.enable is True
    assert cfg.l2_relay_enable is False
    assert cfg.start_ip == "192.168.1.20"
    assert cfg.end_ip == "192.168.1.200"
    assert cfg.lease_time == 86400
    assert cfg.domain_name == "lan"
    assert gw is not None
    assert gw.ipaddr == "192.168.1.1"


def test_parse_static_reservations_encodes_table_domain():
    [reservation] = parse_static_reservations(ETHERNET_MODAL)

    assert reservation.ip == "192.168.1.50"
    assert reservation.mac == "AA:BB:CC:DD:EE:FF"
    decoded = parse_table_domain(reservation.domain)
    assert decoded.table_id == "dhcpStaticLease"
    assert decoded.stateid == "state-1"
    assert decoded.index == 1


def test_parse_sleases_static_reservations_from_technicolor_har_shape():
    [reservation] = parse_static_reservations(SLEASES_MODAL)

    assert reservation.ip == "192.168.1.90"
    assert reservation.mac == "02:00:00:AA:00:01"
    assert parse_table_domain(reservation.domain).index == 1


def test_parse_ipv6devices_modal_as_active_leases():
    [lease] = parse_dhcp_leases(IPV6_DEVICES_MODAL)

    assert lease.hostname == "Pixel"
    assert lease.ip == "192.168.1.77"
    assert lease.mac == "02:00:00:AA:00:05"
    assert lease.interface_type == "Wi-Fi"
    assert lease.lease_remaining == "5 ore 45 minuti"
    assert lease.address_source == "DHCP"
    assert lease.devtype == "Smartphone"


def test_parse_device_overview_modal_preserves_ssid_radio_and_port():
    leases = parse_device_overview_leases(DEVICE_OVERVIEW_MODAL)

    by_host = {lease.hostname: lease for lease in leases}
    assert by_host["Pixel"].ssid == "DemoLAN"
    assert by_host["Pixel"].radio == "radio_2G"
    assert by_host["Pixel"].interface_type == "Wi-Fi"
    assert by_host["Laptop"].ssid == "DemoLAN5G"
    assert by_host["Laptop"].ip == "192.168.1.149 192.168.1.80"
    assert by_host["DesktopPC"].interface_type == "Ethernet"
    assert by_host["DesktopPC"].port == "Port 2"


def test_build_dhcp_save_payload_updates_known_fields():
    cfg = parse_dhcp_config(DASHBOARD, ETHERNET_MODAL)
    cfg.start_ip = "192.168.1.30"
    cfg.end_ip = "192.168.1.210"
    cfg.lease_time = 172800

    payload = dict(build_dhcp_save_payload(ETHERNET_MODAL, cfg, extract_csrf_token(DASHBOARD)))

    assert payload["dhcp_pool_start_ip"] == "192.168.1.30"
    assert payload["dhcp_pool_end_ip"] == "192.168.1.210"
    assert payload["dhcp_lease_time"] == "172800"
    assert payload["action"] == "SAVE"
    assert payload["CSRFtoken"] == "abc123"


def test_build_dhcp_save_payload_uses_technicolor_state_values():
    cfg = parse_dhcp_config(DASHBOARD, TECHNICOLOR_DHCP_MODAL)
    cfg.start_ip = "192.168.1.30"
    cfg.end_ip = "192.168.1.210"
    cfg.lease_time = 172800
    cfg.raw["gateway"] = {"ipaddr": "192.168.10.1", "subnetmask": "255.255.255.0"}

    payload = dict(
        build_dhcp_save_payload(TECHNICOLOR_DHCP_MODAL, cfg, extract_csrf_token(DASHBOARD))
    )

    assert payload["dhcpv4State"] == "server"
    assert payload["dhcpStartAddresslan"] == "192.168.1.30"
    assert payload["dhcpEndAddresslan"] == "192.168.1.210"
    assert payload["leaseTimelan"] == "172800s"
    assert payload["localdevIP"] == "192.168.10.1"
    assert payload["localdevmask"] == "255.255.255.0"
    assert payload["dnsServer"] == "192.168.10.1"
    assert payload["ipChanged"] == "1"

    cfg.enable = False
    disabled = dict(
        build_dhcp_save_payload(TECHNICOLOR_DHCP_MODAL, cfg, extract_csrf_token(DASHBOARD))
    )

    assert disabled["dhcpv4State"] == "disabled"
    assert disabled["dhcpv6State"] == "server"


def test_build_static_reservation_line_edit_payload():
    table = find_reservation_table(ETHERNET_MODAL)
    assert table is not None

    payload = dict(
        build_line_edit_payload(
            table,
            "TABLE-ADD",
            ip="192.168.1.99",
            mac="11:22:33:44:55:66",
            csrf_token="abc123",
        )
    )

    assert payload["host_ip"] == "192.168.1.99"
    assert payload["host_mac"] == "11:22:33:44:55:66"
    assert payload["host_name"] == "host-445566"
    assert payload["tableid"] == "dhcpStaticLease"
    assert payload["stateid"] == "state-1"
    assert payload["action"] == "TABLE-ADD"


def test_build_sleases_line_edit_payload_uses_router_index():
    table = find_reservation_table(SLEASES_NEW_MODAL)
    assert table is not None

    payload = dict(
        build_line_edit_payload(
            table,
            "TABLE-ADD",
            ip="192.168.1.99",
            mac="11:22:33:44:55:66",
            csrf_token="abc123",
        )
    )

    assert payload["sleases_name"] == "host-445566"
    assert payload["sleases_ip"] == "192.168.1.99"
    assert payload["sleases_mac"] == "11:22:33:44:55:66"
    assert payload["index"] == "1"


def test_build_broadband_switch_payload_defaults_to_eth4_dhcp():
    payload = build_broadband_switch_payload("ethernet", "csrf-token")

    assert payload == {
        "CSRFtoken": "csrf-token",
        "action": "SAVE",
        "iface_enabled": "1",
        "wan_ifname": "eth4",
        "wan_proto": "dhcp",
        "sensetype": "ETH",
    }


def test_set_broadband_mode_posts_direct_modal_payload():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeBroadbandSession()
    client.session = fake_session

    client.set_broadband_mode("ethernet")

    assert fake_session.get_paths == ["/gateway.lp"]
    assert fake_session.post_payloads == [
        {
            "CSRFtoken": "abc123",
            "action": "SAVE",
            "iface_enabled": "1",
            "wan_ifname": "eth4",
            "wan_proto": "dhcp",
            "sensetype": "ETH",
        }
    ]


def test_set_dhcp_enabled_disables_existing_config():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeConfigSession()
    client.session = fake_session

    client.set_dhcp_enabled(False)

    assert fake_session.post_payloads[0]["dhcp_server_enable"] == "0"


def test_build_direct_dhcp_payload_uses_known_agthf_fields():
    payload = build_direct_dhcp_payload(
        enabled=False,
        csrf_token="csrf-token",
        gateway_ip="192.168.1.4",
        subnetmask="255.255.255.0",
        start_ip="192.168.1.20",
        end_ip="192.168.1.200",
        lease_time=86400,
    )

    assert payload == {
        "CSRFtoken": "csrf-token",
        "action": "SAVE",
        "dhcpv4State": "disabled",
        "ipChanged": "",
        "dhcpv6State": "server",
        "localdevIP": "192.168.1.4",
        "localdevmask": "255.255.255.0",
        "dhcpStartAddresslan": "192.168.1.20",
        "dhcpEndAddresslan": "192.168.1.200",
        "leaseTimelan": "86400s",
        "dnsServer": "192.168.1.4",
    }


def test_set_dhcp_config_direct_posts_without_fetching_ethernet_modal():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeBroadbandSession()
    client.session = fake_session

    client.set_dhcp_config_direct(
        enabled=True,
        gateway_ip="192.168.1.4",
        subnetmask="255.255.255.0",
        start_ip="192.168.1.20",
        end_ip="192.168.1.200",
        lease_time=86400,
    )

    assert fake_session.get_paths == ["/gateway.lp"]
    assert fake_session.post_payloads == [
        {
            "CSRFtoken": "abc123",
            "action": "SAVE",
            "dhcpv4State": "server",
            "ipChanged": "",
            "dhcpv6State": "server",
            "localdevIP": "192.168.1.4",
            "localdevmask": "255.255.255.0",
            "dhcpStartAddresslan": "192.168.1.20",
            "dhcpEndAddresslan": "192.168.1.200",
            "leaseTimelan": "86400s",
            "dnsServer": "192.168.1.4",
        }
    ]


def test_schedule_reboot_uses_gateway_action_endpoint():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeRebootSession()
    client.session = fake_session

    result = client.schedule_reboot()

    assert fake_session.get_paths == ["/gateway.lp?action=scheduleReboot"]
    assert result["popupHeader"] == "Reboot Schedule"
    assert "within 2 minutes" in result["alertMsg"]


def test_set_dhcp_config_retries_after_csrf_403():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeConfigSession(first_post_status=403)
    client.session = fake_session

    cfg = parse_dhcp_config(DASHBOARD, ETHERNET_MODAL)
    cfg.start_ip = "192.168.1.30"

    client.set_dhcp_config(cfg)

    assert len(fake_session.post_payloads) == 2
    assert fake_session.post_payloads[0]["CSRFtoken"] == "abc123"
    assert fake_session.post_payloads[1]["CSRFtoken"] == "fresh-token"


def test_set_dhcp_config_raises_when_router_ignores_save():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    client.session = _FakeConfigSession(apply_posts=False)

    cfg = parse_dhcp_config(DASHBOARD, ETHERNET_MODAL)
    cfg.start_ip = "192.168.1.30"

    try:
        client.set_dhcp_config(cfg)
    except SessionError as exc:
        assert "non applicata" in str(exc)
        assert "inizio pool" in str(exc)
    else:
        raise AssertionError("SessionError non sollevato")


def test_set_dhcp_config_rejects_pool_containing_target_gateway():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    client.session = _FakeConfigSession(gateway_ip="192.168.1.20")
    cfg = parse_dhcp_config(DASHBOARD, ETHERNET_MODAL)

    try:
        client.set_dhcp_config(cfg)
    except SessionError as exc:
        assert "include l'IP LAN del Technicolor" in str(exc)
    else:
        raise AssertionError("SessionError non sollevato")


def test_add_static_reservation_verifies_persisted_change():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeReservationSession(persist=True)
    client.session = fake_session

    client.add_static_reservation("192.168.1.99", "11:22:33:44:55:66")

    add_payload = next(payload for payload in fake_session.post_payloads if payload["action"] == "TABLE-ADD")
    assert add_payload["sleases_name"] == "host-445566"
    assert fake_session.get_paths == [
        "/",
        "/modals/ethernet-modal.lp",
        "/",
        "/modals/ethernet-modal.lp",
    ]


@pytest.mark.parametrize("lost_first_response", [False, True])
def test_bulk_static_reservations_reuse_the_router_table(lost_first_response):
    class BatchSession(_FakeReservationSession):
        def post(self, url, data=None, **kwargs):
            payload = dict(data or {})
            self.post_payloads.append(payload)
            revision = len(re.findall(r'<tr class="saved">', self.modal))
            if payload["action"] == "TABLE-NEW":
                assert payload["stateid"] == (f"saved-{revision}" if revision else "")
                return _FakeResponse(
                    200, SLEASES_NEW_MODAL.replace('data-stateid=""', f'data-stateid="draft-{revision}"')
                )
            assert payload["action"] == "TABLE-ADD"
            assert payload["stateid"] == f"draft-{revision}"
            row = (
                f'<tr class="saved"><td>{payload["sleases_name"]}</td>'
                f'<td>{payload["sleases_mac"]}</td><td>{payload["sleases_ip"]}</td></tr>'
            )
            self.modal = re.sub(r'data-stateid="[^"]*"', f'data-stateid="saved-{revision + 1}"', self.modal)
            self.modal = self.modal.replace("</tbody>", row + "</tbody>")
            if lost_first_response and revision == 0:
                raise requests.ReadTimeout("Risposta interrotta dopo la scrittura")
            return _FakeResponse(200, self.modal)

    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    session = BatchSession()
    client.session = session
    entries = [("192.168.1.24", "AA:BB:CC:DD:EE:24"), ("192.168.1.25", "AA:BB:CC:DD:EE:25")]
    snapshots = list(client.add_static_reservations(entries))

    assert [[(r.ip, r.mac) for r in snapshot] for snapshot in snapshots] == [entries[:1], entries]
    assert session.get_paths == ["/modals/ethernet-modal.lp"] * (2 if lost_first_response else 1)
    assert [p["action"] for p in session.post_payloads] == ["TABLE-NEW", "TABLE-ADD"] * 2


def test_add_static_reservation_raises_when_router_ignores_add():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    client.session = _FakeReservationSession(persist=False)

    try:
        client.add_static_reservation("192.168.1.99", "11:22:33:44:55:66")
    except SessionError as exc:
        assert "non applicata" in str(exc)
        assert "192.168.1.99" in str(exc)
    else:
        raise AssertionError("SessionError non sollevato")


def test_get_leases_falls_back_to_ipv6devices_when_device_modal_has_no_rich_data():
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeLeaseSession()
    client.session = fake_session

    leases = client.get_leases()

    assert len(leases) == 1
    assert leases[0].hostname == "Pixel"
    assert fake_session.get_paths == ["/modals/device-modal.lp", "/modals/ipv6devices-modal.lp"]


def test_srp_handshake_is_deterministic_with_fixed_private_value():
    first = _TechnicolorSrpHandshake("admin", "secret", private_a=1)
    second = _TechnicolorSrpHandshake("admin", "secret", private_a=1)

    proof1 = first.process_challenge("abcdef0123456789", "02")
    proof2 = second.process_challenge("abcdef0123456789", "02")

    assert proof1 == proof2
    assert len(proof1) == 64
    assert len(first.expected_server_proof) == 64
    assert len(first.session_key_hex) == 64


def test_technicolor_login_prefers_root_over_login_lp(monkeypatch):
    monkeypatch.setattr(technicolor, "_TechnicolorSrpHandshake", _FakeSrpHandshake)
    client = TechnicolorAgmy2020Client(RouterAddress(host="192.168.0.2"))
    fake_session = _FakeLoginSession()
    client.session = fake_session

    client.login("admin", "secret")

    assert fake_session.get_paths == ["/", "/"]
    assert fake_session.post_payloads == [
        {"CSRFtoken": "csrf", "I": "admin", "A": "aa"},
        {"CSRFtoken": "csrf", "M": "client-proof"},
    ]


def test_registry_makes_technicolor_client():
    client = make_client("technicolor_agmy2020", RouterAddress(host="192.168.1.1"))

    assert client.display_name == "Technicolor AGMY2020"
    assert client.addr.host == "192.168.1.1"


def test_wireless_modal_reads_both_bands(monkeypatch):
    client = TechnicolorAgmy2020Client()
    bands = {
        "/": '<a data-remote="modals/wifi-settings-modal.lp">Wireless</a>',
        "/modals/wifi-settings-modal.lp": """
            <form action="modals/wifi-settings-modal.lp">
            <input name="admin_state" type="hidden" value="1">
            <input name="ssid" value="Casa &amp; Ospiti">
            <select name="security"><option value="wpa2-psk" selected="selected">WPA2</option></select>
            <input name="wpa_psk" value="fixture&amp;key">
            <span id="channel">6</span>
            </form>
        """,
        "/modals/wifi-settings-modal.lp?radio=radio_5G&iface=wl1": """
            <form action="modals/wifi-settings-modal.lp">
            <input name="admin_state" type="hidden" value="0">
            <input name="ssid" value="Casa &amp; Ospiti">
            <input name="wpa_psk" value="********">
            <select name="requested_channel"><option value="36" selected="selected">36</option></select>
            </form>
        """,
    }
    monkeypatch.setattr(client, "_authenticated_html", lambda path, *, ajax=False: bands[path])
    assert client.get_wifi_networks() == [
        dict(radio="radio_2G", ssid="Casa & Ospiti", enabled=True, channel="6", password="fixture&key"),
        dict(radio="radio_5G", ssid="Casa & Ospiti", enabled=False, channel="36", password=""),
    ]
    assert client.get_wifi_network("unknown") is None
    posted = []

    def save(path, payload, **kwargs):
        posted.append((path, dict(payload)))
        bands[path] = bands[path].replace('value="Casa &amp; Ospiti"', 'value="Casa nuova"')

    monkeypatch.setattr(client, "post_authenticated_form", save)
    client.set_wifi_network("radio_2G", {"ssid": "Casa nuova"})
    assert posted == [("/modals/wifi-settings-modal.lp", {
        "ssid": "Casa nuova", "admin_state": "1", "security": "wpa2-psk",
        "wpa_psk": "fixture&key", "action": "SAVE",
    })]

    # The stock dashboard can add its Wireless entry after loading the page.
    bands["/"] = '<div id="Wireless"></div>'
    bands["/modals/wireless-radio-modal-newEM.lp?radio=radio_2G"] = ""
    bands["/modals/wireless-radio-modal-newEM.lp?radio=radio_5G"] = ""
    bands["/modals/wireless-ap-modal-newEM.lp"] = bands["/modals/wifi-settings-modal.lp"]
    bands["/modals/wireless-ap-modal-newEM.lp?radio=radio_5G&iface=wl1"] = bands[
        "/modals/wifi-settings-modal.lp?radio=radio_5G&iface=wl1"
    ]
    assert [network["radio"] for network in client.get_wifi_networks()] == ["radio_2G", "radio_5G"]


def test_easymesh_wifi_credentials_are_separate_for_each_band(monkeypatch):
    from network_manager.parser_agmy2020 import parse_wifi_network, wifi_save_payload

    html = """
        <form action="/modals/wireless-ap-modal-newEM.lp">
          <input name="split_ssid" value="1" type="hidden">
          <input name="ap_enabledap0" value="1" type="hidden">
          <input name="ssidcred0" value="Casa 24">
          <input name="passwordcred0" value="test-password">
          <input name="ap_enabledap1" value="0" type="hidden">
          <input name="ssidcred1" value="Casa 5">
          <input name="passwordcred1" value="fixture-key-5">
          <select name="securitycred0"><option value="wpa2-psk">WPA2</option></select>
          <select name="securitycred1"><option value="wpa2-psk">WPA2</option></select>
        </form>
    """
    assert parse_wifi_network(html, "wl0") == dict(
        enabled=True, ssid="Casa 24", password="test-password", channel=""
    )
    assert parse_wifi_network(html, "wl1") == dict(
        enabled=False, ssid="Casa 5", password="fixture-key-5", channel=""
    )
    payload = dict(wifi_save_payload(html, "wl1", {"ssid": "Casa nuova", "enabled": True}))
    assert payload["ssidcred1"] == "Casa nuova"
    assert payload["ap_enabledap1"] == "1"
    assert payload["ssidcred0"] == "Casa 24"
    assert payload["passwordcred0"] == "test-password"
    assert payload["split_ssid"] == "1"
    client = TechnicolorAgmy2020Client()
    radio_html = """
        <form action="/modals/wireless-radio-modal-newEM.lp">
          <input name="sgi" value="1">
          <select name="requested_channel"><option value="auto">Automatico</option><option value="36">36</option></select>
        </form>
    """
    pages = {
        "/": '<div id="Wireless"></div>',
        "/modals/wireless-ap-modal-newEM.lp": html,
        "/modals/wireless-radio-modal-newEM.lp?radio=radio_2G": radio_html,
        "/modals/wireless-radio-modal-newEM.lp?radio=radio_5G": radio_html,
    }
    monkeypatch.setattr(client, "_authenticated_html", lambda path, **kwargs: pages[path])
    networks = client.get_wifi_networks()
    assert [(n["radio"], n["ssid"], n["channel"]) for n in networks] == [
        ("radio_2G", "Casa 24", "auto"), ("radio_5G", "Casa 5", "auto")
    ]
    writes = []

    def write(path, fields, **kwargs):
        writes.append((path, dict(fields)))
        pages[path] = pages[path].replace(
            '<option value="36">', '<option value="36" selected>'
        )

    monkeypatch.setattr(client, "post_authenticated_form", write)
    client.set_wifi_network("radio_5G", {"channel": "36"})
    assert writes == [("/modals/wireless-radio-modal-newEM.lp?radio=radio_5G", {
        "sgi": "1", "requested_channel": "36", "action": "SAVE",
    })]
    assert client.get_wifi_network("radio_2G")["channel"] == "auto"
    shared = html.replace('name="split_ssid" value="1"', 'name="split_ssid" value="0"')
    shared = re.sub(r'<(?:input|select)\b[^>]*name="(?:ssidcred1|passwordcred1|ap_enabledap1|securitycred1)"[^>]*>(?:.*?</select>)?', "", shared)
    pages["/modals/wireless-ap-modal-newEM.lp"] = shared
    shared_network = client.get_wifi_network("radio_5G")
    assert shared_network["ssid"] == "Casa 24"
    assert shared_network["password"] == "test-password"
    assert shared_network["channel"] == "36"
