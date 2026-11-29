"""HTTP client for Technicolor AGMY2020 / AGTHF web UI."""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import secrets
from collections.abc import Iterator, Sequence
from time import sleep
from typing import Any

import requests

from ..models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from ..parser_agmy2020 import (
    TableInfo,
    build_dhcp_save_payload,
    build_line_edit_payload,
    build_table_action_payload,
    build_table_new_payload,
    extract_controls,
    extract_csrf_token,
    extract_form_action,
    find_reservation_table,
    is_login_page,
    parse_device_identity,
    parse_dhcp_config,
    parse_dhcp_leases,
    parse_internet_status,
    parse_lan_gateway,
    parse_static_reservations,
    parse_table_domain,
    parse_wifi_network,
    wifi_channel_payload,
    wifi_modal_paths,
    wifi_save_payload,
)
from . import CredentialsRejected, LoginError, RouterAddress, RouterClientBase, SessionError

log = logging.getLogger("network_manager.clients.technicolor_agmy2020")


def _mac_key(mac: str) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", mac).upper()


def _gateway_from_config(cfg: DhcpConfig) -> LanGateway | None:
    raw = cfg.raw if isinstance(cfg.raw, dict) else {}
    gateway = raw.get("gateway")
    if not isinstance(gateway, dict):
        return None
    ipaddr = str(gateway.get("ipaddr") or gateway.get("ip") or "").strip()
    subnetmask = str(gateway.get("subnetmask") or gateway.get("mask") or "").strip()
    if not ipaddr or not subnetmask:
        return None
    return LanGateway(ipaddr=ipaddr, subnetmask=subnetmask)


_SRP_N = int(
    "ac6bdb41324a9a9bf166de5e1389582faf72b6651987ee07fc3192943db56050a"
    "37329cbb4a099ed8193e0757767a13dd52312ab4b03310dcd7f48a9da04fd50e"
    "8083969edb767b0cf6095179a163ab3661a05fbd5faaae82918a9962f0b93b"
    "855f97993ec975eeaa80d740adbf4ff747359d041d5c33ea71d281e446b147"
    "73bca97b43a23fb801676bd207a436c6481f1d2b9078717461a5b9d32e688"
    "f87748544523b524b0d57d5ea77a2775d2ecfa032cfbdbf52fb378616027"
    "9004e57ae6af874e7303ce53299ccc041c7bc308d82a5698f3a8d0c38271"
    "ae35f8e9dbfbb694b5c803d89f7ae435de236d525f54759b65e372fcd68e"
    "f20fa7111f9e4aff73",
    16,
)
_SRP_G = 2
_SRP_PAD_BYTES = 256
_SRP_K = int("05b9e8ef059c6b32ea59fc1d322d37f04aa30bae5aa9003b8321e21ddb04e300", 16)
_SRP_H_N_XOR_G = "4a76a9a2402bdd18123389b72ebbda50a30f65aedb90d7273130edea4b29cc4c"
_BROADBAND_MODE_ALIASES = {
    "eth": "ethernet",
    "ethernet": "ethernet",
    "wan": "ethernet",
    "dsl": "vdsl",
    "vdsl": "vdsl",
    "vdsl2": "vdsl",
}
_BROADBAND_PRESETS = {
    "ethernet": {"wan_ifname": "eth4", "wan_proto": "dhcp", "sensetype": "ETH"},
    "vdsl": {"wan_ifname": "ptm0", "wan_proto": "pppoe", "sensetype": "VDSL2"},
}


def _even_hex(value: int | str) -> str:
    if isinstance(value, int):
        out = f"{value:x}"
    else:
        out = value.lower().strip()
    return out if len(out) % 2 == 0 else "0" + out


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_hex(hex_value: str) -> str:
    return hashlib.sha256(bytes.fromhex(_even_hex(hex_value))).hexdigest()


def build_broadband_switch_payload(
    mode: str,
    csrf_token: str,
    *,
    wan_ifname: str | None = None,
    wan_proto: str | None = None,
    iface_enabled: bool = True,
) -> dict[str, str]:
    """Build the direct POST payload used by the TIM broadband modal."""
    normalized = _BROADBAND_MODE_ALIASES.get(mode.strip().lower())
    if normalized is None:
        known = ", ".join(sorted(_BROADBAND_PRESETS))
        raise ValueError(f"Modalita' broadband Technicolor non supportata: {mode!r}. Valori: {known}")
    preset = _BROADBAND_PRESETS[normalized]
    return {
        "CSRFtoken": csrf_token,
        "action": "SAVE",
        "iface_enabled": "1" if iface_enabled else "0",
        "wan_ifname": wan_ifname or preset["wan_ifname"],
        "wan_proto": wan_proto or preset["wan_proto"],
        "sensetype": preset["sensetype"],
    }


