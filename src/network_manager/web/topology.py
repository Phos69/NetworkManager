"""Resolve direct LAN attachments from client lists and bridge forwarding tables."""

import re
from collections import defaultdict


def port_label(value):
    value = str(value or "").strip()
    number = re.fullmatch(r"(?:(?:porta?|lan)[ -]*)?0*([1-9][0-9]*)", value, re.I)
    if number:
        return f"Porta {number[1]}"
    return value if value not in {"0", "-"} else ""


def configured_port(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9 ._:/-]{1,64}", value):
        raise ValueError("Inserire il numero di porta o il nome dell’interfaccia.")
    return port_label(value) or None


def observation_medium(observation):
    interface = (observation.get("interface") or "").lower()
    if observation.get("ssid") or any(part in interface for part in ("wi-fi", "wifi", "wlan", "wireless", "802.11")):
        return "wifi"
    if observation.get("port") or "ethernet" in interface or interface.startswith("lan"):
        return "wired"
    return None


def current(observation):
    return observation["current"] and not observation["stale"] and not observation.get("reported_mac")


class WifiAccessPoints:
    def __init__(self):
        self.by_ssid = defaultdict(set)
        self.by_bssid = defaultdict(set)

    def add(self, apparatus, ssid, bssid=None):
        if ssid:
            self.by_ssid[ssid].add(apparatus)
        if bssid:
            self.by_bssid[bssid].add(apparatus)

    def connection(self, wifi):
        ssid = wifi.get("ssid")
        by_ssid = self.by_ssid.get(ssid, set())
        by_bssid = self.by_bssid.get(wifi.get("bssid"), set())
        if by_bssid and by_ssid and by_bssid.isdisjoint(by_ssid):
            return None
        candidates = by_bssid or by_ssid
        if len(candidates) != 1:
            return None
        return dict(apparatus=next(iter(candidates)), medium="wifi", port=None, ssid=ssid)


def integration_ip_matches(devices, registry, addresses):
    by_ip = defaultdict(set)
    for mac, ips in addresses.items():
        for ip in ips:
            by_ip[ip].add(mac)
    by_ha_ip = defaultdict(set)
    integrations = {device["id"]: device for device in registry}
    for device in registry:
        for ip in device.get("network_ips", ()):
            by_ha_ip[ip].add(device["id"])
    matches = defaultdict(set)
    for ip, targets in by_ha_ip.items():
        if len(targets) != 1 or len(by_ip[ip]) != 1:
            continue
        mac, target = next(iter(by_ip[ip])), next(iter(targets))
        known_macs = integrations[target].get("macs")
        if not known_macs or mac in known_macs:
            matches[mac].add(target)
    for mac, targets in matches.items():
        client = devices[mac]
        if len(targets) == 1 and not client["ha_id"] and client["ha_source"] != "user":
            target = next(iter(targets))
            if not client["ha_candidates"] or target in client["ha_candidates"]:
                client.update(ha_id=target, ha_source="integration_ip", ha_candidates=[target])


def mobile_wifi_matches(devices, wifi, addresses, direct, access_points):
    by_ip = defaultdict(set)
    phones = defaultdict(set)
    for mac, ips in addresses.items():
        for ip in ips:
            by_ip[ip].add(mac)
    for target, network in wifi.items():
        if network.get("ip") and (
            network.get("ssid") in access_points.by_ssid or network.get("bssid") in access_points.by_bssid
        ):
            phones[network["ip"]].add(target)
    for ip, targets in phones.items():
        if len(targets) != 1 or len(by_ip[ip]) != 1:
            continue
        mac, target = next(iter(by_ip[ip])), next(iter(targets))
        client = devices[mac]
        connection = direct[mac] or {}
        candidates = client["ha_candidates"]
        if (
            client["ha_id"] or client["ha_source"] == "user"
            or (candidates and target not in candidates)
            or connection.get("medium") == "wired"
            or (connection.get("ssid") and wifi[target].get("ssid") != connection["ssid"])
        ):
            continue
        client.update(ha_id=target, ha_source="wifi_ip", ha_candidates=[target])


def wifi_by_interface(devices, wifi, addresses, direct):
    linked = defaultdict(list)
    for mac, client in devices.items():
        if client["ha_id"] in wifi:
            linked[client["ha_id"]].append(mac)
    result = {}
    for target, macs in linked.items():
        info = wifi[target]
        candidates = macs
        if len(macs) > 1:
            candidates = (
                [mac for mac in macs if mac == info.get("mac")]
                or [mac for mac in macs if info.get("ip") in addresses[mac]]
                or [mac for mac in macs if info.get("ssid") and (direct[mac] or {}).get("ssid") == info["ssid"]]
            )
        if len(candidates) == 1:
            result[candidates[0]] = info
    return result


