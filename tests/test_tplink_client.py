from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from network_manager.clients import RouterAddress, SessionError
from network_manager.clients.registry import make_client
from network_manager.clients.tplink_tl_wa850re import (
    TpLinkTlWa850ReClient,
    tplink_encrypt,
)


class _FakeResponse:
    def __init__(self, status_code: int, text: str = ""):
        self.status_code = status_code
        self.text = text


class _FakeCookieJar:
    def clear(self) -> None:
        pass


class _FakeTpLinkSession:
    seed = "seed-for-login"
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789{}[]<>.,!@#$%^&*()_-+=|"

    def __init__(self):
        self.headers = {}
        self.cookies = _FakeCookieJar()
        self.get_urls: list[str] = []
        self.post_calls: list[tuple[int, str, str]] = []
        self.auth_ids: list[str] = []
        self.write_bodies: list[str] = []
        self.dhcp_block = (
            "id 8|1,0,0\r\n"
            "mode 2\r\n"
            "poolStart 192.168.1.100\r\n"
            "poolEnd 192.168.1.199\r\n"
            "leaseTime 3\r\n"
            "dns 0 0.0.0.0\r\n"
            "dns 1 0.0.0.0\r\n"
            "gateway 0.0.0.0\r\n"
            "autoAdj 0\r\n"
            "hostName \r\n"
        )

    def get(self, url: str, timeout=None, **kwargs):
        self.get_urls.append(url)
        return _FakeResponse(200, "<html>tplink</html>")

    def post(self, url: str, data="", headers=None, timeout=None, **kwargs):
        query = parse_qs(urlparse(url).query)
        code = int(query.get("code", ["0"])[0])
        body = data.decode("utf-8") if isinstance(data, bytes) else str(data or "")
        self.post_calls.append((code, url, body))
        if code == 7 and query.get("asyn") == ["1"]:
            return _FakeResponse(
                401,
                "00007\r\n"
                "00006\r\n"
                "00000\r\n"
                f"{self.seed}\r\n"
                f"{self.alphabet}\r\n",
            )
        if code == 7:
            self.auth_ids.append(query.get("id", [""])[0])
            return _FakeResponse(200, "00000\r\n")
        if code == 2 and body == "4|1,0,0#8|1,0,0":
            return _FakeResponse(
                200,
                "00000\r\n"
                "id 4|1,0,0\r\n"
                "ip 192.168.1.5\r\n"
                "mask 255.255.255.0\r\n"
                "gateway 192.168.1.1\r\n"
                f"{self.dhcp_block}",
            )
        if code == 2 and body == "33|1,1,0#32|1,0,0":
            return _FakeResponse(200, "00000\r\nid 33|1,1,0\r\ncSsid DemoExt\r\n")
        if code == 2 and body in {"13|1,0,0", "13|1,0,0#33|1,1,0"}:
            return _FakeResponse(
                200,
                "00000\r\n"
                "id 13|1,0,0\r\n"
                "ip 0 192.168.1.77\r\n"
                "ip 1 192.168.1.98\r\n"
                "mac 0 02-00-00-aa-00-06\r\n"
                "mac 1 00-00-00-00-00-00\r\n"
                "type 0 1\r\n"
                "type 1 0\r\n"
                "online 0 1\r\n"
                "online 1 0\r\n"
                "name 0 Demo-Phone\r\n"
                "name 1 offline\r\n"
                "DevType 0 PHONE\r\n"
                "DevType 1 OTHER\r\n"
                "id 33|1,1,0\r\n"
                "cSsid DemoExt\r\n",
            )
        if code == 1:
            self.write_bodies.append(body)
            self.dhcp_block = body
            return _FakeResponse(200, "00000\r\n")
        return _FakeResponse(200, "00000\r\n")


def test_tplink_login_reads_dhcp_config_and_clients():
    client = TpLinkTlWa850ReClient(RouterAddress(host="192.168.1.5"))
    fake_session = _FakeTpLinkSession()
    client.session = fake_session

    client.login("admin", "secret")
    cfg, gateway, token = client.get_dhcp_config()
    leases = client.get_leases()

    expected_pwd = tplink_encrypt("secret")
    assert fake_session.auth_ids == [
        tplink_encrypt(fake_session.seed, expected_pwd, fake_session.alphabet)
    ]
    assert token == fake_session.auth_ids[0]
    assert gateway is not None
    assert gateway.ipaddr == "192.168.1.5"
    assert cfg.enable is True
    assert cfg.start_ip == "192.168.1.100"
    assert cfg.end_ip == "192.168.1.199"
    assert cfg.lease_time == 180
    assert cfg.raw["tp_link_mode"] == "2"
    assert len(leases) == 1
    assert leases[0].hostname == "Demo-Phone"
    assert leases[0].mac == "02:00:00:AA:00:06"
    assert leases[0].interface_type == "Wi-Fi"
    assert leases[0].ssid == "DemoExt"
    assert client.get_wifi_networks() == [{"ssid": "DemoExt"}]
    assert leases[0].devtype == "PHONE"


