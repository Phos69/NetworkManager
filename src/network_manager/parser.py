"""Parsers for the DN8245X6 web UI HTML responses."""
from __future__ import annotations

import re

from .models import DhcpConfig, DhcpLease, LanGateway, StaticReservation


_HEX_ESCAPE = re.compile(r"\\x([0-9a-fA-F]{2})")


def _unescape(s: str) -> str:
    """Decode Huawei's \\xNN hex escapes used in JS strings."""
    return _HEX_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), s)


def _split_js_args(args_str: str) -> list[str]:
    """Split a JS function-call argument list into individual string literals.

    Handles double-quoted strings with comma separators. Unquoted nulls/numbers
    are returned as-is (without quotes).
    """
    out: list[str] = []
    i = 0
    n = len(args_str)
    while i < n:
        while i < n and args_str[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        if args_str[i] == '"':
            j = i + 1
            buf = []
            while j < n:
                if args_str[j] == "\\" and j + 1 < n:
                    buf.append(args_str[j:j + 2])
                    j += 2
                elif args_str[j] == '"':
                    break
                else:
                    buf.append(args_str[j])
                    j += 1
            out.append(_unescape("".join(buf)))
            i = j + 1
        else:
            j = i
            while j < n and args_str[j] not in ",":
                j += 1
            out.append(args_str[i:j].strip())
            i = j
    return out


def extract_token(html: str) -> str:
    """Extract onttoken (a.k.a. X_HW_Token) from a rendered HTML page."""
    patterns = [
        r'name=["\']onttoken["\'][^>]*?value=["\']([^"\']+)["\']',
        r'value=["\']([^"\']+)["\'][^>]*?name=["\']onttoken["\']',
        r'id=["\']onttoken["\'][^>]*?value=["\']([^"\']+)["\']',
        r'value=["\']([^"\']+)["\'][^>]*?id=["\']onttoken["\']',
        r'onttoken["\']\s*[:=]\s*["\']([0-9a-fA-F]{32,})["\']',
        r'X_HW_Token["\']\s*[:=]\s*["\']([0-9a-fA-F]{32,})["\']',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            return m.group(1)
    raise ValueError("onttoken non trovato in HTML")


def parse_dhcp_config(html: str) -> DhcpConfig:
    """Parse the DHCP server settings out of dhcp2.asp.

    The page embeds a JS constructor call:
      MainDhcpRange = new Array(new dhcpmainst(...), null);
    with fields in this fixed order:
      domain, enable, startip, endip, leasetime, l2relayenable,
      HGWstartip, HGWendip, STBstartip, STBendip,
      Camerastartip, Cameraendip, Computerstartip, Computerendip,
      Phonestartip, Phoneendip,
      MainDNS, X_HW_Option125Enable, DNSServers, OptionEnable, DomainName
    """
    m = re.search(r"MainDhcpRange\s*=\s*new\s+Array\s*\(\s*new\s+dhcpmainst\s*\(([^)]*)\)", html)
    if not m:
        raise ValueError("MainDhcpRange/dhcpmainst non trovato nella pagina")
    args = _split_js_args(m.group(1))
    if len(args) < 21:
        raise ValueError(f"dhcpmainst: attesi 21 argomenti, trovati {len(args)}")

    main_dns = args[16]
    dns_servers = args[18]
    dns_source = main_dns if main_dns else dns_servers
    pri, sec = "", ""
    if dns_source:
        parts = [p.strip() for p in dns_source.split(",")]
        pri = parts[0] if len(parts) > 0 else ""
        sec = parts[1] if len(parts) > 1 else ""

    cfg = DhcpConfig(
        domain=args[0],
        enable=args[1] == "1",
        start_ip=args[2],
        end_ip=args[3],
        lease_time=int(args[4]) if args[4].isdigit() else 0,
        l2_relay_enable=args[5] == "1",
        primary_dns=pri,
        secondary_dns=sec,
        option125_enable=args[17] == "1",
        option_enable=args[19] == "1",
        domain_name=args[20],
        raw={"dhcpmainst_args": args},
    )
    return cfg


def parse_lan_gateway(html: str) -> LanGateway | None:
    """Parse the LAN gateway IP/mask from dhcp2.asp."""
    m = re.search(r"LanIpInfos\s*=\s*new\s+Array\s*\(\s*new\s+stipaddr\s*\(([^)]*)\)", html)
    if not m:
        return None
    args = _split_js_args(m.group(1))
    if len(args) < 4:
        return None
    return LanGateway(ipaddr=args[2], subnetmask=args[3])


def parse_dhcp_leases(html_or_js: str) -> list[DhcpLease]:
    """Parse active DHCP leases from GetLanUserDhcpInfo.asp.

    The TIM firmware returns:
      new DHCPInfo(domain, name, ip, mac, remaintime, devtype,
                   interfacetype, AddressSource, ConnectedTime)
    """
    leases: list[DhcpLease] = []
    pattern = re.compile(r"new\s+DHCPInfo\s*\(([^)]*)\)", re.IGNORECASE)
    for m in pattern.finditer(html_or_js):
        args = _split_js_args(m.group(1))
        if len(args) < 4:
            continue
        _domain = args[0]
        name = args[1]
        ip = args[2]
        mac = args[3]
        remaining = args[4] if len(args) > 4 else ""
        devtype = args[5] if len(args) > 5 else ""
        interface = args[6] if len(args) > 6 else ""
        source = args[7] if len(args) > 7 else ""
        if not mac:
            continue
        leases.append(
            DhcpLease(
                hostname=name,
                ip=ip,
                mac=mac,
                lease_remaining=remaining,
                address_source=source,
                interface_type=interface,
                devtype=devtype,
            )
        )
    return leases


def parse_static_reservations(html: str) -> list[StaticReservation]:
    """Parse the static DHCP reservation list from dhcpstatic.asp.

    Format: `new stDhcp(domain, Enable, ipAddress, macAddress)`.
    """
    out: list[StaticReservation] = []
    for m in re.finditer(r"new\s+stDhcp\s*\(([^)]+)\)", html):
        args = _split_js_args(m.group(1))
        if len(args) < 4:
            continue
        domain, enable, ip, mac = args[0], args[1], args[2], args[3]
        if not domain or not mac:
            continue
        out.append(
            StaticReservation(
                domain=domain,
                ip=ip,
                mac=mac,
                enable=enable == "1",
            )
        )
    return out
