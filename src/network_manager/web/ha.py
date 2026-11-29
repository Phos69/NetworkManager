"""Read the device registry using the supported Home Assistant WebSocket API."""

import ipaddress
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlsplit

from websocket import WebSocketException, create_connection

from .ha_network import add_tuya_discovery_ips, lan_ip, network_identities
from .inventory import HA_WIFI_MAX_AGE, network_mac


class Registry(list):
    def __init__(self, devices, checks, server_ip=""):
        super().__init__(devices)
        self.checks = checks
        self.server_ip = server_ip


def server_address(network, url):
    adapters = network.get("adapters", ()) if isinstance(network, dict) else ()
    addresses = {
        address: adapter.get("default", False)
        for adapter in adapters
        if adapter.get("enabled")
        for entry in adapter.get("ipv4", ())
        if (address := lan_ip(entry.get("address"))) and ":" not in address
    }
    defaults = [address for address, preferred in addresses.items() if preferred]
    direct = lan_ip(urlsplit(url).hostname)
    if direct in addresses:
        return direct
    if len(defaults) == 1:
        return defaults[0]
    if len(addresses) == 1:
        return next(iter(addresses))
    return direct if direct and ":" not in direct and not addresses else ""


def network_connections(devices):
    declared = {
        d["id"]: {
            mac
            for kind, value in d.get("connections", [])
            if kind == "mac"
            if (mac := network_mac(value))
        }
        for d in devices
    }
    parents = {d["id"]: d.get("via_device_id") for d in devices}
    result = {}
    for key, own in declared.items():
        macs, seen = set(own), {key}
        parent = parents.get(key)
        while parent and parent not in seen:
            macs.difference_update(declared.get(parent, ()))
            seen.add(parent)
            parent = parents.get(parent)
        result[key] = sorted(macs)
    return result


def wifi_entity(entity):
    if entity.get("disabled_by") or not entity["entity_id"].startswith("sensor."):
        return None
    for field in ("translation_key", "original_name", "name", "entity_id"):
        words = re.findall(r"[a-z0-9]+", (entity.get(field) or "").lower())
        if words and words[-1] in {"ssid", "bssid"}:
            return words[-1]
        if entity.get("platform") == "mobile_app":
            if words[-2:] == ["wifi", "connection"]:
                return "ssid"
            if words[-3:] == ["wifi", "ip", "address"]:
                return "ip"
            if words[-3:] == ["wifi", "mac", "address"]:
                return "mac"
    return None


