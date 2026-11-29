"""Network identities declared by Home Assistant integrations and local devices."""

import ipaddress
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .inventory import HA_WIFI_MAX_AGE, network_mac

LAN_PREFIXES = tuple(
    map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
)
IP_KEYS = {"ip", "ip_address", "ipv4", "ipv4_address", "ipv6", "ipv6_address", "ip_addresses"}
MAC_KEYS = {"mac", "mac_address", "wifi_mac_address", "ethernet_mac_address"}
SKY_INFO_PATH = "/as/system/information"


def lan_ip(value):
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return ""
    return str(address) if any(address in prefix for prefix in LAN_PREFIXES) else ""


def hardware_mac(value):
    mac = network_mac(value)
    return (
        mac
        if mac
        and not int(mac[:2], 16) & 1
        and mac not in {"00:00:00:00:00:00", "02:00:00:00:00:00"}
        else ""
    )


def integration_ids(device, integration):
    return [key for domain, key in device.get("identifiers", ()) if domain == integration]


def add_tuya_discovery_ips(devices, flows, identities):
    owners = defaultdict(set)
    for device in devices:
        if not device.get("disabled_by") and device.get("entry_type") != "service":
            for device_id in integration_ids(device, "tuya"):
                owners[device_id].add(device["id"])
    for flow in flows:
        if flow.get("handler") != "tuya_local":
            continue
        context = flow.get("context") or {}
        if context.get("source") != "integration_discovery":
            continue
        targets = owners.get(context.get("unique_id"), ())
        placeholders = context.get("title_placeholders") or {}
        if len(targets) == 1 and (ip := lan_ip(placeholders.get("name"))):
            identity = identities[next(iter(targets))]
            identity["ip"].add(ip)
            identity.setdefault("tuya_discovery_ips", set()).add(ip)


def diagnostic_field(entity):
    if not entity["entity_id"].startswith("sensor.") or entity.get("disabled_by"):
        return None
    for field in ("translation_key", "original_name", "name", "entity_id"):
        words = re.findall(r"[a-z0-9]+", (entity.get(field) or "").lower())
        if set(words) & {"public", "wan", "gateway", "bssid", "proxy", "bluetooth"}:
            continue
        if words[-2:] in (["ip", "address"], ["ipv4", "address"], ["ipv6", "address"]):
            return "ip"
        if words[-2:] == ["mac", "address"] or words[-3:] == ["mac", "wifi", "address"]:
            return "mac"
    return None


def add_value(identity, kind, value):
    values = value if isinstance(value, list) else [value]
    normalize = lan_ip if kind == "ip" else hardware_mac
    identity[kind].update(address for item in values if (address := normalize(item)))


def add_state(identity, entity, state):
    if state.get("state") in {"unknown", "unavailable", None}:
        return
    stamp = state.get("last_reported") or state.get("last_updated")
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        recent = age <= HA_WIFI_MAX_AGE
    except (AttributeError, TypeError, ValueError):
        recent = False
    field = diagnostic_field(entity)
    if field and (field == "mac" or recent):
        add_value(identity, field, state["state"])
    for key, value in state.get("attributes", {}).items():
        if key in IP_KEYS and recent:
            add_value(identity, "ip", value)
        elif key in MAC_KEYS:
            add_value(identity, "mac", value)


def configuration_address(device, integrations):
    if device.get("via_device_id") or "music_assistant" in integrations:
        return ""
    try:
        url = urlsplit(device.get("configuration_url") or "")
    except ValueError:
        return ""
    if url.scheme in {"http", "https"} and not url.username and not url.password:
        return lan_ip(url.hostname)
    return ""


def fetch_json(url, *, token=None, command=None, limit):
    with requests.Session() as session:
        session.trust_env = False
        with session.request(
            "POST" if command else "GET",
            url,
            json=command,
            headers={"Authorization": "Bearer " + token} if token else {},
            timeout=(3, 4),
            allow_redirects=False,
            stream=True,
        ) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("Risposta HTTP inattesa.")
            data = bytearray()
            for chunk in response.iter_content(8192):
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError("Risposta troppo grande.")
            return json.loads(data)