def build_direct_dhcp_payload(
    *,
    enabled: bool,
    csrf_token: str,
    gateway_ip: str,
    subnetmask: str,
    start_ip: str,
    end_ip: str,
    lease_time: int,
    dns_server: str | None = None,
    dhcpv6_state: str = "server",
) -> dict[str, str]:
    """Build the AGTHF ethernet-modal payload without reading the modal HTML."""
    return {
        "CSRFtoken": csrf_token,
        "action": "SAVE",
        "dhcpv4State": "server" if enabled else "disabled",
        "ipChanged": "",
        "dhcpv6State": dhcpv6_state,
        "localdevIP": gateway_ip,
        "localdevmask": subnetmask,
        "dhcpStartAddresslan": start_ip,
        "dhcpEndAddresslan": end_ip,
        "leaseTimelan": f"{lease_time}s",
        "dnsServer": dns_server or gateway_ip,
    }


def _pad_srp_int(value: int) -> bytes:
    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    if len(raw) > _SRP_PAD_BYTES:
        raw = raw[-_SRP_PAD_BYTES:]
    return b"\x00" * (_SRP_PAD_BYTES - len(raw)) + raw


class _TechnicolorSrpHandshake:
    """Reimplementation of the router's bundled srp-min JavaScript."""

    def __init__(self, username: str, password: str, private_a: int | None = None):
        self.username = username
        self.password = password
        self.private_a = private_a if private_a is not None else self._random_private()
        self.A = pow(_SRP_G, self.private_a, _SRP_N)
        while self.A % _SRP_N == 0:
            self.private_a = self._random_private()
            self.A = pow(_SRP_G, self.private_a, _SRP_N)
        self.A_hex = _even_hex(self.A)
        self.session_key_hex = ""
        self.expected_server_proof = ""

    @staticmethod
    def _random_private() -> int:
        return secrets.randbits(256) or 1

    @staticmethod
    def _scrambling_parameter(client_a: int, server_b: int) -> int:
        digest = hashlib.sha256(_pad_srp_int(client_a) + _pad_srp_int(server_b)).hexdigest()
        return int(digest, 16)

    def process_challenge(self, salt_hex: str, server_b_hex: str) -> str:
        salt_hex = _even_hex(salt_hex)
        server_b_hex = _even_hex(server_b_hex)
        server_b = int(server_b_hex, 16)
        u = self._scrambling_parameter(self.A, server_b)
        if server_b % _SRP_N == 0 or u == 0:
            raise LoginError("Challenge SRP non valido ricevuto dal router.")

        inner = _sha256_text(f"{self.username}:{self.password}")
        x = int(_sha256_hex(salt_hex + inner), 16)
        gx = pow(_SRP_G, x, _SRP_N)
        base = (server_b - (_SRP_K * gx % _SRP_N)) % _SRP_N
        exponent = (self.private_a + (u * x % _SRP_N)) % _SRP_N
        shared = pow(base, exponent, _SRP_N)
        self.session_key_hex = _sha256_hex(_even_hex(shared))

        username_hash = _sha256_text(self.username)
        proof = _sha256_hex(
            _SRP_H_N_XOR_G
            + username_hash
            + salt_hex
            + self.A_hex
            + server_b_hex
            + self.session_key_hex
        )
        self.expected_server_proof = _sha256_hex(self.A_hex + proof + self.session_key_hex)
        return proof


