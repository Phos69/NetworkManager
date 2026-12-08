"""Resolve upstream proxy MAC observations against the extender client list."""

from collections import defaultdict
from datetime import datetime, timezone


def correlate_extender_clients(devices, profiles, extender_driver, window, management):
    ancestors = {}
    for device, profile in profiles.items():
        if profile["vendor"] != extender_driver or profile.get("retired_at"):
            continue
        path = set()
        parent = profile.get("parent")
        while parent and parent not in path and parent != device:
            path.add(parent)
            parent = profiles.get(parent, {}).get("parent")
        ancestors[device] = path

    online_by_ip = defaultdict(set)
    for mac, client in devices.items():
        for observation in client["observations"]:
            source = observation["apparatus"]
            if (
                source not in ancestors
                or not observation["current"]
                or observation["evidence"] != "confirmed"
            ):
                continue
            for ip in observation.get("ips", []):
                for upstream in ancestors[source]:
                    online_by_ip[upstream, ip].add((mac, source, observation["time"]))

    management_ips = {p["host"] for p in profiles.values() if not p.get("retired_at")}
    assignments = []
    hidden = set()
    for mac, client in devices.items():
        owners = management.get(mac, set())
        owner = next(iter(owners)) if len(owners) == 1 else None
        known_extender = owner in ancestors
        if owners and not known_extender:
            continue
        upstream_ips = defaultdict(set)
        for observation in client["observations"]:
            if upstream_lease(observation, ancestors):
                upstream_ips[observation["apparatus"]].update(observation.get("ips", []))
        if not known_extender and not any(len(ips) > 1 for ips in upstream_ips.values()):
            continue
        remaining = []
        corrected = False
        for observation in client["observations"]:
            source = observation["apparatus"]
            if not upstream_lease(observation, ancestors) or (
                not known_extender and len(upstream_ips[source]) < 2
            ):
                remaining.append(observation)
                continue
            original_ips = observation.get("ips", [])
            unresolved = []
            for ip in original_ips:
                candidates = {
                    candidate
                    for candidate, extender, stamp in online_by_ip.get((source, ip), ())
                    if (not known_extender or extender == owner)
                    and abs(reading_time(stamp) - reading_time(observation["time"])) <= window
                }
                if ip in management_ips or len(candidates) != 1 or mac in candidates:
                    unresolved.append(ip)
                    continue
                target = next(iter(candidates))
                assignments.append(
                    (
                        target,
                        dict(
                            observation,
                            ips=[ip],
                            name=observation.get("name")
                            if len(original_ips) == 1 and not known_extender else "",
                            reported_mac=mac,
                        ),
                    )
                )
                corrected = True
            if unresolved or not original_ips:
                remaining.append(dict(observation, ips=unresolved))
        if corrected:
            client["observations"] = remaining
            if not remaining and not (client["dhcp_reserved"] or client["ha_id"] or client["manual_parent"]):
                hidden.add(mac)

    for mac, observation in assignments:
        devices[mac]["observations"].append(observation)
        hidden.discard(mac)
    for mac in hidden:
        del devices[mac]


def upstream_lease(observation, extenders):
    return (
        observation["capability"] == "leases"
        and observation["apparatus"] not in extenders
        and observation["current"]
        and observation["evidence"] == "observed"
        and (observation["source"] != "legacy" or "lease" in observation["sources"])
    )


def reading_time(stamp):
    parsed = datetime.fromisoformat(stamp)
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)
