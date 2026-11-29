"""HTTP client for the TP-Link TL-WA850RE repeater web UI."""
from __future__ import annotations

import logging
import math
import re
from urllib.parse import quote, unquote

import requests

from ..models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from . import LoginError, RouterAddress, RouterClientBase, SessionError

log = logging.getLogger("network_manager.clients.tplink_tl_wa850re")

_DEFAULT_ENCRYPT_KEY = "RDpbLfCPsJZ7fiv"  # gitleaks:allow (public protocol constant)
_DEFAULT_ENCRYPT_ALPHABET = (
    "yLwVl0zKqws7LgKPRQ84Mdt708T1qQ3Ha7xv3H7NyU84p21BriUWBU43odz3iP4rBL3cD02KZciXTysVXiV8ngg"
    "6vL48rPJyAUw0HurW20xqxv9aYb4M9wK1Ae0wlro510qXeU07kV57fQMc8L6aLgMLwygtc0F10a0Dg70TOoou"
    "yFhdysuRMO51yY5ZlOZZLEal1h0t9YQW0Ko7oBwmCAHoic4HYbUyVeU3sfQ1xtXcPcf1aT303wAQhv66qzW"
)

TDDP_INSTRUCT = 0
TDDP_WRITE = 1
TDDP_READ = 2
TDDP_AUTH = 7
TDDP_GETPEERMAC = 8
TDDP_LOGOUT = 11

LAN_BLOCK = "4|1,0,0"
DHCPS_BLOCK = "8|1,0,0"
STARTTABLE_BLOCK = "13|1,0,0"
WIRELESS_AP_BLOCK = "33|1,1,0"
WIRELESS_BASIC_BLOCK = "32|1,0,0"
STATUS_OK = 0
STATUS_UNAUTH = 7


def tplink_encrypt(
    value: str,
    key: str = _DEFAULT_ENCRYPT_KEY,
    alphabet: str = _DEFAULT_ENCRYPT_ALPHABET,
) -> str:
    """Port of the TL-WA850RE bundled `$.su.encrypt` JavaScript helper."""
    out: list[str] = []
    max_len = max(len(value), len(key))
    for index in range(max_len):
        left = 187 if index >= len(value) else ord(value[index])
        right = 187 if index >= len(key) else ord(key[index])
        out.append(alphabet[(left ^ right) % len(alphabet)])
    return "".join(out)


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _status_and_data(text: str) -> tuple[int, str]:
    first_newline = min((pos for pos in (text.find("\r"), text.find("\n")) if pos >= 0), default=-1)
    if first_newline < 0:
        head, tail = text, ""
    else:
        head = text[:first_newline]
        tail = text[first_newline:].lstrip("\r\n")
    try:
        return int(head.lstrip("0") or "0"), tail
    except ValueError:
        return STATUS_OK, text


def _is_zero_mac(mac: str) -> bool:
    return mac.replace("-", "").replace(":", "").strip("0") == ""


def _normalize_mac(mac: str) -> str:
    return mac.strip().replace("-", ":").upper()


def _first(block: dict, key: str, default: str = "") -> str:
    value = block.get(key, default)
    return value if isinstance(value, str) else default


def _indexed(block: dict, key: str, index: int, default: str = "") -> str:
    value = block.get(key)
    if not isinstance(value, dict):
        return default
    return str(value.get(index, default))


def _parse_blocks(text: str) -> dict[int, dict]:
    blocks: dict[int, dict] = {}
    current: dict | None = None
    for raw_line in _lines(text):
        line = raw_line.rstrip("\n\r")
        if not line:
            continue
        parts = line.split(" ", 2)
        if parts[0] == "id" and len(parts) >= 2:
            raw_id = parts[1].split("|", 1)[0]
            try:
                block_id = int(raw_id)
            except ValueError:
                current = None
                continue
            current = {"id": parts[1]}
            blocks[block_id] = current
            continue
        if current is None:
            continue

        key = parts[0]
        if len(parts) == 1:
            current[key] = ""
            continue
        if len(parts) == 3 and parts[1].isdigit():
            current.setdefault(key, {})[int(parts[1])] = unquote(parts[2] if len(parts) > 2 else "")
            continue
        current[key] = unquote(parts[1] if len(parts) == 2 else f"{parts[1]} {parts[2]}")
    return blocks