class TechnicolorAgmy2020Client(RouterClientBase):
    """Stateful client for the Technicolor SRP + .lp modal web UI."""

    DEFAULT_TIMEOUT = 8.0
    display_name = "Technicolor AGMY2020"
    supports_l2_relay = False
    supports_lan_gateway_config = True
    wifi_interfaces = {"radio_2G": "wl0", "radio_5G": "wl1"}

    def __init__(
        self,
        address: RouterAddress | None = None,
        timeout: float | None = None,
        *,
        verify_tls: bool | str = True,
    ):
        super().__init__(address=address, timeout=timeout)
        self.verify_tls = verify_tls
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "DHCP-Manager/0.2 (+https://localhost)",
                "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            }
        )
        self._csrf_token: str | None = None
        self._session_key_hex = ""

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return self.addr.base + path

    def _remember_csrf(self, html: str) -> bool:
        try:
            self._csrf_token = extract_csrf_token(html)
        except ValueError:
            return False
        return True

    def _get(self, path: str, *, ajax: bool = False, referer: str | None = None) -> requests.Response:
        url = self._url(path)
        headers: dict[str, str] = {}
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        if referer:
            headers["Referer"] = self._url(referer)
        log.debug("GET  %s", url)
        r = self.session.get(
            url,
            headers=headers,
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        log.debug(
            "  -> %d (%d bytes, ct=%s)",
            r.status_code,
            len(r.content),
            r.headers.get("Content-Type", "?"),
        )
        r.raise_for_status()
        if "text/html" in r.headers.get("Content-Type", "") or "<html" in r.text[:200].lower():
            self._remember_csrf(r.text)
        return r

    def _post_form(
        self,
        path: str,
        data: Sequence[tuple[str, str]] | dict[str, str],
        *,
        referer: str | None = None,
        check: bool = True,
    ) -> requests.Response:
        url = self._url(path)
        headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Origin": self.addr.base,
            "X-Requested-With": "XMLHttpRequest",
        }
        if referer:
            headers["Referer"] = self._url(referer)
        names = [k for k, _ in data] if not isinstance(data, dict) else list(data)
        log.debug("POST %s form_keys=%s", url, names)
        r = self.session.post(
            url,
            data=data,
            headers=headers,
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        log.debug("  -> %d (%d bytes)", r.status_code, len(r.content))
        if check:
            r.raise_for_status()
        if r.text:
            self._remember_csrf(r.text)
        return r

    @staticmethod
    def _replace_csrf(
        data: Sequence[tuple[str, str]] | dict[str, str],
        csrf_token: str,
    ) -> Sequence[tuple[str, str]] | dict[str, str]:
        if isinstance(data, dict):
            updated = dict(data)
            updated["CSRFtoken"] = csrf_token
            return updated

        updated_items: list[tuple[str, str]] = []
        replaced = False
        for key, value in data:
            if key == "CSRFtoken":
                updated_items.append((key, csrf_token))
                replaced = True
            else:
                updated_items.append((key, value))
        if not replaced:
            updated_items.append(("CSRFtoken", csrf_token))
        return updated_items

    def _refresh_csrf(self) -> str:
        errors: list[str] = []
        for path, ajax in (("/", False), ("/modals/ethernet-modal.lp", True)):
            try:
                resp = self._get(path, ajax=ajax, referer="/" if ajax else None)
            except requests.RequestException as e:
                errors.append(f"{path}: {e}")
                continue
            if is_login_page(resp.text):
                raise SessionError("Sessione scaduta: rieffettua il login.")
            try:
                token = extract_csrf_token(resp.text)
            except ValueError:
                continue
            self._csrf_token = token
            return token
        detail = "; ".join(errors)
        suffix = f" ({detail})" if detail else ""
        raise SessionError(f"Impossibile aggiornare il CSRFtoken Technicolor{suffix}.")

    def _post_form_with_csrf_retry(
        self,
        path: str,
        data: Sequence[tuple[str, str]] | dict[str, str],
        *,
        referer: str | None = None,
    ) -> requests.Response:
        try:
            return self._post_form(path, data, referer=referer)
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            if status != 403:
                raise
            log.info("POST Technicolor 403 su %s; aggiorno CSRFtoken e ritento.", path)
            csrf = self._refresh_csrf()
            return self._post_form(path, self._replace_csrf(data, csrf), referer=referer)

    def authenticated_get(
        self,
        path: str,
        *,
        ajax: bool = False,
        referer: str | None = "/",
    ) -> requests.Response:
        try:
            resp = self._get(path, ajax=ajax, referer=referer)
        except requests.RequestException as e:
            raise SessionError(f"Lettura {path} fallita: {e}") from e
        if is_login_page(resp.text):
            raise SessionError("Sessione scaduta: rieffettua il login.")
        return resp

    def post_authenticated_form(
        self,
        path: str,
        data: Sequence[tuple[str, str]] | dict[str, str],
        *,
        referer: str | None = "/",
        include_csrf: bool = True,
    ) -> requests.Response:
        payload = data
        if include_csrf:
            csrf = self._csrf_token or self._refresh_csrf()
            payload = self._replace_csrf(data, csrf)
        try:
            resp = self._post_form_with_csrf_retry(path, payload, referer=referer)
        except requests.RequestException as e:
            raise SessionError(f"POST {path} fallita: {e}") from e
        if is_login_page(resp.text):
            raise SessionError("Sessione scaduta: rieffettua il login.")
        return resp

    def set_broadband_mode(
        self,
        mode: str,
        *,
        wan_ifname: str | None = None,
        wan_proto: str | None = None,
        iface_enabled: bool = True,
    ) -> requests.Response:
        self.authenticated_get("/gateway.lp", referer="/")
        csrf = self._csrf_token or self._refresh_csrf()
        payload = build_broadband_switch_payload(
            mode,
            csrf,
            wan_ifname=wan_ifname,
            wan_proto=wan_proto,
            iface_enabled=iface_enabled,
        )
        log.info(
            "Switch broadband Technicolor: sensetype=%s iface=%s proto=%s",
            payload["sensetype"],
            payload["wan_ifname"],
            payload["wan_proto"],
        )
        return self.post_authenticated_form(
            "/modals/broadband-modal.lp",
            payload,
            referer="/gateway.lp",
            include_csrf=False,
        )

    def set_dhcp_enabled(self, enabled: bool) -> None:
        cfg, _gateway, _csrf = self.get_dhcp_config()
        cfg.enable = enabled
        self.set_dhcp_config(cfg)

    def set_dhcp_config_direct(
        self,
        *,
        enabled: bool,
        gateway_ip: str,
        subnetmask: str,
        start_ip: str,
        end_ip: str,
        lease_time: int,
        dns_server: str | None = None,
        dhcpv6_state: str = "server",
    ) -> requests.Response:
        self.authenticated_get("/gateway.lp", referer="/")
        csrf = self._csrf_token or self._refresh_csrf()
        payload = build_direct_dhcp_payload(
            enabled=enabled,
            csrf_token=csrf,
            gateway_ip=gateway_ip,
            subnetmask=subnetmask,
            start_ip=start_ip,
            end_ip=end_ip,
            lease_time=lease_time,
            dns_server=dns_server,
            dhcpv6_state=dhcpv6_state,
        )
        log.info(
            "Config DHCP Technicolor direct: state=%s gateway=%s pool=%s-%s lease=%ss",
            payload["dhcpv4State"],
            payload["localdevIP"],
            payload["dhcpStartAddresslan"],
            payload["dhcpEndAddresslan"],
            lease_time,
        )
        return self.post_authenticated_form(
            "/modals/ethernet-modal.lp",
            payload,
            referer="/gateway.lp",
            include_csrf=False,
        )

    def schedule_reboot(self) -> dict[str, Any]:
        resp = self.authenticated_get("/gateway.lp?action=scheduleReboot", referer="/gateway.lp")
        try:
            value = resp.json()
        except ValueError as e:
            raise SessionError("Risposta reboot non JSON dal router Technicolor.") from e
        if not isinstance(value, dict):
            raise SessionError("Risposta reboot non valida dal router Technicolor.")
        return value

    def _get_login_page(self) -> tuple[requests.Response, str]:
        """Fetch the login page, preferring the root page used by TIM firmware."""
        errors: list[str] = []
        for path in ("/", "/login.lp"):
            try:
                return self._get(path), path
            except requests.HTTPError as e:
                status = e.response.status_code if e.response is not None else None
                errors.append(f"{path}: {e}")
                if status not in {403, 404, 405}:
                    raise
        raise LoginError("Impossibile contattare la pagina di login: " + "; ".join(errors))

    @staticmethod
    def _json(resp: requests.Response) -> dict[str, Any]:
        try:
            value = resp.json()
        except ValueError as e:
            raise LoginError("Risposta SRP non JSON dal router Technicolor.") from e
        if not isinstance(value, dict):
            raise LoginError("Risposta SRP non valida dal router Technicolor.")
        return value

    @staticmethod
    def _legacy_password_if_needed(login_html: str, username: str, password: str) -> str:
        salts_m = re.search(r"legacySalts\s*=\s*['\"]([^'\"]*)", login_html)
        users_m = re.search(r"userNames\s*=\s*['\"]([^'\"]*)", login_html)
        if not salts_m or not users_m:
            return password
        salts = [item for item in salts_m.group(1).split(",") if item]
        users = [item for item in users_m.group(1).split(",") if item]
        try:
            idx = users.index(username)
        except ValueError:
            return password
        if idx >= len(salts):
            return password
        password_hex = password.encode("utf-8").hex()
        return hashlib.sha1((salts[idx] + password_hex).encode("ascii")).hexdigest()

    def login(self, username: str, password: str) -> None:
        log.info("Login Technicolor su %s come %r", self.addr.base, username)
        try:
            login_page, login_referer = self._get_login_page()
        except requests.RequestException as e:
            raise LoginError(f"Impossibile contattare il router: {e}") from e

        if not is_login_page(login_page.text):
            self._remember_csrf(login_page.text)
            log.info("Sessione Technicolor gia' autenticata.")
            return

        csrf = self._csrf_token or extract_csrf_token(login_page.text)
        srp_password = self._legacy_password_if_needed(login_page.text, username, password)
        for attempt in range(2):
            handshake = _TechnicolorSrpHandshake(username, srp_password)
            first = self._post_form(
                "/authenticate",
                {"CSRFtoken": csrf, "I": username, "A": handshake.A_hex},
                referer=login_referer,
                check=False,
            )
            if first.status_code == 403 and attempt == 0:
                login_page, login_referer = self._get_login_page()
                csrf = self._csrf_token or extract_csrf_token(login_page.text)
                continue
            try:
                first.raise_for_status()
            except requests.RequestException as e:
                raise LoginError(f"Handshake SRP iniziale fallito: {e}") from e
            challenge = self._json(first)
            if "error" in challenge:
                raise CredentialsRejected("Credenziali rifiutate dal router.")
            try:
                proof = handshake.process_challenge(str(challenge["s"]), str(challenge["B"]))
            except KeyError as e:
                raise LoginError("Challenge SRP incompleto dal router Technicolor.") from e

            second = self._post_form(
                "/authenticate",
                {"CSRFtoken": csrf, "M": proof},
                referer=login_referer,
                check=False,
            )
            if second.status_code == 403 and attempt == 0:
                login_page, login_referer = self._get_login_page()
                csrf = self._csrf_token or extract_csrf_token(login_page.text)
                continue
            try:
                second.raise_for_status()
            except requests.RequestException as e:
                raise LoginError(f"Verifica SRP fallita: {e}") from e
            result = self._json(second)
            if "error" in result:
                raise CredentialsRejected("Credenziali rifiutate dal router.")
            if str(result.get("M", "")).upper() != handshake.expected_server_proof.upper():
                raise LoginError("Prova SRP del server non valida.")

            self._session_key_hex = handshake.session_key_hex
            home = self._get("/")
            if is_login_page(home.text):
                raise LoginError("Login fallito: il router mostra ancora la pagina di login.")
            log.info("Login Technicolor riuscito.")
            return

        raise LoginError("Login fallito: token CSRF scaduto durante il handshake SRP.")

    def _authenticated_html(self, path: str, *, ajax: bool = False) -> str:
        try:
            resp = self._get(path, ajax=ajax, referer="/")
        except requests.RequestException as e:
            raise SessionError(f"Lettura {path} fallita: {e}") from e
        if is_login_page(resp.text):
            raise SessionError("Sessione scaduta: rieffettua il login.")
        return resp.text

    def _dashboard_and_ethernet_modal(self) -> tuple[str, str]:
        dashboard = self._authenticated_html("/")
        modal = self._authenticated_html("/modals/ethernet-modal.lp", ajax=True)
        return dashboard, modal

    def logout(self) -> None:
        if self._csrf_token:
            try:
                self._post_form(
                    "/",
                    {"do_signout": "1", "CSRFtoken": self._csrf_token},
                    referer="/",
                    check=False,
                )
            except requests.RequestException:
                pass
        self.session.cookies.clear()
        self._csrf_token = None
        self._session_key_hex = ""

    def get_dhcp_config(self) -> tuple[DhcpConfig, LanGateway | None, str]:
        dashboard, modal = self._dashboard_and_ethernet_modal()
        cfg, gw = self._parse_dhcp_state(dashboard, modal)
        return cfg, gw, self._csrf_token or ""

    def _parse_dhcp_state(self, dashboard, modal):
        cfg = parse_dhcp_config(dashboard, modal)
        gw = parse_lan_gateway(dashboard) or parse_lan_gateway(modal)
        return cfg, gw

    def read_dhcp_state(self) -> tuple[DhcpConfig, LanGateway | None, list[StaticReservation]]:
        dashboard, modal = self._dashboard_and_ethernet_modal()
        cfg, gateway = self._parse_dhcp_state(dashboard, modal)
        return cfg, gateway, parse_static_reservations(modal, base_url=self.addr.base)

    def get_wifi_network(self, radio: str) -> dict | None:
        result = self._get_wifi_page(radio)
        return result[2] if result else None

    def get_device_identity(self) -> str:
        return parse_device_identity(self._authenticated_html("/modals/system-info-modal.lp", ajax=True))

    def _wifi_html(self, path: str) -> str:
        try:
            return self._authenticated_html(path, ajax=True)
        except SessionError as exc:
            cause = exc.__cause__
            if (
                isinstance(cause, requests.HTTPError)
                and cause.response is not None
                and cause.response.status_code == 404
            ):
                return ""
            raise

    def _get_wifi_page(self, radio: str, pages: dict | None = None) -> tuple | None:
        iface = self.wifi_interfaces.get(radio)
        if not iface:
            return None
        if pages is None:
            pages = {}
        if "/" not in pages:
            pages["/"] = self._authenticated_html("/")
        paths = wifi_modal_paths(pages["/"]) + [
            "/modals/wireless-ap-modal-newEM.lp",
            "/modals/wireless-modal.lp",
            "/modals/wifi-modal.lp",
        ]
        for path in dict.fromkeys(paths):
            if path not in pages:
                pages[path] = self._wifi_html(path)
            html = pages[path]
            if not html:
                continue
            network = parse_wifi_network(html, iface)
            # A form with unsuffixed controls on the default tab belongs to 2.4 GHz.
            credential = "cred0" if radio == "radio_2G" else "cred1"
            shared_ssid = any(c.name == "split_ssid" and c.value == "0" for c in extract_controls(html))
            if network and (radio == "radio_2G" or shared_ssid or re.search(rf'\b(?:ssid{credential}|(?:ssid|ssid_name|ssidName){iface})\b', html)):
                if path.endswith("wireless-ap-modal-newEM.lp"):
                    radio_path = f"/modals/wireless-radio-modal-newEM.lp?radio={radio}"
                    if radio_path not in pages:
                        pages[radio_path] = self._wifi_html(radio_path)
                    radio_controls = extract_controls(pages[radio_path])
                    channel = next((c.value for c in radio_controls if c.name == "requested_channel"), "")
                    if channel:
                        network["channel"] = channel
                    else:
                        log.warning("Wi-Fi channel unavailable on radio %s", radio)
                return path, html, dict(network, radio=radio)
            query = f"{path}?radio={radio}&iface={iface}"
            if query not in pages:
                pages[query] = self._wifi_html(query)
            network = parse_wifi_network(pages[query], iface)
            if network:
                return query, pages[query], dict(network, radio=radio)
        return None

    def get_internet_status(self) -> bool | None:
        return parse_internet_status(self._authenticated_html("/"))

    def get_wifi_networks(self) -> list[dict]:
        pages = {}
        return [result[2] for radio in self.wifi_interfaces if (result := self._get_wifi_page(radio, pages))]

    def set_wifi_network(self, radio: str, changes: dict) -> None:
        result = self._get_wifi_page(radio)
        if not result:
            raise ValueError("La radio Wi-Fi non è più disponibile sul firmware.")
        path, html, _ = result
        channel = changes.get("channel") if path.endswith("wireless-ap-modal-newEM.lp") else None
        access_point_changes = {key: value for key, value in changes.items() if key != "channel"} if channel is not None else changes
        radio_path = f"/modals/wireless-radio-modal-newEM.lp?radio={radio}"
        channel_payload = wifi_channel_payload(self._wifi_html(radio_path), channel) if channel is not None else None
        payload = wifi_save_payload(html, self.wifi_interfaces[radio], access_point_changes) if access_point_changes else None
        # Keep the radio/interface query used by the browser for the active tab.
        if payload:
            self.post_authenticated_form(path, payload, referer=path)
        if channel_payload:
            self.post_authenticated_form(radio_path, channel_payload, referer=radio_path)
        current = self.get_wifi_network(radio)
        if not current or any(current.get(key) != value for key, value in changes.items()):
            raise SessionError("Il firmware non ha confermato le impostazioni Wi-Fi richieste.")

    def set_dhcp_config(self, cfg: DhcpConfig) -> None:
        dashboard, modal = self._dashboard_and_ethernet_modal()
        current_gateway = parse_lan_gateway(dashboard) or parse_lan_gateway(modal)
        expected_gateway = _gateway_from_config(cfg)
        self._validate_dhcp_config_for_lan(cfg, expected_gateway or current_gateway)
        csrf = self._csrf_token or extract_csrf_token(modal)
        try:
            payload = build_dhcp_save_payload(modal, cfg, csrf)
        except ValueError as e:
            raise SessionError(str(e)) from e
        action = extract_form_action(modal) or "/modals/ethernet-modal.lp"
        try:
            resp = self._post_form_with_csrf_retry(action, payload, referer="/")
        except requests.RequestException as e:
            raise SessionError(f"Scrittura configurazione DHCP fallita: {e}") from e
        if is_login_page(resp.text):
            raise SessionError("Sessione scaduta: rieffettua il login.")
        if (
            expected_gateway is not None
            and current_gateway is not None
            and expected_gateway.ipaddr != current_gateway.ipaddr
        ):
            log.info(
                "IP LAN Technicolor cambiato da %s a %s; la verifica prosegue "
                "dopo la riconnessione del workflow.",
                current_gateway.ipaddr,
                expected_gateway.ipaddr,
            )
            return
        self._assert_dhcp_config_applied(cfg)

    def _assert_dhcp_config_applied(self, expected: DhcpConfig) -> None:
        current, current_gateway, _csrf = self.get_dhcp_config()
        expected_gateway = _gateway_from_config(expected)
        mismatches: list[str] = []
        if expected_gateway is not None and current_gateway is not None:
            if current_gateway.ipaddr != expected_gateway.ipaddr:
                mismatches.append(
                    f"gateway atteso {expected_gateway.ipaddr}, letto {current_gateway.ipaddr}"
                )
            if current_gateway.subnetmask != expected_gateway.subnetmask:
                mismatches.append(
                    "subnet mask attesa "
                    f"{expected_gateway.subnetmask}, letta {current_gateway.subnetmask}"
                )
        if current.enable != expected.enable:
            mismatches.append(
                f"stato DHCP atteso {expected.enable}, letto {current.enable}"
            )
        if expected.enable:
            if expected.start_ip and current.start_ip != expected.start_ip:
                mismatches.append(
                    f"inizio pool atteso {expected.start_ip}, letto {current.start_ip or 'vuoto'}"
                )
            if expected.end_ip and current.end_ip != expected.end_ip:
                mismatches.append(
                    f"fine pool attesa {expected.end_ip}, letta {current.end_ip or 'vuota'}"
                )
            if current.lease_time != expected.lease_time:
                mismatches.append(
                    f"lease time atteso {expected.lease_time}, letto {current.lease_time}"
                )
        if mismatches:
            raise SessionError(
                "Configurazione DHCP Technicolor non applicata: " + "; ".join(mismatches)
            )

    @staticmethod
    def _validate_dhcp_config_for_lan(cfg: DhcpConfig, gateway: LanGateway | None) -> None:
        if not cfg.enable or gateway is None or not cfg.start_ip or not cfg.end_ip:
            return
        try:
            start = ipaddress.IPv4Address(cfg.start_ip)
            end = ipaddress.IPv4Address(cfg.end_ip)
            router_ip = ipaddress.IPv4Address(gateway.ipaddr)
            lan_net = ipaddress.IPv4Network(
                f"{gateway.ipaddr}/{gateway.subnetmask}",
                strict=False,
            )
        except ValueError:
            return

        if start > end:
            raise SessionError(
                "Range DHCP non valido per Technicolor: "
                f"IP iniziale {cfg.start_ip} maggiore dell'IP finale {cfg.end_ip}."
            )
        if start <= router_ip <= end:
            raise SessionError(
                "Configurazione DHCP non applicata: il pool "
                f"{cfg.start_ip}-{cfg.end_ip} include l'IP LAN del Technicolor "
                f"({gateway.ipaddr}). Cambia l'IP LAN del router destinazione oppure "
                "modifica il profilo DHCP prima del download."
            )
        if start not in lan_net or end not in lan_net:
            raise SessionError(
                "Configurazione DHCP non applicata: il pool "
                f"{cfg.start_ip}-{cfg.end_ip} non appartiene alla subnet LAN "
                f"{gateway.ipaddr}/{gateway.subnetmask} del Technicolor."
            )

    def get_leases(self) -> list[DhcpLease]:
        errors: list[str] = []
        leases: list[DhcpLease] = []
        for path in ("/modals/device-modal.lp", "/modals/ipv6devices-modal.lp"):
            try:
                modal = self._authenticated_html(path, ajax=True)
            except SessionError as e:
                if "Sessione scaduta" in str(e):
                    raise
                errors.append(str(e))
                continue
            leases = parse_dhcp_leases(modal)
            if leases:
                break
        log.info("Lease/dispositivi Technicolor ricevuti: %d", len(leases))
        if not leases and errors:
            log.debug("Lettura lease Technicolor senza risultati: %s", "; ".join(errors))
        return leases

    def get_static_reservations(self) -> tuple[list[StaticReservation], str]:
        _dashboard, modal = self._dashboard_and_ethernet_modal()
        reservations = parse_static_reservations(modal, base_url=self.addr.base)
        log.info("Prenotazioni statiche Technicolor: %d", len(reservations))
        return reservations, self._csrf_token or ""

    def _reservation_table(self):
        _dashboard, modal = self._dashboard_and_ethernet_modal()
        table = find_reservation_table(modal, base_url=self.addr.base)
        if table is None:
            raise SessionError(
                "Tabella prenotazioni statiche non trovata nella modale Technicolor."
            )
        return modal, table

    def _post_table(self, action: str, payload: list[tuple[str, str]]) -> str:
        try:
            resp = self._post_form_with_csrf_retry(action, payload, referer="/")
        except requests.RequestException as e:
            raise SessionError(f"Operazione tabellare Technicolor fallita: {e}") from e
        if is_login_page(resp.text):
            raise SessionError("Sessione scaduta: rieffettua il login.")
        return resp.text

    def _has_static_reservation(
        self,
        reservations: Sequence[StaticReservation],
        ip: str,
        mac: str,
    ) -> bool:
        expected_mac = _mac_key(mac)
        return any(item.ip == ip and _mac_key(item.mac) == expected_mac for item in reservations)

    def _assert_static_reservation_present(self, ip: str, mac: str, operation: str) -> None:
        reservations, _csrf = self.get_static_reservations()
        if not self._has_static_reservation(reservations, ip, mac):
            raise SessionError(
                "Prenotazione statica Technicolor non applicata dopo "
                f"{operation}: {ip} ({mac}). Il router ha risposto senza errori, "
                "ma la voce non risulta presente dopo la rilettura."
            )

    def _assert_static_reservations_absent(
        self,
        deleted: Sequence[StaticReservation],
    ) -> None:
        reservations, _csrf = self.get_static_reservations()
        still_present = [
            item
            for item in deleted
            if self._has_static_reservation(reservations, item.ip, item.mac)
        ]
        if still_present:
            raise SessionError(
                "Eliminazione prenotazioni statiche Technicolor non applicata: "
                + ", ".join(f"{item.ip} ({item.mac})" for item in still_present)
            )

    def _post_new_reservation(self, table: TableInfo, ip: str, mac: str) -> str:
        csrf = self._csrf_token or ""
        action = table.form_action or "/modals/ethernet-modal.lp"
        modal = self._post_table(action, build_table_new_payload(table, csrf))
        refreshed = find_reservation_table(modal, base_url=self.addr.base) or table
        csrf = self._csrf_token or csrf
        payload = build_line_edit_payload(refreshed, "TABLE-ADD", ip, mac, csrf)
        return self._post_table(refreshed.form_action or action, payload)

    def add_static_reservation(self, ip: str, mac: str) -> None:
        _modal, table = self._reservation_table()
        self._post_new_reservation(table, ip, mac)
        self._assert_static_reservation_present(ip, mac, "l'aggiunta")

    def add_static_reservations(
        self, entries: Sequence[tuple[str, str]]
    ) -> Iterator[list[StaticReservation]]:
        """Add reservations on one session and yield each confirmed router table."""
        path = "/modals/ethernet-modal.lp"
        html = self._authenticated_html(path, ajax=True)
        table = find_reservation_table(html, base_url=self.addr.base)
        if table is None:
            raise SessionError("Tabella prenotazioni statiche non trovata nella modale Technicolor.")
        rules = parse_static_reservations(html, base_url=self.addr.base)
        for ip, mac in entries:
            key = _mac_key(mac)
            if any(r.ip == ip or _mac_key(r.mac) == key for r in rules):
                raise SessionError(f"Prenotazione in conflitto per {ip} ({mac}).")
            before = {(r.ip, _mac_key(r.mac), r.enable) for r in rules}
            write_error = None
            try:
                html = self._post_new_reservation(table, ip, mac)
            except (SessionError, requests.RequestException) as exc:
                html, write_error = "", exc

            for delay in (None, 0, 0.5, 1):
                if delay is not None:
                    if delay:
                        sleep(delay)
                    try:
                        html = self._authenticated_html(path, ajax=True)
                    except SessionError:
                        continue
                refreshed = find_reservation_table(html, base_url=self.addr.base)
                if refreshed is None or refreshed.table_id != table.table_id:
                    continue
                current = parse_static_reservations(html, base_url=self.addr.base)
                matches = [r for r in current if r.ip == ip or _mac_key(r.mac) == key]
                if (
                    len(matches) == 1 and matches[0].enable
                    and matches[0].ip == ip and _mac_key(matches[0].mac) == key
                    and before <= {(r.ip, _mac_key(r.mac), r.enable) for r in current}
                ):
                    table, rules = refreshed, current
                    yield rules
                    break
            else:
                raise SessionError(f"Verifica della prenotazione fallita per {ip} ({mac}).") from write_error

    def modify_static_reservation(self, domain: str, ip: str, mac: str) -> None:
        target = parse_table_domain(domain)
        _modal, table = self._reservation_table()
        csrf = self._csrf_token or ""
        action = table.form_action or "/modals/ethernet-modal.lp"
        modal = self._post_table(
            action,
            build_table_action_payload(table, "TABLE-EDIT", target.index, csrf),
        )
        refreshed = find_reservation_table(modal, base_url=self.addr.base) or table
        csrf = self._csrf_token or csrf
        payload = build_line_edit_payload(refreshed, "TABLE-MODIFY", ip, mac, csrf)
        self._post_table(refreshed.form_action or action, payload)
        self._assert_static_reservation_present(ip, mac, "la modifica")

    def delete_static_reservations(self, domains: list[str]) -> None:
        if not domains:
            return
        targets = sorted((parse_table_domain(domain) for domain in domains), key=lambda d: d.index)
        modal, table = self._reservation_table()
        by_index = {
            parse_table_domain(item.domain).index: item
            for item in parse_static_reservations(modal, base_url=self.addr.base)
        }
        deleted = [by_index[target.index] for target in targets if target.index in by_index]
        action = table.form_action or "/modals/ethernet-modal.lp"
        for target in reversed(targets):
            csrf = self._csrf_token or ""
            payload = build_table_action_payload(table, "TABLE-DELETE", target.index, csrf)
            self._post_table(action, payload)
        self._assert_static_reservations_absent(deleted)
