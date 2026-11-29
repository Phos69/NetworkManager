"""Read the Netgear EX6120 settings and attached clients over its local web UI."""

import ipaddress
import re
from html.parser import HTMLParser

import requests

from ..models import DhcpConfig, DhcpLease, LanGateway
from ..parser_agmy2020 import extract_tables
from . import CredentialsRejected, LoginError, RouterClientBase, SessionError

_LOGIN_TOKEN = re.compile(r"ajax/weblogin\?id=([a-f0-9]{16,})", re.I)
_MAC = re.compile(r"\b[\da-f]{2}(?:[:-][\da-f]{2}){5}\b", re.I)
_BANDS = (("radio_2G", ""), ("radio_5G", "_5g"))
_RESTART_SETTINGS = "/backUpSettings.html"
_RESTART_PATH = "BAK_restart.htm"


class SettingsFields(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.values = {}
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag != "input":
            return
        attrs = dict(attrs)
        name = attrs.get("name") or attrs.get("id")
        if name:
            if (attrs.get("type") or "").lower() == "checkbox":
                self.values[name] = "1" if "checked" in attrs else "0"
            else:
                self.values[name] = attrs.get("value") or ""


class RestartLink(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.available = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("id") == "restartBt" and attrs.get("href") == _RESTART_PATH:
            self.available = True


def ipv4(value):
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except ValueError:
        return ""


def setting_address(fields, *keys, prefix=None):
    for key in keys:
        for item in fields.get(key, "").replace(",", " ").split():
            if address := ipv4(item):
                return address
    return ipv4(".".join(fields.get(f"{prefix}{i}", "") for i in range(1, 5))) if prefix else ""


def parse_netgear_lan(fields):
    address = setting_address(fields, "lan_ipaddr", "wan_ipaddr", prefix="ethr")
    mask = setting_address(fields, "lan_netmask", "wan_netmask", prefix="mask")
    if not address or not mask:
        raise SessionError(
            "Indirizzo o subnet Netgear non esposti nella pagina delle impostazioni."
        )
    cfg = DhcpConfig(
        enable=False,
        l2_relay_enable=False,
        primary_dns=setting_address(fields, "wan_dns", "wan_dns1_pri", prefix="pri_addr"),
        secondary_dns=setting_address(fields, "wan_dns1_sec"),
        raw={"lan_default_gateway": setting_address(fields, "wan_gateway", prefix="gateway")},
    )
    return cfg, LanGateway(ipaddr=address, subnetmask=mask), ""


def parse_netgear_wifi(fields):
    networks = []
    for radio, suffix in _BANDS:
        network = {"radio": radio, "ssid": fields.get("ssid" + suffix, "")}
        channel = (fields.get("channel" + suffix) or fields.get("initChannel" + suffix, "")).strip()
        if not network["ssid"] and not channel:
            continue
        if channel:
            network["channel"] = "auto" if channel.lower() in {"0", "auto"} else channel
        enabled = fields.get("enable_ap" + suffix, "").strip().lower()
        if enabled in {
            "1",
            "0",
            "on",
            "off",
            "true",
            "false",
            "enable",
            "disable",
            "enabled",
            "disabled",
        }:
            network["enabled"] = enabled in {"1", "on", "true", "enable", "enabled"}
        password = fields.get("passphrase" + suffix, "")
        if password and set(password) != {"*"}:
            network["password"] = password
        networks.append(network)
    return networks


def parse_netgear_leases(html, networks):
    ssids = {network["radio"]: network["ssid"] for network in networks}
    clients = {}
    for table in extract_tables(html):
        for row in table.rows:
            mac_match = _MAC.search(row.text)
            if not mac_match or not row.cells:
                continue
            address = next((ip for cell in row.cells if (ip := ipv4(cell))), "")
            mac = mac_match[0].replace("-", ":").upper()
            detail = row.cells[-1].lower()
            wireless = any(
                word in detail for word in ("wireless", "wi-fi", "wifi", "2.4", "5g", "5 ghz")
            )
            wired = any(word in detail for word in ("wired", "ethernet", "cabl"))
            radio = (
                "radio_5G"
                if "5g" in detail or "5 ghz" in detail
                else "radio_2G"
                if "2.4" in detail
                else ""
            )
            name = next(
                (
                    cell
                    for cell in row.cells[:-1]
                    if cell and not ipv4(cell) and not _MAC.search(cell)
                ),
                "",
            )
            clients.setdefault(
                (mac, address),
                DhcpLease(
                    hostname=name,
                    ip=address,
                    mac=mac,
                    address_source="Netgear EX6120",
                    interface_type="Wi-Fi" if wireless else "Ethernet" if wired else "",
                    ssid=ssids.get(radio, "") if wireless else "",
                    radio=radio if wireless else "",
                    raw={"online": "1"} if wireless and "offline" not in detail else {},
                ),
            )
    return list(clients.values())


class NetgearEx6120Client(RouterClientBase):
    display_name = "Netgear EX6120"
    supports_l2_relay = False
    supports_dhcp_config_write = False
    supports_static_reservations = False

    def __init__(self, address=None, timeout=None):
        super().__init__(address, timeout)
        self.session = requests.Session()
        self.session.trust_env = False
        self.settings = None
        self.restart_requested = False

    def get(self, path):
        response = self.session.get(
            self.addr.base + path,
            headers={"Referer": self.addr.base + "/"},
            timeout=self.timeout,
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise SessionError("La pagina Netgear ha reindirizzato la richiesta.")
        return response

    def login(self, username, password):
        page = self.get("/")
        page.raise_for_status()
        token = _LOGIN_TOKEN.search(page.text)
        if not token:
            raise LoginError("Pagina di accesso Netgear EX6120 non riconosciuta.")
        response = self.session.post(
            self.addr.base + "/ajax/weblogin?id=" + token[1],
            data={
                "email_auth": username,
                "passwd_auth": password,
                "login_ng": "ng-hide",
                "next_file": "index.htm",
                "support_cookie": "1",
                "ajax": "1",
            },
            headers={
                "Origin": self.addr.base,
                "Referer": self.addr.base + "/",
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=self.timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        parts = response.text.strip().split("@")
        if parts[0] == "1":
            raise CredentialsRejected("E-mail o password Netgear rifiutate dall’apparato.")
        if response.status_code != 200 or len(parts) < 2 or parts[0] != "0" or not parts[1]:
            raise LoginError("Risposta di autenticazione Netgear non riconosciuta.")
        self.session.cookies.set("session_id", parts[1], domain=self.addr.host, path="/")
        page = self.get("/start.htm")
        page.raise_for_status()
        if self.is_login_page(page.text):
            raise LoginError("Netgear non ha confermato la sessione.")

    def logout(self):
        try:
            if not self.restart_requested:
                page = self.get("/logout.htm")
                if page.status_code == 404:
                    self.get("/logout.html")
        finally:
            self.settings = None
            self.session.cookies.clear()
            self.session.close()

    def schedule_reboot(self):
        settings = self.get(_RESTART_SETTINGS)
        settings.raise_for_status()
        if not RestartLink(settings.text).available:
            raise SessionError("Il comando di riavvio non è disponibile nel pannello Netgear.")
        self.restart_requested = True
        response = self.session.get(
            self.addr.base + "/" + _RESTART_PATH,
            headers={"Referer": self.addr.base + _RESTART_SETTINGS},
            timeout=self.timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.status_code != 200 or self.is_login_page(response.text):
            raise SessionError(
                "Il Netgear non ha confermato la ricezione della richiesta di riavvio."
            )
        return {"requested": True}

    @staticmethod
    def is_login_page(html):
        return "passwd_auth" in html and ("weblogin" in html.lower() or "web_login" in html.lower())

    def read_settings(self):
        if self.settings is None:
            for path in ("/wifiSettings.html", "/wifiSettings.htm", "/wifisettings.html"):
                page = self.get(path)
                if page.status_code == 404:
                    continue
                page.raise_for_status()
                if self.is_login_page(page.text):
                    raise SessionError("Sessione Netgear scaduta.")
                fields = SettingsFields(page.text).values
                if {"ssid", "ssid_5g", "lan_ipaddr", "wan_ipaddr", "ethr1"} & fields.keys():
                    self.settings = fields
                    break
            else:
                raise SessionError("Pagina impostazioni Netgear EX6120 non leggibile.")
        return self.settings

    def get_dhcp_config(self):
        return parse_netgear_lan(self.read_settings())

    def get_wifi_networks(self):
        return parse_netgear_wifi(self.read_settings())

    def get_wifi_network(self, radio):
        return next(
            (network for network in self.get_wifi_networks() if network["radio"] == radio), None
        )

    def get_leases(self):
        for path in ("/DEV_device.htm", "/DEV_device.html", "/attached_devices.htm"):
            page = self.get(path)
            if page.status_code == 404:
                continue
            page.raise_for_status()
            if self.is_login_page(page.text):
                raise SessionError("Sessione Netgear scaduta.")
            try:
                networks = self.get_wifi_networks()
            except SessionError:
                networks = []
            return parse_netgear_leases(page.text, networks)
        raise SessionError("Elenco dei client Netgear non disponibile.")

    def get_static_reservations(self):
        return [], ""

    def set_dhcp_config(self, cfg):
        raise SessionError("La configurazione DHCP del Netgear è in sola lettura.")

    def add_static_reservation(self, ip, mac):
        raise SessionError("Il Netgear non espone prenotazioni DHCP.")

    def modify_static_reservation(self, domain, ip, mac):
        raise SessionError("Il Netgear non espone prenotazioni DHCP.")

    def delete_static_reservations(self, domains):
        raise SessionError("Il Netgear non espone prenotazioni DHCP.")
