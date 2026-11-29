"""Persist and verify DHCP reservation assignments using fresh client readings."""

import re
from datetime import datetime, timedelta

from .inventory import Inventory, network_mac

RECORD = "lease-verification"
UNITS = {
    "giorno": 86400, "giorni": 86400, "day": 86400, "days": 86400,
    "ora": 3600, "ore": 3600, "hour": 3600, "hours": 3600,
    "minuto": 60, "minuti": 60, "minute": 60, "minutes": 60,
    "secondo": 1, "secondi": 1, "second": 1, "seconds": 1,
}


def remaining_seconds(value):
    value = str(value or "").strip().lower()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    parts = value.replace(",", " ").split()
    if parts and len(parts) % 2 == 0 and all(
        re.fullmatch(r"[0-9]{1,7}", amount) and unit in UNITS
        for amount, unit in zip(parts[::2], parts[1::2], strict=True)
    ):
        seconds = sum(
            int(amount) * UNITS[unit] for amount, unit in zip(parts[::2], parts[1::2], strict=True)
        )
        return seconds if seconds < 2**32 - 1 else 0
    return 0


def new_watch(ip, stamp):
    return dict(ip=ip, started_at=stamp, expires_at=None, observed_ip=None, verified_at=None)


def watch_change(db, server, change, stamp, observations):
    watches = Inventory.record_rows(db, RECORD).get(server, {})
    mac = network_mac(change["mac"])
    if change["kind"] == "delete":
        watches.pop(mac, None)
    else:
        watch = new_watch(change["after"], stamp)
        learn_leases({mac: watch}, observations, stamp, on_server=True, verify=False)
        watches[mac] = watch
    Inventory.put_record(db, RECORD, server, watches)


def watch_rules(db, server, rules, stamp):
    current = Inventory.record_rows(db, RECORD).get(server, {})
    watches = {}
    for rule in rules:
        if rule.get("enable") is False or not (mac := network_mac(rule["mac"])):
            continue
        watch = current.get(mac, {})
        watches[mac] = watch if watch.get("ip") == rule["ip"] else new_watch(rule["ip"], stamp)
    Inventory.put_record(db, RECORD, server, watches)


def learn_leases(watches, observations, stamp, *, on_server, verify=True):
    pending = {
        mac: watch for mac, watch in watches.items()
        if not watch["verified_at"] and stamp >= watch["started_at"]
    }
    samples = {}
    for entry in observations:
        mac = network_mac(entry["mac"])
        if mac not in pending or (not on_server and entry.get("evidence") != "confirmed"):
            continue
        for ip in entry.get("ips", ()):
            if ":" not in ip:
                by_ip = samples.setdefault(mac, {})
                by_ip[ip] = max(by_ip.get(ip, 0), remaining_seconds(entry.get("lease_remaining")))
    for mac, choices in samples.items():
        if len(choices) != 1:
            continue
        ip, seconds = next(iter(choices.items()))
        watch = pending[mac]
        if ip == watch["ip"]:
            if verify:
                watch.update(verified_at=stamp, observed_ip=ip)
        else:
            watch["observed_ip"] = ip
            if on_server and seconds > 0:
                watch["expires_at"] = (
                    datetime.fromisoformat(stamp) + timedelta(seconds=seconds)
                ).isoformat()


def watch_leases(db, source, observations, stamp):
    for server, watches in Inventory.record_rows(db, RECORD).items():
        before = {mac: dict(watch) for mac, watch in watches.items()}
        learn_leases(watches, observations, stamp, on_server=server == source)
        if before != watches:
            Inventory.put_record(db, RECORD, server, watches)


def public_watch(watch, current):
    if watch["verified_at"]:
        status = "verified"
    elif not watch["expires_at"]:
        status = "unknown-expiry"
    elif datetime.fromisoformat(watch["expires_at"]) <= current:
        status = "expired"
    else:
        status = "waiting"
    return dict(watch, status=status)


def due_after_expiry(rules, current):
    return any(
        0 <= (current - datetime.fromisoformat(watch["expires_at"])).total_seconds() < 3600
        for rule in rules
        if (watch := rule.get("verification")) and watch["status"] == "expired"
    )
