"""Command-line helpers for router operations backed by NetworkManager clients."""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass
from typing import Any

import requests
from urllib3.exceptions import InsecureRequestWarning

from .clients import LoginError, RouterAddress, SessionError
from .clients.technicolor_agmy2020 import (
    TechnicolorAgmy2020Client,
    build_broadband_switch_payload,
    build_direct_dhcp_payload,
)

PASSWORD_ENV = "NETWORK_MANAGER_PASSWORD"


def _setup_logging(debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
        force=True,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _print_json(value: Any) -> None:
    print(json.dumps(_jsonable(value), indent=2, sort_keys=True))


def _password(args: argparse.Namespace) -> str:
    if args.password:
        return args.password
    env_value = os.environ.get(args.password_env or PASSWORD_ENV)
    if env_value:
        return env_value
    return getpass.getpass("Password router: ")


def _make_technicolor_client(args: argparse.Namespace) -> TechnicolorAgmy2020Client:
    verify_tls = bool(args.verify_tls)
    if not verify_tls:
        requests.packages.urllib3.disable_warnings(InsecureRequestWarning)
    return TechnicolorAgmy2020Client(
        RouterAddress(host=args.host, scheme=args.scheme),
        timeout=args.timeout,
        verify_tls=verify_tls,
    )


def _login_client(args: argparse.Namespace) -> TechnicolorAgmy2020Client:
    client = _make_technicolor_client(args)
    client.login(args.username, _password(args))
    return client


def _parse_form_items(items: Sequence[str]) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for item in items:
        if "=" not in item:
            raise ValueError(f"Valore form non valido: {item!r}. Usa nome=valore.")
        key, value = item.split("=", 1)
        if not key:
            raise ValueError("Il nome del campo form non puo' essere vuoto.")
        parsed.append((key, value))
    return parsed


def _print_response(resp: requests.Response, output: str) -> None:
    if output == "headers":
        _print_json(
            {
                "status": resp.status_code,
                "content_type": resp.headers.get("Content-Type", ""),
                "headers": dict(resp.headers),
            }
        )
        return
    if output == "json":
        _print_json(resp.json())
        return
    print(resp.text)


def cmd_login(args: argparse.Namespace) -> int:
    client = _login_client(args)
    print(f"Login OK: {client.addr.base}")
    client.logout()
    return 0


def cmd_dhcp_config(args: argparse.Namespace) -> int:
    client = _login_client(args)
    cfg, gateway, _csrf = client.get_dhcp_config()
    _print_json({"dhcp": cfg, "gateway": gateway})
    return 0


def _ensure_confirmed(args: argparse.Namespace, operation: str) -> None:
    if not args.yes:
        raise SystemExit(f"Operazione mutante: ripeti con --yes per {operation}.")


def _dhcp_update_summary(client: TechnicolorAgmy2020Client, cfg) -> dict[str, Any]:
    current, gateway, _csrf = client.get_dhcp_config()
    return {"dhcp": current, "gateway": gateway, "requested": cfg}


def cmd_dhcp_enable(args: argparse.Namespace) -> int:
    client = _login_client(args)
    cfg, gateway, _csrf = client.get_dhcp_config()
    cfg.enable = True
    if args.dry_run:
        _print_json({"dhcp": cfg, "gateway": gateway, "dry_run": True})
        return 0
    _ensure_confirmed(args, "abilitare DHCP")
    client.set_dhcp_config(cfg)
    _print_json(_dhcp_update_summary(client, cfg))
    return 0


def cmd_dhcp_disable(args: argparse.Namespace) -> int:
    client = _login_client(args)
    cfg, gateway, _csrf = client.get_dhcp_config()
    cfg.enable = False
    if args.dry_run:
        _print_json({"dhcp": cfg, "gateway": gateway, "dry_run": True})
        return 0
    _ensure_confirmed(args, "disabilitare DHCP")
    client.set_dhcp_config(cfg)
    _print_json(_dhcp_update_summary(client, cfg))
    return 0


def cmd_dhcp_set(args: argparse.Namespace) -> int:
    client = _login_client(args)
    cfg, gateway, _csrf = client.get_dhcp_config()
    if args.enable is not None:
        cfg.enable = args.enable
    if args.start_ip is not None:
        cfg.start_ip = args.start_ip
    if args.end_ip is not None:
        cfg.end_ip = args.end_ip
    if args.lease_time is not None:
        cfg.lease_time = args.lease_time
    if args.domain_name is not None:
        cfg.domain_name = args.domain_name
    if args.dry_run:
        _print_json({"dhcp": cfg, "gateway": gateway, "dry_run": True})
        return 0
    _ensure_confirmed(args, "scrivere la configurazione DHCP")
    client.set_dhcp_config(cfg)
    _print_json(_dhcp_update_summary(client, cfg))
    return 0


def cmd_dhcp_direct(args: argparse.Namespace) -> int:
    enabled = args.state == "enable"
    payload = build_direct_dhcp_payload(
        enabled=enabled,
        csrf_token="<csrf>",
        gateway_ip=args.gateway_ip,
        subnetmask=args.netmask,
        start_ip=args.start_ip,
        end_ip=args.end_ip,
        lease_time=args.lease_time,
        dns_server=args.dns_server,
        dhcpv6_state=args.dhcpv6_state,
    )
    if args.dry_run:
        _print_json(payload)
        return 0

    _ensure_confirmed(args, "scrivere il payload DHCP diretto")
    client = _login_client(args)
    resp = client.set_dhcp_config_direct(
        enabled=enabled,
        gateway_ip=args.gateway_ip,
        subnetmask=args.netmask,
        start_ip=args.start_ip,
        end_ip=args.end_ip,
        lease_time=args.lease_time,
        dns_server=args.dns_server,
        dhcpv6_state=args.dhcpv6_state,
    )
    payload["CSRFtoken"] = "<redacted>"
    _print_json(
        {
            "status": resp.status_code,
            "posted": payload,
            "note": "POST diretto a /modals/ethernet-modal.lp; non legge la modale DHCP.",
        }
    )
    return 0


def cmd_leases(args: argparse.Namespace) -> int:
    client = _login_client(args)
    _print_json(client.get_leases())
    return 0


def cmd_reservations(args: argparse.Namespace) -> int:
    client = _login_client(args)
    reservations, _csrf = client.get_static_reservations()
    _print_json(reservations)
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    client = _login_client(args)
    resp = client.authenticated_get(args.path, ajax=args.ajax, referer=args.referer)
    _print_response(resp, args.output)
    return 0


def cmd_post(args: argparse.Namespace) -> int:
    client = _login_client(args)
    payload = _parse_form_items(args.data)
    resp = client.post_authenticated_form(
        args.path,
        payload,
        referer=args.referer,
        include_csrf=not args.no_csrf,
    )
    _print_response(resp, args.output)
    return 0


def cmd_broadband(args: argparse.Namespace) -> int:
    payload = build_broadband_switch_payload(
        args.mode,
        "<csrf>",
        wan_ifname=args.wan_ifname,
        wan_proto=args.wan_proto,
        iface_enabled=not args.disable_iface,
    )
    if args.dry_run:
        _print_json(payload)
        return 0
    _ensure_confirmed(args, "applicare lo switch broadband")

    client = _login_client(args)
    resp = client.set_broadband_mode(
        args.mode,
        wan_ifname=args.wan_ifname,
        wan_proto=args.wan_proto,
        iface_enabled=not args.disable_iface,
    )
    payload["CSRFtoken"] = "<redacted>"
    _print_json(
        {
            "status": resp.status_code,
            "posted": payload,
            "note": "Il router puo' riavviare la WAN o l'intero gateway dopo il salvataggio.",
        }
    )
    return 0


def cmd_reboot_schedule(args: argparse.Namespace) -> int:
    if args.dry_run:
        _print_json(
            {
                "method": "GET",
                "path": "/gateway.lp?action=scheduleReboot",
                "dry_run": True,
            }
        )
        return 0
    _ensure_confirmed(args, "schedulare il reboot del gateway")
    client = _login_client(args)
    _print_json(client.schedule_reboot())
    return 0


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default="192.168.1.4", help="IP o hostname del router.")
    parser.add_argument("--scheme", choices=("http", "https"), default="https", help="Schema web UI.")
    parser.add_argument("--username", default="admin", help="Utente router.")
    parser.add_argument("--password", help=f"Password router. In alternativa usa {PASSWORD_ENV}.")
    parser.add_argument("--password-env", default=PASSWORD_ENV, help="Variabile ambiente password.")
    parser.add_argument("--timeout", type=float, default=8.0, help="Timeout HTTP in secondi.")
    parser.add_argument(
        "--verify-tls",
        action="store_true",
        help="Verifica il certificato HTTPS del router. Disabilitato di default per firmware TIM.",
    )


