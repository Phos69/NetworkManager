"""Read driver capabilities independently and keep their last valid values."""

import ipaddress
import json
from dataclasses import asdict

from requests import exceptions as request_errors

from ..clients import CredentialsRejected, LoginError, SessionError
from ..clients.registry import ROUTER_CLIENTS
from . import dhcp, lease_verification
from .client_lifecycle import ClientLifecycle
from .inventory import CLIENT_READINGS, CONFIG_SECTIONS, NETGEAR, TPLINK, encode, network_mac, now


class MissingCredentials(ValueError):
    pass


def read_failure(error):
    if isinstance(error, (CredentialsRejected, MissingCredentials)):
        return str(error)
    cause = error.__cause__ or error
    if isinstance(cause, (TimeoutError, request_errors.Timeout)):
        return "L’apparato non ha risposto entro il tempo previsto."
    if isinstance(cause, request_errors.SSLError):
        return "Impossibile verificare il certificato HTTPS dell’apparato."
    if isinstance(cause, request_errors.ConnectionError):
        return "Impossibile connettersi all’apparato all’indirizzo e protocollo indicati."
    if isinstance(cause, request_errors.HTTPError) and cause.response is not None:
        return f"L’apparato ha risposto con HTTP {cause.response.status_code}."
    if isinstance(error, LoginError):
        return "Autenticazione non completata. Controllare utente, password e driver."
    if isinstance(error, SessionError):
        return "La lettura è stata interrotta durante la sessione con l’apparato."
    return "Lettura non riuscita. Verificare accesso e capacità dell’apparato."


SNMP_SECTIONS = (
    "bridge_ports",
    "interface_names",
    "vlans",
    "fdb",
    "port_status",
    "port_speed",
    "interface_macs",
)


def addresses(value):
    result = []
    for part in value.replace(",", " ").split():
        try:
            result.append(str(ipaddress.ip_address(part)))
        except ValueError:
            continue
    return sorted(set(result))


def router_config(client):
    cfg, gateway, _ = client.get_dhcp_config()
    return config_payload(cfg, gateway), []


def config_payload(cfg, gateway):
    data = asdict(cfg)
    data.pop("raw")
    data.pop("domain")
    data["gateway"] = asdict(gateway) if gateway else None
    if cfg.raw.get("lan_dns"):
        data["primary_dns"] = cfg.raw["lan_dns"]
    if cfg.raw.get("lan_default_gateway"):
        data["default_gateway"] = cfg.raw["lan_default_gateway"]
    return data


def router_rules(client):
    rules, _ = client.get_static_reservations()
    return reservation_payload(rules)


def reservation_payload(rules):
    records = sorted(
        [
            dict(
                mac=network_mac(rule.mac) or rule.mac,
                ip=rule.ip,
                enable=rule.enable,
                hostname=rule.hostname,
            )
            for rule in rules
        ],
        key=encode,
    )
    return records, [
        dict(
            mac=r["mac"],
            name=r["hostname"],
            ips=addresses(r["ip"]),
            evidence="known",
            sources=["Prenotazione DHCP"],
        )
        for r in records
    ]


def lease_observations(leases, vendor):
    source = {TPLINK: "Client extender", NETGEAR: "Client access point"}.get(
        vendor, "Lease / elenco client"
    )
    observations = []
    for lease in leases:
        active = vendor in {TPLINK, NETGEAR} and lease.raw.get("online") == "1"
        observations.append(
            dict(
                mac=lease.mac,
                ips=addresses(lease.ip),
                name=lease.hostname,
                port=lease.port,
                ssid=lease.ssid,
                radio=lease.radio,
                interface=lease.interface_type,
                speed=lease.speed,
                lease_remaining=lease.lease_remaining,
                address_source=lease.address_source,
                evidence="confirmed" if active else "observed",
                sources=[source],
            )
        )
    return observations


def router_clients(client, vendor):
    return None, lease_observations(client.get_leases(), vendor)


