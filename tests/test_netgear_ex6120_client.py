"""Verify the EX6120 reads using the restored driver's form and login shapes."""

from urllib.parse import urlsplit

import pytest
import requests
from test_web_inventory import GATEWAY, api, collected

from network_manager.clients import CredentialsRejected, RouterAddress
from network_manager.clients.netgear_ex6120 import NetgearEx6120Client
from network_manager.web import service
from network_manager.web.server import create_app

AP = dict(
    GATEWAY,
    host="192.168.1.3",
    label="Netgear Giardino",
    username="garden@example.test",
    vendor="netgear_ex6120",
    role="switch",
    medium="wired",
)
LOGIN = """
<html><script>var url = "ajax/weblogin?id=abcdef0123456789";</script>
<input name="passwd_auth" type="password"></html>
"""
SETTINGS = """
<form action="wifisettings.cgi">
<input type="hidden" name="ethr1" value="192"><input name="ethr2" value="168">
<input name="ethr3" value="1"><input name="ethr4" value="3">
<input name="lan_netmask" value="255.255.255.0">
<input name="wan_gateway" value="192.168.1.1"><input name="wan_dns" value="192.168.1.1">
<input type="checkbox" name="enable_ap" checked><input name="ssid" value="Giardino &amp; casa">
<select name="channel"><option value="auto">Auto</option></select>
<input name="initChannel" value="6"><input name="passphrase" value="fixture-netgear-password">
<input type="checkbox" name="enable_ap_5g"><input name="ssid_5g" value="Giardino 5G">
<select name="channel_5g"><option value="0">Auto</option></select>
<input name="initChannel_5g" value="0"><input name="passphrase_5g" value="********"></form>
"""
CLIENTS = """
<table><tr><th>Device Name</th><th>IP address</th><th>MAC address</th><th>Connection</th></tr>
<tr><td>ESP giardino</td><td>192.168.1.50</td><td>aa-bb-cc-dd-ee-a1</td><td>Wireless 2.4G</td></tr>
<tr><td>NAS</td><td>192.168.1.60</td><td>aa:bb:cc:dd:ee:a2</td><td>Wired</td></tr></table>
"""
RADIO_ROWS = """
<tr><td>DemoAP Giardino</td><td>192.168.1.3</td><td>02:00:00:aa:00:04</td><td>Wireless 2.4G</td></tr>
<tr><td>DemoAP_Giardino5</td><td>192.168.1.3</td><td>02:00:00:aa:00:03</td><td>Wireless 5G</td></tr>
"""


class Genie:
    def __init__(self):
        self.cookies = requests.cookies.RequestsCookieJar()
        self.logged_in = False
        self.posts = []
        self.requests = []
        self.clients = CLIENTS

    @staticmethod
    def response(url, body, status=200):
        result = requests.Response()
        result.url, result.status_code = url, status
        result.encoding = "utf-8"
        result._content = body.encode("utf-8")
        return result

    def get(self, url, **options):
        path = urlsplit(url).path
        self.requests.append(path)
        if path == "/" or self.cookies.get("session_id") != "fixture":
            return self.response(url, LOGIN)
        pages = {
            "/start.htm": "EX6120",
            "/wifiSettings.html": SETTINGS,
            "/DEV_device.htm": self.clients,
            "/logout.htm": "Signed out",
            "/backUpSettings.html": '<a id="restartBt" href="BAK_restart.htm">Restart</a>',
            "/BAK_restart.htm": "Restarting",
        }
        return self.response(url, pages.get(path, ""), 200 if path in pages else 404)

    def post(self, url, *, data, **options):
        assert url == "http://192.168.1.3/ajax/weblogin?id=abcdef0123456789"
        assert options["allow_redirects"] is False
        self.posts.append(url)
        self.logged_in = (
            data["email_auth"] == AP["username"] and data["passwd_auth"] == AP["password"]
        )
        reply = "0@fixture@index.htm@0" if self.logged_in else "1@0@web_login.html"
        return self.response(url, reply)

    def close(self):
        pass


def test_netgear_rejects_bad_credentials_without_retries():
    client = NetgearEx6120Client(RouterAddress(AP["host"]))
    client.session = Genie()
    with pytest.raises(CredentialsRejected):
        client.login(AP["username"], "wrong")
    assert len(client.session.posts) == 1
    assert not client.session.cookies


def test_netgear_profile_reads_lan_wifi_and_clients(tmp_path, hardware, monkeypatch):
    original = service.make_client
    sessions = []
    client_table = CLIENTS.replace("</table>", RADIO_ROWS + "</table>")

    def make_client(vendor, address):
        if vendor != AP["vendor"]:
            return original(vendor, address)
        client = NetgearEx6120Client(address)
        client.session = Genie()
        client.session.clients = client_table
        sessions.append(client.session)
        return client

    monkeypatch.setattr(service, "make_client", make_client)
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    probe = post("test-profile", **AP)
    assert probe["capabilities"] == ["dhcp", "leases", "wifi_config"]
    key = post("profile", **AP, parent=gateway)["id"]
    result = collected(state, key)
    profile = next(p for p in result["profiles"] if p["id"] == key)
    assert profile["job"]["phase"] == "done"
    assert profile["edit_sections"] == [] and profile["can_reserve"] is False
    assert profile["can_reboot"] is True
    assert profile["network_config"]["subnet"] == "255.255.255.0"
    assert profile["network_config"]["gateway"] == "192.168.1.1"
    assert profile["network_config"]["dns"][0] == "192.168.1.1"
    networks = {network["radio"]: network for network in profile["wifi_networks"]}
    assert networks["radio_2G"]["enabled"] is True and networks["radio_2G"]["channel"] == "6"
    assert networks["radio_5G"]["enabled"] is False and networks["radio_5G"]["channel"] == "auto"
    assert not networks["radio_5G"].get("has_key")
    assert "fixture-netgear-password" not in str(result)
    assert post("wifi-key", host=AP["host"], id=key, radio="radio_2G", ssid="Giardino & casa") == {
        "password": "fixture-netgear-password"
    }
    post("wifi-key", status=409, host=AP["host"], id=key, radio="radio_5G", ssid="Giardino 5G")
    clients = {d["name"]: d for d in result["devices"]}
    assert "DemoAP Giardino" not in clients
    assert "DemoAP_Giardino5" not in clients
    assert clients["ESP giardino"]["attachment"] == key
    assert clients["ESP giardino"]["connection"]["ssid"] == "Giardino & casa"
    assert clients["NAS"]["attachment"] is None
    client_table = CLIENTS
    post("refresh", host=AP["host"])
    assert {d["name"] for d in state()["devices"]} == clients.keys()
    post("settings", status=409, host=AP["host"])
    sessions_before = len(sessions)
    post("device-reboot", status=409, host=AP["host"], id=key)
    assert len(sessions) == sessions_before
    result = post("device-reboot", host=AP["host"], id=key, confirm=True)
    assert result["message"] == "Richiesta di riavvio inviata all’apparato."
    assert sessions[-1].requests == ["/", "/start.htm", "/backUpSettings.html", "/BAK_restart.htm"]