def _add_direct_dhcp_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("state", choices=("enable", "disable"), help="Stato DHCP da impostare.")
    parser.add_argument("--gateway-ip", required=True, help="IP LAN del gateway/switch.")
    parser.add_argument("--netmask", default="255.255.255.0", help="Subnet mask LAN.")
    parser.add_argument("--start-ip", required=True, help="Primo IP del pool DHCP.")
    parser.add_argument("--end-ip", required=True, help="Ultimo IP del pool DHCP.")
    parser.add_argument("--lease-time", type=int, default=86400, help="Durata lease in secondi.")
    parser.add_argument("--dns-server", help="DNS LAN da inviare; default gateway-ip.")
    parser.add_argument("--dhcpv6-state", default="server", help="Valore dhcpv6State da preservare.")
    parser.add_argument("--dry-run", action="store_true", help="Mostra il payload senza login/post.")
    parser.add_argument("--yes", action="store_true", help="Conferma la modifica.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="network-manager-cli",
        description="CLI per le richieste router usate da NetworkManager.",
    )
    parser.add_argument("--debug", action="store_true", help="Log verboso su stderr.")
    _add_common_options(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="Verifica login SRP Technicolor.")
    login.set_defaults(func=cmd_login)

    dhcp = sub.add_parser("dhcp-config", help="Legge la configurazione DHCP.")
    dhcp.set_defaults(func=cmd_dhcp_config)

    dhcp_group = sub.add_parser("dhcp", help="Legge o modifica il DHCP.")
    dhcp_sub = dhcp_group.add_subparsers(dest="dhcp_command", required=True)

    dhcp_show = dhcp_sub.add_parser("show", help="Alias di dhcp-config.")
    dhcp_show.set_defaults(func=cmd_dhcp_config)

    dhcp_enable = dhcp_sub.add_parser("enable", help="Abilita il server DHCP.")
    dhcp_enable.add_argument("--dry-run", action="store_true", help="Mostra la config senza scrivere.")
    dhcp_enable.add_argument("--yes", action="store_true", help="Conferma la modifica.")
    dhcp_enable.set_defaults(func=cmd_dhcp_enable)

    dhcp_disable = dhcp_sub.add_parser("disable", help="Disabilita il server DHCP.")
    dhcp_disable.add_argument("--dry-run", action="store_true", help="Mostra la config senza scrivere.")
    dhcp_disable.add_argument("--yes", action="store_true", help="Conferma la modifica.")
    dhcp_disable.set_defaults(func=cmd_dhcp_disable)

    dhcp_set = dhcp_sub.add_parser("set", help="Modifica campi DHCP selezionati.")
    dhcp_set_state = dhcp_set.add_mutually_exclusive_group()
    dhcp_set_state.add_argument("--enable", action="store_true", default=None, help="Abilita DHCP.")
    dhcp_set_state.add_argument("--disable", dest="enable", action="store_false", help="Disabilita DHCP.")
    dhcp_set.add_argument("--start-ip", help="Primo IP del pool DHCP.")
    dhcp_set.add_argument("--end-ip", help="Ultimo IP del pool DHCP.")
    dhcp_set.add_argument("--lease-time", type=int, help="Durata lease in secondi.")
    dhcp_set.add_argument("--domain-name", help="Dominio DHCP, se esposto dal firmware.")
    dhcp_set.add_argument("--dry-run", action="store_true", help="Mostra la config senza scrivere.")
    dhcp_set.add_argument("--yes", action="store_true", help="Conferma la modifica.")
    dhcp_set.set_defaults(func=cmd_dhcp_set)

    dhcp_direct = dhcp_sub.add_parser(
        "direct",
        help="POST DHCP dichiarativo senza leggere la modale ethernet.",
    )
    _add_direct_dhcp_options(dhcp_direct)
    dhcp_direct.set_defaults(func=cmd_dhcp_direct)

    direct_dhcp = sub.add_parser(
        "dhcp-direct",
        help="Alias top-level di 'dhcp direct'.",
    )
    _add_direct_dhcp_options(direct_dhcp)
    direct_dhcp.set_defaults(func=cmd_dhcp_direct)

    leases = sub.add_parser("leases", help="Legge i lease/dispositivi attivi.")
    leases.set_defaults(func=cmd_leases)

    reservations = sub.add_parser("reservations", help="Legge le prenotazioni statiche.")
    reservations.set_defaults(func=cmd_reservations)

    get = sub.add_parser("get", help="GET autenticato verso un path della web UI.")
    get.add_argument("path", help="Path, per esempio /gateway.lp.")
    get.add_argument("--ajax", action="store_true", help="Invia X-Requested-With.")
    get.add_argument("--referer", default="/", help="Referer relativo o assoluto.")
    get.add_argument("--output", choices=("text", "json", "headers"), default="text")
    get.set_defaults(func=cmd_get)

    post = sub.add_parser("post", help="POST form autenticato verso un path della web UI.")
    post.add_argument("path", help="Path, per esempio /modals/broadband-modal.lp.")
    post.add_argument("-d", "--data", action="append", default=[], help="Campo form nome=valore.")
    post.add_argument("--no-csrf", action="store_true", help="Non aggiungere CSRFtoken.")
    post.add_argument("--referer", default="/", help="Referer relativo o assoluto.")
    post.add_argument("--output", choices=("text", "json", "headers"), default="text")
    post.set_defaults(func=cmd_post)

    broadband = sub.add_parser("broadband", help="Switch diretto VDSL/Ethernet.")
    broadband.add_argument("mode", choices=("ethernet", "eth", "vdsl", "vdsl2", "dsl"))
    broadband.add_argument("--wan-ifname", help="Override interfaccia WAN, default eth4/ptm0.")
    broadband.add_argument("--wan-proto", help="Override protocollo WAN, default dhcp/pppoe.")
    broadband.add_argument("--disable-iface", action="store_true", help="Invia iface_enabled=0.")
    broadband.add_argument("--dry-run", action="store_true", help="Mostra il payload senza login/post.")
    broadband.add_argument("--yes", action="store_true", help="Conferma il salvataggio sul router.")
    broadband.set_defaults(func=cmd_broadband)

    reboot = sub.add_parser("reboot", help="Operazioni di reboot gateway.")
    reboot_sub = reboot.add_subparsers(dest="reboot_command", required=True)
    reboot_schedule = reboot_sub.add_parser(
        "schedule",
        help="Schedula il reboot secondo l'endpoint della web UI.",
    )
    reboot_schedule.add_argument("--dry-run", action="store_true", help="Mostra la chiamata senza eseguirla.")
    reboot_schedule.add_argument("--yes", action="store_true", help="Conferma il reboot.")
    reboot_schedule.set_defaults(func=cmd_reboot_schedule)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.debug)
    try:
        return int(args.func(args) or 0)
    except (LoginError, SessionError, requests.RequestException, ValueError) as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