def wifi_states(entities, states):
    values = defaultdict(lambda: defaultdict(set))
    for state in states:
        if state["entity_id"] not in entities:
            continue
        device, field, platform = entities[state["entity_id"]]
        value = state.get("state")
        if (
            not isinstance(value, str)
            or not value.strip()
            or value.strip().casefold() in {
                "unknown", "unavailable", "not connected", "<not connected>", "disconnected",
                "<unknown ssid>", "none", "null",
            }
        ):
            continue
        if platform != "esphome":
            stamp = state.get("last_reported") or state.get("last_updated")
            try:
                reported = datetime.fromisoformat((stamp or "").replace("Z", "+00:00"))
                age = datetime.now(timezone.utc) - reported
            except (TypeError, ValueError):
                continue
            if age > HA_WIFI_MAX_AGE:
                continue
        if field in {"bssid", "mac"}:
            value = network_mac(value)
            if not value or value in {"00:00:00:00:00:00", "02:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}:
                continue
        elif field == "ip":
            try:
                address = ipaddress.ip_address(value.strip())
            except ValueError:
                continue
            if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local:
                continue
            value = str(address)
        elif len(value.encode("utf-8")) > 32:
            continue
        values[device][field].add(value)
    return {
        device: {field: next(iter(seen)) for field, seen in fields.items() if len(seen) == 1}
        for device, fields in values.items()
    }


def mobile_owners(trackers, states):
    owners = defaultdict(set)
    for state in states:
        if state["entity_id"].startswith("person."):
            attrs = state.get("attributes", {})
            if name := attrs.get("friendly_name"):
                for tracker in attrs.get("device_trackers") or ():
                    if tracker in trackers:
                        owners[trackers[tracker]].add(name)
    return {device: next(iter(names)) for device, names in owners.items() if len(names) == 1}


def instance():
    return (
        "supervisor"
        if os.environ.get("SUPERVISOR_TOKEN")
        else os.environ.get("NM_HA_URL", "").rstrip("/")
    )


def configured():
    return bool(
        os.environ.get("SUPERVISOR_TOKEN")
        or (os.environ.get("NM_HA_URL") and os.environ.get("NM_HA_TOKEN"))
    )


def connection():
    if token := os.environ.get("SUPERVISOR_TOKEN"):
        return "ws://supervisor/core/websocket", token
    url = os.environ.get("NM_HA_URL", "").rstrip("/")
    token = os.environ.get("NM_HA_TOKEN", "")
    if url and token and urlsplit(url).scheme in {"http", "https"}:
        return "ws" + url[4:] + "/api/websocket", token
    raise ValueError("Connessione HA assente. Configurare NM_HA_URL e NM_HA_TOKEN su Windows.")


def read_devices():
    url, token = connection()
    sock = create_connection(url, timeout=10, suppress_origin=True)
    try:
        if json.loads(sock.recv()).get("type") != "auth_required":
            raise ValueError("Handshake Home Assistant inatteso.")
        sock.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(sock.recv()).get("type") != "auth_ok":
            raise ValueError("Accesso a Home Assistant rifiutato.")

        def registry(number, command):
            sock.send(json.dumps({"id": number, "type": command}))
            reply = json.loads(sock.recv())
            if reply.get("id") != number or not reply.get("success"):
                raise ValueError("Permessi insufficienti per leggere i registri di Home Assistant.")
            return reply["result"]

        checks = {"devices": "ok"}
        devices = registry(1, "config/device_registry/list")

        def optional(number, command, capability):
            try:
                values = registry(number, command)
            except (ValueError, OSError, WebSocketException):
                checks[capability] = "error"
                return []
            checks[capability] = "ok"
            return values

        entities = defaultdict(list)
        wifi_entities = {}
        trackers = {}
        for entity in optional(2, "config/entity_registry/list", "entities"):
            device = entity.get("device_id")
            entities[device].append(entity)
            if device and (field := wifi_entity(entity)):
                wifi_entities[entity["entity_id"]] = (device, field, entity.get("platform"))
            if device and entity.get("platform") == "mobile_app" and entity["entity_id"].startswith("device_tracker."):
                trackers[entity["entity_id"]] = device
        areas = {
            area["area_id"]: area["name"]
            for area in optional(3, "config/area_registry/list", "areas")
        }
        states = optional(4, "get_states", "wifi") if entities else []
        wifi = wifi_states(wifi_entities, states)
        owners = mobile_owners(trackers, states)
        network = optional(5, "network", "server")
        if checks["entities"] == "error":
            checks["wifi"] = "error"
        integrations = {
            d["id"]: {domain for domain, _ in d.get("identifiers", ())}
            | {e["platform"] for e in entities.get(d["id"], ()) if e.get("platform")}
            for d in devices
        }
        identities = network_identities(devices, entities, states, integrations, wifi, checks)
        if any("tuya" in platforms for platforms in integrations.values()):
            flows = optional(6, "config_entries/flow/progress", "tuya_discovery")
            add_tuya_discovery_ips(devices, flows, identities)
        macs = network_connections([
            dict(
                d,
                connections=[*d.get("connections", ()), *(("mac", mac) for mac in identities[d["id"]]["mac"])],
            )
            for d in devices
        ])
        discovery_macs = network_connections([
            dict(
                d,
                connections=[
                    *d.get("connections", ()),
                    *(("mac", mac) for mac in identities[d["id"]].get("discovery_macs", identities[d["id"]]["mac"])),
                ],
            )
            for d in devices
        ])
        return Registry(
            [
                {
                    "id": d["id"],
                    "name": d.get("name_by_user") or d.get("name") or d["id"],
                    "area": areas.get(d.get("area_id")),
                    "entities": sorted(e["entity_id"] for e in entities.get(d["id"], [])),
                    "integrations": sorted(integrations[d["id"]]),
                    "config_entries": sorted(d.get("config_entries", [])),
                    "via_device_id": d.get("via_device_id"),
                    "macs": macs[d["id"]],
                    "discovery_macs": discovery_macs[d["id"]],
                    "network_ips": sorted(identities[d["id"]]["ip"]),
                    "tuya_discovery_ips": sorted(identities[d["id"]].get("tuya_discovery_ips", ())),
                    "wifi": wifi.get(d["id"], {}),
                    "owner": owners.get(d["id"]),
                }
                for d in devices
            ],
            checks,
            server_address(network, url),
        )
    finally:
        sock.close()
