"""Combine management IPs with lease observations and DHCP reservations."""

from collections import defaultdict

from .dhcp import observed_ipv4
from .inventory import network_mac
from .lease_verification import remaining_seconds


def lease_mode(observation):
    source = (observation.get("address_source") or "").strip().casefold()
    remaining = (observation.get("lease_remaining") or "").strip().casefold()
    # Technicolor also reports finite leases for reserved addresses labelled Static.
    if source in {"dhcp", "dynamic", "dinamico"} or remaining_seconds(remaining) > 0:
        return "dhcp"
    if source in {"static", "statico", "manual", "manuale"}:
        # An unlimited lease alone does not identify how the client obtained the address.
        return None if remaining in {"infinite", "infinity", "unlimited", "-1", "∞"} else "static"
    return None


def reconcile(profiles, devices, topology, snapshots, dhcp_servers):
    by_ip = {p["host"]: p["id"] for p in profiles}
    known_macs = defaultdict(set)
    for mac, owners in topology.management.items():
        for owner in owners:
            known_macs[owner].add(mac)
    client_macs = {
        d["mac"] for d in devices
        if d["mac"] and any(ip not in by_ip for ip, _ in observed_ipv4(d))
    }

    addresses = {}
    for p in profiles:
        key = p["id"]
        samples = [
            (mac, observation) for mac, observation in topology.management_leases[key]
            if topology.management[mac] == {key}
        ]
        seen = {mac for mac, _ in samples}
        macs = seen or {mac for mac in known_macs[key] if topology.management[mac] == {key}}
        dhcp = {
            o["apparatus"] for _, o in samples
            if o["apparatus"] in dhcp_servers and lease_mode(o) == "dhcp"
        }
        addresses[key] = dict(
            mac=next(iter(macs)) if len(macs) == 1 else None,
            dhcp_servers=sorted(dhcp),
            static=not dhcp and any(lease_mode(o) == "static" for _, o in samples),
        )

    for snapshot in snapshots.values():
        for rule in snapshot["rules"]:
            mac = network_mac(rule["mac"])
            owners = topology.management.get(mac, set())
            if len(owners) == 1:
                rule["apparatus"] = next(iter(owners))
            elif not owners and mac and mac not in client_macs:
                owner = by_ip.get(rule["ip"])
                if owner and not known_macs[owner]:
                    rule.update(apparatus=owner, apparatus_by_ip=True)
    return addresses
