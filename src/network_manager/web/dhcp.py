"""Portable DHCP fields, conflict checks and verified writes."""

import ipaddress
import re
from dataclasses import replace
from time import sleep

from ..migration import RouterCredentials, make_dhcp_profile, profile_to_dict
from ..models import LanGateway

FIELDS = ("start_ip", "end_ip", "lease_time")


def public_copy(value):
    if isinstance(value, list):
        return [public_copy(item) for item in value]
    if isinstance(value, dict):
        return {
            key: public_copy(item)
            for key, item in value.items()
            if key.lower() not in {"raw", "domain", "username", "snmp_user", "auth_key", "priv_key"}
            and not any(word in key.lower() for word in ("password", "token", "cookie", "secret"))
        }
    return value


def mac_address(value):
    compact = str(value).strip()
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{12}|(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2})", compact):
        raise ValueError("Indirizzo MAC non valido.")
    compact = compact.replace("-", "").replace(":", "").upper()
    if int(compact[:2], 16) & 1 or int(compact, 16) == 0:
        raise ValueError("Serve il MAC unicast del client.")
    return ":".join(compact[i : i + 2] for i in range(0, 12, 2))


def export_profile(p, cfg, gw, rules):
    credentials = RouterCredentials(p["vendor"], p["host"], p["username"], "", p["scheme"])
    return public_copy(
        profile_to_dict(
            make_dhcp_profile(
                source=credentials,
                cfg=replace(cfg, raw={}),
                gateway=gw,
                reservations=[
                    replace(r, domain="", raw={})
                    for r in sorted(rules, key=lambda r: (r.mac, r.ip))
                ],
            )
        )
    )


def read_state(client):
    if read := getattr(client, "read_dhcp_state", None):
        return read()
    cfg, gw, _ = client.get_dhcp_config()
    rules, _ = client.get_static_reservations()
    return cfg, gw, rules


def usable(value, gw):
    if not gw:
        raise ValueError("Subnet LAN sconosciuta.")
    addr = ipaddress.IPv4Address(value)
    net = ipaddress.IPv4Network((gw.ipaddr, gw.subnetmask), strict=False)
    if addr not in net or addr in {
        net.network_address,
        net.broadcast_address,
        ipaddress.IPv4Address(gw.ipaddr),
    }:
        raise ValueError(f"{addr} non disponibile nella subnet {net}.")
    return addr


def observed_ipv4(device):
    for observation in device["observations"]:
        if (
            observation["current"] and not observation["stale"]
            and observation["evidence"] != "known" and not observation.get("reported_mac")
        ):
            for ip in observation.get("ips", ()):
                if "." in ip and ":" not in ip:
                    yield ip, observation


def reservation_candidates(devices, server, snapshot, dhcp_servers):
    gateway = snapshot.get("gateway") or {}
    if not snapshot.get("enabled") or not (gateway.get("ipaddr") and gateway.get("subnetmask")):
        return []
    gateway = LanGateway(gateway["ipaddr"], gateway["subnetmask"])
    existing = {r["mac"].replace("-", "").replace(":", "").casefold() for r in snapshot["rules"]}
    candidates = []
    for device in devices:
        mac = device["mac"]
        if not mac or device["dhcp_reserved"] or mac.replace(":", "") in existing:
            continue
        preferred, fallback = set(), set()
        other_server = False
        for ip, observation in observed_ipv4(device):
            apparatus = observation["apparatus"]
            try:
                addr = usable(ip, gateway)
            except ValueError:
                continue
            if apparatus == server and observation["capability"] == "leases":
                preferred.add(addr)
            elif apparatus in dhcp_servers and observation["capability"] == "leases":
                other_server = True
            else:
                fallback.add(addr)
        if ips := preferred or (fallback if not other_server else set()):
            candidates.append(dict(mac=mac, ips=[str(ip) for ip in sorted(ips)]))
    return candidates


