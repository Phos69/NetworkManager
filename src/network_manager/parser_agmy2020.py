"""Parsers/helpers for Technicolor AGMY2020 web UI pages."""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from .models import DhcpConfig, DhcpLease, LanGateway, StaticReservation

_ATTR_RE = re.compile(
    r"""([:\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""",
    re.IGNORECASE,
)
_INPUT_RE = re.compile(r"<input\b(?P<attrs>[^>]*)>", re.IGNORECASE | re.DOTALL)
_SELECT_RE = re.compile(
    r"<select\b(?P<attrs>[^>]*)>(?P<body>.*?)</select>",
    re.IGNORECASE | re.DOTALL,
)
_TEXTAREA_RE = re.compile(
    r"<textarea\b(?P<attrs>[^>]*)>(?P<body>.*?)</textarea>",
    re.IGNORECASE | re.DOTALL,
)
_TABLE_RE = re.compile(
    r"<table\b(?P<attrs>[^>]*)>(?P<body>.*?)</table>",
    re.IGNORECASE | re.DOTALL,
)
_TR_RE = re.compile(r"<tr\b(?P<attrs>[^>]*)>(?P<body>.*?)</tr>", re.IGNORECASE | re.DOTALL)
_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(?P<body>.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_FORM_RE = re.compile(r"<form\b(?P<attrs>[^>]*)>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL
)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAC_RE = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_MAC_CLEAN_RE = re.compile(r"[^0-9A-Fa-f]")
_DEVICE_DATA_RE = re.compile(
    r"var\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*_data)\s*=\s*(?P<data>\[.*?\]);",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class FormControl:
    name: str
    value: str
    tag: str
    attrs: dict[str, str]

    @property
    def key(self) -> str:
        return " ".join(
            part.lower()
            for part in (self.name, self.attrs.get("id", ""), self.attrs.get("data-for", ""))
            if part
        )


@dataclass(frozen=True)
class TableRow:
    index: int
    html: str
    attrs: dict[str, str]
    cells: list[str]

    @property
    def text(self) -> str:
        return " ".join(c for c in self.cells if c).strip()

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").lower().split())


@dataclass(frozen=True)
class TableInfo:
    table_id: str
    stateid: str
    html: str
    body: str
    attrs: dict[str, str]
    rows: list[TableRow]
    form_action: str
    listid: str = ""


@dataclass(frozen=True)
class ReservationDomain:
    table_id: str
    stateid: str
    index: int


def _parse_attrs(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, v1, v2, v3 in _ATTR_RE.findall(raw):
        out[name.lower()] = unescape(v1 or v2 or v3 or "")
    for name in re.findall(r"(?<!\S)(checked|disabled|readonly|selected)(?!\S)", _ATTR_RE.sub("", raw), re.IGNORECASE):
        out.setdefault(name.lower(), "")
    return out


def _strip_tags(html: str) -> str:
    html = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", html)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_internet_status(html: str) -> bool | None:
    """Read the connection status shown on the Technicolor dashboard."""
    pattern = r"<span\b(?=[^>]*\bsimple-desc\b)([^>]*)>(.*?)</span\s*>"
    for attrs, content in re.findall(pattern, html, re.I | re.S):
        if "simple-desc" not in _parse_attrs(attrs).get("class", "").split():
            continue
        state = re.fullmatch(r"(?:PPP|IPoE|Internet) (connesso|disconnesso|connected|disconnected)",
                             _strip_tags(content), re.I)
        if state:
            return state[1].lower() in {"connesso", "connected"}
    return None


def _bool_from_value(value: str) -> bool | None:
    v = value.strip().lower()
    if v in {"1", "true", "yes", "on", "enabled", "abilitato", "attivo", "server"}:
        return True
    if v in {"0", "false", "no", "off", "disabled", "disabilitato", "inattivo"}:
        return False
    return None


def _is_ipv4(value: str) -> bool:
    parts = value.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def _normalize_mac(value: str) -> str:
    return value.replace("-", ":").upper()


_WIFI_MODAL = re.compile(r"""(?<![\w/-])/?modals/(?:wireless|wifi)(?:-[\w-]+)?\.lp\b""", re.IGNORECASE)
_WIFI_FIELDS = {
    "enabled": ("admin_state", "ap_enabled"),
    "ssid": ("ssid", "ssid_name", "ssidName"),
    "channel": ("requested_channel", "channel"),
    "password": ("wpa_psk", "wep_key"),
}


def wifi_modal_paths(html: str) -> list[str]:
    return list(dict.fromkeys(
        "/" + path.lstrip("/") for path in _WIFI_MODAL.findall(html)
        if not any(word in path for word in ("analy", "control", "schedule", "status"))
    ))


def wifi_form(html: str, iface: str) -> tuple[str, dict[str, FormControl]] | None:
    names = {n for values in _WIFI_FIELDS.values() for n in values} | {"security"}
    # The combined form names the controls with the interface as suffix.
    forms = re.finditer(r"<form\b[^>]*>.*?</form>", html, re.IGNORECASE | re.DOTALL)
    for match in forms:
        markup = match[0]
        controls = {c.name: c for c in extract_controls(markup, named_only=True)}
        credential = {"wl0": "cred0", "wl1": "cred1"}.get(iface)
        if (
            iface == "wl1" and "ssidcred1" not in controls
            and controls.get("split_ssid") and controls["split_ssid"].value == "0"
        ):
            credential = "cred0"
        if credential and "ssid" + credential in controls:
            access_point = "ap0" if credential == "cred0" else "ap1"
            aliases = {
                "ssid": "ssid" + credential,
                "wpa_psk": "password" + credential,
                "security": "security" + credential,
                "ap_enabled": "ap_enabled" + access_point,
            }
            return markup, {name: controls[field] for name, field in aliases.items() if field in controls}
        suffix = iface if any(name + iface in controls for name in _WIFI_FIELDS["ssid"]) else ""
        mapped = {name: controls[name + suffix] for name in names if name + suffix in controls}
        if any(name in mapped for name in _WIFI_FIELDS["ssid"]):
            return markup, mapped
    return None


def parse_wifi_network(html: str, iface: str = "") -> dict | None:
    form = wifi_form(html, iface)
    if form:
        html, fields = form
        controls = {name: control.value for name, control in fields.items()}
    else:
        controls = {c.name: c.value for c in extract_controls(_SCRIPT_STYLE_RE.sub("", html))}
    enabled = _bool_from_value(controls.get("admin_state") or controls.get("ap_enabled", ""))
    ssid = next((controls[name] for name in _WIFI_FIELDS["ssid"] if name in controls), "")
    if not ssid and enabled is None:
        return None
    current = re.search(
        r"""<span\b[^>]*\bid\s*=\s*["']channel["'][^>]*>(.*?)</span>""",
        html,
        re.IGNORECASE | re.DOTALL,
    )
    channel = controls.get("requested_channel") or controls.get("channel") or (
        _strip_tags(current[1]) if current else ""
    )
    security = controls.get("security", "")
    password = controls.get("wep_key" if security == "wep" else "wpa_psk", "")
    if security in {"none", "wpa", "wpa2", "wpa-wpa2"} or re.fullmatch(r"[*•]+", password):
        password = ""
    return dict(
        ssid=ssid, enabled=enabled, channel=channel,
        password=password,
    )


def wifi_save_payload(html: str, iface: str, changes: dict) -> list[tuple[str, str]]:
    form = wifi_form(html, iface)
    if not form:
        raise ValueError("Il firmware non espone il modulo di modifica Wi-Fi.")
    markup, fields = form
    writable = {
        key: next(
            (fields[name] for name in names if name in fields and not {"disabled", "readonly"} & fields[name].attrs.keys()),
            None,
        )
        for key, names in _WIFI_FIELDS.items()
    }
    security = fields["security"].value if "security" in fields else ""
    if "password" in changes:
        name = "wep_key" if security == "wep" else "wpa_psk"
        if (
            security in {"none", "wpa", "wpa2", "wpa-wpa2"}
            or name not in fields
            or {"disabled", "readonly"} & fields[name].attrs.keys()
        ):
            raise ValueError("La modalità di sicurezza attuale non espone una password modificabile.")
        writable["password"] = fields[name]
    missing = changes.keys() - {key for key, control in writable.items() if control}
    if missing:
        raise ValueError("Il firmware non consente di modificare tutti i campi richiesti.")
    overrides = {writable[key].name: ("1" if value else "0") if key == "enabled" else value
                 for key, value in changes.items()}
    payload = [
        (control.name, overrides.get(control.name, control.value))
        for control in extract_controls(markup, named_only=True)
        if control.name not in {"CSRFtoken", "action"}
        and control.attrs.get("type", "").lower() not in {"button", "submit", "reset", "file"}
        and "disabled" not in control.attrs
        and (control.attrs.get("type") not in {"radio", "checkbox"} or "checked" in control.attrs or control.name in overrides)
        and (not re.fullmatch(r"[*•]+", control.value) or control.name in overrides)
    ]
    return [*payload, ("action", "SAVE")]


def parse_device_identity(html: str) -> str:
    mac = ""
    for match in re.finditer(
        r"<label\b[^>]*>(.*?)</label>(?:(?!<label\b).)*?<span\b(?=[^>]*simple-desc)[^>]*>(.*?)</span>",
        html, re.IGNORECASE | re.DOTALL,
    ):
        label = _strip_tags(match[1]).rstrip(" :").casefold()
        value = _strip_tags(match[2])
        if label in {"serial number", "numero di serie", "numero seriale", "seriale"} and re.fullmatch(r"[a-zA-Z0-9_-]{5,}", value):
            return "serial:" + value.upper()
        if label in {"mac address", "indirizzo mac"} and _MAC_RE.fullmatch(value):
            mac = "mac:" + value.upper()
    return mac


def wifi_channel_payload(html: str, channel: str) -> list[tuple[str, str]]:
    for form in re.findall(r"<form\b[^>]*>.*?</form>", html, re.IGNORECASE | re.DOTALL):
        controls = extract_controls(form, named_only=True)
        field = next((c for c in controls if c.name == "requested_channel"), None)
        if not field or {"disabled", "readonly"} & field.attrs.keys():
            continue
        selector = next(
            (m for m in _SELECT_RE.finditer(form) if _parse_attrs(m["attrs"]).get("name") == field.name), None
        )
        if selector:
            choices = {
                _parse_attrs(m[1]).get("value", _strip_tags(m[2]))
                for m in re.finditer(r"<option\b([^>]*)>(.*?)</option>", selector["body"], re.IGNORECASE | re.DOTALL)
            }
            if channel not in choices:
                raise ValueError("Il canale richiesto non è disponibile per questa radio.")
        return [
            (c.name, channel if c.name == field.name else c.value)
            for c in controls
            if c.name not in {"CSRFtoken", "action"} and "disabled" not in c.attrs
            and c.attrs.get("type", "").lower() not in {"button", "submit", "reset", "file"}
        ] + [("action", "SAVE")]
    raise ValueError("Il firmware non espone il controllo del canale radio.")


def _dhcp_enabled_payload_value(control: FormControl, enabled: bool) -> str:
    value = control.value.strip().lower()
    if "state" in control.key or value in {"server", "disabled"}:
        return "server" if enabled else "disabled"
    return "1" if enabled else "0"


def _is_ipv6_control_key(key: str) -> bool:
    return "ipv6" in key or "dhcpv6" in key


def _gateway_from_config(cfg: DhcpConfig) -> tuple[str, str]:
    raw = cfg.raw if isinstance(cfg.raw, dict) else {}
    gateway = raw.get("gateway")
    if not isinstance(gateway, dict):
        return "", ""
    ipaddr = str(gateway.get("ipaddr") or gateway.get("ip") or "").strip()
    subnetmask = str(gateway.get("subnetmask") or gateway.get("mask") or "").strip()
    return ipaddr, subnetmask


def _is_lan_ip_control(key: str) -> bool:
    compact = key.replace(" ", "")
    return "localdevip" in compact or ("localdev" in key and "ip" in key)


def _is_lan_mask_control(key: str) -> bool:
    compact = key.replace(" ", "")
    return "localdevmask" in compact or ("localdev" in key and "mask" in key)


def _lease_payload_value(control: FormControl, seconds: int) -> str:
    suffix = "s" if control.value.strip().lower().endswith("s") else ""
    return f"{seconds}{suffix}"


def _reservation_hostname(mac: str) -> str:
    cleaned = _MAC_CLEAN_RE.sub("", mac).upper()
    return f"host-{cleaned[-6:]}" if cleaned else "host-static"


def is_login_page(html: str) -> bool:
    low = html.lower()
    return "id = \"sign-me-in\"" in low or "id=\"sign-me-in\"" in low or "srp_username" in low


def extract_csrf_token(html: str) -> str:
    patterns = [
        r"<meta\b(?=[^>]*\bname\s*=\s*['\"]CSRFtoken['\"])(?=[^>]*\bcontent\s*=\s*['\"]([^'\"]+)['\"])",
        r"<meta\b(?=[^>]*\bcontent\s*=\s*['\"]([^'\"]+)['\"])(?=[^>]*\bname\s*=\s*['\"]CSRFtoken['\"])",
        r"<input\b(?=[^>]*\bname\s*=\s*['\"]CSRFtoken['\"])(?=[^>]*\bvalue\s*=\s*['\"]([^'\"]+)['\"])",
        r"<input\b(?=[^>]*\bvalue\s*=\s*['\"]([^'\"]+)['\"])(?=[^>]*\bname\s*=\s*['\"]CSRFtoken['\"])",
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE | re.DOTALL)
        if m:
            return unescape(m.group(1))
    raise ValueError("CSRFtoken non trovato nella pagina Technicolor")


def extract_form_action(html: str, base_url: str = "") -> str:
    m = _FORM_RE.search(html)
    if not m:
        return ""
    attrs = _parse_attrs(m.group("attrs"))
    action = attrs.get("action", "")
    return urljoin(base_url, action) if base_url and action else action


def extract_controls(html: str, named_only: bool = False) -> list[FormControl]:
    controls: list[FormControl] = []
    for m in _INPUT_RE.finditer(html):
        attrs = _parse_attrs(m.group("attrs"))
        typ = attrs.get("type", "text").lower()
        name = attrs.get("name") or attrs.get("id", "")
        if named_only and not attrs.get("name"):
            continue
        if typ in {"checkbox", "radio"} and "checked" not in attrs and attrs.get("value") == "_TRUE_":
            value = "0"
        else:
            value = attrs.get("value", "1" if typ in {"checkbox", "radio"} else "")
        controls.append(FormControl(name=name, value=value, tag="input", attrs=attrs))

    for m in _SELECT_RE.finditer(html):
        attrs = _parse_attrs(m.group("attrs"))
        name = attrs.get("name") or attrs.get("id", "")
        if named_only and not attrs.get("name"):
            continue
        value = ""
        options = re.finditer(
            r"<option\b(?P<attrs>[^>]*)>(?P<body>.*?)</option>",
            m.group("body"),
            re.IGNORECASE | re.DOTALL,
        )
        first = None
        selected = None
        for opt in options:
            opt_attrs = _parse_attrs(opt.group("attrs"))
            opt_value = opt_attrs.get("value", _strip_tags(opt.group("body")))
            if first is None:
                first = opt_value
            if "selected" in opt_attrs:
                selected = opt_value
                break
        value = selected if selected is not None else (first or "")
        controls.append(FormControl(name=name, value=value, tag="select", attrs=attrs))

    for m in _TEXTAREA_RE.finditer(html):
        attrs = _parse_attrs(m.group("attrs"))
        name = attrs.get("name") or attrs.get("id", "")
        if named_only and not attrs.get("name"):
            continue
        controls.append(
            FormControl(name=name, value=_strip_tags(m.group("body")), tag="textarea", attrs=attrs)
        )
    return controls


def _text_by_id(html: str, element_id: str) -> str:
    pat = (
        r"<(?P<tag>[a-z0-9]+)\b(?=[^>]*\bid\s*=\s*['\"]"
        + re.escape(element_id)
        + r"['\"])[^>]*>(?P<body>.*?)</(?P=tag)>"
    )
    m = re.search(pat, html, re.IGNORECASE | re.DOTALL)
    return _strip_tags(m.group("body")) if m else ""


def parse_lan_gateway(html: str) -> LanGateway | None:
    ip = _text_by_id(html, "Gateway_Ip")
    mask = _text_by_id(html, "Netmask_Ip")
    if _is_ipv4(ip) and _is_ipv4(mask):
        return LanGateway(ipaddr=ip, subnetmask=mask)
    text = _strip_tags(html)
    ips = [m.group(0) for m in _IP_RE.finditer(text)]
    if len(ips) >= 2:
        return LanGateway(ipaddr=ips[0], subnetmask=ips[1])
    return None


def _dashboard_dhcp_enabled(html: str) -> bool:
    status = _text_by_id(html, "LAN_DHCP_Status").lower()
    if "disabil" in status or "disabled" in status:
        return False
    if "abil" in status or "enabled" in status:
        return True
    return True


def _control_by_key(
    controls: list[FormControl],
    include_any: tuple[str, ...],
    require_any: tuple[str, ...] = (),
    exclude_any: tuple[str, ...] = (),
    value_pred=None,
) -> FormControl | None:
    for control in controls:
        key = control.key
        if exclude_any and any(word in key for word in exclude_any):
            continue
        if include_any and not any(word in key for word in include_any):
            continue
        if require_any and not any(word in key for word in require_any):
            continue
        if value_pred is not None and not value_pred(control.value):
            continue
        return control
    return None


def parse_dhcp_config(dashboard_html: str, modal_html: str = "") -> DhcpConfig:
    html = modal_html or dashboard_html
    controls = extract_controls(html)
    enable = _dashboard_dhcp_enabled(dashboard_html)
    enable_control = _control_by_key(
        controls,
        ("dhcp",),
        ("enable", "enabled", "server", "state"),
        ("ipv6",),
    )
    if enable_control:
        parsed = _bool_from_value(enable_control.value)
        if parsed is not None:
            enable = parsed

    start = _control_by_key(
        controls,
        ("start", "begin", "first", "min", "from"),
        ("ip", "addr", "address", "pool", "dhcp"),
        ("ipv6", "mac", "netmask", "mask"),
        _is_ipv4,
    )
    end = _control_by_key(
        controls,
        ("end", "stop", "last", "max", "to"),
        ("ip", "addr", "address", "pool", "dhcp"),
        ("ipv6", "mac", "netmask", "mask"),
        _is_ipv4,
    )
    lease = _control_by_key(controls, ("lease",), ("time", "duration", "valid"), ("ipv6",))
    domain = _control_by_key(controls, ("domain",), (), ("dns", "stateid", "tableid"))
    primary_dns = _control_by_key(
        controls,
        ("dns",),
        ("primary", "first", "1"),
        ("ipv6", "secondary"),
        _is_ipv4,
    )
    lan_dns = next(
        (c.value for c in controls if c.name.lower() == "dnsserver" and _is_ipv4(c.value)), ""
    )
    secondary_dns = _control_by_key(
        controls,
        ("dns",),
        ("secondary", "second", "2"),
        ("ipv6", "primary"),
        _is_ipv4,
    )

    lease_time = 86400
    if lease:
        digits = re.search(r"\d+", lease.value)
        if digits:
            lease_time = int(digits.group(0))

    return DhcpConfig(
        enable=enable,
        l2_relay_enable=False,
        start_ip=start.value if start else "",
        end_ip=end.value if end else "",
        lease_time=lease_time,
        domain_name=domain.value if domain else "",
        primary_dns=primary_dns.value if primary_dns else "",
        secondary_dns=secondary_dns.value if secondary_dns else "",
        raw={
            "form_action": extract_form_action(html),
            "control_keys": [c.key for c in controls if c.key],
            "lan_dns": lan_dns,
        },
    )


def build_dhcp_save_payload(modal_html: str, cfg: DhcpConfig, csrf_token: str) -> list[tuple[str, str]]:
    controls = [c for c in extract_controls(modal_html, named_only=True) if c.name != "CSRFtoken"]
    updated: list[tuple[str, str]] = []
    seen_start = seen_end = seen_lease = False
    gateway_ip, gateway_mask = _gateway_from_config(cfg)
    current_gateway_ip = next(
        (control.value.strip() for control in controls if _is_lan_ip_control(control.key)),
        "",
    )
    gateway_changed = bool(gateway_ip and current_gateway_ip and gateway_ip != current_gateway_ip)
    for control in controls:
        key = control.key
        value = control.value
        compact_key = key.replace(" ", "")
        if gateway_ip and _is_lan_ip_control(key):
            value = gateway_ip
        elif gateway_mask and _is_lan_mask_control(key):
            value = gateway_mask
        elif gateway_ip and "dnsserver" in compact_key:
            value = cfg.primary_dns or gateway_ip
        elif compact_key == "ipchanged" or compact_key == "ipchangedipchanged":
            value = "1" if gateway_changed else value
        elif (
            "dhcp" in key
            and not _is_ipv6_control_key(key)
            and any(w in key for w in ("enable", "enabled", "server", "state"))
        ):
            value = _dhcp_enabled_payload_value(control, cfg.enable)
        elif any(w in key for w in ("start", "begin", "first", "min", "from")) and any(
            w in key for w in ("ip", "addr", "address", "pool", "dhcp")
        ):
            value = cfg.start_ip
            seen_start = True
        elif any(w in key for w in ("end", "stop", "last", "max", "to")) and any(
            w in key for w in ("ip", "addr", "address", "pool", "dhcp")
        ):
            value = cfg.end_ip
            seen_end = True
        elif "lease" in key and any(w in key for w in ("time", "duration", "valid")):
            value = _lease_payload_value(control, cfg.lease_time)
            seen_lease = True
        elif "domain" in key and "dns" not in key and "stateid" not in key:
            value = cfg.domain_name
        updated.append((control.attrs.get("name", control.name), value))

    if not seen_start or not seen_end:
        raise ValueError("Campi start/end DHCP non trovati nella modale Technicolor")
    if not seen_lease:
        raise ValueError("Campo lease time DHCP non trovato nella modale Technicolor")
    updated.append(("action", "SAVE"))
    updated.append(("CSRFtoken", csrf_token))
    return updated


def _extract_table_rows(body: str) -> list[TableRow]:
    rows: list[TableRow] = []
    for index, m in enumerate(_TR_RE.finditer(body)):
        row_html = m.group(0)
        cells = [_strip_tags(cell.group("body")) for cell in _CELL_RE.finditer(row_html)]
        rows.append(
            TableRow(
                index=index,
                html=row_html,
                attrs=_parse_attrs(m.group("attrs")),
                cells=cells,
            )
        )
    return rows


def extract_tables(html: str, base_url: str = "") -> list[TableInfo]:
    form_action = extract_form_action(html, base_url=base_url)
    tables: list[TableInfo] = []
    for m in _TABLE_RE.finditer(html):
        attrs = _parse_attrs(m.group("attrs"))
        table_id = attrs.get("id", "")
        stateid = attrs.get("data-stateid", "")
        table_html = m.group(0)
        listid = ""
        after = html[m.end() : m.end() + 2000]
        list_m = re.search(
            r"class\s*=\s*['\"][^'\"]*btn-table-new[^'\"]*['\"][^>]*\bdata-listid\s*=\s*['\"]([^'\"]+)['\"]",
            after,
            re.IGNORECASE | re.DOTALL,
        )
        if list_m:
            listid = unescape(list_m.group(1))
        tables.append(
            TableInfo(
                table_id=table_id,
                stateid=stateid,
                html=table_html,
                body=m.group("body"),
                attrs=attrs,
                rows=_extract_table_rows(m.group("body")),
                form_action=form_action,
                listid=listid,
            )
        )
    return tables


def make_table_domain(table_id: str, stateid: str, index: int) -> str:
    raw = json.dumps({"tableid": table_id, "stateid": stateid, "index": index}, separators=(",", ":"))
    token = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
    return f"agmy2020:{token}"


def parse_table_domain(domain: str) -> ReservationDomain:
    if not domain.startswith("agmy2020:"):
        raise ValueError("Dominio prenotazione Technicolor non valido")
    token = domain.split(":", 1)[1]
    token += "=" * (-len(token) % 4)
    data = json.loads(base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8"))
    return ReservationDomain(
        table_id=str(data.get("tableid", "")),
        stateid=str(data.get("stateid", "")),
        index=int(data.get("index", -1)),
    )


def _row_ip_mac(row: TableRow) -> tuple[str, str] | None:
    text = row.text
    ip_match = _IP_RE.search(text)
    mac_match = _MAC_RE.search(text)
    if not ip_match or not mac_match:
        return None
    return ip_match.group(0), _normalize_mac(mac_match.group(0))


def find_reservation_table(html: str, base_url: str = "") -> TableInfo | None:
    best: tuple[int, TableInfo] | None = None
    for table in extract_tables(html, base_url=base_url):
        blob = f"{table.table_id} {table.attrs.get('class', '')} {_strip_tags(table.html)}".lower()
        score = 0
        for word in ("dhcp", "static", "reservation", "reserve", "lease", "host"):
            if word in blob:
                score += 2
        if "mac" in blob:
            score += 2
        if "ip" in blob or "address" in blob or "indirizzo" in blob:
            score += 2
        score += 5 * sum(1 for row in table.rows if _row_ip_mac(row))
        if best is None or score > best[0]:
            best = (score, table)
    if best and best[0] >= 5:
        return best[1]
    return None


def parse_static_reservations(html: str, base_url: str = "") -> list[StaticReservation]:
    table = find_reservation_table(html, base_url=base_url)
    if table is None:
        return []
    reservations: list[StaticReservation] = []
    headers = table.rows[0].cells if table.rows else []
    for row in table.rows:
        if "line-edit" in row.classes or "additional-edit" in row.classes:
            continue
        found = _row_ip_mac(row)
        if not found:
            continue
        ip, mac = found
        low = row.text.lower()
        enabled = not ("disabled" in low or "disabil" in low or "off" in low)
        hostname = _cell_by_header(headers, row.cells, "hostname", "host", "nome", "name")
        if hostname in {ip, mac}:
            hostname = ""
        reservations.append(
            StaticReservation(
                domain=make_table_domain(table.table_id, table.stateid, row.index),
                ip=ip,
                mac=mac,
                enable=enabled,
                hostname=hostname,
                raw={"table_id": table.table_id, "stateid": table.stateid, "row_index": row.index},
            )
        )
    return reservations


def parse_device_overview_leases(html: str) -> list[DhcpLease]:
    """Parse Technicolor `device-modal.lp` JS arrays with rich client metadata."""
    leases: list[DhcpLease] = []
    seen: set[tuple[str, str]] = set()
    for match in _DEVICE_DATA_RE.finditer(html):
        array_name = match.group("name")
        if not _is_device_data_array(array_name):
            continue
        try:
            rows = json.loads(match.group("data"))
        except json.JSONDecodeError:
            continue
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            lease = _device_data_item_to_lease(array_name, item)
            if lease is None:
                continue
            key = (_normalize_mac(lease.mac).upper(), lease.ip)
            if key in seen:
                continue
            seen.add(key)
            leases.append(lease)
    return leases


def parse_dhcp_leases(html: str) -> list[DhcpLease]:
    overview_leases = parse_device_overview_leases(html)
    if overview_leases:
        return overview_leases

    leases: list[DhcpLease] = []
    seen: set[tuple[str, str]] = set()
    for table in extract_tables(html):
        headers = table.rows[0].cells if table.rows else []
        for row in table.rows:
            found = _row_ip_mac(row)
            if not found:
                continue
            ip, mac = found
            key = (ip, mac)
            if key in seen:
                continue
            seen.add(key)
            cells = list(row.cells)
            hostname = _cell_by_header(headers, cells, "hostname", "host")
            if not hostname:
                for cell in (c for c in cells if c):
                    if ip in cell or mac.lower() in cell.lower():
                        continue
                    if cell.lower() in {"on", "off", "enabled", "disabled", "abilitato", "disabilitato"}:
                        continue
                    hostname = cell
                    break
            interface = _cell_by_header(headers, cells, "interfaccia", "interface")
            lease_remaining = _cell_by_header(
                headers,
                cells,
                "scadenza",
                "lease remaining",
                "expires",
            )
            source = _cell_by_header(headers, cells, "sorgente", "source")
            devtype = _cell_by_header(headers, cells, "device type", "tipo")
            low = row.text.lower()
            if not source:
                if "static" in low or "statico" in low or lease_remaining.lower() == "infinity":
                    source = "Static"
                elif "dhcp" in low or lease_remaining:
                    source = "DHCP"
            if not interface:
                interface = ""
            if "wi-fi" in interface.lower() or "wifi" in interface.lower() or "wireless" in interface.lower():
                interface = "Wi-Fi"
            elif "ethernet" in interface.lower() or "lan" in interface.lower():
                interface = "Ethernet"
            if not interface:
                if "wi-fi" in low or "wifi" in low or "wireless" in low:
                    interface = "Wi-Fi"
                elif "ethernet" in low or "lan" in low:
                    interface = "Ethernet"
            leases.append(
                DhcpLease(
                    hostname=hostname,
                    ip=ip,
                    mac=mac,
                    lease_remaining=lease_remaining,
                    address_source=source,
                    interface_type=interface,
                    devtype=devtype,
                    raw={"table_row": row.index},
                )
            )
    return leases


def _is_device_data_array(name: str) -> bool:
    low = name.lower()
    return low in {
        "ethernet_data",
        "eth_data",
        "wifi2_data",
        "wifi5_data",
        "guest_wifi2_data",
        "guest_wifi5_data",
    }


def _device_data_item_to_lease(array_name: str, item: dict) -> DhcpLease | None:
    mac = str(item.get("MACAddress") or item.get("mac") or "").strip()
    if not mac:
        return None
    ip = str(item.get("IPv4") or item.get("IPAddress") or item.get("DhcpLeaseIP") or "").strip()
    if not ip:
        return None
    interface = _normalized_interface_type(
        str(item.get("InterfaceType") or ""),
        str(item.get("Port") or ""),
    )
    port = str(item.get("Port") or "").strip()
    if port and "ethernet" in interface.lower():
        port = f"Port {port}"
    lease_type = str(item.get("LeaseType") or "").strip()
    return DhcpLease(
        hostname=str(item.get("FriendlyName") or item.get("HostName") or "").strip(),
        ip=ip,
        mac=_normalize_mac(mac),
        lease_remaining=str(item.get("LeaseTimeRemaining") or "").strip(),
        address_source=lease_type,
        interface_type=interface,
        devtype=str(item.get("DeviceType") or "").strip(),
        ssid=str(item.get("SSID") or "").strip(),
        radio=str(item.get("Radio") or "").strip(),
        port=port,
        connected_time=str(item.get("ConnectedTime") or "").strip(),
        speed=str(item.get("Speed") or "").strip(),
        raw={"array": array_name, **item},
    )


def _normalized_interface_type(value: str, port: str = "") -> str:
    low = value.lower()
    if "wireless" in low or "wi-fi" in low or "wifi" in low:
        return "Wi-Fi"
    if "ethernet" in low or "lan" in low or port:
        return "Ethernet"
    return value.strip()


def _cell_by_header(headers: list[str], cells: list[str], *needles: str) -> str:
    if not headers:
        return ""
    normalized = [header.strip().lower() for header in headers]
    for idx, header in enumerate(normalized):
        if idx >= len(cells):
            break
        if any(needle in header for needle in needles):
            return cells[idx].strip()
    return ""


def _line_edit_rows(table: TableInfo) -> list[TableRow]:
    return [
        row
        for row in table.rows
        if "line-edit" in row.classes or "additional-edit" in row.classes
    ]


def build_table_new_payload(table: TableInfo, csrf_token: str) -> list[tuple[str, str]]:
    return [
        ("tableid", table.table_id),
        ("stateid", table.stateid),
        ("action", "TABLE-NEW"),
        ("index", "-1"),
        ("listid", table.listid),
        ("CSRFtoken", csrf_token),
    ]


def build_table_action_payload(
    table: TableInfo,
    action: str,
    index: int,
    csrf_token: str,
) -> list[tuple[str, str]]:
    return [
        ("tableid", table.table_id),
        ("stateid", table.stateid),
        ("action", action),
        ("index", str(index)),
        ("CSRFtoken", csrf_token),
    ]


def build_line_edit_payload(
    table: TableInfo,
    action: str,
    ip: str,
    mac: str,
    csrf_token: str,
) -> list[tuple[str, str]]:
    rows = _line_edit_rows(table)
    if not rows:
        raise ValueError("Riga line-edit non trovata nella tabella Technicolor")
    fragment = "\n".join(row.html for row in rows)
    controls = [c for c in extract_controls(fragment, named_only=True) if c.name != "CSRFtoken"]
    if not controls:
        raise ValueError("Campi editabili non trovati nella riga Technicolor")

    ip_idx = mac_idx = name_idx = None
    for idx, control in enumerate(controls):
        key = control.key
        if mac_idx is None and any(word in key for word in ("mac", "hwaddr", "chaddr")):
            mac_idx = idx
        if (
            name_idx is None
            and any(word in key for word in ("name", "host"))
            and not any(word in key for word in ("ip", "addr", "address", "mac", "hwaddr", "chaddr"))
        ):
            name_idx = idx
        if (
            ip_idx is None
            and any(word in key for word in ("ip", "addr", "address"))
            and not any(word in key for word in ("mac", "hwaddr", "chaddr", "ipv6"))
        ):
            ip_idx = idx

    editable = [
        idx
        for idx, c in enumerate(controls)
        if c.attrs.get("type", "text").lower() not in {"hidden", "button", "submit"}
    ]
    if ip_idx is None and editable:
        ip_idx = editable[0]
    if mac_idx is None and len(editable) > 1:
        mac_idx = editable[1] if editable[0] == ip_idx else editable[0]
    if ip_idx is None or mac_idx is None:
        raise ValueError("Campi IP/MAC non trovati nella riga Technicolor")

    payload: list[tuple[str, str]] = []
    for idx, control in enumerate(controls):
        value = control.value
        if idx == ip_idx:
            value = ip
        elif idx == mac_idx:
            value = mac
        elif idx == name_idx and not value.strip():
            value = _reservation_hostname(mac)
        payload.append((control.attrs.get("name", control.name), value))

    line_row = next((row for row in rows if "line-edit" in row.classes), rows[0])
    payload.extend(
        [
            ("tableid", table.table_id),
            ("stateid", table.stateid),
            ("action", action),
            ("index", str(line_row.index)),
            ("CSRFtoken", csrf_token),
        ]
    )
    return payload