def test_wifi_status_uses_explicit_ap_enable_flag(monkeypatch):
    client = TpLinkTlWa850ReClient()
    wireless = {"cSsid": "DemoExt", "bEnable": "1"}
    monkeypatch.setattr(client, "_read_blocks", lambda spec: {33: wireless})
    assert client.get_wifi_networks() == [{"ssid": "DemoExt", "enabled": True}]
    wireless["bEnable"] = "0"
    assert client.get_wifi_networks() == [{"ssid": "DemoExt", "enabled": False}]
    wireless["cSsid"] = ""
    assert client.get_wifi_networks() == [{"ssid": "", "enabled": False}]
    wireless["bEnable"] = "unknown"
    assert client.get_wifi_networks() == []
    wireless["cSsid"] = "DemoExt"
    assert client.get_wifi_networks() == [{"ssid": "DemoExt"}]


def test_wifi_reads_channel_and_psk_from_their_firmware_blocks(monkeypatch):
    client = TpLinkTlWa850ReClient()
    wireless = {"cSsid": "DemoExt", "bEnable": "1", "cPskSecret": "fixture-wifi-key"}
    basic = {"uChannel": "6", "bEnabled": "1"}
    reads = []

    def read(spec):
        reads.append(spec)
        return {33: wireless, 32: basic}

    monkeypatch.setattr(client, "_read_blocks", read)
    assert client.get_wifi_network("radio_2G") == dict(
        radio="radio_2G", ssid="DemoExt", enabled=True, channel="6", password="fixture-wifi-key"
    )
    assert reads == ["33|1,1,0#32|1,0,0"]
    assert client.get_wifi_network("radio_5G") is None
    basic["uChannel"] = "0"
    basic["bEnabled"] = "0"
    wireless["cPskSecret"] = "********"
    network = client.get_wifi_networks()[0]
    assert network["channel"] == "auto"
    assert network["enabled"] is True
    assert network["password"] == ""
    wireless["bEnable"] = "0"
    basic["bEnabled"] = "1"
    assert client.get_wifi_networks()[0]["enabled"] is False
    del wireless["bEnable"]
    assert "enabled" not in client.get_wifi_networks()[0]


def test_tplink_set_dhcp_config_posts_write_block():
    client = TpLinkTlWa850ReClient(RouterAddress(host="192.168.1.5"))
    fake_session = _FakeTpLinkSession()
    client.session = fake_session
    client.login("admin", "secret")
    cfg, _gateway, _token = client.get_dhcp_config()
    cfg.enable = False
    cfg.start_ip = "192.168.1.120"
    cfg.end_ip = "192.168.1.180"
    cfg.lease_time = 600

    client.set_dhcp_config(cfg)

    assert fake_session.write_bodies
    posted = fake_session.write_bodies[-1]
    assert "id 8|1,0,0\r\n" in posted
    assert "mode 0\r\n" in posted
    assert "poolStart 192.168.1.120\r\n" in posted
    assert "poolEnd 192.168.1.180\r\n" in posted
    assert "leaseTime 10\r\n" in posted


def test_tplink_static_reservations_are_read_only():
    client = TpLinkTlWa850ReClient(RouterAddress(host="192.168.1.5"))

    reservations, token = client.get_static_reservations()

    assert reservations == []
    assert token == ""
    try:
        client.add_static_reservation("192.168.1.50", "AA:BB:CC:DD:EE:FF")
    except SessionError as exc:
        assert "prenotazioni statiche" in str(exc)
    else:
        raise AssertionError("SessionError non sollevato")


def test_registry_makes_tplink_client():
    client = make_client("tplink_tl_wa850re", RouterAddress(host="192.168.1.5"))

    assert client.display_name == "TP-Link TL-WA850RE"
    assert client.addr.host == "192.168.1.5"
