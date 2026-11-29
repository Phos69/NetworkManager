"""HTTP client for the Huawei DN8245X6-8X ONT web UI."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import time
from pathlib import Path

import requests

from ..models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from ..parser import (
    extract_token,
    parse_dhcp_config,
    parse_dhcp_leases,
    parse_lan_gateway,
    parse_static_reservations,
)
from . import LoginError, RouterAddress, RouterClientBase, SessionError

STATIC_DHCP_DOMAIN = (
    "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement.DHCPStaticAddress"
)

log = logging.getLogger("network_manager.clients.huawei_dn8245x6")


def _debug_dump_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    p = Path(base) / "Network_Manager" / "debug"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _dump_response(name: str, resp: requests.Response) -> Path:
    """Save a response body to disk for inspection. Returns the path."""
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = _debug_dump_dir() / f"{ts}_{name}.html"
    try:
        path.write_text(resp.text, encoding="utf-8", errors="replace")
    except OSError as e:
        log.warning("dump fallito: %s", e)
    return path


class HuaweiDn8245x6Client(RouterClientBase):
    """Stateful client. Holds a `requests.Session` with the auth cookie."""

    DEFAULT_TIMEOUT = 8.0
    display_name = "Huawei DN8245X6"
    supports_l2_relay = True
    diagnostic_dumps = True

    def __init__(self, address: RouterAddress | None = None, timeout: float | None = None):
        super().__init__(address=address, timeout=timeout)
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "DHCP-Manager/0.1 (+https://localhost)",
                "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            }
        )

    def _url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return self.addr.base + path

    def _get(self, path: str, *, referer: str | None = None, **kw) -> requests.Response:
        url = self._url(path)
        log.debug("GET  %s", url)
        headers = kw.pop("headers", None) or {}
        if referer:
            headers.setdefault("Referer", self._url(referer))
        r = self.session.get(url, timeout=self.timeout, headers=headers, **kw)
        log.debug("  -> %d (%d bytes, ct=%s)", r.status_code, len(r.content),
                  r.headers.get("Content-Type", "?"))
        r.raise_for_status()
        return r

    def _warmup_session(self) -> bool:
        """Refresh menu/session state by visiting the DHCP main page."""
        try:
            r = self._get("/html/bbsp/dhcpservercfg/dhcp2.asp")
        except requests.RequestException as e:
            log.debug("Warm-up dhcp2.asp fallito: %s", e)
            return False
        return "MainDhcpRange" in r.text

    def _touch_index(self) -> None:
        """Hit the router home page as a cheap fallback session warm-up."""
        try:
            self.session.get(
                self._url("/"),
                headers={"Accept": "text/html"},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            log.debug("Touch / fallito: %s", e)

    def _post(self, path: str, data: dict, referer: str | None = None) -> requests.Response:
        url = self._url(path)
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if referer:
            headers["Referer"] = self._url(referer)
        redacted = {
            k: ("***" if k.lower() in ("password", "passwd")
                else (v[:8] + "..." if isinstance(v, str) and len(v) > 16 else v))
            for k, v in data.items()
        }
        log.debug("POST %s data=%s", url, redacted)
        r = self.session.post(url, data=data, headers=headers, timeout=self.timeout)
        log.debug("  -> %d (%d bytes)", r.status_code, len(r.content))
        r.raise_for_status()
        return r

    @staticmethod
    def _sha256_password(password: str, salt: str, iterations: int) -> str:
        """Replicate the JS pwdBase64 algorithm (loginWithSha256 path)."""
        pbkdf2_bytes = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"),
            iterations, dklen=32,
        )
        pbkdf2_hex = pbkdf2_bytes.hex()
        sha_hex = hashlib.sha256(pbkdf2_hex.encode("ascii")).hexdigest()
        return base64.b64encode(sha_hex.encode("utf-8")).decode("ascii")

    def login(self, username: str, password: str, language: str = "italian") -> None:
        """Authenticate against the router.

        Strategy: try the simpler base64(password) flow first (matches the
        actual capture from this user's router). If GetRandCount.asp returns
        a token in its body, we use it; otherwise we still send the request
        without one.
        """
        log.info("Login su %s come %r", self.addr.base, username)

        common_ajax_headers = {
            "Referer": self._url("/"),
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "*/*",
            "Origin": self.addr.base,
        }

        try:
            self.session.get(
                self._url("/"),
                headers={"Accept": "text/html"},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise LoginError(f"Impossibile contattare il router: {e}") from e

        token: str | None = None
        try:
            r = self.session.post(
                self._url("/asp/GetRandCount.asp"),
                data={},
                headers=common_ajax_headers,
                timeout=self.timeout,
            )
            r.raise_for_status()
            body = r.text.lstrip("﻿").strip()
            log.debug("GetRandCount response (%d bytes): %r", len(body), body[:200])
            if re.fullmatch(r"[0-9a-fA-F]{32,}", body):
                token = body
                log.info("Token ottenuto da GetRandCount: %s...", token[:8])
            else:
                log.warning("Risposta GetRandCount non riconosciuta come token: %r", body[:120])
        except requests.RequestException as e:
            log.warning("GetRandCount fallita: %s", e)

        pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
        payload: dict[str, str] = {
            "UserName": username,
            "PassWord": pw_b64,
            "Language": language,
        }
        if token:
            payload["x.X_HW_Token"] = token

        cookie_jar_str = f"body:Language:{language}:id=-1"
        self.session.cookies.set("Cookie", cookie_jar_str, path="/")
        try:
            resp = self._post("/login.cgi", data=payload, referer="/")
        except requests.RequestException as e:
            raise LoginError(f"Errore di rete durante il login: {e}") from e

        log.debug("login.cgi response preview: %r",
                  resp.text[:300].replace("\n", " ").replace("\r", ""))
        body = resp.text.lower()
        if "errloginpwd" in body or "user name or password" in body or "errlogin" in body:
            if not self.diagnostic_dumps:
                raise LoginError("Credenziali rifiutate dal router.")
            dump = _dump_response("logincgi_err", resp)
            log.warning("Body login.cgi indica errore credenziali. Dump: %s", dump)
            raise LoginError("Credenziali rifiutate dal router.")
        if not self._is_authenticated():
            if not self.diagnostic_dumps:
                raise LoginError("La pagina DHCP non è accessibile dopo il login.")
            dump = _dump_response("postlogin", resp)
            log.warning("Verifica post-login fallita. Dump: %s", dump)
            raise LoginError(
                "Login fallito: la pagina DHCP non risulta accessibile dopo il login. "
                "Verifica utente/password. "
                f"Dump della risposta in {dump}"
            )
        log.info("Login riuscito.")

    def _is_authenticated(self) -> bool:
        try:
            r = self._get("/html/bbsp/dhcpservercfg/dhcp2.asp")
        except requests.RequestException:
            return False
        if "MainDhcpRange" not in r.text:
            return False
        try:
            extract_token(r.text)
        except ValueError:
            return False
        return True

    def logout(self) -> None:
        try:
            self._get("/logout.cgi")
        except requests.RequestException:
            pass
        self.session.cookies.clear()

    def get_dhcp_config(self) -> tuple[DhcpConfig, LanGateway | None, str]:
        """Return (config, gateway-info, token-from-page).

        The token is needed for any subsequent POST on the same form.
        """
        path = "/html/bbsp/dhcpservercfg/dhcp2.asp"
        try:
            r = self._get(path)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 403:
                log.info("dhcp2.asp 403; touch / + retry.")
                self._touch_index()
                try:
                    r = self._get(path)
                except requests.HTTPError as e2:
                    if e2.response is not None and e2.response.status_code == 403:
                        raise SessionError(
                            "Sessione scaduta o non autorizzata: rieffettua il login."
                        ) from e2
                    raise
            else:
                raise
        if "MainDhcpRange" not in r.text:
            raise SessionError("Sessione scaduta: rieffettua il login.")
        cfg = parse_dhcp_config(r.text)
        gw = parse_lan_gateway(r.text)
        token = extract_token(r.text)
        return cfg, gw, token

    def set_dhcp_config(self, cfg: DhcpConfig) -> None:
        """Push a DhcpConfig to the router. Re-reads the page to get a fresh token."""
        _, _, token = self.get_dhcp_config()
        path = (
            "/html/bbsp/dhcpservercfg/set.cgi"
            "?&z=InternetGatewayDevice.LANDevice.1.LANHostConfigManagement"
            "&RequestFile=html/bbsp/dhcpservercfg/dhcp2.asp"
        )
        payload = {
            "z.DHCPServerEnable": "1" if cfg.enable else "0",
            "z.X_HW_DHCPL2RelayEnable": "1" if cfg.l2_relay_enable else "0",
            "z.MinAddress": cfg.start_ip,
            "z.MaxAddress": cfg.end_ip,
            "z.DHCPLeaseTime": str(cfg.lease_time),
            "z.DomainName": cfg.domain_name,
            "x.X_HW_Token": token,
        }
        self._post(path, data=payload, referer="/html/bbsp/dhcpservercfg/dhcp2.asp")

    def get_leases(self) -> list[DhcpLease]:
        """Return active DHCP leases from the router."""
        try:
            r = self._post_leases_request()
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 403:
                log.info("Lease request 403; warm-up + retry.")
                if self._warmup_session():
                    try:
                        r = self._post_leases_request()
                    except requests.RequestException as e2:
                        raise SessionError(f"Lettura lease fallita: {e2}") from e2
                else:
                    raise SessionError(f"Lettura lease fallita: {e}") from e
            else:
                raise SessionError(f"Lettura lease fallita: {e}") from e
        except requests.RequestException as e:
            raise SessionError(f"Lettura lease fallita: {e}") from e
        leases = parse_dhcp_leases(r.text)
        log.info("Lease ricevuti: %d", len(leases))
        if not leases and r.text.strip():
            log.debug("Lease response (%d bytes), preview: %r", len(r.text),
                      r.text[:300].replace("\n", " "))
        return leases

    def _post_leases_request(self) -> requests.Response:
        url = self._url("/html/bbsp/common/GetLanUserDhcpInfo.asp")
        r = self.session.post(
            url,
            data={},
            headers={
                "Referer": self._url("/html/bbsp/dhcpservercfg/dhcp2.asp"),
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r

    def get_static_reservations(self) -> tuple[list[StaticReservation], str]:
        """Return static DHCP reservations and the page's token.

        The token is needed by subsequent add/modify/delete operations.
        """
        path = "/html/bbsp/dhcpstatic/dhcpstatic.asp"
        referer = "/html/bbsp/dhcpservercfg/dhcp2.asp"
        try:
            r = self._get(path, referer=referer)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 403:
                log.info("dhcpstatic 403; warm-up + retry.")
                if self._warmup_session():
                    try:
                        r = self._get(path, referer=referer)
                    except requests.RequestException as e2:
                        raise SessionError(f"Lettura riservazioni fallita: {e2}") from e2
                else:
                    raise SessionError(f"Lettura riservazioni fallita: {e}") from e
            else:
                raise SessionError(f"Lettura riservazioni fallita: {e}") from e
        except requests.RequestException as e:
            raise SessionError(f"Lettura riservazioni fallita: {e}") from e
        if "stDhcp" not in r.text and "DHCPStaticAddress" not in r.text:
            raise SessionError("Sessione scaduta: rieffettua il login.")
        token = extract_token(r.text)
        reservations = parse_static_reservations(r.text)
        log.info("Riservazioni statiche: %d", len(reservations))
        return reservations, token

    def add_static_reservation(self, ip: str, mac: str) -> None:
        _, token = self.get_static_reservations()
        path = (
            f"/html/bbsp/dhcpstatic/add.cgi"
            f"?x={STATIC_DHCP_DOMAIN}"
            f"&RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp"
        )
        payload = {
            "x.Yiaddr": ip,
            "x.Chaddr": mac,
            "x.Enable": "1",
            "x.X_HW_Token": token,
        }
        log.info("add_static_reservation: ip=%s mac=%s", ip, mac)
        self._post(path, data=payload, referer="/html/bbsp/dhcpstatic/dhcpstatic.asp")

    def modify_static_reservation(self, domain: str, ip: str, mac: str) -> None:
        _, token = self.get_static_reservations()
        path = (
            f"/html/bbsp/dhcpstatic/set.cgi"
            f"?x={domain}"
            f"&RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp"
        )
        payload = {
            "x.Yiaddr": ip,
            "x.Chaddr": mac,
            "x.X_HW_Token": token,
        }
        log.info("modify_static_reservation: %s -> ip=%s mac=%s", domain, ip, mac)
        self._post(path, data=payload, referer="/html/bbsp/dhcpstatic/dhcpstatic.asp")

    def delete_static_reservations(self, domains: list[str]) -> None:
        """Delete one or more static reservations.

        The router's HTML form sends each reservation's `domain` as a
        parameter NAME (with empty value) — that is how it indicates which
        rows are being deleted.
        """
        if not domains:
            return
        _, token = self.get_static_reservations()
        path = (
            f"/html/bbsp/dhcpstatic/del.cgi"
            f"?x={STATIC_DHCP_DOMAIN}"
            f"&RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp"
        )
        payload: dict[str, str] = {d: "" for d in domains}
        payload["x.X_HW_Token"] = token
        log.info("delete_static_reservations: %s", domains)
        self._post(path, data=payload, referer="/html/bbsp/dhcpstatic/dhcpstatic.asp")