class Topology:
    def __init__(self, profiles, devices, interfaces):
        self.profiles = profiles
        self.interfaces = interfaces
        self.management = defaultdict(set)
        self.management_leases = defaultdict(list)
        self.cabled = defaultdict(set)
        self.ports = defaultdict(set)
        self.links = {}
        self.uplinks = defaultdict(set)
        self.branches = {}

        by_ip = {profile["host"]: key for key, profile in profiles.items()}
        for key, data in interfaces.items():
            for mac in data.get("macs", ()):
                self.management[mac].add(key)
            for port in data.get("bridge_ports", {}):
                label = self.observed_port(key, {"capability": "fdb", "port": port})
                if label:
                    self.ports[key].add(label)
        for mac, client in devices.items():
            observations = client["observations"]
            current_ips = {
                ip
                for observation in observations
                if observation["current"] and observation["capability"] == "leases"
                for ip in observation.get("ips", ())
            }
            for observation in observations:
                source = observation["apparatus"]
                if source not in profiles:
                    continue
                if observation["capability"] == "leases":
                    for ip in observation.get("ips", ()):
                        owner = by_ip.get(ip)
                        # APs can report their own interfaces, including radios absent from later reads.
                        if owner and (observation["current"] or (owner == source and current_ips <= {ip})):
                            self.management[mac].add(owner)
                        if owner and owner != source and current(observation):
                            self.management_leases[owner].append((mac, observation))
                if current(observation) and observation_medium(observation) == "wired":
                    label = self.observed_port(source, observation)
                    if label:
                        self.cabled[source, mac].add(label)
                        self.ports[source].add(label)

        for child, profile in profiles.items():
            path = {}
            downstream = child
            parent = profile.get("parent")
            while parent in profiles and parent not in path and parent != child:
                path[parent] = downstream
                downstream = parent
                parent = profiles[parent].get("parent")
            self.branches[child] = path
            parent = profile.get("parent")
            if parent not in profiles or profile.get("medium") != "wired":
                continue
            link = {}
            for field, source, peer in (
                ("parent_port", parent, child), ("child_port", child, parent)
            ):
                override = profile.get(field)
                candidates = {
                    port
                    for mac, owners in self.management.items()
                    if owners == {peer}
                    for port in self.cabled.get((source, mac), ())
                }
                port = override or (next(iter(candidates)) if len(candidates) == 1 else "")
                if port:
                    link[field] = port
                    self.ports[source].add(port)
                    self.uplinks[source].add(port.casefold())
            self.links[child] = link

    def observed_port(self, source, observation):
        port = observation.get("port")
        if observation["capability"] == "fdb" and port:
            data = self.interfaces.get(source, {})
            index = data.get("bridge_ports", {}).get(str(port))
            port = data.get("interface_names", {}).get(str(index)) or port
        return port_label(port)

    def client_connection(self, observations, *, required_medium=None):
        candidates = defaultdict(list)
        for observation in observations:
            source = observation["apparatus"]
            if source not in self.profiles or not current(observation) or observation["evidence"] == "known":
                continue
            medium = observation_medium(observation)
            if required_medium and medium != required_medium:
                continue
            port = self.observed_port(source, observation) if medium == "wired" else ""
            if port.casefold() in self.uplinks[source]:
                continue
            if observation["evidence"] == "confirmed":
                rank = 3
            elif medium == "wifi":
                rank = 2
            elif port:
                rank = 1
            else:
                continue
            candidates[source].append(
                (rank, medium, port, observation.get("ssid") or "")
            )
        if not candidates:
            return None
        best = max(rank for options in candidates.values() for rank, *_ in options)
        peers = {
            source: {(medium, port, ssid) for rank, medium, port, ssid in options if rank == best}
            for source, options in candidates.items()
            if any(rank == best for rank, *_ in options)
        }
        if best == 1:
            # A bridge also learns clients on the path towards a downstream switch.
            # Keep conflicting observations when the upstream port is known to differ.
            peers = {
                source: options
                for source, options in peers.items()
                if not any(
                    self.profiles[branch]["medium"] == "wired"
                    and not self.links.get(branch, {}).get("parent_port")
                    for other in peers
                    if (branch := self.branches[other].get(source))
                )
            }
        if len(peers) != 1:
            return None
        source, options = next(iter(peers.items()))
        media = {medium for medium, _, _ in options if medium}
        ports = {port for _, port, _ in options if port}
        ssids = {ssid for _, _, ssid in options if ssid}
        return dict(
            apparatus=source,
            medium=next(iter(media)) if len(media) == 1 else None,
            port=next(iter(ports)) if len(ports) == 1 else None,
            ssid=next(iter(ssids)) if len(ssids) == 1 else None,
        )