class Collection(ClientLifecycle):
    def capabilities(self, profile, secret, *, full=True):
        vendor = profile["vendor"]
        router = []
        if spec := ROUTER_CLIENTS.get(vendor):
            driver = spec.client_cls
            router = ["dhcp", "leases"]
            if driver.supports_static_reservations:
                router.append("reservations")
            if hasattr(driver, "get_wifi_networks"):
                router.append("wifi_config")
            if profile.get("role") == "gateway" and hasattr(driver, "get_internet_status"):
                router.append("internet")
        snmp = list(SNMP_SECTIONS) if vendor == "snmp" or profile.get("snmp") else []
        if not full:
            router = [capability for capability in router if capability in CLIENT_READINGS]
            snmp = [capability for capability in snmp if capability in CLIENT_READINGS]
        return router, snmp

    def collect(self, profile, secret, progress=lambda *_: None, *, full=True):
        router, snmp = self.capabilities(profile, secret, full=full)
        results = {}

        def report(capability, data=None, error=None, unavailable=False, step=None):
            if error:
                reason = read_failure(error)
                result = ("error", None, [], reason)
            elif unavailable:
                result = ("unavailable", None, [], "Capacità non esposta o non accessibile")
            else:
                result = ("ok", *data, "")
            results[capability] = (*result, now())
            progress(len(results), len(router) + len(snmp), step or capability)

        if router:
            try:
                with self.router(profile, secret) as client:
                    readers = {
                        "dhcp": lambda: router_config(client),
                        "leases": lambda: router_clients(client, profile["vendor"]),
                        "reservations": lambda: router_rules(client),
                    }
                    for capability in router:
                        progress(len(results), len(router) + len(snmp), capability)
                        try:
                            if capability == "wifi_config":
                                read_wifi = getattr(client, "get_wifi_networks", None)
                                networks = read_wifi() if read_wifi else []
                                public_networks = [
                                    {
                                        field: network[field]
                                        for field in ("ssid", "radio", "enabled", "channel", "bssid")
                                        if field in network
                                    }
                                    | (
                                        {"has_key": bool(network["password"])}
                                        if "password" in network
                                        else {}
                                    )
                                    for network in networks
                                ]
                                report(capability, (public_networks, []), unavailable=not networks)
                            elif capability == "internet":
                                read_internet = getattr(client, "get_internet_status", None)
                                connected = read_internet() if read_internet else None
                                report(capability, (connected, []), unavailable=connected is None)
                            else:
                                report(capability, readers[capability]())
                        except Exception as exc:
                            report(capability, error=exc)
            except Exception as exc:
                for capability in router:
                    if capability not in results:
                        report(capability, error=exc)
        if snmp:
            progress(len(results), len(router) + len(snmp), "Porte e tabella MAC")

            def receive(capability, value, error):
                if error:
                    report(capability, error=error, step="Porte e tabella MAC")
                elif capability == "vlans":
                    membership = {
                        field: {vid: bits.hex() for vid, bits in getattr(value, field).items()}
                        for field in ("egress", "untagged", "forbidden")
                    }
                    report(
                        capability,
                        (dict(ports=value.ports(), names=value.names, membership=membership), []),
                        step="Porte e tabella MAC",
                    )
                elif capability == "fdb":
                    report(
                        capability,
                        (
                            value,
                            [
                                dict(
                                    mac=mac,
                                    port=str(port),
                                    evidence="observed",
                                    sources=["Tabella MAC"],
                                )
                                for mac, port in value.items()
                                if port
                            ],
                        ),
                        step="Porte e tabella MAC",
                    )
                else:
                    report(capability, (value, []), unavailable=not value, step="Porte e tabella MAC")

            try:
                agent = self.agent(profile, secret)
                if full:
                    agent.read_inventory(receive)
                else:
                    receive("fdb", agent.read_fdb(), None)
            except Exception as exc:
                for capability in snmp:
                    if capability not in results:
                        report(capability, error=exc, step="Porte e tabella MAC")
        return results

    def store_collection(self, p, results, *, full=True):
        key, host = p["id"], p["host"]
        with self.connect(write=True) as db:
            previous = db.execute(
                "SELECT data FROM records WHERE kind='collection-times' AND id=?", (key,)
            ).fetchone()
            times = json.loads(previous[0]) if previous else {}
            times["clients"] = now()
            if full:
                times["full"] = times["clients"]
            self.put_record(db, "collection-times", key, times)
            for capability, (outcome, payload, observations, reason, stamp) in results.items():
                source = "snmp" if capability in SNMP_SECTIONS else p["vendor"]
                if outcome == "ok" and capability in {"fdb", "leases", "reservations"}:
                    observations = self.filter_expired_leases(db, key, capability, observations)
                self.record_reading(
                    db, key, source, capability, outcome, payload, observations, reason, stamp
                )
            reservations = results.get("reservations")
            leases = results.get("leases")
            leases_ok = leases and leases[0] == "ok"
            if reservations and reservations[0] == "ok":
                lease_verification.watch_rules(
                    db, key, reservations[1], leases[4] if leases_ok else reservations[4]
                )
            if leases_ok:
                lease_verification.watch_leases(db, key, leases[2], leases[4])
            valid = self.last_readings(db, valid_only=True)
            config = {
                cap: self.read_payload(valid, key, cap)
                for cap in CONFIG_SECTIONS
                if (key, cap) in valid
            }
            self.version_configuration(db, key, config)
            # Keep the original entry points backed by the same committed reading.
            if "dhcp" in config:
                gateway = config["dhcp"]
                leases = valid.get((key, "leases"))
                observed = set()
                if leases:
                    for row in db.execute(
                        "SELECT mac,payload FROM observations WHERE reading=?", (leases["id"],)
                    ):
                        observed.update(
                            (row["mac"], ip) for ip in json.loads(row["payload"]).get("ips", [])
                        )
                self.put_record(
                    db,
                    "snapshot",
                    host,
                    dict(
                        time=valid[key, "dhcp"]["observed_at"],
                        enabled=gateway["enable"],
                        gateway=gateway["gateway"],
                        pool={f: gateway.get(f) for f in dhcp.FIELDS},
                        rules=[
                            dict(r, observed=(network_mac(r["mac"]), r["ip"]) in observed)
                            for r in config.get("reservations", [])
                        ],
                    ),
                )
            if "vlans" in config:
                self.put_record(
                    db,
                    "vlans",
                    host,
                    dict(
                        **config["vlans"],
                        time=valid[key, "vlans"]["observed_at"],
                        learned=self.read_payload(valid, key, "fdb") or {},
                    ),
                )
            outcomes = {result[0] for result in results.values()}
            self.put_record(
                db,
                "status",
                host,
                dict(error="error" in outcomes, unreachable="ok" not in outcomes, time=now()),
            )
            if results.keys() & {"fdb", "leases", "reservations"}:
                self.update_client_absences(db, times["clients"])
        return outcomes