def plan(p, action, data, state, leases):
    cfg, gw, rules = state
    changes = []
    if action == "import":
        profile = data["profile"]
        if profile.get("kind") != "dhcp_profile" or profile.get("version") != 1:
            raise ValueError("Serve un profilo DHCP desktop versione 1.")
        settings = profile["dhcp_config"]
        items = profile["static_reservations"]
    elif action == "settings":
        settings, items = data, []
    elif action == "reserve-many":
        settings, items = None, data.get("items")
        if not isinstance(items, list) or not items or any(not isinstance(item, dict) for item in items):
            raise ValueError("Selezionare almeno un client e il relativo IPv4.")
    else:
        settings, items = None, [data]
    if settings is not None:
        start, end = (usable(settings[f], gw) for f in FIELDS[:2])
        seconds = int(settings["lease_time"])
        if start > end or start <= ipaddress.IPv4Address(gw.ipaddr) <= end or seconds <= 0:
            raise ValueError("Controllare ordine del pool, gateway e durata del lease.")
        if p["vendor"] == "tplink_tl_wa850re" and (seconds % 60 or seconds > 172800):
            raise ValueError("Il TP-Link richiede minuti interi, da 1 a 2880.")
        desired = dict(start_ip=str(start), end_ip=str(end), lease_time=seconds)
        before = {f: getattr(cfg, f) for f in FIELDS}
        if desired != before:
            changes.append(dict(kind="pool", before=before, after=desired))
    seen = {}
    by_mac = {mac_address(r.mac): r for r in rules}
    for item in items:
        if item.get("enable") is False:
            if action == "import":
                raise ValueError(
                    "Rimuovere dal profilo le prenotazioni disabilitate prima di importarlo."
                )
        if p["vendor"] == "tplink_tl_wa850re":
            raise ValueError("Il TP-Link non supporta prenotazioni. Selezionare il server DHCP.")
        if action in {"reserve", "reserve-many"} and not cfg.enable:
            raise ValueError("Il servizio DHCP è disattivato su questo apparato.")
        mac = mac_address(item["mac"])
        ip = str(usable(item["ip"], gw))
        old = by_mac.get(mac)
        if action == "delete":
            if not old or old.ip != ip:
                raise ValueError("La prenotazione selezionata è cambiata. Aggiornare i dati.")
            changes.append(dict(kind="delete", mac=mac, before=ip, after=None))
            continue
        if mac in seen or ip in seen.values():
            raise ValueError("La richiesta contiene MAC o indirizzi IP duplicati.")
        seen[mac] = ip
        if action == "reserve-many" and old:
            raise ValueError(f"Esiste già una prenotazione per {mac}. Aggiornare i dati.")
        for r in [*rules, *leases]:
            if ip in r.ip.replace(",", " ").split() and (not r.mac or mac_address(r.mac) != mac):
                raise ValueError(f"{ip} risulta già assegnato a un altro client.")
        if old and not old.enable:
            raise ValueError("La prenotazione esistente è disabilitata sul router.")
        if not old or old.ip != ip:
            changes.append(dict(kind="reserve", mac=mac, before=old.ip if old else None, after=ip))
    return changes


def apply(client, state, changes):
    cfg, _, rules = state
    for step in changes:
        if step["kind"] == "pool":
            client.set_dhcp_config(replace(cfg, **step["after"]))
            applied, _, _ = client.get_dhcp_config()
            if any(getattr(applied, f) != v for f, v in step["after"].items()):
                raise ValueError("Il firmware non ha confermato il nuovo pool.")
            continue
        # Table row handles can change after each operation.
        rules, _ = client.get_static_reservations()
        mac, target = step["mac"], step["after"]
        row = next((r for r in rules if mac_address(r.mac) == mac), None)
        if (row.ip if row else None) != step["before"]:
            raise ValueError("Tabella modificata durante la scrittura.")
        write_error = None
        try:
            if target is None:
                client.delete_static_reservations([row.domain])
            elif row:
                client.modify_static_reservation(row.domain, target, mac)
            else:
                client.add_static_reservation(target, mac)
        except Exception as exc:
            write_error = exc
        expected = [target] if target else []
        for delay in (0, 0.5, 1):
            if delay:
                sleep(delay)
            try:
                current, _ = client.get_static_reservations()
                if [r.ip for r in current if mac_address(r.mac) == mac] == expected:
                    rules = current
                    break
            except Exception:
                continue
        else:
            raise ValueError("Verifica della prenotazione fallita.") from write_error
    return rules


def apply_reservations(client, state, changes):
    if add_many := getattr(client, "add_static_reservations", None):
        yield from add_many([(change["after"], change["mac"]) for change in changes])
    else:
        for change in changes:
            yield apply(client, state, [change])