def _block_to_text(block: dict) -> str:
    lines: list[str] = []
    for key, value in block.items():
        if isinstance(value, dict):
            for index in sorted(value):
                lines.append(f"{key} {index} {quote(str(value[index]), safe='')}")
        else:
            encoded = value if key == "id" else quote(str(value), safe="")
            lines.append(f"{key} {encoded}")
    return "\r\n".join(lines) + "\r\n"


class TpLinkTlWa850ReClient(RouterClientBase):
    """Stateful client for the TL-WA850RE text/TDDP-like web protocol."""

    DEFAULT_TIMEOUT = 8.0
    display_name = "TP-Link TL-WA850RE"
    supports_static_reservations = False
    supports_l2_relay = False

    def __init__(self, address: RouterAddress | None = None, timeout: float | None = None):
        super().__init__(address=address, timeout=timeout)
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "DHCP-Manager/0.2 (+https://localhost)",
                "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            }
        )
        self._session_token = ""

    def _url(self, query: str = "") -> str:
        return self.addr.base + "/" + query

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "text/plain, */*; q=0.01",
            "Content-Type": "text/plain;charset=UTF-8",
            "Origin": self.addr.base,
            "Referer": self.addr.base + "/",
            "X-Requested-With": "XMLHttpRequest",
        }

    def _post_code(
        self,
        code: int,
        *,
        data: str = "",
        asyn: int = 0,
        token: str | None = None,
        require_auth: bool = True,
        check: bool = True,
    ) -> str:
        if token is None:
            token = self._session_token
        query = f"?code={code}&asyn={asyn}"
        if token:
            query += "&id=" + quote(token, safe="")
        log.debug("POST TP-Link %s body=%r", query, data[:80])
        try:
            resp = self.session.post(
                self._url(query),
                data=data,
                headers=self._headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise SessionError(f"Richiesta TP-Link fallita: {e}") from e
        if check and resp.status_code == 401 and not resp.text:
            raise SessionError("Sessione TP-Link scaduta: rieffettua il login.")
        if check and resp.status_code >= 400 and resp.status_code != 401:
            raise SessionError(f"HTTP {resp.status_code} dal TP-Link.")
        status, payload = _status_and_data(resp.text)
        if check and status != STATUS_OK:
            if status == STATUS_UNAUTH and require_auth:
                raise SessionError("Sessione TP-Link scaduta: rieffettua il login.")
            raise SessionError(f"Errore TP-Link {status:05d}: {payload[:120]}")
        return payload

    @staticmethod
    def _login_token(password: str, seed: str, alphabet: str) -> str:
        encrypted_password = tplink_encrypt(password)
        return tplink_encrypt(seed, encrypted_password, alphabet)

    def login(self, username: str, password: str) -> None:
        """Authenticate. The extender only asks for a local admin password."""
        del username
        log.info("Login TP-Link TL-WA850RE su %s", self.addr.base)
        try:
            self.session.get(self.addr.base + "/", timeout=self.timeout)
        except requests.RequestException as e:
            raise LoginError(f"Impossibile contattare il TP-Link: {e}") from e

        try:
            resp = self.session.post(
                self._url("?code=7&asyn=1"),
                data="",
                headers=self._headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise LoginError(f"Handshake TP-Link fallito: {e}") from e

        _status, payload = _status_and_data(resp.text)
        auth_info = _lines(payload.rstrip("\r\n"))
        if len(auth_info) < 4:
            raise LoginError("Challenge TP-Link incompleto.")
        seed, alphabet = auth_info[2], auth_info[3]
        token = self._login_token(password, seed, alphabet)

        try:
            auth_payload = self._post_code(
                TDDP_AUTH,
                token=token,
                require_auth=False,
            )
        except SessionError as e:
            raise LoginError(str(e)) from e
        if auth_payload.strip() and auth_payload.splitlines()[0].strip() not in {"", "0", "00000"}:
            raise LoginError("Credenziali rifiutate dal TP-Link.")
        self._session_token = token
        try:
            self.get_dhcp_config()
        except SessionError as e:
            self._session_token = ""
            raise LoginError(f"Login TP-Link non verificato: {e}") from e
        log.info("Login TP-Link riuscito.")

    def logout(self) -> None:
        if self._session_token:
            try:
                self._post_code(TDDP_LOGOUT, require_auth=False, check=False)
            except SessionError:
                pass
        self.session.cookies.clear()
        self._session_token = ""

    def _read_blocks(self, block_spec: str) -> dict[int, dict]:
        payload = self._post_code(TDDP_READ, data=block_spec)
        return _parse_blocks(payload)

    def get_dhcp_config(self) -> tuple[DhcpConfig, LanGateway | None, str]:
        blocks = self._read_blocks(f"{LAN_BLOCK}#{DHCPS_BLOCK}")
        lan = blocks.get(4, {})
        dhcp = blocks.get(8, {})
        mode = _first(dhcp, "mode", "0")
        try:
            lease_time = int(_first(dhcp, "leaseTime", "1440")) * 60
        except ValueError:
            lease_time = 86400
        cfg = DhcpConfig(
            enable=mode != "0",
            l2_relay_enable=False,
            start_ip=_first(dhcp, "poolStart"),
            end_ip=_first(dhcp, "poolEnd"),
            lease_time=lease_time,
            domain_name=_first(dhcp, "hostName"),
            primary_dns=_indexed(dhcp, "dns", 0),
            secondary_dns=_indexed(dhcp, "dns", 1),
            raw={
                "tp_link_mode": mode,
                "tp_link_gateway": _first(dhcp, "gateway"),
                "lan_default_gateway": _first(lan, "gateway"),
                "tp_link_auto_adj": _first(dhcp, "autoAdj", "0"),
            },
        )
        gateway = None
        if _first(lan, "ip") and _first(lan, "mask"):
            gateway = LanGateway(ipaddr=_first(lan, "ip"), subnetmask=_first(lan, "mask"))
        return cfg, gateway, self._session_token

    def set_dhcp_config(self, cfg: DhcpConfig) -> None:
        current, _gateway, _token = self.get_dhcp_config()
        raw = cfg.raw if isinstance(cfg.raw, dict) else {}
        current_raw = current.raw if isinstance(current.raw, dict) else {}
        mode = str(raw.get("tp_link_mode") or current_raw.get("tp_link_mode") or "1")
        if not cfg.enable:
            mode = "0"
        elif mode == "0":
            mode = "1"
        lease_minutes = max(1, min(2880, int(math.ceil(max(cfg.lease_time, 60) / 60))))
        block = {
            "id": DHCPS_BLOCK,
            "mode": mode,
            "poolStart": cfg.start_ip,
            "poolEnd": cfg.end_ip,
            "leaseTime": str(lease_minutes),
            "dns": {
                0: cfg.primary_dns or current.primary_dns or "0.0.0.0",
                1: cfg.secondary_dns or current.secondary_dns or "0.0.0.0",
            },
            "gateway": str(raw.get("tp_link_gateway") or current_raw.get("tp_link_gateway") or "0.0.0.0"),
            "autoAdj": str(raw.get("tp_link_auto_adj") or current_raw.get("tp_link_auto_adj") or "0"),
            "hostName": cfg.domain_name or current.domain_name,
        }
        log.info(
            "Config DHCP TP-Link: mode=%s pool=%s-%s lease=%sm",
            mode,
            cfg.start_ip,
            cfg.end_ip,
            lease_minutes,
        )
        self._post_code(TDDP_WRITE, data=_block_to_text(block))

        applied, _gw, _token = self.get_dhcp_config()
        if (
            applied.enable != cfg.enable
            or applied.start_ip != cfg.start_ip
            or applied.end_ip != cfg.end_ip
            or applied.lease_time != lease_minutes * 60
        ):
            raise SessionError("Configurazione DHCP TP-Link non applicata dopo il salvataggio.")

    def get_wifi_networks(self) -> list[dict]:
        blocks = self._read_blocks(f"{WIRELESS_AP_BLOCK}#{WIRELESS_BASIC_BLOCK}")
        wireless = blocks.get(33, {})
        basic = blocks.get(32, {})
        ssid = _first(wireless, "cSsid").strip()
        enabled = _first(wireless, "bEnable").strip()
        if not ssid and enabled not in {"0", "1"}:
            return []
        network = {"ssid": ssid}
        if enabled in {"0", "1"}:
            network["enabled"] = enabled == "1"
        channel = _first(basic, "uChannel").strip()
        if channel.isascii() and channel.isdecimal():
            network["channel"] = "auto" if channel == "0" else channel
        if "cPskSecret" in wireless:
            password = _first(wireless, "cPskSecret")
            if _first(wireless, "bSecurityEnable") == "0" or re.fullmatch(r"[*•]+", password):
                password = ""
            network["password"] = password
        return [network]

    def get_wifi_network(self, radio: str) -> dict | None:
        if radio != "radio_2G":
            return None
        networks = self.get_wifi_networks()
        return dict(networks[0], radio=radio) if networks else None

    def get_leases(self) -> list[DhcpLease]:
        try:
            blocks = self._read_blocks(f"{STARTTABLE_BLOCK}#{WIRELESS_AP_BLOCK}")
        except SessionError:
            blocks = self._read_blocks(STARTTABLE_BLOCK)
        table = blocks.get(13, {})
        local_ssid = _first(blocks.get(33, {}), "cSsid")
        leases: list[DhcpLease] = []
        macs = table.get("mac", {})
        if not isinstance(macs, dict):
            return leases
        for index in sorted(macs):
            mac = str(macs[index])
            if _is_zero_mac(mac) or _indexed(table, "online", index) == "0":
                continue
            iface = "Ethernet" if _indexed(table, "type", index) == "0" else "Wi-Fi"
            ssid = local_ssid if iface == "Wi-Fi" else ""
            leases.append(
                DhcpLease(
                    hostname=_indexed(table, "name", index) or "ANONYMOUS",
                    ip=_indexed(table, "ip", index),
                    mac=_normalize_mac(mac),
                    address_source="TP-Link",
                    interface_type=iface,
                    devtype=_indexed(table, "DevType", index),
                    ssid=ssid,
                    raw={"table_index": index, "online": _indexed(table, "online", index)},
                )
            )
        log.info("Client TP-Link ricevuti: %d", len(leases))
        return leases

    def get_static_reservations(self) -> tuple[list[StaticReservation], str]:
        return [], self._session_token

    def add_static_reservation(self, ip: str, mac: str) -> None:
        raise SessionError(
            "Il TP-Link TL-WA850RE non espone prenotazioni statiche DHCP nella web UI."
        )

    def modify_static_reservation(self, domain: str, ip: str, mac: str) -> None:
        raise SessionError(
            "Il TP-Link TL-WA850RE non espone prenotazioni statiche DHCP nella web UI."
        )

    def delete_static_reservations(self, domains: list[str]) -> None:
        if domains:
            raise SessionError(
                "Il TP-Link TL-WA850RE non espone prenotazioni statiche DHCP nella web UI."
            )
