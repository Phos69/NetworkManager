"""ICMP checks for clients and managed apparatus on the local network."""

import ipaddress
import json
import os
import subprocess
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from .inventory import now
from .scheduling import in_window
from .topology import current

LAN_PREFIXES = tuple(
    map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
)


def ping_targets(clients, excluded):
    claims = defaultdict(dict)
    for client in clients:
        for observation in client["observations"]:
            if observation["retired"] or observation["evidence"] == "known":
                continue
            rank = (observation["current"], not observation["stale"], observation["time"])
            for value in observation.get("ips", ()):
                try:
                    address = ipaddress.ip_address(value)
                except ValueError:
                    continue
                if str(address) in excluded or not any(
                    address in prefix for prefix in LAN_PREFIXES
                ):
                    continue
                previous = claims[address].get(client["key"])
                if previous is None or rank > previous:
                    claims[address][client["key"]] = rank

    targets = {}
    for address, owners in claims.items():
        active = [key for key, rank in owners.items() if rank[0]]
        if len(active) == 1:
            key = active[0]
        elif len(owners) == 1:
            key = next(iter(owners))
        else:
            continue
        priority = (*owners[key], address.version == 4, str(address))
        if key not in targets or priority > targets[key]:
            targets[key] = priority
    return {key: priority[-1] for key, priority in targets.items()}


def ping(address):
    if "%" in address:
        return "error"
    try:
        address = str(ipaddress.ip_address(address))
    except ValueError:
        return "error"
    if os.name == "nt":
        script = (
            "$probe = New-Object Net.NetworkInformation.Ping; "
            "try { $reply = $probe.Send($args[0], 2000); "
            "if ($reply.Status -eq 'Success') { exit 0 } else { exit 1 } } "
            "catch { exit 2 } finally { $probe.Dispose() }"
        )
        # The address has already been parsed as a numeric IP.
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"& {{ {script} }} '{address}'",
        ]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        command = ["ping", "-n", "-c", "1", "-W", "2", address]
        flags = 0
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
            creationflags=flags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "error"
    return {0: "online", 1: "offline"}.get(result.returncode, "error")


def occupied(address):
    address = str(ipaddress.IPv4Address(address))
    outcome = ping(address)
    if outcome == "online":
        return True
    if os.name == "nt":
        script = (
            f"Get-NetNeighbor -AddressFamily IPv4 -IPAddress '{address}' -ErrorAction SilentlyContinue | "
            "Where-Object { $_.State -in 'Reachable','Stale','Delay','Probe','Permanent' "
            "-and $_.LinkLayerAddress -match '[1-9A-F]' } | Select-Object -ExpandProperty State"
        )
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        found = bool(result.stdout.strip())
    else:
        try:
            rows = Path("/proc/net/arp").read_text().splitlines()[1:]
        except FileNotFoundError:
            rows = []
        found = any(fields[0] == address and int(fields[2], 16) & 2 for row in rows if (fields := row.split()))
    if not found and outcome == "error":
        raise ValueError("Impossibile verificare se l’indirizzo IP è libero.")
    return found


class Presence:
    def presence_targets(self, db, clients, profiles):
        local = db.execute("SELECT address FROM local_host WHERE id='local'").fetchone()
        excluded = {p["host"] for p in profiles}
        if local and local["address"]:
            excluded.add(local["address"])
        targets = ping_targets(clients, excluded)
        targets.update(
            ("apparatus:" + p["id"], p["host"])
            for p in profiles
            if not p["retired_at"] and (not local or p["host"] != local["address"])
        )
        return targets

    def ping_clients(self, stop, logger):
        last = ""
        started = None
        while not stop.is_set():
            wait = 5
            try:
                settings = self.schedule_settings()
                local = datetime.now(ZoneInfo(settings["timezone"]))
                interval = settings["ping_interval_seconds"]
                if settings["ping_enabled"] and in_window(local, settings["ping_start"], settings["ping_end"]):
                    remaining = interval - (monotonic() - started) if started is not None else 0
                    if remaining <= 0:
                        started = monotonic()
                        last = self.ping_next(last)
                        remaining = max(0, interval - (monotonic() - started))
                    wait = min(5, remaining)
            except Exception:
                logger.exception("Impossibile registrare il controllo ICMP della rete")
            stop.wait(wait)

    def ping_next(self, last):
        with self.connect() as db:
            profiles = self.apparatus(db, retired=True)
            latest, valid = self.last_readings(db), self.last_readings(db, valid_only=True)
            clients, _ = self.clients_view(db, profiles, latest, valid, None, "")
            targets = self.presence_targets(db, clients, profiles.values())
        if not targets:
            return ""
        keys = sorted(targets)
        key = keys[bisect_right(keys, last) % len(keys)]
        address = targets[key]
        kind, identifier = (
            ("apparatus", key.removeprefix("apparatus:"))
            if key.startswith("apparatus:")
            else ("client", key)
        )
        outcome, stamp = ping(address), now()
        reading = dict(address=address, outcome=outcome, time=stamp)
        with self.connect(write=True) as db:
            if kind == "client" and not db.execute("SELECT 1 FROM clients WHERE id=?", (identifier,)).fetchone():
                return key
            record_kind = kind + "-ping"
            previous = db.execute(
                "SELECT data FROM records WHERE kind=? AND id=?", (record_kind, identifier)
            ).fetchone()
            last = json.loads(previous[0]) if previous else {}
            reading["last_online"] = stamp if outcome == "online" else (
                last.get("last_online") or (last.get("time") if last.get("outcome") == "online" else None)
            )
            self.put_record(db, record_kind, identifier, reading)
        return key

    def include_pings(self, db, clients, profiles, interval):
        targets = self.presence_targets(db, clients, profiles)
        freshness = (len(targets) + 1) * interval * 2
        client_results = self.record_rows(db, "client-ping")
        apparatus_results = self.record_rows(db, "apparatus-ping")
        for client in clients:
            key = client["key"]
            last = client_results.get(key, {})
            probe = current_ping(last, targets.get(key), freshness)
            client["ping"] = probe
            if client.get("unavailable_since"):
                client["connectivity"] = "offline"
            elif probe and not probe["stale"] and probe["outcome"] in {"online", "offline"}:
                client["connectivity"] = probe["outcome"]
            else:
                observed = any(o["capability"] == "fdb" and current(o) for o in client["observations"])
                seen = client["last_seen"] or last.get("last_online") or last.get("outcome") == "online"
                client["connectivity"] = (
                    "online" if observed or client["presence_confirmed"] else "offline" if seen else "unseen"
                )
            if client["connectivity"] == "online":
                client["can_forget"] = False
        for profile in profiles:
            key = profile["id"]
            profile["ping"] = current_ping(
                apparatus_results.get(key), targets.get("apparatus:" + key), freshness
            )


def current_ping(result, address, freshness):
    if result and result["address"] == address:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(result["time"])
        return dict(result, stale=age.total_seconds() > freshness)
    return None