def sky_identity(device):
    try:
        url = urlsplit(device.get("configuration_url") or "")
        host = lan_ip(url.hostname)
        if (
            not host
            or ":" in host
            or url.scheme != "http"
            or url.port != 9006
            or url.path != SKY_INFO_PATH
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            return {}
        info = fetch_json(f"http://{host}:9006{SKY_INFO_PATH}", limit=32768)
    except (ValueError, requests.RequestException):
        return {}
    if isinstance(info, dict) and lan_ip(info.get("IPAddress")) == host:
        if mac := hardware_mac(info.get("MACAddress")):
            return {"mac": mac, "ip": host}
    return {}


def music_assistant_settings():
    url, token = os.environ.get("NM_MA_URL"), os.environ.get("NM_MA_TOKEN")
    if url and token:
        return url, token
    if os.environ.get("SUPERVISOR_TOKEN"):
        try:
            options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if options.get("music_assistant_url") and options.get("music_assistant_token"):
            return options["music_assistant_url"], options["music_assistant_token"]
    return None


def music_assistant_players(settings):
    url, token = settings
    origin = urlsplit(url)
    if (
        origin.scheme not in {"http", "https"}
        or not origin.hostname
        or origin.username
        or origin.password
        or origin.path not in {"", "/"}
        or origin.query
        or origin.fragment
    ):
        raise ValueError("URL del server Music Assistant non valido.")
    response = fetch_json(
        f"{origin.scheme}://{origin.netloc}/api",
        token=token,
        limit=2 * 1024 * 1024,
        command={"message_id": "network-manager", "command": "players/all", "args": {}},
    )
    players = response.get("result") if isinstance(response, dict) else response
    if not isinstance(players, list):
        raise ValueError("Elenco player Music Assistant non disponibile.")
    return {
        player["player_id"]: player["device_info"]
        for player in players
        if isinstance(player, dict)
        and player.get("player_id")
        and player.get("type") in {None, "player"}
        and isinstance(player.get("device_info"), dict)
    }


def network_identities(devices, entities, states, integrations, wifi, checks):
    state_by_id = {state["entity_id"]: state for state in states}
    entity_devices = {
        entity["entity_id"]: key
        for key, entries in entities.items()
        if key
        for entity in entries
        if not entity.get("disabled_by")
    }
    identities = defaultdict(lambda: {"mac": set(), "ip": set()})
    ma_devices = [d for d in devices if integration_ids(d, "music_assistant")]
    players = {}
    if ma_devices and (settings := music_assistant_settings()):
        try:
            players = music_assistant_players(settings)
            checks["music_assistant"] = "ok"
        except (ValueError, requests.RequestException):
            checks["music_assistant"] = "error"
    for device in devices:
        key = device["id"]
        if device.get("entry_type") == "service" or device.get("disabled_by"):
            continue
        identity = identities[key]
        add_value(identity, "mac", wifi.get(key, {}).get("mac"))
        if not {"mobile_app", "music_assistant"} & integrations[key]:
            for kind, value in device.get("connections", ()):
                if kind in IP_KEYS and not device.get("via_device_id"):
                    add_value(identity, "ip", value)
            add_value(identity, "ip", configuration_address(device, integrations[key]))
            for entity in entities.get(key, ()):
                if not entity.get("disabled_by") and (
                    state := state_by_id.get(entity["entity_id"])
                ):
                    add_state(identity, entity, state)
        if "skyq" in integrations[key]:
            for kind, value in sky_identity(device).items():
                add_value(identity, kind, value)
        for player_id in integration_ids(device, "music_assistant"):
            if info := players.get(player_id):
                identity.setdefault("discovery_macs", set(identity["mac"]))
                fields = info.get("identifiers") or {}
                for kind, name in (("ip", "ip_address"), ("mac", "mac_address")):
                    add_value(identity, kind, fields.get(name) or info.get(name))
            native = entity_devices.get(player_id)
            if native and native != key and "music_assistant" not in integrations.get(native, ()):
                identity["alias"] = native
    for identity in list(identities.values()):
        if target := identity.get("alias"):
            native = identities[target]
            native.setdefault("discovery_macs", set(native["mac"]))
            native["ip"].update(identity["ip"])
            native["mac"].update(identity["mac"])
            identity["ip"].clear()
            identity["mac"].clear()
    return identities
